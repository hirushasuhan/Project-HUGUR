"""Unit and negative-control tests for the Desktop UI dead-CSS regression gate."""

from __future__ import annotations

import io
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tools import check_dead_css, ci_gate_runner  # noqa: E402

WINDOWS_CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-ci.yml"


def _write_fixture(root: Path, rel_path: str, content: str) -> Path:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


class TestCheckDeadCss(unittest.TestCase):
    """Verify orphaned CSS detection, allowlists, negative controls, and CI wiring."""

    def test_negative_control_fails_on_unreferenced_class_selector(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-neg-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            _write_fixture(
                tmp_root,
                "desktop/ui/index.html",
                '<div class="live-card">Hello</div>\n',
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/styles/components.css",
                "@layer components {\n"
                "  .live-card { color: var(--text-main); }\n"
                "  .orphaned-legacy-widget { display: flex; }\n"
                "}\n",
            )

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = check_dead_css.main(["--repo-root", str(tmp_root)])

            self.assertEqual(rc, 1)
            self.assertIn(
                "desktop/ui/styles/components.css:3: unreferenced CSS class .orphaned-legacy-widget",
                stdout_buf.getvalue(),
            )
            self.assertIn("FAIL: Found 1 orphaned CSS class(es)", stderr_buf.getvalue())

    def test_negative_control_css_custom_property_does_not_mask_orphaned_class(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-var-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            _write_fixture(
                tmp_root,
                "desktop/ui/app.js",
                'el.style.color = "var(--text-main)";\n',
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/styles/components.css",
                ".text-main { color: var(--text-main); }\n",
            )

            orphaned = check_dead_css.find_orphaned_css_classes(repo_root=tmp_root)
            self.assertEqual(len(orphaned), 1)
            self.assertEqual(orphaned[0].class_name, "text-main")
            self.assertEqual(orphaned[0].line, 1)

    def test_negative_control_compound_selector_flags_dead_modifier(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-compound-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            _write_fixture(
                tmp_root,
                "desktop/ui/index.html",
                '<td class="live-cell">ok</td>\n',
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/styles/views/security_diagnostics.css",
                "tbody td.live-cell.diag-level-warn { color: var(--accent-amber); }\n",
            )

            orphaned = check_dead_css.find_orphaned_css_classes(repo_root=tmp_root)
            self.assertEqual(
                [item.class_name for item in orphaned], ["diag-level-warn"]
            )

    def test_positive_control_passes_referenced_and_allowlisted_classes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-pos-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            _write_fixture(
                tmp_root,
                "desktop/ui/index.html",
                '<div class="live-panel"></div>\n',
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/modules/view.js",
                'panel.classList.add("is-ready");\n',
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/styles/views/chat.css",
                "@layer views {\n"
                "  .live-panel.is-ready { display: block; }\n"
                "  .openui-table { width: 100%; }\n"
                "  .katex-display { margin: 0; }\n"
                "  .hljs-keyword, .hljs-title\\.function_ { font-weight: 600; }\n"
                "  .toast-success, .level-WARN { color: var(--accent-green); }\n"
                "  .office-ticket-status.in_progress { color: var(--accent-green); }\n"
                "  .code-exec-status.is-ok { color: var(--accent-green); }\n"
                "}\n",
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/modules/office.js",
                'const el = document.querySelector(".office-ticket-status");\n'
                'const status = document.querySelector(".code-exec-status");\n',
            )

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = check_dead_css.main(["--repo-root", str(tmp_root)])

            self.assertEqual(
                rc,
                0,
                f"Unexpected failure: {stdout_buf.getvalue()} {stderr_buf.getvalue()}",
            )
            self.assertIn(
                "PASS: Zero orphaned CSS classes found", stdout_buf.getvalue()
            )

    def test_negative_control_ignores_vendored_js_references(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dead-css-vendor-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            _write_fixture(
                tmp_root,
                "desktop/ui/assets/vendor/lib.js",
                'const cls = "only-in-vendor";\n',
            )
            _write_fixture(
                tmp_root,
                "desktop/ui/styles/components.css",
                ".only-in-vendor { color: var(--text-main); }\n",
            )

            orphaned = check_dead_css.find_orphaned_css_classes(repo_root=tmp_root)
            self.assertEqual(
                [(item.rel_path, item.line, item.class_name) for item in orphaned],
                [("desktop/ui/styles/components.css", 1, "only-in-vendor")],
            )

    def test_repository_has_zero_orphaned_css_classes(self) -> None:
        orphaned = check_dead_css.find_orphaned_css_classes(repo_root=REPO_ROOT)
        self.assertEqual(
            orphaned,
            [],
            "Repository contains orphaned CSS classes: "
            + ", ".join(
                f"{o.rel_path}:{o.line}:.{o.class_name}" for o in orphaned[:10]
            ),
        )

    def test_ci_wiring_in_windows_ci_and_ci_gate_runner(self) -> None:
        workflow_text = WINDOWS_CI_WORKFLOW.read_text(encoding="utf-8")
        job_match = re.search(
            r"(?ms)^  ui-stylelint:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)",
            workflow_text,
        )
        self.assertIsNotNone(job_match, "ui-stylelint job not found in windows-ci.yml")
        assert job_match is not None
        job_block = job_match.group(1)

        self.assertIn(
            "python3 tools/check_dead_css.py",
            job_block,
            "ui-stylelint job must run tools/check_dead_css.py",
        )
        self.assertIn(
            "test_check_dead_css.py",
            ci_gate_runner.TOOLS_SUITE_PROFILES["ui-stylelint"],
            "tools/ci_gate_runner.py ui-stylelint profile must include test_check_dead_css.py",
        )


if __name__ == "__main__":
    unittest.main()
