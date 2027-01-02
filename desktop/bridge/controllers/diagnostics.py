# ruff: noqa: E402
"""Bridge status, SSE events, models/cloud config, doctor, logs, and diagnostics controllers."""

from __future__ import annotations

import io
import json
import platform
import queue
import select
import socket
import sys
import time
import zipfile
from typing import Any

sys.dont_write_bytecode = True

from ..auth import (
    _get_adaptive_budget,
    _trace_collector,
)
from ..contracts import validate_sse_event
from ..events import (
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _is_socket_closed,
)
from ..lazy import (
    CLOUD_PROVIDERS,
    VIRTUAL_MODELS,
    _bridge_log_store,
    _cowork_orchestrator,
    _redact_diagnostics_obj,
    asdict,
    get_allowed_loopback_ports,
    get_provider_keys,
    get_trusted_loopback_ports,
    is_cloud_model,
    is_factcheck_enabled,
    is_internet_enabled,
    list_available_cloud_models,
    load_cloud_config,
    model_resource_manager,
    platform_ops,
)
from ..logging_store import (
    _DIAGNOSTICS_LOG_TAIL_BYTES,
    _LOG_RING_BUFFER_MAX,
    _MAX_LOG_STREAM_CLIENTS,
    _collect_known_runtime_secrets,
    _log,
    _normalize_log_level,
    _redaction_secrets_signature,
    redact_diagnostics_text,
    redact_diagnostics_value,
)
from ..models_service import (
    _build_memory_status_payload_dict,
    _compute_memory_event_key,
    _get_active_sidecar_manager,
    _get_ollama_health_state,
    _is_truthy_query_flag,
    _prefetch_ollama_vision_capabilities,
    _resolve_hw_resource_profile,
    get_all_installed_local_models,
    get_current_model,
    is_memory_enabled,
    is_model_vision_capable,
    is_vision_model_installed,
    load_projects_data,
)
from ..presets import (
    _TEAM_RUNS,
    _TEAM_RUNS_LOCK,
    _backlog_ticket_board,
    _office_control,
)
from ..release_helpers import (
    PAI_CURRENT_VERSION,
    get_pai_version,
)
from ..state import runtime_state
from ..system_service import (
    _SSE_BG_KEEPALIVE_SEC,
    _SSE_FG_KEEPALIVE_SEC,
    _SSE_PERIODIC_REFRESH_SEC,
    _SSE_WAIT_SLICE_SEC,
    _build_idle_office_state,
    detect_system_hardware,
)
from ..updater import _update_manager


def build_status_payload(
    handler, *, allow_blocking_ollama_probe: bool = True
) -> dict[str, Any]:
    _bridge_pkg = sys.modules.get(__package__ or "")
    if _bridge_pkg is not None:
        _ensure = getattr(_bridge_pkg, "ensure_domain_modules", None)
        if callable(_ensure):
            _ensure("models_service", "events", "presets", "system_service")
    p_data = load_projects_data()
    ollama_online, ollama_probe_state = _get_ollama_health_state(
        allow_blocking=allow_blocking_ollama_probe
    )
    if ollama_probe_state == "pending":
        engine_status = "checking"
    else:
        engine_status = "ready" if ollama_online else "degraded"
    active_m = get_current_model()
    try:
        active_ctx = _get_adaptive_budget(
            is_cloud=bool(is_cloud_model(active_m)),
            deep_mode=False,
            has_project=bool(p_data.get("active_project", "")),
        ).num_ctx
    except Exception:
        _log.debug(
            "_build_status_payload: fallback context window for %s",
            active_m,
            exc_info=True,
        )
        active_ctx = 16384
    return {
        "version": get_pai_version(),
        "active_model": active_m,
        "active_project": p_data.get("active_project", ""),
        "internet_enabled": is_internet_enabled(),
        "factcheck_enabled": is_factcheck_enabled(),
        "memory_enabled": is_memory_enabled(),
        "bridge_ok": True,
        "ollama_online": ollama_online,
        "ollama_probe_state": ollama_probe_state,
        "engine_status": engine_status,
        "vision_ready": is_vision_model_installed(),
        "active_model_vision": is_model_vision_capable(
            active_m, allow_ollama_probe=False
        ),
        "active_context_window": active_ctx,
        "status": "ready",
    }


