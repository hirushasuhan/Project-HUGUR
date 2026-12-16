"""Regression tests for unified inline model fit selector, Model Manager, and memory optimizer."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"
STYLE_CSS = REPO_ROOT / "desktop" / "ui" / "style.css"


def _extract_section(html: str, section_id: str) -> str:
    match = re.search(
        rf'<section\s+id="{re.escape(section_id)}"[^>]*>(.*?)</section>',
        html,
        flags=re.DOTALL,
    )
    if not match:
        raise AssertionError(f"Section #{section_id} not found in index.html")
    return match.group(1)


class TestUnifiedHardwareFitUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")
        cls.models_section = _extract_section(cls.html, "view-models")
        cls.settings_section = _extract_section(cls.html, "view-settings")

    def test_kv_profile_and_tier_moved_to_model_manager(self) -> None:
        for elem_id in (
            "setting-hw-profile",
            "hw-compute-tier-badge",
            "hw-inline-advisory",
        ):
            self.assertIn(
                f'id="{elem_id}"',
                self.models_section,
                f"#{elem_id} must be inside #view-models",
            )
            self.assertNotIn(
                f'id="{elem_id}"',
                self.settings_section,
                f"#{elem_id} must not remain in #view-settings",
            )

    def test_settings_removes_duplicate_reclaim_and_inline_matrix(self) -> None:
        self.assertNotIn('id="btn-reclaim-hw-mem"', self.html)
        self.assertNotIn('id="hw-fit-matrix-list"', self.html)
        # Concise read-only summary & links remain in Settings
        self.assertIn('id="settings-hw-summary-bar"', self.settings_section)
        self.assertIn('id="btn-settings-open-models"', self.settings_section)
        self.assertIn('id="btn-settings-optimize-mem"', self.settings_section)
        # Power-user Deep Hardware Inspector trigger preserved
        self.assertIn('id="btn-open-hw-inspector"', self.settings_section)

    def test_no_legacy_reclaim_idle_memory_call_in_app_js(self) -> None:
        self.assertNotIn("reclaim_idle_memory", self.js)
        self.assertNotIn("btn-reclaim-hw-mem", self.js)

    def test_shared_memory_optimizer_controller_wired(self) -> None:
        self.assertIn("async function executeMemoryOptimization", self.js)
        self.assertIn("/api/system/optimize_memory", self.js)
        # Shared controller refreshes both header pill and hardware fit cache
        fn_match = re.search(
            r"async function executeMemoryOptimization\b.*?\n\}",
            self.js,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(fn_match)
        fn_body = fn_match.group(0)
        self.assertIn("refreshMemoryOptimizerPill", fn_body)
        self.assertIn("refreshHardwareFitCache", fn_body)

        # Header pill, Models button, Settings button all route through openMemoryOptimizerModal
        self.assertIn('getElementById("header-memory-pill")', self.js)
        self.assertIn('getElementById("btn-models-optimize-ram")', self.js)
        self.assertIn('getElementById("btn-settings-optimize-mem")', self.js)
        self.assertIn('querySelector("#cmd-footer-optimize-btn")', self.js)

    def test_plain_user_facing_fit_labels_mapped(self) -> None:
        self.assertIn("function formatFitModeInfo", self.js)
        for label in ("GPU Full", "Hybrid Split", "Low Headroom"):
            self.assertIn(label, self.js)

    def test_dropdown_footer_and_nonblocking_refresh(self) -> None:
        self.assertIn('id="cmd-hw-footer"', self.js)
        self.assertIn('id="cmd-footer-optimize-btn"', self.js)
        self.assertIn('id="cmd-footer-models-btn"', self.js)
        self.assertIn("refreshHardwareFitCache({ force: false })", self.js)

    def test_profile_change_updates_fit_cache_and_dropdown(self) -> None:
        self.assertIn("/api/hardware/tune_profile", self.js)
        self.assertIn("/api/hardware/deep_status", self.js)
        self.assertIn("/api/hardware/model_fit_matrix", self.js)
        self.assertIn("renderInstalledModels(availableModels)", self.js)
        self.assertIn("populateModelSelectors(availableModels)", self.js)


if __name__ == "__main__":
    unittest.main()
