#!/usr/bin/env python3
"""Security and supply-chain regression tests for .github/workflows/."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*([^\s#]+)", re.MULTILINE)
SHA_PIN_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?@[0-9a-f]{40}$")
UNPINNED_PIP_RE = re.compile(r"\bpip\s+install\b(?!.*--require-hashes)")
INTERPOLATED_UNTRUSTED_RE = re.compile(
    r"\$\{\{\s*github\.(?:event\.inputs\.|ref_name|head_ref)"
)


class TestWorkflowSecurity(unittest.TestCase):
    def _workflow_files(self) -> list[Path]:
        files = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))
        self.assertGreaterEqual(len(files), 4, "Expected verify-core, windows-ci, release, and pages workflows")
        return files

    def test_all_external_actions_pinned_to_40_char_sha(self) -> None:
        for wf in self._workflow_files():
            text = wf.read_text(encoding="utf-8")
            uses_refs = USES_RE.findall(text)
            self.assertTrue(uses_refs, f"{wf.name} had no uses: entries")
            for ref in uses_refs:
                if ref.startswith("./"):
                    continue
                self.assertRegex(
                    ref,
                    SHA_PIN_RE,
                    f"{wf.name}: action `{ref}` is not pinned to a 40-char commit SHA",
                )

    def test_all_workflows_declare_explicit_permissions(self) -> None:
        for wf in self._workflow_files():
            text = wf.read_text(encoding="utf-8")
            self.assertRegex(
                text,
                re.compile(r"^permissions:\s*$", re.MULTILINE),
                f"{wf.name} must declare explicit top-level permissions",
            )

    def test_zero_unpinned_pip_installs(self) -> None:
        for wf in self._workflow_files():
            text = wf.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if "pip install" in line and not line.strip().startswith("#"):
                    self.assertNotRegex(
                        line,
                        UNPINNED_PIP_RE,
                        f"{wf.name}:{lineno}: unpinned pip install without --require-hashes: {line.strip()}",
                    )
                    self.assertIn(
                        "requirements-ci.txt",
                        line,
                        f"{wf.name}:{lineno}: pip install must reference requirements-ci.txt",
                    )

    def test_release_workflow_hardening(self) -> None:
        text = (WORKFLOWS_DIR / "release.yml").read_text(encoding="utf-8")
        # Top-level permissions must be read-only
        top_section = text.split("\njobs:", 1)[0]
        self.assertIn("contents: read", top_section)
        self.assertNotIn("contents: write", top_section)

        # Must invoke reusable verify-core workflow
        self.assertIn("uses: ./.github/workflows/verify-core.yml", text)

        # Must have verify-and-build and publish jobs
        self.assertIn("verify-and-build:", text)
        self.assertIn("publish:", text)
        self.assertIn("needs: [ verify-core, verify-and-build ]", text)

        # Must default to draft: true
        self.assertIn("draft: true", text)
        self.assertNotIn("draft: false", text)

        # Must delegate release variable resolution to tools/resolve_release_vars.py
        self.assertIn("python tools/resolve_release_vars.py", text)

        # No untrusted expression interpolation inside run: blocks
        in_run = False
        run_indent = 0
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            indent = len(line) - len(stripped)
            if stripped.startswith("run:"):
                in_run = True
                run_indent = indent
                if INTERPOLATED_UNTRUSTED_RE.search(stripped):
                    self.fail(f"release.yml:{lineno}: untrusted expression interpolated in run:")
                continue
            if in_run:
                if stripped and indent <= run_indent:
                    in_run = False
                elif INTERPOLATED_UNTRUSTED_RE.search(line):
                    self.fail(f"release.yml:{lineno}: untrusted expression interpolated in run: block")

    def test_windows_ci_calls_reusable_verify_core_and_runs_linux_unsafe_audit(self) -> None:
        text = (WORKFLOWS_DIR / "windows-ci.yml").read_text(encoding="utf-8")
        self.assertIn("uses: ./.github/workflows/verify-core.yml", text)
        self.assertIn("python tools/check_unsafe_isolation.py", text)

    def test_dependabot_configured_for_github_actions(self) -> None:
        dep = REPO_ROOT / ".github" / "dependabot.yml"
        self.assertTrue(dep.is_file(), ".github/dependabot.yml must exist")
        text = dep.read_text(encoding="utf-8")
        self.assertIn("github-actions", text)

    def test_check_secrets_runs_under_cp1252(self) -> None:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "cp1252"
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "check_secrets.py")],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=(
                "tools/check_secrets.py failed under cp1252 encoding:\n"
                f"stdout={proc.stdout.decode('cp1252', errors='replace')}\n"
                f"stderr={proc.stderr.decode('cp1252', errors='replace')}"
            ),
        )


if __name__ == "__main__":
    unittest.main()
