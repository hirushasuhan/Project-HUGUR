#!/usr/bin/env python3
"""Unit and negative-control tests for .github/scripts/ai_pr_bot.py."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_trust_root  # noqa: E402

BOT_SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "ai_pr_bot.py"
TRUST_ROOT_SCRIPT_PATH = REPO_ROOT / "tools" / "check_trust_root.py"


def _load_ai_pr_bot() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hugur_ai_pr_bot", BOT_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ai_pr_bot = _load_ai_pr_bot()


class TestCanonicalTrustRootParity(unittest.TestCase):
    def test_every_canonical_trust_root_entry_matches_bot_protection(self) -> None:
        hard_protected = ai_pr_bot.load_hard_protected_paths(TRUST_ROOT_SCRIPT_PATH)
        self.assertEqual(hard_protected, ai_pr_bot.HARD_PROTECTED_PATHS)

        for entry in check_trust_root.PROTECTED_TRUST_ROOT_FILES:
            with self.subTest(entry=entry):
                self.assertTrue(
                    ai_pr_bot.matches_any(entry, hard_protected),
                    f"Canonical entry {entry!r} did not match HARD_PROTECTED_PATHS",
                )
                if entry.endswith("/"):
                    child = f"{entry}nested/example.txt"
                    self.assertTrue(
                        ai_pr_bot.matches_any(child, hard_protected),
                        f"Child path {child!r} did not match directory entry {entry!r}",
                    )
                    sibling_dir = f"{entry.rstrip('/')}_other/example.txt"
                    if not entry.startswith(".github/"):
                        self.assertFalse(
                            ai_pr_bot.matches_any(sibling_dir, hard_protected),
                            f"Unrelated sibling {sibling_dir!r} unexpectedly matched",
                        )

        self.assertIn(".github/scripts/", check_trust_root.PROTECTED_TRUST_ROOT_FILES)
        self.assertIn(
            ".github/scripts/ai_pr_bot.py",
            check_trust_root.PROTECTED_TRUST_ROOT_FILES,
        )
        self.assertTrue(ai_pr_bot.matches_any("docs/CONSTITUTION.md", hard_protected))
        self.assertTrue(ai_pr_bot.matches_any("research/updater.py", hard_protected))
        self.assertTrue(ai_pr_bot.matches_any("pyproject.toml", hard_protected))
        self.assertTrue(
            ai_pr_bot.matches_any(".github/scripts/ai_pr_bot.py", hard_protected)
        )

    def test_supplementary_security_paths_are_preserved(self) -> None:
        hard_protected = ai_pr_bot.load_hard_protected_paths(TRUST_ROOT_SCRIPT_PATH)
        for extra in (
            "SECURITY.md",
            "core/src/ed25519.rs",
            "desktop/bridge/auth.py",
            "desktop/src-tauri/capabilities/default.json",
            "desktop/src-tauri/src/webview_permissions.rs",
        ):
            with self.subTest(extra=extra):
                self.assertTrue(ai_pr_bot.matches_any(extra, hard_protected))

    def test_trailing_slash_directory_normalization(self) -> None:
        sample = (
            'CODEOWNERS_REL_PATH = ".github/CODEOWNERS"\n'
            "PROTECTED_TRUST_ROOT_FILES: tuple[str, ...] = (\n"
            "    CODEOWNERS_REL_PATH,\n"
            '    ".github/workflows/",\n'
            '    ".github/rulesets/",\n'
            '    "docs/CONSTITUTION.md",\n'
            ")\n"
        )
        parsed = ai_pr_bot.parse_protected_trust_root_files_ast(sample)
        self.assertEqual(
            parsed,
            (
                ".github/CODEOWNERS",
                ".github/workflows/**",
                ".github/rulesets/**",
                "docs/CONSTITUTION.md",
            ),
        )


class TestFailClosedTrustRootLoading(unittest.TestCase):
    def test_missing_file_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.py"
            with self.assertRaises(FileNotFoundError):
                ai_pr_bot.load_hard_protected_paths(missing)

    def test_env_override_missing_file_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing_trust_root.py"
            with mock.patch.dict(
                os.environ, {ai_pr_bot.TRUST_ROOT_ENV_VAR: str(missing)}, clear=False
            ):
                with self.assertRaises(FileNotFoundError):
                    ai_pr_bot.get_hard_protected_paths()

    def test_isolated_trusted_bot_dir_never_falls_back_to_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_script = Path(tmp) / "trusted-bot" / "ai_pr_bot.py"
            fake_script.parent.mkdir(parents=True, exist_ok=True)
            fake_script.write_text("# stub\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ, {ai_pr_bot.TRUST_ROOT_ENV_VAR: ""}, clear=False
            ):
                with self.assertRaises(FileNotFoundError):
                    ai_pr_bot.resolve_trust_root_source_path(script_path=fake_script)

                sibling = fake_script.parent / "check_trust_root.py"
                sibling.write_text("# sibling\n", encoding="utf-8")
                self.assertEqual(
                    ai_pr_bot.resolve_trust_root_source_path(script_path=fake_script),
                    sibling.resolve(),
                )

    def test_malformed_or_untrusted_ast_inputs_fail_closed(self) -> None:
        bad_cases = {
            "syntax_error": "PROTECTED_TRUST_ROOT_FILES = (\n",
            "missing_constant": 'OTHER = ("docs/CONSTITUTION.md",)\n',
            "empty_tuple": "PROTECTED_TRUST_ROOT_FILES = ()\n",
            "function_call": 'PROTECTED_TRUST_ROOT_FILES = (__import__("os").getcwd(),)\n',
            "unknown_name": "PROTECTED_TRUST_ROOT_FILES = (UNKNOWN_CONST,)\n",
            "reassigned_const": (
                'C = "a.py"\nC = "b.py"\nPROTECTED_TRUST_ROOT_FILES = (C,)\n'
            ),
            "duplicate_assignment": (
                'PROTECTED_TRUST_ROOT_FILES = ("a.py",)\n'
                'PROTECTED_TRUST_ROOT_FILES = ("b.py",)\n'
            ),
            "augmented_assignment": (
                'PROTECTED_TRUST_ROOT_FILES = ("a.py",)\n'
                'PROTECTED_TRUST_ROOT_FILES += ("b.py",)\n'
            ),
            "conditional_mutation": (
                'PROTECTED_TRUST_ROOT_FILES = ("a.py",)\n'
                "if True:\n"
                '    PROTECTED_TRUST_ROOT_FILES = ("b.py",)\n'
            ),
            "non_sequence": 'PROTECTED_TRUST_ROOT_FILES = "docs/CONSTITUTION.md"\n',
        }
        for label, source in bad_cases.items():
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    ai_pr_bot.parse_protected_trust_root_files_ast(
                        source, filename=f"{label}.py"
                    )


class TestModeResolveConflicts(unittest.TestCase):
    def test_blocks_constitution_conflict_with_exit_code_2(self) -> None:
        commands_run: list[list[str]] = []

        def fake_run_cmd(
            cmd: list[str], check: bool = True
        ) -> subprocess.CompletedProcess[str]:
            commands_run.append(cmd)
            if cmd[:2] == ["git", "merge"] and "--abort" not in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "CONFLICT")
            if cmd[:4] == ["git", "diff", "--name-only", "--diff-filter=U"]:
                return subprocess.CompletedProcess(cmd, 0, "docs/CONSTITUTION.md\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            mock.patch.object(ai_pr_bot, "run_cmd", side_effect=fake_run_cmd),
            mock.patch.object(
                ai_pr_bot,
                "call_nvidia_api",
                side_effect=AssertionError(
                    "AI API must not be called on protected conflict"
                ),
            ),
        ):
            rc = ai_pr_bot.mode_resolve_conflicts("master")

        self.assertEqual(rc, 2)
        self.assertIn(["git", "merge", "--abort"], commands_run)

    def test_blocks_ai_pr_bot_conflict_with_exit_code_2(self) -> None:
        def fake_run_cmd(
            cmd: list[str], check: bool = True
        ) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["git", "merge"] and "--abort" not in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "CONFLICT")
            if cmd[:4] == ["git", "diff", "--name-only", "--diff-filter=U"]:
                return subprocess.CompletedProcess(
                    cmd, 0, ".github/scripts/ai_pr_bot.py\n", ""
                )
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(ai_pr_bot, "run_cmd", side_effect=fake_run_cmd):
            rc = ai_pr_bot.mode_resolve_conflicts("master")

        self.assertEqual(rc, 2)


class TestModeReviewPr(unittest.TestCase):
    def test_gates_safe_to_auto_merge_on_touched_hard_protected_paths(self) -> None:
        for protected_path in (
            "docs/CONSTITUTION.md",
            "research/updater.py",
            "pyproject.toml",
            ".github/scripts/ai_pr_bot.py",
        ):
            with self.subTest(protected_path=protected_path):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    diff_file = tmp_path / "pr.diff"
                    files_file = tmp_path / "pr_files.txt"
                    out_file = tmp_path / "review.json"
                    diff_file.write_text(
                        f"diff --git a/{protected_path} b/{protected_path}\n+change\n",
                        encoding="utf-8",
                    )
                    files_file.write_text(f"{protected_path}\n", encoding="utf-8")

                    model_json = json.dumps(
                        {
                            "decision": "APPROVE",
                            "risk_level": "LOW",
                            "safe_to_auto_merge": True,
                            "summary": "Looks clean.",
                            "issues": [],
                        }
                    )
                    with mock.patch.object(
                        ai_pr_bot,
                        "call_nvidia_api",
                        return_value=(model_json, ai_pr_bot.MODELS["fast"]),
                    ):
                        rc = ai_pr_bot.mode_review_pr(
                            str(diff_file),
                            str(files_file),
                            str(out_file),
                            is_fork=False,
                            is_stitch=True,
                        )

                    self.assertEqual(rc, 0)
                    result = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertEqual(
                        result["touched_protected_paths"], [protected_path]
                    )
                    self.assertFalse(result["safe_to_auto_merge"])

    def test_allows_auto_merge_for_clean_non_protected_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            diff_file = tmp_path / "pr.diff"
            files_file = tmp_path / "pr_files.txt"
            out_file = tmp_path / "review.json"
            diff_file.write_text(
                "diff --git a/docs/README_NOTES.md b/docs/README_NOTES.md\n+hello\n",
                encoding="utf-8",
            )
            files_file.write_text("docs/README_NOTES.md\n", encoding="utf-8")

            model_json = json.dumps(
                {
                    "decision": "APPROVE",
                    "risk_level": "LOW",
                    "safe_to_auto_merge": True,
                    "summary": "Benign documentation update.",
                    "issues": [],
                }
            )
            with mock.patch.object(
                ai_pr_bot,
                "call_nvidia_api",
                return_value=(model_json, ai_pr_bot.MODELS["fast"]),
            ):
                rc = ai_pr_bot.mode_review_pr(
                    str(diff_file),
                    str(files_file),
                    str(out_file),
                    is_fork=False,
                    is_stitch=False,
                )

            self.assertEqual(rc, 0)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(result["touched_protected_paths"], [])
            self.assertTrue(result["safe_to_auto_merge"])


class TestModeAuditTrustRootAndDualModel(unittest.TestCase):
    def test_focused_diff_extraction_above_280k_chars_for_canonical_trust_root_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            diff_file = tmp_path / "pr.diff"
            files_file = tmp_path / "pr_files.txt"
            out_file = tmp_path / "audit.json"

            huge_ui_section = (
                "diff --git a/desktop/ui/huge.js b/desktop/ui/huge.js\n"
                + ("+const x = 1;\n" * 22_000)
            )
            trust_section = (
                "diff --git a/docs/CONSTITUTION.md b/docs/CONSTITUTION.md\n"
                "+Safety invariant refinement.\n"
            )
            full_diff = huge_ui_section + trust_section
            self.assertGreater(len(full_diff), 280_000)

            diff_file.write_text(full_diff, encoding="utf-8")
            files_file.write_text(
                "desktop/ui/huge.js\ndocs/CONSTITUTION.md\n", encoding="utf-8"
            )

            captured: dict[str, object] = {}

            def fake_dual_audit(
                changed_files: list[str],
                trust_files: list[str],
                diff_text: str,
            ) -> dict[str, object]:
                captured["changed_files"] = changed_files
                captured["trust_files"] = trust_files
                captured["diff_text"] = diff_text
                return {
                    "decision": "APPROVE",
                    "risk_level": "LOW",
                    "safe_to_auto_merge": True,
                    "auto_trust_root_approved": True,
                    "dual_model_checked": True,
                    "dual_model_passed": True,
                    "model_used": "mock-dual",
                    "summary": "Approved focused diff.",
                    "issues": [],
                }

            with mock.patch.object(
                ai_pr_bot, "_run_dual_model_trust_audit", side_effect=fake_dual_audit
            ):
                rc = ai_pr_bot.mode_audit_trust_root(
                    str(diff_file), str(files_file), str(out_file)
                )

            self.assertEqual(rc, 0)
            self.assertEqual(captured["trust_files"], ["docs/CONSTITUTION.md"])
            self.assertEqual(captured["diff_text"], trust_section)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertTrue(result["auto_trust_root_approved"])
            self.assertEqual(
                result["touched_trust_root_paths"], ["docs/CONSTITUTION.md"]
            )

    def test_audit_fails_closed_when_focused_trust_root_diff_exceeds_280k(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            diff_file = tmp_path / "pr.diff"
            files_file = tmp_path / "pr_files.txt"
            out_file = tmp_path / "audit.json"

            huge_trust_diff = (
                "diff --git a/research/updater.py b/research/updater.py\n"
                + ("+# padding line\n" * 20_000)
            )
            self.assertGreater(len(huge_trust_diff), 280_000)
            diff_file.write_text(huge_trust_diff, encoding="utf-8")
            files_file.write_text("research/updater.py\n", encoding="utf-8")

            with mock.patch.object(
                ai_pr_bot,
                "_run_dual_model_trust_audit",
                side_effect=AssertionError("Should fail closed before calling models"),
            ):
                rc = ai_pr_bot.mode_audit_trust_root(
                    str(diff_file), str(files_file), str(out_file)
                )

            self.assertEqual(rc, 0)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertFalse(result["auto_trust_root_approved"])
            self.assertFalse(result["safe_to_auto_merge"])
            self.assertEqual(result["risk_level"], "HIGH")

    def test_dual_model_fails_closed_when_one_model_errors(self) -> None:
        approve_payload = json.dumps(
            {
                "decision": "APPROVE",
                "risk_level": "LOW",
                "safe_to_auto_merge": True,
                "summary": "Safe hardening change.",
                "issues": [],
            }
        )

        def fake_call_model(model_id: str, **_kwargs: object) -> str:
            if model_id == ai_pr_bot.MODELS["primary"]:
                return approve_payload
            raise RuntimeError("Simulated heavy model timeout")

        with mock.patch.object(
            ai_pr_bot, "call_specific_model", side_effect=fake_call_model
        ):
            result = ai_pr_bot._run_dual_model_trust_audit(
                ["docs/CONSTITUTION.md"],
                ["docs/CONSTITUTION.md"],
                "+change\n",
            )

        self.assertFalse(result["auto_trust_root_approved"])
        self.assertFalse(result["dual_model_passed"])
        self.assertFalse(result["safe_to_auto_merge"])
        self.assertEqual(result["risk_level"], "HIGH")

    def test_dual_model_fails_closed_on_disagreement(self) -> None:
        approve_payload = json.dumps(
            {
                "decision": "APPROVE",
                "risk_level": "LOW",
                "safe_to_auto_merge": True,
                "summary": "Safe.",
                "issues": [],
            }
        )
        reject_payload = json.dumps(
            {
                "decision": "REQUEST_CHANGES",
                "risk_level": "HIGH",
                "safe_to_auto_merge": False,
                "summary": "Weakens trust-root check.",
                "issues": [
                    {
                        "severity": "CRITICAL",
                        "file": "tools/check_trust_root.py",
                        "detail": "Bypass detected.",
                    }
                ],
            }
        )

        def fake_call_model(model_id: str, **_kwargs: object) -> str:
            if model_id == ai_pr_bot.MODELS["primary"]:
                return approve_payload
            return reject_payload

        with mock.patch.object(
            ai_pr_bot, "call_specific_model", side_effect=fake_call_model
        ):
            result = ai_pr_bot._run_dual_model_trust_audit(
                ["tools/check_trust_root.py"],
                ["tools/check_trust_root.py"],
                "+change\n",
            )

        self.assertFalse(result["auto_trust_root_approved"])
        self.assertFalse(result["dual_model_passed"])
        self.assertFalse(result["safe_to_auto_merge"])
        self.assertEqual(result["decision"], "REQUEST_CHANGES")
        self.assertEqual(result["risk_level"], "HIGH")

    def test_dual_model_passes_only_on_unanimous_clean_approval(self) -> None:
        approve_payload = json.dumps(
            {
                "decision": "APPROVE",
                "risk_level": "LOW",
                "safe_to_auto_merge": True,
                "summary": "Verified hardening change.",
                "issues": [],
            }
        )
        with mock.patch.object(
            ai_pr_bot, "call_specific_model", return_value=approve_payload
        ):
            result = ai_pr_bot._run_dual_model_trust_audit(
                [".github/scripts/ai_pr_bot.py"],
                [".github/scripts/ai_pr_bot.py"],
                "+hardening\n",
            )

        self.assertTrue(result["auto_trust_root_approved"])
        self.assertTrue(result["dual_model_passed"])
        self.assertTrue(result["safe_to_auto_merge"])
        self.assertEqual(result["decision"], "APPROVE")
        self.assertEqual(result["risk_level"], "LOW")


if __name__ == "__main__":
    unittest.main()
