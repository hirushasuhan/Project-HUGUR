#!/usr/bin/env python3
"""Unit tests and negative controls for tools/check_threat_model_sync.py.

Validates:
  - Declarative trigger coverage across all six AGENTS.md categories
  - Non-boundary path exclusions (tests, pure CSS stylesheets, docs, CI)
  - Historical commit file lists (21507cd, edaf296, 4cc39ec, 7a3af45)
  - Real git diff behavior: substantive diffs vs whitespace-only diffs
  - Header sync date consistency across all three threat-model documents
  - Auditable exemption path (PR body, label, GitHub event JSON, summary output)
  - Fail-closed behavior on missing base ref, git failure, or empty exemption reason
"""

from __future__ import annotations

import fnmatch
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import check_threat_model_sync as ctms  # noqa: E402

COMMIT_21507CD_FILES = [
    "README.md",
    "research/openui_tools.py",
    "research/tests/test_openui_integration.py",
]

COMMIT_EDAF296_FILES = [
    ".gitignore",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "desktop/bridge_server.py",
    "research/agent_core.py",
    "research/credential_store.py",
    "research/eval_harness.py",
    "research/hardware_telemetry.py",
    "research/main.py",
    "research/sandbox_win32.py",
    "research/terminal_executor.py",
    "research/tests/test_security_and_bug_fixes.py",
    "tools/update_installed_desktop_pai.py",
]

COMMIT_4CC39EC_FILES = [
    "docs/STRIDE_THREAT_MODEL.md",
    "docs/THREAT_MODEL.md",
    "docs/TRUST_BOUNDARY_DIAGRAM.md",
    "research/pc_diagnostics.py",
    "research/tests/test_pc_diagnostics_linux.py",
]

COMMIT_7A3AF45_FILES = [
    "desktop/ui/style.css",
]


