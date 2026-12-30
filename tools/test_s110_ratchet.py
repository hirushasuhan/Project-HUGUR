#!/usr/bin/env python3
"""Unit and negative-control tests for the Ruff S110/S112 silent-exception ratchet."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import check_s110_ratchet  # noqa: E402

HARDENED_MODULES: tuple[str, ...] = (
    "research/pai_core_bridge.py",
    "research/verify_loop.py",
    "research/sandbox_linux.py",
    "research/multi_agent.py",
)


class TestS110RatchetGate(unittest.TestCase):
    def test_evaluate_ratchet_passes_at_baseline_and_fails_on_regression(self) -> None:
        files = ["research/clean_mod.py", "research/legacy_mod.py"]
        baseline = {"research/legacy_mod.py": 2}

        ok, lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                    "research/legacy_mod.py:10:5: S112 try-except-continue",
                ]
            },
            baseline,
        )
        self.assertTrue(ok, "\n".join(lines))
        self.assertIn("S110/S112 RATCHET VERDICT: PASS", "\n".join(lines))

        ok_imp, imp_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                ]
            },
            baseline,
        )
        self.assertTrue(ok_imp, "\n".join(imp_lines))
        self.assertIn("IMPROVEMENTS", "\n".join(imp_lines))

        ok_clean_reg, clean_reg_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/clean_mod.py": [
                    "research/clean_mod.py:3:5: S110 try-except-pass",
                ],
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                    "research/legacy_mod.py:10:5: S112 try-except-continue",
                ],
            },
            baseline,
        )
        self.assertFalse(ok_clean_reg)
        self.assertIn("STRICT 0-VIOLATION", "\n".join(clean_reg_lines))
        self.assertIn("S110/S112 RATCHET VERDICT: FAIL", "\n".join(clean_reg_lines))

        ok_leg_reg, leg_reg_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                    "research/legacy_mod.py:10:5: S112 try-except-continue",
                    "research/legacy_mod.py:20:5: S110 try-except-pass",
                ]
            },
            baseline,
        )
        self.assertFalse(ok_leg_reg)
        self.assertIn("S110/S112 RATCHET VERDICT: FAIL", "\n".join(leg_reg_lines))

    def test_discover_excludes_frozen_eval_sets_and_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research" / "eval_sets").mkdir(parents=True)
            (root / "research" / "tests").mkdir(parents=True)
            (root / "research" / "prod_mod.py").write_text("x = 1\n", encoding="utf-8")
            (root / "research" / "eval_sets" / "frozen.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            (root / "research" / "tests" / "test_prod.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            discovered = check_s110_ratchet.discover_research_files(root)
            self.assertEqual(discovered, ["research/prod_mod.py"])

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_end_to_end_synthetic_repo_ratchet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research").mkdir()
            (root / "tools").mkdir()

            clean_mod = root / "research" / "clean_mod.py"
            legacy_mod = root / "research" / "legacy_mod.py"
            clean_mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
            legacy_mod.write_text(
                "def old() -> None:\n"
                "    try:\n"
                "        int('x')\n"
                "    except Exception:\n"
                "        pass\n",
                encoding="utf-8",
            )

            baseline_path = root / "tools" / "s110_baseline.json"
            rc = check_s110_ratchet.main(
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
            self.assertEqual(data["baseline_violations"], {"research/legacy_mod.py": 1})

            # Passes at baseline
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

            # Negative control 1: synthetic S110 in clean module -> FAIL
            clean_mod.write_text(
                "def bad() -> None:\n"
                "    try:\n"
                "        int('x')\n"
                "    except Exception:\n"
                "        pass\n",
                encoding="utf-8",
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Restore clean module; Negative control 2: synthetic S112 in legacy module -> FAIL
            clean_mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
            legacy_mod.write_text(
                "def old() -> None:\n"
                "    try:\n"
                "        int('x')\n"
                "    except Exception:\n"
                "        pass\n"
                "    for v in ['a', 'b']:\n"
                "        try:\n"
                "            int(v)\n"
                "        except Exception:\n"
                "            continue\n",
                encoding="utf-8",
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Fix legacy module -> PASS
            legacy_mod.write_text(
                "def old() -> None:\n    return None\n", encoding="utf-8"
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_live_repository_passes_and_hardened_modules_are_strict_zero(self) -> None:
        baseline = check_s110_ratchet.load_baseline()
        for hardened in HARDENED_MODULES:
            self.assertNotIn(
                hardened,
                baseline,
                f"Hardened module {hardened} must be strictly 0-violation (absent from baseline)",
            )
        self.assertEqual(check_s110_ratchet.main([]), 0)

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_ci_gate_runner_s110_ratchet_mode_passes(self) -> None:
        from tools import ci_gate_runner

        self.assertEqual(ci_gate_runner.main(["s110-ratchet"]), 0)


if __name__ == "__main__":
    unittest.main()
