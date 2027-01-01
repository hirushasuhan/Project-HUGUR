#!/usr/bin/env python3
"""
Unit tests for the Ruff PEP 585/604 typing lint gate (Waves 1–3).

Verifies:
  1. pyproject.toml enables UP006, UP007, UP035, and UP045 alongside E, F, W, I.
  2. Wave 3 per-file-ignores enforce desktop/, non-frozen research/, packaging/,
     tests/, and non-protected tools/ while keeping frozen research/eval_sets/**
     and legacy trust-root-protected tools/ scripts deferred.
  3. Negative control: ruff check fails with UP006, UP007, UP035, UP045 on
     deprecated typing annotations in enforced paths (tools/, desktop/, research/).
  4. Positive control: ruff check passes on native PEP 585/604 annotations and
     keeps frozen research/eval_sets/** exempt.
  5. Runtime typing.get_type_hints resolves cleanly on migrated modules.
"""

from __future__ import annotations

import shutil
import subprocess
import tomllib
import typing
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

TYPING_RULES = ("UP006", "UP007", "UP035", "UP045")
FULL_UP_CONTROL_RULES = ("UP032", "UP034", "UP037")
ENFORCED_B_PLW_RULES = (
    "B007",
    "B009",
    "B010",
    "B904",
    "B905",
    "PLW0108",
    "PLW0602",
    "PLW1641",
    "PLW2901",
    "PLW3301",
)
DEFERRED_HIGH_VOLUME_B_PLW_RULES = ("PLW0603",)


