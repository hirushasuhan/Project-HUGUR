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
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401
TOOLS_DIR = Path(__file__).resolve().parent.parent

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

    def test_parser_symbols_reexported_from_check_trust_root(self) -> None:
        from tools import check_trust_root

        for symbol in (
            "CodeownersRule",
            "normalize_repo_path",
            "compile_codeowners_pattern",
            "parse_codeowners",
            "resolve_owners",
        ):
            with self.subTest(symbol=symbol):
                self.assertIs(
                    getattr(parity, symbol),
                    getattr(check_trust_root, symbol),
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
        self.assertGreaterEqual(report.core_total, 105)
        self.assertEqual(report.reverse_trigger_covered, report.reverse_trigger_total)
        self.assertGreaterEqual(report.reverse_trigger_total, 88)
        self.assertEqual(report.uncovered_core_by_trigger, {})
        self.assertEqual(report.trigger_covered, report.trigger_total)
        self.assertGreaterEqual(report.trigger_total, 170)

        # Confirm _CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6 has no duplicate paths
        # (including desktop/ui/csp_sanitizer.js).
        raw_domain_paths = [
            path
            for _, domain_paths in parity._CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6
            for path in domain_paths
        ]
        self.assertEqual(
            len(raw_domain_paths),
            len(set(raw_domain_paths)),
            "Duplicate entries found in _CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6",
        )
        self.assertEqual(raw_domain_paths.count("desktop/ui/csp_sanitizer.js"), 1)
        self.assertEqual(report.dead_rules, [])
        self.assertEqual(report.uncovered_governance, [])
        self.assertEqual(report.unprotected_workflow_gates, {})
        self.assertGreaterEqual(report.workflow_gates_total, 14)
        self.assertEqual(report.workflow_gates_protected, report.workflow_gates_total)
        self.assertEqual(
            report.pre_commit_trust_root_total,
            len(parity.check_trust_root.PROTECTED_TRUST_ROOT_FILES),
        )
        self.assertEqual(
            report.pre_commit_trust_root_matched,
            report.pre_commit_trust_root_total,
        )
        self.assertEqual(report.unmatched_pre_commit_trust_root, [])
        self.assertEqual(report.unprotected_trust_root_imports, {})
        self.assertEqual(report.unowned_transitive_imports, {})
        self.assertEqual(report.ast_parse_errors, [])
        self.assertGreaterEqual(report.trust_root_imports_total, 8)
        self.assertEqual(
            report.trust_root_imports_protected, report.trust_root_imports_total
        )
        self.assertGreaterEqual(report.core_imports_total, 50)
        self.assertEqual(report.core_imports_owned, report.core_imports_total)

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
        for security_module in (
            "research/ephemeral_policy.py",
            "desktop/ui/csp_sanitizer.js",
            "packaging/build_launcher.py",
            "desktop/attachment_vault.py",
            "desktop/linux_portal.py",
            "desktop/platform_ops.py",
            "research/safe_xml.py",
            "research/linux_binary_resolver.py",
            "research/mcp_stdio_server.py",
            "research/local_rag.py",
            "research/model_hub.py",
            "research/pai_setup.py",
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "desktop/asset_manifest.py",
        ):
            with self.subTest(security_module=security_module):
                self.assertIn(security_module, parity._DOMAINS_1_TO_6_FILES)
                self.assertEqual(
                    parity.resolve_owners(rules, security_module),
                    ("@hirushasuhan",),
                )

        for registered_module in (
            "desktop/workspace_guard.py",
            "desktop/attachment_vault.py",
            "desktop/linux_portal.py",
            "desktop/platform_ops.py",
            "desktop/asset_manifest.py",
            "research/mcp_stdio_server.py",
            "research/model_hub.py",
            "research/local_rag.py",
            "research/atomic_io.py",
            "research/hash_utils.py",
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
        ):
            with self.subTest(registered_module=registered_module):
                self.assertIn(registered_module, parity._DOMAINS_1_TO_6_FILES)
                self.assertEqual(
                    parity.resolve_owners(rules, registered_module),
                    ("@hirushasuhan",),
                )
                self.assertTrue(
                    parity.check_threat_model_sync.match_trigger_categories(
                        registered_module
                    ),
                    f"{registered_module} must be registered in TRIGGER_RULES",
                )

        for ci_governance_file in (
            ".pre-commit-config.yaml",
            "eslint.config.mjs",
            "tools/mypy_baseline.json",
            "tools/requirements-ruff.txt",
            "tools/requirements-mypy.txt",
            "research/requirements-ci.txt",
            "desktop/requirements-playwright.txt",
            "tools/stylelint/package.json",
            "tools/stylelint/package-lock.json",
            "tools/axe/package.json",
            "tools/axe/package-lock.json",
            "tools/eslint/package.json",
            "tools/eslint/package-lock.json",
        ):
            with self.subTest(ci_governance_file=ci_governance_file):
                self.assertEqual(
                    parity.resolve_owners(rules, ci_governance_file),
                    ("@hirushasuhan",),
                )
                self.assertIn(
                    ci_governance_file, check_trust_root.PROTECTED_TRUST_ROOT_FILES
                )
                self.assertIn(
                    ci_governance_file, check_trust_root.REQUIRED_CODEOWNERS_PATHS
                )

        for release_file in (
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "desktop/asset_manifest.py",
        ):
            with self.subTest(release_file=release_file):
                self.assertIn(release_file, parity.REQUIRED_GOVERNANCE_PATHS)

        for gate_script in (
            "tools/detect_desktop_ci_changes.py",
            "tools/check_ruleset_drift.py",
            "tools/apply_ruleset.py",
            "tools/check_subprocess_win32.py",
            "tools/check_import_boundaries.py",
            "tools/check_mypy_ratchet.py",
            "tools/mypy_baseline.json",
            "tools/check_release_version.py",
            "tools/playwright_test_helper.py",
            "tools/windows_parity_run.py",
            "eslint.config.mjs",
        ):
            with self.subTest(gate_script=gate_script):
                self.assertEqual(
                    parity.resolve_owners(rules, gate_script),
                    ("@hirushasuhan",),
                )

        # Confirm desktop-ci.yml ESLint invocation extracts eslint.config.mjs.
        desktop_wf_text = (
            REPO_ROOT / ".github" / "workflows" / "desktop-ci.yml"
        ).read_text(encoding="utf-8")
        desktop_refs = parity.extract_workflow_gate_references(desktop_wf_text)
        self.assertIn("eslint.config.mjs", desktop_refs)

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
            "tools/check_import_boundaries.py",
            "tools/check_mypy_ratchet.py",
            "tools/mypy_baseline.json",
            "tools/check_release_version.py",
            "desktop/scripts/validate_tauri_config.py",
            "pyproject.toml",
            ".stylelintrc.json",
            "eslint.config.mjs",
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
                "      - run: ./tools/eslint/node_modules/.bin/eslint desktop/ui",
                "      - run: python -m unittest tools/tests/test_unlisted_unit_suite.py -v",
                "      - run: node tests/ui/test_unlisted_js_suite.js",
            ]
        )
        # Positive control: lint configs are protected, unit tests and paths: entries are exempt.
        report_pass = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={"lint-and-test.yml": synthetic_workflow},
        )
        self.assertTrue(report_pass.passed, report_pass.errors)
        self.assertEqual(report_pass.workflow_gates_total, 3)
        self.assertEqual(report_pass.workflow_gates_protected, 3)
        self.assertEqual(report_pass.unprotected_workflow_gates, {})

        # Negative control: omitting pyproject.toml, .stylelintrc.json, and eslint.config.mjs fails closed.
        reduced_protected = tuple(
            p
            for p in parity.check_trust_root.PROTECTED_TRUST_ROOT_FILES
            if p not in ("pyproject.toml", ".stylelintrc.json", "eslint.config.mjs")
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
        self.assertIn("eslint.config.mjs", report_fail.unprotected_workflow_gates)

    def test_eslint_config_flag_and_live_desktop_ci_negative_control(self) -> None:
        custom_workflow = "\n".join(
            [
                "name: Custom ESLint",
                "on: [pull_request]",
                "jobs:",
                "  lint:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - run: ./tools/eslint/node_modules/.bin/eslint --config custom/eslint.config.mjs desktop/ui",
            ]
        )
        self.assertIn(
            "custom/eslint.config.mjs",
            parity.extract_workflow_gate_references(custom_workflow),
        )
        report_custom = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={"custom-eslint.yml": custom_workflow},
        )
        self.assertFalse(report_custom.passed)
        self.assertIn(
            "custom/eslint.config.mjs", report_custom.unprotected_workflow_gates
        )

        # Negative control against live workflows: removing eslint.config.mjs from
        # PROTECTED_TRUST_ROOT_FILES fails check_codeowners_parity.py.
        reduced_protected = tuple(
            p
            for p in parity.check_trust_root.PROTECTED_TRUST_ROOT_FILES
            if p != "eslint.config.mjs"
        )
        report_live_fail = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            protected_trust_root_files=reduced_protected,
        )
        self.assertFalse(
            report_live_fail.passed,
            "Removing eslint.config.mjs from PROTECTED_TRUST_ROOT_FILES must fail parity",
        )
        self.assertIn("eslint.config.mjs", report_live_fail.unprotected_workflow_gates)
        self.assertIn(
            "desktop-ci.yml",
            report_live_fail.unprotected_workflow_gates["eslint.config.mjs"],
        )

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

    def test_removing_three_security_modules_ownership_fails_closed(self) -> None:
        cases = (
            (
                "research/ephemeral_policy.py",
                "/research/ephemeral_policy.py ",
                "Tauri desktop shell and bridge server",
            ),
            (
                "desktop/ui/csp_sanitizer.js",
                "/desktop/ui/csp_sanitizer.js ",
                "Tauri desktop shell and bridge server",
            ),
            (
                "packaging/build_launcher.py",
                "/packaging/ ",
                "Ed25519 verification and updater",
            ),
        )
        for module_path, rule_prefix, expected_domain in cases:
            with self.subTest(module_path=module_path):
                mutated = "\n".join(
                    line
                    for line in self.codeowners_text.splitlines()
                    if not line.strip().startswith(rule_prefix)
                )
                report = parity.evaluate_parity(mutated, self.tracked_files)
                self.assertFalse(
                    report.passed,
                    f"Removing ownership for {module_path} must fail closed",
                )
                self.assertIn(expected_domain, report.uncovered_core)
                self.assertIn(module_path, report.uncovered_core[expected_domain])

    def test_removing_any_protected_release_file_from_codeowners_fails_closed(
        self,
    ) -> None:
        release_files = (
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "desktop/asset_manifest.py",
        )
        for release_file in release_files:
            with self.subTest(release_file=release_file):
                mutated = "\n".join(
                    line
                    for line in self.codeowners_text.splitlines()
                    if not line.strip().startswith(f"/{release_file} ")
                )
                self.assertNotEqual(mutated, self.codeowners_text)
                report = parity.evaluate_parity(mutated, self.tracked_files)
                self.assertFalse(
                    report.passed,
                    f"Removing {release_file} from CODEOWNERS must fail closed",
                )
                self.assertIn("Ed25519 verification and updater", report.uncovered_core)
                self.assertIn(
                    release_file,
                    report.uncovered_core["Ed25519 verification and updater"],
                )
                self.assertIn(release_file, report.uncovered_trigger)
                self.assertIn(release_file, report.uncovered_governance)

    def test_dropping_protected_release_file_from_pre_commit_fails_closed(
        self,
    ) -> None:
        pre_commit_text = (REPO_ROOT / ".pre-commit-config.yaml").read_text(
            encoding="utf-8"
        )
        cases = (
            ("tools/finalize_signed_release.py", "|finalize_signed_release"),
            ("tools/sign_exact_manifest.py", "|sign_exact_manifest"),
            ("tools/publish_release.py", "|publish_release"),
            ("tools/make_catalog_input.py", "|make_catalog_input"),
            ("desktop/asset_manifest.py", "asset_manifest|"),
        )
        for release_file, token in cases:
            with self.subTest(release_file=release_file):
                mutated_pre_commit = pre_commit_text.replace(token, "", 1)
                self.assertNotEqual(mutated_pre_commit, pre_commit_text)
                report = parity.evaluate_parity(
                    self.codeowners_text,
                    self.tracked_files,
                    pre_commit_text=mutated_pre_commit,
                )
                self.assertFalse(
                    report.passed,
                    f"Dropping {release_file} from .pre-commit-config.yaml must fail closed",
                )
                self.assertEqual(
                    report.unmatched_pre_commit_trust_root,
                    [release_file],
                )

    def test_pre_commit_trust_root_unmatched_entry_fails_closed(self) -> None:
        pre_commit_text = (REPO_ROOT / ".pre-commit-config.yaml").read_text(
            encoding="utf-8"
        )

        # Negative control 1: future PROTECTED_TRUST_ROOT_FILES entry missing from
        # `.pre-commit-config.yaml` fails closed.
        extended_protected = (
            *parity.check_trust_root.PROTECTED_TRUST_ROOT_FILES,
            "tools/check_new_unmatched_gate.py",
        )
        report_extra = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            protected_trust_root_files=extended_protected,
            pre_commit_text=pre_commit_text,
        )
        self.assertFalse(
            report_extra.passed,
            "Unmatched PROTECTED_TRUST_ROOT_FILES entry must fail closed",
        )
        self.assertIn(
            "tools/check_new_unmatched_gate.py",
            report_extra.unmatched_pre_commit_trust_root,
        )

        # Negative control 2: dropping an entry from `.pre-commit-config.yaml` fails closed.
        mutated_pre_commit = pre_commit_text.replace("|ed25519_ref\\.py", "")
        self.assertNotEqual(mutated_pre_commit, pre_commit_text)
        report_dropped = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            pre_commit_text=mutated_pre_commit,
        )
        self.assertFalse(
            report_dropped.passed,
            "Dropping research/ed25519_ref.py from .pre-commit-config.yaml must fail closed",
        )
        self.assertEqual(
            report_dropped.unmatched_pre_commit_trust_root,
            ["research/ed25519_ref.py"],
        )

        # Negative control 3: missing check-trust-root hook fails closed.
        report_missing = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            pre_commit_text="repos: []\n",
        )
        self.assertFalse(
            report_missing.passed,
            "Missing check-trust-root hook in .pre-commit-config.yaml must fail closed",
        )
        self.assertTrue(
            any("check-trust-root" in err for err in report_missing.errors),
            report_missing.errors,
        )

    def test_adding_uncovered_trigger_rules_file_fails_closed(self) -> None:
        # Simulate a new file matched by TRIGGER_RULES under a glob-matched
        # security-boundary directory (`/desktop/ui/modules/client/`) without CODEOWNERS coverage.
        mutated_codeowners = "\n".join(
            line
            for line in self.codeowners_text.splitlines()
            if not line.strip().startswith("/desktop/ui/modules/client/ ")
        )
        tracked_with_new = [
            *self.tracked_files,
            "desktop/ui/modules/client/new_client.js",
        ]
        report = parity.evaluate_parity(mutated_codeowners, tracked_with_new)
        self.assertFalse(
            report.passed,
            "Uncovered TRIGGER_RULES tracked file must fail closed",
        )
        self.assertIn(
            "desktop/ui/modules/client/new_client.js", report.uncovered_trigger
        )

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
            self.codeowners_text
            + "\n/desktop/src-tauri/nonexistent_capabilities_dir/ @hirushasuhan\n"
        )
        report = parity.evaluate_parity(mutated, self.tracked_files)
        self.assertFalse(
            report.passed,
            "Nonexistent CODEOWNERS path must fail closed as a dead rule",
        )
        dead_patterns = [pat for _, pat in report.dead_rules]
        self.assertIn("/desktop/src-tauri/nonexistent_capabilities_dir/", dead_patterns)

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

    def test_reverse_parity_uncovered_core_domain_file_fails_closed(self) -> None:
        synthetic_path = "research/synthetic_uncovered_boundary.py"
        mutated_codeowners = (
            self.codeowners_text + f"\n/{synthetic_path} @hirushasuhan\n"
        )
        tracked_with_synthetic = [*self.tracked_files, synthetic_path]
        extended_domains_1_to_6 = (
            *parity._CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6,
            ("Synthetic boundary domain", (synthetic_path,)),
        )
        report = parity.evaluate_parity(
            mutated_codeowners,
            tracked_with_synthetic,
            core_domains_1_to_6=extended_domains_1_to_6,
        )
        self.assertFalse(
            report.passed,
            "Tracked file in _CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6 absent from TRIGGER_RULES must fail closed",
        )
        self.assertIn("Synthetic boundary domain", report.uncovered_core_by_trigger)
        self.assertEqual(
            report.uncovered_core_by_trigger["Synthetic boundary domain"],
            [synthetic_path],
        )
        self.assertEqual(
            report.reverse_trigger_covered, report.reverse_trigger_total - 1
        )
        self.assertTrue(
            any(
                "TRIGGER_RULES" in err and synthetic_path in err
                for err in report.errors
            ),
            report.errors,
        )

    def test_removing_newly_registered_security_modules_ownership_fails_closed(
        self,
    ) -> None:
        cases = (
            ("desktop/attachment_vault.py", "Tauri desktop shell and bridge server"),
            ("desktop/linux_portal.py", "Tauri desktop shell and bridge server"),
            ("desktop/platform_ops.py", "Tauri desktop shell and bridge server"),
            ("research/safe_xml.py", "Air-gap isolation"),
            ("research/linux_binary_resolver.py", "GGUF KV-cache memory sizing"),
            ("research/mcp_stdio_server.py", "Win32 and Linux sandboxing"),
            ("research/local_rag.py", "Air-gap isolation"),
            ("research/model_hub.py", "GGUF KV-cache memory sizing"),
            ("research/pai_setup.py", "Ed25519 verification and updater"),
        )
        for module_path, expected_domain in cases:
            with self.subTest(module_path=module_path):
                mutated = "\n".join(
                    line
                    for line in self.codeowners_text.splitlines()
                    if not line.strip().startswith(f"/{module_path} ")
                )
                report = parity.evaluate_parity(mutated, self.tracked_files)
                self.assertFalse(
                    report.passed,
                    f"Removing CODEOWNERS rule for {module_path} must fail closed",
                )
                self.assertIn(expected_domain, report.uncovered_core)
                self.assertIn(module_path, report.uncovered_core[expected_domain])
                self.assertIn(module_path, report.uncovered_trigger)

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

    def test_unregistered_workflow_pip_requirements_and_npm_prefix_lockfiles_fail_closed(
        self,
    ) -> None:
        synthetic_workflow = "\n".join(
            [
                "name: Synthetic Lockfile CI",
                "on: [pull_request]",
                "jobs:",
                "  deps:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - name: Install unregistered pip reqs",
                "        run: |",
                "          pip install --require-hashes -r tools/requirements-unowned.txt",
                "      - name: Install relative pip reqs with working-directory",
                "        working-directory: research",
                "        run: pip install --require-hashes -r requirements-unowned-ci.txt",
                "      - name: Install unregistered npm prefix tool",
                "        run: npm ci --prefix tools/unowned-linter",
            ]
        )
        report = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            workflow_contents={"synthetic-lockfiles.yml": synthetic_workflow},
        )
        self.assertFalse(
            report.passed,
            "Unregistered pip install -r and npm ci --prefix lockfiles must fail closed",
        )
        for expected in (
            "tools/requirements-unowned.txt",
            "research/requirements-unowned-ci.txt",
            "tools/unowned-linter/package.json",
            "tools/unowned-linter/package-lock.json",
        ):
            with self.subTest(lockfile=expected):
                self.assertIn(expected, report.unprotected_workflow_gates)
                self.assertEqual(
                    report.unprotected_workflow_gates[expected],
                    ["synthetic-lockfiles.yml"],
                )

    def test_unowned_transitive_import_in_trust_root_module_fails_closed(self) -> None:
        tracked_with_helper = [*self.tracked_files, "research/unowned_helper.py"]
        for import_style, snippet in (
            (
                "package-relative",
                "from .unowned_helper import verify_helper\n",
            ),
            (
                "sibling-top-level",
                "from unowned_helper import verify_helper\n",
            ),
        ):
            with self.subTest(import_style=import_style):
                report = parity.evaluate_parity(
                    self.codeowners_text,
                    tracked_with_helper,
                    python_sources={
                        "research/updater.py": snippet,
                        "research/unowned_helper.py": "def verify_helper():\n    return True\n",
                    },
                )
                self.assertFalse(
                    report.passed,
                    f"Adding unowned {import_style} import to research/updater.py must fail closed",
                )
                self.assertIn(
                    "research/unowned_helper.py",
                    report.unprotected_trust_root_imports,
                )
                self.assertIn(
                    "research/updater.py",
                    report.unprotected_trust_root_imports["research/unowned_helper.py"],
                )
                self.assertIn(
                    "research/unowned_helper.py",
                    report.unowned_transitive_imports,
                )

    def test_unowned_transitive_import_in_core_boundary_module_fails_closed(
        self,
    ) -> None:
        tracked_with_helper = [*self.tracked_files, "desktop/unowned_vault_helper.py"]
        report = parity.evaluate_parity(
            self.codeowners_text,
            tracked_with_helper,
            python_sources={
                "desktop/attachment_vault.py": "from .unowned_vault_helper import helper\n",
                "desktop/unowned_vault_helper.py": "def helper():\n    return 1\n",
            },
        )
        self.assertFalse(
            report.passed,
            "Unowned local import in core security-boundary module must fail closed",
        )
        self.assertIn(
            "desktop/unowned_vault_helper.py",
            report.unowned_transitive_imports,
        )
        self.assertIn(
            "desktop/attachment_vault.py",
            report.unowned_transitive_imports["desktop/unowned_vault_helper.py"],
        )

    def test_ast_parse_error_in_protected_closure_fails_closed(self) -> None:
        report = parity.evaluate_parity(
            self.codeowners_text,
            self.tracked_files,
            python_sources={
                "research/updater.py": "def broken(:\n    pass\n",
            },
        )
        self.assertFalse(
            report.passed,
            "AST SyntaxError in protected Python module must fail closed",
        )
        self.assertTrue(
            any("research/updater.py" in err for err in report.ast_parse_errors),
            report.ast_parse_errors,
        )

    def test_removing_pre_commit_config_from_codeowners_fails_closed(self) -> None:
        mutated = "\n".join(
            line
            for line in self.codeowners_text.splitlines()
            if not line.strip().startswith("/.pre-commit-config.yaml ")
        )
        report = parity.evaluate_parity(mutated, self.tracked_files)
        self.assertFalse(
            report.passed,
            "Removing .pre-commit-config.yaml from CODEOWNERS must fail closed",
        )
        self.assertIn(".pre-commit-config.yaml", report.uncovered_governance)


