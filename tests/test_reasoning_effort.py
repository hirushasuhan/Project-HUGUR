"""Unit, integration, negative-control, and UI contract tests for per-chat Reasoning Effort (Threat T145).

Covers:
  1. Server-side validation in `desktop.bridge_server._sanitize_reasoning_effort` and `_parse_inference_params`.
  2. Provider parameter mapping in `_build_provider_reasoning_params` (Ollama, llama-server, OpenAI-compatible).
  3. Local Ollama `/api/generate` (`_execute_local_ollama_query`) and `/api/chat` (`_execute_local_ollama_chat`):
     - omission on `"auto"`
     - mapped `think` values (`False`, `"low"`, `"medium"`, `"high"`)
     - HTTP 400 boolean-only `think` fallback (`"low"` -> `True`)
     - HTTP 400 unsupported-parameter single retry without `think` + warning log
  4. llama-server (`local_sidecars.SidecarRuntimeManager.query_llama_cpp` and `_execute_local_ollama_chat` GGUF path):
     - omission on `"auto"`, `"off"` -> `"none"`, `"low"`/`"medium"`/`"high"` passthrough
     - HTTP 400 unsupported-parameter single retry without `reasoning_effort` + warning log
  5. Cloud AI (`research.cloud_ai._execute_single_cloud_request` and `query_cloud_ai`):
     - omission on `"auto"`, `"off"` -> `"none"`, `"low"`/`"medium"`/`"high"` passthrough
     - HTTP 400 unsupported-parameter single retry without `reasoning_effort` + warning log
  6. `AssistantPresetStore` persistence, sanitization, and legacy SQLite migration for `reasoning_effort`.
  7. Deep Think (`is_deep_think`) independence from native `reasoning_effort`.
  8. Frontend HTML/CSS/JS contract and Node VM tests for `normalizeReasoningEffort`,
     `normalizeChatInferenceParams`, `hasActiveInferenceOverrides`, `getEffectiveFolderDefaults`,
     and `resolveSessionInferenceParams`.
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"

import desktop.bridge_server as bridge_server  # noqa: E402
from research import cloud_ai, local_sidecars, reasoning_effort  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, payload: dict, content_type: str = "application/json"):
        self._body = json.dumps(payload).encode("utf-8")
        self._stream = io.BytesIO(self._body)
        self.headers = {"Content-Type": content_type}
        self.status = 200

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def readline(self) -> bytes:
        return self._stream.readline()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_http_400(body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="http://127.0.0.1:11434/api/chat",
        code=400,
        msg="Bad Request",
        hdrs=None,
        fp=io.BytesIO(body.encode("utf-8")),
    )


class TestReasoningEffortValidationAndMapping(unittest.TestCase):
    def test_sanitize_valid_levels(self):
        for raw, expected in [
            ("auto", "auto"),
            ("off", "off"),
            ("low", "low"),
            ("medium", "medium"),
            ("high", "high"),
            ("  HIGH  ", "high"),
            ("Medium", "medium"),
        ]:
            self.assertEqual(bridge_server._sanitize_reasoning_effort(raw), expected)

    def test_sanitize_negative_controls_fallback_to_auto(self):
        for invalid in [
            None,
            "",
            "   ",
            "max",
            "none",
            "minimal",
            "xhigh",
            "true",
            True,
            False,
            0,
            1,
            3.14,
            ["high"],
            {"level": "high"},
            "low; DROP TABLE presets;",
        ]:
            self.assertEqual(
                bridge_server._sanitize_reasoning_effort(invalid),
                "auto",
                f"Expected invalid value {invalid!r} to fall back to 'auto'",
            )

    def test_parse_inference_params_valid_and_invalid_reasoning_effort(self):
        parsed = bridge_server._parse_inference_params(
            {"reasoning_effort": "MEDIUM", "temperature": 0.5}
        )
        self.assertEqual(parsed["reasoning_effort"], "medium")
        self.assertAlmostEqual(parsed["temperature"], 0.5)

        parsed_default = bridge_server._parse_inference_params({})
        self.assertEqual(parsed_default["reasoning_effort"], "auto")

        parsed_bad = bridge_server._parse_inference_params(
            {"reasoning_effort": "turbo_extreme"}
        )
        self.assertEqual(parsed_bad["reasoning_effort"], "auto")

    def test_provider_mapping_omits_on_auto_and_maps_explicit_levels(self):
        for provider in ("ollama", "llama_cpp", "openai"):
            self.assertEqual(
                bridge_server._build_provider_reasoning_params("auto", provider),
                {},
            )
            self.assertEqual(
                bridge_server._build_provider_reasoning_params("invalid", provider),
                {},
            )

        self.assertEqual(
            bridge_server._build_provider_reasoning_params("off", "ollama"),
            {"think": False},
        )
        self.assertEqual(
            bridge_server._build_provider_reasoning_params("low", "ollama"),
            {"think": "low"},
        )
        self.assertEqual(
            bridge_server._build_provider_reasoning_params("medium", "ollama"),
            {"think": "medium"},
        )
        self.assertEqual(
            bridge_server._build_provider_reasoning_params("high", "ollama"),
            {"think": "high"},
        )

        for provider in ("llama_cpp", "openai"):
            self.assertEqual(
                bridge_server._build_provider_reasoning_params("off", provider),
                {"reasoning_effort": "none"},
            )
            for level in ("low", "medium", "high"):
                self.assertEqual(
                    bridge_server._build_provider_reasoning_params(level, provider),
                    {"reasoning_effort": level},
                )


class TestSharedReasoningEffortModule(unittest.TestCase):
    def test_constants_and_bridge_bindings(self):
        self.assertEqual(
            reasoning_effort.VALID_REASONING_EFFORT_LEVELS,
            ("auto", "off", "low", "medium", "high"),
        )
        self.assertEqual(
            bridge_server.VALID_REASONING_EFFORT_LEVELS,
            reasoning_effort.VALID_REASONING_EFFORT_LEVELS,
        )
        self.assertEqual(len(reasoning_effort.UNSUPPORTED_REASONING_ERROR_TOKENS), 8)
        self.assertEqual(
            reasoning_effort.OLLAMA_UNSUPPORTED_THINK_TOKENS,
            ("think", "does not support thinking"),
        )

    def test_normalize_openai_reasoning_effort(self):
        for raw, expected in [
            ("low", "low"),
            ("medium", "medium"),
            ("high", "high"),
            ("  HIGH  ", "high"),
            ("off", "none"),
            ("  OFF ", "none"),
            ("none", "none"),
            ("None", "none"),
            ("auto", None),
            ("  AUTO  ", None),
            ("", None),
            ("   ", None),
            ("minimal", None),
            ("xhigh", None),
            (None, None),
            (True, None),
            (42, None),
            (["high"], None),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(
                    reasoning_effort.normalize_openai_reasoning_effort(raw),
                    expected,
                )

    def test_is_unsupported_reasoning_param_error_default_mode(self):
        for token in reasoning_effort.UNSUPPORTED_REASONING_ERROR_TOKENS:
            with self.subTest(token=token):
                self.assertTrue(
                    reasoning_effort.is_unsupported_reasoning_param_error(
                        400, f"Bad request: {token.upper()} rejected"
                    )
                )

        # Negative controls: Ollama-specific tokens must NOT match in default mode
        for ollama_msg in (
            '{"error":"invalid field: think"}',
            '{"error":"model does not support thinking"}',
        ):
            with self.subTest(ollama_msg=ollama_msg):
                self.assertFalse(
                    reasoning_effort.is_unsupported_reasoning_param_error(
                        400, ollama_msg
                    )
                )

        # Non-400 status codes, empty bodies, and unrelated 400 errors must return False
        self.assertFalse(
            reasoning_effort.is_unsupported_reasoning_param_error(
                500, "unsupported parameter: reasoning_effort"
            )
        )
        self.assertFalse(reasoning_effort.is_unsupported_reasoning_param_error(400, ""))
        self.assertFalse(
            reasoning_effort.is_unsupported_reasoning_param_error(
                400, "context length exceeded"
            )
        )

    def test_is_unsupported_reasoning_param_error_ollama_mode_and_bridge_delegation(
        self,
    ):
        for token in (
            reasoning_effort.UNSUPPORTED_REASONING_ERROR_TOKENS
            + reasoning_effort.OLLAMA_UNSUPPORTED_THINK_TOKENS
        ):
            msg = f"Bad request: {token}"
            with self.subTest(token=token):
                self.assertTrue(
                    reasoning_effort.is_unsupported_reasoning_param_error(
                        400, msg, include_ollama_tokens=True
                    )
                )
                self.assertTrue(
                    bridge_server._is_unsupported_reasoning_param_error(400, msg)
                )

        self.assertFalse(
            reasoning_effort.is_unsupported_reasoning_param_error(
                400, "context length exceeded", include_ollama_tokens=True
            )
        )
        self.assertFalse(
            bridge_server._is_unsupported_reasoning_param_error(
                400, "context length exceeded"
            )
        )
        self.assertFalse(
            bridge_server._is_unsupported_reasoning_param_error(
                500, "model does not support thinking"
            )
        )


class TestOllamaReasoningEffortExecution(unittest.TestCase):
    def _mock_admission_allow(self):
        return patch.object(
            bridge_server,
            "check_runtime_admission",
            return_value={
                "allowed": True,
                "recommended_ctx_size": 4096,
                "reason": "",
            },
        )

    def _mock_empty_sidecar(self):
        fake_sidecar = MagicMock()
        fake_sidecar.list_installed_gguf_models.return_value = []
        return patch.object(
            bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
        )

    def test_ollama_query_omits_think_on_auto(self):
        captured = []

        def fake_urlopen(req, timeout=0):
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"response": "ok", "done": True})

        with (
            self._mock_admission_allow(),
            self._mock_empty_sidecar(),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, text = bridge_server._execute_local_ollama_query(
                "qwen3:8b",
                "hi",
                reasoning_effort="auto",
            )
        self.assertTrue(ok)
        self.assertEqual(text, "ok")
        self.assertEqual(len(captured), 1)
        self.assertNotIn("think", captured[0])

    def test_ollama_query_sends_low_and_handles_bool_only_fallback(self):
        captured = []

        def fake_urlopen(req, timeout=0):
            body = json.loads(req.data.decode("utf-8"))
            captured.append(body)
            if body.get("think") == "low":
                raise _make_http_400(
                    '{"error":"invalid think value: cannot unmarshal string into Go struct field GenerateRequest.think of type bool"}'
                )
            return _FakeHTTPResponse({"response": "ok", "done": True})

        with (
            self._mock_admission_allow(),
            self._mock_empty_sidecar(),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            ok, text = bridge_server._execute_local_ollama_query(
                "qwen3:8b",
                "hi",
                reasoning_effort="low",
            )
        self.assertTrue(ok)
        self.assertEqual(text, "ok")
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0].get("think"), "low")
        self.assertIs(captured[1].get("think"), True)

    def test_ollama_query_retries_once_without_think_on_unsupported_400(self):
        captured = []

        def fake_urlopen(req, timeout=0):
            body = json.loads(req.data.decode("utf-8"))
            captured.append(body)
            if "think" in body:
                raise _make_http_400('{"error":"model does not support thinking"}')
            return _FakeHTTPResponse({"response": "fallback ok", "done": True})

        with (
            self._mock_admission_allow(),
            self._mock_empty_sidecar(),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
            self.assertLogs(bridge_server._log, level="WARNING") as cm,
        ):
            ok, text = bridge_server._execute_local_ollama_query(
                "llama3.2:3b",
                "hi",
                reasoning_effort="high",
            )
        self.assertTrue(ok)
        self.assertEqual(text, "fallback ok")
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0].get("think"), "high")
        self.assertNotIn("think", captured[1])
        self.assertTrue(any("think" in msg.lower() for msg in cm.output))

    def test_ollama_chat_omits_on_auto_and_strips_on_unsupported_400(self):
        captured = []

        def fake_urlopen(req, timeout=0):
            body = json.loads(req.data.decode("utf-8"))
            captured.append(body)
            if "think" in body:
                raise _make_http_400(
                    '{"error":"\\"llama3.2:3b\\" does not support thinking"}'
                )
            return _FakeHTTPResponse(
                {"message": {"role": "assistant", "content": "chat ok"}, "done": True}
            )

        msgs = [{"role": "user", "content": "hello"}]
        with (
            self._mock_admission_allow(),
            self._mock_empty_sidecar(),
            patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
            self.assertLogs(bridge_server._log, level="WARNING") as cm,
        ):
            ok, text = bridge_server._execute_local_ollama_chat(
                "llama3.2:3b",
                msgs,
                msgs,
                reasoning_effort="medium",
            )
        self.assertTrue(ok)
        self.assertEqual(text["content"], "chat ok")
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0].get("think"), "medium")
        self.assertNotIn("think", captured[1])
        self.assertTrue(any("think" in msg.lower() for msg in cm.output))

    def test_ollama_chat_llama_server_path_maps_and_retries_on_400(self):
        captured = []

        def fake_query_openai_chat(
            payload, model_name, timeout=150.0, on_delta=None, abort_fn=None
        ):
            captured.append(dict(payload))
            if "reasoning_effort" in payload:
                return False, {
                    "error": "unknown parameter: reasoning_effort",
                    "status": 400,
                }
            return True, {
                "content": "gguf ok",
                "tool_calls": [],
                "finish_reason": "stop",
                "usage": None,
            }

        fake_sidecar = MagicMock()
        fake_sidecar.llama_endpoint = "http://127.0.0.1:8081"
        fake_sidecar.list_installed_gguf_models.return_value = [
            {"id": "ternary-bonsai-2.5-27b-q2_0", "path": "/tmp/model.gguf"}
        ]
        fake_sidecar.query_llama_cpp_openai_chat.side_effect = fake_query_openai_chat

        msgs = [{"role": "user", "content": "hello"}]
        with (
            self._mock_admission_allow(),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(bridge_server.memory_optimizer, "prepare_memory_for_engine"),
            self.assertLogs(bridge_server._log, level="WARNING") as cm,
        ):
            ok, res = bridge_server._execute_local_ollama_chat(
                "ternary-bonsai-2.5-27b-q2_0",
                msgs,
                msgs,
                reasoning_effort="off",
            )
        self.assertTrue(ok)
        self.assertEqual(res["content"], "gguf ok")
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0].get("reasoning_effort"), "none")
        self.assertNotIn("reasoning_effort", captured[1])
        self.assertTrue(any("reasoning_effort" in msg.lower() for msg in cm.output))


class TestLocalSidecarReasoningEffort(unittest.TestCase):
    def test_query_llama_cpp_omits_on_auto_maps_off_and_retries_on_400(self):
        mgr = local_sidecars.SidecarRuntimeManager()

        # Case 1: auto omits reasoning_effort
        captured_auto = []

        class _FakeOpenerAuto:
            def open(self, req, timeout=None):
                captured_auto.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(
                    {"choices": [{"message": {"content": "auto ok"}}]},
                    content_type="application/json",
                )

        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch("urllib.request.build_opener", return_value=_FakeOpenerAuto()),
        ):
            ok, text = mgr.query_llama_cpp("hi", reasoning_effort="auto")
        self.assertTrue(ok)
        self.assertEqual(text, "auto ok")
        self.assertNotIn("reasoning_effort", captured_auto[0])

        # Case 2: off -> "none", HTTP 400 unsupported -> single retry without key
        captured_retry = []

        class _FakeOpenerRetry:
            def open(self, req, timeout=None):
                payload = json.loads(req.data.decode("utf-8"))
                captured_retry.append(payload)
                if "reasoning_effort" in payload:
                    raise _make_http_400(
                        '{"error":"unsupported parameter: reasoning_effort"}'
                    )
                return _FakeHTTPResponse(
                    {"choices": [{"message": {"content": "retry ok"}}]},
                    content_type="application/json",
                )

        with (
            patch.object(
                mgr, "_ensure_llama_server_for_model", return_value=(True, "ok")
            ),
            patch("urllib.request.build_opener", return_value=_FakeOpenerRetry()),
            self.assertLogs(local_sidecars._log, level="WARNING") as cm,
        ):
            ok, text = mgr.query_llama_cpp("hi", reasoning_effort="off")
        self.assertTrue(ok)
        self.assertEqual(text, "retry ok")
        self.assertEqual(len(captured_retry), 2)
        self.assertEqual(captured_retry[0].get("reasoning_effort"), "none")
        self.assertNotIn("reasoning_effort", captured_retry[1])
        self.assertTrue(any("reasoning_effort" in msg.lower() for msg in cm.output))


class TestCloudAIReasoningEffort(unittest.TestCase):
    def test_cloud_request_omits_on_auto_and_retries_once_on_400(self):
        candidate = {
            "provider": "openai",
            "model": "gpt-4o-mini",
            "key": "test-placeholder-token",
            "endpoint": "https://api.openai.com/v1",
            "allow_private": False,
        }

        # Case 1: auto omits reasoning_effort
        captured_auto = []

        def fake_urlopen_auto(req, timeout=None):
            captured_auto.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse(
                {"choices": [{"message": {"content": "cloud auto ok"}}]}
            )

        with (
            patch.object(
                cloud_ai,
                "_validate_cloud_endpoint_url",
                side_effect=lambda u, allow_private=False: u,
            ),
            patch("urllib.request.urlopen", side_effect=fake_urlopen_auto),
        ):
            ok, text, status = cloud_ai._execute_single_cloud_request(
                candidate=candidate,
                prompt="hi",
                system_prompt="System",
                reasoning_effort="auto",
            )
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertEqual(text, "cloud auto ok")
        self.assertNotIn("reasoning_effort", captured_auto[0])

        # Case 2: high -> sent, HTTP 400 unsupported -> single retry without reasoning_effort
        captured_retry = []

        def fake_urlopen_retry(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            captured_retry.append(body)
            if "reasoning_effort" in body:
                raise _make_http_400(
                    '{"error":{"message":"Unrecognized request argument supplied: reasoning_effort"}}'
                )
            return _FakeHTTPResponse(
                {"choices": [{"message": {"content": "cloud retry ok"}}]}
            )

        with (
            patch.object(
                cloud_ai,
                "_validate_cloud_endpoint_url",
                side_effect=lambda u, allow_private=False: u,
            ),
            patch("urllib.request.urlopen", side_effect=fake_urlopen_retry),
            self.assertLogs(cloud_ai._log, level="WARNING") as cm,
        ):
            ok, text, status = cloud_ai._execute_single_cloud_request(
                candidate=candidate,
                prompt="hi",
                system_prompt="System",
                reasoning_effort="high",
            )
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertEqual(text, "cloud retry ok")
        self.assertEqual(len(captured_retry), 2)
        self.assertEqual(captured_retry[0].get("reasoning_effort"), "high")
        self.assertNotIn("reasoning_effort", captured_retry[1])
        self.assertTrue(any("reasoning_effort" in msg.lower() for msg in cm.output))


class TestAssistantPresetStoreReasoningEffort(unittest.TestCase):
    def test_create_update_and_sanitize_reasoning_effort(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "presets.db"
            store = bridge_server.AssistantPresetStore(db_path)
            created = store.create_preset(
                {
                    "name": "Deep Coder",
                    "system_prompt": "Be thorough.",
                    "reasoning_effort": "high",
                }
            )
            self.assertEqual(created["reasoning_effort"], "high")

            fetched = store.get_preset(created["id"])
            self.assertEqual(fetched["reasoning_effort"], "high")

            updated = store.update_preset(created["id"], {"reasoning_effort": "off"})
            self.assertEqual(updated["reasoning_effort"], "off")

            sanitized = store.update_preset(
                created["id"], {"reasoning_effort": "bogus_value"}
            )
            self.assertEqual(sanitized["reasoning_effort"], "auto")

    def test_legacy_db_migrates_reasoning_effort_column(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy_presets.db"
            with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
                conn.execute(
                    """
                    CREATE TABLE assistant_presets (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        base_model TEXT NOT NULL DEFAULT 'auto',
                        system_prompt TEXT NOT NULL DEFAULT '',
                        temperature REAL NOT NULL DEFAULT 0.3,
                        top_p REAL NOT NULL DEFAULT 0.9,
                        max_tokens INTEGER,
                        collection_ids TEXT NOT NULL DEFAULT '[]',
                        mcp_server_names TEXT NOT NULL DEFAULT '[]',
                        source_agency_id TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO assistant_presets (id, name, created_at, updated_at)
                    VALUES ('legacy-1', 'Legacy', 1.0, 1.0)
                    """
                )
                conn.commit()

            store = bridge_server.AssistantPresetStore(db_path)
            legacy = store.get_preset("legacy-1")
            self.assertIsNotNone(legacy)
            self.assertEqual(legacy["reasoning_effort"], "auto")


class TestDeepThinkIndependence(unittest.TestCase):
    def test_deep_think_branch_remains_distinct_from_reasoning_effort(self):
        src = (REPO_ROOT / "desktop" / "bridge" / "chat_pipeline_exec.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("if is_deep_think and raw_prompt:", src)
        self.assertIn("TreeOfThoughtsEngine", src)


class TestFrontendReasoningEffortContract(unittest.TestCase):
    def test_html_and_css_controls_present(self):
        html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted(
                (REPO_ROOT / "desktop" / "ui" / "styles" / "views").glob("*.css")
            )
        )

        self.assertIn('id="chat-param-reasoning-effort"', html)
        for level in ("auto", "off", "low", "medium", "high"):
            self.assertIn(f'data-reasoning-effort="{level}"', html)
        self.assertIn('id="folder-settings-reasoning-effort"', html)
        self.assertIn('id="preset-field-reasoning-effort"', html)

        # Reasoning Effort must appear before Structured Output in #chat-params-inspector
        idx_re = html.index('id="chat-param-reasoning-effort"')
        idx_so = html.index('id="chat-param-structured-toggle"')
        self.assertLess(idx_re, idx_so)

        self.assertIn(".params-segmented-5", css)
        self.assertIn(".params-segmented-btn:focus-visible", css)

    def test_js_normalization_override_and_folder_inheritance_in_node(self):
        node_script = r"""
const fs = require("fs");
const vm = require("vm");
const src = require("./tests/_ui_module_loader.cjs").readAllUiModulesSource();

function extractBlock(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  if (s === -1) throw new Error("Missing start marker: " + startMarker);
  const e = src.indexOf(endMarker, s);
  if (e === -1) throw new Error("Missing end marker: " + endMarker);
  return src.slice(s, e);
}

const helpersCode = extractBlock(
  "const DEFAULT_STRUCTURED_OUTPUT_STATE = Object.freeze({",
  "function syncParamsInspectorFromSession("
);
const folderCode = extractBlock(
  "function getEffectiveFolderDefaults(",
  "async function createChatFolder("
);

const folders = [
  {
    id: "folder-1",
    name: "Research",
    parentId: null,
    defaultInferenceParams: {
      reasoning_effort: "medium",
      temperature: 0.4,
    },
    defaultRagCollectionIds: [],
  },
];

const sandbox = {
  Object, Array, Set, Number, String, Boolean, Math, JSON,
  STRUCTURED_OUTPUT_TEMPLATES: { entity_extraction: "{}" },
  chatFolders: folders,
  getFolderById(id) {
    return folders.find((f) => f.id === id) || null;
  },
};
vm.createContext(sandbox);
vm.runInContext(helpersCode + "\n" + folderCode, sandbox);

// 1. Default & normalization
const d = sandbox.normalizeChatInferenceParams({});
if (d.reasoning_effort !== "auto") throw new Error("Expected default auto, got " + d.reasoning_effort);
if (sandbox.hasActiveInferenceOverrides(d)) throw new Error("Default params should not have active overrides");

const custom = sandbox.normalizeChatInferenceParams({ reasoning_effort: "HIGH" });
if (custom.reasoning_effort !== "high") throw new Error("Expected high, got " + custom.reasoning_effort);
if (!sandbox.hasActiveInferenceOverrides(custom)) throw new Error("reasoning_effort=high should trigger active override");

const invalid = sandbox.normalizeChatInferenceParams({ reasoning_effort: "nonsense" });
if (invalid.reasoning_effort !== "auto") throw new Error("Invalid should fall back to auto");

// 2. Folder inheritance when chat has no explicit inferenceParams
const inherited = sandbox.resolveSessionInferenceParams({
  folderId: "folder-1",
  inferenceParams: null,
}, folders);
if (inherited.reasoning_effort !== "medium") {
  throw new Error("Expected inherited medium, got " + inherited.reasoning_effort);
}

// 3. Per-chat explicit override wins over folder default
const overridden = sandbox.resolveSessionInferenceParams({
  folderId: "folder-1",
  inferenceParams: { reasoning_effort: "off" },
}, folders);
if (overridden.reasoning_effort !== "off") {
  throw new Error("Expected chat override off, got " + overridden.reasoning_effort);
}

console.log("NODE_VM_OK");
"""
        proc = subprocess.run(
            [
                "node",
                "-e",
                node_script,
                str(
                    REPO_ROOT
                    / "desktop"
                    / "ui"
                    / "modules"
                    / "chat"
                    / "inference_params.js"
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM check failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        self.assertIn("NODE_VM_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
