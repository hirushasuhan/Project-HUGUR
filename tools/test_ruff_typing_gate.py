#!/usr/bin/env python3
"""
Unit tests for the Ruff PEP 585/604 typing lint gate (Waves 1–2).

Verifies:
  1. pyproject.toml enables UP006, UP007, UP035, and UP045 alongside E, F, W, I.
  2. Wave 2 per-file-ignores enforce desktop/, packaging/, tests/, and non-protected
     tools/ while keeping research/ (and frozen eval_sets) deferred until Wave 3.
  3. Negative control: ruff check fails with UP006, UP007, UP035, UP045 on
     deprecated typing annotations in enforced paths (tools/ and desktop/).
  4. Positive control: ruff check passes on native PEP 585/604 annotations.
  5. Runtime typing.get_type_hints resolves cleanly on migrated modules.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tomllib
import typing
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TYPING_RULES = ("UP006", "UP007", "UP035", "UP045")


class TestRuffTypingGate(unittest.TestCase):
    def test_pyproject_enables_pep585_604_rules(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        ruff_cfg = config["tool"]["ruff"]
        self.assertEqual(ruff_cfg["target-version"], "py312")

        selected = set(ruff_cfg["lint"]["select"])
        for rule in ("E", "F", "W", "I", *TYPING_RULES):
            self.assertIn(rule, selected, f"Missing Ruff lint rule {rule}")

    def test_wave2_per_file_ignores_enforce_desktop_and_defer_research(self) -> None:
        from tools.check_trust_root import PROTECTED_TRUST_ROOT_FILES

        pyproject_path = REPO_ROOT / "pyproject.toml"
        config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        per_file = config["tool"]["ruff"]["lint"]["per-file-ignores"]

        for pattern in ("research/eval_sets/**", "research/**"):
            self.assertIn(pattern, per_file)
            for rule in TYPING_RULES:
                self.assertIn(rule, per_file[pattern])

        self.assertNotIn("desktop/**", per_file)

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

        for enforced_prefix in ("tools/", "packaging/", "tests/", "desktop/"):
            for pattern in per_file:
                if pattern in protected_tools:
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


if __name__ == "__main__":
    unittest.main()
