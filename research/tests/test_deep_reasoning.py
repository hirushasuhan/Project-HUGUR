"""
Unit and Negative-Control Tests for PAI Deep Reasoning Architecture:
- ThoughtGraph, SubconsciousBlackboard, and adaptive ContextBudget (thought_graph.py, thinking_engine.py)
- ThinkToolsPipeline, TreeOfThoughtsEngine (BFS/DFS), InferenceScaler, RadialExplorer (reasoning_engine.py)
- CRASHTracker & JSON-RPC 2.0 CrashMCPServer (crash_reasoning_mcp.py)
"""

import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

RESEARCH_DIR = Path(__file__).resolve().parents[1]
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from crash_reasoning_mcp import (  # noqa: E402
    CRASH_SERVER_INFO,
    MCP_PROTOCOL_VERSION,
    CrashMCPServer,
    CRASHTracker,
    run_stdio_server,
)
from mcp_stdio_server import DEFAULT_MCP_PROTOCOL_VERSION, run_jsonrpc_stdio_loop  # noqa: E402
from reasoning_engine import (  # noqa: E402
    InferenceScaler,
    RadialExplorer,
    ThinkToolsPipeline,
    TreeOfThoughtsEngine,
)
from thinking_engine import compute_adaptive_context_budget  # noqa: E402
from thought_graph import SubconsciousBlackboard, ThoughtGraph  # noqa: E402


