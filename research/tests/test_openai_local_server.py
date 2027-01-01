"""Unit, integration, and security negative-control tests for the Dedicated OpenAI Loopback Server.

Covers:
1. Lifecycle start/stop, config persistence (~/.pai/local_server_config.json), and port validation.
2. Port conflict detection (EADDRINUSE) with suggested alternate port.
3. GET /v1/models returning OpenAI list format combining Ollama and llama.cpp GGUF models.
4. POST /v1/chat/completions non-streaming JSON and streaming SSE (data: {...} ... data: [DONE]).
5. Negative-control security guards (Threat T56):
   - Bearer API key enforcement (401 OpenAI error JSON on missing/wrong key, rotation invalidates old key).
   - Scoped CORS toggle on OpenAI listener vs strict _ALLOWED_ORIGINS 403 on internal PAIBridgeHandler.
   - Route isolation: /api/* routes return 404 on the OpenAI listener; PAI_BRIDGE_TOKEN never exposed.
   - DNS rebinding Host guard (403 on non-loopback Host header).
   - Bounded 500-entry log ring buffer and Authorization header redaction.
6. Authenticated internal /api/local-server/* control routes on PAIBridgeHandler (403 without token).
"""

from __future__ import annotations

import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        from research.tests import _bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    _OPENAI_LOG_BUFFER_MAX,
    PAI_BRIDGE_TOKEN,
    OpenAILocalServer,
    PAIBridgeHandler,
)


def _alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestOpenAILocalErrorDrain(unittest.TestCase):
    def test_timeout_restore_error_does_not_hide_unexpected_receive_error(self):
        conn = MagicMock()
        conn.gettimeout.return_value = 1.0
        conn.settimeout.side_effect = [None, OSError("socket closed")]
        conn.recv.side_effect = RuntimeError("unexpected receive failure")
        handler = object.__new__(bridge_server.OpenAILocalHandler)
        handler.connection = conn

        with self.assertRaisesRegex(RuntimeError, "unexpected receive failure"):
            handler._graceful_close_after_error()
        self.assertEqual(conn.settimeout.call_count, 2)