_CI_ENV_VARS = (
    "GITHUB_EVENT_PATH",
    "GITHUB_STEP_SUMMARY",
    "GITHUB_ACTIONS",
    "PR_BODY",
    "PR_LABELS",
    "PR_AUTHOR",
)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    saved_env = {k: os.environ.pop(k) for k in _CI_ENV_VARS if k in os.environ}
    try:
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            code = ctms.main(argv)
    finally:
        os.environ.update(saved_env)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class TestRuleMapAndExclusions(unittest.TestCase):
    def test_all_six_trigger_categories_match_expected_paths(self) -> None:
        samples = {
            "Desktop API / UI": [
                "desktop/bridge_server.py",
                "desktop/ui/app.js",
                "desktop/src-tauri/src/lib.rs",
                "desktop/rich_bundle/scripts/build.mjs",
                "desktop/rich_bundle/package.json",
            ],
            "CLI & Agent Commands": [
                "research/hugur.py",
                "research/pai.py",
                "research/shell.py",
                "research/main.py",
                "core/src/cli.rs",
                "core/src/bin/hugur-core.rs",
                "core/src/bin/pai-core.rs",
                "core/pai_core_ext/src/lib.rs",
            ],
            "Network & External Integrations": [
                "research/cloud_ai.py",
                "research/internet_service.py",
                "research/network_pipeline.py",
                "research/graphql_agent.py",
            ],
            "Tools, MCP & Automation": [
                "research/mcp_client.py",
                "research/capabilities.py",
                "research/automation.py",
                "research/antigravity_driver.py",
                "research/openui_tools.py",
            ],
            "Execution & Sandboxes": [
                "research/ast_guard.py",
                "research/sandbox_win32.py",
                "research/sandbox_linux.py",
                "research/sandbox_policy.py",
                "research/verify_loop.py",
                "research/eval_harness.py",
                "core/src/verify_loop.rs",
            ],
            "Local Storage, Secrets & Updates": [
                "research/auto_memory.py",
                "research/cowork.py",
                "research/config.py",
                "research/credential_store.py",
                "research/updater.py",
                "core/src/updater.rs",
                "core/src/bin/pai_launcher.rs",
                "core/src/sha256.rs",
                "core/build.rs",
                "desktop/apply_pending_update.py",
                "packaging/build_payload.py",
            ],
        }
        for expected_category, paths in samples.items():
            for path in paths:
                matched = ctms.match_trigger_categories(path)
                self.assertIn(
                    expected_category,
                    matched,
                    f"Expected {path!r} to match category {expected_category!r}, got {matched!r}",
                )

    def test_non_boundary_paths_are_excluded(self) -> None:
        non_boundary = [
            "desktop/ui/style.css",
            "desktop/ui/openui_theme.css",
            "research/tests/test_sandbox_win32.py",
            "tools/test_check_threat_model_sync.py",
            "tools/check_threat_model_sync.py",
            "docs/TRUST_BOUNDARY_DIAGRAM.md",
            ".github/workflows/windows-ci.yml",
            "README.md",
        ]
        for path in non_boundary:
            self.assertEqual(
                ctms.match_trigger_categories(path),
                [],
                f"Expected non-boundary path {path!r} not to trigger gate",
            )

    def test_trigger_rules_entries_exist_on_disk_and_globs_match_tracked_files(
        self,
    ) -> None:
        tracked_files = [
            ctms.normalize_path(line)
            for line in ctms.run_git(REPO_ROOT, ["ls-files"]).splitlines()
            if line.strip()
        ]
        self.assertTrue(tracked_files, "Expected git ls-files to return tracked files")
        glob_chars = set("*?[")
        for category, patterns in ctms.TRIGGER_RULES:
            for pattern in patterns:
                if any(ch in pattern for ch in glob_chars):
                    matched = [
                        path for path in tracked_files if fnmatch.fnmatch(path, pattern)
                    ]
                    self.assertTrue(
                        matched,
                        f"Glob pattern {pattern!r} in category {category!r} matches zero tracked files",
                    )
                else:
                    self.assertTrue(
                        (REPO_ROOT / pattern).exists(),
                        f"TRIGGER_RULES path {pattern!r} in category {category!r} does not exist under {REPO_ROOT}",
                    )

    def test_negative_control_rust_core_entrypoints_fail_gate_without_threat_docs(
        self,
    ) -> None:
        rust_boundary_files = (
            "core/src/cli.rs",
            "core/src/bin/hugur-core.rs",
            "core/src/bin/pai-core.rs",
            "core/pai_core_ext/src/lib.rs",
            "core/src/bin/pai_launcher.rs",
            "core/src/sha256.rs",
            "core/build.rs",
        )
        for path in rust_boundary_files:
            with self.subTest(path=path):
                result = ctms.evaluate_gate([path])
                self.assertFalse(
                    result.passed,
                    f"Expected evaluate_gate([{path!r}]) to fail without threat-model updates",
                )
                self.assertIn(path, result.triggered_files)
                self.assertEqual(result.missing_docs, list(ctms.REQUIRED_THREAT_DOCS))

                code, out, _ = _run_cli(["--changed-files", path])
                self.assertEqual(
                    code,
                    1,
                    f"Expected CLI gate to exit 1 for {path!r} without threat-model updates; stdout:\n{out}",
                )
                for doc in ctms.REQUIRED_THREAT_DOCS:
                    self.assertIn(doc, out)

    def test_all_25_backfilled_and_registered_security_modules_trigger_gate(
        self,
    ) -> None:
        expected_modules = (
            # 16 backfilled core security-boundary files
            ("research/ed25519_ref.py", "Local Storage, Secrets & Updates"),
            ("research/sign_release.py", "Local Storage, Secrets & Updates"),
            ("tools/verify_release_archive.py", "Local Storage, Secrets & Updates"),
            ("research/model_resource_manager.py", "Local Storage, Secrets & Updates"),
            ("research/memory_optimizer.py", "Local Storage, Secrets & Updates"),
            ("research/memory_probe.py", "Local Storage, Secrets & Updates"),
            ("research/model_family_spec.py", "Local Storage, Secrets & Updates"),
            ("research/model_profiles.json", "Local Storage, Secrets & Updates"),
            ("research/ephemeral_policy.py", "Local Storage, Secrets & Updates"),
            ("core/Cargo.toml", "CLI & Agent Commands"),
            ("core/Cargo.lock", "CLI & Agent Commands"),
            ("core/pai_core_ext/Cargo.toml", "CLI & Agent Commands"),
            ("core/src/conformance.rs", "CLI & Agent Commands"),
            ("research/pai_core_ext.py", "CLI & Agent Commands"),
            ("research/conformance.py", "CLI & Agent Commands"),
            ("desktop/scripts/validate_tauri_config.py", "Desktop API / UI"),
            # 9 newly registered security-surface production modules
            ("desktop/attachment_vault.py", "Desktop API / UI"),
            ("desktop/linux_portal.py", "Desktop API / UI"),
            ("desktop/platform_ops.py", "Desktop API / UI"),
            ("research/safe_xml.py", "Network & External Integrations"),
            ("research/linux_binary_resolver.py", "Execution & Sandboxes"),
            ("research/mcp_stdio_server.py", "Tools, MCP & Automation"),
            ("research/local_rag.py", "Local Storage, Secrets & Updates"),
            ("research/model_hub.py", "Network & External Integrations"),
            ("research/pai_setup.py", "Local Storage, Secrets & Updates"),
        )
        self.assertEqual(len(expected_modules), 25)
        for path, expected_category in expected_modules:
            with self.subTest(path=path):
                matched = ctms.match_trigger_categories(path)
                self.assertTrue(
                    matched,
                    f"Expected {path!r} to match at least one TRIGGER_RULES category",
                )
                self.assertIn(expected_category, matched)
                result = ctms.evaluate_gate([path])
                self.assertFalse(
                    result.passed,
                    f"Expected evaluate_gate([{path!r}]) to fail closed without threat-model docs",
                )
                self.assertIn(path, result.triggered_files)
                self.assertEqual(result.missing_docs, list(ctms.REQUIRED_THREAT_DOCS))


