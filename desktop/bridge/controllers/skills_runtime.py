# ruff: noqa: E402
"""Skills, model pull/hub queue SSE, native file dialogs, runtime SSE, and Antigravity controllers."""

from __future__ import annotations

import base64
import json
import os
import re
import select
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..chat_jobs import _agent_executor
from ..contracts import validate_sse_event
from ..events import (
    _HUB_QUEUE_SSE_LOCK,
    _MAX_HUB_QUEUE_SSE_CLIENTS,
    _MAX_RUNTIME_SSE_CLIENTS,
    _RUNTIME_SSE_LOCK,
    _RUNTIME_SSE_WAIT_SLICE_SEC,
    _runtime_telemetry_broadcaster,
)
from ..lazy import (
    _atomic_io_mod,
    _model_resource_manager_mod,
    _open_ollama_loopback,
    _sidecar_installer_mod,
    append_log,
    assess_install_and_run_readiness,
    find_llama_server_binary,
    get_gguf_models_dir,
    get_model_spec,
    get_provider_key,
    ingest,
    is_cloud_model,
    is_factcheck_enabled,
    is_internet_enabled,
    load_ecc_skills_catalog,
    net_guard,
    provision_runtime_and_model,
    set_factcheck_enabled,
    set_internet_enabled,
)
from ..logging_store import (
    _log,
)
from ..models_service import (
    SKILLS_CATALOG,
    _persist_privacy_preferences,
    _sync_privacy_skills_catalog,
    create_physical_model_folder,
    ensure_ollama_server,
    get_all_installed_local_models,
    get_current_model,
    get_disk_free_for_path,
    get_model_storage_path,
    invalidate_local_models_cache,
    load_plugins_list,
    set_current_model,
    set_installed_image_model,
    set_model_storage_path,
)
from ..presets import (
    _SUPERVISOR_CANCEL_EVENTS,
    _SUPERVISOR_RUNS,
    _SUPERVISOR_RUNS_LOCK,
    _append_supervisor_log,
    _hub_download_mgr,
    _prune_supervisor_runs_locked,
    _snapshot_supervisor_run,
)
from ..prompts import get_plugins_config_path
from ..state import runtime_state
from ..system_service import (
    _open_native_folder_dialog_result,
    get_system_preflight,
    open_native_file_dialog,
)


def _get_ecc_skills_state_path() -> Path:
    return get_plugins_config_path().parent / "ecc_skills_state.json"


def _load_ecc_skills_state() -> dict[str, bool]:
    state_path = _get_ecc_skills_state_path()
    try:
        if state_path.is_symlink() or not state_path.is_file():
            return {}
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        return {str(k): bool(v) for k, v in raw.items() if isinstance(k, str) and k}
    except Exception:
        _log.debug(
            "PAIBridgeHandler._load_ecc_skills_state suppressed exception",
            exc_info=True,
        )
        return {}


def _save_ecc_skills_state(state: dict[str, bool]) -> bool:
    state_path = _get_ecc_skills_state_path()
    try:
        if state_path.is_symlink() or state_path.parent.is_symlink():
            return False
        state_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_io_mod.atomic_write_json(state_path, state, indent=2)
        return True
    except Exception:
        _log.debug(
            "PAIBridgeHandler._save_ecc_skills_state failed",
            exc_info=True,
        )
        return False


def handle_skills_list(
    handler, query_params: dict[str, list[str]] | None = None
) -> None:
    qp = query_params or {}
    proj_p = (qp.get("project_path", [""])[0] or "").strip()
    scan_external = (qp.get("scan_external", ["0"])[0] or "0").lower() in (
        "1",
        "true",
        "yes",
    )
    ecc_raw = load_ecc_skills_catalog()
    ecc_state = _load_ecc_skills_state()
    ecc_compact = []
    for s in ecc_raw:
        sid = str(s.get("id") or "")
        enabled_val = (
            ecc_state[sid] if sid in ecc_state else bool(s.get("enabled", True))
        )
        ecc_compact.append(
            {
                "id": s.get("id"),
                "slug": s.get("slug"),
                "name": s.get("name"),
                "category": s.get("category"),
                "description": s.get("description"),
                "tags": s.get("tags", [])[:6],
                "enabled": enabled_val,
                "trust_score": s.get("trust_score", 95),
                "trust_badge": s.get("trust_badge", "VERIFIED"),
                "skill_prompt": s.get("skill_prompt", ""),
            }
        )
    handler._send_json(
        {
            "success": True,
            "skills": load_plugins_list(
                project_path=proj_p, include_external=scan_external
            ),
            "project_path": proj_p,
            "scan_external": scan_external,
            "ecc_skills_count": len(ecc_compact),
            "ecc_skills": ecc_compact,
        }
    )


