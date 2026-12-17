"""Unit and regression tests for Preflight check, non-blocking Ollama boot, and startup hydration."""

import ast
import inspect
import re
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    ensure_ollama_server,
    get_system_preflight,
)


class TestPreflightAndReadiness(unittest.TestCase):
    def setUp(self):
        with bridge_server._OLLAMA_BOOT_LOCK:
            bridge_server._OLLAMA_BOOT_THREAD = None

    def tearDown(self):
        with bridge_server._OLLAMA_BOOT_LOCK:
            t = bridge_server._OLLAMA_BOOT_THREAD
            bridge_server._OLLAMA_BOOT_THREAD = None
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    @patch("urllib.request.build_opener")
    def test_ensure_ollama_server_online(self, mock_build_opener):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_build_opener.return_value.open.return_value.__enter__.return_value = (
            mock_resp
        )

        self.assertTrue(ensure_ollama_server())

    @patch("desktop.bridge_server._trigger_ollama_background_boot")
    @patch("desktop.bridge_server.is_ollama_running", return_value=True)
    def test_get_system_preflight_format(self, mock_running, mock_bg_boot):
        data = get_system_preflight()
        self.assertTrue(data.get("success"))
        self.assertIn("ollama", data)
        self.assertIn("python", data)
        self.assertIn("models", data)
        self.assertIn("hardware", data)
        self.assertTrue(data["ollama"]["running"])
        mock_running.assert_called_once()
        mock_bg_boot.assert_not_called()

    @patch(
        "desktop.bridge_server.get_disk_free_for_path",
        return_value={
            "drive": "C:",
            "free_gb": 100.0,
            "total_gb": 500.0,
            "used_gb": 400.0,
        },
    )
    @patch(
        "desktop.bridge_server.get_model_storage_path",
        return_value="/tmp/hugur-test-models",
    )
    @patch(
        "desktop.bridge_server.detect_system_hardware",
        return_value={"cpu": "TestCPU", "gpus": [], "ram_total_gb": 16},
    )
    @patch("desktop.bridge_server.load_recommended_catalog", return_value=[])
    @patch(
        "desktop.bridge_server.get_all_installed_local_models", return_value=([], False)
    )
    @patch(
        "desktop.bridge_server.os.path.isfile",
        side_effect=lambda p: str(p) == "/usr/local/bin/ollama",
    )
    @patch("desktop.bridge_server.shutil.which", return_value="/usr/local/bin/ollama")
    @patch("desktop.bridge_server.is_ollama_running", return_value=False)
    def test_get_system_preflight_nonblocking_and_single_boot_thread(
        self,
        _mock_running,
        _mock_which,
        _mock_isfile,
        _mock_models,
        _mock_rec,
        _mock_hw,
        _mock_storage_path,
        _mock_disk_free,
    ):
        boot_started = threading.Event()
        release_boot = threading.Event()
        calls = []

        def slow_ensure(timeout=8.0, custom_models_path=None):
            calls.append(timeout)
            boot_started.set()
            release_boot.wait(timeout=4.0)
            return True

        try:
            with patch(
                "desktop.bridge_server.ensure_ollama_server", side_effect=slow_ensure
            ):
                t0 = time.perf_counter()
                first = get_system_preflight()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0

                self.assertLess(
                    elapsed_ms, 500.0, f"Preflight blocked for {elapsed_ms:.1f} ms"
                )
                self.assertTrue(first["success"])
                self.assertTrue(first["ollama"]["installed"])
                self.assertFalse(first["ollama"]["running"])
                self.assertEqual(first["ollama"]["status"], "not_running")

                # Wait for background boot worker to enter ensure_ollama_server
                self.assertTrue(
                    boot_started.wait(timeout=1.5),
                    "Background Ollama boot thread did not start",
                )

                # Overlapping preflight polls must not spawn duplicate boot threads
                second = get_system_preflight()
                third = get_system_preflight()
                self.assertTrue(second["success"])
                self.assertTrue(third["success"])
                self.assertEqual(calls, [8.0])
        finally:
            release_boot.set()

    @patch("desktop.bridge_server._trigger_ollama_background_boot")
    @patch(
        "desktop.bridge_server.get_disk_free_for_path",
        return_value={
            "drive": "C:",
            "free_gb": 100.0,
            "total_gb": 500.0,
            "used_gb": 400.0,
        },
    )
    @patch(
        "desktop.bridge_server.get_model_storage_path",
        return_value="/tmp/hugur-test-models",
    )
    @patch(
        "desktop.bridge_server.detect_system_hardware",
        return_value={"cpu": "TestCPU", "gpus": [], "ram_total_gb": 16},
    )
    @patch("desktop.bridge_server.load_recommended_catalog", return_value=[])
    @patch(
        "desktop.bridge_server.get_all_installed_local_models", return_value=([], False)
    )
    @patch("desktop.bridge_server.os.path.isfile", return_value=False)
    @patch("desktop.bridge_server.shutil.which", return_value=None)
    @patch("desktop.bridge_server.is_ollama_running", return_value=False)
    def test_get_system_preflight_skips_boot_when_ollama_missing(
        self,
        _mock_running,
        _mock_which,
        _mock_isfile,
        _mock_models,
        _mock_rec,
        _mock_hw,
        _mock_storage_path,
        _mock_disk_free,
        mock_bg_boot,
    ):
        data = get_system_preflight()
        self.assertTrue(data["success"])
        self.assertFalse(data["ollama"]["installed"])
        self.assertFalse(data["ollama"]["running"])
        self.assertEqual(data["ollama"]["status"], "missing")
        mock_bg_boot.assert_not_called()

    def test_get_system_preflight_ast_does_not_call_ensure_ollama_server(self):
        source = inspect.getsource(get_system_preflight)
        tree = ast.parse(source)
        called_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    called_names.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    called_names.add(node.func.attr)

        self.assertIn("is_ollama_running", called_names)
        self.assertIn("_trigger_ollama_background_boot", called_names)
        self.assertNotIn("ensure_ollama_server", called_names)

    def test_frontend_domcontentloaded_single_parallel_wave_and_guards(self):
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        dom_match = re.search(
            r'document\.addEventListener\("DOMContentLoaded",\s*async\s*\(\)\s*=>\s*\{(.*?)\n\}\);',
            app_js,
            re.DOTALL,
        )
        self.assertIsNotNone(
            dom_match, "Could not locate DOMContentLoaded handler in desktop/ui/app.js"
        )
        dom_body = dom_match.group(1)

        # Must merge into a single Promise.allSettled batch with a 3000 ms timeout cap
        self.assertEqual(
            dom_body.count("Promise.allSettled("),
            1,
            "DOMContentLoaded must use a single parallel Promise.allSettled batch",
        )
        self.assertIn("setTimeout(r, 3000)", dom_body)
        self.assertNotIn("setTimeout(r, 7000)", dom_body)
        # Must not call redundant loadInstalledModels() during startup hydration
        self.assertNotIn("loadInstalledModels()", dom_body)
        self.assertIn("checkStartupPreflight(true)", dom_body)
        self.assertIn('invokeTauri("app_window_ready")', dom_body)

        # loadAgencyCatalog must deduplicate concurrent calls via agencyCatalogInFlight
        self.assertIn("let agencyCatalogInFlight = null;", app_js)
        catalog_match = re.search(
            r"async function loadAgencyCatalog\(forceRefresh = false\)\s*\{(.*?)\n\}",
            app_js,
            re.DOTALL,
        )
        self.assertIsNotNone(
            catalog_match, "Could not locate loadAgencyCatalog in desktop/ui/app.js"
        )
        self.assertIn("agencyCatalogInFlight", catalog_match.group(1))

        # Preflight polling remains 1500 ms
        poll_match = re.search(
            r"function startPreflightPolling\(\)\s*\{(.*?)\n\}",
            app_js,
            re.DOTALL,
        )
        self.assertIsNotNone(poll_match)
        self.assertIn("1500", poll_match.group(1))

    def test_tauri_watchdog_tightened_to_6_seconds(self):
        main_rs = (REPO_ROOT / "desktop" / "src-tauri" / "src" / "main.rs").read_text(
            encoding="utf-8"
        )
        self.assertIn("Duration::from_secs(6)", main_rs)
        self.assertNotIn("Duration::from_secs(14)", main_rs)


if __name__ == "__main__":
    unittest.main()
