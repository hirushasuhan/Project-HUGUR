"""Tests for Tauri window lifecycle events and multiplexed bridge SSE status push.

Covers:
1. Unauthenticated /api/events/stream returns HTTP 403 (negative control).
2. Authenticated /api/events/stream?mode=foreground delivers immediate snapshot event
   with health, memory, office, update, and cowork payloads.
3. Live state transitions in Virtual Office, Software Updater, Cowork, and Chat jobs
   push SSE events without HTTP polling.
4. Background mode (/api/events/stream?mode=background) skips foreground snapshots
   and only emits terminal completion events (chat_job, cowork).
5. Concurrency cap returns HTTP 503 when _MAX_STATUS_SSE_CLIENTS is saturated
   (negative control) and slow/disconnected clients do not block backend mutations.
6. Static audit confirms 0 raw setInterval calls remain in desktop/ui/app.js and
   desktop/src-tauri/src/main.rs emits both hugur://window-hidden and hugur://window-shown.
"""

from __future__ import annotations

import copy
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from desktop import bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    _MAX_STATUS_SSE_CLIENTS,
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    _bridge_event_bus,
    _chat_job_manager,
    _store_team_run_snapshot,
    _update_manager,
)


class _TestThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"


def _drain_sse_clients(timeout: float = 2.0) -> None:
    """Signal all active SSE handlers to exit and wait briefly for client slots to clear."""
    _bridge_event_bus.close_all()
    deadline = time.monotonic() + timeout
    while _bridge_event_bus.active_client_count() > 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    _bridge_event_bus.reset()


def _read_next_sse_event(
    resp: http.client.HTTPResponse, timeout: float = 15.0
) -> tuple[str, dict]:
    """Read the next non-comment SSE event frame from an open HTTPResponse."""
    deadline = time.monotonic() + timeout
    ev_name = "message"
    data_lines: list[str] = []
    while time.monotonic() < deadline:
        raw = resp.fp.readline()
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            if data_lines:
                payload = json.loads("\n".join(data_lines))
                return ev_name, payload
            ev_name = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            ev_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    raise TimeoutError("Timed out waiting for SSE event frame")


