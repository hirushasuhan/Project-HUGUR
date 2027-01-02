"""Unit and regression tests for single-pass os.scandir project file listing."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from desktop.bridge.controllers.projects import handle_project_files
from research import ingest, path_security


class _DummyHandler:
    def __init__(self, base: Path) -> None:
        self._base = base
        self.status: int | None = None
        self.payload: dict[str, Any] | None = None

    def _resolve_workspace_or_send_error(
        self, candidate_path: str, **kwargs: Any
    ) -> Path | None:
        return self._base

    def _send_json(self, data: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self.payload = data


class TestHandleProjectFilesScandir(unittest.TestCase):
    """Verify schema, ordering, security filtering, and bounded syscall counts."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _list_files(self, root: Path | None = None) -> dict[str, Any]:
        target = root or self.root
        handler = _DummyHandler(target)
        handle_project_files(handler, {"path": [str(target)]})
        self.assertEqual(handler.status, 200)
        assert handler.payload is not None
        return handler.payload

    def test_schema_deterministic_ordering_and_extension_normalization(self) -> None:
        (self.root / "b.PY").write_text("print(1)\n", encoding="utf-8")
        (self.root / "a.txt").write_text("hello\n", encoding="utf-8")
        (self.root / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
        (self.root / "config.json.bak").write_text("meta\n", encoding="utf-8")
        (self.root / "noext").write_text("plain\n", encoding="utf-8")
        (self.root / "z_dir").mkdir()
        (self.root / "z_dir" / "z.md").write_text("# z\n", encoding="utf-8")
        (self.root / "a_dir").mkdir()
        (self.root / "a_dir" / "m.js").write_text("export {};\n", encoding="utf-8")
        (self.root / "a_dir" / "sub").mkdir()
        (self.root / "a_dir" / "sub" / "deep.ts").write_text("1;\n", encoding="utf-8")

        payload = self._list_files()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["path"], str(self.root))
        self.assertEqual(payload["count"], len(payload["files"]))

        rel_paths = [item["relative_path"] for item in payload["files"]]
        self.assertEqual(
            rel_paths,
            [
                ".gitignore",
                "a.txt",
                "b.PY",
                "config.json.bak",
                "noext",
                "a_dir/m.js",
                "a_dir/sub/deep.ts",
                "z_dir/z.md",
            ],
        )

        by_rel = {item["relative_path"]: item for item in payload["files"]}
        for rel, item in by_rel.items():
            self.assertEqual(
                set(item.keys()), {"name", "relative_path", "size", "modified", "ext"}
            )
            self.assertEqual(item["ext"], Path(item["name"]).suffix.lower())
            self.assertIsInstance(item["size"], int)
            self.assertIsInstance(item["modified"], str)
            self.assertEqual(item["name"], rel.rsplit("/", 1)[-1])

        self.assertEqual(by_rel[".gitignore"]["ext"], "")
        self.assertEqual(by_rel["noext"]["ext"], "")
        self.assertEqual(by_rel["b.PY"]["ext"], ".py")

    def test_trailing_dot_extension_normalization_matches_path_suffix(self) -> None:
        # Windows Win32 silently strips trailing dots on file creation, so verify
        # trailing-dot filename extension normalization via synthetic DirEntry items.
        base_stat = os.stat(self.root)

        class _FakeFileEntry:
            def __init__(self, name: str, path: str) -> None:
                self.name = name
                self.path = path

            def is_symlink(self) -> bool:
                return False

            def is_dir(self, *, follow_symlinks: bool = True) -> bool:
                return False

            def is_file(self, *, follow_symlinks: bool = True) -> bool:
                return True

            def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
                return base_stat

        class _FakeScandir:
            def __init__(self, entries: list[_FakeFileEntry]) -> None:
                self._entries = entries

            def __enter__(self) -> Any:
                return iter(self._entries)

            def __exit__(self, *args: Any) -> None:
                return None

        synthetic_names = ["trailing.", "multi...", ".gitignore", "b.PY", "foo..bar"]
        fake_entries = [
            _FakeFileEntry(name, str(self.root / name)) for name in synthetic_names
        ]

        with mock.patch.object(os, "scandir", return_value=_FakeScandir(fake_entries)):
            payload = self._list_files()

        by_rel = {item["relative_path"]: item for item in payload["files"]}
        self.assertEqual(
            [item["relative_path"] for item in payload["files"]],
            sorted(synthetic_names),
        )
        for name in synthetic_names:
            self.assertEqual(by_rel[name]["ext"], Path(name).suffix.lower())
        self.assertEqual(by_rel["trailing."]["ext"], "")
        self.assertEqual(by_rel["multi..."]["ext"], "")
        self.assertEqual(by_rel[".gitignore"]["ext"], "")
        self.assertEqual(by_rel["b.PY"]["ext"], ".py")
        self.assertEqual(by_rel["foo..bar"]["ext"], ".bar")

    def test_filters_binary_secret_excluded_dirs_and_size_cap(self) -> None:
        (self.root / "keep.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "image.PNG").write_bytes(b"\x89PNG\r\n")
        (self.root / "archive.zip").write_bytes(b"PK\x03\x04")
        (self.root / ".env").write_text("MODE=test\n", encoding="utf-8")
        (self.root / "private.key").write_text("dummy\n", encoding="utf-8")

        # Excluded and dot-prefixed directories must not be traversed
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "pkg.js").write_text("1;\n", encoding="utf-8")
        (self.root / ".hidden").mkdir()
        (self.root / ".hidden" / "visible.txt").write_text("no\n", encoding="utf-8")

        # Size boundary: exactly 1.5 MB kept, 1.5 MB + 1 byte skipped
        limit = 1536 * 1024
        (self.root / "exact_limit.txt").write_bytes(b"a" * limit)
        (self.root / "over_limit.txt").write_bytes(b"a" * (limit + 1))

        payload = self._list_files()
        rel_paths = [item["relative_path"] for item in payload["files"]]
        self.assertEqual(rel_paths, ["exact_limit.txt", "keep.py"])
        self.assertEqual(payload["count"], 2)

    def test_enforces_max_files_350_cap(self) -> None:
        for i in range(365):
            (self.root / f"f_{i:03d}.txt").write_text("ok\n", encoding="utf-8")

        payload = self._list_files()
        self.assertEqual(payload["count"], 350)
        self.assertEqual(len(payload["files"]), 350)
        self.assertEqual(payload["files"][0]["relative_path"], "f_000.txt")
        self.assertEqual(payload["files"][-1]["relative_path"], "f_349.txt")

    def test_rejects_symlink_files_and_symlink_directories(self) -> None:
        outside_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(outside_tmp.cleanup)
        outside_dir = Path(outside_tmp.name).resolve()
        outside_file = outside_dir / "escape.txt"
        outside_file.write_text("outside\n", encoding="utf-8")

        (self.root / "safe.txt").write_text("inside\n", encoding="utf-8")
        symlink_created = True
        try:
            os.symlink(outside_file, self.root / "link_file.txt")
            os.symlink(outside_dir, self.root / "link_dir", target_is_directory=True)
        except (OSError, NotImplementedError):
            symlink_created = False

        if symlink_created:
            payload = self._list_files()
        else:
            # Windows without symlink creation privilege (WinError 1314):
            # exercise entry.is_symlink() guard via wrapped os.scandir without skipping.
            (self.root / "link_file.txt").write_text("outside\n", encoding="utf-8")
            link_dir = self.root / "link_dir"
            link_dir.mkdir(exist_ok=True)
            (link_dir / "escape.txt").write_text("outside\n", encoding="utf-8")
            symlink_names = {"link_file.txt", "link_dir"}
            real_scandir = os.scandir

            class _SymlinkDirEntryProxy:
                def __init__(self, wrapped: os.DirEntry[str]) -> None:
                    self._wrapped = wrapped
                    self.name = wrapped.name
                    self.path = wrapped.path

                def is_symlink(self) -> bool:
                    return self.name in symlink_names or self._wrapped.is_symlink()

                def is_dir(self, *, follow_symlinks: bool = True) -> bool:
                    return self._wrapped.is_dir(follow_symlinks=follow_symlinks)

                def is_file(self, *, follow_symlinks: bool = True) -> bool:
                    return self._wrapped.is_file(follow_symlinks=follow_symlinks)

                def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
                    return self._wrapped.stat(follow_symlinks=follow_symlinks)

            class _WrappedSymlinkScandir:
                def __init__(self, path: str) -> None:
                    self._cm = real_scandir(path)

                def __enter__(self) -> Any:
                    it = self._cm.__enter__()
                    return (_SymlinkDirEntryProxy(entry) for entry in it)

                def __exit__(self, *args: Any) -> Any:
                    return self._cm.__exit__(*args)

            with mock.patch.object(os, "scandir", side_effect=_WrappedSymlinkScandir):
                payload = self._list_files()

        rel_paths = [item["relative_path"] for item in payload["files"]]
        self.assertEqual(rel_paths, ["safe.txt"])

    def test_rejects_reparse_point_directories_and_files(self) -> None:
        (self.root / "normal.txt").write_text("ok\n", encoding="utf-8")
        (self.root / "reparse_file.txt").write_text("blocked\n", encoding="utf-8")
        reparse_dir = self.root / "reparse_dir"
        reparse_dir.mkdir()
        (reparse_dir / "inside.txt").write_text("blocked\n", encoding="utf-8")

        # On Windows, os.DirEntry.stat(follow_symlinks=False) populates
        # st_file_attributes from WIN32_FIND_DATA (with st_ino == 0). Wrap
        # os.scandir entries to attach FILE_ATTRIBUTE_REPARSE_POINT directly so
        # the real path_security.stat_is_symlink_or_reparse guard is exercised
        # identically on Windows and POSIX.
        reparse_names = {"reparse_file.txt", "reparse_dir"}
        real_scandir = os.scandir

        class _ReparseStatProxy:
            def __init__(self, wrapped: os.stat_result) -> None:
                self._wrapped = wrapped
                self.st_file_attributes = (
                    getattr(wrapped, "st_file_attributes", 0)
                    | path_security.FILE_ATTRIBUTE_REPARSE_POINT
                )

            def __getattr__(self, attr: str) -> Any:
                return getattr(self._wrapped, attr)

        class _ReparseDirEntryProxy:
            def __init__(self, wrapped: os.DirEntry[str]) -> None:
                self._wrapped = wrapped
                self.name = wrapped.name
                self.path = wrapped.path

            def is_symlink(self) -> bool:
                return self._wrapped.is_symlink()

            def is_dir(self, *, follow_symlinks: bool = True) -> bool:
                return self._wrapped.is_dir(follow_symlinks=follow_symlinks)

            def is_file(self, *, follow_symlinks: bool = True) -> bool:
                return self._wrapped.is_file(follow_symlinks=follow_symlinks)

            def stat(self, *, follow_symlinks: bool = True) -> Any:
                st = self._wrapped.stat(follow_symlinks=follow_symlinks)
                if self.name in reparse_names:
                    return _ReparseStatProxy(st)
                return st

        class _WrappedScandir:
            def __init__(self, path: str) -> None:
                self._cm = real_scandir(path)

            def __enter__(self) -> Any:
                it = self._cm.__enter__()
                return (_ReparseDirEntryProxy(entry) for entry in it)

            def __exit__(self, *args: Any) -> Any:
                return self._cm.__exit__(*args)

        with mock.patch.object(os, "scandir", side_effect=_WrappedScandir):
            payload = self._list_files()

        rel_paths = [item["relative_path"] for item in payload["files"]]
        self.assertEqual(rel_paths, ["normal.txt"])

    def test_bounded_secret_checks_and_zero_os_lstat_or_resolve_calls(self) -> None:
        (self.root / "a.py").write_text("a = 1\n", encoding="utf-8")
        (self.root / "b.txt").write_text("b\n", encoding="utf-8")
        (self.root / "c.png").write_bytes(b"binary")
        (self.root / "d.zip").write_bytes(b"binary")
        (self.root / ".env").write_text("K=V\n", encoding="utf-8")
        sub = self.root / "sub"
        sub.mkdir()
        (sub / "e.md").write_text("# e\n", encoding="utf-8")

        with (
            mock.patch.object(
                ingest, "is_secret_file", wraps=ingest.is_secret_file
            ) as secret_spy,
            mock.patch.object(os, "lstat", wraps=os.lstat) as lstat_spy,
            mock.patch.object(Path, "resolve", wraps=Path.resolve) as resolve_spy,
        ):
            payload = self._list_files()

        self.assertEqual(
            [item["relative_path"] for item in payload["files"]],
            ["a.py", "b.txt", "sub/e.md"],
        )
        # Exactly 4 non-binary files checked once each: .env, a.py, b.txt, sub/e.md
        # Binary files (.png, .zip) must be filtered before is_secret_file.
        self.assertEqual(secret_spy.call_count, 4)
        self.assertEqual(lstat_spy.call_count, 0)
        self.assertEqual(resolve_spy.call_count, 0)

    def test_skips_unreadable_directory_and_entry_oserror(self) -> None:
        (self.root / "ok.txt").write_text("ok\n", encoding="utf-8")
        bad_dir = self.root / "bad_dir"
        bad_dir.mkdir()
        (bad_dir / "hidden.txt").write_text("nope\n", encoding="utf-8")

        real_scandir = os.scandir

        def _flaky_scandir(path: str) -> Any:
            if Path(path) == bad_dir:
                raise PermissionError("simulated permission denied")
            return real_scandir(path)

        with mock.patch.object(os, "scandir", side_effect=_flaky_scandir):
            payload = self._list_files()

        rel_paths = [item["relative_path"] for item in payload["files"]]
        self.assertEqual(rel_paths, ["ok.txt"])


if __name__ == "__main__":
    unittest.main()
