"""Regression tests verifying global locks are released before SSE error writes."""

from __future__ import annotations

import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop.bridge_server as bridge_server
from desktop.bridge.controllers import chat as chat_controller
from desktop.bridge.controllers import (
    skills_runtime as skills_runtime_controller,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"


class _FakeChatJobManager:
    """Minimal ChatJobManager stub with real lock and jobs dictionary."""

    def __init__(self, jobs: dict[str, dict] | None = None) -> None:
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.jobs: dict[str, dict] = dict(jobs or {})


class TestSSEErrorLockRelease(unittest.TestCase):
    """Negative controls ensuring blocked SSE error writes never hold global locks."""

    def setUp(self) -> None:
        with bridge_server._RUNTIME_SSE_LOCK:
            self._orig_runtime_active = bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS
            bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS = 0
        with bridge_server._CHAT_SSE_LOCK:
            self._orig_chat_active = bridge_server._ACTIVE_CHAT_SSE_CLIENTS
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS = 0

    def tearDown(self) -> None:
        with bridge_server._RUNTIME_SSE_LOCK:
            bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS = self._orig_runtime_active
        with bridge_server._CHAT_SSE_LOCK:
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS = self._orig_chat_active

    def test_slow_runtime_429_write_does_not_hold_runtime_sse_lock(self) -> None:
        """A slow HTTP 429 write on /api/system/runtime_stream must not hold _RUNTIME_SSE_LOCK."""
        entered_429 = threading.Event()
        release_429 = threading.Event()
        recorded_responses: list[tuple[dict, int]] = []

        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)

        def _slow_send_json(payload: dict, status: int = 200) -> None:
            recorded_responses.append((payload, status))
            entered_429.set()
            release_429.wait(timeout=5.0)

        handler._send_json = _slow_send_json  # type: ignore[method-assign]

        with bridge_server._RUNTIME_SSE_LOCK:
            bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS = (
                bridge_server._MAX_RUNTIME_SSE_CLIENTS
            )

        worker_exc: list[BaseException] = []

        def _run_handler() -> None:
            try:
                skills_runtime_controller.handle_runtime_stream(handler)
            except BaseException as exc:  # pragma: no cover - defensive capture
                worker_exc.append(exc)

        worker = threading.Thread(target=_run_handler, daemon=True)
        worker.start()
        try:
            self.assertTrue(
                entered_429.wait(timeout=3.0),
                "Handler never reached _send_json(..., status=429)",
            )
            acquired = bridge_server._RUNTIME_SSE_LOCK.acquire(blocking=False)
            self.assertTrue(
                acquired,
                "_RUNTIME_SSE_LOCK was held while writing HTTP 429 response",
            )
            try:
                bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS -= 1
            finally:
                bridge_server._RUNTIME_SSE_LOCK.release()
        finally:
            release_429.set()
            worker.join(timeout=3.0)

        self.assertFalse(worker.is_alive())
        self.assertEqual(worker_exc, [])
        self.assertEqual(len(recorded_responses), 1)
        payload, status = recorded_responses[0]
        self.assertEqual(status, 429)
        self.assertFalse(payload.get("success", True))
        self.assertIn("Too many active runtime telemetry streams", payload["error"])
        with bridge_server._RUNTIME_SSE_LOCK:
            self.assertEqual(
                bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS,
                bridge_server._MAX_RUNTIME_SSE_CLIENTS - 1,
            )

    def test_slow_chat_404_write_does_not_hold_chat_job_manager_lock(self) -> None:
        """A slow HTTP 404 write on /api/chat/stream must not hold _chat_job_manager.lock."""
        fake_mgr = _FakeChatJobManager(jobs={})
        entered_404 = threading.Event()
        release_404 = threading.Event()
        recorded_responses: list[tuple[dict, int]] = []

        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)

        def _slow_send_json(payload: dict, status: int = 200) -> None:
            recorded_responses.append((payload, status))
            entered_404.set()
            release_404.wait(timeout=5.0)

        handler._send_json = _slow_send_json  # type: ignore[method-assign]

        worker_exc: list[BaseException] = []

        def _run_handler() -> None:
            try:
                chat_controller.handle_chat_stream(handler, "missing-task-id")
            except BaseException as exc:  # pragma: no cover - defensive capture
                worker_exc.append(exc)

        with patch.object(bridge_server, "_chat_job_manager", fake_mgr):
            worker = threading.Thread(target=_run_handler, daemon=True)
            worker.start()
            try:
                self.assertTrue(
                    entered_404.wait(timeout=3.0),
                    "Handler never reached _send_json(..., status=404)",
                )
                acquired = fake_mgr.lock.acquire(blocking=False)
                self.assertTrue(
                    acquired,
                    "_chat_job_manager.lock was held while writing HTTP 404 response",
                )
                fake_mgr.lock.release()
            finally:
                release_404.set()
                worker.join(timeout=3.0)

        self.assertFalse(worker.is_alive())
        self.assertEqual(worker_exc, [])
        self.assertEqual(len(recorded_responses), 1)
        payload, status = recorded_responses[0]
        self.assertEqual(status, 404)
        self.assertFalse(payload.get("success", True))
        self.assertIn("Job not found: missing-task-id", payload["error"])
        with bridge_server._CHAT_SSE_LOCK:
            self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)

    def test_slow_chat_429_write_does_not_hold_chat_sse_lock(self) -> None:
        """A slow HTTP 429 write on /api/chat/stream must not hold _CHAT_SSE_LOCK."""
        fake_mgr = _FakeChatJobManager(
            jobs={"existing-task-id": {"task_id": "existing-task-id", "events": []}}
        )
        entered_429 = threading.Event()
        release_429 = threading.Event()
        recorded_responses: list[tuple[dict, int]] = []

        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)

        def _slow_send_json(payload: dict, status: int = 200) -> None:
            recorded_responses.append((payload, status))
            entered_429.set()
            release_429.wait(timeout=5.0)

        handler._send_json = _slow_send_json  # type: ignore[method-assign]

        with bridge_server._CHAT_SSE_LOCK:
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS = bridge_server._MAX_CHAT_SSE_CLIENTS

        worker_exc: list[BaseException] = []

        def _run_handler() -> None:
            try:
                chat_controller.handle_chat_stream(handler, "existing-task-id")
            except BaseException as exc:  # pragma: no cover - defensive capture
                worker_exc.append(exc)

        with patch.object(bridge_server, "_chat_job_manager", fake_mgr):
            worker = threading.Thread(target=_run_handler, daemon=True)
            worker.start()
            try:
                self.assertTrue(
                    entered_429.wait(timeout=3.0),
                    "Handler never reached _send_json(..., status=429)",
                )
                acquired = bridge_server._CHAT_SSE_LOCK.acquire(blocking=False)
                self.assertTrue(
                    acquired,
                    "_CHAT_SSE_LOCK was held while writing HTTP 429 response",
                )
                try:
                    bridge_server._ACTIVE_CHAT_SSE_CLIENTS -= 1
                finally:
                    bridge_server._CHAT_SSE_LOCK.release()
            finally:
                release_429.set()
                worker.join(timeout=3.0)

        self.assertFalse(worker.is_alive())
        self.assertEqual(worker_exc, [])
        self.assertEqual(len(recorded_responses), 1)
        payload, status = recorded_responses[0]
        self.assertEqual(status, 429)
        self.assertFalse(payload.get("success", True))
        self.assertIn("Too many active chat streams", payload["error"])
        with bridge_server._CHAT_SSE_LOCK:
            self.assertEqual(
                bridge_server._ACTIVE_CHAT_SSE_CLIENTS,
                bridge_server._MAX_CHAT_SSE_CLIENTS - 1,
            )


if __name__ == "__main__":
    unittest.main()