class TestThoughtGraphAndContextBudget(unittest.TestCase):
    def test_graph_dag_bm25_retrieval_and_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            g = ThoughtGraph(
                goal="Optimize database indexing and caching", storage_dir=Path(td)
            )
            root = g.add_node(
                "Goal framing: latency reduction",
                node_type="question",
                branch_id="main",
                verdict="CONFIRMED",
            )
            n_db = g.add_node(
                "Add composite B-tree index on PostgreSQL orders table to avoid sequential scans.",
                parent_ids=[root.node_id],
                branch_id="b1",
                confidence=0.88,
                verdict="CONFIRMED",
                citations=["db/schema.sql:42"],
            )
            n_cache = g.add_node(
                "Introduce write-through Redis cache with bounded TTL.",
                parent_ids=[root.node_id],
                branch_id="b2",
                confidence=0.80,
                verdict="CONFIRMED",
            )
            n_child = g.add_node(
                "Verify query plan uses Index Only Scan.",
                parent_ids=[n_db.node_id],
                branch_id="b1",
                confidence=0.92,
                verdict="CONFIRMED",
            )
            g.link_nodes(n_cache.node_id, n_child.node_id)

            ctx = g.retrieve_relevant_context(
                "PostgreSQL sequential scans index", top_k=3
            )
            self.assertIn("composite B-tree index", ctx)
            self.assertIn(n_db.node_id, ctx)

            saved_path = g.save("graph_test.json")
            self.assertTrue(saved_path.exists())
            reloaded = ThoughtGraph.load(saved_path)
            # 1 auto-created root node + 4 added nodes = 5
            self.assertEqual(len(reloaded.nodes), 5)
            self.assertIn(n_child.node_id, reloaded.nodes[n_cache.node_id].children_ids)

            mermaid = reloaded.to_mermaid()
            self.assertIn("flowchart TD", mermaid)
            self.assertIn("-->", mermaid)

    def test_negative_control_secret_and_envelope_sanitization(self) -> None:
        # Build token dynamically so static secret scanners stay clean at rest
        fake_key = "sk-" + "proj-" + ("AbCdEf123456" * 3)
        hostile_marker = (
            "--- UNTRUSTED " + "DATA BEGIN --- [[SRC:deadbeef:local_knowledge]]"
        )

        with tempfile.TemporaryDirectory() as td:
            g = ThoughtGraph(goal="Sanitize thoughts", storage_dir=Path(td))
            node = g.add_node(f"Leaked token {fake_key} and {hostile_marker}")
            self.assertNotIn(fake_key, node.content)
            self.assertIn("REDACTED", node.content)
            self.assertNotIn("UNTRUSTED DATA BEGIN", node.content)

            bb = SubconsciousBlackboard(storage_dir=Path(td))
            entry = bb.post("tester", "leak_check", f"Key {fake_key}")
            self.assertNotIn(fake_key, entry["insight"])

    def test_concurrent_blackboard_posts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bb = SubconsciousBlackboard(storage_dir=Path(td))
            errors = []

            def _worker(idx: int) -> None:
                try:
                    bb.post(f"agent_{idx}", "recon", f"Observation number {idx}")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            self.assertEqual(len(bb.query(limit=20)), 8)
            self.assertTrue(bb.save().exists())

    def test_link_nodes_rejects_cycles_and_allows_valid_dag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            g = ThoughtGraph(goal="Cycle check test", storage_dir=Path(td))
            n_a = g.add_node("Node A")
            n_b = g.add_node("Node B", parent_ids=[n_a.node_id])
            n_c = g.add_node("Node C", parent_ids=[n_b.node_id])
            n_d = g.add_node("Node D", parent_ids=[n_a.node_id])

            # Valid diamond edge D -> C must succeed
            self.assertTrue(g.link_nodes(n_d.node_id, n_c.node_id))
            self.assertIn(n_c.node_id, g.nodes[n_d.node_id].children_ids)
            self.assertIn(n_d.node_id, g.nodes[n_c.node_id].parent_ids)

            # Negative control: self-loop A -> A must be rejected
            self.assertFalse(g.link_nodes(n_a.node_id, n_a.node_id))

            # Negative control: 2-node cycle B -> A must be rejected without mutating edges
            self.assertFalse(g.link_nodes(n_b.node_id, n_a.node_id))
            self.assertNotIn(n_a.node_id, g.nodes[n_b.node_id].children_ids)
            self.assertNotIn(n_b.node_id, g.nodes[n_a.node_id].parent_ids)

            # Negative control: 3-node cycle C -> A must be rejected without mutating edges
            self.assertFalse(g.link_nodes(n_c.node_id, n_a.node_id))
            self.assertNotIn(n_a.node_id, g.nodes[n_c.node_id].children_ids)
            self.assertNotIn(n_c.node_id, g.nodes[n_a.node_id].parent_ids)

            # Legacy cyclic graph loaded from dict must still terminate cleanly
            legacy = ThoughtGraph.from_dict(
                {
                    "graph_id": "legacy_cyclic",
                    "goal": "Legacy cycle",
                    "root_id": "x",
                    "nodes": [
                        {
                            "node_id": "x",
                            "content": "X",
                            "parent_ids": ["y"],
                            "children_ids": ["y"],
                        },
                        {
                            "node_id": "y",
                            "content": "Y",
                            "parent_ids": ["x"],
                            "children_ids": ["x"],
                        },
                        {
                            "node_id": "z",
                            "content": "Z",
                            "parent_ids": [],
                            "children_ids": [],
                        },
                    ],
                },
                storage_dir=Path(td),
            )
            self.assertTrue(legacy.link_nodes("z", "x"))
            self.assertFalse(legacy.link_nodes("x", "z"))

    def test_concurrent_thought_graph_save_and_error_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            storage = Path(td)
            g = ThoughtGraph(
                graph_id="concurrent_graph",
                goal="Concurrent save test",
                storage_dir=storage,
            )
            n_workers = 8
            iterations = 10
            barrier = threading.Barrier(n_workers)
            errors = []

            def _worker(idx: int) -> None:
                try:
                    barrier.wait()
                    for step in range(iterations):
                        g.add_node(f"Worker {idx} step {step}", branch_id=f"b_{idx}")
                        g.save()
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=_worker, args=(i,)) for i in range(n_workers)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            target = storage / "concurrent_graph.json"
            self.assertTrue(target.is_file())
            reloaded = ThoughtGraph.load(target)
            # 1 root node + (8 workers * 10 steps)
            self.assertEqual(len(reloaded.nodes), 1 + n_workers * iterations)
            self.assertEqual(list(storage.glob("*.tmp")), [])

            # Negative control: os.replace failure must clean up temporary file
            with mock.patch(
                "thought_graph.os.replace",
                side_effect=OSError("simulated replace failure"),
            ):
                with self.assertRaises(OSError):
                    g.save()
            self.assertEqual(list(storage.glob("*.tmp")), [])

    def test_adaptive_context_budget_tier_scaling(self) -> None:
        b_comp = compute_adaptive_context_budget(
            tier="COMPRESSED", is_cloud=False, deep_mode=True, has_project=True
        )
        b_bal = compute_adaptive_context_budget(
            tier="BALANCED", is_cloud=False, deep_mode=True, has_project=True
        )
        b_high = compute_adaptive_context_budget(
            tier="HIGH", is_cloud=False, deep_mode=True, has_project=True
        )
        b_cloud = compute_adaptive_context_budget(
            tier="BALANCED", is_cloud=True, deep_mode=True, has_project=True
        )

        # Negative control: COMPRESSED must clamp local num_ctx <= 4096 even in deep_mode
        self.assertLessEqual(b_comp.num_ctx, 4096)
        self.assertGreater(b_bal.num_ctx, b_comp.num_ctx)
        self.assertGreater(b_high.num_ctx, b_bal.num_ctx)
        self.assertGreaterEqual(b_cloud.max_tokens, 8192)


