#!/usr/bin/env python3
"""Unit and negative-control tests for the mypy baseline ratchet and expanded Ruff rules."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_mypy_ratchet  # noqa: E402


def _require_mypy_tests() -> bool:
    return os.environ.get("HUGUR_REQUIRE_MYPY_TESTS", "").strip() == "1"


def _should_run_mypy_tests() -> bool:
    return bool(shutil.which("mypy")) or _require_mypy_tests()


def _require_ruff_tests() -> bool:
    return os.environ.get("HUGUR_REQUIRE_RUFF_TESTS", "").strip() == "1"


def _should_run_ruff_tests() -> bool:
    return bool(shutil.which("ruff")) or _require_ruff_tests()


_MYPY_SKIP_REASON = (
    "mypy CLI not installed (set HUGUR_REQUIRE_MYPY_TESTS=1 to fail closed)"
)
_RUFF_SKIP_REASON = (
    "ruff CLI not installed (set HUGUR_REQUIRE_RUFF_TESTS=1 to fail closed)"
)


class TestMypyRatchetGate(unittest.TestCase):
    def _require_mypy_exe(self) -> str:
        mypy_exe = shutil.which("mypy")
        self.assertIsNotNone(mypy_exe, _MYPY_SKIP_REASON)
        assert mypy_exe is not None
        return mypy_exe

    def _run_ruff_check(
        self, probe_path: str, snippet: str
    ) -> subprocess.CompletedProcess[str]:
        ruff_exe = shutil.which("ruff")
        self.assertIsNotNone(ruff_exe, _RUFF_SKIP_REASON)
        assert ruff_exe is not None
        return subprocess.run(
            [
                ruff_exe,
                "check",
                "--stdin-filename",
                probe_path,
                "-",
            ],
            input=snippet,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_mypy_target_platform_is_stable_across_hosts(self) -> None:
        with (
            patch.object(check_mypy_ratchet.shutil, "which", return_value="mypy"),
            patch.object(check_mypy_ratchet.subprocess, "run") as run,
        ):
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            check_mypy_ratchet.run_mypy(["research/config.py"], repo_root=REPO_ROOT)
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("--platform") + 1], "linux")

    def test_pyproject_has_mypy_config_and_targeted_ruff_rules(self) -> None:
        config = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        selected = set(config["tool"]["ruff"]["lint"]["select"])
        for rule in ("B", "PLE", "PLW", "S314"):
            self.assertIn(rule, selected)

        ignored = set(config["tool"]["ruff"]["lint"]["ignore"])
        for enforced in (
            "B007",
            "B009",
            "B010",
            "B015",
            "B017",
            "B023",
            "B033",
            "B904",
            "B905",
            "PLW0602",
            "PLW1510",
            "PLW1641",
            "PLW2901",
            "PLW3301",
            "S314",
        ):
            self.assertNotIn(
                enforced, ignored, f"{enforced} must not be globally ignored"
            )
        self.assertIn("PLW0603", ignored)
        self.assertNotIn("PLW0108", ignored)

        mypy_cfg = config["tool"]["mypy"]
        self.assertEqual(mypy_cfg["python_version"], "3.12")
        self.assertTrue(mypy_cfg["explicit_package_bases"])
        for override in mypy_cfg.get("overrides", []):
            modules = override.get("module", [])
            if isinstance(modules, str):
                modules = [modules]
            self.assertNotIn(
                "desktop.bridge.*",
                modules,
                "Stale desktop.bridge.* mypy name-defined override must remain removed",
            )

        testpaths = config["tool"]["pytest"]["ini_options"]["testpaths"]
        self.assertIn("desktop/tests", testpaths)

    def test_discover_production_files_includes_packaging_and_non_test_tools(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research" / "eval_sets").mkdir(parents=True)
            (root / "research" / "tests").mkdir(parents=True)
            (root / "desktop" / "tests").mkdir(parents=True)
            (root / "packaging").mkdir(parents=True)
            (root / "tools" / "tests").mkdir(parents=True)
            (root / "tools" / "corpus" / "frozen_snapshot").mkdir(parents=True)
            (root / ".github" / "scripts").mkdir(parents=True)

            (root / "research" / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "desktop" / "b.py").write_text("x = 1\n", encoding="utf-8")
            (root / "packaging" / "c.py").write_text("x = 1\n", encoding="utf-8")
            (root / "tools" / "d.py").write_text("x = 1\n", encoding="utf-8")
            (root / ".github" / "scripts" / "e.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            # Excluded paths
            (root / "research" / "eval_sets" / "frozen.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            (root / "research" / "tests" / "test_r.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            (root / "desktop" / "tests" / "test_d.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            (root / "tools" / "tests" / "test_t.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            (root / "tools" / "test_inline.py").write_text("x = 1\n", encoding="utf-8")
            (root / "tools" / "corpus" / "frozen_snapshot" / "snap.py").write_text(
                "x = 1\n", encoding="utf-8"
            )

            discovered = check_mypy_ratchet.discover_production_files(root)
            self.assertEqual(
                discovered,
                [
                    ".github/scripts/e.py",
                    "desktop/b.py",
                    "packaging/c.py",
                    "research/a.py",
                    "tools/d.py",
                ],
            )

    def test_security_modules_promoted_out_of_baseline(self) -> None:
        baseline = check_mypy_ratchet.load_baseline()
        security_modules = (
            "research/net_guard.py",
            "research/credential_store.py",
            "research/sandbox_win32.py",
            "research/graph_bridge.py",
            "research/updater.py",
            "research/safe_code_runner.py",
            "research/ephemeral_policy.py",
            "research/pai_core_bridge.py",
            "research/sandbox_policy.py",
            "research/verify_loop.py",
            "research/sandbox_linux.py",
        )
        for mod in security_modules:
            self.assertNotIn(
                mod,
                baseline,
                f"{mod} must remain strictly 0-error clean and absent from mypy_baseline.json",
            )

    def test_evaluate_ratchet_passes_at_baseline_and_fails_on_regression_or_headroom(
        self,
    ) -> None:
        prod_files = ["research/clean_mod.py", "research/legacy_mod.py"]
        baseline = {"research/legacy_mod.py": 2}
        valid_meta: dict[str, object] = {
            "production_file_count": 2,
            "clean_file_count": 1,
            "legacy_file_count": 1,
            "total_legacy_errors": 2,
        }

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
            baseline_metadata=valid_meta,
        )
        self.assertTrue(ok, "\n".join(lines))

        # Legacy error removed -> FAIL in default strict headroom mode
        ok_imp_strict, imp_strict_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {"research/legacy_mod.py": ["research/legacy_mod.py:1: error: a"]},
            baseline,
            baseline_metadata=valid_meta,
        )
        self.assertFalse(ok_imp_strict, "\n".join(imp_strict_lines))
        self.assertIn("STALE HEADROOM", "\n".join(imp_strict_lines))
        self.assertIn("MYPY RATCHET VERDICT: FAIL", "\n".join(imp_strict_lines))

        # Legacy error removed -> PASS when strict_headroom=False
        ok_imp_allow, imp_allow_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {"research/legacy_mod.py": ["research/legacy_mod.py:1: error: a"]},
            baseline,
            strict_headroom=False,
            baseline_metadata=valid_meta,
        )
        self.assertTrue(ok_imp_allow, "\n".join(imp_allow_lines))
        self.assertIn("IMPROVEMENTS", "\n".join(imp_allow_lines))

        # Stale header count drift -> FAIL in strict mode
        stale_meta: dict[str, object] = {
            "production_file_count": 1,
            "clean_file_count": 0,
            "legacy_file_count": 1,
            "total_legacy_errors": 2,
        }
        ok_hdr, hdr_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:1: error: a",
                    "research/legacy_mod.py:2: error: b",
                ]
            },
            baseline,
            baseline_metadata=stale_meta,
        )
        self.assertFalse(ok_hdr, "\n".join(hdr_lines))
        self.assertIn("STALE BASELINE HEADER", "\n".join(hdr_lines))

        # Stale baseline entry for deleted file -> FAIL in strict mode
        ok_stale_entry, stale_entry_lines = check_mypy_ratchet.evaluate_ratchet(
            prod_files,
            {
                "research/legacy_mod.py": [
                    "research/legacy_mod.py:1: error: a",
                    "research/legacy_mod.py:2: error: b",
                ]
            },
            {"research/legacy_mod.py": 2, "research/deleted_mod.py": 1},
        )
        self.assertFalse(ok_stale_entry, "\n".join(stale_entry_lines))
        self.assertIn("STALE BASELINE ENTRIES", "\n".join(stale_entry_lines))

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

    @unittest.skipUnless(_should_run_mypy_tests(), _MYPY_SKIP_REASON)
    def test_end_to_end_synthetic_repo_ratchet(self) -> None:
        self._require_mypy_exe()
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

            # Restore clean file and fix legacy error -> synthetic headroom gap fails strict check
            clean_mod.write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
            )
            legacy_mod.write_text("x: int = 1\n", encoding="utf-8")
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Passes with --allow-headroom
            self.assertEqual(
                check_mypy_ratchet.main(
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
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                0,
            )

            # Drifted header count fails strict check
            tampered = json.loads(baseline_path.read_text(encoding="utf-8"))
            tampered["production_file_count"] = 999
            baseline_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
            self.assertEqual(
                check_mypy_ratchet.main(
                    ["--repo-root", str(root), "--baseline", str(baseline_path)]
                ),
                1,
            )

            # Negative control: clean packaging/ and tools/ files reject new mypy errors
            (root / "packaging").mkdir()
            pkg_mod = root / "packaging" / "clean_pkg.py"
            tool_mod = root / "tools" / "clean_tool.py"
            for mod in (pkg_mod, tool_mod):
                mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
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
            for mod in (pkg_mod, tool_mod):
                mod.write_text(
                    "def bad() -> int:\n    return 'nope'\n", encoding="utf-8"
                )
                self.assertEqual(
                    check_mypy_ratchet.main(
                        ["--repo-root", str(root), "--baseline", str(baseline_path)]
                    ),
                    1,
                    f"Expected mypy failure for {mod}",
                )
                mod.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")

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

    @unittest.skipUnless(_should_run_mypy_tests(), _MYPY_SKIP_REASON)
    def test_base_ref_monotonicity_end_to_end_git_repo(self) -> None:
        self._require_mypy_exe()
        # Windows environment restoration can remove an empty Git config value
        # while retaining its count. This fixture uses an independent repository.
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
            # (pass --allow-headroom since live legacy_a.py still has 2 errors vs raised cap 3)
            self.assertEqual(
                check_mypy_ratchet.main(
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

    @unittest.skipUnless(_should_run_ruff_tests(), _RUFF_SKIP_REASON)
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
        proc = self._run_ruff_check("research/_synthetic_bug_probe.py", snippet)
        self.assertNotEqual(proc.returncode, 0)
        combined = proc.stdout + proc.stderr
        for code in ("B015", "B023", "B033", "S314"):
            self.assertIn(
                code, combined, f"Expected {code} in ruff output:\n{combined}"
            )

    @unittest.skipUnless(_should_run_ruff_tests(), _RUFF_SKIP_REASON)
    def test_ruff_negative_controls_newly_enabled_bug_rules(self) -> None:
        snippet = (
            "import subprocess\n"
            "import unittest\n\n"
            "G_VAL = 1\n\n"
            "class EqOnly:\n"
            "    def __eq__(self, other: object) -> bool:\n"
            "        return other is self\n\n"
            "def probe(obj: object, items: list[str]) -> None:\n"
            "    global G_VAL\n"
            "    _ = G_VAL\n"
            "    subprocess.run(['echo', 'hi'])\n"
            "    for unused_idx in range(2):\n"
            "        pass\n"
            "    for line in items:\n"
            "        line = line.strip()\n"
            "        _ = line\n"
            "    _ = list(zip([1, 2], [3, 4]))\n"
            "    _ = getattr(obj, 'foo')\n"
            "    setattr(obj, 'foo', 1)\n"
            "    _ = min(1, min(2, 3))\n"
            "    try:\n"
            "        int('x')\n"
            "    except ValueError:\n"
            "        raise RuntimeError('bad')\n\n"
            "class ProbeTest(unittest.TestCase):\n"
            "    def test_blind_exc(self) -> None:\n"
            "        with self.assertRaises(Exception):\n"
            "            int('x')\n"
        )
        proc = self._run_ruff_check("research/_synthetic_wave2_probe.py", snippet)
        self.assertNotEqual(proc.returncode, 0)
        combined = proc.stdout + proc.stderr
        for code in (
            "PLW1510",
            "B904",
            "B905",
            "PLW2901",
            "B017",
            "PLW0602",
            "B007",
            "B009",
            "B010",
            "PLW3301",
            "PLW1641",
        ):
            self.assertIn(
                code, combined, f"Expected {code} in ruff output:\n{combined}"
            )

    def test_require_mypy_and_ruff_tests_fail_closed_when_binary_missing(self) -> None:
        with (
            patch.object(shutil, "which", return_value=None),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("HUGUR_REQUIRE_MYPY_TESTS", None)
            os.environ.pop("HUGUR_REQUIRE_RUFF_TESTS", None)
            self.assertFalse(_require_mypy_tests())
            self.assertFalse(_should_run_mypy_tests())
            self.assertFalse(_require_ruff_tests())
            self.assertFalse(_should_run_ruff_tests())

        with (
            patch.object(shutil, "which", return_value=None),
            patch.dict(
                os.environ,
                {
                    "HUGUR_REQUIRE_MYPY_TESTS": "1",
                    "HUGUR_REQUIRE_RUFF_TESTS": "1",
                },
                clear=False,
            ),
        ):
            self.assertTrue(_require_mypy_tests())
            self.assertTrue(_should_run_mypy_tests())
            self.assertTrue(_require_ruff_tests())
            self.assertTrue(_should_run_ruff_tests())
            with self.assertRaises(AssertionError):
                self._require_mypy_exe()
            with self.assertRaises(AssertionError):
                self._run_ruff_check("research/_synthetic_probe.py", "x = 1\n")


if __name__ == "__main__":
    unittest.main()
