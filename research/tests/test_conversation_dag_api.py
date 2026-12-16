"""Tests for ConversationDAG tree mutations, authenticated session DAG HTTP APIs, and T48 negative controls."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import conversation_dag
import desktop.bridge_server as bridge_server
from desktop.bridge_server import PAIBridgeHandler, PAI_BRIDGE_TOKEN


def _fake_secret_token() -> str:
    return "ghp_" + ("Z" * 36)


class TestConversationDAGTreeOperations(unittest.TestCase):
    """Unit tests for sibling turns, switching, forking, in-place editing, deletion, and legacy migration."""

    def test_edit_user_prompt_preserves_original_branch_and_downstream_turns(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="tree_edit_test")
        branch = dag.spawn_branch("Index Optimization")
        u1 = dag.append_turn(branch.topic_id, "user", "Explain B-Tree indexes")
        a1 = dag.append_turn(branch.topic_id, "assistant", "B-Tree indexes keep keys sorted.")
        u2 = dag.append_turn(branch.topic_id, "user", "What about write overhead?")
        a2 = dag.append_turn(branch.topic_id, "assistant", "Extra indexes increase write amplification.")

        # Edit u1 non-destructively: create sibling u1_v2 under the same parent (None)
        u1_v2 = dag.append_turn(
            branch.topic_id,
            "user",
            "How should we index orders(tenant_id, created_at) for pending rows?",
            parent_turn_id=u1.parent_turn_id,
        )
        a1_v2 = dag.append_turn(
            branch.topic_id,
            "assistant",
            "Use a partial composite index WHERE status = 'pending'.",
            parent_turn_id=u1_v2.turn_id,
        )

        snap_v2 = dag.serialize_tree_response()
        self.assertEqual([n["turn_id"] for n in snap_v2["active_path"]], [u1_v2.turn_id, a1_v2.turn_id])
        self.assertEqual(snap_v2["active_path"][0]["sibling_count"], 2)
        self.assertEqual(snap_v2["active_path"][0]["sibling_index"], 1)

        # Switch back to version 1 / 2 -> restores full original 4-turn branch
        dag.switch_to_turn(u1.turn_id)
        snap_v1 = dag.serialize_tree_response()
        self.assertEqual(
            [n["turn_id"] for n in snap_v1["active_path"]],
            [u1.turn_id, a1.turn_id, u2.turn_id, a2.turn_id],
        )
        self.assertEqual(snap_v1["active_path"][0]["sibling_index"], 0)
        self.assertEqual(snap_v1["active_path"][0]["sibling_count"], 2)

        # Switch forward again to version 2 / 2
        dag.switch_to_turn(u1_v2.turn_id)
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1_v2.turn_id, a1_v2.turn_id])

    def test_regenerate_assistant_creates_sibling_under_same_user_turn(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="regen_test")
        branch = dag.spawn_branch("Query Tuning")
        u1 = dag.append_turn(branch.topic_id, "user", "Explain EXPLAIN ANALYZE")
        a1 = dag.append_turn(branch.topic_id, "assistant", "First explanation of EXPLAIN ANALYZE.")
        a2 = dag.append_turn(
            branch.topic_id,
            "assistant",
            "Second explanation with buffer metrics.",
            parent_turn_id=u1.turn_id,
        )

        snap = dag.serialize_tree_response()
        self.assertEqual(len(snap["active_path"]), 2)
        self.assertEqual(snap["active_path"][0]["turn_id"], u1.turn_id)
        self.assertEqual(snap["active_path"][1]["turn_id"], a2.turn_id)
        self.assertEqual(snap["active_path"][1]["sibling_count"], 2)
        self.assertEqual(snap["active_path"][1]["sibling_index"], 1)
        self.assertEqual(snap["active_path"][1]["sibling_ids"], [a1.turn_id, a2.turn_id])

        # Switch back to first assistant reply
        dag.switch_to_turn(a1.turn_id)
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id])

    def test_in_place_assistant_edit_and_single_turn_deletion_reparenting(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="edit_del_test")
        branch = dag.spawn_branch("Refactor")
        u1 = dag.append_turn(branch.topic_id, "user", "Step 1")
        a1 = dag.append_turn(branch.topic_id, "assistant", "Draft code")
        u2 = dag.append_turn(branch.topic_id, "user", "Step 2")
        a2 = dag.append_turn(branch.topic_id, "assistant", "Final answer")

        edited = dag.edit_turn_in_place(a1.turn_id, "Fixed code snippet")
        self.assertTrue(edited.edited)
        self.assertEqual(dag.turns[a1.turn_id].content, "Fixed code snippet")
        hist = dag.get_branch_history()
        self.assertEqual(hist[1]["content"], "Fixed code snippet")

        # Delete middle turn a1 -> u2 must re-parent cleanly to u1
        reparented_to = dag.delete_turn(a1.turn_id)
        self.assertEqual(reparented_to, u1.turn_id)
        self.assertNotIn(a1.turn_id, dag.turns)
        self.assertEqual(dag.turns[u2.turn_id].parent_turn_id, u1.turn_id)
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1.turn_id, u2.turn_id, a2.turn_id])

    def test_fork_from_turn_and_switch_branches(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="fork_test")
        b_main = dag.spawn_branch("Original Query Plan")
        u1 = dag.append_turn(b_main.topic_id, "user", "Analyze orders table scan")
        a1 = dag.append_turn(b_main.topic_id, "assistant", "Baseline full-table scan analysis.")
        u2 = dag.append_turn(b_main.topic_id, "user", "Keep sequential scan?")
        a2 = dag.append_turn(b_main.topic_id, "assistant", "Only for tiny tables.")

        b_fork = dag.fork_from_turn(a1.turn_id, label="Index Optimization", activate=True)
        self.assertEqual(dag.active_topic_id, b_fork.topic_id)
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id])

        u_fork = dag.append_turn(b_fork.topic_id, "user", "Try partial composite index")
        a_fork = dag.append_turn(b_fork.topic_id, "assistant", "Partial index reduces write overhead.")
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id, u_fork.turn_id, a_fork.turn_id])

        # Switch back to original branch
        dag.switch_active_branch(b_main.topic_id)
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id, u2.turn_id, a2.turn_id])

        # Switch back to forked branch
        dag.switch_active_branch(b_fork.topic_id)
        self.assertEqual([n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id, u_fork.turn_id, a_fork.turn_id])

    def test_coarse_clock_preserves_deterministic_sibling_ordering(self) -> None:
        """Verifies sibling ordering stays deterministic under Windows-like coarse time.time() ticks."""
        with mock.patch.object(conversation_dag.time, "time", return_value=1700000000.0):
            for _ in range(10):
                dag = conversation_dag.ConversationDAG(session_id="coarse_clock_test")
                branch = dag.spawn_branch("Coarse Clock Branch")
                u1 = dag.append_turn(branch.topic_id, "user", "Prompt v1")
                a1 = dag.append_turn(branch.topic_id, "assistant", "Reply v1")
                a2 = dag.append_turn(branch.topic_id, "assistant", "Reply v2", parent_turn_id=u1.turn_id)
                u2 = dag.append_turn(branch.topic_id, "user", "Prompt v2", parent_turn_id=u1.parent_turn_id)

                self.assertEqual([s.turn_id for s in dag.get_siblings(a1.turn_id)], [a1.turn_id, a2.turn_id])
                self.assertEqual([s.turn_id for s in dag.get_siblings(u1.turn_id)], [u1.turn_id, u2.turn_id])
                self.assertGreater(a2.created_at, a1.created_at)
                self.assertGreater(u2.created_at, u1.created_at)

                # Even if persisted timestamps are manually flattened to equal values, insertion order wins
                a1.created_at = 1700000000.0
                a2.created_at = 1700000000.0
                self.assertEqual([s.turn_id for s in dag.get_siblings(a1.turn_id)], [a1.turn_id, a2.turn_id])

    def test_save_retries_transient_permission_error_on_replace(self) -> None:
        """Verifies atomic DAG save tolerates brief Windows file-lock contention on os.replace."""
        dag = conversation_dag.ConversationDAG(session_id="win_replace_retry")
        branch = dag.spawn_branch("Retry Branch")
        dag.append_turn(branch.topic_id, "user", "Hello")
        real_replace = conversation_dag.os.replace
        calls = {"count": 0}

        def flaky_replace(src, dst):
            calls["count"] += 1
            if calls["count"] == 1:
                raise PermissionError("simulated transient lock")
            return real_replace(src, dst)

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(conversation_dag.os, "replace", side_effect=flaky_replace):
                saved = dag.save(Path(tmpdir))
            self.assertEqual(calls["count"], 2)
            self.assertTrue(saved.is_file())

    def test_switch_to_turn_across_branches_preserves_prior_branch_history(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="cross_branch_switch")
        b_alpha = dag.spawn_branch("Alpha Topic")
        a_u1 = dag.append_turn(b_alpha.topic_id, "user", "Alpha question 1")
        a_a1 = dag.append_turn(b_alpha.topic_id, "assistant", "Alpha answer 1")

        b_beta = dag.spawn_branch("Beta Topic")
        b_u1 = dag.append_turn(b_beta.topic_id, "user", "Beta question 1")
        b_a1 = dag.append_turn(b_beta.topic_id, "assistant", "Beta answer 1")
        self.assertEqual(dag.active_topic_id, b_beta.topic_id)

        # Switching to a turn on Alpha with topic_id=None must activate Alpha and leave Beta intact
        path = dag.switch_to_turn(a_u1.turn_id, topic_id=None)
        self.assertEqual(dag.active_topic_id, b_alpha.topic_id)
        self.assertEqual([n.turn_id for n in path], [a_u1.turn_id, a_a1.turn_id])
        self.assertEqual(dag.branches[b_beta.topic_id].turn_ids, [b_u1.turn_id, b_a1.turn_id])
        self.assertEqual(dag.branches[b_beta.topic_id].active_leaf_turn_id, b_a1.turn_id)
        self.assertEqual(dag.branches[b_alpha.topic_id].turn_ids, [a_u1.turn_id, a_a1.turn_id])
        self.assertEqual(dag.branches[b_alpha.topic_id].active_leaf_turn_id, a_a1.turn_id)

    def test_switch_to_turn_explicit_topic_id_enforces_branch_lineage(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="lineage_guard_test")
        b_alpha = dag.spawn_branch("Alpha Topic")
        a_u1 = dag.append_turn(b_alpha.topic_id, "user", "Alpha question 1")
        a_a1 = dag.append_turn(b_alpha.topic_id, "assistant", "Alpha answer 1")

        b_beta = dag.spawn_branch("Beta Topic")
        b_u1 = dag.append_turn(b_beta.topic_id, "user", "Beta question 1")
        b_a1 = dag.append_turn(b_beta.topic_id, "assistant", "Beta answer 1")

        # Supplying an unrelated explicit topic_id must not overwrite Beta's history
        path = dag.switch_to_turn(a_u1.turn_id, topic_id=b_beta.topic_id)
        self.assertEqual(dag.active_topic_id, b_alpha.topic_id)
        self.assertEqual([n.turn_id for n in path], [a_u1.turn_id, a_a1.turn_id])
        self.assertEqual(dag.branches[b_beta.topic_id].turn_ids, [b_u1.turn_id, b_a1.turn_id])
        self.assertEqual(dag.branches[b_beta.topic_id].active_leaf_turn_id, b_a1.turn_id)

        # Forked branch legitimately shares ancestor lineage with a_u1/a_a1
        b_fork = dag.fork_from_turn(a_a1.turn_id, label="Alpha Fork", activate=True)
        f_u1 = dag.append_turn(b_fork.topic_id, "user", "Fork follow-up")
        fork_path = dag.switch_to_turn(a_u1.turn_id, topic_id=b_fork.topic_id)
        self.assertEqual(dag.active_topic_id, b_fork.topic_id)
        self.assertEqual([n.turn_id for n in fork_path], [a_u1.turn_id, a_a1.turn_id, f_u1.turn_id])

        # Orphaned turn outside explicit branch lineage raises ValueError instead of mutating branch
        orphan = conversation_dag.ChatTurnNode(
            turn_id="turn_orphan_1",
            parent_turn_id=None,
            topic_id="missing_branch",
            role="user",
            content="Orphaned turn",
        )
        dag.turns[orphan.turn_id] = orphan
        with self.assertRaises(ValueError):
            dag.switch_to_turn(orphan.turn_id, topic_id=b_beta.topic_id)
        self.assertEqual(dag.branches[b_beta.topic_id].turn_ids, [b_u1.turn_id, b_a1.turn_id])


class TestSessionDAGHttpEndpoints(unittest.TestCase):
    """Integration & negative-control tests for authenticated /api/sessions/<id>/* routes."""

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

    def _request(self, method: str, path: str, body: dict | None = None, auth: bool = True) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["X-PAI-Token"] = PAI_BRIDGE_TOKEN
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_unauthenticated_requests_return_403_across_all_methods(self) -> None:
        for method, path, body in (
            ("GET", "/api/sessions/sess_auth/dag", None),
            ("POST", "/api/sessions/sess_auth/branches/switch", {"topic_id": "t1"}),
            ("POST", "/api/sessions/sess_auth/branches/fork", {"turn_id": "turn_1"}),
            ("PATCH", "/api/sessions/sess_auth/turns/turn_1", {"content": "edited"}),
            ("DELETE", "/api/sessions/sess_auth/turns/turn_1", None),
        ):
            status, payload = self._request(method, path, body=body, auth=False)
            self.assertEqual(status, 403, f"Expected 403 for unauthenticated {method} {path}, got {status}")
            self.assertIn("error", payload)

    def test_legacy_flat_session_migrates_lazily_without_data_loss(self) -> None:
        sid = "legacy_flat_01"
        flat_file = bridge_server._chat_job_manager.sessions_dir / f"{sid}.json"
        flat_file.write_text(
            json.dumps({
                "id": sid,
                "title": "Legacy Plan",
                "messages": [
                    {"role": "user", "text": "Original legacy question"},
                    {"role": "assistant", "text": "Original legacy answer"},
                ],
            }),
            encoding="utf-8",
        )
        status, data = self._request("GET", f"/api/sessions/{sid}/dag")
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(len(data["active_path"]), 2)
        self.assertEqual(data["active_path"][0]["content"], "Original legacy question")
        self.assertEqual(data["active_path"][1]["content"], "Original legacy answer")
        self.assertEqual(len(data["branches"]), 1)

    def test_full_http_lifecycle_edit_fork_switch_delete_and_t48_secret_block(self) -> None:
        sid = "lifecycle_sess_01"
        meta1 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "First prompt"},
            {"role": "assistant", "text": "First answer"},
        )
        meta2 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Second prompt"},
            {"role": "assistant", "text": "Second answer"},
            topic_id=meta1["topic_id"],
        )

        # Regenerate second assistant reply under the same user turn
        meta2_regen = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Second prompt"},
            {"role": "assistant", "text": "Second answer regenerated"},
            parent_turn_id=meta2["user_turn_id"],
            topic_id=meta1["topic_id"],
            regenerate=True,
        )
        self.assertEqual(meta2_regen["assistant_sibling_count"], 2)

        # PATCH: edit regenerated assistant turn in place
        status, patched = self._request(
            "PATCH",
            f"/api/sessions/{sid}/turns/{meta2_regen['assistant_turn_id']}",
            body={"content": "Second answer edited in place"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(patched["success"])
        self.assertEqual(patched["active_path"][-1]["content"], "Second answer edited in place")

        # Negative control (T48): PATCH with secret token must fail closed (HTTP 400)
        status_sec, err_sec = self._request(
            "PATCH",
            f"/api/sessions/{sid}/turns/{meta2_regen['assistant_turn_id']}",
            body={"content": f"Leaked {_fake_secret_token()}"},
        )
        self.assertEqual(status_sec, 400)
        self.assertFalse(err_sec.get("success", True))
        dag_disk = (bridge_server._chat_job_manager.sessions_dir / f"{sid}_dag.json").read_text(encoding="utf-8")
        self.assertNotIn(_fake_secret_token(), dag_disk)

        # POST fork from first assistant reply
        status_fork, forked = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/fork",
            body={"turn_id": meta1["assistant_turn_id"], "label": "Cache Side Exploration"},
        )
        self.assertEqual(status_fork, 200)
        self.assertEqual(len(forked["branches"]), 2)
        self.assertEqual(len(forked["active_path"]), 2)
        fork_tid = forked["active_topic_id"]

        # Negative control (T48): Fork label with secret fails closed
        status_fsec, _ = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/fork",
            body={"turn_id": meta1["assistant_turn_id"], "label": f"Secret {_fake_secret_token()}"},
        )
        self.assertEqual(status_fsec, 400)

        # POST switch back to original branch
        status_sw, switched = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/switch",
            body={"topic_id": meta1["topic_id"]},
        )
        self.assertEqual(status_sw, 200)
        self.assertEqual(switched["active_topic_id"], meta1["topic_id"])
        self.assertEqual(len(switched["active_path"]), 4)
        self.assertNotEqual(switched["active_topic_id"], fork_tid)

        # DELETE single middle turn (first assistant reply) and verify re-parenting persists
        status_del, deleted = self._request(
            "DELETE",
            f"/api/sessions/{sid}/turns/{meta1['assistant_turn_id']}",
        )
        self.assertEqual(status_del, 200)
        self.assertEqual(len(deleted["active_path"]), 3)

        # Reload via GET /dag to verify persistence
        status_get, reloaded = self._request("GET", f"/api/sessions/{sid}/dag")
        self.assertEqual(status_get, 200)
        self.assertEqual([n["content"] for n in reloaded["active_path"]], [
            "First prompt",
            "Second prompt",
            "Second answer edited in place",
        ])

    def test_path_traversal_session_id_rejected(self) -> None:
        status, payload = self._request("GET", "/api/sessions/..%2Fevil/dag")
        self.assertEqual(status, 400)
        self.assertFalse(payload.get("success", True))

    def test_http_branch_switch_with_only_turn_id_preserves_other_branches(self) -> None:
        sid = "switch_turn_only_sess"
        dag = conversation_dag.ConversationDAG(session_id=sid)
        b1 = dag.spawn_branch("First Topic")
        b1_u1 = dag.append_turn(b1.topic_id, "user", "First topic prompt")
        b1_a1 = dag.append_turn(b1.topic_id, "assistant", "First topic reply")

        b2 = dag.spawn_branch("Second Topic")
        b2_u1 = dag.append_turn(b2.topic_id, "user", "Second topic prompt")
        b2_a1 = dag.append_turn(b2.topic_id, "assistant", "Second topic reply")
        dag.save(bridge_server._chat_job_manager.sessions_dir)

        status, switched = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/switch",
            body={"turn_id": b1_u1.turn_id},
        )
        self.assertEqual(status, 200)
        self.assertTrue(switched["success"])
        self.assertEqual(switched["active_topic_id"], b1.topic_id)
        self.assertEqual([n["turn_id"] for n in switched["active_path"]], [b1_u1.turn_id, b1_a1.turn_id])

        # Reload persisted DAG and verify Second Topic was not overwritten
        reloaded = conversation_dag.ConversationDAG.load(bridge_server._chat_job_manager.sessions_dir, sid)
        self.assertEqual(reloaded.active_topic_id, b1.topic_id)
        self.assertEqual(reloaded.branches[b2.topic_id].turn_ids, [b2_u1.turn_id, b2_a1.turn_id])
        self.assertEqual(reloaded.branches[b2.topic_id].active_leaf_turn_id, b2_a1.turn_id)


if __name__ == "__main__":
    unittest.main()
