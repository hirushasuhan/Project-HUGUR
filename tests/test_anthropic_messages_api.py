"""Unit, integration, and security negative-control tests for native Anthropic /v1/messages adapter.

Covers:
1. x-api-key and Authorization: Bearer authentication with constant-time validation,
   HTTP 401 Anthropic authentication_error envelopes, key rotation, and log redaction.
2. CORS preflight OPTIONS /v1/messages allowing x-api-key and anthropic-version for
   loopback origins while blocking external origins and disabled-CORS requests.
3. Threat T21 Host header DNS rebinding guard and JSON Content-Type guard on /v1/messages.
4. Non-streaming POST /v1/messages and POST /v1/messages/ with system blocks, sampling
   parameters (max_tokens, temperature, top_p, top_k, stop_sequences), base64 image
   validation, remote image SSRF rejection, and multi-turn tool_use / tool_result translation.
5. Streaming POST /v1/messages ("stream": true) emitting the full Anthropic SSE lifecycle
   for text_delta and input_json_delta events plus backend error events.
6. Developer View Quick Connect Claude Code tab markup and ANTHROPIC_BASE_URL snippet.
"""

from __future__ import annotations

import base64
import http.client
import json
import socket
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from desktop import bridge_server
from desktop.bridge_server import OpenAILocalServer

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"


def _alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _dynamic_key(suffix: str) -> str:
    return "".join(["sk-", "hugur-", suffix])


