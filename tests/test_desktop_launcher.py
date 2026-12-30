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
import time
import unittest
import urllib.error
import urllib.request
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
    try:
        sig = signal.SIGTERM if hasattr(signal, "SIGTERM") else 15
        os.kill(pid, sig)
    except OSError:
        pass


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
                    f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
                    "time.sleep(2.0)\n"
                ),
            )
            launcher_code = (
                "from desktop import desktop_launcher as _real\n"
                f"_real.find_native_desktop_executable = lambda: {str(fake_native)!r}\n"
                "run_detached_launcher_helper = _real.run_detached_launcher_helper\n"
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
                if pid_file.is_file():
                    try:
                        _terminate_pid(
                            int(pid_file.read_text(encoding="utf-8").strip())
                        )
                    except ValueError:
                        pass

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
                probe_deadline = time.monotonic() + 5.0
                while not probe_file.is_file() and time.monotonic() < probe_deadline:
                    time.sleep(0.05)
                self.assertTrue(probe_file.is_file(), "Fake browser did not start")
                probe_data = json.loads(probe_file.read_text(encoding="utf-8"))
                browser_pid = int(probe_data["pid"])
                helper_pid = int(probe_data["ppid"])
                app_arg = str(probe_data["app"])
                self.assertTrue(app_arg.startswith("--app=http://127.0.0.1:"))

                app_url = app_arg.split("=", 1)[1]
                base_url, _, fragment = app_url.partition("/#token=")
                if fragment:
                    self.assertNotIn(fragment, msg)

                # Acceptance criterion: bridge serves HTTP 200 when probed 0.8s after return.
                time.sleep(0.8)
                with urllib.request.urlopen(f"{base_url}/", timeout=3.0) as resp:
                    self.assertEqual(resp.status, 200)

                # Signal the fake browser to exit and confirm bridge shuts down cleanly.
                stop_file.write_text("stop", encoding="utf-8")

                closed = False
                close_deadline = time.monotonic() + 6.0
                while time.monotonic() < close_deadline:
                    try:
                        with urllib.request.urlopen(f"{base_url}/", timeout=0.5):
                            pass
                    except (urllib.error.URLError, OSError):
                        closed = True
                        break
                    time.sleep(0.1)
                self.assertTrue(
                    closed,
                    "Bridge socket remained open after browser exited",
                )
            finally:
                stop_file.write_text("stop", encoding="utf-8")
                _terminate_pid(browser_pid)
                _terminate_pid(helper_pid)
                time.sleep(0.1)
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
            launcher_code = (
                "import time\n"
                "from desktop import desktop_launcher as _real\n"
                "_real.find_native_desktop_executable = lambda: None\n"
                f"_real.find_browser_app_executable = lambda: {str(fake_browser)!r}\n"
                "_orig_popen = _real.subprocess.Popen\n"
                "def _handoff_popen(*args, **kwargs):\n"
                "    p = _orig_popen(*args, **kwargs)\n"
                "    p.wait(timeout=5.0)\n"
                "    return p\n"
                "_real.subprocess.Popen = _handoff_popen\n"
                "run_detached_launcher_helper = _real.run_detached_launcher_helper\n"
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
                helper_pid = int(probe_data["ppid"])
                app_url = str(probe_data["app"]).split("=", 1)[1]
                base_url, _, _ = app_url.partition("/#token=")

                # Even though the spawned browser exited immediately, bridge stays up.
                time.sleep(0.5)
                with urllib.request.urlopen(f"{base_url}/", timeout=3.0) as resp:
                    self.assertEqual(resp.status, 200)

                # Sending a shutdown signal tears down the bridge cleanly.
                _terminate_pid(helper_pid)
                closed = False
                close_deadline = time.monotonic() + 5.0
                while time.monotonic() < close_deadline:
                    try:
                        with urllib.request.urlopen(f"{base_url}/", timeout=0.5):
                            pass
                    except (urllib.error.URLError, OSError):
                        closed = True
                        break
                    time.sleep(0.1)
                self.assertTrue(
                    closed,
                    "Bridge socket remained open after helper received shutdown signal",
                )
            finally:
                _terminate_pid(helper_pid)
                time.sleep(0.1)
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
                deadline = time.monotonic() + 2.0
                while _is_pid_alive(pid) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(
                    _is_pid_alive(pid), "Timed-out helper was not terminated"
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


if __name__ == "__main__":
    unittest.main()
