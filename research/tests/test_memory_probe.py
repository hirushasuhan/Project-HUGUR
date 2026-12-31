"""Unit tests for research/memory_probe.py."""

from __future__ import annotations

import builtins
import io
import sys
import types
import unittest
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from research.tests import _bootstrap  # noqa: F401

from research import memory_probe


class TestMemoryProbe(unittest.TestCase):
    def test_rss_bytes_linux_reads_proc_statm(self) -> None:
        fake_statm = io.StringIO("4096 1234 512 0 0 0 0\n")
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(builtins, "open", return_value=fake_statm),
            mock.patch.object(
                memory_probe.os, "sysconf", return_value=4096, create=True
            ),
        ):
            self.assertEqual(memory_probe.rss_bytes(), 1234 * 4096)

    def test_rss_bytes_falls_back_to_psutil_when_proc_unavailable(self) -> None:
        fake_psutil = types.ModuleType("psutil")

        class _FakeMemInfo:
            rss = 98_765_432

        class _FakeProcess:
            def memory_info(self):
                return _FakeMemInfo()

        fake_psutil.Process = _FakeProcess  # type: ignore[attr-defined]
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(builtins, "open", side_effect=OSError("no /proc")),
            mock.patch.dict(sys.modules, {"psutil": fake_psutil}),
        ):
            self.assertEqual(memory_probe.rss_bytes(), 98_765_432)

    def test_rss_bytes_returns_none_when_all_probes_fail(self) -> None:
        real_import = builtins.__import__

        def _fail_psutil(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "psutil":
                raise ImportError("psutil unavailable")
            return real_import(name, globals, locals, fromlist, level)

        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.dict(sys.modules, {"psutil": None}),
            mock.patch.object(builtins, "__import__", side_effect=_fail_psutil),
        ):
            self.assertIsNone(memory_probe.rss_bytes())

    def test_get_windows_ram_stats_returns_none_on_non_windows(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(memory_probe.get_windows_ram_stats())

    def test_get_windows_ram_stats_mocked_win32_success_and_error(self) -> None:
        class _FakeKernel32:
            def GlobalMemoryStatusEx(self, ptr):
                obj = ptr._obj
                obj.dwMemoryLoad = 42
                obj.ullTotalPhys = 16 * 1024 * 1024 * 1024
                obj.ullAvailPhys = 8 * 1024 * 1024 * 1024
                obj.ullAvailPageFile = 4 * 1024 * 1024 * 1024
                return 1

        fake_windll = types.SimpleNamespace(kernel32=_FakeKernel32())
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(memory_probe.ctypes, "windll", fake_windll, create=True),
        ):
            stats = memory_probe.get_windows_ram_stats()
            self.assertEqual(
                stats,
                {
                    "total_ram_mb": 16384.0,
                    "avail_ram_mb": 8192.0,
                    "memory_load_pct": 42.0,
                    "page_avail_mb": 4096.0,
                },
            )

        class _FailingKernel32:
            def GlobalMemoryStatusEx(self, _ptr):
                raise OSError("win32 failure")

        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(
                memory_probe.ctypes,
                "windll",
                types.SimpleNamespace(kernel32=_FailingKernel32()),
                create=True,
            ),
        ):
            self.assertIsNone(memory_probe.get_windows_ram_stats())

    def test_trim_current_process_working_set_non_windows_and_mocked_win32(
        self,
    ) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(memory_probe.trim_current_process_working_set(), 0)

        calls: list[int] = []
        fake_k32 = types.SimpleNamespace(GetCurrentProcess=lambda: 77)
        fake_psapi = types.SimpleNamespace(EmptyWorkingSet=calls.append)
        fake_windll = types.SimpleNamespace(kernel32=fake_k32, psapi=fake_psapi)
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(memory_probe.ctypes, "windll", fake_windll, create=True),
        ):
            self.assertEqual(memory_probe.trim_current_process_working_set(), 1)
            self.assertEqual(calls, [77])

        bad_psapi = types.SimpleNamespace(
            EmptyWorkingSet=mock.Mock(side_effect=OSError("access denied"))
        )
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(
                memory_probe.ctypes,
                "windll",
                types.SimpleNamespace(kernel32=fake_k32, psapi=bad_psapi),
                create=True,
            ),
        ):
            self.assertEqual(memory_probe.trim_current_process_working_set(), 0)


if __name__ == "__main__":
    unittest.main()
