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
                self.assertTrue(
                    int(kwargs.get("creationflags", 0)) & create_no_window,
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
            self.assertIsNotNone(match, f"Missing max attr on #{el_id}")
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


if __name__ == "__main__":
    unittest.main()