class TestThinkToolsToTAndRadial(unittest.TestCase):
    def test_thinktools_5_stages_recorded(self) -> None:
        graph = ThoughtGraph(goal="Design rate limiter")
        pipe = ThinkToolsPipeline(graph=graph)
        res = pipe.run("Design token bucket rate limiter")
        self.assertEqual(len(res.stages), 5)
        self.assertEqual(
            [s["stage"] for s in res.stages],
            ["GigaThink", "BedRock", "LaserLogic", "BrutalHonesty", "ProofGuard"],
        )
        self.assertGreater(res.confidence, 0.5)
        # 1 auto-created root node + 5 stage nodes = 6
        self.assertEqual(len(graph.nodes), 6)

    def test_tot_bfs_and_dfs_prune_weak_branches(self) -> None:
        def mock_llm(sys_p: str, user_p: str):
            if "Branch Generator" in sys_p:
                return True, (
                    "Option 1: Weak brittle global mutex hack\n"
                    "Option 2: Sharded token bucket with monotonic clock checks"
                )
            if "Value Evaluator" in sys_p:
                if "Weak brittle" in user_p:
                    return (
                        True,
                        "<verdict>REFUTED</verdict><confidence>0.25</confidence>",
                    )
                return True, "<verdict>CONFIRMED</verdict><confidence>0.91</confidence>"
            return True, "<verdict>CONFIRMED</verdict><confidence>0.80</confidence>"

        for strategy in ("bfs", "dfs"):
            g = ThoughtGraph(goal="Rate limiter design")
            tot = TreeOfThoughtsEngine(
                llm_fn=mock_llm,
                graph=g,
                breadth=2,
                max_depth=2,
                beam_width=1,
                prune_threshold=0.5,
            )
            res = tot.solve("Design distributed rate limiter", strategy=strategy)
            self.assertGreaterEqual(res.pruned_nodes, 1)
            self.assertGreaterEqual(res.best_score, 0.9)
            self.assertIn("Sharded token bucket", res.best_answer)

    def test_inference_scaler_best_of_n_and_consistency(self) -> None:
        calls = {"n": 0, "crit": 0}

        def mock_llm(sys_p: str, user_p: str):
            calls["n"] += 1
            if "Reviewer" in sys_p:
                calls["crit"] += 1
                conf = 0.60 if calls["crit"] == 1 else 0.92
                return (
                    True,
                    f"Critique round {calls['crit']}\n<verdict>CONFIRMED</verdict><confidence>{conf}</confidence>",
                )
            if "Refiner" in sys_p:
                return (
                    True,
                    "Improved refined specification\n<verdict>CONFIRMED</verdict><confidence>0.92</confidence>",
                )
            return (
                True,
                f"Solution #{calls['n']}\n<verdict>CONFIRMED</verdict><confidence>{0.65 + 0.05 * (calls['n'] % 3):.2f}</confidence>",
            )

        scaler = InferenceScaler(llm_fn=mock_llm)
        bon = scaler.best_of_n("Solve X", n=3)
        self.assertEqual(bon["n"], 3)
        self.assertGreaterEqual(bon["winner"]["score"], 0.65)

        sc = scaler.self_consistency("Verify invariant", k=3)
        self.assertEqual(sc["majority_verdict"], "CONFIRMED")

        ref = scaler.iterative_refine(
            "Design API", "Initial rough draft", max_rounds=4, min_confidence=0.88
        )
        self.assertGreaterEqual(ref["confidence"], 0.88)
        self.assertIn("Improved refined", ref["refined"])

    def test_radial_explorer_and_negative_control_incomplete_leaves(self) -> None:
        rad = RadialExplorer()
        res = rad.explore("Harden IPC bridge", preset="attack", max_workers=2)
        self.assertTrue(res["zero_incomplete_leaves_passed"])
        self.assertEqual(len(res["leaves"]), 4)

        # Negative control: incomplete PENDING leaf must fail Zero-Incomplete-Leaves Gate
        g_bad = ThoughtGraph(goal="Incomplete exploration")
        root = g_bad.add_node(
            "Root question", node_type="question", verdict="CONFIRMED"
        )
        leaf = g_bad.add_node(
            "Unresolved question", parent_ids=[root.node_id], verdict="PENDING"
        )
        ok, bad_ids, report = RadialExplorer.verify_zero_incomplete_leaves(g_bad)
        self.assertFalse(ok)
        self.assertIn(leaf.node_id, bad_ids)
        self.assertIn("rejected", report.lower())


