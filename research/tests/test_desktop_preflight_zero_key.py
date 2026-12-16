"""Unit and negative-control tests for instant chat reveal, OS-aware preflight, and zero-key cloud fallback."""

import sys
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DESKTOP_DIR = REPO_ROOT / "desktop"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop import bridge_server as bs  # noqa: E402


class TestPreflightAndZeroKeyFallback(unittest.TestCase):
    def test_ollama_install_info_windows_linux_macos(self):
        win = bs._get_ollama_install_info("Windows")
        self.assertEqual(win["platform"], "windows")
        self.assertEqual(win["platform_label"], "Windows")
        self.assertEqual(win["download_url"], "https://ollama.com/download/windows")
        self.assertIn("winget", win["install_command"])

        linux = bs._get_ollama_install_info("Linux")
        self.assertEqual(linux["platform"], "linux")
        self.assertEqual(linux["platform_label"], "Linux")
        self.assertEqual(linux["download_url"], "https://ollama.com/download/linux")
        self.assertIn("https://ollama.com/install.sh", linux["install_command"])

        mac = bs._get_ollama_install_info("Darwin")
        self.assertEqual(mac["platform"], "macos")
        self.assertEqual(mac["platform_label"], "macOS")
        self.assertEqual(mac["download_url"], "https://ollama.com/download/mac")
        self.assertIn("brew install ollama", mac["install_command"])

    def test_preflight_ready_with_zero_key_cloud_on_linux_without_ollama(self):
        with (
            mock.patch.object(bs.platform, "system", return_value="Linux"),
            mock.patch.object(bs, "is_ollama_running", return_value=False),
            mock.patch.object(bs, "_trigger_ollama_background_boot"),
            mock.patch.object(bs.shutil, "which", return_value=None),
            mock.patch.object(
                bs, "get_all_installed_local_models", return_value=([], False)
            ),
            mock.patch.object(bs, "load_recommended_catalog", return_value=[]),
            mock.patch.object(
                bs,
                "detect_system_hardware",
                return_value={"cpu": "x86_64", "ram_total_gb": 16},
            ),
            mock.patch.object(bs, "get_configured_models", return_value=[]),
            mock.patch.object(bs, "is_internet_enabled", return_value=True),
        ):
            data = bs.get_system_preflight()

        self.assertTrue(data["success"])
        self.assertTrue(data["ready"])
        self.assertFalse(data["local_ready"])
        self.assertEqual(data["os"]["system"], "linux")
        self.assertEqual(
            data["ollama"]["download_url"], "https://ollama.com/download/linux"
        )
        self.assertIn("install.sh", data["ollama"]["install_command"])

        cloud = data["cloud"]
        self.assertTrue(cloud["internet_enabled"])
        self.assertTrue(cloud["has_cloud_chat"])
        provider_ids = [p["id"] for p in cloud["zero_key_providers"]]
        for expected in ("kilo", "llm7", "ovh", "aihorde", "pollinations"):
            self.assertIn(expected, provider_ids)
        self.assertEqual(cloud["default_zero_key"]["id"], "kilo")

    def test_preflight_negative_control_offline_airgap_blocks_cloud_ready(self):
        with (
            mock.patch.object(bs.platform, "system", return_value="Linux"),
            mock.patch.object(bs, "is_ollama_running", return_value=False),
            mock.patch.object(bs, "_trigger_ollama_background_boot"),
            mock.patch.object(bs.shutil, "which", return_value=None),
            mock.patch.object(
                bs, "get_all_installed_local_models", return_value=([], False)
            ),
            mock.patch.object(bs, "load_recommended_catalog", return_value=[]),
            mock.patch.object(
                bs,
                "detect_system_hardware",
                return_value={"cpu": "x86_64", "ram_total_gb": 16},
            ),
            mock.patch.object(bs, "get_configured_models", return_value=[]),
            mock.patch.object(bs, "is_internet_enabled", return_value=False),
        ):
            data = bs.get_system_preflight()

        self.assertTrue(data["success"])
        self.assertFalse(data["ready"])
        self.assertFalse(data["local_ready"])
        self.assertFalse(data["cloud"]["internet_enabled"])
        self.assertFalse(data["cloud"]["has_cloud_chat"])

    def test_preflight_negative_control_strips_api_key_from_configured_models(self):
        fake_secret = "".join(["test_", "secret_", "token_12345"])
        configured = [
            {
                "model_name": "gemini-2.0-flash",
                "provider": "gemini",
                "provider_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
                "model_type": "chat",
                "api_key": fake_secret,
            }
        ]
        with (
            mock.patch.object(bs.platform, "system", return_value="Windows"),
            mock.patch.object(bs, "is_ollama_running", return_value=False),
            mock.patch.object(bs, "_trigger_ollama_background_boot"),
            mock.patch.object(bs.shutil, "which", return_value=None),
            mock.patch.object(
                bs, "get_all_installed_local_models", return_value=([], False)
            ),
            mock.patch.object(bs, "load_recommended_catalog", return_value=[]),
            mock.patch.object(
                bs,
                "detect_system_hardware",
                return_value={"cpu": "x86_64", "ram_total_gb": 16},
            ),
            mock.patch.object(bs, "get_configured_models", return_value=configured),
            mock.patch.object(bs, "is_internet_enabled", return_value=True),
        ):
            data = bs.get_system_preflight()

        self.assertEqual(data["cloud"]["configured_count"], 1)
        exported = data["cloud"]["configured_models"][0]
        self.assertNotIn("api_key", exported)
        self.assertNotIn(fake_secret, str(data))

    def test_ui_startup_defers_catalogs_and_includes_inline_banner(self):
        app_js = (DESKTOP_DIR / "ui" / "app.js").read_text(encoding="utf-8")
        index_html = (DESKTOP_DIR / "ui" / "index.html").read_text(encoding="utf-8")

        dom_start = app_js.index('document.addEventListener("DOMContentLoaded"')
        dom_end = app_js.index("setupWindowLifecycleCoordinator();", dom_start)
        startup_block = app_js[dom_start:dom_end]
        reveal_idx = startup_block.index('invokeTauri("app_window_ready")')
        defer_idx = startup_block.index("hydrateDeferredStartupCatalogs")
        self.assertGreater(
            defer_idx,
            reveal_idx,
            "hydrateDeferredStartupCatalogs must run after app_window_ready",
        )
        self.assertNotIn("showPreflightModal(", startup_block)

        helper_start = app_js.index("function hydrateDeferredStartupCatalogs()")
        helper_end = app_js.index("\n}", helper_start)
        helper_block = app_js[helper_start:helper_end]
        for deferred_fn in (
            "loadProjects()",
            "loadSkills()",
            "loadAgencyCatalog()",
            "loadMcpServers()",
        ):
            self.assertNotIn(
                deferred_fn,
                startup_block[:reveal_idx],
                f"{deferred_fn} must not block app_window_ready",
            )
            self.assertIn(
                deferred_fn,
                helper_block,
                f"{deferred_fn} must be deferred in hydrateDeferredStartupCatalogs",
            )
        for required_id in (
            'id="zero-key-setup-banner"',
            'id="btn-banner-setup-local"',
            'id="btn-banner-switch-provider"',
            'id="btn-banner-dismiss"',
            'id="btn-open-preflight-modal"',
        ):
            self.assertIn(required_id, index_html)


if __name__ == "__main__":
    unittest.main()
