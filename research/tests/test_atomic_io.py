import ast
import importlib.util
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from research.tests import _bootstrap  # noqa: E402, F401
from research import atomic_io

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TestAtomicIO(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_atomic_io_uses_stdlib_only_imports(self) -> None:
        src = (REPO_ROOT / "research" / "atomic_io.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        stdlib_names = set(sys.stdlib_module_names)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertIn(
                        top,
                        stdlib_names,
                        f"Non-stdlib import '{alias.name}' found in research/atomic_io.py",
                    )
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(
                    node.level,
                    0,
                    "Relative import found in stdlib-only research/atomic_io.py",
                )
                assert node.module is not None
                top = node.module.split(".")[0]
                self.assertIn(
                    top,
                    stdlib_names,
                    f"Non-stdlib import '{node.module}' found in research/atomic_io.py",
                )

    def test_atomic_write_text_bytes_and_json_roundtrip_and_fsync(self) -> None:
        text_target = self.tmp / "nested" / "note.txt"
        bytes_target = self.tmp / "nested" / "blob.bin"
        json_target = self.tmp / "nested" / "state.json"

        with mock.patch.object(atomic_io.os, "fsync", wraps=os.fsync) as spy_fsync:
            atomic_io.atomic_write_text(text_target, "hello hugur\n")
            atomic_io.atomic_write_bytes(bytes_target, b"\x00\x01\xffhello")
            atomic_io.atomic_write_json(
                json_target, {"ok": True, "msg": "café"}, indent=2, ensure_ascii=False
            )

        self.assertEqual(spy_fsync.call_count, 3)
        self.assertEqual(text_target.read_text(encoding="utf-8"), "hello hugur\n")
        self.assertEqual(bytes_target.read_bytes(), b"\x00\x01\xffhello")
        self.assertEqual(
            json.loads(json_target.read_text(encoding="utf-8")),
            {"ok": True, "msg": "café"},
        )
        self.assertEqual(list((self.tmp / "nested").glob("*.tmp")), [])

    def test_temp_file_naming_is_unique_dot_prefixed_sibling(self) -> None:
        target = self.tmp / "config.json"
        seen_names: list[str] = []
        real_replace = os.replace

        def capture_replace(src: str, dst: str) -> None:
            seen_names.append(Path(src).name)
            real_replace(src, dst)

        with mock.patch("os.replace", side_effect=capture_replace):
            atomic_io.atomic_write_json(target, {"v": 1})
            atomic_io.atomic_write_json(target, {"v": 2})

        self.assertEqual(len(seen_names), 2)
        self.assertNotEqual(seen_names[0], seen_names[1])
        pid_prefix = f".{target.name}.{os.getpid()}."
        for name in seen_names:
            self.assertTrue(name.startswith(pid_prefix), name)
            self.assertTrue(name.endswith(".tmp"), name)

    def test_permission_error_retries_up_to_4_attempts_and_cleans_up(self) -> None:
        target = self.tmp / "retry.json"
        real_replace = os.replace
        calls = {"count": 0}

        def flaky_replace(src: str, dst: str) -> None:
            calls["count"] += 1
            if calls["count"] < 3:
                raise PermissionError("simulated AV lock")
            real_replace(src, dst)

        with (
            mock.patch("os.replace", side_effect=flaky_replace),
            mock.patch.object(atomic_io.time, "sleep") as spy_sleep,
        ):
            atomic_io.atomic_write_json(target, {"attempt": 3})

        self.assertEqual(calls["count"], 3)
        self.assertEqual(spy_sleep.call_count, 2)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"attempt": 3})
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

        perm_calls = {"count": 0}

        def permanent_lock(src: str, dst: str) -> None:
            perm_calls["count"] += 1
            raise PermissionError("permanent lock")

        with (
            mock.patch("os.replace", side_effect=permanent_lock),
            mock.patch.object(atomic_io.time, "sleep") as spy_sleep2,
        ):
            with self.assertRaises(PermissionError):
                atomic_io.atomic_write_json(target, {"attempt": "fail"})

        self.assertEqual(perm_calls["count"], 4)
        self.assertEqual(spy_sleep2.call_count, 3)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])
        # Original file must remain intact
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"attempt": 3})

    def test_cleanup_on_fsync_and_fdopen_errors(self) -> None:
        target = self.tmp / "fail_fsync.txt"
        with mock.patch("os.fsync", side_effect=OSError("simulated fsync failure")):
            with self.assertRaises(OSError):
                atomic_io.atomic_write_text(target, "should not persist")
        self.assertFalse(target.exists())
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

        # If os.fdopen fails before taking ownership of fd, fd must still be closed and temp unlinked
        closed_fds: list[int] = []
        real_close = os.close

        def track_close(fd: int) -> None:
            closed_fds.append(fd)
            real_close(fd)

        target2 = self.tmp / "fail_fdopen.bin"
        with (
            mock.patch("os.fdopen", side_effect=OSError("simulated fdopen failure")),
            mock.patch("os.close", side_effect=track_close),
        ):
            with self.assertRaises(OSError):
                atomic_io.atomic_write_bytes(target2, b"data")
        self.assertEqual(len(closed_fds), 1)
        self.assertFalse(target2.exists())
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

    def test_posix_mode_0600_enforcement(self) -> None:
        target = self.tmp / "secret.json"
        if os.name == "nt":
            with (
                mock.patch.object(atomic_io.os, "name", "posix"),
                mock.patch.object(atomic_io.os, "open", wraps=os.open) as spy_open,
                mock.patch.object(atomic_io.os, "chmod") as spy_chmod,
            ):
                atomic_io.atomic_write_text(target, '{"secret": true}', mode=0o600)
                self.assertEqual(spy_open.call_args[0][2], 0o600)
                chmod_modes = [c.args[1] for c in spy_chmod.call_args_list]
                self.assertIn(0o600, chmod_modes)
        else:
            atomic_io.atomic_write_text(target, '{"secret": true}', mode=0o600)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_atomic_write_tolerates_patched_os_name(self) -> None:
        """Patching os.name (e.g. simulating POSIX on Windows) must not break Path coercion."""
        other_os = "posix" if os.name == "nt" else "nt"
        path_target = self.tmp / "patched_os" / "as_path.txt"
        str_target = str(self.tmp / "patched_os" / "as_str.bin")
        with (
            mock.patch.object(atomic_io.os, "name", other_os),
            mock.patch.object(atomic_io.os, "chmod"),
        ):
            atomic_io.atomic_write_text(path_target, "ok", mode=0o600)
            atomic_io.atomic_write_bytes(str_target, b"ok", mode=0o600)

        self.assertEqual(path_target.read_text(encoding="utf-8"), "ok")
        self.assertEqual(Path(str_target).read_bytes(), b"ok")
        self.assertEqual(list((self.tmp / "patched_os").glob("*.tmp")), [])

    def test_symlink_and_directory_rejection(self) -> None:
        # Directory target rejection
        dir_target = self.tmp / "existing_dir"
        dir_target.mkdir()
        with self.assertRaises(ValueError):
            atomic_io.atomic_write_text(
                dir_target, "x", create_parents=False, reject_symlinks=True
            )

        # Symlink target rejection (real symlink on POSIX or mocked on Windows)
        link_target = self.tmp / "link_target.txt"
        real_file = self.tmp / "real_file.txt"
        real_file.write_text("original", encoding="utf-8")

        created_symlink = False
        try:
            link_target.symlink_to(real_file)
            created_symlink = True
        except OSError:
            created_symlink = False

        if created_symlink:
            with self.assertRaises(ValueError):
                atomic_io.atomic_write_text(
                    link_target, "overwrite", create_parents=False, reject_symlinks=True
                )
            self.assertEqual(real_file.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(self.tmp.glob("*.tmp")), [])

        # Pre-replace TOCTOU symlink rejection
        toctou_target = self.tmp / "toctou.txt"
        toctou_target.write_text("safe", encoding="utf-8")
        check_calls = {"count": 0}

        def fake_is_symlink(p: str) -> bool:
            if str(p) == str(toctou_target):
                check_calls["count"] += 1
                # First check passes; second (pre-replace) check detects symlink swap
                return check_calls["count"] >= 2
            return False

        with mock.patch.object(
            atomic_io, "_is_symlink_or_reparse", side_effect=fake_is_symlink
        ):
            with self.assertRaises(ValueError):
                atomic_io.atomic_write_text(
                    toctou_target,
                    "replaced",
                    create_parents=False,
                    reject_symlinks=True,
                )
        self.assertEqual(toctou_target.read_text(encoding="utf-8"), "safe")
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

    def test_cross_module_apply_pending_update_parity(self) -> None:
        """Verify standalone desktop/apply_pending_update.py matches atomic_io retry, fsync, and cleanup contract."""
        mod_path = REPO_ROOT / "desktop" / "apply_pending_update.py"
        spec = importlib.util.spec_from_file_location(
            "desktop_apply_pending_update_parity", mod_path
        )
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        apu = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(apu)

        target = self.tmp / "current.json"
        real_replace = os.replace
        calls = {"count": 0}

        def flaky_replace(src: str, dst: str) -> None:
            calls["count"] += 1
            if calls["count"] < 3:
                raise PermissionError("simulated updater lock")
            real_replace(src, dst)

        with (
            mock.patch("os.fsync", wraps=os.fsync) as spy_fsync,
            mock.patch("os.replace", side_effect=flaky_replace),
            mock.patch.object(apu.time, "sleep") as spy_sleep,
        ):
            apu._atomic_write_json(target, {"version": "2.0.0"})

        self.assertEqual(spy_fsync.call_count, 1)
        self.assertEqual(calls["count"], 3)
        self.assertEqual(spy_sleep.call_count, 2)
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")), {"version": "2.0.0"}
        )
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

        # Permanent PermissionError exhausts 4 attempts and cleans up temp file
        perm_calls = {"count": 0}

        def always_lock(src: str, dst: str) -> None:
            perm_calls["count"] += 1
            raise PermissionError("permanent updater lock")

        with (
            mock.patch("os.replace", side_effect=always_lock),
            mock.patch.object(apu.time, "sleep"),
        ):
            with self.assertRaises(PermissionError):
                apu._atomic_write_json(target, {"version": "3.0.0"})

        self.assertEqual(perm_calls["count"], 4)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")), {"version": "2.0.0"}
        )

    def test_no_fixed_tmp_suffix_writes_in_migrated_modules(self) -> None:
        migrated = [
            REPO_ROOT / "desktop" / "bridge_server.py",
            REPO_ROOT / "research" / "skill_learner.py",
            REPO_ROOT / "research" / "finetune_studio.py",
        ]
        for path in migrated:
            content = path.read_text(encoding="utf-8")
            self.assertNotIn('.with_suffix(".tmp")', content, str(path))
            self.assertNotIn('.with_suffix(".json.tmp")', content, str(path))


if __name__ == "__main__":
    unittest.main()
