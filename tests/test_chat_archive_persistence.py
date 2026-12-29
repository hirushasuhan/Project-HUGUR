"""Regression tests for preserving cancelled partial turns when archiving active chat sessions."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from desktop import bridge_server


class TestArchiveReloadsCancelledPartialTurns(unittest.TestCase):
    """Regression tests ensuring archiving an active session preserves cancelled partial turns."""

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
