"""Unit and negative-control tests for instant chat reveal, OS-aware preflight, and zero-key cloud fallback."""

import os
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
            mock.patch.object(bs, "ensure_ollama_server", return_value=False),
            mock.patch.object(bs.shutil, "which", return_value=None),
            mock.patch.object(bs, "get_all_installed_local_models", return_value=([], False)),
            mock.patch.object(bs, "load_recommended_catalog", return_value=[]),
            mock.patch.object(bs, "detect_system_hardware", return_value={"cpu": "x86_64", "ram_total_gb": 16}),
            mock.patch.object(bs, "get_configured_models", return_value=[]),
            mock.patch.object(bs, "is_internet_enabled", return_value=True),
        ):
            data = bs.get_system_preflight()

        self.assertTrue(data["success"])
        self.assertTrue(data["ready"])
        self.assertFalse(data["local_ready"])
        self.assertEqual(data["os"]["system"], "linux")
        self.assertEqual(data["ollama"]["download_url"], "https://ollama.com/download/linux")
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
            mock.patch.object(bs, "ensure_ollama_server", return_value=False),
            mock.patch.object(bs.shutil, "which", return_value=None),
            mock.patch.object(bs, "get_all_installed_local_models", return_value=([], False)),
            mock.patch.object(bs, "load_recommended_catalog", return_value=[]),
            mock.patch.object(bs, "detect_system_hardware", return_value={"cpu": "x86_64", "ram_total_gb": 16}),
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
            mock.patch.object(bs, "ensure_ollama_server", return_value=False),
            mock.patch.object(bs.shutil, "which", return_value=None),
            mock.patch.object(bs, "get_all_installed_local_models", return_value=([], False)),
            mock.patch.object(bs, "load_recommended_catalog", return_value=[]),
            mock.patch.object(bs, "detect_system_hardware", return_value={"cpu": "x86_64", "ram_total_gb": 16}),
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

        reveal_idx = app_js.index('invokeTauri("app_window_ready")')
        for deferred_fn in ("loadProjects()", "loadSkills()", "loadAgencyCatalog()", "loadMcpServers()"):
            # Must be invoked after app_window_ready inside DOMContentLoaded
            startup_block = app_js[app_js.index("DOMContentLoaded") : app_js.index("setInterval(checkServerHealth")]
            self.assertIn(deferred_fn, startup_block)
            self.assertGreater(
                startup_block.index(deferred_fn),
                startup_block.index('invokeTauri("app_window_ready")'),
                f"{deferred_fn} must be deferred after app_window_ready",
            )
            self.assertNotIn("showPreflightModal(", startup_block)

        self.assertGreater(reveal_idx, 0)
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
