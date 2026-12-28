"""Unit and HTTP API tests for inline multi-model compare backed by ConversationDAG siblings."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import conversation_dag  # noqa: E402
import council  # noqa: E402

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402


def _fake_secret_token() -> str:
    return "".join(["ghp_", "Q" * 36])


class TestConversationDAGCompareMetadata(unittest.TestCase):
    """Tests for shared-parent compare sibling turns, metadata persistence, and branch isolation."""

    def test_compare_siblings_share_user_turn_and_isolate_branch_history(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="cmp_dag_test")
        branch = dag.spawn_branch("Compare Python Runtimes")
        u1 = dag.append_turn(
            branch.topic_id,
            "user",
            "Compare asyncio and multiprocessing for CPU-bound work.",
            compare_group_id="cmp_group_1",
        )
        a1 = dag.append_turn(
            branch.topic_id,
            "assistant",
            "asyncio is best for I/O; multiprocessing avoids the GIL for CPU work.",
            parent_turn_id=u1.turn_id,
            model="qwen3.5:4b",
            compare_group_id="cmp_group_1",
            compare_telemetry={"ttft_ms": 140, "tps": 42.5, "tokens": 64},
            select_as_active=True,
        )
        a2 = dag.append_turn(
            branch.topic_id,
            "assistant",
            "Use ProcessPoolExecutor for CPU-bound tasks and asyncio for network I/O.",
            parent_turn_id=u1.turn_id,
            model="llama3.2:3b",
            compare_group_id="cmp_group_1",
            compare_telemetry={"ttft_ms": 195, "tps": 38.0, "tokens": 71},
            select_as_active=False,
        )

        # Active leaf should stay on a1 because a2 used select_as_active=False
        self.assertEqual(
            [t.turn_id for t in dag.get_active_path()],
            [u1.turn_id, a1.turn_id],
        )

        siblings = dag.get_siblings(a1.turn_id)
        self.assertEqual([s.turn_id for s in siblings], [a1.turn_id, a2.turn_id])
        self.assertEqual(siblings[0].model, "qwen3.5:4b")
        self.assertEqual(siblings[1].model, "llama3.2:3b")
        self.assertEqual(siblings[0].compare_group_id, "cmp_group_1")
        self.assertEqual(siblings[1].compare_telemetry["tps"], 38.0)

        # Branch history must contain ONLY the selected sibling (zero context bleed)
        history_a1 = dag.get_branch_history()
        self.assertEqual(len(history_a1), 2)
        self.assertIn("avoids the GIL", history_a1[1]["content"])
        self.assertNotIn("ProcessPoolExecutor", history_a1[1]["content"])

        # Switch to sibling a2 -> history switches cleanly to a2 only
        dag.switch_to_turn(a2.turn_id)
        history_a2 = dag.get_branch_history()
        self.assertEqual(len(history_a2), 2)
        self.assertIn("ProcessPoolExecutor", history_a2[1]["content"])
        self.assertNotIn("avoids the GIL", history_a2[1]["content"])

        # Tree snapshots omit the turns map by default; opt in when checking
        # sibling metadata and keep the compact default as a negative control.
        self.assertNotIn("turns", dag.serialize_tree_response())
        tree = dag.serialize_tree_response(include_turns=True)
        self.assertEqual(tree["turns"][a1.turn_id]["model"], "qwen3.5:4b")
        self.assertEqual(tree["turns"][a2.turn_id]["compare_group_id"], "cmp_group_1")

    def test_compare_metadata_roundtrips_json_and_wal(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            sid = "cmp_roundtrip_test"
            dag = conversation_dag.ConversationDAG(session_id=sid)
            branch = dag.spawn_branch("Roundtrip")
            u1 = dag.append_turn(
                branch.topic_id,
                "user",
                "Compare two sorting algorithms.",
                compare_group_id="cmp_rt_1",
            )
            a1 = dag.append_turn(
                branch.topic_id,
                "assistant",
                "Timsort is stable and O(n log n).",
                parent_turn_id=u1.turn_id,
                model="qwen3.5:4b",
                compare_group_id="cmp_rt_1",
                compare_telemetry={"ttft_ms": 110, "tps": 50.0, "tokens": 30},
                select_as_active=True,
            )
            dag.save(base)

            # Append second compare sibling via WAL delta
            a2 = dag.append_turn(
                branch.topic_id,
                "assistant",
                "Quicksort is in-place with O(n log n) average time.",
                parent_turn_id=u1.turn_id,
                model="llama3.2:3b",
                compare_group_id="cmp_rt_1",
                compare_telemetry={"ttft_ms": 160, "tps": 44.2, "tokens": 41},
                select_as_active=False,
            )
            dag.append_wal_delta(base)

            reloaded, _flat, _meta, _entries, _bytes = (
                conversation_dag.ConversationDAG.load_with_wal_metadata(base, sid)
            )
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded.turns[a1.turn_id].model, "qwen3.5:4b")
            self.assertEqual(reloaded.turns[a1.turn_id].compare_group_id, "cmp_rt_1")
            self.assertEqual(reloaded.turns[a2.turn_id].model, "llama3.2:3b")
            self.assertEqual(reloaded.turns[a2.turn_id].compare_telemetry["tokens"], 41)

    def test_compare_sibling_secret_screening_negative_control(self) -> None:
        """Negative control: secret-bearing compare output is blocked before DAG persistence."""
        secret = _fake_secret_token()
        with self.assertRaises(ValueError):
            conversation_dag._sanitize_text_for_dag(f"Leaked token: {secret}")

        dag = conversation_dag.ConversationDAG(session_id="cmp_secret_neg")
        branch = dag.spawn_branch("Secret Check")
        u1 = dag.append_turn(branch.topic_id, "user", "Check secret handling")
        with self.assertRaises(ValueError):
            dag.append_turn(
                branch.topic_id,
                "assistant",
                f"Here is a secret {secret}",
                parent_turn_id=u1.turn_id,
                model="qwen3.5:4b",
                compare_group_id="cmp_neg",
            )


class TestModelCouncilSynthesizeExisting(unittest.TestCase):
    """Tests for ModelCouncilRunner.synthesize_existing without regenerating base models."""

    def test_synthesize_existing_reuses_stored_responses_without_model_generation(
        self,
    ) -> None:
        runner = council.ModelCouncilRunner()
        responses = {
            "qwen3.5:4b": "Use a partial composite index on orders(tenant_id, created_at) WHERE status = 'pending'.",
            "llama3.2:3b": "Create a composite index on (tenant_id, created_at) and filter status = 'pending' to cut index size.",
        }
        with mock.patch.object(
            runner,
            "run",
            side_effect=AssertionError("Base model generator must not be called"),
        ):
            result = runner.synthesize_existing(
                "How should we index pending orders?",
                responses,
            )

        self.assertEqual(len(result.individual_responses), 2)
        self.assertIn("Model Council", result.formatted_markdown)
        self.assertTrue(bool(result.synthesis.strip()))

    def test_synthesize_existing_rejects_fewer_than_two_responses(self) -> None:
        """Negative control: synthesize_existing raises ValueError when < 2 responses exist."""
        runner = council.ModelCouncilRunner()
        with self.assertRaises(ValueError):
            runner.synthesize_existing(
                "Only one response",
                {"qwen3.5:4b": "Single answer"},
            )


class TestBridgeCompareVramScheduling(unittest.TestCase):
    """Tests for local VRAM-aware sequential queueing vs parallel cloud execution."""

    def test_cloud_only_and_hybrid_models_run_in_parallel(self) -> None:
        self.assertFalse(
            bridge_server._should_queue_local_compare_models(
                ["gpt-4o", "claude-3-7-sonnet"]
            )
        )
        self.assertFalse(
            bridge_server._should_queue_local_compare_models(["qwen3.5:4b", "gpt-4o"])
        )

    def test_local_models_queue_when_vram_insufficient_or_unknown(self) -> None:
        with (
            mock.patch.object(
                bridge_server,
                "_estimate_local_model_vram_gb",
                side_effect=lambda m, _sizes=None: 4.5,
            ),
            mock.patch(
                "research.hardware_deep_probe.probe_gpus",
                return_value={"gpus": [{"vram_free_gb": 6.0, "vram_total_gb": 8.0}]},
            ),
        ):
            # 4.5 + 4.5 + 1.5 headroom = 10.5 GB > 6.0 GB -> queue sequentially
            self.assertTrue(
                bridge_server._should_queue_local_compare_models(
                    ["qwen3.5:4b", "llama3.2:3b"],
                    installed_sizes_gb={},
                )
            )

        with (
            mock.patch.object(
                bridge_server,
                "_estimate_local_model_vram_gb",
                side_effect=lambda m, _sizes=None: 3.0,
            ),
            mock.patch(
                "research.hardware_deep_probe.probe_gpus",
                return_value={"gpus": [{"vram_free_gb": 16.0, "vram_total_gb": 24.0}]},
            ),
        ):
            # 3.0 + 3.0 + 1.5 headroom = 7.5 GB <= 16.0 GB -> run in parallel
            self.assertFalse(
                bridge_server._should_queue_local_compare_models(
                    ["qwen3.5:4b", "llama3.2:3b"],
                    installed_sizes_gb={},
                )
            )

        with (
            mock.patch.object(
                bridge_server,
                "_estimate_local_model_vram_gb",
                side_effect=lambda m, _sizes=None: 3.0,
            ),
            mock.patch(
                "research.hardware_deep_probe.probe_gpus",
                return_value={"gpus": [{"vram_free_gb": None, "vram_total_gb": None}]},
            ),
        ):
            # Unknown free VRAM -> fail-safe sequential queue
            self.assertTrue(
                bridge_server._should_queue_local_compare_models(
                    ["qwen3.5:4b", "llama3.2:3b"],
                    installed_sizes_gb={},
                )
            )


class TestBridgeCompareHttpApi(unittest.TestCase):
    """End-to-end HTTP API tests for multi-model compare submit, stop, branch switch, and council merge."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.sessions_dir = Path(self._tmpdir.name)
        self._orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = self.sessions_dir

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        bridge_server._chat_job_manager.sessions_dir = self._orig_sessions_dir
        self._tmpdir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
    ) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "X-PAI-Token": PAI_BRIDGE_TOKEN,
            "Content-Type": "application/json",
        }
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return err.code, parsed

    def test_compare_submit_negative_controls_and_offline_cloud_gate(self) -> None:
        """Negative controls: reject <2 or >4 models with 400 and offline cloud models with 403."""
        status_one, body_one = self._request(
            "POST",
            "/api/chat/submit",
            {"prompt": "Hello", "models": ["qwen3.5:4b"]},
        )
        self.assertEqual(status_one, 400)
        self.assertIn("2 and 4", body_one.get("error", ""))

        status_five, body_five = self._request(
            "POST",
            "/api/chat/submit",
            {
                "prompt": "Hello",
                "models": ["m1", "m2", "m3", "m4", "m5"],
            },
        )
        self.assertEqual(status_five, 400)
        self.assertIn("2 and 4", body_five.get("error", ""))

        with mock.patch.object(
            bridge_server, "is_internet_enabled", return_value=False
        ):
            status_offline, body_offline = self._request(
                "POST",
                "/api/chat/submit",
                {
                    "prompt": "Hello",
                    "models": ["qwen3.5:4b", "gpt-4o"],
                },
            )
        self.assertEqual(status_offline, 403)
        self.assertIn("Offline", body_offline.get("error", ""))

    def test_compare_submit_persists_siblings_switches_branch_and_merges_with_council(
        self,
    ) -> None:
        def _fake_pipeline(
            _handler_self,
            req: dict,
            task_id: str | None = None,
        ):
            model = req["model"]
            reply = f"Answer from {model}: structured explanation for {req['prompt']}"
            if task_id:
                bridge_server._chat_job_manager.emit_event(
                    task_id, "token", {"token": reply, "phase": "answer"}
                )
            return {
                "success": True,
                "response": reply,
                "thinking": "",
                "inference_telemetry": {
                    "ttft_ms": 120,
                    "tokens_per_sec": 45.0,
                    "completion_tokens": 24,
                    "total_duration_ms": 530,
                },
                "grounding": [],
            }

        with (
            mock.patch.object(
                PAIBridgeHandler,
                "_execute_chat_pipeline_sync",
                autospec=True,
                side_effect=_fake_pipeline,
            ),
            mock.patch.object(
                bridge_server,
                "_should_queue_local_compare_models",
                return_value=False,
            ),
        ):
            status, data = self._request(
                "POST",
                "/api/chat/submit",
                {
                    "prompt": "Compare Rust and Go concurrency.",
                    "session_id": "cmp_http_sess_1",
                    "models": ["qwen3.5:4b", "llama3.2:3b"],
                },
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["compare_group_id"].startswith("cmp_"))
            self.assertEqual(len(data["tasks"]), 2)
            self.assertEqual(data["session_id"], "cmp_http_sess_1")
            user_turn_id = data["user_turn_id"]
            self.assertTrue(bool(user_turn_id))

            # Wait for both background jobs to complete
            deadline = time.time() + 5.0
            while time.time() < deadline:
                statuses = [
                    bridge_server._chat_job_manager.get_job(t["task_id"])["status"]
                    for t in data["tasks"]
                ]
                if all(s == "completed" for s in statuses):
                    break
                time.sleep(0.05)

            for t in data["tasks"]:
                job = bridge_server._chat_job_manager.get_job(t["task_id"])
                self.assertEqual(job["status"], "completed", job)

        # Verify DAG has 1 shared user turn + 2 sibling assistant turns with model metadata
        dag = conversation_dag.ConversationDAG.load(
            self.sessions_dir, "cmp_http_sess_1"
        )
        self.assertIsNotNone(dag)
        siblings = [
            t
            for t in dag.turns.values()
            if t.parent_turn_id == user_turn_id and t.role == "assistant"
        ]
        self.assertEqual(len(siblings), 2)
        sibling_models = {s.model for s in siblings}
        self.assertEqual(sibling_models, {"qwen3.5:4b", "llama3.2:3b"})

        # Switch active branch to the second sibling via HTTP API
        second_sibling = next(s for s in siblings if s.model == "llama3.2:3b")
        sw_status, sw_data = self._request(
            "POST",
            "/api/sessions/cmp_http_sess_1/branches/switch",
            {"turn_id": second_sibling.turn_id},
        )
        self.assertEqual(sw_status, 200, sw_data)
        reloaded_after_switch = conversation_dag.ConversationDAG.load(
            self.sessions_dir, "cmp_http_sess_1"
        )
        active_hist = reloaded_after_switch.get_branch_history()
        self.assertEqual(len(active_hist), 2)
        self.assertIn("Answer from llama3.2:3b", active_hist[1]["content"])
        self.assertNotIn("Answer from qwen3.5:4b", active_hist[1]["content"])

        # Merge stored siblings with Council without regenerating base models
        with (
            mock.patch.object(
                PAIBridgeHandler,
                "_execute_chat_pipeline_sync",
                side_effect=AssertionError("Must not re-run base chat pipeline"),
            ),
            mock.patch.object(
                council.ModelCouncilRunner,
                "run",
                side_effect=AssertionError("Must not call base model generator"),
            ),
        ):
            merge_status, merge_data = self._request(
                "POST",
                "/api/chat/compare/merge",
                {
                    "session_id": "cmp_http_sess_1",
                    "user_turn_id": user_turn_id,
                    "compare_group_id": data["compare_group_id"],
                    "persist": True,
                },
            )
        self.assertEqual(merge_status, 200, merge_data)
        self.assertTrue(merge_data.get("success"))
        council_res = merge_data.get("council_result") or {}
        self.assertEqual(len(council_res.get("models") or []), 2)
        self.assertIn("Model Council", council_res.get("formatted_markdown", ""))
        self.assertTrue(bool(merge_data.get("merged_turn_id")))

        # Negative control: merge with fewer than 2 responses returns 400
        bad_merge_status, bad_merge_data = self._request(
            "POST",
            "/api/chat/compare/merge",
            {
                "prompt": "Incomplete compare",
                "responses": [{"model": "qwen3.5:4b", "response": "Only one"}],
            },
        )
        self.assertEqual(bad_merge_status, 400)
        self.assertIn("At least 2", bad_merge_data.get("error", ""))

    def test_independent_column_stop_leaves_sibling_intact(self) -> None:
        started_models: list[str] = []
        release_event = threading.Event()

        def _slow_pipeline(
            _handler_self,
            req: dict,
            task_id: str | None = None,
        ):
            model = req["model"]
            started_models.append(model)
            deadline = time.time() + 4.0
            while not release_event.is_set() and time.time() < deadline:
                if task_id and bridge_server._chat_job_manager.is_job_aborted(task_id):
                    return {"success": False, "error": "Aborted"}
                time.sleep(0.02)
            return {
                "success": True,
                "response": f"Completed from {model}",
                "thinking": "",
                "inference_telemetry": {"ttft_ms": 90, "tokens_per_sec": 30.0},
            }

        with (
            mock.patch.object(
                PAIBridgeHandler,
                "_execute_chat_pipeline_sync",
                autospec=True,
                side_effect=_slow_pipeline,
            ),
            mock.patch.object(
                bridge_server,
                "_should_queue_local_compare_models",
                return_value=False,
            ),
        ):
            status, data = self._request(
                "POST",
                "/api/chat/submit",
                {
                    "prompt": "Long running compare",
                    "session_id": "cmp_stop_sess",
                    "models": ["qwen3.5:4b", "llama3.2:3b"],
                },
            )
            self.assertEqual(status, 200, data)
            task_a = data["tasks"][0]["task_id"]
            task_b = data["tasks"][1]["task_id"]

            # Wait briefly for both workers to start
            t0 = time.time()
            while len(started_models) < 2 and time.time() - t0 < 2.0:
                time.sleep(0.02)

            # Cancel only task_a
            stop_status, _ = self._request(
                "POST", "/api/chat/stop", {"task_id": task_a}
            )
            self.assertEqual(stop_status, 200)
            release_event.set()

            deadline = time.time() + 4.0
            while time.time() < deadline:
                ja = bridge_server._chat_job_manager.get_job(task_a)["status"]
                jb = bridge_server._chat_job_manager.get_job(task_b)["status"]
                if ja in ("aborted", "error", "completed") and jb in (
                    "aborted",
                    "error",
                    "completed",
                ):
                    break
                time.sleep(0.03)

            self.assertEqual(
                bridge_server._chat_job_manager.get_job(task_a)["status"], "aborted"
            )
            self.assertEqual(
                bridge_server._chat_job_manager.get_job(task_b)["status"], "completed"
            )

    def test_compare_worker_and_cancel_job_race_persists_single_assistant_turn(
        self,
    ) -> None:
        """Race between finishing _compare_worker and cancel_job persists at most 1 assistant turn per job."""
        qwen_ready = threading.Event()
        qwen_release = threading.Event()
        past_abort_check = threading.Event()
        cancel_done = threading.Event()
        qwen_pipeline_done = threading.Event()
        task_qwen_holder: list[str] = []

        orig_is_aborted = bridge_server._chat_job_manager.is_job_aborted

        def _racy_is_job_aborted(task_id: str) -> bool:
            if (
                task_qwen_holder
                and task_id == task_qwen_holder[0]
                and qwen_pipeline_done.is_set()
                and not past_abort_check.is_set()
            ):
                # Simulate the worker passing is_job_aborted() just before cancel_job() runs.
                past_abort_check.set()
                cancel_done.wait(timeout=5.0)
                return False
            return orig_is_aborted(task_id)

        def _pipeline(
            _handler_self,
            req: dict,
            task_id: str | None = None,
        ):
            model = req["model"]
            if model == "qwen3.5:4b":
                if task_id:
                    bridge_server._chat_job_manager.emit_event(
                        task_id, "token", {"delta": "Partial streamed qwen reply"}
                    )
                qwen_ready.set()
                qwen_release.wait(timeout=5.0)
                qwen_pipeline_done.set()
                return {
                    "success": True,
                    "response": "Full completed qwen reply",
                    "thinking": "",
                    "inference_telemetry": {"ttft_ms": 80, "tokens_per_sec": 40.0},
                }
            return {
                "success": True,
                "response": "Full completed llama reply",
                "thinking": "",
                "inference_telemetry": {"ttft_ms": 95, "tokens_per_sec": 35.0},
            }

        with (
            mock.patch.object(
                PAIBridgeHandler,
                "_execute_chat_pipeline_sync",
                autospec=True,
                side_effect=_pipeline,
            ),
            mock.patch.object(
                bridge_server,
                "_should_queue_local_compare_models",
                return_value=False,
            ),
            mock.patch.object(
                bridge_server._chat_job_manager,
                "is_job_aborted",
                side_effect=_racy_is_job_aborted,
            ),
        ):
            status, data = self._request(
                "POST",
                "/api/chat/submit",
                {
                    "prompt": "Race compare persistence test",
                    "session_id": "cmp_race_sess",
                    "models": ["qwen3.5:4b", "llama3.2:3b"],
                },
            )
            self.assertEqual(status, 200, data)
            task_qwen = next(
                t["task_id"] for t in data["tasks"] if t["model"] == "qwen3.5:4b"
            )
            task_llama = next(
                t["task_id"] for t in data["tasks"] if t["model"] == "llama3.2:3b"
            )
            user_turn_id = data["user_turn_id"]
            task_qwen_holder.append(task_qwen)

            self.assertTrue(qwen_ready.wait(timeout=5.0))
            qwen_release.set()
            self.assertTrue(past_abort_check.wait(timeout=5.0))

            stop_status, stop_body = self._request(
                "POST", "/api/chat/stop", {"task_id": task_qwen}
            )
            self.assertEqual(stop_status, 200, stop_body)
            self.assertTrue(stop_body.get("aborted"))
            cancel_done.set()

            deadline = time.time() + 5.0
            while time.time() < deadline:
                jq = bridge_server._chat_job_manager.get_job(task_qwen)["status"]
                jl = bridge_server._chat_job_manager.get_job(task_llama)["status"]
                if jq == "aborted" and jl == "completed":
                    break
                time.sleep(0.02)

            self.assertEqual(
                bridge_server._chat_job_manager.get_job(task_qwen)["status"], "aborted"
            )
            self.assertEqual(
                bridge_server._chat_job_manager.get_job(task_llama)["status"],
                "completed",
            )
            with bridge_server._chat_job_manager.lock:
                qwen_events = [
                    ev["type"]
                    for ev in bridge_server._chat_job_manager.jobs[task_qwen]["events"]
                ]
            self.assertIn("aborted", qwen_events)
            self.assertNotIn("done", qwen_events)

        dag = conversation_dag.ConversationDAG.load(self.sessions_dir, "cmp_race_sess")
        self.assertIsNotNone(dag)
        user_turns = [t for t in dag.turns.values() if t.role == "user"]
        asst_turns = [t for t in dag.turns.values() if t.role == "assistant"]
        self.assertEqual(len(user_turns), 1)
        self.assertEqual(user_turns[0].turn_id, user_turn_id)
        self.assertEqual(len(asst_turns), 2)
        self.assertTrue(all(t.parent_turn_id == user_turn_id for t in asst_turns))
        qwen_turns = [t for t in asst_turns if t.model == "qwen3.5:4b"]
        self.assertEqual(len(qwen_turns), 1)
        self.assertEqual(qwen_turns[0].content, "Partial streamed qwen reply")


