# ruff: noqa: E402, F841
"""Bridge HTTP route handlers for the `models` domain namespace."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..events import (
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _runtime_lifecycle_mgr,
    _trigger_local_model_load_lifecycle,
    _validate_model_name_param,
)
from ..lazy import (
    CLOUD_PROVIDERS,
    VIRTUAL_MODELS,
    _model_hub_mod,
    assess_install_and_run_readiness,
    get_provider_keys,
    is_internet_enabled,
    load_cloud_config,
    memory_optimizer,
)
from ..logging_store import _log
from ..models_service import (
    _clear_loading_model,
    _clear_preload_error,
    _get_active_sidecar_manager,
    _get_loading_model,
    _get_preload_error,
    _handle_get_model_load_config,
    _handle_post_model_load_config,
    _is_allowed_existing_model_storage_root,
    _start_async_model_preload,
    delete_local_model,
    ensure_ollama_server,
    get_current_model,
    get_disk_free_for_path,
    get_model_storage_path,
    import_external_gguf_path,
    import_local_gguf_models,
    invalidate_local_models_cache,
    list_external_gguf_roots_info,
    list_huggingface_gguf_files,
    load_recommended_catalog,
    refresh_recommended_catalog_with_status,
    search_huggingface_gguf_models,
    set_current_model,
    set_model_storage_path,
    unlink_external_gguf_root,
)
from ..openai_local import _openai_local_server
from ..presets import _gguf_indexer, _hub_download_mgr
from ..router import RouteContext, RouteRegistry
from ..state import runtime_state


def _get_route_5(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_get_models()


def _get_route_6(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, "recommended": load_recommended_catalog()})


def _get_route_57(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    target_p = (
        query_params.get("path", [get_model_storage_path()])[0]
        or get_model_storage_path()
    )
    st = get_disk_free_for_path(target_p)
    self._send_json(
        {
            "success": True,
            "path": get_model_storage_path(),
            "target_path": target_p,
            "storage": st,
        }
    )


def _get_route_58(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    m_tag = query_params.get("model", [""])[0].strip()
    target_p = (
        query_params.get("path", [get_model_storage_path()])[0]
        or get_model_storage_path()
    )
    readiness = assess_install_and_run_readiness(m_tag, target_path=target_p)
    self._send_json({"success": True, **readiness})


def _get_route_59(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    status_code, payload = _handle_get_model_load_config(query_params)
    self._send_json(payload, status=status_code)


def _get_route_60(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    q = (query_params.get("q", [""])[0] or "").strip()
    try:
        lim = int(query_params.get("limit", ["12"])[0] or 12)
    except ValueError:
        lim = 12
    status_code, payload = search_huggingface_gguf_models(q, limit=lim)
    self._send_json(payload, status=status_code)


def _get_route_61(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    repo_id = (query_params.get("repo_id", [""])[0] or "").strip()
    status_code, payload = list_huggingface_gguf_files(repo_id)
    self._send_json(payload, status=status_code)


def _get_route_62(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, "roots": list_external_gguf_roots_info()})


def _get_route_63(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    q = query_params.get("q", [""])[0].strip()
    reg = query_params.get("registry", ["all"])[0].strip().lower()
    cap = query_params.get("capability", ["all"])[0].strip().lower()
    fits_raw = query_params.get("fits_hardware", ["0"])[0].strip().lower()
    fits_hw = fits_raw in ("1", "true", "yes", "on")
    refresh_raw = query_params.get("refresh", ["0"])[0].strip().lower()
    force_refresh = refresh_raw in ("1", "true", "yes", "on")
    try:
        lim = int(query_params.get("limit", ["24"])[0])
    except ValueError:
        lim = 24
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    res = _model_hub_mod.search_models(
        query=q,
        registry=reg,
        capability=cap,
        fits_hardware=fits_hw,
        limit=lim,
        hw_snapshot=snap,
        internet_enabled_fn=is_internet_enabled,
        force_refresh=force_refresh,
    )
    self._send_json(res)


def _get_route_64(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    mid = (
        query_params.get("id", [""])[0].strip()
        or query_params.get("model_id", [""])[0].strip()
    )
    reg = query_params.get("registry", ["huggingface"])[0].strip().lower()
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    res = _model_hub_mod.get_model_detail(
        mid,
        registry=reg,
        hw_snapshot=snap,
        internet_enabled_fn=is_internet_enabled,
    )
    self._send_json(res, status=200 if res.get("success") else 400)


def _get_route_65(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    self._send_json(
        {
            "success": True,
            "watch_folders": _gguf_indexer.list_watch_folders(),
            "detected_folders": _model_hub_mod.detect_known_external_folders(),
            "models": _gguf_indexer.list_indexed_models(hw_snapshot=snap),
        }
    )


def _get_route_66(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    stream_flag = query_params.get("stream", ["0"])[0].strip().lower() in (
        "1",
        "true",
        "yes",
    )
    accept_hdr = (self.headers.get("Accept") or "").lower()
    if stream_flag or "text/event-stream" in accept_hdr:
        self._handle_hub_queue_stream()
    else:
        self._send_json(
            {
                "success": True,
                "jobs": _hub_download_mgr.list_jobs(),
            }
        )


def _get_route_83(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json(_openai_local_server.get_status())


def _get_route_84(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    status_filter = (query_params.get("status", ["all"])[0] or "all").strip().lower()
    try:
        limit = max(1, min(500, int(query_params.get("limit", ["200"])[0] or "200")))
    except ValueError:
        limit = 200
    after_id_raw = (query_params.get("after_id", [""])[0] or "").strip()
    after_id: int | None = None
    if after_id_raw:
        try:
            parsed_after_id = int(after_id_raw)
            if parsed_after_id >= 0:
                after_id = parsed_after_id
        except ValueError:
            after_id = None
    include_headers_raw = (
        (query_params.get("include_headers", ["true"])[0] or "true").strip().lower()
    )
    include_headers = include_headers_raw not in ("0", "false", "no", "off")
    self._send_json(
        _openai_local_server.get_logs(
            status_filter=status_filter,
            limit=limit,
            after_id=after_id,
            include_headers=include_headers,
        )
    )


def _get_route_85(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    raw_log_id = path[len("/api/local-server/logs/") :].strip()
    if not re.fullmatch(r"[1-9][0-9]{0,12}", raw_log_id):
        self._send_json({"success": False, "error": "Invalid log id."}, status=400)
    else:
        detail = _openai_local_server.get_log_detail(int(raw_log_id))
        if detail is None:
            self._send_json(
                {
                    "success": False,
                    "error": f"Log entry not found: {raw_log_id}",
                },
                status=404,
            )
        else:
            self._send_json({"success": True, "log": detail})


def _post_route_105(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._handle_pull_model(body)


def _post_route_106(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    raw_name = body.get("name")
    if raw_name is None or raw_name == "":
        raw_name = body.get("model", "")
    if not isinstance(raw_name, str) or not raw_name.strip():
        self._send_json(
            {
                "success": False,
                "error": "Model name is required for uninstallation.",
            },
            status=400,
        )
    else:
        ok_del, msg_del = delete_local_model(raw_name)
        st = get_disk_free_for_path(get_model_storage_path())
        self._send_json(
            {
                "success": ok_del,
                "message": msg_del,
                "error": None if ok_del else msg_del,
                "storage": st,
            },
            status=200 if ok_del else 400,
        )


def _post_route_107(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    recs, sync_meta = refresh_recommended_catalog_with_status()
    self._send_json({"success": True, "recommended": recs, "sync": sync_meta})


def _post_route_108(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    custom_p = str(body.get("path") or "").strip()
    if not custom_p:
        self._send_json(
            {"success": False, "error": "Storage path is required."}, status=400
        )
    else:
        explicit_confirm = body.get("confirm") is True
        if not explicit_confirm and not _is_allowed_existing_model_storage_root(
            custom_p
        ):
            self._send_json(
                {
                    "success": False,
                    "needs_confirmation": True,
                    "error": "Explicit confirmation required (confirm: true) to change model storage path.",
                },
                status=403,
            )
        elif not Path(custom_p).is_dir():
            self._send_json(
                {
                    "success": False,
                    "error": "Model storage path must be an existing directory.",
                },
                status=400,
            )
        elif not set_model_storage_path(custom_p):
            self._send_json(
                {
                    "success": False,
                    "error": "Invalid or disallowed model storage path.",
                },
                status=400,
            )
        else:
            ollama_ok = ensure_ollama_server(custom_models_path=custom_p)
            switch_info = runtime_state.last_ollama_switch_result
            st = get_disk_free_for_path(custom_p)
            resp_payload: dict[str, Any] = {
                "success": True,
                "path": get_model_storage_path(),
                "storage": st,
                "ollama_restarted": bool(ollama_ok),
            }
            ollama_status_msg = runtime_state.last_ollama_status_message
            if not ollama_ok and ollama_status_msg:
                resp_payload["ollama_warning"] = ollama_status_msg
            if isinstance(switch_info, dict):
                resp_payload["ollama_service"] = switch_info
                if switch_info.get("requires_remediation") and switch_info.get(
                    "remediation"
                ):
                    resp_payload["remediation"] = switch_info["remediation"]
            self._send_json(resp_payload)


def _post_route_109(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    import_p = str(body.get("path") or "").strip()
    action = str(body.get("action") or "link_root").strip().lower()
    runtime = str(body.get("runtime") or "llamacpp").strip().lower()
    custom_name = str(body.get("name") or "").strip()
    if action == "inspect":
        status_code, payload = import_external_gguf_path(import_p, persist=False)
    elif action == "link_root":
        if runtime in ("llamacpp", "llama.cpp", "external_root"):
            status_code, payload = import_external_gguf_path(import_p, persist=True)
        else:
            status_code = 400
            payload = {
                "success": False,
                "error": "action='link_root' only supports runtime='llamacpp'; use action='register' for runtime='ollama'.",
            }
    elif action == "register":
        if runtime in ("llamacpp", "llama.cpp", "external_root"):
            status_code, payload = import_external_gguf_path(import_p, persist=True)
        elif runtime == "ollama":
            res = import_local_gguf_models(
                import_p, runtime="ollama", custom_name=custom_name
            )
            status_code = 200 if res.get("success") else 400
            payload = res
        else:
            status_code = 400
            payload = {
                "success": False,
                "error": "Unsupported target runtime. Use 'ollama' or 'llamacpp'.",
            }
    else:
        status_code = 400
        payload = {
            "success": False,
            "error": "Invalid action. Use 'inspect', 'link_root', or 'register'.",
        }
    self._send_json(payload, status=status_code)


def _post_route_111(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    status_code, payload = _handle_post_model_load_config(body or {})
    self._send_json(payload, status=status_code)


def _check_cloud_model_key_requirement(
    model_name: str,
) -> tuple[bool, str | None, str | None]:
    """Return (missing_key, provider_id, error_msg) for keyless non-zero-key cloud models."""
    m_clean = (model_name or "").strip()
    m_lower = m_clean.lower()
    if not m_lower:
        return False, None, None

    # 1. Virtual routing models are unaffected
    virtual_models = VIRTUAL_MODELS or ()
    if m_lower in virtual_models or m_lower.startswith("auto:"):
        return False, None, None

    # 2. Local Ollama parameter-tagged models (e.g. llama3.2:3b, qwen2.5-coder:14b) are unaffected
    if ":" in m_lower and not m_lower.endswith(":free") and "/" not in m_lower:
        return False, None, None

    cfg = load_cloud_config()

    # 3. User-configured custom cloud models with a saved key are allowed
    for cm in cfg.get("configured_models", []) or []:
        if (
            isinstance(cm, dict)
            and str(cm.get("model_name") or "").strip().lower() == m_lower
            and str(cm.get("api_key") or "").strip()
        ):
            return False, None, None

    # 4. Check registered CLOUD_PROVIDERS
    matched_providers: list[tuple[str, dict[str, Any]]] = []
    for prov_id, meta in CLOUD_PROVIDERS.items():
        if not isinstance(meta, dict):
            continue
        prov_models = [str(pm).strip().lower() for pm in (meta.get("models") or [])]
        if m_lower in prov_models:
            matched_providers.append((prov_id, meta))

    if not matched_providers:
        return False, None, None

    for prov_id, meta in matched_providers:
        if bool(meta.get("zero_key", False)):
            return False, None, None
        real_keys = [
            str(k).strip()
            for k in (get_provider_keys(prov_id, cfg=cfg) or [])
            if k and str(k).strip() and str(k).strip() != "zero-key-open"
        ]
        if real_keys:
            return False, None, None

    first_prov_id, first_meta = matched_providers[0]
    prov_display = str(first_meta.get("display_name") or first_prov_id.upper())
    return (
        True,
        first_prov_id,
        f"Add a {prov_display} API key before activating {m_clean}.",
    )


def _post_route_112(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    m = str(body.get("model") or "").strip()
    preload = bool(body.get("preload", False))
    if not m:
        self._send_json({"success": False, "error": "Model name required"}, status=400)
    else:
        ok_m, err_m = _validate_model_name_param(m)
        if not ok_m:
            self._send_json({"success": False, "error": err_m}, status=400)
        else:
            missing_key, missing_prov, missing_err = _check_cloud_model_key_requirement(
                m
            )
            if missing_key:
                self._send_json(
                    {
                        "success": False,
                        "needs_api_key": True,
                        "provider": missing_prov,
                        "error": missing_err,
                    },
                    status=400,
                )
                return
            prev_m = get_current_model()
            set_current_model(m)
            try:
                if prev_m and prev_m.lower() != m.lower():
                    active_sc = _get_active_sidecar_manager()
                    gguf_names = {
                        gm["name"].lower()
                        for gm in active_sc.list_installed_gguf_models()
                    }
                    pref_rt = _gguf_indexer.get_model_runtime(
                        m.lower(), default="llama.cpp"
                    )
                    target_engine = (
                        "llama.cpp"
                        if (
                            m.lower().startswith("ternary-bonsai")
                            or (m.lower() in gguf_names and pref_rt != "ollama")
                        )
                        else "ollama"
                    )
                    memory_optimizer.prepare_memory_for_engine(
                        target_engine, sidecar_mgr=active_sc, target_model=m
                    )
            except Exception:
                _log.debug(
                    "PAIBridgeHandler.do_POST /api/models/switch memory prep suppressed",
                    exc_info=True,
                )
            if preload:
                preloading = _start_async_model_preload(m)
                if preloading:
                    low_m = m.lower()
                    lc_engine = (
                        "llama.cpp"
                        if ("gguf" in low_m or "bonsai" in low_m)
                        else "ollama"
                    )
                    _runtime_lifecycle_mgr.begin_load(
                        m,
                        engine=lc_engine,
                        progress_pct=15,
                        message=f"Loading {m}...",
                    )
                else:
                    _runtime_lifecycle_mgr.get_snapshot(
                        sidecar_mgr=_get_active_sidecar_manager()
                    )
            else:
                preloading = False
                _trigger_local_model_load_lifecycle(m, preload=False)
            self._send_json(
                {
                    "success": True,
                    "active_model": m,
                    "preloading": preloading,
                    "loading_model": _get_loading_model(),
                    "lifecycle": _runtime_lifecycle_mgr.get_lifecycle_dict(),
                }
            )


def _post_route_113(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    eject_all = bool(body.get("eject_all", False))
    target_engine = (
        "all" if eject_all else str(body.get("engine") or "all").strip().lower()
    )
    target_model = "" if eject_all else str(body.get("model") or "").strip()
    if target_engine not in memory_optimizer.VALID_EJECT_ENGINES:
        self._send_json(
            {
                "success": False,
                "error": f"Unsupported engine target: {target_engine}",
            },
            status=400,
        )
    elif not eject_all and target_engine == "ollama" and not target_model:
        self._send_json(
            {
                "success": False,
                "error": "Model name required for targeted Ollama eviction.",
            },
            status=400,
        )
    elif target_model and not _validate_model_name_param(target_model)[0]:
        _, err_m = _validate_model_name_param(target_model)
        self._send_json({"success": False, "error": err_m}, status=400)
    else:
        try:
            active_sc = _get_active_sidecar_manager()
            if eject_all or target_engine in ("ollama", "llama.cpp"):
                _runtime_lifecycle_mgr.begin_evict(
                    target_engine=target_engine or "all",
                    model_name=target_model,
                )
                res_eject = memory_optimizer.eject_resident_model(
                    model=target_model,
                    engine=target_engine or "all",
                    eject_all=eject_all,
                    sidecar_mgr=active_sc,
                )
                if eject_all or target_engine == "all":
                    _clear_loading_model()
                    _clear_preload_error()
                elif target_model:
                    _clear_loading_model(expected_model=target_model)
                    _clear_preload_error(expected_model=target_model)
                else:
                    _clear_loading_model(expected_runtime=target_engine)
                    _clear_preload_error(expected_runtime=target_engine)
                evicted_models = list(
                    res_eject.get("evicted_models") or res_eject.get("evicted") or []
                )
                stopped_llama = bool(res_eject.get("stopped_llama", False))
                evicted = list(evicted_models)
                if stopped_llama and "llama.cpp" not in evicted:
                    evicted.append("llama.cpp")
                if eject_all:
                    sd_proc = getattr(active_sc, "_sd_proc", None)
                    if (
                        sd_proc is not None
                        and getattr(sd_proc, "poll", lambda: 0)() is None
                    ):
                        try:
                            sd_proc.terminate()
                            sd_proc.wait(timeout=3.0)
                        except Exception:
                            _log.debug(
                                "sd.cpp eviction: terminate/wait failed; falling back to kill()",
                                exc_info=True,
                            )
                            try:
                                sd_proc.kill()
                            except Exception:
                                _log.warning(
                                    "sd.cpp eviction: kill() fallback failed",
                                    exc_info=True,
                                )
                        setattr(active_sc, "_sd_proc", None)
                        evicted.append("sd.cpp")
                evicted_count = len(evicted)
                nothing_evicted = evicted_count == 0
                status_snap = (
                    res_eject.get("status")
                    if isinstance(res_eject.get("status"), dict)
                    else {}
                )
                if isinstance(status_snap, dict) and status_snap:
                    status_snap["loading_model"] = _get_loading_model()
                    status_snap["preload_error"] = _get_preload_error()
                if status_snap.get("ollama_loaded_models"):
                    _runtime_lifecycle_mgr.mark_resident(
                        status_snap["ollama_loaded_models"][0],
                        engine="ollama",
                    )
                elif status_snap.get("llama_running"):
                    _runtime_lifecycle_mgr.mark_resident(
                        "llama.cpp sidecar", engine="llama.cpp"
                    )
                elif status_snap.get("sd_running"):
                    _runtime_lifecycle_mgr.mark_resident(
                        "sd.cpp sidecar", engine="sd.cpp"
                    )
                else:
                    _runtime_lifecycle_mgr.mark_idle("Standby")
                if isinstance(status_snap, dict) and status_snap:
                    _bridge_event_bus.publish(
                        "memory", {"success": True, **status_snap}
                    )
                self._send_json(
                    {
                        "success": True,
                        "target_engine": target_engine or "all",
                        "model": target_model,
                        "evicted": evicted,
                        "snapshot": status_snap,
                        **res_eject,
                        "evicted_count": evicted_count,
                        "nothing_evicted": nothing_evicted,
                    }
                )
            else:
                res_ej = memory_optimizer.evict_engine(
                    target_engine=target_engine or "all",
                    model_name=target_model,
                    sidecar_mgr=active_sc,
                    lifecycle_mgr=_runtime_lifecycle_mgr,
                )
                if target_engine == "all":
                    _clear_loading_model()
                    _clear_preload_error()
                elif target_model:
                    _clear_loading_model(expected_model=target_model)
                    _clear_preload_error(expected_model=target_model)
                else:
                    _clear_loading_model(expected_runtime=target_engine)
                    _clear_preload_error(expected_runtime=target_engine)
                snap = res_ej.get("snapshot")
                if isinstance(snap, dict):
                    snap["loading_model"] = _get_loading_model()
                    snap["preload_error"] = _get_preload_error()
                    _bridge_event_bus.publish("memory", {"success": True, **snap})
                self._send_json(res_ej)
        except Exception as exc:
            _runtime_lifecycle_mgr.mark_error(f"Eviction failed: {exc}")
            self._send_json({"success": False, "error": str(exc)}, status=500)


def _post_route_114(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    action = str(body.get("action") or "add").strip().lower()
    if action == "add":
        folder_p = str(body.get("path") or "").strip()
        label = str(body.get("label") or "").strip()
        snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
        res = _gguf_indexer.add_watch_folder(
            folder_p, label=label, scan_now=True, hw_snapshot=snap
        )
        if res.get("success"):
            invalidate_local_models_cache()
        self._send_json(res, status=200 if res.get("success") else 400)
    elif action in ("remove", "unlink"):
        folder_p = str(body.get("path") or "").strip()
        res = _gguf_indexer.remove_watch_folder(folder_p)
        if res.get("success"):
            invalidate_local_models_cache()
        self._send_json(res, status=200 if res.get("success") else 400)
    elif action == "set_runtime":
        m_name = str(body.get("model") or body.get("name") or "").strip()
        rt = str(body.get("runtime") or "").strip().lower()
        res = _gguf_indexer.set_model_runtime(m_name, rt)
        if res.get("success"):
            invalidate_local_models_cache()
        self._send_json(res, status=200 if res.get("success") else 400)
    else:
        self._send_json(
            {
                "success": False,
                "error": f"Unknown watch_folders action: {action}",
            },
            status=400,
        )


def _post_route_115(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    force = bool(body.get("force", False))
    folders = body.get("folders") if isinstance(body.get("folders"), list) else None
    snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    res = _gguf_indexer.reindex(folders=folders, force=force, hw_snapshot=snap)
    invalidate_local_models_cache()
    self._send_json(res)


def _post_route_116(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    action = str(body.get("action") or "enqueue").strip().lower()
    if action == "enqueue":
        model_id = str(body.get("model_id") or body.get("id") or "").strip()
        files = body.get("files") if isinstance(body.get("files"), list) else []
        registry = str(body.get("registry") or "huggingface").strip().lower()
        quant = str(body.get("quantization") or "").strip()
        runtime = str(body.get("runtime") or "llama.cpp").strip().lower()
        target_dir = str(body.get("target_dir") or "").strip() or None
        if target_dir is not None:
            ok_dir, dir_err, _resolved_dir = _hub_download_mgr.validate_target_dir(
                target_dir
            )
            if not ok_dir:
                self._send_json(
                    {
                        "success": False,
                        "error": dir_err
                        or "Access denied: target_dir is outside approved model storage roots and watch folders.",
                    },
                    status=403,
                )
                return
        res = _hub_download_mgr.enqueue(
            model_id=model_id,
            files=files,
            registry=registry,
            quantization=quant,
            runtime=runtime,
            target_dir=target_dir,
        )
        self._send_json(res, status=200 if res.get("success") else 400)
    elif action == "pause":
        jid = str(body.get("job_id") or "").strip()
        res = _hub_download_mgr.pause(jid)
        self._send_json(res, status=200 if res.get("success") else 404)
    elif action == "resume":
        jid = str(body.get("job_id") or "").strip()
        res = _hub_download_mgr.resume(jid)
        self._send_json(res, status=200 if res.get("success") else 400)
    elif action == "cancel":
        jid = str(body.get("job_id") or "").strip()
        res = _hub_download_mgr.cancel(jid)
        self._send_json(res, status=200 if res.get("success") else 404)
    elif action == "remove":
        jid = str(body.get("job_id") or "").strip()
        res = _hub_download_mgr.remove(jid)
        self._send_json(res, status=200 if res.get("success") else 400)
    else:
        self._send_json(
            {"success": False, "error": f"Unknown queue action: {action}"},
            status=400,
        )


def _post_route_219(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    res = _openai_local_server.start(
        port=body.get("port") if isinstance(body, dict) else None
    )
    code = 409 if res.get("port_conflict") else (200 if res.get("success") else 400)
    self._send_json(res, status=code)


def _post_route_220(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json(_openai_local_server.stop())


def _post_route_221(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    res = _openai_local_server.update_config(body if isinstance(body, dict) else {})
    code = 409 if res.get("port_conflict") else (200 if res.get("success") else 400)
    self._send_json(res, status=code)


def _post_route_222(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json(_openai_local_server.clear_logs())


def _delete_route_235(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    target_path = (query_params.get("path", [""])[0] or "").strip()
    if not target_path and isinstance(body, dict):
        target_path = str(body.get("path") or "").strip()
    status_code, payload = unlink_external_gguf_root(target_path)
    self._send_json(payload, status=status_code)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `models` routes on the central RouteRegistry."""
    registry.register_paths(
        "GET",
        ("/api/models", "/api/installed-models"),
        _get_route_5,
        namespace="models",
    )
    registry.register(
        "GET", "/api/models/recommended", _get_route_6, namespace="models"
    )
    registry.register("GET", "/api/models/storage", _get_route_57, namespace="models")
    registry.register(
        "GET", "/api/models/preflight_fit", _get_route_58, namespace="models"
    )
    registry.register(
        "GET", "/api/models/load_config", _get_route_59, namespace="models"
    )
    registry.register("GET", "/api/models/search", _get_route_60, namespace="models")
    registry.register("GET", "/api/models/hf_files", _get_route_61, namespace="models")
    registry.register(
        "GET", "/api/models/gguf_roots", _get_route_62, namespace="models"
    )
    registry.register("GET", "/api/hub/search", _get_route_63, namespace="models")
    registry.register("GET", "/api/hub/model_detail", _get_route_64, namespace="models")
    registry.register(
        "GET", "/api/hub/watch_folders", _get_route_65, namespace="models"
    )
    registry.register("GET", "/api/hub/queue", _get_route_66, namespace="models")
    registry.register(
        "GET", "/api/local-server/status", _get_route_83, namespace="models"
    )
    registry.register(
        "GET", "/api/local-server/logs", _get_route_84, namespace="models"
    )
    registry.register(
        "GET",
        'path.startswith("/api/local-server/logs/")',
        _get_route_85,
        namespace="models",
        matcher=lambda path: path.startswith("/api/local-server/logs/"),
    )
    registry.register("POST", "/api/models/pull", _post_route_105, namespace="models")
    registry.register("POST", "/api/models/delete", _post_route_106, namespace="models")
    registry.register(
        "POST", "/api/models/recommended/refresh", _post_route_107, namespace="models"
    )
    registry.register(
        "POST", "/api/models/storage", _post_route_108, namespace="models"
    )
    registry.register(
        "POST", "/api/models/import_gguf", _post_route_109, namespace="models"
    )
    registry.register(
        "POST", "/api/models/load_config", _post_route_111, namespace="models"
    )
    registry.register("POST", "/api/models/switch", _post_route_112, namespace="models")
    registry.register("POST", "/api/models/eject", _post_route_113, namespace="models")
    registry.register(
        "POST", "/api/hub/watch_folders", _post_route_114, namespace="models"
    )
    registry.register("POST", "/api/hub/reindex", _post_route_115, namespace="models")
    registry.register("POST", "/api/hub/queue", _post_route_116, namespace="models")
    registry.register(
        "POST", "/api/local-server/start", _post_route_219, namespace="models"
    )
    registry.register(
        "POST", "/api/local-server/stop", _post_route_220, namespace="models"
    )
    registry.register(
        "POST", "/api/local-server/config", _post_route_221, namespace="models"
    )
    registry.register(
        "POST", "/api/local-server/logs/clear", _post_route_222, namespace="models"
    )
    registry.register(
        "DELETE",
        "/api/models/gguf_roots",
        _delete_route_235,
        namespace="models",
        parse_json_body=True,
    )
