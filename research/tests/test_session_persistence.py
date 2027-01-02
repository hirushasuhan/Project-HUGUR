"""Tests for per-session locks, atomic flat writes, and rich assistant metadata preservation."""

from __future__ import annotations

import concurrent.futures
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, ChatJobManager, PAIBridgeHandler  # noqa: E402
from research import conversation_dag  # noqa: E402

RICH_ASSISTANT_KEYS = (
    "thinking",
    "grounding",
    "factcheck",
    "applied_skills",
    "summoned_agents",
    "learned_skill",
    "workflow_worthy",
    "model",
    "openui_profile",
    "timestamp",
)


def _fake_secret_token() -> str:
    return "ghp_" + ("Z" * 36)


def _make_rich_assistant_record(text: str, idx: int = 0) -> dict:
    return {
        "role": "assistant",
        "text": text,
        "thinking": f"Step-by-step reasoning trace #{idx}",
        "grounding": [{"title": f"Doc {idx}", "url": f"https://example.com/{idx}"}],
        "factcheck": {
            "claims": [f"claim-{idx}"],
            "report": "verified",
            "score": 0.95,
            "fidelity": 95,
        },
        "applied_skills": [f"skill_{idx}"],
        "summoned_agents": ["researcher"],
        "learned_skill": {"name": f"learned_{idx}", "version": 1},
        "workflow_worthy": True,
        "model": "qwen2.5-coder:14b",
        "openui_profile": "balanced",
        "timestamp": f"09:{idx:02d} PM",
    }


