"""Parity tests for shared chat turn persistence and DAG enrichment in desktop/bridge_server.py."""

from __future__ import annotations

import copy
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
from typing import Any, Dict, List, Optional, Tuple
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

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402

EXPECTED_ASSISTANT_KEYS = frozenset(
    {
        "role",
        "text",
        "thinking",
        "grounding",
        "factcheck",
        "applied_skills",
        "summoned_agents",
        "learned_skill",
        "workflow_worthy",
        "topic_id",
        "workspace_attached",
        "model",
        "openui_profile",
        "inference_telemetry",
        "context_telemetry",
        "structured_output",
        "response_format",
        "timestamp",
    }
)


def _make_rich_pipeline_result(**overrides: Any) -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "success": True,
        "response": "Use a partial composite index on pending orders.",
        "thinking": "Evaluating selectivity and write amplification.",
        "grounding": [
            {"title": "PostgreSQL Docs", "url": "https://www.postgresql.org/docs/"}
        ],
        "factcheck": {
            "claims": [],
            "report": "verified",
            "score": 0.95,
            "fidelity": 95,
        },
        "applied_skills": ["sql-tuning"],
        "summoned_agents": [{"slug": "backend-architect", "name": "Backend Architect"}],
        "learned_skill": {"name": "partial-index-pattern", "status": "candidate"},
        "workflow_worthy": True,
        "topic_routing": {
            "decision": "same_topic",
            "topic_id": "topic_routed_01",
            "attach_workspace": True,
            "branches": [],
        },
        "model": "qwen2.5-coder:7b",
        "openui_profile": "compact",
        "inference_telemetry": {
            "tokens_per_sec": 42.5,
            "ttft_ms": 310,
            "completion_tokens": 128,
        },
        "context_telemetry": {"used_tokens": 2048, "num_ctx": 8192, "fill_pct": 25.0},
        "structured_output": True,
        "response_format": {"type": "json_object"},
    }
    res.update(overrides)
    return res


