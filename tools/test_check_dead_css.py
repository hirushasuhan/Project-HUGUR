"""Unit and negative-control tests for tools/check_dead_css.py."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "tools"
WINDOWS_CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-ci.yml"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_dead_css  # noqa: E402
import ci_gate_runner  # noqa: E402


class TestCheckDeadCss(unittest.TestCase):
    """Verify dead-CSS detection, allowlist handling, CLI behavior, and CI wiring."""

    def test_flags_orphaned_standalone_and_shared_selectors(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-neg-") as tmp:
            root = Path(tmp)
            styles_dir = root / "styles"
            source_dir = root / "ui"
            styles_dir.mkdir()
            source_dir.mkdir()

            (source_dir / "index.html").write_text(
                '<div class="live-card"><span>ok</span></div>\n',
                encoding="utf-8",
            )
            (styles_dir / "app.css").write_text(
                "@layer components {\n"
                "  .live-card { color: var(--text-main); }\n"
                "  .orphaned-standalone { color: var(--text-muted); }\n"
                "  .live-card,\n"
                "  .orphaned-sibling {\n"
                "    padding: 8px;\n"
                "  }\n"
                "  @media (max-width: 768px) {\n"
                "    .orphaned-media { display: none; }\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )

            findings = check_dead_css.scan_dead_css(
                styles_dir, source_dir, repo_root=root
            )
            self.assertEqual(
                [(f.rel_path, f.line, f.class_name) for f in findings],
                [
                    ("styles/app.css", 3, "orphaned-standalone"),
                    ("styles/app.css", 5, "orphaned-sibling"),
                    ("styles/app.css", 9, "orphaned-media"),
                ],
            )

    def test_allows_referenced_and_allowlisted_classes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-pos-") as tmp:
            root = Path(tmp)
            styles_dir = root / "styles"
            source_dir = root / "ui"
            styles_dir.mkdir()
            source_dir.mkdir()

            (source_dir / "index.html").write_text(
                '<div class="referenced-html"></div>\n',
                encoding="utf-8",
            )
            (source_dir / "app.js").write_text(
                'el.classList.add("referenced-js");\n',
                encoding="utf-8",
            )
            (styles_dir / "ok.css").write_text(
                "/* .commented-out-dead-class { display: none; } */\n"
                "@keyframes pulse { 0% { opacity: 0.5; } 100% { opacity: 1; } }\n"
                ".referenced-html { color: var(--text-main); }\n"
                ".referenced-js[data-ext='.not-a-class'] { opacity: 1; }\n"
                ".hljs-keyword,\n"
                ".hljs-title\\.function_,\n"
                ".hljs-title\\.class_ { color: var(--syntax-title); }\n"
                ".openui-table { width: 100%; }\n"
                ".katex-display { margin: 0; }\n"
                ".toast-success { border-left: 3px solid var(--accent-green); }\n"
                ".level-ERROR { color: var(--accent-red); }\n"
                ".in_progress { color: var(--accent-green); }\n"
                ".interactive-target-min:not(.target-size-exempt) { min-height: 24px; }\n",
                encoding="utf-8",
            )

            findings = check_dead_css.scan_dead_css(
                styles_dir, source_dir, repo_root=root
            )
            self.assertEqual(findings, [])

    def test_ignores_vendored_js_when_collecting_references(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-vendor-") as tmp:
            root = Path(tmp)
            styles_dir = root / "styles"
            source_dir = root / "ui"
            vendor_dir = source_dir / "assets" / "vendor"
            styles_dir.mkdir()
            vendor_dir.mkdir(parents=True)

            # A class mentioned only inside assets/vendor/ must still be flagged
            # unless it is explicitly allowlisted.
            (vendor_dir / "lib.js").write_text(
                'const cls = "only-in-vendor";\n',
                encoding="utf-8",
            )
            (styles_dir / "app.css").write_text(
                ".only-in-vendor { color: var(--text-main); }\n",
                encoding="utf-8",
            )

            findings = check_dead_css.scan_dead_css(
                styles_dir, source_dir, repo_root=root
            )
            self.assertEqual(
                [(f.rel_path, f.line, f.class_name) for f in findings],
                [("styles/app.css", 1, "only-in-vendor")],
            )

    def test_cli_passes_on_repository_and_fails_on_orphaned_fixture(self) -> None:
        proc_ok = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "check_dead_css.py")],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(
            proc_ok.returncode,
            0,
            f"Expected dead-CSS check to pass on repo, got exit {proc_ok.returncode}:\n"
            f"stdout={proc_ok.stdout}\nstderr={proc_ok.stderr}",
        )

        with tempfile.TemporaryDirectory(prefix="dead-css-cli-") as tmp:
            root = Path(tmp)
            styles_dir = root / "desktop" / "ui" / "styles"
            source_dir = root / "desktop" / "ui"
            styles_dir.mkdir(parents=True)
            (source_dir / "index.html").write_text(
                '<main class="active-root"></main>\n',
                encoding="utf-8",
            )
            (styles_dir / "broken.css").write_text(
                ".active-root { display: block; }\n"
                ".stale-orphaned-widget { display: flex; }\n",
                encoding="utf-8",
            )

            proc_fail = subprocess.run(
                [
                    sys.executable,
                    str(TOOLS_DIR / "check_dead_css.py"),
                    "--repo-root",
                    str(root),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(
                proc_fail.returncode,
                1,
                f"Expected exit 1 for orphaned fixture, got {proc_fail.returncode}",
            )
            self.assertIn(
                "desktop/ui/styles/broken.css:2: .stale-orphaned-widget",
                proc_fail.stderr,
            )
            self.assertEqual(
                ci_gate_runner.run_dead_css_gate(repo_root=root),
                1,
                "Expected ci_gate_runner.run_dead_css_gate to fail on orphaned fixture",
            )

        self.assertEqual(
            ci_gate_runner.main(["dead-css"]),
            0,
            "Expected ci_gate_runner.py dead-css to pass on live repository",
        )

    def test_ci_wiring_runs_dead_css_check_and_unit_tests_in_ui_stylelint(self) -> None:
        self.assertIn(
            "test_check_dead_css.py",
            ci_gate_runner.TOOLS_SUITE_PROFILES["ui-stylelint"],
            "test_check_dead_css.py must be registered in TOOLS_SUITE_PROFILES['ui-stylelint']",
        )

        workflow_text = WINDOWS_CI_WORKFLOW.read_text(encoding="utf-8")
        job_match = re.search(
            r"(?ms)^  ui-stylelint:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)",
            workflow_text,
        )
        self.assertIsNotNone(job_match, "ui-stylelint job not found in windows-ci.yml")
        job_block = job_match.group(1)
        self.assertIn(
            "python3 tools/ci_gate_runner.py dead-css",
            job_block,
            "ui-stylelint job must run python3 tools/ci_gate_runner.py dead-css",
        )
        self.assertIn(
            "python3 tools/ci_gate_runner.py tools-suite --profile ui-stylelint",
            job_block,
            "ui-stylelint job must run tools-suite --profile ui-stylelint",
        )


if __name__ == "__main__":
    unittest.main()
