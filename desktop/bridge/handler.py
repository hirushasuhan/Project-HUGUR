# ruff: noqa: E402
"""Lightweight PAIBridgeHandler HTTP boot shell wired to the declarative RouteRegistry."""

from __future__ import annotations

import hmac
import json
import os
import sys
import types
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import (
    _DEFAULT_WORKSPACE_PARAM_NAMES,
    WorkspaceRoutePolicy,
    _resolve_registered_workspace,
    get_bridge_route_workspace_policy,
)
from .lazy import (
    _MAX_REQUEST_BODY,
    PAI_BRIDGE_TOKEN,
    _is_valid_host,
    _is_valid_origin,
    _json_default,
    ingest,
    workspace_guard,
)
from .logging_store import _log
from .routes import BRIDGE_ROUTER
from .state import runtime_state

_CHAT_PIPELINE_METHODS: tuple[str, ...] = (
    "_compact_and_align_conversation_history",
    "_check_image_generation_availability",
    "_execute_chat_pipeline_sync",
    "_execute_chat_pipeline_sync_impl",
    "_handle_chat",
    "_handle_chat_stream",
    "_handle_chat_submit",
    "_handle_chat_compare_submit",
    "_handle_chat_compare_merge",
    "_handle_chat_followups",
    "_handle_promote_chat_session",
    "_handle_close_ephemeral_session",
    "_handle_chat_title",
)

_DEFERRED_HANDLER_METHODS: tuple[str, ...] = (
    "_handle_session_import",
    "_handle_session_archive",
    "_handle_sessions_archive_all",
    "_handle_sessions_unarchive_all",
    "_handle_session_dag_get",
    "_execute_session_dag_mutation",
    "_handle_session_branch_switch",
    "_handle_session_branch_fork",
    "_handle_session_clone",
    "_handle_session_branch_patch",
    "_handle_session_branch_delete",
    "_handle_session_turn_patch",
    "_handle_session_turn_delete",
    "_run_humanizer_llm",
    "_handle_tools_status",
    "_handle_tools_detect",
    "_handle_tools_humanize",
    "_handle_tools_grammar",
    "_handle_tools_plagiarism",
    "_handle_tools_extract_file",
    "_build_status_payload",
    "_build_memory_status_payload",
    "_build_team_status_payload",
    "_handle_status",
    "_handle_events_stream",
    "_handle_get_models",
    "_handle_get_cloud_config",
    "_collect_doctor_payload",
    "_handle_doctor",
    "_redact_log_entry",
    "_handle_logs_query",
    "_handle_diagnostics_export",
    "_handle_logs_stream",
    "_handle_diagnostics_bundle",
    "_handle_projects_list",
    "_handle_project_save",
    "_handle_project_set_active",
    "_handle_project_delete",
    "_handle_project_files",
    "_handle_project_file_content",
    "_handle_project_file_save",
    "_handle_team_roster",
    "_handle_team_assign",
    "_handle_team_status",
    "_handle_team_office_control",
    "_handle_team_ticket",
    "_handle_team_hire",
    "_handle_team_budget",
    "_handle_team_routine",
    "_handle_team_para_memory",
    "_para_write_entity",
    "_para_delete_entry",
    "_handle_team_cancel",
    "_handle_team_run",
    "_dispatch_async_team_task",
    "_handle_team_explore",
    "_handle_team_plan",
    "_handle_team_debug",
    "_handle_skills_list",
    "_run_pc_diagnostic_action",
    "_handle_skill_toggle",
    "_handle_hub_queue_stream",
    "_handle_pull_model",
    "_handle_select_folder",
    "_handle_select_file",
    "_handle_image_save_as",
    "_handle_system_preflight",
    "_handle_runtime_stream",
    "_handle_antigravity_run",
    "_handle_antigravity_status",
    "_handle_antigravity_stop",
)

_DEFERRED_HANDLER_STATICMETHODS: tuple[str, ...] = (
    "_get_ecc_skills_state_path",
    "_parse_session_dag_path",
    "_parse_protected_terms",
    "_para_is_automatic",
    "_para_safe_slug",
    "_para_sanitize_content",
    "_para_list_entries",
    "_pick_humanizer_local_model",
)

_DEFERRED_HANDLER_CLASSMETHODS: tuple[str, ...] = (
    "_load_ecc_skills_state",
    "_save_ecc_skills_state",
)


def _load_mixin(mod_name: str, cls_name: str) -> Any:
    bridge_pkg = sys.modules.get(__package__ or "")
    if bridge_pkg is not None:
        load_fn = getattr(bridge_pkg, "load_domain_module", None)
        mod = load_fn(mod_name) if callable(load_fn) else getattr(bridge_pkg, mod_name)
    else:
        import importlib

        mod = importlib.import_module(f".{mod_name}", __package__)
    return getattr(mod, cls_name)


def _make_lazy_mixin_method(
    mod_name: str, cls_name: str, method_name: str
) -> Callable[..., Any]:
    def _forward(self: Any, *args: Any, **kwargs: Any) -> Any:
        mixin = _load_mixin(mod_name, cls_name)
        return getattr(mixin, method_name)(self, *args, **kwargs)

    _forward.__name__ = method_name
    _forward.__qualname__ = f"PAIBridgeHandler.{method_name}"
    return _forward


