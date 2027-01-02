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
                "diff --git a/tools/check_mypy_ratchet.py b/tools/check_mypy_ratchet.py\n"
                "+# Scoped ratchet refinement.\n"
            )
            full_diff = huge_ui_section + trust_section
            self.assertGreater(len(full_diff), 280_000)

            diff_file.write_text(full_diff, encoding="utf-8")
            files_file.write_text(
                "desktop/ui/huge.js\ntools/check_mypy_ratchet.py\n", encoding="utf-8"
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
            self.assertEqual(captured["trust_files"], ["tools/check_mypy_ratchet.py"])
            self.assertEqual(captured["diff_text"], trust_section)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertTrue(result["auto_trust_root_approved"])
            self.assertEqual(result["touched_protected_paths"], [])
            self.assertEqual(
                result["touched_trust_root_paths"], ["tools/check_mypy_ratchet.py"]
            )

    def test_audit_fails_closed_for_hard_protected_paths_without_invoking_llm(
        self,
    ) -> None:
        hard_cases = (
            "desktop/bridge/auth.py",
            ".github/workflows/windows-ci.yml",
            "docs/CONSTITUTION.md",
            "research/trust.json",
            r".\desktop\bridge\auth.py",
            "./.github/workflows/windows-ci.yml",
        )
        for path in hard_cases:
            with self.subTest(path=path):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    diff_file = tmp_path / "pr.diff"
                    files_file = tmp_path / "pr_files.txt"
                    out_file = tmp_path / "audit.json"
                    diff_file.write_text(
                        f"diff --git a/{path} b/{path}\n+change\n", encoding="utf-8"
                    )
                    files_file.write_text(f"{path}\n", encoding="utf-8")

                    with mock.patch.object(
                        ai_pr_bot,
                        "call_specific_model",
                        side_effect=AssertionError(
                            "LLM must not be invoked for hard-protected paths"
                        ),
                    ):
                        rc = ai_pr_bot.mode_audit_trust_root(
                            str(diff_file), str(files_file), str(out_file)
                        )

                    self.assertEqual(rc, 0)
                    result = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertFalse(result["auto_trust_root_approved"])
                    self.assertFalse(result["dual_model_checked"])
                    self.assertFalse(result["dual_model_passed"])
                    self.assertFalse(result["safe_to_auto_merge"])
                    self.assertEqual(result["touched_protected_paths"], [path])
                    self.assertEqual(result["touched_hard_protected_paths"], [path])
                    self.assertEqual(result["risk_level"], "HIGH")

    def test_audit_fails_closed_for_mixed_scoped_and_hard_protected_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            diff_file = tmp_path / "pr.diff"
            files_file = tmp_path / "pr_files.txt"
            out_file = tmp_path / "audit.json"
            diff_file.write_text(
                "diff --git a/tools/mypy_baseline.json b/tools/mypy_baseline.json\n+{}\n"
                "diff --git a/desktop/bridge/auth.py b/desktop/bridge/auth.py\n+# edit\n",
                encoding="utf-8",
            )
            files_file.write_text(
                "tools/mypy_baseline.json\ndesktop/bridge/auth.py\n",
                encoding="utf-8",
            )

            with mock.patch.object(
                ai_pr_bot,
                "call_specific_model",
                side_effect=AssertionError(
                    "LLM must not be invoked when any hard-protected path is touched"
                ),
            ):
                rc = ai_pr_bot.mode_audit_trust_root(
                    str(diff_file), str(files_file), str(out_file)
                )

            self.assertEqual(rc, 0)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertFalse(result["auto_trust_root_approved"])
            self.assertFalse(result["dual_model_checked"])
            self.assertFalse(result["dual_model_passed"])
            self.assertFalse(result["safe_to_auto_merge"])
            self.assertEqual(
                result["touched_protected_paths"], ["desktop/bridge/auth.py"]
            )
            self.assertEqual(
                result["touched_hard_protected_paths"], ["desktop/bridge/auth.py"]
            )
            self.assertEqual(
                result["touched_scoped_trust_root_paths"],
                ["tools/mypy_baseline.json"],
            )

    def test_audit_fails_closed_for_uncategorized_non_scoped_files(self) -> None:
        for files_content in (
            "tools/ci_gate_floors.json\n",
            "docs/README.md\n",
            "",
        ):
            with self.subTest(files_content=files_content):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    diff_file = tmp_path / "pr.diff"
                    files_file = tmp_path / "pr_files.txt"
                    out_file = tmp_path / "audit.json"
                    diff_file.write_text("+change\n", encoding="utf-8")
                    files_file.write_text(files_content, encoding="utf-8")

                    with mock.patch.object(
                        ai_pr_bot,
                        "call_specific_model",
                        side_effect=AssertionError(
                            "LLM must not be invoked for non-scoped files"
                        ),
                    ):
                        rc = ai_pr_bot.mode_audit_trust_root(
                            str(diff_file), str(files_file), str(out_file)
                        )

                    self.assertEqual(rc, 0)
                    result = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertFalse(result["auto_trust_root_approved"])
                    self.assertFalse(result["dual_model_checked"])
                    self.assertFalse(result["dual_model_passed"])
                    self.assertFalse(result["safe_to_auto_merge"])
                    self.assertEqual(result["touched_protected_paths"], [])
                    self.assertEqual(result["touched_scoped_trust_root_paths"], [])

    def test_audit_allows_scoped_trust_root_path_via_dual_model_consensus(self) -> None:
        approve_json = json.dumps(
            {
                "decision": "APPROVE",
                "risk_level": "LOW",
                "safe_to_auto_merge": True,
                "summary": "Benign baseline tightening.",
                "issues": [],
            }
        )
        for path in ("tools/mypy_baseline.json", r".\tools\mypy_baseline.json"):
            with self.subTest(path=path):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    diff_file = tmp_path / "pr.diff"
                    files_file = tmp_path / "pr_files.txt"
                    out_file = tmp_path / "audit.json"
                    diff_file.write_text(
                        "diff --git a/tools/mypy_baseline.json b/tools/mypy_baseline.json\n+{}\n",
                        encoding="utf-8",
                    )
                    files_file.write_text(f"{path}\n", encoding="utf-8")

                    with mock.patch.object(
                        ai_pr_bot, "call_specific_model", return_value=approve_json
                    ):
                        rc = ai_pr_bot.mode_audit_trust_root(
                            str(diff_file), str(files_file), str(out_file)
                        )

                    self.assertEqual(rc, 0)
                    result = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertTrue(result["auto_trust_root_approved"])
                    self.assertTrue(result["dual_model_checked"])
                    self.assertTrue(result["dual_model_passed"])
                    self.assertTrue(result["safe_to_auto_merge"])
                    self.assertEqual(result["touched_protected_paths"], [])
                    self.assertEqual(result["touched_hard_protected_paths"], [])
                    self.assertEqual(result["touched_scoped_trust_root_paths"], [path])

    def test_audit_fails_closed_when_scoped_diff_exceeds_280k(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            diff_file = tmp_path / "pr.diff"
            files_file = tmp_path / "pr_files.txt"
            out_file = tmp_path / "audit.json"

            huge_scoped_diff = (
                "diff --git a/tools/mypy_baseline.json b/tools/mypy_baseline.json\n"
                + ('+"padding": 1,\n' * 22_000)
            )
            self.assertGreater(len(huge_scoped_diff), 280_000)
            diff_file.write_text(huge_scoped_diff, encoding="utf-8")
            files_file.write_text("tools/mypy_baseline.json\n", encoding="utf-8")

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
            self.assertFalse(result["dual_model_checked"])
            self.assertFalse(result["dual_model_passed"])
            self.assertFalse(result["safe_to_auto_merge"])
            self.assertEqual(result["risk_level"], "HIGH")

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
            if model_id == ai_pr_bot.MODELS["heavy"]:
                return approve_payload
            raise RuntimeError("Simulated secondary model timeout")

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
            if model_id == ai_pr_bot.MODELS["heavy"]:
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


class TestV2HardeningAndWorkflows(unittest.TestCase):
    def test_validate_resolved_file_rejects_broken_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bad_py = tmp_path / "broken.py"
            bad_py.write_text("def oops(:\n    pass\n", encoding="utf-8")
            self.assertIsNotNone(ai_pr_bot._validate_resolved_file(bad_py))

            good_py = tmp_path / "ok.py"
            good_py.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
            self.assertIsNone(ai_pr_bot._validate_resolved_file(good_py))

            bad_json = tmp_path / "broken.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            self.assertIsNotNone(ai_pr_bot._validate_resolved_file(bad_json))

            good_json = tmp_path / "ok.json"
            good_json.write_text('{"ok": true}\n', encoding="utf-8")
            self.assertIsNone(ai_pr_bot._validate_resolved_file(good_json))

    def test_chunked_diff_prioritizes_security_files_and_fails_closed(self) -> None:
        docs_sec = "diff --git a/docs/notes.md b/docs/notes.md\n" + ("+line\n" * 60)
        sec_sec = "diff --git a/desktop/bridge/auth.py b/desktop/bridge/auth.py\n" + (
            "+check()\n" * 10
        )
        chunks, truncated = ai_pr_bot._build_prioritized_diff_chunks(
            docs_sec + sec_sec, max_chars_per_chunk=420, max_chunks=4
        )
        self.assertFalse(truncated)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertIn("desktop/bridge/auth.py", chunks[0])

    def test_detect_known_ci_patterns_and_flakes(self) -> None:
        log = (
            "expected_research_tree mismatch\n"
            "STALE BASELINE HEADER\n"
            "drifted below 75% of discovered count\n"
            "1 file would be reformatted\n"
            "Test_PAI_Path_Suite TimeoutExpired\n"
        )
        hints = ai_pr_bot.detect_known_ci_patterns(log)
        self.assertGreaterEqual(len(hints), 5)
        self.assertEqual(
            ai_pr_bot.detect_known_flake_names(log), ["Test_PAI_Path_Suite"]
        )
        self.assertEqual(ai_pr_bot.detect_known_flake_names("all green"), [])

    def test_audit_trust_root_marks_hard_protected_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            diff_file = tmp_path / "pr.diff"
            files_file = tmp_path / "pr_files.txt"
            out_file = tmp_path / "audit.json"
            diff_file.write_text(
                "diff --git a/.github/scripts/ai_pr_bot.py b/.github/scripts/ai_pr_bot.py\n+x\n",
                encoding="utf-8",
            )
            files_file.write_text(".github/scripts/ai_pr_bot.py\n", encoding="utf-8")
            approve_json = json.dumps(
                {
                    "decision": "APPROVE",
                    "risk_level": "LOW",
                    "safe_to_auto_merge": True,
                    "summary": "ok",
                    "issues": [],
                }
            )
            with mock.patch.object(
                ai_pr_bot, "call_specific_model", return_value=approve_json
            ):
                rc = ai_pr_bot.mode_audit_trust_root(
                    str(diff_file), str(files_file), str(out_file)
                )
            self.assertEqual(rc, 0)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertFalse(result["auto_trust_root_approved"])
            self.assertFalse(result["dual_model_checked"])
            self.assertFalse(result["dual_model_passed"])
            self.assertFalse(result["safe_to_auto_merge"])
            self.assertEqual(
                result["touched_protected_paths"], [".github/scripts/ai_pr_bot.py"]
            )
            self.assertEqual(
                result["touched_hard_protected_paths"], [".github/scripts/ai_pr_bot.py"]
            )

    def test_workflows_enforce_stitch_only_no_autoclose_and_no_pat_fallback(
        self,
    ) -> None:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        guardian = (wf_dir / "ai-pr-guardian.yml").read_text(encoding="utf-8")
        coach = (wf_dir / "ai-ci-failure-coach.yml").read_text(encoding="utf-8")
        auto_upd = (wf_dir / "ai-pr-auto-update.yml").read_text(encoding="utf-8")
        master_watch = (wf_dir / "ai-master-watch.yml").read_text(encoding="utf-8")

        self.assertIn('AUTO_MERGE_AFTER_TRUST_APPROVAL: "false"', coach)
        self.assertIn("google-labs-stitch[bot]", guardian)
        self.assertIn("app/google-labs-stitch", guardian)
        self.assertIn("github.repository_owner", guardian)
        self.assertIn("is_strict_stitch_bot", coach)
        self.assertIn("is_owner_pr", coach)
        self.assertIn('data.get("touched_protected_paths"', coach)
        self.assertIn("if not passed or not bot_pat:", coach)
        self.assertIn("if not is_strict_stitch and author != repo_owner:", auto_upd)
        self.assertNotIn('"gh", "pr", "close"', auto_upd)
        self.assertNotIn('os.environ.get("BOT_PAT") or gh_token', guardian)
        self.assertNotIn(
            'os.environ.get("BOT_PAT") or os.environ["GITHUB_TOKEN"]', coach
        )
        self.assertIn("master-ci-red", master_watch)
        self.assertIn("ready-to-close", auto_upd)

    def test_classify_wave_area_separates_subsystems(self) -> None:
        self.assertEqual(
            ai_pr_bot.classify_wave_area(["desktop/ui/app.js", "desktop/ui/a.css"]),
            "ui",
        )
        self.assertEqual(ai_pr_bot.classify_wave_area(["core/src/lib.rs"]), "core")
        self.assertEqual(
            ai_pr_bot.classify_wave_area(["research/router.py"]), "research"
        )
        self.assertEqual(
            ai_pr_bot.classify_wave_area(["desktop/bridge/auth.py"]), "desktop"
        )
        self.assertEqual(ai_pr_bot.classify_wave_area(["docs/README.md"]), "tooling")
        self.assertEqual(
            ai_pr_bot.classify_wave_area(["desktop/ui/app.js", "core/src/lib.rs"]),
            "core",
        )

    def test_gemini_fallback_and_header_auth(self) -> None:
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                ai_pr_bot.call_gemini_api([{"role": "user", "content": "hi"}])

        captured: dict[str, object] = {}

        class _FakeResp:
            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps(
                    {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}
                ).encode("utf-8")

        def _fake_urlopen(req: object, timeout: int = 0) -> _FakeResp:
            captured["url"] = getattr(req, "full_url", "")
            headers = getattr(req, "headers", {})
            captured["headers"] = {k.lower(): v for k, v in headers.items()}
            return _FakeResp()

        with (
            mock.patch.dict(
                os.environ, {"GEMINI_API_KEY": "test-placeholder-only"}, clear=False
            ),
            mock.patch.object(
                ai_pr_bot,
                "call_specific_model",
                side_effect=RuntimeError("NVIDIA 429"),
            ),
            mock.patch.object(
                ai_pr_bot.urllib.request, "urlopen", side_effect=_fake_urlopen
            ),
        ):
            text, used = ai_pr_bot.call_nvidia_api(
                [{"role": "user", "content": "review"}], tier="fast"
            )

        self.assertEqual(text, '{"ok": true}')
        self.assertEqual(used, "google/gemini-3.8-flash")
        self.assertNotIn("key=", str(captured["url"]))
        headers_map = captured["headers"]
        assert isinstance(headers_map, dict)
        self.assertEqual(headers_map.get("x-goog-api-key"), "test-placeholder-only")

        # Dual-model must NOT call Gemini when NVIDIA models succeed (emergency-only)
        approve_json = json.dumps(
            {
                "decision": "APPROVE",
                "risk_level": "LOW",
                "safe_to_auto_merge": True,
                "summary": "ok",
                "issues": [],
            }
        )
        with (
            mock.patch.dict(
                os.environ, {"GEMINI_API_KEY": "test-placeholder-only"}, clear=False
            ),
            mock.patch.object(
                ai_pr_bot, "call_specific_model", return_value=approve_json
            ),
            mock.patch.object(
                ai_pr_bot,
                "call_gemini_api",
                side_effect=AssertionError(
                    "Gemini must not be called when NVIDIA succeeds"
                ),
            ),
        ):
            res = ai_pr_bot._run_dual_model_trust_audit(
                ["tools/mypy_baseline.json"], ["tools/mypy_baseline.json"], "+x\n"
            )
            self.assertTrue(res["dual_model_passed"])

    def test_stitch_wave_workflow_invariants(self) -> None:
        wf_dir = REPO_ROOT / ".github" / "workflows"
        wave = (wf_dir / "ai-stitch-wave.yml").read_text(encoding="utf-8")
        self.assertIn("--paginate", wave)
        self.assertIn("google-labs-stitch[bot]", wave)
        self.assertIn("github.repository_owner", wave)
        self.assertIn("ready-to-close", wave)
        self.assertIn("GEMINI_API_KEY", wave)
        self.assertNotIn('"gh", "pr", "close"', wave)
        self.assertIn("classify_wave_area", wave)

    def test_is_pin_only_refresh_diff_positive_and_negative_controls(self) -> None:
        valid_diff = (
            "diff --git a/tools/check_n_plus_1.py b/tools/check_n_plus_1.py\n"
            "--- a/tools/check_n_plus_1.py\n"
            "+++ b/tools/check_n_plus_1.py\n"
            "@@ -40,1 +40,1 @@\n"
            '-PINNED_RESEARCH_TREE = "b8c4db3f508c92fd12d72267a614035dee943fc2"\n'
            '+PINNED_RESEARCH_TREE = "412bfbde993e70e9fb5c2fa210756d2832eeacd3"\n'
        )
        self.assertTrue(
            ai_pr_bot.is_pin_only_refresh_diff("tools/check_n_plus_1.py", valid_diff)
        )

        valid_json = (
            "diff --git a/packaging/release_pins.json b/packaging/release_pins.json\n"
            "--- a/packaging/release_pins.json\n"
            "+++ b/packaging/release_pins.json\n"
            "@@ -10,1 +10,1 @@\n"
            '-    "expected_research_tree": "b8c4db3f508c92fd12d72267a614035dee943fc2",\n'
            '+    "expected_research_tree": "412bfbde993e70e9fb5c2fa210756d2832eeacd3",\n'
        )
        self.assertTrue(
            ai_pr_bot.is_pin_only_refresh_diff(
                "packaging/release_pins.json", valid_json
            )
        )

        valid_md = (
            "diff --git a/docs/FREEZE_CHECKLIST.md b/docs/FREEZE_CHECKLIST.md\n"
            "--- a/docs/FREEZE_CHECKLIST.md\n"
            "+++ b/docs/FREEZE_CHECKLIST.md\n"
            "@@ -8,1 +8,1 @@\n"
            "-`research/` tree ID: `b8c4db3f508c92fd12d72267a614035dee943fc2`\n"
        ).replace(
            "-`research/` tree ID:",
            "-- `research/` tree ID:",
        ) + "+- `research/` tree ID: `412bfbde993e70e9fb5c2fa210756d2832eeacd3`\n"
        self.assertTrue(
            ai_pr_bot.is_pin_only_refresh_diff("docs/FREEZE_CHECKLIST.md", valid_md)
        )

        # Negative controls: ANY non-SHA line or non-pin file MUST return False
        logic_diff = valid_diff + "+import os\n"
        self.assertFalse(
            ai_pr_bot.is_pin_only_refresh_diff("tools/check_n_plus_1.py", logic_diff)
        )
        self.assertFalse(
            ai_pr_bot.is_pin_only_refresh_diff("tools/check_trust_root.py", valid_diff)
        )


if __name__ == "__main__":
    unittest.main()
