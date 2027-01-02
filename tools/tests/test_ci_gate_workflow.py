#!/usr/bin/env python3
"""Unit tests for the Windows CI aggregator gate, ruleset spec, drift audit, and docs.

Uses Python stdlib only so it runs in any repository environment without extra
dependencies. Executes the inline Python script directly extracted from the
`ci-gate` job in `.github/workflows/windows-ci.yml` against both positive and
negative controls (failure, cancelled, skipped, event-aware threat-model-sync,
empty, malformed).
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import urllib.request
from collections.abc import Sequence
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = Path(__file__).resolve().parent.parent

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_trust_root, fetch_push_pr_metadata  # noqa: E402

WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
WORKFLOW_PATH = WORKFLOWS_DIR / "windows-ci.yml"
DESKTOP_WORKFLOW_PATH = WORKFLOWS_DIR / "desktop-ci.yml"
RELEASE_WORKFLOW_PATH = WORKFLOWS_DIR / "release.yml"
DRIFT_WORKFLOW_PATH = WORKFLOWS_DIR / "ruleset-drift-audit.yml"
DEPENDABOT_PATH = REPO_ROOT / ".github" / "dependabot.yml"
AGENTS_PATH = REPO_ROOT / "AGENTS.md"
RULESET_PATH = REPO_ROOT / ".github" / "rulesets" / "master-ci-gate.json"
PR_TEMPLATE_PATH = REPO_ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md"
PRE_COMMIT_CONFIG_PATH = REPO_ROOT / ".pre-commit-config.yaml"
AGENTS_PATH = REPO_ROOT / "AGENTS.md"
CONTRIBUTING_PATH = REPO_ROOT / "CONTRIBUTING.md"
DOD_PATH = REPO_ROOT / "docs" / "DEFINITION_OF_DONE.md"
FREEZE_PATH = REPO_ROOT / "docs" / "FREEZE_CHECKLIST.md"

REQUIRED_UPSTREAM_JOBS = (
    "python-research",
    "rust-core",
    "linux-portability",
    "packaging-ci",
)

DESKTOP_UPSTREAM_JOBS = (
    "changes",
    "desktop-build",
    "desktop-checks",
    "desktop-checks-linux",
    "desktop-frontend-and-config",
)

EXPECTED_RULESET_CONTEXTS = (
    "ci-gate",
    "Desktop CI Gate",
)


def extract_top_level_jobs(workflow_text: str) -> list[str]:
    """Return all job IDs defined at 2-space indentation under `jobs:`."""
    jobs: list[str] = []
    in_jobs = False
    for line in workflow_text.splitlines():
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if in_jobs and re.match(r"^\S", line):
            break
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if m:
                jobs.append(m.group(1))
    return jobs


def extract_job_block(workflow_text: str, job_id: str) -> str:
    """Return the indented YAML block for a single job under `jobs:`."""
    lines = workflow_text.splitlines()
    in_jobs = False
    start = None
    for idx, line in enumerate(lines):
        if not in_jobs:
            if re.match(r"^jobs:\s*$", line):
                in_jobs = True
            continue
        if re.match(r"^\S", line):
            break
        if re.match(rf"^  {re.escape(job_id)}:\s*$", line):
            start = idx
            break
    if start is None:
        raise AssertionError(f"Job {job_id!r} not found in workflow")

    end = len(lines)
    for idx in range(start + 1, len(lines)):
        if re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[idx]) or re.match(
            r"^\S", lines[idx]
        ):
            end = idx
            break
    return "\n".join(lines[start:end])


def find_invalid_job_timeouts(workflow_text: str) -> list[str]:
    """Return timeout policy violations for all runnable jobs in a workflow.

    Every runnable job with a 4-space-indented `runs-on:` must declare a
    4-space-indented integer `timeout-minutes` strictly between 0 and 360.
    Reusable workflow caller jobs (`uses:` without `runs-on:`) are skipped
    for the timeout requirement and must not set `timeout-minutes`.
    """
    violations: list[str] = []
    for job_id in extract_top_level_jobs(workflow_text):
        block = extract_job_block(workflow_text, job_id)
        has_runs_on = bool(re.search(r"^    runs-on:\s*\S", block, flags=re.MULTILINE))
        has_uses = bool(re.search(r"^    uses:\s*\S", block, flags=re.MULTILINE))
        timeout_match = re.search(
            r"^    timeout-minutes:\s*(.+?)\s*$", block, flags=re.MULTILINE
        )

        if not has_runs_on:
            if has_uses and timeout_match is not None:
                violations.append(
                    f"reusable caller job {job_id!r} must not set timeout-minutes"
                )
            continue

        if timeout_match is None:
            violations.append(f"runnable job {job_id!r} is missing timeout-minutes")
            continue

        raw_value = timeout_match.group(1).split("#", 1)[0].strip()
        if not re.fullmatch(r"\d+", raw_value):
            violations.append(
                f"runnable job {job_id!r} has non-integer timeout-minutes: {raw_value!r}"
            )
            continue

        minutes = int(raw_value)
        if minutes <= 0 or minutes >= 360:
            violations.append(
                f"runnable job {job_id!r} has out-of-range timeout-minutes: {minutes}"
            )

    return violations


def extract_ci_gate_python_script(workflow_text: str) -> str:
    """Extract the heredoc Python script executed by the `ci-gate` job."""
    block = extract_job_block(workflow_text, "ci-gate")
    m = re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY\b", block, flags=re.DOTALL)
    if not m:
        raise AssertionError("Could not locate python3 heredoc inside ci-gate job")
    return textwrap.dedent(m.group(1))


def extract_desktop_ci_gate_bash_script(workflow_text: str) -> str:
    """Extract the inline bash script executed by the `desktop-ci-gate` job."""
    block = extract_job_block(workflow_text, "desktop-ci-gate")
    lines = block.splitlines()
    run_idx = None
    run_indent = 0
    for idx, line in enumerate(lines):
        m = re.match(r"^(\s+)run:\s*\|\s*$", line)
        if m:
            run_idx = idx
            run_indent = len(m.group(1))
            break
    if run_idx is None:
        raise AssertionError(
            "Could not locate `run: |` block inside desktop-ci-gate job"
        )

    script_lines: list[str] = []
    for line in lines[run_idx + 1 :]:
        if line.strip() == "":
            script_lines.append("")
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= run_indent:
            break
        script_lines.append(line)
    script = textwrap.dedent("\n".join(script_lines)).strip()
    if not script:
        raise AssertionError("Extracted empty bash script from desktop-ci-gate job")
    return script


def extract_pre_commit_hook_block(pre_commit_text: str, hook_id: str) -> str | None:
    """Return the indented YAML body for a local hook in .pre-commit-config.yaml."""
    match = re.search(
        rf"^\s*- id:\s*{re.escape(hook_id)}\s*\n(?P<body>(?:        .*\n?)*)",
        pre_commit_text,
        flags=re.MULTILINE,
    )
    return match.group("body") if match else None


def find_pre_commit_static_guard_violations(
    pre_commit_text: str,
    *,
    protected_trust_root_files: Sequence[str] | None = None,
) -> list[str]:
    """Verify required CI static guard hooks exist with strict configuration."""
    violations: list[str] = []

    codeowners_body = extract_pre_commit_hook_block(
        pre_commit_text, "check-codeowners-parity"
    )
    if codeowners_body is None:
        violations.append(
            "check-codeowners-parity hook missing from .pre-commit-config.yaml"
        )
    else:
        if "entry: python tools/check_codeowners_parity.py" not in codeowners_body:
            violations.append(
                "check-codeowners-parity must invoke `python tools/check_codeowners_parity.py`"
            )
        if "language: system" not in codeowners_body:
            violations.append("check-codeowners-parity must use `language: system`")
        if "pass_filenames: false" not in codeowners_body:
            violations.append(
                "check-codeowners-parity must set `pass_filenames: false`"
            )
        if re.search(r"^\s+files:", codeowners_body, flags=re.MULTILINE):
            violations.append(
                "check-codeowners-parity must omit a narrow `files:` filter"
            )

    trust_root_body = extract_pre_commit_hook_block(pre_commit_text, "check-trust-root")
    required_trust_root_entries = (
        check_trust_root.PROTECTED_TRUST_ROOT_FILES
        if protected_trust_root_files is None
        else protected_trust_root_files
    )
    if trust_root_body is None:
        violations.append("check-trust-root hook missing from .pre-commit-config.yaml")
    else:
        if "entry: python tools/check_trust_root.py" not in trust_root_body:
            violations.append(
                "check-trust-root must invoke `python tools/check_trust_root.py`"
            )
        if "language: system" not in trust_root_body:
            violations.append("check-trust-root must use `language: system`")
        if "pass_filenames: false" not in trust_root_body:
            violations.append("check-trust-root must set `pass_filenames: false`")
        files_match = re.search(
            r"^\s+files:\s*(.+?)\s*$", trust_root_body, flags=re.MULTILINE
        )
        if files_match is None:
            violations.append(
                "check-trust-root must define a `files:` regex covering PROTECTED_TRUST_ROOT_FILES"
            )
        else:
            raw_files_pattern = files_match.group(1).strip()
            if (
                raw_files_pattern.startswith("'")
                and raw_files_pattern.endswith("'")
                and len(raw_files_pattern) >= 2
            ) or (
                raw_files_pattern.startswith('"')
                and raw_files_pattern.endswith('"')
                and len(raw_files_pattern) >= 2
            ):
                raw_files_pattern = raw_files_pattern[1:-1]
            try:
                files_re = re.compile(raw_files_pattern)
            except re.error as exc:
                violations.append(
                    f"check-trust-root defines an invalid `files:` regex: {exc}"
                )
            else:
                unmatched_entries: list[str] = []
                for raw_entry in required_trust_root_entries:
                    norm = raw_entry.strip().replace("\\", "/").lstrip("/")
                    if not norm:
                        continue
                    probe_path = (
                        f"{norm.rstrip('/')}/__trust_root_probe__"
                        if norm.endswith("/")
                        else norm
                    )
                    if not files_re.search(probe_path):
                        unmatched_entries.append(norm)
                if unmatched_entries:
                    violations.append(
                        "check-trust-root `files:` regex does not match "
                        "PROTECTED_TRUST_ROOT_FILES entries: "
                        + ", ".join(unmatched_entries)
                    )

    stylelint_body = extract_pre_commit_hook_block(pre_commit_text, "ui-stylelint")
    expected_stylelint_files = (
        r"files: ^(desktop/ui/.*\.css|\.stylelintrc\.json"
        r"|tools/stylelint/package(-lock)?\.json)$"
    )
    if stylelint_body is None:
        violations.append("ui-stylelint hook missing from .pre-commit-config.yaml")
    else:
        if "language: system" not in stylelint_body:
            violations.append("ui-stylelint must use `language: system`")
        if "pass_filenames: false" not in stylelint_body:
            violations.append("ui-stylelint must set `pass_filenames: false`")
        if expected_stylelint_files not in stylelint_body:
            violations.append(
                "ui-stylelint must define the expected CSS/Stylelint `files:` filter"
            )
        if "npx --yes" in stylelint_body:
            violations.append("ui-stylelint must not invoke floating `npx --yes`")
        if (
            "tools/stylelint/node_modules/stylelint/bin/stylelint.mjs"
            not in stylelint_body
            and "stylelint.cmd" not in stylelint_body
        ):
            violations.append(
                "ui-stylelint must invoke the locked tools/stylelint binary"
            )
        if "desktop/ui/**/*.css" not in stylelint_body:
            violations.append("ui-stylelint must lint `desktop/ui/**/*.css`")
        if "npm ci --prefix tools/stylelint" not in stylelint_body:
            violations.append(
                "ui-stylelint must emit a fail-closed `npm ci --prefix tools/stylelint` instruction"
            )

    return violations


AGENTS_MD_REQUIRED_PRE_COMMIT_HOOKS = (
    "ruff-check",
    "ruff-format",
    "check-secrets",
    "check-subprocess-win32",
    "check-mypy-ratchet",
    "check-codeowners-parity",
    "check-trust-root",
    "ui-stylelint",
    "ui-eslint",
    "check-unsafe-isolation",
    "validate-tauri-config",
    "validate-tauri-ipc",
)

AGENTS_MD_REQUIRED_RUFF_RULES = (
    "E",
    "F",
    "W",
    "I",
    "UP",
    "B",
    "PLE",
    "PLW",
    "S314",
)

AGENTS_MD_REQUIRED_DOC_TOKENS = (
    "check_codeowners_parity.py",
    "test_check_codeowners_parity.py",
    "check_trust_root.py",
    "test_ci_gate_workflow.py",
    "test_check_ruleset_drift.py",
    "npm ci --prefix tools/stylelint",
    "desktop/ui/**/*.css",
    "test_ui_stylelint_gate.py",
    "pip install --require-hashes -r tools/requirements-mypy.txt",
    "python tools/check_mypy_ratchet.py",
    "python -m unittest tools/tests/test_mypy_ratchet.py tools/tests/test_ruff_typing_gate.py -v",
    "npm ci --prefix tools/eslint",
    "./tools/eslint/node_modules/.bin/eslint desktop/ui",
    "python -m unittest tools/tests/test_ui_eslint_gate.py -v",
    "python desktop/scripts/validate_tauri_ipc.py",
    "npm ci --prefix tools/axe",
    "python tools/ci_gate_runner.py browser-suite",
    "python tools/check_unsafe_isolation.py",
    "python tools/tests/test_check_unsafe_isolation.py -v",
    "python tools/check_import_boundaries.py",
)


def find_agents_md_lint_parity_violations(agents_text: str) -> list[str]:
    """Verify AGENTS.md documents required pre-commit hooks, Ruff scope, and CI lint commands."""
    violations: list[str] = []

    pre_commit_line_match = re.search(
        r"^pre-commit run --all-files.*$", agents_text, flags=re.MULTILINE
    )
    if pre_commit_line_match is None:
        violations.append("AGENTS.md must document `pre-commit run --all-files`")
    else:
        pre_commit_line = pre_commit_line_match.group(0)
        for hook_id in AGENTS_MD_REQUIRED_PRE_COMMIT_HOOKS:
            if not re.search(rf"\b{re.escape(hook_id)}\b", pre_commit_line):
                violations.append(
                    f"AGENTS.md pre-commit summary must mention {hook_id}"
                )

    ruff_line_match = re.search(r"^ruff check \..*$", agents_text, flags=re.MULTILINE)
    if ruff_line_match is None:
        violations.append("AGENTS.md must document `ruff check .`")
    else:
        ruff_line = ruff_line_match.group(0)
        for rule in AGENTS_MD_REQUIRED_RUFF_RULES:
            if not re.search(rf"\b{re.escape(rule)}\b", ruff_line):
                violations.append(
                    f"AGENTS.md `ruff check .` summary must mention rule `{rule}`"
                )

    for required_doc_token in AGENTS_MD_REQUIRED_DOC_TOKENS:
        if required_doc_token not in agents_text:
            violations.append(f"AGENTS.md must document `{required_doc_token}`")

    return violations


class TestCiGateWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.ci_gate_block = extract_job_block(cls.workflow_text, "ci-gate")
        cls.ci_gate_script = extract_ci_gate_python_script(cls.workflow_text)

    def _run_gate_script(
        self,
        needs_payload: str | None,
        event_name: str | None = "pull_request",
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as tmp:
            summary_path = tmp.name
        try:
            env = dict(os.environ)
            env["GITHUB_STEP_SUMMARY"] = summary_path
            if needs_payload is None:
                env.pop("NEEDS_JSON", None)
            else:
                env["NEEDS_JSON"] = needs_payload
            if event_name is None:
                env.pop("EVENT_NAME", None)
            else:
                env["EVENT_NAME"] = event_name
            proc = subprocess.run(
                [sys.executable, "-c", self.ci_gate_script],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            summary = Path(summary_path).read_text(encoding="utf-8")
            return proc, summary
        finally:
            Path(summary_path).unlink(missing_ok=True)

    def test_concurrency_cancels_prs_and_preserves_protected_branches(self) -> None:
        m = re.search(
            r"^concurrency:\s*\n(?P<body>(?:  .*\n)+)",
            self.workflow_text,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(
            m, "Top-level concurrency block missing from windows-ci.yml"
        )
        body = m.group("body")
        self.assertIn("github.event.pull_request.number || github.ref", body)
        self.assertIn(
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}", body
        )

    def test_ci_gate_job_definition_and_needs(self) -> None:
        self.assertIn("runs-on: ubuntu-latest", self.ci_gate_block)
        self.assertIn("if: always()", self.ci_gate_block)
        self.assertIn("NEEDS_JSON: ${{ toJSON(needs) }}", self.ci_gate_block)
        self.assertIn("EVENT_NAME: ${{ github.event_name }}", self.ci_gate_block)
        # Keep runtime minimal: ci-gate does not need actions/checkout.
        self.assertNotIn("actions/checkout", self.ci_gate_block)

        needs_match = re.search(
            r"^\s+needs:\s*\[([^\]]+)\]", self.ci_gate_block, flags=re.MULTILINE
        )
        self.assertIsNotNone(needs_match, "ci-gate must declare a needs list")
        declared_needs = [
            item.strip() for item in needs_match.group(1).split(",") if item.strip()
        ]

        for job in REQUIRED_UPSTREAM_JOBS:
            self.assertIn(job, declared_needs)

        # Every non-gate job in windows-ci.yml must be registered in ci-gate.needs.
        all_non_gate_jobs = [
            j for j in extract_top_level_jobs(self.workflow_text) if j != "ci-gate"
        ]
        self.assertEqual(set(declared_needs), set(all_non_gate_jobs))

    def test_all_workflows_define_bounded_job_timeouts(self) -> None:
        workflow_paths = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertTrue(workflow_paths, f"No workflow files found in {WORKFLOWS_DIR}")
        for path in workflow_paths:
            with self.subTest(workflow=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertTrue(
                    extract_top_level_jobs(text),
                    f"{path.name} must define at least one job",
                )
                violations = find_invalid_job_timeouts(text)
                self.assertEqual(
                    violations,
                    [],
                    f"{path.name} has job timeout violations: {violations}",
                )

    def test_job_timeout_validator_negative_controls(self) -> None:
        sample = textwrap.dedent(
            """\
            name: Sample
            on: push
            jobs:
              caller-job:
                uses: ./.github/workflows/reusable.yml
              missing-timeout:
                runs-on: ubuntu-latest
                steps:
                  - name: Step with timeout only
                    timeout-minutes: 10
                    run: echo ok
              default-timeout:
                runs-on: ubuntu-latest
                timeout-minutes: 360
                steps:
                  - run: echo ok
              non-integer-timeout:
                runs-on: ubuntu-latest
                timeout-minutes: "15"
                steps:
                  - run: echo ok
              valid-job:
                runs-on: ubuntu-latest
                timeout-minutes: 15
                steps:
                  - run: echo ok
            """
        )
        violations = find_invalid_job_timeouts(sample)
        self.assertEqual(len(violations), 3, f"Unexpected violations: {violations}")
        self.assertTrue(any("missing-timeout" in v for v in violations))
        self.assertTrue(any("default-timeout" in v for v in violations))
        self.assertTrue(any("non-integer-timeout" in v for v in violations))
        self.assertFalse(any("caller-job" in v for v in violations))
        self.assertFalse(any("valid-job" in v for v in violations))

    def test_windows_ci_runs_ci_gate_and_drift_unit_tests(self) -> None:
        import ci_gate_runner

        self.assertIn(
            "tools/ci_gate_runner.py tools-suite --profile trust-root-guard",
            self.workflow_text,
        )
        trust_root_tests = ci_gate_runner.TOOLS_SUITE_PROFILES["trust-root-guard"]
        self.assertIn("test_ci_gate_workflow.py", trust_root_tests)
        self.assertIn("test_check_ruleset_drift.py", trust_root_tests)
        self.assertIn("test_ci_gate_runner_timeout.py", trust_root_tests)

    def test_windows_ci_tools_suite_covers_all_tools_tests_and_fails_closed(
        self,
    ) -> None:
        import ci_gate_runner

        discovered = ci_gate_runner.discover_tools_test_files(REPO_ROOT)
        self.assertGreaterEqual(len(discovered), 24)
        unassigned, missing = ci_gate_runner.validate_tools_suite_mapping(REPO_ROOT)
        self.assertEqual(unassigned, [], f"Unassigned tools tests: {unassigned}")
        self.assertEqual(missing, [], f"Missing mapped tools tests: {missing}")

        # Verify all 6 previously omitted suites are mapped and every profile is invoked in windows-ci.yml.
        all_mapped = {
            name
            for files in ci_gate_runner.TOOLS_SUITE_PROFILES.values()
            for name in files
        }
        for previously_omitted in (
            "test_check_subprocess_win32.py",
            "test_ci_gate_runner_timeout.py",
            "test_release_gates.py",
            "test_release_packaging.py",
            "test_ruff_typing_gate.py",
            "test_stitch_sync.py",
        ):
            self.assertIn(previously_omitted, all_mapped)

        combined_workflows = self.workflow_text + (
            REPO_ROOT / ".github" / "workflows" / "desktop-ci.yml"
        ).read_text(encoding="utf-8")
        for profile in ci_gate_runner.TOOLS_SUITE_PROFILES:
            with self.subTest(profile=profile):
                self.assertIn(
                    f"tools/ci_gate_runner.py tools-suite --profile {profile}",
                    combined_workflows,
                )

        # Negative control: an unassigned tools/test_*.py file must fail closed.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools_dir = root / "tools"
            tools_dir.mkdir(parents=True)
            for name in all_mapped:
                (tools_dir / name).write_text("import unittest\n", encoding="utf-8")
            (tools_dir / "test_unassigned_probe.py").write_text(
                "import unittest\n", encoding="utf-8"
            )
            rc = ci_gate_runner.run_tools_suite(
                platform_name="linux",
                profile="core-tools",
                verbosity=0,
                repo_root=root,
            )
            self.assertEqual(rc, 1)

    def test_pull_request_trigger_includes_label_events(self) -> None:
        m = re.search(
            r"^  pull_request:\s*\n(?P<body>(?:    .*\n)+)",
            self.workflow_text,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(
            m, "on.pull_request trigger block missing from windows-ci.yml"
        )
        body = m.group("body")
        types_match = re.search(r"^\s+types:\s*\[([^\]]+)\]", body, flags=re.MULTILINE)
        self.assertIsNotNone(
            types_match,
            "on.pull_request must explicitly declare event types including labeled and unlabeled",
        )
        declared_types = [
            item.strip() for item in types_match.group(1).split(",") if item.strip()
        ]
        self.assertEqual(
            declared_types,
            ["opened", "synchronize", "reopened", "labeled", "unlabeled"],
        )

    def test_trust_root_guard_runs_from_base_ref_on_pull_requests(self) -> None:
        guard_block = extract_job_block(self.workflow_text, "trust-root-guard")
        self.assertIn(
            'git show "${BASE_REF}:tools/check_trust_root.py"',
            guard_block,
            "trust-root-guard must extract tools/check_trust_root.py from $BASE_REF on PRs",
        )
        self.assertIn(
            'python "$BASE_GUARD" --repo-root "$PWD" --pr-base-ref "$BASE_REF"',
            guard_block,
            "trust-root-guard must execute the extracted base-ref guard with --repo-root",
        )
        self.assertNotIn(
            "python tools/check_trust_root.py --pr-base-ref",
            guard_block,
            "trust-root-guard must not execute the PR head copy of check_trust_root.py in --pr-base-ref mode",
        )

    def test_python_lint_and_pre_commit_enforce_subprocess_win32_guard(self) -> None:
        py_lint_block = extract_job_block(self.workflow_text, "python-lint")
        self.assertIn("python tools/check_subprocess_win32.py", py_lint_block)
        self.assertNotIn("continue-on-error: true", py_lint_block)

        pre_commit_text = PRE_COMMIT_CONFIG_PATH.read_text(encoding="utf-8")
        hook_match = re.search(
            r"^\s*- id:\s*check-subprocess-win32\s*\n(?P<body>(?:        .*\n?)*)",
            pre_commit_text,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(
            hook_match,
            "check-subprocess-win32 hook missing from .pre-commit-config.yaml",
        )
        hook_body = hook_match.group("body")
        self.assertIn("entry: python tools/check_subprocess_win32.py", hook_body)
        self.assertIn("language: system", hook_body)
        self.assertIn(r"files: ^(research|desktop|tools)/.*\.py$", hook_body)
        self.assertIn("pass_filenames: false", hook_body)

        import_hook_body = extract_pre_commit_hook_block(
            pre_commit_text, "check-import-boundaries"
        )
        self.assertIsNotNone(
            import_hook_body,
            "check-import-boundaries hook missing from .pre-commit-config.yaml",
        )
        assert import_hook_body is not None
        self.assertIn(
            "entry: python tools/check_import_boundaries.py", import_hook_body
        )
        self.assertIn("language: system", import_hook_body)
        self.assertIn("pass_filenames: false", import_hook_body)

    def test_python_lint_and_pre_commit_enforce_import_boundaries_guard(self) -> None:
        py_lint_block = extract_job_block(self.workflow_text, "python-lint")
        self.assertIn("python tools/check_import_boundaries.py", py_lint_block)
        self.assertNotIn("continue-on-error: true", py_lint_block)

        pre_commit_text = PRE_COMMIT_CONFIG_PATH.read_text(encoding="utf-8")
        hook_match = re.search(
            r"^\s*- id:\s*check-import-boundaries\s*\n(?P<body>(?:        .*\n?)*)",
            pre_commit_text,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(
            hook_match,
            "check-import-boundaries hook missing from .pre-commit-config.yaml",
        )
        hook_body = hook_match.group("body")
        self.assertIn("entry: python tools/check_import_boundaries.py", hook_body)
        self.assertIn("language: system", hook_body)
        self.assertIn(
            r"files: ^(desktop|packaging|research|tests|tools)/.*\.py$",
            hook_body,
        )
        self.assertIn("pass_filenames: false", hook_body)

    def test_pre_commit_and_agents_md_enforce_ci_static_guards(self) -> None:
        for job_id in ("ui-stylelint", "trust-root-guard", "codeowners-parity"):
            self.assertIn(job_id, self.ci_gate_block)

        pre_commit_text = PRE_COMMIT_CONFIG_PATH.read_text(encoding="utf-8")
        self.assertEqual(
            find_pre_commit_static_guard_violations(pre_commit_text),
            [],
            "Pre-commit static guard parity check failed",
        )

        # Positive control: check-trust-root matches all PROTECTED_TRUST_ROOT_FILES
        # entries while skipping unrelated files so local commits stay fast.
        trust_root_body = extract_pre_commit_hook_block(
            pre_commit_text, "check-trust-root"
        )
        self.assertIsNotNone(trust_root_body)
        assert trust_root_body is not None
        trust_files_match = re.search(
            r"^\s+files:\s*(.+?)\s*$", trust_root_body, flags=re.MULTILINE
        )
        self.assertIsNotNone(trust_files_match)
        assert trust_files_match is not None
        trust_files_re = re.compile(trust_files_match.group(1).strip())
        for unrelated in (
            "README.md",
            "research/hugur.py",
            "desktop/ui/app.js",
            "tools/tests/test_ci_gate_workflow.py",
            ".github/workflows_extra/foo.yml",
        ):
            with self.subTest(unrelated_file=unrelated):
                self.assertIsNone(
                    trust_files_re.search(unrelated),
                    f"check-trust-root must skip unrelated file {unrelated!r}",
                )

        # Negative control: ui-stylelint hook fails closed with setup guidance when
        # tools/stylelint/node_modules/ is not installed.
        stylelint_body = extract_pre_commit_hook_block(pre_commit_text, "ui-stylelint")
        self.assertIsNotNone(stylelint_body)
        assert stylelint_body is not None
        entry_match = re.search(
            r"^\s+entry:\s*(.+)$", stylelint_body, flags=re.MULTILINE
        )
        self.assertIsNotNone(entry_match, "ui-stylelint hook missing entry:")
        assert entry_match is not None
        cmd = shlex.split(entry_match.group(1).strip())
        if cmd and cmd[0] in ("python", "python3"):
            cmd[0] = sys.executable
        with tempfile.TemporaryDirectory() as empty_dir:
            proc = subprocess.run(
                cmd,
                cwd=empty_dir,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(
            proc.returncode,
            0,
            "ui-stylelint hook must fail closed when tools/stylelint/node_modules/ is absent",
        )
        combined_output = f"{proc.stdout}\n{proc.stderr}"
        self.assertIn(
            "npm ci --prefix tools/stylelint",
            combined_output,
            f"ui-stylelint failure must instruct contributors to install locked Stylelint; got: {combined_output!r}",
        )

        # AGENTS.md must document all required pre-commit hooks, Ruff scope, and CI lint commands.
        agents_text = AGENTS_PATH.read_text(encoding="utf-8")
        self.assertEqual(
            find_agents_md_lint_parity_violations(agents_text),
            [],
            "AGENTS.md lint & pre-commit parity check failed",
        )

    def test_agents_md_lint_parity_validator_negative_controls(self) -> None:
        agents_text = AGENTS_PATH.read_text(encoding="utf-8")
        self.assertEqual(find_agents_md_lint_parity_violations(agents_text), [])

        with self.subTest(case="missing_pre_commit_line"):
            mutated = re.sub(
                r"^pre-commit run --all-files.*\n?",
                "",
                agents_text,
                count=1,
                flags=re.MULTILINE,
            )
            self.assertNotEqual(mutated, agents_text)
            violations = find_agents_md_lint_parity_violations(mutated)
            self.assertTrue(
                any("pre-commit run --all-files" in v for v in violations),
                f"Removing pre-commit line must trigger a violation; got {violations}",
            )

        for hook_id in (
            "check-mypy-ratchet",
            "validate-tauri-ipc",
            "ui-eslint",
            "check-codeowners-parity",
            "check-trust-root",
            "ui-stylelint",
        ):
            with self.subTest(removed_hook=hook_id):
                mutated = re.sub(
                    r"^pre-commit run --all-files.*$",
                    lambda m, h=hook_id: re.sub(rf"\b{re.escape(h)}\b", "", m.group(0)),
                    agents_text,
                    count=1,
                    flags=re.MULTILINE,
                )
                self.assertNotEqual(mutated, agents_text)
                violations = find_agents_md_lint_parity_violations(mutated)
                self.assertTrue(
                    any(hook_id in v for v in violations),
                    f"Removing {hook_id} from AGENTS.md must trigger a violation; got {violations}",
                )

        for rule in ("UP", "B", "PLE", "PLW", "S314"):
            with self.subTest(removed_ruff_rule=rule):
                mutated = re.sub(
                    r"^ruff check \..*$",
                    lambda m, r=rule: re.sub(rf"\b{re.escape(r)}\b", "", m.group(0)),
                    agents_text,
                    count=1,
                    flags=re.MULTILINE,
                )
                self.assertNotEqual(mutated, agents_text)
                violations = find_agents_md_lint_parity_violations(mutated)
                self.assertTrue(
                    any(f"`{rule}`" in v for v in violations),
                    f"Removing Ruff rule {rule} from AGENTS.md must trigger a violation; got {violations}",
                )

        for command in (
            "pip install --require-hashes -r tools/requirements-mypy.txt",
            "python tools/check_mypy_ratchet.py",
            "python -m unittest tools/tests/test_mypy_ratchet.py tools/tests/test_ruff_typing_gate.py -v",
            "npm ci --prefix tools/eslint",
            "./tools/eslint/node_modules/.bin/eslint desktop/ui",
            "python -m unittest tools/tests/test_ui_eslint_gate.py -v",
            "python desktop/scripts/validate_tauri_ipc.py",
            "npm ci --prefix tools/axe",
            "python tools/ci_gate_runner.py browser-suite",
            "python tools/check_unsafe_isolation.py",
            "python tools/tests/test_check_unsafe_isolation.py -v",
            "python tools/check_import_boundaries.py",
        ):
            with self.subTest(removed_command=command):
                mutated = agents_text.replace(command, "")
                self.assertNotEqual(mutated, agents_text)
                violations = find_agents_md_lint_parity_violations(mutated)
                self.assertTrue(
                    any(command in v for v in violations),
                    f"Removing `{command}` from AGENTS.md must trigger a violation; got {violations}",
                )

    def test_pre_commit_static_guard_validator_negative_controls(self) -> None:
        pre_commit_text = PRE_COMMIT_CONFIG_PATH.read_text(encoding="utf-8")
        for hook_id in ("check-codeowners-parity", "check-trust-root", "ui-stylelint"):
            with self.subTest(removed_hook=hook_id):
                mutated = re.sub(
                    rf"^\s*- id:\s*{re.escape(hook_id)}\s*\n(?:        .*\n?)*",
                    "",
                    pre_commit_text,
                    count=1,
                    flags=re.MULTILINE,
                )
                self.assertNotEqual(mutated, pre_commit_text)
                violations = find_pre_commit_static_guard_violations(mutated)
                self.assertTrue(
                    any(hook_id in v for v in violations),
                    f"Removing {hook_id} must trigger a violation; got {violations}",
                )

        with self.subTest(case="floating_npx_rejected"):
            mutated = re.sub(
                r"(^\s*- id:\s*ui-stylelint\s*\n(?:        .*\n?)*?^\s+entry:\s*).*$",
                r'\1npx --yes stylelint "desktop/ui/**/*.css"',
                pre_commit_text,
                count=1,
                flags=re.MULTILINE,
            )
            self.assertNotEqual(mutated, pre_commit_text)
            violations = find_pre_commit_static_guard_violations(mutated)
            self.assertTrue(
                any("npx --yes" in v for v in violations),
                f"Floating npx --yes must trigger a violation; got {violations}",
            )

        with self.subTest(case="unmatched_protected_trust_root_entry_rejected"):
            extended_protected = (
                *check_trust_root.PROTECTED_TRUST_ROOT_FILES,
                "tools/check_future_unmatched_gate.py",
            )
            violations = find_pre_commit_static_guard_violations(
                pre_commit_text,
                protected_trust_root_files=extended_protected,
            )
            self.assertTrue(
                any("tools/check_future_unmatched_gate.py" in v for v in violations),
                f"Unmatched PROTECTED_TRUST_ROOT_FILES entry must trigger a violation; got {violations}",
            )

        with self.subTest(case="legacy_five_file_trust_root_regex_rejected"):
            legacy_regex = (
                r"^(research/(trust\.json|updater\.py)"
                r"|docs/CONSTITUTION\.md|\.github/CODEOWNERS|tools/check_trust_root\.py)$"
            )
            mutated = re.sub(
                r"(^\s*- id:\s*check-trust-root\s*\n(?:        .*\n?)*?^\s+files:\s*).*$",
                lambda m: f"{m.group(1)}{legacy_regex}",
                pre_commit_text,
                count=1,
                flags=re.MULTILINE,
            )
            self.assertNotEqual(mutated, pre_commit_text)
            violations = find_pre_commit_static_guard_violations(mutated)
            self.assertTrue(
                any("research/ed25519_ref.py" in v for v in violations),
                f"Narrowed check-trust-root regex must trigger a violation; got {violations}",
            )

    def test_live_network_step_remains_informational(self) -> None:
        py_block = extract_job_block(self.workflow_text, "python-research")
        m = re.search(
            r"- name: Verify Ingestion & Raw Transport \(live network - informational, must not block merges\)\n(?P<step>(?:        .*\n)+)",
            py_block,
        )
        self.assertIsNotNone(
            m, "Informational live-network step missing from python-research"
        )
        self.assertIn("continue-on-error: true", m.group("step"))

    def test_ci_gate_script_positive_control_all_success(self) -> None:
        payload = json.dumps(
            {job: {"result": "success"} for job in REQUIRED_UPSTREAM_JOBS}
        )
        proc, summary = self._run_gate_script(payload, event_name="pull_request")
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected pass, got stderr={proc.stderr!r} stdout={proc.stdout!r}",
        )
        self.assertIn("all 4 required upstream jobs succeeded", proc.stdout)
        for job in REQUIRED_UPSTREAM_JOBS:
            self.assertIn(f"| `{job}` | `success` | PASS |", summary)

    def test_ci_gate_event_aware_threat_model_sync_gating(self) -> None:
        base = {job: {"result": "success"} for job in REQUIRED_UPSTREAM_JOBS}
        base["release-preflight"] = {"result": "success"}

        # pull_request and push: threat-model-sync=success passes; skipped and failure MUST fail closed.
        pr_pass = dict(base, **{"threat-model-sync": {"result": "success"}})
        pr_skip = dict(base, **{"threat-model-sync": {"result": "skipped"}})
        pr_fail = dict(base, **{"threat-model-sync": {"result": "failure"}})

        for required_event in ("pull_request", "push"):
            with self.subTest(required_event=required_event):
                proc, summary = self._run_gate_script(
                    json.dumps(pr_pass), event_name=required_event
                )
                self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
                self.assertIn("| `threat-model-sync` | `success` | PASS |", summary)

                proc_skip, summary_skip = self._run_gate_script(
                    json.dumps(pr_skip), event_name=required_event
                )
                self.assertNotEqual(
                    proc_skip.returncode,
                    0,
                    f"ci-gate must fail when threat-model-sync is skipped on {required_event}",
                )
                self.assertIn("threat-model-sync=skipped", proc_skip.stdout)
                self.assertIn(
                    "| `threat-model-sync` | `skipped` | FAIL |", summary_skip
                )

                proc_fail, _ = self._run_gate_script(
                    json.dumps(pr_fail), event_name=required_event
                )
                self.assertNotEqual(proc_fail.returncode, 0)
                self.assertIn("threat-model-sync=failure", proc_fail.stdout)

        # workflow_call: threat-model-sync=skipped passes, failure still fails.
        with self.subTest(event_name="workflow_call"):
            proc, summary = self._run_gate_script(
                json.dumps(pr_skip), event_name="workflow_call"
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Expected pass on workflow_call, got stdout={proc.stdout!r}",
            )
            self.assertIn("| `threat-model-sync` | `skipped` | PASS |", summary)

            proc_fail, _ = self._run_gate_script(
                json.dumps(pr_fail), event_name="workflow_call"
            )
            self.assertNotEqual(proc_fail.returncode, 0)

        # Missing or unexpected EVENT_NAME with skipped threat-model-sync fails closed.
        for bad_event in (None, "", "workflow_dispatch"):
            with self.subTest(bad_event=bad_event):
                proc, _ = self._run_gate_script(
                    json.dumps(pr_skip), event_name=bad_event
                )
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"ci-gate must fail closed when EVENT_NAME={bad_event!r}",
                )

    def test_release_preflight_runs_version_and_pin_checks_unconditionally(
        self,
    ) -> None:
        preflight_block = extract_job_block(self.workflow_text, "release-preflight")
        self.assertIsNone(
            re.search(r"^    if:\s*", preflight_block, flags=re.MULTILINE),
            "release-preflight must not have a job-level if: condition",
        )
        self.assertNotIn(
            "continue-on-error: true",
            preflight_block,
            "release-preflight checks must fail closed without continue-on-error",
        )

        # Split job steps by 6-space-indented `- name:` markers.
        step_matches = list(
            re.finditer(
                r"^      - name:\s*(.+?)\s*$", preflight_block, flags=re.MULTILINE
            )
        )
        steps: dict[str, str] = {}
        for idx, match in enumerate(step_matches):
            start = match.start()
            end = (
                step_matches[idx + 1].start()
                if idx + 1 < len(step_matches)
                else len(preflight_block)
            )
            steps[match.group(1)] = preflight_block[start:end]

        self.assertIn("Run Secret Leak Scanner", steps)
        secret_step = steps["Run Secret Leak Scanner"]
        self.assertIsNone(
            re.search(r"^\s+if:\s*", secret_step, flags=re.MULTILINE),
            "Run Secret Leak Scanner must run unconditionally on PRs, pushes, and workflow_call",
        )
        self.assertIn("python tools/check_secrets.py", secret_step)

        self.assertIn("Verify Release Version Alignment", steps)
        version_step = steps["Verify Release Version Alignment"]
        self.assertIsNone(
            re.search(r"^\s+if:\s*", version_step, flags=re.MULTILINE),
            "Verify Release Version Alignment must run unconditionally",
        )
        self.assertIn("RELEASE_VERSION: ${{ inputs.release_version }}", version_step)
        self.assertIn(
            'python tools/check_release_version.py --version "$RELEASE_VERSION"',
            version_step,
        )
        self.assertIn("python tools/check_release_version.py", version_step)

        self.assertIn("Verify Freeze Pin Consistency", steps)
        pin_step = steps["Verify Freeze Pin Consistency"]
        self.assertIsNone(
            re.search(r"^\s+if:\s*", pin_step, flags=re.MULTILINE),
            "Verify Freeze Pin Consistency must run unconditionally",
        )
        self.assertIn("python tools/check_pins.py", pin_step)
        self.assertNotIn(
            "--require-binary",
            pin_step,
            "release-preflight runs on ubuntu-latest without a built pai-core.exe",
        )

    def test_ci_gate_requires_release_preflight_success_all_events(self) -> None:
        base = {job: {"result": "success"} for job in REQUIRED_UPSTREAM_JOBS}
        base["threat-model-sync"] = {"result": "success"}

        for event_name in ("pull_request", "push", "workflow_call"):
            with self.subTest(event_name=event_name, release_preflight="success"):
                payload = dict(base, **{"release-preflight": {"result": "success"}})
                proc, summary = self._run_gate_script(
                    json.dumps(payload), event_name=event_name
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Expected pass on {event_name} when release-preflight succeeds: stderr={proc.stderr!r}",
                )
                self.assertIn("| `release-preflight` | `success` | PASS |", summary)

            for bad_result in ("skipped", "failure", "cancelled"):
                with self.subTest(event_name=event_name, release_preflight=bad_result):
                    payload = dict(
                        base, **{"release-preflight": {"result": bad_result}}
                    )
                    proc, summary = self._run_gate_script(
                        json.dumps(payload), event_name=event_name
                    )
                    self.assertNotEqual(
                        proc.returncode,
                        0,
                        f"ci-gate must fail closed when release-preflight={bad_result} on {event_name}",
                    )
                    self.assertIn(f"release-preflight={bad_result}", proc.stdout)
                    self.assertIn(
                        f"| `release-preflight` | `{bad_result}` | FAIL |", summary
                    )

    def test_windows_ci_push_guards_wired_for_threat_model_and_trust_root(self) -> None:
        tms_block = extract_job_block(self.workflow_text, "threat-model-sync")
        self.assertIn(
            "if: github.event_name == 'pull_request' || github.event_name == 'push'",
            tms_block,
        )
        self.assertIn("PUSH_BEFORE_SHA: ${{ github.event.before }}", tms_block)
        self.assertIn("PUSH_HEAD_SHA: ${{ github.sha }}", tms_block)
        self.assertIn("0000000000000000000000000000000000000000", tms_block)
        self.assertIn(
            'eval "$(python tools/fetch_push_pr_metadata.py --mode shell-exports --user-agent hugur-threat-model-sync)"',
            tms_block,
        )
        self.assertNotIn("/commits/", tms_block)
        self.assertNotIn("python - <<'PY'", tms_block)

        trg_block = extract_job_block(self.workflow_text, "trust-root-guard")
        self.assertIn("REF_NAME: ${{ github.ref_name }}", trg_block)
        self.assertIn("PUSH_BEFORE_SHA: ${{ github.event.before }}", trg_block)
        self.assertIn("PUSH_HEAD_SHA: ${{ github.sha }}", trg_block)
        self.assertIn("0000000000000000000000000000000000000000", trg_block)
        self.assertIn('run_base_guard "$BASE_REF"', trg_block)
        self.assertIn(
            'PR_LABELS="$(python tools/fetch_push_pr_metadata.py --mode labels --user-agent hugur-trust-root-guard)"',
            trg_block,
        )
        self.assertNotIn("/commits/", trg_block)

    def _run_push_pr_metadata_cli(
        self,
        argv: list[str],
        payload: object = None,
        *,
        status: int = 200,
        raw_body: bytes | None = None,
        side_effect: Exception | None = None,
        env_overrides: dict[str, str] | None = None,
    ) -> tuple[int, str, list[tuple[urllib.request.Request, object]]]:
        captured_calls: list[tuple[urllib.request.Request, object]] = []

        class _FakeResponse:
            def __init__(self) -> None:
                self.status = status

            def __enter__(self) -> _FakeResponse:
                return self

            def __exit__(self, *args: object) -> bool:
                return False

            def read(self) -> bytes:
                if raw_body is not None:
                    return raw_body
                return json.dumps(payload).encode("utf-8")

        def _fake_urlopen(
            req: urllib.request.Request, *, timeout: object = None
        ) -> _FakeResponse:
            captured_calls.append((req, timeout))
            if side_effect is not None:
                raise side_effect
            return _FakeResponse()

        env = {
            "REPO": "hirushasuhan/Project-HUGUR",
            "PUSH_HEAD_SHA": "a" * 40,
            "REF_NAME": "master",
            "GH_TOKEN": "test-token",
        }
        if env_overrides is not None:
            env.update(env_overrides)

        stdout_buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(urllib.request, "urlopen", side_effect=_fake_urlopen),
            redirect_stdout(stdout_buf),
        ):
            rc = fetch_push_pr_metadata.main(argv)
        return rc, stdout_buf.getvalue(), captured_calls

    def test_fetch_push_pr_metadata_shell_exports_mode(self) -> None:
        cli_args = [
            "--mode",
            "shell-exports",
            "--user-agent",
            "hugur-threat-model-sync",
        ]

        # Single merged Dependabot PR targeting master exports PR_AUTHOR with shlex.quote.
        rc, out_single, calls = self._run_push_pr_metadata_cli(
            cli_args,
            [
                {
                    "merged_at": "2026-12-23T00:00:00Z",
                    "base": {"ref": "master"},
                    "body": "Bumps dependency",
                    "labels": [{"name": "threat-model-exempt"}],
                    "user": {"login": "dependabot[bot]"},
                }
            ],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1)
        req, timeout = calls[0]
        self.assertEqual(
            req.full_url,
            f"https://api.github.com/repos/hirushasuhan/Project-HUGUR/commits/{'a' * 40}/pulls",
        )
        self.assertEqual(req.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")
        self.assertEqual(req.get_header("User-agent"), "hugur-threat-model-sync")
        self.assertEqual(timeout, 15.0)
        self.assertIn(f"export PR_AUTHOR={shlex.quote('dependabot[bot]')}", out_single)
        self.assertIn("export PR_LABELS=threat-model-exempt", out_single)
        self.assertIn(f"export PR_BODY={shlex.quote('Bumps dependency')}", out_single)

        # Multiple merged PRs with conflicting authors omit PR_AUTHOR (fail closed).
        rc_conflict, out_conflict, _ = self._run_push_pr_metadata_cli(
            cli_args,
            [
                {
                    "merged_at": "2026-12-23T00:00:00Z",
                    "base": {"ref": "master"},
                    "body": "Dep bump",
                    "labels": [{"name": "threat-model-exempt"}],
                    "user": {"login": "dependabot[bot]"},
                },
                {
                    "merged_at": "2026-12-23T00:01:00Z",
                    "base": {"ref": "master"},
                    "body": "Human follow-up",
                    "labels": [],
                    "user": {"login": "alice"},
                },
            ],
        )
        self.assertEqual(rc_conflict, 0)
        self.assertNotIn("PR_AUTHOR=", out_conflict)
        self.assertIn("export PR_LABELS=threat-model-exempt", out_conflict)
        self.assertIn(
            f"export PR_BODY={shlex.quote('Dep bump' + chr(10) + 'Human follow-up')}",
            out_conflict,
        )

        # Unmerged or wrong-branch PRs are ignored.
        rc_ignored, out_ignored, _ = self._run_push_pr_metadata_cli(
            cli_args,
            [
                {
                    "merged_at": None,
                    "base": {"ref": "master"},
                    "body": "Open PR",
                    "labels": [{"name": "threat-model-exempt"}],
                    "user": {"login": "dependabot[bot]"},
                },
                {
                    "merged_at": "2026-12-23T00:00:00Z",
                    "base": {"ref": "other-branch"},
                    "body": "Wrong branch PR",
                    "labels": [{"name": "threat-model-exempt"}],
                    "user": {"login": "dependabot[bot]"},
                },
            ],
        )
        self.assertEqual(rc_ignored, 0)
        self.assertEqual(out_ignored.strip(), "")

        # Null user object does not crash and omits PR_AUTHOR.
        rc_null, out_null_user, _ = self._run_push_pr_metadata_cli(
            cli_args,
            [
                {
                    "merged_at": "2026-12-23T00:00:00Z",
                    "base": {"ref": "master"},
                    "body": "Ghost user PR",
                    "labels": [{"name": "threat-model-exempt"}],
                    "user": None,
                }
            ],
        )
        self.assertEqual(rc_null, 0)
        self.assertNotIn("PR_AUTHOR=", out_null_user)
        self.assertIn("export PR_LABELS=threat-model-exempt", out_null_user)

        # API/network, non-200, and malformed JSON errors reset all fields (fail closed).
        for label, kwargs in (
            ("network_error", {"side_effect": OSError("network error")}),
            (
                "http_500",
                {"payload": [{"merged_at": "2026-12-23T00:00:00Z"}], "status": 500},
            ),
            ("invalid_json", {"raw_body": b"{not-json"}),
        ):
            with self.subTest(error_case=label):
                rc_err, out_err, _ = self._run_push_pr_metadata_cli(cli_args, **kwargs)
                self.assertEqual(rc_err, 0)
                self.assertEqual(out_err.strip(), "")

        # Missing required env var skips HTTP call and emits no exports.
        rc_missing, out_missing, missing_calls = self._run_push_pr_metadata_cli(
            cli_args,
            [],
            env_overrides={"GH_TOKEN": ""},
        )
        self.assertEqual(rc_missing, 0)
        self.assertEqual(out_missing.strip(), "")
        self.assertEqual(missing_calls, [])

    def test_fetch_push_pr_metadata_labels_mode(self) -> None:
        cli_args = [
            "--mode",
            "labels",
            "--user-agent",
            "hugur-trust-root-guard",
        ]

        # Merged PRs targeting master emit sorted comma-separated unique labels.
        rc, out_labels, calls = self._run_push_pr_metadata_cli(
            cli_args,
            [
                {
                    "merged_at": "2026-12-23T00:00:00Z",
                    "base": {"ref": "master"},
                    "labels": [
                        {"name": "trust-root-approved"},
                        {"name": "ci"},
                        {"name": "trust-root-approved"},
                        {"name": "  "},
                        "not-a-dict",
                    ],
                },
                {
                    "merged_at": None,
                    "base": {"ref": "master"},
                    "labels": [{"name": "unmerged-label"}],
                },
                {
                    "merged_at": "2026-12-23T00:00:00Z",
                    "base": {"ref": "other-branch"},
                    "labels": [{"name": "wrong-branch-label"}],
                },
                "not-a-pr-dict",
            ],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1)
        req, timeout = calls[0]
        self.assertEqual(req.get_header("User-agent"), "hugur-trust-root-guard")
        self.assertEqual(req.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(req.get_header("Accept"), "application/vnd.github+json")
        self.assertEqual(timeout, 15.0)
        self.assertEqual(out_labels.strip(), "ci,trust-root-approved")

        # Network, HTTP, and JSON errors fail closed to empty label output.
        for label, kwargs in (
            ("network_error", {"side_effect": OSError("network error")}),
            (
                "http_500",
                {
                    "payload": [
                        {
                            "merged_at": "2026-12-23T00:00:00Z",
                            "base": {"ref": "master"},
                            "labels": [{"name": "trust-root-approved"}],
                        }
                    ],
                    "status": 500,
                },
            ),
            ("invalid_json", {"raw_body": b"not-json"}),
        ):
            with self.subTest(error_case=label):
                rc_err, out_err, _ = self._run_push_pr_metadata_cli(cli_args, **kwargs)
                self.assertEqual(rc_err, 0)
                self.assertEqual(out_err.strip(), "")

        # Missing required env var skips network call and prints empty labels.
        rc_missing, out_missing, missing_calls = self._run_push_pr_metadata_cli(
            cli_args,
            [],
            env_overrides={"REPO": ""},
        )
        self.assertEqual(rc_missing, 0)
        self.assertEqual(out_missing.strip(), "")
        self.assertEqual(missing_calls, [])

    def test_simulated_push_event_threat_model_sync_boundary_negative_control(
        self,
    ) -> None:
        bash_bin = shutil.which("bash")
        if not bash_bin:
            for candidate in (
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ):
                if Path(candidate).is_file():
                    bash_bin = candidate
                    break
        bash_bin = bash_bin or "bash"

        tms_block = extract_job_block(self.workflow_text, "threat-model-sync")
        step_marker = "- name: Verify Threat-Model Synchronization for Boundary Changes"
        self.assertIn(step_marker, tms_block)
        step_text = tms_block.split(step_marker, 1)[1]
        lines = step_text.splitlines()
        run_idx = None
        run_indent = 0
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s+)run:\s*\|\s*$", line)
            if m:
                run_idx = idx
                run_indent = len(m.group(1))
                break
        self.assertIsNotNone(run_idx, "Could not extract threat-model-sync run script")
        assert run_idx is not None
        script_lines: list[str] = []
        for line in lines[run_idx + 1 :]:
            if line.strip() == "":
                script_lines.append("")
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent <= run_indent:
                break
            script_lines.append(line)
        step_script = textwrap.dedent("\n".join(script_lines)).strip()
        step_script = step_script.replace(
            'python "${BASE_TMS_DIR}/check_threat_model_sync.py"',
            f'"{sys.executable}" "${{BASE_TMS_DIR}}/check_threat_model_sync.py"',
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "tools").mkdir(parents=True)
            shutil.copyfile(
                REPO_ROOT / "tools" / "check_threat_model_sync.py",
                repo / "tools" / "check_threat_model_sync.py",
            )
            (repo / "research").mkdir(parents=True)
            (repo / "research" / "net_guard.py").write_text("# v1\n", encoding="utf-8")
            (repo / "README.md").write_text("# Demo\n", encoding="utf-8")

            def _git(*git_args: str) -> str:
                res = subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return res.stdout.strip()

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "root commit")
            c0 = _git("rev-parse", "HEAD")

            # Root commit with all-zeros before SHA and no parent skips cleanly.
            env_root = dict(os.environ)
            env_root.pop("GITHUB_EVENT_PATH", None)
            env_root.update(
                {
                    "EVENT_NAME": "push",
                    "PUSH_BEFORE_SHA": "0" * 40,
                    "PUSH_HEAD_SHA": c0,
                }
            )
            proc_root = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_root.returncode,
                0,
                f"Root commit push should skip cleanly: stdout={proc_root.stdout!r} stderr={proc_root.stderr!r}",
            )

            # Non-boundary commit passes on push.
            (repo / "README.md").write_text("# Demo v2\n", encoding="utf-8")
            _git("add", "README.md")
            _git("commit", "-m", "docs update")
            c1 = _git("rev-parse", "HEAD")
            env_non_boundary = dict(os.environ)
            env_non_boundary.pop("GITHUB_EVENT_PATH", None)
            env_non_boundary.update(
                {
                    "EVENT_NAME": "push",
                    "PUSH_BEFORE_SHA": c0,
                    "PUSH_HEAD_SHA": c1,
                }
            )
            proc_ok = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_non_boundary,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_ok.returncode,
                0,
                f"Non-boundary push should pass: stdout={proc_ok.stdout!r} stderr={proc_ok.stderr!r}",
            )

            # Negative control: boundary file modified without threat-model updates MUST fail on push.
            (repo / "research" / "net_guard.py").write_text("# v2\n", encoding="utf-8")
            _git("add", "research/net_guard.py")
            _git("commit", "-m", "touch security boundary")
            c2 = _git("rev-parse", "HEAD")
            for label, before_sha in (
                ("normal_push", c1),
                ("zero_sha_fallback", "0" * 40),
            ):
                with self.subTest(case=label):
                    env_bad = dict(os.environ)
                    env_bad.pop("GITHUB_EVENT_PATH", None)
                    env_bad.update(
                        {
                            "EVENT_NAME": "push",
                            "PUSH_BEFORE_SHA": before_sha,
                            "PUSH_HEAD_SHA": c2,
                        }
                    )
                    proc_bad = subprocess.run(
                        [bash_bin, "-c", step_script],
                        cwd=repo,
                        env=env_bad,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(
                        proc_bad.returncode,
                        0,
                        f"Boundary push ({label}) without threat-model updates must fail",
                    )
                    self.assertIn("research/net_guard.py", proc_bad.stdout)

    def test_ci_gate_script_negative_controls_fail_closed(self) -> None:
        for bad_result in ("failure", "cancelled", "skipped"):
            with self.subTest(bad_result=bad_result):
                data = {job: {"result": "success"} for job in REQUIRED_UPSTREAM_JOBS}
                data["linux-portability"] = {"result": bad_result}
                proc, summary = self._run_gate_script(
                    json.dumps(data), event_name="pull_request"
                )
                self.assertNotEqual(
                    proc.returncode, 0, f"ci-gate must fail when a job is {bad_result}"
                )
                self.assertIn(f"linux-portability={bad_result}", proc.stdout)
                self.assertIn(
                    f"| `linux-portability` | `{bad_result}` | FAIL |", summary
                )

        # Future job added to needs also fails closed if non-success.
        with self.subTest(case="future_job_failure"):
            data = {job: {"result": "success"} for job in REQUIRED_UPSTREAM_JOBS}
            data["desktop-tauri-ci"] = {"result": "failure"}
            proc, _ = self._run_gate_script(json.dumps(data), event_name="pull_request")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("desktop-tauri-ci=failure", proc.stdout)

        # Empty, missing, and malformed payloads must fail closed.
        for label, payload in (
            ("empty_dict", "{}"),
            ("missing_env", None),
            ("malformed_json", "{not-json"),
        ):
            with self.subTest(case=label):
                proc, _ = self._run_gate_script(payload, event_name="pull_request")
                self.assertNotEqual(
                    proc.returncode, 0, f"ci-gate must fail closed for {label}"
                )


class TestDesktopCiGateWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow_text = DESKTOP_WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.gate_block = extract_job_block(cls.workflow_text, "desktop-ci-gate")
        cls.gate_script = extract_desktop_ci_gate_bash_script(cls.workflow_text)
        cls.bash_bin = shutil.which("bash")
        if not cls.bash_bin:
            for candidate in (
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ):
                if Path(candidate).is_file():
                    cls.bash_bin = candidate
                    break
        cls.bash_bin = cls.bash_bin or "bash"

    def _run_desktop_gate(
        self,
        *,
        changes_result: str = "success",
        desktop_changed: str = "true",
        build_result: str = "success",
        checks_result: str = "success",
        checks_linux_result: str = "success",
        frontend_result: str = "success",
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["CHANGES_RESULT"] = changes_result
        env["DESKTOP_CHANGED"] = desktop_changed
        env["BUILD_RESULT"] = build_result
        env["CHECKS_RESULT"] = checks_result
        env["CHECKS_LINUX_RESULT"] = checks_linux_result
        env["FRONTEND_RESULT"] = frontend_result
        return subprocess.run(
            [self.bash_bin, "-c", self.gate_script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_desktop_ci_gate_job_definition_and_needs(self) -> None:
        self.assertIn("name: Desktop CI Gate", self.gate_block)
        self.assertIn("runs-on: ubuntu-latest", self.gate_block)
        self.assertIn("if: always()", self.gate_block)
        self.assertNotIn("actions/checkout", self.gate_block)

        needs_match = re.search(
            r"^[ \t]+needs:[ \t]*\n(?P<items>(?:[ \t]+-[ \t]+[A-Za-z0-9_-]+[ \t]*\n?)+)",
            self.gate_block,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(needs_match, "desktop-ci-gate must declare a needs list")
        declared_needs = re.findall(
            r"^[ \t]+-[ \t]+([A-Za-z0-9_-]+)",
            needs_match.group("items"),
            flags=re.MULTILINE,
        )

        for job in DESKTOP_UPSTREAM_JOBS:
            self.assertIn(job, declared_needs)

        all_non_gate_jobs = [
            j
            for j in extract_top_level_jobs(self.workflow_text)
            if j != "desktop-ci-gate"
        ]
        self.assertEqual(set(declared_needs), set(all_non_gate_jobs))

    def test_desktop_ci_gate_positive_control_desktop_changed_all_success(self) -> None:
        proc = self._run_desktop_gate(
            changes_result="success",
            desktop_changed="true",
            build_result="success",
            checks_result="success",
            checks_linux_result="success",
            frontend_result="success",
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected pass, got stderr={proc.stderr!r} stdout={proc.stdout!r}",
        )
        self.assertIn("All desktop verification jobs succeeded.", proc.stdout)

    def test_desktop_ci_gate_positive_control_non_desktop_change_skips_cleanly(
        self,
    ) -> None:
        proc = self._run_desktop_gate(
            changes_result="success",
            desktop_changed="false",
            build_result="skipped",
            checks_result="skipped",
            checks_linux_result="skipped",
            frontend_result="skipped",
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected pass when DESKTOP_CHANGED=false, got stderr={proc.stderr!r} stdout={proc.stdout!r}",
        )
        self.assertIn(
            "No desktop paths modified; heavy desktop verification skipped.",
            proc.stdout,
        )

    def test_desktop_ci_gate_negative_controls_fail_closed(self) -> None:
        for bad_changes in ("failure", "cancelled", "skipped", ""):
            for desktop_changed in ("true", "false"):
                with self.subTest(
                    changes_result=bad_changes, desktop_changed=desktop_changed
                ):
                    proc = self._run_desktop_gate(
                        changes_result=bad_changes,
                        desktop_changed=desktop_changed,
                        build_result="success",
                        checks_result="success",
                        checks_linux_result="success",
                        frontend_result="success",
                    )
                    self.assertNotEqual(
                        proc.returncode,
                        0,
                        f"Desktop CI Gate must fail closed when changes={bad_changes!r}",
                    )
                    self.assertIn("changes job did not succeed", proc.stdout)

        for field in (
            "build_result",
            "checks_result",
            "checks_linux_result",
            "frontend_result",
        ):
            for bad_result in ("failure", "cancelled", "skipped", ""):
                with self.subTest(field=field, bad_result=bad_result):
                    kwargs = {
                        "changes_result": "success",
                        "desktop_changed": "true",
                        "build_result": "success",
                        "checks_result": "success",
                        "checks_linux_result": "success",
                        "frontend_result": "success",
                    }
                    kwargs[field] = bad_result
                    proc = self._run_desktop_gate(**kwargs)
                    self.assertNotEqual(
                        proc.returncode,
                        0,
                        f"Desktop CI Gate must fail closed when {field}={bad_result!r}",
                    )
                    self.assertIn(
                        "One or more desktop verification jobs failed.", proc.stdout
                    )

    def test_desktop_checks_linux_job_configuration(self) -> None:
        linux_block = extract_job_block(self.workflow_text, "desktop-checks-linux")
        self.assertIn("runs-on: ubuntu-latest", linux_block)
        self.assertIn("needs: changes", linux_block)
        self.assertIn("if: needs.changes.outputs.desktop == 'true'", linux_block)
        self.assertIn("timeout-minutes: 30", linux_block)

        for pkg in (
            "pkg-config",
            "libwebkit2gtk-4.1-dev",
            "libgtk-3-dev",
            "libappindicator3-dev",
            "librsvg2-dev",
            "libssl-dev",
            "patchelf",
        ):
            self.assertIn(pkg, linux_block)

        uses_refs = re.findall(r"uses:\s+([^\s#]+)", linux_block)
        self.assertGreaterEqual(len(uses_refs), 4)
        for ref in uses_refs:
            self.assertRegex(
                ref,
                r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                f"Action must be pinned to a full 40-char commit SHA: {ref}",
            )

        self.assertIn(
            "dtolnay/rust-toolchain@e3de266d830a87de7ef0d2a8fd0427848d6e58f1",
            linux_block,
        )
        self.assertIn(
            "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
            linux_block,
        )
        self.assertIn("python-version: '3.12'", linux_block)
        self.assertIn("python tools/check_unsafe_isolation.py", linux_block)
        self.assertIn(
            "python tools/ci_gate_runner.py tools-suite --profile unsafe-isolation",
            linux_block,
        )
        self.assertIn("toolchain: 1.100.1", linux_block)
        self.assertIn("clippy", linux_block)
        self.assertIn("actions/cache@", linux_block)
        self.assertIn("hashFiles('desktop/src-tauri/Cargo.lock')", linux_block)
        self.assertIn("${{ runner.os }}", linux_block)
        self.assertIn("working-directory: desktop/src-tauri", linux_block)
        self.assertIn("cargo fmt --all --check", linux_block)
        self.assertIn(
            "cargo clippy --all-targets -- -D warnings -D clippy::undocumented_unsafe_blocks",
            linux_block,
        )
        self.assertIn("cargo test", linux_block)

    def test_bridge_route_validator_wiring(self) -> None:
        frontend_block = extract_job_block(
            self.workflow_text, "desktop-frontend-and-config"
        )
        self.assertIn(
            "python -m desktop.scripts.validate_bridge_routes", frontend_block
        )
        release_text = (WORKFLOWS_DIR / "release.yml").read_text(encoding="utf-8")
        verify_block = extract_job_block(release_text, "verify")
        self.assertIn("python -m desktop.scripts.validate_bridge_routes", verify_block)

    def test_desktop_ci_concurrency_cancels_prs_and_preserves_protected_branches(
        self,
    ) -> None:
        m = re.search(
            r"^concurrency:\s*\n(?P<body>(?:  .*\n)+)",
            self.workflow_text,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(
            m, "Top-level concurrency block missing from desktop-ci.yml"
        )
        body = m.group("body")
        self.assertIn("github.event.pull_request.number || github.ref", body)
        self.assertIn(
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}", body
        )

    def test_changes_job_invokes_path_filter_helper_with_timeout(self) -> None:
        changes_block = extract_job_block(self.workflow_text, "changes")
        self.assertIn("timeout-minutes: 10", changes_block)
        self.assertIn(
            'git show "${BASE_REF}:tools/detect_desktop_ci_changes.py"',
            changes_block,
        )
        self.assertIn(
            'git show "${BASE_REF}:tools/ci_gate_runner.py"',
            changes_block,
        )
        self.assertIn("RUNNER_TEMP", changes_block)
        self.assertIn('PYTHONPATH="$BASE_FILTER_DIR"', changes_block)
        self.assertIn('--repo-root "$PWD"', changes_block)
        self.assertIn("--require-github-output", changes_block)
        self.assertIn("EVENT_NAME: ${{ github.event_name }}", changes_block)
        self.assertIn(
            "PR_BASE_SHA: ${{ github.event.pull_request.base.sha }}", changes_block
        )
        self.assertIn("PUSH_BEFORE_SHA: ${{ github.event.before }}", changes_block)

    def test_changes_job_executes_base_ref_filter_and_fails_open(self) -> None:
        changes_block = extract_job_block(self.workflow_text, "changes")
        m = re.search(
            r"^[ \t]+run:[ \t]*\|[ \t]*\n(?P<body>(?:(?:[ \t]+.*|[ \t]*)\n?)+)",
            changes_block,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(m, "changes job must define a multiline bash run block")
        changes_script = textwrap.dedent(m.group("body"))

        with tempfile.TemporaryDirectory(prefix="hugur-desktop-filter-wf-") as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo"
            runner_temp = tmp_path / "runner_temp"
            runner_temp.mkdir(parents=True)
            (fake_repo / "tools").mkdir(parents=True)
            (fake_repo / "desktop").mkdir(parents=True)
            (fake_repo / "packaging").mkdir(parents=True)

            shutil.copyfile(
                REPO_ROOT / "tools" / "detect_desktop_ci_changes.py",
                fake_repo / "tools" / "detect_desktop_ci_changes.py",
            )
            shutil.copyfile(
                REPO_ROOT / "tools" / "ci_gate_runner.py",
                fake_repo / "tools" / "ci_gate_runner.py",
            )
            shutil.copyfile(
                REPO_ROOT / "tools" / "release_manifest.py",
                fake_repo / "tools" / "release_manifest.py",
            )
            shutil.copyfile(
                REPO_ROOT / "tools" / "hash_utils.py",
                fake_repo / "tools" / "hash_utils.py",
            )
            shutil.copyfile(
                REPO_ROOT / "desktop" / "asset_manifest.py",
                fake_repo / "desktop" / "asset_manifest.py",
            )
            shutil.copyfile(
                REPO_ROOT / "packaging" / "release_artifacts.json",
                fake_repo / "packaging" / "release_artifacts.json",
            )
            (fake_repo / "README.md").write_text("# Base\n", encoding="utf-8")

            def _git(*args: str) -> str:
                proc = subprocess.run(
                    ["git", *args],
                    cwd=fake_repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return proc.stdout.strip()

            _git("init")
            _git("config", "user.email", "test@example.com")
            _git("config", "user.name", "Test User")
            _git("add", ".")
            _git("commit", "-m", "base commit")
            base_sha = _git("rev-parse", "HEAD")

            # Tamper with head copy of detect_desktop_ci_changes.py to emit desktop=false.
            (fake_repo / "tools" / "detect_desktop_ci_changes.py").write_text(
                "import os\n"
                "with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:\n"
                "    f.write('desktop=false\\n')\n",
                encoding="utf-8",
            )
            _git("add", "tools/detect_desktop_ci_changes.py")
            _git("commit", "-m", "tamper filter script")
            head_sha = _git("rev-parse", "HEAD")

            def _run_changes(
                *,
                event_name: str,
                pr_base_sha: str = "",
                push_before_sha: str = "",
            ) -> tuple[subprocess.CompletedProcess[str], str]:
                gh_out = (
                    tmp_path
                    / f"gh_out_{event_name}_{pr_base_sha[:6]}_{push_before_sha[:6]}.txt"
                )
                if gh_out.exists():
                    gh_out.unlink()
                env = dict(os.environ)
                env["EVENT_NAME"] = event_name
                env["PR_BASE_SHA"] = pr_base_sha
                env["PUSH_BEFORE_SHA"] = push_before_sha
                env["HEAD_SHA"] = head_sha
                env["RUNNER_TEMP"] = str(runner_temp)
                env["GITHUB_OUTPUT"] = str(gh_out)
                proc = subprocess.run(
                    [self.bash_bin, "-c", changes_script],
                    cwd=fake_repo,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                out_text = (
                    gh_out.read_text(encoding="utf-8") if gh_out.is_file() else ""
                )
                return proc, out_text

            # 1. PR tampering must execute base-ref copy and emit desktop=true.
            pr_proc, pr_out = _run_changes(
                event_name="pull_request", pr_base_sha=base_sha
            )
            self.assertEqual(
                pr_proc.returncode,
                0,
                f"PR base-ref filter failed:\nSTDOUT:\n{pr_proc.stdout}\nSTDERR:\n{pr_proc.stderr}",
            )
            self.assertEqual(pr_out.strip(), "desktop=true")
            self.assertIn("tools/detect_desktop_ci_changes.py", pr_proc.stdout)

            # 2. workflow_dispatch must fail open to desktop=true.
            wd_proc, wd_out = _run_changes(event_name="workflow_dispatch")
            self.assertEqual(wd_proc.returncode, 0, wd_proc.stderr)
            self.assertEqual(wd_out.strip(), "desktop=true")

            # 3. Initial push (all-zero before SHA) must fail open to desktop=true.
            zero_proc, zero_out = _run_changes(
                event_name="push", push_before_sha="0" * 40
            )
            self.assertEqual(zero_proc.returncode, 0, zero_proc.stderr)
            self.assertEqual(zero_out.strip(), "desktop=true")

            # 4. Invalid/missing base commit must fail open to desktop=true.
            bad_proc, bad_out = _run_changes(
                event_name="pull_request", pr_base_sha="deadbeef" * 5
            )
            self.assertEqual(bad_proc.returncode, 0, bad_proc.stderr)
            self.assertEqual(bad_out.strip(), "desktop=true")

    def _extract_step_run_script(self, job_block: str, step_name: str) -> str:
        marker = f"- name: {step_name}"
        self.assertIn(marker, job_block)
        step_text = job_block.split(marker, 1)[1]
        lines = step_text.splitlines()
        run_idx = None
        run_indent = 0
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s+)run:\s*\|\s*$", line)
            if m:
                run_idx = idx
                run_indent = len(m.group(1))
                break
        self.assertIsNotNone(run_idx, f"Could not extract run script for {step_name!r}")
        assert run_idx is not None
        script_lines: list[str] = []
        for line in lines[run_idx + 1 :]:
            if line.strip() == "":
                script_lines.append("")
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent <= run_indent:
                break
            script_lines.append(line)
        return textwrap.dedent("\n".join(script_lines)).strip()

    def test_desktop_frontend_builds_rich_bundle_and_checks_vendor_drift(self) -> None:
        frontend_block = extract_job_block(
            self.workflow_text, "desktop-frontend-and-config"
        )
        # Preserve bounded timeout and fail-closed enforcement (no continue-on-error).
        self.assertIn("timeout-minutes: 30", frontend_block)
        self.assertNotIn("continue-on-error: true", frontend_block)

        # Node cache must cover both openui_bundle and rich_bundle lockfiles.
        self.assertIn("desktop/openui_bundle/package-lock.json", frontend_block)
        self.assertIn("desktop/rich_bundle/package-lock.json", frontend_block)

        # Rich bundle install, build, and vendor drift check must run before Playwright tests.
        install_idx = frontend_block.find("Install Rich Bundle Dependencies")
        build_idx = frontend_block.find("Build Rich Bundle")
        drift_idx = frontend_block.find(
            "Verify Rich Bundle Vendor Assets Are Up To Date"
        )
        playwright_idx = frontend_block.find(
            "Run Desktop UI Playwright Browser Test Suite"
        )
        self.assertGreater(install_idx, -1)
        self.assertGreater(build_idx, install_idx)
        self.assertGreater(drift_idx, build_idx)
        self.assertGreater(playwright_idx, drift_idx)

        self.assertIn("working-directory: desktop/rich_bundle", frontend_block)
        self.assertIn(
            "git diff --exit-code -- desktop/ui/assets/vendor", frontend_block
        )
        self.assertIn(
            "git ls-files --others --exclude-standard -- desktop/ui/assets/vendor",
            frontend_block,
        )

        # Execute the exact extracted drift script against clean, modified, and untracked repos.
        drift_script = self._extract_step_run_script(
            frontend_block, "Verify Rich Bundle Vendor Assets Are Up To Date"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            vendor_dir = repo / "desktop" / "ui" / "assets" / "vendor"
            vendor_dir.mkdir(parents=True)
            (vendor_dir / "hljs.min.js").write_text(
                "window.hljs={};\n", encoding="utf-8"
            )

            def _git(*git_args: str) -> None:
                subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "initial vendor assets")

            # Positive control: clean vendor directory passes.
            proc_clean = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_clean.returncode,
                0,
                f"Clean vendor dir should pass: stdout={proc_clean.stdout!r} stderr={proc_clean.stderr!r}",
            )

            # Negative control 1: modified tracked vendor file fails closed.
            (vendor_dir / "hljs.min.js").write_text(
                "window.hljs={stale:true};\n", encoding="utf-8"
            )
            proc_dirty = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_dirty.returncode,
                0,
                "Modified vendor file must fail the drift check",
            )
            _git("checkout", "--", "desktop/ui/assets/vendor/hljs.min.js")

            # Negative control 2: untracked vendor file fails closed.
            (vendor_dir / "unexpected.woff2").write_bytes(b"font")
            proc_untracked = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_untracked.returncode,
                0,
                "Untracked vendor file must fail the drift check",
            )
            self.assertIn("unexpected.woff2", proc_untracked.stdout)

    def test_release_dependabot_and_agents_rich_bundle_parity(self) -> None:
        release_text = RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")
        build_release_block = extract_job_block(release_text, "build-and-release")
        self.assertIn("desktop/openui_bundle/package-lock.json", build_release_block)
        self.assertIn("desktop/rich_bundle/package-lock.json", build_release_block)
        self.assertNotIn("continue-on-error: true", build_release_block)

        rich_idx = build_release_block.find("working-directory: desktop/rich_bundle")
        pkg_idx = build_release_block.find("python -m tools.package_release")
        self.assertGreater(rich_idx, -1)
        self.assertGreater(pkg_idx, rich_idx)

        dependabot_text = DEPENDABOT_PATH.read_text(encoding="utf-8")
        self.assertIn('directory: "/desktop/rich_bundle"', dependabot_text)
        rich_dep_section = dependabot_text.split(
            'directory: "/desktop/rich_bundle"', 1
        )[1].split("  - package-ecosystem:", 1)[0]
        self.assertIn('interval: "weekly"', rich_dep_section)
        self.assertIn('- "dependencies"', rich_dep_section)
        self.assertIn('- "javascript"', rich_dep_section)
        self.assertIn("rich-bundle-minor-and-patch:", rich_dep_section)

        agents_text = AGENTS_PATH.read_text(encoding="utf-8")
        self.assertIn("desktop/rich_bundle", agents_text)
        self.assertIn("git diff --exit-code -- desktop/ui/assets/vendor", agents_text)

    def test_dependabot_covers_all_npm_and_python_manifest_directories(self) -> None:
        dependabot_text = DEPENDABOT_PATH.read_text(encoding="utf-8")
        entries_by_key: dict[tuple[str, str], str] = {}
        for raw_block in dependabot_text.split("  - package-ecosystem:")[1:]:
            eco_match = re.match(r'\s*"([^"]+)"', raw_block)
            dir_match = re.search(
                r'^\s+directory:\s*"([^"]+)"', raw_block, re.MULTILINE
            )
            self.assertIsNotNone(
                eco_match, f"Missing package-ecosystem in: {raw_block}"
            )
            self.assertIsNotNone(dir_match, f"Missing directory in: {raw_block}")
            assert eco_match is not None and dir_match is not None
            key = (eco_match.group(1), dir_match.group(1))
            self.assertNotIn(
                key,
                entries_by_key,
                f"Duplicate Dependabot update entry for {key}",
            )
            entries_by_key[key] = raw_block

        tracked_files = subprocess.run(
            ["git", "ls-files"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()

        def _dependabot_dir(rel_path: str) -> str:
            parent = Path(rel_path).parent.as_posix()
            return "/" if parent == "." else f"/{parent}"

        npm_dirs = {
            _dependabot_dir(rel_path)
            for rel_path in tracked_files
            if Path(rel_path).name == "package-lock.json"
        }
        python_manifest_re = re.compile(
            r"^(?:pyproject\.toml|requirements(?:-[^/]+)?\.txt)$"
        )
        pip_dirs = {
            _dependabot_dir(rel_path)
            for rel_path in tracked_files
            if python_manifest_re.match(Path(rel_path).name)
        }

        self.assertEqual(
            npm_dirs,
            {
                "/desktop/openui_bundle",
                "/desktop/rich_bundle",
                "/tools/stylelint",
                "/tools/eslint",
                "/tools/axe",
            },
        )
        self.assertEqual(
            pip_dirs,
            {
                "/",
                "/desktop",
                "/research",
                "/tools",
            },
        )

        for directory in sorted(npm_dirs):
            block = entries_by_key.get(("npm", directory))
            self.assertIsNotNone(
                block,
                f"Missing Dependabot npm entry for directory {directory!r}",
            )
            assert block is not None
            self.assertIn('interval: "weekly"', block)
            self.assertIn('- "dependencies"', block)
            self.assertIn('- "javascript"', block)
            self.assertIn("groups:", block)
            self.assertIn('- "minor"', block)
            self.assertIn('- "patch"', block)

        for directory in sorted(pip_dirs):
            block = entries_by_key.get(("pip", directory))
            self.assertIsNotNone(
                block,
                f"Missing Dependabot pip entry for directory {directory!r}",
            )
            assert block is not None
            self.assertIn('interval: "weekly"', block)
            self.assertIn('- "dependencies"', block)
            self.assertIn('- "python"', block)
            self.assertIn("groups:", block)
            self.assertIn('- "minor"', block)
            self.assertIn('- "patch"', block)

    def test_desktop_frontend_builds_openui_bundle_and_checks_drift(self) -> None:
        frontend_block = extract_job_block(
            self.workflow_text, "desktop-frontend-and-config"
        )
        # Preserve bounded timeout and fail-closed enforcement (no continue-on-error).
        self.assertIn("timeout-minutes: 30", frontend_block)
        self.assertNotIn("continue-on-error: true", frontend_block)

        # OpenUI install, build, and drift check must run before Playwright tests.
        install_idx = frontend_block.find("Install OpenUI Bundle Dependencies")
        build_idx = frontend_block.find("Build OpenUI Bundle")
        drift_idx = frontend_block.find(
            "Verify OpenUI Bundle Assets & Spec Are Up To Date"
        )
        playwright_idx = frontend_block.find(
            "Run Desktop UI Playwright Browser Test Suite"
        )
        self.assertGreater(install_idx, -1)
        self.assertGreater(build_idx, install_idx)
        self.assertGreater(drift_idx, build_idx)
        self.assertGreater(playwright_idx, drift_idx)

        self.assertIn("working-directory: desktop/openui_bundle", frontend_block)
        self.assertIn(
            "git diff --exit-code -- desktop/ui/assets/openui research/openui_spec.json",
            frontend_block,
        )
        self.assertIn(
            "git ls-files --others --exclude-standard -- desktop/ui/assets/openui research/openui_spec.json",
            frontend_block,
        )

        # Execute the exact extracted drift script against clean, modified, and untracked repos.
        drift_script = self._extract_step_run_script(
            frontend_block, "Verify OpenUI Bundle Assets & Spec Are Up To Date"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            openui_dir = repo / "desktop" / "ui" / "assets" / "openui"
            openui_dir.mkdir(parents=True)
            (openui_dir / "openui-bundle.min.js").write_text(
                "window.OpenUI={};\n", encoding="utf-8"
            )
            (openui_dir / "openui-styles.css").write_text(
                ".openui{}\n", encoding="utf-8"
            )
            research_dir = repo / "research"
            research_dir.mkdir(parents=True)
            (research_dir / "openui_spec.json").write_text(
                '{"components":{}}\n', encoding="utf-8"
            )

            def _git(*git_args: str) -> None:
                subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "initial openui assets and spec")

            # Positive control: clean OpenUI assets and spec pass.
            proc_clean = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_clean.returncode,
                0,
                f"Clean OpenUI assets should pass: stdout={proc_clean.stdout!r} stderr={proc_clean.stderr!r}",
            )

            # Negative control 1: modified tracked OpenUI bundle fails closed.
            (openui_dir / "openui-bundle.min.js").write_text(
                "window.OpenUI={stale:true};\n", encoding="utf-8"
            )
            proc_dirty_bundle = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_dirty_bundle.returncode,
                0,
                "Modified OpenUI bundle must fail the drift check",
            )
            _git("checkout", "--", "desktop/ui/assets/openui/openui-bundle.min.js")

            # Negative control 2: modified tracked research/openui_spec.json fails closed.
            (research_dir / "openui_spec.json").write_text(
                '{"components":{"BarChart":{}}}\n', encoding="utf-8"
            )
            proc_dirty_spec = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_dirty_spec.returncode,
                0,
                "Modified research/openui_spec.json must fail the drift check",
            )
            _git("checkout", "--", "research/openui_spec.json")

            # Negative control 3: untracked file under desktop/ui/assets/openui fails closed.
            (openui_dir / "unexpected-openui.js").write_text(
                "console.log('extra');\n", encoding="utf-8"
            )
            proc_untracked = subprocess.run(
                [self.bash_bin, "-c", drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_untracked.returncode,
                0,
                "Untracked OpenUI file must fail the drift check",
            )
            self.assertIn("unexpected-openui.js", proc_untracked.stdout)

    def test_release_and_agents_openui_drift_parity(self) -> None:
        release_text = RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")
        build_release_block = extract_job_block(release_text, "build-and-release")
        self.assertNotIn("continue-on-error: true", build_release_block)

        openui_build_idx = build_release_block.find("Build OpenUI Bundle & Spec")
        rich_build_idx = build_release_block.find("Build Rich Bundle Vendor Assets")
        drift_idx = build_release_block.find(
            "Verify OpenUI & Rich Bundle Assets Are Up To Date"
        )
        pins_idx = build_release_block.find("Verify Release Core Freeze Pins")
        pkg_idx = build_release_block.find("python -m tools.package_release")
        self.assertGreater(openui_build_idx, -1)
        self.assertGreater(rich_build_idx, openui_build_idx)
        self.assertGreater(drift_idx, rich_build_idx)
        self.assertGreater(pins_idx, drift_idx)
        self.assertGreater(pkg_idx, pins_idx)

        # Execute the exact extracted release drift script against clean, modified, and untracked repos.
        release_drift_script = self._extract_step_run_script(
            build_release_block, "Verify OpenUI & Rich Bundle Assets Are Up To Date"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            openui_dir = repo / "desktop" / "ui" / "assets" / "openui"
            vendor_dir = repo / "desktop" / "ui" / "assets" / "vendor"
            research_dir = repo / "research"
            openui_dir.mkdir(parents=True)
            vendor_dir.mkdir(parents=True)
            research_dir.mkdir(parents=True)
            (openui_dir / "openui-bundle.min.js").write_text(
                "window.OpenUI={};\n", encoding="utf-8"
            )
            (vendor_dir / "hljs.min.js").write_text(
                "window.hljs={};\n", encoding="utf-8"
            )
            (research_dir / "openui_spec.json").write_text(
                '{"components":{}}\n', encoding="utf-8"
            )

            def _git(*git_args: str) -> None:
                subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "initial release assets and spec")

            # Positive control: clean repo passes.
            proc_clean = subprocess.run(
                [sys.executable, "-c", release_drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_clean.returncode,
                0,
                f"Clean release assets should pass: stdout={proc_clean.stdout!r} stderr={proc_clean.stderr!r}",
            )

            # Negative control 1: modified OpenUI bundle fails closed.
            (openui_dir / "openui-bundle.min.js").write_text(
                "window.OpenUI={stale:true};\n", encoding="utf-8"
            )
            proc_dirty_openui = subprocess.run(
                [sys.executable, "-c", release_drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_dirty_openui.returncode,
                0,
                "Modified OpenUI bundle must fail release drift check",
            )
            _git("checkout", "--", "desktop/ui/assets/openui/openui-bundle.min.js")

            # Negative control 2: modified research/openui_spec.json fails closed.
            (research_dir / "openui_spec.json").write_text(
                '{"components":{"BarChart":{}}}\n', encoding="utf-8"
            )
            proc_dirty_spec = subprocess.run(
                [sys.executable, "-c", release_drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_dirty_spec.returncode,
                0,
                "Modified research/openui_spec.json must fail release drift check",
            )
            _git("checkout", "--", "research/openui_spec.json")

            # Negative control 3: modified vendor asset fails closed.
            (vendor_dir / "hljs.min.js").write_text(
                "window.hljs={stale:true};\n", encoding="utf-8"
            )
            proc_dirty_vendor = subprocess.run(
                [sys.executable, "-c", release_drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_dirty_vendor.returncode,
                0,
                "Modified vendor asset must fail release drift check",
            )
            _git("checkout", "--", "desktop/ui/assets/vendor/hljs.min.js")

            # Negative control 4: untracked file under desktop/ui/assets/openui fails closed.
            (openui_dir / "unexpected-release.js").write_text(
                "console.log('extra');\n", encoding="utf-8"
            )
            proc_untracked = subprocess.run(
                [sys.executable, "-c", release_drift_script],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_untracked.returncode,
                0,
                "Untracked OpenUI file must fail release drift check",
            )
            self.assertIn("unexpected-release.js", proc_untracked.stderr)

        agents_text = AGENTS_PATH.read_text(encoding="utf-8")
        self.assertIn("desktop/openui_bundle", agents_text)
        self.assertIn(
            "git diff --exit-code -- desktop/ui/assets/vendor desktop/ui/assets/openui research/openui_spec.json",
            agents_text,
        )


class TestDesktopCiPathFilter(unittest.TestCase):
    """Tests for tools/detect_desktop_ci_changes.py manifest & AST path filtering."""

    def test_generated_build_bytes_are_excluded_but_invalid_source_is_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "desktop").mkdir()
            (root / "desktop" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
            generated = root / "desktop" / "src-tauri" / "target" / "assets" / "hash.py"
            generated.parent.mkdir(parents=True)
            generated.write_bytes(b"\xff\xfe\x00")
            self.helper.collect_desktop_ast_research_dependencies(root)
            (root / "desktop" / "main.py").write_bytes(b"\xff\xfe\x00")
            with self.assertRaises(self.helper.DependencyDiscoveryError):
                self.helper.collect_desktop_ast_research_dependencies(root)

    @classmethod
    def setUpClass(cls) -> None:
        from tools import detect_desktop_ci_changes as helper

        cls.helper = helper
        cls.rules = helper.build_desktop_dependency_rules(REPO_ROOT)

    def test_audited_shared_dependencies_trigger_desktop_ci(self) -> None:
        audited_paths = (
            # All 12 RESEARCH_DATA_FILES from desktop/asset_manifest.py & release_artifacts.json
            "research/trust.json",
            "research/model_profiles.json",
            "research/catalog.json",
            "research/openui_spec.json",
            "research/agency_agents_catalog.json",
            "research/ecc_skills_catalog.json",
            "research/ecc_commands_catalog.json",
            "research/conformance/tier_policy_vectors.json",
            "research/conformance/url_policy_vectors.json",
            "research/conformance/ingest_vectors.json",
            "research/conformance/verify_loop_vectors.json",
            "research/conformance/ed25519_vectors.json",
            # Direct research/*.py imports from desktop/**/*.py
            "research/antigravity_driver.py",
            "research/ast_guard.py",
            "research/cloud_ai.py",
            "research/ingest.py",
            "research/linux_binary_resolver.py",
            "research/multi_agent.py",
            "research/net_guard.py",
            "research/pai_setup.py",
            "research/quota_engine.py",
            "research/service_manager.py",
            "research/subprocess_win32.py",
            "research/updater.py",
            # Lazy-loaded research/*.py modules from desktop/bridge_server.py
            "research/mcp_client.py",
            "research/auto_memory.py",
            "research/context_engine.py",
            "research/plugin_manager.py",
            "research/skill_learner.py",
            "research/stylometry.py",
            "research/hardware_telemetry.py",
            "research/local_rag.py",
            # Explicit shared desktop/release/core dependencies
            "desktop/bridge_server.py",
            "desktop/ui/app.js",
            ".github/workflows/desktop-ci.yml",
            ".github/workflows/desktop-build-reusable.yml",
            "core/src/tier.rs",
            "core/Cargo.toml",
            "VERSION",
            "packaging/release_artifacts.json",
            "docs/CONSTITUTION.md",
            "tools/package_release.py",
            "tools/release_manifest.py",
            "tools/verify_release_archive.py",
            "tools/check_release_version.py",
            "tools/detect_desktop_ci_changes.py",
            # Desktop CI browser/UI test harnesses
            "research/tests/test_desktop_dag_reconciliation.py",
            "desktop/tests/browser/test_desktop_modal_a11y.py",
            "desktop/tests/browser/test_desktop_context_menu_a11y.py",
            "tests/ui/test_header_model_memory_popover_js.js",
            "tests/ui/test_chat_find_bar_js.js",
            # Shared UI test loaders and test bootstrap helpers
            "tests/_ui_modules.py",
            "tests/_ui_module_loader.mjs",
            "tests/_ui_module_loader.cjs",
            "research/tests/_desktop_sources.py",
            "research/tests/_bootstrap.py",
        )
        for path in audited_paths:
            with self.subTest(path=path):
                reason = self.helper.match_path(path, self.rules)
                self.assertIsNotNone(
                    reason,
                    f"Shared dependency {path!r} must trigger Desktop CI",
                )

    def test_simulated_historical_prs_trigger_desktop_ci(self) -> None:
        scenarios = (
            ("PR #254 (cloud_ai)", ["research/cloud_ai.py"]),
            (
                "PR #247 (net_guard + cloud_ai)",
                ["research/net_guard.py", "research/cloud_ai.py"],
            ),
            (
                "PR #273 (lazy bridge modules)",
                [
                    "research/auto_memory.py",
                    "research/context_engine.py",
                    "research/plugin_manager.py",
                    "research/skill_learner.py",
                    "research/stylometry.py",
                ],
            ),
            ("PR #276 (mcp_client)", ["research/mcp_client.py"]),
            (
                "PR #283 (core + hardware_telemetry)",
                ["core/src/tier.rs", "research/hardware_telemetry.py"],
            ),
        )
        for label, files in scenarios:
            with self.subTest(scenario=label):
                res = self.helper.evaluate_changed_files(files, rules=self.rules)
                self.assertTrue(res.desktop, f"{label} must set desktop=True")
                self.assertFalse(res.fail_open, f"{label} should match cleanly")
                self.assertEqual(len(res.matches), len(files))

    def test_unrelated_files_return_desktop_false(self) -> None:
        unrelated_files = (
            "README.md",
            "CONTRIBUTING.md",
            "docs/ARCHITECTURE.md",
            "docs/ROADMAP.md",
            "hardware/README.md",
            "research/benchmark.py",
        )
        for path in unrelated_files:
            with self.subTest(path=path):
                res = self.helper.evaluate_changed_files([path], rules=self.rules)
                self.assertFalse(
                    res.desktop,
                    f"Unrelated path {path!r} should not trigger Desktop CI (matches={res.matches})",
                )
                self.assertFalse(res.fail_open)

    def test_chat_find_bar_js_triggers_desktop_ci(self) -> None:
        res = self.helper.evaluate_changed_files(
            ["tests/ui/test_chat_find_bar_js.js"], rules=self.rules
        )
        self.assertTrue(res.desktop)
        self.assertFalse(res.fail_open)
        self.assertEqual(
            res.matches,
            (("tests/ui/test_chat_find_bar_js.js", "explicit:desktop-frontend-test"),),
        )

    def test_path_normalization_windows_and_dot_slash(self) -> None:
        variants = (
            r"research\cloud_ai.py",
            "./research/net_guard.py",
            r".\docs\CONSTITUTION.md",
            "././VERSION",
            r"core\src\main.rs",
            "./tests/ui/test_chat_find_bar_js.js",
            r"tests\ui\test_chat_find_bar_js.js",
        )
        for path in variants:
            with self.subTest(path=path):
                reason = self.helper.match_path(path, self.rules)
                self.assertIsNotNone(reason, f"Normalized path {path!r} must match")

    def _create_synthetic_repo(self, base: Path) -> None:
        (base / "desktop").mkdir(parents=True, exist_ok=True)
        (base / "packaging").mkdir(parents=True, exist_ok=True)
        (base / "research").mkdir(parents=True, exist_ok=True)
        (base / "desktop" / "asset_manifest.py").write_text(
            'RESEARCH_DATA_FILES: tuple[str, ...] = ("custom_catalog.json",)\n',
            encoding="utf-8",
        )
        (base / "packaging" / "release_artifacts.json").write_text(
            json.dumps(
                {
                    "format": 1,
                    "research_data_files": ["extra_catalog.json"],
                    "required_paths": {
                        "runtime_metadata": ["docs/CONSTITUTION.md"],
                        "research_data": ["research/custom_catalog.json"],
                    },
                }
            ),
            encoding="utf-8",
        )
        (base / "desktop" / "bridge_server.py").write_text(
            textwrap.dedent(
                """\
                import nonexistent_third_party
                import research.brand_new_module
                _lazy = _LazyModuleProxy("brand_new_lazy")
                """
            ),
            encoding="utf-8",
        )
        (base / "research" / "brand_new_module.py").write_text(
            "import brand_new_helper\nimport another_external_pkg\n",
            encoding="utf-8",
        )
        (base / "research" / "brand_new_lazy.py").write_text(
            "VALUE = 1\n", encoding="utf-8"
        )
        (base / "research" / "brand_new_helper.py").write_text(
            "HELPER = True\n", encoding="utf-8"
        )

    def test_dynamic_discovery_picks_up_new_manifest_and_ast_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_synthetic_repo(root)

            for expected_match in (
                "research/custom_catalog.json",
                "research/extra_catalog.json",
                "research/brand_new_module.py",
                "research/brand_new_lazy.py",
                "research/brand_new_helper.py",
            ):
                with self.subTest(expected_match=expected_match):
                    res = self.helper.evaluate_changed_files(
                        [expected_match], repo_root=root
                    )
                    self.assertTrue(res.desktop)
                    self.assertFalse(res.fail_open)
                    self.assertEqual(len(res.matches), 1)

            unrelated = self.helper.evaluate_changed_files(
                ["README.md"], repo_root=root
            )
            self.assertFalse(unrelated.desktop)
            self.assertFalse(unrelated.fail_open)

    def test_fail_open_on_manifest_and_ast_parse_errors(self) -> None:
        error_cases = (
            (
                "asset_manifest_syntax_error",
                lambda r: (r / "desktop" / "asset_manifest.py").write_text(
                    "RESEARCH_DATA_FILES = (\n", encoding="utf-8"
                ),
            ),
            (
                "release_artifacts_invalid_json",
                lambda r: (r / "packaging" / "release_artifacts.json").write_text(
                    "{not valid json", encoding="utf-8"
                ),
            ),
            (
                "release_artifacts_missing",
                lambda r: (r / "packaging" / "release_artifacts.json").unlink(),
            ),
            (
                "release_artifacts_non_list_category",
                lambda r: (r / "packaging" / "release_artifacts.json").write_text(
                    json.dumps(
                        {
                            "research_data_files": ["extra_catalog.json"],
                            "required_paths": {"runtime_metadata": "not-a-list"},
                        }
                    ),
                    encoding="utf-8",
                ),
            ),
            (
                "desktop_py_syntax_error",
                lambda r: (r / "desktop" / "bridge_server.py").write_text(
                    "def broken(:\n", encoding="utf-8"
                ),
            ),
        )
        for label, corrupt_fn in error_cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    self._create_synthetic_repo(root)
                    corrupt_fn(root)
                    res = self.helper.evaluate_changed_files(
                        ["README.md"], repo_root=root
                    )
                    self.assertTrue(
                        res.desktop,
                        f"{label} must fail open with desktop=True",
                    )
                    self.assertTrue(res.fail_open)

    def test_cli_github_output_and_fail_open_events(self) -> None:
        script_path = REPO_ROOT / "tools" / "detect_desktop_ci_changes.py"
        cli_cases = (
            (
                "workflow_dispatch_no_base",
                {"EVENT_NAME": "workflow_dispatch"},
                ["--require-github-output"],
                "desktop=true",
            ),
            (
                "pr_missing_base_sha",
                {"EVENT_NAME": "pull_request", "PR_BASE_SHA": ""},
                ["--require-github-output"],
                "desktop=true",
            ),
            (
                "push_zero_sha",
                {"EVENT_NAME": "push", "PUSH_BEFORE_SHA": "0" * 40},
                ["--require-github-output"],
                "desktop=true",
            ),
            (
                "git_diff_invalid_base",
                {
                    "EVENT_NAME": "pull_request",
                    "PR_BASE_SHA": "deadbeef" * 5,
                },
                ["--require-github-output"],
                "desktop=true",
            ),
            (
                "unrelated_changed_file_false",
                {},
                ["--changed-file", "README.md", "--require-github-output"],
                "desktop=false",
            ),
            (
                "shared_dependency_changed_file_true",
                {},
                ["--changed-file", "research/cloud_ai.py", "--require-github-output"],
                "desktop=true",
            ),
        )
        for label, extra_env, extra_args, expected_line in cli_cases:
            with self.subTest(case=label):
                with tempfile.NamedTemporaryFile(
                    "w+", encoding="utf-8", delete=False
                ) as tmp:
                    gh_out = Path(tmp.name)
                try:
                    env = dict(os.environ)
                    env["GITHUB_OUTPUT"] = str(gh_out)
                    for key in ("EVENT_NAME", "PR_BASE_SHA", "PUSH_BEFORE_SHA"):
                        env.pop(key, None)
                    env.update(extra_env)
                    proc = subprocess.run(
                        [sys.executable, str(script_path), *extra_args],
                        cwd=str(REPO_ROOT),
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(
                        proc.returncode,
                        0,
                        f"{label} exited {proc.returncode}: stderr={proc.stderr!r}",
                    )
                    output_text = gh_out.read_text(encoding="utf-8").strip()
                    self.assertEqual(output_text, expected_line)
                finally:
                    gh_out.unlink(missing_ok=True)

    def test_all_discovered_browser_tests_and_axe_lockfiles_trigger_desktop_ci(
        self,
    ) -> None:
        import ci_gate_runner

        discovered = ci_gate_runner.discover_browser_test_files(REPO_ROOT)
        self.assertGreaterEqual(
            len(discovered),
            21,
            f"Expected at least 21 discovered Playwright modules, got {len(discovered)}",
        )
        for test_file in discovered:
            rel_path = test_file.relative_to(REPO_ROOT).as_posix()
            with self.subTest(browser_test=rel_path):
                res = self.helper.evaluate_changed_files(
                    [rel_path], repo_root=REPO_ROOT, rules=self.rules
                )
                self.assertTrue(
                    res.desktop,
                    f"Discovered browser test {rel_path!r} must trigger Desktop CI",
                )
                self.assertFalse(res.fail_open)
                self.assertEqual(
                    res.matches,
                    ((rel_path, "browser_suite:discover_browser_test_files"),),
                )

        for axe_file in ("tools/axe/package.json", "tools/axe/package-lock.json"):
            with self.subTest(axe_file=axe_file):
                res = self.helper.evaluate_changed_files(
                    [axe_file], repo_root=REPO_ROOT, rules=self.rules
                )
                self.assertTrue(
                    res.desktop,
                    f"Axe dependency file {axe_file!r} must trigger Desktop CI",
                )
                self.assertFalse(res.fail_open)
                self.assertEqual(res.matches, ((axe_file, "explicit:tools/axe/**"),))

    def test_dynamic_discovery_picks_up_new_playwright_tests_without_hardcoding(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_synthetic_repo(root)
            (root / "tests").mkdir(parents=True, exist_ok=True)
            (root / "desktop" / "tests" / "browser").mkdir(parents=True, exist_ok=True)
            (root / "research" / "tests").mkdir(parents=True, exist_ok=True)

            (
                root
                / "desktop"
                / "tests"
                / "browser"
                / "test_synthetic_browser_suite.py"
            ).write_text(
                "import unittest\n",
                encoding="utf-8",
            )
            (
                root / "research" / "tests" / "test_synthetic_research_browser.py"
            ).write_text(
                "from tools.playwright_test_helper import start_playwright_chromium\n",
                encoding="utf-8",
            )
            (root / "tests" / "test_synthetic_unit_only.py").write_text(
                "import unittest\n",
                encoding="utf-8",
            )
            (root / "tests" / "test_synthetic_poller.mjs").write_text(
                "import test from 'node:test';\n",
                encoding="utf-8",
            )
            (root / "research" / "tests" / "test_synthetic_worker.mjs").write_text(
                "import test from 'node:test';\n",
                encoding="utf-8",
            )
            (root / "tests" / "ui").mkdir(parents=True, exist_ok=True)
            (root / "tests" / "ui" / "test_synthetic_widget_js.js").write_text(
                "console.log('ok');\n",
                encoding="utf-8",
            )
            (
                root / "research" / "tests" / "test_synthetic_research_unit.py"
            ).write_text(
                "import unittest\n",
                encoding="utf-8",
            )

            for browser_path in (
                "desktop/tests/browser/test_synthetic_browser_suite.py",
                "research/tests/test_synthetic_research_browser.py",
            ):
                with self.subTest(browser_path=browser_path):
                    res = self.helper.evaluate_changed_files(
                        [browser_path], repo_root=root
                    )
                    self.assertTrue(res.desktop)
                    self.assertFalse(res.fail_open)
                    self.assertEqual(
                        res.matches,
                        ((browser_path, "browser_suite:discover_browser_test_files"),),
                    )

            root_unit = self.helper.evaluate_changed_files(
                ["tests/test_synthetic_unit_only.py"], repo_root=root
            )
            self.assertTrue(root_unit.desktop)
            self.assertFalse(root_unit.fail_open)
            self.assertEqual(
                root_unit.matches,
                (
                    (
                        "tests/test_synthetic_unit_only.py",
                        "root_unit_suite:discover_root_unit_test_files",
                    ),
                ),
            )

            for js_path in (
                "tests/test_synthetic_poller.mjs",
                "research/tests/test_synthetic_worker.mjs",
                "tests/ui/test_synthetic_widget_js.js",
            ):
                with self.subTest(js_path=js_path):
                    js_res = self.helper.evaluate_changed_files(
                        [js_path], repo_root=root
                    )
                    self.assertTrue(js_res.desktop)
                    self.assertFalse(js_res.fail_open)
                    self.assertEqual(
                        js_res.matches,
                        ((js_path, "js_suite:discover_js_test_files"),),
                    )

            non_browser_research = self.helper.evaluate_changed_files(
                ["research/tests/test_synthetic_research_unit.py"], repo_root=root
            )
            self.assertFalse(non_browser_research.desktop)
            self.assertFalse(non_browser_research.fail_open)

    def test_all_seven_root_non_playwright_tests_trigger_desktop_ci(self) -> None:
        root_non_pw = (
            "tests/test_bridge_team_handlers.py",
            "tests/test_desktop_launcher.py",
            "tests/test_desktop_ui_poller.mjs",
            "tests/test_hub_queue_sse_cap.py",
            "tests/test_local_audio_voice.py",
            "tests/test_ollama_vision_probe_cache.py",
            "tests/test_prompt_templates_bridge.py",
        )
        for path in root_non_pw:
            with self.subTest(root_test=path):
                res = self.helper.evaluate_changed_files(
                    [path], repo_root=REPO_ROOT, rules=self.rules
                )
                self.assertTrue(
                    res.desktop,
                    f"Root non-Playwright test {path!r} must trigger Desktop CI",
                )
                self.assertFalse(res.fail_open)

        combined = self.helper.evaluate_changed_files(
            list(root_non_pw), repo_root=REPO_ROOT, rules=self.rules
        )
        self.assertTrue(combined.desktop)
        self.assertFalse(combined.fail_open)
        self.assertEqual(len(combined.matches), len(root_non_pw))

    def test_deleted_browser_test_paths_trigger_desktop_ci(self) -> None:
        deleted_test_paths = (
            "tests/test_deleted_browser_suite.py",
            "tests/nested/test_deleted_nested_suite.py",
            "tests/test_deleted_poller.mjs",
            "research/tests/test_deleted_research_suite.py",
            "research/tests/test_deleted_worker.mjs",
            "tests/ui/test_deleted_suite_js.js",
        )
        for path in deleted_test_paths:
            with self.subTest(deleted_path=path):
                res = self.helper.evaluate_changed_files(
                    [path], repo_root=REPO_ROOT, rules=self.rules
                )
                self.assertTrue(
                    res.desktop,
                    f"Deleted test path {path!r} must trigger Desktop CI",
                )
                self.assertFalse(res.fail_open)
                self.assertEqual(
                    res.matches, ((path, "deleted_test:potential_browser_suite"),)
                )

        # Negative controls: deleted non-test files and existing non-Playwright research tests
        # must remain desktop=False.
        non_matching_paths = (
            "tests/deleted_notes.md",
            "tests/helper_removed.py",
            "tests/helper_removed.mjs",
            "research/tests/conftest_removed.py",
            "tools/helper_removed.js",
            "tools/node_modules/test_ignored_js.js",
            "research/tests/test_claims.py",
        )
        for path in non_matching_paths:
            with self.subTest(non_matching_path=path):
                res = self.helper.evaluate_changed_files(
                    [path], repo_root=REPO_ROOT, rules=self.rules
                )
                self.assertFalse(
                    res.desktop,
                    f"Path {path!r} must not trigger Desktop CI (matches={res.matches})",
                )
                self.assertFalse(res.fail_open)

        # Direct verification that _is_deleted_browser_test_candidate recognizes deleted
        # desktop/tests/test_*.py files (including non-browser unit tests) and rejects
        # existing files or non-test files.
        self.assertTrue(
            self.helper._is_deleted_browser_test_candidate(
                "desktop/tests/test_deleted_unit.py", REPO_ROOT
            )
        )
        self.assertTrue(
            self.helper._is_deleted_browser_test_candidate(
                "desktop/tests/browser/test_deleted_browser.py", REPO_ROOT
            )
        )
        self.assertFalse(
            self.helper._is_deleted_browser_test_candidate(
                "desktop/tests/test_team_para_memory_handler.py", REPO_ROOT
            )
        )
        self.assertFalse(
            self.helper._is_deleted_browser_test_candidate(
                "desktop/tests/helper_removed.py", REPO_ROOT
            )
        )

    def test_fail_open_when_browser_test_discovery_raises(self) -> None:
        import ci_gate_runner

        with mock.patch.object(
            ci_gate_runner,
            "discover_browser_test_files",
            side_effect=RuntimeError("synthetic discovery failure"),
        ):
            res = self.helper.evaluate_changed_files(["README.md"], repo_root=REPO_ROOT)
        self.assertTrue(res.desktop)
        self.assertTrue(res.fail_open)
        self.assertIn("synthetic discovery failure", res.reason)

    def test_shared_ui_test_loaders_trigger_desktop_ci(self) -> None:
        expected_loaders = (
            ("tests/_ui_modules.py", "explicit:desktop-ui-test-loader"),
            ("tests/_ui_module_loader.mjs", "explicit:desktop-ui-test-loader"),
            ("tests/_ui_module_loader.cjs", "explicit:desktop-ui-test-loader"),
            ("research/tests/_desktop_sources.py", "explicit:desktop-ui-test-loader"),
            ("research/tests/_bootstrap.py", "explicit:desktop-test-bootstrap"),
        )
        for loader_path, expected_reason in expected_loaders:
            with self.subTest(loader_path=loader_path):
                res = self.helper.evaluate_changed_files(
                    [loader_path], repo_root=REPO_ROOT, rules=self.rules
                )
                self.assertTrue(
                    res.desktop,
                    f"Shared UI test loader {loader_path!r} must trigger Desktop CI",
                )
                self.assertFalse(res.fail_open)
                self.assertEqual(res.matches, ((loader_path, expected_reason),))

        # Exact path rules must also match when a registered loader is deleted/renamed
        # and no longer exists on disk at HEAD.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_synthetic_repo(root)
            for loader_path, expected_reason in expected_loaders:
                with self.subTest(deleted_loader_path=loader_path):
                    self.assertFalse((root / loader_path).exists())
                    res = self.helper.evaluate_changed_files(
                        [loader_path], repo_root=root
                    )
                    self.assertTrue(res.desktop)
                    self.assertFalse(res.fail_open)
                    self.assertEqual(res.matches, ((loader_path, expected_reason),))

    @staticmethod
    def _collect_local_helper_imports(test_file: Path, repo_root: Path) -> set[str]:
        """Resolve local helper imports for Python, ESM .mjs, and CommonJS .js test files."""
        repo_root_resolved = repo_root.resolve()
        rel_posix = test_file.resolve().relative_to(repo_root_resolved).as_posix()
        source = test_file.read_text(encoding="utf-8")
        resolved: set[str] = set()

        def _maybe_add_py(candidate: Path) -> None:
            if not candidate.is_file() or "__pycache__" in candidate.parts:
                return
            try:
                cand_rel = (
                    candidate.resolve().relative_to(repo_root_resolved).as_posix()
                )
            except ValueError:
                return
            if cand_rel == rel_posix:
                return
            if cand_rel.startswith(("tests/", "research/tests/", "tools/")):
                resolved.add(cand_rel)

        def _maybe_add_js(candidates: Sequence[Path]) -> None:
            for candidate in candidates:
                if not candidate.is_file() or "node_modules" in candidate.parts:
                    continue
                try:
                    cand_rel = (
                        candidate.resolve().relative_to(repo_root_resolved).as_posix()
                    )
                except ValueError:
                    continue
                if cand_rel != rel_posix:
                    resolved.add(cand_rel)
                return

        if test_file.suffix == ".py":
            tree = ast.parse(source, filename=rel_posix)
            abs_roots = (
                repo_root,
                test_file.parent,
                repo_root / "tests",
                repo_root / "research" / "tests",
                repo_root / "tools",
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = alias.name.split(".")
                        for root in abs_roots:
                            target = root.joinpath(*parts)
                            _maybe_add_py(target.with_suffix(".py"))
                            _maybe_add_py(target / "__init__.py")
                elif isinstance(node, ast.ImportFrom):
                    parts = node.module.split(".") if node.module else []
                    imported_names = [
                        alias.name for alias in node.names if alias.name != "*"
                    ]
                    if node.level > 0:
                        base = test_file.parent
                        for _ in range(node.level - 1):
                            base = base.parent
                        roots: tuple[Path, ...] = (base,)
                    else:
                        roots = abs_roots
                    for root in roots:
                        target = root.joinpath(*parts)
                        if parts:
                            _maybe_add_py(target.with_suffix(".py"))
                            _maybe_add_py(target / "__init__.py")
                        for name in imported_names:
                            subtarget = target / name
                            _maybe_add_py(subtarget.with_suffix(".py"))
                            _maybe_add_py(subtarget / "__init__.py")
        elif test_file.suffix == ".mjs":
            esm_patterns = (
                re.compile(r"""(?m)^\s*import\s+["'](\.\.?/[^"']+)["']"""),
                re.compile(
                    r"""(?m)^\s*(?:import|export)\s+[^;"']+\s+from\s+["'](\.\.?/[^"']+)["']"""
                ),
            )
            for pattern in esm_patterns:
                for match in pattern.finditer(source):
                    spec = match.group(1)
                    base_target = test_file.parent / spec
                    _maybe_add_js(
                        (
                            base_target,
                            base_target.with_suffix(".mjs"),
                            base_target.with_suffix(".js"),
                            base_target.with_suffix(".cjs"),
                            base_target / "index.mjs",
                            base_target / "index.js",
                        )
                    )
        elif test_file.suffix == ".js":
            cjs_pattern = re.compile(
                r"""\brequire\s*\(\s*["'](\.\.?/[^"']+)["']\s*\)"""
            )
            for match in cjs_pattern.finditer(source):
                spec = match.group(1)
                base_target = test_file.parent / spec
                _maybe_add_js(
                    (
                        base_target,
                        base_target.with_suffix(".js"),
                        base_target.with_suffix(".cjs"),
                        base_target.with_suffix(".mjs"),
                        base_target / "index.js",
                        base_target / "index.cjs",
                    )
                )

        return resolved

    def _find_untracked_desktop_test_helpers(
        self, repo_root: Path, rules: object
    ) -> dict[str, list[str]]:
        import ci_gate_runner

        repo_root_resolved = repo_root.resolve()
        discovered_files = (
            ci_gate_runner.discover_browser_test_files(repo_root)
            + ci_gate_runner.discover_root_unit_test_files(repo_root)
            + ci_gate_runner.discover_js_test_files(repo_root)
        )
        untracked: dict[str, set[str]] = {}
        for test_file in discovered_files:
            test_rel = test_file.resolve().relative_to(repo_root_resolved).as_posix()
            for helper_rel in self._collect_local_helper_imports(test_file, repo_root):
                if self.helper.match_path(helper_rel, rules) is None:
                    untracked.setdefault(helper_rel, set()).add(test_rel)
        return {
            helper_rel: sorted(importers)
            for helper_rel, importers in sorted(untracked.items())
        }

    def test_desktop_ci_test_helper_imports_are_tracked(self) -> None:
        untracked = self._find_untracked_desktop_test_helpers(REPO_ROOT, self.rules)
        if untracked:
            details = "\n".join(
                f"  - {helper_rel} (imported by {', '.join(importers)})"
                for helper_rel, importers in untracked.items()
            )
            self.fail(
                "Desktop CI test suites import local helper module(s) not matched by "
                "tools/detect_desktop_ci_changes.py. Register each missing path in "
                f"EXPLICIT_EXACT_RULES:\n{details}"
            )

    def test_untracked_helper_import_fails_import_parity_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_synthetic_repo(root)
            (root / "tests").mkdir(parents=True, exist_ok=True)
            (root / "tools").mkdir(parents=True, exist_ok=True)

            # Synthetic unregistered Python, ESM, and CommonJS helper modules
            (root / "tests" / "_untracked_py_helper.py").write_text(
                "VALUE = 1\n", encoding="utf-8"
            )
            (root / "tests" / "test_synthetic_py_importer.py").write_text(
                "import _untracked_py_helper\n", encoding="utf-8"
            )

            (root / "tests" / "_untracked_esm_helper.mjs").write_text(
                "export const VALUE = 1;\n", encoding="utf-8"
            )
            (root / "tests" / "test_synthetic_esm_importer.mjs").write_text(
                'import { VALUE } from "./_untracked_esm_helper.mjs";\n',
                encoding="utf-8",
            )

            (root / "tests" / "ui").mkdir(parents=True, exist_ok=True)
            (root / "tests" / "_untracked_cjs_helper.cjs").write_text(
                "module.exports = { VALUE: 1 };\n", encoding="utf-8"
            )
            (root / "tests" / "ui" / "test_synthetic_cjs_importer_js.js").write_text(
                'const helper = require("../_untracked_cjs_helper.cjs");\n',
                encoding="utf-8",
            )

            synthetic_rules = self.helper.build_desktop_dependency_rules(root)
            untracked = self._find_untracked_desktop_test_helpers(root, synthetic_rules)
            self.assertEqual(
                untracked,
                {
                    "tests/_untracked_esm_helper.mjs": [
                        "tests/test_synthetic_esm_importer.mjs"
                    ],
                    "tests/_untracked_py_helper.py": [
                        "tests/test_synthetic_py_importer.py"
                    ],
                    "tests/_untracked_cjs_helper.cjs": [
                        "tests/ui/test_synthetic_cjs_importer_js.js"
                    ],
                },
            )


