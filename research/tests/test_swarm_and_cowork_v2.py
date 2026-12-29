"""
Unit and Negative-Control Tests for Upgraded Swarm, Model Council & Cowork Engine:
- ModelCouncilRunner with deep deliberation + swapped-order pairwise Judge (council.py)
- MultiAgentTeam domain routing, objective syntax/structural checks, & CRASH/ThoughtGraph (multi_agent.py)
- CoworkOrchestrator + StuckDetectorWatchdog loop/timeout/confidence detection, exact-step
  checkpoint resume, pause/cancel, and objective quality gate (cowork.py)
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parents[1]
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import council  # noqa: E402
from council import (  # noqa: E402
    _MAX_COUNCIL_WORKERS_HARD_CAP,
    DEFAULT_COUNCIL_MAX_WORKERS,
    ModelCouncilRunner,
)
from cowork import CoworkOrchestrator, StuckDetectorWatchdog  # noqa: E402
from multi_agent import MultiAgentTeam  # noqa: E402
from thought_graph import ThoughtGraph  # noqa: E402


class TestModelCouncilV2(unittest.TestCase):
    def test_council_deep_deliberate_and_swapped_judge(self) -> None:
        runner = ModelCouncilRunner()
        seen_prompts = []

        def mock_gen(model: str, prompt: str) -> str:
            seen_prompts.append((model, prompt))
            if "qwen" in model:
                return "Use connection pooling and parameterized SQL statements with strict validation.\n```python\ndef safe_q(): pass\n```"
            return (
                "Validate inputs cleanly and use parameterized queries plus timeouts."
            )

        judge_calls = []

        def mock_judge(model: str, j_prompt: str) -> str:
            judge_calls.append(j_prompt)
            # First candidate always slightly ahead regardless of forward vs swapped presentation
            if "Candidate A (forward)" in j_prompt:
                return "SCORE_A=4.8 SCORE_B=4.0"
            return "SCORE_A=4.0 SCORE_B=4.8"

        res = runner.run(
            "How should we harden DB access?",
            models=["qwen3.5:4b", "llama3.2:3b"],
            generator_fn=mock_gen,
            deep_deliberate=True,
            judge_fn=mock_judge,
        )
        self.assertTrue(res.judge_used)
        self.assertEqual(len(judge_calls), 2)  # forward + swapped
        self.assertGreater(
            res.judge_scores["qwen3.5:4b"], res.judge_scores["llama3.2:3b"]
        )
        self.assertTrue(all("Deep Deliberation Protocol" in p for _, p in seen_prompts))
        self.assertGreaterEqual(len(res.agreements), 2)

    def test_rebuttal_and_judge_run_concurrently_with_barrier(self) -> None:
        runner = ModelCouncilRunner()
        responses = {
            "model-a": "Use parameterized queries and connection pools.",
            "model-b": "Enforce strict schema validation and query timeouts.",
        }

        reb_barrier = threading.Barrier(2, timeout=2.0)

        def concurrent_rebuttal_gen(model: str, prompt: str) -> str:
            reb_barrier.wait()
            return (
                f"UPHOLD: {model} verified peer.\nMISSED: {model} noted audit logging."
            )

        rebuttals, contested = runner._run_anonymous_rebuttal(
            "Harden DB access", responses, concurrent_rebuttal_gen
        )
        self.assertEqual(list(rebuttals.keys()), ["model-a", "model-b"])
        self.assertEqual(len(contested), 2)

        judge_barrier = threading.Barrier(2, timeout=2.0)

        def concurrent_judge(model: str, j_prompt: str) -> str:
            judge_barrier.wait()
            if "Candidate A (forward)" in j_prompt:
                return "SCORE_A=4.6 SCORE_B=4.0"
            return "SCORE_A=4.0 SCORE_B=4.6"

        scores, used = runner._run_pairwise_judge(
            "Harden DB access", responses, concurrent_judge
        )
        self.assertTrue(used)
        self.assertEqual(scores["model-a"], 0.92)
        self.assertEqual(scores["model-b"], 0.8)

    def test_parallel_rebuttal_and_judge_deterministic_parity(self) -> None:
        runner = ModelCouncilRunner()

        for n_models in (2, 3, 4):
            models = [f"m{i}" for i in range(n_models)]
            responses = {
                m: f"Response from {m}: enforce timeouts, pooling, and input checks."
                for m in models
            }

            def staggered_rebuttal(
                model: str, prompt: str, _n_models: int = len(models)
            ) -> str:
                idx = int(model[1:])
                # Reverse completion order so later models finish earlier under concurrency
                time.sleep(0.015 * (_n_models - idx))
                lines = [
                    f"UPHOLD: {model} point 1",
                    f"REJECT: {model} reject 1",
                    f"MISSED: {model} missed 1",
                    f"CONCEDE: {model} concede 1",
                    f"REJECT: {model} reject 2",
                    f"MISSED: {model} missed 2",
                    f"UPHOLD: {model} point 7 beyond slice",
                    f"REJECT: {model} reject 3 beyond entry cap",
                ]
                return "\n".join(lines)

            def staggered_judge(
                first_model: str, j_prompt: str, _n_models: int = len(models)
            ) -> str:
                idx = int(first_model[1:])
                is_swapped = "Candidate A (swapped)" in j_prompt
                time.sleep(0.008 * ((_n_models - idx) + (0 if is_swapped else 1)))
                score_a = 3.2 + 0.3 * idx + (0.1 if is_swapped else 0.0)
                score_b = 4.9 - 0.25 * idx
                return f"SCORE_A={score_a:.2f} SCORE_B={score_b:.2f}"

            seq_reb, seq_contested = runner._run_anonymous_rebuttal(
                "Parity query", responses, staggered_rebuttal, max_workers=1
            )
            par_reb, par_contested = runner._run_anonymous_rebuttal(
                "Parity query", responses, staggered_rebuttal, max_workers=4
            )
            self.assertEqual(list(par_reb.keys()), list(seq_reb.keys()))
            self.assertEqual(par_reb, seq_reb)
            self.assertEqual(par_contested, seq_contested)
            self.assertLessEqual(len(par_contested), 10)
            for entries in par_reb.values():
                self.assertEqual(len(entries), 6)

            seq_scores, seq_used = runner._run_pairwise_judge(
                "Parity query", responses, staggered_judge, max_workers=1
            )
            par_scores, par_used = runner._run_pairwise_judge(
                "Parity query", responses, staggered_judge, max_workers=4
            )
            self.assertEqual(par_used, seq_used)
            self.assertTrue(par_used)
            self.assertEqual(par_scores, seq_scores)

    def test_rebuttal_and_judge_error_isolation(self) -> None:
        runner = ModelCouncilRunner()
        responses = {
            "m0": "Draft zero with bounded queues.",
            "m1": "Draft one with exponential backoff.",
            "m2": "Draft two with circuit breakers.",
        }

        def failing_rebuttal(model: str, prompt: str) -> str:
            if model == "m1":
                raise RuntimeError("simulated model timeout")
            return f"UPHOLD: {model} solid.\nMISSED: {model} retry jitter."

        rebuttals, contested = runner._run_anonymous_rebuttal(
            "Fault tolerance", responses, failing_rebuttal
        )
        self.assertEqual(list(rebuttals.keys()), ["m0", "m2"])
        self.assertNotIn("m1", rebuttals)
        self.assertEqual(len(contested), 2)

        def failing_judge(first_model: str, j_prompt: str) -> str:
            if first_model == "m0" and "Candidate A (forward)" in j_prompt:
                raise RuntimeError("simulated judge failure")
            return "SCORE_A=4.5 SCORE_B=3.5"

        scores, used = runner._run_pairwise_judge(
            "Fault tolerance", responses, failing_judge
        )
        self.assertTrue(used)
        self.assertEqual(set(scores.keys()), {"m0", "m1", "m2"})

    def test_council_max_workers_bounds_and_single_task_skip(self) -> None:
        runner = ModelCouncilRunner()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PAI_COUNCIL_MAX_WORKERS", None)
            self.assertEqual(runner._resolve_max_workers(), DEFAULT_COUNCIL_MAX_WORKERS)
        for bad_val in ("", "abc", "0", "-5"):
            with patch.dict(os.environ, {"PAI_COUNCIL_MAX_WORKERS": bad_val}):
                self.assertEqual(
                    runner._resolve_max_workers(), DEFAULT_COUNCIL_MAX_WORKERS
                )
        with patch.dict(os.environ, {"PAI_COUNCIL_MAX_WORKERS": "999"}):
            self.assertEqual(
                runner._resolve_max_workers(), _MAX_COUNCIL_WORKERS_HARD_CAP
            )
        self.assertEqual(runner._resolve_max_workers(True), DEFAULT_COUNCIL_MAX_WORKERS)
        self.assertEqual(runner._resolve_max_workers(0), DEFAULT_COUNCIL_MAX_WORKERS)
        self.assertEqual(
            runner._resolve_max_workers(999), _MAX_COUNCIL_WORKERS_HARD_CAP
        )

        # Peak concurrency must stay <= explicit max_workers=2
        lock = threading.Lock()
        active = 0
        peak = 0
        responses = {f"m{i}": f"Answer {i}" for i in range(4)}

        def tracked_rebuttal(model: str, prompt: str) -> str:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.03)
                return f"UPHOLD: {model} ok."
            finally:
                with lock:
                    active -= 1

        runner._run_anonymous_rebuttal(
            "Cap check", responses, tracked_rebuttal, max_workers=2
        )
        self.assertLessEqual(peak, 2)
        self.assertEqual(active, 0)

        # Single-task (<= 1) path must not spawn ThreadPoolExecutor
        with patch.object(
            council,
            "ThreadPoolExecutor",
            side_effect=AssertionError("ThreadPoolExecutor should not be spawned"),
        ):
            reb, cont = runner._run_anonymous_rebuttal(
                "Single model",
                {"only": "Solo draft"},
                lambda m, p: "UPHOLD: solo ok.",
            )
            self.assertIn("only", reb)
            self.assertEqual(cont, [])

            scores, used = runner._run_pairwise_judge(
                "Single model",
                {"only": "Solo draft"},
                lambda m, p: "SCORE_A=5.0 SCORE_B=5.0",
            )
            self.assertEqual(scores, {})
            self.assertFalse(used)


class TestMultiAgentTeamV2(unittest.TestCase):
    def test_domain_classification_separates_software_from_games(self) -> None:
        self.assertEqual(
            MultiAgentTeam._classify_task_domain("Build CCTV drone 3D simulation"),
            "game_simulation",
        )
        self.assertEqual(
            MultiAgentTeam._classify_task_domain(
                "Perform STRIDE threat audit on API bridge"
            ),
            "security_audit",
        )
        self.assertEqual(
            MultiAgentTeam._classify_task_domain(
                "Research comparison between BFS and DFS ToT"
            ),
            "research",
        )
        self.assertEqual(
            MultiAgentTeam._classify_task_domain("Refactor Python CSV exporter module"),
            "software_engineering",
        )

    def test_objective_verify_negative_control_rejects_broken_python(self) -> None:
        bad_blocks = [("app.py", "def broken_func(:\n    return 1\n")]
        ok, issues = MultiAgentTeam._objective_verify_code_blocks(bad_blocks)
        self.assertFalse(ok)
        self.assertTrue(any("SyntaxError" in msg for msg in issues))

        good_blocks = [("app.py", "def ok_func(x: int) -> int:\n    return x + 1\n")]
        ok2, issues2 = MultiAgentTeam._objective_verify_code_blocks(good_blocks)
        self.assertTrue(ok2)
        self.assertEqual(issues2, [])

    def test_collaborative_workflow_general_software_uses_deep_reasoning_and_no_cctv_bleed(
        self,
    ) -> None:
        prompts_seen = []

        def mock_exec(argv):
            p_text = argv[-1] if argv else ""
            prompts_seen.append(p_text)
            if "Lead QA Engineer" in p_text:
                print("VERDICT: PASS — Clean Python module verified.")
            elif "Principal Software Engineer" in p_text:
                print(
                    "### File: calculator.py\n```python\ndef add(a: int, b: int) -> int:\n    return a + b\n\ndef mul(a: int, b: int) -> int:\n    return a * b\n```"
                )
            else:
                print(
                    "Structured engineering analysis <verdict>CONFIRMED</verdict><confidence>0.85</confidence>"
                )
            return 0

        with tempfile.TemporaryDirectory() as td:
            p_dir = Path(td)
            team = MultiAgentTeam(executor=mock_exec)
            res = team.run_collaborative_workflow(
                "Create a clean Python arithmetic utility module",
                active_project_dir=p_dir,
                deep_think=True,
                max_quality_rounds=2,
            )
            self.assertEqual(res["domain"], "software_engineering")
            self.assertIn("calculator.py", res["code_updates"])
            self.assertTrue(res["objective_checks"]["passed"])
            self.assertGreaterEqual(res["crash_summary"]["step_count"], 3)
            self.assertTrue(res["zero_incomplete_leaves"])
            # Ensure CCTV/asphalt prompts did NOT bleed into general software engineering task
            joined_prompts = "\n".join(prompts_seen)
            self.assertNotIn("createProceduralAsphaltTexture", joined_prompts)


class TestCoworkStuckDetectorAndResume(unittest.TestCase):
    def test_watchdog_detects_repetition_timeout_and_confidence_collapse(self) -> None:
        # 1. Repetition loop negative control
        wd_loop = StuckDetectorWatchdog(
            repetition_jaccard_threshold=0.80, max_identical_window=2
        )
        r1 = wd_loop.record_progress(
            1,
            "Try importing config helper from utils module",
            confidence=0.75,
            now=100.0,
        )
        self.assertFalse(r1["stalled"])
        r2 = wd_loop.record_progress(
            1,
            "Try importing config helper from utils module again",
            confidence=0.72,
            now=102.0,
        )
        self.assertTrue(r2["stalled"])
        self.assertEqual(r2["code"], "REPETITION_LOOP")

        # 2. Confidence collapse negative control
        wd_conf = StuckDetectorWatchdog(max_low_conf_streak=2)
        wd_conf.record_progress(
            1, "Attempt alpha failed verification", confidence=0.30, now=100.0
        )
        c2 = wd_conf.record_progress(
            1,
            "Completely different attempt beta still uncertain",
            confidence=0.40,
            now=105.0,
        )
        self.assertTrue(c2["stalled"])
        self.assertEqual(c2["code"], "CONFIDENCE_COLLAPSE")

        # 3. Step timeout heartbeat negative control
        wd_time = StuckDetectorWatchdog(step_timeout_sec=10.0)
        wd_time._last_progress_ts = 100.0
        timed_out, elapsed = wd_time.check_heartbeat(now=125.0)
        self.assertTrue(timed_out)
        self.assertGreater(elapsed, 10.0)

    def test_checkpoint_stall_recovery_and_exact_step_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = CoworkOrchestrator(workspace_path=td)
            orch.storage_dir = Path(td) / "tasks"
            orch.storage_dir.mkdir(parents=True, exist_ok=True)
            orch._tasks.clear()

            task = orch.start_task(
                title="Long Horizon Build",
                goal="Build and test pipeline",
                workspace_dir=td,
                checklist_items=["Analyze", "Implement", "Test"],
                mode="deep",
            )
            orch.update_task_progress(task.task_id, "Step 1 done", completed_step_id=1)
            orch.save_checkpoint(
                task.task_id, step_index=2, notes="Halted before step 2"
            )

            rec = orch.mark_stalled_and_recover(
                task.task_id,
                reason="Repeated identical output on step 2",
                step_index=2,
                branch_id="recovery_1_s2",
                max_recoveries=2,
            )
            self.assertTrue(rec["recovered"])
            self.assertEqual(rec["resume_step_index"], 2)
            self.assertEqual(orch.get_task(task.task_id).status, "STALLED_RECOVERING")

            # Pause and resume preserves exact step checkpoint
            self.assertTrue(orch.pause_task(task.task_id))
            self.assertEqual(orch.get_task(task.task_id).status, "PAUSED")
            resumed = orch.resume_task(task.task_id)
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed.status, "RUNNING")
            self.assertEqual(resumed.checkpoint["step_index"], 2)
            # Step 1 remains completed while steps 2 & 3 await resume
            self.assertTrue(resumed.checklist[0]["completed"])
            self.assertFalse(resumed.checklist[1]["completed"])

            # Negative control: exceeding max_recoveries fails cleanly
            orch.mark_stalled_and_recover(
                task.task_id,
                "Stall 2",
                step_index=2,
                branch_id="rec_2",
                max_recoveries=2,
            )
            rec3 = orch.mark_stalled_and_recover(
                task.task_id,
                "Stall 3",
                step_index=2,
                branch_id="rec_3",
                max_recoveries=2,
            )
            self.assertFalse(rec3["recovered"])
            self.assertEqual(rec3["status"], "FAILED")

    def test_negative_control_quality_gate_rejects_broken_deliverable_or_open_leaves(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = CoworkOrchestrator(workspace_path=td)
            orch.storage_dir = Path(td) / "tasks"
            orch.storage_dir.mkdir(parents=True, exist_ok=True)
            orch._tasks.clear()

            task = orch.start_task(
                "Check Quality Gate",
                "Verify deliverable gate",
                workspace_dir=td,
                checklist_items=["Step 1"],
            )
            orch.update_task_progress(task.task_id, "Done", completed_step_id=1)

            bad_py = Path(td) / "broken.py"
            bad_py.write_text("def broken(:\n    pass\n", encoding="utf-8")
            task.deliverables.append(
                {"name": "broken.py", "path": str(bad_py), "type": "python"}
            )

            g = ThoughtGraph(goal="Open leaf test", storage_dir=Path(td))
            g.add_node("Still undecided", verdict="PENDING")
            task.graph_path = str(g.save("bad_graph.json"))
            task.quality_score = 0.85

            ok, issues = orch.verify_task_quality(task.task_id)
            self.assertFalse(ok)
            self.assertTrue(
                any("Syntax error" in i or "syntax error" in i.lower() for i in issues)
            )
            self.assertTrue(any("Zero-Incomplete-Leaves" in i for i in issues))


if __name__ == "__main__":
    unittest.main()