def build_memory_status_payload(handler, include_apps: bool = False) -> dict[str, Any]:
    return _build_memory_status_payload_dict(
        include_apps=include_apps, use_broadcaster_cache=True
    )


def build_team_status_payload(
    handler, run_id: str = "", task_id: str = ""
) -> dict[str, Any]:
    lookup_id = run_id or (f"cowork_{task_id}" if task_id else "")
    snap: dict[str, Any] | None = None
    with _TEAM_RUNS_LOCK:
        if lookup_id and lookup_id in _TEAM_RUNS:
            raw_snap = _TEAM_RUNS[lookup_id]
            snap = {k: v for k, v in raw_snap.items() if not str(k).startswith("_")}
        elif (
            not lookup_id
            and runtime_state.team_latest_run_id
            and runtime_state.team_latest_run_id in _TEAM_RUNS
        ):
            raw_snap = _TEAM_RUNS[runtime_state.team_latest_run_id]
            snap = {k: v for k, v in raw_snap.items() if not str(k).startswith("_")}
    built_idle = snap is None
    if snap is None:
        raw_snap = _build_idle_office_state()
        snap = {k: v for k, v in raw_snap.items() if not str(k).startswith("_")}
    if not snap.get("tickets") or not (snap.get("tickets") or {}).get("tickets"):
        snap["tickets"] = _backlog_ticket_board.snapshot()
    if "org_chart" not in snap:
        snap["org_chart"] = _office_control.load_org_roster()
    if not built_idle or "office_control" not in snap:
        snap["office_control"] = _office_control.snapshot()
    return {"success": True, **snap}


def handle_status(handler: Any) -> None:
    handler._send_json(build_status_payload(handler))


def handle_events_stream(handler: Any, mode: str = "foreground") -> None:
    """Multiplexed SSE stream for health, memory, Virtual Office, Cowork, update, and chat job events.

    - foreground: emits an immediate snapshot event then pushes state transitions and
      change-only periodic health/memory updates.
    - background: skips snapshot and periodic telemetry; emits only lightweight terminal
      completion events (chat_job, cowork) for tray notifications.
    """
    acquired, cursor = _bridge_event_bus.acquire_client()
    if not acquired:
        handler._send_json(
            {"success": False, "error": "Too many concurrent SSE event streams."},
            status=503,
        )
        return

    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler._send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

        is_background = mode == "background"
        last_health_json = ""
        last_memory_key: tuple[Any, ...] | None = None
        last_periodic_refresh = time.monotonic()

        if not is_background:
            health_payload = build_status_payload(
                handler, allow_blocking_ollama_probe=False
            )
            memory_payload = build_memory_status_payload(handler, include_apps=False)
            office_payload = build_team_status_payload(handler)
            update_payload = _update_manager.get_status()
            cowork_tasks = [
                asdict(t) for t in _cowork_orchestrator.list_tasks(limit=30)
            ]
            snapshot_payload = {
                "mode": "foreground",
                "health": health_payload,
                "memory": memory_payload,
                "office": office_payload,
                "update": update_payload,
                "cowork": {"success": True, "tasks": cowork_tasks},
            }
            last_health_json = json.dumps(
                health_payload, sort_keys=True, ensure_ascii=False
            )
            last_memory_key = _compute_memory_event_key(memory_payload)
            validate_sse_event(
                "snapshot", snapshot_payload, stream="/api/events/stream"
            )
            frame = f"id: {cursor}\nevent: snapshot\ndata: {json.dumps(snapshot_payload, ensure_ascii=False)}\n\n".encode()
            handler.wfile.write(frame)
            handler.wfile.flush()
        else:
            handler.wfile.write(b": background-ready\n\n")
            handler.wfile.flush()

        keepalive_interval = (
            _SSE_BG_KEEPALIVE_SEC if is_background else _SSE_FG_KEEPALIVE_SEC
        )
        last_write_at = time.monotonic()
        while True:
            if _is_socket_closed(handler.connection):
                return

            batch, cursor, closed = _bridge_event_bus.wait_for_events(
                after_seq=cursor,
                timeout=_SSE_WAIT_SLICE_SEC,
                background_only=is_background,
            )
            if closed:
                return
            if _is_socket_closed(handler.connection):
                return

            wrote_any = False
            for seq, ev_type, ev_payload in batch:
                ev_data = json.dumps(ev_payload, ensure_ascii=False)
                frame = f"id: {seq}\nevent: {ev_type}\ndata: {ev_data}\n\n".encode()
                handler.wfile.write(frame)
                handler.wfile.flush()
                wrote_any = True

            now = time.monotonic()
            if (
                not is_background
                and (now - last_periodic_refresh) >= _SSE_PERIODIC_REFRESH_SEC
            ):
                last_periodic_refresh = now
                health_payload = build_status_payload(
                    handler, allow_blocking_ollama_probe=False
                )
                h_json = json.dumps(health_payload, sort_keys=True, ensure_ascii=False)
                if h_json != last_health_json:
                    last_health_json = h_json
                    validate_sse_event(
                        "health", health_payload, stream="/api/events/stream"
                    )
                    frame = f"id: {cursor}\nevent: health\ndata: {h_json}\n\n".encode()
                    handler.wfile.write(frame)
                    handler.wfile.flush()
                    wrote_any = True

                memory_payload = build_memory_status_payload(
                    handler, include_apps=False
                )
                m_key = _compute_memory_event_key(memory_payload)
                if m_key != last_memory_key:
                    last_memory_key = m_key
                    validate_sse_event(
                        "memory", memory_payload, stream="/api/events/stream"
                    )
                    m_json = json.dumps(memory_payload, ensure_ascii=False)
                    frame = f"id: {cursor}\nevent: memory\ndata: {m_json}\n\n".encode()
                    handler.wfile.write(frame)
                    handler.wfile.flush()
                    wrote_any = True

            if wrote_any:
                last_write_at = time.monotonic()
            elif (now - last_write_at) >= keepalive_interval:
                handler.wfile.write(b": keepalive\n\n")
                handler.wfile.flush()
                last_write_at = time.monotonic()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        _log.debug("_handle_events_stream client disconnected", exc_info=True)
        return
    finally:
        _bridge_event_bus.release_client()