def handle_skill_toggle(handler: Any, body: dict[str, Any]) -> None:
    s_id = str(body.get("skill") or "").strip()
    if not s_id:
        handler._send_json(
            {"success": False, "error": "Skill identifier is required."},
            status=400,
        )
        return
    val = bool(body.get("enabled", True))
    if s_id == "internet":
        set_internet_enabled(val)
        if not val:
            set_factcheck_enabled(False)
            cur_model = get_current_model()
            if is_cloud_model(cur_model) or cur_model in (
                "auto",
                "auto:fast",
                "auto:smart",
                "fusion",
            ):
                installed_local, _ = get_all_installed_local_models()
                installed_names = [
                    m.get("name") for m in installed_local if m.get("name")
                ]
                new_model = (
                    str(installed_names[0]) if installed_names else "llama3.2:3b"
                )
                set_current_model(new_model)
        _persist_privacy_preferences(is_internet_enabled(), is_factcheck_enabled())
    elif s_id == "factcheck":
        if val and not is_internet_enabled():
            handler._send_json(
                {
                    "success": False,
                    "error": "Factcheck requires internet.",
                    "enabled": False,
                },
                status=400,
            )
            return
        set_factcheck_enabled(val)
        _persist_privacy_preferences(is_internet_enabled(), is_factcheck_enabled())
    for s in SKILLS_CATALOG:
        if s["id"] == s_id:
            s["enabled"] = val
    if s_id in ("internet", "factcheck"):
        _sync_privacy_skills_catalog()
    # Update ECC curated skill state if applicable
    ecc_raw = load_ecc_skills_catalog()
    matched_ecc = [s for s in ecc_raw if str(s.get("id") or "") == s_id]
    if matched_ecc:
        ecc_state = _load_ecc_skills_state()
        ecc_state[s_id] = val
        if not _save_ecc_skills_state(ecc_state):
            handler._send_json(
                {
                    "success": False,
                    "error": "Failed to persist ECC skill toggle state.",
                },
                status=500,
            )
            return
        for s in matched_ecc:
            s["enabled"] = val
    # Update custom plugins config if applicable
    p_cfg = get_plugins_config_path()
    if p_cfg.is_file():
        try:
            plist = json.loads(p_cfg.read_text(encoding="utf-8"))
            for p in plist:
                if p.get("id") == s_id:
                    p["enabled"] = val
            p_cfg.write_text(json.dumps(plist, indent=2), encoding="utf-8")
        except Exception:
            _log.debug(
                "PAIBridgeHandler._handle_skill_toggle (line 7476) suppressed exception",
                exc_info=True,
            )
    handler._send_json({"success": True, "skill": s_id, "enabled": val})


def handle_hub_queue_stream(handler: Any) -> None:
    """Streams Model Hub download queue progress & SHA-256 verification events via SSE."""
    import queue as _queue

    with _HUB_QUEUE_SSE_LOCK:
        at_capacity = (
            runtime_state.active_hub_queue_sse_clients >= _MAX_HUB_QUEUE_SSE_CLIENTS
        )
        if not at_capacity:
            runtime_state.adjust_hub_queue_sse_clients(1)
    if at_capacity:
        handler._send_json(
            {
                "success": False,
                "error": "Too many concurrent hub queue stream clients",
            },
            status=429,
        )
        return

    sub_q: _queue.Queue | None = None
    try:
        sub_q = _hub_download_mgr.subscribe()
        if sub_q is None:
            handler._send_json(
                {
                    "success": False,
                    "error": "Too many concurrent hub queue stream clients",
                },
                status=429,
            )
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler._send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

        init_payload = {
            "type": "snapshot",
            "jobs": _hub_download_mgr.list_jobs(),
            "ts": time.time(),
        }
        validate_sse_event("message", init_payload, stream="/api/hub/queue/stream")
        handler.wfile.write(f"data: {json.dumps(init_payload)}\n\n".encode())
        handler.wfile.flush()
        deadline = time.time() + 120.0
        while time.time() < deadline:
            try:
                ev = sub_q.get(timeout=5.0)
                validate_sse_event("message", ev, stream="/api/hub/queue/stream")
                handler.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                handler.wfile.flush()
            except _queue.Empty:
                # Heartbeat comment to keep stream alive and detect client disconnect
                handler.wfile.write(b": keepalive\n\n")
                handler.wfile.flush()
    except Exception as exc:
        append_log(f"[HubQueueSSE] Stream closed: {exc}")
    finally:
        if sub_q is not None:
            _hub_download_mgr.unsubscribe(sub_q)
        with _HUB_QUEUE_SSE_LOCK:
            runtime_state.adjust_hub_queue_sse_clients(-1)


