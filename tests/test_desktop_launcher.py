"""Unit tests for SemVer bridge checks and cross-platform executable discovery in desktop_launcher."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from desktop import desktop_launcher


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


if __name__ == "__main__":
    unittest.main()
