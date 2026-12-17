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
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import save_unit_test_evidence  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
