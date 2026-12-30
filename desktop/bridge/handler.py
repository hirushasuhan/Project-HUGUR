# ruff: noqa: E402
"""PAIBridgeHandler HTTP request handler wired to the declarative RouteRegistry."""

from __future__ import annotations

import base64
import datetime
import hmac
import io
import json
import os
import platform
import queue
import re
import secrets
import select
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from http.server import (
    BaseHTTPRequestHandler,
)
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import (
    _DEFAULT_WORKSPACE_PARAM_NAMES,
    WorkspaceRoutePolicy,
    _get_adaptive_budget,
    _resolve_registered_workspace,
    _trace_collector,
    get_bridge_route_workspace_policy,
)
from .chat_jobs import _agent_executor, _chat_job_manager
from .chat_pipeline import (
    PAI_CURRENT_VERSION,
    _ChatPipelineHandlerMixin,
    _execute_local_ollama_query,
    get_pai_version,
)
from .events import (
    _HUB_QUEUE_SSE_LOCK,
    _MAX_HUB_QUEUE_SSE_CLIENTS,
    _MAX_RUNTIME_SSE_CLIENTS,
    _RUNTIME_SSE_LOCK,
    _RUNTIME_SSE_WAIT_SLICE_SEC,
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _is_socket_closed,
    _runtime_telemetry_broadcaster,
)
from .lazy import (
    _MAX_REQUEST_BODY,
    CLOUD_PROVIDERS,
    PAI_BRIDGE_TOKEN,
    VIRTUAL_MODELS,
    AIDetector,
    BudgetPolicy,
    GrammarChecker,
    OllamaLogprobScorer,
    PlagiarismChecker,
    TextHumanizer,
    _atomic_io_mod,
    _bridge_log_store,
    _connected_folders_mgr,
    _cowork_orchestrator,
    _is_valid_host,
    _is_valid_origin,
    _json_default,
    _model_resource_manager_mod,
    _open_ollama_loopback,
    _redact_diagnostics_obj,
    _sidecar_installer_mod,
    append_log,
    asdict,
    assess_install_and_run_readiness,
    find_llama_server_binary,
    get_allowed_loopback_ports,
    get_gguf_models_dir,
    get_model_spec,
    get_provider_key,
    get_provider_keys,
    get_trusted_loopback_ports,
    has_usable_cloud_keys,
    ingest,
    is_cloud_model,
    is_factcheck_enabled,
    is_internet_enabled,
    list_available_cloud_models,
    load_cloud_config,
    load_ecc_skills_catalog,
    model_resource_manager,
    net_guard,
    pc_diagnostics,
    platform_ops,
    provision_runtime_and_model,
    query_cloud_ai,
    resolve_agent_mentions,
    resolve_local_virtual_model,
    search_web,
    set_factcheck_enabled,
    set_internet_enabled,
    workspace_guard,
)
from .logging_store import (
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
from .models_service import (
    SKILLS_CATALOG,
    _build_memory_status_payload_dict,
    _compute_memory_event_key,
    _get_active_sidecar_manager,
    _get_ollama_health_state,
    _is_truthy_query_flag,
    _persist_privacy_preferences,
    _prefetch_ollama_vision_capabilities,
    _resolve_hw_resource_profile,
    _sync_privacy_skills_catalog,
    create_physical_model_folder,
    ensure_ollama_server,
    get_all_installed_local_models,
    get_current_model,
    get_disk_free_for_path,
    get_model_storage_path,
    invalidate_local_models_cache,
    is_memory_enabled,
    is_model_vision_capable,
    is_ollama_running,
    is_vision_model_installed,
    load_plugins_list,
    load_projects_data,
    save_projects_data,
    set_current_model,
    set_installed_image_model,
    set_model_storage_path,
)
from .presets import (
    _SUPERVISOR_CANCEL_EVENTS,
    _SUPERVISOR_RUNS,
    _SUPERVISOR_RUNS_LOCK,
    _TEAM_CANCEL_EVENTS,
    _TEAM_RUNS,
    _TEAM_RUNS_LOCK,
    _append_supervisor_log,
    _backlog_ticket_board,
    _gguf_indexer,
    _hub_download_mgr,
    _office_control,
    _prune_supervisor_runs_locked,
    _remove_office_agent,
    _skill_learner,
    _snapshot_supervisor_run,
)
from .prompts import get_plugins_config_path
from .routes import BRIDGE_ROUTER
from .state import runtime_state
from .system_service import (
    _SSE_BG_KEEPALIVE_SEC,
    _SSE_FG_KEEPALIVE_SEC,
    _SSE_PERIODIC_REFRESH_SEC,
    _SSE_WAIT_SLICE_SEC,
    _STATIC_COMPRESSIBLE_MEDIA_TYPES,
    _STATIC_IMMUTABLE_CACHE_CONTROL,
    _accepts_gzip,
    _build_idle_office_state,
    _call_cloud_chat_with_fallback,
    _can_route_model_via_cloud,
    _etag_matches,
    _get_cached_gzip_bytes,
    _open_native_folder_dialog_result,
    _store_team_run_snapshot,
    detect_system_hardware,
    get_system_hardware_info,
    get_system_preflight,
    open_native_file_dialog,
    parse_uploaded_file_content,
)
from .updater import _update_manager


class PAIBridgeHandler(_ChatPipelineHandlerMixin, BaseHTTPRequestHandler):
    """Threaded HTTP handler serving desktop frontend requests on 127.0.0.1."""

    # Aligned with desktop/src-tauri/tauri.conf.json for browser-mode parity.
    BROWSER_UI_CSP = (
        "default-src 'self' http://127.0.0.1:*; "
        "script-src 'self'; "
        "worker-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: http://127.0.0.1:*; "
        "media-src 'self' blob: http://127.0.0.1:*; "
        "connect-src 'self' http://127.0.0.1:* ws://127.0.0.1:*; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "object-src 'none'"
    )
    _MAX_TOOL_TEXT_CHARS = 120_000

    def do_GET(self) -> None:
        BRIDGE_ROUTER.dispatch(self, "GET")

    def do_POST(self) -> None:
        BRIDGE_ROUTER.dispatch(self, "POST")

    def do_PUT(self) -> None:
        BRIDGE_ROUTER.dispatch(self, "PUT")

    def do_PATCH(self) -> None:
        BRIDGE_ROUTER.dispatch(self, "PATCH")

    def do_DELETE(self) -> None:
        BRIDGE_ROUTER.dispatch(self, "DELETE")

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress or safely route HTTP access logs."""
        if sys.stderr is not None:
            try:
                sys.stderr.write(
                    f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}\n"
                )
            except Exception:
                _log.debug(
                    "PAIBridgeHandler.log_message (line 4267) suppressed exception",
                    exc_info=True,
                )

    def _send_cors_headers(self, extra_vary: tuple[str, ...] = ()) -> None:
        """FINDING-01: Echo validated Origin (never wildcard) with Vary: Origin."""
        origin = self.headers.get("Origin", "")
        addr = self.server.server_address
        bound_port = int(addr[1]) if isinstance(addr, tuple) else runtime_state.port
        if origin and _is_valid_origin(origin, bound_port):
            self.send_header("Access-Control-Allow-Origin", origin)
        elif not origin:
            # Same-origin request — no ACAO header needed
            pass
        self.send_header(
            "Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS"
        )
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, X-PAI-Token, X-HUGUR-Token",
        )
        vary_tokens = ["Origin"]
        for tok in extra_vary:
            if tok and tok not in vary_tokens:
                vary_tokens.append(tok)
        self.send_header("Vary", ", ".join(vary_tokens))

    def _serve_static_file(
        self,
        file_path: Path,
        content_type: str,
        query_params: dict[str, list[str]],
        *,
        include_csp: bool = False,
        allow_immutable: bool = True,
    ) -> bool:
        """Serve a static UI asset with ETag revalidation, Cache-Control, and mtime-keyed gzip."""
        try:
            resolved = file_path.resolve()
            st = os.stat(resolved)
        except OSError:
            _log.debug(
                "Static asset stat failed for %s",
                file_path,
                exc_info=True,
            )
            return False

        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        has_version_token = allow_immutable and any(
            v.strip() for v in query_params.get("v", [])
        )
        cache_control = (
            _STATIC_IMMUTABLE_CACHE_CONTROL if has_version_token else "no-cache"
        )

        if_none_match = self.headers.get("If-None-Match", "")
        if _etag_matches(if_none_match, etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            if include_csp:
                self.send_header("Content-Security-Policy", self.BROWSER_UI_CSP)
            self._send_cors_headers(extra_vary=("Accept-Encoding",))
            self.end_headers()
            return True

        media_type = content_type.split(";", 1)[0].strip().lower()
        use_gzip = media_type in _STATIC_COMPRESSIBLE_MEDIA_TYPES and _accepts_gzip(
            self.headers.get("Accept-Encoding", "")
        )
        try:
            if use_gzip:
                payload = _get_cached_gzip_bytes(resolved, st.st_mtime_ns, st.st_size)
            else:
                payload = resolved.read_bytes()
        except OSError:
            _log.debug(
                "Static asset read failed for %s",
                resolved,
                exc_info=True,
            )
            return False

        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        if include_csp:
            self.send_header("Content-Security-Policy", self.BROWSER_UI_CSP)
        self._send_cors_headers(extra_vary=("Accept-Encoding",))
        self.end_headers()
        self.wfile.write(payload)
        return True

    def _validate_request(self) -> bool:
        """FINDING-01: Validate Host, Origin, and X-HUGUR-Token/X-PAI-Token. Returns False and sends 403 on failure."""
        addr = self.server.server_address
        bound_port = int(addr[1]) if isinstance(addr, tuple) else runtime_state.port
        host_hdr = self.headers.get("Host", "")
        if not _is_valid_host(host_hdr, bound_port):
            self._send_error_response(403, "Forbidden: invalid Host header")
            return False
        origin = self.headers.get("Origin", "")
        if origin and not _is_valid_origin(origin, bound_port):
            self._send_error_response(403, "Forbidden: invalid Origin")
            return False
        return True

    def _validate_api_token(self) -> bool:
        """FINDING-01: Require X-HUGUR-Token or X-PAI-Token on all /api/* routes."""
        token = self.headers.get("X-HUGUR-Token", "") or self.headers.get(
            "X-PAI-Token", ""
        )
        if not token or not hmac.compare_digest(token, PAI_BRIDGE_TOKEN):
            self._send_error_response(
                403, "Forbidden: missing or invalid X-PAI-Token / X-HUGUR-Token"
            )
            return False
        return True

    def _send_error_response(self, code: int, message: str) -> None:
        try:
            # Drain small unread request bodies before closing so Windows Winsock
            # does not emit TCP RST (WSAECONNRESET) while the client reads the 4xx response.
            try:
                content_len = int(self.headers.get("Content-Length", 0) or 0)
            except (TypeError, ValueError):
                content_len = 0
            if 0 < content_len <= 65536 and not getattr(self, "_body_drained", False):
                self._body_drained = True
                self.rfile.read(content_len)
            raw = json.dumps({"error": message}).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_OPTIONS(self) -> None:
        if not self._validate_request():
            return
        self.send_response(200)
        self._send_cors_headers()
        self.end_headers()

    def _send_json(self, data: Any, status: int = 200) -> None:
        try:
            raw = json.dumps(data, ensure_ascii=False, default=_json_default).encode(
                "utf-8"
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _send_bytes(
        self,
        raw: bytes,
        content_type: str = "application/octet-stream",
        status: int = 200,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _read_json_body(self, max_bytes: int | None = None) -> dict[str, Any] | None:
        """Read and parse JSON object body with FINDING-12 body size cap.

        Returns ``{}`` when ``Content-Length`` is missing or ``0``.
        Sends an HTTP 413/400 error response and returns ``None`` on rejected
        or malformed payloads so callers stop route dispatch immediately.
        """
        limit = int(max_bytes) if max_bytes is not None else _MAX_REQUEST_BODY
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            self._send_error_response(400, "Invalid Content-Length")
            return None
        if length < 0:
            self._send_error_response(400, "Invalid Content-Length")
            return None
        if length > limit:
            self._send_error_response(413, "Payload Too Large")
            return None
        if length == 0:
            return {}
        try:
            self._body_drained = True
            raw = self.rfile.read(length).decode("utf-8")
            parsed = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            _log.debug("PAIBridgeHandler._read_json_body invalid JSON payload: %s", exc)
            self._send_error_response(400, "Invalid JSON payload")
            return None
        except OSError as exc:
            _log.debug("PAIBridgeHandler._read_json_body failed to read body: %s", exc)
            self._send_error_response(400, "Failed to read request body")
            return None
        if not isinstance(parsed, dict):
            self._send_error_response(400, "JSON body must be an object")
            return None
        return parsed

    def _send_workspace_policy_error(
        self,
        status: int,
        message: str,
        policy: WorkspaceRoutePolicy | None = None,
    ) -> None:
        """Send a standardized workspace boundary rejection payload, including policy.error_extra."""
        err_payload: dict[str, Any] = {"success": False, "error": message}
        if policy is not None:
            for extra_k, extra_v in policy.error_extra:
                err_payload[extra_k] = (
                    list(extra_v) if isinstance(extra_v, tuple) else extra_v
                )
        self._send_json(err_payload, status=status)

    def _resolve_workspace_or_send_error(
        self,
        candidate_path: str,
        *,
        require_existing_dir: bool = True,
        default_error: str = "Access denied: path is outside registered project workspaces and connected folders.",
        include_success: bool = True,
        error_extra: dict[str, Any] | None = None,
    ) -> Path | None:
        """Resolve a fallback workspace path or send a standard JSON error response."""
        resolved, ws_status, ws_err = _resolve_registered_workspace(
            candidate_path, require_existing_dir=require_existing_dir
        )
        if resolved is None:
            payload: dict[str, Any] = {}
            if include_success:
                payload["success"] = False
            if error_extra:
                payload.update(error_extra)
            payload["error"] = ws_err or default_error
            self._send_json(payload, status=ws_status)
            return None
        return resolved

    def _validate_workspace_value_for_policy(
        self,
        raw_val: Any,
        policy: WorkspaceRoutePolicy,
        *,
        required: bool = False,
    ) -> tuple[str | None, bool]:
        """Validate a single parameter value against policy; returns (canonical_or_none, ok)."""
        if raw_val is None:
            if required:
                self._send_workspace_policy_error(400, "Path cannot be empty.", policy)
                return None, False
            return None, True
        if not isinstance(raw_val, str):
            self._send_workspace_policy_error(
                400, "Workspace path must be a string.", policy
            )
            return None, False
        stripped = raw_val.strip()
        if not stripped:
            if required:
                self._send_workspace_policy_error(400, "Path cannot be empty.", policy)
                return None, False
            return None, True
        if policy.mode == "registration":
            resolved, ws_status, ws_err = (
                workspace_guard.validate_registration_workspace_path(
                    stripped,
                    require_existing_dir=policy.require_existing_dir,
                    require_absolute=policy.require_absolute,
                )
            )
        elif policy.mode == "model_root":
            ok_dir, dir_err, resolved_dir = _hub_download_mgr.validate_target_dir(
                stripped
            )
            if (
                not ok_dir or resolved_dir is None
            ) and policy.allow_canonical_root_alias:
                # Allow non-canonical parent aliases (e.g., Windows 8.3 short paths or
                # parent symlink aliases) ONLY when the leaf itself is not a symlink and
                # resolves exactly to an already-registered watch folder root.
                cand_raw = Path(os.path.expanduser(stripped))
                if cand_raw.is_absolute() and not (
                    os.path.lexists(str(cand_raw))
                    and ingest._is_symlink_or_reparse(str(cand_raw))
                ):
                    try:
                        cand_res = cand_raw.resolve()
                        for wf in _gguf_indexer.list_watch_folders():
                            wf_path = str(wf.get("path") or "").strip()
                            if not wf_path:
                                continue
                            try:
                                if Path(wf_path).resolve() == cand_res:
                                    ok_dir, dir_err, resolved_dir = True, "", cand_res
                                    break
                            except OSError:
                                continue
                    except OSError:
                        _log.debug(
                            "model_root alias resolution failed for %r",
                            stripped,
                            exc_info=True,
                        )
            if not ok_dir or resolved_dir is None:
                resolved, ws_status, ws_err = (
                    None,
                    403,
                    dir_err
                    or "Access denied: target_dir is outside approved model storage roots and watch folders.",
                )
            else:
                resolved, ws_status, ws_err = resolved_dir, 200, None
        else:
            resolved, ws_status, ws_err = _resolve_registered_workspace(
                stripped, require_existing_dir=policy.require_existing_dir
            )
        if resolved is None:
            self._send_workspace_policy_error(
                ws_status,
                ws_err
                or "Access denied: path is outside registered project workspaces and connected folders.",
                policy,
            )
            return None, False
        return str(resolved), True

    def _enforce_workspace_boundary(
        self,
        method: str,
        path: str,
        *,
        query_params: dict[str, list[str]] | None = None,
        body: dict[str, Any] | None = None,
    ) -> bool:
        """Centralized fail-closed workspace boundary gate invoked before route dispatch."""
        policy = get_bridge_route_workspace_policy(method, path)
        if policy is None:
            policy = WorkspaceRoutePolicy(
                mode="workspace", param_names=_DEFAULT_WORKSPACE_PARAM_NAMES
            )
        if policy.mode == "workspace_free":
            return True

        required_params = set(policy.required_param_names)
        all_param_names = tuple(
            dict.fromkeys((*policy.param_names, *policy.required_param_names))
        )
        present_params: set[str] = set()

        if query_params is not None:
            for param_name in all_param_names:
                is_required = param_name in required_params
                values = query_params.get(param_name)
                if not values:
                    continue
                normalized_vals: list[str] = []
                for item in values:
                    canonical, ok = self._validate_workspace_value_for_policy(
                        item, policy, required=is_required
                    )
                    if not ok:
                        return False
                    if canonical is not None or (
                        isinstance(item, str) and item.strip()
                    ):
                        present_params.add(param_name)
                    normalized_vals.append(canonical if canonical is not None else item)
                query_params[param_name] = normalized_vals

        if body is not None:
            for param_name in all_param_names:
                is_required = param_name in required_params
                if param_name not in body:
                    continue
                raw_body_val = body.get(param_name)
                canonical, ok = self._validate_workspace_value_for_policy(
                    raw_body_val,
                    policy,
                    required=is_required and param_name not in present_params,
                )
                if not ok:
                    return False
                if canonical is not None:
                    body[param_name] = canonical
                    present_params.add(param_name)
                elif isinstance(raw_body_val, str) and raw_body_val.strip():
                    present_params.add(param_name)

            for nested_path in policy.nested_param_paths:
                if not nested_path:
                    continue
                cur: Any = body
                for key in nested_path[:-1]:
                    if isinstance(cur, dict) and key in cur:
                        cur = cur[key]
                    else:
                        cur = None
                        break
                leaf_key = nested_path[-1]
                if isinstance(cur, dict) and leaf_key in cur:
                    canonical, ok = self._validate_workspace_value_for_policy(
                        cur.get(leaf_key), policy
                    )
                    if not ok:
                        return False
                    if canonical is not None:
                        cur[leaf_key] = canonical

        for param_name in required_params:
            if param_name not in present_params:
                self._send_workspace_policy_error(400, "Path cannot be empty.", policy)
                return False

        return True

    @staticmethod
    def _parse_session_dag_path(
        path: str,
    ) -> tuple[str | None, str | None, str | None]:
        """Parses `/api/sessions/<id>/<action>[/<turn_id>]` safely with path-traversal rejection."""
        raw_parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
        if len(raw_parts) < 4 or raw_parts[0] != "api" or raw_parts[1] != "sessions":
            return None, None, None
        session_id = raw_parts[2]
        if (
            not session_id
            or ".." in session_id
            or "/" in session_id
            or "\\" in session_id
            or "\x00" in session_id
        ):
            return None, None, None
        if len(raw_parts) == 4 and raw_parts[3] == "dag":
            return session_id, "dag", None
        if len(raw_parts) == 4 and raw_parts[3] == "archive":
            return session_id, "archive", None
        if len(raw_parts) == 4 and raw_parts[3] == "clone":
            return session_id, "clone", None
        if len(raw_parts) == 5 and raw_parts[3] == "branches":
            segment = raw_parts[4]
            if segment in ("switch", "fork"):
                return session_id, f"branches/{segment}", None
            if (
                not segment
                or ".." in segment
                or "/" in segment
                or "\\" in segment
                or "\x00" in segment
            ):
                return None, None, None
            return session_id, "branches", segment
        if len(raw_parts) == 5 and raw_parts[3] == "turns":
            turn_id = raw_parts[4]
            if (
                not turn_id
                or ".." in turn_id
                or "/" in turn_id
                or "\\" in turn_id
                or "\x00" in turn_id
            ):
                return None, None, None
            return session_id, "turns", turn_id
        return None, None, None

    def _handle_session_import(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "Import payload must be a JSON object."},
                status=400,
            )
            return
        sessions = body.get("sessions")
        if not isinstance(sessions, list) or len(sessions) == 0:
            self._send_json(
                {
                    "success": False,
                    "error": "Field 'sessions' must be a non-empty array.",
                },
                status=400,
            )
            return
        conflict_mode = str(body.get("conflict_mode") or "skip").strip().lower()
        try:
            result = _chat_job_manager.import_sessions_batch(
                sessions, conflict_mode=conflict_mode
            )
            status_code = (
                400
                if result.get("error_count", 0) > 0
                and result.get("imported_count", 0) == 0
                else 200
            )
            self._send_json(result, status=status_code)
        except ValueError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
        except Exception as exc:
            _log.exception("Failed to import chat sessions")
            self._send_json(
                {"success": False, "error": f"Failed to import sessions: {exc}"},
                status=500,
            )

    def _handle_session_archive(self, path: str, body: dict[str, Any]) -> None:
        session_id, action, _ = self._parse_session_dag_path(path)
        if not session_id or action != "archive":
            self._send_json(
                {"success": False, "error": "Invalid session archive route or ID."},
                status=400,
            )
            return
        if body is not None and not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "Request body must be a JSON object."},
                status=400,
            )
            return
        target_archived: bool | None = None
        if isinstance(body, dict) and "archived" in body:
            if not isinstance(body["archived"], bool):
                self._send_json(
                    {"success": False, "error": "Field 'archived' must be a boolean."},
                    status=400,
                )
                return
            target_archived = body["archived"]
        try:
            res = _chat_job_manager.set_session_archived(
                session_id, archived=target_archived
            )
        except ValueError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
            return
        except Exception as exc:
            _log.exception("Failed to update session archive state")
            self._send_json(
                {
                    "success": False,
                    "error": f"Failed to update session archive state: {exc}",
                },
                status=500,
            )
            return
        if res is None:
            self._send_json(
                {"success": False, "error": "Session not found."}, status=404
            )
            return
        updated, cancelled_jobs = res
        self._send_json(
            {
                "success": True,
                "session": updated,
                "archived": bool(updated.get("archived", False)),
                "archivedAt": updated.get("archivedAt"),
                "cancelled_jobs": cancelled_jobs,
            }
        )

    def _handle_sessions_archive_all(self) -> None:
        try:
            archived_count, cancelled_jobs = _chat_job_manager.archive_all_sessions()
            self._send_json(
                {
                    "success": True,
                    "archived_count": archived_count,
                    "cancelled_jobs": cancelled_jobs,
                }
            )
        except Exception as exc:
            _log.exception("Failed to archive all sessions")
            self._send_json(
                {"success": False, "error": f"Failed to archive all sessions: {exc}"},
                status=500,
            )

    def _handle_sessions_unarchive_all(self) -> None:
        try:
            unarchived_count = _chat_job_manager.unarchive_all_sessions()
            self._send_json(
                {
                    "success": True,
                    "unarchived_count": unarchived_count,
                }
            )
        except Exception as exc:
            _log.exception("Failed to unarchive all sessions")
            self._send_json(
                {"success": False, "error": f"Failed to unarchive all sessions: {exc}"},
                status=500,
            )

    def _handle_session_dag_get(
        self, path: str, query_params: dict[str, list[str]] | None = None
    ) -> None:
        session_id, action, _ = self._parse_session_dag_path(path)
        if not session_id or action != "dag":
            self._send_json(
                {"success": False, "error": "Invalid session DAG path."}, status=400
            )
            return
        if query_params is None:
            query_params = urllib.parse.parse_qs(
                urllib.parse.urlparse(getattr(self, "path", "") or "").query
            )
        include_turns_raw = (
            (query_params.get("include_turns", [""])[0] or "").strip().lower()
        )
        include_turns = include_turns_raw in ("1", "true", "yes")
        try:
            with _chat_job_manager.get_session_lock(session_id):
                dag = _chat_job_manager.load_or_migrate_session_dag(
                    session_id, persist_if_migrated=False
                )
                resp = dag.serialize_tree_response(include_turns=include_turns)
            self._send_json(resp)
        except ValueError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
        except Exception as exc:
            self._send_json(
                {"success": False, "error": f"Failed to load session DAG: {exc}"},
                status=500,
            )

    def _execute_session_dag_mutation(
        self,
        session_id: str,
        mutate_fn: Callable[[Any], dict[str, Any] | None],
        error_prefix: str,
    ) -> None:
        try:
            with _chat_job_manager.get_session_lock(session_id):
                dag = _chat_job_manager.load_or_migrate_session_dag(
                    session_id, persist_if_migrated=False
                )
                extra = mutate_fn(dag)
                if extra is None:
                    return
                _chat_job_manager.persist_session_mutation(session_id, dag)
                resp = dag.serialize_tree_response()
                if extra:
                    resp.update(extra)
            self._send_json(resp)
        except KeyError as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json({"success": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json({"success": False, "error": str(exc)}, status=400)
        except Exception as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json(
                {"success": False, "error": f"{error_prefix}: {exc}"},
                status=500,
            )

    def _handle_session_branch_switch(self, path: str, body: dict[str, Any]) -> None:
        session_id, action, _ = self._parse_session_dag_path(path)
        if not session_id or action != "branches/switch":
            self._send_json(
                {"success": False, "error": "Invalid branch switch path."}, status=400
            )
            return
        topic_id = str(body.get("topic_id") or "").strip()
        turn_id = str(body.get("turn_id") or "").strip()
        if not topic_id and not turn_id:
            self._send_json(
                {"success": False, "error": "Either topic_id or turn_id is required."},
                status=400,
            )
            return
        not_found = False

        def _mutate(dag: Any) -> dict[str, Any] | None:
            nonlocal not_found
            if turn_id:
                dag.switch_to_turn(turn_id, topic_id=topic_id or None)
                return {}
            target = dag.switch_active_branch(topic_id)
            if target is None:
                not_found = True
                return None
            return {}

        self._execute_session_dag_mutation(
            session_id, _mutate, error_prefix="Failed to switch branch"
        )
        if not_found:
            self._send_json(
                {"success": False, "error": f"Branch not found: {topic_id}"},
                status=404,
            )

    def _handle_session_branch_fork(self, path: str, body: dict[str, Any]) -> None:
        session_id, action, _ = self._parse_session_dag_path(path)
        if not session_id or action != "branches/fork":
            self._send_json(
                {"success": False, "error": "Invalid branch fork path."}, status=400
            )
            return
        turn_id = str(body.get("turn_id") or "").strip()
        label = str(body.get("label") or "").strip()
        if not turn_id:
            self._send_json(
                {"success": False, "error": "turn_id is required to fork a branch."},
                status=400,
            )
            return

        def _mutate(dag: Any) -> dict[str, Any]:
            new_branch = dag.fork_from_turn(turn_id, label=label or None, activate=True)
            return {"branch": new_branch.to_dict()}

        self._execute_session_dag_mutation(
            session_id, _mutate, error_prefix="Failed to fork branch"
        )

    def _handle_session_clone(self, path: str, body: dict[str, Any]) -> None:
        session_id, action, _ = self._parse_session_dag_path(path)
        if not session_id or action != "clone":
            self._send_json(
                {"success": False, "error": "Invalid session clone route or ID."},
                status=400,
            )
            return
        if body is not None and not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "Request body must be a JSON object."},
                status=400,
            )
            return
        payload = body if isinstance(body, dict) else {}
        raw_mode = payload.get("mode")
        mode = "clone"
        if raw_mode is not None:
            if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in {
                "split",
                "clone",
            }:
                self._send_json(
                    {
                        "success": False,
                        "error": "Field 'mode' must be 'split' or 'clone'.",
                    },
                    status=400,
                )
                return
            mode = raw_mode.strip().lower()
        raw_turn_id = payload.get("up_to_turn_id")
        if raw_turn_id is not None and not isinstance(raw_turn_id, str):
            self._send_json(
                {"success": False, "error": "Field 'up_to_turn_id' must be a string."},
                status=400,
            )
            return
        clean_turn_id = raw_turn_id.strip() if isinstance(raw_turn_id, str) else ""
        if mode == "split" and not clean_turn_id:
            self._send_json(
                {
                    "success": False,
                    "error": "Field 'up_to_turn_id' is required when mode is 'split'.",
                },
                status=400,
            )
            return
        raw_title = payload.get("title")
        if raw_title is not None and not isinstance(raw_title, str):
            self._send_json(
                {"success": False, "error": "Field 'title' must be a string."},
                status=400,
            )
            return
        try:
            res = _chat_job_manager.clone_session(
                session_id,
                up_to_turn_id=clean_turn_id or None,
                title=raw_title,
            )
        except KeyError as exc:
            self._send_json(
                {
                    "success": False,
                    "error": str(exc).strip("'\""),
                    "error_code": "turn_not_found",
                },
                status=404,
            )
            return
        except ValueError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
            return
        except Exception as exc:
            _log.exception("Failed to clone chat session")
            self._send_json(
                {"success": False, "error": f"Failed to clone session: {exc}"},
                status=500,
            )
            return
        if res is None:
            self._send_json(
                {
                    "success": False,
                    "error": "Session not found.",
                    "error_code": "session_not_found",
                },
                status=404,
            )
            return
        self._send_json(res, status=200)

    def _handle_session_branch_patch(self, path: str, body: dict[str, Any]) -> None:
        session_id, action, topic_id = self._parse_session_dag_path(path)
        if not session_id or action != "branches" or not topic_id:
            self._send_json(
                {"success": False, "error": "Invalid branch rename path."}, status=400
            )
            return
        raw_label = body.get("label")
        label = str(raw_label) if raw_label is not None else ""
        if not label.strip():
            self._send_json(
                {"success": False, "error": "Branch label is required."}, status=400
            )
            return
        try:
            with _chat_job_manager.get_session_lock(session_id):
                dag = _chat_job_manager.load_or_migrate_session_dag(
                    session_id, persist_if_migrated=False
                )
                updated_branch = dag.rename_branch(topic_id, label)
                _chat_job_manager.persist_session_mutation(session_id, dag)
                resp = dag.serialize_tree_response()
                resp["branch"] = updated_branch.to_dict()
            self._send_json(resp)
        except KeyError as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json({"success": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json({"success": False, "error": str(exc)}, status=400)
        except Exception as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json(
                {"success": False, "error": f"Failed to rename branch: {exc}"},
                status=500,
            )

    def _handle_session_branch_delete(self, path: str) -> None:
        session_id, action, topic_id = self._parse_session_dag_path(path)
        if not session_id or action != "branches" or not topic_id:
            self._send_json(
                {"success": False, "error": "Invalid branch delete path."}, status=400
            )
            return
        try:
            with _chat_job_manager.get_session_lock(session_id):
                dag = _chat_job_manager.load_or_migrate_session_dag(
                    session_id, persist_if_migrated=False
                )
                active_after = dag.delete_branch(topic_id)
                _chat_job_manager.persist_session_mutation(session_id, dag)
                resp = dag.serialize_tree_response()
                resp["deleted_topic_id"] = topic_id
                resp["active_topic_id"] = active_after
            self._send_json(resp)
        except KeyError as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json({"success": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json({"success": False, "error": str(exc)}, status=400)
        except Exception as exc:
            _chat_job_manager.invalidate_session_cache(session_id)
            self._send_json(
                {"success": False, "error": f"Failed to delete branch: {exc}"},
                status=500,
            )

    def _handle_session_turn_patch(self, path: str, body: dict[str, Any]) -> None:
        session_id, action, turn_id = self._parse_session_dag_path(path)
        if not session_id or action != "turns" or not turn_id:
            self._send_json(
                {"success": False, "error": "Invalid turn edit path."}, status=400
            )
            return
        new_content = str(
            body.get("content")
            if body.get("content") is not None
            else body.get("text") or ""
        )
        if not new_content.strip():
            self._send_json(
                {"success": False, "error": "Updated turn content is required."},
                status=400,
            )
            return

        def _mutate(dag: Any) -> dict[str, Any]:
            updated_turn = dag.edit_turn_in_place(turn_id, new_content)
            return {"turn": updated_turn.to_dict()}

        self._execute_session_dag_mutation(
            session_id, _mutate, error_prefix="Failed to edit turn"
        )

    def _handle_session_turn_delete(self, path: str) -> None:
        session_id, action, turn_id = self._parse_session_dag_path(path)
        if not session_id or action != "turns" or not turn_id:
            self._send_json(
                {"success": False, "error": "Invalid turn delete path."}, status=400
            )
            return

        def _mutate(dag: Any) -> dict[str, Any]:
            reparented_to = dag.delete_turn(turn_id)
            return {"deleted_turn_id": turn_id, "reparented_to": reparented_to}

        self._execute_session_dag_mutation(
            session_id, _mutate, error_prefix="Failed to delete turn"
        )

    @staticmethod
    def _parse_protected_terms(raw_terms: Any) -> list[str]:
        if isinstance(raw_terms, str):
            parts = [p.strip() for p in re.split(r"[,;\n]+", raw_terms) if p.strip()]
            return parts[:50]
        if isinstance(raw_terms, list):
            parts = [str(p).strip() for p in raw_terms if str(p).strip()]
            return parts[:50]
        return []

    @staticmethod
    def _pick_humanizer_local_model() -> tuple[str | None, bool]:
        """Select the highest-fluency fast local Ollama model for prose humanization."""
        try:
            models_list, ollama_online = get_all_installed_local_models()
        except Exception:
            return None, False
        if not ollama_online or not models_list:
            return None, False
        inst_names = [m["name"] for m in models_list if m.get("model_type") != "image"]
        if not inst_names:
            return None, ollama_online
        active_m = (get_current_model() or "").strip()
        low_active = active_m.lower()
        # Only honor active_m directly if user chose a non-tiny general prose model (skip 1b/3b/vision/coder/r1/e2b defaults)
        weak_or_special = (
            "llava",
            "moondream",
            "bakllava",
            "coder",
            "deepseek-r1",
            "llama3.2:1b",
            "llama3.2:3b",
            "gemma4:e2b",
        )
        if (
            active_m
            and low_active not in ("auto", "auto:smart", "auto:fast", "fusion")
            and not is_cloud_model(active_m)
            and active_m in inst_names
            and not any(v in low_active for v in weak_or_special)
        ):
            return active_m, True
        low_map = {n.lower(): n for n in inst_names}
        for pref in ("mistral:7b", "qwen3.5:4b", "llama3.2:3b", "llama3.2:1b"):
            if pref in low_map:
                return low_map[pref], True
        return resolve_local_virtual_model("auto:smart", inst_names), True

    def _run_humanizer_llm(
        self,
        sys_prompt: str,
        user_prompt: str,
        temperature: float = 0.78,
    ) -> tuple[bool, str]:
        active_m = get_current_model()
        use_cloud = _can_route_model_via_cloud(active_m)
        if use_cloud:
            try:
                ok, reply = query_cloud_ai(
                    prompt=f"{sys_prompt}\n\n{user_prompt}",
                    model=active_m,
                    temperature=temperature,
                    max_tokens=1600,
                )
                if ok and str(reply).strip():
                    return True, reply
            except Exception:
                _log.debug(
                    "PAIBridgeHandler._run_humanizer_llm (line 6144) suppressed exception",
                    exc_info=True,
                )
        loc_m, ollama_ok = self._pick_humanizer_local_model()
        if ollama_ok and loc_m:
            try:
                ok_loc, rep_loc = _execute_local_ollama_query(
                    loc_m,
                    f"{sys_prompt}\n\n{user_prompt}",
                    temperature=temperature,
                    num_ctx=2048,
                    timeout=45.0,
                )
                if ok_loc and str(rep_loc).strip():
                    return True, rep_loc
            except Exception:
                _log.debug(
                    "PAIBridgeHandler._run_humanizer_llm (line 6158) suppressed exception",
                    exc_info=True,
                )
        if is_internet_enabled() and (use_cloud or has_usable_cloud_keys()):
            try:
                ok_c, reply_c, _, _ = _call_cloud_chat_with_fallback(
                    active_m, user_prompt, history=[], system_prompt=sys_prompt
                )
                if ok_c and str(reply_c).strip():
                    return True, reply_c
            except Exception:
                _log.debug(
                    "PAIBridgeHandler._run_humanizer_llm (line 6167) suppressed exception",
                    exc_info=True,
                )
        return False, ""

    def _handle_tools_status(self) -> None:
        loc_m, ollama_ok = self._pick_humanizer_local_model()
        cloud_ready = bool(is_internet_enabled() and has_usable_cloud_keys())
        active_m = get_current_model()
        logprob_m = (
            OllamaLogprobScorer.pick_fast_model(timeout=0.5) if ollama_ok else None
        )
        hybrid_ready = bool((ollama_ok and loc_m) or cloud_ready)
        self._send_json(
            {
                "success": True,
                "ollama_online": ollama_ok,
                "cloud_ready": cloud_ready,
                "active_model": active_m,
                "humanizer_model": active_m
                if (cloud_ready and is_cloud_model(active_m))
                else loc_m,
                "logprob_model": logprob_m,
                "recommended_mode": "hybrid" if hybrid_ready else "deterministic",
            }
        )

    def _handle_tools_detect(self, body: dict[str, Any]) -> None:
        text = str(body.get("text", ""))
        if not text.strip():
            self._send_json(
                {"success": False, "error": "Input text is required."}, status=400
            )
            return
        if len(text) > self._MAX_TOOL_TEXT_CHARS:
            self._send_json(
                {
                    "success": False,
                    "error": f"Input text exceeds {self._MAX_TOOL_TEXT_CHARS:,} character cap.",
                },
                status=400,
            )
            return
        use_probe = (os.environ.get("PAI_DISABLE_OLLAMA_PROBE", "") != "1") and bool(
            body.get("use_logprob_probe", True)
        )
        try:
            report = AIDetector.analyze(text, allow_ollama_probe=use_probe)
            self._send_json({"success": True, **report})
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=500)

    def _handle_tools_humanize(self, body: dict[str, Any]) -> None:
        text = str(body.get("text", ""))
        if not text.strip():
            self._send_json(
                {"success": False, "error": "Input text is required."}, status=400
            )
            return
        if len(text) > self._MAX_TOOL_TEXT_CHARS:
            self._send_json(
                {
                    "success": False,
                    "error": f"Input text exceeds {self._MAX_TOOL_TEXT_CHARS:,} character cap.",
                },
                status=400,
            )
            return
        mode = str(body.get("mode", "hybrid") or "hybrid").strip().lower()
        tone = str(body.get("tone", "academic") or "academic").strip().lower()
        strength = str(body.get("strength", "balanced") or "balanced").strip().lower()
        protected_terms = self._parse_protected_terms(body.get("protected_terms"))
        voice_sample = str(body.get("voice_sample", "") or "")[:2000]
        use_probe = (os.environ.get("PAI_DISABLE_OLLAMA_PROBE", "") != "1") and bool(
            body.get("use_logprob_probe", True)
        )

        llm_cb = None
        secret_blocked_note = None
        if mode in ("hybrid", "auto"):
            mode = "hybrid"
            sec_findings = ingest.scan_secret_content(
                text, file_path="tools_humanize_input.txt"
            )
            if sec_findings:
                mode = "deterministic"
                secret_blocked_note = (
                    "Secret-like pattern detected in input; Hybrid cloud/LLM pass bypassed "
                    "and switched to local deterministic mode."
                )
            else:

                def llm_cb(sys_p, usr_p, temp=0.78):
                    return self._run_humanizer_llm(
                        sys_p, usr_p, temperature=float(temp)
                    )

        try:
            res = TextHumanizer.humanize(
                text=text,
                mode=mode,
                tone=tone,
                strength=strength,
                protected_terms=protected_terms,
                voice_sample=voice_sample,
                llm_callback=llm_cb,
                allow_ollama_probe=use_probe,
            )
            if secret_blocked_note:
                res["fallback_note"] = secret_blocked_note
            self._send_json(res)
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=500)

    def _handle_tools_grammar(self, body: dict[str, Any]) -> None:
        text = str(body.get("text", ""))
        if not text.strip():
            self._send_json(
                {"success": False, "error": "Input text is required."}, status=400
            )
            return
        if len(text) > self._MAX_TOOL_TEXT_CHARS:
            self._send_json(
                {
                    "success": False,
                    "error": f"Input text exceeds {self._MAX_TOOL_TEXT_CHARS:,} character cap.",
                },
                status=400,
            )
            return
        tone = str(body.get("tone", "standard") or "standard").strip().lower()
        use_llm = bool(body.get("use_llm", True))
        llm_cb = None
        if use_llm:
            sec_findings = ingest.scan_secret_content(
                text, file_path="tools_grammar_input.txt"
            )
            if not sec_findings:

                def llm_cb(sys_p, usr_p, temp=0.1):
                    return self._run_humanizer_llm(
                        sys_p, usr_p, temperature=float(temp)
                    )

        try:
            res = GrammarChecker.analyze(text=text, tone=tone, llm_callback=llm_cb)
            self._send_json(res)
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=500)

    def _handle_tools_plagiarism(self, body: dict[str, Any]) -> None:
        text = str(body.get("text", ""))
        if not text.strip():
            self._send_json(
                {"success": False, "error": "Input text is required."}, status=400
            )
            return
        if len(text) > self._MAX_TOOL_TEXT_CHARS:
            self._send_json(
                {
                    "success": False,
                    "error": f"Input text exceeds {self._MAX_TOOL_TEXT_CHARS:,} character cap.",
                },
                status=400,
            )
            return
        reference_text = str(body.get("reference_text", "") or "")[
            : self._MAX_TOOL_TEXT_CHARS
        ]
        allow_web = bool(body.get("allow_web", True))
        sec_findings = ingest.scan_secret_content(
            text, file_path="tools_plagiarism_input.txt"
        )

        web_results: list[dict[str, Any]] = []
        web_checked = False
        status_note = ""
        if sec_findings:
            status_note = "Secret-like pattern detected; live web plagiarism search bypassed for safety."
        elif allow_web and is_internet_enabled():
            queries = PlagiarismChecker.extract_search_queries(text, max_queries=3)
            for q in queries:
                try:
                    ok_w, _msg_w, res_w = search_web(q)
                    if ok_w and isinstance(res_w, list):
                        web_results.extend(res_w[:5])
                        web_checked = True
                except Exception:
                    _log.debug(
                        "PAIBridgeHandler._handle_tools_plagiarism (line 6308) suppressed exception",
                        exc_info=True,
                    )
            if not web_checked:
                status_note = "Live web search returned no snippets; checked local n-gram & paraphrase overlap."
        elif not is_internet_enabled():
            status_note = "Offline Mode active; checked local n-gram & paraphrase overlap (enable Internet for live web check)."

        try:
            res = PlagiarismChecker.check_originality(
                text=text,
                reference_text=reference_text,
                web_results=web_results,
                web_checked=web_checked,
                status_note=status_note or None,
            )
            self._send_json(res)
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=500)

    def _handle_tools_extract_file(self, body: dict[str, Any]) -> None:
        import base64

        fname = (
            str(body.get("name") or body.get("filename") or "document.txt").strip()
            or "document.txt"
        )
        ext = os.path.splitext(fname)[1].lower().lstrip(".")
        if ext in ("png", "jpg", "jpeg", "webp", "gif", "bmp"):
            self._send_json(
                {
                    "success": False,
                    "error": "Image files are not supported here. Upload PDF, DOCX, TXT, MD, or CSV.",
                },
                status=400,
            )
            return
        b64_data = str(body.get("base64") or body.get("data") or "")
        if b64_data:
            if "," in b64_data:
                b64_data = b64_data.split(",", 1)[1]
            if len(b64_data) > 14 * 1024 * 1024:
                self._send_json(
                    {"success": False, "error": "Uploaded file exceeds 10 MiB limit."},
                    status=400,
                )
                return
            try:
                raw_bytes = base64.b64decode(b64_data)
            except Exception as exc:
                self._send_json(
                    {"success": False, "error": f"Invalid base64 payload: {exc}"},
                    status=400,
                )
                return
        else:
            raw_bytes = str(body.get("content", "") or "").encode("utf-8")

        if not raw_bytes:
            self._send_json(
                {"success": False, "error": "Uploaded file is empty."}, status=400
            )
            return
        if len(raw_bytes) > 10 * 1024 * 1024:
            self._send_json(
                {"success": False, "error": "Uploaded file exceeds 10 MiB limit."},
                status=400,
            )
            return

        res = parse_uploaded_file_content(
            fname, raw_bytes, max_chars=self._MAX_TOOL_TEXT_CHARS
        )
        if not res.get("success") or not str(res.get("content", "")).strip():
            self._send_json(
                {
                    "success": False,
                    "error": res.get("error")
                    or f"Could not extract readable text from {fname}.",
                },
                status=400,
            )
            return
        extracted = str(res["content"]).strip()
        words = extracted.split()
        res["word_count"] = len(words)
        self._send_json(res)

    def _build_status_payload(
        self, *, allow_blocking_ollama_probe: bool = True
    ) -> dict[str, Any]:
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

    def _build_memory_status_payload(
        self, include_apps: bool = False
    ) -> dict[str, Any]:
        return _build_memory_status_payload_dict(
            include_apps=include_apps, use_broadcaster_cache=True
        )

    def _build_team_status_payload(
        self, run_id: str = "", task_id: str = ""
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
        if built_idle:
            raw_snap = _build_idle_office_state()
            snap = {k: v for k, v in raw_snap.items() if not str(k).startswith("_")}
        if not snap.get("tickets") or not (snap.get("tickets") or {}).get("tickets"):
            snap["tickets"] = _backlog_ticket_board.snapshot()
        if "org_chart" not in snap:
            snap["org_chart"] = _office_control.load_org_roster()
        if not built_idle or "office_control" not in snap:
            snap["office_control"] = _office_control.snapshot()
        return {"success": True, **snap}

    def _handle_status(self) -> None:
        self._send_json(self._build_status_payload())

    def _handle_events_stream(self, mode: str = "foreground") -> None:
        """Multiplexed SSE stream for health, memory, Virtual Office, Cowork, update, and chat job events.

        - foreground: emits an immediate snapshot event then pushes state transitions and
          change-only periodic health/memory updates.
        - background: skips snapshot and periodic telemetry; emits only lightweight terminal
          completion events (chat_job, cowork) for tray notifications.
        """
        acquired, cursor = _bridge_event_bus.acquire_client()
        if not acquired:
            self._send_json(
                {"success": False, "error": "Too many concurrent SSE event streams."},
                status=503,
            )
            return

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self._send_cors_headers()
            self.end_headers()
            self.close_connection = True

            is_background = mode == "background"
            last_health_json = ""
            last_memory_key: tuple[Any, ...] | None = None
            last_periodic_refresh = time.monotonic()

            if not is_background:
                health_payload = self._build_status_payload(
                    allow_blocking_ollama_probe=False
                )
                memory_payload = self._build_memory_status_payload(include_apps=False)
                office_payload = self._build_team_status_payload()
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
                frame = f"id: {cursor}\nevent: snapshot\ndata: {json.dumps(snapshot_payload, ensure_ascii=False)}\n\n".encode()
                self.wfile.write(frame)
                self.wfile.flush()
            else:
                self.wfile.write(b": background-ready\n\n")
                self.wfile.flush()

            keepalive_interval = (
                _SSE_BG_KEEPALIVE_SEC if is_background else _SSE_FG_KEEPALIVE_SEC
            )
            last_write_at = time.monotonic()
            while True:
                if _is_socket_closed(self.connection):
                    return

                batch, cursor, closed = _bridge_event_bus.wait_for_events(
                    after_seq=cursor,
                    timeout=_SSE_WAIT_SLICE_SEC,
                    background_only=is_background,
                )
                if closed:
                    return
                if _is_socket_closed(self.connection):
                    return

                wrote_any = False
                for seq, ev_type, ev_payload in batch:
                    ev_data = json.dumps(ev_payload, ensure_ascii=False)
                    frame = f"id: {seq}\nevent: {ev_type}\ndata: {ev_data}\n\n".encode()
                    self.wfile.write(frame)
                    self.wfile.flush()
                    wrote_any = True

                now = time.monotonic()
                if (
                    not is_background
                    and (now - last_periodic_refresh) >= _SSE_PERIODIC_REFRESH_SEC
                ):
                    last_periodic_refresh = now
                    health_payload = self._build_status_payload(
                        allow_blocking_ollama_probe=False
                    )
                    h_json = json.dumps(
                        health_payload, sort_keys=True, ensure_ascii=False
                    )
                    if h_json != last_health_json:
                        last_health_json = h_json
                        frame = (
                            f"id: {cursor}\nevent: health\ndata: {h_json}\n\n".encode()
                        )
                        self.wfile.write(frame)
                        self.wfile.flush()
                        wrote_any = True

                    memory_payload = self._build_memory_status_payload(
                        include_apps=False
                    )
                    m_key = _compute_memory_event_key(memory_payload)
                    if m_key != last_memory_key:
                        last_memory_key = m_key
                        m_json = json.dumps(memory_payload, ensure_ascii=False)
                        frame = (
                            f"id: {cursor}\nevent: memory\ndata: {m_json}\n\n".encode()
                        )
                        self.wfile.write(frame)
                        self.wfile.flush()
                        wrote_any = True

                if wrote_any:
                    last_write_at = time.monotonic()
                elif (now - last_write_at) >= keepalive_interval:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_write_at = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            _log.debug("_handle_events_stream client disconnected", exc_info=True)
            return
        finally:
            _bridge_event_bus.release_client()

    def _handle_get_models(self) -> None:
        local_models, ollama_online = get_all_installed_local_models()
        _prefetch_ollama_vision_capabilities(
            local_models, allow_ollama_probe=ollama_online
        )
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
            is_internet_enabled()
            and any(cm.get("supports_vision") for cm in cloud_models)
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
        self._send_json(
            {
                "ollama_online": ollama_online,
                "local_models": local_models,
                "cloud_models": cloud_models,
                "active_model": active_m,
                "vision_ready": vision_ready,
                "active_context_window": active_ctx,
            }
        )

    def _handle_get_cloud_config(self) -> None:
        cfg = load_cloud_config()
        configured_models = cfg.get("configured_models", [])
        providers = []
        try:
            from research.quota_engine import QuotaLedger

            ledger = QuotaLedger.get_instance()
        except Exception:
            try:
                from quota_engine import QuotaLedger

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
        self._send_json(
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

    def _collect_doctor_payload(
        self, query_params: dict[str, list[str]] | None = None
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

    def _handle_doctor(self, query_params: dict[str, list[str]] | None = None) -> None:
        self._send_json(self._collect_doctor_payload(query_params=query_params))

    def _redact_log_entry(
        self, entry: dict[str, Any], extra_secrets: list[str] | None = None
    ) -> dict[str, Any]:
        safe_entry = dict(entry)
        safe_entry["message"] = redact_diagnostics_text(
            str(entry.get("message", "")), extra_secrets=extra_secrets
        )
        safe_entry["source"] = redact_diagnostics_text(
            str(entry.get("source", "bridge-server")), extra_secrets=extra_secrets
        )
        return safe_entry

    def _handle_logs_query(self, query_params: dict[str, list[str]]) -> None:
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
                    safe_entry = self._redact_log_entry(
                        entry, extra_secrets=extra_secrets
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
                        self._redact_log_entry(entry, extra_secrets=extra_secrets)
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
        self._send_json(payload)

    def _handle_diagnostics_export(self) -> None:
        doctor_data = self._collect_doctor_payload()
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
        self._send_json(redacted)

    def _handle_logs_stream(self, query_params: dict[str, list[str]]) -> None:
        sub_q = _bridge_log_store.subscribe()
        if sub_q is None:
            self._send_json(
                {
                    "success": False,
                    "error": f"Too many concurrent log stream clients (max {_MAX_LOG_STREAM_CLIENTS})",
                },
                status=429,
            )
            return

        level = (query_params.get("level", [""])[0] or "").strip()
        norm_lvl = (
            _normalize_log_level(level) if level and level.upper() != "ALL" else ""
        )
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
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self._send_cors_headers()
            self.end_headers()
            self.close_connection = True

            last_sent_id = after_id
            if tail > 0:
                candidate_entries, _ = _bridge_log_store.query(
                    level=level,
                    limit=_LOG_RING_BUFFER_MAX,
                    after_id=after_id,
                )
                matched_initial: list[dict[str, Any]] = []
                for item in candidate_entries:
                    safe_item = self._redact_log_entry(
                        item, extra_secrets=extra_secrets
                    )
                    if _matches(safe_item):
                        matched_initial.append(safe_item)
                if len(matched_initial) > tail:
                    matched_initial = matched_initial[-tail:]
                for safe_item in matched_initial:
                    payload = f"data: {json.dumps(safe_item, ensure_ascii=False)}\n\n".encode()
                    self.wfile.write(payload)
                    last_sent_id = max(last_sent_id, int(safe_item.get("id", 0)))
                self.wfile.flush()
            else:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()

            last_keepalive = time.monotonic()
            while True:
                if getattr(self.server, "_BaseServer__shutdown_request", False):
                    break
                # Detect peer disconnect promptly without waiting for next keepalive
                try:
                    rlist, _, xlist = select.select(
                        [self.connection], [], [self.connection], 0
                    )
                    if xlist:
                        break
                    if rlist:
                        peek = self.connection.recv(1, socket.MSG_PEEK)
                        if not peek:
                            break
                except OSError:
                    break
                try:
                    entry = sub_q.get(timeout=0.25)
                except queue.Empty:
                    now_m = time.monotonic()
                    if now_m - last_keepalive >= 15.0:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_keepalive = now_m
                    continue
                eid = int(entry.get("id", 0))
                if eid <= last_sent_id:
                    continue
                live_secrets = _collect_known_runtime_secrets()
                safe_entry = self._redact_log_entry(entry, extra_secrets=live_secrets)
                if not _matches(safe_entry):
                    continue
                payload = (
                    f"data: {json.dumps(safe_entry, ensure_ascii=False)}\n\n".encode()
                )
                self.wfile.write(payload)
                self.wfile.flush()
                last_sent_id = eid
                last_keepalive = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            _bridge_log_store.unsubscribe(sub_q)

    def _handle_diagnostics_bundle(
        self, query_params: dict[str, list[str]] | None = None
    ) -> None:
        extra_secrets = _collect_known_runtime_secrets()
        fmt = ((query_params or {}).get("format", [""])[0] or "").strip().lower()

        try:
            doctor_data = redact_diagnostics_value(
                self._collect_doctor_payload(), extra_secrets=extra_secrets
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
                self._redact_log_entry(entry, extra_secrets=extra_secrets)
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
            body = json.dumps(json_payload, indent=2, ensure_ascii=False).encode(
                "utf-8"
            )
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(body)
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
            zf.writestr(
                "metadata.json", json.dumps(metadata, indent=2, ensure_ascii=False)
            )

        zip_bytes = buf.getvalue()
        fname = f"hugur-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.send_header("Cache-Control", "no-store")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(zip_bytes)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _handle_projects_list(self) -> None:
        data = load_projects_data()
        for p in data.get("projects", []):
            pth = Path(p.get("path", ""))
            p["exists"] = pth.is_dir()
            p["file_count"] = 0
            if p["exists"]:
                try:
                    count = 0
                    for entry in os.scandir(pth):
                        if entry.name not in {
                            ".git",
                            "node_modules",
                            ".venv",
                            "venv",
                            "__pycache__",
                        }:
                            count += 1
                            if count >= 100:
                                break
                    p["file_count"] = count
                except Exception:
                    p["file_count"] = 0
            else:
                p["file_count"] = 0
        data["success"] = True
        self._send_json(data)

    def _handle_project_save(self, body: dict[str, Any]) -> None:
        name = body.get("name", "").strip()
        path_str = body.get("path", "").strip()
        desc = body.get("description", "").strip()
        if not name or not path_str:
            self._send_json(
                {"error": "Project name and folder path are required."}, status=400
            )
            return

        folder = Path(os.path.expanduser(path_str)).resolve()
        folder.mkdir(parents=True, exist_ok=True)

        data = load_projects_data()
        projects = data.get("projects", [])
        target_norm = os.path.normcase(os.path.normpath(str(folder)))
        existing = next(
            (
                p
                for p in projects
                if p.get("name", "").strip().lower() == name.lower()
                or os.path.normcase(os.path.normpath(p.get("path", ""))) == target_norm
            ),
            None,
        )
        item = {
            "name": name,
            "path": str(folder),
            "description": desc,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if existing:
            existing.update(item)
        else:
            item["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            projects.append(item)

        data["projects"] = projects
        data["active_project"] = str(folder)
        save_projects_data(data)
        self._send_json(
            {"success": True, "project": item, "active_project": str(folder)}
        )

    def _handle_project_set_active(self, body: dict[str, Any]) -> None:
        target = str(body.get("path") or body.get("name") or "").strip()
        data = load_projects_data()
        matched_path = ""
        if target:
            target_norm = os.path.normcase(os.path.normpath(target))
            try:
                target_resolved = Path(os.path.expanduser(target)).resolve()
            except (OSError, ValueError):
                target_resolved = None
            for p in data.get("projects", []):
                if not isinstance(p, dict):
                    continue
                proj_path = str(p.get("path") or "").strip()
                p_norm = (
                    os.path.normcase(os.path.normpath(proj_path)) if proj_path else ""
                )
                try:
                    p_resolved = (
                        Path(os.path.expanduser(proj_path)).resolve()
                        if proj_path
                        else None
                    )
                except (OSError, ValueError):
                    p_resolved = None
                if (
                    (p_norm and p_norm == target_norm)
                    or str(p.get("name") or "").strip().lower() == target.lower()
                    or (
                        target_resolved is not None
                        and p_resolved is not None
                        and p_resolved == target_resolved
                    )
                ):
                    matched_path = proj_path
                    break

            candidate_to_verify = matched_path or target
            resolved = self._resolve_workspace_or_send_error(
                candidate_to_verify, require_existing_dir=True
            )
            if resolved is None:
                return
            matched_path = str(resolved)
        data["active_project"] = matched_path
        save_projects_data(data)
        self._send_json({"success": True, "active_project": matched_path})

    def _handle_project_delete(self, body: dict[str, Any]) -> None:
        target = (body.get("path") or body.get("name") or "").strip()
        target_norm = os.path.normcase(os.path.normpath(target)) if target else ""
        data = load_projects_data()
        data["projects"] = [
            proj
            for proj in data.get("projects", [])
            if proj.get("name", "").strip().lower() != target.lower()
            and os.path.normcase(os.path.normpath(proj.get("path", ""))) != target_norm
        ]
        if data.get("active_project", "") and (
            data.get("active_project", "").strip().lower() == target.lower()
            or os.path.normcase(os.path.normpath(data.get("active_project", "")))
            == target_norm
        ):
            data["active_project"] = ""
        save_projects_data(data)
        self._send_json({"success": True, "deleted": target})

    def _handle_project_files(self, query_params: dict[str, list[str]]) -> None:
        p_str = query_params.get("path", [""])[0].strip()
        if not p_str:
            data = load_projects_data()
            act = str(data.get("active_project") or "").strip()
            if act:
                act_norm = os.path.normcase(os.path.normpath(act))
                try:
                    act_resolved = Path(os.path.expanduser(act)).resolve()
                except (OSError, ValueError):
                    act_resolved = None
                for p in data.get("projects", []):
                    if not isinstance(p, dict):
                        continue
                    proj_name = str(p.get("name") or "").strip()
                    proj_path = str(p.get("path") or "").strip()
                    if not proj_path:
                        continue
                    proj_norm = os.path.normcase(os.path.normpath(proj_path))
                    try:
                        proj_resolved = Path(os.path.expanduser(proj_path)).resolve()
                    except (OSError, ValueError):
                        proj_resolved = None
                    if (
                        proj_name.lower() == act.lower()
                        or proj_norm == act_norm
                        or (
                            act_resolved is not None
                            and proj_resolved is not None
                            and proj_resolved == act_resolved
                        )
                    ):
                        p_str = proj_path
                        break

        if not p_str:
            self._send_json({"files": [], "error": "Folder not found"}, status=404)
            return

        base = self._resolve_workspace_or_send_error(
            p_str,
            require_existing_dir=True,
            default_error="Workspace access denied",
            include_success=False,
            error_extra={"files": []},
        )
        if base is None:
            return

        try:
            from research import ingest
        except ImportError:
            import ingest
        files = []
        max_files = 350
        excluded_dirs = {
            ".git",
            "node_modules",
            "__pycache__",
            ".venv",
            "venv",
            "env",
            "dist",
            "build",
            "target",
            ".pai",
            ".idea",
            ".vscode",
            "bin",
            "obj",
            "pkg",
            ".next",
            "coverage",
            ".pytest_cache",
            ".cargo",
            "debug",
            "release",
            ".gemini",
        }
        binary_exts = {
            ".exe",
            ".dll",
            ".so",
            ".dylib",
            ".bin",
            ".iso",
            ".img",
            ".zip",
            ".tar",
            ".gz",
            ".7z",
            ".rar",
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".ico",
            ".webp",
            ".mp3",
            ".mp4",
            ".wav",
            ".avi",
            ".pdf",
            ".docx",
            ".xlsx",
            ".pptx",
            ".pyc",
            ".pyd",
            ".wasm",
            ".pdb",
            ".obj",
            ".o",
            ".a",
            ".lib",
            ".class",
            ".jar",
        }

        try:
            for root, dirs, fnames in os.walk(base, followlinks=False):
                # Filter out heavy/build, dot, and symlink/reparse directories in place
                safe_dirs = []
                for d in dirs:
                    if d.lower() in excluded_dirs or d.startswith("."):
                        continue
                    d_path = Path(root) / d
                    if ingest._is_symlink_or_reparse(str(d_path)):
                        continue
                    safe_dirs.append(d)
                dirs[:] = safe_dirs
                for fname in sorted(fnames):
                    f_path = Path(root) / fname
                    if ingest._is_symlink_or_reparse(
                        str(f_path)
                    ) or ingest.is_secret_file(str(f_path)):
                        continue
                    ext = f_path.suffix.lower()
                    if ext in binary_exts:
                        continue
                    try:
                        if ingest._is_symlink_or_reparse(str(f_path)):
                            continue
                        f_res = f_path.resolve()
                        if not workspace_guard.is_path_within_root(f_res, base):
                            continue
                        rel = f_res.relative_to(base).as_posix()
                        if ingest.is_secret_file(rel) or ingest.is_secret_file(fname):
                            continue
                        stat = f_res.stat()
                        # Skip huge files (> 1.5MB) to prevent browser editor crashes
                        if stat.st_size > 1536 * 1024:
                            continue
                        files.append(
                            {
                                "name": fname,
                                "relative_path": rel,
                                "size": stat.st_size,
                                "modified": time.strftime(
                                    "%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)
                                ),
                                "ext": ext,
                            }
                        )
                        if len(files) >= max_files:
                            break
                    except Exception:
                        _log.debug(
                            "PAIBridgeHandler._handle_project_files suppressed exception",
                            exc_info=True,
                        )
                if len(files) >= max_files:
                    break
        except Exception:
            _log.debug(
                "PAIBridgeHandler._handle_project_files walk exception", exc_info=True
            )

        self._send_json(
            {"success": True, "path": str(base), "files": files, "count": len(files)}
        )

    def _handle_project_file_content(self, query_params: dict[str, list[str]]) -> None:
        p_str = query_params.get("path", [""])[0].strip()
        f_str = query_params.get("file", [""])[0].strip()
        if not p_str or not f_str:
            self._send_json({"error": "Path and file parameters required"}, status=400)
            return

        base, target, ws_status, ws_err = workspace_guard.resolve_workspace_file(
            p_str,
            f_str,
            load_projects_fn=load_projects_data,
            connected_folders_mgr=_connected_folders_mgr,
            must_exist=True,
        )
        if target is None:
            self._send_json({"error": ws_err or "File access denied"}, status=ws_status)
            return
        try:
            from research import ingest
        except ImportError:
            import ingest

        # Safeguard: prevent loading files > 1.5 MB into the in-app textarea
        try:
            stat = target.stat()
            if stat.st_size > 1536 * 1024:
                size_mb = round(stat.st_size / (1024 * 1024), 2)
                self._send_json(
                    {
                        "error": f"File is too large ({size_mb} MB) for in-app editor. Maximum supported size is 1.5 MB."
                    },
                    status=400,
                )
                return

            # Check if file is binary by inspecting first 4KB for null bytes
            with open(target, "rb") as bf:
                chunk = bf.read(4096)
                if b"\x00" in chunk:
                    self._send_json(
                        {
                            "error": "Binary file detected. This file cannot be opened in the text editor."
                        },
                        status=400,
                    )
                    return

            content = target.read_text(encoding="utf-8", errors="replace")
            sec = ingest.scan_secret_content(content, file_path=f_str)
            if sec is not None:
                self._send_json(
                    {"error": f"Access denied: embedded secret detected ({sec})"},
                    status=403,
                )
                return
            self._send_json({"success": True, "file": f_str, "content": content})
        except Exception:
            _log.debug(
                "PAIBridgeHandler._handle_project_file_content failed", exc_info=True
            )
            self._send_json({"error": "Failed to read file."}, status=500)

    def _handle_project_file_save(self, body: dict[str, Any]) -> None:
        p_str = str(body.get("path") or "").strip()
        f_str = str(body.get("file") or "").strip()
        content = body.get("content", "")
        if not isinstance(content, str):
            self._send_json({"error": "File content must be a string."}, status=400)
            return
        if not p_str or not f_str:
            self._send_json({"error": "Path and file are required."}, status=400)
            return

        base, target, ws_status, ws_err = workspace_guard.resolve_workspace_file(
            p_str,
            f_str,
            load_projects_fn=load_projects_data,
            connected_folders_mgr=_connected_folders_mgr,
            must_exist=False,
        )
        if target is None:
            self._send_json({"error": ws_err or "File save denied."}, status=ws_status)
            return

        try:
            from research import ast_guard, ingest
        except ImportError:
            import ast_guard
            import ingest
        if target.suffix.lower() == ".py":
            rep = ast_guard.check_source(content)
            if not rep.ok:
                err_detail = rep.violations[0] if rep.violations else "ast check failed"
                self._send_json(
                    {"error": f"ast_guard rejected Python source: {err_detail}"},
                    status=400,
                )
                return
        sec = ingest.scan_secret_content(content, file_path=f_str)
        if sec is not None:
            self._send_json(
                {"error": f"File save rejected: embedded secret detected ({sec})"},
                status=403,
            )
            return

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self._send_json({"success": True, "file": f_str, "size": len(content)})
        except Exception:
            _log.debug(
                "PAIBridgeHandler._handle_project_file_save failed", exc_info=True
            )
            self._send_json({"error": "Failed to save file."}, status=500)

    def _handle_team_roster(self) -> None:
        try:
            from research.multi_agent import TeamRoleModelRegistry
        except ImportError:
            from multi_agent import TeamRoleModelRegistry
        reg = TeamRoleModelRegistry()
        reg.load_saved_config()
        local_models, _ = get_all_installed_local_models()
        model_names = [m["name"] for m in local_models]
        org_roster = _office_control.load_org_roster()
        roster = []
        seen_roles = set()
        for role, title in reg.ROLE_TITLES.items():
            seen_roles.add(role)
            org_meta = org_roster.get(role, {})
            curr_model = reg.role_models.get(role, "")
            prefs = reg.ROLE_PREFERENCES.get(role, [])
            icon = reg.ROLE_ICONS.get(role, "")
            desc = {
                "project_manager": "Analyzes goals, creates WBS sprint plans, and coordinates team deliverables.",
                "explorer": "Scouts codebase using read-only regex/glob search, extracting symbol definitions and file:line citations.",
                "planner": "Designs architectural boundaries, component interfaces, and identifies critical implementation files.",
                "senior_developer": "Designs architecture, core logic, 3D/canvas math, algorithms, and code synthesis.",
                "specialist_developer": "Synthesizes UI components, canvas textures, shaders, and Web Audio synthesizers.",
                "qa_engineer": "Audits generated code for syntax errors, control mapping, safety, and playability.",
                "debugger": "Scientific runtime hypothesis testing (H1-H5), NDJSON log verification, and auto-cleanup.",
            }.get(role, "")
            roster.append(
                {
                    "role": role,
                    "title": str(org_meta.get("title") or title),
                    "badge": str(org_meta.get("badge") or ""),
                    "icon": icon,
                    "current_model": curr_model,
                    "preferred_models": prefs,
                    "description": desc,
                    "reports_to": org_meta.get("reports_to"),
                    "charter": str(org_meta.get("charter") or ""),
                    "desired_skills": list(org_meta.get("desired_skills") or []),
                    "lifecycle_state": str(org_meta.get("lifecycle_state") or "active"),
                    "custom": False,
                }
            )
        for role, org_meta in org_roster.items():
            if role in seen_roles:
                continue
            roster.append(
                {
                    "role": role,
                    "title": str(
                        org_meta.get("title") or role.replace("_", " ").title()
                    ),
                    "badge": str(org_meta.get("badge") or "Specialist"),
                    "icon": "✨",
                    "current_model": reg.role_models.get("specialist_developer", ""),
                    "preferred_models": reg.ROLE_PREFERENCES.get(
                        "specialist_developer", []
                    ),
                    "description": str(
                        org_meta.get("charter")
                        or "Custom hired specialist on org roster."
                    ),
                    "reports_to": org_meta.get("reports_to") or "project_manager",
                    "charter": str(org_meta.get("charter") or ""),
                    "desired_skills": list(org_meta.get("desired_skills") or []),
                    "lifecycle_state": str(org_meta.get("lifecycle_state") or "active"),
                    "custom": True,
                }
            )
        self._send_json(
            {
                "success": True,
                "roster": roster,
                "org_chart": org_roster,
                "available_models": model_names,
            }
        )

    def _handle_team_assign(self, body: dict[str, Any]) -> None:
        role = body.get("role", "").strip()
        model = body.get("model", "").strip()
        if not role or not model:
            self._send_json({"error": "Role and model name required."}, status=400)
            return
        try:
            from research.multi_agent import TeamRoleModelRegistry
        except ImportError:
            from multi_agent import TeamRoleModelRegistry
        reg = TeamRoleModelRegistry()
        ok, msg = reg.set_role_model(role, model, persist=True)
        self._send_json({"success": ok, "message": msg, "role": role, "model": model})

    def _handle_team_status(
        self, query_params: dict[str, list[str]] | None = None
    ) -> None:
        qp = query_params or {}
        run_id = (qp.get("run_id", [""])[0] or "").strip()
        task_id = (qp.get("task_id", [""])[0] or "").strip()
        self._send_json(self._build_team_status_payload(run_id=run_id, task_id=task_id))

    def _handle_team_office_control(
        self, query_params: dict[str, list[str]] | None = None
    ) -> None:
        qp = query_params or {}
        proj_q = (qp.get("project_dir", [""])[0] or "").strip()
        ws = Path(proj_q).resolve() if proj_q and Path(proj_q).is_dir() else None
        ctrl = _office_control.snapshot()
        skills_list = []
        try:
            skills_list = [
                {
                    "id": s.get("id") or s.get("name"),
                    "name": s.get("name") or s.get("id"),
                    "category": s.get("category", "Built-in"),
                }
                for s in (SKILLS_CATALOG or [])
                if isinstance(s, dict)
            ]
        except Exception:
            skills_list = []
        b_cfg = ctrl.get("budget_config") or {}
        budget_snap = BudgetPolicy(
            calls_limit=int(b_cfg.get("calls_limit", 28)),
            token_budget=int(b_cfg.get("token_budget", 120_000)),
        ).snapshot()
        self._send_json(
            {
                "success": True,
                "org_chart": ctrl.get("org_chart", {}),
                "budget": budget_snap,
                "budget_config": b_cfg,
                "tickets": _backlog_ticket_board.snapshot(),
                "routines": ctrl.get("routines", []),
                "para_memory": ctrl.get("para", {}),
                "available_skills": skills_list,
                "workspace_mtime": _office_control.compute_workspace_mtime(ws)
                if ws
                else 0.0,
            }
        )

    def _handle_team_ticket(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "JSON object required."}, status=400
            )
            return
        action = str(body.get("action") or "create").strip().lower()
        ticket_id = str(body.get("ticket_id") or "").strip().upper()
        if action == "create":
            title = str(body.get("title") or "").strip()
            if not title:
                self._send_json(
                    {"success": False, "error": "Ticket title is required."}, status=400
                )
                return
            tk = _backlog_ticket_board.create_ticket(
                title=title,
                assignee_role=str(
                    body.get("assignee_role") or "senior_developer"
                ).strip(),
                description=str(body.get("description") or "").strip(),
                priority=str(body.get("priority") or "medium").strip().lower(),
                parent_id=str(body.get("parent_id") or "").strip() or None,
                blocked_by=body.get("blocked_by")
                if isinstance(body.get("blocked_by"), list)
                else None,
            )
            self._send_json(
                {
                    "success": True,
                    "ticket": tk.to_dict(),
                    "tickets": _backlog_ticket_board.snapshot(),
                }
            )
            return
        if not ticket_id:
            self._send_json(
                {"success": False, "error": "ticket_id is required."}, status=400
            )
            return
        if action == "checkout":
            owner = str(body.get("agent_role") or body.get("owner") or "").strip()
            if not owner:
                self._send_json(
                    {"success": False, "error": "agent_role is required for checkout."},
                    status=400,
                )
                return
            ok, code, msg = _backlog_ticket_board.checkout_ticket(
                ticket_id, agent_role=owner, run_id=str(body.get("run_id") or "manual")
            )
            self._send_json(
                {
                    "success": ok,
                    "status_code": code,
                    "message": msg,
                    "tickets": _backlog_ticket_board.snapshot(),
                },
                status=200 if ok else code,
            )
            return
        if action == "update":
            ok, woken, msg = _backlog_ticket_board.update_ticket(
                ticket_id,
                status=body.get("status"),
                comment=str(body.get("comment") or ""),
                author_role=str(body.get("author_role") or "board"),
                artifacts=body.get("artifacts")
                if isinstance(body.get("artifacts"), list)
                else None,
                release_checkout=bool(body.get("release_checkout", True)),
            )
            self._send_json(
                {
                    "success": ok,
                    "woken_ids": woken,
                    "message": msg,
                    "tickets": _backlog_ticket_board.snapshot(),
                },
                status=200 if ok else 400,
            )
            return
        if action == "add_blocker":
            blocker_id = str(body.get("blocker_id") or "").strip().upper()
            ok, msg = _backlog_ticket_board.add_blocker(ticket_id, blocker_id)
            self._send_json(
                {
                    "success": ok,
                    "message": msg,
                    "tickets": _backlog_ticket_board.snapshot(),
                },
                status=200 if ok else 400,
            )
            return
        self._send_json(
            {"success": False, "error": f"Unknown ticket action: {action}"}, status=400
        )

    def _handle_team_hire(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "JSON object required."}, status=400
            )
            return
        action = str(body.get("action") or "hire").strip().lower()
        role = str(body.get("role") or "").strip()
        if not role:
            self._send_json(
                {"success": False, "error": "role identifier is required."}, status=400
            )
            return
        if action in ("pause", "resume"):
            state = "paused" if action == "pause" else "ready"
            res = _office_control.set_agent_lifecycle(role, state)
            if not res.get("success"):
                self._send_json(
                    {
                        "success": False,
                        "error": res.get("error", "Lifecycle update failed."),
                    },
                    status=400,
                )
                return
            entry = res.get("agent") or {}
            with _TEAM_RUNS_LOCK:
                latest_team_id = runtime_state.team_latest_run_id
                if latest_team_id and latest_team_id in _TEAM_RUNS:
                    r_map = _TEAM_RUNS[latest_team_id].get("roles") or {}
                    if entry.get("role") in r_map:
                        r_map[entry["role"]]["lifecycle_state"] = state
                        if state == "paused":
                            r_map[entry["role"]]["status"] = "PAUSED"
                        elif r_map[entry["role"]].get("status") == "PAUSED":
                            r_map[entry["role"]]["status"] = "WAITING"
        elif action in ("hire", "update"):
            res = _office_control.hire_or_update_agent(
                role=role,
                title=str(body.get("title") or "").strip(),
                charter=str(body.get("charter") or "").strip(),
                reports_to=body.get("reports_to", "project_manager"),
                desired_skills=body.get("desired_skills")
                if isinstance(body.get("desired_skills"), list)
                else None,
                lifecycle_state=body.get("lifecycle_state"),
            )
            if not res.get("success"):
                self._send_json(
                    {"success": False, "error": res.get("error", "Hire failed.")},
                    status=400,
                )
                return
            entry = res.get("agent") or {}
        elif action == "remove":
            role_slug = role.strip().lower()
            roster_snap = _office_control.load_org_roster()
            roster_entry = roster_snap.get(role_slug) or {}
            role_is_working = False
            with _TEAM_RUNS_LOCK:
                for run_snap in _TEAM_RUNS.values():
                    if str(run_snap.get("status") or "").upper() != "RUNNING":
                        continue
                    r_map = run_snap.get("roles") or {}
                    r_state = r_map.get(role_slug)
                    is_paused = (
                        isinstance(r_state, dict)
                        and (
                            r_state.get("lifecycle_state") == "paused"
                            or str(r_state.get("status") or "").upper() == "PAUSED"
                        )
                    ) or roster_entry.get("lifecycle_state") == "paused"
                    if is_paused:
                        continue
                    if (
                        isinstance(r_state, dict)
                        and str(r_state.get("status") or "").upper() == "WORKING"
                    ) or run_snap.get("active_role") == role_slug:
                        role_is_working = True
                        break
            if role_is_working:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Role '{role_slug}' is currently working. Pause the desk before removing it.",
                    },
                    status=409,
                )
                return
            res = _remove_office_agent(_office_control, role_slug)
            if not res.get("success"):
                self._send_json(
                    {"success": False, "error": res.get("error", "Remove failed.")},
                    status=400,
                )
                return
            entry = res.get("agent") or {}
            with _TEAM_RUNS_LOCK:
                latest_team_id = runtime_state.team_latest_run_id
                if latest_team_id and latest_team_id in _TEAM_RUNS:
                    latest_run = _TEAM_RUNS[latest_team_id]
                    r_map = latest_run.get("roles")
                    if isinstance(r_map, dict):
                        r_map.pop(role_slug, None)
                        for other_state in r_map.values():
                            if (
                                isinstance(other_state, dict)
                                and other_state.get("reports_to") == role_slug
                            ):
                                other_state["reports_to"] = "project_manager"
                    latest_org = latest_run.get("org_chart")
                    if isinstance(latest_org, dict):
                        latest_org.pop(role_slug, None)
                        for other_cfg in latest_org.values():
                            if (
                                isinstance(other_cfg, dict)
                                and other_cfg.get("reports_to") == role_slug
                            ):
                                other_cfg["reports_to"] = "project_manager"
                    if latest_run.get("active_role") == role_slug:
                        latest_run["active_role"] = "project_manager"
        else:
            self._send_json(
                {"success": False, "error": f"Unknown hire action: {action}"},
                status=400,
            )
            return
        self._send_json(
            {
                "success": True,
                "agent": entry,
                "org_chart": _office_control.load_org_roster(),
            }
        )

    def _handle_team_budget(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "JSON object required."}, status=400
            )
            return
        calls_lim = body.get("calls_limit")
        token_bud = body.get("token_budget")
        try:
            saved = _office_control.save_budget_config(
                calls_limit=int(calls_lim) if calls_lim is not None else None,
                token_budget=int(token_bud) if token_bud is not None else None,
            )
            policy = BudgetPolicy(
                calls_limit=int(saved["calls_limit"]),
                token_budget=int(saved["token_budget"]),
            )
            self._send_json(
                {"success": True, "budget_config": saved, "budget": policy.snapshot()}
            )
        except (TypeError, ValueError) as exc:
            self._send_json(
                {"success": False, "error": f"Invalid budget values: {exc}"}, status=400
            )

    def _handle_team_routine(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "JSON object required."}, status=400
            )
            return
        action = str(body.get("action") or "create").strip().lower()
        if action == "create":
            title = str(body.get("title") or "").strip()
            if not title:
                self._send_json(
                    {"success": False, "error": "Routine title is required."},
                    status=400,
                )
                return
            prompt = str(body.get("prompt") or title).strip()
            res = _office_control.create_routine(
                title=title,
                prompt=prompt,
                assignee_role=str(body.get("assignee_role") or "qa_engineer").strip(),
                action=str(body.get("routine_action") or "sprint").strip(),
                cadence=str(body.get("cadence") or "daily").strip(),
                activity_gated=bool(
                    body.get(
                        "activity_gated", body.get("require_workspace_activity", True)
                    )
                ),
            )
            self._send_json(res, status=200 if res.get("success") else 400)
            return
        rid = str(body.get("routine_id") or "").strip()
        if not rid:
            self._send_json(
                {"success": False, "error": "routine_id is required."}, status=400
            )
            return
        if action == "toggle":
            res = _office_control.toggle_routine(rid, status=body.get("status"))
            self._send_json(res, status=200 if res.get("success") else 404)
            return
        if action == "trigger_check":
            ws_str = str(body.get("project_dir") or "").strip()
            ws: Path | None = Path(ws_str) if ws_str else None
            res = _office_control.check_and_mark_routine_due(
                rid, workspace_dir=ws, force=bool(body.get("force", False))
            )
            ok_rt = res.get("routine") is not None
            self._send_json(
                {"success": ok_rt, **res, "routines": _office_control.load_routines()},
                status=200 if ok_rt else 404,
            )
            return
        self._send_json(
            {"success": False, "error": f"Unknown routine action: {action}"}, status=400
        )

    @staticmethod
    def _para_is_automatic(body: dict[str, Any]) -> bool:
        if bool(body.get("automatic", False)):
            return True
        src = str(body.get("source") or "").strip().lower()
        return src in ("auto", "agent", "system")

    @staticmethod
    def _para_safe_slug(raw: str) -> str:
        text = str(raw or "").strip()
        if not text or ".." in text or "/" in text or "\\" in text:
            return ""
        return re.sub(r"[^a-z0-9_\-]+", "-", text.lower()).strip("-")

    @staticmethod
    def _para_sanitize_content(content: str) -> tuple[bool, str, str]:
        _ocp: Any = None
        try:
            from research import office_control_plane as _ocp
        except Exception:
            try:
                import office_control_plane as _ocp  # type: ignore[no-redef]
            except Exception:
                _ocp = None
        if _ocp is not None and hasattr(_ocp, "_sanitize_durable_text"):
            return _ocp._sanitize_durable_text(content, max_len=2400)
        return False, "", "Team Memory sanitizer is unavailable."

    @staticmethod
    def _para_list_entries(para: Any) -> list[dict[str, Any]]:
        """Return a flat normalized list of Team (PARA) memory entries."""
        para.ensure_structure()
        entries: list[dict[str, Any]] = []
        for cat in ("projects", "areas", "resources", "archives"):
            cdir = para.life_dir / cat
            if not cdir.is_dir():
                continue
            for ent in sorted(
                cdir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True
            ):
                if not ent.is_dir() or ent.is_symlink():
                    continue
                facts_path = ent / "facts.json"
                summary_path = ent / "summary.md"
                text = ""
                updated_at = int(ent.stat().st_mtime)
                if facts_path.is_file():
                    try:
                        facts = json.loads(facts_path.read_text(encoding="utf-8"))
                        if isinstance(facts, list) and facts:
                            texts = [
                                str(item.get("text") or "").strip()
                                for item in facts
                                if isinstance(item, dict)
                                and str(item.get("text") or "").strip()
                            ]
                            text = "\n".join(texts[-4:])
                    except Exception:
                        text = ""
                if not text and summary_path.is_file():
                    raw_lines = [
                        ln.lstrip("- ").strip()
                        for ln in summary_path.read_text(encoding="utf-8").splitlines()
                        if ln.strip() and not ln.strip().startswith("#")
                    ]
                    text = "\n".join(raw_lines)
                entries.append(
                    {
                        "scope": "team",
                        "category": cat,
                        "key": ent.name,
                        "content": text.strip(),
                        "updated_at": updated_at,
                    }
                )
        if para.tacit_file.is_file():
            raw_tacit = para.tacit_file.read_text(encoding="utf-8").splitlines()
            t_idx = 0
            for ln in raw_tacit:
                stripped = ln.strip()
                if not stripped.startswith("- "):
                    continue
                t_idx += 1
                body_txt = stripped[2:].strip()
                key_name = f"rule-{t_idx}"
                content_txt = body_txt
                # Parse optional [stamp] (author) [key] content or key: content
                m = re.match(
                    r"^(?:\[[^\]]+\]\s*)?(?:\([^)]+\)\s*)?(?:\[([a-z0-9_\-]+)\]\s+)?(.*)$",
                    body_txt,
                    flags=re.IGNORECASE,
                )
                if m:
                    if m.group(1):
                        key_name = m.group(1).strip().lower()
                    content_txt = (m.group(2) or "").strip() or body_txt
                entries.append(
                    {
                        "scope": "team",
                        "category": "tacit",
                        "key": key_name,
                        "content": content_txt,
                        "raw_line": stripped,
                        "index": t_idx - 1,
                        "updated_at": int(para.tacit_file.stat().st_mtime),
                    }
                )
        if para.daily_dir.is_dir():
            for df in sorted(para.daily_dir.glob("*.md"), reverse=True):
                if df.is_symlink():
                    continue
                raw_lines = [
                    ln.lstrip("- ").strip()
                    for ln in df.read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                ]
                entries.append(
                    {
                        "scope": "team",
                        "category": "daily",
                        "key": df.stem,
                        "content": "\n".join(raw_lines).strip(),
                        "updated_at": int(df.stat().st_mtime),
                    }
                )
        return entries

    def _para_write_entity(
        self,
        para: Any,
        category: str,
        slug: str,
        content: str,
        author_role: str = "user",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        para.ensure_structure()
        life_root = para.life_dir.resolve()
        entity_dir = (para.life_dir / category / slug).resolve()
        if not entity_dir.is_relative_to(life_root) or entity_dir == life_root:
            return {"success": False, "error": "Blocked unsafe PARA entity path."}
        if entity_dir.exists() and entity_dir.is_symlink():
            return {"success": False, "error": "Blocked symlink PARA entity path."}
        entity_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        facts_path = entity_dir / "facts.json"
        summary_path = entity_dir / "summary.md"
        facts: list[dict[str, Any]] = []
        if not overwrite and facts_path.is_file():
            try:
                loaded = json.loads(facts_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    facts = loaded
            except Exception:
                facts = []
        facts.append(
            {
                "id": f"fact_{len(facts) + 1}",
                "status": "active",
                "author": author_role,
                "timestamp": stamp,
                "text": content,
            }
        )
        facts = facts[-30:]
        facts_path.write_text(json.dumps(facts, indent=2), encoding="utf-8")
        summary_lines = [f"# {slug.replace('-', ' ').title()} ({category})", ""]
        for item in facts[-8:]:
            summary_lines.append(
                f"- [{item.get('timestamp', '')}] ({item.get('author', 'team')}) {item.get('text', '')}"
            )
        summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
        return {
            "success": True,
            "category": category,
            "slug": slug,
            "path": str(summary_path),
        }

    def _para_delete_entry(
        self,
        para: Any,
        category: str,
        name: str,
        raw_line: str = "",
    ) -> tuple[bool, int, str]:
        para.ensure_structure()
        cat = str(category or "").strip().lower()
        if cat in ("projects", "areas", "resources", "archives"):
            slug = self._para_safe_slug(name)
            if not slug:
                return False, 400, "Invalid Team Memory key."
            life_root = para.life_dir.resolve()
            cat_root = (para.life_dir / cat).resolve()
            entity_dir = (para.life_dir / cat / slug).resolve()
            if (
                not entity_dir.is_relative_to(cat_root)
                or entity_dir == cat_root
                or not entity_dir.is_relative_to(life_root)
            ):
                return False, 400, "Blocked unsafe PARA entity path."
            if entity_dir.is_symlink():
                return False, 400, "Blocked symlink PARA entity path."
            if not entity_dir.is_dir():
                return False, 404, f"Team Memory entry '{slug}' not found in {cat}."
            shutil.rmtree(entity_dir)
            return True, 200, ""

        if cat == "daily":
            slug = self._para_safe_slug(name)
            if not slug:
                return False, 400, "Invalid daily note key."
            daily_root = para.daily_dir.resolve()
            target = (para.daily_dir / f"{slug}.md").resolve()
            if not target.is_relative_to(daily_root) or target == daily_root:
                return False, 400, "Blocked unsafe PARA daily path."
            if target.is_symlink():
                return False, 400, "Blocked symlink PARA daily path."
            if not target.is_file():
                return False, 404, f"Daily Team Memory '{slug}' not found."
            target.unlink()
            return True, 200, ""

        if cat == "tacit":
            if not para.tacit_file.is_file():
                return False, 404, "Tacit Team Memory file not found."
            lines = para.tacit_file.read_text(encoding="utf-8").splitlines()
            target_slug = self._para_safe_slug(name)
            removed = False
            new_lines: list[str] = []
            t_idx = 0
            for ln in lines:
                stripped = ln.strip()
                if stripped.startswith("- "):
                    t_idx += 1
                    cur_key = f"rule-{t_idx}"
                    m = re.match(
                        r"^(?:\[[^\]]+\]\s*)?(?:\([^)]+\)\s*)?(?:\[([a-z0-9_\-]+)\]\s+)?(.*)$",
                        stripped[2:].strip(),
                        flags=re.IGNORECASE,
                    )
                    if m and m.group(1):
                        cur_key = m.group(1).strip().lower()
                    if not removed and (
                        (raw_line and stripped == raw_line.strip())
                        or (target_slug and cur_key == target_slug)
                    ):
                        removed = True
                        continue
                new_lines.append(ln)
            if not removed:
                return False, 404, f"Tacit Team Memory '{name}' not found."
            para.tacit_file.write_text(
                "\n".join(new_lines).rstrip() + "\n", encoding="utf-8"
            )
            return True, 200, ""

        return False, 400, f"Invalid PARA category '{category}'."

    def _handle_team_para_memory(self, body: dict[str, Any]) -> None:
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "JSON object required."}, status=400
            )
            return
        action = str(body.get("action") or "save").strip().lower()
        mem_enabled = is_memory_enabled()
        is_auto = self._para_is_automatic(body)

        if action == "context":
            if not mem_enabled:
                self._send_json(
                    {
                        "success": True,
                        "paused": True,
                        "blocked": True,
                        "memory_enabled": False,
                        "context": "",
                    }
                )
                return
            project_name = str(body.get("project_name") or "").strip()
            self._send_json(
                {
                    "success": True,
                    "paused": False,
                    "memory_enabled": True,
                    "context": _office_control.para.format_context_for_role(
                        project_name=project_name
                    ),
                }
            )
            return

        if action == "list":
            if not mem_enabled and is_auto:
                self._send_json(
                    {
                        "success": True,
                        "paused": True,
                        "blocked": True,
                        "memory_enabled": False,
                        "para_memory": {
                            "projects": [],
                            "areas": [],
                            "resources": [],
                            "archives": [],
                            "tacit": [],
                            "daily": [],
                        },
                        "entries": [],
                    }
                )
                return
            self._send_json(
                {
                    "success": True,
                    "memory_enabled": mem_enabled,
                    "paused": not mem_enabled,
                    "para_memory": _office_control.para.get_summary(),
                    "entries": self._para_list_entries(_office_control.para),
                }
            )
            return

        if action == "delete":
            category = str(body.get("category") or "").strip().lower()
            name = str(
                body.get("name") or body.get("key") or body.get("slug") or ""
            ).strip()
            raw_line = str(body.get("raw_line") or "").strip()
            if not category or not name:
                self._send_json(
                    {
                        "success": False,
                        "error": "Category and key/name are required to delete Team Memory.",
                    },
                    status=400,
                )
                return
            ok_del, status_code, err_msg = self._para_delete_entry(
                _office_control.para, category, name, raw_line=raw_line
            )
            if not ok_del:
                self._send_json(
                    {
                        "success": False,
                        "error": err_msg,
                        "memory_enabled": mem_enabled,
                        "paused": not mem_enabled,
                    },
                    status=status_code,
                )
                return
            self._send_json(
                {
                    "success": True,
                    "deleted": True,
                    "category": category,
                    "slug": name,
                    "memory_enabled": mem_enabled,
                    "paused": not mem_enabled,
                    "para_memory": _office_control.para.get_summary(),
                    "entries": self._para_list_entries(_office_control.para),
                }
            )
            return

        if action in ("save", "update"):
            if not mem_enabled and is_auto:
                self._send_json(
                    {
                        "success": False,
                        "paused": True,
                        "blocked": True,
                        "memory_enabled": False,
                        "error": "Memory is currently paused. Automatic Team Memory writes are blocked.",
                    },
                    status=409,
                )
                return

            category = str(body.get("category") or "daily").strip().lower()
            name = str(
                body.get("name") or body.get("key") or body.get("slug") or "note"
            ).strip()
            content = str(body.get("content") or "").strip()
            author_role = str(body.get("author_role") or "user").strip() or "user"
            if not content:
                self._send_json(
                    {"success": False, "error": "Memory content is required."},
                    status=400,
                )
                return

            ok_txt, safe_content, err_txt = self._para_sanitize_content(content)
            if not ok_txt:
                self._send_json(
                    {"success": False, "error": err_txt},
                    status=400,
                )
                return

            valid_cats = (
                "projects",
                "areas",
                "resources",
                "archives",
                "tacit",
                "daily",
            )
            if category not in valid_cats:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Invalid PARA category '{category}'.",
                    },
                    status=400,
                )
                return

            overwrite = bool(body.get("overwrite", False)) or action == "update"
            old_category = str(body.get("old_category") or category).strip().lower()
            old_name = str(
                body.get("old_name")
                or body.get("old_key")
                or body.get("old_slug")
                or ""
            ).strip()
            old_raw_line = str(body.get("old_raw_line") or "").strip()

            if category in ("projects", "areas", "resources", "archives"):
                slug = self._para_safe_slug(name)
                if not slug:
                    self._send_json(
                        {"success": False, "error": "Invalid Team Memory key."},
                        status=400,
                    )
                    return
                res = self._para_write_entity(
                    _office_control.para,
                    category,
                    slug,
                    safe_content,
                    author_role=author_role,
                    overwrite=overwrite,
                )
                if not res.get("success"):
                    self._send_json(res, status=400)
                    return
                if (
                    action == "update"
                    and old_name
                    and (
                        old_category != category
                        or self._para_safe_slug(old_name) != slug
                    )
                ):
                    self._para_delete_entry(
                        _office_control.para,
                        old_category,
                        old_name,
                        raw_line=old_raw_line,
                    )
                self._send_json(
                    {
                        **res,
                        "memory_enabled": mem_enabled,
                        "paused": not mem_enabled,
                        "para_memory": _office_control.para.get_summary(),
                        "entries": self._para_list_entries(_office_control.para),
                    }
                )
                return

            if category == "daily":
                slug = self._para_safe_slug(name) or datetime.datetime.now().strftime(
                    "%Y-%m-%d"
                )
                daily_root = _office_control.para.daily_dir.resolve()
                _office_control.para.ensure_structure()
                target = (_office_control.para.daily_dir / f"{slug}.md").resolve()
                if not target.is_relative_to(daily_root) or target == daily_root:
                    self._send_json(
                        {"success": False, "error": "Blocked unsafe PARA daily path."},
                        status=400,
                    )
                    return
                stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
                if overwrite:
                    target.write_text(
                        f"# Office Daily Timeline - {slug}\n\n- [{stamp}] ({author_role}) {safe_content}\n",
                        encoding="utf-8",
                    )
                else:
                    prev = (
                        target.read_text(encoding="utf-8")
                        if target.is_file()
                        else f"# Office Daily Timeline - {slug}\n\n"
                    )
                    target.write_text(
                        prev.rstrip()
                        + f"\n- [{stamp}] ({author_role}) {safe_content}\n",
                        encoding="utf-8",
                    )
                if (
                    action == "update"
                    and old_name
                    and (
                        old_category != category
                        or self._para_safe_slug(old_name) != slug
                    )
                ):
                    self._para_delete_entry(
                        _office_control.para,
                        old_category,
                        old_name,
                        raw_line=old_raw_line,
                    )
                self._send_json(
                    {
                        "success": True,
                        "category": "daily",
                        "slug": slug,
                        "path": str(target),
                        "memory_enabled": mem_enabled,
                        "paused": not mem_enabled,
                        "para_memory": _office_control.para.get_summary(),
                        "entries": self._para_list_entries(_office_control.para),
                    }
                )
                return

            # category == "tacit"
            _office_control.para.ensure_structure()
            slug = self._para_safe_slug(name) or "rule"
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            new_line = f"- [{stamp}] ({author_role}) [{slug}] {safe_content}"
            prev_lines = (
                _office_control.para.tacit_file.read_text(encoding="utf-8").splitlines()
                if _office_control.para.tacit_file.is_file()
                else ["# Organizational Tacit Knowledge (HUGUR AI Office)", ""]
            )
            if overwrite:
                match_key = (
                    self._para_safe_slug(old_name)
                    if (action == "update" and old_category == "tacit" and old_name)
                    else slug
                )
                replaced = False
                out_lines: list[str] = []
                t_idx = 0
                for ln in prev_lines:
                    stripped = ln.strip()
                    if stripped.startswith("- "):
                        t_idx += 1
                        cur_key = f"rule-{t_idx}"
                        m = re.match(
                            r"^(?:\[[^\]]+\]\s*)?(?:\([^)]+\)\s*)?(?:\[([a-z0-9_\-]+)\]\s+)?(.*)$",
                            stripped[2:].strip(),
                            flags=re.IGNORECASE,
                        )
                        if m and m.group(1):
                            cur_key = m.group(1).strip().lower()
                        if not replaced and (
                            (old_raw_line and stripped == old_raw_line.strip())
                            or (match_key and cur_key == match_key)
                        ):
                            out_lines.append(new_line)
                            replaced = True
                            continue
                    out_lines.append(ln)
                if not replaced:
                    out_lines.append(new_line)
                _office_control.para.tacit_file.write_text(
                    "\n".join(out_lines).rstrip() + "\n", encoding="utf-8"
                )
                if action == "update" and old_name and old_category != "tacit":
                    self._para_delete_entry(
                        _office_control.para,
                        old_category,
                        old_name,
                        raw_line=old_raw_line,
                    )
            else:
                prev_lines.append(new_line)
                _office_control.para.tacit_file.write_text(
                    "\n".join(prev_lines).rstrip() + "\n", encoding="utf-8"
                )
            self._send_json(
                {
                    "success": True,
                    "category": "tacit",
                    "slug": slug,
                    "path": str(_office_control.para.tacit_file),
                    "memory_enabled": mem_enabled,
                    "paused": not mem_enabled,
                    "para_memory": _office_control.para.get_summary(),
                    "entries": self._para_list_entries(_office_control.para),
                }
            )
            return

        self._send_json(
            {"success": False, "error": f"Unknown Team Memory action: {action}"},
            status=400,
        )

    def _handle_team_cancel(self, body: dict[str, Any]) -> None:
        run_id = str(body.get("run_id") or "").strip()
        snap: dict[str, Any] = {}
        ev = None
        with _TEAM_RUNS_LOCK:
            target_id = run_id or runtime_state.team_latest_run_id
            ev = _TEAM_CANCEL_EVENTS.get(target_id) if target_id else None
            if ev is not None and hasattr(ev, "set"):
                ev.set()
            entry = _TEAM_RUNS.get(target_id) if target_id else None
            if entry is not None:
                if entry.get("status") == "RUNNING":
                    entry["status"] = "CANCELLED"
                entry["error"] = "Sprint stopped by user."
                ar = entry.get("active_role") or "project_manager"
                roles = entry.get("roles") or {}
                if ar in roles and roles[ar].get("status") in ("WORKING", "WAITING"):
                    roles[ar]["status"] = "ERROR"
                    roles[ar]["current_task"] = "Stopped by user."
                    th = roles[ar].setdefault("thoughts", [])
                    th.append("Sprint stopped by user.")
                snap = {k: v for k, v in entry.items() if not str(k).startswith("_")}
        if snap:
            _bridge_event_bus.publish(
                "office", {"success": True, "run_id": target_id, **snap}
            )
        self._send_json(
            {
                "success": True,
                "run_id": target_id,
                "cancelled": bool(ev is not None or snap),
                **snap,
            }
        )

    def _handle_team_run(self, body: dict[str, Any]) -> None:
        task = body.get("task", "").strip()
        ticket_id = str(body.get("ticket_id") or "").strip().upper()
        if not task and ticket_id:
            bt = _backlog_ticket_board.get_ticket(ticket_id)
            if bt is not None:
                task = f"{bt.title}\n{bt.description}".strip()
        project_dir_str = body.get("project_dir", "").strip()
        runbook = body.get("runbook", "auto").strip() or "auto"
        requested_model = str(body.get("model") or "").strip() or None
        async_mode = bool(body.get("async_mode", False))
        cowork_task_id = str(body.get("cowork_task_id") or "").strip()
        if not task:
            self._send_json(
                {"error": "Task description is required for AI Team sprint."},
                status=400,
            )
            return

        ensure_ollama_server()

        p_dir = (
            Path(project_dir_str).resolve()
            if project_dir_str and Path(project_dir_str).is_dir()
            else None
        )
        run_id = f"team_{secrets.token_hex(6)}"
        cancel_ev = threading.Event()

        try:
            from research.multi_agent import MultiAgentTeam, TeamRoleModelRegistry
        except ImportError:
            from multi_agent import MultiAgentTeam, TeamRoleModelRegistry

        team_registry = TeamRoleModelRegistry(model_override=requested_model)

        mention_team = resolve_agent_mentions(task)
        learned_team_ctx, applied_team_skills = _skill_learner.build_skills_context(
            mention_team.cleaned_prompt or task,
            base_catalog=SKILLS_CATALOG,
            max_chars=1400,
        )
        applied_agency = [
            {
                "id": ma.get("id"),
                "name": f"@{ma.get('short_alias') or ma.get('id')} ({ma.get('name')})",
                "category": ma.get("category", "Agency Agent"),
                "usage_count": 1,
                "auto_learned": False,
                "is_agency_agent": True,
            }
            for ma in mention_team.matched_agents
        ]
        all_applied_skills = list(applied_team_skills) + applied_agency

        init_snap = _build_idle_office_state(registry=team_registry)
        init_snap.update(
            {
                "run_id": run_id,
                "task": task,
                "cowork_task_id": cowork_task_id,
                "status": "RUNNING",
                "overall_progress_pct": 4,
                "active_role": "project_manager",
            }
        )
        with _TEAM_RUNS_LOCK:
            _TEAM_CANCEL_EVENTS[run_id] = cancel_ev
        _store_team_run_snapshot(run_id, init_snap)

        def _execute_sprint() -> dict[str, Any]:
            messages_log: list[str] = []

            def _team_output(msg: str) -> None:
                messages_log.append(str(msg))

            def _on_office_event(snap: dict[str, Any]) -> None:
                snap["task"] = task
                snap["cowork_task_id"] = cowork_task_id
                snap["raw_log"] = "\n".join(messages_log[-60:])
                deliv = snap.pop("deliverables", None)
                if isinstance(deliv, dict):
                    for dk, dv in deliv.items():
                        if dv:
                            snap[dk] = dv
                _store_team_run_snapshot(run_id, snap)
                if cowork_task_id:
                    active_r = snap.get("active_role") or "project_manager"
                    r_info = (snap.get("roles") or {}).get(active_r, {})
                    cur_t = r_info.get("current_task") or ""
                    if cur_t:
                        _cowork_orchestrator.update_task_progress(
                            cowork_task_id,
                            message=f"[{snap.get('overall_progress_pct', 0)}% · {active_r}] {cur_t}",
                            sender=str(r_info.get("title") or active_r),
                        )

            try:
                team = MultiAgentTeam(
                    model_name=requested_model,
                    output_fn=_team_output,
                    event_callback=_on_office_event,
                    cancel_event=cancel_ev,
                    control_plane=_office_control,
                    registry=team_registry,
                )
                res = team.run_collaborative_workflow(
                    task_prompt=task,
                    active_project_dir=p_dir,
                    deep_think=True,
                    max_quality_rounds=3,
                    runbook=runbook,
                    learned_skills_context=learned_team_ctx,
                    summoned_agents=mention_team.matched_agents,
                )
            except Exception as exc:
                err_txt = f"{type(exc).__name__}: {exc}"
                append_log(
                    f"[TeamSprint:{run_id}] Background execution failed: {err_txt}"
                )
                fail_payload = {
                    "run_id": run_id,
                    "success": False,
                    "error": err_txt,
                    "status": "CANCELLED" if cancel_ev.is_set() else "FAILED",
                    "raw_log": "\n".join(messages_log[-60:]),
                }
                _store_team_run_snapshot(run_id, fail_payload)
                return fail_payload

            fipa_events = [
                {
                    "id": m.msg_id,
                    "sender": m.sender_role,
                    "sender_model": m.sender_model,
                    "recipient": m.recipient_role,
                    "performative": m.performative,
                    "content": m.content,
                    "timestamp": m.timestamp,
                }
                for m in getattr(team, "conversation_log", [])
            ]
            office_snap = res.get("office_state") or team.get_office_snapshot()
            ok_sprint = not bool(res.get("error"))
            payload = {
                "run_id": run_id,
                "success": ok_sprint,
                "error": res.get("error"),
                "status": "COMPLETED"
                if ok_sprint
                else ("CANCELLED" if cancel_ev.is_set() else "FAILED"),
                "overall_progress_pct": 100
                if ok_sprint
                else office_snap.get("overall_progress_pct", 0),
                "active_role": office_snap.get("active_role", "project_manager"),
                "current_handoff": office_snap.get("current_handoff"),
                "execution_policy": office_snap.get("execution_policy", {}),
                "roles": office_snap.get("roles", {}),
                "tickets": res.get("tickets") or office_snap.get("tickets") or {},
                "budget": res.get("budget") or office_snap.get("budget") or {},
                "org_chart": office_snap.get("org_chart")
                or _office_control.load_org_roster(),
                "office_state": office_snap,
                "task": task,
                "cowork_task_id": cowork_task_id,
                "plan": res.get("plan", ""),
                "specialist_assets": res.get("specialist_assets", ""),
                "code_updates": res.get("code_updates", {}),
                "qa_verdict": res.get("qa_verdict", ""),
                "explorer_findings": res.get("explorer_findings", ""),
                "citations": res.get("citations", []),
                "critical_files": res.get("critical_files", []),
                "debug_report": res.get("debug_report", {}),
                "nexus_runbook": res.get("nexus_runbook"),
                "learned_skill": res.get("learned_skill"),
                "summoned_agents": res.get("summoned_agents", []),
                "applied_skills": all_applied_skills,
                "messages": fipa_events,
                "raw_log": "\n".join(messages_log),
            }
            _store_team_run_snapshot(
                run_id,
                {k: v for k, v in payload.items() if k != "office_state"},
            )
            if cowork_task_id:
                try:
                    code_updates = res.get("code_updates")
                    artifacts = (
                        list(code_updates.keys())
                        if isinstance(code_updates, dict)
                        else []
                    )
                    if ok_sprint:
                        deliverables: list[dict[str, str]] = [
                            {
                                "name": os.path.basename(str(art).replace("\\", "/"))
                                or str(art),
                                "path": str(art),
                                "type": "file",
                            }
                            for art in artifacts
                        ]
                        qa_verdict_raw = str(res.get("qa_verdict") or "").strip()
                        qa_first_line = next(
                            (
                                line.strip()
                                for line in qa_verdict_raw.splitlines()
                                if line.strip()
                            ),
                            "",
                        )
                        if len(qa_first_line) > 160:
                            qa_first_line = qa_first_line[:157] + "..."
                        qa_status = (
                            qa_first_line or "QA verification completed"
                        ).rstrip(".")
                        summary = (
                            f"Sprint completed with {len(artifacts)} file artifact(s). "
                            f"QA status: {qa_status}."
                        )
                        _cowork_orchestrator.complete_task(
                            cowork_task_id,
                            summary=summary,
                            deliverables=deliverables,
                        )
                    else:
                        _cowork_orchestrator.update_task_progress(
                            cowork_task_id,
                            message=f"Sprint ended with status {payload['status']}: {res.get('error') or 'aborted'}",
                            sender="Project Manager",
                        )
                except Exception as exc:
                    _log.warning(
                        "[TeamSprint:%s] Post-sprint Cowork update failed for task %s: %s",
                        run_id,
                        cowork_task_id,
                        exc,
                        exc_info=True,
                    )
                    append_log(
                        f"[TeamSprint:{run_id}] Post-sprint Cowork update failed for task {cowork_task_id}: "
                        f"{type(exc).__name__}: {exc}"
                    )
            return payload

        if async_mode:
            t = threading.Thread(
                target=_execute_sprint, name=f"HUGURTeam-{run_id}", daemon=True
            )
            t.start()
            self._send_json(
                {
                    "success": True,
                    "async": True,
                    "run_id": run_id,
                    "status": "RUNNING",
                    "overall_progress_pct": 4,
                    "active_role": "project_manager",
                    "execution_policy": init_snap["execution_policy"],
                    "roles": init_snap["roles"],
                }
            )
            return

        payload = _execute_sprint()
        self._send_json(payload)

    def _dispatch_async_team_task(
        self,
        project_dir_str: str,
        async_mode: bool,
        run_id_prefix: str,
        task_label: str,
        thread_prefix: str,
        workflow_fn: Callable[[Any, Path | None], dict[str, Any]],
        result_fields_fn: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        ensure_ollama_server()
        p_dir = (
            Path(project_dir_str).resolve()
            if project_dir_str and Path(project_dir_str).is_dir()
            else None
        )
        try:
            from research.multi_agent import MultiAgentTeam
        except ImportError:
            from multi_agent import MultiAgentTeam

        if not async_mode:
            team = MultiAgentTeam()
            res = workflow_fn(team, p_dir)
            self._send_json({"success": True, **res})
            return

        run_id = f"{run_id_prefix}_{secrets.token_hex(6)}"
        cancel_ev = threading.Event()
        init_snap = _build_idle_office_state()
        init_snap.update(
            {
                "run_id": run_id,
                "task": task_label,
                "status": "RUNNING",
                "overall_progress_pct": 6,
                "active_role": "project_manager",
            }
        )
        with _TEAM_RUNS_LOCK:
            _TEAM_CANCEL_EVENTS[run_id] = cancel_ev
        _store_team_run_snapshot(run_id, init_snap)

        def _run_task() -> None:
            logs: list[str] = []

            def _on_evt(snap: dict[str, Any]) -> None:
                snap["task"] = task_label
                deliv = snap.pop("deliverables", None)
                if isinstance(deliv, dict):
                    snap.update({k: v for k, v in deliv.items() if v})
                _store_team_run_snapshot(run_id, snap)

            try:
                team = MultiAgentTeam(
                    output_fn=lambda m: logs.append(str(m)),
                    event_callback=_on_evt,
                    cancel_event=cancel_ev,
                )
                res = workflow_fn(team, p_dir)
                off = res.get("office_state") or team.get_office_snapshot()
                _store_team_run_snapshot(
                    run_id,
                    {
                        "run_id": run_id,
                        "success": True,
                        "status": "CANCELLED" if cancel_ev.is_set() else "COMPLETED",
                        "overall_progress_pct": 100,
                        "active_role": off.get("active_role", "project_manager"),
                        "current_handoff": off.get("current_handoff"),
                        "roles": off.get("roles", {}),
                        **result_fields_fn(res),
                        "messages": [
                            {
                                "id": m.msg_id,
                                "sender": m.sender_role,
                                "sender_model": m.sender_model,
                                "recipient": m.recipient_role,
                                "performative": m.performative,
                                "content": m.content,
                                "timestamp": m.timestamp,
                            }
                            for m in team.conversation_log
                        ],
                        "raw_log": "\n".join(logs),
                    },
                )
            except Exception as exc:
                _store_team_run_snapshot(
                    run_id,
                    {
                        "run_id": run_id,
                        "success": False,
                        "status": "FAILED",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )

        threading.Thread(
            target=_run_task, name=f"{thread_prefix}-{run_id}", daemon=True
        ).start()
        self._send_json({"success": True, "async": True, "run_id": run_id, **init_snap})

    def _handle_team_explore(self, body: dict[str, Any]) -> None:
        query = body.get("query", "").strip()
        project_dir_str = body.get("project_dir", "").strip()
        async_mode = bool(body.get("async_mode", False))
        if not query:
            self._send_json({"error": "Exploration query required."}, status=400)
            return
        self._dispatch_async_team_task(
            project_dir_str=project_dir_str,
            async_mode=async_mode,
            run_id_prefix="explore",
            task_label=f"Scout: {query}",
            thread_prefix="HUGURScout",
            workflow_fn=lambda team, p_dir: team.run_code_exploration(
                query=query, project_dir=p_dir
            ),
            result_fields_fn=lambda res: {
                "explorer_findings": res.get("findings", ""),
                "citations": res.get("citations", []),
                "scanned_files": res.get("scanned_files", []),
            },
        )

    def _handle_team_plan(self, body: dict[str, Any]) -> None:
        task = body.get("task", "").strip()
        project_dir_str = body.get("project_dir", "").strip()
        if not task:
            self._send_json({"error": "Task required for planning."}, status=400)
            return
        ensure_ollama_server()
        p_dir = (
            Path(project_dir_str).resolve()
            if project_dir_str and Path(project_dir_str).is_dir()
            else None
        )
        try:
            from research.multi_agent import MultiAgentTeam
        except ImportError:
            from multi_agent import MultiAgentTeam
        team = MultiAgentTeam()
        res = team.run_implementation_planning(task_prompt=task, project_dir=p_dir)
        self._send_json({"success": True, **res})

    def _handle_team_debug(self, body: dict[str, Any]) -> None:
        bug = body.get("bug", "").strip()
        project_dir_str = body.get("project_dir", "").strip()
        test_cmd = body.get("test_cmd", "").strip()
        async_mode = bool(body.get("async_mode", False))
        if not bug:
            self._send_json(
                {"error": "Bug description required for debugging."}, status=400
            )
            return
        self._dispatch_async_team_task(
            project_dir_str=project_dir_str,
            async_mode=async_mode,
            run_id_prefix="debug",
            task_label=f"Debug: {bug}",
            thread_prefix="HUGURDebug",
            workflow_fn=lambda team, p_dir: team.run_debug_workflow(
                bug_description=bug, project_dir=p_dir, test_cmd=test_cmd or None
            ),
            result_fields_fn=lambda res: {
                "debug_report": res,
                "code_updates": res.get("code_updates", {}),
                "qa_verdict": res.get("qa_verdict", ""),
            },
        )

    @staticmethod
    def _get_ecc_skills_state_path() -> Path:
        return get_plugins_config_path().parent / "ecc_skills_state.json"

    @classmethod
    def _load_ecc_skills_state(cls) -> dict[str, bool]:
        state_path = cls._get_ecc_skills_state_path()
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

    @classmethod
    def _save_ecc_skills_state(cls, state: dict[str, bool]) -> bool:
        state_path = cls._get_ecc_skills_state_path()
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

    def _handle_skills_list(
        self, query_params: dict[str, list[str]] | None = None
    ) -> None:
        qp = query_params or {}
        proj_p = (qp.get("project_path", [""])[0] or "").strip()
        scan_external = (qp.get("scan_external", ["0"])[0] or "0").lower() in (
            "1",
            "true",
            "yes",
        )
        ecc_raw = load_ecc_skills_catalog()
        ecc_state = self._load_ecc_skills_state()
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
        self._send_json(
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

    def _run_pc_diagnostic_action(self, intent: dict[str, Any]) -> dict[str, Any]:
        kind = str(intent.get("kind") or "wifi").lower()
        if kind == "wifi":
            return pc_diagnostics.get_wifi_full_report()
        if kind == "disk":
            return pc_diagnostics.get_disk_storage_report()
        if kind == "battery":
            return pc_diagnostics.get_battery_power_report()
        if kind == "network":
            return pc_diagnostics.get_network_interfaces_report()
        if kind == "processes":
            return pc_diagnostics.get_top_processes_report()
        if kind == "time":
            return pc_diagnostics.format_clock_report()
        if kind == "doctor":
            hw = get_system_hardware_info()
            installed, _ = get_all_installed_local_models()
            return pc_diagnostics.get_system_doctor_report(
                hardware_info=hw,
                ollama_running=is_ollama_running(),
                installed_model_count=len(installed),
            )
        if kind == "cmd":
            cmd_str = str(intent.get("command") or "")
            res = pc_diagnostics.run_safe_readonly_cmd(cmd_str)
            if not res.get("success") and res.get("error"):
                return {
                    "success": False,
                    "kind": "cmd",
                    "title": "Command Policy Guard",
                    "markdown": f"### Read-Only Command Guard\n\n{res['error']}",
                    **res,
                }
            return res
        return {"success": False, "error": f"Unknown diagnostic kind: {kind}"}

    def _handle_skill_toggle(self, body: dict[str, Any]) -> None:
        s_id = str(body.get("skill") or "").strip()
        if not s_id:
            self._send_json(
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
                    new_model = installed_names[0] if installed_names else "llama3.2:3b"
                    set_current_model(new_model)
            _persist_privacy_preferences(is_internet_enabled(), is_factcheck_enabled())
        elif s_id == "factcheck":
            if val and not is_internet_enabled():
                self._send_json(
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
            ecc_state = self._load_ecc_skills_state()
            ecc_state[s_id] = val
            if not self._save_ecc_skills_state(ecc_state):
                self._send_json(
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
        self._send_json({"success": True, "skill": s_id, "enabled": val})

    def _handle_hub_queue_stream(self) -> None:
        """Streams Model Hub download queue progress & SHA-256 verification events via SSE."""
        import queue as _queue

        with _HUB_QUEUE_SSE_LOCK:
            at_capacity = (
                runtime_state.active_hub_queue_sse_clients >= _MAX_HUB_QUEUE_SSE_CLIENTS
            )
            if not at_capacity:
                runtime_state.adjust_hub_queue_sse_clients(1)
        if at_capacity:
            self._send_json(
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
                self._send_json(
                    {
                        "success": False,
                        "error": "Too many concurrent hub queue stream clients",
                    },
                    status=429,
                )
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self._send_cors_headers()
            self.end_headers()
            self.close_connection = True

            init_payload = {
                "type": "snapshot",
                "jobs": _hub_download_mgr.list_jobs(),
                "ts": time.time(),
            }
            self.wfile.write(f"data: {json.dumps(init_payload)}\n\n".encode())
            self.wfile.flush()
            deadline = time.time() + 120.0
            while time.time() < deadline:
                try:
                    ev = sub_q.get(timeout=5.0)
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                    self.wfile.flush()
                except _queue.Empty:
                    # Heartbeat comment to keep stream alive and detect client disconnect
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except Exception as exc:
            append_log(f"[HubQueueSSE] Stream closed: {exc}")
        finally:
            if sub_q is not None:
                _hub_download_mgr.unsubscribe(sub_q)
            with _HUB_QUEUE_SSE_LOCK:
                runtime_state.adjust_hub_queue_sse_clients(-1)

    def _handle_pull_model(self, body: dict[str, Any]) -> None:
        """Stream model download progress back to frontend via SSE."""
        model_name = body.get("model", "").strip()
        if not model_name:
            self._send_json({"error": "Model name required"}, status=400)
            return

        custom_path = str(body.get("path") or "").strip()
        if custom_path and (
            not Path(custom_path).is_dir() or not set_model_storage_path(custom_path)
        ):
            self._send_json(
                {"error": "Invalid or disallowed custom model storage path."},
                status=400,
            )
            return
        target_storage = custom_path or get_model_storage_path()

        clean_model = model_name.lower().strip()
        dl_abort = threading.Event()

        def _begin_sse() -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self._send_cors_headers()
            self.end_headers()
            self.close_connection = True

        def _emit_sse(obj: dict[str, Any]) -> None:
            try:
                self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
                self.wfile.flush()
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
            create_physical_model_folder(
                target_storage, clean_model, model_type="image"
            )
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
                        "completed": 1024,
                        "total": 102400,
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
                create_physical_model_folder(
                    target_storage, clean_model, model_type=m_type
                )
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
            _begin_sse()
            if not is_internet_enabled():
                _emit_sse(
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
                _emit_sse(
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
                _emit_sse(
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
                    _emit_sse(
                        {
                            "status": "error",
                            "error": f"Insufficient disk space on {disk_info.get('drive', 'target drive')}: need ~{need_gb} GB, have {disk_info.get('free_gb', 0)} GB free.",
                        }
                    )
                    return

            try:
                if (
                    find_llama_server_binary(ternary_fork="ptq1" in safe_fname.lower())
                    is None
                ):
                    _emit_sse(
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
                        progress_cb=lambda st_msg, comp, tot: _emit_sse(
                            {
                                "status": st_msg,
                                "completed": max(int(comp), 1),
                                "total": max(
                                    int(tot)
                                    if tot
                                    else max(int(comp), 10 * 1024 * 1024),
                                    1,
                                ),
                            }
                        ),
                        offline_check_fn=is_internet_enabled,
                        abort_event=dl_abort,
                    )
                    if not ok_bin:
                        _emit_sse({"status": "error", "error": msg_bin})
                        return

                gguf_dir = get_gguf_models_dir(target_storage)
                dest_path = gguf_dir / safe_fname
                hf_tok = get_provider_key("huggingface")
                req_headers = (
                    {"Authorization": f"Bearer {hf_tok.strip()}"}
                    if hf_tok and hf_tok.strip()
                    else None
                )

                _emit_sse(
                    {
                        "status": f"Connecting to Hugging Face for {safe_fname}...",
                        "completed": 1,
                        "total": max(size_bytes, 1024),
                    }
                )
                downloaded_path = _sidecar_installer_mod._stream_download_resumable(
                    hf_url,
                    dest_path,
                    progress_cb=lambda st_msg, comp, tot: _emit_sse(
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
                gguf_meta = _model_resource_manager_mod.inspect_gguf_metadata(
                    downloaded_path
                )
                if not gguf_meta.get("valid"):
                    try:
                        downloaded_path.unlink(missing_ok=True)
                    except OSError:
                        _log.debug(
                            "Failed to remove invalid downloaded GGUF file %s",
                            downloaded_path,
                            exc_info=True,
                        )
                    _emit_sse(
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
                _emit_sse(
                    {
                        "status": "success",
                        "message": f"Downloaded '{safe_fname}' into {gguf_dir}.",
                    }
                )
            except InterruptedError:
                if not dl_abort.is_set():
                    _emit_sse(
                        {"status": "error", "error": "Download paused or cancelled."}
                    )
            except BaseException as exc:
                append_log(f"[HFGGUFPull] Exception during '{safe_fname}': {exc}")
                if not dl_abort.is_set():
                    _emit_sse({"status": "error", "error": str(exc)})
            return

        # 3. Standard Ollama pull with Gate 1 disk check
        _begin_sse()
        if not is_internet_enabled():
            _emit_sse(
                {
                    "status": "error",
                    "error": "Internet access is disabled (Offline Mode active). Enable Internet to pull Ollama models.",
                }
            )
            return
        _emit_sse(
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
            _emit_sse({"status": "error", "error": err_msg})
            return

        readiness_ol = assess_install_and_run_readiness(
            clean_model, target_path=target_storage
        )
        if not readiness_ol.get("disk_ok", True):
            _emit_sse(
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
        try:
            with _open_ollama_loopback(req, timeout=1800) as resp:
                for line in resp:
                    if line:
                        chunk = line.decode("utf-8").strip()
                        if chunk:
                            try:
                                chunk_json = json.loads(chunk)
                                if chunk_json.get("status") == "success":
                                    has_succeeded = True
                                elif chunk_json.get("error"):
                                    self.wfile.write(f"data: {chunk}\n\n".encode())
                                    self.wfile.flush()
                                    return
                            except Exception:
                                if (
                                    '"status":"success"' in chunk
                                    or '"status": "success"' in chunk
                                ):
                                    has_succeeded = True
                            self.wfile.write(f"data: {chunk}\n\n".encode())
                            self.wfile.flush()
            if has_succeeded:
                create_physical_model_folder(
                    target_storage, model_name, model_type="text"
                )
                invalidate_local_models_cache()
            else:
                err_data = json.dumps(
                    {
                        "status": "error",
                        "error": "Download stream ended before Ollama confirmed completion.",
                    }
                )
                self.wfile.write(f"data: {err_data}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        except Exception as exc:
            try:
                err_data = json.dumps({"status": "error", "error": str(exc)})
                self.wfile.write(f"data: {err_data}\n\n".encode())
                self.wfile.flush()
            except Exception:
                _log.debug(
                    "PAIBridgeHandler._handle_pull_model (line 7628) suppressed exception",
                    exc_info=True,
                )

    def _handle_select_folder(
        self, title: str = "Select Project Workspace Folder", initial_path: str = ""
    ) -> None:
        """Open native OS folder picker dialog and return selected path or structured status."""
        res = _open_native_folder_dialog_result(title=title, initial_path=initial_path)
        if res.path:
            self._send_json(
                {"success": True, "path": res.path, "name": Path(res.path).name}
            )
        elif res.unavailable:
            self._send_json(
                {
                    "success": False,
                    "cancelled": False,
                    "error_code": res.error_code or "dialog_unavailable",
                    "error": res.message
                    or "Native folder picker is unavailable on this host. Enter the path manually.",
                }
            )
        else:
            self._send_json({"success": False, "cancelled": True})

    def _handle_select_file(
        self,
        title: str = "Select GGUF Model File",
        initial_path: str = "",
        file_filter: str = "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*",
    ) -> None:
        """Open native file picker dialog for .gguf selection and return selected path."""
        selected = open_native_file_dialog(
            title=title, initial_path=initial_path, file_filter=file_filter
        )
        if selected:
            self._send_json(
                {"success": True, "path": selected, "name": Path(selected).name}
            )
        else:
            self._send_json({"success": False, "cancelled": True})

    def _handle_image_save_as(self, body: dict[str, Any]) -> None:
        """Validate generated image bytes, open native folder picker (Desktop default), and save securely."""
        if not isinstance(body, dict):
            self._send_json(
                {"success": False, "error": "Invalid JSON body."}, status=400
            )
            return

        raw_data_url = str(body.get("data_url") or "").strip()
        raw_filename = str(body.get("filename") or "pai-generated.png").strip()

        m = re.match(
            r"^data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$", raw_data_url
        )
        if not m:
            self._send_json(
                {"success": False, "error": "Invalid or unsupported image data URL."},
                status=400,
            )
            return
        ext_kind = "jpg" if m.group(1) in ("jpeg", "jpg") else m.group(1)
        b64_payload = re.sub(r"\s+", "", m.group(2))
        if len(b64_payload) > 32 * 1024 * 1024:
            self._send_json(
                {"success": False, "error": "Image payload exceeds 24 MB size limit."},
                status=400,
            )
            return
        try:
            img_bytes = base64.b64decode(b64_payload, validate=True)
        except Exception:
            self._send_json(
                {"success": False, "error": "Malformed base64 image payload."},
                status=400,
            )
            return

        if len(img_bytes) > 24 * 1024 * 1024:
            self._send_json(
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
            self._send_json(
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
                self._send_json(
                    {
                        "success": False,
                        "cancelled": False,
                        "error_code": dialog_res.error_code or "dialog_unavailable",
                        "error": dialog_res.message
                        or "Native folder picker is unavailable on this host.",
                    }
                )
            else:
                self._send_json({"success": False, "cancelled": True})
            return
        selected_folder = dialog_res.path

        dest_dir = Path(selected_folder).resolve()
        if not dest_dir.is_dir():
            self._send_json(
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
            import ingest as _ingest_mod
        if _ingest_mod._is_symlink_or_reparse(
            str(dest_dir)
        ) or _ingest_mod._is_symlink_or_reparse(str(dest_file)):
            self._send_json(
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
            self._send_json(
                {"success": False, "error": f"Failed to write image: {exc}"}, status=500
            )
            return

        self._send_json(
            {
                "success": True,
                "saved_path": str(dest_file),
                "folder": str(dest_dir),
                "filename": dest_file.name,
            }
        )

    def _handle_system_preflight(self) -> None:
        """Provide detailed preflight diagnostics and auto-boot Ollama if offline."""
        data = get_system_preflight()
        self._send_json(data)

    def _handle_runtime_stream(self) -> None:
        """Streams live GPU VRAM, host RAM, resident engines, and lifecycle state over SSE."""
        with _RUNTIME_SSE_LOCK:
            at_capacity = (
                runtime_state.active_runtime_sse_clients >= _MAX_RUNTIME_SSE_CLIENTS
            )
            if not at_capacity:
                runtime_state.adjust_runtime_sse_clients(1)
        if at_capacity:
            self._send_json(
                {
                    "success": False,
                    "error": "Too many active runtime telemetry streams",
                },
                status=429,
            )
            return

        subscribed = False
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._send_cors_headers()
            self.end_headers()
            self.close_connection = True

            def _client_disconnected() -> bool:
                try:
                    sock = getattr(self, "connection", None)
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
            while not getattr(self.server, "_BaseServer__shutdown_request", False):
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

            self.wfile.write(initial_frame)
            self.wfile.flush()

            while not getattr(self.server, "_BaseServer__shutdown_request", False):
                if _client_disconnected():
                    break
                frames, last_seq, closed = _runtime_telemetry_broadcaster.wait_for_next(
                    last_seq, timeout=_RUNTIME_SSE_WAIT_SLICE_SEC
                )
                if closed:
                    break
                if (
                    getattr(self.server, "_BaseServer__shutdown_request", False)
                    or _client_disconnected()
                ):
                    break
                for frame in frames:
                    self.wfile.write(frame)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return
        finally:
            if subscribed:
                _runtime_telemetry_broadcaster.unsubscribe()
            with _RUNTIME_SSE_LOCK:
                runtime_state.adjust_runtime_sse_clients(-1)

    def _handle_antigravity_run(self, body: dict[str, Any]) -> None:
        """Run Antigravity continuous agent task supervisor in background with AI Team support."""
        task_prompt = str(body.get("task") or "").strip()
        project_path = str(body.get("project_path") or "").strip()
        use_team = bool(body.get("use_team", True))
        if not task_prompt:
            self._send_json({"error": "Task prompt required"}, status=400)
            return
        if body.get("confirm") is not True:
            self._send_json(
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
                    _append_supervisor_log(
                        run_id, "SDLC::Stop — Cancelled before start."
                    )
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

        self._send_json(
            {
                "success": True,
                "run_id": run_id,
                "status": initial_snap["status"],
                "run": initial_snap,
                "message": f"Autonomous agent supervisor started ({run_id}) for: '{task_prompt}'.",
                "project_dir": str(p_dir) if p_dir else "None",
            }
        )

    def _handle_antigravity_status(self, query_params: dict[str, list[str]]) -> None:
        """Return live status and bounded telemetry logs for Continuous Supervisor runs."""
        run_id = str((query_params.get("run_id") or [""])[0] or "").strip()
        with _SUPERVISOR_RUNS_LOCK:
            if run_id:
                entry = _SUPERVISOR_RUNS.get(run_id)
                if entry is None:
                    self._send_json(
                        {
                            "success": False,
                            "error": f"Supervisor run '{run_id}' not found",
                        },
                        status=404,
                    )
                    return
                snap = _snapshot_supervisor_run(entry)
                self._send_json(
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

        self._send_json(
            {
                "success": True,
                "runs": snaps,
                "active_count": active_count,
            }
        )

    def _handle_antigravity_stop(self, body: dict[str, Any]) -> None:
        """Signal cooperative cancellation for an active Continuous Supervisor run."""
        run_id = str(body.get("run_id") or "").strip()
        with _SUPERVISOR_RUNS_LOCK:
            target_id = run_id or runtime_state.supervisor_latest_run_id
            entry = _SUPERVISOR_RUNS.get(target_id) if target_id else None
            ev = _SUPERVISOR_CANCEL_EVENTS.get(target_id) if target_id else None
            if entry is None:
                self._send_json(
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

        self._send_json(
            {
                "success": True,
                "run_id": target_id,
                "status": snap["status"],
                "stopping": snap["status"] in ("STOPPING", "STOPPED"),
                "run": snap,
            }
        )
