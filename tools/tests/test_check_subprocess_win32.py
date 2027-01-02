#!/usr/bin/env python3
"""Unit tests for tools/check_subprocess_win32.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401
REPO_ROOT = TOOLS_DIR.parent

import check_subprocess_win32 as csw  # noqa: E402


class TestCheckSubprocessWin32(unittest.TestCase):
    def _make_repo(self, files: dict[str, str]) -> tempfile.TemporaryDirectory[str]:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        for rel, content in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return tmp

    def test_head_repository_passes(self) -> None:
        passed, violations, scanned = csw.audit_subprocess_win32(REPO_ROOT)
        self.assertGreater(scanned, 0)
        self.assertTrue(passed, f"Expected HEAD to pass, got violations: {violations}")
        self.assertEqual(violations, [])

    def test_catches_raw_hex_literal_in_research_subprocess_call(self) -> None:
        with self._make_repo(
            {
                "research/bad_caller.py": (
                    "import subprocess\n"
                    "def run():\n"
                    "    subprocess.run(['echo', 'hi'], creationflags=0x08000000)\n"
                )
            }
        ) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rel_path, "research/bad_caller.py")
            self.assertEqual(violations[0].line, 3)
            self.assertEqual(violations[0].kind, "raw 0x08000000 literal")

    def test_catches_getattr_and_attribute_create_no_window(self) -> None:
        with self._make_repo(
            {
                "desktop/bad_getattr.py": (
                    "import subprocess\n"
                    "FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)\n"
                ),
                "tools/bad_attr.py": (
                    "import subprocess\n"
                    "def f():\n"
                    "    return subprocess.run(['cmd'], creationflags=subprocess.CREATE_NO_WINDOW)\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertFalse(passed)
            paths = {v.rel_path for v in violations}
            self.assertEqual(paths, {"desktop/bad_getattr.py", "tools/bad_attr.py"})

    def test_catches_from_subprocess_import_create_no_window(self) -> None:
        with self._make_repo(
            {
                "research/bad_import.py": (
                    "from subprocess import CREATE_NO_WINDOW\n"
                    "FLAGS = CREATE_NO_WINDOW\n"
                )
            }
        ) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                any(
                    v.rel_path == "research/bad_import.py"
                    and "CREATE_NO_WINDOW" in v.kind
                    for v in violations
                ),
                violations,
            )

    def test_allowlisted_files_pass_but_decoys_fail(self) -> None:
        with self._make_repo(
            {
                "research/subprocess_win32.py": (
                    "import subprocess\n"
                    "CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)\n"
                ),
                "research/sandbox_win32.py": "CREATE_NO_WINDOW = 0x08000000\n",
                "research/eval_harness.py": "FLAGS = 0x08000000\n",
                "research/verify_loop.py": "FLAGS = 0x08000000\n",
                "research/sub/subprocess_win32.py": "FLAGS = 0x08000000\n",
            }
        ) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(
                {v.rel_path for v in violations},
                {"research/sub/subprocess_win32.py"},
            )

    def test_apply_pending_update_allows_only_fallback_block(self) -> None:
        fallback_only = (
            "import subprocess, sys\n"
            "try:\n"
            "    from research.subprocess_win32 import no_window_kwargs\n"
            "except ImportError:\n"
            "    def no_window_kwargs(kwargs=None):\n"
            "        out = dict(kwargs or {})\n"
            "        out['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)\n"
            "        return out\n"
            "def good():\n"
            "    subprocess.run(['cmd'], **no_window_kwargs({}))\n"
        )
        with self._make_repo({"desktop/apply_pending_update.py": fallback_only}) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertTrue(passed, violations)

        with_leak = (
            fallback_only
            + "def bad():\n"
            + "    subprocess.run(['cmd'], creationflags=0x08000000)\n"
        )
        with self._make_repo({"desktop/apply_pending_update.py": with_leak}) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rel_path, "desktop/apply_pending_update.py")
            self.assertEqual(violations[0].kind, "raw 0x08000000 literal")

    def test_ignores_comments_docstrings_and_test_files(self) -> None:
        with self._make_repo(
            {
                "research/clean.py": (
                    '"""Uses CREATE_NO_WINDOW via no_window_kwargs (0x08000000)."""\n'
                    "# CREATE_NO_WINDOW = 0x08000000\n"
                    "from research.subprocess_win32 import no_window_kwargs\n"
                ),
                "research/tests/test_example.py": "FLAG = 0x08000000\n",
                "tools/test_example.py": "FLAG = 0x08000000\n",
            }
        ) as tmp:
            passed, violations, _ = csw.audit_subprocess_win32(Path(tmp))
            self.assertTrue(passed, violations)


if __name__ == "__main__":
    unittest.main()