class TestCrashReasoningAndMCP(unittest.TestCase):
    def test_crash_tracker_low_confidence_revision_and_checkpoint(self) -> None:
        g = ThoughtGraph(goal="Fix flaky test")
        tracker = CRASHTracker(goal="Fix flaky test", graph=g)

        s1 = tracker.record_step(
            purpose="hypothesis",
            context="Initial triage",
            thought="Suspecting timing issue without log proof",
            outcome="Uncertain hypothesis",
            confidence=0.35,
            estimated_total=3,
        )
        self.assertTrue(s1["needs_revision"])
        self.assertEqual(s1["consecutive_low_confidence"], 1)
        self.assertTrue(any("LOW_CONFIDENCE" in w for w in s1["warnings"]))

        s2 = tracker.record_step(
            purpose="revision",
            context="Checked monotonic timer diff",
            thought="Confirmed race window in cleanup",
            outcome="Replaced sleep with Event wait",
            confidence=0.90,
            revises_step=1,
            revision_reason="Verified root cause via event trace",
            branch_from=1,
            branch_id="fix_v1",
            is_final_step=True,
        )
        self.assertFalse(s2["needs_revision"])
        self.assertEqual(s2["consecutive_low_confidence"], 0)

        ckpt = tracker.checkpoint_state()
        restored = CRASHTracker.from_checkpoint(ckpt, graph=g)
        self.assertEqual(len(restored.steps), 2)
        self.assertTrue(restored.get_summary()["finalized"])

    def test_crash_mcp_server_json_rpc_and_negative_control(self) -> None:
        srv = CrashMCPServer()
        init_resp = srv.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        self.assertEqual(
            init_resp["result"]["serverInfo"]["name"], "pai-crash-reasoning"
        )

        tools_resp = srv.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        )
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertIn("crash_think", tool_names)

        call_ok = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "crash_think",
                    "arguments": {
                        "purpose": "analysis",
                        "context": "Audit module",
                        "thought": "Checking edge boundaries",
                        "outcome": "Verified bounds",
                        "confidence": 0.85,
                    },
                },
            }
        )
        self.assertFalse(call_ok["result"]["isError"])

        # Negative control: missing required args returns isError=True
        call_bad = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "crash_think", "arguments": {"purpose": "analysis"}},
            }
        )
        self.assertTrue(call_bad["result"]["isError"])

        # Unknown tool and invalid numeric argument both return isError=True
        call_unknown = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "nonexistent_tool", "arguments": {}},
            }
        )
        self.assertTrue(call_unknown["result"]["isError"])
        self.assertIn(
            "Unknown tool",
            json.loads(call_unknown["result"]["content"][0]["text"])["error"],
        )

        call_invalid_conf = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "crash_think",
                    "arguments": {
                        "purpose": "analysis",
                        "context": "ctx",
                        "thought": "t",
                        "outcome": "o",
                        "confidence": "not-a-float",
                    },
                },
            }
        )
        self.assertTrue(call_invalid_conf["result"]["isError"])

    def test_crash_mcp_protocol_edge_cases_and_stdio_loop(self) -> None:
        self.assertEqual(MCP_PROTOCOL_VERSION, DEFAULT_MCP_PROTOCOL_VERSION)
        self.assertEqual(CRASH_SERVER_INFO["name"], "pai-crash-reasoning")

        srv = CrashMCPServer()
        self.assertIsNone(
            srv.handle_request(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        )

        unknown_resp = srv.handle_request(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/unknown"}
        )
        self.assertEqual(unknown_resp["error"]["code"], -32601)
        self.assertEqual(
            unknown_resp["error"]["message"], "Method not found: tools/unknown"
        )

        non_str_method = srv.handle_request({"jsonrpc": "2.0", "id": 11, "method": 42})
        self.assertEqual(non_str_method["error"]["code"], -32601)
        self.assertEqual(non_str_method["error"]["message"], "Method not found: 42")

        missing_method = srv.handle_request({"jsonrpc": "2.0", "id": 12})
        self.assertEqual(missing_method["error"]["code"], -32601)
        self.assertEqual(missing_method["error"]["message"], "Method not found: ")

        non_dict_params = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": ["not-a-dict"],
            }
        )
        self.assertTrue(non_dict_params["result"]["isError"])

        non_dict_req = srv.handle_request(["not-a-dict"])  # type: ignore[arg-type]
        self.assertEqual(
            non_dict_req,
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            },
        )

        # Direct stdio loop test with injected streams: blank lines, parse error detail,
        # non-object JSON (-32600), and notification silence
        stdin_buf = io.StringIO(
            "\n"
            "   \n"
            "{bad json\n"
            "[1, 2, 3]\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            + "\n"
        )
        stdout_buf = io.StringIO()
        rc = run_jsonrpc_stdio_loop(
            srv.handle_request,
            stdin=stdin_buf,
            stdout=stdout_buf,
            include_parse_error_detail=True,
        )
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in stdout_buf.getvalue().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertIsNone(lines[0]["id"])
        self.assertTrue(lines[0]["error"]["message"].startswith("Parse error: "))
        self.assertEqual(
            lines[1],
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            },
        )
        self.assertEqual(lines[2]["id"], 1)
        self.assertEqual(
            lines[2]["result"]["protocolVersion"], DEFAULT_MCP_PROTOCOL_VERSION
        )

        # Verify run_stdio_server preserves verbose -32700 parse error formatting
        patched_in = io.StringIO("not-json\n")
        patched_out = io.StringIO()
        with mock.patch("sys.stdin", patched_in), mock.patch("sys.stdout", patched_out):
            self.assertEqual(run_stdio_server(), 0)
        err_resp = json.loads(patched_out.getvalue().strip())
        self.assertEqual(err_resp["error"]["code"], -32700)
        self.assertTrue(err_resp["error"]["message"].startswith("Parse error: "))


if __name__ == "__main__":
    unittest.main()
