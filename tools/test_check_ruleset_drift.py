#!/usr/bin/env python3
"""Unit tests and negative controls for tools/check_ruleset_drift.py."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_ruleset_drift as drift  # noqa: E402

SPEC_PATH = REPO_ROOT / ".github" / "rulesets" / "master-ci-gate.json"
SCRIPT_PATH = REPO_ROOT / "tools" / "check_ruleset_drift.py"


class TestCheckRulesetDrift(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))

    def _make_matching_live_ruleset(self) -> dict:
        live = copy.deepcopy(self.spec)
        live["id"] = 4242
        return live

    def _run_cli(
        self,
        live_payload: object | None,
        extra_args: list[str] | None = None,
        env_overrides: dict[str, str | None] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_path = Path(tmpdir) / "summary.md"
            cmd = [sys.executable, str(SCRIPT_PATH), "--spec", str(SPEC_PATH)]
            if live_payload is not None:
                live_path = Path(tmpdir) / "live.json"
                live_path.write_text(json.dumps(live_payload), encoding="utf-8")
                cmd.extend(["--live-rulesets-file", str(live_path)])
            if extra_args:
                cmd.extend(extra_args)

            env = dict(os.environ)
            env["GITHUB_STEP_SUMMARY"] = str(summary_path)
            if env_overrides:
                for key, val in env_overrides.items():
                    if val is None:
                        env.pop(key, None)
                    else:
                        env[key] = val

            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            summary = (
                summary_path.read_text(encoding="utf-8")
                if summary_path.exists()
                else ""
            )
            return proc, summary

    def test_positive_control_matching_active_ruleset_passes(self) -> None:
        live = self._make_matching_live_ruleset()
        proc, summary = self._run_cli([live])
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected pass, got stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )
        self.assertIn("**Status:** PASS", proc.stdout)
        self.assertIn("**Status:** PASS", summary)

    def test_negative_control_empty_rulesets_fails(self) -> None:
        proc, summary = self._run_cli([])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("No branch rulesets found", proc.stdout)
        self.assertIn("**Status:** FAIL", summary)

    def test_negative_control_omitted_desktop_ci_gate_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        for rule in live["rules"]:
            if rule["type"] == "required_status_checks":
                rule["parameters"]["required_status_checks"] = [{"context": "ci-gate"}]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Desktop CI Gate", proc.stdout)

    def test_negative_control_omitted_ci_gate_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        for rule in live["rules"]:
            if rule["type"] == "required_status_checks":
                rule["parameters"]["required_status_checks"] = [
                    {"context": "Desktop CI Gate"}
                ]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ci-gate", proc.stdout)

    def test_negative_control_added_bypass_actor_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        live["bypass_actors"] = [
            {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}
        ]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("bypass_actors must be empty", proc.stdout)

    def test_negative_control_inactive_enforcement_fails(self) -> None:
        for mode in ("evaluate", "disabled"):
            with self.subTest(enforcement=mode):
                live = self._make_matching_live_ruleset()
                live["enforcement"] = mode
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("enforcement mismatch", proc.stdout)

    def test_negative_control_missing_build_stage_ref_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        live["conditions"]["ref_name"]["include"] = [
            "~DEFAULT_BRANCH",
            "refs/heads/master",
        ]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("refs/heads/build-stage", proc.stdout)

    def test_negative_control_excluded_protected_ref_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        live["conditions"]["ref_name"]["exclude"] = ["refs/heads/build-stage"]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ref_name.exclude", proc.stdout)

    def test_negative_control_disabled_review_or_strict_policy_fails(self) -> None:
        for field in ("require_code_owner_review", "dismiss_stale_reviews_on_push"):
            with self.subTest(field=field):
                live = self._make_matching_live_ruleset()
                for rule in live["rules"]:
                    if rule["type"] == "pull_request":
                        rule["parameters"][field] = False
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(field, proc.stdout)

        with self.subTest(field="strict_required_status_checks_policy"):
            live = self._make_matching_live_ruleset()
            for rule in live["rules"]:
                if rule["type"] == "required_status_checks":
                    rule["parameters"]["strict_required_status_checks_policy"] = False
            proc, _ = self._run_cli([live])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("strict_required_status_checks_policy", proc.stdout)

    def test_negative_control_missing_deletion_or_non_fast_forward_rule_fails(
        self,
    ) -> None:
        for rule_type in ("deletion", "non_fast_forward"):
            with self.subTest(rule_type=rule_type):
                live = self._make_matching_live_ruleset()
                live["rules"] = [r for r in live["rules"] if r["type"] != rule_type]
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(f"missing required rule: {rule_type!r}", proc.stdout)

    def test_negative_control_missing_token_fails_closed(self) -> None:
        proc, _ = self._run_cli(
            None,
            extra_args=["--repo", "hirushasuhan/Project-HUGUR"],
            env_overrides={"RULESET_AUDIT_TOKEN": None},
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("RULESET_AUDIT_TOKEN", proc.stderr)

    def test_api_base_url_validation_rejects_non_https_and_untrusted_host(self) -> None:
        with self.assertRaises(ValueError):
            drift._validate_api_base("http://api.github.com")
        with self.assertRaises(ValueError):
            drift._validate_api_base("https://evil.example.com")
        self.assertEqual(
            drift._validate_api_base("https://api.github.com/"),
            "https://api.github.com",
        )


if __name__ == "__main__":
    unittest.main()
