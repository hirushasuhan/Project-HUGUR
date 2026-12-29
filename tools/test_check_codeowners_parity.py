#!/usr/bin/env python3
"""Unit and negative-control tests for tools/check_codeowners_parity.py.

Verifies positive parity on the live repository as well as fail-closed negative
controls required by AGENTS.md and docs/DEFINITION_OF_DONE.md:
  - Removing a required security-boundary rule from CODEOWNERS fails closed.
  - Adding an uncovered tracked file matching TRIGGER_RULES fails closed.
  - Unassigning ownership with a later empty-owner rule fails closed.
  - Referencing a nonexistent path (e.g. desktop/src-tauri/capabilities/) fails closed.
  - Missing CODEOWNERS file or git ls-files failure fails closed.
"""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import check_codeowners_parity as parity  # noqa: E402


class TestCodeownersPatternMatching(unittest.TestCase):
    def test_anchored_file_and_directory_rules(self) -> None:
        rules = parity.parse_codeowners(
            "\n".join(
                [
                    "# comment",
                    "/docs/CONSTITUTION.md @hirushasuhan",
                    "/.github/workflows/ @hirushasuhan",
                    "/core/ @hirushasuhan",
                ]
            )
        )
        self.assertEqual(
            parity.resolve_owners(rules, "docs/CONSTITUTION.md"), ("@hirushasuhan",)
        )
        self.assertEqual(
            parity.resolve_owners(rules, "nested/docs/CONSTITUTION.md"), ()
        )
        self.assertEqual(
            parity.resolve_owners(rules, ".github/workflows/windows-ci.yml"),
            ("@hirushasuhan",),
        )
        self.assertEqual(
            parity.resolve_owners(rules, ".github/workflows_extra/foo.yml"), ()
        )
        self.assertEqual(
            parity.resolve_owners(rules, "core/pai_core_ext/src/lib.rs"),
            ("@hirushasuhan",),
        )

    def test_last_match_wins_and_unowned_override(self) -> None:
        rules = parity.parse_codeowners(
            "\n".join(
                [
                    "/research/ @hirushasuhan",
                    "/research/sandbox_win32.py @otheruser",
                    "/research/sandbox_linux.py",
                ]
            )
        )
        self.assertEqual(
            parity.resolve_owners(rules, "research/updater.py"), ("@hirushasuhan",)
        )
        self.assertEqual(
            parity.resolve_owners(rules, "research/sandbox_win32.py"), ("@otheruser",)
        )
        self.assertEqual(parity.resolve_owners(rules, "research/sandbox_linux.py"), ())

    def test_wildcards_and_inline_comments(self) -> None:
        rules = parity.parse_codeowners(
            "\n".join(
                [
                    "*.rs @hirushasuhan # inline comment",
                    "/desktop/**/capabilities.json @hirushasuhan",
                ]
            )
        )
        self.assertEqual(
            parity.resolve_owners(rules, "core/src/ed25519.rs"), ("@hirushasuhan",)
        )
        self.assertEqual(
            parity.resolve_owners(
                rules, "desktop/src-tauri/gen/schemas/capabilities.json"
            ),
            ("@hirushasuhan",),
        )


