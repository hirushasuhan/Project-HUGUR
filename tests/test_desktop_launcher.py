"""Unit tests for SemVer bridge checks and cross-platform executable discovery in desktop_launcher."""

from __future__ import annotations

import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from desktop import desktop_launcher
from research import desktop_hook


def _make_executable(path: Path, content: bytes = b"#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if os.name != "nt":
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_non_executable(path: Path, content: bytes = b"not-exec") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if os.name != "nt":
        path.chmod(0o644)
    return path


class _FakeHTTPResponse:
    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        raw = (
            payload.encode("utf-8")
            if isinstance(payload, str)
            else json.dumps(payload).encode("utf-8")
        )
        self._buf = io.BytesIO(raw)

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return False


class TestBridgeSemVerCheck(unittest.TestCase):
    """Verify is_bridge_server_running compares versions using SemVer 2.0.0 ordering."""

    def _run_health_check(
        self,
        status_payload: object,
        *,
        status_code: int = 200,
        update_status_code: int = 200,
        use_fallback: bool = False,
    ) -> bool:
        def fake_urlopen(req: object, timeout: float = 0.8) -> _FakeHTTPResponse:
            url = getattr(req, "full_url", str(req))
            if url.endswith("/api/status"):
                return _FakeHTTPResponse(status_code, status_payload)
            if url.endswith("/api/update/status"):
                return _FakeHTTPResponse(update_status_code, {"ok": True})
            raise AssertionError(f"Unexpected URL requested: {url}")

        patch_key = (
            mock.patch.object(desktop_launcher, "_semver_sort_key", None)
            if use_fallback
            else mock.patch.object(
                desktop_launcher,
                "_semver_sort_key",
                desktop_launcher._semver_sort_key,
            )
        )
        with (
            patch_key,
            mock.patch.object(
                desktop_launcher.urllib.request, "urlopen", side_effect=fake_urlopen
            ),
        ):
            return desktop_launcher.is_bridge_server_running()

    def test_accepts_semver_versions_at_or_above_1_3_0(self) -> None:
        accepted = ("1.3.0", "1.5.4-beta.2", "1.10.0", "1.11.0", "1.20.0", "2.0.0")
        for use_fallback in (False, True):
            for version in accepted:
                with self.subTest(version=version, fallback=use_fallback):
                    self.assertTrue(
                        self._run_health_check(
                            {"version": version}, use_fallback=use_fallback
                        )
                    )

    def test_rejects_older_prerelease_and_malformed_versions(self) -> None:
        rejected: tuple[object, ...] = (
            "1.2.9",
            "1.3.0-beta.1",
            "0.9.9",
            "",
            "   ",
            "not-a-version",
            "1.2",
            "v1.5.0",
            "1.03.0",
            "1.3.0+build.1",
            None,
            123,
        )
        for use_fallback in (False, True):
            for version in rejected:
                with self.subTest(version=version, fallback=use_fallback):
                    self.assertFalse(
                        self._run_health_check(
                            {"version": version}, use_fallback=use_fallback
                        )
                    )

    def test_rejects_missing_version_and_non_dict_or_bad_status(self) -> None:
        self.assertFalse(self._run_health_check({}))
        self.assertFalse(self._run_health_check(["1.10.0"]))
        self.assertFalse(self._run_health_check({"version": "1.10.0"}, status_code=500))
        self.assertFalse(
            self._run_health_check({"version": "1.10.0"}, update_status_code=404)
        )


class TestNativeDesktopExecutableDiscovery(unittest.TestCase):
    """Verify Windows, Linux, and macOS discovery in find_native_desktop_executable."""

    def test_windows_prefers_hugur_over_pai_and_uses_localappdata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curr = root / "desktop"
            curr.mkdir()
            local_app = root / "localappdata"
            hugur_exe = local_app / "Programs" / "HUGUR" / "hugur-desktop.exe"
            pai_exe = curr / "pai-desktop.exe"
            hugur_exe.parent.mkdir(parents=True)
            hugur_exe.write_bytes(b"MZ")
            pai_exe.write_bytes(b"MZ")

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "win32"),
                mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                mock.patch.dict(
                    os.environ, {"LOCALAPPDATA": str(local_app)}, clear=False
                ),
            ):
                found = desktop_launcher.find_native_desktop_executable()
                self.assertEqual(found, str(hugur_exe.resolve()))

    def test_windows_missing_localappdata_does_not_resolve_relative_programs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curr = root / "desktop"
            curr.mkdir()
            cwd_dir = root / "cwd"
            rel_exe = cwd_dir / "Programs" / "HUGUR" / "hugur-desktop.exe"
            rel_exe.parent.mkdir(parents=True)
            rel_exe.write_bytes(b"MZ")

            orig_cwd = os.getcwd()
            try:
                os.chdir(cwd_dir)
                env_without_local = os.environ.copy()
                env_without_local.pop("LOCALAPPDATA", None)
                with (
                    mock.patch.object(desktop_launcher.sys, "platform", "win32"),
                    mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                    mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                    mock.patch.dict(os.environ, env_without_local, clear=True),
                ):
                    self.assertIsNone(desktop_launcher.find_native_desktop_executable())
            finally:
                os.chdir(orig_cwd)

    def test_linux_discovers_extensionless_binary_and_skips_non_executable(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curr = root / "desktop"
            curr.mkdir()
            home = root / "home"
            home.mkdir()

            non_exec = _make_non_executable(
                curr / "src-tauri" / "target" / "release" / "hugur-desktop"
            )
            exec_bin = _make_executable(home / ".local" / "bin" / "hugur-desktop")

            def fake_access(path: object, mode: int) -> bool:
                return Path(str(path)).resolve() == exec_bin.resolve()

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "linux"),
                mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                mock.patch.object(
                    desktop_launcher, "_safe_home_dir", return_value=home
                ),
                mock.patch.object(
                    desktop_launcher.os,
                    "access",
                    side_effect=fake_access if os.name == "nt" else os.access,
                ),
                mock.patch.object(desktop_launcher.shutil, "which", return_value=None),
            ):
                found = desktop_launcher.find_native_desktop_executable()
                self.assertEqual(found, str(exec_bin.resolve()))
                self.assertNotEqual(found, str(non_exec.resolve()))

    def test_linux_discovers_appimage_and_which_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curr = root / "desktop"
            curr.mkdir()
            home = root / "home"
            appimage = _make_executable(
                home / "Applications" / "HUGUR Studio_1.5.4-beta.6_amd64.AppImage"
            )

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "linux"),
                mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                mock.patch.object(
                    desktop_launcher, "_safe_home_dir", return_value=home
                ),
                mock.patch.object(desktop_launcher.shutil, "which", return_value=None),
            ):
                found = desktop_launcher.find_native_desktop_executable()
                self.assertEqual(found, str(appimage.resolve()))

            appimage.unlink()
            with (
                mock.patch.object(desktop_launcher.sys, "platform", "linux"),
                mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                mock.patch.object(
                    desktop_launcher, "_safe_home_dir", return_value=home
                ),
                mock.patch.object(
                    desktop_launcher.shutil,
                    "which",
                    side_effect=lambda name: (
                        "/usr/local/bin/pai-desktop" if name == "pai-desktop" else None
                    ),
                ),
            ):
                self.assertEqual(
                    desktop_launcher.find_native_desktop_executable(),
                    "/usr/local/bin/pai-desktop",
                )

    def test_macos_discovers_hugur_studio_app_bundle_and_skips_non_executable(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curr = root / "desktop"
            curr.mkdir()
            home = root / "home"

            macos_dir = (
                home / "Applications" / "HUGUR Studio.app" / "Contents" / "MacOS"
            )
            non_exec = _make_non_executable(macos_dir / "hugur-desktop")
            exec_bundle_bin = _make_executable(macos_dir / "HUGUR Studio")

            def fake_access(path: object, mode: int) -> bool:
                return Path(str(path)).resolve() == exec_bundle_bin.resolve()

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "darwin"),
                mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                mock.patch.object(
                    desktop_launcher, "_safe_home_dir", return_value=home
                ),
                mock.patch.object(
                    desktop_launcher.os,
                    "access",
                    side_effect=fake_access if os.name == "nt" else os.access,
                ),
                mock.patch.object(desktop_launcher.shutil, "which", return_value=None),
            ):
                found = desktop_launcher.find_native_desktop_executable()
                self.assertEqual(found, str(exec_bundle_bin.resolve()))
                self.assertNotEqual(found, str(non_exec.resolve()))