def handle_get_models(handler: Any) -> None:
    local_models, ollama_online = get_all_installed_local_models()
    _prefetch_ollama_vision_capabilities(local_models, allow_ollama_probe=ollama_online)
    for m in local_models:
        m["supports_vision"] = is_model_vision_capable(
            m.get("name", ""), allow_ollama_probe=ollama_online, model_meta=m
        )
    # Return only cloud models that have active API keys configured
    cloud_models = [cm for cm in list_available_cloud_models() if cm.get("has_key")]
    for cm in cloud_models:
        cm["supports_vision"] = is_model_vision_capable(
            cm.get("id") or cm.get("model") or cm.get("name") or "",
            allow_ollama_probe=False,
        )
    active_m = get_current_model()
    vision_ready = any(m.get("supports_vision") for m in local_models) or (
        is_internet_enabled() and any(cm.get("supports_vision") for cm in cloud_models)
    )
    try:
        active_ctx = _get_adaptive_budget(
            is_cloud=bool(is_cloud_model(active_m)),
            deep_mode=False,
            has_project=False,
        ).num_ctx
    except Exception:
        _log.debug(
            "_handle_get_models: fallback context window for %s",
            active_m,
            exc_info=True,
        )
        active_ctx = 16384
    handler._send_json(
        {
            "ollama_online": ollama_online,
            "local_models": local_models,
            "cloud_models": cloud_models,
            "active_model": active_m,
            "vision_ready": vision_ready,
            "active_context_window": active_ctx,
        }
    )