class TestLiveRepositoryParity(unittest.TestCase):
    def test_live_repo_passes_full_codeowners_parity(self) -> None:
        codeowners_path = REPO_ROOT / ".github" / "CODEOWNERS"
        codeowners_text = codeowners_path.read_text(encoding="utf-8")
        tracked_files = parity.list_tracked_files(REPO_ROOT)

        # Ensure check_codeowners_parity.py itself is treated as tracked even
        # before the first git add in a fresh working tree.
        if "tools/check_codeowners_parity.py" not in tracked_files:
            tracked_files = [*tracked_files, "tools/check_codeowners_parity.py"]

        report = parity.evaluate_parity(codeowners_text, tracked_files)
        self.assertTrue(
            report.passed,
            f"Live CODEOWNERS parity failed: {report.errors}",
        )
        self.assertEqual(report.core_covered, report.core_total)
        self.assertGreaterEqual(report.core_total, 47)
        self.assertEqual(report.trigger_covered, report.trigger_total)
        self.assertGreaterEqual(report.trigger_total, 145)
        self.assertEqual(report.dead_rules, [])
        self.assertEqual(report.uncovered_governance, [])
        self.assertEqual(report.unprotected_workflow_gates, {})
        self.assertGreaterEqual(report.workflow_gates_total, 14)
        self.assertEqual(report.workflow_gates_protected, report.workflow_gates_total)

        # Confirm REQUIRED_GOVERNANCE_PATHS derives from check_trust_root.py
        from tools import check_trust_root

        for path in (
            *check_trust_root.REQUIRED_CODEOWNERS_PATHS,
            *check_trust_root.PROTECTED_TRUST_ROOT_FILES,
        ):
            self.assertIn(path, parity.REQUIRED_GOVERNANCE_PATHS)

        # Confirm nonexistent Tauri path is never referenced.
        self.assertNotIn("desktop/src-tauri/capabilities/", codeowners_text)
        self.assertIn(
            "/desktop/src-tauri/gen/schemas/capabilities.json", codeowners_text
        )
        self.assertIn("/desktop/src-tauri/tauri.conf.json", codeowners_text)

        rules = parity.parse_codeowners(codeowners_text)
        for gate_script in (
            "tools/detect_desktop_ci_changes.py",
            "tools/check_ruleset_drift.py",
            "tools/apply_ruleset.py",
            "tools/check_subprocess_win32.py",
            "tools/check_release_version.py",
            "tools/playwright_test_helper.py",
            "tools/windows_parity_run.py",
        ):
            with self.subTest(gate_script=gate_script):
                self.assertEqual(
                    parity.resolve_owners(rules, gate_script),
                    ("@hirushasuhan",),
                )

        rich_bundle_files = [
            f for f in tracked_files if f.startswith("desktop/rich_bundle/")
        ]
        self.assertGreaterEqual(len(rich_bundle_files), 5)
        for rich_file in rich_bundle_files:
            with self.subTest(rich_bundle_file=rich_file):
                self.assertEqual(
                    parity.resolve_owners(rules, rich_file),
                    ("@hirushasuhan",),
                )