def _parse_anthropic_sse(raw_sse: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = ""
    for line in raw_sse.splitlines():
        if line.startswith("event: "):
            cur_event = line[len("event: ") :].strip()
        elif line.startswith("data: "):
            payload = json.loads(line[len("data: ") :])
            events.append((cur_event, payload))
            cur_event = ""
    return events


class TestAnthropicMessagesAPI(unittest.TestCase):
    """End-to-end and unit tests for POST /v1/messages on OpenAILocalServer."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "local_server_config.json"
        self.srv = OpenAILocalServer(config_path=self.cfg_path)
        self.port = _alloc_free_port()
        res = self.srv.start(port=self.port)
        self.assertTrue(res["success"])
        self.base_url = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        try:
            self.srv.stop()
        finally:
            self._tmp.cleanup()

    def _post_messages(
        self,
        payload: dict[str, Any] | bytes,
        *,
        path: str = "/v1/messages",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any] | str, Any]:
        req_headers = {"Content-Type": "application/json"}
        if headers is not None:
            req_headers.update(headers)
        data = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode("utf-8")
        )
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=req_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                ct = resp.headers.get("Content-Type", "")
                if "text/event-stream" in ct:
                    return resp.status, raw, resp.headers
                return resp.status, json.loads(raw), resp.headers
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="ignore")
            try:
                parsed: dict[str, Any] | str = json.loads(raw)
            except ValueError:
                parsed = raw
            return exc.code, parsed, exc.headers

    def test_x_api_key_and_bearer_auth_and_log_redaction(self) -> None:
        valid_key = self.srv.api_key
        wrong_key = _dynamic_key("wrongkey999")
        body = {
            "model": "qwen2.5-coder:7b",
            "max_tokens": 128,
            "messages": [{"role": "user", "content": "Hello"}],
        }

        with patch.object(
            bridge_server,
            "_execute_local_ollama_chat",
            return_value=(
                True,
                {
                    "content": "Hi from HUGUR",
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "total_tokens": 15,
                    },
                },
            ),
        ):
            # 1. Missing auth -> 401 Anthropic authentication_error
            status, err, _ = self._post_messages(body)
            self.assertEqual(status, 401)
            self.assertIsInstance(err, dict)
            assert isinstance(err, dict)
            self.assertEqual(err.get("type"), "error")
            self.assertEqual(err["error"]["type"], "authentication_error")

            # 2. Invalid x-api-key -> 401 Anthropic authentication_error
            status2, err2, _ = self._post_messages(
                body,
                headers={"x-api-key": wrong_key, "anthropic-version": "2023-06-01"},
            )
            self.assertEqual(status2, 401)
            assert isinstance(err2, dict)
            self.assertEqual(err2.get("type"), "error")
            self.assertEqual(err2["error"]["type"], "authentication_error")

            # 3. Valid x-api-key -> 200
            status3, ok_resp, _ = self._post_messages(
                body,
                headers={"x-api-key": valid_key, "anthropic-version": "2023-06-01"},
            )
            self.assertEqual(status3, 200)
            assert isinstance(ok_resp, dict)
            self.assertEqual(ok_resp["type"], "message")
            self.assertEqual(ok_resp["role"], "assistant")
            self.assertEqual(
                ok_resp["content"], [{"type": "text", "text": "Hi from HUGUR"}]
            )

            # 4. Valid Authorization: Bearer -> 200 (trailing slash route too)
            status4, ok_resp2, _ = self._post_messages(
                body,
                path="/v1/messages/",
                headers={"Authorization": f"Bearer {valid_key}"},
            )
            self.assertEqual(status4, 200)
            assert isinstance(ok_resp2, dict)
            self.assertEqual(ok_resp2["type"], "message")

            # 5. Rotate key -> old x-api-key rejected with 401
            rot = self.srv.update_config({"rotate_key": True})
            self.assertNotEqual(rot["api_key"], valid_key)
            status5, err5, _ = self._post_messages(
                body,
                headers={"x-api-key": valid_key},
            )
            self.assertEqual(status5, 401)
            assert isinstance(err5, dict)
            self.assertEqual(err5["error"]["type"], "authentication_error")

        # 6. Verify Live Server Logs record /v1/messages with x-api-key scrubbed to [REDACTED]
        logs_res = self.srv.get_logs(limit=50)
        msg_logs = [e for e in logs_res["logs"] if e.get("path") == "/v1/messages"]
        self.assertGreaterEqual(len(msg_logs), 4)
        saw_redacted_x_api_key = False
        for entry in msg_logs:
            serialized = json.dumps(entry)
            self.assertNotIn(valid_key, serialized)
            self.assertNotIn(wrong_key, serialized)
            hdrs = entry.get("headers") or {}
            if "x-api-key" in hdrs:
                self.assertEqual(hdrs["x-api-key"], "[REDACTED]")
                saw_redacted_x_api_key = True
        self.assertTrue(saw_redacted_x_api_key)

    def test_cors_preflight_and_t21_host_and_origin_guards(self) -> None:
        # 1. CORS disabled -> OPTIONS /v1/messages returns 403
        opt_req = urllib.request.Request(
            f"{self.base_url}/v1/messages",
            headers={"Origin": "http://localhost:3000"},
            method="OPTIONS",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(opt_req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        # 2. Enable CORS -> OPTIONS /v1/messages allows x-api-key and anthropic-version
        self.srv.update_config({"cors_enabled": True})
        with urllib.request.urlopen(opt_req, timeout=5) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(
                resp.headers.get("Access-Control-Allow-Origin"),
                "http://localhost:3000",
            )
            allow_hdrs = (
                resp.headers.get("Access-Control-Allow-Headers") or ""
            ).lower()
            self.assertIn("x-api-key", allow_hdrs)
            self.assertIn("anthropic-version", allow_hdrs)
            self.assertIn("authorization", allow_hdrs)

        # 3. External Origin -> 403 Anthropic permission_error on POST /v1/messages
        status, err, _ = self._post_messages(
            {
                "model": "qwen2.5-coder:7b",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers={
                "x-api-key": self.srv.api_key,
                "Origin": "https://evil.example",
            },
        )
        self.assertEqual(status, 403)
        assert isinstance(err, dict)
        self.assertEqual(err.get("type"), "error")
        self.assertEqual(err["error"]["type"], "permission_error")

        # 4. Spoofed Host header (Threat T21) -> 403 Anthropic permission_error
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "POST",
                "/v1/messages",
                body=b'{"model":"qwen2.5-coder:7b","messages":[{"role":"user","content":"hi"}]}',
                headers={
                    "Host": "evil.example:1234",
                    "Content-Type": "application/json",
                    "x-api-key": self.srv.api_key,
                },
            )
            raw_resp = conn.getresponse()
            self.assertEqual(raw_resp.status, 403)
            err_body = json.loads(raw_resp.read().decode("utf-8"))
            self.assertEqual(err_body.get("type"), "error")
            self.assertEqual(err_body["error"]["type"], "permission_error")
        finally:
            conn.close()

        # 5. Non-JSON Content-Type -> 415 Anthropic invalid_request_error
        status415, err415, _ = self._post_messages(
            b"hello",
            headers={
                "Content-Type": "text/plain",
                "x-api-key": self.srv.api_key,
            },
        )
        self.assertEqual(status415, 415)
        assert isinstance(err415, dict)
        self.assertEqual(err415.get("type"), "error")
        self.assertEqual(err415["error"]["type"], "invalid_request_error")

    def test_non_streaming_translation_sampling_images_ssrf_and_tools(self) -> None:
        tiny_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").decode(
            "ascii"
        )
        captured_kwargs: dict[str, Any] = {}

        def _fake_chat(**kwargs: Any) -> tuple[bool, dict[str, Any]]:
            captured_kwargs.clear()
            captured_kwargs.update(kwargs)
            return True, {
                "content": "Let me check that file.",
                "tool_calls": [
                    {
                        "id": "call_read_42",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "README.md"}),
                        },
                    }
                ],
                "finish_reason": "tool_calls",
                "usage": {
                    "prompt_tokens": 110,
                    "completion_tokens": 28,
                    "total_tokens": 138,
                },
            }

        req_payload = {
            "model": "qwen2.5-coder:7b",
            "max_tokens": 512,
            "temperature": 0.25,
            "top_p": 0.9,
            "top_k": 40,
            "stop_sequences": ["</done>"],
            "system": [
                {"type": "text", "text": "You are a concise coding assistant."},
                {"type": "text", "text": "Use tools when needed."},
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Inspect this screenshot and README."},
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": tiny_png_b64,
                            },
                        },
                    ],
                },
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "Listing directory first."},
                        {
                            "type": "tool_use",
                            "id": "toolu_prev_1",
                            "name": "list_dir",
                            "input": {"path": "."},
                        },
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_prev_1",
                            "content": [{"type": "text", "text": "README.md\nsrc/"}],
                        },
                        {"type": "text", "text": "Now read README.md."},
                    ],
                },
            ],
            "tools": [
                {
                    "name": "read_file",
                    "description": "Read a file from disk",
                    "input_schema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                }
            ],
            "tool_choice": {"type": "tool", "name": "read_file"},
        }

        with patch.object(
            bridge_server, "_execute_local_ollama_chat", side_effect=_fake_chat
        ):
            status, resp, _ = self._post_messages(
                req_payload,
                headers={"x-api-key": self.srv.api_key},
            )

        self.assertEqual(status, 200)
        assert isinstance(resp, dict)
        self.assertTrue(resp["id"].startswith("msg_"))
        self.assertEqual(resp["type"], "message")
        self.assertEqual(resp["role"], "assistant")
        self.assertEqual(resp["model"], "qwen2.5-coder:7b")
        self.assertEqual(resp["stop_reason"], "tool_use")
        self.assertEqual(resp["usage"], {"input_tokens": 110, "output_tokens": 28})
        self.assertEqual(len(resp["content"]), 2)
        self.assertEqual(
            resp["content"][0], {"type": "text", "text": "Let me check that file."}
        )
        self.assertEqual(
            resp["content"][1],
            {
                "type": "tool_use",
                "id": "call_read_42",
                "name": "read_file",
                "input": {"path": "README.md"},
            },
        )

        # Verify translated backend arguments
        self.assertEqual(captured_kwargs["max_tokens"], 512)
        self.assertAlmostEqual(captured_kwargs["temperature"], 0.25)
        self.assertAlmostEqual(captured_kwargs["top_p"], 0.9)
        self.assertEqual(captured_kwargs["top_k"], 40)
        self.assertEqual(captured_kwargs["stop"], ["</done>"])
        self.assertEqual(
            captured_kwargs["tool_choice"],
            {"type": "function", "function": {"name": "read_file"}},
        )
        self.assertEqual(captured_kwargs["tools"][0]["function"]["name"], "read_file")
        self.assertEqual(
            captured_kwargs["tools"][0]["function"]["parameters"]["required"],
            ["path"],
        )
        o_msgs = captured_kwargs["ollama_messages"]
        self.assertEqual(o_msgs[0]["role"], "system")
        self.assertIn("concise coding assistant", o_msgs[0]["content"])
        self.assertEqual(o_msgs[1]["role"], "user")
        self.assertEqual(o_msgs[1]["images"], [tiny_png_b64])
        self.assertEqual(o_msgs[2]["role"], "assistant")
        self.assertEqual(o_msgs[2]["tool_calls"][0]["id"], "toolu_prev_1")
        self.assertEqual(o_msgs[3]["role"], "tool")
        self.assertEqual(o_msgs[3]["tool_call_id"], "toolu_prev_1")
        self.assertIn("README.md", o_msgs[3]["content"])
        self.assertEqual(o_msgs[4]["role"], "user")
        self.assertEqual(o_msgs[4]["content"], "Now read README.md.")

        # Negative control: remote URL image source rejected with 400 (SSRF guard)
        with patch.object(bridge_server, "_execute_local_ollama_chat") as mock_chat:
            status_ssrf, err_ssrf, _ = self._post_messages(
                {
                    "model": "qwen2.5-coder:7b",
                    "max_tokens": 64,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "url",
                                        "url": "http://169.254.169.254/latest/meta-data/",
                                    },
                                }
                            ],
                        }
                    ],
                },
                headers={"x-api-key": self.srv.api_key},
            )
            self.assertEqual(status_ssrf, 400)
            assert isinstance(err_ssrf, dict)
            self.assertEqual(err_ssrf.get("type"), "error")
            self.assertEqual(err_ssrf["error"]["type"], "invalid_request_error")
            self.assertIn("SSRF", err_ssrf["error"]["message"])
            mock_chat.assert_not_called()

    def test_streaming_anthropic_sse_text_and_tool_deltas(self) -> None:
        def _fake_stream_chat(**kwargs: Any) -> tuple[bool, dict[str, Any]]:
            on_delta = kwargs.get("on_delta")
            if callable(on_delta):
                on_delta({"content": "Checking "})
                on_delta({"content": "README."})
                on_delta(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "toolu_stream_1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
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
                                "function": {"arguments": '"README.md"}'},
                            }
                        ]
                    }
                )
            return True, {
                "content": "Checking README.",
                "tool_calls": [
                    {
                        "id": "toolu_stream_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path":"README.md"}',
                        },
                    }
                ],
                "finish_reason": "tool_calls",
                "usage": {
                    "prompt_tokens": 64,
                    "completion_tokens": 19,
                    "total_tokens": 83,
                },
            }

        with patch.object(
            bridge_server, "_execute_local_ollama_chat", side_effect=_fake_stream_chat
        ):
            status, raw_sse, hdrs = self._post_messages(
                {
                    "model": "qwen2.5-coder:7b",
                    "max_tokens": 256,
                    "stream": True,
                    "messages": [{"role": "user", "content": "Read README"}],
                },
                headers={
                    "x-api-key": self.srv.api_key,
                    "anthropic-version": "2023-06-01",
                },
            )

        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", hdrs.get("Content-Type", ""))
        assert isinstance(raw_sse, str)
        events = _parse_anthropic_sse(raw_sse)
        event_names = [name for name, _ in events]
        self.assertEqual(
            event_names,
            [
                "message_start",
                "content_block_start",
                "content_block_delta",
                "content_block_delta",
                "content_block_stop",
                "content_block_start",
                "content_block_delta",
                "content_block_delta",
                "content_block_stop",
                "message_delta",
                "message_stop",
            ],
        )

        # Verify message_start
        self.assertEqual(events[0][1]["message"]["type"], "message")
        self.assertEqual(events[0][1]["message"]["role"], "assistant")

        # Verify text block deltas
        self.assertEqual(events[1][1]["index"], 0)
        self.assertEqual(events[1][1]["content_block"]["type"], "text")
        text_assembled = "".join(
            p["delta"]["text"]
            for name, p in events
            if name == "content_block_delta" and p["delta"]["type"] == "text_delta"
        )
        self.assertEqual(text_assembled, "Checking README.")

        # Verify tool_use block and input_json_delta
        self.assertEqual(events[5][1]["index"], 1)
        self.assertEqual(events[5][1]["content_block"]["type"], "tool_use")
        self.assertEqual(events[5][1]["content_block"]["id"], "toolu_stream_1")
        self.assertEqual(events[5][1]["content_block"]["name"], "read_file")
        json_assembled = "".join(
            p["delta"]["partial_json"]
            for name, p in events
            if name == "content_block_delta"
            and p["delta"]["type"] == "input_json_delta"
        )
        self.assertEqual(json.loads(json_assembled), {"path": "README.md"})

        # Verify message_delta & message_stop
        self.assertEqual(events[-2][1]["delta"]["stop_reason"], "tool_use")
        self.assertEqual(events[-2][1]["usage"]["output_tokens"], 19)
        self.assertEqual(events[-1][1]["type"], "message_stop")

    def test_error_envelopes_for_validation_and_backend_errors(self) -> None:
        hdrs = {"x-api-key": self.srv.api_key}

        # Missing model -> 400 invalid_request_error
        st1, e1, _ = self._post_messages(
            {"messages": [{"role": "user", "content": "hi"}]}, headers=hdrs
        )
        self.assertEqual(st1, 400)
        assert isinstance(e1, dict)
        self.assertEqual(e1["type"], "error")
        self.assertEqual(e1["error"]["type"], "invalid_request_error")

        # Empty messages -> 400 invalid_request_error
        st2, e2, _ = self._post_messages(
            {"model": "qwen2.5-coder:7b", "messages": []}, headers=hdrs
        )
        self.assertEqual(st2, 400)
        assert isinstance(e2, dict)
        self.assertEqual(e2["error"]["type"], "invalid_request_error")

        # Invalid max_tokens -> 400 invalid_request_error
        st3, e3, _ = self._post_messages(
            {
                "model": "qwen2.5-coder:7b",
                "max_tokens": 0,
                "messages": [{"role": "user", "content": "hi"}],
            },
            headers=hdrs,
        )
        self.assertEqual(st3, 400)
        assert isinstance(e3, dict)
        self.assertEqual(e3["error"]["type"], "invalid_request_error")

        # Backend 404 -> Anthropic not_found_error
        with patch.object(
            bridge_server,
            "_execute_local_ollama_chat",
            return_value=(False, {"error": "model not found", "status": 404}),
        ):
            st4, e4, _ = self._post_messages(
                {
                    "model": "missing:latest",
                    "max_tokens": 32,
                    "messages": [{"role": "user", "content": "hi"}],
                },
                headers=hdrs,
            )
        self.assertEqual(st4, 404)
        assert isinstance(e4, dict)
        self.assertEqual(e4["type"], "error")
        self.assertEqual(e4["error"]["type"], "not_found_error")

        # Streaming backend error -> SSE error event
        with patch.object(
            bridge_server,
            "_execute_local_ollama_chat",
            return_value=(False, {"error": "backend crashed", "status": 502}),
        ):
            st5, raw5, _ = self._post_messages(
                {
                    "model": "qwen2.5-coder:7b",
                    "max_tokens": 32,
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                },
                headers=hdrs,
            )
        self.assertEqual(st5, 200)
        assert isinstance(raw5, str)
        ev5 = _parse_anthropic_sse(raw5)
        self.assertEqual(ev5[-1][0], "error")
        self.assertEqual(ev5[-1][1]["type"], "error")
        self.assertEqual(ev5[-1][1]["error"]["type"], "api_error")
        self.assertIn("backend crashed", ev5[-1][1]["error"]["message"])

    def test_claude_code_quick_connect_tab_markup_and_snippet(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        local_server_js = (
            UI_DIR / "modules" / "settings" / "local_server.js"
        ).read_text(encoding="utf-8")

        self.assertIn('id="dev-tab-claude-code"', index_html)
        self.assertIn('data-dev-snippet="claude-code"', index_html)
        self.assertIn(">Claude Code</button>", index_html)

        self.assertIn('_devServerState.snippetTab === "claude-code"', local_server_js)
        self.assertIn("export ANTHROPIC_BASE_URL=", local_server_js)
        self.assertIn("export ANTHROPIC_AUTH_TOKEN=", local_server_js)
        self.assertIn("claude --model", local_server_js)


if __name__ == "__main__":
    unittest.main()