def handle_get_cloud_config(handler: Any) -> None:
    cfg = load_cloud_config()
    configured_models = cfg.get("configured_models", [])
    providers = []
    try:
        from research.quota_engine import QuotaLedger

        ledger = QuotaLedger.get_instance()
    except Exception:
        try:
            from quota_engine import QuotaLedger  # type: ignore[no-redef]

            ledger = QuotaLedger.get_instance()
        except Exception:
            ledger = None

    for prov_id, meta in CLOUD_PROVIDERS.items():
        if prov_id == "custom" and not cfg.get("custom_endpoint"):
            continue
        keys = get_provider_keys(prov_id, cfg=cfg)
        has_k = bool(keys) or meta.get("zero_key", False)
        q_status = (
            ledger.get_provider_status(prov_id, keys)
            if ledger
            else {"status": "READY", "daily_requests": 0}
        )

        masked_keys = []
        for k_idx, k_val in enumerate(keys):
            if meta.get("zero_key") and k_val == "zero-key-open":
                continue
            k_str = str(k_val).strip()
            if len(k_str) > 10:
                masked = f"{k_str[:6]}...{k_str[-4:]}"
            else:
                masked = "***"
            masked_keys.append(
                {
                    "index": k_idx,
                    "masked": masked,
                    "is_active": True,
                }
            )

        real_key_count = len([k for k in keys if k != "zero-key-open"])
        providers.append(
            {
                "id": prov_id,
                "name": meta["display_name"],
                "has_key": has_k,
                "key_count": real_key_count,
                "masked_keys": masked_keys,
                "default_model": meta.get("default_model", ""),
                "models": meta.get("models", []),
                "type": meta.get("type", "chat"),
                "is_free": meta.get("is_free", False),
                "zero_key": meta.get("zero_key", False),
                "signup_url": meta.get("signup_url", ""),
                "speed_rank": meta.get("speed_rank", 70),
                "intel_rank": meta.get("intel_rank", 70),
                "rpm_cap": meta.get("rpm_cap", 30),
                "quota_status": q_status.get("status", "READY"),
                "daily_requests": q_status.get("daily_requests", 0),
            }
        )
    handler._send_json(
        {
            "active_provider": cfg.get("active_provider", ""),
            "active_model": cfg.get("active_model", ""),
            "custom_endpoint": cfg.get("custom_endpoint", ""),
            "providers": providers,
            "configured_models": [
                {k: v for k, v in cm.items() if k != "api_key"}
                for cm in configured_models
            ],
            "virtual_models": VIRTUAL_MODELS,
            "trusted_loopback_ports": get_trusted_loopback_ports(cfg=cfg),
            "allowed_loopback_ports": list(get_allowed_loopback_ports(cfg=cfg)),
        }
    )


def collect_doctor_payload(
    handler, query_params: dict[str, list[str]] | None = None
) -> dict[str, Any]:
    # Live Deep Hardware inspection (Physical RAM, Commit Charge, VRAM, CPU ISA)
    fresh = _is_truthy_query_flag(query_params, "fresh")
    include_fit = _is_truthy_query_flag(query_params, "include_fit_matrix")
    include_sidecar = _is_truthy_query_flag(query_params, "include_sidecar")
    deep = _get_shared_deep_hardware_snapshot(cpu_sample_ms=15, fresh=fresh)
    hw = detect_system_hardware(deep_snapshot=deep, fresh=fresh)
    mem = deep.get("memory") or {}
    avail_gb = (
        round(float(mem["avail_phys_mb"]) / 1024.0, 2)
        if mem.get("avail_phys_mb") is not None
        else hw.get("ram_avail_gb", hw["ram_total_gb"])
    )
    prof_val = _resolve_hw_resource_profile(query_params, fallback_to_saved=True)
    payload: dict[str, Any] = {
        "platform": hw["os"],
        "platform_os": platform_ops.get_platform_os(),
        "python_version": sys.version.split()[0],
        "ram": {
            "total_gb": hw["ram_total_gb"],
            "available_gb": avail_gb,
            "commit_total_mb": mem.get("commit_total_mb"),
            "commit_limit_mb": mem.get("commit_limit_mb"),
            "commit_pct": mem.get("commit_pct"),
        },
        "hardware": hw,
        "deep_hardware": deep,
        "profile": prof_val,
        "internet_enabled": is_internet_enabled(),
        "factcheck_enabled": is_factcheck_enabled(),
        "memory_enabled": is_memory_enabled(),
        "active_model": get_current_model(),
    }
    if include_fit:
        local_models, _ = get_all_installed_local_models()
        payload["fit_matrix"] = model_resource_manager.build_model_fit_matrix(
            local_models, hw_snapshot=deep, profile=prof_val
        )
    if include_sidecar:
        mgr = _get_active_sidecar_manager()
        payload["sidecar_telemetry"] = mgr.get_llama_runtime_telemetry(timeout=0.5)
    return payload


def handle_doctor(
    handler: Any, query_params: dict[str, list[str]] | None = None
) -> None:
    handler._send_json(collect_doctor_payload(handler, query_params=query_params))


