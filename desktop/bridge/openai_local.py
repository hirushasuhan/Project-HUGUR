# ruff: noqa: E402
"""Local OpenAI-compatible loopback HTTP server."""

from __future__ import annotations

import copy
import errno
import hmac
import json
import socket
import sys
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .chat_pipeline import (
    _OPENAI_DEFAULT_PORT,
    _OPENAI_HTTP_STATUS_TEXT,
    _OPENAI_LOG_BUFFER_MAX,
    _OPENAI_PAYLOAD_CACHE_MAX,
    _OPENAI_PAYLOAD_MAX_BYTES,
    _generate_local_openai_api_key,
    _mask_local_openai_api_key,
    _redact_openai_request_headers,
    _scrub_openai_secrets_in_text,
)
from .lazy import _MAX_REQUEST_BODY, HOST, _atomic_io_mod, _LazySingletonProxy
from .logging_store import _log
from .models_service import _get_active_sidecar_manager, get_all_installed_local_models
from .openai_local_anthropic import _OpenAILocalAnthropicMixin
from .openai_local_chat import _OpenAILocalChatMixin
from .openai_local_responses import _OpenAILocalResponsesMixin
from .openai_local_translators import (
    _OPENAI_LOOPBACK_HOSTS,  # noqa: F401
    _append_assistant_turn_to_history,  # noqa: F401
    _build_responses_output_items,  # noqa: F401
    _extract_anthropic_base64_image,  # noqa: F401
    _extract_responses_image_url,  # noqa: F401
    _format_openai_messages_to_prompt,  # noqa: F401
    _is_anthropic_messages_path,
    _is_loopback_origin,  # noqa: F401
    _is_valid_openai_host,
    _is_valid_openai_origin,
    _LoopbackOpenAIHTTPServer,
    _map_finish_reason_to_anthropic,  # noqa: F401
    _parse_http_origin,  # noqa: F401
    _prepare_anthropic_messages,  # noqa: F401
    _prepare_responses_input,  # noqa: F401
    _sanitize_and_bound_openai_payload,
    _sanitize_openai_payload_value,  # noqa: F401
    _translate_anthropic_tool_choice,  # noqa: F401
    _translate_anthropic_tools,  # noqa: F401
    _translate_responses_text_format,  # noqa: F401
    _translate_responses_tool_choice,  # noqa: F401
    _translate_responses_tools,  # noqa: F401
)

_OPENAI_RESPONSES_STORE_MAX = 200
_OPENAI_RESPONSES_STORE_MAX_BYTES = 16 * 1024 * 1024
_OPENAI_RESPONSES_STORE_TTL_SECONDS = 3600.0


def _find_free_loopback_port(preferred: int) -> int:
    """Find an available loopback port near preferred, falling back to OS ephemeral."""
    start = max(1024, min(65500, preferred + 1))
    for cand in range(start, min(65535, start + 25)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", cand))
                return cand
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class OpenAILocalHandler(
    _OpenAILocalChatMixin,
    _OpenAILocalAnthropicMixin,
    _OpenAILocalResponsesMixin,
    BaseHTTPRequestHandler,
):
    """Isolated HTTP handler serving /v1/models, /v1/chat/completions, /v1/responses, /v1/embeddings, and /v1/messages.

    Never exposes internal /api/* routes, PAI_BRIDGE_TOKEN, or desktop filesystem actions.
    """

    def log_message(self, format: str, *args: Any) -> None:
        return  # Logged structurally into OpenAILocalServer's bounded ring buffer

    @property
    def _owner(self) -> OpenAILocalServer:
        return self.server.openai_server  # type: ignore[attr-defined]

    def _emit_cors_headers(self) -> None:
        if not self._owner.cors_enabled:
            return
        origin = (self.headers.get("Origin") or "").strip()
        if not origin or not _is_valid_openai_origin(
            origin, getattr(self._owner, "cors_allowed_origins", None)
        ):
            return
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Authorization, Content-Type, X-Requested-With, x-api-key, anthropic-version",
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")

    def _graceful_close_after_error(self) -> None:
        """Half-close write side and briefly drain bounded unread POST bytes to prevent TCP RST on Windows."""
        conn = getattr(self, "connection", None)
        if conn is None:
            return
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            return
        prev_timeout = None
        try:
            prev_timeout = conn.gettimeout()
            conn.settimeout(0.05)
            drained = 0
            while drained < 8192:
                chunk = conn.recv(min(4096, 8192 - drained))
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            return
        finally:
            try:
                conn.settimeout(prev_timeout)
            except OSError:
                pass

    def _send_openai_json(self, payload: dict[str, Any], status: int = 200) -> None:
        try:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self._emit_cors_headers()
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
            if status >= 400 and getattr(self, "command", "") == "POST":
                self._graceful_close_after_error()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _send_openai_error(
        self,
        status: int,
        message: str,
        err_type: str = "invalid_request_error",
        code: str | None = None,
        param: str | None = None,
    ) -> None:
        if getattr(self, "command", "") in ("POST", "PUT", "PATCH") and status != 413:
            self._drain_small_request_body()
        self._send_openai_json(
            {
                "error": {
                    "message": message,
                    "type": err_type,
                    "param": param,
                    "code": code,
                }
            },
            status=status,
        )

    def _send_anthropic_error(
        self,
        status: int,
        message: str,
        err_type: str = "invalid_request_error",
    ) -> None:
        if getattr(self, "command", "") in ("POST", "PUT", "PATCH") and status != 413:
            self._drain_small_request_body()
        self._send_openai_json(
            {
                "type": "error",
                "error": {
                    "type": err_type,
                    "message": message,
                },
            },
            status=status,
        )

    def _drain_small_request_body(self, max_bytes: int = 65536) -> None:
        """Drain small unread POST bodies before closing so Windows clients receive 401/403/404 instead of TCP RST."""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if 0 < length <= max_bytes:
            prev_timeout = None
            try:
                prev_timeout = self.connection.gettimeout()
                self.connection.settimeout(1.0)
                self.rfile.read(length)
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                TimeoutError,
                OSError,
            ):
                _log.debug(
                    "OpenAILocalHandler: failed draining small request body",
                    exc_info=True,
                )
            finally:
                try:
                    self.connection.settimeout(prev_timeout)
                except OSError:
                    _log.debug(
                        "OpenAILocalHandler: failed restoring socket timeout",
                        exc_info=True,
                    )

    def _validate_host(self, started: float, method: str, path: str) -> bool:
        bound_port = self.server.server_address[1]
        host_hdr = self.headers.get("Host", "")
        if not _is_valid_openai_host(host_hdr, bound_port):
            self._drain_small_request_body()
            msg = "Forbidden: invalid Host header"
            self._owner.record_log(
                method=method,
                path=path,
                status=403,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            if _is_anthropic_messages_path(path):
                self._send_anthropic_error(403, msg, err_type="permission_error")
            else:
                self._send_openai_error(
                    403, msg, err_type="permission_error", code="invalid_host"
                )
            return False
        return True

    def _validate_origin(self, started: float, method: str, path: str) -> bool:
        raw_origin = self.headers.get("Origin")
        origin = raw_origin.strip() if raw_origin is not None else ""
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if self._owner.cors_enabled:
            bad_origin = raw_origin is not None and not _is_valid_openai_origin(
                origin, getattr(self._owner, "cors_allowed_origins", None)
            )
            cross_site_without_origin = (
                raw_origin is None and sec_fetch_site == "cross-site"
            )
            if bad_origin or cross_site_without_origin:
                msg = "Forbidden: Origin is not an allowed loopback origin."
                self._owner.record_log(
                    method=method,
                    path=path,
                    status=403,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error="Origin not allowed",
                    headers=self.headers,
                )
                if _is_anthropic_messages_path(path):
                    self._send_anthropic_error(403, msg, err_type="permission_error")
                else:
                    self._send_openai_error(
                        403,
                        msg,
                        err_type="permission_error",
                        code="origin_not_allowed",
                    )
                return False
            return True

        bound_port = self.server.server_address[1]
        allowed_same_origins = {
            f"http://127.0.0.1:{bound_port}",
            f"http://localhost:{bound_port}",
            f"http://[::1]:{bound_port}",
        }
        origin_rejected = (
            raw_origin is not None and origin.lower() not in allowed_same_origins
        )
        if origin_rejected or sec_fetch_site == "cross-site":
            msg = "CORS is disabled on the HUGUR Local OpenAI Server."
            self._owner.record_log(
                method=method,
                path=path,
                status=403,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="CORS disabled",
                headers=self.headers,
            )
            if _is_anthropic_messages_path(path):
                self._send_anthropic_error(403, msg, err_type="permission_error")
            else:
                self._send_openai_error(
                    403, msg, err_type="permission_error", code="cors_disabled"
                )
            return False
        return True

    def _validate_json_content_type(
        self, started: float, method: str, path: str
    ) -> bool:
        content_type_raw = self.headers.get("Content-Type") or ""
        media_type = content_type_raw.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            msg = "Unsupported Media Type: Content-Type must be application/json."
            self._owner.record_log(
                method=method,
                path=path,
                status=415,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="Unsupported Media Type",
                headers=self.headers,
            )
            if _is_anthropic_messages_path(path):
                self._send_anthropic_error(415, msg, err_type="invalid_request_error")
            else:
                self._send_openai_error(
                    415,
                    msg,
                    err_type="invalid_request_error",
                    code="unsupported_media_type",
                )
            return False
        return True

    def _validate_bearer_auth(self, started: float, method: str, path: str) -> bool:
        if not self._owner.require_auth:
            return True
        auth_hdr = (self.headers.get("Authorization") or "").strip()
        x_api_key = (self.headers.get("x-api-key") or "").strip()
        expected = self._owner.api_key
        bearer_token = ""
        if auth_hdr.lower().startswith("bearer "):
            bearer_token = auth_hdr[7:].strip()
        bearer_ok = (
            bool(bearer_token)
            and bool(expected)
            and hmac.compare_digest(bearer_token, expected)
        )
        x_api_key_ok = (
            bool(x_api_key)
            and bool(expected)
            and hmac.compare_digest(x_api_key, expected)
        )
        if not (bearer_ok or x_api_key_ok):
            self._drain_small_request_body()
            if _is_anthropic_messages_path(path):
                msg = (
                    "Invalid or missing API key. Provide a valid x-api-key "
                    "or Authorization: Bearer header."
                )
                self._owner.record_log(
                    method=method,
                    path=path,
                    status=401,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error="Invalid or missing API key",
                    headers=self.headers,
                )
                self._send_anthropic_error(401, msg, err_type="authentication_error")
            else:
                msg = (
                    "Incorrect API key provided or missing Authorization: Bearer "
                    "or x-api-key header."
                )
                self._owner.record_log(
                    method=method,
                    path=path,
                    status=401,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error="Invalid or missing Bearer token",
                    headers=self.headers,
                )
                self._send_openai_error(
                    401, msg, err_type="invalid_request_error", code="invalid_api_key"
                )
            return False
        return True

    def do_OPTIONS(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "OPTIONS", path):
            return
        if not self._validate_origin(started, "OPTIONS", path):
            return
        if not path.startswith("/v1/"):
            msg = f"Unknown endpoint: {path}"
            self._owner.record_log(
                method="OPTIONS",
                path=path,
                status=404,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(404, msg, code="not_found")
            return
        if not self._owner.cors_enabled:
            msg = "CORS is disabled on the HUGUR Local OpenAI Server."
            self._owner.record_log(
                method="OPTIONS",
                path=path,
                status=403,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="CORS disabled",
                headers=self.headers,
            )
            self._send_openai_error(
                403, msg, err_type="permission_error", code="cors_disabled"
            )
            return
        if not self._validate_origin(started, "OPTIONS", path):
            return
        self._owner.record_log(
            method="OPTIONS",
            path=path,
            status=204,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            headers=self.headers,
        )
        try:
            self.send_response(204)
            self._emit_cors_headers()
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "GET", path):
            return
        if path in ("/v1/models", "/v1/models/"):
            if not self._validate_bearer_auth(started, "GET", path):
                return
            if not self._validate_origin(started, "GET", path):
                return
            models_payload = self._owner.list_openai_models()
            self._owner.record_log(
                method="GET",
                path="/v1/models",
                status=200,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                headers=self.headers,
                response_payload=models_payload,
            )
            self._send_openai_json(models_payload, status=200)
            return
        if path.startswith("/v1/models/"):
            if not self._validate_bearer_auth(started, "GET", path):
                return
            if not self._validate_origin(started, "GET", path):
                return
            requested_id = urllib.parse.unquote(path[len("/v1/models/") :]).strip()
            models_payload = self._owner.list_openai_models()
            matched = next(
                (
                    m
                    for m in models_payload.get("data", [])
                    if m.get("id", "").lower() == requested_id.lower()
                ),
                None,
            )
            if matched:
                self._owner.record_log(
                    method="GET",
                    path=path,
                    model=matched.get("id", ""),
                    status=200,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    headers=self.headers,
                )
                self._send_openai_json(matched, status=200)
            else:
                msg = f"The model '{requested_id}' does not exist."
                self._owner.record_log(
                    method="GET",
                    path=path,
                    model=requested_id,
                    status=404,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    error=msg,
                    headers=self.headers,
                )
                self._send_openai_error(404, msg, code="model_not_found")
            return
        if path.startswith("/v1/responses/"):
            raw_id = path[len("/v1/responses/") :].rstrip("/")
            response_id = urllib.parse.unquote(raw_id).strip()
            if response_id and "/" not in response_id:
                if not self._validate_bearer_auth(started, "GET", path):
                    return
                if not self._validate_origin(started, "GET", path):
                    return
                stored = self._owner.get_stored_response(response_id)
                if stored is not None:
                    resp_obj = stored["response"]
                    self._owner.record_log(
                        method="GET",
                        path=path,
                        model=str(resp_obj.get("model") or ""),
                        status=200,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        headers=self.headers,
                        response_payload=resp_obj,
                    )
                    self._send_openai_json(resp_obj, status=200)
                else:
                    msg = f"Response '{response_id}' not found."
                    err_payload = {
                        "error": {
                            "message": msg,
                            "type": "invalid_request_error",
                            "param": "response_id",
                            "code": "response_not_found",
                        }
                    }
                    self._owner.record_log(
                        method="GET",
                        path=path,
                        status=404,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        error=msg,
                        headers=self.headers,
                        response_payload=err_payload,
                    )
                    self._send_openai_error(
                        404, msg, param="response_id", code="response_not_found"
                    )
                return

        msg = f"Unknown endpoint: {path}"
        self._owner.record_log(
            method="GET",
            path=path,
            status=404,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error=msg,
            headers=self.headers,
        )
        self._send_openai_error(404, msg, code="not_found")

    def do_DELETE(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "DELETE", path):
            return
        if path.startswith("/v1/responses/"):
            raw_id = path[len("/v1/responses/") :].rstrip("/")
            response_id = urllib.parse.unquote(raw_id).strip()
            if response_id and "/" not in response_id:
                if not self._validate_bearer_auth(started, "DELETE", path):
                    return
                if not self._validate_origin(started, "DELETE", path):
                    return
                deleted = self._owner.delete_stored_response(response_id)
                if deleted:
                    del_payload = {
                        "id": response_id,
                        "object": "response.deleted",
                        "deleted": True,
                    }
                    self._owner.record_log(
                        method="DELETE",
                        path=path,
                        status=200,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        headers=self.headers,
                        response_payload=del_payload,
                    )
                    self._send_openai_json(del_payload, status=200)
                else:
                    msg = f"Response '{response_id}' not found."
                    err_payload = {
                        "error": {
                            "message": msg,
                            "type": "invalid_request_error",
                            "param": "response_id",
                            "code": "response_not_found",
                        }
                    }
                    self._owner.record_log(
                        method="DELETE",
                        path=path,
                        status=404,
                        latency_ms=(time.perf_counter() - started) * 1000.0,
                        error=msg,
                        headers=self.headers,
                        response_payload=err_payload,
                    )
                    self._send_openai_error(
                        404, msg, param="response_id", code="response_not_found"
                    )
                return

        msg = f"Unknown endpoint: {path}"
        self._owner.record_log(
            method="DELETE",
            path=path,
            status=404,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            error=msg,
            headers=self.headers,
        )
        self._send_openai_error(404, msg, code="not_found")

    def do_POST(self) -> None:
        started = time.perf_counter()
        path = urllib.parse.urlparse(self.path).path
        if not self._validate_host(started, "POST", path):
            return
        if path in ("/v1/chat/completions", "/v1/chat/completions/"):
            norm_path = "/v1/chat/completions"
        elif path in ("/v1/responses", "/v1/responses/"):
            norm_path = "/v1/responses"
        elif path in ("/v1/embeddings", "/v1/embeddings/"):
            norm_path = "/v1/embeddings"
        elif path in ("/v1/messages", "/v1/messages/"):
            norm_path = "/v1/messages"
        else:
            self._drain_small_request_body()
            msg = f"Unknown endpoint: {path}"
            self._owner.record_log(
                method="POST",
                path=path,
                status=404,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            self._send_openai_error(404, msg, code="not_found")
            return
        if not self._validate_bearer_auth(started, "POST", norm_path):
            return
        if not self._validate_origin(started, "POST", norm_path):
            return
        if not self._validate_json_content_type(started, "POST", norm_path):
            return

        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length > _MAX_REQUEST_BODY:
            msg = "Request body exceeds maximum allowed size."
            self._owner.record_log(
                method="POST",
                path=norm_path,
                status=413,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error=msg,
                headers=self.headers,
            )
            if _is_anthropic_messages_path(norm_path):
                self._send_anthropic_error(413, msg, err_type="request_too_large")
            else:
                self._send_openai_error(413, msg, code="payload_too_large")
            return

        try:
            self._body_consumed = True
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            body = json.loads(raw_body)
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except Exception as exc:
            msg = f"Invalid JSON payload: {exc}"
            self._owner.record_log(
                method="POST",
                path=norm_path,
                status=400,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                error="Invalid JSON payload",
                headers=self.headers,
            )
            if _is_anthropic_messages_path(norm_path):
                self._send_anthropic_error(400, msg, err_type="invalid_request_error")
            else:
                self._send_openai_error(400, msg, code="invalid_json")
            return

        if norm_path == "/v1/embeddings":
            self._handle_embeddings(started, body)
            return
        if norm_path == "/v1/messages":
            self._handle_anthropic_messages(started, body)
            return
        if norm_path == "/v1/responses":
            self._handle_responses(started, body)
            return
        self._handle_chat_completions(started, body)


class OpenAILocalServer:
    """Lifecycle-managed loopback OpenAI-compatible HTTP server (127.0.0.1)."""

    def __init__(
        self,
        config_path: Path | None = None,
        payload_cache_max: int = _OPENAI_PAYLOAD_CACHE_MAX,
        payload_max_bytes: int = _OPENAI_PAYLOAD_MAX_BYTES,
        responses_store_max: int = _OPENAI_RESPONSES_STORE_MAX,
        responses_store_max_bytes: int = _OPENAI_RESPONSES_STORE_MAX_BYTES,
        responses_store_ttl: float = _OPENAI_RESPONSES_STORE_TTL_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self._logs_lock = threading.Lock()
        self._responses_lock = threading.Lock()
        self._config_path = config_path or (
            Path.home() / ".pai" / "local_server_config.json"
        )
        self._logs: deque = deque(maxlen=_OPENAI_LOG_BUFFER_MAX)
        self._payloads: OrderedDict[int, dict[str, Any]] = OrderedDict()
        self._payload_cache_max: int = max(1, int(payload_cache_max))
        self._payload_max_bytes: int = max(256, int(payload_max_bytes))
        self._responses_store: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._responses_store_max: int = max(1, int(responses_store_max))
        self._responses_store_max_bytes: int = max(1024, int(responses_store_max_bytes))
        self._responses_store_ttl: float = max(0.05, float(responses_store_ttl))
        self._responses_store_bytes: int = 0
        self._log_seq: int = 0
        self._cleared_at_seq: int = 0
        self._httpd: _LoopbackOpenAIHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._bound_port: int | None = None
        self._last_error: str = ""
        self._suggested_port: int | None = None

        self.host: str = HOST  # Strictly 127.0.0.1 (Threat T21)
        self.port: int = _OPENAI_DEFAULT_PORT
        self.require_auth: bool = True
        self.api_key: str = _generate_local_openai_api_key()
        self.cors_enabled: bool = False
        self.cors_allowed_origins: list[str] = []
        self.auto_start: bool = False
        self._load_config()

    def _load_config(self) -> None:
        try:
            if self._config_path.is_file():
                raw = json.loads(self._config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    p = int(raw.get("port", _OPENAI_DEFAULT_PORT))
                    if 1024 <= p <= 65535:
                        self.port = p
                    self.require_auth = bool(raw.get("require_auth", True))
                    key = str(raw.get("api_key") or "").strip()
                    if key:
                        self.api_key = key
                    self.cors_enabled = bool(raw.get("cors_enabled", False))
                    raw_origins = raw.get("cors_allowed_origins")
                    if isinstance(raw_origins, list):
                        self.cors_allowed_origins = [
                            str(o).strip()
                            for o in raw_origins
                            if isinstance(o, str) and _parse_http_origin(o) is not None
                        ]
                    self.auto_start = bool(raw.get("auto_start", False))
        except Exception:
            _log.debug(
                "OpenAILocalServer._load_config fallback to defaults", exc_info=True
            )

    def _save_config(self) -> None:
        try:
            payload = {
                "port": self.port,
                "require_auth": self.require_auth,
                "api_key": self.api_key,
                "cors_enabled": self.cors_enabled,
                "cors_allowed_origins": list(self.cors_allowed_origins),
                "auto_start": self.auto_start,
            }
            _atomic_io_mod.atomic_write_json(
                self._config_path,
                payload,
                indent=2,
                ensure_ascii=True,
                mode=0o600,
            )
        except Exception:
            _log.warning("OpenAILocalServer._save_config failed", exc_info=True)

    @property
    def is_running(self) -> bool:
        return (
            self._httpd is not None
            and self._thread is not None
            and self._thread.is_alive()
        )

    def list_openai_models(self) -> dict[str, Any]:
        """Return OpenAI /v1/models payload from Ollama + installed GGUF sidecar models."""
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        now_ts = int(time.time())

        try:
            installed_local, _ = get_all_installed_local_models()
        except Exception:
            installed_local = []

        for m in installed_local:
            if not isinstance(m, dict):
                continue
            if m.get("model_type") == "image" or m.get("runtime") == "sd.cpp":
                continue
            name = str(m.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            items.append(
                {
                    "id": name,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "hugur-local",
                }
            )

        try:
            gguf_models = _get_active_sidecar_manager().list_installed_gguf_models()
        except Exception:
            gguf_models = []

        for gm in gguf_models:
            if not isinstance(gm, dict):
                continue
            name = str(gm.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            items.append(
                {
                    "id": name,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "hugur-llama-cpp",
                }
            )

        return {"object": "list", "data": items}

    def _evict_expired_responses_locked(self, now: float) -> None:
        """Evict expired entries from the in-memory Responses store (caller holds _responses_lock)."""
        expired_ids = [
            rid
            for rid, rec in self._responses_store.items()
            if rec.get("expires_at", 0.0) <= now
        ]
        for rid in expired_ids:
            removed = self._responses_store.pop(rid, None)
            if removed is not None:
                self._responses_store_bytes = max(
                    0, self._responses_store_bytes - int(removed.get("size_bytes", 0))
                )

    def store_response(
        self,
        response_id: str,
        response_obj: dict[str, Any],
        ollama_messages: list[dict[str, Any]],
        passthrough_messages: list[dict[str, Any]],
    ) -> bool:
        """Store a Responses API turn strictly in memory with LRU, entry-count, byte-cap, and TTL bounds."""
        rid = str(response_id or "").strip()
        if not rid:
            return False
        record_payload: dict[str, Any] = {
            "response": copy.deepcopy(response_obj),
            "ollama_messages": copy.deepcopy(ollama_messages),
            "passthrough_messages": copy.deepcopy(passthrough_messages),
        }
        try:
            entry_bytes = len(
                json.dumps(record_payload, ensure_ascii=False).encode("utf-8")
            )
        except (TypeError, ValueError):
            return False
        if entry_bytes > self._responses_store_max_bytes:
            return False

        now = time.monotonic()
        with self._responses_lock:
            self._evict_expired_responses_locked(now)
            existing = self._responses_store.pop(rid, None)
            if existing is not None:
                self._responses_store_bytes = max(
                    0, self._responses_store_bytes - int(existing.get("size_bytes", 0))
                )
            while self._responses_store and (
                len(self._responses_store) >= self._responses_store_max
                or self._responses_store_bytes + entry_bytes
                > self._responses_store_max_bytes
            ):
                _evicted_id, evicted_rec = self._responses_store.popitem(last=False)
                self._responses_store_bytes = max(
                    0,
                    self._responses_store_bytes - int(evicted_rec.get("size_bytes", 0)),
                )
            record_payload["expires_at"] = now + self._responses_store_ttl
            record_payload["size_bytes"] = entry_bytes
            self._responses_store[rid] = record_payload
            self._responses_store.move_to_end(rid)
            self._responses_store_bytes += entry_bytes
            return True

    def get_stored_response(self, response_id: str) -> dict[str, Any] | None:
        """Retrieve a non-expired response record by ID, touching LRU order."""
        rid = str(response_id or "").strip()
        if not rid:
            return None
        now = time.monotonic()
        with self._responses_lock:
            self._evict_expired_responses_locked(now)
            rec = self._responses_store.get(rid)
            if rec is None:
                return None
            self._responses_store.move_to_end(rid)
            return {
                "response": copy.deepcopy(rec["response"]),
                "ollama_messages": copy.deepcopy(rec["ollama_messages"]),
                "passthrough_messages": copy.deepcopy(rec["passthrough_messages"]),
            }

    def delete_stored_response(self, response_id: str) -> bool:
        """Delete a stored response record by ID, returning True if it existed."""
        rid = str(response_id or "").strip()
        if not rid:
            return False
        now = time.monotonic()
        with self._responses_lock:
            self._evict_expired_responses_locked(now)
            removed = self._responses_store.pop(rid, None)
            if removed is None:
                return False
            self._responses_store_bytes = max(
                0, self._responses_store_bytes - int(removed.get("size_bytes", 0))
            )
            return True

    def record_log(
        self,
        method: str,
        path: str,
        status: int,
        latency_ms: float,
        model: str = "",
        stream: bool = False,
        token_estimate: int = 0,
        error: str = "",
        headers: Any = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int | None = None,
        finish_reason: str = "",
        tool_call_count: int = 0,
        request_payload: Any = None,
        response_payload: Any = None,
        response_truncated_hint: bool = False,
    ) -> dict[str, Any]:
        p_tokens = max(0, int(prompt_tokens or 0))
        c_tokens = max(0, int(completion_tokens or 0))
        if total_tokens is not None:
            t_tokens = max(0, int(total_tokens))
        elif p_tokens > 0 or c_tokens > 0:
            t_tokens = p_tokens + c_tokens
        else:
            t_tokens = max(0, int(token_estimate or 0))
        est_tokens = max(0, int(token_estimate or t_tokens))

        has_payload = request_payload is not None or response_payload is not None
        payload_record: dict[str, Any] | None = None
        if has_payload:
            req_val, req_trunc, req_bytes = _sanitize_and_bound_openai_payload(
                request_payload, max_bytes=self._payload_max_bytes
            )
            resp_val, resp_trunc, resp_bytes = _sanitize_and_bound_openai_payload(
                response_payload,
                max_bytes=self._payload_max_bytes,
                force_truncated=response_truncated_hint,
            )
            payload_record = {
                "request_payload": req_val,
                "response_payload": resp_val,
                "request_truncated": req_trunc,
                "response_truncated": resp_trunc,
                "request_bytes": req_bytes,
                "response_bytes": resp_bytes,
            }

        with self._logs_lock:
            self._log_seq += 1
            entry_id = self._log_seq
            entry = {
                "id": entry_id,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "time_display": time.strftime("%H:%M:%S"),
                "method": method,
                "path": path,
                "model": model or "",
                "stream": bool(stream),
                "status": int(status),
                "status_text": _OPENAI_HTTP_STATUS_TEXT.get(int(status), str(status)),
                "latency_ms": round(max(0.0, float(latency_ms)), 1),
                "token_estimate": est_tokens,
                "prompt_tokens": p_tokens,
                "completion_tokens": c_tokens,
                "total_tokens": t_tokens,
                "finish_reason": str(finish_reason or ""),
                "tool_call_count": max(0, int(tool_call_count or 0)),
                "has_payload": has_payload,
                "error": _scrub_openai_secrets_in_text(error or ""),
                "headers": _redact_openai_request_headers(headers),
            }
            self._logs.append(entry)
            if payload_record is not None:
                self._payloads[entry_id] = payload_record
                self._payloads.move_to_end(entry_id)
                while len(self._payloads) > self._payload_cache_max:
                    self._payloads.popitem(last=False)
            return entry

    def get_log_detail(self, log_id: int) -> dict[str, Any] | None:
        """Return full metadata, redacted headers, and cached payloads for a single log ID."""
        target_id = int(log_id)
        with self._logs_lock:
            entry = next((e for e in self._logs if e["id"] == target_id), None)
            if entry is None:
                return None
            detail = dict(entry)
            cached = self._payloads.get(target_id)
            if cached is not None:
                self._payloads.move_to_end(target_id)
                detail["payload_evicted"] = False
                detail["request_payload"] = cached["request_payload"]
                detail["response_payload"] = cached["response_payload"]
                detail["request_truncated"] = cached["request_truncated"]
                detail["response_truncated"] = cached["response_truncated"]
                detail["request_bytes"] = cached["request_bytes"]
                detail["response_bytes"] = cached["response_bytes"]
            else:
                detail["payload_evicted"] = bool(entry.get("has_payload", False))
                detail["request_payload"] = None
                detail["response_payload"] = None
                detail["request_truncated"] = False
                detail["response_truncated"] = False
                detail["request_bytes"] = 0
                detail["response_bytes"] = 0
            return detail

    def get_logs(
        self,
        status_filter: str = "all",
        limit: int = 200,
        after_id: int | None = None,
        include_headers: bool = True,
    ) -> dict[str, Any]:
        with self._logs_lock:
            latest_id = self._log_seq
            total = len(self._logs)
            if after_id is not None and after_id == latest_id:
                return {
                    "success": True,
                    "total": total,
                    "count": 0,
                    "latest_id": latest_id,
                    "reset": False,
                    "logs": [],
                }
            cleared_at_seq = self._cleared_at_seq
            all_entries = list(self._logs)
        reset = after_id is not None and (
            after_id > latest_id or (cleared_at_seq > 0 and after_id <= cleared_at_seq)
        )
        effective_after_id = None if reset else after_id
        max_items = max(0, int(limit))
        filtered: list[dict[str, Any]] = []
        if max_items > 0:
            # Newest first for live log table
            for entry in reversed(all_entries):
                if effective_after_id is not None and entry["id"] <= effective_after_id:
                    break
                if status_filter == "2xx":
                    if not (200 <= entry["status"] < 300):
                        continue
                elif status_filter in ("err", "error", "4xx", "5xx", "4xx/5xx"):
                    if entry["status"] < 400:
                        continue
                filtered.append(entry)
                if len(filtered) >= max_items:
                    break
        if not include_headers:
            filtered = [
                {k: v for k, v in entry.items() if k != "headers"} for entry in filtered
            ]
        return {
            "success": True,
            "total": total,
            "count": len(filtered),
            "latest_id": latest_id,
            "reset": reset,
            "logs": filtered,
        }

    def clear_logs(self) -> dict[str, Any]:
        with self._logs_lock:
            self._logs.clear()
            self._payloads.clear()
            self._cleared_at_seq = self._log_seq
        return {"success": True, "total": 0}

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            running = self.is_running
            active_port = (
                self._bound_port if running and self._bound_port else self.port
            )
            return {
                "success": True,
                "running": running,
                "host": self.host,
                "port": active_port,
                "configured_port": self.port,
                "base_url": f"http://{self.host}:{active_port}/v1",
                "require_auth": self.require_auth,
                "api_key": self.api_key,
                "api_key_masked": _mask_local_openai_api_key(self.api_key),
                "cors_enabled": self.cors_enabled,
                "auto_start": self.auto_start,
                "last_error": self._last_error,
                "suggested_port": self._suggested_port,
                "log_count": len(self._logs),
            }

    @staticmethod
    def _stop_listener(
        httpd: _LoopbackOpenAIHTTPServer | None,
        thread: threading.Thread | None,
    ) -> None:
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                _log.debug(
                    "OpenAILocalServer._stop_listener: httpd.shutdown failed",
                    exc_info=True,
                )
            try:
                httpd.server_close()
            except Exception:
                _log.debug(
                    "OpenAILocalServer._stop_listener: httpd.server_close failed",
                    exc_info=True,
                )
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=2.0)

    def _apply_staged_config(self, staged_config: dict[str, Any]) -> None:
        if "require_auth" in staged_config:
            self.require_auth = bool(staged_config["require_auth"])
        if "cors_enabled" in staged_config:
            self.cors_enabled = bool(staged_config["cors_enabled"])
        if "cors_allowed_origins" in staged_config:
            self.cors_allowed_origins = list(staged_config["cors_allowed_origins"])
        if "auto_start" in staged_config:
            self.auto_start = bool(staged_config["auto_start"])
        if "api_key" in staged_config:
            self.api_key = str(staged_config["api_key"])

    def _unlocked_start(
        self,
        target_port: int,
        staged_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Bind target_port before stopping any active listener (caller holds self._lock)."""
        if self.is_running and self._bound_port == target_port:
            if staged_config is not None:
                self._apply_staged_config(staged_config)
                self._save_config()
            self._last_error = ""
            self._suggested_port = None
            return self._unlocked_status()

        try:
            new_httpd = _LoopbackOpenAIHTTPServer(
                (self.host, target_port), OpenAILocalHandler, self
            )
        except OSError as exc:
            is_conflict = (
                exc.errno in (errno.EADDRINUSE, 10048, 10013)
                or getattr(exc, "winerror", None) in (10048, 10013)
                or "address already in use" in str(exc).lower()
            )
            alt_port = _find_free_loopback_port(target_port) if is_conflict else None
            err_msg = (
                f"Port {target_port} is already in use on {self.host}. Switch to port {alt_port}?"
                if is_conflict and alt_port
                else f"Failed to bind {self.host}:{target_port}: {exc}"
            )
            self._last_error = err_msg
            self._suggested_port = alt_port
            status = self._unlocked_status()
            status.update(
                {
                    "success": False,
                    "port_conflict": is_conflict,
                    "suggested_port": alt_port,
                    "error": err_msg,
                }
            )
            return status

        old_httpd = self._httpd
        old_thread = self._thread

        if staged_config is not None:
            self._apply_staged_config(staged_config)
        self.port = target_port
        self._bound_port = int(new_httpd.server_address[1])
        self._httpd = new_httpd
        self._last_error = ""
        self._suggested_port = None
        new_thread = threading.Thread(
            target=new_httpd.serve_forever,
            name=f"hugur-openai-loopback-{self._bound_port}",
            daemon=True,
        )
        self._thread = new_thread
        new_thread.start()
        self._save_config()

        # Close the superseded listener cleanly after swapping references
        self._stop_listener(old_httpd, old_thread)
        return self._unlocked_status()

    def start(self, port: Any | None = None) -> dict[str, Any]:
        with self._lock:
            target_port = self.port
            if port is not None and str(port).strip() != "":
                try:
                    parsed = int(port)
                    if not (1024 <= parsed <= 65535):
                        return {
                            "success": False,
                            "running": self.is_running,
                            "error": "Port must be between 1024 and 65535.",
                        }
                    target_port = parsed
                except (TypeError, ValueError):
                    return {
                        "success": False,
                        "running": self.is_running,
                        "error": "Port must be a valid integer.",
                    }

            return self._unlocked_start(target_port)

    def _unlocked_stop(self) -> None:
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        self._bound_port = None
        self._stop_listener(httpd, thread)

    def _unlocked_status(self) -> dict[str, Any]:
        running = self.is_running
        active_port = self._bound_port if running and self._bound_port else self.port
        return {
            "success": True,
            "running": running,
            "host": self.host,
            "port": active_port,
            "configured_port": self.port,
            "base_url": f"http://{self.host}:{active_port}/v1",
            "require_auth": self.require_auth,
            "api_key": self.api_key,
            "api_key_masked": _mask_local_openai_api_key(self.api_key),
            "cors_enabled": self.cors_enabled,
            "auto_start": self.auto_start,
            "last_error": self._last_error,
            "suggested_port": self._suggested_port,
            "log_count": len(self._logs),
        }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._unlocked_stop()
            self._last_error = ""
            self._suggested_port = None
            return self._unlocked_status()

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            was_running = self.is_running
            new_port = self.port
            port_changed = False
            if (
                "port" in updates
                and updates["port"] is not None
                and str(updates["port"]).strip() != ""
            ):
                try:
                    parsed = int(updates["port"])
                    if not (1024 <= parsed <= 65535):
                        return {
                            "success": False,
                            "running": was_running,
                            "error": "Port must be between 1024 and 65535.",
                        }
                    if parsed != self.port:
                        new_port = parsed
                        port_changed = True
                except (TypeError, ValueError):
                    return {
                        "success": False,
                        "running": was_running,
                        "error": "Port must be a valid integer.",
                    }

            staged_config: dict[str, Any] = {}
            if "require_auth" in updates:
                staged_config["require_auth"] = bool(updates["require_auth"])
            if "cors_enabled" in updates:
                staged_config["cors_enabled"] = bool(updates["cors_enabled"])
            if "cors_allowed_origins" in updates and isinstance(
                updates["cors_allowed_origins"], list
            ):
                staged_config["cors_allowed_origins"] = [
                    str(o).strip()
                    for o in updates["cors_allowed_origins"]
                    if isinstance(o, str) and _parse_http_origin(o) is not None
                ]
            if "auto_start" in updates:
                staged_config["auto_start"] = bool(updates["auto_start"])
            if updates.get("rotate_key"):
                staged_config["api_key"] = _generate_local_openai_api_key()

            if was_running and port_changed:
                # Bind-before-swap under the same lock; commit staged fields only on bind success
                return self._unlocked_start(new_port, staged_config=staged_config)

            self._apply_staged_config(staged_config)
            if port_changed:
                self.port = new_port
                self._last_error = ""
                self._suggested_port = None
            self._save_config()
            return self._unlocked_status()


_openai_local_server = _LazySingletonProxy(OpenAILocalServer)