class TestMasterRulesetAndDocs(unittest.TestCase):
    def test_ruleset_json_configuration(self) -> None:
        data = json.loads(RULESET_PATH.read_text(encoding="utf-8"))
        self.assertIn("ci-gate", data["name"])
        self.assertIn("Desktop CI Gate", data["name"])
        self.assertEqual(data["target"], "branch")
        self.assertEqual(data["enforcement"], "active")
        includes = set(data["conditions"]["ref_name"]["include"])
        self.assertIn("refs/heads/master", includes)
        self.assertIn("refs/heads/build-stage", includes)
        self.assertEqual(
            data["bypass_actors"],
            [
                {
                    "actor_id": 5,
                    "actor_type": "RepositoryRole",
                    "bypass_mode": "pull_request",
                }
            ],
        )

        rules_by_type = {rule["type"]: rule for rule in data["rules"]}
        self.assertIn("deletion", rules_by_type)
        self.assertIn("non_fast_forward", rules_by_type)
        self.assertIn("pull_request", rules_by_type)
        self.assertIn("required_status_checks", rules_by_type)

        pr_params = rules_by_type["pull_request"]["parameters"]
        self.assertIs(pr_params["require_code_owner_review"], True)
        self.assertIs(pr_params["dismiss_stale_reviews_on_push"], True)
        self.assertEqual(pr_params["required_approving_review_count"], 0)
        self.assertIs(pr_params["require_last_push_approval"], False)
        self.assertIs(pr_params["required_review_thread_resolution"], True)

        status_params = rules_by_type["required_status_checks"]["parameters"]
        self.assertTrue(status_params["strict_required_status_checks_policy"])
        contexts = [c["context"] for c in status_params["required_status_checks"]]
        self.assertEqual(contexts, list(EXPECTED_RULESET_CONTEXTS))

    def test_desktop_ci_workflow_defines_desktop_ci_gate(self) -> None:
        desktop_text = DESKTOP_WORKFLOW_PATH.read_text(encoding="utf-8")
        gate_block = extract_job_block(desktop_text, "desktop-ci-gate")
        self.assertIn("name: Desktop CI Gate", gate_block)
        self.assertIn("if: always()", gate_block)

    def test_desktop_ci_uses_unified_browser_suite_and_dynamic_path_filter(
        self,
    ) -> None:
        desktop_text = DESKTOP_WORKFLOW_PATH.read_text(encoding="utf-8")
        frontend_block = extract_job_block(desktop_text, "desktop-frontend-and-config")
        self.assertIn("python tools/ci_gate_runner.py browser-suite", frontend_block)
        self.assertIn('HUGUR_REQUIRE_BROWSER_TESTS: "1"', frontend_block)
        axe_install = "npm ci --prefix tools/axe"
        browser_suite = "python tools/ci_gate_runner.py browser-suite"

        def assert_axe_installed_first(workflow_block: str) -> None:
            self.assertLess(
                workflow_block.index(axe_install), workflow_block.index(browser_suite)
            )

        assert_axe_installed_first(frontend_block)
        reversed_steps = frontend_block.replace(axe_install, "__AXE_STEP__", 1)
        reversed_steps = reversed_steps.replace(browser_suite, axe_install, 1)
        reversed_steps = reversed_steps.replace("__AXE_STEP__", browser_suite, 1)
        with self.assertRaises(AssertionError):
            assert_axe_installed_first(reversed_steps)
        self.assertNotIn(
            "loadTestsFromName('test_desktop_dag_reconciliation')", frontend_block
        )
        self.assertNotIn(
            "loadTestsFromName('tests.test_desktop_modal_a11y')", frontend_block
        )
        self.assertNotIn(
            "loadTestsFromName('tests.test_desktop_context_menu_a11y')", frontend_block
        )
        self.assertNotIn(
            "loadTestsFromName('tests.test_desktop_target_size_a11y')", frontend_block
        )
        self.assertNotIn(
            "loadTestsFromName('tests.test_desktop_runtime_diagnostics_a11y')",
            frontend_block,
        )
        self.assertNotIn(
            "loadTestsFromName('tests.test_office_catalog_picker_a11y')",
            frontend_block,
        )

        import ci_gate_runner

        discovered_rel = {
            path.relative_to(REPO_ROOT).as_posix()
            for path in ci_gate_runner.discover_browser_test_files(REPO_ROOT)
        }
        for required_a11y_test in (
            "desktop/tests/browser/test_desktop_target_size_a11y.py",
            "desktop/tests/browser/test_desktop_runtime_diagnostics_a11y.py",
            "desktop/tests/browser/test_office_catalog_picker_a11y.py",
        ):
            self.assertIn(
                required_a11y_test,
                discovered_rel,
                f"Expected {required_a11y_test!r} to be discovered by browser-suite",
            )

        changes_block = extract_job_block(desktop_text, "changes")
        self.assertIn("tools/detect_desktop_ci_changes.py", changes_block)
        filter_text = (REPO_ROOT / "tools" / "detect_desktop_ci_changes.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('"tools/ci_gate_runner.py"', filter_text)
        self.assertIn('"tools/playwright_test_helper.py"', filter_text)
        self.assertIn("python tools/ci_gate_runner.py js-suite", frontend_block)
        self.assertIn(
            "python tools/ci_gate_runner.py desktop-unit-suite", frontend_block
        )
        self.assertNotIn("discover_root_js_test_files", frontend_block)

        discovered_desktop_units = {
            path.relative_to(REPO_ROOT).as_posix()
            for path in ci_gate_runner.discover_desktop_unit_test_files(REPO_ROOT)
        }
        self.assertIn(
            "desktop/tests/test_team_para_memory_handler.py",
            discovered_desktop_units,
        )
        for path_str in discovered_desktop_units:
            self.assertFalse(
                path_str.startswith("desktop/tests/browser/"),
                f"desktop-unit-suite must exclude browser tests: {path_str}",
            )

    def test_windows_ci_runs_root_unit_and_js_suites_on_windows_and_linux(
        self,
    ) -> None:
        wf_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        for job_id in ("python-research", "linux-portability"):
            with self.subTest(job_id=job_id):
                block = extract_job_block(wf_text, job_id)
                self.assertIn("python tools/ci_gate_runner.py root-unit-suite", block)
                self.assertIn("python tools/ci_gate_runner.py js-suite", block)
                self.assertIn("python tools/ci_gate_runner.py tools-unit-suite", block)
                self.assertNotIn("discover_root_js_test_files", block)
                self.assertNotIn("node tools/test_mcp_app_host_js.js", block)

    def test_tools_and_js_test_discovery_coverage_audit(self) -> None:
        import ci_gate_runner

        violations = ci_gate_runner.audit_tools_and_js_test_coverage(REPO_ROOT)
        self.assertEqual(
            violations,
            [],
            f"Uncovered tooling or JS test files detected: {violations}",
        )

        # Every excluded registry entry must point to a real tracked test file.
        for registry_name, registry in (
            ("TOOLS_UNIT_EXCLUDED_FILES", ci_gate_runner.TOOLS_UNIT_EXCLUDED_FILES),
            ("TOOLS_JS_EXCLUDED_FILES", ci_gate_runner.TOOLS_JS_EXCLUDED_FILES),
            ("JS_MJS_EXCLUDED_FILES", ci_gate_runner.JS_MJS_EXCLUDED_FILES),
        ):
            for rel_path, reason in registry.items():
                self.assertTrue(
                    reason.strip(),
                    f"{registry_name}[{rel_path!r}] must include a non-empty reason",
                )
                self.assertTrue(
                    (REPO_ROOT / rel_path).is_file(),
                    f"Stale entry in {registry_name}: {rel_path!r} does not exist",
                )

        discovered_tools = {
            p.relative_to(REPO_ROOT).as_posix()
            for p in ci_gate_runner.discover_tools_unit_test_files(REPO_ROOT)
        }
        for required_tool_suite in (
            "tools/tests/test_check_subprocess_win32.py",
            "tools/tests/test_ci_gate_runner_timeout.py",
            "tools/tests/test_release_gates.py",
            "tools/tests/test_release_packaging.py",
            "tools/tests/test_stitch_sync.py",
            "tools/tests/test_stitch_pr_review_sync.py",
            "tools/tests/test_docs_supported_exts.py",
            "tools/tests/test_make_catalog_input.py",
            "tools/tests/test_save_unit_test_evidence.py",
            "tools/tests/test_sign_catalog.py",
            "tools/tests/test_check_pins.py",
            "tools/tests/test_check_n_plus_1.py",
            "tools/tests/test_import_ecc_assets.py",
            "tools/tests/test_make_icons.py",
            "tools/tests/test_prune_agents_scope.py",
            "tests/e2e_security/test_harness_smoke.py",
        ):
            self.assertIn(required_tool_suite, discovered_tools)
        windows_ci_text = (
            REPO_ROOT / ".github" / "workflows" / "windows-ci.yml"
        ).read_text(encoding="utf-8")
        python_lint_block = extract_job_block(windows_ci_text, "python-lint")
        self.assertIn(
            "python tools/ci_gate_runner.py tools-suite --profile python-lint",
            python_lint_block,
        )
        self.assertIn(
            "python tools/ci_gate_runner.py test-sleep-ratchet",
            python_lint_block,
        )
        self.assertNotIn(
            "python -m unittest tools/test_mypy_ratchet.py",
            python_lint_block,
        )
        python_lint_profile = set(ci_gate_runner.TOOLS_SUITE_PROFILES["python-lint"])
        for lint_suite in (
            "tools/tests/test_mypy_ratchet.py",
            "tools/tests/test_ruff_typing_gate.py",
        ):
            self.assertIn(lint_suite, ci_gate_runner.TOOLS_UNIT_EXCLUDED_FILES)
            self.assertIn(Path(lint_suite).name, python_lint_profile)
        self.assertIn("test_check_test_sleep_ratchet.py", python_lint_profile)
        self.assertEqual(
            ci_gate_runner.TOOLS_PROFILE_ENV.get("python-lint"),
            {
                "HUGUR_REQUIRE_MYPY_TESTS": "1",
                "HUGUR_REQUIRE_RUFF_TESTS": "1",
            },
        )
        self.assertIn(
            "tools/tests/test_ui_eslint_gate.py",
            ci_gate_runner.TOOLS_UNIT_EXCLUDED_FILES,
        )

        discovered_mjs = {
            p.relative_to(REPO_ROOT).as_posix()
            for p in ci_gate_runner.discover_mjs_test_files(REPO_ROOT)
        }
        self.assertIn("research/tests/test_markdown_worker.mjs", discovered_mjs)
        for root_mjs in ci_gate_runner.discover_root_js_test_files(REPO_ROOT):
            self.assertIn(root_mjs.relative_to(REPO_ROOT).as_posix(), discovered_mjs)

        discovered_standalone_js = {
            p.relative_to(REPO_ROOT).as_posix()
            for p in ci_gate_runner.discover_tools_js_test_files(REPO_ROOT)
        }
        for required_js_suite in (
            "tests/ui/test_compare_stream_js.js",
            "tests/ui/test_compare_streaming_js.js",
            "tests/ui/test_mcp_app_host_js.js",
            "tests/ui/test_openui_host_js.js",
            "tests/ui/test_rich_render_js.js",
            "tests/ui/test_toast_timing_js.js",
        ):
            self.assertIn(required_js_suite, discovered_standalone_js)

    def test_tools_and_js_coverage_audit_negative_controls(self) -> None:
        import ci_gate_runner

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "tools" / "tests").mkdir(parents=True)
            (root / "tests" / "ui").mkdir(parents=True)
            (root / "desktop").mkdir(parents=True)

            dummy_py = root / "tools" / "tests" / "test_dummy.py"
            dummy_js = root / "tests" / "ui" / "test_dummy_js.js"
            dummy_mjs = root / "desktop" / "test_dummy.mjs"
            dummy_py.write_text("import unittest\n", encoding="utf-8")
            dummy_js.write_text("// dummy\n", encoding="utf-8")
            dummy_mjs.write_text("// dummy\n", encoding="utf-8")

            # Unreferenced tools/tests/test_dummy.py must fail coverage audit.
            py_violations = ci_gate_runner.audit_tools_and_js_test_coverage(
                root,
                discovered_tools_unit=[],
                discovered_standalone_js=[dummy_js],
                discovered_mjs=[dummy_mjs],
            )
            self.assertEqual(len(py_violations), 1)
            self.assertIn("tools/tests/test_dummy.py", py_violations[0])

            # Unreferenced tests/ui/test_dummy_js.js must fail coverage audit.
            js_violations = ci_gate_runner.audit_tools_and_js_test_coverage(
                root,
                discovered_tools_unit=[dummy_py],
                discovered_standalone_js=[],
                discovered_mjs=[dummy_mjs],
            )
            self.assertEqual(len(js_violations), 1)
            self.assertIn("tests/ui/test_dummy_js.js", js_violations[0])

            # Uncovered desktop/test_dummy.mjs outside tests/ and research/tests/ must fail coverage audit.
            mjs_violations = ci_gate_runner.audit_tools_and_js_test_coverage(root)
            self.assertEqual(len(mjs_violations), 1)
            self.assertIn("desktop/test_dummy.mjs", mjs_violations[0])

    def test_drift_audit_workflow_is_scheduled_and_read_only(self) -> None:
        self.assertTrue(
            DRIFT_WORKFLOW_PATH.is_file(),
            f"Missing drift audit workflow at {DRIFT_WORKFLOW_PATH}",
        )
        drift_text = DRIFT_WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("push:", drift_text)
        self.assertIn("master", drift_text)
        self.assertIn("build-stage", drift_text)
        self.assertIn("pull_request:", drift_text)
        self.assertIn(".github/rulesets/**", drift_text)
        self.assertIn("tools/check_ruleset_drift.py", drift_text)
        self.assertIn("schedule:", drift_text)
        self.assertIn("workflow_dispatch:", drift_text)
        self.assertIn("contents: read", drift_text)
        self.assertIn("RULESET_AUDIT_TOKEN", drift_text)
        self.assertIn(
            "--live-rulesets-file .github/rulesets/master-ci-gate.json", drift_text
        )
        self.assertIn("if: github.event_name != 'pull_request'", drift_text)

    def test_documentation_lists_ci_gates_and_all_four_jobs(self) -> None:
        for path in (CONTRIBUTING_PATH, DOD_PATH, FREEZE_PATH, PR_TEMPLATE_PATH):
            with self.subTest(doc=path.relative_to(REPO_ROOT).as_posix()):
                content = path.read_text(encoding="utf-8")
                for context in EXPECTED_RULESET_CONTEXTS:
                    self.assertIn(context, content)
                for job in REQUIRED_UPSTREAM_JOBS:
                    self.assertIn(job, content)