class TestBrowserAppExecutableDiscovery(unittest.TestCase):
    """Verify Windows, Linux, and macOS discovery in find_browser_app_executable."""

    def test_windows_uses_localappdata_and_ignores_missing_localappdata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_app = Path(tmp) / "localappdata"
            chrome_exe = local_app / "Google" / "Chrome" / "Application" / "chrome.exe"
            chrome_exe.parent.mkdir(parents=True)
            chrome_exe.write_bytes(b"MZ")

            local_app_resolved = local_app.resolve()
            real_isfile = os.path.isfile

            def isolated_isfile(path: object) -> bool:
                try:
                    Path(str(path)).resolve().relative_to(local_app_resolved)
                except (OSError, ValueError):
                    return False
                return real_isfile(path)

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "win32"),
                mock.patch.dict(
                    os.environ, {"LOCALAPPDATA": str(local_app)}, clear=False
                ),
                mock.patch.object(
                    desktop_launcher.os.path, "isfile", side_effect=isolated_isfile
                ),
                mock.patch.object(desktop_launcher.shutil, "which", return_value=None),
            ):
                self.assertEqual(
                    desktop_launcher.find_browser_app_executable(), str(chrome_exe)
                )

            env_without_local = os.environ.copy()
            env_without_local.pop("LOCALAPPDATA", None)
            checked_paths: list[str] = []

            def record_and_reject(path: object) -> bool:
                checked_paths.append(str(path))
                return False

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "win32"),
                mock.patch.dict(os.environ, env_without_local, clear=True),
                mock.patch.object(
                    desktop_launcher.os.path, "isfile", side_effect=record_and_reject
                ),
                mock.patch.object(
                    desktop_launcher.shutil,
                    "which",
                    side_effect=lambda name: (
                        r"C:\bin\msedge.exe" if name == "msedge.exe" else None
                    ),
                ),
            ):
                self.assertEqual(
                    desktop_launcher.find_browser_app_executable(),
                    r"C:\bin\msedge.exe",
                )
            self.assertTrue(checked_paths)
            self.assertTrue(
                all(path.startswith(r"C:\Program Files") for path in checked_paths),
                f"Unexpected candidate probed without LOCALAPPDATA: {checked_paths}",
            )

    def test_macos_discovers_app_bundles_and_skips_non_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            chrome_non_exec = _make_non_executable(
                home
                / "Applications"
                / "Google Chrome.app"
                / "Contents"
                / "MacOS"
                / "Google Chrome"
            )
            brave_exec = _make_executable(
                home
                / "Applications"
                / "Brave Browser.app"
                / "Contents"
                / "MacOS"
                / "Brave Browser"
            )

            def fake_access(path: object, mode: int) -> bool:
                return Path(str(path)).resolve() == brave_exec.resolve()

            with (
                mock.patch.object(desktop_launcher.sys, "platform", "darwin"),
                mock.patch.object(
                    desktop_launcher, "_safe_home_dir", return_value=home
                ),
                mock.patch.object(
                    desktop_launcher.os,
                    "access",
                    side_effect=fake_access if os.name == "nt" else os.access,
                ),
                mock.patch.object(desktop_launcher.shutil, "which", return_value=None),
            ):
                found = desktop_launcher.find_browser_app_executable()
                self.assertEqual(found, str(brave_exec))
                self.assertNotEqual(found, str(chrome_non_exec))

    def test_linux_discovers_standard_browser_executables_via_which(self) -> None:
        linux_candidates = (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "microsoft-edge",
            "microsoft-edge-stable",
            "brave-browser",
        )
        for browser in linux_candidates:
            expected = f"/usr/bin/{browser}"
            with (
                self.subTest(browser=browser),
                mock.patch.object(desktop_launcher.sys, "platform", "linux"),
                mock.patch.object(
                    desktop_launcher.shutil,
                    "which",
                    side_effect=lambda name, target=browser, path=expected: (
                        path if name == target else None
                    ),
                ),
            ):
                self.assertEqual(
                    desktop_launcher.find_browser_app_executable(), expected
                )


