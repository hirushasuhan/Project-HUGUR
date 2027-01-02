"""Regression and negative-control tests for Studio beta.10 polish fixes."""

from __future__ import annotations

import io
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from desktop.bridge import stt_installer

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


class TestSttInstallerProgressAndNoWindow(unittest.TestCase):
    def tearDown(self) -> None:
        stt_installer._set_state("idle", "")

    def test_summarize_pip_line_filters_noise_and_keeps_progress(self) -> None:
        self.assertEqual(
            stt_installer._summarize_pip_line("  Collecting   faster-whisper==1.2.1  "),
            "Collecting faster-whisper==1.2.1",
        )
        self.assertEqual(
            stt_installer._summarize_pip_line(
                "Downloading faster_whisper-1.2.1-py3-none-any.whl (1.1 MB)"
            ),
            "Downloading faster_whisper-1.2.1-py3-none-any.whl (1.1 MB)",
        )
        self.assertEqual(
            stt_installer._summarize_pip_line("ERROR: No matching distribution found"),
            "ERROR: No matching distribution found",
        )
        self.assertIsNone(stt_installer._summarize_pip_line(""))
        self.assertIsNone(stt_installer._summarize_pip_line("   ━━━━━━━━━━ 1.1/1.1 MB"))
        self.assertIsNone(stt_installer._summarize_pip_line("random chatter"))
        long_line = "Downloading " + ("x" * 240)
        self.assertLessEqual(
            len(stt_installer._summarize_pip_line(long_line) or ""), 160
        )

    def test_run_install_hides_windows_and_streams_pip_progress(self) -> None:
        seen_states: list[tuple[str, str]] = []
        orig_set_state = stt_installer._set_state

        def record_state(status: str, message: str) -> None:
            seen_states.append((status, message))
            orig_set_state(status, message)

        fake_popen = mock.Mock()
        fake_popen.stdout = io.StringIO(
            "Collecting faster-whisper==1.2.1\n"
            "━━━ ignored noise ━━━\n"
            "Downloading faster_whisper-1.2.1-py3-none-any.whl (1.1 MB)\n"
            "Successfully installed faster-whisper-1.2.1\n"
        )
        fake_popen.wait.return_value = 0

        captured_run_kwargs: list[dict[str, object]] = []
        captured_popen_calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_run(
            cmd: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            captured_run_kwargs.append(dict(kwargs))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_popen_fn(cmd: list[str], **kwargs: object) -> mock.Mock:
            captured_popen_calls.append((list(cmd), dict(kwargs)))
            return fake_popen

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (
                mock.patch.object(stt_installer, "_venv_dir", return_value=root),
                mock.patch.object(
                    stt_installer, "_set_state", side_effect=record_state
                ),
                mock.patch.object(stt_installer.venv, "EnvBuilder") as env_builder_cls,
                mock.patch.object(
                    stt_installer.subprocess, "run", side_effect=fake_run
                ),
                mock.patch.object(
                    stt_installer.subprocess, "Popen", side_effect=fake_popen_fn
                ),
            ):
                stt_installer._run_install()

            self.assertTrue((root / "hugur_stt_ready").is_file())

        env_builder_cls.assert_called_once_with(with_pip=False)
        self.assertEqual(len(captured_run_kwargs), 2)
        self.assertEqual(len(captured_popen_calls), 1)
        pip_cmd, pip_kwargs = captured_popen_calls[0]
        self.assertIn("--progress-bar", pip_cmd)
        self.assertIn("off", pip_cmd)
        if os.name == "nt":
            create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            for kwargs in (*captured_run_kwargs, pip_kwargs):
                cflags = kwargs.get("creationflags", 0)
                self.assertTrue(
                    isinstance(cflags, int) and bool(cflags & create_no_window),
                    f"Missing CREATE_NO_WINDOW in {kwargs}",
                )

        messages = [msg for status, msg in seen_states if status == "installing"]
        self.assertTrue(
            any("Downloading faster_whisper-1.2.1" in m for m in messages), messages
        )
        self.assertFalse(any("ignored noise" in m for m in messages), messages)
        self.assertEqual(seen_states[-1][0], "ready")

    def test_run_install_surfaces_pip_error_on_nonzero_exit(self) -> None:
        fake_popen = mock.Mock()
        fake_popen.stdout = io.StringIO(
            "Collecting faster-whisper==1.2.1\n"
            "ERROR: No matching distribution found for faster-whisper==1.2.1\n"
        )
        fake_popen.wait.return_value = 1

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            py_path = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            py_path.parent.mkdir(parents=True, exist_ok=True)
            py_path.write_text("", encoding="utf-8")
            with (
                mock.patch.object(stt_installer, "_venv_dir", return_value=root),
                mock.patch.object(
                    stt_installer.subprocess, "Popen", return_value=fake_popen
                ),
            ):
                stt_installer._run_install()
            self.assertFalse((root / "hugur_stt_ready").is_file())

        status = stt_installer.install_status()
        self.assertEqual(status["status"], "failed")
        self.assertIn("No matching distribution found", status["message"])

    def test_run_install_kills_pip_on_timeout(self) -> None:
        fake_popen = mock.Mock()
        fake_popen.stdout = io.StringIO("Collecting faster-whisper==1.2.1\n")
        fake_popen.wait.side_effect = [
            subprocess.TimeoutExpired(cmd="pip", timeout=600),
            0,
        ]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            py_path = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            py_path.parent.mkdir(parents=True, exist_ok=True)
            py_path.write_text("", encoding="utf-8")
            with (
                mock.patch.object(stt_installer, "_venv_dir", return_value=root),
                mock.patch.object(
                    stt_installer.subprocess, "Popen", return_value=fake_popen
                ),
            ):
                stt_installer._run_install()

        fake_popen.kill.assert_called_once()
        self.assertEqual(stt_installer.install_status()["status"], "failed")


class TestStudioBeta10PolishStaticContracts(unittest.TestCase):
    def test_load_settings_slider_and_number_input_allow_262144(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        for el_id in ("load-settings-ctx-slider", "load-settings-ctx-input"):
            match = re.search(
                rf'<input[^>]*id="{re.escape(el_id)}"[^>]*max="(\d+)"', index_html
            )
            assert match is not None
            self.assertEqual(int(match.group(1)), 262144)

    def test_privacy_pill_and_disclosure_text_preserved(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        lifecycle_js = (UI_DIR / "modules" / "client" / "lifecycle.js").read_text(
            encoding="utf-8"
        )
        for el_id in (
            "composer-privacy-bar",
            "composer-privacy-detail",
            "btn-composer-privacy-dot",
            "composer-privacy-pill-label",
            "btn-composer-privacy-action",
        ):
            self.assertIn(f'id="{el_id}"', index_html)
        self.assertIn(
            "Online + Fact-Check · Prompts and replies sent to web APIs", lifecycle_js
        )

    def test_cowork_active_runs_card_starts_hidden(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        self.assertRegex(
            index_html,
            r'id="cowork-active-runs-card"[^>]*|class="[^"]*\bhidden\b[^"]*"[^>]*id="cowork-active-runs-card"',
        )
        match = re.search(
            r'<section[^>]*id="cowork-active-runs-card"[^>]*>', index_html
        )
        assert match is not None
        self.assertIn("hidden", match.group(0))

    def test_download_handlers_do_not_emit_fake_1kb_totals(self) -> None:
        skills_py = (
            REPO_ROOT / "desktop" / "bridge" / "controllers" / "skills_runtime.py"
        ).read_text(encoding="utf-8")
        hardware_js = (UI_DIR / "modules" / "models" / "hardware_fit.js").read_text(
            encoding="utf-8"
        )
        self.assertNotIn('"completed": 1024', skills_py)
        self.assertNotIn('"total": 102400', skills_py)
        self.assertNotIn("completedKB", hardware_js)
        self.assertIn("Complete", hardware_js)


class TestWhisperOfflineFallbackAndAvShim(unittest.TestCase):
    def test_cached_whisper_detection_and_base_en_fallback(self) -> None:
        from desktop.bridge import system_media

        with tempfile.TemporaryDirectory() as td:
            hub = Path(td)
            tiny_snap = (
                hub / "models--Systran--faster-whisper-tiny" / "snapshots" / "abc"
            )
            tiny_snap.mkdir(parents=True)
            (tiny_snap / "model.bin").write_bytes(b"too small")

            base_en_snap = (
                hub / "models--Systran--faster-whisper-base.en" / "snapshots" / "def"
            )
            base_en_snap.mkdir(parents=True)
            (base_en_snap / "model.bin").write_bytes(b"\0" * (1024 * 1024 + 16))

            with mock.patch.object(
                system_media, "_hf_hub_cache_dirs", return_value=[hub]
            ):
                cached = system_media._detect_cached_whisper_models()

            self.assertEqual(cached, ["base.en"])
            self.assertEqual(
                system_media._resolve_cached_whisper_model("base", cached), "base.en"
            )
            self.assertEqual(
                system_media._resolve_cached_whisper_model("small", cached), "base.en"
            )
            self.assertEqual(
                system_media._resolve_cached_whisper_model("base", []), "base"
            )

    def test_isolated_whisper_uses_no_window_kwargs(self) -> None:
        from desktop.bridge import system_media

        captured: dict[str, object] = {}

        def fake_run(
            cmd: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            captured.update(kwargs)
            return subprocess.CompletedProcess(
                cmd, 0, '{"text":"hello","language":"en"}', ""
            )

        with mock.patch.object(system_media.subprocess, "run", side_effect=fake_run):
            code, res = system_media._transcribe_isolated_whisper(
                Path("python.exe"), "sample.wav", "base.en", "en"
            )

        self.assertEqual(code, 200)
        self.assertEqual(res["text"], "hello")
        if os.name == "nt":
            cflags = captured.get("creationflags", 0)
            self.assertTrue(
                isinstance(cflags, int)
                and bool(cflags & getattr(subprocess, "CREATE_NO_WINDOW", 0))
            )

    def test_av_open_shim_only_strips_metadata_errors(self) -> None:
        import sys
        import types

        fake_av = types.SimpleNamespace(open=lambda *a, **kw: None)
        fake_fw = types.SimpleNamespace(WhisperModel=object)
        with mock.patch.dict(sys.modules, {"av": fake_av, "faster_whisper": fake_fw}):
            from desktop.bridge import stt_worker

        calls: list[dict[str, object]] = []

        def strict_open(path: str, **kwargs: object) -> str:
            calls.append(dict(kwargs))
            if "metadata_errors" in kwargs:
                raise TypeError(
                    "open() got an unexpected keyword argument 'metadata_errors'"
                )
            return f"opened:{path}"

        wrapped = stt_worker._compat_av_open(strict_open)
        self.assertEqual(
            wrapped("a.wav", mode="r", metadata_errors="ignore"), "opened:a.wav"
        )
        self.assertEqual(len(calls), 2)
        self.assertNotIn("metadata_errors", calls[1])

        def unrelated_error(_path: str, **_kwargs: object) -> str:
            raise TypeError("bad file object")

        wrapped_err = stt_worker._compat_av_open(unrelated_error)
        with self.assertRaises(TypeError):
            wrapped_err("a.wav", mode="r", metadata_errors="ignore")


class TestPullOllamaBogusSuccessGuard(unittest.TestCase):
    def test_ollama_pull_rejects_tiny_success_when_model_absent(self) -> None:
        import io as _io

        from desktop.bridge.controllers import skills_runtime

        written: list[bytes] = []

        class _FakeHandler:
            def __init__(self) -> None:
                self.wfile = mock.Mock()
                self.wfile.write.side_effect = written.append
                self.close_connection = False

            def send_response(self, _code: int) -> None:
                pass

            def send_header(self, _k: str, _v: str) -> None:
                pass

            def _send_cors_headers(self) -> None:
                pass

            def end_headers(self) -> None:
                pass

        class _FakeResp(_io.BytesIO):
            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_a: object) -> None:
                return None

        fake_resp = _FakeResp(
            b'{"status":"pulling manifest","total":487,"completed":487}\n'
            b'{"status":"success"}\n'
        )

        handler = _FakeHandler()
        with (
            mock.patch.object(skills_runtime, "is_internet_enabled", return_value=True),
            mock.patch.object(
                skills_runtime, "ensure_ollama_server", return_value=True
            ),
            mock.patch.object(
                skills_runtime,
                "assess_install_and_run_readiness",
                return_value={"disk_ok": True},
            ),
            mock.patch.object(
                skills_runtime, "_open_ollama_loopback", return_value=fake_resp
            ),
            mock.patch.object(
                skills_runtime, "get_all_installed_local_models", return_value=[]
            ),
            mock.patch.object(skills_runtime, "invalidate_local_models_cache"),
            mock.patch.object(
                skills_runtime, "create_physical_model_folder"
            ) as create_dir,
        ):
            skills_runtime._pull_ollama_model(
                handler,
                "fake:tiny",
                "fake:tiny",
                "D:/models",
                lambda: None,
                lambda obj: written.append(f"data: {obj}\n\n".encode()),
            )
            create_dir.assert_not_called()

        combined = b"".join(written).decode("utf-8", errors="replace")
        self.assertIn('"status": "error"', combined)
        self.assertIn("without downloading model weights", combined)


class TestChatUxFlowContracts(unittest.TestCase):
    def test_auto_compact_history_keeps_goal_summary_and_recent_turns(self) -> None:
        from desktop.bridge import chat_pipeline_context as cpc

        turns = [
            {
                "role": "user",
                "content": "Goal: refactor desktop/bridge/audio.py cleanly.",
            },
            {"role": "assistant", "content": "Okay, starting audit. " + ("x" * 2400)},
            {
                "role": "user",
                "content": "Important constraint: never break offline air-gap mode. "
                + ("y" * 2400),
            },
            {
                "role": "assistant",
                "content": "Fixed error in desktop/bridge/stt_worker.py. "
                + ("z" * 2400),
            },
            {"role": "user", "content": "Turn 5 recent question"},
            {"role": "assistant", "content": "Turn 6 recent answer"},
            {"role": "user", "content": "Turn 7 recent question"},
            {"role": "assistant", "content": "Turn 8 latest answer"},
        ]
        # Negative control: below 90% of budget must NOT compact prematurely
        untouched_mid, mid_count = cpc._auto_compact_history_for_budget(
            turns, available_input_tokens=4000, keep_recent=4
        )
        self.assertEqual(mid_count, 0)
        self.assertEqual(untouched_mid, turns)

        compacted, count = cpc._auto_compact_history_for_budget(
            turns, available_input_tokens=1600, keep_recent=4
        )
        self.assertEqual(count, 3)
        self.assertEqual(len(compacted), 6)
        self.assertIn("Goal: refactor desktop/bridge/audio.py", compacted[0]["content"])
        self.assertEqual(compacted[1]["role"], "system")
        self.assertIn("<auto_compacted_context>", compacted[1]["content"])
        self.assertIn("never break offline air-gap mode", compacted[1]["content"])
        self.assertIn("stt_worker.py", compacted[1]["content"])
        self.assertEqual(compacted[-1]["content"], "Turn 8 latest answer")

        # Negative control: short conversation stays untouched
        short = turns[:2]
        untouched, short_count = cpc._auto_compact_history_for_budget(
            short, available_input_tokens=8192, keep_recent=4
        )
        self.assertEqual(short_count, 0)
        self.assertEqual(untouched, short)

    def test_dictation_autosend_params_sync_and_new_chat_reset_wired(self) -> None:
        folders_js = (UI_DIR / "modules" / "chat" / "folders.js").read_text(
            encoding="utf-8"
        )
        params_js = (UI_DIR / "modules" / "chat" / "inference_params.js").read_text(
            encoding="utf-8"
        )
        dag_js = (UI_DIR / "modules" / "chat" / "dag_branches.js").read_text(
            encoding="utf-8"
        )
        renderer_js = (UI_DIR / "modules" / "chat" / "renderer.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("autoSend: true", folders_js)
        self.assertIn("autoSend: false", folders_js)
        self.assertIn("Dictation inserted and sent.", folders_js)
        self.assertIn('source: "params", exact: true', params_js)
        self.assertIn("fromParams", renderer_js)
        self.assertIn(
            'resetActiveDagState(newId);\n  if (typeof updateComposerContextBar === "function")',
            dag_js,
        )

    def test_premature_compaction_banner_suppressed_and_font_size_labels(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        renderer_js = (UI_DIR / "modules" / "chat" / "renderer.js").read_text(
            encoding="utf-8"
        )
        css_text = (UI_DIR / "styles" / "components_dock_compare.css").read_text(
            encoding="utf-8"
        )
        chat_css = (UI_DIR / "styles" / "views" / "chat_messages.css").read_text(
            encoding="utf-8"
        )
        preflight_js = (
            UI_DIR / "modules" / "settings" / "preflight_runtime.js"
        ).read_text(encoding="utf-8")
        # Context limit banner must not fire below 85% utilization when nothing dropped/exceeded
        self.assertIn("!exceeded && dropped <= 0 && utilPct < 85", renderer_js)
        # Font size dropdown uses clean labels (no px in option labels) and wires CSS vars
        for label in (">Small<", ">Medium (Recommended)<", ">Large<", ">Extra Large<"):
            self.assertIn(label, index_html)
        self.assertIn("--app-chat-font-size", preflight_js)
        self.assertIn("var(--app-chat-font-size", chat_css)
        self.assertIn("var(--font-mono-size", css_text)


if __name__ == "__main__":
    unittest.main()
