"""Automated tests and negative controls for local-first STT and TTS (T132)."""

from __future__ import annotations

import base64
import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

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
            self.assertIn("faster-whisper", data["setup_instructions"])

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
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        for expected_id in (
            'id="btn-dictate"',
            'id="composer-recording-bar"',
            'id="recording-level-meter"',
            'id="btn-recording-cancel"',
            'id="btn-recording-confirm"',
            'id="composer-audio-notice"',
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
            "/api/audio/transcriptions",
            "/api/audio/speech",
            "/api/audio/status",
        ):
            self.assertIn(expected_symbol, app_js)


if __name__ == "__main__":
    unittest.main()
