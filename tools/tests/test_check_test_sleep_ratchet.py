#!/usr/bin/env python3
"""Unit and negative-control tests for the non-browser test time.sleep() AST ratchet."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_test_sleep_ratchet  # noqa: E402

CLEANED_SUITES: tuple[str, ...] = (
    "research/tests/test_fact_checker_parallel.py",
    "research/tests/test_mcp_studio_config.py",
    "research/tests/test_runtime_telemetry.py",
    "tests/test_desktop_launcher.py",
)


class TestSleepRatchetGate(unittest.TestCase):
    def test_scan_python_source_detects_direct_and_aliased_sleeps(self) -> None:
        src = (
            "import time\n"
            "import time as t\n"
            "from time import sleep as snooze\n"
            "def test_bad():\n"
            "    time.sleep(0.1)\n"
            "    t.sleep(0.2)\n"
            "    snooze(0.3)\n"
        )
        hits = check_test_sleep_ratchet.scan_python_source("tests/test_bad.py", src)
        self.assertEqual(len(hits), 3)
        self.assertIn("time.sleep()", hits[0])
        self.assertIn("t.sleep()", hits[1])
        self.assertIn("snooze()", hits[2])

    def test_scan_python_source_ignores_string_embedded_subprocess_scripts(
        self,
    ) -> None:
        src = (
            "import subprocess\n"
            "import sys\n"
            "import time\n"
            "def test_subprocess_helper():\n"
            "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "    _comment = '# time.sleep(1.0)'\n"
        )
        hits = check_test_sleep_ratchet.scan_python_source("tests/test_sub.py", src)
        self.assertEqual(hits, [])

    def test_discover_excludes_browser_tests_and_eval_sets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research" / "tests").mkdir(parents=True)
            (root / "research" / "eval_sets").mkdir(parents=True)
            (root / "desktop" / "tests" / "browser").mkdir(parents=True)
            (root / "tests").mkdir(parents=True)

            (root / "research" / "tests" / "test_unit.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            (root / "research" / "tests" / "test_playwright_ui.py").write_text(
                "from playwright.sync_api import sync_playwright\n"
                "import time\n"
                "def test_ui():\n"
                "    time.sleep(0.5)\n",
                encoding="utf-8",
            )
            (
                root / "desktop" / "tests" / "browser" / "test_browser_a11y.py"
            ).write_text(
                "import time\ndef test_a11y():\n    time.sleep(0.5)\n",
                encoding="utf-8",
            )
            (root / "research" / "eval_sets" / "test_frozen.py").write_text(
                "import time\ntime.sleep(1)\n", encoding="utf-8"
            )
            (root / "tests" / "test_root_unit.py").write_text(
                "x = 2\n", encoding="utf-8"
            )

            discovered = check_test_sleep_ratchet.discover_non_browser_test_files(root)
            self.assertEqual(
                discovered,
                [
                    "research/tests/test_unit.py",
                    "tests/test_root_unit.py",
                ],
            )

    def test_evaluate_ratchet_passes_at_baseline_and_fails_on_regression(self) -> None:
        files = ["tests/test_clean.py", "tests/test_legacy.py"]
        baseline = {"tests/test_legacy.py": 2}

        ok, lines = check_test_sleep_ratchet.evaluate_ratchet(
            files,
            {
                "tests/test_legacy.py": [
                    "tests/test_legacy.py:5:5: direct time.sleep() call",
                    "tests/test_legacy.py:12:5: direct time.sleep() call",
                ]
            },
            baseline,
        )
        self.assertTrue(ok, "\n".join(lines))
        self.assertIn("TEST SLEEP RATCHET VERDICT: PASS", "\n".join(lines))

        ok_imp, imp_lines = check_test_sleep_ratchet.evaluate_ratchet(
            files,
            {
                "tests/test_legacy.py": [
                    "tests/test_legacy.py:5:5: direct time.sleep() call",
                ]
            },
            baseline,
        )
        self.assertTrue(ok_imp, "\n".join(imp_lines))
        self.assertIn("IMPROVEMENTS", "\n".join(imp_lines))

        # Negative control 1: new time.sleep() in clean file -> FAIL
        ok_clean_reg, clean_reg_lines = check_test_sleep_ratchet.evaluate_ratchet(
            files,
            {
                "tests/test_clean.py": [
                    "tests/test_clean.py:3:5: direct time.sleep() call",
                ],
                "tests/test_legacy.py": [
                    "tests/test_legacy.py:5:5: direct time.sleep() call",
                    "tests/test_legacy.py:12:5: direct time.sleep() call",
                ],
            },
            baseline,
        )
        self.assertFalse(ok_clean_reg)
        self.assertIn("STRICT 0-SLEEP", "\n".join(clean_reg_lines))
        self.assertIn("TEST SLEEP RATCHET VERDICT: FAIL", "\n".join(clean_reg_lines))

        # Negative control 2: extra time.sleep() in legacy file -> FAIL
        ok_leg_reg, leg_reg_lines = check_test_sleep_ratchet.evaluate_ratchet(
            files,
            {
                "tests/test_legacy.py": [
                    "tests/test_legacy.py:5:5: direct time.sleep() call",
                    "tests/test_legacy.py:12:5: direct time.sleep() call",
                    "tests/test_legacy.py:20:5: direct time.sleep() call",
                ]
            },
            baseline,
        )
        self.assertFalse(ok_leg_reg)
        self.assertIn("TEST SLEEP RATCHET VERDICT: FAIL", "\n".join(leg_reg_lines))

    def test_end_to_end_synthetic_repo_ratchet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            (root / "tools").mkdir()

            clean_test = root / "tests" / "test_clean.py"
            legacy_test = root / "tests" / "test_legacy.py"
            clean_test.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
            legacy_test.write_text(
                "import time\ndef test_old():\n    time.sleep(0.05)\n",
                encoding="utf-8",
            )

            baseline_path = root / "tools" / "test_sleep_baseline.json"
            rc = check_test_sleep_ratchet.main(
                [
                    "--repo-root",
                    str(root),
                    "--baseline",
                    str(baseline_path),
                    "--update-baseline",
                ]
            )
            self.assertEqual(rc, 0)
            data = json.loads(baseline_path.read_text(encoding="utf-8"))
            self.assertEqual(data["baseline_sleeps"], {"tests/test_legacy.py": 1})

            # Passes at baseline
            self.assertEqual(
                check_test_sleep_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

            # Negative control: adding time.sleep() to clean test fails closed
            clean_test.write_text(
                "import time\ndef test_ok():\n    time.sleep(0.01)\n",
                encoding="utf-8",
            )
            self.assertEqual(
                check_test_sleep_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

    def test_live_repository_passes_and_cleaned_suites_are_strict_zero(self) -> None:
        baseline = check_test_sleep_ratchet.load_baseline()
        for cleaned in CLEANED_SUITES:
            self.assertNotIn(
                cleaned,
                baseline,
                f"Cleaned suite {cleaned} must be strictly 0-sleep (absent from baseline)",
            )
        # String-embedded subprocess sleeps in test_release_slots_and_bridge_lifecycle.py
        # must not be flagged as direct AST time.sleep() calls.
        bridge_lifecycle_path = (
            REPO_ROOT
            / "research"
            / "tests"
            / "test_release_slots_and_bridge_lifecycle.py"
        )
        bridge_hits = check_test_sleep_ratchet.scan_python_source(
            "research/tests/test_release_slots_and_bridge_lifecycle.py",
            bridge_lifecycle_path.read_text(encoding="utf-8"),
        )
        for hit in bridge_hits:
            self.assertNotIn(":885:", hit)
            self.assertNotIn(":888:", hit)
            self.assertNotIn(":937:", hit)

        self.assertEqual(check_test_sleep_ratchet.main([]), 0)


if __name__ == "__main__":
    unittest.main()
