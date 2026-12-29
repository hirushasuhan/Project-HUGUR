"""Cross-platform Linux & Windows OS adapter layer parity tests and T53 negative controls.

Covers:
  1. desktop/platform_ops.py folder dialogs (zenity, kdialog, tkinter, headless dialog_unavailable)
     and HTTP endpoints POST /api/utils/select_folder and POST /api/image/save_as.
  2. Linux Ollama lifecycle in research/service_manager.py and desktop/bridge_server.py:
     pinned Linux binaries (/usr/local/bin/ollama, /usr/bin/ollama) ignoring PATH,
     start_new_session=True, SIGTERM->SIGKILL process group stop, port 11434 release wait,
     and ADR-014 refusal to kill unmanaged external Ollama daemons.
  3. research/hardware_deep_probe.py T53 Linux canonical path & symlink validator:
     accepts valid SONAME/binary symlinks inside allowlisted root-owned non-writable dirs,
     rejects escaping symlinks (/tmp), writable targets, non-root targets, and relative paths.
  4. Linux NVML handle caching under _NVML_LOCK, source='linux-nvml' vs 'win32-nvml',
     Linux CPU/DRM/Vulkan static metadata, '/' storage root, and Linux-accurate advisories.
  5. research/memory_optimizer.py Linux RAM fallback via read_memory_commit_info() and
     GET /api/system/memory_status returning non-zero RAM.
  6. UI OS-neutral copy & fallback invariants in desktop/ui/index.html and desktop/ui/app.js.
"""

from __future__ import annotations

