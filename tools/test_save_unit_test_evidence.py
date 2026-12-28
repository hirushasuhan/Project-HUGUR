"""
Unit tests for tools/save_unit_test_evidence.py.
Tests:
  - get_working_tree_research_id returns a 40-character hexadecimal Git tree SHA
    without calling deprecated tempfile.mktemp.
  - GIT_INDEX_FILE points to a non-existent index file inside the private
    TemporaryDirectory and the directory is removed after completion.
  - TemporaryDirectory cleans up the temporary directory (including any leftover
    index.lock) when subprocess.check_call raises an error.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import prove_real_daemon  # noqa: E402
import run_payload_tests  # noqa: E402
import save_unit_test_evidence  # noqa: E402

from tools import provenance_header  # noqa: E402


class TestSaveUnitTestEvidence(unittest.TestCase):
    def test_get_working_tree_research_id_returns_sha_without_mktemp(self) -> None:
        """Returns a 40-char hex Git tree SHA without invoking tempfile.mktemp."""
        with patch(
            "tempfile.mktemp",
            side_effect=AssertionError("tempfile.mktemp must not be called"),
        ):
            tree_id = save_unit_test_evidence.get_working_tree_research_id()

        self.assertRegex(tree_id, r"^[0-9a-f]{40}$")
        obj_type = (
            subprocess.check_output(
                ["git", "cat-file", "-t", tree_id],
                cwd=REPO_ROOT,
            )
            .decode()
            .strip()
        )
        self.assertEqual(obj_type, "tree")

    def test_get_working_tree_research_id_uses_clean_temp_dir_and_cleans_up(
        self,
    ) -> None:
        """GIT_INDEX_FILE does not pre-exist before git add and temp dir is removed on exit."""
        captured: dict[str, object] = {}
        real_check_call = subprocess.check_call

        def spy_check_call(*args: object, **kwargs: object) -> int:
            env = kwargs.get("env")
            self.assertIsInstance(env, dict)
            index_path = Path(env["GIT_INDEX_FILE"])
            captured["tmp_dir"] = index_path.parent
            captured["index_exists_before_git_add"] = index_path.exists()
            captured["tmp_dir_exists_during_call"] = index_path.parent.is_dir()
            return real_check_call(*args, **kwargs)

        with patch.object(
            save_unit_test_evidence.subprocess, "check_call", side_effect=spy_check_call
        ):
            tree_id = save_unit_test_evidence.get_working_tree_research_id()

        self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", tree_id))
        self.assertTrue(captured["tmp_dir_exists_during_call"])
        self.assertFalse(captured["index_exists_before_git_add"])
        self.assertFalse(Path(captured["tmp_dir"]).exists())

    def test_get_working_tree_research_id_cleans_up_temp_dir_on_error(self) -> None:
        """TemporaryDirectory removes the temp dir and lock files when subprocess.check_call fails."""
        captured_dir: list[Path] = []

        def failing_check_call(*args: object, **kwargs: object) -> None:
            env = kwargs.get("env")
            self.assertIsInstance(env, dict)
            index_path = Path(env["GIT_INDEX_FILE"])
            tmp_dir = index_path.parent
            captured_dir.append(tmp_dir)
            self.assertTrue(tmp_dir.is_dir())
            # Simulate a leftover lock file created by an interrupted git command
            (tmp_dir / "index.lock").write_bytes(b"")
            raise subprocess.CalledProcessError(
                returncode=1, cmd=["git", "add", "-A", "research"]
            )

        with (
            patch.object(
                save_unit_test_evidence.subprocess,
                "check_call",
                side_effect=failing_check_call,
            ),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            save_unit_test_evidence.get_working_tree_research_id()

        self.assertEqual(len(captured_dir), 1)
        self.assertFalse(os.path.exists(captured_dir[0]))

    def test_get_machine_header_shared_fields_and_dirty_states(self) -> None:
        """Header includes core provenance fields and reflects clean vs DIRTY working tree."""
        clean_header = save_unit_test_evidence.get_machine_header(
            "Sample Suite", is_dirty=False
        )
        dirty_header = save_unit_test_evidence.get_machine_header(
            "Sample Suite", is_dirty=True
        )

        self.assertIn(
            "SAMPLE SUITE - VERIFIED MACHINE & REPOSITORY HEADER (Findings DA, EN)",
            clean_header,
        )
        for prefix in (
            "Timestamp (UTC): ",
            "Platform:        ",
            "Python Runtime:  ",
            "Python Version:  ",
            "Processor:       ",
            "Git HEAD:        ",
            "Research Tree:   ",
            "Core Tree:       ",
        ):
            self.assertIn(prefix, clean_header)

        self.assertIn("Working Tree:    clean", clean_header)
        self.assertNotIn("Working Tree:    DIRTY", clean_header)
        self.assertIn("Working Tree:    DIRTY", dirty_header)
        self.assertNotIn("Working Tree:    clean", dirty_header)
        self.assertRegex(clean_header, r"pai_setup SHA256: [0-9a-f]{64}")
        self.assertRegex(clean_header, r"pai\.iss SHA256:   [0-9a-f]{64}")
        self.assertRegex(clean_header, r"agreement SHA256: [0-9a-f]{64}")

    def test_prove_real_daemon_header_includes_shared_fields_and_spacing(self) -> None:
        """prove_real_daemon delegates to shared header with space after pai_setup SHA256:."""
        header = prove_real_daemon.get_machine_header()

        self.assertIn(
            "REAL OLLAMA DAEMON CRYPTOGRAPHIC DIGEST PROOF (Findings CT, CU, CW, CX, CY, DA)",
            header,
        )
        self.assertIn("Python Runtime:  ", header)
        self.assertRegex(header, r"Working Tree:    (?:clean|DIRTY)")
        self.assertRegex(header, r"Research Tree:   [0-9a-f]{40}")
        self.assertRegex(header, r"pai_setup SHA256: [0-9a-f]{64}")
        self.assertNotRegex(header, r"pai_setup SHA256:[0-9a-f]")

    def test_run_payload_tests_header_skips_cim_on_non_win32_and_includes_payload_dir(
        self,
    ) -> None:
        """run_payload_tests includes Working Tree/Payload Dir and skips PowerShell off win32."""
        real_run = subprocess.run

        def guard_powershell(*args: object, **kwargs: object) -> object:
            cmd = args[0] if args else kwargs.get("args")
            if isinstance(cmd, list) and cmd and cmd[0] == "powershell":
                raise AssertionError("PowerShell must not be called on non-win32")
            return real_run(*args, **kwargs)

        with (
            tempfile.TemporaryDirectory() as tmp_dir,
            patch.object(provenance_header.sys, "platform", "linux"),
            patch.object(
                provenance_header.subprocess,
                "run",
                side_effect=guard_powershell,
            ),
        ):
            payload_path = Path(tmp_dir)
            header = run_payload_tests.generate_machine_header(
                payload_dir=payload_path,
                python_exe="/custom/python3",
            )

        self.assertIn(
            "PAI PAYLOAD TEST RUN - VERIFIED SYSTEM AND REPOSITORY HEADER (Finding CI)",
            header,
        )
        self.assertIn("Python Runtime:  /custom/python3", header)
        self.assertRegex(header, r"Working Tree:    (?:clean|DIRTY)")
        self.assertIn(f"Payload Dir:     {payload_path.resolve()}", header)
        self.assertNotIn("Video Controller:", header)

    def test_build_machine_header_windows_cim_failure_records_deterministic_errors(
        self,
    ) -> None:
        """Windows CIM query failures produce deterministic error strings without raising."""
        real_run = subprocess.run

        def fail_powershell(*args: object, **kwargs: object) -> object:
            cmd = args[0] if args else kwargs.get("args")
            if isinstance(cmd, list) and cmd and cmd[0] == "powershell":
                raise OSError("powershell unavailable")
            return real_run(*args, **kwargs)

        with (
            patch.object(provenance_header.sys, "platform", "win32"),
            patch.object(
                provenance_header.subprocess,
                "run",
                side_effect=fail_powershell,
            ),
        ):
            header = provenance_header.build_machine_header(
                "WIN CIM TEST",
                is_dirty=False,
                include_windows_cim=True,
            )

        self.assertIn("Working Tree:    clean", header)
        self.assertIn("<query error: powershell unavailable>", header)
        self.assertIn("Video Controller: <query error: powershell unavailable>", header)
        self.assertIn("Operating System: <query error: powershell unavailable>", header)

    def test_build_machine_header_git_failure_fallback(self) -> None:
        """Git command failure records deterministic Git Info: Failed line without raising."""
        with patch.object(
            provenance_header.subprocess,
            "check_output",
            side_effect=subprocess.CalledProcessError(
                128, ["git", "rev-parse", "HEAD"]
            ),
        ):
            header = provenance_header.build_machine_header("GIT FAILURE TEST")

        self.assertIn("GIT FAILURE TEST", header)
        self.assertIn("Git Info:        Failed (", header)
        self.assertIn("Python Runtime:  ", header)
        self.assertTrue(header.endswith("=" * 80))


if __name__ == "__main__":
    unittest.main()
