"""Negative-control and lifecycle tests for hub queue SSE client cap (T144)."""

from __future__ import annotations

import http.server
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
for _p in (str(REPO_ROOT), str(RESEARCH_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import desktop.bridge_server as bridge_server  # noqa: E402
import research.model_hub as model_hub  # noqa: E402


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
                handler._handle_hub_queue_stream()

            with mgr._lock:
                self.assertEqual(len(mgr._subscribers), 0)
            with bridge_server._HUB_QUEUE_SSE_LOCK:
                self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)


if __name__ == "__main__":
    unittest.main()
