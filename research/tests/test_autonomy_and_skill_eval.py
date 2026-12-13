"""Tests & T47 Negative Controls for Closed-Loop Desktop Verifier, Webapp Verifier & Skill Eval."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import desktop_orchestrator
import desktop_verifier
import skill_eval
import webapp_verifier


def _fake_api_key() -> str:
    return "sk-" + ("K" * 32)


class TestAutonomousDesktopAndWebVerifiers(unittest.TestCase):
    def test_coordinate_dpi_transform_and_electron_vision_trigger(self) -> None:
        sx, sy = desktop_verifier.screenshot_to_screen_coords(
            640,
            360,
            {"width": 1280, "height": 720, "orig_width": 1920, "orig_height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        )
        self.assertEqual((sx, sy), (960, 540))

        # Electron/Chrome with >=8 wrapper elements STILL triggers Visual grounding!
        electron_state = {
            "foreground": {"title": "New Tab - Google Chrome", "process": "chrome.exe"},
            "elements": [
                {"id": f"e{i}", "type": "Pane", "name": "", "cx": 100, "cy": 100}
                for i in range(12)
            ],
        }
        self.assertTrue(desktop_verifier.needs_visual_grounding(electron_state))

    def test_action_delta_verifier_and_stall_pivot_controller(self) -> None:
        pre = {
            "foreground": {"title": "App", "process": "app.exe"},
            "elements": [{"type": "Button", "name": "Run", "cx": 50, "cy": 50}],
        }
        same = {
            "foreground": {"title": "App", "process": "app.exe"},
            "elements": [{"type": "Button", "name": "Run", "cx": 50, "cy": 50}],
        }
        changed = {
            "foreground": {"title": "App - Running", "process": "app.exe"},
            "elements": [{"type": "Button", "name": "Stop", "cx": 50, "cy": 50}],
        }

        res_same = desktop_verifier.ActionDeltaVerifier.verify_action_delta(
            "click", pre, same
        )
        self.assertFalse(res_same.delta_confirmed)
        self.assertEqual(res_same.recommended_pivot, "zoom_vision")

        res_chg = desktop_verifier.ActionDeltaVerifier.verify_action_delta(
            "click", pre, changed
        )
        self.assertTrue(res_chg.delta_confirmed)

        piv = desktop_verifier.StuckPivotController(max_stalls=3)
        s1, ab1 = piv.record("click:50,50", False)
        self.assertEqual(s1, "zoom_vision")
        self.assertFalse(ab1)
        s2, ab2 = piv.record("click:50,50", False)
        self.assertEqual(s2, "keyboard_nav")
        self.assertFalse(ab2)
        s3, ab3 = piv.record("click:50,50", False)
        self.assertEqual(s3, "abort_stall")
        self.assertTrue(ab3)

    def test_negative_control_t47_pauses_credential_window_and_blocks_ssrf_webapp(
        self,
    ) -> None:
        self.assertTrue(
            desktop_verifier.CredentialGuard.is_sensitive_window(
                "My Vault - 1Password", "1Password.exe"
            )
        )
        self.assertTrue(
            desktop_verifier.CredentialGuard.is_sensitive_window(
                "Editing .env - Notepad", "notepad.exe"
            )
        )
        self.assertFalse(
            desktop_verifier.CredentialGuard.is_sensitive_window(
                "Untitled - Notepad", "notepad.exe"
            )
        )

        ctrl = MagicMock()
        ctrl.is_available.return_value = True
        ctrl.get_state.return_value = {
            "foreground": {"title": "KeePassXC Database", "process": "KeePassXC.exe"},
            "elements": [],
            "windows": [],
        }
        orch = desktop_orchestrator.DesktopOrchestrator(
            controller=ctrl,
            plan_fn=lambda _: '{"action":"done"}',
            vision_fn=lambda p, b: "x",
        )
        res = orch.run_goal("Check my app", max_steps=5)
        self.assertEqual(res.status, "pending_confirmation")
        self.assertFalse(ctrl.capture_screenshot.called)

        # SSRF negative controls: metadata IP & private LAN blocked in webapp verifier
        rep_meta = webapp_verifier.verify_live_webapp(
            "http://169.254.169.254/latest/meta-data/"
        )
        self.assertFalse(rep_meta.ok)
        self.assertEqual(rep_meta.engine, "blocked")

        rep_lan = webapp_verifier.verify_live_webapp("http://192.168.1.10:3000/")
        self.assertFalse(rep_lan.ok)
        self.assertEqual(rep_lan.engine, "blocked")

    def test_orchestrator_aborts_on_repeated_zero_delta_clicks(self) -> None:
        ctrl = MagicMock()
        ctrl.is_available.return_value = True
        static_state = {
            "screen": {"width": 1920, "height": 1080},
            "foreground": {"title": "Stuck Modal", "process": "app.exe"},
            "elements": [
                {"id": "b1", "type": "Button", "name": "Ok", "cx": 400, "cy": 400}
            ],
            "windows": [],
        }
        ctrl.get_state.return_value = static_state
        ctrl.mouse_click.return_value = {"ok": True}
        orch = desktop_orchestrator.DesktopOrchestrator(
            controller=ctrl,
            plan_fn=lambda _p: (
                '{"action": "click", "params": {"x": 400, "y": 400}, "reason": "click Ok"}'
            ),
        )
        res = orch.run_goal("Close modal", max_steps=15)
        self.assertEqual(res.status, "aborted")
        self.assertEqual(res.error, "desktop_loop_stalled")
        self.assertEqual(len(res.steps), 3)


class TestSkillEvalGraderAndTriggerOptimizer(unittest.TestCase):
    def test_dual_grader_blind_ab_and_critique_detection(self) -> None:
        assertions = [
            "Output includes `TokenBucketLimiter`",
            "Explains rate refill logic",
            "Output mentions Python",
        ]
        good = "Implemented TokenBucketLimiter class in Python with smooth token refill logic."
        base = "Written in Python without structured throttling."
        run_w = skill_eval.SkillGrader.grade_output(
            good, assertions, configuration="with_skill", baseline_output=base
        )
        self.assertEqual(run_w.pass_rate, 1.0)
        self.assertTrue(any("Non-discriminating" in c for c in run_w.eval_critique))

        blind = skill_eval.SkillGrader.blind_ab_compare(good, base, assertions)
        self.assertEqual(blind["winner"], "with_skill")
        self.assertGreater(blind["delta"], 0.3)

    def test_trigger_optimizer_suppresses_near_misses_and_blocks_unsafe_skills(
        self,
    ) -> None:
        pos = [
            "Create formatted docx proposal document",
            "Edit OOXML paragraphs inside word docx file",
            "Build clean docx report with tables",
            "Generate Word docx invoice template",
            "Validate unpacked docx XML structure",
        ]
        neg = [
            "Explain Python GIL threading basics",
            "Flush Windows DNS resolver cache",
            "Analyze sales CSV spreadsheet using pandas",
            "Fix React canvas animation loop",
            "Convert PDF invoice to markdown text",
        ]
        report = skill_eval.TriggerOptimizer.optimize_skill_description(
            "docx_craft",
            "Create, edit, and validate structured Word docx documents and OOXML templates.",
            positive_queries=pos,
            negative_near_miss_queries=neg,
        )
        self.assertTrue(report.passed_slo)
        self.assertLessEqual(report.false_positive_rate, 0.03)

        # Negative control: secret-bearing description rejected fail-closed
        with self.assertRaises(ValueError):
            skill_eval.TriggerOptimizer.optimize_skill_description(
                "bad_skill",
                f"Use token {_fake_api_key()} everywhere",
                positive_queries=pos,
                negative_near_miss_queries=neg,
            )


if __name__ == "__main__":
    unittest.main()
