"""Tests for OpenAILocalServer bounded payload store, detail endpoint, and redaction guards (T145)."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from desktop import bridge_server
from desktop.bridge_server import (
    _OPENAI_LOG_BUFFER_MAX,
    _OPENAI_PAYLOAD_CACHE_MAX,
    _OPENAI_PAYLOAD_MAX_BYTES,
    PAI_BRIDGE_TOKEN,
    OpenAILocalServer,
    PAIBridgeHandler,
)


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _dynamic_hugur_key(suffix: str = "secret9876543210") -> str:
    return "".join(["sk-", "hugur-", suffix])


def _dynamic_bearer(suffix: str = "tok_live_abc123456") -> str:
    return "".join(["Bear", "er ", suffix])


class TestOpenAIPayloadStoreAndDetailAPI(unittest.TestCase):
    """End-to-end and unit tests for bounded payload caching, redaction, and GET /api/local-server/logs/<id>."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._bridge_httpd = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls._bridge_port = cls._bridge_httpd.server_address[1]
        cls._bridge_thread = threading.Thread(
            target=cls._bridge_httpd.serve_forever, daemon=True
        )
        cls._bridge_thread.start()
        cls.bridge_url = f"http://127.0.0.1:{cls._bridge_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._bridge_httpd.shutdown()
        cls._bridge_httpd.server_close()
        cls._bridge_thread.join(timeout=3)

    def _bridge_get(self, path: str, with_token: bool = True) -> tuple[int, dict]:
        headers = {"X-PAI-Token": PAI_BRIDGE_TOKEN} if with_token else {}
        req = urllib.request.Request(f"{self.bridge_url}{path}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = {"raw": body}
            return exc.code, parsed

    def _bridge_post(self, path: str, payload: dict) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.bridge_url}{path}",
            data=data,
            method="POST",
            headers={
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_non_streaming_chat_completions_captures_payloads_tokens_and_tools(
        self,
    ) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        srv.require_auth = True
        secret_key = _dynamic_hugur_key("nonstream01")
        srv.api_key = secret_key
        try:
            res = srv.start(port=_free_loopback_port())
            self.assertTrue(res["success"])
            openai_url = f"http://127.0.0.1:{srv._bound_port}/v1/chat/completions"

            fake_tool_calls = [
                {
                    "id": "call_read_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": "README.md"}),
                    },
                }
            ]

            def _fake_chat(**kwargs):
                return True, {
                    "content": "",
                    "tool_calls": fake_tool_calls,
                    "finish_reason": "tool_calls",
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 35,
                        "total_tokens": 155,
                    },
                }

            req_body = {
                "model": "qwen2.5-coder:7b",
                "messages": [
                    {
                        "role": "user",
                        "content": f"Inspect README with key {secret_key}",
                    }
                ],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "parameters": {"type": "object"},
                        },
                    }
                ],
                "tool_choice": "auto",
            }
            req = urllib.request.Request(
                openai_url,
                data=json.dumps(req_body).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {secret_key}",
                },
            )
            with (
                patch.object(bridge_server, "_execute_local_ollama_chat", _fake_chat),
                patch.object(bridge_server, "_openai_local_server", srv),
            ):
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    _ = json.loads(resp.read().decode("utf-8"))

                # 1. List endpoint stays compact (no request_payload / response_payload)
                st_list, list_data = self._bridge_get(
                    "/api/local-server/logs?include_headers=false"
                )
                self.assertEqual(st_list, 200)
                self.assertEqual(list_data["count"], 1)
                row = list_data["logs"][0]
                self.assertEqual(row["prompt_tokens"], 120)
                self.assertEqual(row["completion_tokens"], 35)
                self.assertEqual(row["total_tokens"], 155)
                self.assertEqual(row["finish_reason"], "tool_calls")
                self.assertEqual(row["tool_call_count"], 1)
                self.assertTrue(row["has_payload"])
                self.assertNotIn("request_payload", row)
                self.assertNotIn("response_payload", row)

                # 2. Detail endpoint returns full redacted payloads
                st_det, det_data = self._bridge_get(
                    f"/api/local-server/logs/{row['id']}"
                )
                self.assertEqual(st_det, 200)
                log_detail = det_data["log"]
                self.assertFalse(log_detail["payload_evicted"])
                self.assertEqual(
                    log_detail["headers"]["Authorization"], "Bearer [REDACTED]"
                )
                self.assertEqual(
                    log_detail["request_payload"]["model"], "qwen2.5-coder:7b"
                )
                self.assertEqual(len(log_detail["request_payload"]["tools"]), 1)
                self.assertEqual(
                    log_detail["response_payload"]["choices"][0]["message"][
                        "tool_calls"
                    ][0]["function"]["name"],
                    "read_file",
                )
                # Raw API key must never appear anywhere in serialized response
                serialized = json.dumps(det_data)
                self.assertNotIn(secret_key, serialized)
                self.assertIn("sk-hugur-[REDACTED]", serialized)
        finally:
            srv.stop()
            tmp.cleanup()

    def test_streaming_chat_completions_accumulates_content_and_tool_calls(
        self,
    ) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        srv.require_auth = False
        try:
            res = srv.start(port=_free_loopback_port())
            self.assertTrue(res["success"])
            openai_url = f"http://127.0.0.1:{srv._bound_port}/v1/chat/completions"

            def _fake_stream_chat(**kwargs):
                on_delta = kwargs.get("on_delta")
                if on_delta:
                    on_delta({"content": "Checking "})
                    on_delta({"content": "files..."})
                    on_delta(
                        {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_s1",
                                    "type": "function",
                                    "function": {
                                        "name": "list_dir",
                                        "arguments": '{"path":',
                                    },
                                }
                            ]
                        }
                    )
                    on_delta(
                        {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": '"src"}'},
                                }
                            ]
                        }
                    )
                return True, {
                    "content": "Checking files...",
                    "tool_calls": [],
                    "finish_reason": "tool_calls",
                    "usage": {
                        "prompt_tokens": 42,
                        "completion_tokens": 18,
                        "total_tokens": 60,
                    },
                }

            req = urllib.request.Request(
                openai_url,
                data=json.dumps(
                    {
                        "model": "qwen2.5-coder:7b",
                        "stream": True,
                        "messages": [{"role": "user", "content": "List src"}],
                    }
                ).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with (
                patch.object(
                    bridge_server, "_execute_local_ollama_chat", _fake_stream_chat
                ),
                patch.object(bridge_server, "_openai_local_server", srv),
            ):
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    _ = resp.read()

                st_list, list_data = self._bridge_get("/api/local-server/logs")
                self.assertEqual(st_list, 200)
                row = list_data["logs"][0]
                self.assertTrue(row["stream"])
                self.assertEqual(row["prompt_tokens"], 42)
                self.assertEqual(row["completion_tokens"], 18)
                self.assertEqual(row["total_tokens"], 60)
                self.assertEqual(row["finish_reason"], "tool_calls")
                self.assertEqual(row["tool_call_count"], 1)

                st_det, det_data = self._bridge_get(
                    f"/api/local-server/logs/{row['id']}"
                )
                self.assertEqual(st_det, 200)
                msg = det_data["log"]["response_payload"]["choices"][0]["message"]
                self.assertEqual(msg["content"], "Checking files...")
                self.assertEqual(len(msg["tool_calls"]), 1)
                self.assertEqual(msg["tool_calls"][0]["id"], "call_s1")
                self.assertEqual(msg["tool_calls"][0]["function"]["name"], "list_dir")
                self.assertEqual(
                    msg["tool_calls"][0]["function"]["arguments"], '{"path":"src"}'
                )
        finally:
            srv.stop()
            tmp.cleanup()

    def test_error_response_captures_request_and_error_payload(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        srv.require_auth = False
        try:
            res = srv.start(port=_free_loopback_port())
            self.assertTrue(res["success"])
            openai_url = f"http://127.0.0.1:{srv._bound_port}/v1/chat/completions"
            req = urllib.request.Request(
                openai_url,
                data=json.dumps({"model": "missing-model", "messages": []}).encode(
                    "utf-8"
                ),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with patch.object(bridge_server, "_openai_local_server", srv):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
                _ = ctx.exception.read()

                _, list_data = self._bridge_get("/api/local-server/logs")
                row = list_data["logs"][0]
                self.assertEqual(row["status"], 400)
                self.assertTrue(row["has_payload"])

                st_det, det_data = self._bridge_get(
                    f"/api/local-server/logs/{row['id']}"
                )
                self.assertEqual(st_det, 200)
                self.assertEqual(
                    det_data["log"]["request_payload"]["model"], "missing-model"
                )
                self.assertEqual(
                    det_data["log"]["response_payload"]["error"]["code"],
                    "invalid_messages",
                )
        finally:
            srv.stop()
            tmp.cleanup()

    def test_base64_image_replacement_secret_scrubbing_and_truncation(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        try:
            fake_b64 = "A" * 5000
            secret_bearer = _dynamic_bearer("supersecretvalue999")
            secret_key = _dynamic_hugur_key("leakcheck007")
            entry = srv.record_log(
                method="POST",
                path="/v1/chat/completions",
                status=200,
                latency_ms=12.5,
                model="llava",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                finish_reason="stop",
                headers={"Authorization": secret_bearer},
                request_payload={
                    "model": "llava",
                    "api_key": secret_key,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": f"Auth: {secret_bearer}"},
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": f"data:image/png;base64,{fake_b64}"
                                    },
                                },
                            ],
                        }
                    ],
                },
                response_payload={
                    "choices": [{"message": {"content": "hello world " * 7000}}],
                },
            )
            detail = srv.get_log_detail(entry["id"])
            assert detail is not None
            serialized = json.dumps(detail)
            self.assertNotIn("supersecretvalue999", serialized)
            self.assertNotIn(secret_key, serialized)
            self.assertNotIn(fake_b64, serialized)
            self.assertIn("[base64 image/png omitted: 5,000 bytes]", serialized)
            self.assertEqual(detail["request_payload"]["api_key"], "[REDACTED]")
            self.assertFalse(detail["request_truncated"])
            self.assertTrue(detail["response_truncated"])
            self.assertGreater(detail["response_bytes"], _OPENAI_PAYLOAD_MAX_BYTES)
            self.assertIsInstance(detail["response_payload"], str)
            self.assertIn("[truncated at", detail["response_payload"])
        finally:
            tmp.cleanup()

    def test_bounded_lru_eviction_across_500_requests_and_clear(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        try:
            for i in range(1, _OPENAI_LOG_BUFFER_MAX + 1):
                srv.record_log(
                    method="POST",
                    path="/v1/chat/completions",
                    status=200,
                    latency_ms=5.0,
                    model="qwen2.5-coder:7b",
                    prompt_tokens=10,
                    completion_tokens=5,
                    total_tokens=15,
                    finish_reason="stop",
                    headers={"Authorization": _dynamic_bearer(f"tok_{i}")},
                    request_payload={"idx": i},
                    response_payload={"reply": i},
                )
            self.assertEqual(len(srv._logs), _OPENAI_LOG_BUFFER_MAX)
            self.assertEqual(len(srv._payloads), _OPENAI_PAYLOAD_CACHE_MAX)

            # Oldest entry (#1) is still in 500-entry metadata buffer, but payload was evicted
            evicted = srv.get_log_detail(1)
            assert evicted is not None
            self.assertTrue(evicted["payload_evicted"])
            self.assertIsNone(evicted["request_payload"])
            self.assertIsNone(evicted["response_payload"])
            self.assertEqual(evicted["prompt_tokens"], 10)
            self.assertEqual(evicted["completion_tokens"], 5)
            self.assertEqual(evicted["total_tokens"], 15)
            self.assertEqual(evicted["finish_reason"], "stop")
            self.assertEqual(evicted["headers"]["Authorization"], "Bearer [REDACTED]")

            # Newest entry (#500) still has its full payload
            recent = srv.get_log_detail(_OPENAI_LOG_BUFFER_MAX)
            assert recent is not None
            self.assertFalse(recent["payload_evicted"])
            self.assertEqual(recent["request_payload"], {"idx": _OPENAI_LOG_BUFFER_MAX})

            # POST /api/local-server/logs/clear clears both ring buffer and payload cache
            with patch.object(bridge_server, "_openai_local_server", srv):
                st_clr, clr_data = self._bridge_post("/api/local-server/logs/clear", {})
                self.assertEqual(st_clr, 200)
                self.assertTrue(clr_data["success"])
            self.assertEqual(len(srv._logs), 0)
            self.assertEqual(len(srv._payloads), 0)
            self.assertIsNone(srv.get_log_detail(_OPENAI_LOG_BUFFER_MAX))
        finally:
            tmp.cleanup()

    def test_detail_endpoint_security_negative_controls(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        try:
            with patch.object(bridge_server, "_openai_local_server", srv):
                # Missing token -> 403
                st_unauth, _ = self._bridge_get(
                    "/api/local-server/logs/1", with_token=False
                )
                self.assertEqual(st_unauth, 403)

                # Invalid / traversal IDs -> 400
                for bad_id in ("0", "-1", "abc", "../status", "1/extra"):
                    st_bad, _ = self._bridge_get(f"/api/local-server/logs/{bad_id}")
                    self.assertEqual(st_bad, 400, f"Expected 400 for id={bad_id!r}")

                # Non-existent valid ID -> 404
                st_missing, _ = self._bridge_get("/api/local-server/logs/999999")
                self.assertEqual(st_missing, 404)
        finally:
            tmp.cleanup()

    def test_responses_api_payload_inspector_capture_and_redaction(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        srv = OpenAILocalServer(config_path=Path(tmp.name) / "cfg.json")
        srv.require_auth = False
        try:
            res = srv.start(port=_free_loopback_port())
            self.assertTrue(res["success"])
            responses_url = f"http://127.0.0.1:{srv._bound_port}/v1/responses"
            fake_b64 = "B" * 2048
            secret_tok = _dynamic_bearer("respsecret999")

            def _fake_chat(**kwargs):
                return (
                    True,
                    {
                        "content": "Calling tool.",
                        "tool_calls": [
                            {
                                "id": "call_r_insp_1",
                                "type": "function",
                                "function": {
                                    "name": "search_repo",
                                    "arguments": '{"q":"responses"}',
                                },
                            }
                        ],
                        "finish_reason": "tool_calls",
                        "usage": {
                            "prompt_tokens": 55,
                            "completion_tokens": 17,
                            "total_tokens": 72,
                        },
                    },
                )

            req = urllib.request.Request(
                responses_url,
                data=json.dumps(
                    {
                        "model": "qwen2.5-coder:7b",
                        "input": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "input_text",
                                        "text": f"Find responses with {secret_tok}",
                                    },
                                    {
                                        "type": "input_image",
                                        "image_url": f"data:image/png;base64,{fake_b64}",
                                    },
                                ],
                            }
                        ],
                    }
                ).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": secret_tok,
                },
            )
            with (
                patch.object(bridge_server, "_execute_local_ollama_chat", _fake_chat),
                patch.object(bridge_server, "_openai_local_server", srv),
            ):
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))

                st_list, list_data = self._bridge_get(
                    "/api/local-server/logs?include_headers=false"
                )
                self.assertEqual(st_list, 200)
                row = list_data["logs"][0]
                self.assertEqual(row["path"], "/v1/responses")
                self.assertEqual(row["prompt_tokens"], 55)
                self.assertEqual(row["completion_tokens"], 17)
                self.assertEqual(row["total_tokens"], 72)
                self.assertEqual(row["tool_call_count"], 1)

                st_det, det_data = self._bridge_get(
                    f"/api/local-server/logs/{row['id']}"
                )
                self.assertEqual(st_det, 200)
                detail = det_data["log"]
                serialized = json.dumps(detail)
                self.assertNotIn("respsecret999", serialized)
                self.assertNotIn(fake_b64, serialized)
                self.assertIn("[base64 image/png omitted: 2,048 bytes]", serialized)
                self.assertEqual(detail["response_payload"]["id"], body["id"])
                fn_items = [
                    it
                    for it in detail["response_payload"]["output"]
                    if it.get("type") == "function_call"
                ]
                self.assertEqual(len(fn_items), 1)
                self.assertEqual(fn_items[0]["name"], "search_repo")
        finally:
            srv.stop()
            tmp.cleanup()

    def test_developer_ui_codex_quick_connect_and_responses_inspector_js(self) -> None:
        import shutil
        import subprocess

        repo_root = Path(__file__).resolve().parents[1]
        index_html = (repo_root / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertIn('id="dev-tab-codex"', index_html)
        self.assertIn('data-dev-snippet="codex"', index_html)
        self.assertIn('id="dev-inspector-chain-meta"', index_html)
        self.assertIn('id="dev-inspector-prev-id"', index_html)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not installed")

        js_script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const src = fs.readFileSync('desktop/ui/modules/settings/local_server.js', 'utf8')
  .replace(/^export\s+(const|let|var|function|async\s+function)\s+/gm, '$1 ')
  .replace(/^export\s+\{[^}]*\};?/gm, '')
  .replace(/^import\s+[\s\S]*?from\s+['"][^'"]+['"];?/gm, '');