class TestLaunchDesktopApp(unittest.TestCase):
    """Verify deferred bridge startup and server cleanup in launch_desktop_app."""

    def test_native_launch_does_not_start_bridge_server(self) -> None:
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None

        with (
            mock.patch.object(
                desktop_launcher,
                "find_native_desktop_executable",
                return_value="/opt/hugur/hugur-desktop",
            ),
            mock.patch.object(
                desktop_launcher, "start_bridge_server"
            ) as mock_start_bridge,
            mock.patch.object(
                desktop_launcher.subprocess, "Popen", return_value=fake_proc
            ) as mock_popen,
        ):
            ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=False)

        self.assertTrue(ok)
        self.assertIn("hugur-desktop", msg)
        mock_start_bridge.assert_not_called()
        mock_popen.assert_called_once()
        fake_proc.wait.assert_not_called()

    def test_native_launch_wait_for_exit_waits_and_handles_immediate_exit(self) -> None:
        running_proc = mock.Mock()
        running_proc.poll.return_value = None

        with (
            mock.patch.object(
                desktop_launcher,
                "find_native_desktop_executable",
                return_value="/opt/hugur/hugur-desktop",
            ),
            mock.patch.object(
                desktop_launcher, "start_bridge_server"
            ) as mock_start_bridge,
            mock.patch.object(
                desktop_launcher.subprocess, "Popen", return_value=running_proc
            ),
        ):
            ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=True)

        self.assertTrue(ok)
        self.assertIn("hugur-desktop", msg)
        mock_start_bridge.assert_not_called()
        running_proc.wait.assert_called_once()

        exited_proc = mock.Mock()
        exited_proc.poll.return_value = 0

        with (
            mock.patch.object(
                desktop_launcher,
                "find_native_desktop_executable",
                return_value="/opt/hugur/hugur-desktop",
            ),
            mock.patch.object(
                desktop_launcher, "start_bridge_server"
            ) as mock_start_bridge_imm,
            mock.patch.object(
                desktop_launcher.subprocess, "Popen", return_value=exited_proc
            ),
            mock.patch.object(desktop_launcher.time, "sleep") as mock_sleep,
        ):
            ok_imm, msg_imm = desktop_launcher.launch_desktop_app(wait_for_exit=True)

        self.assertTrue(ok_imm)
        self.assertIn("hugur-desktop", msg_imm)
        mock_start_bridge_imm.assert_not_called()
        exited_proc.wait.assert_not_called()
        mock_sleep.assert_not_called()

    def test_native_popen_error_falls_back_to_browser_and_starts_bridge(self) -> None:
        fake_server = mock.Mock()
        browser_proc = mock.Mock()
        browser_proc.poll.return_value = None

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False),
                mock.patch.object(
                    desktop_launcher,
                    "find_native_desktop_executable",
                    return_value="/opt/hugur/hugur-desktop",
                ),
                mock.patch.object(
                    desktop_launcher,
                    "find_browser_app_executable",
                    return_value="/usr/bin/google-chrome",
                ),
                mock.patch.object(
                    desktop_launcher,
                    "start_bridge_server",
                    return_value=(True, fake_server, 54321, "tok-abc"),
                ) as mock_start_bridge,
                mock.patch.object(
                    desktop_launcher.subprocess,
                    "Popen",
                    side_effect=[OSError("native exec failed"), browser_proc],
                ) as mock_popen,
            ):
                ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=True)

        self.assertTrue(ok)
        self.assertIn("google-chrome", msg)
        mock_start_bridge.assert_called_once()
        self.assertEqual(mock_popen.call_count, 2)
        browser_cmd = mock_popen.call_args_list[1].args[0]
        self.assertIn("--app=http://127.0.0.1:54321/#token=tok-abc", browser_cmd)
        browser_proc.wait.assert_called_once()
        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()

    def test_missing_browser_returns_false_without_starting_bridge(self) -> None:
        with (
            mock.patch.object(
                desktop_launcher, "find_native_desktop_executable", return_value=None
            ),
            mock.patch.object(
                desktop_launcher, "find_browser_app_executable", return_value=None
            ),
            mock.patch.object(
                desktop_launcher, "start_bridge_server"
            ) as mock_start_bridge,
        ):
            ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=False)

        self.assertFalse(ok)
        self.assertIn("Neither Google Chrome nor Microsoft Edge", msg)
        mock_start_bridge.assert_not_called()

    def test_profile_dir_setup_error_does_not_start_bridge(self) -> None:
        with (
            mock.patch.object(
                desktop_launcher, "find_native_desktop_executable", return_value=None
            ),
            mock.patch.object(
                desktop_launcher,
                "find_browser_app_executable",
                return_value="/usr/bin/google-chrome",
            ),
            mock.patch.object(
                desktop_launcher.Path, "mkdir", side_effect=PermissionError("denied")
            ),
            mock.patch.object(
                desktop_launcher, "start_bridge_server"
            ) as mock_start_bridge,
        ):
            with self.assertRaises(PermissionError):
                desktop_launcher.launch_desktop_app(wait_for_exit=False)

        mock_start_bridge.assert_not_called()

    def test_browser_popen_failure_closes_bridge_server(self) -> None:
        fake_server = mock.Mock()

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False),
                mock.patch.object(
                    desktop_launcher,
                    "find_native_desktop_executable",
                    return_value=None,
                ),
                mock.patch.object(
                    desktop_launcher,
                    "find_browser_app_executable",
                    return_value="/usr/bin/google-chrome",
                ),
                mock.patch.object(
                    desktop_launcher,
                    "start_bridge_server",
                    return_value=(True, fake_server, 54321, "tok-xyz"),
                ) as mock_start_bridge,
                mock.patch.object(
                    desktop_launcher.subprocess,
                    "Popen",
                    side_effect=OSError("browser spawn failed"),
                ),
            ):
                ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=False)

        self.assertFalse(ok)
        self.assertIn("Failed to launch standalone app", msg)
        mock_start_bridge.assert_called_once()
        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()

    def test_browser_immediate_exit_wait_closes_bridge_on_keyboard_interrupt(
        self,
    ) -> None:
        fake_server = mock.Mock()
        browser_proc = mock.Mock()
        browser_proc.poll.return_value = 0

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False),
                mock.patch.object(
                    desktop_launcher,
                    "find_native_desktop_executable",
                    return_value=None,
                ),
                mock.patch.object(
                    desktop_launcher,
                    "find_browser_app_executable",
                    return_value="/usr/bin/google-chrome",
                ),
                mock.patch.object(
                    desktop_launcher,
                    "start_bridge_server",
                    return_value=(True, fake_server, 54321, "tok-int"),
                ),
                mock.patch.object(
                    desktop_launcher.subprocess, "Popen", return_value=browser_proc
                ),
                mock.patch.object(
                    desktop_launcher.time, "sleep", side_effect=KeyboardInterrupt
                ),
            ):
                ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=True)

        self.assertTrue(ok)
        self.assertIn("google-chrome", msg)
        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()

    def test_close_bridge_server_calls_server_close_when_shutdown_raises(self) -> None:
        fake_server = mock.Mock()
        fake_server.shutdown.side_effect = RuntimeError("shutdown failed")

        desktop_launcher._close_bridge_server(fake_server)

        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()

    def test_child_popen_redirects_stdio_to_devnull_and_detaches(self) -> None:
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None

        with (
            mock.patch.object(
                desktop_launcher,
                "find_native_desktop_executable",
                return_value="/opt/hugur/hugur-desktop",
            ),
            mock.patch.object(
                desktop_launcher.subprocess, "Popen", return_value=fake_proc
            ) as mock_popen,
        ):
            ok, _ = desktop_launcher.launch_desktop_app(wait_for_exit=False)

        self.assertTrue(ok)
        kwargs = mock_popen.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
        if sys.platform == "win32":
            self.assertEqual(
                kwargs["creationflags"],
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200),
            )
        else:
            self.assertTrue(kwargs.get("start_new_session"))

    def test_browser_launch_redacts_bridge_token_on_error(self) -> None:
        fake_server = mock.Mock()
        secret_tok = "tok-super-secret-12345"

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False),
                mock.patch.object(
                    desktop_launcher,
                    "find_native_desktop_executable",
                    return_value=None,
                ),
                mock.patch.object(
                    desktop_launcher,
                    "find_browser_app_executable",
                    return_value="/usr/bin/google-chrome",
                ),
                mock.patch.object(
                    desktop_launcher,
                    "start_bridge_server",
                    return_value=(True, fake_server, 54321, secret_tok),
                ),
                mock.patch.object(
                    desktop_launcher.subprocess,
                    "Popen",
                    side_effect=OSError(f"spawn failed for token={secret_tok}"),
                ),
            ):
                ok, msg = desktop_launcher.launch_desktop_app(wait_for_exit=False)

        self.assertFalse(ok)
        self.assertNotIn(secret_tok, msg)
        self.assertIn("[REDACTED]", msg)
        fake_server.shutdown.assert_called_once()
        fake_server.server_close.assert_called_once()


