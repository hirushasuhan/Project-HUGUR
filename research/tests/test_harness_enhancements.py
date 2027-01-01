"""Answer contracts, bounded recursive learning and Cowork completion controls."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from . import _bootstrap  # noqa: F401

from research import cowork, ephemeral_policy, skill_learner, thinking_engine
from research.plugin_manager import PluginBundleManager


class HarnessEnhancementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = PluginBundleManager(
            self.root / "plugins.json", self.root / "plugins"
        )
        self.distiller = skill_learner.SkillDistiller(self.manager)

    def test_answer_profiles_cli_and_desktop(self):
        from desktop.bridge.chat_pipeline import _parse_inference_params
        from research.pai import build_parser

        args = build_parser().parse_args(
            ["chat", "Compare options", "--answer-profile", "research"]
        )
        self.assertEqual(args.answer_profile, "research")
        self.assertEqual(
            _parse_inference_params({"answer_profile": "research"})["answer_profile"],
            "research",
        )
        self.assertEqual(
            _parse_inference_params({"answer_profile": ["bad"]})["answer_profile"],
            "chat",
        )
        for profile in ("grounded", "research"):
            prompt = thinking_engine.format_cognitive_system_prompt(
                "today", answer_profile=profile
            )
            self.assertIn("<answer_contract>", prompt)
            self.assertIn("Live web verification is unavailable", prompt)
        plain = thinking_engine.format_cognitive_system_prompt("today")
        self.assertNotIn("<answer_contract>", plain)
        self.assertNotIn(
            "<answer_contract>",
            thinking_engine.format_cognitive_system_prompt(
                "today", answer_profile="bad"
            ),
        )

    def test_recursive_memory_retries_and_ephemeral_exclusion(self):
        with self.assertRaises(ValueError):
            self.distiller.record_instinct(
                "after tests",
                "Record verified test evidence",
                source_event_id="ghp_" + "X" * 36,
            )
        with patch.object(
            self.distiller, "_instincts_path", return_value=self.root / "instincts.json"
        ):
            first = self.distiller.record_instinct(
                "after tests",
                "Record verified test evidence",
                project_path=str(self.root),
                source_event_id="job_1",
            )
            repeated = self.distiller.record_instinct(
                "after tests",
                "Record verified test evidence",
                project_path=str(self.root),
                source_event_id="job_1",
            )
            self.assertEqual(first.evidence_count, repeated.evidence_count)
            second = self.distiller.record_instinct(
                "after tests",
                "Record verified test evidence",
                project_path=str(self.root),
                source_event_id="job_2",
            )
            self.assertEqual(second.evidence_count, 2)
            before = (self.root / "instincts.json").read_bytes()
            with ephemeral_policy.ephemeral_context(True, "ephemeral-test"):
                self.assertIsNone(
                    self.distiller.record_instinct(
                        "after tests", "Record verified test evidence"
                    )
                )
                self.assertFalse(
                    self.distiller.optimize_skill_with_autoresearch(
                        "demo",
                        lambda *_: self.fail("Model called in ephemeral session"),
                    )["success"]
                )
            self.assertEqual(before, (self.root / "instincts.json").read_bytes())

    def create_skill(self):
        ok, _ = self.manager.save_plugin(
            {
                "id": "sample",
                "name": "Sample",
                "skill_prompt": "# Sample\nFollow the deployment workflow.",
            },
            save_bundle_dir=True,
        )
        self.assertTrue(ok)

    @staticmethod
    def optimizer_model(system, user):
        if "strict binary skill evaluator" in system:
            return True, "PASS PASS PASS" if "IMPROVED" in user else "FAIL FAIL FAIL"
        if "Analyst agent" in system:
            return True, "Add verification requirements"
        if "Mutator agent" in system:
            return (
                True,
                "# Sample\nFollow IMPROVED deployment verification requirements.",
            )
        return True, "IMPROVED result" if "IMPROVED" in system else "baseline result"

    def test_optimizer_proposal_held_out_and_budget(self):
        self.create_skill()
        result = self.distiller.optimize_skill_with_autoresearch(
            "sample", self.optimizer_model, apply_changes=False
        )
        self.assertTrue(result["improved"])
        self.assertFalse(result["applied"])
        self.assertNotIn(
            "IMPROVED", self.manager.load_all_custom_plugins()[0]["skill_prompt"]
        )
        tiny = self.distiller.optimize_skill_with_autoresearch(
            "sample", self.optimizer_model, max_model_calls=2
        )
        self.assertLessEqual(tiny["model_calls"], 2)
        self.assertFalse(tiny["improved"])
        overlap = self.distiller.optimize_skill_with_autoresearch(
            "sample",
            self.optimizer_model,
            scenarios=["same"],
            held_out_scenarios=["same"],
        )
        self.assertFalse(overlap["success"])

    def test_optimizer_rejects_held_out_regression(self):
        self.create_skill()

        def model(system, user):
            if "strict binary skill evaluator" in system and "heldout" in user:
                return (
                    True,
                    "FAIL FAIL FAIL" if "IMPROVED" in user else "PASS PASS PASS",
                )
            return self.optimizer_model(system, user)

        result = self.distiller.optimize_skill_with_autoresearch(
            "sample", model, held_out_scenarios=["heldout"]
        )
        self.assertFalse(result["improved"])
        self.assertFalse(result["applied"])

    def test_cowork_completion_verifies_files_and_preserves_cancellation(self):
        with patch.object(Path, "home", return_value=self.root):
            orchestrator = cowork.CoworkOrchestrator(str(self.root))
        task = orchestrator.start_task(
            "Build", "Validate artifacts", checklist_items=["Inspect", "Verify"]
        )
        missing = {"path": "missing.json", "name": "missing.json"}
        self.assertFalse(orchestrator.complete_task(task.task_id, "done", [missing]))
        self.assertEqual(task.status, "RUNNING")
        output = self.root / "result.json"
        output.write_text("broken", encoding="utf-8")
        artifact = {"path": str(output), "name": "result.json"}
        self.assertFalse(orchestrator.complete_task(task.task_id, "done", [artifact]))
        output.write_text('{"ok": true}', encoding="utf-8")
        self.assertTrue(orchestrator.complete_task(task.task_id, "done", [artifact]))
        self.assertTrue(orchestrator.complete_task(task.task_id, "done", [artifact]))
        self.assertEqual(len(task.deliverables), 1)
        cancelled = orchestrator.start_task("Cancel", "Stop safely")
        orchestrator.cancel_task(cancelled.task_id)
        self.assertFalse(orchestrator.complete_task(cancelled.task_id, "late result"))
        self.assertEqual(cancelled.status, "CANCELLED")

    def test_cowork_rejects_outside_workspace_and_nonfinite_quality(self):
        workspace = self.root / "project"
        workspace.mkdir()
        with patch.object(Path, "home", return_value=self.root):
            orchestrator = cowork.CoworkOrchestrator(str(workspace))
        task = orchestrator.start_task("Build", "Verify outputs")
        outside = self.root / "outside.json"
        outside.write_text("{}")
        self.assertFalse(
            orchestrator.complete_task(task.task_id, "done", [{"path": str(outside)}])
        )
        task.quality_score = float("nan")
        self.assertFalse(orchestrator.complete_task(task.task_id, "done"))

    def test_cowork_workspace_alias_accepts_files_but_rejects_escape(self):
        workspace = self.root / "project"
        (workspace / "alias").mkdir(parents=True)
        aliased = workspace / "alias" / ".."
        output = workspace / "result.json"
        output.write_text('{"ok":true}', encoding="utf-8")
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        with patch.object(Path, "home", return_value=self.root):
            orchestrator = cowork.CoworkOrchestrator(str(aliased))
        for artifact in ("result.json", str(output), str(aliased / "result.json")):
            with self.subTest(artifact=artifact):
                task = orchestrator.start_task("Alias", "Verify file")
                self.assertTrue(
                    orchestrator.complete_task(
                        task.task_id, "done", [{"path": artifact}]
                    )
                )
        for artifact in (str(outside), "../outside.json"):
            with self.subTest(artifact=artifact):
                task = orchestrator.start_task("Escape", "Reject file")
                self.assertFalse(
                    orchestrator.complete_task(
                        task.task_id, "done", [{"path": artifact}]
                    )
                )
                self.assertEqual(task.status, "RUNNING")

    def test_cowork_combined_lexical_and_canonical_workspace_aliases(self):
        workspace = self.root / "canonical-project"
        workspace.mkdir()
        canonical = workspace.resolve()
        (canonical / "result.json").write_text("{}", encoding="utf-8")
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        lexical = self.root / "SHORT~1" / "alias" / ".."
        normalized = Path(os.path.abspath(lexical))
        original_resolve = Path.resolve

        def resolve_alias(path, *args, **kwargs):
            if path in (lexical, normalized):
                return canonical
            return original_resolve(path, *args, **kwargs)

        with (
            patch.object(Path, "home", return_value=self.root),
            patch.object(Path, "resolve", new=resolve_alias),
        ):
            orchestrator = cowork.CoworkOrchestrator(str(lexical))
            for artifact in (
                "result.json",
                str(lexical / "result.json"),
                str(normalized / "result.json"),
                str(canonical / "result.json"),
            ):
                with self.subTest(artifact=artifact):
                    task = orchestrator.start_task("Alias", "Verify file")
                    self.assertTrue(
                        orchestrator.complete_task(
                            task.task_id, "done", [{"path": artifact}]
                        )
                    )
            for artifact in (
                str(outside.resolve()),
                str(normalized / ".." / "outside.json"),
                "../outside.json",
            ):
                with self.subTest(artifact=artifact):
                    task = orchestrator.start_task("Escape", "Reject file")
                    self.assertFalse(
                        orchestrator.complete_task(
                            task.task_id, "done", [{"path": artifact}]
                        )
                    )
                    self.assertEqual(task.status, "RUNNING")

    def test_team_scopes_skills_and_uses_distinct_run_ids(self):
        from research import multi_agent

        distiller = MagicMock()
        distiller.build_skills_context.return_value = ("Project-specific skill", [])
        with patch.object(Path, "home", return_value=self.root):
            team = multi_agent.MultiAgentTeam(
                model_name="test-model",
                executor=lambda _: 0,
                output_fn=MagicMock(
                    side_effect=RuntimeError("stop before model calls")
                ),
            )
            team.control_plane = None
            with patch.object(
                multi_agent, "_get_default_skill_distiller", return_value=distiller
            ):
                run_ids = []
                for _ in range(2):
                    with self.assertRaisesRegex(
                        RuntimeError, "stop before model calls"
                    ):
                        team.run_collaborative_workflow(
                            "Inspect deployment",
                            active_project_dir=self.root,
                            deep_think=False,
                        )
                    run_ids.append(team._sprint_run_id)
        self.assertNotEqual(*run_ids)
        self.assertEqual(
            distiller.build_skills_context.call_args.kwargs["project_path"],
            str(self.root),
        )

    def test_failed_completion_write_restores_running_state(self):
        with patch.object(Path, "home", return_value=self.root):
            orchestrator = cowork.CoworkOrchestrator(str(self.root))
        task = orchestrator.start_task("Build", "Verify outputs")
        with patch.object(orchestrator, "_save_task", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                orchestrator.complete_task(task.task_id, "done")
        self.assertEqual(task.status, "RUNNING")
        self.assertEqual(task.result_summary, "")

    def test_optimizer_rejects_invalid_held_out_inputs(self):
        self.create_skill()
        result = self.distiller.optimize_skill_with_autoresearch(
            "sample", self.optimizer_model, held_out_scenarios=[["invalid"]]
        )
        self.assertFalse(result["success"])