const exported = {};
const sandbox = {
  exported,
  window: {},
  document: { getElementById: () => null, querySelectorAll: () => [], addEventListener: () => {} },
  console,
  URL,
  setTimeout,
  clearTimeout,
  createSingleFlightPoller: () => ({ start() {}, stop() {}, trigger() {} }),
  registerVisibilityListener: () => {},
  availableModels: ['qwen2.5-coder:7b'],
  escapeHtml: (s) => String(s ?? ''),
};
vm.createContext(sandbox);
vm.runInContext(
  src + '\nObject.assign(exported, { _devServerState, _devBuildQuickConnectSnippet, _devExtractToolsView, _devBuildReplayCurl });',
  sandbox
);
exported._devServerState.port = 11435;
exported._devServerState.baseUrl = 'http://127.0.0.1:11435/v1';
exported._devServerState.requireAuth = true;
exported._devServerState.apiKey = ['sk', 'hugur', 'livekey123456'].join('-');
exported._devServerState.apiKeyMasked = ['sk', 'hugur', '****56'].join('-');

// 1. Codex CLI snippet masked vs live key
exported._devServerState.snippetTab = 'codex';
const codexMasked = exported._devBuildQuickConnectSnippet({ includeLiveKey: false });
assert.match(codexMasked, /export OPENAI_BASE_URL="http:\/\/127\.0\.0\.1:11435\/v1"/);
assert.match(codexMasked, /export OPENAI_API_KEY="sk-hugur-\*\*\*\*56"/);
assert.match(codexMasked, /codex --model qwen2\.5-coder:7b/);