class TestOpenAILocalServer(unittest.TestCase):
    """Tests for OpenAILocalServer lifecycle, OpenAI endpoints, and security guards."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "local_server_config.json"
        self.srv = OpenAILocalServer(config_path=self.cfg_path)
        self.port = _alloc_free_port()

    def tearDown(self):
        try:
            self.srv.stop()
        finally:
            self._tmp.cleanup()

    def test_lifecycle_and_config_persistence(self):
        res = self.srv.start(port=self.port)
        self.assertTrue(res["success"])
        self.assertTrue(res["running"])
        self.assertTrue(res["require_auth"])
        self.assertEqual(res["port"], self.port)
        self.assertEqual(res["base_url"], f"http://127.0.0.1:{self.port}/v1")

        cfg_res = self.srv.update_config(
            {"cors_enabled": True, "auto_start": True, "require_auth": False}
        )
        self.assertTrue(cfg_res["success"])
        self.assertTrue(cfg_res["cors_enabled"])
        self.assertTrue(cfg_res["auto_start"])
        self.assertFalse(cfg_res["require_auth"])
        saved_key = cfg_res["api_key"]
        self.assertNotEqual(saved_key, PAI_BRIDGE_TOKEN)

        stop_res = self.srv.stop()
        self.assertFalse(stop_res["running"])

        # Reload from persisted config file retains explicit require_auth=False opt-out
        reloaded = OpenAILocalServer(config_path=self.cfg_path)
        self.assertEqual(reloaded.port, self.port)
        self.assertTrue(reloaded.cors_enabled)
        self.assertTrue(reloaded.auto_start)
        self.assertFalse(reloaded.require_auth)
        self.assertEqual(reloaded.api_key, saved_key)

    def test_port_conflict_reports_clear_error_and_alternate_port(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("127.0.0.1", self.port))
            blocker.listen(1)
            res = self.srv.start(port=self.port)
            self.assertFalse(res["success"])
            self.assertFalse(res["running"])
            self.assertTrue(res.get("port_conflict"))
            self.assertIn(str(self.port), res.get("error", ""))
            alt_port = res.get("suggested_port")
            self.assertIsInstance(alt_port, int)
            self.assertNotEqual(alt_port, self.port)

            # Starting on the suggested alternate port succeeds
            res2 = self.srv.start(port=alt_port)
            self.assertTrue(res2["success"])
            self.assertTrue(res2["running"])
            self.assertEqual(res2["port"], alt_port)
        finally:
            blocker.close()

    def test_bind_before_swap_success_commits_config_and_closes_old_listener(self):
        port_a = self.port
        port_b = _alloc_free_port()
        while port_b == port_a:
            port_b = _alloc_free_port()

        start_res = self.srv.start(port=port_a)
        self.assertTrue(start_res["success"])
        self.assertTrue(start_res["running"])
        orig_key = self.srv.api_key

        with patch.object(
            bridge_server, "get_all_installed_local_models", return_value=([], False)
        ):
            req_a = urllib.request.Request(
                f"http://127.0.0.1:{port_a}/v1/models",
                headers={"Authorization": f"Bearer {orig_key}"},
            )
            with urllib.request.urlopen(req_a, timeout=5) as resp_a:
                self.assertEqual(resp_a.status, 200)

            upd = self.srv.update_config(
                {
                    "port": port_b,
                    "require_auth": False,
                    "cors_enabled": True,
                    "cors_allowed_origins": ["http://127.0.0.1:3000"],
                    "auto_start": True,
                    "rotate_key": True,
                }
            )
            self.assertTrue(upd["success"])
            self.assertTrue(upd["running"])
            self.assertEqual(upd["port"], port_b)
            self.assertEqual(upd["base_url"], f"http://127.0.0.1:{port_b}/v1")
            self.assertFalse(upd["require_auth"])
            self.assertTrue(upd["cors_enabled"])
            self.assertTrue(upd["auto_start"])
            self.assertNotEqual(upd["api_key"], orig_key)

            # New port serves /v1/models immediately with committed require_auth=False
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port_b}/v1/models", timeout=5
            ) as resp_b:
                self.assertEqual(resp_b.status, 200)

        # Superseded listener on port_a is closed cleanly
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port_a))

        # Disk config matches in-memory state identically
        disk_cfg = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_cfg["port"], self.srv.port)
        self.assertEqual(disk_cfg["require_auth"], self.srv.require_auth)
        self.assertEqual(disk_cfg["cors_enabled"], self.srv.cors_enabled)
        self.assertEqual(
            disk_cfg["cors_allowed_origins"], self.srv.cors_allowed_origins
        )
        self.assertEqual(disk_cfg["auto_start"], self.srv.auto_start)
        self.assertEqual(disk_cfg["api_key"], self.srv.api_key)

    def test_port_conflict_preserves_live_listener_and_rolls_back_config(self):
        import errno as _errno

        port_a = self.port
        port_b = _alloc_free_port()
        while port_b == port_a:
            port_b = _alloc_free_port()

        start_res = self.srv.start(port=port_a)
        self.assertTrue(start_res["success"])
        self.assertTrue(start_res["running"])
        orig_key = self.srv.api_key
        orig_disk = json.loads(self.cfg_path.read_text(encoding="utf-8"))

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("127.0.0.1", port_b))
            blocker.listen(1)

            with patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ):
                # 1. Direct start() on occupied port keeps original listener alive
                res_start = self.srv.start(port=port_b)
                self.assertFalse(res_start["success"])
                self.assertTrue(res_start["running"])
                self.assertTrue(res_start["port_conflict"])
                self.assertEqual(res_start["port"], port_a)
                self.assertEqual(res_start["base_url"], f"http://127.0.0.1:{port_a}/v1")
                alt_port = res_start["suggested_port"]
                self.assertIsInstance(alt_port, int)
                self.assertNotEqual(alt_port, port_b)

                # Original listener still serves /v1/models
                req_a = urllib.request.Request(
                    f"http://127.0.0.1:{port_a}/v1/models",
                    headers={"Authorization": f"Bearer {orig_key}"},
                )
                with urllib.request.urlopen(req_a, timeout=5) as resp_a:
                    self.assertEqual(resp_a.status, 200)

                # 2. update_config() with occupied port + other edits rolls back atomically
                res_upd = self.srv.update_config(
                    {
                        "port": port_b,
                        "require_auth": False,
                        "cors_enabled": True,
                        "cors_allowed_origins": ["http://127.0.0.1:3000"],
                        "auto_start": True,
                        "rotate_key": True,
                    }
                )
                self.assertFalse(res_upd["success"])
                self.assertTrue(res_upd["running"])
                self.assertTrue(res_upd["port_conflict"])
                self.assertEqual(res_upd["port"], port_a)
                self.assertTrue(res_upd["require_auth"])
                self.assertFalse(res_upd["cors_enabled"])
                self.assertFalse(res_upd["auto_start"])
                self.assertEqual(res_upd["api_key"], orig_key)

                # Memory and disk remain identical to pre-conflict state
                disk_after = json.loads(self.cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(disk_after, orig_disk)
                self.assertEqual(self.srv.port, disk_after["port"])
                self.assertEqual(self.srv.require_auth, disk_after["require_auth"])
                self.assertEqual(self.srv.cors_enabled, disk_after["cors_enabled"])
                self.assertEqual(
                    self.srv.cors_allowed_origins, disk_after["cors_allowed_origins"]
                )
                self.assertEqual(self.srv.auto_start, disk_after["auto_start"])
                self.assertEqual(self.srv.api_key, disk_after["api_key"])

                # Auth is still enforced with original key on port_a
                with urllib.request.urlopen(req_a, timeout=5) as resp_a2:
                    self.assertEqual(resp_a2.status, 200)
                with self.assertRaises(urllib.error.HTTPError) as unauth_ctx:
                    urllib.request.urlopen(
                        f"http://127.0.0.1:{port_a}/v1/models", timeout=5
                    )
                self.assertEqual(unauth_ctx.exception.code, 401)

                # 3. Non-EADDRINUSE OSError also preserves live listener and rolls back
                perm_exc = OSError(_errno.EACCES, "Permission denied")
                with patch.object(
                    bridge_server, "_LoopbackOpenAIHTTPServer", side_effect=perm_exc
                ):
                    res_err = self.srv.update_config(
                        {"port": port_b, "require_auth": False}
                    )
                self.assertFalse(res_err["success"])
                self.assertTrue(res_err["running"])
                self.assertFalse(res_err["port_conflict"])
                self.assertEqual(res_err["port"], port_a)
                self.assertTrue(self.srv.require_auth)

                # 4. Retrying with suggested free port succeeds and commits atomically
                res_retry = self.srv.update_config(
                    {"port": alt_port, "cors_enabled": True}
                )
                self.assertTrue(res_retry["success"])
                self.assertTrue(res_retry["running"])
                self.assertEqual(res_retry["port"], alt_port)
                self.assertTrue(res_retry["cors_enabled"])
                disk_retry = json.loads(self.cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(disk_retry["port"], alt_port)
                self.assertTrue(disk_retry["cors_enabled"])
        finally:
            blocker.close()

    def test_windows_disables_so_reuseaddr_for_port_conflict_detection(self):
        import os

        seen_nt_opts = []
        orig_setsockopt = socket.socket.setsockopt

        def _spy_setsockopt(sock, level, optname, value):
            seen_nt_opts.append((level, optname, value))
            return orig_setsockopt(sock, level, optname, value)

        with (
            patch.object(os, "name", "nt"),
            patch.object(socket.socket, "setsockopt", _spy_setsockopt),
        ):
            srv_nt = bridge_server._LoopbackOpenAIHTTPServer(
                ("127.0.0.1", 0), bridge_server.OpenAILocalHandler, self.srv
            )
            try:
                self.assertFalse(srv_nt.allow_reuse_address)
            finally:
                srv_nt.server_close()
        self.assertNotIn((socket.SOL_SOCKET, socket.SO_REUSEADDR, 1), seen_nt_opts)

        # Also verify WinError 10048 (WSAEADDRINUSE) is classified as port_conflict
        win_exc = OSError(
            10048, "Only one usage of each socket address is normally permitted"
        )
        with patch.object(
            bridge_server, "_LoopbackOpenAIHTTPServer", side_effect=win_exc
        ):
            res = self.srv.start(port=self.port)
        self.assertFalse(res["success"])
        self.assertTrue(res.get("port_conflict"))
        self.assertIsInstance(res.get("suggested_port"), int)
        self.assertNotEqual(res["suggested_port"], self.port)

    def test_get_v1_models_lists_ollama_and_gguf_models(self):
        self.srv.start(port=self.port)
        fake_ollama = [
            {"name": "qwen2.5-coder:7b", "size_gb": 4.7},
            {"name": "flux-local:img", "model_type": "image", "runtime": "sd.cpp"},
        ]
        fake_gguf = [
            {
                "name": "ternary-bonsai-2.5-27b-q2_0",
                "path": "/tmp/fake.gguf",
                "size_gb": 8.0,
                "runtime": "llama.cpp",
            }
        ]
        mock_sc = MagicMock()
        mock_sc.list_installed_gguf_models.return_value = fake_gguf

        with (
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=(fake_ollama, True),
            ),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mock_sc
            ),
        ):
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/models",
                headers={"Authorization": f"Bearer {self.srv.api_key}"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))

        self.assertEqual(data["object"], "list")
        ids = [item["id"] for item in data["data"]]
        self.assertIn("qwen2.5-coder:7b", ids)
        self.assertIn("ternary-bonsai-2.5-27b-q2_0", ids)
        self.assertNotIn("flux-local:img", ids)

    def test_chat_completions_non_streaming_and_streaming_sse(self):
        self.srv.start(port=self.port)

        def _fake_infer(
            model_name,
            prompt,
            temperature=0.3,
            num_ctx=4096,
            on_token=None,
            abort_fn=None,
            **kwargs,
        ):
            if callable(on_token):
                for tok in ("Hello", " ", "from", " ", "HUGUR"):
                    on_token(tok)
                return True, "Hello from HUGUR"
            return True, f"Echo[{model_name}]: {prompt}"

        with patch.object(
            bridge_server, "_execute_local_ollama_query", side_effect=_fake_infer
        ):
            # 1. Non-streaming JSON
            req_body = json.dumps(
                {
                    "model": "qwen2.5-coder:7b",
                    "messages": [{"role": "user", "content": "Say hi"}],
                    "stream": False,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                data=req_body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.srv.api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(payload["object"], "chat.completion")
            self.assertEqual(payload["model"], "qwen2.5-coder:7b")
            self.assertEqual(payload["choices"][0]["message"]["role"], "assistant")
            self.assertIn("Say hi", payload["choices"][0]["message"]["content"])
            self.assertEqual(payload["choices"][0]["finish_reason"], "stop")
            self.assertGreater(payload["usage"]["total_tokens"], 0)

            # 2. Streaming SSE
            stream_body = json.dumps(
                {
                    "model": "qwen2.5-coder:7b",
                    "messages": [{"role": "user", "content": "Stream test"}],
                    "stream": True,
                }
            ).encode("utf-8")
            sreq = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                data=stream_body,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Authorization": f"Bearer {self.srv.api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(sreq, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                raw_sse = resp.read().decode("utf-8")

        data_lines = [ln[6:] for ln in raw_sse.splitlines() if ln.startswith("data: ")]
        self.assertGreaterEqual(len(data_lines), 3)
        self.assertEqual(data_lines[-1], "[DONE]")
        assembled = []
        saw_stop = False
        for chunk_str in data_lines[:-1]:
            chunk = json.loads(chunk_str)
            self.assertEqual(chunk["object"], "chat.completion.chunk")
            choice = chunk["choices"][0]
            if choice.get("delta", {}).get("content"):
                assembled.append(choice["delta"]["content"])
            if choice.get("finish_reason") == "stop":
                saw_stop = True
        self.assertEqual("".join(assembled), "Hello from HUGUR")
        self.assertTrue(saw_stop)

    def test_bearer_auth_negative_control_and_key_rotation(self):
        # Default config enforces Bearer auth without calling update_config
        self.assertTrue(self.srv.require_auth)
        self.srv.start(port=self.port)
        valid_key = self.srv.api_key

        # Missing Authorization header -> 401 OpenAI error JSON
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/v1/models", timeout=5)
        self.assertEqual(ctx.exception.code, 401)
        err_json = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertIn("error", err_json)
        self.assertEqual(err_json["error"]["code"], "invalid_api_key")

        # Wrong Bearer token -> 401
        wrong_token = "".join(["wrong", "-", "bearer", "-", "token"])
        req_wrong = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={"Authorization": f"Bearer {wrong_token}"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_wrong, timeout=5)
        self.assertEqual(ctx2.exception.code, 401)

        # Valid Bearer token -> 200
        req_ok = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={"Authorization": f"Bearer {valid_key}"},
        )
        with patch.object(
            bridge_server, "get_all_installed_local_models", return_value=([], False)
        ):
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 200)

        # Rotate key -> old key now rejected with 401
        rot = self.srv.update_config({"rotate_key": True})
        self.assertNotEqual(rot["api_key"], valid_key)
        with self.assertRaises(urllib.error.HTTPError) as ctx3:
            urllib.request.urlopen(req_ok, timeout=5)
        self.assertEqual(ctx3.exception.code, 401)

        # Verify Authorization header is redacted in logs
        logs_res = self.srv.get_logs()
        self.assertGreaterEqual(logs_res["total"], 4)
        for entry in logs_res["logs"]:
            auth_val = entry.get("headers", {}).get("Authorization", "")
            if auth_val:
                self.assertEqual(auth_val, "Bearer [REDACTED]")
                self.assertNotIn(valid_key, json.dumps(entry))
                self.assertNotIn(wrong_token, json.dumps(entry))

    def test_cors_toggle_scoped_strictly_to_openai_listener(self):
        self.srv.start(port=self.port)
        # Also spin up internal bridge to verify its _ALLOWED_ORIGINS guard remains intact
        bridge = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        bridge_port = bridge.server_address[1]
        bridge_thread = threading.Thread(target=bridge.serve_forever, daemon=True)
        bridge_thread.start()
        try:
            # CORS disabled -> OPTIONS returns 403 without ACAO
            opt_req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                headers={"Origin": "http://localhost:3000"},
                method="OPTIONS",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(opt_req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            self.assertIsNone(ctx.exception.headers.get("Access-Control-Allow-Origin"))

            # Enable CORS -> OPTIONS returns 204 with ACAO, POST returns ACAO
            self.srv.update_config({"cors_enabled": True})
            with urllib.request.urlopen(opt_req, timeout=5) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(
                    resp.headers.get("Access-Control-Allow-Origin"),
                    "http://localhost:3000",
                )

            # Internal bridge MUST still reject external Origin with 403
            bridge_req = urllib.request.Request(
                f"http://127.0.0.1:{bridge_port}/api/local-server/status",
                headers={
                    "Origin": "http://localhost:3000",
                    "X-PAI-Token": PAI_BRIDGE_TOKEN,
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as bctx:
                urllib.request.urlopen(bridge_req, timeout=5)
            self.assertEqual(bctx.exception.code, 403)
        finally:
            bridge.shutdown()
            bridge.server_close()

    def test_is_loopback_origin_helper(self):
        valid_origins = [
            "http://127.0.0.1:3000",
            "https://127.0.0.1:8443",
            "http://127.0.0.1",
            "http://localhost:3000",
            "https://localhost",
            "http://[::1]:5173",
            "https://[::1]",
        ]
        for origin in valid_origins:
            with self.subTest(valid_origin=origin):
                self.assertTrue(bridge_server._is_loopback_origin(origin))

        invalid_origins = [
            "",
            "null",
            "https://evil.example",
            "http://evil.example:3000",
            "http://127.0.0.1.evil.example",
            "http://localhost.evil.example:3000",
            "http://user:pass@localhost:3000",
            "http://user@127.0.0.1:3000",
            "http://localhost:3000/",
            "http://localhost:3000/v1/models",
            "http://localhost:3000?foo=bar",
            "http://localhost:3000#frag",
            "http://localhost:3000;",
            "http://localhost:",
            "http://localhost:99999",
            "http://localhost:abc",
            "file://localhost",
            "javascript://localhost",
            "ws://127.0.0.1:3000",
            "http://127.0.0.1:3000\r\nX-Test: 1",
            "http://127.0.0.1:3000 ",
        ]
        for origin in invalid_origins:
            with self.subTest(invalid_origin=origin):
                self.assertFalse(bridge_server._is_loopback_origin(origin))

    def test_cors_disabled_blocks_cross_origin_get_post_null_and_sec_fetch_site(self):
        self.srv.start(port=self.port)
        self.assertFalse(self.srv.cors_enabled)
        self.assertTrue(self.srv.require_auth)
        self.srv.update_config({"require_auth": False})

        # 1. Cross-origin GET /v1/models -> 403 cors_disabled, no ACAO header
        secret_hdr = "".join(["test", "-", "secret", "-", "tok"])
        get_evil = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={
                "Origin": "https://evil.example",
                "Authorization": f"Bearer {secret_hdr}",
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(get_evil, timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        self.assertIsNone(ctx.exception.headers.get("Access-Control-Allow-Origin"))
        err = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertEqual(err["error"]["code"], "cors_disabled")

        # 2. Origin: null -> 403 cors_disabled
        get_null = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={"Origin": "null"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_null:
            urllib.request.urlopen(get_null, timeout=5)
        self.assertEqual(ctx_null.exception.code, 403)
        self.assertEqual(
            json.loads(ctx_null.exception.read().decode("utf-8"))["error"]["code"],
            "cors_disabled",
        )

        # 3. Sec-Fetch-Site: cross-site without Origin -> 403 cors_disabled
        get_sfs = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_sfs:
            urllib.request.urlopen(get_sfs, timeout=5)
        self.assertEqual(ctx_sfs.exception.code, 403)
        self.assertEqual(
            json.loads(ctx_sfs.exception.read().decode("utf-8"))["error"]["code"],
            "cors_disabled",
        )

        # 4. Exact loopback listener origin allowed when cors_enabled=False
        with patch.object(
            bridge_server, "get_all_installed_local_models", return_value=([], False)
        ):
            for same_origin in (
                f"http://127.0.0.1:{self.port}",
                f"http://localhost:{self.port}",
                f"http://[::1]:{self.port}",
            ):
                req_same = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/v1/models",
                    headers={"Origin": same_origin},
                )
                with urllib.request.urlopen(req_same, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))

        # 5. Cross-origin text/plain POST /v1/chat/completions -> 403, never invokes inference
        with patch.object(bridge_server, "_execute_local_ollama_query") as mock_infer:
            post_evil = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                data=json.dumps(
                    {
                        "model": "qwen2.5-coder:7b",
                        "messages": [{"role": "user", "content": "hi"}],
                    }
                ).encode("utf-8"),
                headers={
                    "Origin": "https://evil.example",
                    "Content-Type": "text/plain",
                },
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_post:
                urllib.request.urlopen(post_evil, timeout=5)
            self.assertEqual(ctx_post.exception.code, 403)
            self.assertIsNone(
                ctx_post.exception.headers.get("Access-Control-Allow-Origin")
            )
            self.assertEqual(
                json.loads(ctx_post.exception.read().decode("utf-8"))["error"]["code"],
                "cors_disabled",
            )
            mock_infer.assert_not_called()

        # Verify rejected 403 requests are logged with redacted Authorization header
        logs_res = self.srv.get_logs(status_filter="err", limit=50)
        self.assertGreaterEqual(logs_res["total"], 4)
        for entry in logs_res["logs"]:
            self.assertNotIn(secret_hdr, json.dumps(entry))
            if entry.get("headers", {}).get("Authorization"):
                self.assertEqual(entry["headers"]["Authorization"], "Bearer [REDACTED]")

    def test_post_enforces_json_content_type_415_before_inference(self):
        self.srv.start(port=self.port)
        self.srv.update_config({"require_auth": False})
        secret_hdr = "".join(["ct", "-", "secret", "-", "tok"])
        body = json.dumps(
            {
                "model": "qwen2.5-coder:7b",
                "messages": [{"role": "user", "content": "hi"}],
            }
        ).encode("utf-8")

        with patch.object(
            bridge_server, "_execute_local_ollama_query", return_value=(True, "ok")
        ) as mock_infer:
            # text/plain without Origin -> 415 unsupported_media_type
            for bad_ct in (
                "text/plain",
                "text/plain; charset=utf-8",
                "application/x-www-form-urlencoded",
                "",
            ):
                headers = {"Authorization": f"Bearer {secret_hdr}"}
                if bad_ct:
                    headers["Content-Type"] = bad_ct
                req_bad = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/v1/chat/completions",
                    data=body,
                    headers=headers,
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad, timeout=5)
                self.assertEqual(ctx.exception.code, 415)
                err = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertEqual(err["error"]["code"], "unsupported_media_type")

            # Raw HTTP POST with truly omitted Content-Type header -> 415 unsupported_media_type
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.request(
                    "POST",
                    "/v1/chat/completions",
                    body=body,
                    headers={"Authorization": f"Bearer {secret_hdr}"},
                )
                raw_resp = conn.getresponse()
                self.assertEqual(raw_resp.status, 415)
                raw_err = json.loads(raw_resp.read().decode("utf-8"))
                self.assertEqual(raw_err["error"]["code"], "unsupported_media_type")
            finally:
                conn.close()
            mock_infer.assert_not_called()

            # Case-insensitive application/json with charset parameter -> 200
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                data=body,
                headers={"Content-Type": "Application/JSON; charset=utf-8"},
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            mock_infer.assert_called_once()

        # Verify 415 logs exist with redacted Authorization
        logs_err = self.srv.get_logs(status_filter="err", limit=50)
        statuses = [e["status"] for e in logs_err["logs"]]
        self.assertIn(415, statuses)
        for entry in logs_err["logs"]:
            self.assertNotIn(secret_hdr, json.dumps(entry))
            if entry.get("headers", {}).get("Authorization"):
                self.assertEqual(entry["headers"]["Authorization"], "Bearer [REDACTED]")

    def test_cors_enabled_allows_only_loopback_origins_and_rejects_external(self):
        self.srv.start(port=self.port)
        self.srv.update_config({"cors_enabled": True, "require_auth": False})
        body = json.dumps(
            {
                "model": "qwen2.5-coder:7b",
                "messages": [{"role": "user", "content": "hi"}],
            }
        ).encode("utf-8")

        # External origin rejected with 403 origin_not_allowed on OPTIONS, GET, and POST without ACAO
        with patch.object(bridge_server, "_execute_local_ollama_query") as mock_infer:
            for method, path, data, extra_headers in (
                ("OPTIONS", "/v1/chat/completions", None, {}),
                ("GET", "/v1/models", None, {}),
                (
                    "POST",
                    "/v1/chat/completions",
                    body,
                    {"Content-Type": "application/json"},
                ),
            ):
                headers = {"Origin": "https://evil.example", **extra_headers}
                req = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}{path}",
                    data=data,
                    headers=headers,
                    method=method,
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 403)
                self.assertIsNone(
                    ctx.exception.headers.get("Access-Control-Allow-Origin")
                )
                err = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertEqual(err["error"]["code"], "origin_not_allowed")
            mock_infer.assert_not_called()

        # Loopback browser origins allowed with echoed ACAO
        with patch.object(
            bridge_server, "get_all_installed_local_models", return_value=([], False)
        ):
            for loopback_origin in ("http://localhost:3000", "http://127.0.0.1:5173"):
                opt_req = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/v1/chat/completions",
                    headers={"Origin": loopback_origin},
                    method="OPTIONS",
                )
                with urllib.request.urlopen(opt_req, timeout=5) as opt_resp:
                    self.assertEqual(opt_resp.status, 204)
                    self.assertEqual(
                        opt_resp.headers.get("Access-Control-Allow-Origin"),
                        loopback_origin,
                    )

                get_req = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/v1/models",
                    headers={"Origin": loopback_origin, "Sec-Fetch-Site": "cross-site"},
                )
                with urllib.request.urlopen(get_req, timeout=5) as get_resp:
                    self.assertEqual(get_resp.status, 200)
                    self.assertEqual(
                        get_resp.headers.get("Access-Control-Allow-Origin"),
                        loopback_origin,
                    )

            # Request with Sec-Fetch-Site: cross-site and no Origin must be rejected even when cors_enabled=True
            cross_no_origin = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/models",
                headers={"Sec-Fetch-Site": "cross-site"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_sfs:
                urllib.request.urlopen(cross_no_origin, timeout=5)
            self.assertEqual(ctx_sfs.exception.code, 403)
            self.assertIsNone(
                ctx_sfs.exception.headers.get("Access-Control-Allow-Origin")
            )
            self.assertEqual(
                json.loads(ctx_sfs.exception.read().decode("utf-8"))["error"]["code"],
                "origin_not_allowed",
            )

            # Request with no Origin when cors_enabled=True must NOT emit wildcard '*'
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/v1/models", timeout=5
            ) as no_origin_resp:
                self.assertEqual(no_origin_resp.status, 200)
                self.assertIsNone(
                    no_origin_resp.headers.get("Access-Control-Allow-Origin")
                )

    def test_loopback_only_cors_rejects_untrusted_origins_and_never_emits_wildcard(
        self,
    ):
        self.srv.start(port=self.port)
        auth_hdr = f"Bearer {self.srv.api_key}"

        # Default config (require_auth=True, cors_enabled=False):
        # Unauthenticated GET with untrusted Origin -> 401 without ACAO
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "GET", "/v1/models", headers={"Origin": "https://untrusted.example"}
            )
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 401)
            self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        finally:
            conn.close()

        # Authenticated GET with loopback Origin while cors_enabled=False -> 403 without ACAO
        req_disabled = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={"Authorization": auth_hdr, "Origin": "http://localhost:3000"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_dis:
            urllib.request.urlopen(req_disabled, timeout=5)
        self.assertEqual(ctx_dis.exception.code, 403)
        self.assertIsNone(ctx_dis.exception.headers.get("Access-Control-Allow-Origin"))
        ctx_dis.exception.close()

        # Enable CORS -> untrusted origins MUST still be rejected with 403 and no ACAO
        self.srv.update_config({"cors_enabled": True})
        for bad_origin in (
            "https://untrusted.example",
            "http://localhost.evil.com",
            "http://127.0.0.1.evil.com",
            "http://localhost@evil.com",
            "null",
            "*",
        ):
            opt_bad = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                headers={"Origin": bad_origin},
                method="OPTIONS",
            )
            with self.assertRaises(urllib.error.HTTPError) as octx:
                urllib.request.urlopen(opt_bad, timeout=5)
            self.assertEqual(
                octx.exception.code, 403, f"OPTIONS should reject {bad_origin}"
            )
            self.assertIsNone(octx.exception.headers.get("Access-Control-Allow-Origin"))
            octx.exception.close()

            get_bad = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/models",
                headers={"Authorization": auth_hdr, "Origin": bad_origin},
            )
            with self.assertRaises(urllib.error.HTTPError) as gctx:
                urllib.request.urlopen(get_bad, timeout=5)
            self.assertEqual(
                gctx.exception.code, 403, f"GET should reject {bad_origin}"
            )
            self.assertIsNone(gctx.exception.headers.get("Access-Control-Allow-Origin"))
            gctx.exception.close()

        # Loopback origins (localhost, 127.0.0.1, [::1]) are reflected when cors_enabled=True
        for good_origin in (
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://[::1]:8080",
        ):
            opt_ok = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                headers={"Origin": good_origin},
                method="OPTIONS",
            )
            with urllib.request.urlopen(opt_ok, timeout=5) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(
                    resp.headers.get("Access-Control-Allow-Origin"), good_origin
                )

        # Requests without Origin header never receive Access-Control-Allow-Origin: *
        req_no_origin = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/models",
            headers={"Authorization": auth_hdr},
        )
        with (
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            urllib.request.urlopen(req_no_origin, timeout=5) as resp,
        ):
            self.assertEqual(resp.status, 200)
            self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))

        # Explicit cors_allowed_origins filters invalid/wildcard entries, persists, and allows configured origin
        self.srv.update_config(
            {
                "cors_allowed_origins": [
                    "https://studio.internal.example",
                    "*",
                    "null",
                    "http://localhost:3000\r\nX-Injected: 1",
                ]
            }
        )
        self.assertEqual(
            self.srv.cors_allowed_origins, ["https://studio.internal.example"]
        )
        reloaded = OpenAILocalServer(config_path=self.cfg_path)
        self.assertEqual(
            reloaded.cors_allowed_origins, ["https://studio.internal.example"]
        )

        opt_explicit = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions",
            headers={"Origin": "https://studio.internal.example"},
            method="OPTIONS",
        )
        with urllib.request.urlopen(opt_explicit, timeout=5) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(
                resp.headers.get("Access-Control-Allow-Origin"),
                "https://studio.internal.example",
            )

        # Control-character / CRLF injection in Origin parser is rejected
        self.assertIsNone(
            bridge_server._parse_http_origin("http://localhost:3000\r\nX-Injected: 1")
        )
        self.assertIsNone(bridge_server._parse_http_origin("http://127.0.0.1:3000\x00"))

    def test_post_chat_completions_rejects_non_json_and_cross_origin_simple_post(self):
        self.srv.start(port=self.port)
        payload = json.dumps(
            {
                "model": "qwen2.5-coder:7b",
                "messages": [{"role": "user", "content": "hi"}],
            }
        ).encode("utf-8")

        # Cross-origin text/plain POST without auth -> 401
        req_unauth = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions",
            data=payload,
            headers={
                "Origin": "https://untrusted.example",
                "Content-Type": "text/plain",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx1:
            urllib.request.urlopen(req_unauth, timeout=5)
        self.assertEqual(ctx1.exception.code, 401)
        self.assertIsNone(ctx1.exception.headers.get("Access-Control-Allow-Origin"))
        ctx1.exception.close()

        # Cross-origin text/plain POST with auth -> 403 (Origin rejected)
        req_cross = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.srv.api_key}",
                "Origin": "https://untrusted.example",
                "Content-Type": "text/plain",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_cross, timeout=5)
        self.assertEqual(ctx2.exception.code, 403)
        self.assertIsNone(ctx2.exception.headers.get("Access-Control-Allow-Origin"))
        ctx2.exception.close()

        # Same-host non-JSON POST (text/plain or missing Content-Type) with auth -> 415
        for bad_headers in (
            {
                "Authorization": f"Bearer {self.srv.api_key}",
                "Content-Type": "text/plain",
            },
            {"Authorization": f"Bearer {self.srv.api_key}"},
        ):
            req_ct = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/v1/chat/completions",
                data=payload,
                headers=bad_headers,
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx3:
                urllib.request.urlopen(req_ct, timeout=5)
            self.assertEqual(ctx3.exception.code, 415)
            err_json = json.loads(ctx3.exception.read().decode("utf-8"))
            ctx3.exception.close()
            self.assertEqual(err_json["error"]["code"], "unsupported_media_type")

    def test_route_isolation_and_host_rebinding_guard(self):
        self.srv.start(port=self.port)

        # Internal /api/* routes must NOT exist on OpenAI listener
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/api/local-server/status", timeout=5
            )
        self.assertEqual(ctx.exception.code, 404)

        # Non-loopback Host header rejected with 403 (DNS rebinding negative control)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest("GET", "/v1/models", skip_host=True)
            conn.putheader("Host", "evil.example.com")
            conn.endheaders()
            resp = conn.getresponse()
            self.assertEqual(resp.status, 403)
        finally:
            conn.close()

    def test_log_ring_buffer_bounded_at_500_entries(self):
        for i in range(550):
            self.srv.record_log(
                method="GET",
                path="/v1/models",
                status=200 if i % 2 == 0 else 401,
                latency_ms=1.2,
                headers={"Authorization": f"Bearer secret-{i}"},
            )
        logs_all = self.srv.get_logs(status_filter="all", limit=500)
        self.assertEqual(logs_all["total"], _OPENAI_LOG_BUFFER_MAX)
        self.assertEqual(len(logs_all["logs"]), _OPENAI_LOG_BUFFER_MAX)
        # Newest entry is first (id == 550)
        self.assertEqual(logs_all["logs"][0]["id"], 550)
        self.assertEqual(
            logs_all["logs"][0]["headers"]["Authorization"], "Bearer [REDACTED]"
        )

        logs_err = self.srv.get_logs(status_filter="err", limit=500)
        self.assertTrue(all(e["status"] >= 400 for e in logs_err["logs"]))

    def test_get_logs_cursor_polling_reset_and_include_headers_projection(self):
        for i in range(5):
            self.srv.record_log(
                method="POST",
                path=f"/v1/chat/completions?n={i}",
                status=200 if i % 2 == 0 else 500,
                latency_ms=12.5 + i,
                model="qwen2.5-coder:7b",
                token_estimate=40 + i,
                headers={"Authorization": f"Bearer tok-{i}", "User-Agent": "test-cli"},
            )

        # Default get_logs() keeps headers and token_estimate, adds latest_id & reset
        initial = self.srv.get_logs()
        self.assertTrue(initial["success"])
        self.assertEqual(initial["total"], 5)
        self.assertEqual(initial["count"], 5)
        self.assertEqual(initial["latest_id"], 5)
        self.assertFalse(initial["reset"])
        self.assertEqual([e["id"] for e in initial["logs"]], [5, 4, 3, 2, 1])
        self.assertIn("headers", initial["logs"][0])
        self.assertEqual(
            initial["logs"][0]["headers"]["Authorization"], "Bearer [REDACTED]"
        )
        self.assertEqual(initial["logs"][0]["token_estimate"], 44)

        # Idle poll (after_id == latest_id) short-circuits without iterating/copying _logs
        class _NoIterDeque:
            def __init__(self, inner):
                self._inner = inner

            def __len__(self):
                return len(self._inner)

            def __iter__(self):
                raise AssertionError("_logs should not be copied on idle cursor poll")

        orig_logs = self.srv._logs
        try:
            self.srv._logs = _NoIterDeque(orig_logs)
            idle = self.srv.get_logs(after_id=5, include_headers=False)
        finally:
            self.srv._logs = orig_logs
        self.assertEqual(idle["total"], 5)
        self.assertEqual(idle["count"], 0)
        self.assertEqual(idle["latest_id"], 5)
        self.assertFalse(idle["reset"])
        self.assertEqual(idle["logs"], [])

        # Incremental delta returns only entries with id > after_id (newest first)
        self.srv.record_log(
            method="GET",
            path="/v1/models",
            status=200,
            latency_ms=3.0,
            headers={"Authorization": "Bearer tok-6"},
        )
        self.srv.record_log(
            method="POST",
            path="/v1/embeddings",
            status=502,
            latency_ms=8.0,
            error="backend unavailable",
            headers={"Authorization": "Bearer tok-7"},
        )
        delta_all = self.srv.get_logs(after_id=5, include_headers=False)
        self.assertEqual(delta_all["latest_id"], 7)
        self.assertEqual(delta_all["total"], 7)
        self.assertFalse(delta_all["reset"])
        self.assertEqual([e["id"] for e in delta_all["logs"]], [7, 6])
        for entry in delta_all["logs"]:
            self.assertNotIn("headers", entry)

        # Stored entries remain untouched after include_headers=False projection
        full_default = self.srv.get_logs()
        self.assertIn("headers", full_default["logs"][0])
        self.assertEqual(
            full_default["logs"][0]["headers"]["Authorization"], "Bearer [REDACTED]"
        )

        # Incremental delta respects status_filter
        delta_err = self.srv.get_logs(
            status_filter="err", after_id=5, include_headers=False
        )
        self.assertEqual([e["id"] for e in delta_err["logs"]], [7])
        self.assertFalse(delta_err["reset"])

        # Cursor ahead of latest_id (e.g. server restart) falls back to full slice with reset=True
        restarted = self.srv.get_logs(
            status_filter="2xx", after_id=999, include_headers=False
        )
        self.assertTrue(restarted["reset"])
        self.assertEqual(restarted["latest_id"], 7)
        self.assertEqual([e["id"] for e in restarted["logs"]], [6, 5, 3, 1])
        self.assertTrue(all("headers" not in e for e in restarted["logs"]))

        # External clear_logs(): idle poll reports total=0; subsequent new entry triggers reset=True
        self.srv.clear_logs()
        after_clear = self.srv.get_logs(after_id=7, include_headers=False)
        self.assertEqual(after_clear["total"], 0)
        self.assertEqual(after_clear["latest_id"], 7)
        self.assertEqual(after_clear["logs"], [])
        self.assertFalse(after_clear["reset"])

        self.srv.record_log(method="GET", path="/v1/models", status=200, latency_ms=1.0)
        post_clear_entry = self.srv.get_logs(after_id=7, include_headers=False)
        self.assertTrue(post_clear_entry["reset"])
        self.assertEqual(post_clear_entry["total"], 1)
        self.assertEqual([e["id"] for e in post_clear_entry["logs"]], [8])


class TestBridgeLocalServerControlEndpoints(unittest.TestCase):
    """Tests for internal /api/local-server/* control endpoints on PAIBridgeHandler."""

    @classmethod
    def setUpClass(cls):
        cls.bridge = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.bridge_port = cls.bridge.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.bridge_port}"
        cls.thread = threading.Thread(target=cls.bridge.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.bridge.shutdown()
        cls.bridge.server_close()

    def test_control_routes_require_bridge_token(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                f"{self.base_url}/api/local-server/status", timeout=5
            )
        self.assertEqual(ctx.exception.code, 403)

    def test_authenticated_start_status_logs_stop_flow(self):
        tmp = tempfile.TemporaryDirectory()
        iso_srv = OpenAILocalServer(
            config_path=Path(tmp.name) / "local_server_config.json"
        )
        free_port = _alloc_free_port()
        try:
            with patch.object(bridge_server, "_openai_local_server", iso_srv):
                # Start via internal bridge
                req_start = urllib.request.Request(
                    f"{self.base_url}/api/local-server/start",
                    data=json.dumps({"port": free_port}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req_start, timeout=5) as resp:
                    start_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(start_data["success"])
                self.assertTrue(start_data["running"])
                self.assertEqual(start_data["port"], free_port)

                # Hit /v1/models on the dedicated port using configured Bearer key
                with patch.object(
                    bridge_server,
                    "get_all_installed_local_models",
                    return_value=([], False),
                ):
                    mreq = urllib.request.Request(
                        f"http://127.0.0.1:{free_port}/v1/models",
                        headers={"Authorization": f"Bearer {start_data['api_key']}"},
                    )
                    with urllib.request.urlopen(mreq, timeout=5) as mresp:
                        self.assertEqual(mresp.status, 200)

                # Read logs via internal bridge
                req_logs = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_logs, timeout=5) as lresp:
                    logs_data = json.loads(lresp.read().decode("utf-8"))
                self.assertGreaterEqual(logs_data["total"], 1)
                self.assertEqual(logs_data["logs"][0]["path"], "/v1/models")

                # Stop via internal bridge
                req_stop = urllib.request.Request(
                    f"{self.base_url}/api/local-server/stop",
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req_stop, timeout=5) as sresp:
                    stop_data = json.loads(sresp.read().decode("utf-8"))
                self.assertFalse(stop_data["running"])
        finally:
            iso_srv.stop()
            tmp.cleanup()

    def test_config_port_conflict_returns_409_with_live_running_status(self):
        tmp = tempfile.TemporaryDirectory()
        cfg_path = Path(tmp.name) / "local_server_config.json"
        iso_srv = OpenAILocalServer(config_path=cfg_path)
        port_a = _alloc_free_port()
        port_b = _alloc_free_port()
        while port_b == port_a:
            port_b = _alloc_free_port()
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("127.0.0.1", port_b))
            blocker.listen(1)
            with (
                patch.object(bridge_server, "_openai_local_server", iso_srv),
                patch.object(
                    bridge_server,
                    "get_all_installed_local_models",
                    return_value=([], False),
                ),
            ):
                req_start = urllib.request.Request(
                    f"{self.base_url}/api/local-server/start",
                    data=json.dumps({"port": port_a}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req_start, timeout=5) as resp:
                    start_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(start_data["running"])
                self.assertEqual(start_data["port"], port_a)

                # /v1/models succeeds before conflict
                mreq = urllib.request.Request(
                    f"http://127.0.0.1:{port_a}/v1/models",
                    headers={"Authorization": f"Bearer {start_data['api_key']}"},
                )
                with urllib.request.urlopen(mreq, timeout=5) as mresp:
                    self.assertEqual(mresp.status, 200)

                # POST /api/local-server/config with occupied port + config edits -> HTTP 409
                req_cfg = urllib.request.Request(
                    f"{self.base_url}/api/local-server/config",
                    data=json.dumps(
                        {
                            "port": port_b,
                            "require_auth": False,
                            "cors_enabled": True,
                        }
                    ).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_cfg, timeout=5)
                self.assertEqual(ctx.exception.code, 409)
                body = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertFalse(body["success"])
                self.assertTrue(body["port_conflict"])
                self.assertTrue(body["running"])
                self.assertEqual(body["port"], port_a)
                self.assertEqual(body["base_url"], f"http://127.0.0.1:{port_a}/v1")
                self.assertTrue(body["require_auth"])
                self.assertFalse(body["cors_enabled"])
                self.assertIsInstance(body["suggested_port"], int)

                # /v1/models continues succeeding on port_a after HTTP 409
                with urllib.request.urlopen(mreq, timeout=5) as mresp2:
                    self.assertEqual(mresp2.status, 200)

                # Disk config matches in-memory state
                disk_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(disk_cfg["port"], port_a)
                self.assertTrue(disk_cfg["require_auth"])
                self.assertFalse(disk_cfg["cors_enabled"])
        finally:
            blocker.close()
            iso_srv.stop()
            tmp.cleanup()

    def test_http_logs_cursor_polling_and_include_headers_query_params(self):
        tmp = tempfile.TemporaryDirectory()
        cfg_path = Path(tmp.name) / "local_server_config.json"
        iso_srv = OpenAILocalServer(config_path=cfg_path)
        try:
            iso_srv.record_log(
                method="GET",
                path="/v1/models",
                status=200,
                latency_ms=4.2,
                headers={"Authorization": "Bearer secret-a", "X-Test": "1"},
            )
            iso_srv.record_log(
                method="POST",
                path="/v1/chat/completions",
                status=500,
                latency_ms=15.0,
                error="boom",
                headers={"Authorization": "Bearer secret-b"},
            )
            with patch.object(bridge_server, "_openai_local_server", iso_srv):
                # 1. Default HTTP request preserves headers for existing callers
                req_default = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_default, timeout=5) as resp:
                    default_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(default_data["latest_id"], 2)
                self.assertFalse(default_data["reset"])
                self.assertEqual(default_data["count"], 2)
                self.assertIn("headers", default_data["logs"][0])

                # 2. include_headers=false omits headers without mutating stored entries
                req_no_hdrs = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs?include_headers=false",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_no_hdrs, timeout=5) as resp:
                    no_hdrs_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(no_hdrs_data["count"], 2)
                self.assertTrue(all("headers" not in e for e in no_hdrs_data["logs"]))

                # 3. Idle cursor poll returns empty logs and reset=False
                req_idle = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs?after_id=2&include_headers=false",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_idle, timeout=5) as resp:
                    idle_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(idle_data["count"], 0)
                self.assertEqual(idle_data["logs"], [])
                self.assertEqual(idle_data["latest_id"], 2)
                self.assertFalse(idle_data["reset"])

                # 4. Incremental poll returns only newly recorded entries
                iso_srv.record_log(
                    method="POST",
                    path="/v1/embeddings",
                    status=200,
                    latency_ms=6.5,
                    headers={"Authorization": "Bearer secret-c"},
                )
                req_delta = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs?after_id=2&include_headers=false",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_delta, timeout=5) as resp:
                    delta_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(delta_data["latest_id"], 3)
                self.assertFalse(delta_data["reset"])
                self.assertEqual([e["id"] for e in delta_data["logs"]], [3])
                self.assertNotIn("headers", delta_data["logs"][0])

                # 5. after_id > latest_id returns reset=True and full filtered slice
                req_reset = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs?after_id=9999&include_headers=false",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_reset, timeout=5) as resp:
                    reset_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(reset_data["reset"])
                self.assertEqual([e["id"] for e in reset_data["logs"]], [3, 2, 1])
                self.assertTrue(all("headers" not in e for e in reset_data["logs"]))

                # 6. Non-integer after_id falls back gracefully to full slice
                req_bad = urllib.request.Request(
                    f"{self.base_url}/api/local-server/logs?after_id=invalid",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with urllib.request.urlopen(req_bad, timeout=5) as resp:
                    bad_data = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(bad_data["reset"])
                self.assertEqual(bad_data["count"], 3)
                self.assertIn("headers", bad_data["logs"][0])
        finally:
            iso_srv.stop()
            tmp.cleanup()


class _FakeHTTPResponse:
    """Minimal context-manager HTTP response stub for urllib.request.urlopen / opener.open."""

    def __init__(self, body: bytes, content_type: str = "application/json"):
        self._body = body
        self._lines = body.splitlines(keepends=True)
        self._idx = 0
        self.headers = {"Content-Type": content_type}
        self.status = 200

    def read(self, amt: int = -1) -> bytes:
        return self._body

    def readline(self) -> bytes:
        if self._idx >= len(self._lines):
            return b""
        ln = self._lines[self._idx]
        self._idx += 1
        return ln

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestOpenAINativeAdaptersAndEmbeddings(unittest.TestCase):
    """Tests for /v1/embeddings, native Ollama /api/chat, SSRF guard, and llama.cpp passthrough."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "local_server_config.json"
        self.srv = OpenAILocalServer(config_path=self.cfg_path)
        self.port = _alloc_free_port()
        self.srv.start(port=self.port)

    def tearDown(self):
        try:
            self.srv.stop()
        finally:
            self._tmp.cleanup()

    def _post_json(
        self, path: str, payload: dict, headers: dict | None = None, auth: bool = True
    ):
        hdrs = {"Content-Type": "application/json"}
        if auth:
            hdrs["Authorization"] = f"Bearer {self.srv.api_key}"
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=hdrs,
            method="POST",
        )
        return urllib.request.urlopen(req, timeout=5)

    def test_embeddings_ollama_batch_dimensions_and_base64(self):
        import base64
        import struct

        captured = []
        mock_sc = MagicMock()
        mock_sc.list_installed_gguf_models.return_value = []
        orig_urlopen = urllib.request.urlopen

        def _fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "127.0.0.1:11434" not in url:
                return orig_urlopen(req, timeout=timeout)
            captured.append((url, json.loads(req.data.decode("utf-8"))))
            return _FakeHTTPResponse(
                json.dumps(
                    {
                        "embeddings": [[0.1, 0.2, 0.3, 0.4], [0.5, 0.6, 0.7, 0.8]],
                        "prompt_eval_count": 17,
                    }
                ).encode("utf-8")
            )

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mock_sc
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 8192},
            ) as mock_adm,
            patch.object(
                bridge_server.memory_optimizer, "prepare_memory_for_engine"
            ) as mock_prep,
            patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen),
        ):
            # 1. Float batch with dimensions=2
            with self._post_json(
                "/v1/embeddings",
                {
                    "model": "nomic-embed-text",
                    "input": ["alpha", "beta"],
                    "dimensions": 2,
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))

            self.assertEqual(data["object"], "list")
            self.assertEqual(data["model"], "nomic-embed-text")
            self.assertEqual(len(data["data"]), 2)
            self.assertEqual(data["data"][0]["embedding"], [0.1, 0.2])
            self.assertEqual(data["data"][1]["embedding"], [0.5, 0.6])
            self.assertEqual(data["usage"], {"prompt_tokens": 17, "total_tokens": 17})
            self.assertEqual(captured[0][0], "http://127.0.0.1:11434/api/embed")
            self.assertEqual(captured[0][1]["input"], ["alpha", "beta"])
            self.assertEqual(captured[0][1]["dimensions"], 2)
            mock_prep.assert_called()
            mock_adm.assert_called()

            # 2. Base64 single string input
            with self._post_json(
                "/v1/embeddings",
                {
                    "model": "nomic-embed-text",
                    "input": "hello",
                    "encoding_format": "base64",
                    "dimensions": 2,
                },
            ) as resp2:
                self.assertEqual(resp2.status, 200)
                data2 = json.loads(resp2.read().decode("utf-8"))
            b64_vec = data2["data"][0]["embedding"]
            self.assertIsInstance(b64_vec, str)
            unpacked = struct.unpack("<2f", base64.b64decode(b64_vec))
            self.assertAlmostEqual(unpacked[0], 0.1, places=5)
            self.assertAlmostEqual(unpacked[1], 0.2, places=5)

    def test_embeddings_ollama_404_fallback_to_legacy_endpoint(self):
        import io

        urls = []
        mock_sc = MagicMock()
        mock_sc.list_installed_gguf_models.return_value = []
        orig_urlopen = urllib.request.urlopen

        def _fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "127.0.0.1:11434" not in url:
                return orig_urlopen(req, timeout=timeout)
            urls.append(url)
            if url.endswith("/api/embed"):
                raise urllib.error.HTTPError(
                    url, 404, "Not Found", {}, io.BytesIO(b"404 page not found")
                )
            body = json.loads(req.data.decode("utf-8"))
            vec = [1.0, 2.0] if body["prompt"] == "first" else [3.0, 4.0]
            return _FakeHTTPResponse(json.dumps({"embedding": vec}).encode("utf-8"))

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mock_sc
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 4096},
            ),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen),
        ):
            with self._post_json(
                "/v1/embeddings",
                {"model": "nomic-embed-text", "input": ["first", "second"]},
            ) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))

        self.assertEqual(
            urls,
            [
                "http://127.0.0.1:11434/api/embed",
                "http://127.0.0.1:11434/api/embeddings",
                "http://127.0.0.1:11434/api/embeddings",
            ],
        )
        self.assertEqual(data["data"][0]["embedding"], [1.0, 2.0])
        self.assertEqual(data["data"][1]["embedding"], [3.0, 4.0])

    def test_embeddings_validation_and_security_negative_controls(self):
        # 1. Missing model -> 400
        with self.assertRaises(urllib.error.HTTPError) as ctx_m:
            self._post_json("/v1/embeddings", {"input": "hello"})
        self.assertEqual(ctx_m.exception.code, 400)

        # 2. Invalid/empty input -> 400
        for bad_input in (None, "", [], [123], [""]):
            with self.assertRaises(urllib.error.HTTPError) as ctx_i:
                self._post_json(
                    "/v1/embeddings", {"model": "nomic-embed-text", "input": bad_input}
                )
            self.assertEqual(ctx_i.exception.code, 400)

        # 3. Invalid encoding_format -> 400
        with self.assertRaises(urllib.error.HTTPError) as ctx_f:
            self._post_json(
                "/v1/embeddings",
                {"model": "nomic-embed-text", "input": "hi", "encoding_format": "hex"},
            )
        self.assertEqual(ctx_f.exception.code, 400)

        # 4. Invalid dimensions -> 400
        with self.assertRaises(urllib.error.HTTPError) as ctx_d:
            self._post_json(
                "/v1/embeddings",
                {"model": "nomic-embed-text", "input": "hi", "dimensions": -5},
            )
        self.assertEqual(ctx_d.exception.code, 400)

        # 5. Host header rebinding guard -> 403
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            payload = json.dumps({"model": "nomic-embed-text", "input": "hi"}).encode(
                "utf-8"
            )
            conn.putrequest("POST", "/v1/embeddings", skip_host=True)
            conn.putheader("Host", "attacker.example.com")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(payload)))
            conn.endheaders(payload)
            self.assertEqual(conn.getresponse().status, 403)
        finally:
            conn.close()

        # 6. Scoped CORS disabled -> OPTIONS /v1/embeddings returns 403
        opt_req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/embeddings",
            headers={"Origin": "http://localhost:3000"},
            method="OPTIONS",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_c:
            urllib.request.urlopen(opt_req, timeout=5)
        self.assertEqual(ctx_c.exception.code, 403)

        # 7. Bearer auth enabled -> 401 without key, Authorization redacted in logs
        self.srv.update_config({"require_auth": True})
        with self.assertRaises(urllib.error.HTTPError) as ctx_a:
            self._post_json(
                "/v1/embeddings",
                {"model": "nomic-embed-text", "input": "hi"},
                auth=False,
            )
        self.assertEqual(ctx_a.exception.code, 401)

        bad_key = "".join(["bad", "-", "embed", "-", "token"])
        with self.assertRaises(urllib.error.HTTPError) as ctx_a2:
            self._post_json(
                "/v1/embeddings",
                {"model": "nomic-embed-text", "input": "hi"},
                headers={"Authorization": f"Bearer {bad_key}"},
            )
        self.assertEqual(ctx_a2.exception.code, 401)
        logs = self.srv.get_logs()["logs"]
        self.assertNotIn(bad_key, json.dumps(logs))

    def test_chat_completions_ollama_tool_calling_non_streaming_and_streaming(self):
        captured_payloads = []
        mock_sc = MagicMock()
        mock_sc.list_installed_gguf_models.return_value = []
        orig_urlopen = urllib.request.urlopen

        def _fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "127.0.0.1:11434" not in url:
                return orig_urlopen(req, timeout=timeout)
            body = json.loads(req.data.decode("utf-8"))
            captured_payloads.append((url, body))
            if body.get("stream"):
                ndjson = (
                    "\n".join(
                        [
                            json.dumps(
                                {
                                    "message": {
                                        "role": "assistant",
                                        "content": "",
                                        "tool_calls": [
                                            {
                                                "function": {
                                                    "name": "read_file",
                                                    "arguments": {"path": "app.py"},
                                                }
                                            }
                                        ],
                                    },
                                    "done": False,
                                }
                            ),
                            json.dumps(
                                {
                                    "message": {"role": "assistant", "content": ""},
                                    "done": True,
                                    "done_reason": "stop",
                                    "prompt_eval_count": 42,
                                    "eval_count": 19,
                                }
                            ),
                        ]
                    )
                    + "\n"
                )
                return _FakeHTTPResponse(
                    ndjson.encode("utf-8"), content_type="application/x-ndjson"
                )
            return _FakeHTTPResponse(
                json.dumps(
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": "read_file",
                                        "arguments": {"path": "README.md"},
                                    }
                                }
                            ],
                        },
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": 31,
                        "eval_count": 14,
                    }
                ).encode("utf-8")
            )

        tools = [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                    },
                },
            }
        ]
        messages = [
            {"role": "developer", "content": "Be concise."},
            {"role": "user", "content": "Inspect README.md"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_prev_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path": "README.md"}',
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_prev_1",
                "name": "read_file",
                "content": "# HUGUR",
            },
        ]

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mock_sc
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 8192},
            ),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen),
        ):
            # 1. Non-streaming tool call
            with self._post_json(
                "/v1/chat/completions",
                {
                    "model": "qwen2.5-coder:7b",
                    "messages": messages,
                    "tools": tools,
                    "stream": False,
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                res_json = json.loads(resp.read().decode("utf-8"))

            self.assertEqual(captured_payloads[0][0], "http://127.0.0.1:11434/api/chat")
            sent_msgs = captured_payloads[0][1]["messages"]
            self.assertEqual(sent_msgs[0]["role"], "system")
            self.assertEqual(
                sent_msgs[2]["tool_calls"][0]["function"]["arguments"],
                {"path": "README.md"},
            )
            self.assertEqual(sent_msgs[3]["role"], "tool")
            self.assertEqual(sent_msgs[3]["tool_call_id"], "call_prev_1")
            self.assertEqual(sent_msgs[3]["name"], "read_file")

            ch0 = res_json["choices"][0]
            self.assertEqual(ch0["finish_reason"], "tool_calls")
            tcs = ch0["message"]["tool_calls"]
            self.assertEqual(len(tcs), 1)
            self.assertTrue(tcs[0]["id"].startswith("call_"))
            self.assertEqual(tcs[0]["function"]["name"], "read_file")
            self.assertEqual(
                json.loads(tcs[0]["function"]["arguments"]), {"path": "README.md"}
            )
            self.assertEqual(
                res_json["usage"],
                {"prompt_tokens": 31, "completion_tokens": 14, "total_tokens": 45},
            )

            # 2. Streaming SSE tool call + stream_options.include_usage
            with self._post_json(
                "/v1/chat/completions",
                {
                    "model": "qwen2.5-coder:7b",
                    "messages": [{"role": "user", "content": "Read app.py"}],
                    "tools": tools,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                },
            ) as sresp:
                self.assertEqual(sresp.status, 200)
                raw_sse = sresp.read().decode("utf-8")

        data_lines = [ln[6:] for ln in raw_sse.splitlines() if ln.startswith("data: ")]
        self.assertEqual(data_lines[-1], "[DONE]")
        chunks = [json.loads(c) for c in data_lines[:-1]]
        tc_chunks = [
            c
            for c in chunks
            if c.get("choices") and c["choices"][0].get("delta", {}).get("tool_calls")
        ]
        self.assertEqual(len(tc_chunks), 1)
        tc_delta = tc_chunks[0]["choices"][0]["delta"]["tool_calls"][0]
        self.assertEqual(tc_delta["index"], 0)
        self.assertTrue(tc_delta["id"].startswith("call_"))
        self.assertEqual(tc_delta["function"]["name"], "read_file")
        finish_chunks = [
            c
            for c in chunks
            if c.get("choices") and c["choices"][0].get("finish_reason") == "tool_calls"
        ]
        self.assertEqual(len(finish_chunks), 1)
        usage_chunks = [c for c in chunks if c.get("usage")]
        self.assertEqual(len(usage_chunks), 1)
        self.assertEqual(
            usage_chunks[0]["usage"],
            {"prompt_tokens": 42, "completion_tokens": 19, "total_tokens": 61},
        )
        # Verify real token totals were logged in record_log
        latest_log = self.srv.get_logs()["logs"][0]
        self.assertEqual(latest_log["token_estimate"], 61)

    def test_chat_completions_structured_output_sampling_params_and_vision_ssrf_guard(
        self,
    ):
        import base64

        captured = []
        mock_sc = MagicMock()
        mock_sc.list_installed_gguf_models.return_value = []
        orig_urlopen = urllib.request.urlopen

        def _fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "127.0.0.1:11434" not in url:
                return orig_urlopen(req, timeout=timeout)
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(
                json.dumps(
                    {
                        "message": {"role": "assistant", "content": '{"ok":true}'},
                        "done": True,
                        "done_reason": "length",
                        "prompt_eval_count": 20,
                        "eval_count": 10,
                    }
                ).encode("utf-8")
            )

        # Negative control: remote http:// and https:// image_url rejected with HTTP 400 (SSRF guard)
        for bad_url in (
            "http://169.254.169.254/latest/meta-data",
            "https://evil.example.com/pixel.png",
        ):
            with self.assertRaises(urllib.error.HTTPError) as ctx_ssrf:
                self._post_json(
                    "/v1/chat/completions",
                    {
                        "model": "llava:7b",
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": "Describe"},
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": bad_url},
                                    },
                                ],
                            }
                        ],
                    },
                )
            self.assertEqual(ctx_ssrf.exception.code, 400)
            err = json.loads(ctx_ssrf.exception.read().decode("utf-8"))
            self.assertEqual(err["error"]["code"], "invalid_image_url")

        # Valid base64 data:image/png;base64,... + json_schema + sampling params
        sample_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
        }

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mock_sc
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 8192},
            ),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen),
        ):
            with self._post_json(
                "/v1/chat/completions",
                {
                    "model": "llava:7b",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "Analyze image"},
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": f"data:image/png;base64,{sample_b64}"
                                    },
                                },
                            ],
                        }
                    ],
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "check", "schema": schema},
                    },
                    "max_completion_tokens": 128,
                    "top_p": 0.85,
                    "stop": ["END"],
                    "seed": 7,
                    "presence_penalty": 0.4,
                    "frequency_penalty": 0.2,
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                out = json.loads(resp.read().decode("utf-8"))

        sent = captured[0]
        self.assertEqual(sent["messages"][0]["images"], [sample_b64])
        self.assertEqual(sent["format"], schema)
        self.assertEqual(sent["options"]["num_predict"], 128)
        self.assertEqual(sent["options"]["top_p"], 0.85)
        self.assertEqual(sent["options"]["stop"], ["END"])
        self.assertEqual(sent["options"]["seed"], 7)
        self.assertEqual(sent["options"]["presence_penalty"], 0.4)
        self.assertEqual(sent["options"]["frequency_penalty"], 0.2)
        self.assertEqual(out["choices"][0]["finish_reason"], "length")
        self.assertEqual(out["usage"]["total_tokens"], 30)

    def test_llama_cpp_openai_chat_and_embeddings_passthrough_no_clamp(self):
        from research.local_sidecars import SidecarRuntimeManager

        mgr = SidecarRuntimeManager()
        mgr._loaded_model_path = mgr._canonical_model_path("/tmp/m.gguf")
        long_text = "A" * 15000  # Exceeds legacy 9200-char clamp
        sent_requests = []
        orig_build_opener = urllib.request.build_opener

        class _FakeOpener:
            def open(self, req, timeout=None):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if "127.0.0.1:11435" not in url:
                    return orig_build_opener().open(req, timeout=timeout)
                body = json.loads(req.data.decode("utf-8"))
                sent_requests.append((url, body))
                if url.endswith("/v1/embeddings"):
                    return _FakeHTTPResponse(
                        json.dumps(
                            {
                                "object": "list",
                                "data": [
                                    {
                                        "object": "embedding",
                                        "index": 0,
                                        "embedding": [0.25, 0.75, 1.0],
                                    }
                                ],
                                "usage": {"prompt_tokens": 9, "total_tokens": 9},
                            }
                        ).encode("utf-8")
                    )
                if body.get("stream"):
                    sse = (
                        "data: "
                        + json.dumps(
                            {
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": "Patched!"},
                                        "finish_reason": None,
                                    }
                                ]
                            }
                        )
                        + "\n\n"
                        "data: "
                        + json.dumps(
                            {
                                "choices": [
                                    {"index": 0, "delta": {}, "finish_reason": "stop"}
                                ],
                                "usage": {
                                    "prompt_tokens": 111,
                                    "completion_tokens": 22,
                                    "total_tokens": 133,
                                },
                            }
                        )
                        + "\n\n"
                        "data: [DONE]\n\n"
                    )
                    return _FakeHTTPResponse(
                        sse.encode("utf-8"), content_type="text/event-stream"
                    )
                return _FakeHTTPResponse(
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {
                                        "role": "assistant",
                                        "content": "",
                                        "tool_calls": [
                                            {
                                                "id": "call_llama_1",
                                                "type": "function",
                                                "function": {
                                                    "name": "edit_file",
                                                    "arguments": '{"line":1}',
                                                },
                                            }
                                        ],
                                    },
                                    "finish_reason": "tool_calls",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 500,
                                "completion_tokens": 25,
                                "total_tokens": 525,
                            },
                        }
                    ).encode("utf-8")
                )

        with (
            patch.object(mgr, "is_llama_server_running", return_value=True),
            patch.object(
                mgr,
                "list_installed_gguf_models",
                return_value=[
                    {"name": "ternary-bonsai-2.5-27b-q2_0", "path": "/tmp/m.gguf"}
                ],
            ),
            patch.object(urllib.request, "build_opener", return_value=_FakeOpener()),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mgr
            ),
        ):
            # 1. Non-streaming chat completions passthrough via OpenAILocalServer
            with self._post_json(
                "/v1/chat/completions",
                {
                    "model": "ternary-bonsai-2.5-27b-q2_0",
                    "messages": [
                        {"role": "system", "content": "You are a coding assistant."},
                        {"role": "user", "content": long_text},
                    ],
                    "tools": [
                        {
                            "type": "function",
                            "function": {"name": "edit_file", "parameters": {}},
                        }
                    ],
                    "response_format": {"type": "json_object"},
                    "max_tokens": 256,
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                chat_res = json.loads(resp.read().decode("utf-8"))

            self.assertEqual(chat_res["choices"][0]["finish_reason"], "tool_calls")
            self.assertEqual(
                chat_res["choices"][0]["message"]["tool_calls"][0]["id"], "call_llama_1"
            )
            self.assertEqual(
                chat_res["usage"],
                {"prompt_tokens": 500, "completion_tokens": 25, "total_tokens": 525},
            )
            self.assertTrue(sent_requests[0][0].endswith("/v1/chat/completions"))
            self.assertEqual(len(sent_requests[0][1]["messages"]), 2)
            self.assertEqual(len(sent_requests[0][1]["messages"][1]["content"]), 15000)
            self.assertEqual(
                sent_requests[0][1]["response_format"], {"type": "json_object"}
            )

            # 2. Streaming SSE chat completions passthrough via OpenAILocalServer
            with self._post_json(
                "/v1/chat/completions",
                {
                    "model": "ternary-bonsai-2.5-27b-q2_0",
                    "messages": [{"role": "user", "content": "stream"}],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                },
            ) as sresp:
                self.assertEqual(sresp.status, 200)
                raw_sse = sresp.read().decode("utf-8")
            sse_lines = [
                ln[6:] for ln in raw_sse.splitlines() if ln.startswith("data: ")
            ]
            self.assertEqual(sse_lines[-1], "[DONE]")
            sse_objs = [json.loads(c) for c in sse_lines[:-1]]
            self.assertTrue(
                any(
                    o.get("usage")
                    == {
                        "prompt_tokens": 111,
                        "completion_tokens": 22,
                        "total_tokens": 133,
                    }
                    for o in sse_objs
                )
            )

            # 3. Embeddings passthrough via OpenAILocalServer
            with self._post_json(
                "/v1/embeddings",
                {
                    "model": "ternary-bonsai-2.5-27b-q2_0",
                    "input": "embed me",
                    "dimensions": 2,
                },
            ) as eresp:
                self.assertEqual(eresp.status, 200)
                emb_res = json.loads(eresp.read().decode("utf-8"))

            self.assertTrue(sent_requests[2][0].endswith("/v1/embeddings"))
            self.assertEqual(emb_res["data"][0]["embedding"], [0.25, 0.75])
            self.assertEqual(emb_res["usage"], {"prompt_tokens": 9, "total_tokens": 9})


class TestOpenAIResponsesAPI(unittest.TestCase):
    """Tests for stateful /v1/responses API (POST/GET/DELETE, SSE, chaining, TTL/LRU, security)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "openai_server.json"
        self.srv = OpenAILocalServer(config_path=self.cfg_path)
        self.port = _alloc_free_port()
        res = self.srv.start(port=self.port)
        self.assertTrue(res["success"], res)
        self.api_key = self.srv.api_key
        self.assertTrue(self.srv.require_auth)

    def tearDown(self):
        self.srv.stop()
        self.tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        payload=None,
        headers=None,
        include_auth: bool = True,
    ):
        hdrs = {}
        if include_auth:
            hdrs["Authorization"] = f"Bearer {self.api_key}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers=hdrs,
            method=method,
        )
        return urllib.request.urlopen(req, timeout=10)

    def test_responses_non_streaming_string_and_structured_inputs_tools_reasoning_and_text_format(
        self,
    ):
        captured = {}

        def _fake_chat(**kwargs):
            captured.update(kwargs)
            return (
                True,
                {
                    "content": "Checking weather now.",
                    "reasoning": "Need to call get_weather for Reykjavik.",
                    "tool_calls": [
                        {
                            "id": "call_resp_1",
                            "type": "function",
                            "function": {
                                "name": "get_weather",
                                "arguments": '{"city":"Reykjavik"}',
                            },
                        }
                    ],
                    "finish_reason": "tool_calls",
                    "usage": {
                        "prompt_tokens": 31,
                        "completion_tokens": 19,
                        "total_tokens": 50,
                    },
                },
            )

        schema = {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        }
        with patch.object(bridge_server, "_execute_local_ollama_chat", _fake_chat):
            with self._request(
                "POST",
                "/v1/responses",
                {
                    "model": "qwen2.5-coder:7b",
                    "instructions": "Be concise.",
                    "input": "What is the weather in Reykjavik?",
                    "reasoning": {"effort": "high"},
                    "temperature": 0.2,
                    "top_p": 0.9,
                    "max_output_tokens": 256,
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": "weather_city",
                            "schema": schema,
                        }
                    },
                    "tools": [
                        {
                            "type": "function",
                            "name": "get_weather",
                            "description": "Fetch weather",
                            "parameters": schema,
                        }
                    ],
                    "tool_choice": {"type": "function", "name": "get_weather"},
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))

        self.assertTrue(body["id"].startswith("resp_"))
        self.assertEqual(body["object"], "response")
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["model"], "qwen2.5-coder:7b")
        self.assertEqual(body["output_text"], "Checking weather now.")
        self.assertEqual(
            body["usage"],
            {"input_tokens": 31, "output_tokens": 19, "total_tokens": 50},
        )
        output_types = [item["type"] for item in body["output"]]
        self.assertEqual(output_types, ["reasoning", "message", "function_call"])
        self.assertEqual(
            body["output"][0]["summary"][0]["text"],
            "Need to call get_weather for Reykjavik.",
        )
        self.assertEqual(
            body["output"][1]["content"][0]["text"], "Checking weather now."
        )
        self.assertEqual(body["output"][2]["call_id"], "call_resp_1")
        self.assertEqual(body["output"][2]["name"], "get_weather")
        self.assertEqual(body["output"][2]["arguments"], '{"city":"Reykjavik"}')

        # Verify backend translation
        self.assertEqual(captured["ollama_messages"][0]["role"], "system")
        self.assertEqual(captured["ollama_messages"][0]["content"], "Be concise.")
        self.assertEqual(captured["ollama_messages"][1]["role"], "user")
        self.assertEqual(captured["reasoning_effort"], "high")
        self.assertEqual(captured["temperature"], 0.2)
        self.assertEqual(captured["top_p"], 0.9)
        self.assertEqual(captured["max_tokens"], 256)
        self.assertEqual(captured["tools"][0]["function"]["name"], "get_weather")
        self.assertEqual(
            captured["tool_choice"],
            {"type": "function", "function": {"name": "get_weather"}},
        )
        self.assertEqual(captured["response_format"]["type"], "json_schema")

    def test_responses_streaming_sse_lifecycle_text_and_function_calls(self):
        def _fake_stream(**kwargs):
            on_delta = kwargs.get("on_delta")
            if on_delta:
                on_delta({"reasoning": "Thinking..."})
                on_delta({"content": "Hello "})
                on_delta({"content": "world"})
                on_delta(
                    {
                        "tool_calls": [
                            {
                                "id": "call_s_resp_1",
                                "type": "function",
                                "function": {
                                    "name": "run_cmd",
                                    "arguments": '{"cmd":"ls"}',
                                },
                            }
                        ]
                    }
                )
            return (
                True,
                {
                    "content": "Hello world",
                    "reasoning": "Thinking...",
                    "tool_calls": [
                        {
                            "id": "call_s_resp_1",
                            "type": "function",
                            "function": {
                                "name": "run_cmd",
                                "arguments": '{"cmd":"ls"}',
                            },
                        }
                    ],
                    "finish_reason": "tool_calls",
                    "usage": {
                        "prompt_tokens": 12,
                        "completion_tokens": 8,
                        "total_tokens": 20,
                    },
                },
            )

        with patch.object(bridge_server, "_execute_local_ollama_chat", _fake_stream):
            with self._request(
                "POST",
                "/v1/responses",
                {
                    "model": "qwen2.5-coder:7b",
                    "input": "Run ls",
                    "stream": True,
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                raw_sse = resp.read().decode("utf-8")

        events = []
        current_event = None
        for line in raw_sse.splitlines():
            if line.startswith("event: "):
                current_event = line[7:].strip()
            elif line.startswith("data: "):
                payload = json.loads(line[6:])
                events.append((current_event, payload))

        event_types = [ev for ev, _ in events]
        for required in (
            "response.created",
            "response.in_progress",
            "response.output_item.added",
            "response.content_part.added",
            "response.output_text.delta",
            "response.output_text.done",
            "response.content_part.done",
            "response.function_call_arguments.delta",
            "response.function_call_arguments.done",
            "response.output_item.done",
            "response.completed",
        ):
            self.assertIn(required, event_types)

        # Monotonic sequence_number
        seq_nums = [p["sequence_number"] for _, p in events]
        self.assertEqual(seq_nums, list(range(len(seq_nums))))

        completed = events[-1][1]["response"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["output_text"], "Hello world")
        self.assertEqual(
            completed["usage"],
            {"input_tokens": 12, "output_tokens": 8, "total_tokens": 20},
        )
        # Stored in memory and retrievable via GET
        with self._request("GET", f"/v1/responses/{completed['id']}") as get_resp:
            self.assertEqual(get_resp.status, 200)
            fetched = json.loads(get_resp.read().decode("utf-8"))
        self.assertEqual(fetched["id"], completed["id"])

    def test_responses_previous_response_id_chaining_store_false_and_404(self):
        seen_histories = []

        def _fake_chat(**kwargs):
            seen_histories.append(list(kwargs.get("passthrough_messages") or []))
            if len(seen_histories) == 1:
                return (
                    True,
                    {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_chain_1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"README.md"}',
                                },
                            }
                        ],
                        "finish_reason": "tool_calls",
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "total_tokens": 15,
                        },
                    },
                )
            return (
                True,
                {
                    "content": "README says hello.",
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": {
                        "prompt_tokens": 25,
                        "completion_tokens": 6,
                        "total_tokens": 31,
                    },
                },
            )

        with patch.object(bridge_server, "_execute_local_ollama_chat", _fake_chat):
            # Turn 1
            with self._request(
                "POST",
                "/v1/responses",
                {"model": "qwen2.5-coder:7b", "input": "Read README.md"},
            ) as r1:
                resp1 = json.loads(r1.read().decode("utf-8"))
            resp1_id = resp1["id"]

            # Turn 2 with previous_response_id and function_call_output
            with self._request(
                "POST",
                "/v1/responses",
                {
                    "model": "qwen2.5-coder:7b",
                    "previous_response_id": resp1_id,
                    "input": [
                        {
                            "type": "function_call_output",
                            "call_id": "call_chain_1",
                            "output": "Hello from README",
                        }
                    ],
                },
            ) as r2:
                self.assertEqual(r2.status, 200)
                resp2 = json.loads(r2.read().decode("utf-8"))
            self.assertEqual(resp2["previous_response_id"], resp1_id)
            self.assertEqual(resp2["output_text"], "README says hello.")

            # Turn 2 history must include Turn 1 user + assistant tool_call + Turn 2 tool result
            roles_turn2 = [m["role"] for m in seen_histories[1]]
            self.assertEqual(roles_turn2, ["user", "assistant", "tool"])
            self.assertEqual(seen_histories[1][2]["tool_call_id"], "call_chain_1")

            # store=False must NOT persist
            with self._request(
                "POST",
                "/v1/responses",
                {
                    "model": "qwen2.5-coder:7b",
                    "input": "Ephemeral turn",
                    "store": False,
                },
            ) as r3:
                resp3 = json.loads(r3.read().decode("utf-8"))
            with self.assertRaises(urllib.error.HTTPError) as ctx_ephem:
                self._request("GET", f"/v1/responses/{resp3['id']}")
            self.assertEqual(ctx_ephem.exception.code, 404)

            # Unknown previous_response_id -> 404 response_not_found
            with self.assertRaises(urllib.error.HTTPError) as ctx_404:
                self._request(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "qwen2.5-coder:7b",
                        "previous_response_id": "resp_does_not_exist",
                        "input": "continue",
                    },
                )
            self.assertEqual(ctx_404.exception.code, 404)
            err_404 = json.loads(ctx_404.exception.read().decode("utf-8"))
            self.assertEqual(err_404["error"]["code"], "response_not_found")

    def test_responses_get_delete_and_auth_security_negative_controls(self):
        def _fake_chat(**kwargs):
            return (
                True,
                {
                    "content": "ok",
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": {
                        "prompt_tokens": 5,
                        "completion_tokens": 2,
                        "total_tokens": 7,
                    },
                },
            )

        with patch.object(bridge_server, "_execute_local_ollama_chat", _fake_chat):
            # Create using x-api-key header (alternative auth)
            with self._request(
                "POST",
                "/v1/responses",
                {"model": "qwen2.5-coder:7b", "input": "ping"},
                headers={"x-api-key": self.api_key},
                include_auth=False,
            ) as r1:
                self.assertEqual(r1.status, 200)
                resp_id = json.loads(r1.read().decode("utf-8"))["id"]

            # Missing auth on POST, GET, DELETE -> 401
            for method, path, payload in (
                ("POST", "/v1/responses", {"model": "qwen2.5-coder:7b", "input": "hi"}),
                ("GET", f"/v1/responses/{resp_id}", None),
                ("DELETE", f"/v1/responses/{resp_id}", None),
            ):
                with self.assertRaises(urllib.error.HTTPError) as ctx_401:
                    self._request(method, path, payload=payload, include_auth=False)
                self.assertEqual(ctx_401.exception.code, 401)

            # Remote HTTP(S) input_image URL -> 400 (SSRF guard)
            with self.assertRaises(urllib.error.HTTPError) as ctx_ssrf:
                self._request(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "llava",
                        "input": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "input_image",
                                        "image_url": "https://evil.example/img.png",
                                    }
                                ],
                            }
                        ],
                    },
                )
            self.assertEqual(ctx_ssrf.exception.code, 400)
            ssrf_err = json.loads(ctx_ssrf.exception.read().decode("utf-8"))["error"]
            self.assertEqual(ssrf_err["code"], "invalid_input")
            self.assertIn("base64", ssrf_err["message"].lower())

            # Authorized GET -> 200
            with self._request("GET", f"/v1/responses/{resp_id}") as gr:
                self.assertEqual(gr.status, 200)
                self.assertEqual(json.loads(gr.read().decode("utf-8"))["id"], resp_id)

            # Authorized DELETE -> 200 deleted=True
            with self._request("DELETE", f"/v1/responses/{resp_id}") as dr:
                self.assertEqual(dr.status, 200)
                del_body = json.loads(dr.read().decode("utf-8"))
                self.assertTrue(del_body["deleted"])
                self.assertEqual(del_body["id"], resp_id)

            # Subsequent GET & DELETE -> 404
            with self.assertRaises(urllib.error.HTTPError) as ctx_after_del:
                self._request("GET", f"/v1/responses/{resp_id}")
            self.assertEqual(ctx_after_del.exception.code, 404)

    def test_responses_store_bounded_lru_byte_cap_and_ttl_eviction(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            bounded_srv = OpenAILocalServer(
                config_path=Path(tmp.name) / "bounded.json",
                responses_store_max=2,
                responses_store_max_bytes=1024,
                responses_store_ttl=0.15,
            )
            bounded_srv.store_response(
                "resp_1",
                {"id": "resp_1", "output": []},
                [{"role": "user", "content": "a"}],
                [{"role": "user", "content": "a"}],
            )
            bounded_srv.store_response(
                "resp_2",
                {"id": "resp_2", "output": []},
                [{"role": "user", "content": "b"}],
                [{"role": "user", "content": "b"}],
            )
            # Touch resp_1 so resp_2 is LRU
            self.assertIsNotNone(bounded_srv.get_stored_response("resp_1"))
            bounded_srv.store_response(
                "resp_3",
                {"id": "resp_3", "output": []},
                [{"role": "user", "content": "c"}],
                [{"role": "user", "content": "c"}],
            )
            self.assertIsNone(bounded_srv.get_stored_response("resp_2"))
            self.assertIsNotNone(bounded_srv.get_stored_response("resp_1"))
            self.assertIsNotNone(bounded_srv.get_stored_response("resp_3"))

            # Byte cap eviction: storing an ~800-byte entry evicts older entries
            bounded_srv.store_response(
                "resp_big",
                {"id": "resp_big", "output": [{"text": "x" * 700}]},
                [{"role": "user", "content": "big"}],
                [{"role": "user", "content": "big"}],
            )
            self.assertIsNotNone(bounded_srv.get_stored_response("resp_big"))
            self.assertLessEqual(bounded_srv._responses_store_bytes, 1024)

            # TTL eviction
            time.sleep(0.2)
            self.assertIsNone(bounded_srv.get_stored_response("resp_big"))
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
