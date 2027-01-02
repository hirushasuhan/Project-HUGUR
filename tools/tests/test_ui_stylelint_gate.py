"""Negative-control and pinning tests for the Stylelint design-token gate."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STYLELINT_DIR = REPO_ROOT / "tools" / "stylelint"
STYLELINT_CONFIG = REPO_ROOT / ".stylelintrc.json"
WINDOWS_CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-ci.yml"
STYLES_DIR = REPO_ROOT / "desktop" / "ui" / "styles"
MAX_STYLESHEET_LINES = 1500


def find_oversized_stylesheets(
    styles_dir: Path, max_lines: int = MAX_STYLESHEET_LINES
) -> list[tuple[str, int]]:
    """Return sorted (relative_path, line_count) pairs exceeding max_lines."""
    violations: list[tuple[str, int]] = []
    for css_path in sorted(styles_dir.rglob("*.css")):
        line_count = len(css_path.read_text(encoding="utf-8").splitlines())
        if line_count > max_lines:
            rel = css_path.relative_to(styles_dir).as_posix()
            violations.append((rel, line_count))
    return violations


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
        dev_deps = pkg.get("devDependencies", {})
        for required_pkg in ("stylelint", "stylelint-config-recommended"):
            self.assertIn(
                required_pkg,
                dev_deps,
                f"tools/stylelint/package.json must pin {required_pkg}",
            )

        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        packages = lock.get("packages", {})
        for dep_name, version in dev_deps.items():
            self.assertRegex(
                version,
                r"^\d+\.\d+\.\d+$",
                f"{dep_name} must be pinned to an exact semver without ^/~, got {version!r}",
            )
            locked_entry = packages.get(f"node_modules/{dep_name}", {})
            self.assertEqual(
                locked_entry.get("version"),
                version,
                f"package-lock.json {dep_name} version must match package.json",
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
                "raw-rgba-background-shorthand",
                ".bad-bg-shorthand { background: rgba(34, 197, 94, 0.12); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-rgba-border-shorthand",
                ".bad-border-shorthand { border: 1px solid rgba(59, 130, 246, 0.35); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-hsl-border-left",
                ".bad-border-left { border-left: 2px solid hsl(210, 90%, 50%); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-rgba-box-shadow",
                ".bad-shadow { box-shadow: 0 12px 28px rgba(0, 0, 0, 0.35); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-oklch-outline",
                ".bad-outline { outline: 2px solid oklch(0.7 0.15 240); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-rgb-fill",
                ".bad-fill { fill: rgb(255, 255, 255); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-hsla-stroke",
                ".bad-stroke { stroke: hsla(0, 0%, 100%, 0.5); }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-z-index-99999",
                ".bad-z-huge { z-index: 99999; }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-z-index-1200",
                ".bad-z-mid { z-index: 1200; }\n",
                {"declaration-property-value-disallowed-list"},
            ),
            (
                "raw-z-index-calc-untokenized",
                ".bad-z-calc { z-index: calc(10 + 1); }\n",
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
                "  background: var(--bg-surface);\n"
                "  background-color: var(--bg-surface);\n"
                "  border: 1px solid var(--border-subtle);\n"
                "  border-color: var(--border-subtle);\n"
                "  box-shadow: var(--shadow-md);\n"
                "  font-size: var(--text-sm);\n"
                "  z-index: var(--z-modal);\n"
                "}\n"
                ".valid-card-top {\n"
                "  z-index: calc(var(--z-modal) + 1);\n"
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

    def test_stylesheets_respect_per_file_line_count_budget(self) -> None:
        violations = find_oversized_stylesheets(STYLES_DIR, MAX_STYLESHEET_LINES)
        self.assertEqual(
            violations,
            [],
            f"Stylesheets under desktop/ui/styles/ must stay <= {MAX_STYLESHEET_LINES} LOC; "
            f"oversized: {violations}",
        )

        # Negative control: an oversized temporary stylesheet must be caught.
        with tempfile.TemporaryDirectory(prefix="stylelint-size-") as tmp_dir:
            oversized = Path(tmp_dir) / "monolith.css"
            oversized.write_text(
                "\n".join(
                    f".c-{i} {{ color: var(--text-main); }}"
                    for i in range(MAX_STYLESHEET_LINES + 5)
                )
                + "\n",
                encoding="utf-8",
            )
            neg_violations = find_oversized_stylesheets(
                Path(tmp_dir), MAX_STYLESHEET_LINES
            )
            self.assertEqual(
                neg_violations,
                [("monolith.css", MAX_STYLESHEET_LINES + 5)],
                "Size-cap helper must report stylesheets exceeding MAX_STYLESHEET_LINES",
            )


if __name__ == "__main__":
    unittest.main()
