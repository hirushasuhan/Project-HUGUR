#!/usr/bin/env python3
"""Unit and negative-control tests for the mypy baseline ratchet and expanded Ruff rules."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import check_mypy_ratchet  # noqa: E402


class TestMypyRatchetGate(unittest.TestCase):
    def test_pyproject_has_mypy_config_and_targeted_ruff_rules(self) -> None:
        config = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        selected = set(config["tool"]["ruff"]["lint"]["select"])
        for rule in ("B", "PLE", "PLW", "S314"):
            self.assertIn(rule, selected)

        ignored = set(config["tool"]["ruff"]["lint"]["ignore"])
        for enforced in ("B015", "B023", "B033", "S314"):
            self.assertNotIn(
                enforced, ignored, f"{enforced} must not be globally ignored"
            )

        mypy_cfg = config["tool"]["mypy"]
        self.assertEqual(mypy_cfg["python_version"], "3.12")
        self.assertTrue(mypy_cfg["explicit_package_bases"])

    def test_evaluate_ratchet_passes_at_baseline_and_fails_on_regression(self) -> None:
        prod_files = ["research/clean_mod.py", "research/legacy_mod.py"]
        baseline = {"research/legacy_mod.py": 2}

        # Exact baseline -> PASS
        ok, lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:1: error: a",
                    "research/legacy_mod.py:2: error: b",
                ]
            },
            baseline,
        )
        self.assertTrue(ok, "\n".join(lines))

        # Legacy error removed -> PASS with improvement notice
        ok_imp, imp_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {"research/legacy_mod.py": ["research/legacy_mod.py:1: error: a"]},
            baseline,
        )
        self.assertTrue(ok_imp, "\n".join(imp_lines))
        self.assertIn("IMPROVEMENTS", "\n".join(imp_lines))

        # Synthetic error in strict 0-error clean module -> FAIL
        ok_clean_reg, clean_reg_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {
                "research/clean_mod.py": [
                    "research/clean_mod.py:5: error: bad type [assignment]"
                ],
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:1: error: a",
                    "research/legacy_mod.py:2: error: b",
                ],
            },
            baseline,
        )
        self.assertFalse(ok_clean_reg)
        self.assertIn("STRICT 0-ERROR", "\n".join(clean_reg_lines))

        # Synthetic extra error in legacy module -> FAIL
        ok_leg_reg, leg_reg_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:1: error: a",
                    "research/legacy_mod.py:2: error: b",
                    "research/legacy_mod.py:3: error: c",
                ]
            },
            baseline,
        )
        self.assertFalse(ok_leg_reg)
        self.assertIn("MYPY RATCHET VERDICT: FAIL", "\n".join(leg_reg_lines))

    @unittest.skipUnless(shutil.which("mypy"), "mypy CLI not installed")
    def test_end_to_end_synthetic_repo_ratchet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research").mkdir()
            (root / "tools").mkdir()
            (root / "pyproject.toml").write_text(
                (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            clean_mod = root / "research" / "clean_mod.py"
            legacy_mod = root / "research" / "legacy_mod.py"
            clean_mod.write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
            )
            legacy_mod.write_text("x: int = 'bad'\n", encoding="utf-8")

            baseline_path = root / "tools" / "mypy_baseline.json"
            # Generate baseline
            rc = check_mypy_ratchet.main(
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
            self.assertEqual(data["baseline_errors"], {"research/legacy_mod.py": 1})

            # Passes at baseline
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

            # Fails when synthetic type error introduced in clean file
            clean_mod.write_text(
                "def add(a: int, b: int) -> int:\n    return 'nope'\n", encoding="utf-8"
            )
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Restore clean file and fix legacy error -> passes
            clean_mod.write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
            )
            legacy_mod.write_text("x: int = 1\n", encoding="utf-8")
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_ruff_negative_controls_b015_b023_b033_s314(self) -> None:
        snippet = (
            "import xml.etree.ElementTree as ET\n\n"
            "def bad(x: int) -> None:\n"
            "    x == 1\n"
            "    _s = {'a', 'a'}\n"
            "    fns = []\n"
            "    for i in range(3):\n"
            "        fns.append(lambda: i)\n"
            "    _ = ET.fromstring('<a/>')\n"
        )
        proc = subprocess.run(
            [
                "ruff",
                "check",
                "--stdin-filename",
                "research/_synthetic_bug_probe.py",
                "-",
            ],
            input=snippet,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        combined = proc.stdout + proc.stderr
        for code in ("B015", "B023", "B033", "S314"):
            self.assertIn(
                code, combined, f"Expected {code} in ruff output:\n{combined}"
            )


if __name__ == "__main__":
    unittest.main()
