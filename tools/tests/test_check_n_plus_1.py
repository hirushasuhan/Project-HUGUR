"""
Unit tests for tools/check_n_plus_1.py (installed copy verification and release pins).
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools.check_n_plus_1 import (  # noqa: E402
    PINNED_BINARY_SHA256,
    PINNED_CORE_TREE,
    PINNED_RESEARCH_TREE,
    check_n_plus_1_progress,
    verify_installed_copy,
)


class TestCheckNPlus1(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="pai_check_n1_")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _create_mock_installed_dir(
        self,
        core_tree: str = PINNED_CORE_TREE,
        research_tree: str = PINNED_RESEARCH_TREE,
        binary_bytes: bytes | None = None,
    ) -> Path:
        p = Path(self.tmp_dir) / "mock_install"
        p.mkdir(parents=True, exist_ok=True)
        bin_dir = p / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)

        manifest = {
            "format": 1,
            "version": "1.1.0-rc3",
            "tag": "v1.1.0-rc3",
            "trees": {
                "core": core_tree,
                "research": research_tree,
            },
        }
        (p / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        core_exe = bin_dir / ("pai-core.exe" if sys.platform == "win32" else "pai-core")
        if binary_bytes is None:
            # Create a file whose SHA-256 matches PINNED_BINARY_SHA256 if possible,
            # or copy from real core binary
            real_bin = (
                REPO_ROOT
                / "core"
                / "target"
                / "release"
                / ("pai-core.exe" if sys.platform == "win32" else "pai-core")
            )
            if real_bin.exists():
                shutil.copy2(real_bin, core_exe)
            else:
                core_exe.write_bytes(b"dummy")
        else:
            core_exe.write_bytes(binary_bytes)

        # Create dummy launcher
        launcher = bin_dir / ("pai.exe" if sys.platform == "win32" else "pai")
        launcher.write_bytes(b"launcher_stub")

        return p

    def test_verify_installed_copy_clean(self) -> None:
        """Asserts that a valid installed directory matching pins is accepted."""
        install_dir = self._create_mock_installed_dir()
        with patch(
            "tools.check_n_plus_1.sha256_file", return_value=PINNED_BINARY_SHA256
        ):
            ok, res = verify_installed_copy(install_dir)
        self.assertTrue(res["manifest_found"])
        self.assertTrue(res["core_tree_match"])
        self.assertTrue(res["research_tree_match"])
        self.assertTrue(res["binary_found"])
        self.assertTrue(res["binary_match"])
        self.assertTrue(ok)

    def test_verify_installed_copy_tampered_core_tree(self) -> None:
        """Asserts that a tampered core tree hash is detected and rejected."""
        install_dir = self._create_mock_installed_dir(
            core_tree="0000000000000000000000000000000000000000"
        )
        ok, res = verify_installed_copy(install_dir)
        self.assertFalse(ok)
        self.assertFalse(res["core_tree_match"])
        self.assertIn("does not match pin", res["errors"][0])

    def test_verify_installed_copy_tampered_research_tree(self) -> None:
        """Asserts that a tampered research tree hash is detected and rejected."""
        install_dir = self._create_mock_installed_dir(
            research_tree="ffffffffffffffffffffffffffffffffffffffff"
        )
        ok, res = verify_installed_copy(install_dir)
        self.assertFalse(ok)
        self.assertFalse(res["research_tree_match"])

    def test_verify_installed_copy_tampered_binary(self) -> None:
        """Asserts that an unpinned or tampered core binary hash is rejected."""
        install_dir = self._create_mock_installed_dir(
            binary_bytes=b"tampered_binary_bytes"
        )
        ok, res = verify_installed_copy(install_dir)
        self.assertFalse(ok)
        self.assertFalse(res["binary_match"])

    def test_verify_installed_copy_missing_manifest(self) -> None:
        """Asserts that a directory missing manifest.json fails closed."""
        p = Path(self.tmp_dir) / "empty_dir"
        p.mkdir(parents=True, exist_ok=True)
        ok, res = verify_installed_copy(p)
        self.assertFalse(ok)
        self.assertFalse(res["manifest_found"])

    def test_cli_installed_dir_invocation(self) -> None:
        """Asserts check_n_plus_1_progress with custom_installed_dir inspects the target directory."""
        install_dir = self._create_mock_installed_dir()
        buf = io.StringIO()
        with (
            patch(
                "tools.check_n_plus_1.sha256_file", return_value=PINNED_BINARY_SHA256
            ),
            contextlib.redirect_stdout(buf),
        ):
            check_n_plus_1_progress(custom_installed_dir=install_dir)
        stdout = buf.getvalue()
        self.assertIn("[INSTALLED COPY]", stdout)
        self.assertIn("Installed Manifest      : FOUND", stdout)
        self.assertIn("Installed Core Binary   : MATCH", stdout)


if __name__ == "__main__":
    unittest.main()
