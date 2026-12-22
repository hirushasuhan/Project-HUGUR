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
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401
import ed25519_ref

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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
        for protected in (
            "docs/CONSTITUTION.md",
            "research/trust.json",
            ".github/CODEOWNERS",
            ".github/rulesets/master-ci-gate.json",
            "tools/check_threat_model_sync.py",
            "tools/check_codeowners_parity.py",
        ):
            passed, lines = check_trust_root.check_pr_diff_guard(
                changed_files=["README.md", protected],
                pr_labels=["enhancement"],
            )
            report = "\n".join(lines)
            self.assertFalse(passed, f"Unapproved diff touching {protected} must fail")
            self.assertIn("AGENTS.md", report)
            self.assertIn("trust-root-approved", report)
            self.assertIn(protected, report)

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
                return_value=[".github/CODEOWNERS", "tools/check_trust_root.py"],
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

        # 4. Initial bootstrap cannot exempt docs/CONSTITUTION.md or research/trust.json
        with (
            mock.patch.object(
                check_trust_root,
                "get_pr_changed_files",
                return_value=[".github/CODEOWNERS", "docs/CONSTITUTION.md"],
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
            self.assertIn("docs/CONSTITUTION.md", buf.getvalue())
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

    def test_verify_codeowners_rules_missing_file_fails_closed(self):
        missing_path = self.tmp / "MISSING_CODEOWNERS"
        passed, errors = check_trust_root.verify_codeowners_rules(missing_path)
        self.assertFalse(passed)
        self.assertEqual(len(errors), 1)
        self.assertIn("not found", errors[0])


if __name__ == "__main__":
    unittest.main()