class TestHistoricalCommitFileLists(unittest.TestCase):
    def test_commit_21507cd_fails_and_names_all_three_docs(self) -> None:
        code, out, _ = _run_cli(["--changed-files", *COMMIT_21507CD_FILES])
        self.assertEqual(code, 1)
        for doc in ctms.REQUIRED_THREAT_DOCS:
            self.assertIn(doc, out)

    def test_commit_edaf296_fails_and_names_all_three_docs(self) -> None:
        code, out, _ = _run_cli(["--changed-files", *COMMIT_EDAF296_FILES])
        self.assertEqual(code, 1)
        for doc in ctms.REQUIRED_THREAT_DOCS:
            self.assertIn(doc, out)

    def test_commit_4cc39ec_passes(self) -> None:
        code, out, _ = _run_cli(["--changed-files", *COMMIT_4CC39EC_FILES])
        self.assertEqual(code, 0, out)
        self.assertIn("PASS", out)

    def test_commit_7a3af45_css_only_passes_without_exemption(self) -> None:
        code, out, _ = _run_cli(["--changed-files", *COMMIT_7A3AF45_FILES])
        self.assertEqual(code, 0, out)
        self.assertIn("No boundary-triggering paths modified", out)

    def test_negative_control_rich_bundle_build_edit_without_threat_docs_fails_closed(
        self,
    ) -> None:
        code, out, _ = _run_cli(
            ["--changed-files", "desktop/rich_bundle/scripts/build.mjs"]
        )
        self.assertEqual(code, 1, out)
        for doc in ctms.REQUIRED_THREAT_DOCS:
            self.assertIn(doc, out)


