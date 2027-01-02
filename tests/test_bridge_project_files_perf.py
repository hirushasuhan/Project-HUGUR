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
        (self.root / "trailing.").write_text("dot\n", encoding="utf-8")
        (self.root / "multi...").write_text("dots\n", encoding="utf-8")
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
                "multi...",
                "trailing.",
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

        self.assertEqual(by_rel["trailing."]["ext"], "")
        self.assertEqual(by_rel["multi..."]["ext"], "")
        self.assertEqual(by_rel[".gitignore"]["ext"], "")
        self.assertEqual(by_rel["b.PY"]["ext"], ".py")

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
        try:
            os.symlink(outside_file, self.root / "link_file.txt")
            os.symlink(outside_dir, self.root / "link_dir")
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks not supported on this platform")

        payload = self._list_files()
        rel_paths = [item["relative_path"] for item in payload["files"]]
        self.assertEqual(rel_paths, ["safe.txt"])

    def test_rejects_reparse_point_directories_and_files(self) -> None:
        (self.root / "normal.txt").write_text("ok\n", encoding="utf-8")
        (self.root / "reparse_file.txt").write_text("blocked\n", encoding="utf-8")
        reparse_dir = self.root / "reparse_dir"
        reparse_dir.mkdir()
        (reparse_dir / "inside.txt").write_text("blocked\n", encoding="utf-8")

        reparse_file_ino = os.lstat(self.root / "reparse_file.txt").st_ino
        reparse_dir_ino = os.lstat(reparse_dir).st_ino
        real_check = path_security.stat_is_symlink_or_reparse

        def _fake_reparse(st: os.stat_result) -> bool:
            if st.st_ino in {reparse_file_ino, reparse_dir_ino}:
                return True
            return real_check(st)

        with mock.patch.object(
            path_security, "stat_is_symlink_or_reparse", side_effect=_fake_reparse
        ):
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