class TestCodeownersParityNegativeControls(unittest.TestCase):
    def setUp(self) -> None:
        self.codeowners_text = (REPO_ROOT / ".github" / "CODEOWNERS").read_text(
            encoding="utf-8"
        )
        self.tracked_files = parity.list_tracked_files(REPO_ROOT)
        if "tools/check_codeowners_parity.py" not in self.tracked_files:
            self.tracked_files = [
                *self.tracked_files,
                "tools/check_codeowners_parity.py",
            ]

    def test_removing_any_newly_protected_gate_file_from_codeowners_fails_closed(
        self,
    ) -> None:
        gate_files = (
            "tools/detect_desktop_ci_changes.py",
            "tools/check_ruleset_drift.py",
            "tools/check_subprocess_win32.py",
            "tools/check_release_version.py",
            "desktop/scripts/validate_tauri_config.py",
            "pyproject.toml",
            ".stylelintrc.json",
        )
        for gate_file in gate_files:
            with self.subTest(gate_file=gate_file):
                mutated = "\n".join(
                    line
                    for line in self.codeowners_text.splitlines()
                    if not line.strip().startswith(f"/{gate_file} ")
                )
                report = parity.evaluate_parity(mutated, self.tracked_files)
                self.assertFalse(
                    report.passed,
                    f"Removing {gate_file} from CODEOWNERS must fail closed",
                )
                self.assertIn(gate_file, report.uncovered_governance)

    def test_unregistered_workflow_gate_script_fails_closed(self) -> None:
        synthetic_workflow = "\n".join(
            [
                "name: Synthetic CI",
                "on: [pull_request]",
                "jobs:",
                "  gate:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - name: Run unregistered gate",
                "        run: |",
                "          python tools/check_unregistered_gate.py --strict",
                "          python3 desktop/scripts/check_unregistered_desktop.py",
            ]
        )
        report = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={"synthetic-ci.yml": synthetic_workflow},
        )
        self.assertFalse(
            report.passed,
            "Unregistered workflow gate script invocation must fail closed",
        )
        self.assertIn(
            "tools/check_unregistered_gate.py",
            report.unprotected_workflow_gates,
        )
        self.assertEqual(
            report.unprotected_workflow_gates["tools/check_unregistered_gate.py"],
            ["synthetic-ci.yml"],
        )
        self.assertIn(
            "desktop/scripts/check_unregistered_desktop.py",
            report.unprotected_workflow_gates,
        )
        self.assertTrue(
            any("PROTECTED_TRUST_ROOT_FILES" in err for err in report.errors),
            report.errors,
        )

    def test_workflow_lint_config_and_exempt_scripts_handling(self) -> None:
        synthetic_workflow = "\n".join(
            [
                "name: Lint & Test Workflow",
                "on:",
                "  pull_request:",
                "    paths:",
                "      - 'tools/apply_ruleset.py'",
                "jobs:",
                "  lint:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - run: ruff check .",
                "      - run: ./tools/stylelint/node_modules/.bin/stylelint 'desktop/ui/**/*.css'",
                "      - run: python -m unittest tools/test_unlisted_unit_suite.py -v",
                "      - run: node tools/test_unlisted_js_suite.js",
            ]
        )
        # Positive control: lint configs are protected, unit tests and paths: entries are exempt.
        report_pass = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={"lint-and-test.yml": synthetic_workflow},
        )
        self.assertTrue(report_pass.passed, report_pass.errors)
        self.assertEqual(report_pass.workflow_gates_total, 2)
        self.assertEqual(report_pass.workflow_gates_protected, 2)
        self.assertEqual(report_pass.unprotected_workflow_gates, {})

        # Negative control: omitting pyproject.toml and .stylelintrc.json from protected files fails closed.
        reduced_protected = tuple(
            p
            for p in parity.check_trust_root.PROTECTED_TRUST_ROOT_FILES
            if p not in ("pyproject.toml", ".stylelintrc.json")
        )
        report_fail = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={"lint-and-test.yml": synthetic_workflow},
            protected_trust_root_files=reduced_protected,
        )
        self.assertFalse(report_fail.passed)
        self.assertIn("pyproject.toml", report_fail.unprotected_workflow_gates)
        self.assertIn(".stylelintrc.json", report_fail.unprotected_workflow_gates)

    def test_empty_workflows_map_fails_closed(self) -> None:
        report = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={},
        )
        self.assertFalse(report.passed, "Empty workflow set must fail closed")
        self.assertTrue(
            any("No workflow YAML files" in err for err in report.errors),
            report.errors,
        )

    def test_removing_core_boundary_rule_fails_closed(self) -> None:
        mutated = "\n".join(
            line
            for line in self.codeowners_text.splitlines()
            if not line.strip().startswith("/research/sandbox_win32.py ")
        )
        report = parity.evaluate_parity(mutated, self.tracked_files)
        self.assertFalse(
            report.passed,
            "Removing a core boundary rule from CODEOWNERS must fail closed",
        )
        self.assertIn("Win32 and Linux sandboxing", report.uncovered_core)
        self.assertIn(
            "research/sandbox_win32.py",
            report.uncovered_core["Win32 and Linux sandboxing"],
        )
        self.assertIn("research/sandbox_win32.py", report.uncovered_trigger)

    def test_adding_uncovered_trigger_rules_file_fails_closed(self) -> None:
        # Simulate a new file matched by TRIGGER_RULES (`research/net_guard.py`
        # removed from CODEOWNERS or a new file under a glob-matched pattern).
        mutated_codeowners = "\n".join(
            line
            for line in self.codeowners_text.splitlines()
            if not line.strip().startswith("/desktop/ui/ ")
        )
        tracked_with_new = [*self.tracked_files, "desktop/ui/new_panel.js"]
        report = parity.evaluate_parity(mutated_codeowners, tracked_with_new)
        self.assertFalse(
            report.passed,
            "Uncovered TRIGGER_RULES tracked file must fail closed",
        )
        self.assertIn("desktop/ui/new_panel.js", report.uncovered_trigger)

    def test_removing_rich_bundle_from_codeowners_fails_closed(self) -> None:
        mutated_codeowners = "\n".join(
            line
            for line in self.codeowners_text.splitlines()
            if not line.strip().startswith("/desktop/rich_bundle/ ")
        )
        report = parity.evaluate_parity(mutated_codeowners, self.tracked_files)
        self.assertFalse(
            report.passed,
            "Removing /desktop/rich_bundle/ from CODEOWNERS must fail closed",
        )
        rich_bundle_files = [
            f for f in self.tracked_files if f.startswith("desktop/rich_bundle/")
        ]
        self.assertGreaterEqual(len(rich_bundle_files), 5)
        for rich_file in rich_bundle_files:
            with self.subTest(rich_bundle_file=rich_file):
                self.assertIn(rich_file, report.uncovered_trigger)

    def test_unowned_override_rule_fails_closed(self) -> None:
        mutated = self.codeowners_text + "\n/research/updater.py\n"
        report = parity.evaluate_parity(mutated, self.tracked_files)
        self.assertFalse(
            report.passed,
            "Later unowned override clearing ownership must fail closed",
        )
        self.assertIn("research/updater.py", report.uncovered_trigger)

    def test_dead_nonexistent_rule_fails_closed(self) -> None:
        mutated = (
            self.codeowners_text + "\n/desktop/src-tauri/capabilities/ @hirushasuhan\n"
        )
        report = parity.evaluate_parity(mutated, self.tracked_files)
        self.assertFalse(
            report.passed,
            "Nonexistent CODEOWNERS path must fail closed as a dead rule",
        )
        dead_patterns = [pat for _, pat in report.dead_rules]
        self.assertIn("/desktop/src-tauri/capabilities/", dead_patterns)

    def test_wrong_owner_fails_closed(self) -> None:
        mutated = self.codeowners_text.replace(
            "/research/ed25519_ref.py @hirushasuhan",
            "/research/ed25519_ref.py @untrusted-user",
        )
        report = parity.evaluate_parity(mutated, self.tracked_files)
        self.assertFalse(report.passed, "Wrong owner on boundary file must fail closed")
        self.assertIn("Ed25519 verification and updater", report.uncovered_core)
        self.assertIn(
            "research/ed25519_ref.py",
            report.uncovered_core["Ed25519 verification and updater"],
        )

    def test_cli_fails_closed_on_missing_codeowners_or_git_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hugur-parity-test-") as tmp_dir:
            missing_file = Path(tmp_dir) / "MISSING_CODEOWNERS"
            buf_err = io.StringIO()
            with redirect_stderr(buf_err):
                rc = parity.main(["--codeowners", str(missing_file)])
            self.assertEqual(rc, 1)
            self.assertIn("not found", buf_err.getvalue())

        fake_proc = subprocess.CompletedProcess(
            args=["git", "ls-files"],
            returncode=128,
            stdout="",
            stderr="fatal: not a git repository",
        )
        with mock.patch.object(subprocess, "run", return_value=fake_proc):
            buf_out = io.StringIO()
            buf_err = io.StringIO()
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                rc = parity.main([])
            self.assertEqual(rc, 1)
            self.assertIn("git ls-files failed", buf_err.getvalue())


if __name__ == "__main__":
    unittest.main()
