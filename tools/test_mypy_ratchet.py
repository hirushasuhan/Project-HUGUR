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

    def test_evaluate_baseline_monotonicity_unit_controls(self) -> None:
        base = {"research/legacy_a.py": 3, "research/legacy_b.py": 1}

        # Unchanged -> PASS
        ok_same, lines_same = check_mypy_ratchet.evaluate_baseline_monotonicity(
            base, dict(base), base_ref="origin/master"
        )
        self.assertTrue(ok_same, "\n".join(lines_same))
        self.assertIn("BASELINE MONOTONICITY VERDICT: PASS", "\n".join(lines_same))

        # Reduced cap + removed 0-error file -> PASS
        ok_dec, lines_dec = check_mypy_ratchet.evaluate_baseline_monotonicity(
            base, {"research/legacy_a.py": 2}, base_ref="origin/master"
        )
        self.assertTrue(ok_dec, "\n".join(lines_dec))
        self.assertIn("promoted to strict 0-error", "\n".join(lines_dec))

        # Raised per-file cap -> FAIL
        ok_inc, lines_inc = check_mypy_ratchet.evaluate_baseline_monotonicity(
            base,
            {"research/legacy_a.py": 4, "research/legacy_b.py": 1},
            base_ref="origin/master",
        )
        self.assertFalse(ok_inc)
        self.assertIn("INFLATED CAPS", "\n".join(lines_inc))
        self.assertIn("BASELINE MONOTONICITY VERDICT: FAIL", "\n".join(lines_inc))

        # Newly added legacy file -> FAIL
        ok_new, lines_new = check_mypy_ratchet.evaluate_baseline_monotonicity(
            base,
            {
                "research/legacy_a.py": 3,
                "research/legacy_b.py": 1,
                "research/new_legacy.py": 1,
            },
            base_ref="origin/master",
        )
        self.assertFalse(ok_new)
        self.assertIn("NEW LEGACY FILES", "\n".join(lines_new))

        # Explicit toolchain upgrade override -> PASS
        ok_auth, lines_auth = check_mypy_ratchet.evaluate_baseline_monotonicity(
            base,
            {
                "research/legacy_a.py": 4,
                "research/legacy_b.py": 1,
                "research/new_legacy.py": 1,
            },
            base_ref="origin/master",
            allow_baseline_increase=True,
        )
        self.assertTrue(ok_auth, "\n".join(lines_auth))
        self.assertIn("AUTHORIZED OVERRIDE", "\n".join(lines_auth))

    @unittest.skipUnless(shutil.which("mypy"), "mypy CLI not installed")
    def test_base_ref_monotonicity_end_to_end_git_repo(self) -> None:
        def _git(cwd: Path, *args: str) -> None:
            proc = subprocess.run(
                ["git", *args],
                cwd=cwd,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"git {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}",
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research").mkdir()
            (root / "tools").mkdir()
            (root / "pyproject.toml").write_text(
                (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            clean_mod = root / "research" / "clean_mod.py"
            legacy_a = root / "research" / "legacy_a.py"
            legacy_b = root / "research" / "legacy_b.py"
            clean_mod.write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
            )
            legacy_a.write_text("x: int = 'bad'\ny: int = 'worse'\n", encoding="utf-8")
            legacy_b.write_text("z: int = 'bad'\n", encoding="utf-8")

            baseline_path = root / "tools" / "mypy_baseline.json"
            self.assertEqual(
                check_mypy_ratchet.main(
                    [
                        "--repo-root",
                        str(root),
                        "--baseline",
                        str(baseline_path),
                        "--update-baseline",
                    ]
                ),
                0,
            )

            _git(root, "init")
            _git(root, "config", "user.email", "test@example.com")
            _git(root, "config", "user.name", "Test User")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "initial baseline")

            # Positive control: unchanged baseline passes --base-ref HEAD
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                0,
            )

            # Negative control 1: raising a per-file cap fails with exit code 1
            data = json.loads(baseline_path.read_text(encoding="utf-8"))
            data["baseline_errors"]["research/legacy_a.py"] = 3
            baseline_path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Positive control: explicit override (--allow-baseline-increase) passes
            self.assertEqual(
                check_mypy_ratchet.main(
                    [
                        "--repo-root",
                        str(root),
                        "--base-ref",
                        "HEAD",
                        "--allow-baseline-increase",
                    ]
                ),
                0,
            )

            # Negative control 2: adding a new legacy file fails with exit code 1
            data["baseline_errors"]["research/legacy_a.py"] = 2
            data["baseline_errors"]["research/clean_mod.py"] = 1
            baseline_path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Positive control: reducing a per-file cap & removing a 0-error file passes
            legacy_a.write_text("x: int = 'bad'\ny: int = 2\n", encoding="utf-8")
            legacy_b.write_text("z: int = 3\n", encoding="utf-8")
            del data["baseline_errors"]["research/clean_mod.py"]
            data["baseline_errors"]["research/legacy_a.py"] = 1
            del data["baseline_errors"]["research/legacy_b.py"]
            baseline_path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                0,
            )

            # Negative control 3: invalid git ref fails closed with exit code 1
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "nonexistent-ref-xyz"]
                ),
                1,
            )

            # Negative control 4: malformed baseline JSON fails closed with exit code 1
            baseline_path.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Negative control 5: negative or non-int cap fails closed with exit code 1
            baseline_path.write_text(
                json.dumps({"baseline_errors": {"research/legacy_a.py": -1}}),
                encoding="utf-8",
            )
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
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
