"""Unit and regression tests for the stat-validated workspace candidate index cache."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import context_engine
import ingest

_NONCE_RE = re.compile(r"--- UNTRUSTED DATA (BEGIN|END) \[([0-9a-fA-F]+)\] ---")


def _synth_secret_token() -> str:
    return "ghp_" + ("X" * 36)


def _normalize_nonces(text: str) -> str:
    return _NONCE_RE.sub(r"--- UNTRUSTED DATA \1 [NONCE] ---", text)


def _extract_nonces(text: str) -> list[str]:
    return [m.group(2) for m in _NONCE_RE.finditer(text) if m.group(1) == "BEGIN"]


class TestWorkspaceCandidateIndexCache(unittest.TestCase):
    def setUp(self) -> None:
        context_engine.clear_workspace_context_cache()

    def tearDown(self) -> None:
        context_engine.clear_workspace_context_cache()

    def test_warm_turn_zero_reads_and_zero_secret_scans_with_fresh_nonces(self) -> None:
        secret_tok = _synth_secret_token()
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "auth_service.py").write_text(
                "from token_helper import verify_jwt\ndef login_user():\n    return verify_jwt('x')\n",
                encoding="utf-8",
            )
            (ws / "token_helper.py").write_text(
                "def verify_jwt(tok):\n    return bool(tok)\n",
                encoding="utf-8",
            )
            (ws / "secret_cfg.py").write_text(
                f"API_TOKEN = '{secret_tok}'\n",
                encoding="utf-8",
            )
            (ws / "binary_blob.py").write_bytes(b"def f():\n    pass\n\x00\x01\x02")
            (ws / "huge_file.py").write_bytes(b"x" * 600_000)

            orig_read_bytes = Path.read_bytes
            orig_scan = ingest.scan_secret_content
            read_paths_turn1: list[str] = []

            def _track_read_turn1(self_path: Path) -> bytes:
                read_paths_turn1.append(self_path.name)
                return orig_read_bytes(self_path)

            with mock.patch.object(Path, "read_bytes", _track_read_turn1):
                ctx1 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="fix login_user authentication", max_chars=4000
                )

            # Oversized file must be rejected via os.lstat before reading bytes.
            self.assertNotIn("huge_file.py", read_paths_turn1)
            self.assertIn("auth_service.py", ctx1)
            self.assertIn("token_helper.py", ctx1)
            self.assertNotIn("secret_cfg.py", ctx1)
            self.assertNotIn("binary_blob.py", ctx1)
            self.assertNotIn("huge_file.py", ctx1)
            self.assertNotIn(secret_tok, ctx1)

            # Verify raw secret values are never stored in cache entries.
            for entry in context_engine._WORKSPACE_CANDIDATE_CACHE._entries.values():
                self.assertNotIn(secret_tok, entry.snippet_2800)
                self.assertNotIn(secret_tok, entry.head_low)
                self.assertNotIn(secret_tok, entry.reject_reason)

            # Turn 2 on unchanged workspace must invoke read_bytes and scan_secret_content zero times.
            with (
                mock.patch.object(
                    Path, "read_bytes", side_effect=orig_read_bytes
                ) as mock_read,
                mock.patch.object(
                    ingest, "scan_secret_content", side_effect=orig_scan
                ) as mock_scan,
            ):
                ctx2 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="fix login_user authentication", max_chars=4000
                )

            self.assertEqual(mock_read.call_count, 0)
            self.assertEqual(mock_scan.call_count, 0)
            self.assertEqual(_normalize_nonces(ctx1), _normalize_nonces(ctx2))

            nonces1 = set(_extract_nonces(ctx1))
            nonces2 = set(_extract_nonces(ctx2))
            self.assertTrue(nonces1)
            self.assertTrue(nonces2)
            self.assertTrue(nonces1.isdisjoint(nonces2))

    def test_file_modification_invalidates_cache_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            target = ws / "service.py"
            other = ws / "helper.py"
            target.write_text(
                "def alpha_handler():\n    return 'v1'\n", encoding="utf-8"
            )
            other.write_text("def helper_fn():\n    return 1\n", encoding="utf-8")

            ctx1 = context_engine.iterative_retrieve_workspace_context(
                ws, query="alpha_handler"
            )
            self.assertIn("alpha_handler", ctx1)
            self.assertIn("'v1'", ctx1)

            # Modify content and size of target only; bump mtime to be immune to coarse clock granularity.
            target.write_text(
                "def beta_handler():\n    return 'version_two_updated'\n",
                encoding="utf-8",
            )
            st = os.lstat(target)
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

            orig_read_bytes = Path.read_bytes
            read_files: list[str] = []

            def _track_read(self_path: Path) -> bytes:
                read_files.append(self_path.name)
                return orig_read_bytes(self_path)

            with mock.patch.object(Path, "read_bytes", _track_read):
                ctx2 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="beta_handler"
                )

            self.assertEqual(read_files, ["service.py"])
            self.assertIn("beta_handler", ctx2)
            self.assertIn("version_two_updated", ctx2)
            self.assertNotIn("alpha_handler", ctx2)

    def test_adding_secret_invalidates_and_excludes_file_on_next_turn(self) -> None:
        secret_tok = _synth_secret_token()
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = ws / "settings.py"
            clean = ws / "main.py"
            cfg.write_text(
                "def load_settings():\n    return {'mode': 'dev'}\n", encoding="utf-8"
            )
            clean.write_text("def run_app():\n    return True\n", encoding="utf-8")

            ctx1 = context_engine.iterative_retrieve_workspace_context(
                ws, query="load_settings"
            )
            self.assertIn("settings.py", ctx1)

            # Add secret to previously clean file.
            cfg.write_text(
                f"TOKEN = '{secret_tok}'\ndef load_settings():\n    return TOKEN\n",
                encoding="utf-8",
            )
            st = os.lstat(cfg)
            os.utime(cfg, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

            ctx2 = context_engine.iterative_retrieve_workspace_context(
                ws, query="load_settings"
            )
            self.assertNotIn("settings.py", ctx2)
            self.assertNotIn(secret_tok, ctx2)
            self.assertIn("main.py", ctx2)

            # Turn 3: negatively cached secret file stays excluded with 0 reads and 0 secret scans.
            with (
                mock.patch.object(
                    Path, "read_bytes", side_effect=Path.read_bytes
                ) as mock_read,
                mock.patch.object(
                    ingest,
                    "scan_secret_content",
                    side_effect=ingest.scan_secret_content,
                ) as mock_scan,
            ):
                ctx3 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="load_settings"
                )

            self.assertEqual(mock_read.call_count, 0)
            self.assertEqual(mock_scan.call_count, 0)
            self.assertNotIn("settings.py", ctx3)
            self.assertNotIn(secret_tok, ctx3)

    def test_replacing_file_with_symlink_excludes_immediately(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            tempfile.TemporaryDirectory() as ext_td,
        ):
            ws = Path(td)
            outside = Path(ext_td) / "external.py"
            outside.write_text(
                "def external_secret_fn():\n    return 'outside'\n", encoding="utf-8"
            )

            target = ws / "module.py"
            keep = ws / "main.py"
            target.write_text("def local_fn():\n    return 'local'\n", encoding="utf-8")
            keep.write_text("def main_fn():\n    return 'ok'\n", encoding="utf-8")

            ctx1 = context_engine.iterative_retrieve_workspace_context(
                ws, query="local_fn"
            )
            self.assertIn("module.py", ctx1)

            # Replace the cached regular file with a symlink to an external file.
            target.unlink()
            try:
                os.symlink(outside, target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"Symlinks not supported on this user/platform: {exc}")

            ctx2 = context_engine.iterative_retrieve_workspace_context(
                ws, query="local_fn external_secret_fn"
            )
            self.assertNotIn("module.py", ctx2)
            self.assertNotIn("external_secret_fn", ctx2)
            self.assertIn("main.py", ctx2)

    def test_warm_output_matches_uncached_small_and_large_workspaces(self) -> None:
        # Small workspace (<= 6 files -> per_file_cap = 2800)
        with tempfile.TemporaryDirectory() as td_small:
            ws_small = Path(td_small)
            (ws_small / "main.py").write_text(
                "from worker import process_job\ndef main():\n    return process_job()\n"
                + ("# pad\n" * 600),
                encoding="utf-8",
            )
            (ws_small / "worker.py").write_text(
                "def process_job():\n    return 42\n" + ("# detail\n" * 500),
                encoding="utf-8",
            )
            (ws_small / "readme.md").write_text(
                "# Demo\nOverview text.\n", encoding="utf-8"
            )

            for q in ("process_job main", ""):
                context_engine.clear_workspace_context_cache()
                cold = context_engine.iterative_retrieve_workspace_context(
                    ws_small, query=q, max_chars=12000
                )
                warm = context_engine.iterative_retrieve_workspace_context(
                    ws_small, query=q, max_chars=12000
                )
                self.assertTrue(cold)
                self.assertEqual(_normalize_nonces(cold), _normalize_nonces(warm))

        # Large workspace (> 120 files -> 120-candidate cap & per_file_cap = 2200)
        with tempfile.TemporaryDirectory() as td_large:
            ws_large = Path(td_large)
            for i in range(135):
                body = f"def handler_{i:03d}():\n    return {i}\n" + (
                    f"# line {i:03d}\n" * 300
                )
                (ws_large / f"mod_{i:03d}.py").write_text(body, encoding="utf-8")

            for q in ("handler_005 handler_042", ""):
                context_engine.clear_workspace_context_cache()
                cold = context_engine.iterative_retrieve_workspace_context(
                    ws_large, query=q, max_chars=12000
                )
                warm = context_engine.iterative_retrieve_workspace_context(
                    ws_large, query=q, max_chars=12000
                )
                self.assertTrue(cold)
                self.assertEqual(_normalize_nonces(cold), _normalize_nonces(warm))

    def test_lru_eviction_and_thread_safety(self) -> None:
        cache = context_engine._CandidateIndexCache(max_entries=3)
        for i in range(4):
            cache.put(
                f"k{i}",
                context_engine._CachedFileEntry(stat_sig=(i, i, i), rel=f"f{i}.py"),
            )
        self.assertEqual(len(cache), 3)
        self.assertIsNone(cache.get("k0", (0, 0, 0)))
        self.assertIsNotNone(cache.get("k1", (1, 1, 1)))
        # Accessing k1 makes k1 MRU, so inserting k4 evicts k2.
        cache.put(
            "k4", context_engine._CachedFileEntry(stat_sig=(4, 4, 4), rel="f4.py")
        )
        self.assertIsNone(cache.get("k2", (2, 2, 2)))
        self.assertIsNotNone(cache.get("k1", (1, 1, 1)))
        # Stat mismatch evicts stale entry.
        self.assertIsNone(cache.get("k1", (999, 1, 1)))
        self.assertEqual(len(cache), 2)

        # Concurrent queries on the same workspace must not race on candidate scores.
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "alpha.py").write_text(
                "def alpha_only():\n    return 'A'\n", encoding="utf-8"
            )
            (ws / "beta.py").write_text(
                "def beta_only():\n    return 'B'\n", encoding="utf-8"
            )
            errors: list[Exception] = []

            def _worker(query_str: str, expected_first: str) -> None:
                try:
                    for _ in range(15):
                        out = context_engine.iterative_retrieve_workspace_context(
                            ws, query=query_str, max_chars=4000
                        )
                        first_src = out.splitlines()[1]
                        if expected_first not in first_src:
                            raise AssertionError(
                                f"Expected {expected_first} first for {query_str}, got: {first_src}"
                            )
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=_worker, args=("alpha_only", "alpha.py")),
                threading.Thread(target=_worker, args=("beta_only", "beta.py")),
                threading.Thread(target=_worker, args=("alpha_only", "alpha.py")),
                threading.Thread(target=_worker, args=("beta_only", "beta.py")),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])

    def test_warm_turn_zero_walk_and_scandir_and_subdir_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            pkg = ws / "pkg"
            pkg.mkdir()
            (ws / "main.py").write_text(
                "from pkg.worker import run_worker\ndef entry():\n    return run_worker()\n",
                encoding="utf-8",
            )
            (pkg / "worker.py").write_text(
                "def run_worker():\n    return 'ok'\n", encoding="utf-8"
            )

            # Cold turn populates both candidate cache and workspace tree snapshot cache.
            ctx1 = context_engine.iterative_retrieve_workspace_context(
                ws, query="run_worker entry", max_chars=4000
            )
            self.assertIn("main.py", ctx1)
            self.assertIn("pkg/worker.py", ctx1)
            self.assertGreater(len(context_engine._WORKSPACE_CANDIDATE_CACHE), 0)
            self.assertGreater(len(context_engine._WORKSPACE_TREE_CACHE), 0)

            # Warm turn must execute 0 os.walk, 0 os.scandir, and 0 read_bytes calls.
            with (
                mock.patch.object(os, "walk", side_effect=os.walk) as mock_walk,
                mock.patch.object(
                    os, "scandir", side_effect=os.scandir
                ) as mock_scandir,
                mock.patch.object(
                    Path, "read_bytes", side_effect=Path.read_bytes
                ) as mock_read,
            ):
                ctx2 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="run_worker entry", max_chars=4000
                )

            self.assertEqual(mock_walk.call_count, 0)
            self.assertEqual(mock_scandir.call_count, 0)
            self.assertEqual(mock_read.call_count, 0)
            self.assertEqual(_normalize_nonces(ctx1), _normalize_nonces(ctx2))

            # Adding a new file in a subdirectory must invalidate the tree snapshot immediately.
            new_file = pkg / "metrics_collector.py"
            new_file.write_text(
                "def collect_metrics():\n    return {'latency_ms': 1}\n",
                encoding="utf-8",
            )
            st_pkg = os.lstat(pkg)
            os.utime(pkg, ns=(st_pkg.st_atime_ns, st_pkg.st_mtime_ns + 1_000_000_000))

            ctx3 = context_engine.iterative_retrieve_workspace_context(
                ws, query="collect_metrics", max_chars=4000
            )
            self.assertIn("pkg/metrics_collector.py", ctx3)

            # clear_workspace_context_cache must clear both candidate and tree snapshot caches.
            context_engine.clear_workspace_context_cache()
            self.assertEqual(len(context_engine._WORKSPACE_CANDIDATE_CACHE), 0)
            self.assertEqual(len(context_engine._WORKSPACE_TREE_CACHE), 0)

    def test_warm_turn_hits_cache_when_direntry_stat_returns_zero_inode(self) -> None:
        """Regression test for Windows: DirEntry.stat(follow_symlinks=False) has st_ino=0 while os.lstat returns NTFS file index."""
        real_scandir = os.scandir

        class _ZeroInodeDirEntry:
            def __init__(self, inner) -> None:
                self._inner = inner

            def __getattr__(self, name: str):
                return getattr(self._inner, name)

            def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
                st = self._inner.stat(follow_symlinks=follow_symlinks)
                if not follow_symlinks:
                    return os.stat_result(
                        (
                            st.st_mode,
                            0,
                            0,
                            0,
                            st.st_uid,
                            st.st_gid,
                            st.st_size,
                            st.st_atime,
                            st.st_mtime,
                            st.st_ctime,
                        )
                    )
                return st

        class _ZeroInodeScandir:
            def __init__(self, path) -> None:
                self._cm = real_scandir(path)
                self._it = self._cm

            def __enter__(self):
                self._it = self._cm.__enter__()
                return self

            def __exit__(self, *exc):
                return self._cm.__exit__(*exc)

            def __iter__(self):
                return self

            def __next__(self):
                return _ZeroInodeDirEntry(next(self._it))

            def close(self) -> None:
                self._cm.close()

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "app.py").write_text(
                "def run_app():\n    return 'ok'\n", encoding="utf-8"
            )
            with mock.patch(
                "os.scandir", side_effect=lambda p=".": _ZeroInodeScandir(p)
            ):
                ctx1 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="run_app", max_chars=4000
                )
            self.assertIn("app.py", ctx1)

            with (
                mock.patch.object(
                    os, "scandir", side_effect=os.scandir
                ) as mock_scandir,
                mock.patch.object(
                    Path, "read_bytes", autospec=True, side_effect=Path.read_bytes
                ) as mock_read,
            ):
                ctx2 = context_engine.iterative_retrieve_workspace_context(
                    ws, query="run_app", max_chars=4000
                )

            self.assertEqual(mock_scandir.call_count, 0)
            self.assertEqual(mock_read.call_count, 0)
            self.assertEqual(_normalize_nonces(ctx1), _normalize_nonces(ctx2))

    def test_stat_is_symlink_or_reparse_handles_none_file_attributes(self) -> None:
        """On Windows, synthetic os.stat_result tuples have st_file_attributes=None; must not raise TypeError or weaken rejection."""
        import stat as stat_mod
        from types import SimpleNamespace

        import plugin_manager

        reparse_flag = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        for helper in (
            context_engine._stat_is_symlink_or_reparse,
            plugin_manager.PluginBundleManager._stat_is_symlink_or_reparse,
        ):
            reg_none = SimpleNamespace(
                st_mode=stat_mod.S_IFREG | 0o644, st_file_attributes=None
            )
            self.assertFalse(helper(reg_none))

            lnk_none = SimpleNamespace(
                st_mode=stat_mod.S_IFLNK | 0o777, st_file_attributes=None
            )
            self.assertTrue(helper(lnk_none))

            junction_reparse = SimpleNamespace(
                st_mode=stat_mod.S_IFDIR | 0o755, st_file_attributes=reparse_flag | 0x10
            )
            self.assertTrue(helper(junction_reparse))

            reg_normal = SimpleNamespace(
                st_mode=stat_mod.S_IFREG | 0o644, st_file_attributes=0x20
            )
            self.assertFalse(helper(reg_normal))


if __name__ == "__main__":
    unittest.main()
