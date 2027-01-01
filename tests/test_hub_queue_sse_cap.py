"""Negative-control and lifecycle tests for hub queue SSE client cap (T144)."""

from __future__ import annotations

import http.server
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import desktop.bridge_server as bridge_server
import research.model_hub as model_hub
from desktop.bridge.controllers import (
    skills_runtime as skills_runtime_controller,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"


class TestHubQueueSSESubscriberCap(unittest.TestCase):
    """Verifies thread-safe cap, HTTP 429 rejection, and finally: slot release for /api/hub/queue?stream=1."""

    def setUp(self) -> None:
        with bridge_server._HUB_QUEUE_SSE_LOCK:
            self._orig_active = bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS
            bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS = 0

    def tearDown(self) -> None:
        with bridge_server._HUB_QUEUE_SSE_LOCK:
            bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS = self._orig_active

    def test_hub_queue_sse_stream_enforces_concurrent_client_cap(self) -> None:
        self.assertEqual(bridge_server._MAX_HUB_QUEUE_SSE_CLIENTS, 8)

        with tempfile.TemporaryDirectory() as td:
            mgr = model_hub.HubDownloadManager(
                queue_path=Path(td) / "download_queue.json",
                storage_root_fn=lambda: Path(td),
                internet_enabled_fn=lambda: False,
            )
            server = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
            )
            port = server.server_address[1]
            base_url = f"http://127.0.0.1:{port}"
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            try:
                with patch.object(bridge_server, "_hub_download_mgr", mgr):
                    with bridge_server._HUB_QUEUE_SSE_LOCK:
                        bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS = (
                            bridge_server._MAX_HUB_QUEUE_SSE_CLIENTS
                        )

                    headers = {"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN}

                    # Excess SSE stream via ?stream=1 must be rejected with HTTP 429 before subscribe()
                    sse_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue?stream=1", headers=headers
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(sse_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 429)
                    err_body = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertFalse(err_body.get("success", True))
                    self.assertIn("Too many concurrent", err_body.get("error", ""))
                    with mgr._lock:
                        self.assertEqual(len(mgr._subscribers), 0)

                    # Excess SSE stream via Accept: text/event-stream must also be rejected with HTTP 429
                    accept_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue",
                        headers={**headers, "Accept": "text/event-stream"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as accept_ctx:
                        urllib.request.urlopen(accept_req, timeout=5)
                    self.assertEqual(accept_ctx.exception.code, 429)
                    with mgr._lock:
                        self.assertEqual(len(mgr._subscribers), 0)

                    # Non-streaming JSON queue endpoint must remain unaffected at cap
                    json_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue", headers=headers
                    )
                    with urllib.request.urlopen(json_req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(body.get("success"))
                        self.assertEqual(body.get("jobs"), [])

                    # Free one slot and verify SSE stream now connects with HTTP 200
                    expected_baseline = bridge_server._MAX_HUB_QUEUE_SSE_CLIENTS - 1
                    with bridge_server._HUB_QUEUE_SSE_LOCK:
                        bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS = expected_baseline

                    sse_req_ok = urllib.request.Request(
                        f"{base_url}/api/hub/queue?stream=1", headers=headers
                    )
                    with urllib.request.urlopen(sse_req_ok, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn(
                            "text/event-stream",
                            resp.headers.get("Content-Type", ""),
                        )
                        first_line = resp.readline().decode("utf-8").strip()
                        self.assertTrue(
                            first_line.startswith("data: "),
                            f"Expected SSE data frame, got: {first_line!r}",
                        )
                        snapshot = json.loads(first_line[len("data: ") :])
                        self.assertEqual(snapshot.get("type"), "snapshot")

                    # Wake handler loop after client disconnect so finally: unsubscribes and decrements promptly
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        with mgr._lock:
                            sub_count = len(mgr._subscribers)
                        with bridge_server._HUB_QUEUE_SSE_LOCK:
                            active_count = bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS
                        if sub_count == 0 and active_count == expected_baseline:
                            break
                        mgr._emit_event(
                            "ping",
                            {"job_id": "disconnect-probe", "status": "completed"},
                        )
                        time.sleep(0.05)

                    with mgr._lock:
                        self.assertEqual(len(mgr._subscribers), 0)
                    with bridge_server._HUB_QUEUE_SSE_LOCK:
                        self.assertEqual(
                            bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS,
                            expected_baseline,
                        )
            finally:
                server.shutdown()
                server.server_close()
                srv_thread.join(timeout=3.0)

    def test_header_write_error_releases_slot_and_unsubscribes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = model_hub.HubDownloadManager(
                queue_path=Path(td) / "download_queue.json",
                storage_root_fn=lambda: Path(td),
                internet_enabled_fn=lambda: False,
            )

            handler = bridge_server.PAIBridgeHandler.__new__(
                bridge_server.PAIBridgeHandler
            )
            handler.send_response = lambda code, message=None: None  # type: ignore[method-assign]
            handler.send_header = lambda keyword, value: None  # type: ignore[method-assign]
            handler._send_cors_headers = lambda: None  # type: ignore[method-assign]

            def _boom() -> None:
                raise BrokenPipeError("client disconnected before headers")

            handler.end_headers = _boom  # type: ignore[method-assign]

            with patch.object(bridge_server, "_hub_download_mgr", mgr):
                skills_runtime_controller.handle_hub_queue_stream(handler)

            with mgr._lock:
                self.assertEqual(len(mgr._subscribers), 0)
            with bridge_server._HUB_QUEUE_SSE_LOCK:
                self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)

    def test_slow_429_write_does_not_hold_sse_lock(self) -> None:
        """Negative control: a slow HTTP 429 write must not hold _HUB_QUEUE_SSE_LOCK or block teardown/admission."""
        with tempfile.TemporaryDirectory() as td:
            mgr = model_hub.HubDownloadManager(
                queue_path=Path(td) / "download_queue.json",
                storage_root_fn=lambda: Path(td),
                internet_enabled_fn=lambda: False,
            )
            entered_429 = threading.Event()
            release_429 = threading.Event()
            recorded_responses: list[tuple[dict, int]] = []

            handler = bridge_server.PAIBridgeHandler.__new__(
                bridge_server.PAIBridgeHandler
            )

            def _slow_send_json(payload: dict, status: int = 200) -> None:
                recorded_responses.append((payload, status))
                entered_429.set()
                release_429.wait(timeout=5.0)

            handler._send_json = _slow_send_json  # type: ignore[method-assign]

            with bridge_server._HUB_QUEUE_SSE_LOCK:
                bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS = (
                    bridge_server._MAX_HUB_QUEUE_SSE_CLIENTS
                )

            worker_exc: list[BaseException] = []

            def _run_handler() -> None:
                try:
                    skills_runtime_controller.handle_hub_queue_stream(handler)
                except BaseException as exc:  # pragma: no cover - defensive capture
                    worker_exc.append(exc)

            with patch.object(bridge_server, "_hub_download_mgr", mgr):
                worker = threading.Thread(target=_run_handler, daemon=True)
                worker.start()
                try:
                    self.assertTrue(
                        entered_429.wait(timeout=3.0),
                        "Handler never reached _send_json(..., status=429)",
                    )
                    # While the slow 429 client write is blocked, another thread must be
                    # able to acquire _HUB_QUEUE_SSE_LOCK immediately for teardown/admission.
                    acquired = bridge_server._HUB_QUEUE_SSE_LOCK.acquire(blocking=False)
                    self.assertTrue(
                        acquired,
                        "_HUB_QUEUE_SSE_LOCK was held while writing HTTP 429 response",
                    )
                    try:
                        bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS -= 1
                    finally:
                        bridge_server._HUB_QUEUE_SSE_LOCK.release()
                finally:
                    release_429.set()
                    worker.join(timeout=3.0)

            self.assertFalse(worker.is_alive())
            self.assertEqual(worker_exc, [])
            self.assertEqual(len(recorded_responses), 1)
            payload, status = recorded_responses[0]
            self.assertEqual(status, 429)
            self.assertFalse(payload.get("success", True))
            self.assertEqual(mgr.active_subscriber_count(), 0)
            with bridge_server._HUB_QUEUE_SSE_LOCK:
                self.assertEqual(
                    bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS,
                    bridge_server._MAX_HUB_QUEUE_SSE_CLIENTS - 1,
                )

    def test_manager_direct_subscriptions_enforce_cap_and_bridge_returns_429(
        self,
    ) -> None:
        """Negative control: direct HubDownloadManager.subscribe() callers bound subscriber queues and trigger bridge HTTP 429."""
        with tempfile.TemporaryDirectory() as td:
            mgr = model_hub.HubDownloadManager(
                queue_path=Path(td) / "download_queue.json",
                storage_root_fn=lambda: Path(td),
                internet_enabled_fn=lambda: False,
                max_subscribers=3,
            )
            server = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
            )
            port = server.server_address[1]
            base_url = f"http://127.0.0.1:{port}"
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            held_queues = []
            try:
                for expected_count in range(1, 4):
                    q = mgr.subscribe()
                    self.assertIsNotNone(q)
                    held_queues.append(q)
                    self.assertEqual(mgr.active_subscriber_count(), expected_count)

                # Direct manager caller at cap receives None
                self.assertIsNone(mgr.subscribe())
                self.assertEqual(mgr.active_subscriber_count(), 3)

                with patch.object(bridge_server, "_hub_download_mgr", mgr):
                    headers = {"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN}

                    # Bridge counter is 0, but manager cap is full: ?stream=1 must return HTTP 429
                    # before SSE headers and release the bridge counter cleanly in finally:.
                    sse_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue?stream=1", headers=headers
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(sse_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 429)
                    err_body = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertFalse(err_body.get("success", True))
                    self.assertIn("Too many concurrent", err_body.get("error", ""))

                    # Accept: text/event-stream must also return HTTP 429 when manager cap is full
                    accept_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue",
                        headers={**headers, "Accept": "text/event-stream"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as accept_ctx:
                        urllib.request.urlopen(accept_req, timeout=5)
                    self.assertEqual(accept_ctx.exception.code, 429)

                    self.assertEqual(mgr.active_subscriber_count(), 3)
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        with bridge_server._HUB_QUEUE_SSE_LOCK:
                            if bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS == 0:
                                break
                        time.sleep(0.01)
                    with bridge_server._HUB_QUEUE_SSE_LOCK:
                        self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)

                    # Also verify manager-cap 429 write does not hold _HUB_QUEUE_SSE_LOCK
                    entered_mgr_429 = threading.Event()
                    release_mgr_429 = threading.Event()
                    slow_handler = bridge_server.PAIBridgeHandler.__new__(
                        bridge_server.PAIBridgeHandler
                    )
                    mgr_429_statuses: list[int] = []

                    def _slow_mgr_send_json(payload: dict, status: int = 200) -> None:
                        mgr_429_statuses.append(status)
                        entered_mgr_429.set()
                        release_mgr_429.wait(timeout=5.0)

                    slow_handler._send_json = _slow_mgr_send_json  # type: ignore[method-assign]
                    mgr_worker = threading.Thread(
                        target=lambda: (
                            skills_runtime_controller.handle_hub_queue_stream(
                                slow_handler
                            )
                        ),
                        daemon=True,
                    )
                    mgr_worker.start()
                    try:
                        self.assertTrue(entered_mgr_429.wait(timeout=3.0))
                        acquired = bridge_server._HUB_QUEUE_SSE_LOCK.acquire(
                            blocking=False
                        )
                        self.assertTrue(
                            acquired,
                            "_HUB_QUEUE_SSE_LOCK was held during manager-cap HTTP 429 write",
                        )
                        bridge_server._HUB_QUEUE_SSE_LOCK.release()
                    finally:
                        release_mgr_429.set()
                        mgr_worker.join(timeout=3.0)
                    self.assertEqual(mgr_429_statuses, [429])
                    with bridge_server._HUB_QUEUE_SSE_LOCK:
                        self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)

                    # Freeing one direct manager subscription allows HTTP 200 SSE stream
                    mgr.unsubscribe(held_queues.pop())
                    sse_req_ok = urllib.request.Request(
                        f"{base_url}/api/hub/queue?stream=1", headers=headers
                    )
                    with urllib.request.urlopen(sse_req_ok, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn(
                            "text/event-stream",
                            resp.headers.get("Content-Type", ""),
                        )
                        first_line = resp.readline().decode("utf-8").strip()
                        self.assertTrue(first_line.startswith("data: "))
                        snapshot = json.loads(first_line[len("data: ") :])
                        self.assertEqual(snapshot.get("type"), "snapshot")

                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        with bridge_server._HUB_QUEUE_SSE_LOCK:
                            active_count = bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS
                        if (
                            mgr.active_subscriber_count() == len(held_queues)
                            and active_count == 0
                        ):
                            break
                        mgr._emit_event(
                            "ping",
                            {"job_id": "disconnect-probe", "status": "completed"},
                        )
                        time.sleep(0.05)

                    self.assertEqual(mgr.active_subscriber_count(), len(held_queues))
                    with bridge_server._HUB_QUEUE_SSE_LOCK:
                        self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)
            finally:
                for q in held_queues:
                    mgr.unsubscribe(q)
                server.shutdown()
                server.server_close()
                srv_thread.join(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