class TestRuffTypingGate(unittest.TestCase):
    def test_pyproject_enables_pep585_604_rules(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        ruff_cfg = config["tool"]["ruff"]
        self.assertEqual(ruff_cfg["target-version"], "py312")

        selected = set(ruff_cfg["lint"]["select"])
        for rule in ("E", "F", "W", "I"):
            self.assertIn(rule, selected, f"Missing Ruff lint rule {rule}")
        for rule in TYPING_RULES:
            self.assertTrue(
                "UP" in selected or rule in selected,
                f"Missing Ruff lint rule {rule} (or 'UP')",
            )
        self.assertIn("UP", selected, "Expected full 'UP' rule set in Ruff lint select")

    def test_wave3_per_file_ignores_enforce_desktop_and_research(self) -> None:
        from tools.check_trust_root import PROTECTED_TRUST_ROOT_FILES

        pyproject_path = REPO_ROOT / "pyproject.toml"
        config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        per_file = config["tool"]["ruff"]["lint"]["per-file-ignores"]

        self.assertIn("research/eval_sets/**", per_file)
        for rule in TYPING_RULES:
            self.assertIn(rule, per_file["research/eval_sets/**"])

        self.assertNotIn("desktop/**", per_file)
        self.assertNotIn("research/**", per_file)

        protected_tools = {
            p for p in PROTECTED_TRUST_ROOT_FILES if p.startswith("tools/")
        }
        deferred_legacy_protected_tools = {
            "tools/check_threat_model_sync.py",
            "tools/check_codeowners_parity.py",
        }
        self.assertTrue(deferred_legacy_protected_tools.issubset(protected_tools))
        for pattern in deferred_legacy_protected_tools:
            self.assertIn(pattern, per_file)
            for rule in TYPING_RULES:
                self.assertIn(rule, per_file[pattern])

        allowed_deferred = {"research/eval_sets/**", *protected_tools}
        for enforced_prefix in (
            "tools/",
            "packaging/",
            "tests/",
            "desktop/",
            "research/",
        ):
            for pattern in per_file:
                if pattern in allowed_deferred:
                    continue
                self.assertFalse(
                    pattern.startswith(enforced_prefix),
                    f"Enforced path {enforced_prefix} should not be ignored ({pattern})",
                )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_negative_control_rejects_legacy_typing_in_enforced_paths(self) -> None:
        legacy_snippet = (
            "from typing import Dict, List, Optional, Union\n\n\n"
            "def f(\n"
            "    items: List[str],\n"
            "    mapping: Dict[str, int],\n"
            "    flag: Optional[bool] = None,\n"
            ") -> Union[int, str]:\n"
            "    return len(items) + len(mapping) if flag else 'ok'\n"
        )
        for probe_path in (
            "tools/_synthetic_typing_probe.py",
            "desktop/_synthetic_typing_probe.py",
            "research/_synthetic_typing_probe.py",
        ):
            with self.subTest(probe_path=probe_path):
                proc = subprocess.run(
                    [
                        "ruff",
                        "check",
                        "--stdin-filename",
                        probe_path,
                        "-",
                    ],
                    input=legacy_snippet,
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"Expected ruff check to fail for {probe_path}",
                )
                combined = proc.stdout + proc.stderr
                for rule in TYPING_RULES:
                    self.assertIn(
                        rule,
                        combined,
                        f"Expected {rule} in ruff output for {probe_path}:\n{combined}",
                    )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_positive_control_accepts_native_pep585_604_in_enforced_paths(self) -> None:
        modern_snippet = (
            "def f(\n"
            "    items: list[str],\n"
            "    mapping: dict[str, int],\n"
            "    flag: bool | None = None,\n"
            ") -> int | str:\n"
            "    return len(items) + len(mapping) if flag else 'ok'\n"
        )
        for probe_path in (
            "tools/_synthetic_typing_probe.py",
            "desktop/_synthetic_typing_probe.py",
            "research/_synthetic_typing_probe.py",
        ):
            with self.subTest(probe_path=probe_path):
                proc = subprocess.run(
                    [
                        "ruff",
                        "check",
                        "--stdin-filename",
                        probe_path,
                        "-",
                    ],
                    input=modern_snippet,
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Expected ruff check to pass for {probe_path}:\n{proc.stdout}\n{proc.stderr}",
                )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_frozen_eval_sets_remain_exempt_from_typing_rules(self) -> None:
        legacy_snippet = (
            "from typing import Dict, List\n\n\n"
            "def f(items: List[str], mapping: Dict[str, int]) -> int:\n"
            "    return len(items) + len(mapping)\n"
        )
        proc = subprocess.run(
            [
                "ruff",
                "check",
                "--stdin-filename",
                "research/eval_sets/_synthetic_typing_probe.py",
                "-",
            ],
            input=legacy_snippet,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected frozen eval_sets path to remain exempt:\n{proc.stdout}\n{proc.stderr}",
        )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_negative_control_rejects_full_up_idioms(self) -> None:
        legacy_snippet = (
            "from __future__ import annotations\n\n\n"
            "class Node:\n"
            '    def describe(self, label: str) -> "Node":\n'
            '        _ = "node: {}".format(label)\n'
            "        print(('ok'))\n"
            "        return self\n"
        )
        for probe_path in (
            "tools/_synthetic_up_probe.py",
            "research/_synthetic_up_probe.py",
            "desktop/_synthetic_up_probe.py",
        ):
            with self.subTest(probe_path=probe_path):
                proc = subprocess.run(
                    [
                        "ruff",
                        "check",
                        "--stdin-filename",
                        probe_path,
                        "-",
                    ],
                    input=legacy_snippet,
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"Expected ruff check to fail for {probe_path}",
                )
                combined = proc.stdout + proc.stderr
                for rule in FULL_UP_CONTROL_RULES:
                    self.assertIn(
                        rule,
                        combined,
                        f"Expected {rule} in ruff output for {probe_path}:\n{combined}",
                    )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_positive_control_accepts_modern_up_idioms(self) -> None:
        modern_snippet = (
            "from __future__ import annotations\n\n\n"
            "class Node:\n"
            "    def describe(self, label: str) -> Node:\n"
            '        _ = f"node: {label}"\n'
            "        print('ok')\n"
            "        return self\n"
        )
        for probe_path in (
            "tools/_synthetic_up_probe.py",
            "research/_synthetic_up_probe.py",
            "desktop/_synthetic_up_probe.py",
        ):
            with self.subTest(probe_path=probe_path):
                proc = subprocess.run(
                    [
                        "ruff",
                        "check",
                        "--stdin-filename",
                        probe_path,
                        "-",
                    ],
                    input=modern_snippet,
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Expected ruff check to pass for {probe_path}:\n{proc.stdout}\n{proc.stderr}",
                )

    def test_runtime_type_hints_on_save_unit_test_evidence(self) -> None:
        from tools import save_unit_test_evidence

        header_hints = typing.get_type_hints(save_unit_test_evidence.get_machine_header)
        self.assertEqual(header_hints["is_dirty"], bool | None)
        self.assertEqual(header_hints["return"], str)

        runner_hints = typing.get_type_hints(save_unit_test_evidence.run_suite_and_save)
        self.assertEqual(runner_hints["is_dirty"], bool | None)
        self.assertIs(runner_hints["return"], type(None))

    def test_runtime_type_hints_on_desktop_platform_ops(self) -> None:
        from collections.abc import Mapping

        from desktop import platform_ops

        os_hints = typing.get_type_hints(platform_ops.get_platform_os)
        self.assertEqual(os_hints["platform_name"], str | None)
        self.assertEqual(os_hints["return"], str)

        display_hints = typing.get_type_hints(platform_ops.has_linux_display)
        self.assertEqual(display_hints["env"], Mapping[str, str] | None)
        self.assertEqual(display_hints["return"], bool)

    def test_runtime_type_hints_on_research_atomic_io(self) -> None:
        from research import atomic_io

        self.assertEqual(atomic_io.PathLike, str | Path)

        to_path_hints = typing.get_type_hints(atomic_io._to_path)
        self.assertEqual(to_path_hints["path"], str | Path)
        self.assertEqual(to_path_hints["return"], Path)

    def test_pyproject_enables_ten_b_plw_rules_and_keeps_deferred_high_volume(
        self,
    ) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        lint_cfg = config["tool"]["ruff"]["lint"]
        selected = set(lint_cfg["select"])
        ignored = set(lint_cfg["ignore"])
        per_file = lint_cfg["per-file-ignores"]

        self.assertIn("B", selected)
        self.assertIn("PLW", selected)
        for rule in ENFORCED_B_PLW_RULES:
            self.assertNotIn(
                rule,
                ignored,
                f"Rule {rule} must not remain in [tool.ruff.lint] ignore",
            )
        for rule in ("B017", "PLW1510"):
            self.assertNotIn(
                rule,
                ignored,
                f"Rule {rule} must not remain in [tool.ruff.lint] ignore",
            )
        for rule in DEFERRED_HIGH_VOLUME_B_PLW_RULES:
            self.assertIn(
                rule,
                ignored,
                f"High-volume deferred rule {rule} should remain in [tool.ruff.lint] ignore",
            )
        self.assertIn("B", per_file["research/eval_sets/**"])
        self.assertIn("PLW", per_file["research/eval_sets/**"])

    @staticmethod
    def _violating_ten_b_plw_snippet() -> str:
        return (
            "_FLAG = 1\n\n\n"
            "class BadEq:\n"
            "    def __eq__(self, other: object) -> bool:\n"
            "        return other is self\n\n\n"
            "def f(obj: object, items: list[str], nums: list[int]) -> int:\n"
            "    global _FLAG\n"
            "    _ = _FLAG\n"
            "    for idx in range(len(items)):\n"
            "        pass\n"
            '    _ = getattr(obj, "attr")\n'
            '    setattr(obj, "attr", 1)\n'
            "    try:\n"
            "        int('bad')\n"
            "    except ValueError:\n"
            "        raise RuntimeError('failed')\n"
            "    pairs = list(zip(items, nums))\n"
            "    ordered = sorted(items, key=lambda x: len(x))\n"
            "    for item in items:\n"
            "        item = item.strip()\n"
            "        _ = item\n"
            "    return min(min(1, 2), len(pairs) + len(ordered))\n"
        )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_negative_control_rejects_ten_b_plw_rules_in_enforced_paths(self) -> None:
        snippet = self._violating_ten_b_plw_snippet()
        for probe_path in (
            "tools/_synthetic_b_plw_probe.py",
            "desktop/_synthetic_b_plw_probe.py",
            "research/_synthetic_b_plw_probe.py",
            "packaging/_synthetic_b_plw_probe.py",
        ):
            with self.subTest(probe_path=probe_path):
                proc = subprocess.run(
                    [
                        "ruff",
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
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"Expected ruff check to fail for {probe_path}",
                )
                combined = proc.stdout + proc.stderr
                for rule in ENFORCED_B_PLW_RULES:
                    self.assertIn(
                        rule,
                        combined,
                        f"Expected {rule} in ruff output for {probe_path}:\n{combined}",
                    )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_positive_control_accepts_clean_b_plw_idioms_in_enforced_paths(
        self,
    ) -> None:
        clean_snippet = (
            "_FLAG = 1\n\n\n"
            "class GoodEq:\n"
            "    __hash__ = None\n\n"
            "    def __eq__(self, other: object) -> bool:\n"
            "        return other is self\n\n\n"
            "class Box:\n"
            "    attr: int = 0\n\n\n"
            "def f(obj: Box, items: list[str], nums: list[int]) -> int:\n"
            "    _ = _FLAG\n"
            "    for _idx in range(len(items)):\n"
            "        pass\n"
            "    _ = obj.attr\n"
            "    obj.attr = 1\n"
            "    try:\n"
            "        int('bad')\n"
            "    except ValueError as err:\n"
            "        raise RuntimeError('failed') from err\n"
            "    pairs = list(zip(items, nums, strict=False))\n"
            "    fn = len\n"
            "    for raw_item in items:\n"
            "        item = raw_item.strip()\n"
            "        _ = item\n"
            "    return min(1, 2, len(pairs) + fn(items))\n"
        )
        for probe_path in (
            "tools/_synthetic_b_plw_probe.py",
            "desktop/_synthetic_b_plw_probe.py",
            "research/_synthetic_b_plw_probe.py",
            "packaging/_synthetic_b_plw_probe.py",
        ):
            with self.subTest(probe_path=probe_path):
                proc = subprocess.run(
                    [
                        "ruff",
                        "check",
                        "--stdin-filename",
                        probe_path,
                        "-",
                    ],
                    input=clean_snippet,
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Expected ruff check to pass for {probe_path}:\n{proc.stdout}\n{proc.stderr}",
                )

    @unittest.skipUnless(shutil.which("ruff"), "ruff CLI not installed")
    def test_frozen_eval_sets_remain_exempt_from_ten_b_plw_rules(self) -> None:
        snippet = self._violating_ten_b_plw_snippet()
        proc = subprocess.run(
            [
                "ruff",
                "check",
                "--stdin-filename",
                "research/eval_sets/_synthetic_b_plw_probe.py",
                "-",
            ],
            input=snippet,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected frozen eval_sets path to remain exempt from B/PLW rules:\n{proc.stdout}\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