class TestExemptions(unittest.TestCase):
    def test_valid_pr_body_exemption_passes_and_writes_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_file = Path(tmpdir) / "summary.md"
            code, out, _ = _run_cli(
                [
                    "--changed-files",
                    "research/sandbox_win32.py",
                    "--pr-body",
                    "Refactor helper naming.\n\nThreat-Model-Exempt: Comment and helper rename only; no boundary change.",
                    "--summary-file",
                    str(summary_file),
                ]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("Comment and helper rename only; no boundary change.", out)
            summary_text = summary_file.read_text(encoding="utf-8")
            self.assertIn("Audited Exemption Applied", summary_text)
            self.assertIn(
                "Comment and helper rename only; no boundary change.", summary_text
            )

    def test_valid_label_plus_reason_in_github_event_json_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "event.json"
            summary_file = Path(tmpdir) / "summary.md"
            payload = {
                "pull_request": {
                    "body": "Minor typo fix.\nThreat-Model-Exempt: Typo fix in docstring only.",
                    "labels": [{"name": "threat-model-exempt"}],
                }
            }
            event_file.write_text(json.dumps(payload), encoding="utf-8")
            code, out, _ = _run_cli(
                [
                    "--changed-files",
                    "desktop/bridge_server.py",
                    "--github-event-path",
                    str(event_file),
                    "--summary-file",
                    str(summary_file),
                ]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("Typo fix in docstring only.", out)
            self.assertIn(
                "PR label (threat-model-exempt)",
                summary_file.read_text(encoding="utf-8"),
            )

    def test_negative_control_empty_pr_body_exemption_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "research/sandbox_win32.py",
                "--pr-body",
                "Threat-Model-Exempt:   ",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("no non-empty reason", out)

    def test_negative_control_empty_explicit_exemption_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "research/sandbox_win32.py",
                "--exempt-reason",
                "",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("no non-empty reason", out)

    def test_negative_control_label_without_reason_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "research/sandbox_win32.py",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Regular PR description without a reason line.",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("no non-empty reason", out)

    def test_dependabot_lockfile_only_label_survives_body_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "dependabot_event.json"
            payload = {
                "pull_request": {
                    "body": "Bumps tauri from 2.x to 2.y.",
                    "labels": [
                        {"name": "dependencies"},
                        {"name": "threat-model-exempt"},
                    ],
                    "user": {"login": "dependabot[bot]"},
                }
            }
            event_file.write_text(json.dumps(payload), encoding="utf-8")
            code, out, _ = _run_cli(
                [
                    "--changed-files",
                    "desktop/src-tauri/Cargo.lock",
                    "desktop/openui_bundle/package.json",
                    "desktop/openui_bundle/package-lock.json",
                    "--github-event-path",
                    str(event_file),
                ]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("Dependabot lockfile/manifest bump", out)

    def test_dependabot_rich_bundle_lockfile_bump_passes_with_exempt_label(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "dependabot_rich_bundle_event.json"
            payload = {
                "pull_request": {
                    "body": "Bumps mermaid in /desktop/rich_bundle.",
                    "labels": [
                        {"name": "dependencies"},
                        {"name": "threat-model-exempt"},
                    ],
                    "user": {"login": "dependabot[bot]"},
                }
            }
            event_file.write_text(json.dumps(payload), encoding="utf-8")
            code, out, _ = _run_cli(
                [
                    "--changed-files",
                    "desktop/rich_bundle/package.json",
                    "desktop/rich_bundle/package-lock.json",
                    "--github-event-path",
                    str(event_file),
                ]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("Dependabot lockfile/manifest bump", out)

    def test_dependabot_python_manifests_pass_with_exempt_label(self) -> None:
        python_manifests = [
            "pyproject.toml",
            "desktop/requirements-playwright.txt",
            "research/requirements.txt",
            "research/requirements-ci.txt",
            "tools/requirements-mypy.txt",
            "tools/requirements-ruff.txt",
        ]
        for manifest_path in python_manifests:
            self.assertTrue(
                ctms.is_dependabot_lockfile_path(manifest_path),
                f"Expected Python manifest to be allowed: {manifest_path}",
            )

        exemption = ctms.parse_exemption(
            pr_body="Bumps cryptography in /research.",
            pr_labels=["dependencies", "python", "threat-model-exempt"],
            pr_author="dependabot[bot]",
            changed_files=python_manifests,
        )
        self.assertTrue(exemption.requested)
        self.assertTrue(exemption.valid, exemption.error)
        self.assertIn("Dependabot lockfile/manifest bump", exemption.reason)

        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "dependabot_python_event.json"
            payload = {
                "pull_request": {
                    "body": "Bumps playwright in /desktop.",
                    "labels": [
                        {"name": "dependencies"},
                        {"name": "python"},
                        {"name": "threat-model-exempt"},
                    ],
                    "user": {"login": "dependabot[bot]"},
                }
            }
            event_file.write_text(json.dumps(payload), encoding="utf-8")
            code, out, _ = _run_cli(
                [
                    "--changed-files",
                    "desktop/src-tauri/Cargo.lock",
                    *python_manifests,
                    "--github-event-path",
                    str(event_file),
                ]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("Dependabot lockfile/manifest bump", out)

    def test_negative_control_dependabot_arbitrary_txt_fails_closed(self) -> None:
        arbitrary_txt_paths = [
            "notes.txt",
            "desktop/notes.txt",
            "packaging/notes.txt",
            "research/requirements-custom.txt",
            "tools/requirements.txt.bak",
        ]
        for bad_path in arbitrary_txt_paths:
            self.assertFalse(
                ctms.is_dependabot_lockfile_path(bad_path),
                f"Arbitrary text file must not be treated as a manifest: {bad_path}",
            )

        code, out, _ = _run_cli(
            [
                "--changed-files",
                "packaging/notes.txt",
                "--pr-author",
                "dependabot[bot]",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Rebased body without reason line.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no non-empty reason", out)

        code_mixed, out_mixed, _ = _run_cli(
            [
                "--changed-files",
                "desktop/src-tauri/Cargo.lock",
                "research/requirements-custom.txt",
                "--pr-author",
                "dependabot[bot]",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Rebased body without reason line.",
            ]
        )
        self.assertEqual(code_mixed, 1, out_mixed)
        self.assertIn("no non-empty reason", out_mixed)

    def test_dependabot_core_cargo_lockfile_bump_passes_with_exempt_label(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "dependabot_core_cargo_event.json"
            payload = {
                "pull_request": {
                    "body": "Bumps serde in /core.",
                    "labels": [
                        {"name": "dependencies"},
                        {"name": "threat-model-exempt"},
                    ],
                    "user": {"login": "dependabot[bot]"},
                }
            }
            event_file.write_text(json.dumps(payload), encoding="utf-8")
            code, out, _ = _run_cli(
                [
                    "--changed-files",
                    "core/Cargo.toml",
                    "core/Cargo.lock",
                    "core/pai_core_ext/Cargo.toml",
                    "--github-event-path",
                    str(event_file),
                ]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("Dependabot lockfile/manifest bump", out)

    def test_negative_control_dependabot_core_cargo_without_label_fails_closed(
        self,
    ) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "core/Cargo.toml",
                "core/Cargo.lock",
                "--pr-author",
                "dependabot[bot]",
                "--pr-body",
                "Bumps serde in /core.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("Missing required threat-model document update", out)

    def test_negative_control_dependabot_core_cargo_mixed_with_rust_code_fails_closed(
        self,
    ) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "core/Cargo.lock",
                "core/src/conformance.rs",
                "--pr-author",
                "dependabot[bot]",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Rebased body without reason line.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no non-empty reason", out)

    def test_negative_control_human_core_cargo_label_without_reason_fails_closed(
        self,
    ) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "core/Cargo.toml",
                "core/Cargo.lock",
                "--pr-author",
                "alice",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Updating core dependencies without reason.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no non-empty reason", out)

    def test_negative_control_dependabot_without_label_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "desktop/src-tauri/Cargo.lock",
                "--pr-author",
                "dependabot[bot]",
                "--pr-body",
                "Bumps tauri from 2.x to 2.y.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("Missing required threat-model document update", out)

    def test_negative_control_dependabot_mixed_code_file_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "desktop/src-tauri/Cargo.lock",
                "desktop/bridge_server.py",
                "--pr-author",
                "dependabot[bot]",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Rebased body without reason line.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no non-empty reason", out)

    def test_negative_control_dependabot_config_json_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "desktop/src-tauri/tauri.conf.json",
                "--pr-author",
                "dependabot[bot]",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Rebased body without reason line.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no non-empty reason", out)

    def test_negative_control_human_lockfile_label_without_reason_fails_closed(
        self,
    ) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "desktop/src-tauri/Cargo.lock",
                "--pr-author",
                "alice",
                "--pr-labels",
                "threat-model-exempt",
                "--pr-body",
                "Regular PR description without a reason line.",
            ]
        )
        self.assertEqual(code, 1, out)
        self.assertIn("no non-empty reason", out)

    def test_push_event_dependabot_lockfile_exemption_uses_pr_author_env(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "push_event.json"
            event_file.write_text(
                json.dumps({"ref": "refs/heads/master"}), encoding="utf-8"
            )
            stdout_buf = io.StringIO()
            saved = {k: os.environ.pop(k) for k in _CI_ENV_VARS if k in os.environ}
            try:
                os.environ["GITHUB_EVENT_PATH"] = str(event_file)
                os.environ["PR_LABELS"] = "threat-model-exempt"
                os.environ["PR_AUTHOR"] = "dependabot[bot]"
                with redirect_stdout(stdout_buf):
                    code = ctms.main(
                        ["--changed-files", "desktop/openui_bundle/package-lock.json"]
                    )
            finally:
                for k in _CI_ENV_VARS:
                    os.environ.pop(k, None)
                os.environ.update(saved)
            self.assertEqual(code, 0, stdout_buf.getvalue())
            self.assertIn("Dependabot lockfile/manifest bump", stdout_buf.getvalue())

    def test_negative_control_push_event_lockfile_requires_dependabot_pr_author(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "push_event.json"
            event_file.write_text(
                json.dumps({"ref": "refs/heads/master"}), encoding="utf-8"
            )
            for label, author_val in (
                ("missing_author", None),
                ("empty_author", ""),
                ("non_dependabot_author", "alice"),
            ):
                with self.subTest(case=label):
                    stdout_buf = io.StringIO()
                    saved = {
                        k: os.environ.pop(k) for k in _CI_ENV_VARS if k in os.environ
                    }
                    try:
                        os.environ["GITHUB_EVENT_PATH"] = str(event_file)
                        os.environ["PR_LABELS"] = "threat-model-exempt"
                        if author_val is not None:
                            os.environ["PR_AUTHOR"] = author_val
                        with redirect_stdout(stdout_buf):
                            code = ctms.main(
                                [
                                    "--changed-files",
                                    "desktop/openui_bundle/package-lock.json",
                                ]
                            )
                    finally:
                        for k in _CI_ENV_VARS:
                            os.environ.pop(k, None)
                        os.environ.update(saved)
                    self.assertEqual(code, 1, stdout_buf.getvalue())
                    self.assertIn("no non-empty reason", stdout_buf.getvalue())

    def test_negative_control_placeholder_exemption_fails_closed(self) -> None:
        code, out, _ = _run_cli(
            [
                "--changed-files",
                "research/sandbox_win32.py",
                "--pr-body",
                "Threat-Model-Exempt: <reason>",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("placeholder", out)

    def test_push_event_empty_pr_body_falls_back_to_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "push_event.json"
            event_file.write_text(
                json.dumps({"ref": "refs/heads/master"}), encoding="utf-8"
            )
            stdout_buf = io.StringIO()
            saved = {k: os.environ.pop(k) for k in _CI_ENV_VARS if k in os.environ}
            try:
                os.environ["GITHUB_EVENT_PATH"] = str(event_file)
                os.environ["PR_BODY"] = (
                    "Threat-Model-Exempt: Release version metadata bump only."
                )
                with redirect_stdout(stdout_buf):
                    code = ctms.main(["--changed-files", "desktop/ui/index.html"])
            finally:
                for k in _CI_ENV_VARS:
                    os.environ.pop(k, None)
                os.environ.update(saved)
            self.assertEqual(code, 0, stdout_buf.getvalue())
            self.assertIn("Release version metadata bump only.", stdout_buf.getvalue())

    def test_ambient_github_event_env_does_not_leak_into_cli_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            event_file = Path(tmpdir) / "ambient_event.json"
            summary_file = Path(tmpdir) / "ambient_summary.md"
            payload = {
                "pull_request": {
                    "body": "Threat-Model-Exempt: Ambient runner PR body should not leak.",
                    "labels": [{"name": "threat-model-exempt"}],
                }
            }
            event_file.write_text(json.dumps(payload), encoding="utf-8")
            prev_event = os.environ.get("GITHUB_EVENT_PATH")
            prev_summary = os.environ.get("GITHUB_STEP_SUMMARY")
            os.environ["GITHUB_EVENT_PATH"] = str(event_file)
            os.environ["GITHUB_STEP_SUMMARY"] = str(summary_file)
            try:
                code, out, _ = _run_cli(["--changed-files", *COMMIT_21507CD_FILES])
            finally:
                if prev_event is None:
                    os.environ.pop("GITHUB_EVENT_PATH", None)
                else:
                    os.environ["GITHUB_EVENT_PATH"] = prev_event
                if prev_summary is None:
                    os.environ.pop("GITHUB_STEP_SUMMARY", None)
                else:
                    os.environ["GITHUB_STEP_SUMMARY"] = prev_summary
            self.assertEqual(code, 1, out)
            for doc in ctms.REQUIRED_THREAT_DOCS:
                self.assertIn(doc, out)
            self.assertFalse(summary_file.exists())


class TestGitDiffAndHeaderSync(unittest.TestCase):
    def _init_temp_repo(self, tmpdir: str) -> Path:
        repo = Path(tmpdir)
        self._git(repo, ["init", "-b", "main"])
        self._git(repo, ["config", "user.email", "ci@example.com"])
        self._git(repo, ["config", "user.name", "CI Test"])

        (repo / "research").mkdir(parents=True, exist_ok=True)
        (repo / "desktop" / "ui").mkdir(parents=True, exist_ok=True)
        (repo / "docs").mkdir(parents=True, exist_ok=True)

        (repo / "research" / "openui_tools.py").write_text(
            "TOOLS = []\n", encoding="utf-8"
        )
        (repo / "desktop" / "ui" / "style.css").write_text(
            "body { color: #111; }\n", encoding="utf-8"
        )
        self._write_threat_docs(
            repo, "2026-12-01", "2026-12-01", "2026-12-01", "Baseline row."
        )

        self._git(repo, ["add", "."])
        self._git(repo, ["commit", "-m", "initial baseline"])
        return repo

    def _write_threat_docs(
        self,
        repo: Path,
        diagram_date: str,
        stride_date: str,
        threat_date: str,
        body_note: str,
    ) -> None:
        (repo / "docs" / "TRUST_BOUNDARY_DIAGRAM.md").write_text(
            f"# Trust Boundary Diagram & Inventory\n\n> **Living Security Architecture Document (synced {diagram_date})**\n\n{body_note}\n",
            encoding="utf-8",
        )
        (repo / "docs" / "STRIDE_THREAT_MODEL.md").write_text(
            f"# STRIDE Threat Model\n\n> **Living Security Analysis (synced {stride_date})**\n\n{body_note}\n",
            encoding="utf-8",
        )
        (repo / "docs" / "THREAT_MODEL.md").write_text(
            f"# Threat Model (v0.5 — HUGUR AI Sync, updated {threat_date})\n\n{body_note}\n",
            encoding="utf-8",
        )

    @staticmethod
    def _git(repo: Path, args: list[str]) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def test_substantive_updates_with_matching_sync_dates_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = self._init_temp_repo(tmpdir)
            self._git(repo, ["checkout", "-b", "feat-tool"])
            (repo / "research" / "openui_tools.py").write_text(
                "TOOLS = ['hugur_diag']\n", encoding="utf-8"
            )
            self._write_threat_docs(
                repo,
                "2026-12-12",
                "2026-12-12",
                "2026-12-12",
                "Added hugur_diag boundary note.",
            )
            self._git(repo, ["add", "."])
            self._git(repo, ["commit", "-m", "add tool and sync docs"])

            code, out, _ = _run_cli(
                ["--repo-root", str(repo), "--base", "main", "--head", "HEAD"]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("2026-12-12", out)

    def test_negative_control_mismatched_header_sync_dates_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = self._init_temp_repo(tmpdir)
            self._git(repo, ["checkout", "-b", "feat-stale-date"])
            (repo / "research" / "openui_tools.py").write_text(
                "TOOLS = ['hugur_diag']\n", encoding="utf-8"
            )
            self._write_threat_docs(
                repo,
                "2026-12-12",
                "2026-12-12",
                "2026-12-03",
                "Added hugur_diag boundary note.",
            )
            self._git(repo, ["add", "."])
            self._git(repo, ["commit", "-m", "stale threat model header date"])

            code, out, _ = _run_cli(
                ["--repo-root", str(repo), "--base", "main", "--head", "HEAD"]
            )
            self.assertEqual(code, 1)
            self.assertIn("Mismatched threat-model header sync dates", out)
            self.assertIn("docs/THREAT_MODEL.md=2026-12-03", out)

    def test_negative_control_whitespace_only_doc_diff_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = self._init_temp_repo(tmpdir)
            self._git(repo, ["checkout", "-b", "feat-whitespace"])
            (repo / "research" / "openui_tools.py").write_text(
                "TOOLS = ['hugur_diag']\n", encoding="utf-8"
            )
            # Substantive edits to two docs, whitespace-only edit to THREAT_MODEL.md
            (repo / "docs" / "TRUST_BOUNDARY_DIAGRAM.md").write_text(
                "# Trust Boundary Diagram & Inventory\n\n> **Living Security Architecture Document (synced 2026-12-01)**\n\nUpdated row.\n",
                encoding="utf-8",
            )
            (repo / "docs" / "STRIDE_THREAT_MODEL.md").write_text(
                "# STRIDE Threat Model\n\n> **Living Security Analysis (synced 2026-12-01)**\n\nUpdated row.\n",
                encoding="utf-8",
            )
            (repo / "docs" / "THREAT_MODEL.md").write_text(
                "# Threat Model (v0.5 — HUGUR AI Sync, updated 2026-12-01)\n\nBaseline row.   \n\n",
                encoding="utf-8",
            )
            self._git(repo, ["add", "."])
            self._git(repo, ["commit", "-m", "whitespace only in THREAT_MODEL"])

            code, out, _ = _run_cli(
                ["--repo-root", str(repo), "--base", "main", "--head", "HEAD"]
            )
            self.assertEqual(code, 1)
            self.assertIn("only whitespace changes", out)
            self.assertIn("docs/THREAT_MODEL.md", out)

    def test_negative_control_missing_base_ref_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = self._init_temp_repo(tmpdir)
            code, _, err = _run_cli(
                [
                    "--repo-root",
                    str(repo),
                    "--base",
                    "nonexistent-ref",
                    "--head",
                    "HEAD",
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("failed closed", err)

    def test_css_only_git_commit_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = self._init_temp_repo(tmpdir)
            self._git(repo, ["checkout", "-b", "feat-css"])
            (repo / "desktop" / "ui" / "style.css").write_text(
                "body { color: #222; outline: 2px solid #09f; }\n", encoding="utf-8"
            )
            self._git(repo, ["add", "."])
            self._git(repo, ["commit", "-m", "css focus tweak"])

            code, out, _ = _run_cli(
                ["--repo-root", str(repo), "--base", "main", "--head", "HEAD"]
            )
            self.assertEqual(code, 0, out)
            self.assertIn("No boundary-triggering paths modified", out)


if __name__ == "__main__":
    unittest.main()