class TestChatTurnPersistenceParity(unittest.TestCase):
    """Verify /api/chat and /api/chat/submit persist identical 14-key records and DAG metadata."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = Path(cls._tmp.name)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        bridge_server._chat_job_manager.sessions_dir = cls._orig_sessions_dir
        cls._tmp.cleanup()

    def _post_json(self, path: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        headers = {
            "Content-Type": "application/json",
            "X-PAI-Token": PAI_BRIDGE_TOKEN,
        }
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _wait_for_job_terminal(
        self, task_id: str, timeout: float = 5.0
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = bridge_server._chat_job_manager.get_job(task_id)
            if job and job.get("status") in ("completed", "error", "aborted"):
                return job
            time.sleep(0.02)
        self.fail(f"Timed out waiting for chat job {task_id} to reach terminal state")

    def test_chat_and_chat_submit_persist_identical_14_key_assistant_rec_and_dag_meta(
        self,
    ) -> None:
        captured: List[Tuple[str, Dict[str, Any], Dict[str, Any], Dict[str, Any]]] = []
        real_save = bridge_server._chat_job_manager.save_turn_to_session_disk

        def spy_save(
            session_id: str,
            user_record: Dict[str, Any],
            assistant_record: Dict[str, Any],
            *,
            parent_turn_id: Any = bridge_server._DAG_UNSET,
            topic_id: str = "",
            regenerate: bool = False,
        ) -> Dict[str, Any]:
            captured.append(
                (
                    session_id,
                    copy.deepcopy(user_record),
                    copy.deepcopy(assistant_record),
                    {
                        "parent_turn_id": parent_turn_id,
                        "topic_id": topic_id,
                        "regenerate": regenerate,
                    },
                )
            )
            return real_save(
                session_id,
                user_record,
                assistant_record,
                parent_turn_id=parent_turn_id,
                topic_id=topic_id,
                regenerate=regenerate,
            )

        def fake_pipeline(
            self_handler: PAIBridgeHandler,
            body: Dict[str, Any],
            task_id: Optional[str] = None,
        ) -> Dict[str, Any]:
            return _make_rich_pipeline_result()

        with (
            mock.patch.object(
                PAIBridgeHandler, "_execute_chat_pipeline_sync", new=fake_pipeline
            ),
            mock.patch.object(
                bridge_server._chat_job_manager,
                "save_turn_to_session_disk",
                side_effect=spy_save,
            ),
            mock.patch.object(bridge_server.time, "strftime", return_value="10:15 AM"),
        ):
            status_sync, res_sync = self._post_json(
                "/api/chat",
                {
                    "session_id": "parity_sync_sess",
                    "prompt": "How to optimize pending orders query?",
                },
            )
            self.assertEqual(status_sync, 200)
            self.assertTrue(res_sync["success"])

            status_submit, submit_ack = self._post_json(
                "/api/chat/submit",
                {
                    "session_id": "parity_submit_sess",
                    "prompt": "How to optimize pending orders query?",
                },
            )
            self.assertEqual(status_submit, 200)
            self.assertTrue(submit_ack["success"])
            job = self._wait_for_job_terminal(submit_ack["task_id"])
            self.assertEqual(job["status"], "completed")
            res_submit = job["result"]

        self.assertEqual(len(captured), 2)
        sync_sid, sync_user, sync_asst, sync_kwargs = captured[0]
        submit_sid, submit_user, submit_asst, submit_kwargs = captured[1]

        self.assertEqual(sync_sid, "parity_sync_sess")
        self.assertEqual(submit_sid, "parity_submit_sess")
        self.assertEqual(sync_user, submit_user)

        self.assertEqual(len(sync_asst), len(EXPECTED_ASSISTANT_KEYS))
        self.assertEqual(set(sync_asst.keys()), EXPECTED_ASSISTANT_KEYS)
        self.assertEqual(sync_asst, submit_asst)

        self.assertIs(sync_kwargs["parent_turn_id"], bridge_server._DAG_UNSET)
        self.assertIs(submit_kwargs["parent_turn_id"], bridge_server._DAG_UNSET)
        self.assertEqual(sync_kwargs["topic_id"], "topic_routed_01")
        self.assertEqual(submit_kwargs["topic_id"], "topic_routed_01")
        self.assertFalse(sync_kwargs["regenerate"])
        self.assertFalse(submit_kwargs["regenerate"])

        # Verify DAG metadata enrichment on both responses
        for payload in (res_sync, res_submit):
            self.assertTrue(payload.get("user_turn_id"))
            self.assertTrue(payload.get("assistant_turn_id"))
            self.assertEqual(payload.get("user_sibling_count"), 1)
            self.assertEqual(payload.get("assistant_sibling_count"), 1)
            self.assertIsInstance(payload.get("dag_active_path"), list)
            self.assertEqual(len(payload["dag_active_path"]), 2)
            self.assertIsInstance(payload.get("topic_routing"), dict)
            self.assertTrue(payload["topic_routing"].get("topic_id"))
            self.assertIsInstance(payload["topic_routing"].get("branches"), list)
            self.assertEqual(len(payload["topic_routing"]["branches"]), 1)

    def test_empty_session_id_skipped_in_chat_but_generated_in_chat_submit(
        self,
    ) -> None:
        def fake_pipeline(
            self_handler: PAIBridgeHandler,
            body: Dict[str, Any],
            task_id: Optional[str] = None,
        ) -> Dict[str, Any]:
            return _make_rich_pipeline_result()

        with (
            mock.patch.object(
                PAIBridgeHandler, "_execute_chat_pipeline_sync", new=fake_pipeline
            ),
            mock.patch.object(
                bridge_server._chat_job_manager,
                "save_turn_to_session_disk",
                return_value={},
            ) as mock_save,
        ):
            status_sync, res_sync = self._post_json(
                "/api/chat",
                {"session_id": "   ", "prompt": "Ephemeral prompt"},
            )
            self.assertEqual(status_sync, 200)
            self.assertTrue(res_sync["success"])
            mock_save.assert_not_called()

            status_submit, submit_ack = self._post_json(
                "/api/chat/submit",
                {"prompt": "Submitted without session_id"},
            )
            self.assertEqual(status_submit, 200)
            self.assertTrue(submit_ack["session_id"].startswith("session_"))
            job = self._wait_for_job_terminal(submit_ack["task_id"])
            self.assertEqual(job["status"], "completed")
            mock_save.assert_called_once()
            self.assertEqual(mock_save.call_args.args[0], submit_ack["session_id"])

    def test_fallback_model_compatibility_when_res_omits_model(self) -> None:
        captured_models: List[str] = []

        def spy_save(
            session_id: str,
            user_record: Dict[str, Any],
            assistant_record: Dict[str, Any],
            **kwargs: Any,
        ) -> Dict[str, Any]:
            captured_models.append(assistant_record["model"])
            return {}

        def fake_pipeline_no_model(
            self_handler: PAIBridgeHandler,
            body: Dict[str, Any],
            task_id: Optional[str] = None,
        ) -> Dict[str, Any]:
            res = _make_rich_pipeline_result()
            res.pop("model", None)
            return res

        with (
            mock.patch.object(
                PAIBridgeHandler,
                "_execute_chat_pipeline_sync",
                new=fake_pipeline_no_model,
            ),
            mock.patch.object(
                bridge_server._chat_job_manager,
                "save_turn_to_session_disk",
                side_effect=spy_save,
            ),
        ):
            status_sync, _ = self._post_json(
                "/api/chat",
                {
                    "session_id": "model_sync_sess",
                    "prompt": "Hello",
                    "model": "requested-model:7b",
                },
            )
            self.assertEqual(status_sync, 200)

            status_submit, submit_ack = self._post_json(
                "/api/chat/submit",
                {
                    "session_id": "model_submit_sess",
                    "prompt": "Hello",
                    "model": "requested-model:7b",
                },
            )
            self.assertEqual(status_submit, 200)
            job = self._wait_for_job_terminal(submit_ack["task_id"])
            self.assertEqual(job["status"], "completed")

        # _handle_chat uses default fallback_model="", _handle_chat_submit passes fallback_model=model
        self.assertEqual(captured_models, ["", "requested-model:7b"])

    def test_body_topic_id_override_explicit_parent_turn_id_and_missing_topic_routing(
        self,
    ) -> None:
        fake_dag_meta = {
            "topic_id": "body_topic_override",
            "user_turn_id": "turn_u_1",
            "assistant_turn_id": "turn_a_1",
            "user_sibling_count": 2,
            "assistant_sibling_count": 3,
            "active_path": [{"turn_id": "turn_u_1"}, {"turn_id": "turn_a_1"}],
            "branches": [{"topic_id": "body_topic_override"}],
        }
        res: Dict[str, Any] = {
            "success": True,
            "response": "Answer",
            "thinking": "Thoughts",
            "topic_routing": None,
        }
        body: Dict[str, Any] = {
            "topic_id": "body_topic_override",
            "parent_turn_id": None,
            "regenerate": True,
        }
        user_rec = {"role": "user", "text": "Prompt", "timestamp": "10:15 AM"}

        with mock.patch.object(
            bridge_server._chat_job_manager,
            "save_turn_to_session_disk",
            return_value=fake_dag_meta,
        ) as mock_save:
            dag_meta = bridge_server._persist_chat_turn_and_enrich(
                "direct_helper_sess",
                body,
                res,
                user_rec,
                fallback_model="fallback-model:3b",
            )

        self.assertEqual(dag_meta, fake_dag_meta)
        mock_save.assert_called_once()
        saved_asst = mock_save.call_args.args[2]
        self.assertEqual(set(saved_asst.keys()), EXPECTED_ASSISTANT_KEYS)
        self.assertEqual(saved_asst["topic_id"], "body_topic_override")
        self.assertEqual(saved_asst["model"], "fallback-model:3b")
        self.assertEqual(saved_asst["openui_profile"], "off")
        self.assertFalse(saved_asst["structured_output"])
        self.assertIsNone(saved_asst["response_format"])
        self.assertIsNone(mock_save.call_args.kwargs["parent_turn_id"])
        self.assertEqual(mock_save.call_args.kwargs["topic_id"], "body_topic_override")
        self.assertTrue(mock_save.call_args.kwargs["regenerate"])

        self.assertEqual(res["user_turn_id"], "turn_u_1")
        self.assertEqual(res["assistant_turn_id"], "turn_a_1")
        self.assertEqual(res["user_sibling_count"], 2)
        self.assertEqual(res["assistant_sibling_count"], 3)
        self.assertEqual(res["dag_active_path"], fake_dag_meta["active_path"])
        self.assertEqual(
            res["topic_routing"],
            {
                "decision": "same_topic",
                "topic_id": "body_topic_override",
                "branches": [{"topic_id": "body_topic_override"}],
            },
        )

    def test_failed_pipeline_does_not_persist_on_either_endpoint(self) -> None:
        def fake_failed_pipeline(
            self_handler: PAIBridgeHandler,
            body: Dict[str, Any],
            task_id: Optional[str] = None,
        ) -> Dict[str, Any]:
            return {"success": False, "error": "Simulated pipeline failure"}

        with (
            mock.patch.object(
                PAIBridgeHandler,
                "_execute_chat_pipeline_sync",
                new=fake_failed_pipeline,
            ),
            mock.patch.object(
                bridge_server._chat_job_manager, "save_turn_to_session_disk"
            ) as mock_save,
        ):
            status_sync, res_sync = self._post_json(
                "/api/chat",
                {"session_id": "fail_sync_sess", "prompt": "Will fail"},
            )
            self.assertEqual(status_sync, 400)
            self.assertFalse(res_sync["success"])

            status_submit, submit_ack = self._post_json(
                "/api/chat/submit",
                {"session_id": "fail_submit_sess", "prompt": "Will fail"},
            )
            self.assertEqual(status_submit, 200)
            job = self._wait_for_job_terminal(submit_ack["task_id"])
            self.assertEqual(job["status"], "error")
            mock_save.assert_not_called()


class TestArchiveReloadsCancelledPartialTurns(unittest.TestCase):
    """Verify archiving active sessions reloads flat snapshots after job cancellation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.manager = bridge_server.ChatJobManager()
        self.manager.sessions_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self.manager.shutdown()
        self._tmp.cleanup()

    def _seed_session_turn(
        self,
        session_id: str,
        prompt: str = "Initial question",
        response: str = "Initial answer",
    ) -> None:
        self.manager.save_turn_to_session_disk(
            session_id,
            {"role": "user", "text": prompt, "timestamp": "10:00 AM"},
            {
                "role": "assistant",
                "text": response,
                "thinking": "",
                "model": "qwen2.5-coder:7b",
                "timestamp": "10:01 AM",
            },
        )

    def test_archive_active_session_with_partial_text_preserves_cancelled_turn_and_matches_dag(
        self,
    ) -> None:
        sid = "archive_active_partial_text"
        self._seed_session_turn(sid)

        self.manager.register_job(
            "task_partial_text",
            sid,
            "Follow-up streaming prompt",
            "qwen2.5-coder:7b",
        )
        self.manager.update_job(
            "task_partial_text",
            partial_text="Partial streamed answer before archive",
            partial_thinking="Streamed reasoning trace",
        )

        res = self.manager.set_session_archived(
            sid, archived=True, now_iso="2026-06-01T12:00:00Z"
        )
        self.assertIsNotNone(res)
        assert res is not None
        updated, cancelled_jobs = res

        self.assertEqual(cancelled_jobs, 1)
        self.assertTrue(updated["archived"])
        self.assertEqual(updated["archivedAt"], "2026-06-01T12:00:00Z")

        # Returned payload retains both the initial turn and the cancelled partial turn
        returned_messages = updated.get("messages", [])
        self.assertEqual(len(returned_messages), 4)
        self.assertEqual(returned_messages[2]["role"], "user")
        self.assertEqual(returned_messages[2]["text"], "Follow-up streaming prompt")
        self.assertEqual(returned_messages[3]["role"], "assistant")
        self.assertEqual(
            returned_messages[3]["text"], "Partial streamed answer before archive"
        )
        self.assertEqual(returned_messages[3]["thinking"], "Streamed reasoning trace")
        self.assertTrue(returned_messages[3].get("stopped"))
        self.assertTrue(returned_messages[3].get("aborted"))

        # On-disk flat JSON matches returned payload and DAG turn count
        flat_path = self.manager.sessions_dir / f"{sid}.json"
        self.assertTrue(flat_path.is_file())
        disk_payload = json.loads(flat_path.read_text(encoding="utf-8"))
        self.assertTrue(disk_payload["archived"])
        self.assertEqual(disk_payload["archivedAt"], "2026-06-01T12:00:00Z")
        self.assertEqual(len(disk_payload.get("messages", [])), 4)
        self.assertEqual(
            disk_payload["messages"][3]["text"],
            "Partial streamed answer before archive",
        )

        dag = self.manager.load_or_migrate_session_dag(sid)
        self.assertEqual(len(dag.turns), 4)
        self.assertEqual(len(disk_payload["messages"]), len(dag.turns))

    def test_archive_active_session_with_partial_thinking_only_preserves_cancelled_turn(
        self,
    ) -> None:
        sid = "archive_active_partial_thinking"
        self._seed_session_turn(sid)

        self.manager.register_job(
            "task_partial_thinking",
            sid,
            "Reasoning-only streaming prompt",
            "qwen2.5-coder:7b",
        )
        self.manager.update_job(
            "task_partial_thinking",
            partial_text="",
            partial_thinking="Only partial thinking emitted so far",
        )

        res = self.manager.set_session_archived(
            sid, archived=True, now_iso="2026-06-01T12:05:00Z"
        )
        self.assertIsNotNone(res)
        assert res is not None
        updated, cancelled_jobs = res

        self.assertEqual(cancelled_jobs, 1)
        self.assertTrue(updated["archived"])
        self.assertEqual(updated["archivedAt"], "2026-06-01T12:05:00Z")

        returned_messages = updated.get("messages", [])
        self.assertEqual(len(returned_messages), 4)
        self.assertEqual(
            returned_messages[2]["text"], "Reasoning-only streaming prompt"
        )
        self.assertEqual(
            returned_messages[3]["thinking"],
            "Only partial thinking emitted so far",
        )
        self.assertTrue(returned_messages[3].get("aborted"))

        flat_path = self.manager.sessions_dir / f"{sid}.json"
        disk_payload = json.loads(flat_path.read_text(encoding="utf-8"))
        self.assertTrue(disk_payload["archived"])
        self.assertEqual(len(disk_payload.get("messages", [])), 4)
        self.assertEqual(
            disk_payload["messages"][3]["thinking"],
            "Only partial thinking emitted so far",
        )

    def test_archive_all_sessions_preserves_cancelled_turn_and_idle_unarchive_flows(
        self,
    ) -> None:
        active_sid = "archive_all_active_sess"
        idle_sid = "archive_all_idle_sess"
        self._seed_session_turn(active_sid, "Active Q1", "Active A1")
        self._seed_session_turn(idle_sid, "Idle Q1", "Idle A1")

        self.manager.register_job(
            "task_archive_all",
            active_sid,
            "Active Q2",
            "qwen2.5-coder:7b",
        )
        self.manager.update_job(
            "task_archive_all",
            partial_text="Partial answer during archive all",
        )

        archived_count, cancelled_total = self.manager.archive_all_sessions(
            now_iso="2026-06-01T13:00:00Z"
        )
        self.assertEqual(archived_count, 2)
        self.assertEqual(cancelled_total, 1)

        # Active session preserved its cancelled turn in flat JSON and matches DAG
        active_disk = json.loads(
            (self.manager.sessions_dir / f"{active_sid}.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(active_disk["archived"])
        self.assertEqual(active_disk["archivedAt"], "2026-06-01T13:00:00Z")
        self.assertEqual(len(active_disk["messages"]), 4)
        self.assertEqual(
            active_disk["messages"][3]["text"], "Partial answer during archive all"
        )
        active_dag = self.manager.load_or_migrate_session_dag(active_sid)
        self.assertEqual(len(active_dag.turns), 4)

        # Idle session was archived cleanly with its original 2 messages
        idle_disk = json.loads(
            (self.manager.sessions_dir / f"{idle_sid}.json").read_text(encoding="utf-8")
        )
        self.assertTrue(idle_disk["archived"])
        self.assertEqual(idle_disk["archivedAt"], "2026-06-01T13:00:00Z")
        self.assertEqual(len(idle_disk["messages"]), 2)

        # Unarchiving and toggling idle sessions preserve metadata and messages
        unarch_res = self.manager.set_session_archived(idle_sid, archived=False)
        self.assertIsNotNone(unarch_res)
        assert unarch_res is not None
        unarch_payload, unarch_cancelled = unarch_res
        self.assertEqual(unarch_cancelled, 0)
        self.assertFalse(unarch_payload["archived"])
        self.assertIsNone(unarch_payload["archivedAt"])
        self.assertEqual(len(unarch_payload["messages"]), 2)

        toggle_res = self.manager.set_session_archived(
            idle_sid, now_iso="2026-06-01T14:00:00Z"
        )
        self.assertIsNotNone(toggle_res)
        assert toggle_res is not None
        toggle_payload, toggle_cancelled = toggle_res
        self.assertEqual(toggle_cancelled, 0)
        self.assertTrue(toggle_payload["archived"])
        self.assertEqual(toggle_payload["archivedAt"], "2026-06-01T14:00:00Z")
        self.assertEqual(len(toggle_payload["messages"]), 2)


if __name__ == "__main__":
    unittest.main()
