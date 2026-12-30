"""Unit tests for research/path_security.py."""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

from research import path_security

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PATH_SECURITY_FILE = REPO_ROOT / "research" / "path_security.py"


class _FakeJunctionPath:
    """Minimal path-like wrapper exposing a configurable is_junction() method."""

    def __init__(self, inner: Path, *, is_junction_result: bool | Exception) -> None:
        self._inner = inner
        self._is_junction_result = is_junction_result

    def __fspath__(self) -> str:
        return os.fspath(self._inner)

    def __str__(self) -> str:
        return str(self._inner)

    def is_junction(self) -> bool:
        if isinstance(self._is_junction_result, Exception):
            raise self._is_junction_result
        return self._is_junction_result


class TestPathSecurity(unittest.TestCase):
    """Direct unit tests for research.path_security."""

    def test_module_uses_only_stdlib_imports(self) -> None:
        source = PATH_SECURITY_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(PATH_SECURITY_FILE))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".")[0])
        non_stdlib = imported - set(sys.stdlib_module_names)
        self.assertEqual(non_stdlib, set(), f"Non-stdlib imports found: {non_stdlib}")

    def test_file_attribute_reparse_point_constant(self) -> None:
        expected = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        self.assertEqual(path_security.FILE_ATTRIBUTE_REPARSE_POINT, expected)

    def test_stat_is_symlink_or_reparse(self) -> None:
        reparse = path_security.FILE_ATTRIBUTE_REPARSE_POINT

        reg_normal = SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644, st_file_attributes=0x20
        )
        self.assertFalse(path_security.stat_is_symlink_or_reparse(reg_normal))  # type: ignore[arg-type]

        reg_none = SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644, st_file_attributes=None
        )
        self.assertFalse(path_security.stat_is_symlink_or_reparse(reg_none))  # type: ignore[arg-type]

        reg_missing_attr = SimpleNamespace(st_mode=stat.S_IFREG | 0o644)
        self.assertFalse(path_security.stat_is_symlink_or_reparse(reg_missing_attr))  # type: ignore[arg-type]

        lnk_none = SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777, st_file_attributes=None
        )
        self.assertTrue(path_security.stat_is_symlink_or_reparse(lnk_none))  # type: ignore[arg-type]

        junction = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755, st_file_attributes=reparse | 0x10
        )
        self.assertTrue(path_security.stat_is_symlink_or_reparse(junction))  # type: ignore[arg-type]

    def test_is_symlink_or_reparse_regular_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            regular = root / "file.txt"
            regular.write_text("ok", encoding="utf-8")
            missing = root / "does_not_exist.txt"

            self.assertFalse(path_security.is_symlink_or_reparse(regular))
            self.assertFalse(
                path_security.is_symlink_or_reparse(regular, fail_closed=True)
            )
            self.assertFalse(path_security.is_symlink_or_reparse(missing))
            self.assertFalse(
                path_security.is_symlink_or_reparse(missing, fail_closed=True)
            )

    def test_is_symlink_or_reparse_real_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "target.txt"
            target.write_text("ok", encoding="utf-8")
            link = root / "link.txt"
            try:
                link.symlink_to(target)
            except OSError as exc:
                self.skipTest(f"Symlink creation unavailable: {exc}")

            self.assertTrue(path_security.is_symlink_or_reparse(link))
            self.assertTrue(path_security.is_symlink_or_reparse(link, fail_closed=True))

    def test_is_symlink_or_reparse_fail_open_vs_fail_closed_os_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            regular = Path(td) / "file.txt"
            regular.write_text("ok", encoding="utf-8")

            def _raise_perm(_p: object) -> os.stat_result:
                raise PermissionError("access denied")

            def _raise_missing(_p: object) -> os.stat_result:
                raise FileNotFoundError("gone")

            self.assertFalse(
                path_security.is_symlink_or_reparse(
                    regular, fail_closed=False, lstat_fn=_raise_perm
                )
            )
            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    regular, fail_closed=True, lstat_fn=_raise_perm
                )
            )
            self.assertFalse(
                path_security.is_symlink_or_reparse(
                    regular, fail_closed=True, lstat_fn=_raise_missing
                )
            )

    def test_is_symlink_or_reparse_reparse_via_lstat_fn(self) -> None:
        reparse = path_security.FILE_ATTRIBUTE_REPARSE_POINT

        def _fake_reparse(_p: object) -> os.stat_result:
            return SimpleNamespace(  # type: ignore[return-value]
                st_mode=stat.S_IFDIR | 0o755, st_file_attributes=reparse
            )

        with tempfile.TemporaryDirectory() as td:
            regular = Path(td) / "dir"
            regular.mkdir()

            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    regular, fail_closed=False, lstat_fn=_fake_reparse
                )
            )
            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    regular, fail_closed=True, lstat_fn=_fake_reparse
                )
            )

    def test_is_symlink_or_reparse_check_junction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            regular = Path(td) / "dir"
            regular.mkdir()

            junction_path = _FakeJunctionPath(regular, is_junction_result=True)
            self.assertFalse(
                path_security.is_symlink_or_reparse(
                    junction_path,  # type: ignore[arg-type]
                    fail_closed=True,
                    check_junction=False,
                )
            )
            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    junction_path,  # type: ignore[arg-type]
                    fail_closed=True,
                    check_junction=True,
                )
            )
            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    junction_path,  # type: ignore[arg-type]
                    fail_closed=False,
                    check_junction=True,
                )
            )

            err_path = _FakeJunctionPath(
                regular, is_junction_result=PermissionError("junction stat denied")
            )
            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    err_path,  # type: ignore[arg-type]
                    fail_closed=True,
                    check_junction=True,
                )
            )
            self.assertFalse(
                path_security.is_symlink_or_reparse(
                    err_path,  # type: ignore[arg-type]
                    fail_closed=False,
                    check_junction=True,
                )
            )

    def test_has_symlink_or_reparse_ancestor_clean_and_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            parent = root / "parent"
            child = parent / "child.txt"
            parent.mkdir()
            child.write_text("ok", encoding="utf-8")

            self.assertFalse(path_security.has_symlink_or_reparse_ancestor(child))

            parent_str = str(parent)
            self.assertTrue(
                path_security.has_symlink_or_reparse_ancestor(
                    child,
                    check_fn=lambda p: p == parent_str,
                )
            )

    def test_has_symlink_or_reparse_ancestor_symlink_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_dir = root / "real"
            real_dir.mkdir()
            link_dir = root / "link_dir"
            try:
                link_dir.symlink_to(real_dir, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"Directory symlink creation unavailable: {exc}")

            nested = link_dir / "nested.txt"
            self.assertTrue(path_security.has_symlink_or_reparse_ancestor(nested))

    def test_has_symlink_or_reparse_ancestor_os_error_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "sub" / "file.txt"

            def _boom(_p: str) -> bool:
                raise PermissionError("cannot stat ancestor")

            self.assertTrue(
                path_security.has_symlink_or_reparse_ancestor(
                    target, check_fn=_boom, fail_closed_on_os_error=True
                )
            )
            with self.assertRaises(PermissionError):
                path_security.has_symlink_or_reparse_ancestor(
                    target, check_fn=_boom, fail_closed_on_os_error=False
                )

    def test_attachment_vault_cold_import_does_not_load_heavy_research_modules(
        self,
    ) -> None:
        script = """
import json, sys
from pathlib import Path
import desktop.attachment_vault as av

before = sorted(k for k in sys.modules if k == "research" or k.startswith("research."))
_ = av._is_symlink_or_reparse(Path("nonexistent_probe_path_for_test"))
after = sorted(k for k in sys.modules if k == "research" or k.startswith("research."))
print(json.dumps({"before": before, "after": after}))
"""
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(data["before"], [])
        self.assertEqual(data["after"], ["research", "research.path_security"])


if __name__ == "__main__":
    unittest.main()
