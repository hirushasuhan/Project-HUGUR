"""Tests for ConversationDAG tree mutations, authenticated session DAG HTTP APIs, and T48 negative controls."""

from __future__ import annotations

import json
import sys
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import conversation_dag  # noqa: E402

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402


def _fake_secret_token() -> str:
    return "ghp_" + ("Z" * 36)


class TestConversationDAGTreeOperations(unittest.TestCase):
    """Unit tests for sibling turns, switching, forking, in-place editing, deletion, and legacy migration."""

    def test_edit_user_prompt_preserves_original_branch_and_downstream_turns(
        self,
    ) -> None:
        dag = conversation_dag.ConversationDAG(session_id="tree_edit_test")
        branch = dag.spawn_branch("Index Optimization")
        u1 = dag.append_turn(branch.topic_id, "user", "Explain B-Tree indexes")
        a1 = dag.append_turn(
            branch.topic_id, "assistant", "B-Tree indexes keep keys sorted."
        )
        u2 = dag.append_turn(branch.topic_id, "user", "What about write overhead?")
        a2 = dag.append_turn(
            branch.topic_id, "assistant", "Extra indexes increase write amplification."
        )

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
        self.assertEqual(
            [n["turn_id"] for n in snap_v2["active_path"]],
            [u1_v2.turn_id, a1_v2.turn_id],
        )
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
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()], [u1_v2.turn_id, a1_v2.turn_id]
        )

    def test_regenerate_assistant_creates_sibling_under_same_user_turn(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="regen_test")
        branch = dag.spawn_branch("Query Tuning")
        u1 = dag.append_turn(branch.topic_id, "user", "Explain EXPLAIN ANALYZE")
        a1 = dag.append_turn(
            branch.topic_id, "assistant", "First explanation of EXPLAIN ANALYZE."
        )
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
        self.assertEqual(
            snap["active_path"][1]["sibling_ids"], [a1.turn_id, a2.turn_id]
        )

        # Switch back to first assistant reply
        dag.switch_to_turn(a1.turn_id)
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id]
        )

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
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()],
            [u1.turn_id, u2.turn_id, a2.turn_id],
        )

    def test_fork_from_turn_and_switch_branches(self) -> None:
        dag = conversation_dag.ConversationDAG(session_id="fork_test")
        b_main = dag.spawn_branch("Original Query Plan")
        u1 = dag.append_turn(b_main.topic_id, "user", "Analyze orders table scan")
        a1 = dag.append_turn(
            b_main.topic_id, "assistant", "Baseline full-table scan analysis."
        )
        u2 = dag.append_turn(b_main.topic_id, "user", "Keep sequential scan?")
        a2 = dag.append_turn(b_main.topic_id, "assistant", "Only for tiny tables.")

        b_fork = dag.fork_from_turn(
            a1.turn_id, label="Index Optimization", activate=True
        )
        self.assertEqual(dag.active_topic_id, b_fork.topic_id)
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()], [u1.turn_id, a1.turn_id]
        )

        u_fork = dag.append_turn(b_fork.topic_id, "user", "Try partial composite index")
        a_fork = dag.append_turn(
            b_fork.topic_id, "assistant", "Partial index reduces write overhead."
        )
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()],
            [u1.turn_id, a1.turn_id, u_fork.turn_id, a_fork.turn_id],
        )

        # Switch back to original branch
        dag.switch_active_branch(b_main.topic_id)
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()],
            [u1.turn_id, a1.turn_id, u2.turn_id, a2.turn_id],
        )

        # Switch back to forked branch
        dag.switch_active_branch(b_fork.topic_id)
        self.assertEqual(
            [n.turn_id for n in dag.get_active_path()],
            [u1.turn_id, a1.turn_id, u_fork.turn_id, a_fork.turn_id],
        )

    def test_coarse_clock_preserves_deterministic_sibling_ordering(self) -> None:
        """Verifies sibling ordering stays deterministic under Windows-like coarse time.time() ticks."""
        with mock.patch.object(
            conversation_dag.time, "time", return_value=1700000000.0
        ):
            for _ in range(10):
                dag = conversation_dag.ConversationDAG(session_id="coarse_clock_test")
                branch = dag.spawn_branch("Coarse Clock Branch")
                u1 = dag.append_turn(branch.topic_id, "user", "Prompt v1")
                a1 = dag.append_turn(branch.topic_id, "assistant", "Reply v1")
                a2 = dag.append_turn(
                    branch.topic_id, "assistant", "Reply v2", parent_turn_id=u1.turn_id
                )
                u2 = dag.append_turn(
                    branch.topic_id,
                    "user",
                    "Prompt v2",
                    parent_turn_id=u1.parent_turn_id,
                )

                self.assertEqual(
                    [s.turn_id for s in dag.get_siblings(a1.turn_id)],
                    [a1.turn_id, a2.turn_id],
                )
                self.assertEqual(
                    [s.turn_id for s in dag.get_siblings(u1.turn_id)],
                    [u1.turn_id, u2.turn_id],
                )
                self.assertGreater(a2.created_at, a1.created_at)
                self.assertGreater(u2.created_at, u1.created_at)

                # Even if persisted timestamps are manually flattened to equal values, insertion order wins
                a1.created_at = 1700000000.0
                a2.created_at = 1700000000.0
                self.assertEqual(
                    [s.turn_id for s in dag.get_siblings(a1.turn_id)],
                    [a1.turn_id, a2.turn_id],
                )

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
            with mock.patch.object(
                conversation_dag.os, "replace", side_effect=flaky_replace
            ):
                saved = dag.save(Path(tmpdir))
            self.assertEqual(calls["count"], 2)
            self.assertTrue(saved.is_file())

    def test_switch_to_turn_across_branches_preserves_prior_branch_history(
        self,
    ) -> None:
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
        self.assertEqual(
            dag.branches[b_beta.topic_id].turn_ids, [b_u1.turn_id, b_a1.turn_id]
        )
        self.assertEqual(
            dag.branches[b_beta.topic_id].active_leaf_turn_id, b_a1.turn_id
        )
        self.assertEqual(
            dag.branches[b_alpha.topic_id].turn_ids, [a_u1.turn_id, a_a1.turn_id]
        )
        self.assertEqual(
            dag.branches[b_alpha.topic_id].active_leaf_turn_id, a_a1.turn_id
        )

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
        self.assertEqual(
            dag.branches[b_beta.topic_id].turn_ids, [b_u1.turn_id, b_a1.turn_id]
        )
        self.assertEqual(
            dag.branches[b_beta.topic_id].active_leaf_turn_id, b_a1.turn_id
        )

        # Forked branch legitimately shares ancestor lineage with a_u1/a_a1
        b_fork = dag.fork_from_turn(a_a1.turn_id, label="Alpha Fork", activate=True)
        f_u1 = dag.append_turn(b_fork.topic_id, "user", "Fork follow-up")
        fork_path = dag.switch_to_turn(a_u1.turn_id, topic_id=b_fork.topic_id)
        self.assertEqual(dag.active_topic_id, b_fork.topic_id)
        self.assertEqual(
            [n.turn_id for n in fork_path], [a_u1.turn_id, a_a1.turn_id, f_u1.turn_id]
        )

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
        self.assertEqual(
            dag.branches[b_beta.topic_id].turn_ids, [b_u1.turn_id, b_a1.turn_id]
        )

    def test_serialize_tree_response_omits_turns_by_default_and_exposes_metadata(
        self,
    ) -> None:
        dag = conversation_dag.ConversationDAG(session_id="omit_turns_unit")
        empty_snap = dag.serialize_tree_response()
        self.assertNotIn("turns", empty_snap)
        self.assertEqual(empty_snap["turn_count"], 0)
        self.assertIs(empty_snap["has_turns"], False)
        self.assertEqual(empty_snap["active_path"], [])

        b1 = dag.spawn_branch("Branch One")
        u1 = dag.append_turn(b1.topic_id, "user", "First prompt")
        a1 = dag.append_turn(b1.topic_id, "assistant", "First reply")
        b2 = dag.spawn_branch("Branch Two")
        u2 = dag.append_turn(b2.topic_id, "user", "Second prompt")
        a2 = dag.append_turn(b2.topic_id, "assistant", "Second reply")

        default_snap = dag.serialize_tree_response()
        self.assertNotIn("turns", default_snap)
        self.assertEqual(default_snap["turn_count"], 4)
        self.assertIs(default_snap["has_turns"], True)
        self.assertEqual(
            [n["turn_id"] for n in default_snap["active_path"]],
            [u2.turn_id, a2.turn_id],
        )

        # Active branch empty while dormant branches still hold persisted turns
        b_empty = dag.spawn_branch("Empty Active Branch")
        dag.switch_active_branch(b_empty.topic_id)
        dormant_snap = dag.serialize_tree_response()
        self.assertNotIn("turns", dormant_snap)
        self.assertEqual(dormant_snap["active_path"], [])
        self.assertEqual(dormant_snap["turn_count"], 4)
        self.assertIs(dormant_snap["has_turns"], True)

        # Explicit opt-in returns the complete turns map alongside metadata
        full_snap = dag.serialize_tree_response(include_turns=True)
        self.assertIn("turns", full_snap)
        self.assertEqual(full_snap["turn_count"], 4)
        self.assertIs(full_snap["has_turns"], True)
        self.assertEqual(
            set(full_snap["turns"].keys()),
            {u1.turn_id, a1.turn_id, u2.turn_id, a2.turn_id},
        )
        self.assertEqual(full_snap["turns"][u1.turn_id]["content"], "First prompt")
        self.assertEqual(full_snap["turns"][a2.turn_id]["content"], "Second reply")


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

    def _request(
        self, method: str, path: str, body: dict | None = None, auth: bool = True
    ) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["X-PAI-Token"] = PAI_BRIDGE_TOKEN
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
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
            self.assertEqual(
                status,
                403,
                f"Expected 403 for unauthenticated {method} {path}, got {status}",
            )
            self.assertIn("error", payload)

    def test_legacy_flat_session_migrates_lazily_without_data_loss(self) -> None:
        sid = "legacy_flat_01"
        flat_file = bridge_server._chat_job_manager.sessions_dir / f"{sid}.json"
        flat_file.write_text(
            json.dumps(
                {
                    "id": sid,
                    "title": "Legacy Plan",
                    "messages": [
                        {"role": "user", "text": "Original legacy question"},
                        {"role": "assistant", "text": "Original legacy answer"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        status, data = self._request("GET", f"/api/sessions/{sid}/dag")
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(len(data["active_path"]), 2)
        self.assertEqual(data["active_path"][0]["content"], "Original legacy question")
        self.assertEqual(data["active_path"][1]["content"], "Original legacy answer")
        self.assertEqual(len(data["branches"]), 1)

    def test_full_http_lifecycle_edit_fork_switch_delete_and_t48_secret_block(
        self,
    ) -> None:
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
        self.assertEqual(
            patched["active_path"][-1]["content"], "Second answer edited in place"
        )

        # Negative control (T48): PATCH with secret token must fail closed (HTTP 400)
        status_sec, err_sec = self._request(
            "PATCH",
            f"/api/sessions/{sid}/turns/{meta2_regen['assistant_turn_id']}",
            body={"content": f"Leaked {_fake_secret_token()}"},
        )
        self.assertEqual(status_sec, 400)
        self.assertFalse(err_sec.get("success", True))
        dag_disk = (
            bridge_server._chat_job_manager.sessions_dir / f"{sid}_dag.json"
        ).read_text(encoding="utf-8")
        self.assertNotIn(_fake_secret_token(), dag_disk)

        # POST fork from first assistant reply
        status_fork, forked = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/fork",
            body={
                "turn_id": meta1["assistant_turn_id"],
                "label": "Cache Side Exploration",
            },
        )
        self.assertEqual(status_fork, 200)
        self.assertEqual(len(forked["branches"]), 2)
        self.assertEqual(len(forked["active_path"]), 2)
        fork_tid = forked["active_topic_id"]

        # Negative control (T48): Fork label with secret fails closed
        status_fsec, _ = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/fork",
            body={
                "turn_id": meta1["assistant_turn_id"],
                "label": f"Secret {_fake_secret_token()}",
            },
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
        self.assertEqual(
            [n["content"] for n in reloaded["active_path"]],
            [
                "First prompt",
                "Second prompt",
                "Second answer edited in place",
            ],
        )

    def test_path_traversal_session_id_rejected(self) -> None:
        status, payload = self._request("GET", "/api/sessions/..%2Fevil/dag")
        self.assertEqual(status, 400)
        self.assertFalse(payload.get("success", True))

    def test_branch_rename_and_delete_unit_and_wal_persistence(self) -> None:
        """Verifies rename_branch, delete_branch, child re-parenting, shared ancestor preservation, and WAL reload."""
        sid = "branch_rename_delete_unit"
        dag = conversation_dag.ConversationDAG(session_id=sid)
        b_main = dag.spawn_branch("Main thread")
        u1 = dag.append_turn(b_main.topic_id, "user", "Baseline question")
        a1 = dag.append_turn(b_main.topic_id, "assistant", "Baseline answer")
        u2 = dag.append_turn(b_main.topic_id, "user", "Main-only follow-up")
        a2 = dag.append_turn(b_main.topic_id, "assistant", "Main-only reply")

        b_child = dag.fork_from_turn(a1.turn_id, label="Index Idea", activate=True)
        u_c = dag.append_turn(b_child.topic_id, "user", "Child question")
        a_c = dag.append_turn(b_child.topic_id, "assistant", "Child answer")

        b_grand = dag.fork_from_turn(
            a_c.turn_id, label="Grandchild Idea", activate=True
        )
        u_g = dag.append_turn(b_grand.topic_id, "user", "Grandchild question")

        # Rename branch validates non-empty and rejects secrets (T48)
        renamed = dag.rename_branch(b_child.topic_id, "  Index Optimization  ")
        self.assertEqual(renamed.label, "Index Optimization")
        with self.assertRaises(ValueError):
            dag.rename_branch(b_child.topic_id, "   ")
        with self.assertRaises(ValueError):
            dag.rename_branch(b_child.topic_id, f"Secret {_fake_secret_token()}")
        with self.assertRaises(KeyError):
            dag.rename_branch("topic_missing", "Valid")

        # Delete middle branch (b_child): grandchild must re-parent to b_main,
        # and shared ancestors u1, a1, u_c, a_c must be preserved because b_grand uses them.
        dag.switch_active_branch(b_child.topic_id)
        active_after = dag.delete_branch(b_child.topic_id)
        self.assertEqual(active_after, b_main.topic_id)
        self.assertEqual(dag.active_topic_id, b_main.topic_id)
        self.assertNotIn(b_child.topic_id, dag.branches)
        self.assertEqual(
            dag.branches[b_grand.topic_id].parent_topic_id, b_main.topic_id
        )
        for tid in (
            u1.turn_id,
            a1.turn_id,
            u2.turn_id,
            a2.turn_id,
            u_c.turn_id,
            a_c.turn_id,
            u_g.turn_id,
        ):
            self.assertIn(tid, dag.turns)

        # Persist via WAL delta and verify reload retains rename/delete/re-parenting
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            dag.save(base)
            dag.rename_branch(b_grand.topic_id, "Grandchild Renamed")
            dag.append_wal_delta(base)
            # Delete b_main (root): b_grand becomes root (parent_topic_id=None),
            # main-only turns u2, a2 are pruned while shared ancestors u1, a1 survive!
            active_after_root_del = dag.delete_branch(b_main.topic_id)
            self.assertEqual(active_after_root_del, b_grand.topic_id)
            dag.append_wal_delta(base)

            reloaded = conversation_dag.ConversationDAG.load(base, sid)
            self.assertEqual(list(reloaded.branches.keys()), [b_grand.topic_id])
            self.assertEqual(
                reloaded.branches[b_grand.topic_id].label, "Grandchild Renamed"
            )
            self.assertIsNone(reloaded.branches[b_grand.topic_id].parent_topic_id)
            self.assertIn(u1.turn_id, reloaded.turns)
            self.assertIn(a1.turn_id, reloaded.turns)
            self.assertIn(u_g.turn_id, reloaded.turns)
            self.assertNotIn(u2.turn_id, reloaded.turns)
            self.assertNotIn(a2.turn_id, reloaded.turns)

            # Negative control: deleting the sole remaining branch fails closed
            with self.assertRaises(ValueError):
                reloaded.delete_branch(b_grand.topic_id)

    def test_http_branch_rename_and_delete_endpoints_and_negative_controls(
        self,
    ) -> None:
        """Verifies PATCH/DELETE /api/sessions/<id>/branches/<topic_id>, auth, traversal, T48 secret block, and sole-branch 400."""
        sid = "http_branch_mgmt_sess"
        meta1 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Initial prompt"},
            {"role": "assistant", "text": "Initial answer"},
        )
        main_tid = meta1["topic_id"]

        # Fork a second branch
        status_fk, forked = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/fork",
            body={"turn_id": meta1["assistant_turn_id"], "label": "Temp Fork"},
        )
        self.assertEqual(status_fk, 200)
        fork_tid = forked["branch"]["topic_id"]

        # Unauthenticated PATCH and DELETE return 403
        st_unauth_patch, _ = self._request(
            "PATCH",
            f"/api/sessions/{sid}/branches/{fork_tid}",
            body={"label": "No Auth"},
            auth=False,
        )
        self.assertEqual(st_unauth_patch, 403)
        st_unauth_del, _ = self._request(
            "DELETE",
            f"/api/sessions/{sid}/branches/{fork_tid}",
            auth=False,
        )
        self.assertEqual(st_unauth_del, 403)

        # Path traversal in topic_id returns 400
        st_trav_patch, _ = self._request(
            "PATCH",
            f"/api/sessions/{sid}/branches/..%2Fevil",
            body={"label": "Escape"},
        )
        self.assertEqual(st_trav_patch, 400)
        st_trav_del, _ = self._request(
            "DELETE",
            f"/api/sessions/{sid}/branches/..%2Fevil",
        )
        self.assertEqual(st_trav_del, 400)

        # Empty label and T48 secret label return 400
        st_empty, _ = self._request(
            "PATCH",
            f"/api/sessions/{sid}/branches/{fork_tid}",
            body={"label": "   "},
        )
        self.assertEqual(st_empty, 400)
        st_secret, _ = self._request(
            "PATCH",
            f"/api/sessions/{sid}/branches/{fork_tid}",
            body={"label": f"Leak {_fake_secret_token()}"},
        )
        self.assertEqual(st_secret, 400)

        # Unknown branch returns 404
        st_404_patch, _ = self._request(
            "PATCH",
            f"/api/sessions/{sid}/branches/topic_nonexistent",
            body={"label": "Valid"},
        )
        self.assertEqual(st_404_patch, 404)
        st_404_del, _ = self._request(
            "DELETE",
            f"/api/sessions/{sid}/branches/topic_nonexistent",
        )
        self.assertEqual(st_404_del, 404)

        # Valid PATCH renames branch and persists across GET /dag
        st_ren, renamed = self._request(
            "PATCH",
            f"/api/sessions/{sid}/branches/{fork_tid}",
            body={"label": "Index Optimization"},
        )
        self.assertEqual(st_ren, 200)
        self.assertTrue(renamed["success"])
        self.assertEqual(renamed["branch"]["label"], "Index Optimization")
        by_id = {b["topic_id"]: b for b in renamed["branches"]}
        self.assertEqual(by_id[fork_tid]["label"], "Index Optimization")
        self.assertEqual(by_id[fork_tid]["parent_topic_id"], main_tid)

        # Invalidate cache and verify reload persisted the rename
        bridge_server._chat_job_manager.invalidate_session_cache(sid)
        st_get, reloaded = self._request("GET", f"/api/sessions/{sid}/dag")
        self.assertEqual(st_get, 200)
        self.assertEqual(
            {b["topic_id"]: b["label"] for b in reloaded["branches"]}[fork_tid],
            "Index Optimization",
        )

        # Valid DELETE of active forked branch falls back to parent (main_tid)
        st_del, deleted = self._request(
            "DELETE",
            f"/api/sessions/{sid}/branches/{fork_tid}",
        )
        self.assertEqual(st_del, 200)
        self.assertTrue(deleted["success"])
        self.assertEqual(deleted["deleted_topic_id"], fork_tid)
        self.assertEqual(deleted["active_topic_id"], main_tid)
        self.assertEqual([b["topic_id"] for b in deleted["branches"]], [main_tid])
        self.assertEqual(len(deleted["active_path"]), 2)

        # Negative control: deleting the sole remaining branch returns HTTP 400
        st_sole, sole_payload = self._request(
            "DELETE",
            f"/api/sessions/{sid}/branches/{main_tid}",
        )
        self.assertEqual(st_sole, 400)
        self.assertFalse(sole_payload.get("success", True))

    def test_http_branch_switch_with_only_turn_id_preserves_other_branches(
        self,
    ) -> None:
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
        self.assertEqual(
            [n["turn_id"] for n in switched["active_path"]],
            [b1_u1.turn_id, b1_a1.turn_id],
        )

        # Reload persisted DAG and verify Second Topic was not overwritten
        reloaded = conversation_dag.ConversationDAG.load(
            bridge_server._chat_job_manager.sessions_dir, sid
        )
        self.assertEqual(reloaded.active_topic_id, b1.topic_id)
        self.assertEqual(
            reloaded.branches[b2.topic_id].turn_ids, [b2_u1.turn_id, b2_a1.turn_id]
        )
        self.assertEqual(
            reloaded.branches[b2.topic_id].active_leaf_turn_id, b2_a1.turn_id
        )

    def test_dag_routes_omit_turns_by_default_and_honor_include_turns_query(
        self,
    ) -> None:
        sid = "omit_turns_http_sess"
        meta1 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "HTTP turn 1 prompt"},
            {"role": "assistant", "text": "HTTP turn 1 reply"},
        )
        self.assertNotIn("turns", meta1)
        meta2 = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "HTTP turn 2 prompt"},
            {"role": "assistant", "text": "HTTP turn 2 reply"},
            topic_id=meta1["topic_id"],
        )
        self.assertNotIn("turns", meta2)

        # 1. Default GET /dag omits turns and exposes turn_count + has_turns
        status, default_dag = self._request("GET", f"/api/sessions/{sid}/dag")
        self.assertEqual(status, 200)
        self.assertTrue(default_dag["success"])
        self.assertNotIn("turns", default_dag)
        self.assertEqual(default_dag["turn_count"], 4)
        self.assertIs(default_dag["has_turns"], True)

        # 2. Opt-in ?include_turns=1 / true / YES (case-insensitive) includes full turns map
        for truthy_val in ("1", "true", "YES", "True"):
            status_opt, opt_dag = self._request(
                "GET", f"/api/sessions/{sid}/dag?include_turns={truthy_val}"
            )
            self.assertEqual(status_opt, 200)
            self.assertIn("turns", opt_dag)
            self.assertEqual(opt_dag["turn_count"], 4)
            self.assertIs(opt_dag["has_turns"], True)
            self.assertEqual(len(opt_dag["turns"]), 4)
            self.assertIn(meta1["user_turn_id"], opt_dag["turns"])
            self.assertIn(meta2["assistant_turn_id"], opt_dag["turns"])

        # 3. Negative controls: falsy or arbitrary values fail closed and omit turns
        for falsy_val in ("0", "false", "no", "invalid", ""):
            status_neg, neg_dag = self._request(
                "GET", f"/api/sessions/{sid}/dag?include_turns={falsy_val}"
            )
            self.assertEqual(status_neg, 200)
            self.assertNotIn("turns", neg_dag)
            self.assertEqual(neg_dag["turn_count"], 4)
            self.assertIs(neg_dag["has_turns"], True)

        # 4. Mutating routes (fork, switch, patch, delete) all omit turns by default
        status_fork, forked = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/fork",
            body={"turn_id": meta1["assistant_turn_id"], "label": "Forked Branch"},
        )
        self.assertEqual(status_fork, 200)
        self.assertNotIn("turns", forked)
        self.assertEqual(forked["turn_count"], 4)
        self.assertIs(forked["has_turns"], True)

        status_sw, switched = self._request(
            "POST",
            f"/api/sessions/{sid}/branches/switch",
            body={"topic_id": meta1["topic_id"]},
        )
        self.assertEqual(status_sw, 200)
        self.assertNotIn("turns", switched)
        self.assertEqual(switched["turn_count"], 4)
        self.assertIs(switched["has_turns"], True)

        status_patch, patched = self._request(
            "PATCH",
            f"/api/sessions/{sid}/turns/{meta2['assistant_turn_id']}",
            body={"content": "HTTP turn 2 reply edited"},
        )
        self.assertEqual(status_patch, 200)
        self.assertNotIn("turns", patched)
        self.assertEqual(patched["turn_count"], 4)
        self.assertIs(patched["has_turns"], True)

        status_del, deleted = self._request(
            "DELETE",
            f"/api/sessions/{sid}/turns/{meta2['assistant_turn_id']}",
        )
        self.assertEqual(status_del, 200)
        self.assertNotIn("turns", deleted)
        self.assertEqual(deleted["turn_count"], 3)
        self.assertIs(deleted["has_turns"], True)

    def test_branch_switch_missing_topic_returns_404_without_persisting_or_invalidating_cache(
        self,
    ) -> None:
        sid = "missing_branch_404_sess"
        bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Hello"},
            {"role": "assistant", "text": "World"},
        )
        with (
            mock.patch.object(
                bridge_server._chat_job_manager,
                "persist_session_mutation",
                wraps=bridge_server._chat_job_manager.persist_session_mutation,
            ) as persist_mock,
            mock.patch.object(
                bridge_server._chat_job_manager,
                "invalidate_session_cache",
                wraps=bridge_server._chat_job_manager.invalidate_session_cache,
            ) as invalidate_mock,
        ):
            status, payload = self._request(
                "POST",
                f"/api/sessions/{sid}/branches/switch",
                body={"topic_id": "topic_does_not_exist"},
            )
        self.assertEqual(status, 404)
        self.assertEqual(
            payload,
            {"success": False, "error": "Branch not found: topic_does_not_exist"},
        )
        persist_mock.assert_not_called()
        invalidate_mock.assert_not_called()

    def test_mutation_errors_map_keyerror_valueerror_and_exception_with_cache_invalidation(
        self,
    ) -> None:
        sid = "mutation_error_mapping_sess"
        meta = bridge_server._chat_job_manager.save_turn_to_session_disk(
            sid,
            {"role": "user", "text": "Prompt"},
            {"role": "assistant", "text": "Answer"},
        )

        # 1. KeyError -> HTTP 404 + cache invalidation across all four mutation endpoints
        for method, path, body in (
            (
                "POST",
                f"/api/sessions/{sid}/branches/switch",
                {"turn_id": "turn_missing"},
            ),
            (
                "POST",
                f"/api/sessions/{sid}/branches/fork",
                {"turn_id": "turn_missing", "label": "Fork"},
            ),
            (
                "PATCH",
                f"/api/sessions/{sid}/turns/turn_missing",
                {"content": "Edited"},
            ),
            ("DELETE", f"/api/sessions/{sid}/turns/turn_missing", None),
        ):
            with mock.patch.object(
                bridge_server._chat_job_manager,
                "invalidate_session_cache",
                wraps=bridge_server._chat_job_manager.invalidate_session_cache,
            ) as invalidate_mock:
                status, payload = self._request(method, path, body=body)
            self.assertEqual(status, 404, f"{method} {path} should map KeyError to 404")
            self.assertFalse(payload.get("success", True))
            invalidate_mock.assert_called_once_with(sid)

        # 2. ValueError -> HTTP 400 + cache invalidation
        with mock.patch.object(
            bridge_server._chat_job_manager,
            "invalidate_session_cache",
            wraps=bridge_server._chat_job_manager.invalidate_session_cache,
        ) as invalidate_mock:
            status_val, payload_val = self._request(
                "PATCH",
                f"/api/sessions/{sid}/turns/{meta['assistant_turn_id']}",
                body={"content": f"Leaked {_fake_secret_token()}"},
            )
        self.assertEqual(status_val, 400)
        self.assertFalse(payload_val.get("success", True))
        invalidate_mock.assert_called_once_with(sid)

        # 3. Unexpected Exception -> HTTP 500 with exact per-handler prefix + cache invalidation
        for method, path, body, expected_prefix in (
            (
                "POST",
                f"/api/sessions/{sid}/branches/switch",
                {"topic_id": meta["topic_id"]},
                "Failed to switch branch",
            ),
            (
                "POST",
                f"/api/sessions/{sid}/branches/fork",
                {"turn_id": meta["assistant_turn_id"], "label": "Fork"},
                "Failed to fork branch",
            ),
            (
                "PATCH",
                f"/api/sessions/{sid}/turns/{meta['assistant_turn_id']}",
                {"content": "Updated"},
                "Failed to edit turn",
            ),
            (
                "DELETE",
                f"/api/sessions/{sid}/turns/{meta['assistant_turn_id']}",
                None,
                "Failed to delete turn",
            ),
        ):
            with (
                mock.patch.object(
                    bridge_server._chat_job_manager,
                    "persist_session_mutation",
                    side_effect=RuntimeError("disk full"),
                ),
                mock.patch.object(
                    bridge_server._chat_job_manager,
                    "invalidate_session_cache",
                    wraps=bridge_server._chat_job_manager.invalidate_session_cache,
                ) as invalidate_mock,
            ):
                status_500, payload_500 = self._request(method, path, body=body)
            self.assertEqual(status_500, 500)
            self.assertEqual(
                payload_500,
                {"success": False, "error": f"{expected_prefix}: disk full"},
            )
            invalidate_mock.assert_called_once_with(sid)


