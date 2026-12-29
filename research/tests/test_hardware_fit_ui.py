"""Regression tests for unified inline model fit selector, Model Manager, and memory optimizer."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_DIR = REPO_ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import hardware_deep_probe  # noqa: E402
import model_resource_manager  # noqa: E402

INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
APP_JS = get_combined_ui_js_path()
STYLE_CSS = REPO_ROOT / "desktop" / "ui" / "style.css"

RAW_BACKEND_FIT_ENUMS = {
    "GPU_FULL",
    "HYBRID_GPU_RAM_OFFLOAD",
    "CPU_RAM_ONLY",
    "LOW_HEADROOM_WARN",
    "INVALID_GGUF",
}


def _extract_js_block(js: str, start_marker: str, end_marker: str) -> str:
    start = js.index(start_marker)
    end = js.index(end_marker, start)
    return js[start:end]


def _eval_app_js_fit_helpers(js: str, payload: dict) -> dict:
    """Execute the real fit-formatting helpers from desktop/ui/app.js in Node."""
    node_bin = shutil.which("node")
    if not node_bin:
        raise AssertionError(
            "Node.js is required to execute JS fit-label behavioral tests"
        )
    helpers_src = (
        _extract_js_block(
            js,
            "const hwFitCache = {",
            "function renderHardwareReadinessSummary()",
        )
        + "\n"
        + _extract_js_block(
            js,
            "function formatFitModeInfo(",
            "function formatPopoverCtxTokens(",
        )
    )
    script = f"""
const vm = require("vm");
const payload = JSON.parse(process.argv[1]);
const sandbox = {{
  document: {{ getElementById: () => null }},
}};
vm.createContext(sandbox);
vm.runInContext({json.dumps(helpers_src)} + "\\nglobalThis.__hwFitCache = hwFitCache;", sandbox);

const results = {{
  fitModes: {{}},
  ctxTokens: {{}},
  tiers: {{}},
  profiles: {{}},
  memorySummaries: {{}},
}};

for (const mode of payload.fitModes || []) {{
  results.fitModes[String(mode)] = sandbox.formatFitModeInfo(mode);
}}
for (const ctx of payload.ctxTokens || []) {{
  results.ctxTokens[String(ctx)] = sandbox.formatCtxTokens(ctx);
}}
for (const tier of payload.tiers || []) {{
  results.tiers[String(tier)] = sandbox.formatComputeTierLabel(tier);
}}
for (const prof of payload.profiles || []) {{
  results.profiles[String(prof)] = sandbox.formatHwProfileLabel(prof);
}}
for (const [name, state] of Object.entries(payload.memoryStates || {{}})) {{
  sandbox.__hwFitCache.memoryStatus = state.memoryStatus || null;
  sandbox.__hwFitCache.deepHardware = state.deepHardware || null;
  results.memorySummaries[name] = sandbox.formatLiveMemorySummary();
}}