class TestSessionPersistenceAndLocks(unittest.TestCase):
    """Unit and concurrency tests for ChatJobManager session disk persistence."""

    def test_single_and_multi_turn_save_preserves_all_ten_rich_assistant_keys_with_single_flat_write(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            sid = "rich_meta_sess"
            flat_path = Path(td) / f"{sid}.json"

            real_replace = bridge_server.os.replace
            flat_replace_count = {"count": 0}

            def counting_replace(src, dst):
                if Path(dst).resolve() == flat_path.resolve():
                    flat_replace_count["count"] += 1
                return real_replace(src, dst)

            user_rec_1 = {
                "role": "user",
                "text": "Explain B-Tree indexes",
                "timestamp": "09:00 PM",
            }
            asst_rec_1 = _make_rich_assistant_record(
                "B-Tree indexes maintain sorted keys.", idx=1
            )

            with mock.patch.object(
                bridge_server.os, "replace", side_effect=counting_replace
            ):
                meta1 = mgr.save_turn_to_session_disk(sid, user_rec_1, asst_rec_1)

            # Flat session file must be written exactly once per turn (after DAG save)
            self.assertEqual(flat_replace_count["count"], 1)
            self.assertTrue(meta1.get("assistant_turn_id"))

            data1 = json.loads(flat_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data1["messages"]), 2)
            self.assertEqual(data1["messages"][0]["timestamp"], "09:00 PM")
            saved_asst_1 = data1["messages"][1]
            for key in RICH_ASSISTANT_KEYS:
                self.assertIn(
                    key, saved_asst_1, f"Missing rich key {key} after first turn"
                )
                self.assertEqual(saved_asst_1[key], asst_rec_1[key])

            # Save second turn: warm turn appends to WAL without rewriting the full flat snapshot yet
            user_rec_2 = {
                "role": "user",
                "text": "What about write amplification?",
                "timestamp": "09:01 PM",
            }
            asst_rec_2 = _make_rich_assistant_record(
                "More indexes increase write amplification.", idx=2
            )
            with mock.patch.object(
                bridge_server.os, "replace", side_effect=counting_replace
            ):
                mgr.save_turn_to_session_disk(
                    sid, user_rec_2, asst_rec_2, topic_id=meta1["topic_id"]
                )

            # Warm second turn used WAL instead of full flat rewrite
            self.assertEqual(flat_replace_count["count"], 1)
            # Uncompacted read overlays WAL cleanly with all 10 rich assistant keys intact
            pre_compact = mgr.load_flat_session(sid)
            self.assertIsNotNone(pre_compact)
            assert pre_compact is not None
            self.assertEqual(len(pre_compact["messages"]), 4)
            for idx_msg, expected in ((1, asst_rec_1), (3, asst_rec_2)):
                for key in RICH_ASSISTANT_KEYS:
                    self.assertEqual(
                        pre_compact["messages"][idx_msg][key], expected[key]
                    )

            # Compacting writes the flat snapshot atomically once more and preserves all 10 keys on disk
            with mock.patch.object(
                bridge_server.os, "replace", side_effect=counting_replace
            ):
                mgr.compact_session(sid)
            self.assertEqual(flat_replace_count["count"], 2)
            data2 = json.loads(flat_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data2["messages"]), 4)
            for idx_msg, expected in ((1, asst_rec_1), (3, asst_rec_2)):
                for key in RICH_ASSISTANT_KEYS:
                    self.assertEqual(data2["messages"][idx_msg][key], expected[key])

    def test_sync_flat_session_fallback_matches_legacy_messages_without_turn_id(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            sid = "legacy_rich_sess"
            flat_path = Path(td) / f"{sid}.json"
            legacy_asst = _make_rich_assistant_record("Legacy rich answer", idx=7)
            flat_path.write_text(
                json.dumps(
                    {
                        "id": sid,
                        "title": "Legacy Rich",
                        "messages": [
                            {
                                "role": "user",
                                "text": "Legacy rich question",
                                "timestamp": "08:00 PM",
                            },
                            legacy_asst,
                        ],
                    }
                ),
                encoding="utf-8",
            )

            dag = mgr.load_or_migrate_session_dag(sid, persist_if_migrated=True)
            mgr.sync_flat_session_from_dag(sid, dag)

            reloaded = json.loads(flat_path.read_text(encoding="utf-8"))
            self.assertEqual(len(reloaded["messages"]), 2)
            self.assertTrue(reloaded["messages"][0].get("turn_id"))
            self.assertEqual(reloaded["messages"][0].get("timestamp"), "08:00 PM")
            self.assertTrue(reloaded["messages"][1].get("turn_id"))
            for key in RICH_ASSISTANT_KEYS:
                self.assertEqual(reloaded["messages"][1][key], legacy_asst[key])

    def test_twelve_concurrent_turns_across_four_workers_persist_all_24_messages(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            sid = "concurrent_12_turns"

            # Seed topic_id or pass a shared topic_id after creating the first branch so all 12 turns land on one branch
            dag_init = conversation_dag.ConversationDAG(session_id=sid)
            branch = dag_init.spawn_branch("Concurrent Topic")
            dag_init.save(mgr.sessions_dir)
            shared_tid = branch.topic_id

            barrier = threading.Barrier(4)

            def worker(worker_id: int) -> list[dict]:
                barrier.wait(timeout=15)
                metas = []
                for step in range(3):
                    idx = worker_id * 3 + step
                    u_rec = {
                        "role": "user",
                        "text": f"Worker {worker_id} turn {step} prompt #{idx}",
                        "timestamp": f"10:{idx:02d} PM",
                    }
                    a_rec = _make_rich_assistant_record(
                        f"Worker {worker_id} turn {step} answer #{idx}", idx=idx
                    )
                    metas.append(
                        mgr.save_turn_to_session_disk(
                            sid, u_rec, a_rec, topic_id=shared_tid
                        )
                    )
                return metas

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(worker, wid) for wid in range(4)]
                all_metas = [m for f in futures for m in f.result()]

            self.assertEqual(len(all_metas), 12)
            for m in all_metas:
                self.assertTrue(m.get("user_turn_id"))
                self.assertTrue(m.get("assistant_turn_id"))

            # Before compaction, cold ConversationDAG.load and load_flat_session see all 24 messages
            dag_loaded = conversation_dag.ConversationDAG.load(mgr.sessions_dir, sid)
            self.assertEqual(len(dag_loaded.turns), 24)
            self.assertEqual(len(dag_loaded.get_active_path()), 24)
            pre_compact_flat = mgr.load_flat_session(sid)
            self.assertIsNotNone(pre_compact_flat)
            assert pre_compact_flat is not None
            self.assertEqual(len(pre_compact_flat["messages"]), 24)

            # After compaction, flat JSON on disk has all 24 messages with all 10 rich keys
            mgr.compact_session(sid)
            flat_data = json.loads(
                (Path(td) / f"{sid}.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(flat_data["messages"]), 24)

            assistant_msgs = [
                m for m in flat_data["messages"] if m.get("role") == "assistant"
            ]
            self.assertEqual(len(assistant_msgs), 12)
            for msg in assistant_msgs:
                for key in RICH_ASSISTANT_KEYS:
                    self.assertIn(
                        key, msg, f"Missing {key} in concurrent assistant message"
                    )

            # No leftover temp files or WAL after compaction
            leftover_tmps = [p for p in Path(td).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftover_tmps, [])
            self.assertFalse((Path(td) / f"{sid}_dag.wal.jsonl").exists())

    def test_per_session_lock_does_not_block_unrelated_sessions_and_survives_sessions_dir_swap(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td1)

            lock_a = mgr.get_session_lock("sess_alpha")
            lock_b = mgr.get_session_lock("sess_beta")
            self.assertIsNot(lock_a, lock_b)

            # Swapping sessions_dir must return the exact same lock object for a given session ID
            mgr.sessions_dir = Path(td2)
            self.assertIs(mgr.get_session_lock("sess_alpha"), lock_a)

            # Holding lock_a must not block a write to sess_beta on another thread
            done_event = threading.Event()
            errors: list[Exception] = []

            def write_beta() -> None:
                try:
                    mgr.save_turn_to_session_disk(
                        "sess_beta",
                        {"role": "user", "text": "Beta question"},
                        _make_rich_assistant_record("Beta answer", idx=1),
                    )
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done_event.set()

            with lock_a:
                t = threading.Thread(target=write_beta, daemon=True)
                t.start()
                self.assertTrue(
                    done_event.wait(timeout=10.0),
                    "Write to unrelated session blocked by sess_alpha lock",
                )
                t.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertTrue((Path(td2) / "sess_beta.json").is_file())

    def test_atomic_write_retries_transient_permission_error_and_cleans_up_on_permanent_failure(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "retry_sess.json"
            real_replace = bridge_server.os.replace
            calls = {"count": 0}
            seen_tmp_names: list[str] = []

            def flaky_replace(src, dst):
                calls["count"] += 1
                seen_tmp_names.append(Path(src).name)
                if calls["count"] < 3:
                    raise PermissionError("simulated transient file lock")
                return real_replace(src, dst)

            with mock.patch.object(
                bridge_server.os, "replace", side_effect=flaky_replace
            ):
                ChatJobManager._atomic_write_json(
                    target, {"id": "retry_sess", "messages": []}
                )

            self.assertEqual(calls["count"], 3)
            self.assertTrue(target.is_file())
            self.assertTrue(
                all(
                    name.startswith(".") and name.endswith(".tmp")
                    for name in seen_tmp_names
                )
            )
            self.assertEqual(
                [p for p in Path(td).iterdir() if p.name.endswith(".tmp")], []
            )

            # Permanent PermissionError must exhaust 4 attempts, clean up temp file, and raise
            perm_calls = {"count": 0}

            def always_fail_replace(src, dst):
                perm_calls["count"] += 1
                raise PermissionError("permanent lock")

            with mock.patch.object(
                bridge_server.os, "replace", side_effect=always_fail_replace
            ):
                with self.assertRaises(PermissionError):
                    ChatJobManager._atomic_write_json(
                        target,
                        {
                            "id": "retry_sess",
                            "messages": [{"role": "user", "text": "x"}],
                        },
                    )

            self.assertEqual(perm_calls["count"], 4)
            self.assertEqual(
                [p for p in Path(td).iterdir() if p.name.endswith(".tmp")], []
            )

    def test_t48_secret_block_prevents_both_dag_and_flat_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            sid = "secret_negative_ctrl"
            mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": f"Here is a token {_fake_secret_token()}"},
                _make_rich_assistant_record("Acknowledged", idx=0),
            )
            self.assertFalse((Path(td) / f"{sid}_dag.json").exists())
            self.assertFalse((Path(td) / f"{sid}_dag.wal.jsonl").exists())
            self.assertFalse((Path(td) / f"{sid}.json").exists())

    def test_automatic_compaction_at_threshold_and_rich_metadata_across_cold_restart(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            mgr._wal_max_entries = 4
            sid = "auto_compact_sess"
            wal_path = Path(td) / f"{sid}_dag.wal.jsonl"
            flat_path = Path(td) / f"{sid}.json"
            dag_path = Path(td) / f"{sid}_dag.json"

            # Turn 1 writes initial snapshot
            m0 = mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": "Prompt 0", "timestamp": "09:00 PM"},
                _make_rich_assistant_record("Answer 0", idx=0),
            )
            tid = m0["topic_id"]
            self.assertTrue(dag_path.is_file())
            self.assertTrue(flat_path.is_file())
            self.assertFalse(wal_path.exists())

            # Turns 2..4 append to WAL without compacting yet
            for i in range(1, 4):
                mgr.save_turn_to_session_disk(
                    sid,
                    {"role": "user", "text": f"Prompt {i}", "timestamp": f"09:0{i} PM"},
                    _make_rich_assistant_record(f"Answer {i}", idx=i),
                    topic_id=tid,
                )
            self.assertTrue(wal_path.is_file())

            # Cold restart before compaction must hydrate all 8 messages and all 10 rich keys
            cold_mgr = ChatJobManager()
            self.addCleanup(cold_mgr.executor.shutdown, wait=False)
            cold_mgr.sessions_dir = Path(td)
            cold_flat = cold_mgr.load_flat_session(sid)
            self.assertIsNotNone(cold_flat)
            assert cold_flat is not None
            self.assertEqual(len(cold_flat["messages"]), 8)
            for idx in range(4):
                asst_msg = cold_flat["messages"][idx * 2 + 1]
                expected = _make_rich_assistant_record(f"Answer {idx}", idx=idx)
                for key in RICH_ASSISTANT_KEYS:
                    self.assertEqual(asst_msg[key], expected[key])
            cold_hist = cold_mgr.load_session_history(sid, max_messages=20)
            self.assertEqual(len(cold_hist), 8)
            self.assertEqual(cold_hist[-1]["content"], "Answer 3")

            # Turn 5 hits _wal_max_entries=4 -> compacts automatically and unlinks WAL
            mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": "Prompt 4", "timestamp": "09:04 PM"},
                _make_rich_assistant_record("Answer 4", idx=4),
                topic_id=tid,
            )
            self.assertFalse(wal_path.exists())
            disk_flat = json.loads(flat_path.read_text(encoding="utf-8"))
            disk_dag = json.loads(dag_path.read_text(encoding="utf-8"))
            self.assertEqual(len(disk_flat["messages"]), 10)
            self.assertEqual(len(disk_dag["turns"]), 10)
            for idx in range(5):
                asst_msg = disk_flat["messages"][idx * 2 + 1]
                expected = _make_rich_assistant_record(f"Answer {idx}", idx=idx)
                for key in RICH_ASSISTANT_KEYS:
                    self.assertEqual(asst_msg[key], expected[key])

    def test_compaction_keeps_wal_if_flat_snapshot_replace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            sid = "partial_compact_fail"
            wal_path = Path(td) / f"{sid}_dag.wal.jsonl"

            m0 = mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": "Prompt 0"},
                _make_rich_assistant_record("Answer 0", idx=0),
            )
            mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": "Prompt 1"},
                _make_rich_assistant_record("Answer 1", idx=1),
                topic_id=m0["topic_id"],
            )
            self.assertTrue(wal_path.is_file())

            with mock.patch.object(
                mgr,
                "sync_flat_session_from_dag",
                side_effect=OSError("simulated flat snapshot failure"),
            ):
                with self.assertRaises(OSError):
                    mgr.compact_session(sid)

            # WAL must still exist so rich flat metadata is not lost
            self.assertTrue(wal_path.is_file())

            # Clean shutdown compacts remaining WAL cleanly
            mgr.compact_all_sessions()
            self.assertFalse(wal_path.exists())
            flat_after = json.loads(
                (Path(td) / f"{sid}.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(flat_after["messages"]), 4)

    def test_cache_invalidation_on_external_file_edit_and_sessions_dir_swap(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td1)
            sid = "cache_inval_sess"

            m1 = mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": "Dir1 prompt"},
                _make_rich_assistant_record("Dir1 answer", idx=1),
            )
            dag_cached_1 = mgr.load_or_migrate_session_dag(sid)
            self.assertEqual(len(dag_cached_1.turns), 2)

            # External edit to {sid}_dag.json must invalidate cache immediately
            dag_file = Path(td1) / f"{sid}_dag.json"
            ext_dag = conversation_dag.ConversationDAG.load(Path(td1), sid)
            ext_dag.append_turn(m1["topic_id"], "user", "External user edit")
            ext_dag.save(Path(td1))
            self.assertTrue(dag_file.is_file())

            dag_reloaded = mgr.load_or_migrate_session_dag(sid)
            self.assertIsNot(dag_reloaded, dag_cached_1)
            self.assertEqual(len(dag_reloaded.turns), 3)

            # Swapping sessions_dir must not serve cached entry from td1
            mgr.sessions_dir = Path(td2)
            dag_td2 = mgr.load_or_migrate_session_dag(sid)
            self.assertEqual(len(dag_td2.turns), 0)

    def test_warm_per_turn_persistence_skips_dag_load_and_untouched_turn_serialization(
        self,
    ) -> None:
        """Performance regression guard: warm turn persistence must be O(1) without reloading or re-serializing history."""
        with tempfile.TemporaryDirectory() as td:
            mgr = ChatJobManager()
            self.addCleanup(mgr.executor.shutdown, wait=False)
            mgr.sessions_dir = Path(td)
            sid = "perf_guard_sess"

            m0 = mgr.save_turn_to_session_disk(
                sid,
                {"role": "user", "text": "Historical prompt 0"},
                _make_rich_assistant_record("Historical answer 0", idx=0),
            )
            tid = m0["topic_id"]
            for i in range(1, 20):
                mgr.save_turn_to_session_disk(
                    sid,
                    {"role": "user", "text": f"Historical prompt {i}"},
                    _make_rich_assistant_record(f"Historical answer {i}", idx=i),
                    topic_id=tid,
                )

            cached_dag = mgr.load_or_migrate_session_dag(sid)
            historical_turn_ids = set(cached_dag.turns.keys())
            self.assertEqual(len(historical_turn_ids), 40)

            serialized_turn_ids: list[str] = []
            orig_to_dict = bridge_server._conversation_dag_mod.ChatTurnNode.to_dict

            def spy_to_dict(node_self):
                serialized_turn_ids.append(node_self.turn_id)
                return orig_to_dict(node_self)

            with (
                mock.patch.object(
                    bridge_server.ConversationDAG,
                    "load",
                    side_effect=AssertionError(
                        "Warm turn must not call ConversationDAG.load"
                    ),
                ),
                mock.patch.object(
                    bridge_server.ConversationDAG,
                    "load_with_wal_metadata",
                    side_effect=AssertionError(
                        "Warm turn must not call ConversationDAG.load_with_wal_metadata"
                    ),
                ),
                mock.patch.object(
                    bridge_server._conversation_dag_mod.ChatTurnNode,
                    "to_dict",
                    autospec=True,
                    side_effect=spy_to_dict,
                ),
            ):
                # Warm load + warm save must hit cache and never re-serialize untouched historical turns
                mgr.load_or_migrate_session_dag(sid)
                mgr.save_turn_to_session_disk(
                    sid,
                    {"role": "user", "text": "Warm prompt 20"},
                    _make_rich_assistant_record("Warm answer 20", idx=20),
                    topic_id=tid,
                )

            untouched_re_serialized = historical_turn_ids.intersection(
                serialized_turn_ids
            )
            self.assertEqual(
                untouched_re_serialized,
                set(),
                f"Untouched historical turns were re-serialized: {untouched_re_serialized}",
            )


class TestConcurrentSessionHttpAndWorkerMutations(unittest.TestCase):
    """Integration tests verifying concurrent HTTP session mutations and background turn saves."""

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

    def _request(
        self, method: str, path: str, body: dict | None = None
    ) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json", "X-PAI-Token": PAI_BRIDGE_TOKEN}
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_get_sessions_skips_dot_tmp_files_and_returns_rich_metadata(self) -> None:
        sid = "http_rich_sess"
        asst = _make_rich_assistant_record("Rich HTTP response", idx=3)
        meta = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "HTTP prompt", "timestamp": "11:00 PM"},
            asst,
        )
        # Drop a stray dot-prefixed temp file to confirm /api/sessions ignores it
        (
            bridge_server._chat_job_manager.sessions_dir / f".{sid}.json.deadbeef.tmp"
        ).write_text("{partial", encoding="utf-8")

        # PATCH edit in place and confirm rich metadata is still preserved on the edited turn
        status_p, patched = self._request(
            "PATCH",
            f"/api/sessions/{sid}/turns/{meta['assistant_turn_id']}",
            body={"content": "Rich HTTP response (edited)"},
        )
        self.assertEqual(status_p, 200)
        self.assertTrue(patched["success"])

        # Default GET /api/sessions returns metadata-only projection without messages
        status_default, default_resp = self._request("GET", "/api/sessions")
        self.assertEqual(status_default, 200)
        self.assertIn("total", default_resp)
        self.assertIn("limit", default_resp)
        self.assertIn("offset", default_resp)
        self.assertIn("has_more", default_resp)
        matched_default = [s for s in default_resp["sessions"] if s.get("id") == sid]
        self.assertEqual(len(matched_default), 1)
        self.assertNotIn("messages", matched_default[0])
        self.assertEqual(matched_default[0]["messageCount"], 2)

        # Opt-in include_messages=true returns full messages and rich assistant metadata
        status_s, sess_resp = self._request(
            "GET", "/api/sessions?include_messages=true"
        )
        self.assertEqual(status_s, 200)
        matched = [s for s in sess_resp["sessions"] if s.get("id") == sid]
        self.assertEqual(len(matched), 1)
        edited_msg = matched[0]["messages"][1]
        self.assertEqual(edited_msg["text"], "Rich HTTP response (edited)")
        self.assertTrue(edited_msg["edited"])
        for key in RICH_ASSISTANT_KEYS:
            self.assertEqual(edited_msg[key], asst[key])

    def test_concurrent_branch_ops_edits_deletes_and_turn_saves_have_no_corruption_or_lost_updates(
        self,
    ) -> None:
        sid = "http_concurrent_sess"
        m1 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Initial prompt 1"},
            _make_rich_assistant_record("Initial answer 1", idx=1),
        )
        main_tid = m1["topic_id"]
        m2 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Initial prompt 2"},
            _make_rich_assistant_record("Initial answer 2", idx=2),
            topic_id=main_tid,
        )
        m3 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Initial prompt 3"},
            _make_rich_assistant_record("Initial answer 3", idx=3),
            topic_id=main_tid,
        )

        errors: list[str] = []
        barrier = threading.Barrier(5)

        def op_save_turns() -> None:
            try:
                barrier.wait(timeout=15)
                for i in range(4):
                    meta = bridge_server._chat_job_manager.save_turn_to_session_disk(
                        sid,
                        {"role": "user", "text": f"Concurrent user {i}"},
                        _make_rich_assistant_record(
                            f"Concurrent answer {i}", idx=10 + i
                        ),
                        topic_id=main_tid,
                    )
                    if not meta.get("assistant_turn_id"):
                        errors.append(f"save_turn {i} returned empty dag_meta")
            except Exception as exc:
                errors.append(f"op_save_turns: {exc!r}")

        def op_patch_turn() -> None:
            try:
                barrier.wait(timeout=15)
                for i in range(3):
                    st, payload = self._request(
                        "PATCH",
                        f"/api/sessions/{sid}/turns/{m1['assistant_turn_id']}",
                        body={"content": f"Initial answer 1 edited v{i}"},
                    )
                    if st != 200 or not payload.get("success"):
                        errors.append(f"patch v{i} failed: {st} {payload}")
            except Exception as exc:
                errors.append(f"op_patch_turn: {exc!r}")

        def op_fork_branch() -> None:
            try:
                barrier.wait(timeout=15)
                st, payload = self._request(
                    "POST",
                    f"/api/sessions/{sid}/branches/fork",
                    body={
                        "turn_id": m1["assistant_turn_id"],
                        "label": "Concurrent Fork",
                    },
                )
                if st != 200 or not payload.get("success"):
                    errors.append(f"fork failed: {st} {payload}")
            except Exception as exc:
                errors.append(f"op_fork_branch: {exc!r}")

        def op_switch_branch() -> None:
            try:
                barrier.wait(timeout=15)
                for _ in range(3):
                    st, payload = self._request(
                        "POST",
                        f"/api/sessions/{sid}/branches/switch",
                        body={"topic_id": main_tid},
                    )
                    if st != 200 or not payload.get("success"):
                        errors.append(f"switch failed: {st} {payload}")
            except Exception as exc:
                errors.append(f"op_switch_branch: {exc!r}")

        def op_delete_turn() -> None:
            try:
                barrier.wait(timeout=15)
                st, payload = self._request(
                    "DELETE",
                    f"/api/sessions/{sid}/turns/{m2['assistant_turn_id']}",
                )
                if st != 200 or not payload.get("success"):
                    errors.append(f"delete failed: {st} {payload}")
            except Exception as exc:
                errors.append(f"op_delete_turn: {exc!r}")

        threads = [
            threading.Thread(target=op_save_turns),
            threading.Thread(target=op_patch_turn),
            threading.Thread(target=op_fork_branch),
            threading.Thread(target=op_switch_branch),
            threading.Thread(target=op_delete_turn),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            self.assertFalse(
                t.is_alive(), "Concurrent session mutation worker timed out"
            )

        self.assertEqual(errors, [])

        # Verify uncompacted replay via ConversationDAG.load and GET /api/sessions sees all 13 turns & 2 branches:
        # 6 initial turns + 8 concurrent turns - 1 deleted turn = 13 turns in DAG
        reloaded_dag = conversation_dag.ConversationDAG.load(
            bridge_server._chat_job_manager.sessions_dir, sid
        )
        self.assertEqual(len(reloaded_dag.turns), 13)
        self.assertNotIn(m2["assistant_turn_id"], reloaded_dag.turns)
        self.assertIn(m3["assistant_turn_id"], reloaded_dag.turns)
        self.assertEqual(len(reloaded_dag.branches), 2)

        # Compact and verify both flat JSON and DAG JSON on disk parse cleanly with zero lost turns
        bridge_server._chat_job_manager.compact_session(sid)
        flat_path = bridge_server._chat_job_manager.sessions_dir / f"{sid}.json"
        dag_path = bridge_server._chat_job_manager.sessions_dir / f"{sid}_dag.json"
        flat_data = json.loads(flat_path.read_text(encoding="utf-8"))
        dag_data = json.loads(dag_path.read_text(encoding="utf-8"))

        self.assertIsInstance(flat_data.get("messages"), list)
        self.assertEqual(len(dag_data.get("turns", {})), 13)
        self.assertNotIn(m2["assistant_turn_id"], dag_data["turns"])
        self.assertIn(m3["assistant_turn_id"], dag_data["turns"])
        self.assertEqual(len(dag_data.get("branches", {})), 2)


if __name__ == "__main__":
    unittest.main()
