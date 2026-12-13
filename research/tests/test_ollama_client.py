"""Unit tests for research/ollama_client.py loopback HTTP helper."""

from __future__ import annotations

import http.server
import json
import os
import sys
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import ollama_client


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status
        self.read_sizes: list[int | None] = []

    def read(self, n: int | None = None) -> bytes:
        self.read_sizes.append(n)
        return self._body if n is None else self._body[:n]

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args) -> None:
        return None


class TestOllamaClient(unittest.TestCase):
    def test_validate_loopback_base_url_accepts_loopback_hosts(self) -> None:
        self.assertEqual(ollama_client.validate_loopback_base_url("http://127.0.0.1:11434/"), "http://127.0.0.1:11434")
        self.assertEqual(ollama_client.validate_loopback_base_url("http://localhost:11434"), "http://localhost:11434")
        self.assertEqual(ollama_client.validate_loopback_base_url("http://[::1]:11434/"), "http://[::1]:11434")
        self.assertEqual(
            ollama_client.validate_loopback_base_url("http://127.0.0.1:11434/v1", strip_path=True),
            "http://127.0.0.1:11434",
        )

    def test_validate_loopback_base_url_rejects_non_loopback_and_non_http(self) -> None:
        for bad in (
            "http://192.168.1.50:11434",
            "http://10.0.0.5:11434",
            "http://example.com:11434",
            "file:///etc/passwd",
            "ftp://127.0.0.1:11434",
            "",
        ):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad!r}"):
                ollama_client.validate_loopback_base_url(bad)

    def test_resolve_env_loopback_url_honors_loopback_and_falls_back_on_external(self) -> None:
        warnings: list[str] = []
        with patch.dict(os.environ, {"OLLAMA_HOST": "http://192.168.1.100:11434"}):
            res = ollama_client.resolve_env_loopback_url(on_non_loopback=warnings.append)
            self.assertEqual(res, ollama_client.DEFAULT_OLLAMA_BASE_URL)
            self.assertEqual(warnings, ["http://192.168.1.100:11434"])

        with patch.dict(os.environ, {"OLLAMA_HOST": "localhost:11500"}):
            self.assertEqual(ollama_client.resolve_env_loopback_url(), "http://localhost:11500")

        with patch.dict(os.environ, {"OLLAMA_HOST": "[::1]:11435"}):
            self.assertEqual(ollama_client.resolve_env_loopback_url(), "http://[::1]:11435")

    def test_build_loopback_opener_installs_empty_proxy_handler(self) -> None:
        with patch("urllib.request.build_opener") as mock_build:
            ollama_client.build_loopback_opener()
            mock_build.assert_called_once()
            handlers = mock_build.call_args[0]
            self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in handlers))

    def test_proxy_bypass_against_real_loopback_server_with_hostile_proxy_env(self) -> None:
        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/api/version":
                    body = json.dumps({"version": "0.6.1"}).encode("utf-8")
                elif self.path == "/api/tags":
                    body = json.dumps({"models": [{"name": "llama3.2:3b"}]}).encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:
                return None

        server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = {
                "HTTP_PROXY": "http://127.0.0.1:1",
                "HTTPS_PROXY": "http://127.0.0.1:1",
                "http_proxy": "http://127.0.0.1:1",
                "https_proxy": "http://127.0.0.1:1",
            }
            with patch.dict(os.environ, env):
                base = f"http://127.0.0.1:{port}"
                self.assertTrue(ollama_client.probe_status(base, "/api/version", timeout=2.0))
                self.assertEqual(ollama_client.get_version(base, timeout=2.0), {"version": "0.6.1"})
                self.assertEqual(ollama_client.get_tags(base, timeout=2.0)["models"][0]["name"], "llama3.2:3b")
        finally:
            server.shutdown()
            server.server_close()

    def test_bounded_json_read_enforces_1_mib_limit_negative_control(self) -> None:
        # Exactly at limit succeeds (using small custom limit and default 1 MiB)
        ok_resp = _FakeResp(b'{"ok": true}')
        self.assertEqual(ollama_client.read_bounded_json(ok_resp, max_bytes=12), {"ok": True})
        self.assertEqual(ok_resp.read_sizes, [13])

        # Exceeding default 1 MiB fails closed with ValueError
        oversized = b'{"pad": "' + (b"a" * (ollama_client.DEFAULT_MAX_JSON_BYTES + 16)) + b'"}'
        bad_resp = _FakeResp(oversized)
        with self.assertRaises(ValueError):
            ollama_client.read_bounded_json(bad_resp)
        self.assertEqual(bad_resp.read_sizes, [ollama_client.DEFAULT_MAX_JSON_BYTES + 1])

    def test_probe_status_and_check_status_200(self) -> None:
        mock_opener = MagicMock()
        mock_opener.open.return_value = _FakeResp(b'{"version": "0.5"}', status=500)
        with patch("urllib.request.build_opener", return_value=mock_opener):
            self.assertFalse(ollama_client.probe_status("http://127.0.0.1:11434", "/api/version"))
            self.assertIsNone(ollama_client.get_version("http://127.0.0.1:11434", check_status_200=True))

    def test_evict_model_payload_polling_and_settle(self) -> None:
        seen_requests: list[tuple[str, bytes | None]] = []
        responses = [
            _FakeResp(b'{"done": true}'),
            _FakeResp(json.dumps({"models": [{"name": "qwen2.5:7b"}]}).encode("utf-8")),
            _FakeResp(json.dumps({"models": []}).encode("utf-8")),
        ]

        def _fake_open(req: urllib.request.Request, timeout: float = 5.0) -> _FakeResp:
            seen_requests.append((req.full_url, req.data))
            return responses.pop(0)

        mock_opener = MagicMock()
        mock_opener.open.side_effect = _fake_open

        with patch("urllib.request.build_opener", return_value=mock_opener), \
             patch("ollama_client.time.sleep") as mock_sleep:
            ok = ollama_client.evict_model(
                "qwen2.5:7b",
                include_empty_prompt=True,
                wait_until_unloaded=True,
                poll_timeout=5.0,
                poll_interval=0.2,
                settle_sec=1.5,
            )
            self.assertTrue(ok)
            self.assertEqual(seen_requests[0][0], "http://127.0.0.1:11434/api/generate")
            payload = json.loads((seen_requests[0][1] or b"{}").decode("utf-8"))
            self.assertEqual(payload, {"model": "qwen2.5:7b", "keep_alive": 0, "prompt": "", "stream": False})
            self.assertEqual(seen_requests[1][0], "http://127.0.0.1:11434/api/ps")
            self.assertEqual(seen_requests[2][0], "http://127.0.0.1:11434/api/ps")
            self.assertEqual([c.args[0] for c in mock_sleep.call_args_list], [0.2, 1.5])

    def test_evict_model_rejects_non_loopback_and_handles_error(self) -> None:
        with self.assertRaises(ValueError):
            ollama_client.evict_model("qwen2.5:7b", base_url="http://10.0.0.2:11434")

        mock_opener = MagicMock()
        mock_opener.open.side_effect = OSError("connection refused")
        with patch("urllib.request.build_opener", return_value=mock_opener):
            self.assertFalse(ollama_client.evict_model("qwen2.5:7b"))
            with self.assertRaises(OSError):
                ollama_client.evict_model("qwen2.5:7b", raise_on_error=True)


if __name__ == "__main__":
    unittest.main()