const codexLive = exported._devBuildQuickConnectSnippet({ includeLiveKey: true });
assert.match(codexLive, /livekey123456/);

// 2. cURL snippet includes /v1/responses example
exported._devServerState.snippetTab = 'curl';
const curlSnippet = exported._devBuildQuickConnectSnippet({ includeLiveKey: false });
assert.match(curlSnippet, /\/v1\/chat\/completions/);
assert.match(curlSnippet, /\/v1\/responses/);

// 3. _devExtractToolsView parses Responses API function_call items & previous_response_id
const toolsView = exported._devExtractToolsView({
  request_payload: {
    model: 'qwen2.5-coder:7b',
    previous_response_id: 'resp_prev_001',
    tools: [{ type: 'function', name: 'read_file', parameters: {} }],
  },
  response_payload: {
    id: 'resp_cur_002',
    object: 'response',
    output: [
      {
        type: 'function_call',
        id: 'fc_1',
        call_id: 'call_42',
        name: 'read_file',
        arguments: '{"path":"main.py"}',
      },
    ],
  },
});
assert.equal(toolsView.count, 1);
assert.equal(toolsView.payload.previous_response_id, 'resp_prev_001');
assert.equal(toolsView.payload.response_id, 'resp_cur_002');
assert.equal(toolsView.payload.tool_calls.length, 1);
assert.equal(toolsView.payload.tool_calls[0].call_id, 'call_42');
assert.equal(toolsView.payload.tool_calls[0].name, 'read_file');
assert.equal(toolsView.payload.tool_calls[0].arguments, '{"path":"main.py"}');

// 4. _devBuildReplayCurl handles POST /v1/responses and DELETE /v1/responses/{id}
const postCurl = exported._devBuildReplayCurl({
  method: 'POST',
  path: '/v1/responses',
  headers: { Authorization: 'Bearer [REDACTED]' },
  request_payload: { model: 'qwen2.5-coder:7b', input: 'hi' },
});
assert.match(postCurl, /-X POST/);
assert.match(postCurl, /\/v1\/responses/);
assert.match(postCurl, /Authorization: Bearer <YOUR_HUGUR_API_KEY>/);
assert.match(postCurl, /-d '/);

const delCurl = exported._devBuildReplayCurl({
  method: 'DELETE',
  path: '/v1/responses/resp_abc',
  headers: { Authorization: 'Bearer [REDACTED]' },
});
assert.match(delCurl, /-X DELETE/);
assert.match(delCurl, /\/v1\/responses\/resp_abc/);
assert.doesNotMatch(delCurl, /-d '/);
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js_script],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node JS inspector verification failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
