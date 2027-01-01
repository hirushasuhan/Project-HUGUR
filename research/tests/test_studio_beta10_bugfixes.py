"""Regression and negative controls for Studio beta 10 fixes."""

from __future__ import annotations

import io
import json
import struct
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from desktop.bridge import models_ollama, stt_installer
from desktop.bridge.routes import cloud
from desktop.bridge.routes import cowork as cowork_routes
from research import (
    context_engine,
    finetune_studio,
    mcp_client,
    model_resource_manager,
    openui_catalog,
)
from research.capabilities import Risk


class TestStudioBeta10Bugfixes(unittest.TestCase):
    def test_split_route_returns_json_for_bad_input_and_builder_failure(self) -> None:
        response = mock.Mock()
        cloud.post_finetune_build_splits(
            response, SimpleNamespace(body={"max_examples": "bad"})
        )
        response._send_json.assert_called_once_with(
            {"success": False, "error": "Invalid max_examples value."}, status=400
        )
        response.reset_mock()
        with mock.patch.object(
            cloud.finetune_studio,
            "build_group_safe_splits",
            side_effect=RuntimeError("bad session"),
        ):
            cloud.post_finetune_build_splits(response, SimpleNamespace(body={}))
        self.assertEqual(response._send_json.call_args.kwargs["status"], 500)
        self.assertNotIn("bad session", str(response._send_json.call_args.args[0]))

    def test_install_route_honors_offline_mode(self) -> None:
        response = mock.Mock()
        with (
            mock.patch.object(cloud, "is_internet_enabled", return_value=False),
            mock.patch.object(stt_installer, "start_install") as start,
        ):
            cloud.post_audio_install_stt(response, SimpleNamespace(body={}))
        self.assertEqual(response._send_json.call_args.kwargs["status"], 403)
        start.assert_not_called()

    def test_cowork_completion_reports_verification_reason(self) -> None:
        response = mock.Mock()
        with mock.patch.object(cowork_routes, "_cowork_orchestrator") as orchestrator:
            orchestrator.complete_task.return_value = False
            orchestrator.get_task.return_value = SimpleNamespace(
                error_message="Completion verification failed: missing deliverable"
            )
            cowork_routes.post_cowork_tasks_complete(
                response, SimpleNamespace(body={"task_id": "task-1", "summary": "Done"})
            )
        self.assertEqual(response._send_json.call_args.kwargs["status"], 409)
        self.assertIn(
            "missing deliverable", response._send_json.call_args.args[0]["error"]
        )

    def test_installer_unexpected_error_reports_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(stt_installer, "_venv_dir", return_value=Path(td)),
                mock.patch.object(
                    stt_installer.venv.EnvBuilder,
                    "create",
                    side_effect=ValueError("broken Python"),
                ),
            ):
                stt_installer._run_install()
            self.assertEqual(stt_installer.install_status()["status"], "failed")

    def test_null_and_malformed_sessions_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sessions = Path(td) / "sessions"
            sessions.mkdir()
            for name, value in {
                "null": {"messages": None},
                "string": {"messages": "bad"},
                "list": [None, 3, {"role": "user", "content": "Only one turn"}],
            }.items():
                (sessions / f"{name}.json").write_text(
                    json.dumps(value), encoding="utf-8"
                )
            pairs = [
                {
                    "user": "Explain sorted lists",
                    "assistant": "A sorted list keeps items in order.",
                }
            ]
            split = finetune_studio.build_group_safe_splits(
                sessions_dir=sessions, output_dir=Path(td) / "splits", extra_pairs=pairs
            )
            self.assertTrue(split["success"])
            self.assertEqual(split["kept_examples"], 1)
            share = finetune_studio.build_safe_sharegpt_dataset(
                sessions_dir=sessions, output_dir=Path(td) / "share", extra_pairs=pairs
            )
            self.assertTrue(share["success"])

    def test_large_skipped_tokenizer_and_skip_caps(self) -> None:
        def word(value: str) -> bytes:
            raw = value.encode("utf-8")
            return struct.pack("<Q", len(raw)) + raw

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "large.gguf"
            token = b"a" * 60000
            with path.open("wb") as stream:
                stream.write(b"GGUF" + struct.pack("<IQQ", 3, 0, 2))
                stream.write(
                    word("general.architecture") + struct.pack("<I", 8) + word("llama")
                )
                stream.write(
                    word("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 150)
                )
                for _ in range(150):
                    stream.write(struct.pack("<Q", len(token)) + token)
            self.assertGreater(
                path.stat().st_size, model_resource_manager.MAX_HEADER_SCAN_BYTES
            )
            self.assertTrue(model_resource_manager.inspect_gguf_metadata(path)["valid"])
            with mock.patch.object(
                model_resource_manager, "MAX_HEADER_SKIP_BYTES", 1024
            ):
                model_resource_manager._GGUF_METADATA_CACHE.clear()
                denied = model_resource_manager.inspect_gguf_metadata(path)
            self.assertFalse(denied["valid"])
            self.assertIn("skip budget", denied["error"])
            path.write_bytes(path.read_bytes()[:-100])
            denied_eof = model_resource_manager.inspect_gguf_metadata(path)
            self.assertFalse(denied_eof["valid"])
            self.assertIn("EOF", denied_eof["error"])

    def test_context_reserve_and_default_overflow(self) -> None:
        result = model_resource_manager.enforce_context_budget_with_cascade(
            {"system": "s" * 24000}, 8192, 2730, overflow_policy="stop_at_limit"
        )
        self.assertEqual(result["available_input_tokens"], 4950)
        self.assertEqual(result["reserved_output_tokens"], 2730)
        self.assertTrue(result["context_length_exceeded"])
        self.assertEqual(
            context_engine.ContextTelemetry(8192, "test", 1, 0, 0).overflow_policy,
            "truncate_middle",
        )

    def test_openui_wrapper_cleanup(self) -> None:
        reply = '<openui_generative_ui_spec profile="tiny">\n```openui-lang\nroot = Card([])\n```\n</openui_generative_ui_spec>'
        clean = openui_catalog.sanitize_openui_response(reply)
        self.assertNotIn("openui_generative_ui_spec", clean)
        self.assertIn("root = Card([])", clean)

    def test_preload_classification_and_error_body(self) -> None:
        for tag in (
            "cloudflare-flux-schnell",
            "pollinations-flux",
            "hf-flux-schnell",
            "sd-turbo",
            "flux-1-schnell-q4",
        ):
            self.assertEqual(
                models_ollama._resolve_local_model_runtime(tag)[0], "non_local"
            )
        err = urllib.error.HTTPError(
            "http://127.0.0.1",
            500,
            "Server Error",
            {},
            io.BytesIO(b'{"error":"out of memory while loading model"}'),
        )
        self.assertIn(
            "RAM", models_ollama._sanitize_preload_error_message(err, "ollama")
        )
        detail = urllib.error.HTTPError(
            "http://127.0.0.1",
            500,
            "Server Error",
            {},
            io.BytesIO(b'{"error":"GPU allocation failed at layer 47"}'),
        )
        self.assertIn(
            "layer 47", models_ollama._sanitize_preload_error_message(detail, "ollama")
        )

    def test_mcp_risk_names_and_unknown_fallback(self) -> None:
        self.assertEqual(mcp_client.infer_mcp_tool_risk("directory_tree"), Risk.READ)
        self.assertEqual(mcp_client.infer_mcp_tool_risk("append_file"), Risk.WRITE)
        self.assertEqual(mcp_client.infer_mcp_tool_risk("copy_file"), Risk.WRITE)
        self.assertEqual(
            mcp_client.infer_mcp_tool_risk("mystery_tool"), Risk.DESTRUCTIVE
        )


if __name__ == "__main__":
    unittest.main()
