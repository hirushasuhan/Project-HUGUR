"""Unit tests for Preflight check and Ollama readiness."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop.bridge_server import (
    ensure_ollama_server,
    get_system_preflight,
    select_recommended_first_model,
)


class TestPreflightAndReadiness(unittest.TestCase):
    @patch("urllib.request.build_opener")
    def test_ensure_ollama_server_online(self, mock_build_opener):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_build_opener.return_value.open.return_value.__enter__.return_value = mock_resp

        self.assertTrue(ensure_ollama_server())

    @patch("desktop.bridge_server.ensure_ollama_server")
    def test_get_system_preflight_format(self, mock_ensure):
        mock_ensure.return_value = True
        data = get_system_preflight()
        self.assertTrue(data.get("success"))
        self.assertIn("ollama", data)
        self.assertIn("python", data)
        self.assertIn("models", data)
        self.assertIn("hardware", data)
        self.assertIn("recommended_first_model", data)
        self.assertIn("zero_key_cloud", data)
        self.assertTrue(data["ollama"]["running"])

        rec = data["recommended_first_model"]
        self.assertIn(rec.get("fit_tier"), ("full", "partial", "cpu"))
        self.assertTrue(rec.get("tag"))
        self.assertTrue(rec.get("fit_reason"))

        cloud = data["zero_key_cloud"]
        self.assertTrue(cloud.get("provider"))
        self.assertTrue(cloud.get("model_name"))
        self.assertIn("leave device", cloud.get("privacy_note", "").lower())

    def test_hardware_fit_high_vram_recommends_7b_full_gpu(self):
        hw = {
            "os": "Windows-11",
            "cpu": "Ryzen 7",
            "cores": 8,
            "gpus": ["NVIDIA RTX 4060 (8.0 GB VRAM)"],
            "vram_total_mb": 8192.0,
            "vram_total_gb": 8.0,
            "ram_total_gb": 16.0,
            "ram_avail_gb": 12.0,
        }
        storage = {"drive": "C:", "free_gb": 48.0}
        rec = select_recommended_first_model(hw, storage=storage)
        self.assertEqual(rec["tag"], "qwen2.5-coder:7b")
        self.assertEqual(rec["fit_tier"], "full")
        self.assertIn("Full GPU Fit", rec["fit_reason"])

    def test_hardware_fit_mid_vram_prefers_full_fit_compact_model(self):
        hw = {
            "os": "Windows-11",
            "cpu": "Intel i5",
            "cores": 6,
            "gpus": ["NVIDIA GTX 1650 (4.0 GB VRAM)"],
            "vram_total_mb": 4096.0,
            "vram_total_gb": 4.0,
            "ram_total_gb": 16.0,
            "ram_avail_gb": 10.0,
        }
        storage = {"drive": "C:", "free_gb": 40.0}
        rec = select_recommended_first_model(hw, storage=storage)
        self.assertEqual(rec["tag"], "llama3.2:3b")
        self.assertEqual(rec["fit_tier"], "full")

    def test_hardware_fit_cpu_only_low_ram_selects_compact_model(self):
        hw = {
            "os": "Linux",
            "cpu": "Intel i3",
            "cores": 4,
            "gpus": ["Integrated Graphics"],
            "vram_total_mb": 0.0,
            "vram_total_gb": 0.0,
            "ram_total_gb": 8.0,
            "ram_avail_gb": 4.5,
        }
        storage = {"drive": "/", "free_gb": 30.0}
        rec = select_recommended_first_model(hw, storage=storage)
        self.assertIn(rec["tag"], ("llama3.2:1b", "qwen2.5-coder:1.5b"))
        self.assertEqual(rec["fit_tier"], "cpu")

    def test_hardware_fit_missing_telemetry_falls_back_safely(self):
        rec = select_recommended_first_model({}, storage={})
        self.assertIn(rec["tag"], ("llama3.2:3b", "llama3.2:1b"))
        self.assertEqual(rec["fit_tier"], "cpu")
        self.assertIn("unavailable", rec["fit_reason"].lower())

        rec_tight_disk = select_recommended_first_model(None, storage={"free_gb": 4.0})
        self.assertEqual(rec_tight_disk["tag"], "llama3.2:1b")
        self.assertEqual(rec_tight_disk["fit_tier"], "cpu")

    def test_ui_starter_cards_and_inline_setup_controls_present(self):
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        self.assertEqual(index_html.count('class="starter-prompt-card"'), 4)
        self.assertIn("btn-open-preflight-diagnostics", index_html)
        self.assertIn("function renderInlineSetupCard(", app_js)
        self.assertIn("function activateZeroKeyCloudSetup(", app_js)
        self.assertIn("btn-inline-download-rec", app_js)
        self.assertIn("startModelDownload({", app_js)
        self.assertIn("/api/cloud/save_model", app_js)
        self.assertIn("buildStarterCardsHtml()", app_js)


if __name__ == "__main__":
    unittest.main()
