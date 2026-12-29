"""Automated tests and negative controls for local-first STT and TTS (T132)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402


def _make_minimal_wav() -> bytes:
    """Create a valid minimal 48-byte RIFF/WAVE PCM header + silence payload."""
    return (
        b"RIFF"
        + (40).to_bytes(4, "little")
        + b"WAVEfmt "
        + (16).to_bytes(4, "little")
        + (1).to_bytes(2, "little")
        + (1).to_bytes(2, "little")
        + (16000).to_bytes(4, "little")
        + (32000).to_bytes(4, "little")
        + (2).to_bytes(2, "little")
        + (16).to_bytes(2, "little")
        + b"data"
        + (4).to_bytes(4, "little")
        + b"\x00\x00\x00\x00"
    )


class TestLocalAudioVoice(unittest.TestCase):
    def test_audio_routes_do_not_override_model_pull_workspace_policy(self) -> None:
        policies = bridge_server.BRIDGE_API_WORKSPACE_POLICIES
        self.assertEqual(
            policies[("POST", "/api/audio/transcriptions")].mode, "workspace_free"
        )
        self.assertEqual(policies[("POST", "/api/audio/speech")].mode, "workspace_free")
        pull = policies[("POST", "/api/models/pull")]
        self.assertEqual(pull.mode, "registration")
        self.assertTrue(pull.require_absolute)

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.token = bridge_server.PAI_BRIDGE_TOKEN

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        token: str | None = None,
        header_name: str = "X-HUGUR-Token",
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers: dict[str, str] = {"Host": f"127.0.0.1:{self.port}"}
        if token is not None:
            headers[header_name] = token
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(raw_body))
        try:
            conn.request(method, path, body=raw_body, headers=headers)
            resp = conn.getresponse()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, resp.read()
        finally:
            conn.close()

    def test_unauthenticated_audio_endpoints_return_403(self) -> None:
        status, _, _ = self._request("GET", "/api/audio/status", token=None)
        self.assertEqual(status, 403)

        status, _, _ = self._request("GET", "/api/audio/status", token="wrong-token")
        self.assertEqual(status, 403)

        status, _, _ = self._request(
            "POST",
            "/api/audio/transcriptions",
            body={"audio_base64": base64.b64encode(b"abc").decode("ascii")},
            token=None,
        )
        self.assertEqual(status, 403)

        status, _, _ = self._request(
            "POST",
            "/api/audio/speech",
            body={"text": "Hello local world"},
            token=None,
        )
        self.assertEqual(status, 403)

    def test_authenticated_audio_status_accepts_both_tokens(self) -> None:
        for hdr in ("X-HUGUR-Token", "X-PAI-Token"):
            status, _, raw = self._request(
                "GET", "/api/audio/status", token=self.token, header_name=hdr
            )
            self.assertEqual(status, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertTrue(data["local_only"])
            self.assertIn("stt", data)
            self.assertIn("tts", data)
            self.assertIn("tiny", data["stt"]["models"])
            self.assertIn("base", data["stt"]["models"])

    def test_strip_markdown_for_speech_removes_code_blocks_and_syntax(self) -> None:
        md = (
            "<think>internal reasoning</think>\n"
            "# Summary\n"
            "Here is **bold** and `inline_code` with a [link](https://example.com).\n"
            "```python\nprint('secret')\n```\n"
            "- First item\n"
            "1. Second item\n"
        )
        cleaned = bridge_server._strip_markdown_for_speech(md)
        self.assertNotIn("internal reasoning", cleaned)
        self.assertNotIn("print('secret')", cleaned)
        self.assertNotIn("```", cleaned)
        self.assertNotIn("https://example.com", cleaned)
        self.assertIn("Summary", cleaned)
        self.assertIn("bold", cleaned)
        self.assertIn("inline_code", cleaned)
        self.assertIn("link", cleaned)
        self.assertIn("code block omitted.", cleaned)

    def test_transcriptions_validation_and_missing_runtime(self) -> None:
        # Missing audio_base64 -> 400
        status, _, _ = self._request(
            "POST", "/api/audio/transcriptions", body={}, token=self.token
        )
        self.assertEqual(status, 400)

        # Invalid base64 -> 400
        status, _, _ = self._request(
            "POST",
            "/api/audio/transcriptions",
            body={"audio_base64": "!!!not-base64!!!"},
            token=self.token,
        )
        self.assertEqual(status, 400)

        # Missing runtime -> 503 with actionable setup_instructions
        fake_caps = {
            "success": True,
            "local_only": True,
            "stt": {
                "available": False,
                "engine": None,
                "engines": [],
                "models": ["tiny", "base", "small", "medium"],
                "default_model": "base",
                "setup_instructions": "Install faster-whisper locally.",
            },
            "tts": {"available": False, "engine": None, "engines": [], "voices": []},
        }
        with mock.patch.object(
            bridge_server, "_detect_local_audio_capabilities", return_value=fake_caps
        ):
            status, _, raw = self._request(
                "POST",
                "/api/audio/transcriptions",
                body={
                    "audio_base64": base64.b64encode(b"RIFFdata").decode("ascii"),
                    "mime_type": "audio/webm",
                    "model": "base",
                },
                token=self.token,
            )
            self.assertEqual(status, 503)
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["success"])
            self.assertEqual(data.get("error_code"), "stt_runtime_missing")
            self.assertIn("faster-whisper", data["setup_instructions"])

    def test_transcriptions_missing_cached_model_returns_plain_language_error_without_raw_exc(
        self,
    ) -> None:
        fake_caps = {
            "success": True,
            "local_only": True,
            "stt": {
                "available": True,
                "engine": "faster-whisper",
                "engines": ["faster-whisper"],
                "models": ["tiny", "base", "small", "medium"],
                "default_model": "base",
                "setup_instructions": "",
            },
            "tts": {"available": False, "engine": None, "engines": [], "voices": []},
        }
        fake_fw_module = mock.MagicMock()
        fake_fw_module.WhisperModel.side_effect = RuntimeError(
            "LocalEntryNotFoundError: raw internal cache path /secret/hf/cache"
        )
        with (
            mock.patch.object(
                bridge_server,
                "_detect_local_audio_capabilities",
                return_value=fake_caps,
            ),
            mock.patch.dict(sys.modules, {"faster_whisper": fake_fw_module}),
            mock.patch.dict(bridge_server._FASTER_WHISPER_MODELS, {}, clear=True),
        ):
            code, payload = bridge_server._transcribe_local_audio(
                b"RIFFdata", mime_type="audio/webm", model_size="base"
            )
            self.assertEqual(code, 503)
            self.assertFalse(payload["success"])
            self.assertEqual(payload.get("error_code"), "stt_model_not_cached")
            self.assertIn(
                "Local Whisper model 'base' is not cached offline.", payload["error"]
            )
            self.assertNotIn("LocalEntryNotFoundError", payload["error"])
            self.assertNotIn("/secret/hf/cache", payload["error"])

    def test_capabilities_omit_kokoro_and_require_piper_binary_and_model_file(
        self,
    ) -> None:
        import os
        import tempfile

        # 1. Even if kokoro_onnx and piper are importable/on PATH, without a valid
        # HUGUR_PIPER_MODEL file, neither kokoro:* nor piper:default is listed.
        def fake_module_available(name: str) -> bool:
            return name in ("kokoro_onnx", "piper")

        def fake_which(bin_name: str) -> str | None:
            if bin_name == "piper":
                return "/usr/local/bin/piper"
            return None

        with (
            mock.patch.object(
                bridge_server, "_module_available", side_effect=fake_module_available
            ),
            mock.patch.object(bridge_server.shutil, "which", side_effect=fake_which),
            mock.patch.dict(
                os.environ, {"HUGUR_PIPER_MODEL": "/nonexistent/model.onnx"}
            ),
        ):
            caps = bridge_server._detect_local_audio_capabilities()
            voice_ids = [v["id"] for v in caps["tts"]["voices"]]
            self.assertFalse(any(vid.startswith("kokoro:") for vid in voice_ids))
            self.assertNotIn("piper:default", voice_ids)
            self.assertNotIn("kokoro-onnx", caps["tts"]["engines"])
            self.assertNotIn("piper", caps["tts"]["engines"])
            self.assertTrue(caps["tts"]["piper_needs_model"])
            self.assertIn("Piper", caps["tts"]["piper_note"])
            self.assertNotIn("kokoro", caps["tts"]["setup_instructions"].lower())

        # 2. When both piper binary and an existing HUGUR_PIPER_MODEL file exist,
        # piper:default is listed (and kokoro:* is still omitted).
        with tempfile.NamedTemporaryFile(suffix=".onnx", delete=False) as tmp_model:
            tmp_model.write(b"onnx-placeholder")
            model_path = tmp_model.name
        try:
            with (
                mock.patch.object(
                    bridge_server,
                    "_module_available",
                    side_effect=fake_module_available,
                ),
                mock.patch.object(
                    bridge_server.shutil, "which", side_effect=fake_which
                ),
                mock.patch.dict(os.environ, {"HUGUR_PIPER_MODEL": model_path}),
            ):
                caps = bridge_server._detect_local_audio_capabilities()
                voice_ids = [v["id"] for v in caps["tts"]["voices"]]
                self.assertIn("piper:default", voice_ids)
                self.assertIn("piper", caps["tts"]["engines"])
                self.assertFalse(caps["tts"]["piper_needs_model"])
                self.assertFalse(any(vid.startswith("kokoro:") for vid in voice_ids))
        finally:
            os.unlink(model_path)

    def test_transcriptions_oversized_audio_rejected(self) -> None:
        code, payload = bridge_server._transcribe_local_audio(
            b"a" * (bridge_server._MAX_AUDIO_DECODED_BYTES + 1)
        )
        self.assertEqual(code, 413)
        self.assertFalse(payload["success"])

    def test_speech_validation_success_and_missing_runtime(self) -> None:
        # Empty text -> 400
        status, _, _ = self._request(
            "POST", "/api/audio/speech", body={"text": "   "}, token=self.token
        )
        self.assertEqual(status, 400)

        # Oversized text -> 400
        status, _, _ = self._request(
            "POST",
            "/api/audio/speech",
            body={"text": "a" * (bridge_server._MAX_TTS_TEXT_CHARS + 1)},
            token=self.token,
        )
        self.assertEqual(status, 400)

        # Mocked local synthesis success -> 200 audio/wav
        wav_bytes = _make_minimal_wav()
        with mock.patch.object(
            bridge_server,
            "_synthesize_local_speech",
            return_value=(200, wav_bytes, {"engine": "piper"}),
        ):
            status, headers, raw = self._request(
                "POST",
                "/api/audio/speech",
                body={
                    "text": "Hello **HUGUR**!",
                    "voice": "piper:default",
                    "speed": 1.25,
                },
                token=self.token,
            )
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("content-type"), "audio/wav")
            self.assertEqual(headers.get("cache-control"), "no-store")
            self.assertTrue(raw.startswith(b"RIFF"))

        # Missing runtime -> 503 with setup instructions
        fake_caps = {
            "success": True,
            "local_only": True,
            "stt": {"available": False, "engine": None, "engines": []},
            "tts": {
                "available": False,
                "engine": None,
                "engines": [],
                "voices": [],
                "setup_instructions": "Install piper-tts or espeak-ng.",
            },
        }
        with mock.patch.object(
            bridge_server, "_detect_local_audio_capabilities", return_value=fake_caps
        ):
            status, _, raw = self._request(
                "POST",
                "/api/audio/speech",
                body={"text": "Read this aloud locally"},
                token=self.token,
            )
            self.assertEqual(status, 503)
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["success"])
            self.assertIn("piper-tts", data["setup_instructions"])

    def test_csp_permits_local_media_without_relaxing_script_src(self) -> None:
        tauri_conf = json.loads(
            (REPO_ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(
                encoding="utf-8"
            )
        )
        tauri_csp = tauri_conf["app"]["security"]["csp"]
        self.assertIn("media-src 'self' blob: http://127.0.0.1:*", tauri_csp)
        self.assertIn("script-src 'self';", tauri_csp)
        self.assertNotIn("'unsafe-eval'", tauri_csp)

        browser_csp = bridge_server.PAIBridgeHandler.BROWSER_UI_CSP
        self.assertIn("media-src 'self' blob: http://127.0.0.1:*", browser_csp)
        self.assertIn("script-src 'self';", browser_csp)

    def test_ui_contains_dictation_read_aloud_and_audio_settings_controls(self) -> None:
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        app_js = read_all_ui_modules_source()

        for expected_id in (
            'id="btn-dictate"',
            'id="composer-recording-bar"',
            'id="recording-level-meter"',
            'id="btn-recording-cancel"',
            'id="btn-recording-confirm"',
            'id="composer-audio-notice"',
            'id="composer-audio-notice-actions"',
            'id="audio-voice-settings-card"',
            'id="setting-audio-stt-model"',
            'id="setting-audio-tts-voice"',
            'id="setting-audio-tts-speed"',
            'id="setting-audio-auto-read"',
        ):
            self.assertIn(expected_id, index_html)

        for expected_symbol in (
            "btn-read-aloud-msg",
            "read-aloud-speed-select",
            "stripMarkdownForSpeech",
            "stopActiveReadAloud",
            "clearPendingDictationRecovery",
            "downloadPendingDictationAudio",
            "retryPendingDictation",
            "openAudioSettings",
            "/api/audio/transcriptions",
            "/api/audio/speech",
            "/api/audio/status",
        ):
            self.assertIn(expected_symbol, app_js)

        self.assertNotIn('showToast(errMsg, "error", "Local Dictation")', app_js)
        self.assertNotIn('showToast(errMsg, "error", "Read Aloud Unavailable")', app_js)

    def test_capabilities_omit_kokoro_and_gate_piper_on_binary_and_model_file(
        self,
    ) -> None:
        env_without_models = os.environ.copy()
        env_without_models.pop("HUGUR_PIPER_MODEL", None)
        env_without_models.pop("HUGUR_WHISPER_CPP_MODEL", None)

        # Negative control: kokoro_onnx and piper python modules importable, piper on PATH,
        # but HUGUR_PIPER_MODEL unset -> neither kokoro-onnx nor piper should be advertised.
        with (
            mock.patch.dict(os.environ, env_without_models, clear=True),
            mock.patch.object(
                bridge_server,
                "_module_available",
                side_effect=lambda mod: mod in ("kokoro_onnx", "piper"),
            ),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: "/usr/bin/piper" if name == "piper" else None,
            ),
            mock.patch.object(bridge_server.platform, "system", return_value="Linux"),
        ):
            caps = bridge_server._detect_local_audio_capabilities()
            self.assertFalse(caps["tts"]["available"])
            self.assertNotIn("kokoro-onnx", caps["tts"]["engines"])
            self.assertNotIn("piper", caps["tts"]["engines"])
            voice_ids = [v["id"] for v in caps["tts"]["voices"]]
            self.assertFalse(any(vid.startswith("kokoro:") for vid in voice_ids))
            self.assertNotIn("piper:default", voice_ids)
            self.assertNotIn("kokoro-onnx", caps["tts"]["setup_instructions"])
            self.assertIn("HUGUR_PIPER_MODEL", caps["tts"]["setup_instructions"])

        with tempfile.TemporaryDirectory() as tmpdir:
            model_file = Path(tmpdir) / "voice.onnx"
            model_file.write_bytes(b"fake-onnx-model")

            # Negative control: HUGUR_PIPER_MODEL points to a directory, not a file.
            env_dir_model = env_without_models.copy()
            env_dir_model["HUGUR_PIPER_MODEL"] = tmpdir
            with (
                mock.patch.dict(os.environ, env_dir_model, clear=True),
                mock.patch.object(
                    bridge_server, "_module_available", return_value=False
                ),
                mock.patch.object(
                    bridge_server.shutil,
                    "which",
                    side_effect=lambda name: (
                        "/usr/bin/piper" if name == "piper" else None
                    ),
                ),
                mock.patch.object(
                    bridge_server.platform, "system", return_value="Linux"
                ),
            ):
                caps = bridge_server._detect_local_audio_capabilities()
                self.assertNotIn("piper", caps["tts"]["engines"])

            # Positive case: piper binary on PATH and HUGUR_PIPER_MODEL points to an existing file.
            env_valid_model = env_without_models.copy()
            env_valid_model["HUGUR_PIPER_MODEL"] = str(model_file)
            with (
                mock.patch.dict(os.environ, env_valid_model, clear=True),
                mock.patch.object(
                    bridge_server, "_module_available", return_value=False
                ),
                mock.patch.object(
                    bridge_server.shutil,
                    "which",
                    side_effect=lambda name: (
                        "/usr/bin/piper" if name == "piper" else None
                    ),
                ),
                mock.patch.object(
                    bridge_server.platform, "system", return_value="Linux"
                ),
            ):
                caps = bridge_server._detect_local_audio_capabilities()
                self.assertTrue(caps["tts"]["available"])
                self.assertIn("piper", caps["tts"]["engines"])
                self.assertIn("piper:default", [v["id"] for v in caps["tts"]["voices"]])

    def test_capabilities_gate_whisper_cpp_on_model_and_fallthrough_to_openai_whisper(
        self,
    ) -> None:
        env_without_models = os.environ.copy()
        env_without_models.pop("HUGUR_WHISPER_CPP_MODEL", None)

        # Negative control: whisper-cli and whisper-cpp on PATH without HUGUR_WHISPER_CPP_MODEL.
        for bin_name in ("whisper-cli", "whisper-cpp"):
            with (
                mock.patch.dict(os.environ, env_without_models, clear=True),
                mock.patch.object(
                    bridge_server, "_module_available", return_value=False
                ),
                mock.patch.object(
                    bridge_server.shutil,
                    "which",
                    side_effect=lambda name, target=bin_name: (
                        f"/usr/bin/{target}" if name == target else None
                    ),
                ),
            ):
                caps = bridge_server._detect_local_audio_capabilities()
                self.assertFalse(caps["stt"]["available"])
                self.assertEqual(caps["stt"]["engines"], [])
                self.assertIn(
                    "HUGUR_WHISPER_CPP_MODEL", caps["stt"]["setup_instructions"]
                )

        # Fallthrough: whisper-cli lacks model, but OpenAI whisper is on PATH.
        with (
            mock.patch.dict(os.environ, env_without_models, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    f"/usr/bin/{name}" if name in ("whisper-cli", "whisper") else None
                ),
            ),
        ):
            caps = bridge_server._detect_local_audio_capabilities()
            self.assertTrue(caps["stt"]["available"])
            self.assertEqual(caps["stt"]["engines"], ["whisper"])

        # Positive case: whisper-cli / whisper-cpp advertised when model file exists.
        with tempfile.TemporaryDirectory() as tmpdir:
            model_file = Path(tmpdir) / "ggml-base.bin"
            model_file.write_bytes(b"fake-ggml-model")
            env_valid = env_without_models.copy()
            env_valid["HUGUR_WHISPER_CPP_MODEL"] = str(model_file)
            for bin_name in ("whisper-cli", "whisper-cpp"):
                with (
                    mock.patch.dict(os.environ, env_valid, clear=True),
                    mock.patch.object(
                        bridge_server, "_module_available", return_value=False
                    ),
                    mock.patch.object(
                        bridge_server.shutil,
                        "which",
                        side_effect=lambda name, target=bin_name: (
                            f"/usr/bin/{target}" if name == target else None
                        ),
                    ),
                ):
                    caps = bridge_server._detect_local_audio_capabilities()
                    self.assertTrue(caps["stt"]["available"])
                    self.assertEqual(caps["stt"]["engines"], [bin_name])

    def test_transcribe_whisper_cpp_cli_flags_and_optional_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            model_file = Path(tmpdir) / "ggml-base.bin"
            model_file.write_bytes(b"fake-ggml-model")
            env_valid = os.environ.copy()
            env_valid["HUGUR_WHISPER_CPP_MODEL"] = str(model_file)

            for bin_name in ("whisper-cli", "whisper-cpp"):
                recorded_cmds: list[list[str]] = []

                def _fake_run(cmd, _recorded=recorded_cmds, **kwargs):
                    _recorded.append(list(cmd))
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="  hello from whisper cpp  \n", stderr=""
                    )

                with (
                    mock.patch.dict(os.environ, env_valid, clear=True),
                    mock.patch.object(
                        bridge_server, "_module_available", return_value=False
                    ),
                    mock.patch.object(
                        bridge_server.shutil,
                        "which",
                        side_effect=lambda name, target=bin_name: (
                            f"/usr/bin/{target}" if name == target else None
                        ),
                    ),
                    mock.patch.object(
                        bridge_server.subprocess, "run", side_effect=_fake_run
                    ),
                ):
                    code, payload = bridge_server._transcribe_local_audio(
                        _make_minimal_wav(),
                        mime_type="audio/wav",
                        model_size="small",
                        language="fr",
                    )
                    self.assertEqual(code, 200)
                    self.assertTrue(payload["success"])
                    self.assertEqual(payload["text"], "hello from whisper cpp")
                    self.assertEqual(payload["engine"], bin_name)
                    self.assertEqual(len(recorded_cmds), 1)
                    cmd = recorded_cmds[0]
                    self.assertEqual(cmd[0], bin_name)
                    self.assertEqual(cmd[1:3], ["-m", str(model_file)])
                    self.assertEqual(cmd[3], "-f")
                    self.assertTrue(cmd[4].endswith(".wav"))
                    self.assertEqual(cmd[5], "--no-timestamps")
                    self.assertEqual(cmd[6:8], ["-l", "fr"])

                    # Without language, -l must not be passed.
                    recorded_cmds.clear()
                    code2, _ = bridge_server._transcribe_local_audio(
                        _make_minimal_wav(),
                        mime_type="audio/wav",
                        model_size="base",
                        language="",
                    )
                    self.assertEqual(code2, 200)
                    self.assertNotIn("-l", recorded_cmds[0])

    def test_transcribe_openai_whisper_cli_flags_and_temp_dir_cleanup(self) -> None:
        env_no_cpp = os.environ.copy()
        env_no_cpp.pop("HUGUR_WHISPER_CPP_MODEL", None)

        # Positive path: verify OpenAI whisper flags, read generated .txt, and clean up tmp_dir.
        observed_dirs: list[Path] = []
        observed_cmds: list[list[str]] = []

        def _fake_whisper_success(cmd, **kwargs):
            observed_cmds.append(list(cmd))
            audio_input = Path(cmd[1])
            out_dir = Path(cmd[cmd.index("--output_dir") + 1])
            observed_dirs.append(out_dir)
            self.assertTrue(out_dir.is_dir())
            (out_dir / f"{audio_input.stem}.txt").write_text(
                "Transcribed by OpenAI whisper\n", encoding="utf-8"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with (
            mock.patch.dict(os.environ, env_no_cpp, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    "/usr/bin/whisper" if name == "whisper" else None
                ),
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_whisper_success
            ),
        ):
            code, payload = bridge_server._transcribe_local_audio(
                _make_minimal_wav(),
                mime_type="audio/wav",
                model_size="medium",
                language="es",
            )
            self.assertEqual(code, 200)
            self.assertTrue(payload["success"])
            self.assertEqual(payload["text"], "Transcribed by OpenAI whisper")
            self.assertEqual(payload["engine"], "whisper")
            cmd = observed_cmds[0]
            self.assertEqual(cmd[0], "whisper")
            self.assertTrue(cmd[1].endswith(".wav"))
            self.assertNotIn("-f", cmd)
            self.assertNotIn("--no-timestamps", cmd)
            self.assertEqual(cmd[2:6], ["--model", "medium", "--output_format", "txt"])
            self.assertIn("--output_dir", cmd)
            self.assertIn("--language", cmd)
            self.assertEqual(cmd[cmd.index("--language") + 1], "es")
            self.assertFalse(observed_dirs[0].exists())

        # Negative control 1: non-zero exit cleans up temp output dir.
        err_dirs: list[Path] = []

        def _fake_whisper_fail(cmd, **kwargs):
            err_dirs.append(Path(cmd[cmd.index("--output_dir") + 1]))
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="boom")

        with (
            mock.patch.dict(os.environ, env_no_cpp, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    "/usr/bin/whisper" if name == "whisper" else None
                ),
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_whisper_fail
            ),
        ):
            code, payload = bridge_server._transcribe_local_audio(
                _make_minimal_wav(), mime_type="audio/wav"
            )
            self.assertEqual(code, 500)
            self.assertFalse(payload["success"])
            self.assertEqual(len(err_dirs), 1)
            self.assertFalse(err_dirs[0].exists())

        # Negative control 2: timeout cleans up temp output dir.
        timeout_dirs: list[Path] = []

        def _fake_whisper_timeout(cmd, **kwargs):
            timeout_dirs.append(Path(cmd[cmd.index("--output_dir") + 1]))
            raise subprocess.TimeoutExpired(cmd, timeout=60)

        with (
            mock.patch.dict(os.environ, env_no_cpp, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    "/usr/bin/whisper" if name == "whisper" else None
                ),
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_whisper_timeout
            ),
        ):
            code, payload = bridge_server._transcribe_local_audio(
                _make_minimal_wav(), mime_type="audio/wav"
            )
            self.assertEqual(code, 504)
            self.assertFalse(payload["success"])
            self.assertEqual(len(timeout_dirs), 1)
            self.assertFalse(timeout_dirs[0].exists())

    def test_windows_powershell_tts_sets_utf8_console_input_encoding(self) -> None:
        env_no_piper = os.environ.copy()
        env_no_piper.pop("HUGUR_PIPER_MODEL", None)
        captured: dict[str, object] = {}
        wav_bytes = _make_minimal_wav()

        def _fake_ps_run(cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["input"] = kwargs.get("input")
            out_wav = kwargs["env"]["HUGUR_TTS_OUT_WAV"]
            Path(out_wav).write_bytes(wav_bytes)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        non_ascii_text = "Café résumé — 日本語"
        with (
            mock.patch.dict(os.environ, env_no_piper, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(bridge_server.platform, "system", return_value="Windows"),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
                    if name in ("powershell", "powershell.exe")
                    else None
                ),
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_ps_run
            ),
        ):
            code, audio, meta = bridge_server._synthesize_local_speech(
                non_ascii_text, voice="system:default", speed=1.0
            )
            self.assertEqual(code, 200)
            self.assertEqual(audio, wav_bytes)
            self.assertEqual(meta["engine"], "windows-sapi")
            cmd = captured["cmd"]
            self.assertIsInstance(cmd, list)
            ps_script = cmd[cmd.index("-Command") + 1]
            encoding_stmt = "[Console]::InputEncoding = [System.Text.Encoding]::UTF8"
            read_stmt = "[Console]::In.ReadToEnd()"
            self.assertIn(encoding_stmt, ps_script)
            self.assertIn(read_stmt, ps_script)
            self.assertLess(ps_script.index(encoding_stmt), ps_script.index(read_stmt))
            self.assertEqual(captured["input"], non_ascii_text.encode("utf-8"))

    def test_read_aloud_requests_baseline_speed_and_controls_playback_in_browser(
        self,
    ) -> None:
        from tests._ui_modules import read_all_ui_modules_source

        app_js = read_all_ui_modules_source()
        fn_start = app_js.index("async function toggleReadAloudForMessage(")
        fn_end = app_js.index("function maybeAutoReadAssistantMessage(", fn_start)
        fn_body = app_js[fn_start:fn_end]

        # Must request unscaled 1.0x WAV synthesis so backend and browser do not double-scale.
        self.assertIn("/api/audio/speech", fn_body)
        self.assertIn("speed: 1.0", fn_body)
        self.assertNotIn("speed: activeSpeed", fn_body)

        # Must re-read and normalize playback speed after awaiting the synthesized WAV blob,
        # enable preservesPitch when supported, and apply speed solely via audio.playbackRate.
        blob_idx = fn_body.index("await res.blob()")
        post_blob = fn_body[blob_idx:]
        self.assertIn("getAudioSettings()", post_blob)
        self.assertIn("_normalizeReadAloudSpeed(", post_blob)
        self.assertIn('if ("preservesPitch" in audio)', post_blob)
        self.assertIn("audio.preservesPitch = true;", post_blob)
        self.assertIn("audio.playbackRate = playbackSpeed;", post_blob)

    def test_synthesize_local_speech_baseline_speed_rates_across_engines(self) -> None:
        wav_bytes = _make_minimal_wav()
        env_base = os.environ.copy()
        env_base.pop("HUGUR_PIPER_MODEL", None)

        # 1. Piper: speed=1.0 -> --length_scale 1.00; direct speed=1.5 -> 0.67
        with tempfile.TemporaryDirectory() as tmpdir:
            model_file = Path(tmpdir) / "voice.onnx"
            model_file.write_bytes(b"fake-onnx-model")
            env_piper = env_base.copy()
            env_piper["HUGUR_PIPER_MODEL"] = str(model_file)
            piper_cmds: list[list[str]] = []

            def _fake_piper_run(cmd, **kwargs):
                piper_cmds.append(list(cmd))
                out_wav = cmd[cmd.index("--output_file") + 1]
                Path(out_wav).write_bytes(wav_bytes)
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with (
                mock.patch.dict(os.environ, env_piper, clear=True),
                mock.patch.object(
                    bridge_server, "_module_available", return_value=False
                ),
                mock.patch.object(
                    bridge_server.platform, "system", return_value="Linux"
                ),
                mock.patch.object(
                    bridge_server.shutil,
                    "which",
                    side_effect=lambda name: (
                        "/usr/bin/piper" if name == "piper" else None
                    ),
                ),
                mock.patch.object(
                    bridge_server.subprocess, "run", side_effect=_fake_piper_run
                ),
            ):
                code, audio, meta = bridge_server._synthesize_local_speech(
                    "Hello Piper", voice="piper:default", speed=1.0
                )
                self.assertEqual(code, 200)
                self.assertEqual(audio, wav_bytes)
                self.assertEqual(meta["engine"], "piper")
                cmd = piper_cmds[-1]
                self.assertEqual(cmd[cmd.index("--length_scale") + 1], "1.00")

                # Direct caller compatibility: speed=1.5 still scales length_scale.
                code_fast, _, _ = bridge_server._synthesize_local_speech(
                    "Hello Piper", voice="piper:default", speed=1.5
                )
                self.assertEqual(code_fast, 200)
                cmd_fast = piper_cmds[-1]
                self.assertEqual(cmd_fast[cmd_fast.index("--length_scale") + 1], "0.67")

        # 2. Linux espeak-ng: speed=1.0 -> -s 170; direct speed=1.5 -> -s 255
        espeak_cmds: list[list[str]] = []

        def _fake_espeak_run(cmd, **kwargs):
            espeak_cmds.append(list(cmd))
            out_wav = cmd[cmd.index("-w") + 1]
            Path(out_wav).write_bytes(wav_bytes)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with (
            mock.patch.dict(os.environ, env_base, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(bridge_server.platform, "system", return_value="Linux"),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    "/usr/bin/espeak-ng" if name == "espeak-ng" else None
                ),
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_espeak_run
            ),
        ):
            code, audio, meta = bridge_server._synthesize_local_speech(
                "Hello espeak", voice="system:default", speed=1.0
            )
            self.assertEqual(code, 200)
            self.assertEqual(audio, wav_bytes)
            self.assertEqual(meta["engine"], "espeak-ng")
            cmd = espeak_cmds[-1]
            self.assertEqual(cmd[cmd.index("-s") + 1], "170")

            code_fast, _, _ = bridge_server._synthesize_local_speech(
                "Hello espeak", voice="system:default", speed=1.5
            )
            self.assertEqual(code_fast, 200)
            cmd_fast = espeak_cmds[-1]
            self.assertEqual(cmd_fast[cmd_fast.index("-s") + 1], "255")

        # 3. Windows SAPI: speed=1.0 -> $synth.Rate = 0;
        ps_cmds: list[list[str]] = []

        def _fake_sapi_run(cmd, **kwargs):
            ps_cmds.append(list(cmd))
            out_wav = kwargs["env"]["HUGUR_TTS_OUT_WAV"]
            Path(out_wav).write_bytes(wav_bytes)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with (
            mock.patch.dict(os.environ, env_base, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(bridge_server.platform, "system", return_value="Windows"),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: (
                    "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
                    if name in ("powershell", "powershell.exe")
                    else None
                ),
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_sapi_run
            ),
        ):
            code, audio, meta = bridge_server._synthesize_local_speech(
                "Hello SAPI", voice="system:default", speed=1.0
            )
            self.assertEqual(code, 200)
            self.assertEqual(audio, wav_bytes)
            self.assertEqual(meta["engine"], "windows-sapi")
            ps_script = ps_cmds[-1][ps_cmds[-1].index("-Command") + 1]
            self.assertIn("$synth.Rate = 0;", ps_script)

        # 4. macOS say: speed=1.0 -> -r 180
        say_cmds: list[list[str]] = []

        def _fake_say_run(cmd, **kwargs):
            say_cmds.append(list(cmd))
            out_wav = cmd[cmd.index("-o") + 1]
            Path(out_wav).write_bytes(wav_bytes)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with (
            mock.patch.dict(os.environ, env_base, clear=True),
            mock.patch.object(bridge_server, "_module_available", return_value=False),
            mock.patch.object(bridge_server.platform, "system", return_value="Darwin"),
            mock.patch.object(
                bridge_server.shutil,
                "which",
                side_effect=lambda name: "/usr/bin/say" if name == "say" else None,
            ),
            mock.patch.object(
                bridge_server.subprocess, "run", side_effect=_fake_say_run
            ),
        ):
            code, audio, meta = bridge_server._synthesize_local_speech(
                "Hello macOS", voice="system:default", speed=1.0
            )
            self.assertEqual(code, 200)
            self.assertEqual(audio, wav_bytes)
            self.assertEqual(meta["engine"], "macos-say")
            cmd = say_cmds[-1]
            self.assertEqual(cmd[cmd.index("-r") + 1], "180")


if __name__ == "__main__":
    unittest.main()
