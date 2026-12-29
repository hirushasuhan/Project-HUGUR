"""Regression tests for interactive chat Advanced Sampling controls.

Covers:
  1. `_parse_inference_params` bounds, defaults, and negative controls for
     `repeat_penalty`, `min_p`, `top_k`, `seed`, and `stop`.
  2. `SidecarRuntimeManager.query_llama_cpp` payload serialization when supplied,
     omission when Auto/None, and direct-dispatch sanitization.
  3. Ollama `/api/generate` and `/api/chat` `options` forwarding and default omission.
  4. `_execute_local_with_failover` forwarding to both primary and fallback runtimes.
  5. Frontend HTML/JS contract for Advanced Sampling controls and `/api/chat/submit`.
"""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "research") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "research"))

from desktop import bridge_server  # noqa: E402
from research import local_sidecars  # noqa: E402


class _FakeHTTPResponse:
    def __init__(
        self, body: dict[str, Any], content_type: str = "application/json"
    ) -> None:
        self._data = json.dumps(body).encode("utf-8")
        self._stream = io.BytesIO(self._data)
        self.headers = {"Content-Type": content_type}
        self.status = 200

    def read(self, _n: int = -1) -> bytes:
        return self._data

    def readline(self) -> bytes:
        return self._stream.readline()

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class TestAdvancedSamplingParsing(unittest.TestCase):
    def test_valid_advanced_sampling_params_preserved(self) -> None:
        parsed = bridge_server._parse_inference_params(
            {
                "repeat_penalty": 1.15,
                "min_p": 0.05,
                "top_k": 40,
                "seed": 42,
                "stop": ["</s>", " <|eot_id|> "],
            }
        )
        self.assertEqual(parsed["repeat_penalty"], 1.15)
        self.assertEqual(parsed["min_p"], 0.05)
        self.assertEqual(parsed["top_k"], 40)
        self.assertEqual(parsed["seed"], 42)
        self.assertEqual(parsed["stop"], ["</s>", "<|eot_id|>"])

    def test_omitted_or_auto_defaults_to_none(self) -> None:
        parsed_empty = bridge_server._parse_inference_params({})
        self.assertIsNone(parsed_empty["repeat_penalty"])
        self.assertIsNone(parsed_empty["min_p"])
        self.assertIsNone(parsed_empty["top_k"])
        self.assertIsNone(parsed_empty["seed"])
        self.assertIsNone(parsed_empty["stop"])

        parsed_auto = bridge_server._parse_inference_params(
            {
                "repeat_penalty": "auto",
                "min_p": "",
                "top_k": "Auto",
                "seed": "Random",
                "stop": ["", "   "],
            }
        )
        self.assertIsNone(parsed_auto["repeat_penalty"])
        self.assertIsNone(parsed_auto["min_p"])
        self.assertIsNone(parsed_auto["top_k"])
        self.assertIsNone(parsed_auto["seed"])
        self.assertIsNone(parsed_auto["stop"])

    def test_zero_and_negative_seed_and_zero_min_p_preserved(self) -> None:
        parsed_zero = bridge_server._parse_inference_params({"min_p": 0.0, "seed": 0})
        self.assertEqual(parsed_zero["min_p"], 0.0)
        self.assertEqual(parsed_zero["seed"], 0)

        parsed_neg = bridge_server._parse_inference_params({"seed": -123456})
        self.assertEqual(parsed_neg["seed"], -123456)

    def test_bounds_clamping_and_negative_controls(self) -> None:
        clamped_hi = bridge_server._parse_inference_params(
            {
                "repeat_penalty": 9.9,
                "min_p": 4.2,
                "top_k": 5000,
                "stop": [f"s{i}" for i in range(12)],
            }
        )
        self.assertEqual(clamped_hi["repeat_penalty"], 2.0)
        self.assertEqual(clamped_hi["min_p"], 1.0)
        self.assertEqual(clamped_hi["top_k"], 1000)
        self.assertEqual(len(clamped_hi["stop"]), 8)

        clamped_lo = bridge_server._parse_inference_params(
            {
                "repeat_penalty": 0.1,
                "min_p": -0.5,
                "top_k": 0,
                "seed": 2**80,
                "stop": ["x" * 100],
            }
        )
        self.assertEqual(clamped_lo["repeat_penalty"], 0.5)
        self.assertEqual(clamped_lo["min_p"], 0.0)
        self.assertIsNone(clamped_lo["top_k"])
        self.assertIsNone(clamped_lo["seed"])
        self.assertEqual(clamped_lo["stop"], ["x" * 64])

        # Negative controls: booleans, non-finite floats, invalid types
        for bad in (
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "bad",
            {"a": 1},
        ):
            parsed_bad = bridge_server._parse_inference_params(
                {
                    "repeat_penalty": bad,
                    "min_p": bad,
                    "top_k": bad,
                    "seed": bad,
                }
            )
            self.assertIsNone(parsed_bad["repeat_penalty"])
            self.assertIsNone(parsed_bad["min_p"])
            self.assertIsNone(parsed_bad["top_k"])
            self.assertIsNone(parsed_bad["seed"])

        # Non-string entries in stop list are dropped; comma/newline strings are split
        parsed_mixed_stop = bridge_server._parse_inference_params(
            {"stop": [123, None, "  END  ", "", "STOP"]}
        )
        self.assertEqual(parsed_mixed_stop["stop"], ["END", "STOP"])

        parsed_str_stop = bridge_server._parse_inference_params(
            {"stop": "</s>, <|eot_id|>\n\n###"}
        )
        self.assertEqual(parsed_str_stop["stop"], ["</s>", "<|eot_id|>", "###"])


