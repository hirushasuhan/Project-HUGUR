"""Cross-platform unit, integration, and T53 negative-control tests for Linux desktop portal,
systemd Ollama lifecycle, DRM/sysfs/ROCm/NVML schema v3 telemetry, /proc memory optimizer,
and /api/system/capabilities.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent
_RESEARCH_DIR = _TESTS_DIR.parent
_ROOT_DIR = _RESEARCH_DIR.parent

from desktop import bridge_server, linux_portal, platform_ops  # noqa: E402
from research import (  # noqa: E402
    hardware_deep_probe,
    memory_optimizer,
    model_resource_manager,
    service_manager,
)


class TestLinuxPortalAndCapabilities(unittest.TestCase):
    def setUp(self) -> None:
        linux_portal.invalidate_capability_cache()

    def tearDown(self) -> None:
        linux_portal.invalidate_capability_cache()

    def test_t53_rejects_symlink_escaping_trusted_roots(self) -> None:
        """T53 Negative Control: symlink inside search_dir pointing outside allowed_roots must be rejected."""
        if os.name == "nt":
            self.skipTest("POSIX symlink test runs on Linux/POSIX")
        with tempfile.TemporaryDirectory() as td:
            trusted_dir = Path(td) / "trusted_bin"
            untrusted_dir = Path(td) / "evil_tmp"
            trusted_dir.mkdir()
            untrusted_dir.mkdir()

            evil_bin = untrusted_dir / "zenity"
            evil_bin.write_text("#!/bin/sh\necho /tmp\n", encoding="utf-8")
            evil_bin.chmod(0o755)

            symlink_bin = trusted_dir / "zenity"
            symlink_bin.symlink_to(evil_bin)

            resolved = linux_portal._resolve_trusted_linux_binary(
                "zenity",
                search_dirs=(str(trusted_dir),),
                allowed_roots=(str(trusted_dir),),
                require_root_owner=False,
            )
            self.assertIsNone(
                resolved, "Symlink resolving outside trusted roots must be rejected"
            )

    def test_t53_accepts_symlink_within_trusted_roots_and_rejects_world_writable(
        self,
    ) -> None:
        """T53 Positive + Negative Control: symlink inside trusted roots accepted unless world-writable."""
        if os.name == "nt":
            self.skipTest("POSIX symlink test runs on Linux/POSIX")
        with tempfile.TemporaryDirectory() as td:
            trusted_root = Path(td) / "usr"
            bin_dir = trusted_root / "bin"
            lib_dir = trusted_root / "lib"
            bin_dir.mkdir(parents=True)
            lib_dir.mkdir(parents=True)

            real_bin = lib_dir / "zenity-real"
            real_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            real_bin.chmod(0o755)
            link_bin = bin_dir / "zenity"
            link_bin.symlink_to(real_bin)

            ok = linux_portal._resolve_trusted_linux_binary(
                "zenity",
                search_dirs=(str(bin_dir),),
                allowed_roots=(str(trusted_root),),
                require_root_owner=False,
            )
            self.assertEqual(ok, real_bin.resolve())

            # World-writable target MUST be rejected
            real_bin.chmod(0o777)
            bad = linux_portal._resolve_trusted_linux_binary(
                "zenity",
                search_dirs=(str(bin_dir),),
                allowed_roots=(str(trusted_root),),
                require_root_owner=False,
            )
            self.assertIsNone(bad, "World-writable binary must be rejected")

    def test_t53_unified_resolver_shared_by_platform_ops_and_service_manager(
        self,
    ) -> None:
        """T53: platform_ops and service_manager delegate to linux_portal and reject non-root/escaping/writable bins."""
        if os.name == "nt":
            self.skipTest("POSIX symlink test runs on Linux/POSIX")
        with tempfile.TemporaryDirectory() as td:
            trusted_root = Path(td) / "usr"
            bin_dir = trusted_root / "bin"
            untrusted_dir = Path(td) / "evil"
            bin_dir.mkdir(parents=True)
            untrusted_dir.mkdir(parents=True)

            good_bin = bin_dir / "ollama"
            good_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            good_bin.chmod(0o755)

            evil_bin = untrusted_dir / "ollama"
            evil_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            evil_bin.chmod(0o755)
            escape_link = bin_dir / "zenity"
            escape_link.symlink_to(evil_bin)

            root_stat = os.stat_result(
                (stat.S_IFREG | 0o755, 1, 1, 1, 0, 0, 64, 0, 0, 0)
            )
            nonroot_stat = os.stat_result(
                (stat.S_IFREG | 0o755, 1, 1, 1, 1000, 1000, 64, 0, 0, 0)
            )
            world_writable_stat = os.stat_result(
                (stat.S_IFREG | 0o777, 1, 1, 1, 0, 0, 64, 0, 0, 0)
            )

            # 1. Candidate resolver accepts root-owned 0755 executable inside allowed_roots
            with mock.patch.object(linux_portal.os, "stat", return_value=root_stat):
                resolved = linux_portal.resolve_trusted_linux_binary_candidates(
                    (str(good_bin),),
                    allowed_roots=(str(trusted_root),),
                    require_root_owner=True,
                )
            self.assertEqual(resolved, good_bin.resolve())

            # 2. Candidate resolver rejects non-root owner (uid=1000)
            with mock.patch.object(linux_portal.os, "stat", return_value=nonroot_stat):
                self.assertIsNone(
                    linux_portal.resolve_trusted_linux_binary_candidates(
                        (str(good_bin),),
                        allowed_roots=(str(trusted_root),),
                        require_root_owner=True,
                    )
                )

            # 3. Candidate resolver rejects world-writable target
            with mock.patch.object(
                linux_portal.os, "stat", return_value=world_writable_stat
            ):
                self.assertIsNone(
                    linux_portal.resolve_trusted_linux_binary_candidates(
                        (str(good_bin),),
                        allowed_roots=(str(trusted_root),),
                        require_root_owner=True,
                    )
                )

            # 4. platform_ops._resolve_linux_dialog_binary delegates to linux_portal and rejects escaping symlink
            with (
                mock.patch.object(platform_ops, "_LINUX_DIALOG_DIRS", (str(bin_dir),)),
                mock.patch.object(
                    linux_portal, "_TRUSTED_RESOLVED_ROOTS", (str(trusted_root),)
                ),
                mock.patch.object(linux_portal.os, "stat", return_value=root_stat),
            ):
                self.assertIsNone(platform_ops._resolve_linux_dialog_binary("zenity"))
                self.assertEqual(
                    platform_ops._resolve_linux_dialog_binary("ollama"),
                    str(good_bin.resolve()),
                )

            # 5. service_manager delegates candidate resolution to linux_portal
            with (
                mock.patch.object(service_manager.sys, "platform", "linux"),
                mock.patch.object(
                    service_manager, "_LINUX_OLLAMA_CANDIDATES", (str(good_bin),)
                ),
                mock.patch.object(
                    service_manager,
                    "_LINUX_TRUSTED_BIN_ROOTS",
                    (str(trusted_root),),
                ),
                mock.patch.object(linux_portal.os, "stat", return_value=root_stat),
            ):
                self.assertEqual(
                    service_manager.get_official_ollama_path(), good_bin.resolve()
                )

            # 6. Binary-name traversal is rejected before candidate resolution
            self.assertIsNone(
                linux_portal._resolve_trusted_linux_binary(
                    "../ollama",
                    search_dirs=(str(bin_dir),),
                    allowed_roots=(str(trusted_root),),
                    require_root_owner=False,
                )
            )
            self.assertIsNone(
                linux_portal._resolve_trusted_linux_binary(
                    "bin/ollama",
                    search_dirs=(str(bin_dir),),
                    allowed_roots=(str(trusted_root),),
                    require_root_owner=False,
                )
            )

            # 7. service_manager._get_linux_systemctl_path delegates to research.linux_binary_resolver
            #    (re-exported by desktop.linux_portal) and rejects non-root/escaping bins
            from research import linux_binary_resolver

            self.assertIs(
                linux_portal.resolve_trusted_linux_binary_candidates,
                linux_binary_resolver.resolve_trusted_linux_binary_candidates,
            )
            with mock.patch.object(
                linux_binary_resolver,
                "resolve_trusted_linux_binary_candidates",
                return_value=None,
            ) as mock_systemctl_res:
                self.assertIsNone(service_manager._get_linux_systemctl_path())
                mock_systemctl_res.assert_called_once_with(
                    ("/usr/bin/systemctl", "/bin/systemctl"),
                    allowed_roots=service_manager._LINUX_TRUSTED_BIN_ROOTS,
                )

            # 8. service_manager.get_official_ollama_path rejects wrong-UID and escaping ~/.local/bin/ollama
            fake_home = Path(td) / "home"
            user_local_bin = fake_home / ".local" / "bin"
            user_local_bin.mkdir(parents=True)
            user_ollama = user_local_bin / "ollama"
            user_ollama.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            user_ollama.chmod(0o755)
            wrong_uid_stat = os.stat_result(
                (stat.S_IFREG | 0o755, 1, 1, 1, 99999, 99999, 64, 0, 0, 0)
            )
            with (
                mock.patch.object(service_manager.sys, "platform", "linux"),
                mock.patch.object(service_manager, "_LINUX_OLLAMA_CANDIDATES", ()),
                mock.patch.object(service_manager.Path, "home", return_value=fake_home),
                mock.patch.object(linux_portal.os, "stat", return_value=wrong_uid_stat),
            ):
                self.assertEqual(
                    service_manager.get_official_ollama_path(),
                    Path("/usr/local/bin/ollama"),
                )

            # Escaping symlink in ~/.local/bin/ollama must also be rejected
            user_ollama.unlink()
            user_ollama.symlink_to(evil_bin)
            with (
                mock.patch.object(service_manager.sys, "platform", "linux"),
                mock.patch.object(service_manager, "_LINUX_OLLAMA_CANDIDATES", ()),
                mock.patch.object(service_manager.Path, "home", return_value=fake_home),
            ):
                self.assertEqual(
                    service_manager.get_official_ollama_path(),
                    Path("/usr/local/bin/ollama"),
                )

    def test_portal_response_parser_ok_and_cancelled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            uri = Path(td).as_uri()
            ok_out = f"/org/freedesktop/portal/desktop/request/1_42/hugur_abc: org.freedesktop.portal.Request.Response (uint32 0, {{'uris': <['{uri}']>}})"
            picked, status = linux_portal._parse_portal_response_output(ok_out)
            self.assertEqual(status, "ok")
            self.assertEqual(picked, os.path.normpath(td))

            cancel_out = "/org/freedesktop/portal/desktop/request/1_42/hugur_abc: org.freedesktop.portal.Request.Response (uint32 1, @a{sv} {})"
            picked_c, status_c = linux_portal._parse_portal_response_output(cancel_out)
            self.assertEqual(status_c, "cancelled")
            self.assertIsNone(picked_c)

    def test_folder_dialog_portal_cancel_stops_fallback_chain(self) -> None:
        """If user cancels the XDG portal dialog, zenity/kdialog/tkinter must NOT be spawned."""
        with (
            mock.patch.object(
                linux_portal,
                "_open_folder_via_xdg_portal",
                return_value=(None, "cancelled"),
            ) as m_portal,
            mock.patch.object(linux_portal, "_open_folder_via_zenity") as m_zenity,
            mock.patch.object(linux_portal, "_open_folder_via_kdialog") as m_kdialog,
            mock.patch.object(linux_portal, "_open_folder_via_tkinter") as m_tk,
        ):
            path, status = linux_portal.open_portal_folder_dialog("Pick Folder")
            self.assertIsNone(path)
            self.assertEqual(status, "cancelled")
            m_portal.assert_called_once()
            m_zenity.assert_not_called()
            m_kdialog.assert_not_called()
            m_tk.assert_not_called()

    def test_folder_dialog_falls_back_to_zenity_then_kdialog(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(
                    linux_portal,
                    "_open_folder_via_xdg_portal",
                    return_value=(None, "unavailable"),
                ),
                mock.patch.object(
                    linux_portal,
                    "_open_folder_via_zenity",
                    return_value=(None, "unavailable"),
                ),
                mock.patch.object(
                    linux_portal, "_open_folder_via_kdialog", return_value=(td, "ok")
                ) as m_kdialog,
            ):
                path, status = linux_portal.open_portal_folder_dialog("Pick Folder")
                self.assertEqual(status, "ok")
                self.assertEqual(path, td)
                m_kdialog.assert_called_once()

    def test_desktop_capabilities_tiling_wm_without_tray(self) -> None:
        env = {
            "XDG_CURRENT_DESKTOP": "sway",
            "XDG_SESSION_TYPE": "wayland",
            "WAYLAND_DISPLAY": "wayland-1",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        fake_list_names = mock.Mock(
            returncode=0,
            stdout=(
                "(['org.freedesktop.DBus', "
                "'org.freedesktop.portal.Desktop', "
                "'org.freedesktop.Notifications'],)\n"
            ),
        )
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                linux_portal,
                "_resolve_trusted_linux_binary",
                side_effect=lambda name, **_kw: (
                    Path("/usr/bin/gdbus") if name == "gdbus" else None
                ),
            ),
            mock.patch.object(
                linux_portal.subprocess, "run", return_value=fake_list_names
            ) as m_run,
        ):
            caps = linux_portal.get_linux_desktop_capabilities(force_refresh=True)
            self.assertEqual(caps["desktop_environment"], "sway")
            self.assertEqual(caps["session_type"], "wayland")
            self.assertTrue(caps["portal_available"])
            self.assertEqual(caps["folder_picker_backend"], "xdg-portal")
            self.assertTrue(caps["notifications_available"])
            self.assertEqual(caps["notifications_backend"], "freedesktop-dbus")
            self.assertFalse(caps["tray_supported"])
            self.assertIn("StatusNotifierWatcher", caps["tray_reason"])
            # Both portal and notifications are owned -> single ListNames gdbus call
            self.assertEqual(m_run.call_count, 1)
            self.assertIn("org.freedesktop.DBus.ListNames", m_run.call_args[0][0])

    def test_desktop_capabilities_batched_gdbus_activatable_uses_at_most_two_calls(
        self,
    ) -> None:
        """When portal/notifications are absent from ListNames, ListActivatableNames is queried once."""
        env = {
            "XDG_CURRENT_DESKTOP": "KDE",
            "XDG_SESSION_TYPE": "wayland",
            "WAYLAND_DISPLAY": "wayland-0",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        calls: list[str] = []

        def fake_run(cmd, **_kwargs):
            method = cmd[-1]
            calls.append(method)
            if method == "org.freedesktop.DBus.ListNames":
                return mock.Mock(
                    returncode=0,
                    stdout="(['org.freedesktop.DBus', 'org.kde.StatusNotifierWatcher'],)\n",
                )
            if method == "org.freedesktop.DBus.ListActivatableNames":
                return mock.Mock(
                    returncode=0,
                    stdout="(['org.freedesktop.portal.Desktop'],)\n",
                )
            raise AssertionError(f"Unexpected gdbus method: {method}")

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                linux_portal,
                "_resolve_trusted_linux_binary",
                side_effect=lambda name, **_kw: (
                    Path("/usr/bin/gdbus") if name == "gdbus" else None
                ),
            ),
            mock.patch.object(linux_portal.subprocess, "run", side_effect=fake_run),
        ):
            caps = linux_portal.get_linux_desktop_capabilities(force_refresh=True)
            self.assertEqual(
                calls,
                [
                    "org.freedesktop.DBus.ListNames",
                    "org.freedesktop.DBus.ListActivatableNames",
                ],
            )
            self.assertTrue(caps["portal_available"])
            self.assertEqual(caps["folder_picker_backend"], "xdg-portal")
            self.assertTrue(caps["notifications_available"])
            self.assertEqual(caps["notifications_backend"], "xdg-portal")
            self.assertTrue(caps["tray_supported"])

    def test_desktop_capabilities_broken_dbus_skips_activatable_and_falls_back(
        self,
    ) -> None:
        """If ListNames fails/times out, ListActivatableNames is skipped and CLI fallbacks are used."""
        env = {
            "XDG_CURRENT_DESKTOP": "GNOME",
            "XDG_SESSION_TYPE": "x11",
            "DISPLAY": ":0",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        calls: list[str] = []

        def fake_run(cmd, **_kwargs):
            calls.append(cmd[-1])
            raise linux_portal.subprocess.TimeoutExpired(cmd=cmd, timeout=1.2)

        def fake_resolve(name, **_kw):
            if name in ("gdbus", "zenity", "notify-send"):
                return Path(f"/usr/bin/{name}")
            return None

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                linux_portal, "_resolve_trusted_linux_binary", side_effect=fake_resolve
            ),
            mock.patch.object(linux_portal.subprocess, "run", side_effect=fake_run),
        ):
            caps = linux_portal.get_linux_desktop_capabilities(force_refresh=True)
            self.assertEqual(calls, ["org.freedesktop.DBus.ListNames"])
            self.assertFalse(caps["portal_available"])
            self.assertEqual(caps["folder_picker_backend"], "zenity")
            self.assertTrue(caps["notifications_available"])
            self.assertEqual(caps["notifications_backend"], "notify-send")
            self.assertFalse(caps["tray_supported"])

    def test_direct_dbus_probe_helpers_preserve_no_arg_signatures(self) -> None:
        """Direct callers of is_portal_available/is_notifications_available/is_tray_supported work unchanged."""
        env = {
            "XDG_CURRENT_DESKTOP": "KDE",
            "XDG_SESSION_TYPE": "wayland",
            "WAYLAND_DISPLAY": "wayland-0",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                linux_portal,
                "_dbus_name_has_owner_or_activatable",
                side_effect=lambda name: name == "org.freedesktop.portal.Desktop",
            ),
            mock.patch.object(
                linux_portal, "_dbus_name_has_owner_strict", return_value=True
            ),
        ):
            self.assertTrue(linux_portal.is_portal_available())
            self.assertEqual(
                linux_portal.is_notifications_available(), (True, "xdg-portal")
            )
            self.assertEqual(linux_portal.is_tray_supported(), (True, ""))


class TestLinuxSystemdAndPosixServiceManager(unittest.TestCase):
    def setUp(self) -> None:
        service_manager.OllamaServiceManager._global_instance = None

    def tearDown(self) -> None:
        service_manager.OllamaServiceManager._global_instance = None

    def test_systemd_system_unit_returns_structured_dropin_remediation(self) -> None:
        """Root-owned ollama.service must never be killed; returns copyable drop-in remediation."""
        mgr = service_manager.OllamaServiceManager()
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                mgr,
                "inspect_linux_ollama_service",
                return_value={
                    "mode": "systemd-system",
                    "unit_name": "ollama.service",
                    "unit_scope": "system",
                    "active_state": "active",
                    "systemd_available": True,
                    "pid": 1001,
                },
            ),
            mock.patch.object(mgr, "start_service") as m_start,
            mock.patch.object(mgr, "stop_service") as m_stop,
        ):
            res = mgr.switch_model_storage(td)
            self.assertFalse(res["ok"])
            self.assertEqual(res["mode"], "systemd-system")
            self.assertTrue(res["requires_remediation"])
            rem = res["remediation"]
            self.assertEqual(
                rem["dropin_path"], "/etc/systemd/system/ollama.service.d/override.conf"
            )
            self.assertIn("OLLAMA_MODELS=", rem["dropin_snippet"])
            self.assertIn("OLLAMA_HOST=127.0.0.1:11434", rem["dropin_snippet"])
            self.assertTrue(
                any("systemctl restart ollama.service" in c for c in rem["commands"])
            )
            m_start.assert_not_called()
            m_stop.assert_not_called()

    def test_systemd_user_unit_updates_dropin_and_restarts(self) -> None:
        mgr = service_manager.OllamaServiceManager()
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            models_dir = Path(td) / "models"
            fake_home.mkdir()
            models_dir.mkdir()
            with (
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(Path, "home", return_value=fake_home),
                mock.patch.object(
                    service_manager,
                    "_get_linux_systemctl_path",
                    return_value=Path("/usr/bin/systemctl"),
                ),
                mock.patch.object(
                    mgr,
                    "inspect_linux_ollama_service",
                    return_value={
                        "mode": "systemd-user",
                        "unit_name": "ollama.service",
                        "unit_scope": "user",
                        "active_state": "active",
                        "systemd_available": True,
                        "pid": 2002,
                    },
                ),
                mock.patch.object(mgr, "is_running", return_value=True),
                mock.patch("subprocess.run") as m_run,
            ):
                res = mgr.switch_model_storage(str(models_dir), readiness_timeout=1.0)
                self.assertTrue(res["ok"])
                self.assertEqual(res["mode"], "systemd-user")
                self.assertFalse(res["requires_remediation"])
                dropin = (
                    fake_home
                    / ".config"
                    / "systemd"
                    / "user"
                    / "ollama.service.d"
                    / "hugur-override.conf"
                )
                self.assertTrue(dropin.is_file())
                content = dropin.read_text(encoding="utf-8")
                expected_escaped = (
                    str(models_dir.resolve()).replace("\\", "\\\\").replace('"', '\\"')
                )
                self.assertIn(
                    f'Environment="OLLAMA_MODELS={expected_escaped}"', content
                )
                self.assertEqual(m_run.call_count, 2)

    def test_non_systemd_linux_graceful_degradation(self) -> None:
        """On Alpine/Void/containers without systemd, inspection degrades cleanly without error."""
        mgr = service_manager.OllamaServiceManager()
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                service_manager, "is_systemd_available", return_value=False
            ),
            mock.patch.object(mgr, "is_running", return_value=False),
        ):
            info = mgr.inspect_linux_ollama_service()
            self.assertEqual(info["mode"], "stopped")
            self.assertFalse(info["systemd_available"])

    def test_hugur_managed_skips_systemctl_calls(self) -> None:
        """Live child_pid returns hugur-managed without spawning systemctl subprocesses."""
        mgr = service_manager.OllamaServiceManager()
        mgr.child_pid = 43210
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        mgr.child_process = fake_proc
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                service_manager, "is_systemd_available", return_value=True
            ),
            mock.patch.object(mgr, "is_running", return_value=True),
            mock.patch.object(
                service_manager, "_query_systemd_unit_props"
            ) as m_systemctl,
        ):
            info = mgr.inspect_linux_ollama_service()
            self.assertEqual(info["mode"], "hugur-managed")
            self.assertEqual(info["active_state"], "active")
            self.assertEqual(info["pid"], 43210)
            m_systemctl.assert_not_called()

    def test_inspect_linux_ollama_service_runs_probes_concurrently_with_precedence(
        self,
    ) -> None:
        """HTTP probe and user/system systemctl probes execute concurrently and preserve precedence."""
        mgr = service_manager.OllamaServiceManager()
        barrier = threading.Barrier(3, timeout=3.0)

        def fake_is_running(timeout=0.8):
            barrier.wait()
            return True

        def fake_query(unit_name, user_scope=False, timeout=2.0):
            barrier.wait()
            if user_scope:
                return {
                    "LoadState": "loaded",
                    "ActiveState": "active",
                    "MainPID": "2222",
                }
            return {
                "LoadState": "loaded",
                "ActiveState": "active",
                "MainPID": "1111",
            }

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                service_manager, "is_systemd_available", return_value=True
            ),
            mock.patch.object(mgr, "is_running", side_effect=fake_is_running),
            mock.patch.object(
                service_manager, "_query_systemd_unit_props", side_effect=fake_query
            ),
        ):
            info = mgr.inspect_linux_ollama_service()
            self.assertEqual(info["mode"], "systemd-user")
            self.assertEqual(info["unit_scope"], "user")
            self.assertEqual(info["pid"], 2222)

        # When user unit is inactive while daemon is running, active system unit wins
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                service_manager, "is_systemd_available", return_value=True
            ),
            mock.patch.object(mgr, "is_running", return_value=True),
            mock.patch.object(
                service_manager,
                "_query_systemd_unit_props",
                side_effect=lambda _u, user_scope=False, timeout=2.0: (
                    {"LoadState": "loaded", "ActiveState": "inactive", "MainPID": "0"}
                    if user_scope
                    else {
                        "LoadState": "loaded",
                        "ActiveState": "active",
                        "MainPID": "3333",
                    }
                ),
            ),
        ):
            info_sys = mgr.inspect_linux_ollama_service()
            self.assertEqual(info_sys["mode"], "systemd-system")
            self.assertEqual(info_sys["unit_scope"], "system")
            self.assertEqual(info_sys["pid"], 3333)

        # When neither systemd unit is active/loaded and daemon is running -> external-process
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                service_manager, "is_systemd_available", return_value=True
            ),
            mock.patch.object(mgr, "is_running", return_value=True),
            mock.patch.object(
                service_manager, "_query_systemd_unit_props", return_value=None
            ),
        ):
            info_ext = mgr.inspect_linux_ollama_service()
            self.assertEqual(info_ext["mode"], "external-process")
            self.assertEqual(info_ext["active_state"], "active")

    def test_ownership_info_ttl_cache_force_refresh_and_lifecycle_invalidation(
        self,
    ) -> None:
        """get_ownership_info caches for 15s, supports force_refresh, and invalidates on lifecycle mutations."""
        mgr = service_manager.OllamaServiceManager()
        calls = 0

        def fake_inspect():
            nonlocal calls
            calls += 1
            return {
                "mode": "stopped" if calls == 1 else "hugur-managed",
                "unit_name": None,
                "unit_scope": None,
                "active_state": "inactive" if calls == 1 else "active",
                "systemd_available": True,
                "pid": None if calls == 1 else 5555,
            }

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                mgr, "inspect_linux_ollama_service", side_effect=fake_inspect
            ),
        ):
            first = mgr.get_ownership_info()
            first["mode"] = "mutated-by-caller"
            second = mgr.get_ownership_info()
            self.assertEqual(calls, 1)
            self.assertEqual(second["mode"], "stopped")

            refreshed = mgr.get_ownership_info(force_refresh=True)
            self.assertEqual(calls, 2)
            self.assertEqual(refreshed["mode"], "hugur-managed")

            # stop_service invalidates cache
            mgr.stop_service()
            after_stop = mgr.get_ownership_info()
            self.assertEqual(calls, 3)
            self.assertEqual(after_stop["mode"], "hugur-managed")

            # start_service invalidates cache
            with mock.patch.object(mgr, "is_running", return_value=True):
                self.assertTrue(mgr.start_service(readiness_timeout=0.5))
            mgr.get_ownership_info()
            self.assertEqual(calls, 4)

            # switch_model_storage invalidates cache
            with tempfile.TemporaryDirectory() as td:
                with mock.patch.object(mgr, "start_service", return_value=True):
                    mgr.switch_model_storage(td, readiness_timeout=0.5)
            # Note: switch_model_storage calls inspect_linux_ollama_service directly (+1),
            # then get_ownership_info must re-probe (+1) because cache was invalidated.
            pre_calls = calls
            mgr.get_ownership_info()
            self.assertEqual(calls, pre_calls + 1)

            # _update_systemd_user_models_path invalidates cache
            with (
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(Path, "home", return_value=Path(td)),
                mock.patch.object(
                    service_manager,
                    "_get_linux_systemctl_path",
                    return_value=Path("/usr/bin/systemctl"),
                ),
                mock.patch.object(mgr, "is_running", return_value=True),
                mock.patch("subprocess.run"),
            ):
                self.assertTrue(
                    mgr._update_systemd_user_models_path(td, readiness_timeout=0.5)
                )
            pre_calls_2 = calls
            mgr.get_ownership_info()
            self.assertEqual(calls, pre_calls_2 + 1)

    def test_ownership_cache_generation_guards_inflight_invalidation(self) -> None:
        """An in-flight probe started before invalidate_ownership_cache must not repopulate stale state."""
        mgr = service_manager.OllamaServiceManager()
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def slow_inspect():
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                release.wait(timeout=3.0)
                return {
                    "mode": "stopped",
                    "unit_name": None,
                    "unit_scope": None,
                    "active_state": "inactive",
                    "systemd_available": True,
                    "pid": None,
                }
            return {
                "mode": "hugur-managed",
                "unit_name": None,
                "unit_scope": None,
                "active_state": "active",
                "systemd_available": True,
                "pid": 9999,
            }

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(
                mgr, "inspect_linux_ollama_service", side_effect=slow_inspect
            ),
        ):
            results: list[dict] = []
            t = threading.Thread(
                target=lambda: results.append(mgr.get_ownership_info()), daemon=True
            )
            t.start()
            self.assertTrue(entered.wait(timeout=2.0))
            mgr.invalidate_ownership_cache()
            release.set()
            t.join(timeout=3.0)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["mode"], "stopped")

            # Subsequent call must re-probe instead of serving stale pre-invalidation result
            fresh = mgr.get_ownership_info()
            self.assertEqual(calls, 2)
            self.assertEqual(fresh["mode"], "hugur-managed")

    @unittest.skipUnless(
        os.name == "posix", "POSIX process-group teardown test requires POSIX"
    )
    def test_posix_process_group_teardown(self) -> None:
        """Verifies stop_service() terminates the whole POSIX process group via os.killpg."""
        import subprocess

        parent_code = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "print(child.pid, flush=True)\n"
            "time.sleep(30)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", parent_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        assert proc.stdout is not None
        child_pid = int(proc.stdout.readline().strip())

        mgr = service_manager.OllamaServiceManager()
        mgr.child_process = proc
        mgr.child_pid = proc.pid
        mgr.stop_service()

        # Verify child process is no longer alive
        time.sleep(0.15)
        alive = True
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
        except PermissionError:
            alive = True
        self.assertFalse(
            alive,
            "Child process in HUGUR-managed POSIX process group should be terminated",
        )


class TestHardwareDeepProbeSchemaV3(unittest.TestCase):
    def test_t53_linux_symlink_resolution_nvml_and_smi(self) -> None:
        """T53: accepts SONAME symlinks inside trusted root, rejects symlinks escaping outside."""
        if os.name == "nt":
            self.skipTest("POSIX symlink test runs on Linux/POSIX")
        with tempfile.TemporaryDirectory() as td:
            trusted = Path(td) / "usr_lib"
            untrusted = Path(td) / "tmp_evil"
            trusted.mkdir()
            untrusted.mkdir()

            real_so = trusted / "libnvidia-ml.so.550.54.15"
            real_so.write_bytes(b"ELF_MOCK")
            good_link = trusted / "libnvidia-ml.so.1"
            good_link.symlink_to(real_so)

            evil_so = untrusted / "libnvidia-ml.so.evil"
            evil_so.write_bytes(b"ELF_EVIL")
            bad_link = trusted / "libnvidia-ml-evil.so.1"
            bad_link.symlink_to(evil_so)

            resolved_ok = hardware_deep_probe._resolve_trusted_linux_path(
                good_link,
                trusted_roots=(trusted,),
                require_root_owner=False,
            )
            self.assertEqual(resolved_ok, real_so.resolve())

            resolved_bad = hardware_deep_probe._resolve_trusted_linux_path(
                bad_link,
                trusted_roots=(trusted,),
                require_root_owner=False,
            )
            self.assertIsNone(
                resolved_bad, "Symlink escaping trusted root must be rejected (T53)"
            )

    def test_amd_sysfs_and_intel_drm_telemetry_and_schema_v3(self) -> None:
        """Verifies AMD sysfs VRAM/temp/power + Intel DRM/Vulkan telemetry feeding schema v3 & KV sizing."""
        with tempfile.TemporaryDirectory() as td:
            drm = Path(td) / "drm"
            # Card 0: AMD Radeon RX 7800 XT (16 GB VRAM, 4 GB used, 52C, 45W)
            c0 = drm / "card0" / "device"
            (c0 / "hwmon" / "hwmon0").mkdir(parents=True)
            (c0 / "vendor").write_text("0x1002\n", encoding="ascii")
            (c0 / "device").write_text("0x747e\n", encoding="ascii")
            (c0 / "uevent").write_text("DRIVER=amdgpu\n", encoding="utf-8")
            (c0 / "mem_info_vram_total").write_text(
                str(16 * 1024 * 1024 * 1024), encoding="ascii"
            )
            (c0 / "mem_info_vram_used").write_text(
                str(4 * 1024 * 1024 * 1024), encoding="ascii"
            )
            (c0 / "gpu_busy_percent").write_text("28\n", encoding="ascii")
            (c0 / "hwmon" / "hwmon0" / "temp1_input").write_text(
                "52000\n", encoding="ascii"
            )
            (c0 / "hwmon" / "hwmon0" / "power1_average").write_text(
                "45000000\n", encoding="ascii"
            )

            # Card 1: Intel iGPU (shared graphics, Vulkan)
            c1 = drm / "card1" / "device"
            c1.mkdir(parents=True)
            (c1 / "vendor").write_text("0x8086\n", encoding="ascii")
            (c1 / "device").write_text("0x46a6\n", encoding="ascii")
            (c1 / "uevent").write_text("DRIVER=i915\n", encoding="utf-8")

            topo = hardware_deep_probe._discover_linux_drm_topology(drm_root=drm)
            self.assertEqual(len(topo), 2)
            self.assertEqual(topo[0]["vendor"], "amd")
            self.assertEqual(topo[1]["vendor"], "intel")

            fake_static = {
                "os": "Ubuntu 24.04.1 LTS",
                "cpu_name": "AMD Ryzen 9 7950X",
                "physical_cores": 16,
                "logical_cores": 32,
                "cpu_max_mhz": 5700,
                "l2_cache_kb": 16384,
                "l3_cache_kb": 65536,
                "isa": {
                    "sse2": True,
                    "sse3": True,
                    "avx": True,
                    "avx2": True,
                    "avx512f": True,
                },
                "dxgi_adapters": [],
                "drm_adapters": topo,
                "vulkan_present": True,
            }
            fake_mem = {
                "available": True,
                "source": "linux-procfs",
                "total_phys_mb": 32768.0,
                "avail_phys_mb": 16384.0,
                "memory_load_pct": 50.0,
                "page_avail_mb": 8192.0,
                "commit_total_mb": 13107.0,
                "commit_limit_mb": 32768.0,
                "commit_pct": 40.0,
                "overcommit_mode": 0,
                "commit_enforced": False,
            }
            with (
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(
                    hardware_deep_probe,
                    "_query_static_host_metadata",
                    return_value=fake_static,
                ),
                mock.patch.object(
                    hardware_deep_probe,
                    "read_memory_commit_info",
                    return_value=fake_mem,
                ),
                mock.patch.object(
                    hardware_deep_probe, "_query_gpus_via_nvml", return_value=None
                ),
                mock.patch.object(
                    hardware_deep_probe, "_query_gpus_via_nvidia_smi", return_value=None
                ),
            ):
                snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)
                self.assertEqual(snap["schema_version"], 3)
                self.assertEqual(snap["os_backend"], "linux")
                self.assertIn("vram_spillover_risk", snap)
                self.assertIn("wddm_spillover_risk", snap)
                gpus = snap["gpu"]["gpus"]
                self.assertEqual(len(gpus), 2)
                # Discrete AMD GPU sorted first
                self.assertEqual(gpus[0]["vendor"], "amd")
                self.assertEqual(gpus[0]["vram_total_mb"], 16384.0)
                self.assertEqual(gpus[0]["vram_used_mb"], 4096.0)
                self.assertEqual(gpus[0]["vram_free_mb"], 12288.0)
                self.assertEqual(gpus[0]["temp_c"], 52)
                self.assertEqual(gpus[0]["power_w"], 45.0)
                self.assertEqual(gpus[1]["vendor"], "intel")
                self.assertEqual(gpus[1]["backend"], "vulkan")

                # Verify GGUF KV-cache solver consumes AMD VRAM cleanly
                solved = model_resource_manager.solve_optimal_runtime_profile(
                    "qwen3-8b", weight_gb=4.8, hw_snapshot=snap
                )
                self.assertTrue(solved["allowed"])
                self.assertEqual(solved["fit_mode"], "GPU_FULL")
                self.assertIn("vram_spillover_risk", solved)
                self.assertIn("wddm_spillover_risk", solved)

    def test_hot_path_probe_latency_under_120ms(self) -> None:
        # Warm static cache once
        hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)
        t0 = time.perf_counter()
        snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(snap["schema_version"], 3)
        budget_ms = 120.0 if sys.platform.startswith("linux") else 500.0
        self.assertLess(
            elapsed_ms,
            budget_ms,
            f"Hot-path probe exceeded {budget_ms:.0f} ms ({elapsed_ms:.1f} ms)",
        )


class TestLinuxMemoryOptimizerProcParsing(unittest.TestCase):
    def test_linux_proc_meminfo_and_statm_without_cmdline(self) -> None:
        """T53: Parses /proc/meminfo & /proc/<pid>/statm without ever touching /proc/<pid>/cmdline."""
        with tempfile.TemporaryDirectory() as td:
            proc_root = Path(td)
            meminfo = proc_root / "meminfo"
            meminfo.write_text(
                "MemTotal:       16384000 kB\n"
                "MemFree:         2048000 kB\n"
                "MemAvailable:    8192000 kB\n"
                "SwapTotal:       4096000 kB\n"
                "SwapFree:        3072000 kB\n",
                encoding="ascii",
            )
            ram = memory_optimizer._read_linux_ram_stats(meminfo_path=meminfo)
            self.assertIsNotNone(ram)
            assert ram is not None
            self.assertEqual(ram["total_ram_mb"], 16000.0)
            self.assertEqual(ram["avail_ram_mb"], 8000.0)
            self.assertEqual(ram["memory_load_pct"], 50.0)
            self.assertEqual(ram["page_avail_mb"], 3000.0)

            # Synthetic /proc/<pid>/comm + /proc/<pid>/statm (100000 pages * 4096 = ~390.6 MB)
            p1 = proc_root / "4242"
            p1.mkdir()
            (p1 / "comm").write_text("firefox\n", encoding="utf-8")
            (p1 / "statm").write_text(
                "200000 100000 10000 100 0 50000 0\n", encoding="ascii"
            )
            # Deliberately place secret-like text in cmdline to verify it is never read or returned
            secret_marker = "".join(["SECRET_", "CMDLINE_", "TOKEN_12345"])
            (p1 / "cmdline").write_text(
                f"firefox --token={secret_marker}\x00", encoding="utf-8"
            )

            consumers = memory_optimizer._get_linux_top_external_memory_consumers(
                limit=5, proc_root=proc_root, min_mb=100.0
            )
            self.assertEqual(len(consumers), 1)
            self.assertEqual(consumers[0]["name"], "firefox")
            self.assertGreater(consumers[0]["ram_mb"], 350.0)
            self.assertNotIn(secret_marker, json.dumps(consumers))


class TestBridgeCapabilitiesAndStorageAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.token = bridge_server.PAI_BRIDGE_TOKEN
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _req(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict | None = None,
        auth: bool = True,
    ):
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if auth:
            headers["X-PAI-Token"] = self.token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_capabilities_endpoint_auth_and_schema(self) -> None:
        # B1 Negative Control: unauthenticated caller must get 403
        code_unauth, _ = self._req("/api/system/capabilities", auth=False)
        self.assertEqual(code_unauth, 403)

        code_ok, caps = self._req("/api/system/capabilities", auth=True)
        self.assertEqual(code_ok, 200)
        self.assertTrue(caps["success"])
        for key in (
            "os_family",
            "desktop_environment",
            "session_type",
            "portal_available",
            "tray_supported",
            "notifications_available",
            "ollama_service_ownership",
            "default_model_storage_path",
        ):
            self.assertIn(key, caps)
        if sys.platform.startswith("linux"):
            self.assertEqual(caps["os_family"], "linux")

    def test_detect_system_hardware_uses_root_drive_on_linux(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux root drive check")
        bridge_server._HARDWARE_CACHE = None
        bridge_server._HARDWARE_CACHE_TS = 0.0
        hw = bridge_server.detect_system_hardware()
        self.assertEqual(hw["storage"]["drive"], "/")
        self.assertGreater(hw["storage"]["total_gb"], 0.0)

    def test_get_system_capabilities_runs_linux_probes_concurrently_with_fallbacks(
        self,
    ) -> None:
        """On Linux, get_system_capabilities runs ownership and desktop probes concurrently with isolated fallbacks."""
        barrier = threading.Barrier(2, timeout=3.0)
        fake_mgr = mock.Mock()

        def fake_ownership():
            barrier.wait()
            return {
                "mode": "systemd-user",
                "unit_name": "ollama.service",
                "unit_scope": "user",
                "active_state": "active",
                "systemd_available": True,
                "pid": 1234,
            }

        def fake_caps():
            barrier.wait()
            return {
                "os_family": "linux",
                "platform": "linux",
                "desktop_environment": "GNOME",
                "session_type": "wayland",
                "dbus_available": True,
                "portal_available": True,
                "folder_picker_backend": "xdg-portal",
                "notifications_available": True,
                "notifications_backend": "freedesktop-dbus",
                "tray_supported": False,
                "tray_reason": "No tray",
            }

        fake_mgr.get_ownership_info.side_effect = fake_ownership
        with (
            mock.patch.object(bridge_server.sys, "platform", "linux"),
            mock.patch.object(
                bridge_server, "_get_ollama_service_manager", return_value=fake_mgr
            ),
            mock.patch.object(
                linux_portal, "get_linux_desktop_capabilities", side_effect=fake_caps
            ),
        ):
            res = bridge_server.get_system_capabilities()
            self.assertTrue(res["success"])
            self.assertEqual(res["desktop_environment"], "GNOME")
            self.assertEqual(res["ollama_service_ownership"]["mode"], "systemd-user")

        # Per-probe exception isolation: ownership failure still returns valid desktop caps
        fake_mgr.get_ownership_info.side_effect = RuntimeError("probe exploded")
        with (
            mock.patch.object(bridge_server.sys, "platform", "linux"),
            mock.patch.object(
                bridge_server, "_get_ollama_service_manager", return_value=fake_mgr
            ),
            mock.patch.object(
                linux_portal,
                "get_linux_desktop_capabilities",
                return_value={
                    "os_family": "linux",
                    "platform": "linux",
                    "desktop_environment": "KDE",
                    "session_type": "wayland",
                    "dbus_available": True,
                    "portal_available": True,
                    "folder_picker_backend": "xdg-portal",
                    "notifications_available": True,
                    "notifications_backend": "freedesktop-dbus",
                    "tray_supported": True,
                    "tray_reason": "",
                },
            ),
        ):
            res_own_err = bridge_server.get_system_capabilities()
            self.assertTrue(res_own_err["success"])
            self.assertEqual(res_own_err["desktop_environment"], "KDE")
            self.assertEqual(res_own_err["ollama_service_ownership"]["mode"], "stopped")

        # Per-probe exception isolation: desktop portal failure still returns valid ownership
        fake_mgr.get_ownership_info.side_effect = None
        fake_mgr.get_ownership_info.return_value = {
            "mode": "hugur-managed",
            "unit_name": None,
            "unit_scope": None,
            "active_state": "active",
            "systemd_available": True,
            "pid": 7777,
        }
        with (
            mock.patch.object(bridge_server.sys, "platform", "linux"),
            mock.patch.object(
                bridge_server, "_get_ollama_service_manager", return_value=fake_mgr
            ),
            mock.patch.object(
                linux_portal,
                "get_linux_desktop_capabilities",
                side_effect=RuntimeError("portal exploded"),
            ),
        ):
            res_cap_err = bridge_server.get_system_capabilities()
            self.assertTrue(res_cap_err["success"])
            self.assertEqual(res_cap_err["folder_picker_backend"], "unavailable")
            self.assertEqual(
                res_cap_err["ollama_service_ownership"]["mode"], "hugur-managed"
            )


if __name__ == "__main__":
    unittest.main()