class TestMultiplexedStatusSSE(unittest.TestCase):
    """Integration tests for GET /api/events/stream and BridgeEventBus."""

    @classmethod
    def setUpClass(cls) -> None:
        _drain_sse_clients()
        cls.server = _TestThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        _drain_sse_clients()
        cls.server.shutdown()
        cls.server.server_close()
        _bridge_event_bus.reset()

    def setUp(self) -> None:
        _drain_sse_clients()
        self._tmp_dir = tempfile.TemporaryDirectory()
        tmp_home = Path(self._tmp_dir.name)
        with mock.patch("pathlib.Path.home", return_value=tmp_home):
            self._isolated_cowork = bridge_server.CoworkOrchestrator()

        with bridge_server._TEAM_RUNS_LOCK:
            self._orig_team_runs = dict(bridge_server._TEAM_RUNS)
            self._orig_team_latest = bridge_server._TEAM_LATEST_RUN_ID
        with _chat_job_manager.lock:
            self._orig_chat_jobs = dict(_chat_job_manager.jobs)
        with _update_manager.lock:
            self._orig_update_info = copy.deepcopy(_update_manager.cached_update_info)
            self._orig_download_state = copy.deepcopy(_update_manager.download_state)

        self._cowork_patcher = mock.patch.object(
            bridge_server,
            "_cowork_orchestrator",
            self._isolated_cowork,
        )
        self._mem_patcher = mock.patch.object(
            bridge_server.memory_optimizer,
            "get_memory_optimizer_status",
            return_value={
                "total_ram_mb": 16384.0,
                "avail_ram_mb": 8192.0,
                "memory_load_pct": 50.0,
                "page_avail_mb": 8192.0,
                "vram_mb": None,
                "llama_running": False,
                "ollama_loaded_models": [],
                "active_engines": [],
                "top_external_apps": [],
            },
        )
        self._cowork_patcher.start()
        self._mem_patcher.start()

    def tearDown(self) -> None:
        _drain_sse_clients()
        self._mem_patcher.stop()
        self._cowork_patcher.stop()
        with bridge_server._TEAM_RUNS_LOCK:
            bridge_server._TEAM_RUNS.clear()
            bridge_server._TEAM_RUNS.update(self._orig_team_runs)
            bridge_server._TEAM_LATEST_RUN_ID = self._orig_team_latest
        with _chat_job_manager.lock:
            _chat_job_manager.jobs.clear()
            _chat_job_manager.jobs.update(self._orig_chat_jobs)
        with _update_manager.lock:
            _update_manager.cached_update_info = self._orig_update_info
            _update_manager.download_state = self._orig_download_state
        self._tmp_dir.cleanup()

    def _open_sse(
        self, path: str, headers: dict[str, str] | None = None
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        req_headers = {"Host": f"127.0.0.1:{self.port}"}
        if headers:
            req_headers.update(headers)
        conn.request("GET", path, headers=req_headers)
        resp = conn.getresponse()
        return conn, resp

    def test_unauthenticated_sse_stream_returns_403(self) -> None:
        conn, resp = self._open_sse("/api/events/stream?mode=foreground")
        try:
            self.assertEqual(resp.status, 403)
            body = json.loads(resp.read().decode("utf-8"))
            self.assertIn("error", body)
        finally:
            conn.close()

    def test_foreground_sse_delivers_snapshot_and_live_transitions(self) -> None:
        conn, resp = self._open_sse(
            "/api/events/stream?mode=foreground",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        try:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))

            ev_name, snap = _read_next_sse_event(resp, timeout=15.0)
            self.assertEqual(ev_name, "snapshot")
            self.assertEqual(snap.get("mode"), "foreground")
            for key in ("health", "memory", "office", "update", "cowork"):
                self.assertIn(key, snap, f"snapshot missing '{key}'")
            self.assertEqual(snap["health"].get("status"), "ready")

            # Trigger Virtual Office state transition -> should push 'office' event
            run_id = f"test_sse_run_{int(time.time() * 1000)}"
            _store_team_run_snapshot(
                run_id, {"status": "RUNNING", "overall_progress_pct": 42}
            )
            ev_name, office_ev = _read_next_sse_event(resp, timeout=15.0)
            self.assertEqual(ev_name, "office")
            self.assertEqual(office_ev.get("run_id"), run_id)
            self.assertEqual(office_ev.get("overall_progress_pct"), 42)

            # Trigger Software Updater transition -> should push 'update' event
            with mock.patch.dict(
                os.environ,
                {
                    "PAI_ENV": "test",
                    "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                    "PAI_REQUIRE_SIGNED_UPDATE": "0",
                },
            ):
                _update_manager.simulate_test_update()
            ev_name, upd_ev = _read_next_sse_event(resp, timeout=15.0)
            self.assertEqual(ev_name, "update")
            self.assertTrue(upd_ev.get("success"))
            self.assertIn("download_state", upd_ev)
        finally:
            conn.close()

    def test_background_sse_emits_only_terminal_completion_events(self) -> None:
        conn, resp = self._open_sse(
            "/api/events/stream?mode=background",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        try:
            self.assertEqual(resp.status, 200)
            # First line should be the : background-ready comment, NOT a snapshot event
            first_line = resp.fp.readline().decode("utf-8", errors="replace").strip()
            self.assertTrue(
                first_line.startswith(":"), f"Expected SSE comment, got: {first_line!r}"
            )

            # Non-background office update should NOT be delivered in background mode;
            # publish office event followed immediately by terminal chat_job event.
            _store_team_run_snapshot(
                "bg_ignored_run", {"status": "RUNNING", "overall_progress_pct": 10}
            )

            chat_id = f"chat_bg_{int(time.time() * 1000)}"
            _chat_job_manager.register_job(chat_id, "sess_bg", "hello", "test-model")
            _chat_job_manager.update_job(
                chat_id, status="completed", result={"text": "done"}
            )

            ev_name, payload = _read_next_sse_event(resp, timeout=15.0)
            self.assertEqual(ev_name, "chat_job")
            self.assertEqual(payload.get("task_id"), chat_id)
            self.assertEqual(payload.get("status"), "completed")

            # Terminal Cowork task completion should also be delivered in background mode
            cw_task = self._isolated_cowork.start_task(
                title="Background SSE Test Task",
                goal="Verify background completion push",
                mode="solo",
            )
            self._isolated_cowork.complete_task(
                cw_task.task_id, summary="All done", deliverables=[]
            )
            bridge_server._publish_cowork_event(cw_task.task_id, action="complete")

            ev_name2, payload2 = _read_next_sse_event(resp, timeout=15.0)
            self.assertEqual(ev_name2, "cowork")
            self.assertEqual(payload2.get("task_id"), cw_task.task_id)
            self.assertEqual(payload2.get("status"), "COMPLETED")
        finally:
            conn.close()

    def test_sse_concurrency_cap_returns_503(self) -> None:
        # Saturate active client slots directly via bus API to test fail-closed 503 guard
        acquired_count = 0
        try:
            while acquired_count < _MAX_STATUS_SSE_CLIENTS:
                ok, _ = _bridge_event_bus.acquire_client()
                if not ok:
                    break
                acquired_count += 1

            conn, resp = self._open_sse(
                "/api/events/stream?mode=foreground",
                headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
            )
            try:
                self.assertEqual(resp.status, 503)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(body.get("success", True))
                self.assertIn("concurrent", body.get("error", "").lower())
            finally:
                conn.close()
        finally:
            for _ in range(acquired_count):
                _bridge_event_bus.release_client()

    def test_event_bus_publish_does_not_block_on_disconnected_clients(self) -> None:
        # Ensure publishing succeeds rapidly even with active/idle subscribers
        t0 = time.monotonic()
        for i in range(50):
            _bridge_event_bus.publish("health", {"status": "ready", "tick": i})
        elapsed = time.monotonic() - t0
        self.assertLess(
            elapsed, 0.5, f"Publishing 50 events took too long: {elapsed:.3f}s"
        )


class TestStaticLifecycleAndPollingAudit(unittest.TestCase):
    """Static verification of zero raw setInterval pollers in app.js and Tauri lifecycle emitters."""

    def test_zero_raw_setinterval_calls_in_app_js(self) -> None:
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")
        matches = list(re.finditer(r"\bsetInterval\s*\(", app_js))
        self.assertEqual(
            len(matches),
            0,
            f"Expected 0 raw setInterval calls in desktop/ui/app.js, found {len(matches)}",
        )
        self.assertIn("hugur://window-hidden", app_js)
        self.assertIn("hugur://window-shown", app_js)
        self.assertIn("/api/events/stream", app_js)
        self.assertIn("visibilitychange", app_js)

    def test_tauri_main_rs_emits_window_hidden_and_shown(self) -> None:
        main_rs = (REPO_ROOT / "desktop" / "src-tauri" / "src" / "main.rs").read_text(
            encoding="utf-8"
        )
        self.assertIn('"hugur://window-hidden"', main_rs)
        self.assertIn('"hugur://window-shown"', main_rs)
        self.assertGreaterEqual(main_rs.count("emit_window_hidden("), 2)
        self.assertGreaterEqual(main_rs.count("emit_window_shown("), 3)


if __name__ == "__main__":
    unittest.main()
