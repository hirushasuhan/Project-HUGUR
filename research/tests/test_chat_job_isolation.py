"""Unit, SSE streaming, and negative-control tests for per-session job isolation and task-scoped cancellation.

Covers:
  1. Per-task threading.Event isolation in ChatJobManager (cancelling Task A does not abort Task B).
  2. Legacy /api/chat/abort without task_id sets only _sync_chat_abort_event and leaves background jobs running.
  3. ChatJobManager.cancel_job emits partial_text and partial_thinking in the aborted event,
     ignores late tokens/resets after abort, and persists non-empty partial turns to disk.
  4. Cloud AI cancellation inside _execute_chat_pipeline_sync passes abort_fn and on_reset to
     query_cloud_ai and exits without falling through to local fallback models.
  5. Live HTTP/SSE integration tests against PAIBridgeHandler for /api/chat/jobs, /api/chat/stop,
     /api/chat/abort, and /api/chat/stream?offset=...
  6. Frontend static assertions verifying removal of global generation flags and presence of
     reconcileBackendChatJobs + stopped-notice-bar UI.
"""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import time
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    PAI_BRIDGE_TOKEN,
    ChatJobManager,
    PAIBridgeHandler,
)


class TestChatJobManagerIsolation(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.mgr = ChatJobManager()
        self.mgr.sessions_dir = Path(self._tmpdir.name)

    def tearDown(self):
        self.mgr.executor.shutdown(wait=False)
        self._tmpdir.cleanup()

    def test_per_task_abort_event_isolation(self):
        self.mgr.register_job("task_a", "sess_a", "Prompt A", "auto")
        self.mgr.register_job("task_b", "sess_b", "Prompt B", "auto")

        ev_a = self.mgr.get_abort_event("task_a")
        ev_b = self.mgr.get_abort_event("task_b")
        self.assertIsNotNone(ev_a)
        self.assertIsNotNone(ev_b)
        self.assertIsNot(ev_a, ev_b)
        self.assertFalse(self.mgr.is_job_aborted("task_a"))
        self.assertFalse(self.mgr.is_job_aborted("task_b"))

        # Cancel only task_a
        self.assertTrue(self.mgr.cancel_job("task_a"))
        self.assertTrue(ev_a.is_set())
        self.assertTrue(self.mgr.is_job_aborted("task_a"))

        # task_b must remain unaffected
        self.assertFalse(ev_b.is_set())
        self.assertFalse(self.mgr.is_job_aborted("task_b"))
        job_b = self.mgr.get_job("task_b")
        self.assertEqual(job_b["status"], "running")

    def test_cancel_job_emits_partial_and_persists_to_disk(self):
        self.mgr.register_job(
            "task_partial",
            "sess_partial",
            "Analyze latency bottlenecks",
            "gemini-2.5-flash",
            {
                "role": "user",
                "text": "Analyze latency bottlenecks",
                "timestamp": "10:00 AM",
            },
        )
        self.mgr.emit_event(
            "task_partial", "think", {"delta": "Checking bridge_server.py..."}
        )
        self.mgr.emit_event(
            "task_partial", "token", {"delta": "Profiling shows p95 spikes "}
        )
        self.mgr.emit_event("task_partial", "token", {"delta": "at 420ms."})

        self.assertTrue(self.mgr.cancel_job("task_partial"))

        # Late events / reset after abort must be ignored and never wipe partial text
        self.mgr.emit_event("task_partial", "reset", {})
        self.mgr.emit_event("task_partial", "token", {"delta": "SHOULD NOT APPEAR"})

        with self.mgr.lock:
            job_raw = self.mgr.jobs["task_partial"]
            aborted_events = [e for e in job_raw["events"] if e["type"] == "aborted"]
            self.assertEqual(len(aborted_events), 1)
            aborted_data = aborted_events[0]["data"]
            self.assertEqual(
                aborted_data["partial_text"], "Profiling shows p95 spikes at 420ms."
            )
            self.assertEqual(
                aborted_data["partial_thinking"], "Checking bridge_server.py..."
            )
            self.assertEqual(
                job_raw["partial_text"], "Profiling shows p95 spikes at 420ms."
            )

        # Idempotent second cancel should not duplicate events or disk entries
        self.assertTrue(self.mgr.cancel_job("task_partial"))
        with self.mgr.lock:
            aborted_events_again = [
                e
                for e in self.mgr.jobs["task_partial"]["events"]
                if e["type"] == "aborted"
            ]
            self.assertEqual(len(aborted_events_again), 1)

        # Persisted session file on disk must contain the partial assistant turn
        sess_file = self.mgr.sessions_dir / "sess_partial.json"
        self.assertTrue(sess_file.is_file())
        saved = json.loads(sess_file.read_text(encoding="utf-8"))
        msgs = saved.get("messages", [])
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[1]["role"], "assistant")
        self.assertEqual(msgs[1]["text"], "Profiling shows p95 spikes at 420ms.")
        self.assertEqual(msgs[1]["thinking"], "Checking bridge_server.py...")
        self.assertTrue(msgs[1]["stopped"])
        self.assertTrue(msgs[1]["aborted"])

    def test_cancel_job_with_empty_partial_does_not_write_empty_turn(self):
        self.mgr.register_job("task_empty", "sess_empty", "Hello", "auto")
        self.assertTrue(self.mgr.cancel_job("task_empty"))
        sess_file = self.mgr.sessions_dir / "sess_empty.json"
        self.assertFalse(sess_file.exists())

    def test_list_jobs_includes_event_count_and_strips_raw_events(self):
        self.mgr.register_job("task_cnt", "sess_cnt", "Count events", "auto")
        self.mgr.emit_event("task_cnt", "token", {"delta": "A"})
        self.mgr.emit_event("task_cnt", "token", {"delta": "B"})
        jobs = self.mgr.list_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertNotIn("events", jobs[0])
        self.assertNotIn("turn_persisted", jobs[0])
        self.assertEqual(jobs[0]["event_count"], 2)
        self.assertEqual(jobs[0]["partial_text"], "AB")

    def test_cancel_job_rejects_completed_job_without_mutation_or_duplicate_persist(
        self,
    ):
        user_rec = {
            "role": "user",
            "text": "Summarize architecture",
            "timestamp": "10:05 AM",
        }
        self.mgr.register_job(
            "task_done",
            "sess_done",
            "Summarize architecture",
            "gemini-2.5-flash",
            user_rec,
        )
        self.mgr.emit_event("task_done", "token", {"delta": "Final completed answer."})
        self.mgr.save_turn_to_session_disk(
            "sess_done",
            user_rec,
            {
                "role": "assistant",
                "text": "Final completed answer.",
                "timestamp": "10:05 AM",
            },
        )
        self.mgr.update_job(
            "task_done",
            status="completed",
            phase="Done",
            result={"success": True, "response": "Final completed answer."},
        )
        self.mgr.emit_event(
            "task_done", "done", {"result": {"response": "Final completed answer."}}
        )

        ev_abort = self.mgr.get_abort_event("task_done")
        self.assertIsNotNone(ev_abort)
        self.assertFalse(self.mgr.cancel_job("task_done"))
        self.assertFalse(ev_abort.is_set())
        self.assertFalse(self.mgr.is_job_aborted("task_done"))

        job = self.mgr.get_job("task_done")
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["phase"], "Done")
        self.assertIsNone(job["error"])

        with self.mgr.lock:
            event_types = [e["type"] for e in self.mgr.jobs["task_done"]["events"]]
        self.assertIn("done", event_types)
        self.assertNotIn("aborted", event_types)

        sess_file = self.mgr.sessions_dir / "sess_done.json"
        self.assertTrue(sess_file.is_file())
        saved = json.loads(sess_file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved.get("messages", [])), 2)
        dag = self.mgr.load_or_migrate_session_dag("sess_done")
        self.assertEqual(len(dag.turns), 2)

    def test_cancel_job_rejects_error_job_and_preserves_error_details(self):
        self.mgr.register_job("task_err", "sess_err", "Run query", "auto")
        self.mgr.emit_event("task_err", "token", {"delta": "Partial before failure"})
        self.mgr.update_job(
            "task_err",
            status="error",
            phase="Failed",
            error="Upstream model timeout",
        )
        self.mgr.emit_event("task_err", "error", {"error": "Upstream model timeout"})

        ev_abort = self.mgr.get_abort_event("task_err")
        self.assertIsNotNone(ev_abort)
        self.assertFalse(self.mgr.cancel_job("task_err"))
        self.assertFalse(ev_abort.is_set())
        self.assertFalse(self.mgr.is_job_aborted("task_err"))

        job = self.mgr.get_job("task_err")
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["phase"], "Failed")
        self.assertEqual(job["error"], "Upstream model timeout")

        with self.mgr.lock:
            event_types = [e["type"] for e in self.mgr.jobs["task_err"]["events"]]
        self.assertIn("error", event_types)
        self.assertNotIn("aborted", event_types)

        sess_file = self.mgr.sessions_dir / "sess_err.json"
        self.assertFalse(sess_file.exists())

    def test_cancel_job_during_completion_persistence_race_does_not_duplicate_turn(
        self,
    ):
        orig_mgr = bridge_server._chat_job_manager
        bridge_server._chat_job_manager = self.mgr
        persist_started = threading.Event()
        allow_persist_finish = threading.Event()
        worker_done = threading.Event()
        orig_persist = bridge_server._persist_chat_turn_and_enrich

        def gated_persist(session_id, body, res, user_rec, fallback_model=""):
            persist_started.set()
            self.assertTrue(
                allow_persist_finish.wait(timeout=5),
                "timed out waiting to release completion persistence",
            )
            return orig_persist(
                session_id, body, res, user_rec, fallback_model=fallback_model
            )

        def fake_pipeline(self_handler, body, task_id=None):
            self.mgr.emit_event(task_id, "token", {"delta": "Completed reply"})
            return {"success": True, "response": "Completed reply", "model": "auto"}

        orig_emit = self.mgr.emit_event

        def tracking_emit(task_id, ev_type, data):
            orig_emit(task_id, ev_type, data)
            if ev_type in ("done", "error"):
                worker_done.set()

        sent_payloads = []
        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        handler._send_json = lambda payload, status=200: sent_payloads.append(payload)

        try:
            with (
                patch.object(
                    PAIBridgeHandler, "_execute_chat_pipeline_sync", fake_pipeline
                ),
                patch.object(
                    bridge_server, "_persist_chat_turn_and_enrich", gated_persist
                ),
                patch.object(self.mgr, "emit_event", side_effect=tracking_emit),
            ):
                from desktop.bridge.controllers.chat import handle_chat_submit

                handle_chat_submit(
                    handler,
                    {
                        "prompt": "Race check",
                        "model": "auto",
                        "session_id": "sess_race_done",
                    },
                )
                task_id = sent_payloads[0]["task_id"]
                self.assertTrue(persist_started.wait(timeout=5))

                # Late cancel arrives mid-finalization (after claim, before status="completed")
                self.assertFalse(self.mgr.cancel_job(task_id))
                ev_abort = self.mgr.get_abort_event(task_id)
                self.assertFalse(ev_abort.is_set())

                allow_persist_finish.set()
                self.assertTrue(worker_done.wait(timeout=5))
        finally:
            allow_persist_finish.set()
            bridge_server._chat_job_manager = orig_mgr

        job = self.mgr.get_job(task_id)
        self.assertEqual(job["status"], "completed")
        self.assertFalse(self.mgr.is_job_aborted(task_id))
        with self.mgr.lock:
            event_types = [e["type"] for e in self.mgr.jobs[task_id]["events"]]
        self.assertIn("done", event_types)
        self.assertNotIn("aborted", event_types)

        sess_file = self.mgr.sessions_dir / "sess_race_done.json"
        self.assertTrue(sess_file.is_file())
        saved = json.loads(sess_file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved.get("messages", [])), 2)

    def test_cancel_before_claim_skips_worker_completion_persistence(self):
        orig_mgr = bridge_server._chat_job_manager
        bridge_server._chat_job_manager = self.mgr
        pipeline_entered = threading.Event()
        allow_pipeline_return = threading.Event()
        persist_mock = MagicMock()

        def fake_pipeline(self_handler, body, task_id=None):
            self.mgr.emit_event(task_id, "token", {"delta": "Partial text"})
            pipeline_entered.set()
            self.assertTrue(allow_pipeline_return.wait(timeout=5))
            return {"success": True, "response": "Full text", "model": "auto"}

        sent_payloads = []
        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        handler._send_json = lambda payload, status=200: sent_payloads.append(payload)

        try:
            with (
                patch.object(
                    PAIBridgeHandler, "_execute_chat_pipeline_sync", fake_pipeline
                ),
                patch.object(
                    bridge_server, "_persist_chat_turn_and_enrich", persist_mock
                ),
            ):
                from desktop.bridge.controllers.chat import handle_chat_submit

                handle_chat_submit(
                    handler,
                    {
                        "prompt": "Cancel before claim",
                        "model": "auto",
                        "session_id": "sess_race_abort",
                    },
                )
                task_id = sent_payloads[0]["task_id"]
                self.assertTrue(pipeline_entered.wait(timeout=5))
                self.assertTrue(self.mgr.cancel_job(task_id))
                allow_pipeline_return.set()
                # Wait for worker pool idle by submitting a no-op barrier
                self.mgr.executor.submit(lambda: None).result(timeout=5)
        finally:
            allow_pipeline_return.set()
            bridge_server._chat_job_manager = orig_mgr

        persist_mock.assert_not_called()
        job = self.mgr.get_job(task_id)
        self.assertEqual(job["status"], "aborted")
        sess_file = self.mgr.sessions_dir / "sess_race_abort.json"
        self.assertTrue(sess_file.is_file())
        saved = json.loads(sess_file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved.get("messages", [])), 2)
        self.assertTrue(saved["messages"][1]["aborted"])