def _create_fake_executable(target_dir: Path, stem: str, py_body: str) -> Path:
    """Create a cross-platform executable script backed by the active Python interpreter."""
    script_py = target_dir / f"{stem}_impl.py"
    script_py.write_text(py_body, encoding="utf-8")
    if os.name == "nt":
        wrapper = target_dir / f"{stem}.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{script_py}" %*\r\n',
            encoding="utf-8",
        )
        return wrapper
    wrapper = target_dir / stem
    wrapper.write_text(
        f"#!{sys.executable}\n{py_body}",
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return wrapper


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _terminate_pid(pid: int) -> None:
    if pid <= 0:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        sig = signal.SIGTERM if hasattr(signal, "SIGTERM") else 15
        os.kill(pid, sig)
    except OSError:
        pass


def _terminate_tracked_helper(pid: int) -> None:
    """Terminate and reap a detached helper through its owning Popen when available."""
    for proc in tuple(desktop_hook._DETACHED_HELPERS):
        if proc.pid == pid:
            desktop_hook._terminate_helper(proc)
            return
    _terminate_pid(pid)


def _poll_until(
    predicate: Callable[[], bool],
    *,
    timeout: float,
    interval: float = 0.05,
) -> bool:
    """Poll predicate until it returns True or the bounded monotonic deadline expires."""
    deadline = time.monotonic() + timeout
    waiter = threading.Event()
    while True:
        if predicate():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        waiter.wait(timeout=min(interval, remaining))


def _is_http_url_closed(url: str, *, probe_timeout: float = 0.5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=probe_timeout):
            return False
    except (urllib.error.URLError, OSError):
        return True


def _is_http_url_ready(url: str, *, probe_timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=probe_timeout) as resp:
            return bool(resp.status == 200)
    except (urllib.error.URLError, OSError):
        return False


class TestDetachedDesktopBoundary(unittest.TestCase):
    """End-to-end and unit tests for detached desktop_hook startup handshake."""

    _REPO_ROOT = Path(__file__).resolve().parent.parent

    def _run_boundary_with_temp_launcher(
        self,
        tmp: str,
        launcher_code: str,
        *,
        wait_for_exit: bool = False,
        startup_timeout: float = 10.0,
    ) -> tuple[bool, str]:
        temp_root = Path(tmp) / "fake_repo"
        fake_hook_file = temp_root / "research" / "desktop_hook.py"
        fake_hook_file.parent.mkdir(parents=True, exist_ok=True)
        fake_hook_file.write_text("# test anchor\n", encoding="utf-8")
        (temp_root / "desktop_launcher.py").write_text(launcher_code, encoding="utf-8")

        existing_pp = os.environ.get("PYTHONPATH", "")
        combined_pp = (
            f"{self._REPO_ROOT}{os.pathsep}{existing_pp}"
            if existing_pp
            else str(self._REPO_ROOT)
        )
        prev_hook = desktop_hook.get_desktop_launcher_hook()
        desktop_hook.register_desktop_launcher_hook(None)
        try:
            with (
                mock.patch.object(desktop_hook, "__file__", str(fake_hook_file)),
                mock.patch.dict(
                    os.environ,
                    {"PYTHONPATH": combined_pp, "LOCALAPPDATA": tmp},
                    clear=False,
                ),
            ):
                return desktop_hook.launch_desktop_app_via_boundary(
                    wait_for_exit=wait_for_exit,
                    startup_timeout=startup_timeout,
                )
        finally:
            desktop_hook.register_desktop_launcher_hook(prev_hook)

    def test_native_non_blocking_launch_returns_promptly_without_hanging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pid_file = tmp_path / "native.pid"
            fake_native = _create_fake_executable(
                tmp_path,
                "hugur-desktop",
                (
                    "import os, pathlib, time\n"
                    f"pathlib.Path({str(pid_file)!r}).write_text(f'{{os.getpid()}},{{os.getppid()}}', encoding='utf-8')\n"
                    "time.sleep(2.0)\n"
                ),
            )
            launcher_code = (
                "import os, pathlib\n"
                "from desktop import desktop_launcher as _real\n"
                f"_real.find_native_desktop_executable = lambda: {str(fake_native)!r}\n"
                "def run_detached_launcher_helper(status_file, wait_for_exit=False):\n"
                f"    pathlib.Path({str(tmp_path / 'helper.pid')!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
                "    return _real.run_detached_launcher_helper(status_file, wait_for_exit=wait_for_exit)\n"
            )

            started = time.monotonic()
            ok, msg = self._run_boundary_with_temp_launcher(
                tmp, launcher_code, wait_for_exit=False
            )
            elapsed = time.monotonic() - started

            try:
                self.assertTrue(ok, msg)
                self.assertIn("hugur-desktop", msg)
                # Must return well before the 2.0s child sleep completes.
                max_expected = 1.5 if sys.platform == "win32" else 0.5
                self.assertLess(
                    elapsed,
                    max_expected,
                    f"Native non-blocking launch blocked for {elapsed:.2f}s",
                )
            finally:
                # The spawned native executable (a Python script on POSIX or .cmd wrapper
                # on Windows) starts asynchronously and can finish writing native.pid just
                # after the detached helper returns. Wait for it on all platforms so we
                # terminate the child before TemporaryDirectory removes tmp.
                def _pid_file_ready() -> bool:
                    try:
                        return pid_file.is_file() and bool(
                            pid_file.read_text(encoding="utf-8").strip()
                        )
                    except OSError:
                        return False

                _poll_until(_pid_file_ready, timeout=2.0, interval=0.05)
                terminated_pids: list[int] = []
                if pid_file.is_file():
                    parts = [
                        p.strip()
                        for p in pid_file.read_text(encoding="utf-8").split(",")
                        if p.strip()
                    ]
                    if parts:
                        try:
                            native_pid = int(parts[0])
                            _terminate_pid(native_pid)
                            terminated_pids.append(native_pid)
                            if sys.platform == "win32" and len(parts) > 1:
                                parent_pid = int(parts[1])
                                _terminate_pid(parent_pid)
                                terminated_pids.append(parent_pid)
                        except ValueError:
                            pass
                helper_pid_file = tmp_path / "helper.pid"
                if helper_pid_file.is_file():
                    try:
                        h_pid = int(helper_pid_file.read_text(encoding="utf-8").strip())
                        _terminate_tracked_helper(h_pid)
                        terminated_pids.append(h_pid)
                    except ValueError:
                        pass
                desktop_hook._reap_finished_helpers()
                if terminated_pids:
                    exited = _poll_until(
                        lambda: all(not _is_pid_alive(p) for p in terminated_pids),
                        timeout=2.0,
                        interval=0.05,
                    )
                    if (
                        not exited
                        and sys.platform != "win32"
                        and hasattr(signal, "SIGKILL")
                    ):
                        for pid in terminated_pids:
                            if _is_pid_alive(pid):
                                try:
                                    os.kill(pid, signal.SIGKILL)
                                except OSError:
                                    pass
                        _poll_until(
                            lambda: all(not _is_pid_alive(p) for p in terminated_pids),
                            timeout=1.0,
                            interval=0.05,
                        )
                desktop_hook._reap_finished_helpers()

    def test_browser_app_mode_keeps_bridge_alive_and_closes_on_browser_exit(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            probe_file = tmp_path / "browser_probe.json"
            stop_file = tmp_path / "stop_browser.flag"
            fake_browser = _create_fake_executable(
                tmp_path,
                "google-chrome",
                (
                    "import json, os, pathlib, sys, time\n"
                    f"probe = pathlib.Path({str(probe_file)!r})\n"
                    f"stop = pathlib.Path({str(stop_file)!r})\n"
                    "app_arg = next((a for a in sys.argv[1:] if a.startswith('--app=')), '')\n"
                    "probe.write_text(json.dumps({'app': app_arg, 'pid': os.getpid(), 'ppid': os.getppid()}), encoding='utf-8')\n"
                    "deadline = time.monotonic() + 15.0\n"
                    "while not stop.exists() and time.monotonic() < deadline:\n"
                    "    time.sleep(0.05)\n"
                ),
            )
            launcher_code = (
                "from desktop import desktop_launcher as _real\n"
                "_real.find_native_desktop_executable = lambda: None\n"
                f"_real.find_browser_app_executable = lambda: {str(fake_browser)!r}\n"
                "run_detached_launcher_helper = _real.run_detached_launcher_helper\n"
            )

            started = time.monotonic()
            ok, msg = self._run_boundary_with_temp_launcher(
                tmp, launcher_code, wait_for_exit=False
            )
            elapsed = time.monotonic() - started
            self.assertTrue(ok, msg)
            self.assertIn("google-chrome", msg)
            self.assertLess(elapsed, 5.0)

            browser_pid = 0
            helper_pid = 0
            try:
                # Wait briefly for the fake browser to record its launch arguments.
                self.assertTrue(
                    _poll_until(probe_file.is_file, timeout=5.0, interval=0.05),
                    "Fake browser did not start",
                )
                probe_data = json.loads(probe_file.read_text(encoding="utf-8"))
                browser_pid = int(probe_data["pid"])
                helper_pid = int(probe_data["ppid"])
                app_arg = str(probe_data["app"])
                self.assertTrue(app_arg.startswith("--app=http://127.0.0.1:"))

                app_url = app_arg.split("=", 1)[1]
                base_url, _, fragment = app_url.partition("/#token=")
                if fragment:
                    self.assertNotIn(fragment, msg)

                # Acceptance criterion: bridge serves HTTP 200 and stays alive after return.
                self.assertTrue(
                    _poll_until(
                        lambda: _is_http_url_ready(f"{base_url}/"),
                        timeout=3.0,
                        interval=0.05,
                    ),
                    "Bridge did not serve HTTP 200 after launch return",
                )
                threading.Event().wait(timeout=0.2)
                with urllib.request.urlopen(f"{base_url}/", timeout=3.0) as resp:
                    self.assertEqual(resp.status, 200)

                # Signal the fake browser to exit and confirm bridge shuts down cleanly.
                stop_file.write_text("stop", encoding="utf-8")

                closed = _poll_until(
                    lambda: _is_http_url_closed(f"{base_url}/"),
                    timeout=6.0,
                    interval=0.05,
                )
                self.assertTrue(
                    closed,
                    "Bridge socket remained open after browser exited",
                )
            finally:
                stop_file.write_text("stop", encoding="utf-8")
                _terminate_pid(browser_pid)
                _terminate_tracked_helper(helper_pid)
                _poll_until(
                    lambda: (
                        not _is_pid_alive(browser_pid) and not _is_pid_alive(helper_pid)
                    ),
                    timeout=2.0,
                    interval=0.05,
                )
                desktop_hook._reap_finished_helpers()

    def test_browser_immediate_exit_handoff_keeps_bridge_alive_until_shutdown_signal(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            probe_file = tmp_path / "handoff_probe.json"
            # Fake browser records its URL + helper PID and exits immediately (simulating
            # handing off to an already-running browser window sharing the profile).
            fake_browser = _create_fake_executable(
                tmp_path,
                "google-chrome",
                (
                    "import json, os, pathlib, sys\n"
                    f"probe = pathlib.Path({str(probe_file)!r})\n"
                    "app_arg = next((a for a in sys.argv[1:] if a.startswith('--app=')), '')\n"
                    "probe.write_text(json.dumps({'app': app_arg, 'ppid': os.getppid()}), encoding='utf-8')\n"
                ),
            )
            # Small pause before launch_desktop_app polls proc so immediate exit is observed
            # even on fast systems, matching Scenario 3 (existing-profile handoff).
            helper_pid_file = tmp_path / "handoff_helper.pid"
            launcher_code = (
                "import os, pathlib, time\n"
                "from desktop import desktop_launcher as _real\n"
                "_real.find_native_desktop_executable = lambda: None\n"
                f"_real.find_browser_app_executable = lambda: {str(fake_browser)!r}\n"
                "_orig_popen = _real.subprocess.Popen\n"
                "def _handoff_popen(*args, **kwargs):\n"
                "    p = _orig_popen(*args, **kwargs)\n"
                "    p.wait(timeout=5.0)\n"
                "    return p\n"
                "_real.subprocess.Popen = _handoff_popen\n"
                "def run_detached_launcher_helper(status_file, wait_for_exit=False):\n"
                f"    pathlib.Path({str(helper_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
                "    return _real.run_detached_launcher_helper(status_file, wait_for_exit=wait_for_exit)\n"
            )

            ok, msg = self._run_boundary_with_temp_launcher(
                tmp, launcher_code, wait_for_exit=False
            )
            self.assertTrue(ok, msg)
            self.assertIn("google-chrome", msg)

            helper_pid = 0
            try:
                self.assertTrue(probe_file.is_file(), "Fake browser did not run")
                probe_data = json.loads(probe_file.read_text(encoding="utf-8"))
                # On Windows fake_browser runs under a .bat wrapper so getppid() is cmd.exe;
                # prefer the PID written directly by the launcher helper.
                helper_pid = (
                    int(helper_pid_file.read_text(encoding="utf-8").strip())
                    if helper_pid_file.is_file()
                    else int(probe_data["ppid"])
                )
                app_url = str(probe_data["app"]).split("=", 1)[1]
                base_url, _, _ = app_url.partition("/#token=")

                # Even though the spawned browser exited immediately, bridge stays up.
                self.assertTrue(
                    _poll_until(
                        lambda: _is_http_url_ready(f"{base_url}/"),
                        timeout=3.0,
                        interval=0.05,
                    ),
                    "Bridge did not serve HTTP 200 after immediate browser handoff",
                )
                threading.Event().wait(timeout=0.2)
                with urllib.request.urlopen(f"{base_url}/", timeout=3.0) as resp:
                    self.assertEqual(resp.status, 200)

                # Sending a shutdown signal tears down the bridge cleanly.
                _terminate_tracked_helper(helper_pid)
                closed = _poll_until(
                    lambda: _is_http_url_closed(f"{base_url}/"),
                    timeout=5.0,
                    interval=0.05,
                )
                self.assertTrue(
                    closed,
                    "Bridge socket remained open after helper received shutdown signal",
                )
            finally:
                _terminate_tracked_helper(helper_pid)
                _poll_until(
                    lambda: not _is_pid_alive(helper_pid),
                    timeout=2.0,
                    interval=0.05,
                )
                desktop_hook._reap_finished_helpers()

    def test_startup_failure_propagates_and_cleans_up_temp_status_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launcher_code = (
                "from desktop import desktop_launcher as _real\n"
                "_real.find_native_desktop_executable = lambda: None\n"
                "_real.find_browser_app_executable = lambda: None\n"
                "run_detached_launcher_helper = _real.run_detached_launcher_helper\n"
            )
            created_dirs: list[str] = []
            real_mkdtemp = tempfile.mkdtemp

            def _tracking_mkdtemp(*args: object, **kwargs: object) -> str:
                d = real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]
                created_dirs.append(d)
                return d

            with mock.patch.object(
                desktop_hook.tempfile, "mkdtemp", side_effect=_tracking_mkdtemp
            ):
                ok, msg = self._run_boundary_with_temp_launcher(
                    tmp, launcher_code, wait_for_exit=False
                )

            self.assertFalse(ok)
            self.assertIn("Neither Google Chrome nor Microsoft Edge", msg)
            self.assertEqual(len(created_dirs), 1)
            self.assertFalse(Path(created_dirs[0]).exists())

    def test_startup_timeout_terminates_helper_and_cleans_up_status_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            helper_pid_file = tmp_path / "hanging_helper.pid"
            launcher_code = (
                "import os, pathlib, time\n"
                "def run_detached_launcher_helper(status_file, wait_for_exit=False):\n"
                f"    pathlib.Path({str(helper_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
                "    time.sleep(15.0)\n"
                "    return 0\n"
            )
            created_dirs: list[str] = []
            real_mkdtemp = tempfile.mkdtemp

            def _tracking_mkdtemp(*args: object, **kwargs: object) -> str:
                d = real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]
                created_dirs.append(d)
                return d

            started = time.monotonic()
            with mock.patch.object(
                desktop_hook.tempfile, "mkdtemp", side_effect=_tracking_mkdtemp
            ):
                ok, msg = self._run_boundary_with_temp_launcher(
                    tmp,
                    launcher_code,
                    wait_for_exit=False,
                    startup_timeout=0.35,
                )
            elapsed = time.monotonic() - started

            self.assertFalse(ok)
            self.assertIn("timed out", msg.lower())
            self.assertLess(elapsed, 4.0)
            self.assertEqual(len(created_dirs), 1)
            self.assertFalse(Path(created_dirs[0]).exists())

            if helper_pid_file.is_file():
                pid = int(helper_pid_file.read_text(encoding="utf-8").strip())
                # Give OS a brief moment to reap the terminated helper.
                self.assertTrue(
                    _poll_until(
                        lambda: not _is_pid_alive(pid), timeout=2.0, interval=0.05
                    ),
                    "Timed-out helper was not terminated",
                )

    def test_win32_detached_helper_preserves_no_window_kwargs_and_devnull(self) -> None:
        with (
            mock.patch.object(desktop_hook.sys, "platform", "win32"),
            mock.patch.object(
                desktop_hook,
                "no_window_kwargs",
                side_effect=lambda kw: {**kw, "creationflags": kw["creationflags"] | 1},
            ) as mock_no_window,
        ):
            kwargs = desktop_hook._build_detached_helper_popen_kwargs(
                "/repo", {"PYTHONPATH": "/repo"}
            )

        mock_no_window.assert_called_once()
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("start_new_session", kwargs)
        self.assertTrue(
            kwargs["creationflags"]
            & getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )


class TestDirectLaunchWithoutPythonpath(unittest.TestCase):
    """Verify direct CLI launches succeed with PYTHONPATH unset from repo root and desktop/."""

    REPO_ROOT = Path(__file__).resolve().parent.parent
    DESKTOP_DIR = REPO_ROOT / "desktop"

    def _clean_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PAI_WATCH_PARENT"] = "0"
        return env

    def test_desktop_launcher_help_exits_cleanly_without_pythonpath(self) -> None:
        import subprocess
        import sys

        cases = (
            ("repo_root", self.REPO_ROOT, "desktop/desktop_launcher.py"),
            ("desktop_dir", self.DESKTOP_DIR, "desktop_launcher.py"),
        )
        for label, cwd, script_rel in cases:
            with self.subTest(cwd=label):
                proc = subprocess.run(
                    [sys.executable, script_rel, "--help"],
                    cwd=str(cwd),
                    env=self._clean_env(),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Failed from {label}: stdout={proc.stdout!r}, stderr={proc.stderr!r}",
                )
                self.assertNotIn("ModuleNotFoundError", proc.stderr)
                self.assertIn(
                    "HUGUR Studio Desktop Application Native Launcher", proc.stdout
                )

    def test_bridge_server_port_zero_starts_cleanly_without_pythonpath(self) -> None:
        import subprocess
        import sys
        import time

        cases = (
            ("repo_root", self.REPO_ROOT, "desktop/bridge_server.py"),
            ("desktop_dir", self.DESKTOP_DIR, "bridge_server.py"),
        )
        for label, cwd, script_rel in cases:
            with self.subTest(cwd=label):
                proc = subprocess.Popen(
                    [sys.executable, script_rel, "--port", "0"],
                    cwd=str(cwd),
                    env=self._clean_env(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                try:
                    ready_line = ""
                    deadline = time.monotonic() + 30.0
                    while time.monotonic() < deadline and proc.stdout is not None:
                        line = proc.stdout.readline()
                        if not line:
                            if proc.poll() is not None:
                                break
                            continue
                        if line.startswith("PAI_BRIDGE_READY "):
                            ready_line = line.strip()
                            break
                    if not ready_line:
                        stderr_text = (
                            proc.stderr.read()[:1000]
                            if proc.stderr is not None and proc.poll() is not None
                            else ""
                        )
                        self.fail(
                            f"bridge_server failed from {label}: rc={proc.poll()}, stderr={stderr_text!r}"
                        )
                    payload = json.loads(ready_line[len("PAI_BRIDGE_READY ") :])
                    self.assertGreater(int(payload["port"]), 0)
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                    if proc.stdout is not None:
                        proc.stdout.close()
                    if proc.stderr is not None:
                        proc.stderr.close()

    def test_subprocess_win32_fallback_prefers_curr_dir_release_slot_over_install_root(
        self,
    ) -> None:
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            curr = root / "slot"
            (curr / "research").mkdir(parents=True)
            (root / "research").mkdir(parents=True)
            (curr / "research" / "subprocess_win32.py").write_text(
                "def no_window_kwargs(k=None):\n    return {'source': 'slot'}\n",
                encoding="utf-8",
            )
            (root / "research" / "subprocess_win32.py").write_text(
                "def no_window_kwargs(k=None):\n    return {'source': 'root'}\n",
                encoding="utf-8",
            )

            saved_mod = sys.modules.pop("subprocess_win32", None)
            try:
                with (
                    mock.patch.object(desktop_launcher, "_CURR_DIR", curr),
                    mock.patch.object(desktop_launcher, "_INSTALL_ROOT", root),
                ):
                    fn1 = desktop_launcher._load_subprocess_win32_no_window_kwargs()
                    self.assertEqual(fn1(), {"source": "slot"})
                    self.assertIn("subprocess_win32", sys.modules)
                    mod1 = sys.modules["subprocess_win32"]
                    fn2 = desktop_launcher._load_subprocess_win32_no_window_kwargs()
                    self.assertIs(fn1, fn2)
                    self.assertIs(sys.modules["subprocess_win32"], mod1)
            finally:
                sys.modules.pop("subprocess_win32", None)
                if saved_mod is not None:
                    sys.modules["subprocess_win32"] = saved_mod

    def test_launch_desktop_bat_derives_root_and_sets_pythonpath(self) -> None:
        bat_path = self.DESKTOP_DIR / "launch_desktop.bat"
        content = bat_path.read_text(encoding="utf-8")
        self.assertIn('set "APP_ROOT=', content)
        self.assertIn('set "PYTHONPATH=%APP_ROOT%;%PYTHONPATH%"', content)
        self.assertIn('set "PYTHONPATH=%APP_ROOT%"', content)
        self.assertIn('set "PYTHONDONTWRITEBYTECODE=1"', content)

    def test_import_research_and_desktop_module_file_location_fallbacks(self) -> None:
        import importlib
        import sys

        from desktop.bridge import lazy as bridge_lazy

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            slot_dir = root / "slot"
            (slot_dir / "research").mkdir(parents=True)
            (slot_dir / "research" / "fake_res_mod.py").write_text(
                "MARKER = 'research-slot-fallback'\n", encoding="utf-8"
            )
            (slot_dir / "fake_desk_mod.py").write_text(
                "MARKER = 'desktop-slot-fallback'\n", encoding="utf-8"
            )

            real_import = importlib.import_module

            def _force_fallback(name: str, package: str | None = None):
                if name in (
                    "research.fake_res_mod",
                    "fake_res_mod",
                    "desktop.fake_desk_mod",
                    "fake_desk_mod",
                ):
                    if name in sys.modules:
                        return sys.modules[name]
                    raise ImportError(f"forced miss for {name}")
                return real_import(name, package)

            try:
                with (
                    mock.patch.object(bridge_lazy, "CURR_DIR", slot_dir),
                    mock.patch.object(
                        bridge_lazy, "RESEARCH_DIR", slot_dir / "research"
                    ),
                    mock.patch.object(
                        importlib, "import_module", side_effect=_force_fallback
                    ),
                ):
                    rmod1 = bridge_lazy._import_research_module("fake_res_mod")
                    rmod2 = bridge_lazy._import_research_module("fake_res_mod")
                    self.assertEqual(rmod1.MARKER, "research-slot-fallback")
                    self.assertIs(rmod1, rmod2)
                    self.assertIs(sys.modules.get("fake_res_mod"), rmod1)

                    dmod1 = bridge_lazy._import_desktop_module("fake_desk_mod")
                    dmod2 = bridge_lazy._import_desktop_module("fake_desk_mod")
                    self.assertEqual(dmod1.MARKER, "desktop-slot-fallback")
                    self.assertIs(dmod1, dmod2)
                    self.assertIs(sys.modules.get("fake_desk_mod"), dmod1)
            finally:
                sys.modules.pop("fake_res_mod", None)
                sys.modules.pop("fake_desk_mod", None)

    def test_apply_and_restart_injects_pythonpath_with_active_release_slot_first(
        self,
    ) -> None:
        from desktop import apply_pending_update as apu

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            slot_dir = pai_dir / "releases" / "1.5.4"
            slot_dir.mkdir(parents=True)
            launcher = slot_dir / "desktop_launcher.py"
            launcher.write_text("print('launcher')\n", encoding="utf-8")
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.4", "previous": None}),
                encoding="utf-8",
            )

            with (
                mock.patch.dict(
                    os.environ,
                    {"HUGUR_INSTALL_DIR": str(pai_dir), "PYTHONPATH": "/custom/extra"},
                ),
                mock.patch.object(apu.time, "sleep"),
                mock.patch.object(apu, "check_and_apply_pending", return_value=True),
                mock.patch.object(apu.subprocess, "Popen") as mock_popen,
            ):
                apu.apply_and_restart(grace_seconds=0)

            self.assertTrue(mock_popen.called)
            relaunch_env = mock_popen.call_args.kwargs.get("env")
            self.assertIsInstance(relaunch_env, dict)
            self.assertEqual(relaunch_env.get("PYTHONDONTWRITEBYTECODE"), "1")
            pp_parts = relaunch_env.get("PYTHONPATH", "").split(os.pathsep)
            self.assertEqual(pp_parts[0], str(slot_dir))
            self.assertIn(str(pai_dir), pp_parts)
            self.assertLess(pp_parts.index(str(slot_dir)), pp_parts.index(str(pai_dir)))
            self.assertIn("/custom/extra", pp_parts)


_REPO_ROOT = Path(__file__).resolve().parent.parent
_REAL_BRIDGE_SERVER_PY = _REPO_ROOT / "desktop" / "bridge_server.py"


def _write_minimal_bridge_pkg(
    bridge_dir: Path,
    *,
    marker: str,
    token: str,
    extra_init_code: str = "",
) -> None:
    """Write a minimal co-located bridge package using relative imports."""
    bridge_dir.mkdir(parents=True, exist_ok=True)
    (bridge_dir / "sub.py").write_text(
        f"SUB_MARKER = {marker!r}\n",
        encoding="utf-8",
    )
    (bridge_dir / "__init__.py").write_text(
        "from __future__ import annotations\n"
        "import sys\n"
        "from http.server import BaseHTTPRequestHandler\n"
        "from . import sub\n"
        "sys.dont_write_bytecode = True\n"
        f"{extra_init_code}\n"
        "HOST = '127.0.0.1'\n"
        "PORT = 8765\n"
        f"PAI_BRIDGE_TOKEN = {token!r}\n"
        f"SLOT_MARKER = sub.SUB_MARKER\n"
        "class PAIBridgeHandler(BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "BRIDGE_ROUTER = object()\n"
        "RouteRegistry = object\n"
        "ChatJobManager = object\n"
        "PAIUpdateManager = object\n"
        "AssistantPresetStore = object\n"
        "PromptTemplateStore = object\n"
        "OpenAILocalHandler = object\n"
        "OpenAILocalServer = object\n"
        "RuntimeTelemetryBroadcaster = object\n"
        "BridgeEventBus = object\n"
        "class BridgeRuntimeState:\n"
        "    def __init__(self):\n"
        "        self.port = 8765\n"
        "runtime_state = BridgeRuntimeState()\n"
        "RUNTIME_STATE_ATTR_MAP = {'PORT': 'port'}\n"
        "def run_bridge_server(): pass\n"
        "_EXPORTED_SYMBOLS = {\n"
        "    'HOST': HOST,\n"
        "    'PORT': PORT,\n"
        "    'PAI_BRIDGE_TOKEN': PAI_BRIDGE_TOKEN,\n"
        "    'PAIBridgeHandler': PAIBridgeHandler,\n"
        "    'SLOT_MARKER': SLOT_MARKER,\n"
        "    'SUB_MARKER': sub.SUB_MARKER,\n"
        "}\n"
        "def resolve_attr(name):\n"
        "    if name in _EXPORTED_SYMBOLS:\n"
        "        return _EXPORTED_SYMBOLS[name]\n"
        "    raise AttributeError(name)\n"
        "def snapshot_attr_bindings(name):\n"
        "    return []\n"
        "def restore_attr_bindings(name, bindings):\n"
        "    pass\n"
        "def propagate_attr(name, value):\n"
        "    _EXPORTED_SYMBOLS[name] = value\n"
        "    globals()[name] = value\n"
        "def delete_propagated_attr(name):\n"
        "    _EXPORTED_SYMBOLS.pop(name, None)\n"
        "    globals().pop(name, None)\n",
        encoding="utf-8",
    )


class TestReleaseSlotBridgeImportlibLoading(unittest.TestCase):
    """Verify slot-scoped importlib loading in desktop_launcher.py and bridge_server.py."""

    def setUp(self) -> None:
        import sys
        from unittest.mock import patch

        self._orig_sys_path = list(sys.path)
        self._sys_path_patcher = patch.object(sys, "path", list(sys.path))
        self._sys_path_patcher.start()
        self._orig_meta_path = list(sys.meta_path)
        self._orig_modules = set(sys.modules.keys())

    def tearDown(self) -> None:
        import sys

        self._sys_path_patcher.stop()
        sys.meta_path[:] = self._orig_meta_path
        for key in list(sys.modules.keys()):
            if key not in self._orig_modules:
                sys.modules.pop(key, None)

    def test_flat_slot_loads_colocated_bridge_without_desktop_shadowing(self) -> None:
        import sys

        from desktop import bridge as repo_bridge

        bridge_src = _REAL_BRIDGE_SERVER_PY.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp) / "releases" / "2.0.0"
            slot.mkdir(parents=True)
            script = slot / "bridge_server.py"
            script.write_text(bridge_src, encoding="utf-8")
            _write_minimal_bridge_pkg(
                slot / "bridge",
                marker="flat-slot-2.0.0",
                token="tok-flat-200",
            )

            mod = desktop_launcher._load_bridge_module_from_script(
                script, release_dir=slot
            )

            self.assertEqual(mod.SLOT_MARKER, "flat-slot-2.0.0")
            self.assertEqual(mod.PAI_BRIDGE_TOKEN, "tok-flat-200")
            self.assertIsNot(mod._bridge_pkg, repo_bridge)
            self.assertEqual(
                Path(mod._bridge_pkg.__file__).resolve(),
                (slot / "bridge" / "__init__.py").resolve(),
            )
            self.assertIs(sys.modules.get(mod.__name__), mod)
            self.assertEqual(list(sys.path), self._orig_sys_path)
            self.assertTrue(sys.dont_write_bytecode)
            self.assertFalse(any(slot.rglob("__pycache__")))

            # Verify _BridgeFacadeModule forwards patches only to the slot package
            mod.CUSTOM_PATCH_ATTR = "patched-in-slot"
            self.assertEqual(mod._bridge_pkg.CUSTOM_PATCH_ATTR, "patched-in-slot")
            self.assertFalse(hasattr(repo_bridge, "CUSTOM_PATCH_ATTR"))

    def test_nested_slot_layout_and_slot_research_module_resolution(self) -> None:
        import sys

        bridge_src = _REAL_BRIDGE_SERVER_PY.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp) / "releases" / "2.1.0"
            nested_desktop = slot / "desktop"
            nested_desktop.mkdir(parents=True)
            research_dir = slot / "research"
            research_dir.mkdir(parents=True)
            (research_dir / "slot_research_helper_210.py").write_text(
                "HELPER_TAG = 'research-slot-2.1.0'\n",
                encoding="utf-8",
            )

            script = nested_desktop / "bridge_server.py"
            script.write_text(bridge_src, encoding="utf-8")
            _write_minimal_bridge_pkg(
                nested_desktop / "bridge",
                marker="nested-slot-2.1.0",
                token="tok-nested-210",
                extra_init_code=(
                    "import slot_research_helper_210 as _srh\n"
                    "HELPER_TAG = _srh.HELPER_TAG\n"
                ),
            )

            mod = desktop_launcher._load_bridge_module_from_script(
                script, release_dir=slot
            )

            self.assertEqual(mod.SLOT_MARKER, "nested-slot-2.1.0")
            self.assertEqual(mod._bridge_pkg.HELPER_TAG, "research-slot-2.1.0")
            self.assertEqual(list(sys.path), self._orig_sys_path)
            self.assertFalse(any(slot.rglob("__pycache__")))

    def test_isolated_slot_loads_without_desktop_on_sys_path(self) -> None:
        import subprocess
        import sys

        bridge_src = _REAL_BRIDGE_SERVER_PY.read_text(encoding="utf-8")
        launcher_src = (_REPO_ROOT / "desktop" / "desktop_launcher.py").read_text(
            encoding="utf-8"
        )
        with tempfile.TemporaryDirectory() as tmp:
            launcher_copy = Path(tmp) / "standalone_launcher.py"
            launcher_copy.write_text(launcher_src, encoding="utf-8")
            slot = Path(tmp) / "releases" / "2.2.0"
            slot.mkdir(parents=True)
            script = slot / "bridge_server.py"
            script.write_text(bridge_src, encoding="utf-8")
            _write_minimal_bridge_pkg(
                slot / "bridge",
                marker="isolated-slot-2.2.0",
                token="tok-isolated-220",
            )

            probe = (
                "import importlib.util, json, sys\n"
                "from pathlib import Path\n"
                "assert importlib.util.find_spec('desktop') is None, 'desktop must not be importable'\n"
                f"launcher_path = Path({str(launcher_copy)!r})\n"
                f"script = Path({str(script)!r})\n"
                f"slot = Path({str(slot)!r})\n"
                "lspec = importlib.util.spec_from_file_location('standalone_launcher', str(launcher_path))\n"
                "lmod = importlib.util.module_from_spec(lspec)\n"
                "sys.modules['standalone_launcher'] = lmod\n"
                "lspec.loader.exec_module(lmod)\n"
                "mod = lmod._load_bridge_module_from_script(script, release_dir=slot)\n"
                "print(json.dumps({\n"
                "    'marker': mod.SLOT_MARKER,\n"
                "    'token': mod.PAI_BRIDGE_TOKEN,\n"
                "    'has_desktop': 'desktop' in sys.modules,\n"
                "    'dont_write_bytecode': sys.dont_write_bytecode,\n"
                "}))\n"
            )
            env = dict(os.environ)
            env["PYTHONPATH"] = str(_REPO_ROOT / "research")
            proc = subprocess.run(
                [sys.executable, "-c", probe],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                msg=f"Isolated slot load failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            payload = json.loads(proc.stdout.strip())
            self.assertEqual(payload["marker"], "isolated-slot-2.2.0")
            self.assertEqual(payload["token"], "tok-isolated-220")
            self.assertFalse(payload["has_desktop"])
            self.assertTrue(payload["dont_write_bytecode"])
            self.assertFalse(any(slot.rglob("__pycache__")))

    def test_legacy_slot_without_colocated_bridge_falls_back(self) -> None:
        from desktop import bridge as repo_bridge

        bridge_src = _REAL_BRIDGE_SERVER_PY.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp) / "releases" / "1.4.0"
            slot.mkdir(parents=True)
            script = slot / "bridge_server.py"
            script.write_text(bridge_src, encoding="utf-8")

            mod = desktop_launcher._load_bridge_module_from_script(
                script, release_dir=slot
            )
            self.assertIs(mod._bridge_pkg, repo_bridge)

    def test_broken_slot_cleans_up_finder_and_sys_modules_before_rollback(self) -> None:
        import sys

        bridge_src = _REAL_BRIDGE_SERVER_PY.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            pai_dir = Path(tmp) / "HUGUR"
            releases = pai_dir / "releases"

            good_slot = releases / "1.5.1"
            good_slot.mkdir(parents=True)
            (good_slot / "bridge_server.py").write_text(bridge_src, encoding="utf-8")
            _write_minimal_bridge_pkg(
                good_slot / "bridge",
                marker="good-slot-1.5.1",
                token="tok-good-151",
            )

            bad_slot = releases / "1.5.2"
            bad_slot.mkdir(parents=True)
            (bad_slot / "bridge_server.py").write_text(bridge_src, encoding="utf-8")
            (bad_slot / "broken_slot_helper_152.py").write_text(
                "BROKEN_TAG = 'bad-152'\n",
                encoding="utf-8",
            )
            _write_minimal_bridge_pkg(
                bad_slot / "bridge",
                marker="bad-slot-1.5.2",
                token="tok-bad-152",
                extra_init_code=(
                    "import broken_slot_helper_152\n"
                    "raise RuntimeError('Simulated broken slot bridge package')\n"
                ),
            )

            (releases / "current.json").write_text(
                json.dumps({"version": "1.5.2", "previous": "1.5.1"}),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.5.2"}),
                encoding="utf-8",
            )

            bad_mod_name = f"hugur_bridge_slot_{abs(hash(str((bad_slot / 'bridge_server.py').resolve())))}"
            with mock.patch.dict(os.environ, {}, clear=False):
                ok, srv, port, tok = desktop_launcher.start_bridge_server(
                    pai_dir=pai_dir
                )
                try:
                    self.assertTrue(ok)
                    self.assertIsNotNone(srv)
                    self.assertGreater(port, 0)
                    self.assertEqual(tok, "tok-good-151")
                finally:
                    if srv is not None:
                        srv.shutdown()
                        srv.server_close()

            # Failed slot finder and partial sys.modules entries must be purged
            self.assertNotIn("broken_slot_helper_152", sys.modules)
            self.assertNotIn(bad_mod_name, sys.modules)
            self.assertNotIn(f"{bad_mod_name}__bridge", sys.modules)
            self.assertNotIn(f"{bad_mod_name}__bridge.sub", sys.modules)
            slot_finders = [
                f
                for f in sys.meta_path
                if getattr(f, "_is_hugur_release_slot_finder", False)
            ]
            self.assertEqual(len(slot_finders), 1)
            self.assertNotIn(str(bad_slot.resolve()), slot_finders[0].search_paths)
            self.assertEqual(list(sys.path), self._orig_sys_path)

    def test_canonical_desktop_bridge_server_import_and_boundary_check(self) -> None:
        import desktop.bridge as repo_bridge
        import desktop.bridge_server as repo_bridge_server
        from tools import check_import_boundaries

        self.assertIs(repo_bridge_server._bridge_pkg, repo_bridge)
        self.assertIsInstance(
            repo_bridge_server, repo_bridge_server._BridgeFacadeModule
        )

        passed, violations, _scanned = (
            check_import_boundaries.check_repo_import_boundaries(_REPO_ROOT)
        )
        self.assertTrue(passed, msg=f"Import boundary violations: {violations}")


if __name__ == "__main__":
    unittest.main()
