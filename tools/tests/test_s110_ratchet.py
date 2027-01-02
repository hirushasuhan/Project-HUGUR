#!/usr/bin/env python3
"""Unit and negative-control tests for the Ruff S110/S112 silent-exception ratchet."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_s110_ratchet  # noqa: E402

HARDENED_MODULES: tuple[str, ...] = (
    "research/pai_core_bridge.py",
    "research/verify_loop.py",
    "research/sandbox_linux.py",
    "research/multi_agent.py",
)


class TestS110RatchetGate(unittest.TestCase):
    def test_evaluate_ratchet_passes_at_baseline_and_fails_on_regression_or_headroom(
        self,
    ) -> None:
        files = ["research/clean_mod.py", "research/legacy_mod.py"]
        baseline = {"research/legacy_mod.py": 2}
        valid_meta: check_s110_ratchet.BaselineMetadata = {
            "production_file_count": 2,
            "clean_file_count": 1,
            "legacy_file_count": 1,
            "total_legacy_violations": 2,
        }

        # Exact baseline -> PASS
        ok, lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                    "research/legacy_mod.py:10:5: S112 try-except-continue",
                ]
            },
            baseline,
            config=check_s110_ratchet.RatchetConfig(baseline_metadata=valid_meta),
        )
        self.assertTrue(ok, "\n".join(lines))
        self.assertIn("S110/S112 RATCHET VERDICT: PASS", "\n".join(lines))

        # Legacy violation removed -> FAIL in default strict headroom mode
        ok_imp_strict, imp_strict_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                ]
            },
            baseline,
            config=check_s110_ratchet.RatchetConfig(baseline_metadata=valid_meta),
        )
        self.assertFalse(ok_imp_strict, "\n".join(imp_strict_lines))
        self.assertIn("STALE HEADROOM", "\n".join(imp_strict_lines))
        self.assertIn("S110/S112 RATCHET VERDICT: FAIL", "\n".join(imp_strict_lines))

        # Legacy violation removed -> PASS when strict_headroom=False
        ok_imp_allow, imp_allow_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                ]
            },
            baseline,
            config=check_s110_ratchet.RatchetConfig(
                strict_headroom=False,
                baseline_metadata=valid_meta,
            ),
        )
        self.assertTrue(ok_imp_allow, "\n".join(imp_allow_lines))
        self.assertIn("IMPROVEMENTS", "\n".join(imp_allow_lines))

        # Stale header count drift -> FAIL in strict mode
        stale_meta: check_s110_ratchet.BaselineMetadata = {
            "production_file_count": 1,
            "clean_file_count": 0,
            "legacy_file_count": 1,
            "total_legacy_violations": 2,
        }
        ok_hdr, hdr_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                    "research/legacy_mod.py:10:5: S112 try-except-continue",
                ]
            },
            baseline,
            config=check_s110_ratchet.RatchetConfig(baseline_metadata=stale_meta),
        )
        self.assertFalse(ok_hdr, "\n".join(hdr_lines))
        self.assertIn("STALE BASELINE HEADER", "\n".join(hdr_lines))

        # Stale baseline entry for deleted file -> FAIL in strict mode
        ok_stale_entry, stale_entry_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                    "research/legacy_mod.py:10:5: S112 try-except-continue",
                ]
            },
            {"research/legacy_mod.py": 2, "research/deleted_mod.py": 1},
        )
        self.assertFalse(ok_stale_entry, "\n".join(stale_entry_lines))
        self.assertIn("STALE BASELINE ENTRIES", "\n".join(stale_entry_lines))
        self.assertIn("1 removed baseline violation(s)", "\n".join(stale_entry_lines))

        # Combined improvement + stale entry keeps headroom points separate from removed file debt
        ok_combo, combo_lines = check_s110_ratchet.evaluate_ratchet(
            files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:4:5: S110 try-except-pass",
                ]
            },
            {"research/legacy_mod.py": 2, "research/deleted_mod.py": 3},
        )
        combo_text = "\n".join(combo_lines)
        self.assertFalse(ok_combo, combo_text)
        self.assertIn("1 file(s), 1 headroom point(s) below baseline", combo_text)
        self.assertIn("1 file(s), 3 removed baseline violation(s)", combo_text)

        # Synthetic violation in strict 0-violation clean module -> FAIL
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

        # Synthetic extra violation in legacy module -> FAIL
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

    def test_parse_baseline_json_fail_closed_validation(self) -> None:
        self.assertEqual(
            check_s110_ratchet.parse_baseline_json(
                json.dumps(
                    {
                        "baseline_violations": {
                            "research\\legacy_mod.py": 2,
                            "research/zero_mod.py": 0,
                        }
                    }
                )
            ),
            {"research/legacy_mod.py": 2},
        )
        for bad_payload in (
            "[]",
            "{}",
            json.dumps({"baseline_violations": []}),
            json.dumps({"baseline_violations": {"research/a.py": -1}}),
            json.dumps({"baseline_violations": {"research/a.py": True}}),
            json.dumps({"baseline_violations": {"research/a.py": "1"}}),
        ):
            with self.subTest(bad_payload=bad_payload):
                with self.assertRaises(ValueError):
                    check_s110_ratchet.parse_baseline_json(bad_payload)

    def test_evaluate_baseline_monotonicity_unit_controls(self) -> None:
        base = {"research/legacy_a.py": 3, "research/legacy_b.py": 1}

        # Unchanged -> PASS
        ok_same, lines_same = check_s110_ratchet.evaluate_baseline_monotonicity(
            base, dict(base), base_ref="origin/master"
        )
        self.assertTrue(ok_same, "\n".join(lines_same))
        self.assertIn("BASELINE MONOTONICITY VERDICT: PASS", "\n".join(lines_same))

        # Reduced cap + removed 0-violation file -> PASS
        ok_dec, lines_dec = check_s110_ratchet.evaluate_baseline_monotonicity(
            base, {"research/legacy_a.py": 2}, base_ref="origin/master"
        )
        self.assertTrue(ok_dec, "\n".join(lines_dec))
        self.assertIn("promoted to strict 0-violation", "\n".join(lines_dec))

        # Raised per-file cap -> FAIL
        ok_inc, lines_inc = check_s110_ratchet.evaluate_baseline_monotonicity(
            base,
            {"research/legacy_a.py": 4, "research/legacy_b.py": 1},
            base_ref="origin/master",
        )
        self.assertFalse(ok_inc)
        self.assertIn("INFLATED CAPS", "\n".join(lines_inc))
        self.assertIn("BASELINE MONOTONICITY VERDICT: FAIL", "\n".join(lines_inc))

        # Newly added legacy file -> FAIL
        ok_new, lines_new = check_s110_ratchet.evaluate_baseline_monotonicity(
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
        ok_auth, lines_auth = check_s110_ratchet.evaluate_baseline_monotonicity(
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

    def test_discover_excludes_frozen_eval_sets_and_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research" / "eval_sets").mkdir(parents=True)
            (root / "research" / "tests").mkdir(parents=True)
            (root / "desktop" / "tests").mkdir(parents=True)
            (root / "packaging").mkdir(parents=True)
            (root / "tools" / "tests").mkdir(parents=True)
            (root / "tools" / "corpus" / "frozen_snapshot").mkdir(parents=True)
            (root / "research" / "prod_mod.py").write_text("x = 1\n", encoding="utf-8")
            (root / "desktop" / "prod_desktop.py").write_text(
                "x = 2\n", encoding="utf-8"
            )
            (root / "packaging" / "build_pkg.py").write_text(
                "x = 3\n", encoding="utf-8"
            )
            (root / "tools" / "helper_tool.py").write_text("x = 4\n", encoding="utf-8")
            (root / "research" / "eval_sets" / "frozen.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            (root / "research" / "tests" / "test_prod.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            (root / "desktop" / "tests" / "test_desktop.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            (root / "tools" / "tests" / "test_tool.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            (root / "tools" / "test_inline.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            (root / "tools" / "corpus" / "frozen_snapshot" / "snap.py").write_text(
                "try:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8"
            )
            discovered = check_s110_ratchet.discover_production_files(root)
            self.assertEqual(
                discovered,
                [
                    "desktop/prod_desktop.py",
                    "packaging/build_pkg.py",
                    "research/prod_mod.py",
                    "tools/helper_tool.py",
                ],
            )
            self.assertEqual(
                check_s110_ratchet.discover_research_files(root), discovered
            )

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

            # Fix legacy module -> strict headroom gap fails default check
            legacy_mod.write_text(
                "def old() -> None:\n    return None\n", encoding="utf-8"
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Passes with --allow-headroom
            self.assertEqual(
                check_s110_ratchet.main(
                    [
                        "--repo-root",
                        str(root),
                        "--baseline",
                        str(baseline_path),
                        "--allow-headroom",
                    ]
                ),
                0,
            )

            # Updating baseline locks in the improvement and passes strict check again
            self.assertEqual(
                check_s110_ratchet.main(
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
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

            # Drifted header count fails strict check
            tampered = json.loads(baseline_path.read_text(encoding="utf-8"))
            tampered["production_file_count"] = 999
            baseline_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Negative control: clean desktop/packaging/tools modules reject new S110 violations
            (root / "desktop").mkdir()
            (root / "packaging").mkdir()
            desktop_clean = root / "desktop" / "clean_desk.py"
            pkg_clean = root / "packaging" / "clean_pkg.py"
            tool_clean = root / "tools" / "clean_tool.py"
            for mod in (desktop_clean, pkg_clean, tool_clean):
                mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
            self.assertEqual(
                check_s110_ratchet.main(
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
            for mod in (desktop_clean, pkg_clean, tool_clean):
                mod.write_text(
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
                    f"Expected S110 failure for {mod}",
                )
                mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_base_ref_monotonicity_end_to_end_git_repo(self) -> None:
        git_env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_CONFIG_")
        }
        env_patch = patch.dict(os.environ, git_env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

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

            clean_mod = root / "research" / "clean_mod.py"
            legacy_a = root / "research" / "legacy_a.py"
            legacy_b = root / "research" / "legacy_b.py"
            clean_mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
            legacy_a.write_text(
                "def a() -> None:\n"
                "    try:\n"
                "        int('x')\n"
                "    except Exception:\n"
                "        pass\n"
                "    try:\n"
                "        int('y')\n"
                "    except Exception:\n"
                "        pass\n",
                encoding="utf-8",
            )
            legacy_b.write_text(
                "def b() -> None:\n"
                "    try:\n"
                "        int('z')\n"
                "    except Exception:\n"
                "        pass\n",
                encoding="utf-8",
            )

            baseline_path = root / "tools" / "s110_baseline.json"
            self.assertEqual(
                check_s110_ratchet.main(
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
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                0,
            )

            # Negative control 1: raising a per-file cap fails with exit code 1
            data = json.loads(baseline_path.read_text(encoding="utf-8"))
            data["baseline_violations"]["research/legacy_a.py"] = 3
            baseline_path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Positive control: explicit override (--allow-baseline-increase) passes
            # (pass --allow-headroom since live legacy_a.py still has 2 violations vs cap 3)
            self.assertEqual(
                check_s110_ratchet.main(
                    [
                        "--repo-root",
                        str(root),
                        "--base-ref",
                        "HEAD",
                        "--allow-baseline-increase",
                        "--allow-headroom",
                    ]
                ),
                0,
            )

            # Negative control 2: adding a new legacy file fails with exit code 1
            data["baseline_violations"]["research/legacy_a.py"] = 2
            data["baseline_violations"]["research/clean_mod.py"] = 1
            baseline_path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Positive control: reducing a per-file cap & removing a 0-violation file passes
            legacy_a.write_text(
                "def a() -> None:\n"
                "    try:\n"
                "        int('x')\n"
                "    except Exception:\n"
                "        pass\n",
                encoding="utf-8",
            )
            legacy_b.write_text("def b() -> int:\n    return 1\n", encoding="utf-8")
            self.assertEqual(
                check_s110_ratchet.main(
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
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                0,
            )

            # Negative control 3: invalid git ref fails closed with exit code 1
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "nonexistent-ref-xyz"]
                ),
                1,
            )

            # Negative control 4: empty git ref fails closed with exit code 1
            self.assertEqual(
                check_s110_ratchet.main(["--repo-root", str(root), "--base-ref", ""]),
                1,
            )

            # Negative control 5: malformed baseline JSON fails closed with exit code 1
            baseline_path.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Negative control 6: negative or non-int cap fails closed with exit code 1
            baseline_path.write_text(
                json.dumps({"baseline_violations": {"research/legacy_a.py": -1}}),
                encoding="utf-8",
            )
            self.assertEqual(
                check_s110_ratchet.main(
                    ["--repo-root", str(root), "--base-ref", "HEAD"]
                ),
                1,
            )

            # Negative control 7: traversal or empty path segments fail closed
            for bad_path in (
                "",
                "../tools/s110_baseline.json",
                "tools/../tools/s110_baseline.json",
                "tools/./s110_baseline.json",
                "tools//s110_baseline.json",
            ):
                with self.assertRaises(RuntimeError):
                    check_s110_ratchet.load_baseline_from_git_ref(
                        "HEAD", baseline_rel_path=bad_path, repo_root=root
                    )

            # Negative control 8: invalid UTF-8 baseline committed at base ref fails closed
            baseline_path.write_bytes(b"\xff\xfe{invalid utf-8")
            _git(root, "add", "tools/s110_baseline.json")
            _git(root, "commit", "-m", "corrupt utf-8 baseline")
            with self.assertRaises(UnicodeDecodeError):
                check_s110_ratchet.load_baseline_from_git_ref("HEAD", repo_root=root)

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_live_repository_passes_and_hardened_modules_are_strict_zero(self) -> None:
        baseline = check_s110_ratchet.load_baseline()
        for hardened in HARDENED_MODULES:
            self.assertNotIn(
                hardened,
                baseline,
                f"Hardened module {hardened} must be strictly 0-violation (absent from baseline)",
            )
        for root_prefix in ("research/", "desktop/", "packaging/", "tools/"):
            self.assertTrue(
                any(k.startswith(root_prefix) for k in baseline),
                f"Expected legacy baseline coverage under {root_prefix}",
            )
        self.assertEqual(check_s110_ratchet.main([]), 0)


if __name__ == "__main__":
    unittest.main()