process.stdout.write(JSON.stringify(results));
"""
    proc = subprocess.run(
        [node_bin, "-e", script, json.dumps(payload)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node helper evaluation failed (rc={proc.returncode}): {proc.stderr}"
        )
    return json.loads(proc.stdout)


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
        cls.js = read_desktop_ui_js()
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
        for label in (
            "GPU Full",
            "Hybrid Split",
            "CPU Only",
            "Low Headroom",
            "Invalid GGUF",
        ):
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

    def test_model_manager_and_selector_two_way_sync(self) -> None:
        self.assertIn("function syncActiveModelAcrossViews(modelName)", self.js)
        fn_match = re.search(
            r"function syncActiveModelAcrossViews\(modelName\)\s*\{.*?\n\}",
            self.js,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(fn_match)
        fn_body = fn_match.group(0)
        self.assertIn("m.is_active = isSameModelTag(m.name, modelName)", fn_body)
        self.assertIn("renderInstalledModels(availableModels)", fn_body)
        self.assertIn("populateModelSelectors(availableModels || [])", fn_body)
        # Both header selector change handler and Model Manager switchModel call the sync helper
        self.assertIn("syncActiveModelAcrossViews(selected)", self.js)
        self.assertIn("syncActiveModelAcrossViews(modelName)", self.js)

    def test_fit_labels_match_real_preflight_and_negative_controls(self) -> None:
        """Verify real model_resource_manager fit modes plus low-RAM/unknown-GPU/invalid-GGUF controls."""
        # 1. High-VRAM GPU -> GPU_FULL
        high_vram_snap = {
            "cpu": {"physical_cores": 8},
            "memory": {
                "total_phys_mb": 32768.0,
                "avail_phys_mb": 24576.0,
                "commit_total_mb": 8192.0,
                "commit_limit_mb": 32768.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test RTX 16GB",
                        "vram_total_mb": 16384.0,
                        "vram_free_mb": 14336.0,
                    }
                ]
            },
        }
        # 2. Mid-VRAM GPU -> HYBRID_GPU_RAM_OFFLOAD
        mid_vram_snap = {
            "cpu": {"physical_cores": 8},
            "memory": {
                "total_phys_mb": 32768.0,
                "avail_phys_mb": 24576.0,
                "commit_total_mb": 8192.0,
                "commit_limit_mb": 32768.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 4GB",
                        "vram_total_mb": 6144.0,
                        "vram_free_mb": 4096.0,
                    }
                ]
            },
        }
        # 3. Negative control: Unknown GPU / 0 VRAM with healthy RAM -> CPU_RAM_ONLY
        unknown_gpu_snap = {
            "cpu": {"physical_cores": 4},
            "memory": {
                "total_phys_mb": 24576.0,
                "avail_phys_mb": 18432.0,
                "commit_total_mb": 6144.0,
                "commit_limit_mb": 24576.0,
            },
            "gpu": {"gpus": [], "primary_gpu": "Unknown"},
        }
        # 4. Negative control: Low RAM + Unknown GPU -> LOW_HEADROOM_WARN
        low_ram_unknown_gpu_snap = {
            "cpu": {"physical_cores": 4},
            "memory": {
                "total_phys_mb": 4096.0,
                "avail_phys_mb": 1536.0,
                "commit_total_mb": 2560.0,
                "commit_limit_mb": 4096.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Unknown GPU",
                        "vram_total_mb": 0.0,
                        "vram_free_mb": 0.0,
                    }
                ]
            },
        }

        gpu_full_row = model_resource_manager.build_model_fit_matrix(
            [{"name": "qwen2.5-coder:7b", "size_gb": 4.7}],
            hw_snapshot=high_vram_snap,
            profile="auto_balanced",
        )[0]
        hybrid_row = model_resource_manager.build_model_fit_matrix(
            [{"name": "qwen2.5-coder:14b", "size_gb": 9.0}],
            hw_snapshot=mid_vram_snap,
            profile="auto_balanced",
        )[0]
        cpu_only_row = model_resource_manager.build_model_fit_matrix(
            [{"name": "qwen2.5-coder:7b", "size_gb": 4.7}],
            hw_snapshot=unknown_gpu_snap,
            profile="auto_balanced",
        )[0]
        low_ram_row = model_resource_manager.build_model_fit_matrix(
            [{"name": "qwen2.5-coder:7b", "size_gb": 4.7}],
            hw_snapshot=low_ram_unknown_gpu_snap,
            profile="auto_balanced",
        )[0]

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_gguf = Path(tmpdir) / "corrupt.gguf"
            bad_gguf.write_bytes(b"NOT_A_VALID_GGUF")
            invalid_gguf_row = model_resource_manager.solve_optimal_runtime_profile(
                "corrupt.gguf",
                4.0,
                hw_snapshot=high_vram_snap,
                gguf_path=bad_gguf,
                profile="auto_balanced",
            )

        self.assertEqual(gpu_full_row["fit_mode"], "GPU_FULL")
        self.assertEqual(hybrid_row["fit_mode"], "HYBRID_GPU_RAM_OFFLOAD")
        self.assertEqual(cpu_only_row["fit_mode"], "CPU_RAM_ONLY")
        self.assertEqual(cpu_only_row["n_gpu_layers"], 0)
        self.assertEqual(cpu_only_row["vram_source"], "none")
        self.assertEqual(low_ram_row["fit_mode"], "LOW_HEADROOM_WARN")
        self.assertFalse(low_ram_row["allowed"])
        self.assertEqual(invalid_gguf_row["fit_mode"], "INVALID_GGUF")
        self.assertFalse(invalid_gguf_row["allowed"])

        # 5. Real live host preflight snapshot
        live_snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)
        live_matrix = model_resource_manager.build_model_fit_matrix(
            [
                {"name": "qwen2.5-coder:7b", "size_gb": 4.7},
                {"name": "llama3.1:70b", "size_gb": 40.0},
            ],
            hw_snapshot=live_snap,
            profile="auto_balanced",
        )
        self.assertEqual(len(live_matrix), 2)

        all_fit_modes = [
            gpu_full_row["fit_mode"],
            hybrid_row["fit_mode"],
            cpu_only_row["fit_mode"],
            low_ram_row["fit_mode"],
            invalid_gguf_row["fit_mode"],
            *[r["fit_mode"] for r in live_matrix],
            "UNKNOWN_FUTURE_MODE",
            "",
        ]
        all_ctxs = [
            gpu_full_row["recommended_ctx_size"],
            hybrid_row["recommended_ctx_size"],
            cpu_only_row["recommended_ctx_size"],
            low_ram_row["recommended_ctx_size"],
            invalid_gguf_row["recommended_ctx_size"],
            *[r["recommended_ctx_size"] for r in live_matrix],
        ]
        live_tier = (live_snap.get("budget") or {}).get("compute_tier", "BALANCED")

        js_out = _eval_app_js_fit_helpers(
            self.js,
            {
                "fitModes": all_fit_modes,
                "ctxTokens": all_ctxs,
                "tiers": ["COMPRESSED", "BALANCED", "PERFORMANCE", live_tier],
                "profiles": [
                    "auto_balanced",
                    "max_context",
                    "max_speed",
                    "qlora_training_guard",
                ],
                "memoryStates": {
                    "unknown_gpu_empty": {"deepHardware": unknown_gpu_snap},
                    "unknown_gpu_zero_vram": {"deepHardware": low_ram_unknown_gpu_snap},
                    "high_vram": {"deepHardware": high_vram_snap},
                },
            },
        )

        self.assertEqual(
            js_out["fitModes"]["GPU_FULL"],
            {"label": "GPU Full", "cssClass": "fit-gpu fit-gpu-full"},
        )
        self.assertEqual(
            js_out["fitModes"]["HYBRID_GPU_RAM_OFFLOAD"],
            {"label": "Hybrid Split", "cssClass": "fit-hybrid"},
        )
        self.assertEqual(
            js_out["fitModes"]["CPU_RAM_ONLY"],
            {"label": "CPU Only", "cssClass": "fit-hybrid"},
        )
        self.assertEqual(
            js_out["fitModes"]["LOW_HEADROOM_WARN"],
            {"label": "Low Headroom", "cssClass": "fit-warn fit-low-headroom"},
        )
        self.assertEqual(
            js_out["fitModes"]["INVALID_GGUF"],
            {"label": "Invalid GGUF", "cssClass": "fit-warn fit-low-headroom"},
        )
        self.assertEqual(
            js_out["fitModes"]["UNKNOWN_FUTURE_MODE"],
            {"label": "Checking Fit", "cssClass": "fit-hybrid"},
        )

        # Every live preflight row must map to a plain label (never a raw enum)
        for row in live_matrix:
            mapped = js_out["fitModes"][row["fit_mode"]]
            self.assertNotIn(mapped["label"], RAW_BACKEND_FIT_ENUMS)
            self.assertNotEqual(mapped["label"], "Checking Fit")

        # Unknown GPU / 0-VRAM negative controls must report CPU, never VRAM 0.0G
        self.assertEqual(
            js_out["memorySummaries"]["unknown_gpu_empty"],
            "RAM 18.0G · CPU",
        )
        self.assertEqual(
            js_out["memorySummaries"]["unknown_gpu_zero_vram"],
            "RAM 1.5G · CPU",
        )
        self.assertEqual(
            js_out["memorySummaries"]["high_vram"],
            "RAM 24.0G · VRAM 14.0G",
        )


if __name__ == "__main__":
    unittest.main()