INLINE_EXPR_RE = re.compile(r"\$\{\{.*?\}\}", flags=re.DOTALL)
RUN_KEY_RE = re.compile(r"^(?P<prefix>\s*(?:-\s+)?)run\s*:\s*(?P<value>.*)$")
BLOCK_SCALAR_HEADER_RE = re.compile(r"^[|>][+-]?[0-9]*[+-]?\s*(?:#.*)?$")
ANY_BLOCK_SCALAR_KEY_RE = re.compile(
    r"^(?P<prefix>\s*(?:-\s+)?)(?P<key>[A-Za-z0-9_.-]+)\s*:\s*(?P<value>[|>][+-]?[0-9]*[+-]?\s*(?:#.*)?)$"
)


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def find_inline_expressions_in_run_blocks(workflow_text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, excerpt)`` for every ``${{ ... }}`` in a ``run:`` block.

    Handles single-line ``run:`` scalars as well as YAML block scalars
    (``|``, ``|-``, ``|+``, ``>``, ``>-``, ``>+``) and ``- run:`` step items,
    while ignoring ``${{ ... }}`` in non-``run:`` keys (such as ``name:``,
    ``if:``, ``with:``, and ``env:``) and non-``run:`` block scalars.
    """
    findings: list[tuple[int, str]] = []
    lines = workflow_text.splitlines()
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue

        run_match = RUN_KEY_RE.match(line)
        if run_match:
            key_indent = len(run_match.group("prefix"))
            value = run_match.group("value")
            block_entries: list[tuple[int, str]] = []

            if not BLOCK_SCALAR_HEADER_RE.match(value.strip()):
                if value.strip():
                    block_entries.append((idx + 1, value))

            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip():
                    block_entries.append((idx + 1, ""))
                    idx += 1
                    continue
                if _line_indent(next_line) > key_indent:
                    block_entries.append((idx + 1, next_line))
                    idx += 1
                    continue
                break

            if block_entries:
                joined = "\n".join(text for _, text in block_entries)
                for expr_match in INLINE_EXPR_RE.finditer(joined):
                    entry_idx = joined.count("\n", 0, expr_match.start())
                    line_no, raw_text = block_entries[entry_idx]
                    findings.append((line_no, raw_text.strip()))
            continue

        other_block = ANY_BLOCK_SCALAR_KEY_RE.match(line)
        if other_block:
            key_indent = len(other_block.group("prefix"))
            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip() or _line_indent(next_line) > key_indent:
                    idx += 1
                    continue
                break
            continue

        idx += 1

    return findings


class TestWorkflowRunExpressions(unittest.TestCase):
    def test_no_inline_expressions_in_workflow_run_blocks(self) -> None:
        workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertTrue(workflow_files, f"No workflow files found in {WORKFLOWS_DIR}")
        for wf_path in workflow_files:
            with self.subTest(workflow=wf_path.name):
                text = wf_path.read_text(encoding="utf-8")
                findings = find_inline_expressions_in_run_blocks(text)
                self.assertEqual(
                    findings,
                    [],
                    f"Inline ${{{{ ... }}}} expression found in run: block of {wf_path.name}: {findings}",
                )

    def test_inline_expression_detector_negative_controls(self) -> None:
        cases = (
            (
                "single_line_run",
                textwrap.dedent(
                    """\
                    jobs:
                      demo:
                        runs-on: ubuntu-latest
                        steps:
                          - name: Bad single-line run
                            run: echo "${{ inputs.build-profile }}"
                    """
                ),
                1,
            ),
            (
                "literal_block_pipe",
                textwrap.dedent(
                    """\
                    jobs:
                      demo:
                        runs-on: ubuntu-latest
                        steps:
                          - name: Bad pipe block
                            run: |
                              $profile = "${{ inputs.build-profile }}"
                              echo "$profile"
                    """
                ),
                1,
            ),
            (
                "literal_block_pipe_strip",
                textwrap.dedent(
                    """\
                    jobs:
                      demo:
                        runs-on: ubuntu-latest
                        steps:
                          - name: Bad pipe-strip block
                            run: |-
                              python check.py --base "${{ github.event.pull_request.base.sha }}"
                              python check.py --head "${{ github.event.pull_request.head.sha }}"
                    """
                ),
                2,
            ),
            (
                "folded_block_gt",
                textwrap.dedent(
                    """\
                    jobs:
                      demo:
                        runs-on: ubuntu-latest
                        steps:
                          - name: Bad folded block
                            run: >
                              python verify.py
                              --version "${{ steps.vars.outputs.VERSION }}"
                    """
                ),
                1,
            ),
            (
                "folded_block_gt_strip",
                textwrap.dedent(
                    """\
                    jobs:
                      demo:
                        runs-on: ubuntu-latest
                        steps:
                          - run: >-
                              echo "${{ github.ref_name }}"
                    """
                ),
                1,
            ),
        )

        for label, yaml_text, expected_count in cases:
            with self.subTest(case=label):
                findings = find_inline_expressions_in_run_blocks(yaml_text)
                self.assertEqual(
                    len(findings),
                    expected_count,
                    f"Expected {expected_count} finding(s) for {label}, got {findings}",
                )

    def test_inline_expression_detector_ignores_non_run_keys(self) -> None:
        safe_workflow = textwrap.dedent(
            """\
            jobs:
              demo:
                name: Build (${{ inputs.build-profile }})
                if: ${{ github.event_name == 'pull_request' }}
                runs-on: ubuntu-latest
                steps:
                  - name: Safe step (${{ inputs.build-profile }})
                    if: ${{ inputs.upload-artifacts }}
                    env:
                      BUILD_PROFILE: ${{ inputs.build-profile }}
                    run: |
                      echo "$BUILD_PROFILE"
                  - name: Upload
                    uses: actions/upload-artifact@v7
                    with:
                      name: ${{ inputs.artifact-name }}
                      path: |
                        target/${{ inputs.build-profile }}/app.exe
            """
        )
        self.assertEqual(find_inline_expressions_in_run_blocks(safe_workflow), [])


USES_KEY_RE = re.compile(r"^\s*(?:-\s+)?uses\s*:\s*(?P<value>.+?)\s*$")
PINNED_ACTION_REF_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
TOP_LEVEL_PERMISSIONS_RE = re.compile(r"^permissions\s*:\s*(?P<inline>.*?)\s*$")
PERMISSION_ENTRY_RE = re.compile(r"^\s+[A-Za-z0-9_-]+\s*:\s*\S+")
PIP_INSTALL_SEGMENT_RE = re.compile(
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*"
    r"(?:(?:python3?|py)\s+-m\s+pip|pip3?)\b"
    r"(?:\s+-[^\s]+)*\s+install(?:\s|$)"
)
REQUIRE_HASHES_FLAG_RE = re.compile(r"(?:^|\s)--require-hashes(?:\s|$)")


def _iter_workflow_run_blocks(workflow_text: str) -> list[list[tuple[int, str]]]:
    """Return a list of ``run:`` blocks as ``[(line_number, text), ...]`` entries."""
    blocks: list[list[tuple[int, str]]] = []
    lines = workflow_text.splitlines()
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue

        run_match = RUN_KEY_RE.match(line)
        if run_match:
            key_indent = len(run_match.group("prefix"))
            value = run_match.group("value")
            block_entries: list[tuple[int, str]] = []

            if not BLOCK_SCALAR_HEADER_RE.match(value.strip()):
                if value.strip():
                    block_entries.append((idx + 1, value))

            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip():
                    block_entries.append((idx + 1, ""))
                    idx += 1
                    continue
                if _line_indent(next_line) > key_indent:
                    block_entries.append((idx + 1, next_line))
                    idx += 1
                    continue
                break

            if block_entries:
                blocks.append(block_entries)
            continue

        other_block = ANY_BLOCK_SCALAR_KEY_RE.match(line)
        if other_block:
            key_indent = len(other_block.group("prefix"))
            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip() or _line_indent(next_line) > key_indent:
                    idx += 1
                    continue
                break
            continue

        idx += 1

    return blocks


def find_unpinned_workflow_actions(workflow_text: str) -> list[str]:
    """Return violations for any non-local ``uses:`` line not pinned to a 40-char SHA.

    Local reusable workflows/actions (``uses: ./...``) are allowed without a SHA.
    Skips YAML block scalar bodies (including ``run:`` scripts) and comments.
    """
    violations: list[str] = []
    lines = workflow_text.splitlines()
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue

        run_match = RUN_KEY_RE.match(line)
        if run_match:
            key_indent = len(run_match.group("prefix"))
            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip() or _line_indent(next_line) > key_indent:
                    idx += 1
                    continue
                break
            continue

        other_block = ANY_BLOCK_SCALAR_KEY_RE.match(line)
        if other_block:
            key_indent = len(other_block.group("prefix"))
            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip() or _line_indent(next_line) > key_indent:
                    idx += 1
                    continue
                break
            continue

        uses_match = USES_KEY_RE.match(line)
        if uses_match:
            raw_val = uses_match.group("value").split("#", 1)[0].strip()
            if len(raw_val) >= 2 and raw_val[0] == raw_val[-1] and raw_val[0] in "'\"":
                raw_val = raw_val[1:-1].strip()
            if not raw_val.startswith("./") and not PINNED_ACTION_REF_RE.fullmatch(
                raw_val
            ):
                violations.append(
                    f"line {idx + 1}: unpinned action reference {raw_val!r} "
                    "(must pin to a 40-character lowercase commit SHA)"
                )

        idx += 1

    return violations


def find_missing_top_level_permissions(workflow_text: str) -> list[str]:
    """Return violations if a workflow omits an explicit top-level ``permissions:`` block."""
    lines = workflow_text.splitlines()
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue

        other_block = ANY_BLOCK_SCALAR_KEY_RE.match(line)
        if other_block:
            key_indent = len(other_block.group("prefix"))
            idx += 1
            while idx < total:
                next_line = lines[idx]
                if not next_line.strip() or _line_indent(next_line) > key_indent:
                    idx += 1
                    continue
                break
            continue

        perm_match = TOP_LEVEL_PERMISSIONS_RE.match(line)
        if perm_match:
            inline = perm_match.group("inline").split("#", 1)[0].strip()
            if inline == "{}":
                return []
            if inline:
                return [
                    f"line {idx + 1}: top-level permissions must be an explicit mapping or '{{}}', got {inline!r}"
                ]
            has_entry = False
            scan = idx + 1
            while scan < total:
                next_line = lines[scan]
                if not next_line.strip() or next_line.lstrip(" ").startswith("#"):
                    scan += 1
                    continue
                if _line_indent(next_line) == 0:
                    break
                if PERMISSION_ENTRY_RE.match(next_line):
                    has_entry = True
                scan += 1
            if not has_entry:
                return [f"line {idx + 1}: top-level permissions: block has no entries"]
            return []

        idx += 1

    return ["missing explicit top-level permissions: block"]


def find_unpinned_pip_installs(workflow_text: str) -> list[str]:
    """Return violations for any ``pip install`` command in ``run:`` blocks lacking ``--require-hashes``."""
    violations: list[str] = []
    for block_entries in _iter_workflow_run_blocks(workflow_text):
        logical_lines: list[tuple[int, str]] = []
        buf_line_no: int | None = None
        buf_parts: list[str] = []

        for line_no, raw_text in block_entries:
            stripped = raw_text.strip()
            if not buf_parts:
                if not stripped or stripped.startswith("#"):
                    continue
                buf_line_no = line_no
            if stripped.endswith("\\"):
                buf_parts.append(stripped[:-1].rstrip())
            else:
                buf_parts.append(stripped)
                assert buf_line_no is not None
                logical_lines.append((buf_line_no, " ".join(buf_parts)))
                buf_line_no = None
                buf_parts = []

        if buf_parts and buf_line_no is not None:
            logical_lines.append((buf_line_no, " ".join(buf_parts)))

        for line_no, logical_cmd in logical_lines:
            for segment in re.split(r"(?:&&|\|\||;)", logical_cmd):
                seg = segment.strip()
                if not seg or seg.startswith("#"):
                    continue
                if PIP_INSTALL_SEGMENT_RE.match(
                    seg
                ) and not REQUIRE_HASHES_FLAG_RE.search(seg):
                    violations.append(
                        f"line {line_no}: pip install command missing --require-hashes: {seg!r}"
                    )

    return violations


class TestWorkflowSupplyChainHardening(unittest.TestCase):
    def test_all_workflows_pin_third_party_actions_to_40_char_shas(self) -> None:
        workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertTrue(workflow_files, f"No workflow files found in {WORKFLOWS_DIR}")
        for wf_path in workflow_files:
            with self.subTest(workflow=wf_path.name):
                text = wf_path.read_text(encoding="utf-8")
                violations = find_unpinned_workflow_actions(text)
                self.assertEqual(
                    violations,
                    [],
                    f"{wf_path.name} has unpinned third-party actions: {violations}",
                )

    def test_action_pinning_validator_negative_controls(self) -> None:
        sample = textwrap.dedent(
            """\
            name: Sample
            on: push
            permissions:
              contents: read
            jobs:
              reusable-caller:
                uses: ./.github/workflows/desktop-build-reusable.yml
              build:
                runs-on: ubuntu-latest
                timeout-minutes: 10
                steps:
                  - name: Pinned action with version comment
                    uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
                  - name: Mutable major tag v7
                    uses: actions/setup-node@v7
                  - name: Mutable major tag v8
                    uses: actions/download-artifact@v8
                  - name: Mutable branch ref
                    uses: actions/setup-python@main
                  - name: Short SHA ref
                    uses: actions/upload-artifact@cf430e0
                  - name: Run script mentioning uses is ignored
                    run: |
                      echo "uses: actions/checkout@v7"
            """
        )
        violations = find_unpinned_workflow_actions(sample)
        self.assertEqual(len(violations), 4, f"Unexpected violations: {violations}")
        self.assertTrue(any("actions/setup-node@v7" in v for v in violations))
        self.assertTrue(any("actions/download-artifact@v8" in v for v in violations))
        self.assertTrue(any("actions/setup-python@main" in v for v in violations))
        self.assertTrue(any("actions/upload-artifact@cf430e0" in v for v in violations))
        self.assertFalse(any("desktop-build-reusable.yml" in v for v in violations))
        self.assertFalse(any("actions/checkout@3d3c42e5" in v for v in violations))

    def test_all_workflows_declare_top_level_permissions(self) -> None:
        workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertTrue(workflow_files, f"No workflow files found in {WORKFLOWS_DIR}")
        for wf_path in workflow_files:
            with self.subTest(workflow=wf_path.name):
                text = wf_path.read_text(encoding="utf-8")
                violations = find_missing_top_level_permissions(text)
                self.assertEqual(
                    violations,
                    [],
                    f"{wf_path.name} has top-level permissions violations: {violations}",
                )

    def test_top_level_permissions_validator_negative_controls(self) -> None:
        missing_perms = textwrap.dedent(
            """\
            name: Missing Top-Level Permissions
            on: workflow_call
            jobs:
              build:
                runs-on: ubuntu-latest
                permissions:
                  contents: read
                steps:
                  - run: echo ok
            """
        )
        self.assertTrue(find_missing_top_level_permissions(missing_perms))

        empty_perms = textwrap.dedent(
            """\
            name: Empty Permissions Block
            on: push
            permissions:
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: echo ok
            """
        )
        self.assertTrue(find_missing_top_level_permissions(empty_perms))

        valid_mapping = textwrap.dedent(
            """\
            name: Valid Mapping Permissions
            on: workflow_call
            permissions:
              contents: read
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: echo ok
            """
        )
        self.assertEqual(find_missing_top_level_permissions(valid_mapping), [])

        valid_empty_dict = textwrap.dedent(
            """\
            name: Valid Empty Dict Permissions
            on: push
            permissions: {}
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: echo ok
            """
        )
        self.assertEqual(find_missing_top_level_permissions(valid_empty_dict), [])

    def test_all_workflows_use_require_hashes_for_pip_install(self) -> None:
        workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertTrue(workflow_files, f"No workflow files found in {WORKFLOWS_DIR}")
        for wf_path in workflow_files:
            with self.subTest(workflow=wf_path.name):
                text = wf_path.read_text(encoding="utf-8")
                violations = find_unpinned_pip_installs(text)
                self.assertEqual(
                    violations,
                    [],
                    f"{wf_path.name} has unpinned pip install commands: {violations}",
                )

    def test_pip_install_validator_negative_controls(self) -> None:
        sample = textwrap.dedent(
            """\
            name: Pip Install Check
            on: push
            permissions:
              contents: read
            jobs:
              test:
                runs-on: ubuntu-latest
                timeout-minutes: 10
                steps:
                  - name: Valid hash-pinned install
                    run: |
                      pip install --require-hashes -r research/requirements-ci.txt
                      python -m pip install \\
                        --require-hashes \\
                        -r desktop/requirements-playwright.txt
                      # pip install comment-is-ignored
                      echo "Install with pip install foo"
                  - name: Unpinned pip upgrade and playwright
                    run: |
                      python -m pip install --upgrade pip
                      pip install playwright
                  - name: Unpinned chained install
                    run: pip install --require-hashes -r ok.txt && pip3 install ruff==0.17.6
            """
        )
        violations = find_unpinned_pip_installs(sample)
        self.assertEqual(len(violations), 3, f"Unexpected violations: {violations}")
        self.assertTrue(any("--upgrade pip" in v for v in violations))
        self.assertTrue(any("pip install playwright" in v for v in violations))
        self.assertTrue(any("pip3 install ruff==0.17.6" in v for v in violations))

    def _extract_step_run_script(self, job_id: str, step_name: str) -> str:
        job_block = extract_job_block(WORKFLOW_PATH.read_text(encoding="utf-8"), job_id)
        step_marker = f"- name: {step_name}"
        self.assertIn(step_marker, job_block)
        step_text = job_block.split(step_marker, 1)[1]
        lines = step_text.splitlines()
        run_idx = None
        run_indent = 0
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s+)run:\s*\|\s*$", line)
            if m:
                run_idx = idx
                run_indent = len(m.group(1))
                break
        self.assertIsNotNone(
            run_idx, f"Could not extract run script for {job_id} / {step_name}"
        )
        assert run_idx is not None
        script_lines: list[str] = []
        for line in lines[run_idx + 1 :]:
            if line.strip() == "":
                script_lines.append("")
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent <= run_indent:
                break
            script_lines.append(line)
        return textwrap.dedent("\n".join(script_lines)).strip()

    @staticmethod
    def _find_bash_bin() -> str:
        bash_bin = shutil.which("bash")
        if not bash_bin:
            for candidate in (
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ):
                if Path(candidate).is_file():
                    bash_bin = candidate
                    break
        return bash_bin or "bash"

    def test_threat_model_sync_runs_from_base_ref_and_resists_pr_head_tampering(
        self,
    ) -> None:
        workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        tms_block = extract_job_block(workflow_text, "threat-model-sync")
        self.assertIn(
            'git show "${BASE_REF}:tools/check_threat_model_sync.py"',
            tms_block,
            "threat-model-sync must extract tools/check_threat_model_sync.py from $BASE_REF",
        )
        self.assertIn('--repo-root "$PWD"', tms_block)
        self.assertNotIn(
            "python tools/check_threat_model_sync.py",
            tms_block,
            "threat-model-sync must not execute the PR-head copy of check_threat_model_sync.py",
        )

        step_script = self._extract_step_run_script(
            "threat-model-sync",
            "Verify Threat-Model Synchronization for Boundary Changes",
        ).replace(
            'python "${BASE_TMS_DIR}/check_threat_model_sync.py"',
            f'"{sys.executable}" "${{BASE_TMS_DIR}}/check_threat_model_sync.py"',
        )
        bash_bin = self._find_bash_bin()

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "tools").mkdir(parents=True)
            shutil.copyfile(
                REPO_ROOT / "tools" / "check_threat_model_sync.py",
                repo / "tools" / "check_threat_model_sync.py",
            )
            (repo / "research").mkdir(parents=True)
            (repo / "research" / "net_guard.py").write_text("# v1\n", encoding="utf-8")

            def _git(*git_args: str) -> str:
                res = subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return res.stdout.strip()

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "base commit")
            c0 = _git("rev-parse", "HEAD")

            # Hostile PR head weakens check_threat_model_sync.py to exit 0 AND touches a boundary file.
            (repo / "tools" / "check_threat_model_sync.py").write_text(
                "import sys\nsys.exit(0)\n", encoding="utf-8"
            )
            (repo / "research" / "net_guard.py").write_text("# v2\n", encoding="utf-8")
            _git("add", ".")
            _git("commit", "-m", "tamper checker and touch boundary")
            c1 = _git("rev-parse", "HEAD")

            env_pr = dict(os.environ)
            env_pr.pop("GITHUB_EVENT_PATH", None)
            env_pr.update(
                {
                    "EVENT_NAME": "pull_request",
                    "PR_BASE_SHA": c0,
                    "PR_HEAD_SHA": c1,
                }
            )
            proc = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_pr,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc.returncode,
                0,
                "Base-ref threat-model-sync must reject PR-head boundary change even when PR weakens checker",
            )
            self.assertIn("research/net_guard.py", proc.stdout)

            # Negative control: missing/invalid BASE_REF on pull_request fails closed.
            env_bad_base = dict(os.environ)
            env_bad_base.pop("GITHUB_EVENT_PATH", None)
            env_bad_base.update(
                {
                    "EVENT_NAME": "pull_request",
                    "PR_BASE_SHA": "",
                    "PR_BASE_REF": "",
                    "PR_HEAD_SHA": c1,
                }
            )
            proc_bad = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_bad_base,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_bad.returncode,
                0,
                "Missing BASE_REF on pull_request must fail closed",
            )

    def test_codeowners_parity_runs_from_base_ref_with_isolated_imports(self) -> None:
        workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cp_block = extract_job_block(workflow_text, "codeowners-parity")
        self.assertIn(
            'git show "${BASE_REF}:tools/check_codeowners_parity.py"',
            cp_block,
        )
        self.assertIn(
            'git show "${BASE_REF}:tools/check_threat_model_sync.py"',
            cp_block,
        )
        self.assertIn(
            'git show "${BASE_REF}:tools/check_trust_root.py"',
            cp_block,
        )
        self.assertIn('tools/__init__.py"', cp_block)
        self.assertIn('PYTHONPATH="$BASE_PARITY_DIR"', cp_block)
        self.assertIn('--repo-root "$PWD"', cp_block)
        self.assertIn(
            "PR_LABELS: ${{ join(github.event.pull_request.labels.*.name, ',') }}",
            cp_block,
        )

        step_script = (
            self._extract_step_run_script(
                "codeowners-parity",
                "Verify CODEOWNERS Security-Boundary Parity",
            )
            .replace(
                'python "${BASE_PARITY_DIR}/tools/check_codeowners_parity.py"',
                f'"{sys.executable}" "${{BASE_PARITY_DIR}}/tools/check_codeowners_parity.py"',
            )
            .replace(
                "python tools/check_codeowners_parity.py",
                f'"{sys.executable}" tools/check_codeowners_parity.py',
            )
        )
        bash_bin = self._find_bash_bin()

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "tools").mkdir(parents=True)
            (repo / ".github").mkdir(parents=True)
            # Base commit has strict sentinel checker that verifies base-ref imports and inspects --repo-root.
            (repo / "tools" / "check_threat_model_sync.py").write_text(
                'MARKER = "base_tms"\n', encoding="utf-8"
            )
            (repo / "tools" / "check_trust_root.py").write_text(
                'MARKER = "base_trust"\n', encoding="utf-8"
            )
            (repo / "tools" / "check_codeowners_parity.py").write_text(
                textwrap.dedent(
                    """\
                    import argparse
                    import sys
                    from pathlib import Path

                    TOOLS_DIR = Path(__file__).resolve().parent
                    REPO_ROOT = TOOLS_DIR.parent
                    for p in (str(REPO_ROOT), str(TOOLS_DIR)):
                        if p not in sys.path:
                            sys.path.insert(0, p)

                    import check_threat_model_sync
                    from tools import check_trust_root

                    parser = argparse.ArgumentParser()
                    parser.add_argument("--repo-root", type=Path, required=True)
                    args = parser.parse_args()
                    assert check_threat_model_sync.MARKER == "base_tms", check_threat_model_sync.MARKER
                    assert check_trust_root.MARKER == "base_trust", check_trust_root.MARKER
                    codeowners = (args.repo_root / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
                    if "@hirushasuhan" not in codeowners:
                        print("BASE_PARITY_FAIL: missing required owner")
                        raise SystemExit(1)
                    print("BASE_PARITY_PASS")
                    """
                ),
                encoding="utf-8",
            )
            (repo / ".github" / "CODEOWNERS").write_text(
                "* @hirushasuhan\n", encoding="utf-8"
            )

            def _git(*git_args: str) -> str:
                res = subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return res.stdout.strip()

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "base commit")
            c0 = _git("rev-parse", "HEAD")

            # Hostile PR head replaces all three checker scripts with no-ops AND breaks CODEOWNERS.
            (repo / "tools" / "check_codeowners_parity.py").write_text(
                "raise SystemExit(0)\n", encoding="utf-8"
            )
            (repo / "tools" / "check_threat_model_sync.py").write_text(
                'MARKER = "pr_head_tampered"\n', encoding="utf-8"
            )
            (repo / "tools" / "check_trust_root.py").write_text(
                'MARKER = "pr_head_tampered"\n', encoding="utf-8"
            )
            (repo / ".github" / "CODEOWNERS").write_text(
                "# owner removed\n", encoding="utf-8"
            )
            _git("add", ".")
            _git("commit", "-m", "tamper parity scripts and drop owner")

            env_pr = dict(os.environ)
            env_pr.update({"EVENT_NAME": "pull_request", "PR_BASE_SHA": c0})
            proc = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_pr,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc.returncode,
                0,
                "Base-ref codeowners-parity must fail when PR breaks CODEOWNERS even if PR tampers scripts",
            )
            self.assertIn("BASE_PARITY_FAIL", proc.stdout)

            # Negative control: missing BASE_REF on pull_request fails closed.
            env_missing = dict(os.environ)
            env_missing.update(
                {"EVENT_NAME": "pull_request", "PR_BASE_SHA": "", "PR_BASE_REF": ""}
            )
            proc_missing = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_missing,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc_missing.returncode,
                0,
                "Missing BASE_REF on pull_request must fail closed",
            )

            # A protected-branch push must evaluate its committed checker, including
            # newly registered gates absent from the preceding commit.
            head_checker = repo / "tools" / "check_codeowners_parity.py"
            head_checker.write_text("print('HEAD_PARITY_PASS')\n", encoding="utf-8")
            env_push = dict(os.environ)
            env_push.update(
                {"EVENT_NAME": "push", "PUSH_BEFORE_SHA": c0, "PUSH_HEAD_SHA": "HEAD"}
            )
            proc_push = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_push,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_push.returncode, 0, proc_push.stderr)
            self.assertIn("HEAD_PARITY_PASS", proc_push.stdout)

            head_checker.write_text("raise SystemExit(1)\n", encoding="utf-8")
            proc_push_bad = subprocess.run(
                [bash_bin, "-c", step_script],
                cwd=repo,
                env=env_push,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_push_bad.returncode, 0)

    def test_codeowners_parity_base_ref_ast_protected_paths_and_superset_scenarios(
        self,
    ) -> None:
        from tools import check_codeowners_parity

        step_script = (
            self._extract_step_run_script(
                "codeowners-parity",
                "Verify CODEOWNERS Security-Boundary Parity",
            )
            .replace(
                'python "${BASE_PARITY_DIR}/tools/check_codeowners_parity.py"',
                f'"{sys.executable}" "${{BASE_PARITY_DIR}}/tools/check_codeowners_parity.py"',
            )
            .replace(
                "python tools/check_codeowners_parity.py",
                f'"{sys.executable}" tools/check_codeowners_parity.py',
            )
        )
        bash_bin = self._find_bash_bin()

        with tempfile.TemporaryDirectory(prefix="hugur-pr-parity-") as tmpdir:
            repo = Path(tmpdir) / "repo"
            repo.mkdir(parents=True)
            sentinel_path = Path(tmpdir) / "pr_head_executed.sentinel"

            def _git(*git_args: str) -> str:
                res = subprocess.run(
                    ["git", *git_args],
                    cwd=repo,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return res.stdout.strip()

            # Build a lightweight, self-contained synthetic git repo with stub
            # files for tracked core/governance paths so the test runs fast and
            # avoids cloning the full working tree or coupling to unrelated files.
            stub_paths: set[str] = set()
            for (
                _,
                domain_files,
            ) in check_codeowners_parity.CORE_SECURITY_BOUNDARY_DOMAINS:
                stub_paths.update(domain_files)
            for raw_path in check_codeowners_parity.REQUIRED_GOVERNANCE_PATHS:
                norm = raw_path.strip().replace("\\", "/").lstrip("/")
                if norm.endswith("/"):
                    stub_paths.add(f"{norm}__stub__.txt")
                elif norm:
                    stub_paths.add(norm)
            for rel_path in sorted(stub_paths):
                target = repo / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("", encoding="utf-8")

            for rel_script in (
                "tools/check_codeowners_parity.py",
                "tools/check_trust_root.py",
                "tools/check_threat_model_sync.py",
                "tools/hash_utils.py",
            ):
                shutil.copyfile(REPO_ROOT / rel_script, repo / rel_script)

            base_trust_root_text = (repo / "tools" / "check_trust_root.py").read_text(
                encoding="utf-8"
            )
            base_codeowners_text = "* @hirushasuhan\n"
            base_pre_commit_pattern = (
                "^("
                + "|".join(
                    re.escape(p.rstrip("/")) + ("/.*" if p.endswith("/") else "")
                    for p in check_trust_root.PROTECTED_TRUST_ROOT_FILES
                )
                + ")$"
            )
            base_pre_commit_text = textwrap.dedent(
                f"""\
                repos:
                  - repo: local
                    hooks:
                      - id: check-trust-root
                        name: Check Trust Root
                        entry: python tools/check_trust_root.py
                        language: system
                        pass_filenames: false
                        files: '{base_pre_commit_pattern}'
                """
            )
            (repo / ".github" / "CODEOWNERS").write_text(
                base_codeowners_text, encoding="utf-8"
            )
            (repo / ".pre-commit-config.yaml").write_text(
                base_pre_commit_text, encoding="utf-8"
            )

            _git("init")
            _git("config", "user.email", "ci@example.com")
            _git("config", "user.name", "CI")
            _git("add", ".")
            _git("commit", "-m", "synthetic base parity repo")
            c0 = _git("rev-parse", "HEAD")

            def _run_pr_parity(
                base_sha: str,
                *,
                pr_labels: str = "",
            ) -> subprocess.CompletedProcess[str]:
                env_pr = dict(os.environ)
                env_pr.update(
                    {
                        "EVENT_NAME": "pull_request",
                        "PR_BASE_SHA": base_sha,
                        "PR_LABELS": pr_labels,
                    }
                )
                return subprocess.run(
                    [bash_bin, "-c", step_script],
                    cwd=repo,
                    env=env_pr,
                    capture_output=True,
                    text=True,
                    check=False,
                )

            new_gate_workflow = textwrap.dedent(
                """\
                name: Synthetic New Gate CI
                on: [pull_request]
                jobs:
                  new-gate:
                    runs-on: ubuntu-latest
                    steps:
                      - name: Run new gate
                        run: python tools/check_new_gate.py
                """
            )

            # Scenario 1: PR invokes new gate script WITHOUT registering it in
            # PR HEAD tools/check_trust_root.py -> must fail closed.
            (repo / "tools" / "check_new_gate.py").write_text(
                'print("new gate ok")\n', encoding="utf-8"
            )
            (repo / ".github" / "workflows" / "synthetic-new-gate.yml").write_text(
                new_gate_workflow, encoding="utf-8"
            )
            _git(
                "add",
                "tools/check_new_gate.py",
                ".github/workflows/synthetic-new-gate.yml",
            )
            _git("commit", "-m", "add unregistered workflow gate")
            proc_unregistered = _run_pr_parity(c0)
            self.assertNotEqual(
                proc_unregistered.returncode,
                0,
                "Unregistered PR workflow gate script must fail codeowners-parity",
            )
            self.assertIn("tools/check_new_gate.py", proc_unregistered.stdout)

            # Scenario 2: PR registers new gate in PR HEAD tools/check_trust_root.py,
            # .github/CODEOWNERS, and .pre-commit-config.yaml -> passes from BASE_REF.
            updated_trust_root = base_trust_root_text.replace(
                '    "tools/check_codeowners_parity.py",\n',
                '    "tools/check_codeowners_parity.py",\n    "tools/check_new_gate.py",\n',
            )
            self.assertEqual(
                updated_trust_root.count('"tools/check_new_gate.py"'),
                2,
                "Expected tools/check_new_gate.py in both REQUIRED_CODEOWNERS_PATHS and PROTECTED_TRUST_ROOT_FILES",
            )
            (repo / "tools" / "check_trust_root.py").write_text(
                updated_trust_root, encoding="utf-8"
            )
            (repo / ".github" / "CODEOWNERS").write_text(
                base_codeowners_text + "/tools/check_new_gate.py @hirushasuhan\n",
                encoding="utf-8",
            )
            updated_pre_commit = base_pre_commit_text.replace(
                ")$'",
                "|tools/check_new_gate\\.py)$'",
                1,
            )
            self.assertNotEqual(updated_pre_commit, base_pre_commit_text)
            (repo / ".pre-commit-config.yaml").write_text(
                updated_pre_commit, encoding="utf-8"
            )
            _git(
                "add",
                "tools/check_trust_root.py",
                ".github/CODEOWNERS",
                ".pre-commit-config.yaml",
            )
            _git("commit", "-m", "register new workflow gate in PR HEAD")
            c1 = _git("rev-parse", "HEAD")

            proc_registered = _run_pr_parity(c0)
            self.assertEqual(
                proc_registered.returncode,
                0,
                f"Registered PR workflow gate must pass from BASE_REF:\nSTDOUT:\n{proc_registered.stdout}\nSTDERR:\n{proc_registered.stderr}",
            )
            self.assertIn("CODEOWNERS PARITY VERDICT: PASS", proc_registered.stdout)

            # Scenario 3: PR removes a BASE_REF protected entry (tools/check_new_gate.py
            # relative to c1). Must fail closed without trust-root-approved and list
            # the removed path, and pass when trust-root-approved is present.
            _git(
                "rm",
                "tools/check_new_gate.py",
                ".github/workflows/synthetic-new-gate.yml",
            )
            (repo / "tools" / "check_trust_root.py").write_text(
                base_trust_root_text, encoding="utf-8"
            )
            (repo / ".github" / "CODEOWNERS").write_text(
                base_codeowners_text, encoding="utf-8"
            )
            (repo / ".pre-commit-config.yaml").write_text(
                base_pre_commit_text, encoding="utf-8"
            )
            _git(
                "add",
                "tools/check_trust_root.py",
                ".github/CODEOWNERS",
                ".pre-commit-config.yaml",
            )
            _git("commit", "-m", "retire synthetic workflow gate")

            proc_removed_unapproved = _run_pr_parity(c1, pr_labels="")
            self.assertNotEqual(
                proc_removed_unapproved.returncode,
                0,
                "Removing BASE_REF protected path without trust-root-approved must fail closed",
            )
            self.assertIn("tools/check_new_gate.py", proc_removed_unapproved.stderr)
            self.assertIn("trust-root-approved", proc_removed_unapproved.stderr)

            proc_removed_approved = _run_pr_parity(c1, pr_labels="trust-root-approved")
            self.assertEqual(
                proc_removed_approved.returncode,
                0,
                f"Authorized removal with trust-root-approved must pass:\nSTDOUT:\n{proc_removed_approved.stdout}\nSTDERR:\n{proc_removed_approved.stderr}",
            )
            self.assertIn(
                "CODEOWNERS PARITY VERDICT: PASS", proc_removed_approved.stdout
            )

            # Scenario 4: PR injects a function call / non-literal expression into
            # PROTECTED_TRUST_ROOT_FILES -> fails closed in AST parser without executing
            # PR HEAD code.
            tampered_expr = (
                f'    (__import__("pathlib").Path({str(sentinel_path)!r})'
                '.write_text("executed", encoding="utf-8") or "tools/check_codeowners_parity.py"),\n'
            )
            tampered_trust_root = base_trust_root_text.replace(
                '    "tools/check_codeowners_parity.py",\n',
                tampered_expr,
            )
            (repo / "tools" / "check_trust_root.py").write_text(
                tampered_trust_root, encoding="utf-8"
            )
            _git("add", "tools/check_trust_root.py")
            _git("commit", "-m", "inject non-literal call into check_trust_root.py")

            proc_tampered = _run_pr_parity(c0, pr_labels="trust-root-approved")
            self.assertNotEqual(
                proc_tampered.returncode,
                0,
                "Non-literal expression in PR HEAD check_trust_root.py must fail closed",
            )
            self.assertIn("disallowed non-literal AST", proc_tampered.stderr)
            self.assertFalse(
                sentinel_path.exists(),
                "PR HEAD Python code must never be executed by codeowners-parity",
            )

    def test_packaging_ci_pins_inno_setup_with_sha256_verification(self) -> None:
        workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertNotIn(
            "choco install innosetup",
            workflow_text,
            "windows-ci.yml must not invoke unpinned choco install innosetup",
        )
        pkg_block = extract_job_block(workflow_text, "packaging-ci")
        self.assertIn("packaging/release_pins.json", pkg_block)
        self.assertIn("inno_setup", pkg_block)
        self.assertIn("Inno Setup installer SHA-256 mismatch", pkg_block)

        pins_path = REPO_ROOT / "packaging" / "release_pins.json"
        pins = json.loads(pins_path.read_text(encoding="utf-8"))
        self.assertIn("inno_setup", pins)
        inno = pins["inno_setup"]
        self.assertTrue(re.fullmatch(r"\d+\.\d+\.\d+", str(inno.get("version", ""))))
        self.assertTrue(str(inno.get("source_url", "")).startswith("https://"))
        self.assertTrue(
            re.fullmatch(r"[0-9a-f]{64}", str(inno.get("sha256", "")).lower())
        )
        self.assertTrue(
            re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(inno.get("checked_on", "")))
        )

        # Dynamic negative control: extract the inline Python script and verify SHA-256 mismatch fails closed.
        step_script = self._extract_step_run_script(
            "packaging-ci", "Ensure Pinned Inno Setup Compiler"
        )
        py_match = re.search(r'python -c "\n(.*)\n"$', step_script, flags=re.DOTALL)
        self.assertIsNotNone(
            py_match, "Could not extract inline Inno Setup Python script"
        )
        assert py_match is not None
        inline_py = textwrap.dedent(py_match.group(1))

        class _FakeResp:
            def __init__(self, data: bytes) -> None:
                self._buf = io.BytesIO(data)

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> bool:
                return False

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                mock.patch.dict(
                    os.environ,
                    {"LOCALAPPDATA": tmpdir, "PROGRAMFILES(X86)": tmpdir},
                ),
                mock.patch.object(shutil, "which", return_value=None),
                mock.patch.object(tempfile, "gettempdir", return_value=tmpdir),
                mock.patch.object(
                    urllib.request,
                    "urlopen",
                    return_value=_FakeResp(b"tampered-installer-bytes"),
                ),
                mock.patch.object(subprocess, "run") as mock_run,
            ):
                orig_cwd = os.getcwd()
                try:
                    os.chdir(REPO_ROOT)
                    with self.assertRaises(SystemExit) as ctx:
                        exec(compile(inline_py, "<inno-setup-pin>", "exec"), {})
                finally:
                    os.chdir(orig_cwd)
            self.assertIn("SHA-256 mismatch", str(ctx.exception))
            mock_run.assert_not_called()
            self.assertEqual(list(Path(tmpdir).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
