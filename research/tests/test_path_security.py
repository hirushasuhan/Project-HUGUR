"""Direct unit tests for research/path_security.py and its delegation contracts."""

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
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        from research.tests import _bootstrap  # noqa: F401
    except ImportError:
        pass

from research import path_security

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TestPathSecurityStdlibAndColdImport(unittest.TestCase):
    """Verify stdlib-only contract and attachment_vault cold-import isolation."""

    def test_path_security_imports_only_stdlib(self) -> None:
        src = (REPO_ROOT / "research" / "path_security.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        allowed = set(sys.stdlib_module_names) | {"__future__"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertIn(top, allowed, f"Non-stdlib import: {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                self.assertIn(top, allowed, f"Non-stdlib import: {node.module}")

    def test_cold_import_attachment_vault_does_not_load_heavy_research_modules(
        self,
    ) -> None:
        heavy_modules = [
            "research.ingest",
            "research.cloud_ai",
            "research.agent_core",
            "research.ephemeral_policy",
            "research.cowork",
            "research.graph_bridge",
            "ingest",
            "cloud_ai",
            "agent_core",
            "ephemeral_policy",
        ]
        script = (
            "import json, sys; "
            "import desktop.attachment_vault; "
            f"loaded = [m for m in {heavy_modules!r} if m in sys.modules]; "
            "print(json.dumps({'loaded': loaded}))"
        )
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(data["loaded"], [])


class TestStatIsSymlinkOrReparse(unittest.TestCase):
    """Direct tests for stat_is_symlink_or_reparse."""

    def test_regular_file_without_file_attributes(self) -> None:
        st = SimpleNamespace(st_mode=stat.S_IFREG | 0o644)
        self.assertFalse(path_security.stat_is_symlink_or_reparse(st))  # type: ignore[arg-type]

    def test_regular_file_with_none_file_attributes(self) -> None:
        st = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_file_attributes=None)
        self.assertFalse(path_security.stat_is_symlink_or_reparse(st))  # type: ignore[arg-type]

    def test_symlink_mode_with_none_file_attributes(self) -> None:
        st = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=None)
        self.assertTrue(path_security.stat_is_symlink_or_reparse(st))  # type: ignore[arg-type]

    def test_windows_reparse_point_flag_detected(self) -> None:
        flag = path_security.FILE_ATTRIBUTE_REPARSE_POINT
        st = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755, st_file_attributes=flag | 0x10
        )
        self.assertTrue(path_security.stat_is_symlink_or_reparse(st))  # type: ignore[arg-type]

    def test_normal_windows_file_attributes_not_flagged(self) -> None:
        st = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_file_attributes=0x20)
        self.assertFalse(path_security.stat_is_symlink_or_reparse(st))  # type: ignore[arg-type]