def _redact_log_entry(
    handler, entry: dict[str, Any], extra_secrets: list[str] | None = None
) -> dict[str, Any]:
    safe_entry = dict(entry)
    safe_entry["message"] = redact_diagnostics_text(
        str(entry.get("message", "")), extra_secrets=extra_secrets
    )
    safe_entry["source"] = redact_diagnostics_text(
        str(entry.get("source", "bridge-server")), extra_secrets=extra_secrets
    )
    return safe_entry


def handle_logs_query(handler: Any, query_params: dict[str, list[str]]) -> None:
    level = (query_params.get("level", [""])[0] or "").strip()
    source = (query_params.get("source", [""])[0] or "").strip()
    q_text = (query_params.get("q", [""])[0] or "").strip()
    try:
        limit = int(query_params.get("limit", ["200"])[0] or 200)
    except (ValueError, TypeError):
        limit = 200
    try:
        after_id = int(query_params.get("after_id", ["0"])[0] or 0)
    except (ValueError, TypeError):
        after_id = 0
    try:
        since_seq = int(query_params.get("since_seq", ["0"])[0] or 0)
    except (ValueError, TypeError):
        since_seq = 0

    src_q = source.lower()
    text_q = q_text.lower()
    compact = (query_params.get("compact", [""])[0] or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    capped_limit = max(1, min(int(limit or 200), _LOG_RING_BUFFER_MAX))
    has_text_filter = bool(src_q or text_q)

    entries, total = _bridge_log_store.query(
        level=level,
        limit=_LOG_RING_BUFFER_MAX if has_text_filter else capped_limit,
        after_id=after_id,
        since_seq=since_seq,
    )
    extra_secrets = _collect_known_runtime_secrets()
    current_sig = _redaction_secrets_signature(extra_secrets)
    redaction_sigs = _bridge_log_store.snapshot_redaction_signatures()

    safe_entries: list[dict[str, Any]] = []
    if has_text_filter:
        for entry in reversed(entries):
            entry_id = entry.get("id")
            if (
                isinstance(entry_id, int)
                and redaction_sigs.get(entry_id) == current_sig
            ):
                safe_entry = entry
            else:
                safe_entry = _redact_log_entry(
                    handler, entry, extra_secrets=extra_secrets
                )
            if src_q and src_q not in str(safe_entry.get("source", "")).lower():
                continue
            if text_q:
                hay = f"{safe_entry.get('level', '')} {safe_entry.get('source', '')} {safe_entry.get('message', '')}".lower()
                if text_q not in hay:
                    continue
            safe_entries.append(safe_entry)
            if len(safe_entries) >= capped_limit:
                break
        safe_entries.reverse()
    else:
        for entry in entries:
            entry_id = entry.get("id")
            if (
                isinstance(entry_id, int)
                and redaction_sigs.get(entry_id) == current_sig
            ):
                safe_entries.append(entry)
            else:
                safe_entries.append(
                    _redact_log_entry(handler, entry, extra_secrets=extra_secrets)
                )

    payload: dict[str, Any] = {
        "success": True,
        "entries": safe_entries,
        "latest_seq": _bridge_log_store.latest_seq,
        "total_buffered": total,
        "log_file": "~/.pai/logs/bridge.log",
    }
    if not compact:
        payload["logs"] = safe_entries
    handler._send_json(payload)


def handle_diagnostics_export(handler: Any) -> None:
    doctor_data = collect_doctor_payload(handler)
    try:
        sidecars_data = _get_active_sidecar_manager().sidecar_status_summary()
    except Exception as exc:
        sidecars_data = {"error": str(exc)}
    try:
        raw_spans = _trace_collector.query_recent_spans(limit=60)
    except Exception:
        raw_spans = []
    # Strip any user prompt/output/chat content from exported traces
    sanitized_traces: list[dict[str, Any]] = []
    for sp in raw_spans:
        if not isinstance(sp, dict):
            continue
        sanitized_traces.append(
            {
                "trace_id": sp.get("trace_id", ""),
                "span_id": sp.get("span_id", ""),
                "parent_span_id": sp.get("parent_span_id"),
                "name": sp.get("name", ""),
                "span_type": sp.get("span_type", ""),
                "capability_id": sp.get("capability_id", ""),
                "status": sp.get("status", ""),
                "started_at": sp.get("started_at", 0.0),
                "duration_s": sp.get("duration_s", 0.0),
                "model_id": sp.get("model_id"),
                "provider": sp.get("provider"),
                "input_tokens": sp.get("input_tokens"),
                "output_tokens": sp.get("output_tokens"),
                "finish_reason": sp.get("finish_reason"),
                "tool_name": sp.get("tool_name"),
            }
        )

    recent_logs, total_buffered = _bridge_log_store.query(limit=500)
    export_payload = {
        "schema_version": "1.0",
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "app_version": PAI_CURRENT_VERSION,
        "doctor": doctor_data,
        "sidecars": sidecars_data,
        "traces": sanitized_traces,
        "logs": recent_logs,
        "log_meta": {
            "exported_count": len(recent_logs),
            "latest_seq": _bridge_log_store.latest_seq,
            "total_buffered": total_buffered,
            "log_file": str(_bridge_log_store.log_file),
        },
    }
    extra_secrets = _collect_known_runtime_secrets()
    redacted = _redact_diagnostics_obj(export_payload, extra_secrets=extra_secrets)
    handler._send_json(redacted)


def handle_logs_stream(handler: Any, query_params: dict[str, list[str]]) -> None:
    sub_q = _bridge_log_store.subscribe()
    if sub_q is None:
        handler._send_json(
            {
                "success": False,
                "error": f"Too many concurrent log stream clients (max {_MAX_LOG_STREAM_CLIENTS})",
            },
            status=429,
        )
        return

    level = (query_params.get("level", [""])[0] or "").strip()
    norm_lvl = _normalize_log_level(level) if level and level.upper() != "ALL" else ""
    source_f = (query_params.get("source", [""])[0] or "").strip().lower()
    q_f = (query_params.get("q", [""])[0] or "").strip().lower()
    try:
        after_id = int(query_params.get("after_id", ["0"])[0] or 0)
    except (ValueError, TypeError):
        after_id = 0
    try:
        tail = max(0, min(int(query_params.get("tail", ["100"])[0] or 100), 500))
    except (ValueError, TypeError):
        tail = 100

    def _matches(entry: dict[str, Any]) -> bool:
        if norm_lvl and entry.get("level") != norm_lvl:
            return False
        if source_f and source_f not in str(entry.get("source", "")).lower():
            return False
        if q_f:
            hay = f"{entry.get('level', '')} {entry.get('source', '')} {entry.get('message', '')}".lower()
            if q_f not in hay:
                return False
        return True

    extra_secrets = _collect_known_runtime_secrets()
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler._send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

        last_sent_id = after_id
        if tail > 0:
            candidate_entries, _ = _bridge_log_store.query(
                level=level,
                limit=_LOG_RING_BUFFER_MAX,
                after_id=after_id,
            )
            matched_initial: list[dict[str, Any]] = []
            for item in candidate_entries:
                safe_item = _redact_log_entry(
                    handler, item, extra_secrets=extra_secrets
                )
                if _matches(safe_item):
                    matched_initial.append(safe_item)
            if len(matched_initial) > tail:
                matched_initial = matched_initial[-tail:]
            for safe_item in matched_initial:
                validate_sse_event("message", safe_item, stream="/api/logs/stream")
                payload = (
                    f"data: {json.dumps(safe_item, ensure_ascii=False)}\n\n".encode()
                )
                handler.wfile.write(payload)
                last_sent_id = max(last_sent_id, int(safe_item.get("id", 0)))
            handler.wfile.flush()
        else:
            handler.wfile.write(b": connected\n\n")
            handler.wfile.flush()

        last_keepalive = time.monotonic()
        while True:
            if getattr(handler.server, "_BaseServer__shutdown_request", False):
                break
            # Detect peer disconnect promptly without waiting for next keepalive
            try:
                rlist, _, xlist = select.select(
                    [handler.connection], [], [handler.connection], 0
                )
                if xlist:
                    break
                if rlist:
                    peek = handler.connection.recv(1, socket.MSG_PEEK)
                    if not peek:
                        break
            except OSError:
                break
            try:
                entry = sub_q.get(timeout=0.25)
            except queue.Empty:
                now_m = time.monotonic()
                if now_m - last_keepalive >= 15.0:
                    handler.wfile.write(b": keepalive\n\n")
                    handler.wfile.flush()
                    last_keepalive = now_m
                continue
            eid = int(entry.get("id", 0))
            if eid <= last_sent_id:
                continue
            live_secrets = _collect_known_runtime_secrets()
            safe_entry = _redact_log_entry(handler, entry, extra_secrets=live_secrets)
            if not _matches(safe_entry):
                continue
            payload = f"data: {json.dumps(safe_entry, ensure_ascii=False)}\n\n".encode()
            handler.wfile.write(payload)
            handler.wfile.flush()
            last_sent_id = eid
            last_keepalive = time.monotonic()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass
    finally:
        _bridge_log_store.unsubscribe(sub_q)


def handle_diagnostics_bundle(
    handler, query_params: dict[str, list[str]] | None = None
) -> None:
    extra_secrets = _collect_known_runtime_secrets()
    fmt = ((query_params or {}).get("format", [""])[0] or "").strip().lower()

    try:
        doctor_data = redact_diagnostics_value(
            collect_doctor_payload(handler), extra_secrets=extra_secrets
        )
    except Exception as exc:
        doctor_data = {
            "error": redact_diagnostics_text(str(exc), extra_secrets=extra_secrets)
        }

    try:
        sidecars_raw = {
            "success": True,
            **_get_active_sidecar_manager().sidecar_status_summary(),
        }
        sidecars_data = redact_diagnostics_value(
            sidecars_raw, extra_secrets=extra_secrets
        )
    except Exception as exc:
        sidecars_data = {
            "error": redact_diagnostics_text(str(exc), extra_secrets=extra_secrets)
        }

    try:
        traces_raw = _trace_collector.query_recent_spans(limit=60)
        traces_data = redact_diagnostics_value(
            {"success": True, "spans": traces_raw}, extra_secrets=extra_secrets
        )
    except Exception as exc:
        traces_data = {
            "error": redact_diagnostics_text(str(exc), extra_secrets=extra_secrets),
            "spans": [],
        }

    metadata = redact_diagnostics_value(
        {
            "bundle_schema": "hugur-diagnostics-v1",
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "app_version": get_pai_version(),
            "platform": platform.system(),
            "python_version": sys.version.split()[0],
            "files": [
                "doctor.json",
                "sidecars.json",
                "traces.json",
                "bridge.log",
                "metadata.json",
            ],
        },
        extra_secrets=extra_secrets,
    )

    if fmt == "json":
        recent_logs, total_buffered = _bridge_log_store.query(limit=500)
        redacted_logs = [
            _redact_log_entry(handler, entry, extra_secrets=extra_secrets)
            for entry in recent_logs
        ]
        json_payload = {
            "success": True,
            "schema_version": "1.0",
            "bundle_schema": "hugur-diagnostics-v1",
            "generated_at": metadata.get("generated_at", ""),
            "app_version": metadata.get("app_version", ""),
            "doctor": doctor_data,
            "sidecars": sidecars_data,
            "traces": traces_data.get("spans", []),
            "logs": redacted_logs,
            "log_meta": {
                "exported_count": len(redacted_logs),
                "total_buffered": total_buffered,
                "log_file": "~/.pai/logs/bridge.log",
            },
            "metadata": metadata,
        }
        body = json.dumps(json_payload, indent=2, ensure_ascii=False).encode("utf-8")
        try:
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "no-store")
            handler._send_cors_headers()
            handler.end_headers()
            handler.wfile.write(body)
        except (
            BrokenPipeError,
            ConnectionResetError,
            ConnectionAbortedError,
            OSError,
        ):
            pass
        return

    raw_log_text = _bridge_log_store.tail_log_file(
        max_bytes=_DIAGNOSTICS_LOG_TAIL_BYTES
    )
    redacted_log_text = redact_diagnostics_text(
        raw_log_text, extra_secrets=extra_secrets
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "doctor.json", json.dumps(doctor_data, indent=2, ensure_ascii=False)
        )
        zf.writestr(
            "sidecars.json", json.dumps(sidecars_data, indent=2, ensure_ascii=False)
        )
        zf.writestr(
            "traces.json", json.dumps(traces_data, indent=2, ensure_ascii=False)
        )
        zf.writestr("bridge.log", redacted_log_text)
        zf.writestr("metadata.json", json.dumps(metadata, indent=2, ensure_ascii=False))

    zip_bytes = buf.getvalue()
    fname = f"hugur-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/zip")
        handler.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        handler.send_header("Content-Length", str(len(zip_bytes)))
        handler.send_header("Cache-Control", "no-store")
        handler._send_cors_headers()
        handler.end_headers()
        handler.wfile.write(zip_bytes)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass
