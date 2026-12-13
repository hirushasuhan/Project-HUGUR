"""Regression & negative-control tests for unified bridge /v1/* OpenAI-compatible routes (Threat T56).

Verifies:
1. Fixed preferred port binding (default 8765) and automatic fallback to ephemeral port 0 when occupied.
2. Disabled /v1/* routes return HTTP 404 while /api/* desktop routes continue operating normally.
3. Route-scoped Bearer API key authentication (401 on missing/wrong key, 200 on valid Bearer key,
   and optional require_key=False mode).
4. Route-scoped CORS isolation: enabling /v1/* CORS allows external browser origins on /v1/*
   while /api/* and /generated_images/* continue returning HTTP 403 and never emit /v1/* CORS headers.
5. GET /v1/models and POST /v1/chat/completions (both streaming SSE and non-streaming) backed by
   Ollama and SidecarRuntimeManager.query_llama_cpp.
6. Bounded 500-entry /v1/* request log ring buffer served via GET /api/settings/api-logs with
   Authorization token redaction and clear support.
"""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap
except ImportError:
    try:
        import tests._bootstrap
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server
import desktop.desktop_launcher as desktop_launcher
from desktop.bridge_server import (
    PAIBridgeHandler,
    PAI_BRIDGE_TOKEN,
    bind_bridge_server,
    clear_v1_request_logs,
    get_local_api_config,
    get_v1_request_logs,
    save_local_api_config,
)


class _FakeStreamResponse:
    """Minimal context-manager HTTP response stub for streaming Ollama NDJSON."""

    def __init__(self, lines: list[bytes]):
        self._buf = io.BytesIO(b"".join(lines))

    def readline(self) -> bytes:
        return self._buf.readline()

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestFixedPortBindingAndFallback(unittest.TestCase):
    """Requirement 1: Preferred fixed port with fallback to port 0 only if occupied."""

    def test_bind_preferred_port_when_free_and_fallback_when_occupied(self):
        # Find an unused loopback port to act as the preferred port
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
        probe.close()

        # 1. Preferred port is free -> binds exact preferred port
        srv1, bound1, fallback1 = bind_bridge_server(preferred_port=free_port)
        try:
            self.assertEqual(bound1, free_port)
            self.assertFalse(fallback1)

            # 2. Preferred port is now occupied -> falls back to ephemeral port != free_port
            srv2, bound2, fallback2 = bind_bridge_server(preferred_port=free_port)
            try:
                self.assertTrue(fallback2)
                self.assertNotEqual(bound2, free_port)
                self.assertGreater(bound2, 0)
            finally:
                srv2.server_close()
        finally:
            srv1.server_close()

    def test_desktop_launcher_uses_preferred_port_from_config(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
        probe.close()

        with tempfile.TemporaryDirectory() as td, patch.dict(
            os.environ, {"HUGUR_CONFIG_DIR": td, "PAI_CONFIG_DIR": td}
        ):
            save_local_api_config({"port": free_port})
            ok, srv, bound_port, tok = desktop_launcher.start_bridge_server()
            try:
                self.assertTrue(ok)
                self.assertIsNotNone(srv)
                self.assertEqual(bound_port, free_port)
                self.assertEqual(tok, PAI_BRIDGE_TOKEN)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()

    def test_windows_bridge_server_enforces_exclusive_bind(self):
        """Negative control: on Windows, bridge server must not set SO_REUSEADDR and must set SO_EXCLUSIVEADDRUSE."""
        recorded_opts: list[tuple[int, int, int]] = []
        is_real_windows = os.name == "nt"
        fake_excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", -5)
        real_setsockopt = socket.socket.setsockopt

        def _spy_setsockopt(sock_self, level, optname, value):
            recorded_opts.append((level, optname, value))
            # On non-Windows hosts, fake SO_EXCLUSIVEADDRUSE (-5) is not a valid kernel option
            if not is_real_windows and optname == fake_excl:
                return None
            return real_setsockopt(sock_self, level, optname, value)

        with patch.object(bridge_server.os, "name", "nt"), patch.object(
            bridge_server.socket, "SO_EXCLUSIVEADDRUSE", fake_excl, create=True
        ), patch.object(socket.socket, "setsockopt", _spy_setsockopt):
            srv, bound_port, used_fb = bind_bridge_server(preferred_port=0)
            try:
                self.assertFalse(srv.allow_reuse_address)
                self.assertGreater(bound_port, 0)
                self.assertFalse(used_fb)
                self.assertIn((socket.SOL_SOCKET, fake_excl, 1), recorded_opts)
                self.assertNotIn((socket.SOL_SOCKET, socket.SO_REUSEADDR, 1), recorded_opts)
            finally:
                srv.server_close()


class TestLocalOpenAIBridgeRoutes(unittest.TestCase):
    """Requirements 2-4 & Security Guardrails (Threat T56)."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._env_patch = patch.dict(
            os.environ,
            {"HUGUR_CONFIG_DIR": self._tmpdir.name, "PAI_CONFIG_DIR": self._tmpdir.name},
        )
        self._env_patch.start()
        clear_v1_request_logs()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        clear_v1_request_logs()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def _api_request(self, path: str, method: str = "GET", payload: dict | None = None, extra_headers: dict | None = None):
        headers = {"X-HUGUR-Token": PAI_BRIDGE_TOKEN}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        return urllib.request.urlopen(req, timeout=5)

    def test_disabled_v1_returns_404_while_api_routes_work(self):
        # Default state is disabled
        req = urllib.request.Request(f"{self.base_url}/v1/models")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 404)

        # Internal /api/* route still operates normally
        with self._api_request("/api/settings/local-api") as resp:
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["success"])
            self.assertFalse(body["enabled"])

    def test_bearer_auth_and_v1_models(self):
        cfg = save_local_api_config({"enabled": True, "require_key": True})
        api_key = cfg["api_key"]

        # Negative control: missing Bearer key -> 401
        req_no_auth = urllib.request.Request(f"{self.base_url}/v1/models")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_no_auth, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

        # Negative control: wrong Bearer key -> 401
        wrong_key = "sk-" + "wrong" + "0" * 16
        req_wrong = urllib.request.Request(
            f"{self.base_url}/v1/models",
            headers={"Authorization": f"Bearer {wrong_key}"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_wrong, timeout=5)
        self.assertEqual(ctx2.exception.code, 401)

        # Valid Bearer key -> 200 OpenAI list
        fake_models = ([{"name": "qwen2.5-coder:7b", "size_gb": 4.7}], True)
        with patch.object(bridge_server, "get_all_installed_local_models", return_value=fake_models):
            req_ok = urllib.request.Request(
                f"{self.base_url}/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["object"], "list")
                ids = [m["id"] for m in data["data"]]
                self.assertIn("qwen2.5-coder:7b", ids)

    def test_cors_isolation_between_v1_and_api_routes(self):
        cfg = save_local_api_config({"enabled": True, "require_key": True, "cors_enabled": True})
        api_key = cfg["api_key"]
        ext_origin = "https://external-ide.example.com"

        # 1. External origin allowed on /v1/models OPTIONS & GET when /v1/* CORS enabled
        opt_v1 = urllib.request.Request(
            f"{self.base_url}/v1/models",
            headers={"Origin": ext_origin},
            method="OPTIONS",
        )
        with urllib.request.urlopen(opt_v1, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), ext_origin)
            self.assertNotIn("X-PAI-Token", resp.headers.get("Access-Control-Allow-Headers", ""))

        with patch.object(bridge_server, "get_all_installed_local_models", return_value=([], True)):
            get_v1 = urllib.request.Request(
                f"{self.base_url}/v1/models",
                headers={"Origin": ext_origin, "Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(get_v1, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), ext_origin)

        # 2. Negative control: External origin STILL returns 403 on /api/* even with /v1/* CORS ON
        api_req = urllib.request.Request(
            f"{self.base_url}/api/settings/local-api",
            headers={"Origin": ext_origin, "X-HUGUR-Token": PAI_BRIDGE_TOKEN},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(api_req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        self.assertIsNone(ctx.exception.headers.get("Access-Control-Allow-Origin"))

        # 3. Negative control: External origin STILL returns 403 on /generated_images/*
        img_req = urllib.request.Request(
            f"{self.base_url}/generated_images/test.png",
            headers={"Origin": ext_origin, "X-HUGUR-Token": PAI_BRIDGE_TOKEN},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_img:
            urllib.request.urlopen(img_req, timeout=5)
        self.assertEqual(ctx_img.exception.code, 403)
        self.assertIsNone(ctx_img.exception.headers.get("Access-Control-Allow-Origin"))

    def test_v1_chat_completions_streaming_ollama(self):
        cfg = save_local_api_config({"enabled": True, "require_key": True})
        api_key = cfg["api_key"]

        stream_lines = [
            json.dumps({"message": {"role": "assistant", "content": "Hello "}, "done": False}).encode("utf-8") + b"\n",
            json.dumps({"message": {"role": "assistant", "content": "world!"}, "done": True}).encode("utf-8") + b"\n",
        ]
        real_urlopen = urllib.request.urlopen

        def _fake_urlopen(req, *args, **kwargs):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.startswith("http://127.0.0.1:11434/api/chat"):
                return _FakeStreamResponse(stream_lines)
            return real_urlopen(req, *args, **kwargs)

        with patch.object(
            bridge_server,
            "get_all_installed_local_models",
            return_value=([{"name": "qwen2.5-coder:7b", "size_gb": 4.7}], True),
        ), patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen):
            payload = {
                "model": "qwen2.5-coder:7b",
                "messages": [{"role": "user", "content": "Say hello"}],
                "stream": True,
            }
            req = urllib.request.Request(
                f"{self.base_url}/v1/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with real_urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                raw_sse = resp.read().decode("utf-8")
                self.assertIn("data: [DONE]", raw_sse)
                self.assertIn("Hello ", raw_sse)
                self.assertIn("world!", raw_sse)

    def test_v1_chat_completions_llama_cpp_sidecar(self):
        cfg = save_local_api_config({"enabled": True, "require_key": False})
        self.assertTrue(cfg["enabled"])

        fake_sc = MagicMock()
        fake_sc.list_installed_gguf_models.return_value = [
            {"name": "ternary-bonsai-2.5-27b-q2_0", "path": "/tmp/fake.gguf"}
        ]
        fake_sc.query_llama_cpp.return_value = (True, "Sidecar reply ok")

        with patch.object(bridge_server, "_get_active_sidecar_manager", return_value=fake_sc), patch.object(
            bridge_server, "get_all_installed_local_models", return_value=([], False)
        ):
            payload = {
                "model": "ternary-bonsai-2.5-27b-q2_0",
                "messages": [{"role": "user", "content": "Ping"}],
                "stream": False,
            }
            req = urllib.request.Request(
                f"{self.base_url}/v1/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["object"], "chat.completion")
                self.assertEqual(data["choices"][0]["message"]["content"], "Sidecar reply ok")
                fake_sc.query_llama_cpp.assert_called_once()

    def test_v1_request_logs_ring_buffer_redaction_and_cap(self):
        cfg = save_local_api_config({"enabled": True, "require_key": True})
        api_key = cfg["api_key"]

        with patch.object(bridge_server, "get_all_installed_local_models", return_value=([], True)):
            # Successful request with Bearer token
            req_ok = urllib.request.Request(
                f"{self.base_url}/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 200)

        # Fetch logs via /api/settings/api-logs
        with self._api_request("/api/settings/api-logs") as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertEqual(data["max_entries"], 500)
            self.assertGreaterEqual(len(data["logs"]), 1)
            latest = data["logs"][0]
            self.assertEqual(latest["method"], "GET")
            self.assertEqual(latest["path"], "/v1/models")
            self.assertEqual(latest["status"], 200)
            # Negative control: Bearer key must never appear anywhere in stored logs
            serialized = json.dumps(data["logs"])
            self.assertNotIn(api_key, serialized)

        # Verify 500-entry ring buffer cap
        with bridge_server._V1_LOGS_LOCK:
            for i in range(600):
                bridge_server._v1_request_logs.append({
                    "timestamp": "2026-12-13T00:00:00Z",
                    "time_display": "00:00:00",
                    "method": "GET",
                    "path": f"/v1/models?idx={i}",
                    "model": "",
                    "status": 200,
                    "latency_ms": 1.0,
                })
        logs_all = get_v1_request_logs(limit=600)
        self.assertEqual(len(logs_all), 500)

        # Clear logs via POST /api/settings/api-logs/clear
        with self._api_request("/api/settings/api-logs/clear", method="POST", payload={}) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(len(get_v1_request_logs(limit=100)), 0)


if __name__ == "__main__":
    unittest.main()