class TestLlamaCppAdvancedSamplingPayload(unittest.TestCase):
    def test_query_llama_cpp_includes_advanced_params_when_provided(self) -> None:
        mgr = local_sidecars.SidecarRuntimeManager()
        captured: list[dict[str, Any]] = []

        class _FakeOpener:
            def open(self, req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
                captured.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(
                    {"choices": [{"message": {"content": "ok"}}]},
                    content_type="application/json",
                )

        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch("urllib.request.build_opener", return_value=_FakeOpener()),
        ):
            ok, text = mgr.query_llama_cpp(
                prompt="Hello",
                model_name="ternary-bonsai-2.5-27b-q2_0",
                repeat_penalty=1.2,
                min_p=0.05,
                top_k=50,
                seed=7,
                stop=["</s>", "<|eot_id|>"],
            )

        self.assertTrue(ok)
        self.assertEqual(text, "ok")
        payload = captured[0]
        self.assertEqual(payload["repeat_penalty"], 1.2)
        self.assertEqual(payload["min_p"], 0.05)
        self.assertEqual(payload["top_k"], 50)
        self.assertEqual(payload["seed"], 7)
        self.assertEqual(payload["stop"], ["</s>", "<|eot_id|>"])

    def test_query_llama_cpp_omits_advanced_params_when_auto_or_none(self) -> None:
        mgr = local_sidecars.SidecarRuntimeManager()
        captured: list[dict[str, Any]] = []

        class _FakeOpener:
            def open(self, req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
                captured.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(
                    {"choices": [{"message": {"content": "ok"}}]},
                    content_type="application/json",
                )

        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch("urllib.request.build_opener", return_value=_FakeOpener()),
        ):
            ok, _ = mgr.query_llama_cpp(
                prompt="Hello",
                model_name="ternary-bonsai-2.5-27b-q2_0",
            )

        self.assertTrue(ok)
        payload = captured[0]
        for key in ("repeat_penalty", "min_p", "top_k", "seed", "stop"):
            self.assertNotIn(key, payload)