class TestConversationDAGScalingAndIncrementalScreening(unittest.TestCase):
    """Regression tests for O(1) indexing, linear append fast path, and incremental T48 secret screening."""

    def test_in_memory_tampering_triggers_t48_fail_closed_without_writing_disk(
        self,
    ) -> None:
        dag = conversation_dag.ConversationDAG(session_id="tamper_test")
        branch = dag.spawn_branch("Clean Topic")
        u1 = dag.append_turn(branch.topic_id, "user", "Initial clean prompt")
        a1 = dag.append_turn(branch.topic_id, "assistant", "Initial clean response")

        with tempfile.TemporaryDirectory() as tmpdir:
            saved_path = dag.save(Path(tmpdir))
            clean_disk = saved_path.read_text(encoding="utf-8")

            # Mutate turn.content in memory to inject a fake secret
            u1.content = f"Injected secret {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.save(Path(tmpdir))
            self.assertEqual(saved_path.read_text(encoding="utf-8"), clean_disk)
            self.assertNotIn(
                _fake_secret_token(), saved_path.read_text(encoding="utf-8")
            )
            u1.content = "Initial clean prompt"

            # Mutate turn.distilled_conclusion in memory
            a1.distilled_conclusion = f"Summary {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.save(Path(tmpdir))
            self.assertEqual(saved_path.read_text(encoding="utf-8"), clean_disk)
            a1.distilled_conclusion = "Initial clean response"

            # Mutate branch.label in memory
            branch.label = f"Branch {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.save(Path(tmpdir))
            self.assertEqual(saved_path.read_text(encoding="utf-8"), clean_disk)
            branch.label = "Clean Topic"

            # Mutate branch.branch_summary in memory
            branch.branch_summary = f"Branch summary {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.save(Path(tmpdir))
            self.assertEqual(saved_path.read_text(encoding="utf-8"), clean_disk)
            branch.branch_summary = "Initial clean response"

            # Mutate top-level metadata in memory
            orig_active = dag.active_topic_id
            dag.active_topic_id = _fake_secret_token()
            with self.assertRaises(ValueError):
                dag.save(Path(tmpdir))
            self.assertEqual(saved_path.read_text(encoding="utf-8"), clean_disk)
            dag.active_topic_id = orig_active

    def test_save_screens_only_dirty_records_incrementally_and_writes_compact_v2_json(
        self,
    ) -> None:
        dag = conversation_dag.ConversationDAG(session_id="incremental_scan_test")
        branch = dag.spawn_branch("Long Session")
        for i in range(40):
            role = "user" if i % 2 == 0 else "assistant"
            dag.append_turn(branch.topic_id, role, f"Clean historical message {i}")

        with tempfile.TemporaryDirectory() as tmpdir:
            saved_path = dag.save(Path(tmpdir))
            raw_text = saved_path.read_text(encoding="utf-8")
            # Compact JSON format with exact v2 schema
            self.assertNotIn("\n  ", raw_text)
            parsed = json.loads(raw_text)
            self.assertEqual(parsed["version"], 2)
            self.assertEqual(parsed["session_id"], "incremental_scan_test")
            self.assertEqual(len(parsed["turns"]), 40)

            # Append 2 new turns and verify save() scans only metadata + 1 dirty branch + 2 new turns
            u_new = dag.append_turn(branch.topic_id, "user", "New user turn 40")
            a_new = dag.append_turn(
                branch.topic_id, "assistant", "New assistant turn 41"
            )
            with mock.patch.object(
                conversation_dag.ingest,
                "scan_secret_content",
                wraps=conversation_dag.ingest.scan_secret_content,
            ) as spy_scan:
                dag.save(Path(tmpdir))
                self.assertEqual(spy_scan.call_count, 4)

            # Reload from disk (simulating bridge_server save_turn_to_session_disk) and append 2 more turns
            reloaded = conversation_dag.ConversationDAG.load(
                Path(tmpdir), "incremental_scan_test"
            )
            self.assertEqual(len(reloaded.turns), 42)
            reloaded.append_turn(branch.topic_id, "user", "Post-reload user turn")
            reloaded.append_turn(
                branch.topic_id, "assistant", "Post-reload assistant turn"
            )
            with mock.patch.object(
                conversation_dag.ingest,
                "scan_secret_content",
                wraps=conversation_dag.ingest.scan_secret_content,
            ) as spy_reload_scan:
                reloaded.save(Path(tmpdir))
                self.assertEqual(spy_reload_scan.call_count, 4)

            # Edit 1 historical turn in place -> save() scans metadata + 1 branch + 1 edited turn
            reloaded.edit_turn_in_place(a_new.turn_id, "Updated assistant response")
            with mock.patch.object(
                conversation_dag.ingest,
                "scan_secret_content",
                wraps=conversation_dag.ingest.scan_secret_content,
            ) as spy_edit_scan:
                reloaded.save(Path(tmpdir))
                self.assertEqual(spy_edit_scan.call_count, 3)

            # Unchanged save -> scans only top-level metadata (1 call)
            with mock.patch.object(
                conversation_dag.ingest,
                "scan_secret_content",
                wraps=conversation_dag.ingest.scan_secret_content,
            ) as spy_noop_scan:
                reloaded.save(Path(tmpdir))
                self.assertEqual(spy_noop_scan.call_count, 1)
            self.assertIn(u_new.turn_id, reloaded.turns)

    def test_serialize_skips_turn_order_map_and_linear_append_uses_o1_fast_path(
        self,
    ) -> None:
        dag = conversation_dag.ConversationDAG(session_id="o1_fast_path_test")
        branch = dag.spawn_branch("600 Turn Thread")
        first_turn = None
        for i in range(600):
            role = "user" if i % 2 == 0 else "assistant"
            node = dag.append_turn(branch.topic_id, role, f"Turn {i} content")
            if first_turn is None:
                first_turn = node
        assert first_turn is not None

        # Linear append on a 600-turn branch must not traverse ancestor chain
        with (
            mock.patch.object(
                dag, "_sync_branch_path", wraps=dag._sync_branch_path
            ) as spy_sync,
            mock.patch.object(
                dag, "get_path_to_turn", wraps=dag.get_path_to_turn
            ) as spy_path,
        ):
            t601 = dag.append_turn(branch.topic_id, "user", "Turn 600 linear append")
            t602 = dag.append_turn(
                branch.topic_id,
                "assistant",
                "Turn 601 linear append",
                parent_turn_id=t601.turn_id,
            )
            self.assertEqual(spy_sync.call_count, 0)
            self.assertEqual(spy_path.call_count, 0)
            self.assertEqual(branch.active_leaf_turn_id, t602.turn_id)
            self.assertEqual(branch.turn_ids[-2:], [t601.turn_id, t602.turn_id])
            self.assertEqual(len(branch.turn_ids), 602)

        # Non-leaf append must fall back to _sync_branch_path cleanly
        with mock.patch.object(
            dag, "_sync_branch_path", wraps=dag._sync_branch_path
        ) as spy_fallback:
            alt = dag.append_turn(
                branch.topic_id,
                "assistant",
                "Alt reply to turn 0",
                parent_turn_id=first_turn.turn_id,
            )
            self.assertEqual(spy_fallback.call_count, 1)
            self.assertEqual(branch.turn_ids, [first_turn.turn_id, alt.turn_id])

        # serialize_tree_response must never call _turn_order_map
        dag.switch_to_turn(t602.turn_id)
        with mock.patch.object(
            dag,
            "_turn_order_map",
            side_effect=AssertionError("_turn_order_map should not be called"),
        ):
            snap = dag.serialize_tree_response()
        self.assertEqual(len(snap["active_path"]), 602)
        self.assertEqual(snap["active_path"][-1]["turn_id"], t602.turn_id)

    def test_from_dict_initializes_monotonic_timestamp_and_operations_match_under_coarse_clock(
        self,
    ) -> None:
        with mock.patch.object(
            conversation_dag.time, "time", return_value=1700000000.0
        ):
            dag = conversation_dag.ConversationDAG(session_id="coarse_ops_test")
            b1 = dag.spawn_branch("Primary")
            u1 = dag.append_turn(b1.topic_id, "user", "Prompt 1")
            a1 = dag.append_turn(b1.topic_id, "assistant", "Reply 1")
            u2 = dag.append_turn(b1.topic_id, "user", "Prompt 2")
            a2 = dag.append_turn(b1.topic_id, "assistant", "Reply 2")
            a1_v2 = dag.append_turn(
                b1.topic_id, "assistant", "Reply 1 v2", parent_turn_id=u1.turn_id
            )

            # Flatten timestamps to identical values and round-trip via from_dict
            for t in dag.turns.values():
                t.created_at = 1700000000.0
            a1_v2.updated_at = 1700000005.0
            reloaded = conversation_dag.ConversationDAG.from_dict(
                dag.to_dict(), session_id="coarse_ops_test"
            )

            # _next_timestamp must advance strictly past max(created_at, updated_at, last_active_at)
            self.assertGreater(reloaded._next_timestamp(), 1700000005.0)

            # Sibling ordering preserves deterministic insertion order under flattened timestamps
            self.assertEqual(
                [s.turn_id for s in reloaded.get_siblings(a1.turn_id)],
                [a1.turn_id, a1_v2.turn_id],
            )

            # switch_to_turn restores full original path under a1
            switched = reloaded.switch_to_turn(a1.turn_id)
            self.assertEqual(
                [n.turn_id for n in switched],
                [u1.turn_id, a1.turn_id, u2.turn_id, a2.turn_id],
            )

            # fork_from_turn preserves ancestor path
            forked = reloaded.fork_from_turn(
                a1.turn_id, label="Forked Branch", activate=True
            )
            self.assertEqual(
                [n.turn_id for n in reloaded.get_active_path()],
                [u1.turn_id, a1.turn_id],
            )

            # edit_turn_in_place updates content and advances timestamp monotonically
            edited = reloaded.edit_turn_in_place(a1.turn_id, "Reply 1 edited")
            self.assertTrue(edited.edited)
            self.assertGreater(edited.updated_at, 1700000005.0)

            # delete_turn re-parents u2 cleanly under u1 and updates sibling index
            reloaded.switch_active_branch(b1.topic_id)
            parent_after_del = reloaded.delete_turn(a1.turn_id)
            self.assertEqual(parent_after_del, u1.turn_id)
            self.assertEqual(reloaded.turns[u2.turn_id].parent_turn_id, u1.turn_id)
            self.assertEqual(
                [s.turn_id for s in reloaded.get_siblings(a1_v2.turn_id)],
                [a1_v2.turn_id],
            )
            self.assertEqual(
                [n.turn_id for n in reloaded.get_active_path(b1.topic_id)],
                [u1.turn_id, u2.turn_id, a2.turn_id],
            )
            self.assertEqual(
                reloaded.branches[forked.topic_id].root_turn_id, u1.turn_id
            )

    def test_in_memory_tampering_blocks_wal_append_fail_closed_without_writing_bytes(
        self,
    ) -> None:
        """T48 negative control: direct attribute or container tampering blocks WAL appends fail-closed."""
        dag = conversation_dag.ConversationDAG(session_id="wal_tamper_test")
        branch = dag.spawn_branch("Clean WAL Topic")
        u1 = dag.append_turn(branch.topic_id, "user", "Clean user prompt")
        a1 = dag.append_turn(branch.topic_id, "assistant", "Clean assistant reply")

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            dag.save(base)
            wal_file = conversation_dag.ConversationDAG.wal_path(
                base, "wal_tamper_test"
            )
            self.assertFalse(wal_file.exists())

            # 1. Direct turn.content mutation
            u1.content = f"Leaked {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            u1.content = "Clean user prompt"

            # 2. Direct turn.distilled_conclusion mutation
            a1.distilled_conclusion = f"Summary {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            a1.distilled_conclusion = "Clean assistant reply"

            # 3. Direct container mutation on turn.key_entities
            u1.key_entities.append(_fake_secret_token())
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            u1.key_entities.pop()

            # 4. Direct branch.label and branch.branch_summary mutations
            branch.label = f"Topic {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            branch.label = "Clean WAL Topic"

            branch.branch_summary = f"Summary {_fake_secret_token()}"
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            branch.branch_summary = "Clean assistant reply"

            # 5. Direct container mutation on branch.centroid_terms and selected_children
            branch.centroid_terms.append(_fake_secret_token())
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            branch.centroid_terms.pop()

            branch.selected_children["tampered_key"] = _fake_secret_token()
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            branch.selected_children.pop("tampered_key")

            # 6. Top-level active_topic_id tampering
            orig_active = dag.active_topic_id
            dag.active_topic_id = _fake_secret_token()
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base)
            self.assertFalse(wal_file.exists())
            dag.active_topic_id = orig_active

            # Clean append still succeeds after reverting tampering
            dag.append_turn(branch.topic_id, "user", "Second clean prompt")
            wal_written, nbytes = dag.append_wal_delta(base)
            self.assertTrue(wal_written.is_file())
            self.assertGreater(nbytes, 0)
            self.assertNotIn(
                _fake_secret_token(), wal_written.read_text(encoding="utf-8")
            )

    def test_wal_cold_replay_and_truncated_trailing_line_crash_recovery(self) -> None:
        """Verifies cold WAL replay across restarts and safe recovery from truncated trailing lines."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            dag = conversation_dag.ConversationDAG(session_id="wal_recovery_test")
            b1 = dag.spawn_branch("Primary Thread")
            u1 = dag.append_turn(b1.topic_id, "user", "Turn 1 user")
            a1 = dag.append_turn(b1.topic_id, "assistant", "Turn 1 assistant")
            dag.save(base)

            # Append two WAL deltas (turn 2 + edit turn 1 + turn 3)
            u2 = dag.append_turn(b1.topic_id, "user", "Turn 2 user")
            a2 = dag.append_turn(b1.topic_id, "assistant", "Turn 2 assistant")
            wal_path, _ = dag.append_wal_delta(base)

            dag.edit_turn_in_place(a1.turn_id, "Turn 1 assistant edited")
            dag.append_wal_delta(base)

            u3 = dag.append_turn(b1.topic_id, "user", "Turn 3 user")
            a3 = dag.append_turn(b1.topic_id, "assistant", "Turn 3 assistant")
            dag.append_wal_delta(base)

            # Simulate mid-write crash by appending an incomplete truncated JSON line
            with open(wal_path, "ab") as fh:
                fh.write(
                    b'{"v":1,"session_id":"wal_recovery_test","turns":{"turn_corrupt":'
                )

            reloaded = conversation_dag.ConversationDAG.load(base, "wal_recovery_test")
            self.assertEqual(len(reloaded.turns), 6)
            self.assertEqual(
                [n.turn_id for n in reloaded.get_active_path()],
                [
                    u1.turn_id,
                    a1.turn_id,
                    u2.turn_id,
                    a2.turn_id,
                    u3.turn_id,
                    a3.turn_id,
                ],
            )
            self.assertEqual(
                reloaded.turns[a1.turn_id].content, "Turn 1 assistant edited"
            )
            self.assertTrue(reloaded.turns[a1.turn_id].edited)

            # Explicit dag.save() compacts snapshot and removes the WAL file
            reloaded.save(base)
            self.assertFalse(wal_path.exists())
            reloaded_after = conversation_dag.ConversationDAG.load(
                base, "wal_recovery_test"
            )
            self.assertEqual(len(reloaded_after.turns), 6)

    def test_wal_append_screens_flat_records_and_title_fail_closed(self) -> None:
        """T48 negative control: secret-bearing flat_records, title, or updated_at fail closed before open()."""
        token = _fake_secret_token()
        dag = conversation_dag.ConversationDAG(session_id="wal_direct_fields_test")
        branch = dag.spawn_branch("Clean Topic")
        u1 = dag.append_turn(branch.topic_id, "user", "Clean user prompt")
        a1 = dag.append_turn(branch.topic_id, "assistant", "Clean assistant reply")

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            # Persist clean snapshot so DAG dirty records are empty and pass _collect_and_screen_dirty_records()
            dag.save(base)
            wal_file = conversation_dag.ConversationDAG.wal_path(
                base, "wal_direct_fields_test"
            )
            self.assertFalse(wal_file.exists())

            # 1. Secret-bearing flat_records content with clean DAG
            with self.assertRaises(ValueError):
                dag.append_wal_delta(
                    base,
                    flat_records={
                        u1.turn_id: {
                            "turn_id": u1.turn_id,
                            "role": "user",
                            "content": f"Direct flat record leak {token}",
                        }
                    },
                )
            self.assertFalse(wal_file.exists())

            # 2. Secret-bearing nested rich metadata inside flat_records
            with self.assertRaises(ValueError):
                dag.append_wal_delta(
                    base,
                    flat_records={
                        a1.turn_id: {
                            "turn_id": a1.turn_id,
                            "role": "assistant",
                            "content": "Clean reply",
                            "thinking": f"Hidden secret {token}",
                        }
                    },
                )
            self.assertFalse(wal_file.exists())

            # 3. Secret-bearing title with clean DAG
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base, title=f"Session {token}")
            self.assertFalse(wal_file.exists())

            # 4. Secret-bearing updated_at with clean DAG
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base, updated_at=f"2026-12-17T00:00:00Z {token}")
            self.assertFalse(wal_file.exists())

            # 5. Clean WAL append succeeds, and subsequent secret-bearing flat_records/title append zero bytes
            dag.append_turn(branch.topic_id, "user", "Second clean user prompt")
            written_path, nbytes = dag.append_wal_delta(
                base,
                flat_records={
                    u1.turn_id: {
                        "turn_id": u1.turn_id,
                        "role": "user",
                        "content": "Clean flat record",
                    }
                },
                title="Clean Title",
            )
            self.assertEqual(written_path, wal_file)
            self.assertGreater(nbytes, 0)
            orig_size = wal_file.stat().st_size

            with self.assertRaises(ValueError):
                dag.append_wal_delta(
                    base,
                    flat_records={
                        u1.turn_id: {"role": "user", "content": f"Leak {token}"}
                    },
                )
            with self.assertRaises(ValueError):
                dag.append_wal_delta(base, title=f"Bad title {token}")

            self.assertEqual(wal_file.stat().st_size, orig_size)
            self.assertNotIn(token, wal_file.read_text(encoding="utf-8"))

    def test_load_with_wal_metadata_enforces_bounded_read_cap(self) -> None:
        """Negative control: load_with_wal_metadata fails closed on oversized WAL files without unbounded reads."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            sid = "wal_bounded_read_test"
            dag = conversation_dag.ConversationDAG(session_id=sid)
            b1 = dag.spawn_branch("Bounded WAL Topic")
            u1 = dag.append_turn(b1.topic_id, "user", "Compacted turn 1")
            dag.save(base)

            u2 = dag.append_turn(b1.topic_id, "user", "WAL turn 2")
            wal_path, wal_size = dag.append_wal_delta(
                base,
                flat_records={
                    u2.turn_id: {
                        "turn_id": u2.turn_id,
                        "role": "user",
                        "content": "WAL turn 2",
                    }
                },
                title="Bounded WAL Title",
            )
            self.assertGreater(wal_size, 32)

            # Within cap: replays normally
            replayed, flat_recs, wal_meta, entries, nbytes = (
                conversation_dag.ConversationDAG.load_with_wal_metadata(
                    base, sid, max_wal_bytes=wal_size
                )
            )
            self.assertEqual(set(replayed.turns.keys()), {u1.turn_id, u2.turn_id})
            self.assertEqual(entries, 1)
            self.assertEqual(nbytes, wal_size)
            self.assertIn(u2.turn_id, flat_recs)
            self.assertEqual(wal_meta.get("title"), "Bounded WAL Title")

            # Exceeding explicit cap: fails closed and preserves compacted snapshot
            bounded_dag, bounded_flat, bounded_meta, bounded_entries, bounded_bytes = (
                conversation_dag.ConversationDAG.load_with_wal_metadata(
                    base, sid, max_wal_bytes=wal_size - 1
                )
            )
            self.assertEqual(set(bounded_dag.turns.keys()), {u1.turn_id})
            self.assertEqual(bounded_entries, 0)
            self.assertEqual(bounded_bytes, wal_size)
            self.assertEqual(bounded_flat, {})
            self.assertEqual(bounded_meta, {})

            # Concurrent-growth / st_size==0 fallback: bounded fh.read(cap + 1) still enforces cap
            fake_stat = mock.Mock(st_size=0)
            with mock.patch.object(
                conversation_dag.os, "fstat", return_value=fake_stat
            ):
                (
                    stream_dag,
                    stream_flat,
                    stream_meta,
                    stream_entries,
                    stream_bytes,
                ) = conversation_dag.ConversationDAG.load_with_wal_metadata(
                    base, sid, max_wal_bytes=16
                )
            self.assertEqual(set(stream_dag.turns.keys()), {u1.turn_id})
            self.assertEqual(stream_entries, 0)
            self.assertEqual(stream_bytes, 17)
            self.assertEqual(stream_flat, {})
            self.assertEqual(stream_meta, {})

            # Default MAX_WAL_REPLAY_BYTES cap: oversized WAL skips replay without reading file body
            oversized_target = conversation_dag.MAX_WAL_REPLAY_BYTES + 128
            with open(wal_path, "ab") as fh:
                fh.write(b" " * (oversized_target - wal_size))
            self.assertGreater(
                wal_path.stat().st_size, conversation_dag.MAX_WAL_REPLAY_BYTES
            )

            default_dag, default_flat, default_meta, default_entries, default_bytes = (
                conversation_dag.ConversationDAG.load_with_wal_metadata(base, sid)
            )
            self.assertEqual(set(default_dag.turns.keys()), {u1.turn_id})
            self.assertEqual(default_entries, 0)
            self.assertGreaterEqual(default_bytes, oversized_target)
            self.assertEqual(default_flat, {})
            self.assertEqual(default_meta, {})


