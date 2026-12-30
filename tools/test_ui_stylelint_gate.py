"""Negative-control and pinning tests for the Stylelint design-token gate."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STYLELINT_DIR = REPO_ROOT / "tools" / "stylelint"
STYLELINT_CONFIG = REPO_ROOT / ".stylelintrc.json"
WINDOWS_CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-ci.yml"


def _resolve_stylelint_bin() -> Path:
    bin_name = "stylelint.cmd" if os.name == "nt" else "stylelint"
    return STYLELINT_DIR / "node_modules" / ".bin" / bin_name


def _require_stylelint_tests() -> bool:
    return os.environ.get("HUGUR_REQUIRE_STYLELINT_TESTS", "").strip() == "1"


_STYLELINT_SKIP_REASON = (
    "Locked Stylelint binary not installed; run `npm ci --prefix tools/stylelint` "
    "(set HUGUR_REQUIRE_STYLELINT_TESTS=1 to fail closed)"
)


class TestUIStylelintGate(unittest.TestCase):
    """Verify Stylelint pinning, lockfile integrity, and rule negative controls."""

    def test_stylelint_toolchain_is_exact_pinned_and_locked(self) -> None:
        pkg_path = STYLELINT_DIR / "package.json"
        lock_path = STYLELINT_DIR / "package-lock.json"
        self.assertTrue(pkg_path.is_file(), "Missing tools/stylelint/package.json")
        self.assertTrue(
            lock_path.is_file(), "Missing tools/stylelint/package-lock.json"
        )

        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        version = pkg.get("devDependencies", {}).get("stylelint", "")
        self.assertRegex(
            version,
            r"^\d+\.\d+\.\d+$",
            f"stylelint must be pinned to an exact semver without ^/~, got {version!r}",
        )

        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        locked_entry = lock.get("packages", {}).get("node_modules/stylelint", {})
        self.assertEqual(
            locked_entry.get("version"),
            version,
            "package-lock.json stylelint version must match package.json",
        )

    def test_windows_ci_ui_stylelint_job_is_sha_pinned_and_uses_lockfile(self) -> None:
        workflow_text = WINDOWS_CI_WORKFLOW.read_text(encoding="utf-8")
        job_match = re.search(
            r"(?ms)^  ui-stylelint:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)",
            workflow_text,
        )
        self.assertIsNotNone(job_match, "ui-stylelint job not found in windows-ci.yml")
        job_block = job_match.group(1)

        self.assertRegex(
            job_block,
            r"uses:\s+actions/setup-node@[0-9a-f]{40}\b",
            "actions/setup-node in ui-stylelint must be pinned to a full 40-char commit SHA",
        )
        self.assertNotIn(
            "npx --yes",
            job_block,
            "ui-stylelint must not invoke floating npx --yes packages",
        )
        self.assertIn(
            "npm ci --prefix tools/stylelint",
            job_block,
            "ui-stylelint must install Stylelint from the committed lockfile via npm ci",
        )

    def _run_stylelint(
        self,
        target: Path | str,
        *,
        stdin_filename: str | None = None,
        stdin_css: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        stylelint_bin = _resolve_stylelint_bin()
        self.assertTrue(
            stylelint_bin.is_file(),
            f"Locked Stylelint binary not found at {stylelint_bin}; run `npm ci --prefix tools/stylelint`",
        )
        cmd = [
            str(stylelint_bin),
            "--config",
            str(STYLELINT_CONFIG),
            "--formatter",
            "json",
        ]
        if stdin_css is not None:
            cmd.extend(["--stdin", "--stdin-filename", str(stdin_filename or target)])
        else:
            cmd.append(str(target))
        return subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            input=stdin_css,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    @unittest.skipUnless(
        _resolve_stylelint_bin().is_file() or _require_stylelint_tests(),
        _STYLELINT_SKIP_REASON,
    )
    def test_negative_controls_fail_on_disallowed_raw_colors_px_and_important(
        self,
    ) -> None:
        fixtures = [
            (
                "raw-hex-color",
                ".bad-hex { color: #ff0000; }\n",
                {"color-no-hex", "declaration-property-value-disallowed-list"},
            ),
            (
                "raw-rgba-background",
                ".bad-rgba { background-color: rgba(255, 0, 0, 0.5); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "disallowed-important",
                ".bad-important { display: none !important; }\n",
                {"declaration-no-important"},
            ),
            (
                "raw-px-font-size",
                ".bad-font-size { font-size: 13px; }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "duplicate-selector",
                ".dup-card { color: var(--text-main); }\n"
                ".dup-card { background: var(--bg-surface); }\n",
                {"no-duplicate-selectors"},
            ),
        ]

        with tempfile.TemporaryDirectory(
            prefix="stylelint-neg-", dir=str(REPO_ROOT / "desktop" / "ui" / "styles")
        ) as tmp_dir:
            for name, css_body, expected_rules in fixtures:
                fixture_path = Path(tmp_dir) / f"{name}.css"
                fixture_path.write_text(css_body, encoding="utf-8")
                proc = self._run_stylelint(fixture_path)
                self.assertEqual(
                    proc.returncode,
                    2,
                    f"Expected Stylelint to fail (exit 2) for {name}, got {proc.returncode}: "
                    f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
                )
                payload = json.loads(proc.stdout or proc.stderr)
                reported_rules = {
                    w["rule"] for entry in payload for w in entry.get("warnings", [])
                }
                self.assertTrue(
                    reported_rules & expected_rules,
                    f"Expected one of {expected_rules} for {name}, got {reported_rules}",
                )

    @unittest.skipUnless(
        _resolve_stylelint_bin().is_file() or _require_stylelint_tests(),
        _STYLELINT_SKIP_REASON,
    )
    def test_positive_control_allows_semantic_tokens_and_tokens_css_definitions(
        self,
    ) -> None:
        # 1. Valid token-consuming CSS outside tokens.css must pass.
        with tempfile.TemporaryDirectory(
            prefix="stylelint-pos-", dir=str(REPO_ROOT / "desktop" / "ui" / "styles")
        ) as tmp_dir:
            valid_fixture = Path(tmp_dir) / "valid-tokens.css"
            valid_fixture.write_text(
                ".valid-card {\n"
                "  color: var(--text-main);\n"
                "  background-color: var(--bg-surface);\n"
                "  border-color: var(--border-subtle);\n"
                "  font-size: var(--text-sm);\n"
                "}\n",
                encoding="utf-8",
            )
            proc_valid = self._run_stylelint(valid_fixture)
            self.assertEqual(
                proc_valid.returncode,
                0,
                f"Valid token CSS must pass Stylelint: {proc_valid.stdout} {proc_valid.stderr}",
            )

        # 2. Token definitions in desktop/ui/styles/tokens.css must remain allowed.
        tokens_css = REPO_ROOT / "desktop" / "ui" / "styles" / "tokens.css"
        proc_tokens = self._run_stylelint(tokens_css)
        self.assertEqual(
            proc_tokens.returncode,
            0,
            f"tokens.css must remain allowed by overrides: {proc_tokens.stdout} {proc_tokens.stderr}",
        )

        # 3. Even inside tokens.css, !important must still fail.
        proc_tokens_important = self._run_stylelint(
            tokens_css,
            stdin_filename=str(tokens_css),
            stdin_css=":root { --bg-base: #000000; color: #ffffff !important; }\n",
        )
        self.assertEqual(
            proc_tokens_important.returncode,
            2,
            "declaration-no-important must still fail even inside tokens.css",
        )


if __name__ == "__main__":
    unittest.main()