class TestOllamaAndFailoverAdvancedSamplingForwarding(unittest.TestCase):
    def test_ollama_generate_forwards_and_omits_advanced_options(self) -> None:
        captured: list[dict[str, Any]] = []

        def _fake_urlopen(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"response": "ok"})

        fake_sidecar = MagicMock()
        fake_sidecar.list_installed_gguf_models.return_value = []

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={
                    "allowed": True,
                    "recommended_ctx_size": 4096,
                    "reason": "",
                },
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            ok1, _ = bridge_server._execute_local_ollama_query(
                "llama3.2:3b",
                "Test with overrides",
                repeat_penalty=1.15,
                min_p=0.08,
                top_k=40,
                seed=42,
                stop=["</s>"],
            )
            ok2, _ = bridge_server._execute_local_ollama_query(
                "llama3.2:3b",
                "Test with defaults",
            )

        self.assertTrue(ok1)
        self.assertTrue(ok2)
        opts_override = captured[0]["options"]
        self.assertEqual(opts_override["repeat_penalty"], 1.15)
        self.assertEqual(opts_override["min_p"], 0.08)
        self.assertEqual(opts_override["top_k"], 40)
        self.assertEqual(opts_override["seed"], 42)
        self.assertEqual(opts_override["stop"], ["</s>"])

        opts_default = captured[1]["options"]
        for key in ("repeat_penalty", "min_p", "top_k", "seed", "stop"):
            self.assertNotIn(key, opts_default)

    def test_ollama_chat_forwards_advanced_options_to_ollama_and_llama_server(
        self,
    ) -> None:
        captured_ollama: list[dict[str, Any]] = []

        def _fake_urlopen(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            captured_ollama.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"message": {"content": "chat ok"}})

        fake_sidecar = MagicMock()
        fake_sidecar.list_installed_gguf_models.return_value = []

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(bridge_server, "_is_gguf_sidecar_model", return_value=False),
            patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={
                    "allowed": True,
                    "recommended_ctx_size": 4096,
                    "reason": "",
                },
            ),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            ok_o, _ = bridge_server._execute_local_ollama_chat(
                model_name="llama3.2:3b",
                ollama_messages=[{"role": "user", "content": "hi"}],
                passthrough_messages=[{"role": "user", "content": "hi"}],
                repeat_penalty=1.25,
                min_p=0.05,
                top_k=32,
                seed=99,
                stop=["END"],
            )

        self.assertTrue(ok_o)
        opts = captured_ollama[0]["options"]
        self.assertEqual(opts["repeat_penalty"], 1.25)
        self.assertEqual(opts["min_p"], 0.05)
        self.assertEqual(opts["top_k"], 32)
        self.assertEqual(opts["seed"], 99)
        self.assertEqual(opts["stop"], ["END"])

        fake_sidecar.query_llama_cpp_openai_chat.return_value = (
            True,
            {"content": "llama chat ok", "finish_reason": "stop"},
        )
        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(bridge_server, "_is_gguf_sidecar_model", return_value=True),
        ):
            ok_l, _ = bridge_server._execute_local_ollama_chat(
                model_name="ternary-bonsai-2.5-27b-q2_0",
                ollama_messages=[{"role": "user", "content": "hi"}],
                passthrough_messages=[{"role": "user", "content": "hi"}],
                repeat_penalty=1.25,
                min_p=0.05,
                top_k=32,
                seed=99,
                stop=["END"],
            )

        self.assertTrue(ok_l)
        sent_payload = fake_sidecar.query_llama_cpp_openai_chat.call_args.kwargs[
            "payload"
        ]
        self.assertEqual(sent_payload["repeat_penalty"], 1.25)
        self.assertEqual(sent_payload["min_p"], 0.05)
        self.assertEqual(sent_payload["top_k"], 32)
        self.assertEqual(sent_payload["seed"], 99)
        self.assertEqual(sent_payload["stop"], ["END"])

    def test_failover_forwards_advanced_params_to_primary_and_fallback(self) -> None:
        calls: list[dict[str, Any]] = []

        def _fake_query(
            model_name: str, prompt: str, **kwargs: Any
        ) -> tuple[bool, str]:
            calls.append({"model": model_name, **kwargs})
            if len(calls) == 1:
                return False, "Insufficient RAM headroom"
            return True, "fallback ok"

        with (
            patch.object(
                bridge_server, "_execute_local_ollama_query", side_effect=_fake_query
            ),
            patch.object(
                bridge_server,
                "_rank_local_fallback_candidates",
                return_value=["fallback-model:3b"],
            ),
        ):
            ok, reply, _used = bridge_server._execute_local_with_failover(
                "primary-model:7b",
                ["primary-model:7b", "fallback-model:3b"],
                "hello",
                repeat_penalty=1.15,
                min_p=0.05,
                top_k=40,
                seed=42,
                stop=["</s>"],
            )

        self.assertTrue(ok)
        self.assertEqual(reply, "fallback ok")
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call["repeat_penalty"], 1.15)
            self.assertEqual(call["min_p"], 0.05)
            self.assertEqual(call["top_k"], 40)
            self.assertEqual(call["seed"], 42)
            self.assertEqual(call["stop"], ["</s>"])


class TestFrontendAdvancedSamplingContract(unittest.TestCase):
    def test_index_html_and_app_js_expose_advanced_sampling_controls(self) -> None:
        html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        js = read_all_ui_modules_source()

        for dom_id in (
            'id="chat-param-advanced-section"',
            'id="chat-param-advanced-toggle"',
            'id="chat-param-advanced-body"',
            'id="chat-param-repeat-penalty"',
            'id="chat-param-repeat-penalty-val"',
            'id="chat-param-min-p"',
            'id="chat-param-min-p-val"',
            'id="chat-param-top-k"',
            'id="btn-chat-param-top-k-auto"',
            'id="chat-param-seed"',
            'id="btn-chat-param-seed-random"',
            'id="chat-param-stop"',
        ):
            self.assertIn(dom_id, html)

        for field in (
            "repeat_penalty: activeInfParams.repeat_penalty",
            "min_p: activeInfParams.min_p",
            "top_k: activeInfParams.top_k",
            "seed: activeInfParams.seed",
            "stop: activeInfParams.stop",
        ):
            self.assertIn(field, js)


if __name__ == "__main__":
    unittest.main()
