#!/usr/bin/env python3
"""Unit and negative-control tests for tools/check_workflow_hygiene.py."""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_workflow_hygiene as cwh  # noqa: E402

TOOLS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = TOOLS_DIR.parent

VALID_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


class TestCheckWorkflowHygiene(unittest.TestCase):
    def _make_repo(self, workflows: dict[str, str]) -> tempfile.TemporaryDirectory[str]:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        wf_dir = root / ".github" / "workflows"
        wf_dir.mkdir(parents=True, exist_ok=True)
        for name, content in workflows.items():
            (wf_dir / name).write_text(content, encoding="utf-8")
        return tmp

    def test_head_repository_passes(self) -> None:
        passed, violations, scanned = cwh.audit_workflows(REPO_ROOT)
        self.assertGreaterEqual(scanned, 11)
        self.assertTrue(passed, f"Expected HEAD workflows to pass, got: {violations}")
        self.assertEqual(violations, [])

    def test_negative_control_unpinned_action_tag_fails(self) -> None:
        workflow = (
            "name: Test\n"
            "on: push\n"
            "jobs:\n"
            "  build:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            "      - name: Checkout\n"
            "        uses: actions/checkout@v4\n"
        )
        with self._make_repo({"bad-pin.yml": workflow}) as tmp:
            passed, violations, scanned = cwh.audit_workflows(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(scanned, 1)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rel_path, ".github/workflows/bad-pin.yml")
            self.assertEqual(violations[0].line, 9)
            self.assertEqual(violations[0].rule, "unpinned-action")

    def test_negative_control_short_sha_branch_and_docker_uses_fail(self) -> None:
        short_sha = VALID_SHA[:39]
        workflow = (
            "name: Test\n"
            "on: push\n"
            "jobs:\n"
            "  build:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            f"      - uses: actions/checkout@{short_sha}\n"
            "      - uses: actions/setup-python@main\n"
            "      - uses: docker://alpine:3.19\n"
        )
        violations = cwh.scan_workflow_source(".github/workflows/pins.yml", workflow)
        self.assertEqual(
            [(v.line, v.rule) for v in violations],
            [
                (8, "unpinned-action"),
                (9, "unpinned-action"),
                (10, "unpinned-action"),
            ],
        )

    def test_allows_pinned_sha_quoted_sha_and_local_github_refs(self) -> None:
        workflow = (
            "name: Test\n"
            "on: push\n"
            "jobs:\n"
            "  caller:\n"
            "    uses: ./.github/workflows/desktop-build-reusable.yml\n"
            "  build:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            f"      - uses: actions/checkout@{VALID_SHA} # v7.0.1\n"
            f'      - uses: "actions/setup-python@{VALID_SHA}"\n'
            "      - uses: ./.github/actions/local-helper\n"
            "      - name: Script mentioning uses\n"
            "        run: |\n"
            "          echo 'uses: actions/checkout@v4'\n"
        )
        violations = cwh.scan_workflow_source(".github/workflows/good.yml", workflow)
        self.assertEqual(violations, [])

    def test_negative_control_missing_runnable_job_timeout_fails(self) -> None:
        workflow = (
            "name: Test\n"
            "on: push\n"
            "jobs:\n"
            "  coach-on-ci-failure:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            f"      - uses: actions/checkout@{VALID_SHA} # v7.0.1\n"
            "      - name: Step with step-level timeout only\n"
            "        timeout-minutes: 5\n"
            "        run: echo ok\n"
        )
        with self._make_repo({"missing-timeout.yaml": workflow}) as tmp:
            passed, violations, scanned = cwh.audit_workflows(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(scanned, 1)
            self.assertEqual(len(violations), 1)
            self.assertEqual(
                violations[0].rel_path, ".github/workflows/missing-timeout.yaml"
            )
            self.assertEqual(violations[0].line, 4)
            self.assertEqual(violations[0].rule, "missing-timeout")

    def test_negative_control_invalid_timeout_values_fail(self) -> None:
        workflow = (
            "name: Test\n"
            "on: push\n"
            "jobs:\n"
            "  zero-timeout:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 0\n"
            "    steps:\n"
            "      - run: echo ok\n"
            "  expr-timeout:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: ${{ inputs.timeout }}\n"
            "    steps:\n"
            "      - run: echo ok\n"
            "  huge-timeout:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 500\n"
            "    steps:\n"
            "      - run: echo ok\n"
        )
        violations = cwh.scan_workflow_source(".github/workflows/bad-to.yml", workflow)
        self.assertEqual(
            [(v.line, v.rule) for v in violations],
            [
                (6, "invalid-timeout"),
                (11, "invalid-timeout"),
                (16, "invalid-timeout"),
            ],
        )

    def test_exempts_reusable_workflow_caller_jobs_from_timeout(self) -> None:
        workflow = (
            "name: Release\n"
            "on: push\n"
            "jobs:\n"
            "  build-desktop:\n"
            "    uses: ./.github/workflows/desktop-build-reusable.yml\n"
            "    with:\n"
            "      platform: windows\n"
            "  unpinned-caller:\n"
            "    uses: org/repo/.github/workflows/ci.yml@v1\n"
        )
        violations = cwh.scan_workflow_source(".github/workflows/caller.yml", workflow)
        # Neither caller triggers missing-timeout, but external caller still needs SHA pin.
        self.assertEqual(
            [(v.line, v.rule) for v in violations], [(9, "unpinned-action")]
        )

    def test_negative_control_inline_run_expression_fails(self) -> None:
        workflow = (
            "name: AI Coach\n"
            "on: workflow_run\n"
            "jobs:\n"
            "  coach:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            "      - name: Inline single-line\n"
            '        run: echo "${{ github.event.workflow_run.name }}"\n'
            "      - name: Inline multiline\n"
            "        run: |\n"
            "          python3 .github/scripts/ai_pr_bot.py diagnose \\\n"
            '            "${{ github.event.workflow_run.name }}"\n'
            "      - run: |\n"
            '          echo "${{ github.head_ref }}"\n'
            "        env:\n"
            "          SAFE_VAR: ${{ github.repository }}\n"
        )
        with self._make_repo({"inline-expr.yml": workflow}) as tmp:
            passed, violations, scanned = cwh.audit_workflows(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(scanned, 1)
            self.assertEqual(
                [(v.line, v.rule) for v in violations],
                [
                    (9, "inline-run-expression"),
                    (13, "inline-run-expression"),
                    (15, "inline-run-expression"),
                ],
            )

    def test_allows_env_bound_expression_in_run_block(self) -> None:
        workflow = (
            "name: AI Coach\n"
            "on: workflow_run\n"
            "jobs:\n"
            "  coach:\n"
            "    runs-on: ubuntu-latest\n"
            "    timeout-minutes: 10\n"
            "    steps:\n"
            "      - name: Safe env binding\n"
            "        env:\n"
            "          WORKFLOW_NAME: ${{ github.event.workflow_run.name }}\n"
            "        run: |\n"
            '          python3 .github/scripts/ai_pr_bot.py diagnose "$WORKFLOW_NAME"\n'
        )
        violations = cwh.scan_workflow_source(".github/workflows/safe.yml", workflow)
        self.assertEqual(violations, [])

    def test_fails_closed_when_workflows_dir_missing_or_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            passed, violations, scanned = cwh.audit_workflows(root)
            self.assertFalse(passed)
            self.assertEqual(scanned, 0)
            self.assertEqual(violations[0].rule, "missing-workflows-dir")

            (root / ".github" / "workflows").mkdir(parents=True)
            passed, violations, scanned = cwh.audit_workflows(root)
            self.assertFalse(passed)
            self.assertEqual(scanned, 0)
            self.assertEqual(violations[0].rule, "no-workflows-found")

    def test_cli_main_exit_codes(self) -> None:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = cwh.main(["--repo-root", str(REPO_ROOT)])
        self.assertEqual(rc, 0)
        self.assertIn("WORKFLOW HYGIENE AUDIT: PASS", out_buf.getvalue())

        bad_wf = (
            "name: Bad\n"
            "on: push\n"
            "jobs:\n"
            "  j:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
        )
        with self._make_repo({"bad.yml": bad_wf}) as tmp:
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = cwh.main(["--repo-root", tmp])
            self.assertEqual(rc, 1)
            self.assertIn("WORKFLOW HYGIENE AUDIT: FAIL", err_buf.getvalue())
            self.assertIn("unpinned-action", err_buf.getvalue())
            self.assertIn("missing-timeout", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