def _make_lazy_mixin_staticmethod(
    mod_name: str, cls_name: str, method_name: str
) -> staticmethod[Any, Any]:
    def _forward(*args: Any, **kwargs: Any) -> Any:
        mixin = _load_mixin(mod_name, cls_name)
        return getattr(mixin, method_name)(*args, **kwargs)

    _forward.__name__ = method_name
    _forward.__qualname__ = f"PAIBridgeHandler.{method_name}"
    return staticmethod(_forward)


def _make_lazy_mixin_classmethod(
    mod_name: str, cls_name: str, method_name: str
) -> classmethod[Any, Any, Any]:
    def _forward(cls: type[Any], *args: Any, **kwargs: Any) -> Any:
        mixin = _load_mixin(mod_name, cls_name)
        raw = mixin.__dict__[method_name]
        fn = raw.__func__ if isinstance(raw, classmethod) else raw
        return fn(cls, *args, **kwargs)

    _forward.__name__ = method_name
    _forward.__qualname__ = f"PAIBridgeHandler.{method_name}"
    return classmethod(_forward)


class PAIBridgeHandler(BaseHTTPRequestHandler):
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
        from .system_service import (
            _STATIC_COMPRESSIBLE_MEDIA_TYPES,
            _STATIC_IMMUTABLE_CACHE_CONTROL,
            _accepts_gzip,
            _etag_matches,
            _get_cached_gzip_bytes,
        )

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
            _bridge_pkg = sys.modules.get(__package__ or "")
            if _bridge_pkg is not None:
                _ensure = getattr(_bridge_pkg, "ensure_domain_modules", None)
                if callable(_ensure):
                    _ensure("presets", "models_service")
            from .presets import _gguf_indexer, _hub_download_mgr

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


for _chat_method_name in _CHAT_PIPELINE_METHODS:
    setattr(
        PAIBridgeHandler,
        _chat_method_name,
        _make_lazy_mixin_method(
            "chat_pipeline", "_ChatPipelineHandlerMixin", _chat_method_name
        ),
    )

for _handler_method_name in _DEFERRED_HANDLER_METHODS:
    setattr(
        PAIBridgeHandler,
        _handler_method_name,
        _make_lazy_mixin_method(
            "handler_methods", "_BridgeDomainHandlerMixin", _handler_method_name
        ),
    )

for _handler_static_name in _DEFERRED_HANDLER_STATICMETHODS:
    setattr(
        PAIBridgeHandler,
        _handler_static_name,
        _make_lazy_mixin_staticmethod(
            "handler_methods", "_BridgeDomainHandlerMixin", _handler_static_name
        ),
    )

for _handler_class_name in _DEFERRED_HANDLER_CLASSMETHODS:
    setattr(
        PAIBridgeHandler,
        _handler_class_name,
        _make_lazy_mixin_classmethod(
            "handler_methods", "_BridgeDomainHandlerMixin", _handler_class_name
        ),
    )


_HANDLER_PATCH_HISTORY: dict[str, deque[Any]] = {}


def _get_loaded_handler_methods_module() -> types.ModuleType | None:
    bridge_pkg = sys.modules.get(__package__ or "")
    if bridge_pkg is not None:
        get_loaded = getattr(bridge_pkg, "get_loaded_module", None)
        if callable(get_loaded):
            mod = get_loaded("handler_methods")
            if isinstance(mod, types.ModuleType):
                return mod
    mod = sys.modules.get(f"{__package__}.handler_methods")
    return mod if isinstance(mod, types.ModuleType) else None


def _load_handler_methods_module() -> types.ModuleType:
    bridge_pkg = sys.modules.get(__package__ or "")
    if bridge_pkg is not None:
        load_fn = getattr(bridge_pkg, "load_domain_module", None)
        if callable(load_fn):
            mod = load_fn("handler_methods")
            if isinstance(mod, types.ModuleType):
                return mod
    import importlib

    return importlib.import_module(".handler_methods", __package__)


class _HandlerModule(types.ModuleType):
    """Module subclass forwarding deferred handler_methods lookups and test patches."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")
        mod = _load_handler_methods_module()
        if hasattr(mod, name):
            return getattr(mod, name)
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name.startswith("__") and name.endswith("__"):
            return
        mod = _get_loaded_handler_methods_module()
        if mod is not None and name in mod.__dict__:
            stack = _HANDLER_PATCH_HISTORY.setdefault(name, deque())
            stack.append(mod.__dict__[name])
            mod.__dict__[name] = value

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        mod = _get_loaded_handler_methods_module()
        stack = _HANDLER_PATCH_HISTORY.get(name)
        if stack:
            orig = stack.pop()
            if not stack:
                _HANDLER_PATCH_HISTORY.pop(name, None)
            if mod is not None:
                mod.__dict__[name] = orig


_self_mod = sys.modules.get(__name__)
if _self_mod is not None and not isinstance(_self_mod, _HandlerModule):
    _self_mod.__class__ = _HandlerModule
