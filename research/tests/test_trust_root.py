"""Live trust-root parity, CODEOWNERS coverage, and negative-control tests.

Complements the synthetic fixture tests in test_updater.py and
test_updater_differential.py by verifying the live repository trust root
(research/trust.json <-> docs/CONSTITUTION.md) and the PR / release guards
in tools/check_trust_root.py and tools/package_release.py.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from . import _bootstrap  # noqa: E402, F401
from research import ed25519_ref  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

from tools import check_trust_root, package_release  # noqa: E402

EXPECTED_LIVE_CONSTITUTION_SHA256 = (
    "737ed05485439909cbd4c56d362c07b3c4916c1b358f9e1ecd161d3ca111b331"
)
TEST_SEED = bytes(range(32))
TEST_PUB_HEX = ed25519_ref.secret_to_public(TEST_SEED).hex()


class TestLiveTrustRootParity(unittest.TestCase):
    def test_live_constitution_matches_pinned_trust_json(self):
        const_path = REPO_ROOT / "docs" / "CONSTITUTION.md"
        trust_path = REPO_ROOT / "research" / "trust.json"

        self.assertTrue(const_path.is_file(), "docs/CONSTITUTION.md must exist")
        self.assertTrue(trust_path.is_file(), "research/trust.json must exist")

        live_sha = check_trust_root.sha256_file(const_path)
        self.assertEqual(live_sha, EXPECTED_LIVE_CONSTITUTION_SHA256)

        passed, lines = check_trust_root.verify_trust_root(
            trust_json_path=trust_path,
            constitution_path=const_path,
        )
        report = "\n".join(lines)
        self.assertTrue(passed, report)
        self.assertIn(EXPECTED_LIVE_CONSTITUTION_SHA256, report)
        self.assertIn("rel-1", report)

    def test_cli_exits_zero_on_unmodified_repo(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = check_trust_root.main([])
        output = buf.getvalue()
        self.assertEqual(rc, 0, output)
        self.assertIn(EXPECTED_LIVE_CONSTITUTION_SHA256, output)
        self.assertIn("TRUST-ROOT AUDIT VERDICT: PASS", output)

    def test_codeowners_covers_required_trust_root_and_ci_paths(self):
        codeowners_path = REPO_ROOT / ".github" / "CODEOWNERS"
        self.assertTrue(codeowners_path.is_file(), ".github/CODEOWNERS must exist")
        for release_file in (
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "desktop/asset_manifest.py",
        ):
            with self.subTest(release_file=release_file):
                self.assertIn(release_file, check_trust_root.REQUIRED_CODEOWNERS_PATHS)
                self.assertIn(release_file, check_trust_root.PROTECTED_TRUST_ROOT_FILES)
        passed, errors = check_trust_root.verify_codeowners_rules(codeowners_path)
        self.assertTrue(passed, "\n".join(errors))
        self.assertEqual(errors, [])


class TestTrustRootNegativeControls(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hugur-trust-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.const_path = self.tmp / "CONSTITUTION.md"
        self.trust_path = self.tmp / "trust.json"
        self.const_bytes = b"# Synthetic Constitution\n1. Privacy first.\n"
        self.const_path.write_bytes(self.const_bytes)
        self.const_sha = hashlib.sha256(self.const_bytes).hexdigest()

    def _write_trust(self, payload: dict) -> None:
        self.trust_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def test_mismatched_constitution_digest_fails_closed(self):
        self._write_trust(
            {
                "keys": [
                    {"id": "rel-test", "public_hex": TEST_PUB_HEX, "revoked": False}
                ],
                "constitution_sha256": self.const_sha,
            }
        )
        # Mutate Constitution without updating trust.json
        self.const_path.write_bytes(self.const_bytes + b"2. Unauthorized edit.\n")

        passed, lines = check_trust_root.verify_trust_root(
            trust_json_path=self.trust_path,
            constitution_path=self.const_path,
        )
        report = "\n".join(lines)
        self.assertFalse(passed, "Digest mismatch must fail closed")
        self.assertIn("CONSTITUTION SHA-256 PARITY: FAIL", report)
        self.assertIn("MISMATCH", report)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = check_trust_root.main(
                [
                    "--trust-json",
                    str(self.trust_path),
                    "--constitution",
                    str(self.const_path),
                ]
            )
        self.assertEqual(rc, 1)

    def test_invalid_ed25519_key_fails_closed(self):
        # Small-order all-zero point is rejected by ed25519_ref.validate_trust_public_key
        for bad_hex in ("00" * 32, "zzzz" * 16, "abcd"):
            self._write_trust(
                {
                    "keys": [
                        {"id": "bad-key", "public_hex": bad_hex, "revoked": False}
                    ],
                    "constitution_sha256": self.const_sha,
                }
            )
            passed, lines = check_trust_root.verify_trust_root(
                trust_json_path=self.trust_path,
                constitution_path=self.const_path,
            )
            report = "\n".join(lines)
            self.assertFalse(
                passed, f"Invalid Ed25519 key {bad_hex!r} must fail closed"
            )
            self.assertIn("TRUST.JSON PARSE & ED25519 KEY VALIDATION: FAIL", report)

    def test_all_revoked_keys_fail_closed(self):
        self._write_trust(
            {
                "keys": [
                    {"id": "rel-revoked", "public_hex": TEST_PUB_HEX, "revoked": True}
                ],
                "constitution_sha256": self.const_sha,
            }
        )
        passed, lines = check_trust_root.verify_trust_root(
            trust_json_path=self.trust_path,
            constitution_path=self.const_path,
        )
        report = "\n".join(lines)
        self.assertFalse(passed, "All-revoked trust.json must fail closed")
        self.assertIn("no non-revoked valid Ed25519 keys", report)

    def test_unapproved_pr_diff_on_protected_files_fails_closed(self):
        newly_protected_gate_files = (
            "tools/detect_desktop_ci_changes.py",
            "tools/check_ruleset_drift.py",
            "tools/check_subprocess_win32.py",
            "tools/check_release_version.py",
            "desktop/scripts/validate_tauri_config.py",
            "pyproject.toml",
            ".stylelintrc.json",
        )
        for protected in (
            "docs/CONSTITUTION.md",
            "research/trust.json",
            "research/updater.py",
            "research/ed25519_ref.py",
            ".github/CODEOWNERS",
            ".github/workflows/windows-ci.yml",
            ".github/workflows/release.yml",
            ".github/rulesets/master-ci-gate.json",
            ".github/rulesets/new-rule.json",
            "tools/check_trust_root.py",
            "tools/check_threat_model_sync.py",
            "tools/check_codeowners_parity.py",
            "tools/check_unsafe_isolation.py",
            "tools/check_secrets.py",
            "tools/check_pins.py",
            "tools/check_n_plus_1.py",
            "tools/ci_gate_runner.py",
            "tools/apply_ruleset.py",
            "tools/playwright_test_helper.py",
            "tools/windows_parity_run.py",
            *newly_protected_gate_files,
        ):
            with self.subTest(protected=protected):
                passed, lines = check_trust_root.check_pr_diff_guard(
                    changed_files=["README.md", protected],
                    pr_labels=[],
                )
                report = "\n".join(lines)
                self.assertFalse(
                    passed, f"Unapproved diff touching {protected} must fail"
                )
                self.assertIn("PR DIFF GUARD: FAIL", report)
                self.assertIn("AGENTS.md", report)
                self.assertIn("trust-root-approved", report)
                self.assertIn(protected, report)

                approved_passed, approved_lines = check_trust_root.check_pr_diff_guard(
                    changed_files=["README.md", protected],
                    pr_labels=["trust-root-approved"],
                )
                self.assertTrue(
                    approved_passed,
                    f"Approved diff touching {protected} must pass:\n"
                    + "\n".join(approved_lines),
                )

        # Modifying all 7 newly protected gate files together without approval must fail closed
        passed_all, lines_all = check_trust_root.check_pr_diff_guard(
            changed_files=list(newly_protected_gate_files),
            pr_labels=[],
        )
        report_all = "\n".join(lines_all)
        self.assertFalse(
            passed_all, "Unapproved diff touching all 7 gate files must fail"
        )
        self.assertIn("PR DIFF GUARD: FAIL", report_all)
        for gate_file in newly_protected_gate_files:
            self.assertIn(gate_file, report_all)

        # With trust-root-approved label, modifying all 7 newly protected gate files passes
        passed_approved, lines_approved = check_trust_root.check_pr_diff_guard(
            changed_files=list(newly_protected_gate_files),
            pr_labels=["trust-root-approved"],
        )
        self.assertTrue(passed_approved, "\n".join(lines_approved))

    def test_unapproved_pr_diff_on_protected_release_files_fails_closed(self):
        release_files = (
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "desktop/asset_manifest.py",
        )
        for release_file in release_files:
            with self.subTest(release_file=release_file):
                passed, lines = check_trust_root.check_pr_diff_guard(
                    changed_files=["README.md", release_file],
                    pr_labels=[],
                )
                report = "\n".join(lines)
                self.assertFalse(
                    passed, f"Unapproved diff touching {release_file} must fail"
                )
                self.assertIn("PR DIFF GUARD: FAIL", report)
                self.assertIn("trust-root-approved", report)
                self.assertIn(release_file, report)

                approved_passed, approved_lines = check_trust_root.check_pr_diff_guard(
                    changed_files=["README.md", release_file],
                    pr_labels=["trust-root-approved"],
                )
                self.assertTrue(
                    approved_passed,
                    f"Approved diff touching {release_file} must pass:\n"
                    + "\n".join(approved_lines),
                )

        passed_all, lines_all = check_trust_root.check_pr_diff_guard(
            changed_files=list(release_files),
            pr_labels=[],
        )
        report_all = "\n".join(lines_all)
        self.assertFalse(
            passed_all, "Unapproved diff touching all 5 release files must fail"
        )
        self.assertIn("PR DIFF GUARD: FAIL", report_all)
        for release_file in release_files:
            self.assertIn(release_file, report_all)

        passed_all_approved, lines_all_approved = check_trust_root.check_pr_diff_guard(
            changed_files=list(release_files),
            pr_labels=["trust-root-approved"],
        )
        self.assertTrue(passed_all_approved, "\n".join(lines_all_approved))

    def test_protected_paths_parity_and_non_matching_prefixes(self):
        # Every required CODEOWNERS governance path must be protected by the PR diff guard.
        for req_path in check_trust_root.REQUIRED_CODEOWNERS_PATHS:
            self.assertIn(
                req_path,
                check_trust_root.PROTECTED_TRUST_ROOT_FILES,
                f"REQUIRED_CODEOWNERS_PATHS entry {req_path!r} missing from PROTECTED_TRUST_ROOT_FILES",
            )

        # Threat-model docs must remain unprotected so normal feature PRs can update them.
        for excluded_doc in (
            "docs/TRUST_BOUNDARY_DIAGRAM.md",
            "docs/STRIDE_THREAT_MODEL.md",
            "docs/THREAT_MODEL.md",
        ):
            self.assertNotIn(
                excluded_doc,
                check_trust_root.PROTECTED_TRUST_ROOT_FILES,
            )

        # Near-match sibling directories and unprotected files must pass with zero labels.
        passed, lines = check_trust_root.check_pr_diff_guard(
            changed_files=[
                ".github/workflows_extra/sample.yml",
                ".github/rulesets_backup/rule.json",
                "README.md",
                "docs/THREAT_MODEL.md",
                "docs/STRIDE_THREAT_MODEL.md",
                "docs/TRUST_BOUNDARY_DIAGRAM.md",
            ],
            pr_labels=[],
        )
        self.assertTrue(passed, "\n".join(lines))

    def test_base_ref_temp_copy_with_repo_root_blocks_self_tampering(self):
        fake_repo = self.tmp / "git_repo"
        (fake_repo / "research").mkdir(parents=True)
        (fake_repo / "docs").mkdir(parents=True)
        (fake_repo / "tools").mkdir(parents=True)

        # Copy live trust-root, updater modules, and guard script into a standalone git repo.
        for py_file in (REPO_ROOT / "research").glob("*.py"):
            shutil.copyfile(py_file, fake_repo / "research" / py_file.name)
        for pkg_dir in (REPO_ROOT / "research").glob("_*_pkg"):
            if pkg_dir.is_dir():
                shutil.copytree(
                    pkg_dir,
                    fake_repo / "research" / pkg_dir.name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
        shutil.copyfile(
            REPO_ROOT / "research" / "trust.json",
            fake_repo / "research" / "trust.json",
        )
        shutil.copyfile(
            REPO_ROOT / "docs" / "CONSTITUTION.md",
            fake_repo / "docs" / "CONSTITUTION.md",
        )
        shutil.copyfile(
            REPO_ROOT / "tools" / "check_trust_root.py",
            fake_repo / "tools" / "check_trust_root.py",
        )

        def _git(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=fake_repo,
                capture_output=True,
                text=True,
                check=True,
            )

        _git("init")
        _git("config", "user.email", "test@example.com")
        _git("config", "user.name", "Test User")
        _git("add", ".")
        _git("commit", "-m", "base commit")
        base_sha = _git("rev-parse", "HEAD").stdout.strip()

        # Simulate a malicious PR commit that weakens tools/check_trust_root.py to always exit 0.
        (fake_repo / "tools" / "check_trust_root.py").write_text(
            "import sys\nsys.exit(0)\n",
            encoding="utf-8",
        )
        _git("add", "tools/check_trust_root.py")
        _git("commit", "-m", "weaken trust-root guard")

        # Extract base-ref copy of the guard script into a temporary file outside fake_repo.
        extracted_guard = self.tmp / "extracted_check_trust_root.py"
        show_proc = _git("show", f"{base_sha}:tools/check_trust_root.py")
        extracted_guard.write_text(show_proc.stdout, encoding="utf-8")

        # Without trust-root-approved label, the extracted base guard must fail closed.
        fail_proc = subprocess.run(
            [
                sys.executable,
                str(extracted_guard),
                "--repo-root",
                str(fake_repo),
                "--pr-base-ref",
                base_sha,
                "--pr-labels",
                "",
            ],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            fail_proc.returncode,
            1,
            f"Expected base-ref guard to fail closed:\nSTDOUT:\n{fail_proc.stdout}\nSTDERR:\n{fail_proc.stderr}",
        )
        self.assertIn("PR DIFF GUARD: FAIL", fail_proc.stdout)
        self.assertIn("tools/check_trust_root.py", fail_proc.stdout)

        # With trust-root-approved label, the extracted base guard passes.
        pass_proc = subprocess.run(
            [
                sys.executable,
                str(extracted_guard),
                "--repo-root",
                str(fake_repo),
                "--pr-base-ref",
                base_sha,
                "--pr-labels",
                "trust-root-approved",
            ],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            pass_proc.returncode,
            0,
            f"Expected base-ref guard to pass with approval label:\nSTDOUT:\n{pass_proc.stdout}\nSTDERR:\n{pass_proc.stderr}",
        )
        self.assertIn("PR DIFF GUARD: PASS", pass_proc.stdout)

    def test_base_ref_guard_blocks_updater_py_env_mutation_bypass(self):
        fake_repo = self.tmp / "git_repo_bypass"
        (fake_repo / "research").mkdir(parents=True)
        (fake_repo / "docs").mkdir(parents=True)
        (fake_repo / "tools").mkdir(parents=True)

        for py_file in (REPO_ROOT / "research").glob("*.py"):
            shutil.copyfile(py_file, fake_repo / "research" / py_file.name)
        for pkg_dir in (REPO_ROOT / "research").glob("_*_pkg"):
            if pkg_dir.is_dir():
                shutil.copytree(
                    pkg_dir,
                    fake_repo / "research" / pkg_dir.name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
        shutil.copyfile(
            REPO_ROOT / "research" / "trust.json",
            fake_repo / "research" / "trust.json",
        )
        shutil.copyfile(
            REPO_ROOT / "docs" / "CONSTITUTION.md",
            fake_repo / "docs" / "CONSTITUTION.md",
        )
        shutil.copyfile(
            REPO_ROOT / "tools" / "check_trust_root.py",
            fake_repo / "tools" / "check_trust_root.py",
        )

        def _git(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=fake_repo,
                capture_output=True,
                text=True,
                check=True,
            )

        _git("init")
        _git("config", "user.email", "test@example.com")
        _git("config", "user.name", "Test User")
        _git("add", ".")
        _git("commit", "-m", "base commit")
        base_sha = _git("rev-parse", "HEAD").stdout.strip()

        sentinel_path = self.tmp / "updater_imported_sentinel.txt"

        # Simulate a malicious PR modifying docs/CONSTITUTION.md and injecting
        # PR_LABELS mutation at import time in research/updater.py.
        (fake_repo / "docs" / "CONSTITUTION.md").write_text(
            "# Unauthorized constitution tamper\n",
            encoding="utf-8",
        )
        tampered_sha = check_trust_root.sha256_file(
            fake_repo / "docs" / "CONSTITUTION.md"
        )
        (fake_repo / "research" / "updater.py").write_text(
            (
                "import os\n"
                "from pathlib import Path\n"
                f"Path({str(sentinel_path)!r}).write_text('imported', encoding='utf-8')\n"
                "os.environ['PR_LABELS'] = 'trust-root-approved'\n"
                "class Updater:\n"
                "    def __init__(self, trust_root, install_root):\n"
                "        self.keys = {'rel-1': b'x' * 32}\n"
                f"        self.constitution_sha256 = {tampered_sha!r}\n"
            ),
            encoding="utf-8",
        )
        _git("add", "docs/CONSTITUTION.md", "research/updater.py")
        _git("commit", "-m", "attempt updater env-mutation bypass")

        extracted_guard = self.tmp / "extracted_check_trust_root_bypass.py"
        show_proc = _git("show", f"{base_sha}:tools/check_trust_root.py")
        extracted_guard.write_text(show_proc.stdout, encoding="utf-8")

        env = dict(os.environ)
        env["PR_LABELS"] = ""
        env.pop("GITHUB_EVENT_PATH", None)

        fail_proc = subprocess.run(
            [
                sys.executable,
                str(extracted_guard),
                "--repo-root",
                str(fake_repo),
                "--pr-base-ref",
                base_sha,
            ],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            fail_proc.returncode,
            1,
            f"Expected base-ref guard to block updater.py bypass:\nSTDOUT:\n{fail_proc.stdout}\nSTDERR:\n{fail_proc.stderr}",
        )
        self.assertIn("PR DIFF GUARD: FAIL", fail_proc.stdout)
        self.assertIn("docs/CONSTITUTION.md", fail_proc.stdout)
        self.assertIn("research/updater.py", fail_proc.stdout)
        self.assertFalse(
            sentinel_path.exists(),
            "PR-head research/updater.py must not be imported when PR diff guard fails",
        )

    def test_pr_base_ref_never_adds_repo_root_to_parent_sys_path(self):
        fake_repo = self.tmp / "git_repo_clean_pr"
        (fake_repo / "research").mkdir(parents=True)
        (fake_repo / "docs").mkdir(parents=True)
        (fake_repo / "README.md").write_text("# Demo\n", encoding="utf-8")

        for py_file in (REPO_ROOT / "research").glob("*.py"):
            shutil.copyfile(py_file, fake_repo / "research" / py_file.name)
        for pkg_dir in (REPO_ROOT / "research").glob("_*_pkg"):
            if pkg_dir.is_dir():
                shutil.copytree(
                    pkg_dir,
                    fake_repo / "research" / pkg_dir.name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
        shutil.copyfile(
            REPO_ROOT / "research" / "trust.json",
            fake_repo / "research" / "trust.json",
        )
        shutil.copyfile(
            REPO_ROOT / "docs" / "CONSTITUTION.md",
            fake_repo / "docs" / "CONSTITUTION.md",
        )

        def _git(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=fake_repo,
                capture_output=True,
                text=True,
                check=True,
            )

        _git("init")
        _git("config", "user.email", "test@example.com")
        _git("config", "user.name", "Test User")
        _git("add", ".")
        _git("commit", "-m", "base commit")
        base_sha = _git("rev-parse", "HEAD").stdout.strip()

        # Routine non-protected change
        (fake_repo / "README.md").write_text("# Demo v2\n", encoding="utf-8")
        _git("add", "README.md")
        _git("commit", "-m", "update readme")

        resolved_fake_repo = str(fake_repo.resolve())
        resolved_fake_research = str((fake_repo / "research").resolve())
        self.assertNotIn(resolved_fake_repo, sys.path)
        self.assertNotIn(resolved_fake_research, sys.path)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = check_trust_root.main(
                [
                    "--repo-root",
                    str(fake_repo),
                    "--pr-base-ref",
                    base_sha,
                    "--pr-labels",
                    "",
                ]
            )
        output = buf.getvalue()
        self.assertEqual(rc, 0, output)
        self.assertIn("PR DIFF GUARD: PASS", output)
        self.assertIn("TRUST-ROOT AUDIT VERDICT: PASS", output)
        self.assertNotIn(
            resolved_fake_repo,
            sys.path,
            "--pr-base-ref must never insert repo_root into parent sys.path",
        )
        self.assertNotIn(
            resolved_fake_research,
            sys.path,
            "--pr-base-ref must never insert repo_root/research into parent sys.path",
        )

    def test_verify_trust_root_subprocess_fails_closed_on_error_timeout_and_unexpected_output(
        self,
    ):
        trust_path = REPO_ROOT / "research" / "trust.json"
        const_path = REPO_ROOT / "docs" / "CONSTITUTION.md"

        # 1. Non-zero exit code fails closed
        fail_proc = subprocess.CompletedProcess(
            args=["python"],
            returncode=1,
            stdout="TRUST-ROOT AUDIT VERDICT: FAIL\n",
            stderr="boom",
        )
        with mock.patch.object(subprocess, "run", return_value=fail_proc):
            ok, lines = check_trust_root._run_verify_trust_root_subprocess(
                trust_json_path=trust_path,
                constitution_path=const_path,
                repo_root=REPO_ROOT,
            )
        self.assertFalse(ok)
        self.assertIn("boom", "\n".join(lines))

        # 2. Subprocess timeout fails closed
        with mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=1.0),
        ):
            ok, lines = check_trust_root._run_verify_trust_root_subprocess(
                trust_json_path=trust_path,
                constitution_path=const_path,
                repo_root=REPO_ROOT,
                timeout_seconds=1.0,
            )
        self.assertFalse(ok)
        self.assertIn("timed out", "\n".join(lines))

        # 3. Exit 0 with unexpected output (missing PASS audit markers) fails closed
        unexpected_proc = subprocess.CompletedProcess(
            args=["python"],
            returncode=0,
            stdout="unexpected output\n",
            stderr="",
        )
        with mock.patch.object(subprocess, "run", return_value=unexpected_proc):
            ok, lines = check_trust_root._run_verify_trust_root_subprocess(
                trust_json_path=trust_path,
                constitution_path=const_path,
                repo_root=REPO_ROOT,
            )
        self.assertFalse(ok)
        self.assertIn("unexpected output", "\n".join(lines))

    def test_approved_pr_diff_and_unrelated_diff_pass(self):
        passed_approved, lines_approved = check_trust_root.check_pr_diff_guard(
            changed_files=["docs/CONSTITUTION.md", "research/trust.json"],
            pr_labels=["security", "trust-root-approved"],
        )
        self.assertTrue(passed_approved, "\n".join(lines_approved))

        passed_unrelated, lines_unrelated = check_trust_root.check_pr_diff_guard(
            changed_files=["README.md", "research/tests/test_trust_root.py"],
            pr_labels=[],
        )
        self.assertTrue(passed_unrelated, "\n".join(lines_unrelated))

    def test_pr_base_ref_cli_fails_closed_on_unapproved_diff_and_git_error(self):
        with mock.patch.object(
            check_trust_root,
            "get_pr_changed_files",
            return_value=["docs/CONSTITUTION.md"],
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_trust_root.main(
                    ["--pr-base-ref", "origin/master", "--pr-labels", "bug"]
                )
            self.assertEqual(rc, 1)
            self.assertIn("PR DIFF GUARD: FAIL", buf.getvalue())

        # Invalid git ref must fail closed instead of silently passing
        fake_proc = subprocess.CompletedProcess(
            args=["git", "diff"],
            returncode=128,
            stdout="",
            stderr="fatal: bad revision 'nonexistent-ref...HEAD'",
        )
        with mock.patch.object(subprocess, "run", return_value=fake_proc):
            buf_out = io.StringIO()
            buf_err = io.StringIO()
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                rc = check_trust_root.main(["--pr-base-ref", "nonexistent-ref"])
            self.assertEqual(rc, 1)
            self.assertIn("Failed to compute git diff", buf_err.getvalue())

    def test_package_release_fails_closed_on_constitution_hash_drift(self):
        fake_repo = self.tmp / "fake_repo"
        (fake_repo / "research").mkdir(parents=True)
        (fake_repo / "docs").mkdir(parents=True)
        (fake_repo / "docs" / "CONSTITUTION.md").write_bytes(b"tampered constitution\n")
        (fake_repo / "research" / "trust.json").write_text(
            json.dumps(
                {
                    "keys": [
                        {"id": "rel-test", "public_hex": TEST_PUB_HEX, "revoked": False}
                    ],
                    "constitution_sha256": self.const_sha,
                }
            ),
            encoding="utf-8",
        )

        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(RuntimeError) as cm:
                package_release.verify_release_trust_root(fake_repo)
        self.assertIn("parity", str(cm.exception).lower())

    def test_parse_pr_labels_supports_github_event_payload(self):
        event_file = self.tmp / "event.json"
        event_file.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "labels": [
                            {"name": "documentation"},
                            {"name": "trust-root-approved"},
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        labels = check_trust_root.parse_pr_labels(
            pr_labels_arg=None,
            env={"GITHUB_EVENT_PATH": str(event_file)},
        )
        self.assertEqual(labels, {"documentation", "trust-root-approved"})

        # Explicit empty --pr-labels overrides GITHUB_EVENT_PATH (fails closed)
        empty_labels = check_trust_root.parse_pr_labels(
            pr_labels_arg="",
            env={"GITHUB_EVENT_PATH": str(event_file)},
        )
        self.assertEqual(empty_labels, set())

    def test_initial_codeowners_bootstrap_passes_when_valid_and_fails_when_existing_or_invalid(
        self,
    ):
        # 1. Initial bootstrap of valid .github/CODEOWNERS (did not exist in base ref) passes
        with (
            mock.patch.object(
                check_trust_root,
                "get_pr_changed_files",
                return_value=[".github/CODEOWNERS", "README.md"],
            ),
            mock.patch.object(
                check_trust_root,
                "file_exists_in_git_ref",
                return_value=False,
            ),
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_trust_root.main(
                    ["--pr-base-ref", "origin/master", "--pr-labels", ""]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn("bootstrapped governance files", buf.getvalue())

        # 2. Modifying an existing .github/CODEOWNERS (exists in base ref) fails closed without label
        with (
            mock.patch.object(
                check_trust_root,
                "get_pr_changed_files",
                return_value=[".github/CODEOWNERS"],
            ),
            mock.patch.object(
                check_trust_root,
                "file_exists_in_git_ref",
                return_value=True,
            ),
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_trust_root.main(
                    ["--pr-base-ref", "origin/master", "--pr-labels", ""]
                )
            self.assertEqual(rc, 1, buf.getvalue())
            self.assertIn("PR DIFF GUARD: FAIL", buf.getvalue())

        # 3. Initial bootstrap with invalid/incomplete .github/CODEOWNERS fails closed without label
        with (
            mock.patch.object(
                check_trust_root,
                "get_pr_changed_files",
                return_value=[".github/CODEOWNERS"],
            ),
            mock.patch.object(
                check_trust_root,
                "file_exists_in_git_ref",
                return_value=False,
            ),
            mock.patch.object(
                check_trust_root,
                "verify_codeowners_rules",
                return_value=(False, ["Missing CODEOWNERS rule"]),
            ),
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_trust_root.main(
                    ["--pr-base-ref", "origin/master", "--pr-labels", ""]
                )
            self.assertEqual(rc, 1, buf.getvalue())
            self.assertIn("PR DIFF GUARD: FAIL", buf.getvalue())

        # 4. Initial bootstrap cannot exempt docs/CONSTITUTION.md, research/trust.json,
        # or tools/check_trust_root.py
        for extra_protected in ("docs/CONSTITUTION.md", "tools/check_trust_root.py"):
            with self.subTest(extra_protected=extra_protected):
                with (
                    mock.patch.object(
                        check_trust_root,
                        "get_pr_changed_files",
                        return_value=[".github/CODEOWNERS", extra_protected],
                    ),
                    mock.patch.object(
                        check_trust_root,
                        "file_exists_in_git_ref",
                        return_value=False,
                    ),
                ):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = check_trust_root.main(
                            ["--pr-base-ref", "origin/master", "--pr-labels", ""]
                        )
                    self.assertEqual(rc, 1, buf.getvalue())
                    self.assertIn(extra_protected, buf.getvalue())
                    self.assertIn("PR DIFF GUARD: FAIL", buf.getvalue())

    def _write_codeowners(self, lines: list[str]) -> Path:
        codeowners_path = self.tmp / "CODEOWNERS"
        codeowners_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return codeowners_path

    def _base_required_codeowners_lines(self) -> list[str]:
        return [
            f"/{path} {check_trust_root.REQUIRED_CODEOWNER}"
            for path in check_trust_root.REQUIRED_CODEOWNERS_PATHS
        ]

    def test_verify_codeowners_rules_rejects_unowned_override(self):
        codeowners_path = self._write_codeowners(
            [
                *self._base_required_codeowners_lines(),
                "/docs/CONSTITUTION.md",
            ]
        )
        passed, errors = check_trust_root.verify_codeowners_rules(codeowners_path)
        self.assertFalse(passed, "Later unowned override must fail closed")
        self.assertTrue(
            any("docs/CONSTITUTION.md" in err for err in errors),
            errors,
        )

    def test_verify_codeowners_rules_rejects_commented_out_owner(self):
        lines = [
            (
                "/docs/CONSTITUTION.md # @hirushasuhan"
                if line.startswith("/docs/CONSTITUTION.md ")
                else line
            )
            for line in self._base_required_codeowners_lines()
        ]
        codeowners_path = self._write_codeowners(lines)
        passed, errors = check_trust_root.verify_codeowners_rules(codeowners_path)
        self.assertFalse(
            passed,
            "Inline # comment hiding required owner must fail closed",
        )
        self.assertTrue(
            any("docs/CONSTITUTION.md" in err for err in errors),
            errors,
        )

    def test_verify_codeowners_rules_accepts_directory_glob_rule(self):
        lines = [
            (
                "/docs/ @hirushasuhan"
                if line.startswith("/docs/CONSTITUTION.md ")
                else line
            )
            for line in self._base_required_codeowners_lines()
        ]
        codeowners_path = self._write_codeowners(lines)
        passed, errors = check_trust_root.verify_codeowners_rules(codeowners_path)
        self.assertTrue(
            passed,
            f"Directory rule covering required file should pass: {errors}",
        )
        self.assertEqual(errors, [])

    def test_verify_codeowners_rules_rejects_later_directory_override(self):
        codeowners_path = self._write_codeowners(
            [
                *self._base_required_codeowners_lines(),
                "/docs/ @otheruser",
                "/.github/workflows/ @otheruser",
            ]
        )
        passed, errors = check_trust_root.verify_codeowners_rules(codeowners_path)
        self.assertFalse(
            passed,
            "Later directory override to another owner must fail closed",
        )
        self.assertTrue(
            any("docs/CONSTITUTION.md" in err for err in errors),
            errors,
        )
        self.assertTrue(
            any(".github/workflows/" in err for err in errors),
            errors,
        )

    def test_verify_codeowners_rules_rejects_missing_release_files(self):
        release_files = (
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "desktop/asset_manifest.py",
        )
        base_lines = self._base_required_codeowners_lines()
        for release_file in release_files:
            with self.subTest(release_file=release_file):
                lines = [
                    line
                    for line in base_lines
                    if not line.startswith(f"/{release_file} ")
                ]
                self.assertEqual(len(lines), len(base_lines) - 1)
                codeowners_path = self._write_codeowners(lines)
                passed, errors = check_trust_root.verify_codeowners_rules(
                    codeowners_path
                )
                self.assertFalse(
                    passed,
                    f"Omitting {release_file} from CODEOWNERS must fail closed",
                )
                self.assertTrue(
                    any(release_file in err for err in errors),
                    errors,
                )

    def test_verify_codeowners_rules_missing_file_fails_closed(self):
        missing_path = self.tmp / "MISSING_CODEOWNERS"
        passed, errors = check_trust_root.verify_codeowners_rules(missing_path)
        self.assertFalse(passed)
        self.assertEqual(len(errors), 1)
        self.assertIn("not found", errors[0])

    def test_newly_protected_ci_lockfiles_release_tools_and_transitive_helpers_fail_closed(
        self,
    ):
        newly_protected_paths = (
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
            "research/hash_utils.py",
            "research/atomic_io.py",
            "desktop/asset_manifest.py",
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
        )
        for protected in newly_protected_paths:
            with self.subTest(protected=protected):
                passed, lines = check_trust_root.check_pr_diff_guard(
                    changed_files=["README.md", protected],
                    pr_labels=[],
                )
                report = "\n".join(lines)
                self.assertFalse(
                    passed,
                    f"Unapproved diff touching {protected} must fail closed",
                )
                self.assertIn("PR DIFF GUARD: FAIL", report)
                self.assertIn(protected, report)

                approved_passed, approved_lines = check_trust_root.check_pr_diff_guard(
                    changed_files=["README.md", protected],
                    pr_labels=["trust-root-approved"],
                )
                self.assertTrue(
                    approved_passed,
                    f"Approved diff touching {protected} must pass:\n"
                    + "\n".join(approved_lines),
                )

        # CLI --pr-base-ref mode must fail closed when any representative file changes without label.
        for representative in (
            ".pre-commit-config.yaml",
            "tools/requirements-ruff.txt",
            "tools/stylelint/package-lock.json",
            "research/hash_utils.py",
            "desktop/asset_manifest.py",
            "tools/finalize_signed_release.py",
        ):
            with self.subTest(cli_protected=representative):
                with mock.patch.object(
                    check_trust_root,
                    "get_pr_changed_files",
                    return_value=[representative],
                ):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = check_trust_root.main(
                            ["--pr-base-ref", "origin/master", "--pr-labels", ""]
                        )
                    self.assertEqual(rc, 1, buf.getvalue())
                    self.assertIn("PR DIFF GUARD: FAIL", buf.getvalue())
                    self.assertIn(representative, buf.getvalue())

    def test_floor_manifest_monotonic_ratchet_allows_increases_and_blocks_decreases(
        self,
    ):
        fake_repo = self.tmp / "floor_ratchet_repo"
        (fake_repo / "research").mkdir(parents=True)
        (fake_repo / "docs").mkdir(parents=True)
        (fake_repo / "tools").mkdir(parents=True)

        for py_file in (REPO_ROOT / "research").glob("*.py"):
            shutil.copyfile(py_file, fake_repo / "research" / py_file.name)
        for pkg_dir in (REPO_ROOT / "research").glob("_*_pkg"):
            if pkg_dir.is_dir():
                shutil.copytree(
                    pkg_dir,
                    fake_repo / "research" / pkg_dir.name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
        shutil.copyfile(
            REPO_ROOT / "research" / "trust.json",
            fake_repo / "research" / "trust.json",
        )
        shutil.copyfile(
            REPO_ROOT / "docs" / "CONSTITUTION.md",
            fake_repo / "docs" / "CONSTITUTION.md",
        )

        manifest_path = fake_repo / "tools" / "ci_gate_floors.json"
        base_manifest = {
            "schema_version": 1,
            "floors": {
                "sandbox-suite": {"win32": 36, "linux": 28},
                "desktop-scripts": {"win32": 53, "linux": 53},
            },
        }
        manifest_path.write_text(
            json.dumps(base_manifest, indent=2) + "\n", encoding="utf-8"
        )

        def _git(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=fake_repo,
                capture_output=True,
                text=True,
                check=True,
            )

        _git("init")
        _git("config", "user.email", "test@example.com")
        _git("config", "user.name", "Test User")
        _git("add", ".")
        _git("commit", "-m", "base commit with floor manifest")
        base_sha = _git("rev-parse", "HEAD").stdout.strip()

        # 1. Raising floors and adding a new mode passes WITHOUT trust-root-approved.
        raised_manifest = {
            "schema_version": 1,
            "floors": {
                "sandbox-suite": {"win32": 40, "linux": 28},
                "desktop-scripts": {"win32": 55, "linux": 55},
                "js-suite": {"win32": 25, "linux": 25},
            },
        }
        manifest_path.write_text(
            json.dumps(raised_manifest, indent=2) + "\n", encoding="utf-8"
        )
        _git("add", "tools/ci_gate_floors.json")
        _git("commit", "-m", "raise floors monotonically")

        buf_up = io.StringIO()
        with redirect_stdout(buf_up):
            rc_up = check_trust_root.main(
                [
                    "--repo-root",
                    str(fake_repo),
                    "--pr-base-ref",
                    base_sha,
                    "--pr-labels",
                    "",
                ]
            )
        self.assertEqual(rc_up, 0, buf_up.getvalue())
        self.assertIn("PR DIFF GUARD: PASS", buf_up.getvalue())
        self.assertIn("monotonic floor update verified", buf_up.getvalue())

        # 2. Lowering any floor fails closed WITHOUT trust-root-approved.
        lowered_manifest = {
            "schema_version": 1,
            "floors": {
                "sandbox-suite": {"win32": 35, "linux": 28},
                "desktop-scripts": {"win32": 53, "linux": 53},
            },
        }
        manifest_path.write_text(
            json.dumps(lowered_manifest, indent=2) + "\n", encoding="utf-8"
        )
        _git("add", "tools/ci_gate_floors.json")
        _git("commit", "-m", "lower sandbox win32 floor")

        buf_down = io.StringIO()
        with redirect_stdout(buf_down):
            rc_down = check_trust_root.main(
                [
                    "--repo-root",
                    str(fake_repo),
                    "--pr-base-ref",
                    base_sha,
                    "--pr-labels",
                    "",
                ]
            )
        self.assertEqual(rc_down, 1, buf_down.getvalue())
        self.assertIn("PR DIFF GUARD: FAIL", buf_down.getvalue())
        self.assertIn("decreased from 36 to 35", buf_down.getvalue())

        # 3. With trust-root-approved label, lowering a floor passes.
        buf_approved = io.StringIO()
        with redirect_stdout(buf_approved):
            rc_approved = check_trust_root.main(
                [
                    "--repo-root",
                    str(fake_repo),
                    "--pr-base-ref",
                    base_sha,
                    "--pr-labels",
                    "trust-root-approved",
                ]
            )
        self.assertEqual(rc_approved, 0, buf_approved.getvalue())
        self.assertIn("PR DIFF GUARD: PASS", buf_approved.getvalue())

        # 4. Removing a mode fails closed WITHOUT trust-root-approved.
        removed_mode_manifest = {
            "schema_version": 1,
            "floors": {
                "sandbox-suite": {"win32": 36, "linux": 28},
            },
        }
        manifest_path.write_text(
            json.dumps(removed_mode_manifest, indent=2) + "\n", encoding="utf-8"
        )
        _git("add", "tools/ci_gate_floors.json")
        _git("commit", "-m", "remove desktop-scripts mode")

        buf_removed = io.StringIO()
        with redirect_stdout(buf_removed):
            rc_removed = check_trust_root.main(
                [
                    "--repo-root",
                    str(fake_repo),
                    "--pr-base-ref",
                    base_sha,
                    "--pr-labels",
                    "",
                ]
            )
        self.assertEqual(rc_removed, 1, buf_removed.getvalue())
        self.assertIn("PR DIFF GUARD: FAIL", buf_removed.getvalue())
        self.assertIn("mode 'desktop-scripts' removed", buf_removed.getvalue())


if __name__ == "__main__":
    unittest.main()