class TestAstTrustRootProtectedPathsLoader(unittest.TestCase):
    def test_ast_loader_matches_live_check_trust_root_constants(self) -> None:
        from tools import check_trust_root

        head_protected, head_required = parity.load_head_trust_root_paths(REPO_ROOT)
        self.assertEqual(
            head_protected,
            parity._dedupe_paths(check_trust_root.PROTECTED_TRUST_ROOT_FILES),
        )
        self.assertEqual(
            head_required,
            parity._dedupe_paths(check_trust_root.REQUIRED_CODEOWNERS_PATHS),
        )
        # Confirm module-level string constant CODEOWNERS_REL_PATH resolved cleanly.
        self.assertIn(".github/CODEOWNERS", head_protected)

    def test_ast_loader_resolves_module_level_string_constants(self) -> None:
        source = "\n".join(
            [
                'CODEOWNERS_REL_PATH = ".github/CODEOWNERS"',
                'EXTRA_GATE: str = "tools/check_new_gate.py"',
                "REQUIRED_CODEOWNERS_PATHS: tuple[str, ...] = (",
                "    CODEOWNERS_REL_PATH,",
                "    EXTRA_GATE,",
                ")",
                "PROTECTED_TRUST_ROOT_FILES: tuple[str, ...] = (",
                '    "docs/CONSTITUTION.md",',
                "    CODEOWNERS_REL_PATH,",
                "    EXTRA_GATE,",
                ")",
            ]
        )
        protected, required = parity.parse_trust_root_protected_paths_ast(source)
        self.assertEqual(
            protected,
            ("docs/CONSTITUTION.md", ".github/CODEOWNERS", "tools/check_new_gate.py"),
        )
        self.assertEqual(
            required,
            (".github/CODEOWNERS", "tools/check_new_gate.py"),
        )

    def test_ast_loader_fails_closed_on_non_literal_or_tampered_ast(self) -> None:
        bad_cases = (
            (
                "function_call",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = (__import__("os").getcwd(),)',
                    ]
                ),
                "Call",
            ),
            (
                "attribute_access",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = (obj.attr,)",
                    ]
                ),
                "Attribute",
            ),
            (
                "comprehension",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = [p for p in ("a.py",)]',
                    ]
                ),
                "ListComp",
            ),
            (
                "unknown_name",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = (UNKNOWN_PATH_CONST,)",
                    ]
                ),
                "UNKNOWN_PATH_CONST",
            ),
            (
                "non_string_reassigned_name",
                "\n".join(
                    [
                        'CODEOWNERS_REL_PATH = ".github/CODEOWNERS"',
                        "CODEOWNERS_REL_PATH = compute_path()",
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = (CODEOWNERS_REL_PATH,)",
                    ]
                ),
                "CODEOWNERS_REL_PATH",
            ),
            (
                "non_string_then_string_reassigned_name",
                "\n".join(
                    [
                        "CODEOWNERS_REL_PATH = compute_path()",
                        'CODEOWNERS_REL_PATH = ".github/CODEOWNERS"',
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = (CODEOWNERS_REL_PATH,)",
                    ]
                ),
                "CODEOWNERS_REL_PATH",
            ),
            (
                "duplicate_string_constant_reassignment",
                "\n".join(
                    [
                        'CODEOWNERS_REL_PATH = ".github/CODEOWNERS"',
                        'CODEOWNERS_REL_PATH = "docs/CONSTITUTION.md"',
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = (CODEOWNERS_REL_PATH,)",
                    ]
                ),
                "CODEOWNERS_REL_PATH",
            ),
            (
                "nested_string_constant_mutation",
                "\n".join(
                    [
                        'CODEOWNERS_REL_PATH = ".github/CODEOWNERS"',
                        "if True:",
                        '    CODEOWNERS_REL_PATH = "docs/CONSTITUTION.md"',
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = (CODEOWNERS_REL_PATH,)",
                    ]
                ),
                "CODEOWNERS_REL_PATH",
            ),
            (
                "syntax_error",
                "PROTECTED_TRUST_ROOT_FILES = (\n",
                "AST",
            ),
            (
                "empty_tuple",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        "PROTECTED_TRUST_ROOT_FILES = ()",
                    ]
                ),
                "must not be empty",
            ),
            (
                "missing_constant",
                'PROTECTED_TRUST_ROOT_FILES = (".github/CODEOWNERS",)\n',
                "REQUIRED_CODEOWNERS_PATHS",
            ),
            (
                "duplicate_assignment",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = ("docs/CONSTITUTION.md",)',
                    ]
                ),
                "duplicate assignment",
            ),
            (
                "augmented_assignment",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES += ("docs/CONSTITUTION.md",)',
                    ]
                ),
                "augmented assignment",
            ),
            (
                "conditional_reassignment",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = (".github/CODEOWNERS",)',
                        "if True:",
                        '    PROTECTED_TRUST_ROOT_FILES = ("docs/CONSTITUTION.md",)',
                    ]
                ),
                "conditional or nested assignment",
            ),
            (
                "try_except_reassignment",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = (".github/CODEOWNERS",)',
                        "try:",
                        "    pass",
                        "except Exception:",
                        '    PROTECTED_TRUST_ROOT_FILES = ("docs/CONSTITUTION.md",)',
                    ]
                ),
                "conditional or nested assignment",
            ),
            (
                "match_case_reassignment",
                "\n".join(
                    [
                        'REQUIRED_CODEOWNERS_PATHS = (".github/CODEOWNERS",)',
                        'PROTECTED_TRUST_ROOT_FILES = (".github/CODEOWNERS",)',
                        "match 1:",
                        "    case _:",
                        '        PROTECTED_TRUST_ROOT_FILES = ("docs/CONSTITUTION.md",)',
                    ]
                ),
                "conditional or nested assignment",
            ),
        )
        for case_name, source, expected_fragment in bad_cases:
            with self.subTest(case=case_name):
                with self.assertRaises(ValueError) as ctx:
                    parity.parse_trust_root_protected_paths_ast(source)
                self.assertIn(expected_fragment, str(ctx.exception))

    def test_load_head_trust_root_paths_fails_closed_when_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hugur-missing-tr-") as tmp_dir:
            with self.assertRaises(RuntimeError) as ctx:
                parity.load_head_trust_root_paths(Path(tmp_dir))
            self.assertIn("not found", str(ctx.exception))

    def test_monotonic_superset_allows_additions_without_label(self) -> None:
        base_protected = ("docs/CONSTITUTION.md", "tools/check_trust_root.py")
        base_required = ("docs/CONSTITUTION.md", ".github/CODEOWNERS")
        head_protected = (*base_protected, "tools/check_new_gate.py")
        head_required = (*base_required, "tools/check_new_gate.py")

        validated_protected, validated_required = (
            parity.validate_monotonic_trust_root_paths(
                head_protected,
                head_required,
                base_protected_files=base_protected,
                base_required_codeowners_paths=base_required,
                pr_labels=(),
            )
        )
        self.assertEqual(validated_protected, head_protected)
        self.assertEqual(validated_required, head_required)

    def test_monotonic_superset_rejects_removals_without_trust_root_approved(
        self,
    ) -> None:
        base_protected = (
            "docs/CONSTITUTION.md",
            "tools/check_trust_root.py",
            "tools/check_pins.py",
        )
        base_required = (
            "docs/CONSTITUTION.md",
            ".github/CODEOWNERS",
            "tools/check_release_version.py",
        )
        with self.assertRaises(ValueError) as ctx:
            parity.validate_monotonic_trust_root_paths(
                ("docs/CONSTITUTION.md", "tools/check_trust_root.py"),
                ("docs/CONSTITUTION.md", ".github/CODEOWNERS"),
                base_protected_files=base_protected,
                base_required_codeowners_paths=base_required,
                pr_labels=("ci-hardening",),
            )
        err = str(ctx.exception)
        self.assertIn("trust-root-approved", err)
        self.assertIn("tools/check_pins.py", err)
        self.assertIn("tools/check_release_version.py", err)

    def test_monotonic_superset_allows_removals_with_trust_root_approved(self) -> None:
        base_protected = (
            "docs/CONSTITUTION.md",
            "tools/check_trust_root.py",
            "tools/check_pins.py",
        )
        base_required = (
            "docs/CONSTITUTION.md",
            ".github/CODEOWNERS",
            "tools/check_release_version.py",
        )
        head_protected = ("docs/CONSTITUTION.md", "tools/check_trust_root.py")
        head_required = ("docs/CONSTITUTION.md", ".github/CODEOWNERS")

        validated_protected, validated_required = (
            parity.validate_monotonic_trust_root_paths(
                head_protected,
                head_required,
                base_protected_files=base_protected,
                base_required_codeowners_paths=base_required,
                pr_labels=("trust-root-approved",),
            )
        )
        self.assertEqual(validated_protected, head_protected)
        self.assertEqual(validated_required, head_required)


if __name__ == "__main__":
    unittest.main()