def _pull_hf_gguf_model(
    body: dict[str, Any],
    hf_url: str,
    target_storage: str,
    dl_abort: threading.Event,
    begin_sse: Callable[[], None],
    emit_sse: Callable[[dict[str, Any]], None],
) -> None:
    """Download a direct Hugging Face .gguf model into the managed GGUF directory via SSE."""
    begin_sse()
    if not is_internet_enabled():
        emit_sse(
            {
                "status": "error",
                "error": "Internet access is disabled (Offline Mode active). Enable Internet to download from Hugging Face.",
            }
        )
        return
    try:
        net_guard.validate_url(hf_url, allow_private=False)
        if not _sidecar_installer_mod._is_allowed_provision_host(hf_url):
            raise ValueError(
                "Only trusted Hugging Face hosts (huggingface.co / hf.co) are permitted."
            )
    except Exception as exc:
        emit_sse(
            {
                "status": "error",
                "error": f"Blocked Hugging Face download URL: {exc}",
            }
        )
        return

    raw_fname = str(body.get("filename") or "").strip()
    if not raw_fname:
        raw_fname = urllib.parse.unquote(
            urllib.parse.urlsplit(hf_url).path.rsplit("/", 1)[-1]
        )
    safe_fname = Path(raw_fname).name.strip()
    if (
        not safe_fname
        or not safe_fname.lower().endswith(".gguf")
        or any(ord(c) < 32 for c in safe_fname)
        or ingest.has_ads_colon(safe_fname)
        or ingest.is_reserved_device_name(safe_fname)
    ):
        emit_sse(
            {
                "status": "error",
                "error": f"Invalid GGUF filename: '{raw_fname}'.",
            }
        )
        return

    size_bytes = int(body.get("size_bytes") or 0)
    if size_bytes > 0:
        disk_info = get_disk_free_for_path(target_storage)
        need_gb = round(size_bytes / (1024**3), 2)
        if float(disk_info.get("free_gb") or 0.0) < need_gb:
            emit_sse(
                {
                    "status": "error",
                    "error": f"Insufficient disk space on {disk_info.get('drive', 'target drive')}: need ~{need_gb} GB, have {disk_info.get('free_gb', 0)} GB free.",
                }
            )
            return

    try:
        if find_llama_server_binary(ternary_fork="ptq1" in safe_fname.lower()) is None:
            emit_sse(
                {
                    "status": "Auto-provisioning llama-server runtime...",
                    "completed": 1,
                    "total": 100,
                }
            )
            ok_bin, msg_bin = _sidecar_installer_mod.ensure_sidecar_binary(
                runtime="llama.cpp-ternary"
                if "ptq1" in safe_fname.lower()
                else "llama.cpp",
                progress_cb=lambda st_msg, comp, tot: emit_sse(
                    {
                        "status": st_msg,
                        "completed": max(int(comp), 1),
                        "total": max(
                            int(tot) if tot else max(int(comp), 10 * 1024 * 1024),
                            1,
                        ),
                    }
                ),
                offline_check_fn=is_internet_enabled,
                abort_event=dl_abort,
            )
            if not ok_bin:
                emit_sse({"status": "error", "error": msg_bin})
                return

        gguf_dir = get_gguf_models_dir(target_storage)
        dest_path = gguf_dir / safe_fname
        hf_tok = get_provider_key("huggingface")
        req_headers = (
            {"Authorization": f"Bearer {hf_tok.strip()}"}
            if hf_tok and hf_tok.strip()
            else None
        )

        emit_sse(
            {
                "status": f"Connecting to Hugging Face for {safe_fname}...",
                "completed": 0,
                "total": max(size_bytes, 0),
            }
        )
        downloaded_path = _sidecar_installer_mod._stream_download_resumable(
            hf_url,
            dest_path,
            progress_cb=lambda st_msg, comp, tot: emit_sse(
                {
                    "status": st_msg,
                    "completed": max(int(comp), 1),
                    "total": max(
                        int(tot)
                        if tot
                        else max(int(comp), size_bytes, 10 * 1024 * 1024),
                        1,
                    ),
                }
            ),
            status_prefix=f"Downloading {safe_fname}",
            headers=req_headers,
            abort_event=dl_abort,
        )
        gguf_meta = _model_resource_manager_mod.inspect_gguf_metadata(downloaded_path)
        if not gguf_meta.get("valid"):
            try:
                downloaded_path.unlink(missing_ok=True)
            except OSError:
                _log.debug(
                    "Failed to remove invalid downloaded GGUF file %s",
                    downloaded_path,
                    exc_info=True,
                )
            emit_sse(
                {
                    "status": "error",
                    "error": f"Downloaded file failed GGUF header validation: {gguf_meta.get('error', 'corrupted file')}",
                }
            )
            return

        model_tag_slug = Path(safe_fname).stem.lower()
        manifest = {
            "name": model_tag_slug,
            "tag": model_tag_slug,
            "repo_id": str(body.get("repo_id") or ""),
            "runtime": "llama.cpp",
            "model_type": "text",
            "storage_dir": str(gguf_dir),
            "files": [safe_fname],
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        (gguf_dir / f"{model_tag_slug}.manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        invalidate_local_models_cache()
        emit_sse(
            {
                "status": "success",
                "message": f"Downloaded '{safe_fname}' into {gguf_dir}.",
            }
        )
    except InterruptedError:
        if not dl_abort.is_set():
            emit_sse({"status": "error", "error": "Download paused or cancelled."})
    except BaseException as exc:
        append_log(f"[HFGGUFPull] Exception during '{safe_fname}': {exc}")
        if not dl_abort.is_set():
            emit_sse({"status": "error", "error": str(exc)})


def _pull_ollama_model(
    handler: Any,
    model_name: str,
    clean_model: str,
    target_storage: str,
    begin_sse: Callable[[], None],
    emit_sse: Callable[[dict[str, Any]], None],
) -> None:
    """Pull a standard Ollama model with Gate 1 disk check and stream progress via SSE."""
    begin_sse()
    if not is_internet_enabled():
        emit_sse(
            {
                "status": "error",
                "error": "Internet access is disabled (Offline Mode active). Enable Internet to pull Ollama models.",
            }
        )
        return
    emit_sse(
        {
            "status": f"Connecting to Ollama & checking {clean_model}...",
            "completed": 0,
            "total": 100,
        }
    )
    if not ensure_ollama_server(custom_models_path=target_storage):
        err_msg = (
            runtime_state.last_ollama_status_message
            or "Ollama service is offline and could not be started. Please start Ollama."
        )
        emit_sse({"status": "error", "error": err_msg})
        return

    readiness_ol = assess_install_and_run_readiness(
        clean_model, target_path=target_storage
    )
    if not readiness_ol.get("disk_ok", True):
        emit_sse(
            {
                "status": "error",
                "error": readiness_ol.get(
                    "advisory", "Insufficient disk space on target drive."
                ),
            }
        )
        return

    payload = json.dumps({"name": model_name, "stream": True}).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/pull",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    has_succeeded = False
    max_total_bytes = 0
    try:
        with _open_ollama_loopback(req, timeout=1800) as resp:
            for line in resp:
                if line:
                    chunk = line.decode("utf-8").strip()
                    if chunk:
                        try:
                            chunk_json = json.loads(chunk)
                            t_val = int(chunk_json.get("total") or 0)
                            if t_val > max_total_bytes:
                                max_total_bytes = t_val
                            if chunk_json.get("status") == "success":
                                has_succeeded = True
                            elif chunk_json.get("error"):
                                handler.wfile.write(f"data: {chunk}\n\n".encode())
                                handler.wfile.flush()
                                return
                        except Exception:
                            if (
                                '"status":"success"' in chunk
                                or '"status": "success"' in chunk
                            ):
                                has_succeeded = True
                        handler.wfile.write(f"data: {chunk}\n\n".encode())
                        handler.wfile.flush()
        if has_succeeded:
            if max_total_bytes < 1024 * 1024:
                invalidate_local_models_cache()
                installed_raw = get_all_installed_local_models()
                installed_list: list[dict[str, Any]] = (
                    installed_raw if isinstance(installed_raw, list) else []
                )
                installed_names = {
                    str(m.get("name") or "").lower()
                    for m in installed_list
                    if isinstance(m, dict)
                }
                if clean_model not in installed_names and not any(
                    n.startswith(f"{clean_model}:") or clean_model.startswith(f"{n}:")
                    for n in installed_names
                ):
                    err_data = json.dumps(
                        {
                            "status": "error",
                            "error": f"Ollama returned completion for '{model_name}' without downloading model weights. Please verify the model tag and retry.",
                        }
                    )
                    handler.wfile.write(f"data: {err_data}\n\n".encode())
                    handler.wfile.flush()
                    return
            create_physical_model_folder(target_storage, model_name, model_type="text")
            invalidate_local_models_cache()
        else:
            err_data = json.dumps(
                {
                    "status": "error",
                    "error": "Download stream ended before Ollama confirmed completion.",
                }
            )
            handler.wfile.write(f"data: {err_data}\n\n".encode())
            handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    except Exception as exc:
        try:
            err_data = json.dumps({"status": "error", "error": str(exc)})
            handler.wfile.write(f"data: {err_data}\n\n".encode())
            handler.wfile.flush()
        except Exception:
            _log.debug(
                "PAIBridgeHandler._handle_pull_model (line 7628) suppressed exception",
                exc_info=True,
            )


def handle_pull_model(handler: Any, body: dict[str, Any]) -> None:
    """Stream model download progress back to frontend via SSE."""
    model_name = body.get("model", "").strip()
    if not model_name:
        handler._send_json({"error": "Model name required"}, status=400)
        return

    custom_path = str(body.get("path") or "").strip()
    if custom_path and (
        not Path(custom_path).is_dir() or not set_model_storage_path(custom_path)
    ):
        handler._send_json(
            {"error": "Invalid or disallowed custom model storage path."},
            status=400,
        )
        return
    target_storage = custom_path or get_model_storage_path()

    clean_model = model_name.lower().strip()
    dl_abort = threading.Event()

    def _begin_sse() -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler._send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

    def _emit_sse(obj: dict[str, Any]) -> None:
        validate_sse_event("message", obj, stream="/api/models/pull")
        try:
            handler.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            handler.wfile.flush()
        except Exception:
            dl_abort.set()

    # 1. Free Cloud FLUX presets (keyless out-of-the-box via Pollinations fallback; native API when keys exist)
    if clean_model in (
        "pollinations-flux",
        "cloudflare-flux-schnell",
        "hf-flux-schnell",
    ):
        _begin_sse()
        if not is_internet_enabled():
            _emit_sse(
                {
                    "status": "error",
                    "error": "Internet access is disabled (Offline Mode active). Enable Internet or install local FLUX/SDXL.",
                }
            )
            return
        set_installed_image_model(clean_model, is_installed=True)
        create_physical_model_folder(target_storage, clean_model, model_type="image")
        invalidate_local_models_cache()
        has_hf = bool(get_provider_key("huggingface"))
        has_cf = bool(
            get_provider_key("cloudflare")
            and os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
        )
        if clean_model == "hf-flux-schnell" and not has_hf:
            mode_note = "Free Keyless Cloud Mode (no API token required; auto-routes via keyless FLUX until a HF token is added)"
        elif clean_model == "cloudflare-flux-schnell" and not has_cf:
            mode_note = "Free Keyless Cloud Mode (no API token required; auto-routes via keyless FLUX until Cloudflare keys are added)"
        else:
            mode_note = "configured provider API"
        _emit_sse(
            {
                "status": "success",
                "message": f"Enabled '{clean_model}' in {mode_note}.",
            }
        )
        return

    # 2. Plug-and-Play Local Sidecar Provisioning (Ternary Bonsai 2.5 + FLUX.1-schnell + SDXL-Turbo + SD-Turbo)
    if get_model_spec(clean_model) is not None:
        _begin_sse()
        readiness = assess_install_and_run_readiness(
            clean_model, target_path=target_storage
        )
        if not readiness.get("disk_ok", False):
            _emit_sse(
                {
                    "status": "error",
                    "error": readiness.get(
                        "advisory", "Insufficient disk space on target drive."
                    ),
                }
            )
            return

        hf_tok = get_provider_key("huggingface")
        try:
            _emit_sse(
                {
                    "status": f"Initializing provisioner for {clean_model}...",
                    "completed": 0,
                    "total": 0,
                }
            )
            ok_prov, msg_prov = provision_runtime_and_model(
                model_tag=clean_model,
                storage_path=target_storage,
                progress_cb=lambda st_msg, comp, tot: _emit_sse(
                    {
                        "status": st_msg,
                        "completed": max(int(comp), 1),
                        "total": max(
                            int(tot) if tot else max(int(comp), 10 * 1024 * 1024), 1
                        ),
                    }
                ),
                offline_check_fn=is_internet_enabled,
                hf_token=hf_tok,
                abort_event=dl_abort,
            )
        except InterruptedError:
            ok_prov, msg_prov = False, "Download paused or cancelled."
        except BaseException as exc:
            append_log(f"[SidecarPull] Exception during '{clean_model}': {exc}")
            ok_prov, msg_prov = False, str(exc)

        if ok_prov:
            m_spec = get_model_spec(clean_model) or {}
            m_type = str(m_spec.get("model_type", "text"))
            create_physical_model_folder(target_storage, clean_model, model_type=m_type)
            if m_type == "image":
                set_installed_image_model(clean_model, is_installed=True)
            invalidate_local_models_cache()
            _emit_sse({"status": "success", "message": msg_prov})
        elif not dl_abort.is_set():
            _emit_sse({"status": "error", "error": msg_prov})
        return

    # 2b. Direct Hugging Face .gguf URL Download into managed GGUF directory (auto-provisions llama-server)
    hf_url = str(body.get("hf_url") or "").strip()
    if (
        not hf_url
        and model_name.lower().startswith("https://")
        and model_name.lower().endswith(".gguf")
    ):
        hf_url = model_name
    if hf_url:
        _pull_hf_gguf_model(
            body, hf_url, target_storage, dl_abort, _begin_sse, _emit_sse
        )
        return

    _pull_ollama_model(
        handler, model_name, clean_model, target_storage, _begin_sse, _emit_sse
    )


def handle_select_folder(
    handler, title: str = "Select Project Workspace Folder", initial_path: str = ""
) -> None:
    """Open native OS folder picker dialog and return selected path or structured status."""
    res = _open_native_folder_dialog_result(title=title, initial_path=initial_path)
    if res.path:
        handler._send_json(
            {"success": True, "path": res.path, "name": Path(res.path).name}
        )
    elif res.unavailable:
        handler._send_json(
            {
                "success": False,
                "cancelled": False,
                "error_code": res.error_code or "dialog_unavailable",
                "error": res.message
                or "Native folder picker is unavailable on this host. Enter the path manually.",
            }
        )
    else:
        handler._send_json({"success": False, "cancelled": True})


def handle_select_file(
    handler,
    title: str = "Select GGUF Model File",
    initial_path: str = "",
    file_filter: str = "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*",
) -> None:
    """Open native file picker dialog for .gguf selection and return selected path."""
    selected = open_native_file_dialog(
        title=title, initial_path=initial_path, file_filter=file_filter
    )
    if selected:
        handler._send_json(
            {"success": True, "path": selected, "name": Path(selected).name}
        )
    else:
        handler._send_json({"success": False, "cancelled": True})


def handle_image_save_as(handler: Any, body: dict[str, Any]) -> None:
    """Validate generated image bytes, open native folder picker (Desktop default), and save securely."""
    if not isinstance(body, dict):
        handler._send_json(
            {"success": False, "error": "Invalid JSON body."}, status=400
        )
        return

    raw_data_url = str(body.get("data_url") or "").strip()
    raw_filename = str(body.get("filename") or "pai-generated.png").strip()

    m = re.match(
        r"^data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$", raw_data_url
    )
    if not m:
        handler._send_json(
            {"success": False, "error": "Invalid or unsupported image data URL."},
            status=400,
        )
        return
    ext_kind = "jpg" if m.group(1) in ("jpeg", "jpg") else m.group(1)
    b64_payload = re.sub(r"\s+", "", m.group(2))
    if len(b64_payload) > 32 * 1024 * 1024:
        handler._send_json(
            {"success": False, "error": "Image payload exceeds 24 MB size limit."},
            status=400,
        )
        return
    try:
        img_bytes = base64.b64decode(b64_payload, validate=True)
    except Exception:
        handler._send_json(
            {"success": False, "error": "Malformed base64 image payload."},
            status=400,
        )
        return

    if len(img_bytes) > 24 * 1024 * 1024:
        handler._send_json(
            {"success": False, "error": "Decoded image exceeds 24 MB size limit."},
            status=400,
        )
        return
    is_valid_magic = (
        img_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        or img_bytes.startswith(b"\xff\xd8\xff")
        or (img_bytes.startswith(b"RIFF") and img_bytes[8:12] == b"WEBP")
    )
    if not is_valid_magic:
        handler._send_json(
            {
                "success": False,
                "error": "Image payload failed PNG/JPEG/WEBP header verification.",
            },
            status=400,
        )
        return

    base_name = Path(raw_filename).name
    base_name = (
        re.sub(r"[^a-zA-Z0-9._-]+", "_", base_name).strip("._")
        or f"pai-generated-{int(time.time())}"
    )
    if not base_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        base_name = f"{base_name}.{ext_kind}"

    desktop_dir = Path.home() / "Desktop"
    init_dir = str(desktop_dir) if desktop_dir.is_dir() else str(Path.home())
    dialog_res = _open_native_folder_dialog_result(
        title="Choose Folder to Save Image (Default: Desktop)",
        initial_path=init_dir,
    )
    if not dialog_res.path:
        if dialog_res.unavailable:
            handler._send_json(
                {
                    "success": False,
                    "cancelled": False,
                    "error_code": dialog_res.error_code or "dialog_unavailable",
                    "error": dialog_res.message
                    or "Native folder picker is unavailable on this host.",
                }
            )
        else:
            handler._send_json({"success": False, "cancelled": True})
        return
    selected_folder = dialog_res.path

    dest_dir = Path(selected_folder).resolve()
    if not dest_dir.is_dir():
        handler._send_json(
            {"success": False, "error": "Selected destination folder is invalid."},
            status=400,
        )
        return

    dest_file = dest_dir / base_name
    stem = dest_file.stem
    suffix = dest_file.suffix
    counter = 1
    while dest_file.exists():
        dest_file = dest_dir / f"{stem}_{counter}{suffix}"
        counter += 1

    try:
        from research import ingest as _ingest_mod
    except ModuleNotFoundError:
        import ingest as _ingest_mod  # type: ignore[no-redef]
    if _ingest_mod._is_symlink_or_reparse(
        str(dest_dir)
    ) or _ingest_mod._is_symlink_or_reparse(str(dest_file)):
        handler._send_json(
            {
                "success": False,
                "error": "Destination symlink/reparse point rejected by security policy.",
            },
            status=400,
        )
        return

    try:
        dest_file.write_bytes(img_bytes)
    except Exception as exc:
        handler._send_json(
            {"success": False, "error": f"Failed to write image: {exc}"}, status=500
        )
        return

    handler._send_json(
        {
            "success": True,
            "saved_path": str(dest_file),
            "folder": str(dest_dir),
            "filename": dest_file.name,
        }
    )


def handle_system_preflight(handler: Any) -> None:
    """Provide detailed preflight diagnostics and auto-boot Ollama if offline."""
    data = get_system_preflight()
    handler._send_json(data)


def handle_runtime_stream(handler: Any) -> None:
    """Streams live GPU VRAM, host RAM, resident engines, and lifecycle state over SSE."""
    with _RUNTIME_SSE_LOCK:
        at_capacity = (
            runtime_state.active_runtime_sse_clients >= _MAX_RUNTIME_SSE_CLIENTS
        )
        if not at_capacity:
            runtime_state.adjust_runtime_sse_clients(1)
    if at_capacity:
        handler._send_json(
            {
                "success": False,
                "error": "Too many active runtime telemetry streams",
            },
            status=429,
        )
        return

    subscribed = False
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.send_header("X-Accel-Buffering", "no")
        handler._send_cors_headers()
        handler.end_headers()
        handler.close_connection = True

        def _client_disconnected() -> bool:
            try:
                sock = getattr(handler, "connection", None)
                if sock is None or sock.fileno() < 0:
                    return True
                rlist, _, xlist = select.select([sock], [], [sock], 0)
                if xlist:
                    return True
                if rlist:
                    peek = sock.recv(1, socket.MSG_PEEK)
                    if not peek:
                        return True
            except OSError:
                return True
            except Exception:
                return False
            return False

        subscribed = _runtime_telemetry_broadcaster.subscribe()
        if not subscribed:
            return

        last_seq: int | None = None
        initial_frame: bytes | None = None
        while not getattr(handler.server, "_BaseServer__shutdown_request", False):
            if _client_disconnected():
                return
            seq, frame, closed = _runtime_telemetry_broadcaster.wait_for_initial(
                timeout=_RUNTIME_SSE_WAIT_SLICE_SEC
            )
            if closed:
                return
            if seq is not None and frame is not None:
                last_seq = seq
                initial_frame = frame
                break

        if last_seq is None or initial_frame is None:
            return

        handler.wfile.write(initial_frame)
        handler.wfile.flush()

        while not getattr(handler.server, "_BaseServer__shutdown_request", False):
            if _client_disconnected():
                break
            frames, last_seq, closed = _runtime_telemetry_broadcaster.wait_for_next(
                last_seq, timeout=_RUNTIME_SSE_WAIT_SLICE_SEC
            )
            if closed:
                break
            if (
                getattr(handler.server, "_BaseServer__shutdown_request", False)
                or _client_disconnected()
            ):
                break
            for frame in frames:
                handler.wfile.write(frame)
                handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return
    finally:
        if subscribed:
            _runtime_telemetry_broadcaster.unsubscribe()
        with _RUNTIME_SSE_LOCK:
            runtime_state.adjust_runtime_sse_clients(-1)


def handle_antigravity_run(handler: Any, body: dict[str, Any]) -> None:
    """Run Antigravity continuous agent task supervisor in background with AI Team support."""
    task_prompt = str(body.get("task") or "").strip()
    project_path = str(body.get("project_path") or "").strip()
    use_team = bool(body.get("use_team", True))
    if not task_prompt:
        handler._send_json({"error": "Task prompt required"}, status=400)
        return
    if body.get("confirm") is not True:
        handler._send_json(
            {"error": "Explicit user confirmation required (confirm: true)"},
            status=403,
        )
        return

    p_dir: Path | None = Path(project_path) if project_path else None
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    cancel_ev = threading.Event()
    now = time.time()
    max_turns = 6

    with _SUPERVISOR_RUNS_LOCK:
        _SUPERVISOR_RUNS[run_id] = {
            "run_id": run_id,
            "task": task_prompt,
            "project_dir": str(p_dir) if p_dir else "",
            "use_team": use_team,
            "status": "RUNNING",
            "current_turn": 1,
            "max_turns": max_turns,
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
            "error": "",
            "summary": "",
            "logs": [],
        }
        _SUPERVISOR_CANCEL_EVENTS[run_id] = cancel_ev
        runtime_state.supervisor_latest_run_id = run_id
        _prune_supervisor_runs_locked()

    mode_label = (
        "AI Team (PM, Architect, Specialist, QA)"
        if use_team
        else "Antigravity CLI Supervisor"
    )
    _append_supervisor_log(
        run_id, f"SDLC::Start — Launching {mode_label} for: {task_prompt}"
    )

    ensure_ollama_server()

    def _on_turn(turn_num: int, turn_limit: int) -> None:
        with _SUPERVISOR_RUNS_LOCK:
            entry = _SUPERVISOR_RUNS.get(run_id)
            if entry is not None:
                entry["current_turn"] = int(turn_num)
                entry["max_turns"] = int(turn_limit)
                entry["updated_at"] = time.time()

    def _on_team_event(evt: dict[str, Any]) -> None:
        if not isinstance(evt, dict):
            return
        role = str(evt.get("role") or evt.get("stage") or "Team")
        msg = str(
            evt.get("message")
            or evt.get("task")
            or evt.get("summary")
            or evt.get("event")
            or ""
        ).strip()
        if msg:
            _append_supervisor_log(run_id, f"SDLC::{role} — {msg}")
        step_num = evt.get("turn") or evt.get("step")
        if isinstance(step_num, int) and step_num > 0:
            _on_turn(min(step_num, max_turns), max_turns)

    def _bg_run():
        final_status = "COMPLETED"
        final_error = ""
        final_summary = ""
        try:
            if cancel_ev.is_set():
                final_status = "STOPPED"
                final_summary = "Supervisor stopped by user before execution."
                _append_supervisor_log(run_id, "SDLC::Stop — Cancelled before start.")
                return

            if use_team:
                try:
                    from research.multi_agent import MultiAgentTeam
                except ImportError:
                    from multi_agent import MultiAgentTeam

                def _team_out(line: str) -> None:
                    _append_supervisor_log(run_id, str(line))

                team = MultiAgentTeam(
                    output_fn=_team_out,
                    event_callback=_on_team_event,
                    cancel_event=cancel_ev,
                )
                team.run_collaborative_workflow(
                    f"[Antigravity Autonomous Sprint] {task_prompt}",
                    active_project_dir=p_dir,
                )
                if cancel_ev.is_set():
                    final_status = "STOPPED"
                    final_summary = "Supervisor stopped by user."
                    _append_supervisor_log(
                        run_id, "SDLC::Stop — Supervisor halted cleanly."
                    )
                else:
                    final_status = "COMPLETED"
                    final_summary = "Autonomous AI Team supervisor completed."
                    _append_supervisor_log(
                        run_id, "SDLC::Done — Autonomous supervisor completed."
                    )
            else:
                try:
                    from research.antigravity_driver import (
                        run_antigravity_continuous_task,
                    )
                except ImportError:
                    from antigravity_driver import run_antigravity_continuous_task

                ok, msg = run_antigravity_continuous_task(
                    task_prompt,
                    max_turns=max_turns,
                    open_browser=True,
                    base_dir=p_dir,
                )
                first_line = msg.splitlines()[0] if msg else ""
                append_log(f"[Antigravity] Completed (ok={ok}): {first_line}")
                final_summary = first_line
                if cancel_ev.is_set():
                    final_status = "STOPPED"
                    _append_supervisor_log(
                        run_id, "SDLC::Stop — Supervisor halted cleanly."
                    )
                elif ok:
                    final_status = "COMPLETED"
                    _append_supervisor_log(
                        run_id, f"SDLC::Done — {first_line or 'Completed.'}"
                    )
                else:
                    final_status = "FAILED"
                    final_error = first_line or "Supervisor run did not complete."
                    _append_supervisor_log(
                        run_id,
                        f"SDLC::Error — {final_error}",
                        level="error",
                    )
        except Exception as exc:
            if cancel_ev.is_set():
                final_status = "STOPPED"
                final_summary = "Supervisor stopped by user."
                _append_supervisor_log(
                    run_id, "SDLC::Stop — Supervisor halted cleanly."
                )
            else:
                final_status = "FAILED"
                final_error = str(exc) or "Supervisor execution failed."
                _append_supervisor_log(
                    run_id, f"SDLC::Error — {final_error}", level="error"
                )
        finally:
            with _SUPERVISOR_RUNS_LOCK:
                entry = _SUPERVISOR_RUNS.get(run_id)
                if entry is not None:
                    entry["status"] = final_status
                    entry["error"] = final_error
                    if final_summary:
                        entry["summary"] = final_summary
                    done_ts = time.time()
                    entry["finished_at"] = done_ts
                    entry["updated_at"] = done_ts

    _agent_executor.submit(_bg_run)
    with _SUPERVISOR_RUNS_LOCK:
        initial_snap = _snapshot_supervisor_run(_SUPERVISOR_RUNS[run_id])

    handler._send_json(
        {
            "success": True,
            "run_id": run_id,
            "status": initial_snap["status"],
            "run": initial_snap,
            "message": f"Autonomous agent supervisor started ({run_id}) for: '{task_prompt}'.",
            "project_dir": str(p_dir) if p_dir else "None",
        }
    )


def handle_antigravity_status(handler: Any, query_params: dict[str, list[str]]) -> None:
    """Return live status and bounded telemetry logs for Continuous Supervisor runs."""
    run_id = str((query_params.get("run_id") or [""])[0] or "").strip()
    with _SUPERVISOR_RUNS_LOCK:
        if run_id:
            entry = _SUPERVISOR_RUNS.get(run_id)
            if entry is None:
                handler._send_json(
                    {
                        "success": False,
                        "error": f"Supervisor run '{run_id}' not found",
                    },
                    status=404,
                )
                return
            snap = _snapshot_supervisor_run(entry)
            handler._send_json(
                {
                    "success": True,
                    "run_id": run_id,
                    "status": snap["status"],
                    "run": snap,
                    "runs": [snap],
                    "active_count": 1
                    if snap["status"] in ("RUNNING", "STOPPING")
                    else 0,
                }
            )
            return

        ordered = sorted(
            _SUPERVISOR_RUNS.values(),
            key=lambda item: float(item.get("started_at", 0.0)),
            reverse=True,
        )
        snaps = [_snapshot_supervisor_run(item) for item in ordered]
        active_count = sum(
            1 for item in snaps if item.get("status") in ("RUNNING", "STOPPING")
        )

    handler._send_json(
        {
            "success": True,
            "runs": snaps,
            "active_count": active_count,
        }
    )


def handle_antigravity_stop(handler: Any, body: dict[str, Any]) -> None:
    """Signal cooperative cancellation for an active Continuous Supervisor run."""
    run_id = str(body.get("run_id") or "").strip()
    with _SUPERVISOR_RUNS_LOCK:
        target_id = run_id or runtime_state.supervisor_latest_run_id
        entry = _SUPERVISOR_RUNS.get(target_id) if target_id else None
        ev = _SUPERVISOR_CANCEL_EVENTS.get(target_id) if target_id else None
        if entry is None:
            handler._send_json(
                {"success": False, "error": "Supervisor run not found"},
                status=404,
            )
            return
        if ev is not None and hasattr(ev, "set"):
            ev.set()
        if entry.get("status") == "RUNNING":
            entry["status"] = "STOPPING"
            entry["updated_at"] = time.time()
        snap = _snapshot_supervisor_run(entry)

    if snap["status"] == "STOPPING":
        _append_supervisor_log(
            target_id,
            "SDLC::Stop — Stop requested by user; waiting for active step to halt...",
            level="warn",
        )
        with _SUPERVISOR_RUNS_LOCK:
            if target_id in _SUPERVISOR_RUNS:
                snap = _snapshot_supervisor_run(_SUPERVISOR_RUNS[target_id])

    handler._send_json(
        {
            "success": True,
            "run_id": target_id,
            "status": snap["status"],
            "stopping": snap["status"] in ("STOPPING", "STOPPED"),
            "run": snap,
        }
    )
