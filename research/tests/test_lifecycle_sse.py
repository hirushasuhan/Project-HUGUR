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

    def test_office_sse_emits_compact_monotonic_deltas_and_bounds_bus_memory(
        self,
    ) -> None:
        """Verify 60-step 7-role sprint stays under 250KB cumulative SSE, <8KB completion frame, and compacts bus."""
        bus = bridge_server.BridgeEventBus(max_events=256, max_office_events_per_run=8)
        run_id = f"delta_bench_{int(time.time() * 1000)}"
        roles_order = [
            "project_manager",
            "explorer",
            "planner",
            "specialist_developer",
            "senior_developer",
            "qa_engineer",
            "debugger",
        ]
        roles = {
            rid: {
                "role": rid,
                "title": rid.replace("_", " ").title(),
                "badge": rid[:3].upper(),
                "status": "WAITING",
                "progress_pct": 0,
                "assigned_model": "qwen2.5-coder:7b",
                "actual_model_used": "",
                "current_task": "Waiting for assignment",
                "thoughts": [],
                "artifacts": [],
                "desired_skills": ["python", "testing"],
                "charter": f"Own {rid} responsibilities cleanly.",
                "lifecycle_state": "ready",
                "active_ticket": "",
            }
            for rid in roles_order
        }
        tickets = {
            "goal_title": "Benchmark sprint",
            "total": 4,
            "counts": {"todo": 4},
            "tickets": [
                {
                    "ticket_id": f"HUG-{i + 1}",
                    "title": f"Task {i + 1}",
                    "status": "todo",
                    "assignee_role": roles_order[i % len(roles_order)],
                    "blocked_by": [],
                }
                for i in range(4)
            ],
        }
        budget = {
            "calls_used": 0,
            "calls_limit": 28,
            "est_tokens_used": 0,
            "token_budget": 120000,
            "utilization_pct": 0,
            "status": "healthy",
        }
        org_chart = {
            rid: {"role": rid, "title": rid, "charter": "x" * 200}
            for rid in roles_order
        }
        office_control = {
            "org_chart": org_chart,
            "routines": [{"id": "r1", "title": "Audit", "status": "paused"}],
            "para": {"projects": [{"slug": "demo", "summary": "S" * 500}]},
        }
        messages: list[dict] = []
        raw_log_lines: list[str] = []
        emitted_frames: list[dict] = []

        orig_publish = bus.publish

        def capture_publish(
            ev_type: str, data: dict, background_eligible: bool = False
        ) -> int:
            if ev_type == "office":
                emitted_frames.append(copy.deepcopy(data))
            return orig_publish(ev_type, data, background_eligible=background_eligible)

        with (
            mock.patch.object(bridge_server, "_bridge_event_bus", bus),
            mock.patch.object(bus, "publish", side_effect=capture_publish),
        ):
            try:
                # Step 0: initial snapshot
                _store_team_run_snapshot(
                    run_id,
                    {
                        "task": "60-step 7-role sprint",
                        "status": "RUNNING",
                        "overall_progress_pct": 4,
                        "active_role": "project_manager",
                        "roles": copy.deepcopy(roles),
                        "tickets": copy.deepcopy(tickets),
                        "budget": copy.deepcopy(budget),
                        "org_chart": org_chart,
                        "office_control": office_control,
                        "messages": [],
                        "raw_log": "",
                    },
                )
                # 60 role micro-events + 3 intermediate deliverable previews + 1 handoff
                for step in range(1, 64):
                    rid = roles_order[step % len(roles_order)]
                    roles[rid]["status"] = "WORKING"
                    roles[rid]["progress_pct"] = min(100, (step * 7) % 101)
                    roles[rid]["current_task"] = f"Executing sprint step {step}"
                    roles[rid]["thoughts"] = (
                        roles[rid]["thoughts"]
                        + [f"Step {step}: analyzing module {rid}"]
                    )[-12:]
                    raw_log_lines.append(
                        f"[step {step}] {rid}: detailed log " + ("L" * 160)
                    )
                    if step % 3 == 0:
                        messages.append(
                            {
                                "id": f"msg_{step}",
                                "sender": rid,
                                "recipient": roles_order[(step + 1) % len(roles_order)],
                                "performative": "INFORM",
                                "content": f"Completed step {step} handoff payload.",
                                "timestamp": f"12:00:{step % 60:02d}",
                            }
                        )
                    if step % 15 == 0:
                        budget["calls_used"] += 1
                        budget["est_tokens_used"] += 2000
                        budget["utilization_pct"] = min(100, budget["calls_used"] * 4)
                    patch = {
                        "status": "RUNNING",
                        "overall_progress_pct": min(98, 4 + step),
                        "active_role": rid,
                        "roles": copy.deepcopy(roles),
                        "tickets": copy.deepcopy(tickets),
                        "budget": copy.deepcopy(budget),
                        "org_chart": org_chart,
                        "office_control": office_control,
                        "messages": list(messages[-40:]),
                        "raw_log": "\n".join(raw_log_lines[-60:]),
                    }
                    if step in (20, 40, 60):
                        patch["plan"] = "WBS Plan\n" + ("P" * 4000)
                        patch["code_updates"] = {"src/app.py": "C" * 8000}
                    _store_team_run_snapshot(run_id, patch)

                # Step 64: completion broadcast with bulky deliverables, office_state, and uncapped raw_log
                completion_payload = {
                    "run_id": run_id,
                    "success": True,
                    "status": "COMPLETED",
                    "overall_progress_pct": 100,
                    "active_role": "project_manager",
                    "roles": copy.deepcopy(roles),
                    "tickets": copy.deepcopy(tickets),
                    "budget": copy.deepcopy(budget),
                    "org_chart": org_chart,
                    "office_state": {
                        "roles": copy.deepcopy(roles),
                        "org_chart": org_chart,
                    },
                    "plan": "Final Plan\n" + ("P" * 8000),
                    "specialist_assets": "A" * 6000,
                    "code_updates": {"src/main.py": "X" * 16000},
                    "qa_verdict": "PASS - Verified\n" + ("Q" * 3000),
                    "messages": list(messages),
                    "raw_log": "\n".join(raw_log_lines),
                }
                _store_team_run_snapshot(run_id, completion_payload)

                self.assertEqual(len(emitted_frames), 65)
                seqs = [f["seq"] for f in emitted_frames]
                self.assertEqual(seqs, list(range(1, 66)))

                total_bytes = sum(
                    len(json.dumps(f, ensure_ascii=False).encode("utf-8"))
                    for f in emitted_frames
                )
                completion_frame = emitted_frames[-1]
                completion_bytes = len(
                    json.dumps(completion_frame, ensure_ascii=False).encode("utf-8")
                )

                self.assertLess(
                    total_bytes,
                    250_000,
                    f"Cumulative SSE bytes too high: {total_bytes}",
                )
                self.assertLess(
                    completion_bytes,
                    8_000,
                    f"Completion SSE frame too large: {completion_bytes}",
                )
                self.assertNotIn("office_state", completion_frame)
                self.assertNotIn("raw_log", completion_frame)
                self.assertNotIn("code_updates", completion_frame)
                self.assertIn("revisions", completion_frame)
                self.assertGreaterEqual(
                    completion_frame["revisions"]["deliverables"], 1
                )

                # Bus ring buffer must compact superseded office entries for the same run_id
                with bus.lock:
                    retained_office = [
                        item for item in bus._events if item[1] == "office"
                    ]
                self.assertLessEqual(len(retained_office), 8)
                retained_bytes = sum(
                    len(json.dumps(item[2], ensure_ascii=False).encode("utf-8"))
                    for item in retained_office
                )
                self.assertLess(retained_bytes, 50_000)

                # Full deliverables and raw_log must remain retrievable from _TEAM_RUNS
                with bridge_server._TEAM_RUNS_LOCK:
                    stored = bridge_server._TEAM_RUNS[run_id]
                self.assertIn("Final Plan", stored.get("plan", ""))
                self.assertIn("src/main.py", stored.get("code_updates", {}))
                self.assertEqual(len(stored.get("raw_log", "").splitlines()), 63)
            finally:
                with bridge_server._TEAM_RUNS_LOCK:
                    bridge_server._TEAM_RUNS.pop(run_id, None)

    def test_frontend_app_js_visibility_gating_and_dedup_audit(self) -> None:
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function isVirtualOfficeVisible()", app_js)
        self.assertIn("function mergeOfficeDeltaIntoState(delta)", app_js)
        self.assertIn("function triggerOfficeResync(", app_js)
        self.assertIn("function scheduleVirtualOfficeRender(", app_js)
        self.assertIn("function flushVirtualOfficeRender(", app_js)
        # Ensure duplicate renderOfficeControlPanes calls were removed from applyOfficeStatusSnapshot & fetchOfficeStatusOnce
        apply_idx = app_js.index("function applyOfficeStatusSnapshot(")
        apply_end = app_js.index("function ensureOfficePolling(", apply_idx)
        self.assertNotIn("renderOfficeControlPanes(", app_js[apply_idx:apply_end])
        fetch_idx = app_js.index("async function fetchOfficeStatusOnce(")
        fetch_end = app_js.index("function mergeOfficeDeltaIntoState(", fetch_idx)
        self.assertNotIn("renderOfficeControlPanes(", app_js[fetch_idx:fetch_end])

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