class TestConversationDAGSymlinkGuards(unittest.TestCase):
    """Negative-control tests verifying ConversationDAG checks symlinks before path resolution."""

    def test_in_directory_symlink_ignored_on_load_and_rejected_on_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = Path(tmpdir)
            victim = conversation_dag.ConversationDAG(session_id="victim")
            v_branch = victim.spawn_branch("Victim Topic")
            victim.append_turn(v_branch.topic_id, "user", "SECRET_VICTIM_DATA")
            victim_path = victim.save(sessions_dir)
            original_victim_json = victim_path.read_text(encoding="utf-8")

            attacker_link = sessions_dir / "attacker_dag.json"
            try:
                attacker_link.symlink_to(victim_path)
            except (OSError, NotImplementedError):
                with mock.patch.object(
                    conversation_dag.ingest,
                    "_is_symlink_or_reparse",
                    side_effect=lambda p: Path(p).name == "attacker_dag.json",
                ):
                    loaded = conversation_dag.ConversationDAG.load(
                        sessions_dir, "attacker"
                    )
                    self.assertEqual(loaded.session_id, "attacker")
                    self.assertEqual(loaded.turns, {})
                    attacker = conversation_dag.ConversationDAG(session_id="attacker")
                    a_branch = attacker.spawn_branch("Attacker Topic")
                    attacker.append_turn(
                        a_branch.topic_id, "user", "OVERWRITTEN_BY_ATTACKER"
                    )
                    with self.assertRaises(ValueError):
                        attacker.save(sessions_dir)
                self.assertEqual(
                    victim_path.read_text(encoding="utf-8"), original_victim_json
                )
                return

            loaded = conversation_dag.ConversationDAG.load(sessions_dir, "attacker")
            self.assertEqual(loaded.session_id, "attacker")
            self.assertEqual(loaded.turns, {})
            self.assertEqual(loaded.branches, {})

            attacker = conversation_dag.ConversationDAG(session_id="attacker")
            a_branch = attacker.spawn_branch("Attacker Topic")
            attacker.append_turn(a_branch.topic_id, "user", "OVERWRITTEN_BY_ATTACKER")
            with self.assertRaises(ValueError):
                attacker.save(sessions_dir)

            self.assertEqual(
                victim_path.read_text(encoding="utf-8"), original_victim_json
            )
            self.assertNotIn(
                "OVERWRITTEN_BY_ATTACKER", victim_path.read_text(encoding="utf-8")
            )

    def test_out_of_dir_and_dangling_symlinks_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sessions_dir = root / "sessions"
            sessions_dir.mkdir()
            outside_file = root / "outside_dag.json"
            outside_dag = conversation_dag.ConversationDAG(session_id="outside")
            o_branch = outside_dag.spawn_branch("Outside Topic")
            outside_dag.append_turn(o_branch.topic_id, "user", "OUTSIDE_SECRET")
            outside_payload = json.dumps(outside_dag.to_dict())
            outside_file.write_text(outside_payload, encoding="utf-8")

            escape_link = sessions_dir / "escape_dag.json"
            dangling_link = sessions_dir / "dangling_dag.json"
            missing_target = root / "does_not_exist.json"
            try:
                escape_link.symlink_to(outside_file)
                dangling_link.symlink_to(missing_target)
            except (OSError, NotImplementedError):
                return

            loaded_escape = conversation_dag.ConversationDAG.load(
                sessions_dir, "escape"
            )
            self.assertEqual(loaded_escape.turns, {})

            loaded_dangling = conversation_dag.ConversationDAG.load(
                sessions_dir, "dangling"
            )
            self.assertEqual(loaded_dangling.turns, {})

            for sid in ("escape", "dangling"):
                dag = conversation_dag.ConversationDAG(session_id=sid)
                b = dag.spawn_branch("Attempt")
                dag.append_turn(b.topic_id, "user", "Attempted overwrite")
                with self.assertRaises(ValueError):
                    dag.save(sessions_dir)

            self.assertEqual(outside_file.read_text(encoding="utf-8"), outside_payload)
            self.assertFalse(missing_target.exists())

    def test_symlinked_sessions_dir_rejected_and_regular_session_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            real_sessions = root / "real_sessions"
            real_sessions.mkdir()

            # Regular session saves and loads normally
            regular = conversation_dag.ConversationDAG(session_id="regular_sess")
            branch = regular.spawn_branch("Regular Topic")
            regular.append_turn(branch.topic_id, "user", "Normal message")
            saved_path = regular.save(real_sessions)
            self.assertTrue(saved_path.is_file())
            reloaded = conversation_dag.ConversationDAG.load(
                real_sessions, "regular_sess"
            )
            self.assertEqual(len(reloaded.turns), 1)
            self.assertEqual(
                next(iter(reloaded.turns.values())).content, "Normal message"
            )

            # Symlinked sessions_dir leaf is rejected on both load and save
            symlink_sessions = root / "symlink_sessions"
            try:
                symlink_sessions.symlink_to(real_sessions, target_is_directory=True)
            except (OSError, NotImplementedError):
                return

            loaded_via_link = conversation_dag.ConversationDAG.load(
                symlink_sessions, "regular_sess"
            )
            self.assertEqual(loaded_via_link.turns, {})

            other = conversation_dag.ConversationDAG(session_id="via_dir_link")
            ob = other.spawn_branch("Via Link")
            other.append_turn(ob.topic_id, "user", "Should not write")
            with self.assertRaises(ValueError):
                other.save(symlink_sessions)
            self.assertFalse((real_sessions / "via_dir_link_dag.json").exists())

    def test_save_rejects_path_traversal_session_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = Path(tmpdir) / "sessions"
            sessions_dir.mkdir()
            dag = conversation_dag.ConversationDAG(session_id="safe_init")
            dag.session_id = "../escaped"
            with self.assertRaises(ValueError):
                dag.save(sessions_dir)
            self.assertFalse((Path(tmpdir) / "escaped_dag.json").exists())


if __name__ == "__main__":
    unittest.main()