class TestCompareCancelJobPersistence(unittest.TestCase):
    """Unit tests for ChatJobManager.cancel_job compare sibling routing and persistence locking."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.sessions_dir = Path(self._tmpdir.name)
        self.mgr = bridge_server.ChatJobManager()
        self.mgr.sessions_dir = self.sessions_dir

    def tearDown(self) -> None:
        self.mgr.executor.shutdown(wait=False, cancel_futures=True)
        self._tmpdir.cleanup()

    def test_cancel_compare_job_with_partial_text_attaches_sibling_under_shared_user_turn(
        self,
    ) -> None:
        sid = "cmp_cancel_partial"
        group_id = "cmp_group_cancel_1"
        user_rec = {
            "role": "user",
            "text": "Explain Raft leader election.",
            "timestamp": "10:00 AM",
            "compare_group_id": group_id,
        }
        u_meta = self.mgr.save_compare_user_turn(
            sid, user_rec, compare_group_id=group_id
        )
        shared_uid = u_meta["user_turn_id"]

        self.mgr.register_job(
            "chat_cmp_1",
            sid,
            user_rec["text"],
            "qwen3.5:4b",
            user_rec,
            compare_group_id=group_id,
            shared_user_turn_id=shared_uid,
        )
        self.mgr.register_job(
            "chat_cmp_2",
            sid,
            user_rec["text"],
            "llama3.2:3b",
            user_rec,
            compare_group_id=group_id,
            shared_user_turn_id=shared_uid,
        )
        self.mgr.emit_event("chat_cmp_1", "token", {"delta": "Raft uses terms..."})
        self.mgr.emit_event("chat_cmp_2", "token", {"delta": "Followers timeout..."})

        self.assertTrue(self.mgr.cancel_job("chat_cmp_1"))
        self.assertFalse(self.mgr.claim_turn_persistence("chat_cmp_1"))

        dag_after_first = conversation_dag.ConversationDAG.load(self.sessions_dir, sid)
        self.assertIsNotNone(dag_after_first)
        user_turns = [t for t in dag_after_first.turns.values() if t.role == "user"]
        asst_turns = [
            t for t in dag_after_first.turns.values() if t.role == "assistant"
        ]
        self.assertEqual(len(user_turns), 1)
        self.assertEqual(user_turns[0].turn_id, shared_uid)
        self.assertEqual(len(asst_turns), 1)
        first_asst = asst_turns[0]
        self.assertEqual(first_asst.parent_turn_id, shared_uid)
        self.assertEqual(first_asst.compare_group_id, group_id)
        self.assertEqual(first_asst.model, "qwen3.5:4b")
        self.assertEqual(first_asst.content, "Raft uses terms...")
        self.assertEqual(
            [t.turn_id for t in dag_after_first.get_active_path()],
            [shared_uid, first_asst.turn_id],
        )

        # Cancel second sibling: attaches under the same shared user turn without hijacking active path
        self.assertTrue(self.mgr.cancel_job("chat_cmp_2"))
        dag_after_second = conversation_dag.ConversationDAG.load(self.sessions_dir, sid)
        self.assertIsNotNone(dag_after_second)
        user_turns_2 = [t for t in dag_after_second.turns.values() if t.role == "user"]
        asst_turns_2 = [
            t for t in dag_after_second.turns.values() if t.role == "assistant"
        ]
        self.assertEqual(len(user_turns_2), 1)
        self.assertEqual(len(asst_turns_2), 2)
        self.assertTrue(all(t.parent_turn_id == shared_uid for t in asst_turns_2))
        self.assertEqual(
            [t.turn_id for t in dag_after_second.get_active_path()],
            [shared_uid, first_asst.turn_id],
        )

    def test_cancel_thinking_only_compare_job_does_not_duplicate_user_turn(
        self,
    ) -> None:
        sid = "cmp_cancel_think_only"
        group_id = "cmp_group_think"
        user_rec = {
            "role": "user",
            "text": "Derive the closed form.",
            "timestamp": "10:01 AM",
            "compare_group_id": group_id,
        }
        u_meta = self.mgr.save_compare_user_turn(
            sid, user_rec, compare_group_id=group_id
        )
        shared_uid = u_meta["user_turn_id"]

        self.mgr.register_job(
            "chat_cmp_think",
            sid,
            user_rec["text"],
            "qwen3.5:4b",
            user_rec,
            compare_group_id=group_id,
            shared_user_turn_id=shared_uid,
        )
        self.mgr.emit_event(
            "chat_cmp_think", "think", {"delta": "Let me think through step 1..."}
        )

        self.assertTrue(self.mgr.cancel_job("chat_cmp_think"))

        dag = conversation_dag.ConversationDAG.load(self.sessions_dir, sid)
        self.assertIsNotNone(dag)
        user_turns = [t for t in dag.turns.values() if t.role == "user"]
        asst_turns = [t for t in dag.turns.values() if t.role == "assistant"]
        self.assertEqual(len(user_turns), 1)
        self.assertEqual(user_turns[0].turn_id, shared_uid)
        self.assertEqual(len(asst_turns), 0)

    def test_cancel_compare_job_with_missing_shared_user_turn_writes_no_orphan(
        self,
    ) -> None:
        sid = "cmp_cancel_missing_parent"
        self.mgr.register_job(
            "chat_cmp_orphan",
            sid,
            "Prompt whose parent turn is missing",
            "qwen3.5:4b",
            compare_group_id="cmp_group_missing",
            shared_user_turn_id="turn_does_not_exist",
        )
        self.mgr.emit_event("chat_cmp_orphan", "token", {"delta": "Partial output"})

        self.assertTrue(self.mgr.cancel_job("chat_cmp_orphan"))

        dag = conversation_dag.ConversationDAG.load(self.sessions_dir, sid)
        if dag is not None:
            self.assertEqual(len(dag.turns), 0)

    def test_claim_turn_persistence_blocks_late_cancel_job(self) -> None:
        sid = "cmp_worker_claims_first"
        group_id = "cmp_group_claim"
        user_rec = {
            "role": "user",
            "text": "Test worker winning claim",
            "timestamp": "10:02 AM",
            "compare_group_id": group_id,
        }
        u_meta = self.mgr.save_compare_user_turn(
            sid, user_rec, compare_group_id=group_id
        )
        shared_uid = u_meta["user_turn_id"]

        self.mgr.register_job(
            "chat_cmp_claim",
            sid,
            user_rec["text"],
            "qwen3.5:4b",
            user_rec,
            compare_group_id=group_id,
            shared_user_turn_id=shared_uid,
        )
        self.mgr.emit_event("chat_cmp_claim", "token", {"delta": "Partial text"})

        self.assertTrue(self.mgr.claim_turn_persistence("chat_cmp_claim"))
        self.assertFalse(self.mgr.cancel_job("chat_cmp_claim"))

        dag = conversation_dag.ConversationDAG.load(self.sessions_dir, sid)
        self.assertIsNotNone(dag)
        self.assertEqual(len([t for t in dag.turns.values() if t.role == "user"]), 1)
        self.assertEqual(
            len([t for t in dag.turns.values() if t.role == "assistant"]), 0
        )

    def test_single_model_cancel_unchanged_uses_save_turn_to_session_disk(
        self,
    ) -> None:
        sid = "single_cancel_sess"
        self.mgr.register_job(
            "chat_single_1",
            sid,
            "Explain Python descriptors.",
            "qwen3.5:4b",
        )
        self.mgr.emit_event(
            "chat_single_1", "token", {"delta": "Descriptors implement __get__"}
        )

        self.assertTrue(self.mgr.cancel_job("chat_single_1"))

        dag = conversation_dag.ConversationDAG.load(self.sessions_dir, sid)
        self.assertIsNotNone(dag)
        user_turns = [t for t in dag.turns.values() if t.role == "user"]
        asst_turns = [t for t in dag.turns.values() if t.role == "assistant"]
        self.assertEqual(len(user_turns), 1)
        self.assertEqual(len(asst_turns), 1)
        self.assertEqual(asst_turns[0].parent_turn_id, user_turns[0].turn_id)
        self.assertEqual(asst_turns[0].content, "Descriptors implement __get__")

    def test_ephemeral_compare_cancel_skips_disk_persistence(self) -> None:
        sid = "cmp_ephemeral_cancel"
        self.mgr.register_job(
            "chat_cmp_eph",
            sid,
            "Temporary compare prompt",
            "qwen3.5:4b",
            compare_group_id="cmp_group_eph",
            shared_user_turn_id="tmp_turn_eph_1",
            ephemeral=True,
        )
        self.mgr.emit_event("chat_cmp_eph", "token", {"delta": "Ephemeral partial"})

        self.assertTrue(self.mgr.cancel_job("chat_cmp_eph"))
        self.assertEqual(list(self.sessions_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
