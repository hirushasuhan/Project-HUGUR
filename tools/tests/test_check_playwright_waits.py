#!/usr/bin/env python3
"""Unit tests for tools/check_playwright_waits.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

try:
    from tools import check_playwright_waits as cpw
except ImportError:
    import check_playwright_waits as cpw  # type: ignore[import-not-found,no-redef]

TOOLS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = TOOLS_DIR.parent


class TestCheckPlaywrightWaits(unittest.TestCase):
    def _make_repo(self, files: dict[str, str]) -> tempfile.TemporaryDirectory[str]:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        for rel, content in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return tmp

    def test_head_repository_passes(self) -> None:
        passed, violations, scanned = cpw.audit_playwright_waits(REPO_ROOT)
        self.assertGreater(scanned, 0)
        self.assertTrue(passed, f"Expected HEAD to pass, got violations: {violations}")
        self.assertEqual(violations, [])

    def test_flags_unannotated_wait_for_timeout_and_time_sleep(self) -> None:
        with self._make_repo(
            {
                "desktop/tests/browser/test_sample_ui.py": (
                    "import time\n"
                    "from playwright.sync_api import sync_playwright\n"
                    "def test_bad(page):\n"
                    "    page.wait_for_timeout(200)\n"
                    "    time.sleep(0.1)\n"
                ),
                "research/tests/test_sample_browser.py": (
                    "from time import sleep\n"
                    "from tools.playwright_test_helper import start_playwright_chromium\n"
                    "def test_bad_sleep():\n"
                    "    sleep(0.05)\n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cpw.audit_playwright_waits(Path(tmp))
            self.assertEqual(scanned, 2)
            self.assertFalse(passed)
            self.assertEqual(len(violations), 3)
            self.assertEqual(
                [(v.rel_path, v.line, v.kind) for v in violations],
                [
                    ("research/tests/test_sample_browser.py", 4, "time.sleep"),
                    ("desktop/tests/browser/test_sample_ui.py", 4, "wait_for_timeout"),
                    ("desktop/tests/browser/test_sample_ui.py", 5, "time.sleep"),
                ],
            )

    def test_allows_annotated_exceptions_and_rejects_empty_reason(self) -> None:
        with self._make_repo(
            {
                "desktop/tests/browser/test_annotated.py": (
                    "import time\n"
                    "def test_ok(page):\n"
                    "    page.wait_for_timeout(600)  # allow-fixed-wait: negative timing check for stale response\n"
                    "    time.sleep(0.1)  # allow-fixed-wait: verify poller stays idle\n"
                    "def test_empty(page):\n"
                    "    page.wait_for_timeout(100)  # allow-fixed-wait:\n"
                    "    page.wait_for_timeout(100)  # allow-fixed-wait:   \n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cpw.audit_playwright_waits(Path(tmp))
            self.assertEqual(scanned, 1)
            self.assertFalse(passed)
            self.assertEqual(len(violations), 2)
            self.assertEqual([v.line for v in violations], [6, 7])
            self.assertTrue(
                all("empty allow-fixed-wait reason" in v.kind for v in violations)
            )

    def test_string_literal_marker_does_not_bypass_guard(self) -> None:
        violations = cpw.scan_python_source(
            "desktop/tests/browser/test_fake_marker.py",
            (
                "def test_sneaky(page):\n"
                "    _ = '# allow-fixed-wait: not a real comment'\n"
                "    page.wait_for_timeout(100)\n"
            ),
        )
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].line, 3)

    def test_exempts_mock_http_handler_sleeps_only(self) -> None:
        with self._make_repo(
            {
                "desktop/tests/browser/test_mock_server.py": (
                    "import time\n"
                    "from http.server import BaseHTTPRequestHandler\n"
                    "class MockHandler(BaseHTTPRequestHandler):\n"
                    "    def _delay(self, d):\n"
                    "        time.sleep(d)\n"
                    "    def do_GET(self):\n"
                    "        time.sleep(0.05)\n"
                    "class SubHandler(MockHandler):\n"
                    "    def helper(self):\n"
                    "        time.sleep(0.02)\n"
                    "def test_body():\n"
                    "    time.sleep(0.15)\n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cpw.audit_playwright_waits(Path(tmp))
            self.assertEqual(scanned, 1)
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].line, 12)
            self.assertEqual(violations[0].kind, "time.sleep")

    def test_ignores_non_playwright_research_tests(self) -> None:
        with self._make_repo(
            {
                "research/tests/test_unit_only.py": (
                    "import time\ndef test_unit():\n    time.sleep(0.01)\n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cpw.audit_playwright_waits(Path(tmp))
            self.assertTrue(passed)
            self.assertEqual(violations, [])
            self.assertEqual(scanned, 0)

    def test_reports_syntax_error(self) -> None:
        violations = cpw.scan_python_source(
            "desktop/tests/browser/test_broken.py",
            "def broken(:\n    pass\n",
        )
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].kind, "syntax error")

    def test_cli_main_exit_codes(self) -> None:
        with self._make_repo(
            {
                "desktop/tests/browser/test_clean.py": (
                    "def test_clean(page):\n    page.wait_for_selector('#ready')\n"
                ),
            }
        ) as tmp:
            self.assertEqual(cpw.main(["--repo-root", tmp, "--quiet"]), 0)

        with self._make_repo(
            {
                "desktop/tests/browser/test_dirty.py": (
                    "def test_dirty(page):\n    page.wait_for_timeout(150)\n"
                ),
            }
        ) as tmp:
            self.assertEqual(cpw.main(["--repo-root", tmp, "--quiet"]), 1)

    def test_ci_workflow_and_profile_wiring(self) -> None:
        from tools import ci_gate_runner

        self.assertIn(
            "test_check_playwright_waits.py",
            ci_gate_runner.TOOLS_SUITE_PROFILES["python-lint"],
        )
        desktop_ci = (REPO_ROOT / ".github" / "workflows" / "desktop-ci.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "python tools/ci_gate_runner.py playwright-waits",
            desktop_ci,
        )


if __name__ == "__main__":
    unittest.main()