class TestIsSymlinkOrReparse(unittest.TestCase):
    """Direct tests for is_symlink_or_reparse across fail-open, fail-closed, and junction modes."""

    def test_regular_file_and_symlink_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg = root / "regular.txt"
            reg.write_text("ok", encoding="utf-8")
            self.assertFalse(path_security.is_symlink_or_reparse(reg))
            self.assertFalse(
                path_security.is_symlink_or_reparse(
                    reg, fail_closed=True, check_junction=True
                )
            )

            link = root / "link.txt"
            try:
                os.symlink(reg, link)
            except OSError:
                self.skipTest("Symlink creation not permitted in this environment")
            self.assertTrue(path_security.is_symlink_or_reparse(link))
            self.assertTrue(
                path_security.is_symlink_or_reparse(
                    link, fail_closed=True, check_junction=True
                )
            )

    def test_file_not_found_returns_false_in_both_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "does_not_exist.txt"
            self.assertFalse(
                path_security.is_symlink_or_reparse(missing, fail_closed=False)
            )
            self.assertFalse(
                path_security.is_symlink_or_reparse(missing, fail_closed=True)
            )

    def test_os_error_respects_fail_closed_flag(self) -> None:
        def _raise_perm(_p: object) -> os.stat_result:
            raise PermissionError("access denied")

        self.assertFalse(
            path_security.is_symlink_or_reparse(
                "/tmp/any", fail_closed=False, lstat_fn=_raise_perm
            )
        )
        self.assertTrue(
            path_security.is_symlink_or_reparse(
                "/tmp/any", fail_closed=True, lstat_fn=_raise_perm
            )
        )

    def test_lstat_fn_reparse_point_detected(self) -> None:
        reparse_st = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_file_attributes=path_security.FILE_ATTRIBUTE_REPARSE_POINT,
        )
        self.assertTrue(
            path_security.is_symlink_or_reparse(
                "/tmp/junction",
                fail_closed=True,
                lstat_fn=lambda _p: reparse_st,  # type: ignore[arg-type, return-value]
            )
        )

    def test_check_junction_positive_and_os_error(self) -> None:
        reg_st = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0)

        class _FakeJunctionPath(type(Path())):
            def is_junction(self) -> bool:  # type: ignore[override]
                return True

        class _ErrorJunctionPath(type(Path())):
            def is_junction(self) -> bool:  # type: ignore[override]
                raise OSError("junction probe failed")

        p_junc = _FakeJunctionPath("/tmp/junc")
        self.assertFalse(
            path_security.is_symlink_or_reparse(
                p_junc,
                fail_closed=True,
                check_junction=False,
                lstat_fn=lambda _p: reg_st,  # type: ignore[arg-type, return-value]
            )
        )
        self.assertTrue(
            path_security.is_symlink_or_reparse(
                p_junc,
                fail_closed=True,
                check_junction=True,
                lstat_fn=lambda _p: reg_st,  # type: ignore[arg-type, return-value]
            )
        )

        p_err = _ErrorJunctionPath("/tmp/junc_err")
        self.assertTrue(
            path_security.is_symlink_or_reparse(
                p_err,
                fail_closed=True,
                check_junction=True,
                lstat_fn=lambda _p: reg_st,  # type: ignore[arg-type, return-value]
            )
        )
        self.assertFalse(
            path_security.is_symlink_or_reparse(
                p_err,
                fail_closed=False,
                check_junction=True,
                lstat_fn=lambda _p: reg_st,  # type: ignore[arg-type, return-value]
            )
        )


class TestHasSymlinkOrReparseAncestor(unittest.TestCase):
    """Direct tests for has_symlink_or_reparse_ancestor."""

    def test_clean_path_and_symlink_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            real_dir = root / "real"
            nested = real_dir / "sub"
            nested.mkdir(parents=True)
            leaf = nested / "file.txt"
            leaf.write_text("hello", encoding="utf-8")

            self.assertFalse(path_security.has_symlink_or_reparse_ancestor(leaf))

            link_dir = root / "alias"
            try:
                os.symlink(real_dir, link_dir, target_is_directory=True)
            except OSError:
                self.skipTest("Symlink creation not permitted in this environment")

            self.assertTrue(
                path_security.has_symlink_or_reparse_ancestor(
                    link_dir / "sub" / "file.txt"
                )
            )

    def test_custom_check_fn_detects_reparse_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            parent = root / "parent"
            child = parent / "child.gguf"
            parent.mkdir()
            child.write_text("x", encoding="utf-8")

            parent_str = str(parent)
            self.assertTrue(
                path_security.has_symlink_or_reparse_ancestor(
                    child,
                    check_fn=lambda p: p == parent_str,
                )
            )

    def test_os_error_semantics_fail_closed_vs_propagate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "file.txt"

            def _boom(_p: str) -> bool:
                raise PermissionError("stat failed")

            self.assertTrue(
                path_security.has_symlink_or_reparse_ancestor(
                    target,
                    check_fn=_boom,
                    fail_closed_on_os_error=True,
                )
            )
            with self.assertRaises(PermissionError):
                path_security.has_symlink_or_reparse_ancestor(
                    target,
                    check_fn=_boom,
                    fail_closed_on_os_error=False,
                )

    def test_relative_path_checks_cwd_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            sub = root / "sub"
            sub.mkdir()
            rel = Path("sub") / "item.txt"
            seen: list[str] = []

            def _record(p: str) -> bool:
                seen.append(p)
                return False

            with mock.patch.object(Path, "cwd", return_value=root):
                self.assertFalse(
                    path_security.has_symlink_or_reparse_ancestor(rel, check_fn=_record)
                )
            self.assertIn(str(root / "sub"), seen)


if __name__ == "__main__":
    unittest.main()