import base64
import json
import os
import signal
import stat
import sys
import tempfile
import threading
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent
_RESEARCH_DIR = _TESTS_DIR.parent
_ROOT_DIR = _RESEARCH_DIR.parent
for _p in (str(_TESTS_DIR), str(_RESEARCH_DIR), str(_ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop import bridge_server, linux_portal, platform_ops  # noqa: E402
from research import hardware_deep_probe, memory_optimizer, service_manager  # noqa: E402


def _make_stat_result(uid: int = 0, mode: int = stat.S_IFREG | 0o644) -> os.stat_result:
    return os.stat_result((mode, 1, 1, 1, uid, 0, 1024, 0, 0, 0))


class TestLinuxFolderDialogsAndStorageRoot(unittest.TestCase):
    def test_default_storage_root_and_platform_os(self):
        self.assertEqual(platform_ops.get_default_storage_root("win32"), "C:\\")
        self.assertEqual(platform_ops.get_default_storage_root("linux"), "/")
        self.assertEqual(platform_ops.get_platform_os("win32"), "windows")
        self.assertEqual(platform_ops.get_platform_os("linux"), "linux")
        self.assertEqual(platform_ops.get_platform_os("darwin"), "darwin")
        self.assertEqual(platform_ops.get_platform_os("freebsd"), "unknown")

    def test_headless_linux_returns_dialog_unavailable(self):
        with mock.patch.object(platform_ops.sys, "platform", "linux"):
            with mock.patch.dict(os.environ, {}, clear=True):
                res = platform_ops.open_native_folder_dialog("Pick Folder")
        self.assertIsNone(res.path)
        self.assertFalse(res.cancelled)
        self.assertTrue(res.unavailable)
        self.assertEqual(res.error_code, "dialog_unavailable")

    def test_linux_zenity_select_and_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(platform_ops.sys, "platform", "linux"):
                with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
                    with (
                        mock.patch.object(
                            linux_portal,
                            "_open_folder_via_xdg_portal",
                            return_value=(None, "unavailable"),
                        ),
                        mock.patch.object(
                            linux_portal,
                            "_resolve_trusted_linux_binary",
                            side_effect=lambda name, **kwargs: (
                                PurePosixPath("/usr/bin/zenity")
                                if name == "zenity"
                                else None
                            ),
                        ),
                    ):
                        ok_proc = mock.MagicMock(
                            returncode=0, stdout=f"{td}\n", stderr=""
                        )
                        with mock.patch.object(
                            linux_portal.subprocess, "run", return_value=ok_proc
                        ) as mock_run:
                            res = platform_ops.open_native_folder_dialog(
                                "Select Workspace", td
                            )
                        self.assertEqual(res.path, os.path.normpath(td))
                        self.assertFalse(res.cancelled)
                        self.assertFalse(res.unavailable)
                        cmd = mock_run.call_args[0][0]
                        self.assertEqual(cmd[0], "/usr/bin/zenity")
                        self.assertIn("--file-selection", cmd)
                        self.assertIn("--directory", cmd)

                        cancel_proc = mock.MagicMock(returncode=1, stdout="", stderr="")
                        with mock.patch.object(
                            linux_portal.subprocess, "run", return_value=cancel_proc
                        ):
                            res_cancel = platform_ops.open_native_folder_dialog(
                                "Select Workspace"
                            )
                        self.assertIsNone(res_cancel.path)
                        self.assertTrue(res_cancel.cancelled)
                        self.assertFalse(res_cancel.unavailable)

    def test_linux_kdialog_and_tkinter_fallbacks(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(platform_ops.sys, "platform", "linux"):
                with mock.patch.dict(
                    os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
                ):
                    with mock.patch.object(
                        linux_portal,
                        "_open_folder_via_xdg_portal",
                        return_value=(None, "unavailable"),
                    ):
                        # kdialog fallback when zenity is absent
                        with mock.patch.object(
                            linux_portal,
                            "_resolve_trusted_linux_binary",
                            side_effect=lambda name, **kwargs: (
                                PurePosixPath("/usr/bin/kdialog")
                                if name == "kdialog"
                                else None
                            ),
                        ):
                            ok_proc = mock.MagicMock(
                                returncode=0, stdout=f"{td}\n", stderr=""
                            )
                            with mock.patch.object(
                                linux_portal.subprocess, "run", return_value=ok_proc
                            ) as mock_run:
                                res = platform_ops.open_native_folder_dialog(
                                    "Pick Dir", td
                                )
                            self.assertEqual(res.path, os.path.normpath(td))
                            self.assertIn(
                                "--getexistingdirectory", mock_run.call_args[0][0]
                            )

                        # tkinter fallback when both zenity and kdialog are absent
                        with mock.patch.object(
                            linux_portal,
                            "_resolve_trusted_linux_binary",
                            return_value=None,
                        ):
                            with mock.patch.object(
                                linux_portal,
                                "_open_folder_via_tkinter",
                                return_value=(td, "ok"),
                            ):
                                res_tk = platform_ops.open_native_folder_dialog(
                                    "Pick Dir", td
                                )
                            self.assertEqual(res_tk.path, os.path.normpath(td))

    def test_live_linux_http_select_folder_and_image_save_as_invoke_portal(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b64_png = base64.b64encode(valid_png).decode("ascii")
        try:

            def _post_json(endpoint: str, payload: dict) -> dict:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{endpoint}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5.0) as r:
                    return json.loads(r.read().decode("utf-8"))

            with (
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(platform_ops.sys, "platform", "linux"),
                mock.patch.dict(
                    os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=False
                ),
            ):
                # 1. /api/utils/select_folder routes live Linux requests to open_portal_folder_dialog
                with mock.patch.object(
                    linux_portal,
                    "open_portal_folder_dialog",
                    return_value=(td, "ok"),
                ) as mock_portal:
                    ok_resp = _post_json(
                        "/api/utils/select_folder", {"title": "Pick Workspace"}
                    )
                    self.assertTrue(ok_resp["success"])
                    self.assertEqual(ok_resp["path"], os.path.normpath(td))
                    mock_portal.assert_called_once()

                with mock.patch.object(
                    linux_portal,
                    "open_portal_folder_dialog",
                    return_value=(None, "cancelled"),
                ) as mock_portal_cancel:
                    cancel_resp = _post_json(
                        "/api/utils/select_folder", {"title": "Pick Workspace"}
                    )
                    self.assertFalse(cancel_resp["success"])
                    self.assertTrue(cancel_resp["cancelled"])
                    mock_portal_cancel.assert_called_once()

                with mock.patch.object(
                    linux_portal,
                    "open_portal_folder_dialog",
                    return_value=(None, "unavailable"),
                ) as mock_portal_unavail:
                    unavail_resp = _post_json(
                        "/api/utils/select_folder", {"title": "Pick Workspace"}
                    )
                    self.assertFalse(unavail_resp["success"])
                    self.assertFalse(unavail_resp["cancelled"])
                    self.assertEqual(unavail_resp["error_code"], "dialog_unavailable")
                    mock_portal_unavail.assert_called_once()

                # 2. /api/image/save_as routes live Linux requests to open_portal_folder_dialog
                with mock.patch.object(
                    linux_portal,
                    "open_portal_folder_dialog",
                    return_value=(td, "ok"),
                ) as mock_portal_img:
                    save_resp = _post_json(
                        "/api/image/save_as",
                        {
                            "data_url": f"data:image/png;base64,{b64_png}",
                            "filename": "portal_test.png",
                        },
                    )
                    self.assertTrue(save_resp["success"])
                    saved = Path(save_resp["saved_path"])
                    self.assertEqual(saved.parent.resolve(), Path(td).resolve())
                    self.assertEqual(saved.read_bytes(), valid_png)
                    mock_portal_img.assert_called_once()

                with mock.patch.object(
                    linux_portal,
                    "open_portal_folder_dialog",
                    return_value=(None, "cancelled"),
                ) as mock_portal_img_cancel:
                    save_cancel = _post_json(
                        "/api/image/save_as",
                        {
                            "data_url": f"data:image/png;base64,{b64_png}",
                            "filename": "cancel_portal.png",
                        },
                    )
                    self.assertFalse(save_cancel["success"])
                    self.assertTrue(save_cancel["cancelled"])
                    mock_portal_img_cancel.assert_called_once()

                # 3. Direct bridge_server.open_native_folder_dialog delegates via platform_ops to linux_portal
                with mock.patch.object(
                    linux_portal,
                    "open_portal_folder_dialog",
                    return_value=(td, "ok"),
                ) as mock_portal_direct:
                    picked = bridge_server.open_native_folder_dialog("Direct Pick")
                    self.assertEqual(picked, os.path.normpath(td))
                    mock_portal_direct.assert_called_once()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_select_folder_http_endpoint_headless_and_selected(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:

            def _post_select() -> dict:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/utils/select_folder",
                    data=json.dumps({"title": "Select Folder"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5.0) as r:
                    return json.loads(r.read().decode("utf-8"))

            with mock.patch.object(
                platform_ops,
                "open_native_folder_dialog",
                return_value=platform_ops.FolderDialogResult(
                    cancelled=False,
                    unavailable=True,
                    error_code="dialog_unavailable",
                    message="No display",
                ),
            ):
                headless_resp = _post_select()
            self.assertFalse(headless_resp["success"])
            self.assertFalse(headless_resp["cancelled"])
            self.assertEqual(headless_resp["error_code"], "dialog_unavailable")

            with tempfile.TemporaryDirectory() as td:
                with mock.patch.object(
                    platform_ops,
                    "open_native_folder_dialog",
                    return_value=platform_ops.FolderDialogResult(path=td),
                ):
                    picked_resp = _post_select()
                self.assertTrue(picked_resp["success"])
                self.assertEqual(picked_resp["path"], td)
        finally:
            srv.shutdown()
            srv.server_close()


class TestLinuxOllamaLifecycleAndADR014(unittest.TestCase):
    def test_linux_pinned_ollama_path_ignores_hostile_path(self):
        with tempfile.TemporaryDirectory() as td:
            evil_ollama = Path(td) / "ollama"
            evil_ollama.write_text("#!/bin/sh\necho evil\n", encoding="utf-8")
            evil_ollama.chmod(0o755)
            with mock.patch.object(service_manager.sys, "platform", "linux"):
                with mock.patch.dict(os.environ, {"PATH": td}):
                    resolved = service_manager.get_official_ollama_path()
            self.assertIn(
                resolved.as_posix(), ("/usr/local/bin/ollama", "/usr/bin/ollama")
            )
            self.assertNotEqual(resolved.as_posix(), evil_ollama.as_posix())

    def test_linux_service_manager_start_new_session_and_killpg(self):
        with tempfile.TemporaryDirectory() as td:
            fake_bin = Path(td) / "ollama"
            fake_bin.write_text("#!/bin/sh\nsleep 1\n", encoding="utf-8")
            fake_bin.chmod(0o755)

            mgr = service_manager.OllamaServiceManager(
                executable_path=fake_bin, verify_authenticode=True
            )
            fake_proc = mock.MagicMock()
            fake_proc.pid = 424242
            fake_proc.poll.return_value = None
            fake_proc.wait.side_effect = [
                service_manager.subprocess.TimeoutExpired("ollama", 3.0),
                0,
            ]

            with mock.patch.object(service_manager.sys, "platform", "linux"):
                with mock.patch.object(mgr, "is_running", side_effect=[False, True]):
                    with mock.patch.object(
                        service_manager.subprocess, "Popen", return_value=fake_proc
                    ) as mock_popen:
                        ok = mgr.start_service(readiness_timeout=2.0)
                self.assertTrue(ok)
                self.assertTrue(mock_popen.call_args.kwargs.get("start_new_session"))
                self.assertEqual(mgr.child_pid, 424242)

                sigkill_val = getattr(signal, "SIGKILL", 9)
                with (
                    mock.patch.object(
                        service_manager.os, "killpg", create=True
                    ) as mock_killpg,
                    mock.patch.object(
                        service_manager.signal, "SIGKILL", sigkill_val, create=True
                    ),
                ):
                    mgr.stop_service()
                mock_killpg.assert_any_call(424242, signal.SIGTERM)
                mock_killpg.assert_any_call(424242, sigkill_val)
                self.assertIsNone(mgr.child_pid)

    def test_ensure_ollama_server_switches_managed_and_refuses_unmanaged_on_linux(self):
        with tempfile.TemporaryDirectory() as td:
            old_dir = str(Path(td) / "old_models")
            new_dir = str(Path(td) / "new_models")
            Path(old_dir).mkdir()
            Path(new_dir).mkdir()

            # Case 1: HUGUR-managed daemon -> stops process group, waits for port release, respawns with new OLLAMA_MODELS
            managed_mgr = mock.MagicMock()
            managed_mgr.child_pid = 99999
            managed_mgr.child_process = mock.MagicMock()
            managed_mgr.is_running.return_value = False
            managed_mgr.start_service.return_value = True

            old_active = bridge_server._CURRENT_ACTIVE_OLLAMA_PATH
            old_env_models = os.environ.get("OLLAMA_MODELS")
            try:
                bridge_server._CURRENT_ACTIVE_OLLAMA_PATH = str(Path(old_dir).resolve())
                with mock.patch.object(platform_ops.sys, "platform", "linux"):
                    with mock.patch.object(
                        bridge_server, "probe_ollama_endpoint", return_value=True
                    ):
                        with mock.patch.object(
                            service_manager.OllamaServiceManager,
                            "get_instance",
                            return_value=managed_mgr,
                        ):
                            with mock.patch.object(
                                platform_ops, "wait_for_port_release", return_value=True
                            ) as mock_wait:
                                ok = bridge_server.ensure_ollama_server(
                                    custom_models_path=new_dir
                                )
                self.assertTrue(ok)
                managed_mgr.stop_service.assert_called_once()
                mock_wait.assert_called_once()
                self.assertEqual(
                    os.environ.get("OLLAMA_MODELS"), str(Path(new_dir).resolve())
                )

                # Case 2: External unmanaged daemon -> refuses to stop, returns False with actionable guidance
                external_mgr = mock.MagicMock()
                external_mgr.child_pid = None
                external_mgr.child_process = None
                bridge_server._CURRENT_ACTIVE_OLLAMA_PATH = str(Path(old_dir).resolve())
                with mock.patch.object(platform_ops.sys, "platform", "linux"):
                    with mock.patch.object(
                        bridge_server, "probe_ollama_endpoint", return_value=True
                    ):
                        with mock.patch.object(
                            service_manager.OllamaServiceManager,
                            "get_instance",
                            return_value=external_mgr,
                        ):
                            ok_ext = bridge_server.ensure_ollama_server(
                                custom_models_path=new_dir
                            )
                self.assertFalse(ok_ext)
                external_mgr.stop_service.assert_not_called()
                msg = bridge_server.get_last_ollama_status_message()
                self.assertIn("OLLAMA_MODELS", msg)
                self.assertIn("systemctl", msg)
            finally:
                bridge_server._CURRENT_ACTIVE_OLLAMA_PATH = old_active
                if old_env_models is None:
                    os.environ.pop("OLLAMA_MODELS", None)
                else:
                    os.environ["OLLAMA_MODELS"] = old_env_models


class TestLinuxHardwareDeepProbeAndT53Symlinks(unittest.TestCase):
    def test_t53_linux_validator_accepts_valid_soname_symlink_and_rejects_escapes(self):
        if sys.platform == "win32":
            self.skipTest("POSIX symlink ownership tests require non-Windows host")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            trusted_dir = root / "trusted_lib"
            escape_dir = root / "tmp_escape"
            trusted_dir.mkdir()
            escape_dir.mkdir()

            real_so = trusted_dir / "libnvidia-ml.so.550.54.15"
            real_so.write_bytes(b"\x7fELF")
            soname_link = trusted_dir / "libnvidia-ml.so.1"
            soname_link.symlink_to(real_so)

            escape_target = escape_dir / "evil.so"
            escape_target.write_bytes(b"\x7fELF")
            escape_link = trusted_dir / "libevil.so.1"
            escape_link.symlink_to(escape_target)

            allow = (trusted_dir,)

            # Positive: root-owned 0644 SONAME symlink inside allowlisted dir
            with mock.patch.object(
                hardware_deep_probe.os,
                "stat",
                return_value=_make_stat_result(uid=0, mode=stat.S_IFREG | 0o644),
            ):
                valid = hardware_deep_probe._resolve_trusted_linux_path(
                    soname_link, trusted_roots=allow
                )
            self.assertEqual(valid, real_so.resolve())

            # Negative 1: symlink escaping outside allowlisted dir
            with mock.patch.object(
                hardware_deep_probe.os,
                "stat",
                return_value=_make_stat_result(uid=0, mode=stat.S_IFREG | 0o644),
            ):
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        escape_link, trusted_roots=allow
                    )
                )

            # Negative 2: world-writable target (0666)
            with mock.patch.object(
                hardware_deep_probe.os,
                "stat",
                return_value=_make_stat_result(uid=0, mode=stat.S_IFREG | 0o666),
            ):
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        soname_link, trusted_roots=allow
                    )
                )

            # Negative 3: group-writable target (0664)
            with mock.patch.object(
                hardware_deep_probe.os,
                "stat",
                return_value=_make_stat_result(uid=0, mode=stat.S_IFREG | 0o664),
            ):
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        soname_link, trusted_roots=allow
                    )
                )

            # Negative 4: non-root owner (uid=1000)
            with mock.patch.object(
                hardware_deep_probe.os,
                "stat",
                return_value=_make_stat_result(uid=1000, mode=stat.S_IFREG | 0o644),
            ):
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        soname_link, trusted_roots=allow
                    )
                )

            # Negative 5: relative path rejected
            self.assertIsNone(
                hardware_deep_probe._resolve_trusted_linux_path(
                    Path("libnvidia-ml.so.1"), trusted_roots=allow
                )
            )

    def test_linux_nvml_loading_caches_handle_and_reports_linux_nvml_source(self):
        fake_lib = mock.MagicMock()
        fake_lib.nvmlInit_v2.return_value = 0

        def _get_count(ref):
            ref._obj.value = 1
            return 0

        fake_lib.nvmlDeviceGetCount_v2.side_effect = _get_count
        fake_lib.nvmlDeviceGetHandleByIndex_v2.return_value = 0
        fake_lib.nvmlDeviceGetName.side_effect = lambda h, buf, n: (
            setattr(buf, "value", b"NVIDIA RTX 4090"),
            0,
        )[1]
        fake_lib.nvmlDeviceGetMemoryInfo.return_value = 1  # skip detailed mem struct
        fake_lib.nvmlDeviceGetUtilizationRates.return_value = 1
        fake_lib.nvmlDeviceGetTemperature.return_value = 1
        fake_lib.nvmlDeviceGetPowerUsage.return_value = 1
        fake_lib.nvmlDeviceGetEnforcedPowerLimit.return_value = 1
        fake_lib.nvmlDeviceGetClockInfo.return_value = 1
        fake_lib.nvmlDeviceGetCudaComputeCapability.return_value = 1
        fake_lib.nvmlDeviceGetCurrentClocksThrottleReasons.return_value = 1
        fake_lib.nvmlDeviceGetComputeRunningProcesses_v3.return_value = 1
        fake_lib.nvmlDeviceGetComputeRunningProcesses_v2.return_value = 1
        fake_lib.nvmlDeviceGetComputeRunningProcesses.return_value = 1

        old_dll = hardware_deep_probe._NVML_DLL
        old_init = hardware_deep_probe._NVML_INITIALIZED
        old_err = hardware_deep_probe._NVML_LOAD_ERROR
        try:
            hardware_deep_probe._NVML_DLL = None
            hardware_deep_probe._NVML_INITIALIZED = False
            hardware_deep_probe._NVML_LOAD_ERROR = ""

            with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"):
                with mock.patch.object(
                    hardware_deep_probe,
                    "_resolve_trusted_linux_path",
                    side_effect=lambda p, *_args, **_kwargs: (
                        Path("/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.550")
                        if "x86_64" in str(p)
                        else None
                    ),
                ):
                    with mock.patch.object(
                        hardware_deep_probe.ctypes, "CDLL", return_value=fake_lib
                    ) as mock_cdll:
                        lib1, err1 = hardware_deep_probe._load_nvml_dll()
                        lib2, err2 = hardware_deep_probe._load_nvml_dll()
                        self.assertIs(lib1, fake_lib)
                        self.assertIs(lib2, fake_lib)
                        self.assertEqual(err1, "")
                        self.assertEqual(err2, "")
                        # Cached under _NVML_LOCK: CDLL called only once
                        self.assertEqual(mock_cdll.call_count, 1)

                        nvml_res = hardware_deep_probe._query_gpus_via_nvml()
                        self.assertIsNotNone(nvml_res)
                        self.assertEqual(nvml_res["source"], "linux-nvml")
                        self.assertEqual(len(nvml_res["gpus"]), 1)
                        self.assertEqual(nvml_res["gpus"][0]["name"], "NVIDIA RTX 4090")
        finally:
            hardware_deep_probe._NVML_DLL = old_dll
            hardware_deep_probe._NVML_INITIALIZED = old_init
            hardware_deep_probe._NVML_LOAD_ERROR = old_err

    def test_linux_nvidia_smi_accepts_trusted_symlink_and_rejects_untrusted(self):
        old_smi_cache = hardware_deep_probe._SMI_CACHE
        old_smi_ts = hardware_deep_probe._SMI_CACHE_TS
        try:
            hardware_deep_probe._SMI_CACHE = None
            hardware_deep_probe._SMI_CACHE_TS = 0.0
            fake_out = "0, NVIDIA RTX 4090, 24576, 2048, 22528, 12, 41, 45.5, 450.0, 2520, 10501\n"
            ok_proc = mock.MagicMock(returncode=0, stdout=fake_out, stderr="")
            with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"):
                with mock.patch.object(
                    hardware_deep_probe,
                    "_resolve_trusted_linux_path",
                    side_effect=lambda p, *_args, **_kwargs: (
                        Path("/usr/bin/nvidia-smi-real")
                        if str(p) == "/usr/bin/nvidia-smi"
                        else None
                    ),
                ):
                    with mock.patch.object(
                        hardware_deep_probe.subprocess, "run", return_value=ok_proc
                    ):
                        res = hardware_deep_probe._query_gpus_via_nvidia_smi()
            self.assertIsNotNone(res)
            self.assertEqual(res["source"], "nvidia-smi")
            self.assertEqual(len(res["gpus"]), 1)
            self.assertEqual(res["gpus"][0]["vram_total_mb"], 24576.0)

            # Negative control: when _resolve_trusted_linux_path rejects escaping symlink, returns None
            hardware_deep_probe._SMI_CACHE = None
            hardware_deep_probe._SMI_CACHE_TS = 0.0
            with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"):
                with mock.patch.object(
                    hardware_deep_probe,
                    "_resolve_trusted_linux_path",
                    return_value=None,
                ):
                    self.assertIsNone(hardware_deep_probe._query_gpus_via_nvidia_smi())
        finally:
            hardware_deep_probe._SMI_CACHE = old_smi_cache
            hardware_deep_probe._SMI_CACHE_TS = old_smi_ts

    def test_linux_deep_snapshot_storage_cpu_and_advisories_have_no_windows_strings(
        self,
    ):
        fake_mem = {
            "available": True,
            "source": "linux-procfs",
            "total_phys_mb": 32768.0,
            "avail_phys_mb": 4096.0,
            "memory_load_pct": 87.5,
            "page_avail_mb": 2048.0,
            "commit_total_mb": 30000.0,
            "commit_limit_mb": 32768.0,
            "commit_pct": 91.6,
            "overcommit_mode": 2,
            "commit_enforced": True,
            "system_cache_mb": 1024.0,
            "kernel_paged_mb": None,
            "kernel_nonpaged_mb": None,
            "process_count": None,
            "thread_count": None,
        }
        fake_gpu = {
            "available": True,
            "source": "linux-nvml",
            "gpus": [
                {
                    "index": 0,
                    "name": "NVIDIA RTX 4080",
                    "vendor": "nvidia",
                    "backend": "cuda",
                    "vram_total_mb": 16384.0,
                    "vram_used_mb": 15800.0,
                    "vram_free_mb": 584.0,
                }
            ],
        }
        with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"):
            with mock.patch.object(
                hardware_deep_probe, "read_memory_commit_info", return_value=fake_mem
            ):
                with mock.patch.object(
                    hardware_deep_probe, "probe_gpus", return_value=fake_gpu
                ):
                    snap = hardware_deep_probe.get_deep_hardware_snapshot(
                        cpu_sample_ms=5
                    )

        self.assertIn(snap["schema_version"], (2, 3))
        self.assertTrue(bool(snap["cpu"]["name"]))
        self.assertEqual(snap["storage"]["drive"], "/")
        self.assertIsNotNone(snap["storage"]["total_gb"])
        advisories_joined = " | ".join(snap["advisories"])
        self.assertIn("Linux Commit Limit high", advisories_joined)
        self.assertIn("host-RAM spillover", advisories_joined)
        self.assertNotIn("Windows Commit Charge", advisories_joined)
        self.assertNotIn("WDDM", advisories_joined)

    def test_linux_memory_optimizer_and_api_memory_status(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("Live /proc/meminfo test runs on Linux")

        stats = memory_optimizer.get_host_ram_stats()
        self.assertGreater(stats["total_ram_mb"], 0.0)
        self.assertGreater(stats["avail_ram_mb"], 0.0)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/system/memory_status",
                headers={"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN},
            )
            with urllib.request.urlopen(req, timeout=5.0) as r:
                data = json.loads(r.read().decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertGreater(data["total_ram_mb"], 0.0)
            self.assertGreater(data["avail_ram_mb"], 0.0)

            req_doc = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/doctor",
                headers={"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN},
            )
            with urllib.request.urlopen(req_doc, timeout=5.0) as r:
                doc = json.loads(r.read().decode("utf-8"))
            self.assertEqual(doc["platform_os"], "linux")
            self.assertEqual(doc["hardware"]["storage"]["drive"], "/")
        finally:
            srv.shutdown()
            srv.server_close()


class TestUiPlatformNeutrality(unittest.TestCase):
    def test_index_html_and_app_js_remove_hardcoded_windows_fallbacks(self):
        html = (_ROOT_DIR / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        js = read_desktop_ui_js()

        self.assertNotIn("Windows Task Tray", html)
        self.assertNotIn("Windows Taskbar Notification Area", html)
        self.assertNotIn("Show Windows Desktop Notification", html)
        self.assertIn("System Tray", html)
        self.assertIn("Desktop Notification", html)

        self.assertNotIn("C:\\\\Users\\\\hp\\\\.ollama\\\\models", js)
        self.assertNotIn('|| "Windows 11"', js)
        self.assertIn('"Unknown OS"', js)
        self.assertIn("dialog_unavailable", js)
        self.assertIn("VRAM Spill Risk", js)


if __name__ == "__main__":
    unittest.main()
