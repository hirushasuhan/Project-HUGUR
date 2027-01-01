"""Unit tests for typed error boundaries in apply_pending_update and chat SSE streaming."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from desktop import apply_pending_update as apu
from desktop import bridge_server
from desktop.bridge.controllers import chat as chat_controller


class _FakeJobManager:
    def __init__(self, jobs: dict[str, dict]) -> None:
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.jobs = jobs


class _RecordingStreamHandler:
    def __init__(self, *, fail_write: Exception | None = None) -> None:
        self.wfile = io.BytesIO()
        self.server = types.SimpleNamespace(_BaseServer__shutdown_request=False)
        self._fail_write = fail_write
        self.sent_json: list[tuple[dict, int]] = []
        self.status_codes: list[int] = []
        self.headers_sent: list[tuple[str, str]] = []

    def _send_json(self, data: dict, status: int = 200) -> None:
        self.sent_json.append((data, status))

    def send_response(self, code: int, message: str | None = None) -> None:
        self.status_codes.append(code)

    def send_header(self, keyword: str, value: str) -> None:
        self.headers_sent.append((keyword, value))

    def _send_cors_headers(self) -> None:
        pass

    def end_headers(self) -> None:
        if self._fail_write is not None:
            raise self._fail_write


class TestApplyPendingUpdateErrorBoundaries(unittest.TestCase):
    """Verify typed CorruptReleaseStateError and fail-closed update state handling."""

    def test_corrupt_current_release_json_raises_typed_error_in_strict_mode(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            install_dir = Path(td)
            releases_dir = install_dir / "releases"
            releases_dir.mkdir(parents=True, exist_ok=True)
            (releases_dir / "current.json").write_text(
                "{corrupt-json", encoding="utf-8"
            )

            with self.assertRaises(apu.CorruptReleaseStateError):
                apu.read_current_release(install_dir, strict=True)

            # Non-strict mode logs and returns None instead of crashing callers
            with mock.patch.object(apu, "_log_update") as mock_log:
                self.assertIsNone(apu.read_current_release(install_dir, strict=False))
                self.assertTrue(mock_log.called)

    def test_corrupt_highest_seen_state_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            install_dir = Path(td)
            releases_dir = install_dir / "releases"
            releases_dir.mkdir(parents=True, exist_ok=True)
            (releases_dir / "current.json").write_text(
                json.dumps({"version": "1.5.4", "previous": None}),
                encoding="utf-8",
            )
            state_path = install_dir / "state.json"
            state_path.write_text("not valid json {{{", encoding="utf-8")

            # Verify valid current.json parses cleanly
            parsed = apu.read_current_release(install_dir, strict=True)
            self.assertIsInstance(parsed, dict)
            assert parsed is not None
            self.assertEqual(parsed["version"], "1.5.4")

            # Corrupt state.json must fail closed in strict mode
            with self.assertRaises(apu.CorruptReleaseStateError):
                apu._read_highest_seen(install_dir, strict=True)

    def test_invalid_semver_rejected_at_boundary(self) -> None:
        self.assertTrue(apu.is_safe_release_version("1.5.4"))
        self.assertTrue(apu.is_safe_release_version("1.5.4-beta.2"))
        for bad in ("", "../1.5.4", "1.5.4+meta", "v1.5.4", "1.5", "1.5.4/evil"):
            self.assertFalse(apu.is_safe_release_version(bad), f"Should reject {bad!r}")


class TestChatStreamErrorBoundaries(unittest.TestCase):
    """Verify handle_chat_stream separates silent disconnects from logged framing errors."""

    def setUp(self) -> None:
        with bridge_server._CHAT_SSE_LOCK:
            self._orig_active = bridge_server._ACTIVE_CHAT_SSE_CLIENTS
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS = 0

    def tearDown(self) -> None:
        with bridge_server._CHAT_SSE_LOCK:
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS = self._orig_active

    def test_broken_pipe_disconnect_is_silent_and_releases_slot(self) -> None:
        fake_mgr = _FakeJobManager(
            {
                "task_bp": {
                    "task_id": "task_bp",
                    "status": "completed",
                    "events": [{"type": "done", "result": {"ok": True}}],
                }
            }
        )
        handler = _RecordingStreamHandler(fail_write=BrokenPipeError("peer closed"))
        with (
            mock.patch.object(bridge_server, "_chat_job_manager", fake_mgr),
            mock.patch.object(chat_controller, "_chat_job_manager", fake_mgr),
            mock.patch.object(chat_controller._log, "warning") as mock_warn_log,
        ):
            chat_controller.handle_chat_stream(handler, "task_bp")
        mock_warn_log.assert_not_called()
        with bridge_server._CHAT_SSE_LOCK:
            self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)

    def test_serialization_error_logs_and_emits_structured_error_event(self) -> None:
        # An unserializable object in an SSE event data payload triggers TypeError in json.dumps
        fake_mgr = _FakeJobManager(
            {
                "task_ser": {
                    "task_id": "task_ser",
                    "status": "completed",
                    "events": [{"type": "token", "data": {"text": object()}}],
                }
            }
        )
        handler = _RecordingStreamHandler()
        with (
            mock.patch.object(bridge_server, "_chat_job_manager", fake_mgr),
            mock.patch.object(chat_controller, "_chat_job_manager", fake_mgr),
            mock.patch.object(chat_controller, "_is_socket_closed", return_value=False),
            mock.patch.object(chat_controller._log, "warning") as mock_warn_log,
        ):
            chat_controller.handle_chat_stream(handler, "task_ser")
        self.assertTrue(mock_warn_log.called)
        with bridge_server._CHAT_SSE_LOCK:
            self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)


if __name__ == "__main__":
    unittest.main()