class TestCloudCancellationNoLocalFallback(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_mgr = bridge_server._chat_job_manager
        self.mgr = ChatJobManager()
        self.mgr.sessions_dir = Path(self._tmpdir.name)
        bridge_server._chat_job_manager = self.mgr
        bridge_server._sync_chat_abort_event.clear()

    def tearDown(self):
        bridge_server._chat_job_manager = self._orig_mgr
        self.mgr.executor.shutdown(wait=False)
        self._tmpdir.cleanup()

    def test_cloud_cancel_exits_without_local_fallback(self):
        task_id = "task_cloud_cancel"
        self.mgr.register_job(
            task_id, "sess_cloud", "Explain distributed consensus", "gemini-2.5-flash"
        )

        captured_kwargs = {}
        local_fallback_mock = MagicMock(
            return_value=(True, "SHOULD NOT RUN LOCAL FALLBACK", "llama3.2:3b")
        )

        def fake_query_cloud_ai(**kwargs):
            captured_kwargs.update(kwargs)
            on_token = kwargs.get("on_token")
            abort_fn = kwargs.get("abort_fn")
            on_reset = kwargs.get("on_reset")
            if callable(on_token):
                on_token("Partial cloud answer...")
            # Simulate user pressing Stop mid-stream
            self.mgr.cancel_job(task_id)
            self.assertTrue(callable(abort_fn) and abort_fn())
            # Simulate cloud_ai calling on_reset on failure/cancel
            if callable(on_reset):
                on_reset()
            return False, "Generation cancelled by user"

        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        with (
            patch.object(
                bridge_server, "query_cloud_ai", side_effect=fake_query_cloud_ai
            ),
            patch.object(
                bridge_server, "_execute_local_with_failover", local_fallback_mock
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=True
            ),
            patch.object(bridge_server, "is_cloud_model", return_value=True),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "llama3.2:3b"}], None),
            ),
            patch.object(bridge_server, "parse_automation_intent", return_value=None),
        ):
            res = handler._execute_chat_pipeline_sync(
                {
                    "prompt": "Explain distributed consensus",
                    "model": "gemini-2.5-flash",
                    "session_id": "sess_cloud",
                    "history": [],
                },
                task_id=task_id,
            )

        self.assertFalse(res.get("success"))
        self.assertTrue(res.get("aborted"))
        self.assertTrue(callable(captured_kwargs.get("abort_fn")))
        self.assertTrue(callable(captured_kwargs.get("on_reset")))
        local_fallback_mock.assert_not_called()

        # Partial cloud answer must still be preserved despite on_reset() being called after cancel
        job = self.mgr.get_job(task_id)
        self.assertEqual(job["partial_text"], "Partial cloud answer...")


class TestLiveBridgeChatJobEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_mgr = bridge_server._chat_job_manager
        cls.mgr = ChatJobManager()
        cls.mgr.sessions_dir = Path(cls._tmpdir.name)
        bridge_server._chat_job_manager = cls.mgr
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        bridge_server._chat_job_manager = cls._orig_mgr
        cls.mgr.executor.shutdown(wait=False)
        cls._tmpdir.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"X-PAI-Token": PAI_BRIDGE_TOKEN}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_stop_endpoint_is_task_scoped_and_legacy_abort_preserves_jobs(self):
        bridge_server._sync_chat_abort_event.clear()
        self.mgr.register_job("live_a", "sess_live_a", "Prompt A", "auto")
        self.mgr.register_job("live_b", "sess_live_b", "Prompt B", "auto")
        self.mgr.emit_event("live_a", "token", {"delta": "Hello from A"})

        # 1. Legacy /api/chat/abort without task_id must NOT abort live_a or live_b
        st, raw = self._req("/api/chat/abort", method="POST", body={})
        self.assertEqual(st, 200)
        self.assertTrue(bridge_server._sync_chat_abort_event.is_set())
        self.assertFalse(self.mgr.is_job_aborted("live_a"))
        self.assertFalse(self.mgr.is_job_aborted("live_b"))

        # 2. Task-scoped /api/chat/stop cancels only live_a
        bridge_server._sync_chat_abort_event.clear()
        st, raw = self._req("/api/chat/stop", method="POST", body={"task_id": "live_a"})
        self.assertEqual(st, 200)
        self.assertFalse(bridge_server._sync_chat_abort_event.is_set())
        self.assertTrue(self.mgr.is_job_aborted("live_a"))
        self.assertFalse(self.mgr.is_job_aborted("live_b"))

        # 3. GET /api/chat/jobs reflects live_a aborted (with partial_text) and live_b running
        st, raw = self._req("/api/chat/jobs", method="GET")
        self.assertEqual(st, 200)
        jobs = {j["task_id"]: j for j in json.loads(raw)["jobs"]}
        self.assertEqual(jobs["live_a"]["status"], "aborted")
        self.assertEqual(jobs["live_a"]["partial_text"], "Hello from A")
        self.assertEqual(jobs["live_b"]["status"], "running")

        # 4. SSE stream for aborted job emits partial_text in aborted event
        st, sse_body = self._req(
            "/api/chat/stream?task_id=live_a&offset=0", method="GET"
        )
        self.assertEqual(st, 200)
        self.assertIn("event: aborted", sse_body)
        self.assertIn("Hello from A", sse_body)

    def test_cancelling_session_a_cannot_stop_session_b_or_discard_partial_stream(self):
        """Negative control: cancelling session A must not stop session B or discard B's partial stream."""
        bridge_server._sync_chat_abort_event.clear()
        self.mgr.register_job("neg_a", "sess_neg_a", "Prompt A", "auto")
        self.mgr.register_job("neg_b", "sess_neg_b", "Prompt B", "auto")

        self.mgr.emit_event("neg_a", "think", {"delta": "A thinking..."})
        self.mgr.emit_event("neg_a", "token", {"delta": "Partial A"})
        self.mgr.emit_event("neg_b", "think", {"delta": "B thinking..."})
        self.mgr.emit_event("neg_b", "token", {"delta": "Partial B part 1"})

        # Cancel session A via /api/chat/stop
        st, _ = self._req("/api/chat/stop", method="POST", body={"task_id": "neg_a"})
        self.assertEqual(st, 200)

        # Session A is aborted with its partial stream preserved
        job_a = self.mgr.get_job("neg_a")
        self.assertEqual(job_a["status"], "aborted")
        self.assertTrue(self.mgr.is_job_aborted("neg_a"))
        self.assertEqual(job_a["partial_text"], "Partial A")
        self.assertEqual(job_a["partial_thinking"], "A thinking...")

        # Negative control: session B must remain running and retain its partial stream
        self.assertFalse(self.mgr.is_job_aborted("neg_b"))
        job_b_mid = self.mgr.get_job("neg_b")
        self.assertEqual(job_b_mid["status"], "running")
        self.assertEqual(job_b_mid["partial_text"], "Partial B part 1")
        self.assertEqual(job_b_mid["partial_thinking"], "B thinking...")

        # Session B must continue accepting tokens after session A is cancelled
        self.mgr.emit_event("neg_b", "token", {"delta": " + part 2"})
        st, raw = self._req("/api/chat/jobs", method="GET")
        self.assertEqual(st, 200)
        jobs = {j["task_id"]: j for j in json.loads(raw)["jobs"]}
        self.assertEqual(jobs["neg_b"]["status"], "running")
        self.assertEqual(jobs["neg_b"]["partial_text"], "Partial B part 1 + part 2")
        self.assertEqual(jobs["neg_b"]["partial_thinking"], "B thinking...")

        # Complete session B and verify its SSE stream contains the full partial + post-cancel output
        self.mgr.update_job(
            "neg_b",
            status="completed",
            result={"reply": "Partial B part 1 + part 2"},
        )
        self.mgr.emit_event("neg_b", "done", {"reply": "Partial B part 1 + part 2"})
        st, sse_b = self._req("/api/chat/stream?task_id=neg_b&offset=0", method="GET")
        self.assertEqual(st, 200)
        self.assertIn("Partial B part 1", sse_b)
        self.assertIn(" + part 2", sse_b)
        self.assertIn("event: done", sse_b)
        self.assertNotIn("event: aborted", sse_b)

    def test_chat_stream_enforces_max_clients_cap_and_releases_on_disconnect(self):
        """Negative control: exceeding _MAX_CHAT_SSE_CLIENTS returns HTTP 429 and closing sockets releases slots promptly."""
        task_id = "sse_cap_job"
        self.mgr.register_job(task_id, "sess_sse_cap", "Cap test", "auto")
        max_clients = bridge_server._MAX_CHAT_SSE_CLIENTS
        open_streams = []
        try:
            for _ in range(max_clients):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
                conn.request(
                    "GET",
                    f"/api/chat/stream?task_id={task_id}&offset=0",
                    headers={"X-HUGUR-Token": PAI_BRIDGE_TOKEN},
                )
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))
                open_streams.append((conn, resp))

            self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, max_clients)

            # Excess client must be rejected with HTTP 429 JSON
            excess_conn = http.client.HTTPConnection(
                "127.0.0.1", self.port, timeout=5.0
            )
            try:
                excess_conn.request(
                    "GET",
                    f"/api/chat/stream?task_id={task_id}&offset=0",
                    headers={"X-HUGUR-Token": PAI_BRIDGE_TOKEN},
                )
                excess_resp = excess_conn.getresponse()
                self.assertEqual(excess_resp.status, 429)
                payload = json.loads(excess_resp.read().decode("utf-8"))
                self.assertFalse(payload.get("success", True))
                self.assertIn("Too many active chat streams", payload.get("error", ""))
                excess_resp.close()
            finally:
                excess_conn.close()

            # Closing one client socket must release its slot promptly (~0.25s poll slice)
            conn0, resp0 = open_streams.pop(0)
            resp0.close()
            conn0.close()

            deadline = time.monotonic() + 2.0
            while (
                bridge_server._ACTIVE_CHAT_SSE_CLIENTS >= max_clients
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            self.assertLess(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, max_clients)

            # Replacement client should now be accepted with HTTP 200
            rep_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
            rep_conn.request(
                "GET",
                f"/api/chat/stream?task_id={task_id}&offset=0",
                headers={"X-HUGUR-Token": PAI_BRIDGE_TOKEN},
            )
            rep_resp = rep_conn.getresponse()
            self.assertEqual(rep_resp.status, 200)
            open_streams.append((rep_conn, rep_resp))
        finally:
            for conn, resp in open_streams:
                try:
                    resp.close()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass

        deadline = time.monotonic() + 2.0
        while (
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS > 0 and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)

    def test_chat_stream_offset_resume_and_terminal_events_release_slot(self):
        """Normal streaming with offset resume and terminal done/error events completes cleanly and releases slots."""
        task_id = "sse_resume_job"
        self.mgr.register_job(task_id, "sess_sse_resume", "Resume test", "auto")
        self.mgr.emit_event(task_id, "token", {"delta": "SKIP_ME"})
        self.mgr.emit_event(task_id, "token", {"delta": "KEEP_ME"})

        def _finish_soon():
            time.sleep(0.15)
            self.mgr.update_job(
                task_id, status="completed", result={"reply": "SKIP_MEKEEP_ME"}
            )
            self.mgr.emit_event(
                task_id, "done", {"result": {"reply": "SKIP_MEKEEP_ME"}}
            )

        finisher = threading.Thread(target=_finish_soon, daemon=True)
        finisher.start()

        st, body = self._req(
            f"/api/chat/stream?task_id={task_id}&offset=1", method="GET"
        )
        finisher.join(timeout=3.0)
        self.assertEqual(st, 200)
        self.assertNotIn("SKIP_ME", body.split("event: done")[0])
        self.assertIn("KEEP_ME", body)
        self.assertIn("event: done", body)

        # Synthesized terminal error event (status set without explicit error event)
        err_task = "sse_err_job"
        self.mgr.register_job(err_task, "sess_sse_err", "Error test", "auto")
        self.mgr.update_job(err_task, status="error", error="Simulated failure")
        st_err, body_err = self._req(
            f"/api/chat/stream?task_id={err_task}&offset=0", method="GET"
        )
        self.assertEqual(st_err, 200)
        self.assertIn("event: error", body_err)
        self.assertIn("Simulated failure", body_err)

        deadline = time.monotonic() + 2.0
        while (
            bridge_server._ACTIVE_CHAT_SSE_CLIENTS > 0 and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)

    def test_stop_and_abort_endpoints_reject_terminal_and_unknown_jobs(self):
        bridge_server._sync_chat_abort_event.clear()

        # 1. Completed job with persisted turn
        user_rec = {"role": "user", "text": "Hello", "timestamp": "11:00 AM"}
        self.mgr.register_job("live_done", "sess_live_done", "Hello", "auto", user_rec)
        self.mgr.emit_event("live_done", "token", {"delta": "Completed output"})
        self.mgr.save_turn_to_session_disk(
            "sess_live_done",
            user_rec,
            {"role": "assistant", "text": "Completed output", "timestamp": "11:00 AM"},
        )
        self.mgr.update_job(
            "live_done",
            status="completed",
            phase="Done",
            result={"success": True, "response": "Completed output"},
        )
        self.mgr.emit_event(
            "live_done", "done", {"result": {"response": "Completed output"}}
        )

        for endpoint in ("/api/chat/stop", "/api/chat/abort"):
            st, raw = self._req(endpoint, method="POST", body={"task_id": "live_done"})
            self.assertEqual(st, 200)
            payload = json.loads(raw)
            self.assertTrue(payload["success"])
            self.assertFalse(payload["aborted"])
            self.assertEqual(payload["task_id"], "live_done")

        self.assertFalse(self.mgr.is_job_aborted("live_done"))
        st, jobs_raw = self._req("/api/chat/jobs", method="GET")
        self.assertEqual(st, 200)
        jobs = {j["task_id"]: j for j in json.loads(jobs_raw)["jobs"]}
        self.assertEqual(jobs["live_done"]["status"], "completed")
        self.assertIsNone(jobs["live_done"]["error"])

        st, sse_done = self._req(
            "/api/chat/stream?task_id=live_done&offset=0", method="GET"
        )
        self.assertEqual(st, 200)
        self.assertIn("event: done", sse_done)
        self.assertNotIn("event: aborted", sse_done)

        sess_done = self.mgr.sessions_dir / "sess_live_done.json"
        self.assertEqual(
            len(json.loads(sess_done.read_text(encoding="utf-8")).get("messages", [])),
            2,
        )

        # 2. Failed (error) job
        self.mgr.register_job("live_err", "sess_live_err", "Fail me", "auto")
        self.mgr.emit_event("live_err", "token", {"delta": "Partial before error"})
        self.mgr.update_job(
            "live_err",
            status="error",
            phase="Failed",
            error="Provider 503",
        )
        self.mgr.emit_event("live_err", "error", {"error": "Provider 503"})

        st, raw = self._req(
            "/api/chat/stop", method="POST", body={"task_id": "live_err"}
        )
        self.assertEqual(st, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["success"])
        self.assertFalse(payload["aborted"])
        self.assertEqual(payload["task_id"], "live_err")
        self.assertFalse(self.mgr.is_job_aborted("live_err"))

        job_err = self.mgr.get_job("live_err")
        self.assertEqual(job_err["status"], "error")
        self.assertEqual(job_err["error"], "Provider 503")

        st, sse_err = self._req(
            "/api/chat/stream?task_id=live_err&offset=0", method="GET"
        )
        self.assertEqual(st, 200)
        self.assertIn("event: error", sse_err)
        self.assertNotIn("event: aborted", sse_err)
        self.assertFalse((self.mgr.sessions_dir / "sess_live_err.json").exists())

        # 3. Unknown task_id returns aborted: false
        st, raw = self._req(
            "/api/chat/stop", method="POST", body={"task_id": "unknown_task_id"}
        )
        self.assertEqual(st, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["success"])
        self.assertFalse(payload["aborted"])
        self.assertEqual(payload["task_id"], "unknown_task_id")

        # 4. Legacy anonymous abort without task_id preserves aborted: true
        st, raw = self._req("/api/chat/abort", method="POST", body={})
        self.assertEqual(st, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["success"])
        self.assertTrue(payload["aborted"])
        self.assertEqual(payload["task_id"], "")


class TestFrontendIsolationContract(unittest.TestCase):
    def test_app_js_has_no_global_generation_flags_and_supports_reattach(self):
        app_js = read_desktop_ui_js()
        self.assertNotIn("let isGeneratingResponse", app_js)
        self.assertNotIn("let currentChatAbortController", app_js)
        self.assertNotIn("let currentGeneratingBotId", app_js)
        self.assertIn("function reconcileBackendChatJobs()", app_js)
        self.assertIn("Stopped by user · Partial response saved", app_js)
        self.assertIn("btn-continue-msg", app_js)
        self.assertIn("btn-regenerate-msg", app_js)


if __name__ == "__main__":
    unittest.main()
