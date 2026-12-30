"""Behavioral & negative-control tests for Model Load Settings drawer UX guards and reload feedback."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO_ROOT / "research"

import desktop.bridge_server as bridge_server  # noqa: E402
import research.model_resource_manager as model_resource_manager  # noqa: E402

INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"
LAYOUT_CSS = REPO_ROOT / "desktop" / "ui" / "styles" / "layout.css"
TOKENS_CSS = REPO_ROOT / "desktop" / "ui" / "styles" / "tokens.css"
UI_DIR = REPO_ROOT / "desktop" / "ui"
LOAD_SETTINGS_JS = UI_DIR / "modules" / "models" / "load_settings_drawer.js"
MODEL_HUB_JS = UI_DIR / "modules" / "models" / "model_hub.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def _contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


RAW_FIT_ENUMS = (
    "GPU_FULL",
    "GPU_PARTIAL",
    "HYBRID_GPU_RAM_OFFLOAD",
    "CPU_RAM_ONLY",
    "LOW_HEADROOM_WARN",
    "INVALID_GGUF",
)


def _extract_js_block(js: str, start_marker: str, end_marker: str) -> str:
    start = js.index(start_marker)
    end = js.index(end_marker, start)
    return js[start:end]


def _make_sample_hw(
    vram_free_mb: float = 8192.0,
    vram_total_mb: float = 8192.0,
    ram_free_mb: float = 16384.0,
) -> dict:
    return {
        "cpu": {"physical_cores": 8, "logical_cores": 16},
        "memory": {
            "total_phys_mb": ram_free_mb + 4096.0,
            "avail_phys_mb": ram_free_mb,
            "commit_total_mb": 4096.0,
            "commit_limit_mb": ram_free_mb + 8192.0,
        },
        "gpu": {
            "gpus": [
                {
                    "name": "Test GPU",
                    "vram_total_mb": vram_total_mb,
                    "vram_free_mb": vram_free_mb,
                }
            ]
        },
    }


def _make_sample_arch() -> object:
    return model_resource_manager.resolve_model_arch("qwen2.5-7b.gguf")


class TestModelLoadSettingsBackendReloadReason(unittest.TestCase):
    """Verify POST /api/models/load_config returns reload_reason when preload does not start."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_home = os.environ.get("HOME")
        self._orig_userprofile = os.environ.get("USERPROFILE")
        os.environ["HOME"] = self._tmp.name
        os.environ["USERPROFILE"] = self._tmp.name
        self._cfg_path = Path(self._tmp.name) / ".pai" / "config.json"

    def tearDown(self) -> None:
        if self._orig_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._orig_home
        if self._orig_userprofile is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = self._orig_userprofile
        self._tmp.cleanup()

    def test_post_load_now_non_local_model_returns_reload_reason(self) -> None:
        fake_arch = _make_sample_arch()
        fake_hw = _make_sample_hw()
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(bridge_server, "save_user_config"),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server,
                "_resolve_local_model_runtime",
                return_value=("non_local", None),
            ),
            patch.object(bridge_server, "set_current_model"),
        ):
            status, resp = bridge_server._handle_post_model_load_config(
                {
                    "model": "gpt-4o",
                    "config": {"ctx_size": 8192},
                    "load_now": True,
                }
            )
        self.assertEqual(status, 200, resp)
        self.assertTrue(resp["success"])
        self.assertFalse(resp["reloading"])
        self.assertIn("reload_reason", resp)
        self.assertIn("not loaded locally", resp["reload_reason"].lower())

    def test_post_load_now_preload_declined_local_model_returns_reload_reason(
        self,
    ) -> None:
        fake_arch = _make_sample_arch()
        fake_hw = _make_sample_hw()
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(bridge_server, "save_user_config"),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server,
                "_resolve_local_model_runtime",
                return_value=("llama.cpp", None),
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=False
            ),
            patch.object(bridge_server, "set_current_model"),
        ):
            status, resp = bridge_server._handle_post_model_load_config(
                {
                    "model": "qwen2.5-7b.gguf",
                    "config": {"ctx_size": 8192},
                    "load_now": True,
                }
            )
        self.assertEqual(status, 200, resp)
        self.assertTrue(resp["success"])
        self.assertFalse(resp["reloading"])
        self.assertTrue(resp.get("reload_reason"))

    def test_post_load_now_reloading_true_omits_reload_reason(self) -> None:
        fake_arch = _make_sample_arch()
        fake_hw = _make_sample_hw()
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(bridge_server, "save_user_config"),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=True
            ),
            patch.object(bridge_server, "set_current_model"),
        ):
            status, resp = bridge_server._handle_post_model_load_config(
                {
                    "model": "qwen2.5-7b.gguf",
                    "config": {"ctx_size": 8192},
                    "load_now": True,
                }
            )
        self.assertEqual(status, 200, resp)
        self.assertTrue(resp["success"])
        self.assertTrue(resp["reloading"])
        self.assertNotIn("reload_reason", resp)

    def test_post_save_only_omits_reload_reason(self) -> None:
        fake_arch = _make_sample_arch()
        fake_hw = _make_sample_hw()
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(bridge_server, "save_user_config"),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
        ):
            status, resp = bridge_server._handle_post_model_load_config(
                {
                    "model": "qwen2.5-7b.gguf",
                    "config": {"ctx_size": 8192},
                    "load_now": False,
                }
            )
        self.assertEqual(status, 200, resp)
        self.assertTrue(resp["success"])
        self.assertFalse(resp["reloading"])
        self.assertNotIn("reload_reason", resp)


class TestModelLoadSettingsDrawerMarkup(unittest.TestCase):
    """Verify plain-language markup and required guard elements in desktop/ui/index.html."""

    @classmethod
    def setUpClass(cls) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        m = re.search(
            r'<aside[^>]*id="model-load-settings-drawer"[^>]*>(.*?)</aside>',
            html,
            flags=re.DOTALL,
        )
        if not m:
            raise AssertionError("#model-load-settings-drawer not found in index.html")
        cls.drawer_html = m.group(0)

    def test_static_gpu_full_placeholder_replaced(self) -> None:
        self.assertNotIn("GPU_FULL", self.drawer_html)
        self.assertIn("Checking memory fit...", self.drawer_html)

    def test_kv_cache_plain_language_labels_and_helper(self) -> None:
        for snippet in (
            '<option value="q4_0">Compact memory (q4_0)</option>',
            '<option value="q8_0" selected>Balanced (q8_0)</option>',
            '<option value="f16">Full precision (f16)</option>',
            "Lower precision saves GPU memory",
        ):
            self.assertIn(snippet, self.drawer_html)

    def test_auto_unload_renamed_with_helper(self) -> None:
        self.assertIn("Auto-unload after idle", self.drawer_html)
        self.assertIn("Frees memory after the chosen idle wait time", self.drawer_html)
        self.assertNotIn(">Idle TTL<", self.drawer_html)

    def test_error_preview_and_reload_notice_elements_present(self) -> None:
        for elem_id in (
            "load-settings-error-banner",
            "btn-load-settings-retry",
            "load-settings-preview-error-row",
            "btn-load-settings-preview-retry",
            "load-settings-reload-notice",
            "load-settings-reload-notice-text",
        ):
            self.assertIn(f'id="{elem_id}"', self.drawer_html)

    def test_dialog_accessibility_attributes_and_heading_labelledby(self) -> None:
        open_tag_match = re.match(r"<aside\b[^>]*>", self.drawer_html)
        self.assertIsNotNone(open_tag_match)
        open_tag = open_tag_match.group(0)
        self.assertIn('role="dialog"', open_tag)
        self.assertIn('aria-modal="true"', open_tag)
        self.assertIn('aria-labelledby="model-load-settings-title"', open_tag)
        self.assertIn('aria-hidden="true"', open_tag)
        self.assertRegex(open_tag, r"\binert\b")
        self.assertNotIn("aria-label=", open_tag)
        self.assertIn(
            '<h2 id="model-load-settings-title" class="model-load-drawer-title">Load Settings</h2>',
            self.drawer_html,
        )

    def test_overlay_registration_and_modal_close_wiring_in_source(self) -> None:
        drawer_js = LOAD_SETTINGS_JS.read_text(encoding="utf-8")
        self.assertIn(
            'DisclosureOverlayController.register("model-load-settings-drawer"',
            drawer_js,
        )
        self.assertIn(
            'DisclosureOverlayController.open("model-load-settings-drawer"',
            drawer_js,
        )
        self.assertIn(
            'DisclosureOverlayController.close("model-load-settings-drawer"',
            drawer_js,
        )
        self.assertIn("onDomReady(() => _initModelLoadSettingsDrawer())", drawer_js)
        self.assertIn("if (!managedByDisclosure)", drawer_js)

        hub_js = MODEL_HUB_JS.read_text(encoding="utf-8")
        self.assertIn('case "model-load-settings-drawer":', hub_js)
        self.assertIn("closeModelLoadSettingsDrawer();", hub_js)

    def test_switch_contrast_tokens_meet_wcag_aa_in_dark_and_light_themes(
        self,
    ) -> None:
        layout_css = LAYOUT_CSS.read_text(encoding="utf-8")
        switch_block = re.search(
            r"\.model-load-switch\s*\{([^}]*)\}", layout_css, flags=re.DOTALL
        )
        self.assertIsNotNone(switch_block)
        self.assertIn("border: 1px solid var(--border-control);", switch_block.group(1))
        self.assertNotIn("--border-frost", switch_block.group(1))

        checked_knob_block = re.search(
            r'\.model-load-switch\[aria-checked="true"\]\s+\.model-load-switch-knob\s*\{([^}]*)\}',
            layout_css,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(checked_knob_block)
        self.assertIn("background: var(--btn-success-fg);", checked_knob_block.group(1))
        self.assertNotIn("--text-primary", checked_knob_block.group(1))

        tokens_css = TOKENS_CSS.read_text(encoding="utf-8")
        dark_match = re.search(
            r':root\[data-theme="dark"\]\s*\{(.*?)\n  \}',
            tokens_css,
            flags=re.DOTALL,
        )
        light_match = re.search(
            r':root\[data-theme="light"\]\s*\{(.*?)\n  \}',
            tokens_css,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(dark_match)
        self.assertIsNotNone(light_match)

        for theme_name, block in (
            ("dark", dark_match.group(1)),
            ("light", light_match.group(1)),
        ):
            tokens = dict(re.findall(r"(--[a-z0-9-]+):\s*(#[0-9a-fA-F]{3,6});", block))
            bg_surface = _hex_to_rgb(tokens["--bg-surface"])
            bg_elevated = _hex_to_rgb(tokens["--bg-elevated"])
            border_control = _hex_to_rgb(tokens["--border-control"])
            text_muted = _hex_to_rgb(tokens["--text-muted"])
            accent_green = _hex_to_rgb(tokens["--accent-green"])
            btn_success_fg = _hex_to_rgb(tokens["--btn-success-fg"])

            self.assertGreaterEqual(
                _contrast_ratio(border_control, bg_surface),
                3.0,
                f"{theme_name} unchecked switch border vs drawer surface < 3:1",
            )
            self.assertGreaterEqual(
                _contrast_ratio(border_control, bg_elevated),
                3.0,
                f"{theme_name} unchecked switch border vs track < 3:1",
            )
            self.assertGreaterEqual(
                _contrast_ratio(text_muted, bg_elevated),
                3.0,
                f"{theme_name} unchecked switch knob vs track < 3:1",
            )
            self.assertGreaterEqual(
                _contrast_ratio(accent_green, bg_surface),
                3.0,
                f"{theme_name} checked switch track vs drawer surface < 3:1",
            )
            self.assertGreaterEqual(
                _contrast_ratio(btn_success_fg, accent_green),
                3.0,
                f"{theme_name} checked switch knob vs track < 3:1",
            )


class TestModelLoadSettingsDrawerDynamicBehavior(unittest.TestCase):
    """Execute the real Model Load Settings drawer JS functions inside Node VM."""

    def _run_node_scenario(self, scenario_js: str) -> dict:
        node_bin = shutil.which("node")
        if not node_bin:
            raise AssertionError("Node.js is required for drawer behavioral tests")
        js = read_all_ui_modules_source()
        fit_src = _extract_js_block(
            js,
            "function formatFitModeInfo(",
            "function formatPopoverCtxTokens(",
        )
        drawer_src = _extract_js_block(
            js,
            "const _modelLoadDrawerState = {",
            "// ======================================================================\n// INLINE MULTI-MODEL COMPARE",
        )
        harness = f"""
const vm = require("vm");

function makeClassList(initial = []) {{
  const set = new Set(initial);
  return {{
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {{
      if (force === undefined) {{
        if (set.has(c)) {{ set.delete(c); return false; }}
        set.add(c); return true;
      }}
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    }},
    toArray: () => Array.from(set),
  }};
}}

function makeEl(id, extra = {{}}) {{
  const attrs = Object.assign({{}}, extra.attrs || {{}});
  const listeners = {{}};
  const el = {{
    id,
    value: extra.value !== undefined ? extra.value : "",
    max: extra.max || "",
    disabled: Boolean(extra.disabled),
    textContent: extra.textContent || "",
    className: extra.className || "",
    style: {{}},
    classList: makeClassList(extra.classes || []),
    focused: false,
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return k in attrs ? attrs[k] : null; }},
    addEventListener(ev, fn) {{
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(fn);
    }},
    dispatchEvent(ev, payload = {{}}) {{
      (listeners[ev] || []).forEach((fn) => fn(payload));
    }},
    focus() {{ el.focused = true; }},
  }};
  return el;
}}

const elements = {{
  "model-load-settings-drawer": makeEl("model-load-settings-drawer", {{ classes: ["hidden"], attrs: {{ "aria-hidden": "true" }} }}),
  "load-settings-drawer-body": makeEl("load-settings-drawer-body", {{ attrs: {{ "aria-busy": "false" }} }}),
  "load-settings-model-name": makeEl("load-settings-model-name"),
  "load-settings-mode-badge": makeEl("load-settings-mode-badge"),
  "btn-close-load-settings-drawer": makeEl("btn-close-load-settings-drawer"),
  "load-settings-error-banner": makeEl("load-settings-error-banner", {{ classes: ["hidden"] }}),
  "load-settings-error-text": makeEl("load-settings-error-text"),
  "btn-load-settings-retry": makeEl("btn-load-settings-retry"),
  "load-settings-vram-fit-bar": makeEl("load-settings-vram-fit-bar"),
  "load-settings-fit-vram-text": makeEl("load-settings-fit-vram-text"),
  "load-settings-fit-mode-text": makeEl("load-settings-fit-mode-text"),
  "load-settings-fit-fill": makeEl("load-settings-fit-fill"),
  "load-settings-fit-progress": makeEl("load-settings-fit-progress"),
  "load-settings-fit-subtext": makeEl("load-settings-fit-subtext"),
  "load-settings-preview-error-row": makeEl("load-settings-preview-error-row", {{ classes: ["hidden"] }}),
  "load-settings-preview-error-text": makeEl("load-settings-preview-error-text"),
  "btn-load-settings-preview-retry": makeEl("btn-load-settings-preview-retry"),
  "load-settings-native-ctx": makeEl("load-settings-native-ctx"),
  "load-settings-ctx-slider": makeEl("load-settings-ctx-slider", {{ value: "8192" }}),
  "load-settings-ctx-input": makeEl("load-settings-ctx-input", {{ value: "8192" }}),
  "load-settings-ngl-slider": makeEl("load-settings-ngl-slider", {{ value: "0" }}),
  "load-settings-ngl-readout": makeEl("load-settings-ngl-readout"),
  "load-settings-kv-k": makeEl("load-settings-kv-k", {{ value: "q8_0" }}),
  "load-settings-kv-v": makeEl("load-settings-kv-v", {{ value: "q8_0" }}),
  "load-settings-flash-attn": makeEl("load-settings-flash-attn", {{ attrs: {{ "aria-checked": "true" }} }}),
  "load-settings-kv-offload": makeEl("load-settings-kv-offload", {{ attrs: {{ "aria-checked": "true" }} }}),
  "load-settings-idle-ttl": makeEl("load-settings-idle-ttl", {{ value: "15" }}),
  "load-settings-idle-ttl-custom": makeEl("load-settings-idle-ttl-custom", {{ classes: ["hidden"], value: "45" }}),
  "load-settings-auto-evict": makeEl("load-settings-auto-evict", {{ attrs: {{ "aria-checked": "true" }} }}),
  "load-settings-reload-notice": makeEl("load-settings-reload-notice", {{ classes: ["hidden"] }}),
  "load-settings-reload-notice-text": makeEl("load-settings-reload-notice-text"),
  "btn-load-settings-reset": makeEl("btn-load-settings-reset", {{ textContent: "Reset to Auto" }}),
  "btn-load-settings-save": makeEl("btn-load-settings-save", {{ textContent: "Save" }}),
  "btn-load-settings-save-load": makeEl("btn-load-settings-save-load", {{ textContent: "Save & Load" }}),
}};

const toasts = [];
const fetchCalls = [];
let fetchMock = async () => ({{ ok: false, data: {{ error: "unmocked" }} }});
const docListeners = {{}};

const sandbox = {{
  URLSearchParams,
  setTimeout,
  clearTimeout,
  Promise,
  Number,
  Math,
  String,
  Boolean,
  Array,
  Object,
  JSON,
  encodeURIComponent,
  parseInt,
  availableModels: [],
  currentModel: "",
  document: {{
    activeElement: null,
    getElementById: (id) => elements[id] || null,
    addEventListener: (ev, fn) => {{
      if (!docListeners[ev]) docListeners[ev] = [];
      docListeners[ev].push(fn);
    }},
  }},
  showToast: (msg, type) => {{ toasts.push({{ msg, type }}); }},
  fetchBridgeJson: async (url, opts) => {{
    fetchCalls.push({{ url, opts: opts || null }});
    return await fetchMock(url, opts);
  }},
  refreshHardwareFitCache: async () => {{}},
  loadInstalledModels: async () => {{}},
  __elements: elements,
  __toasts: toasts,
  __fetchCalls: fetchCalls,
  __setFetchMock: (fn) => {{ fetchMock = fn; }},
}};

vm.createContext(sandbox);
vm.runInContext({json.dumps(fit_src + "\n" + drawer_src)}, sandbox);

(async () => {{
  const out = await vm.runInContext(`(async () => {{ {scenario_js} }})()`, sandbox);
  process.stdout.write(JSON.stringify(out));
}})().catch((err) => {{
  process.stderr.write(String(err && err.stack ? err.stack : err));
  process.exit(1);
}});
"""
        proc = subprocess.run(
            [node_bin],
            input=harness,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=15,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"Node drawer VM failed (rc={proc.returncode}): {proc.stderr}"
            )
        return json.loads(proc.stdout)

    def test_all_fit_modes_render_plain_language_without_raw_enums(self) -> None:
        out = self._run_node_scenario(
            """
            const modes = [
              "GPU_FULL",
              "GPU_PARTIAL",
              "HYBRID_GPU_RAM_OFFLOAD",
              "CPU_RAM_ONLY",
              "LOW_HEADROOM_WARN",
              "INVALID_GGUF",
              "UNKNOWN_MODE",
            ];
            const rendered = {};
            for (const mode of modes) {
              _renderLoadSettingsFitBar({
                fit_mode: mode,
                vram_total_mb: 12288,
                vram_used_est_gb: 8.4,
                ram_weights_gb: 1.2,
                effective_ram_mb: 24576,
                kv_cache_gb: 0.75,
                kv_dtype: "q8_0",
                kv_on_gpu: true,
                vram_spillover_risk: false,
              });
              rendered[mode] = {
                text: __elements["load-settings-fit-mode-text"].textContent,
                cls: __elements["load-settings-fit-mode-text"].className,
              };
            }
            return rendered;
            """
        )
        self.assertEqual(out["GPU_FULL"]["text"], "Fits in GPU memory")
        self.assertIn("fit-ok", out["GPU_FULL"]["cls"])
        self.assertEqual(out["GPU_PARTIAL"]["text"], "Split across GPU and RAM")
        self.assertEqual(
            out["HYBRID_GPU_RAM_OFFLOAD"]["text"], "Split across GPU and RAM"
        )
        self.assertEqual(out["CPU_RAM_ONLY"]["text"], "CPU memory only")
        self.assertEqual(out["LOW_HEADROOM_WARN"]["text"], "Low memory headroom")
        self.assertIn("fit-danger", out["LOW_HEADROOM_WARN"]["cls"])
        self.assertEqual(out["INVALID_GGUF"]["text"], "Unreadable model file")
        self.assertIn("fit-danger", out["INVALID_GGUF"]["cls"])
        for mode, info in out.items():
            for raw in RAW_FIT_ENUMS:
                self.assertNotIn(raw, info["text"], f"Raw enum leaked for {mode}")

    def test_cross_model_reset_loading_guards_and_error_retry(self) -> None:
        out = self._run_node_scenario(
            """
            const modelAData = {
              success: true,
              has_custom_override: true,
              effective: {
                native_ctx: 65536,
                total_layers: 64,
                ctx_size: 24576,
                n_gpu_layers: 48,
                kv_cache_k: "f16",
                kv_cache_v: "q4_0",
                flash_attention: false,
                offload_kv_cache_to_gpu: false,
                idle_ttl_minutes: 60,
                auto_evict: false,
              },
              fit: {
                fit_mode: "GPU_FULL",
                vram_total_mb: 16384,
                vram_used_est_gb: 11.2,
                ram_weights_gb: 0.0,
                effective_ram_mb: 32768,
                kv_cache_gb: 1.5,
                kv_dtype: "f16",
                kv_on_gpu: true,
              },
            };
            const modelBData = {
              success: true,
              has_custom_override: false,
              effective: {
                native_ctx: 32768,
                total_layers: 32,
                ctx_size: 8192,
                n_gpu_layers: 32,
                kv_cache_k: "q8_0",
                kv_cache_v: "q8_0",
                flash_attention: true,
                offload_kv_cache_to_gpu: true,
                idle_ttl_minutes: 15,
                auto_evict: true,
              },
              fit: {
                fit_mode: "GPU_FULL",
                vram_total_mb: 16384,
                vram_used_est_gb: 5.5,
                ram_weights_gb: 0.0,
                effective_ram_mb: 32768,
                kv_cache_gb: 0.5,
                kv_dtype: "q8_0",
                kv_on_gpu: true,
              },
            };

            // 1. Open Model A successfully
            __setFetchMock(async () => ({ ok: true, data: modelAData }));
            await openModelLoadSettingsDrawer("model-a.gguf");
            const afterA = {
              ctx: __elements["load-settings-ctx-input"].value,
              ngl: __elements["load-settings-ngl-slider"].value,
              kvK: __elements["load-settings-kv-k"].value,
              flash: __elements["load-settings-flash-attn"].getAttribute("aria-checked"),
              saveDisabled: __elements["btn-load-settings-save"].disabled,
            };

            // 2. Open Model B with a deferred failing fetch; inspect state while loading
            let resolveB;
            __setFetchMock(() => new Promise((r) => { resolveB = r; }));
            const openBPromise = openModelLoadSettingsDrawer("model-b.gguf");
            const whileLoadingB = {
              ctx: __elements["load-settings-ctx-input"].value,
              ngl: __elements["load-settings-ngl-slider"].value,
              kvK: __elements["load-settings-kv-k"].value,
              flash: __elements["load-settings-flash-attn"].getAttribute("aria-checked"),
              resetDisabled: __elements["btn-load-settings-reset"].disabled,
              saveDisabled: __elements["btn-load-settings-save"].disabled,
              saveLoadDisabled: __elements["btn-load-settings-save-load"].disabled,
              vramText: __elements["load-settings-fit-vram-text"].textContent,
              state: __elements["model-load-settings-drawer"].getAttribute("data-load-state"),
            };

            // Fail Model B load
            resolveB({ ok: false, data: { error: "Bridge offline" } });
            await openBPromise;
            const afterErrorB = {
              state: __elements["model-load-settings-drawer"].getAttribute("data-load-state"),
              errorBannerHidden: __elements["load-settings-error-banner"].classList.contains("hidden"),
              errorText: __elements["load-settings-error-text"].textContent,
              resetDisabled: __elements["btn-load-settings-reset"].disabled,
              saveDisabled: __elements["btn-load-settings-save"].disabled,
              saveLoadDisabled: __elements["btn-load-settings-save-load"].disabled,
              ctx: __elements["load-settings-ctx-input"].value,
            };

            // 3. Click Retry and recover cleanly
            __setFetchMock(async () => ({ ok: true, data: modelBData }));
            __elements["btn-load-settings-retry"].dispatchEvent("click");
            await new Promise((r) => setTimeout(r, 20));
            const afterRetryB = {
              state: __elements["model-load-settings-drawer"].getAttribute("data-load-state"),
              errorBannerHidden: __elements["load-settings-error-banner"].classList.contains("hidden"),
              saveDisabled: __elements["btn-load-settings-save"].disabled,
              ctx: __elements["load-settings-ctx-input"].value,
              ngl: __elements["load-settings-ngl-slider"].value,
            };

            return { afterA, whileLoadingB, afterErrorB, afterRetryB };
            """
        )
        # Model A loaded custom values
        self.assertEqual(out["afterA"]["ctx"], "24576")
        self.assertEqual(out["afterA"]["ngl"], "48")
        self.assertEqual(out["afterA"]["kvK"], "f16")
        self.assertEqual(out["afterA"]["flash"], "false")
        self.assertFalse(out["afterA"]["saveDisabled"])

        # While loading Model B, Model A values are cleared and footer buttons disabled
        self.assertNotEqual(out["whileLoadingB"]["ctx"], "24576")
        self.assertNotEqual(out["whileLoadingB"]["ngl"], "48")
        self.assertNotEqual(out["whileLoadingB"]["kvK"], "f16")
        self.assertEqual(out["whileLoadingB"]["state"], "loading")
        self.assertTrue(out["whileLoadingB"]["resetDisabled"])
        self.assertTrue(out["whileLoadingB"]["saveDisabled"])
        self.assertTrue(out["whileLoadingB"]["saveLoadDisabled"])

        # After error on Model B, controls stay disabled and inline error banner is visible
        self.assertEqual(out["afterErrorB"]["state"], "error")
        self.assertFalse(out["afterErrorB"]["errorBannerHidden"])
        self.assertIn("Bridge offline", out["afterErrorB"]["errorText"])
        self.assertTrue(out["afterErrorB"]["resetDisabled"])
        self.assertTrue(out["afterErrorB"]["saveDisabled"])
        self.assertTrue(out["afterErrorB"]["saveLoadDisabled"])
        self.assertNotEqual(out["afterErrorB"]["ctx"], "24576")

        # Clicking Retry recovers to ready
        self.assertEqual(out["afterRetryB"]["state"], "ready")
        self.assertTrue(out["afterRetryB"]["errorBannerHidden"])
        self.assertFalse(out["afterRetryB"]["saveDisabled"])
        self.assertEqual(out["afterRetryB"]["ctx"], "8192")
        self.assertEqual(out["afterRetryB"]["ngl"], "32")

    def test_preview_failure_shows_unavailable_retry_without_blocking_save(
        self,
    ) -> None:
        out = self._run_node_scenario(
            """
            const okResp = {
              ok: true,
              data: {
                success: true,
                has_custom_override: false,
                effective: {
                  native_ctx: 32768,
                  total_layers: 32,
                  ctx_size: 8192,
                  n_gpu_layers: 32,
                  kv_cache_k: "q8_0",
                  kv_cache_v: "q8_0",
                  flash_attention: true,
                  offload_kv_cache_to_gpu: true,
                  idle_ttl_minutes: 15,
                  auto_evict: true,
                },
                fit: {
                  fit_mode: "GPU_FULL",
                  vram_total_mb: 12288,
                  vram_used_est_gb: 7.2,
                  ram_weights_gb: 0.0,
                  effective_ram_mb: 24576,
                  kv_cache_gb: 0.6,
                  kv_dtype: "q8_0",
                  kv_on_gpu: true,
                },
              },
            };
            __setFetchMock(async () => okResp);
            await openModelLoadSettingsDrawer("qwen2.5-7b.gguf");

            // Now fail the live preview
            __setFetchMock(async () => ({ ok: false, data: { error: "Preview timeout" } }));
            _scheduleLoadSettingsFitPreview(true);
            await new Promise((r) => setTimeout(r, 20));
            const afterPreviewFail = {
              vramText: __elements["load-settings-fit-vram-text"].textContent,
              modeText: __elements["load-settings-fit-mode-text"].textContent,
              previewErrHidden: __elements["load-settings-preview-error-row"].classList.contains("hidden"),
              isUnavailable: __elements["load-settings-vram-fit-bar"].classList.contains("is-unavailable"),
              saveDisabled: __elements["btn-load-settings-save"].disabled,
              saveLoadDisabled: __elements["btn-load-settings-save-load"].disabled,
            };

            // Click preview Retry -> recovers fit bar
            __setFetchMock(async () => okResp);
            __elements["btn-load-settings-preview-retry"].dispatchEvent("click");
            await new Promise((r) => setTimeout(r, 20));
            const afterPreviewRetry = {
              vramText: __elements["load-settings-fit-vram-text"].textContent,
              modeText: __elements["load-settings-fit-mode-text"].textContent,
              previewErrHidden: __elements["load-settings-preview-error-row"].classList.contains("hidden"),
              isUnavailable: __elements["load-settings-vram-fit-bar"].classList.contains("is-unavailable"),
            };

            return { afterPreviewFail, afterPreviewRetry };
            """
        )
        self.assertEqual(
            out["afterPreviewFail"]["vramText"], "Memory preview unavailable"
        )
        self.assertFalse(out["afterPreviewFail"]["previewErrHidden"])
        self.assertTrue(out["afterPreviewFail"]["isUnavailable"])
        # Must NOT block saving valid settings when only preview fails
        self.assertFalse(out["afterPreviewFail"]["saveDisabled"])
        self.assertFalse(out["afterPreviewFail"]["saveLoadDisabled"])

        # After retry, fit bar recovers cleanly
        self.assertIn("7.2 / 12.0 GB VRAM", out["afterPreviewRetry"]["vramText"])
        self.assertEqual(out["afterPreviewRetry"]["modeText"], "Fits in GPU memory")
        self.assertTrue(out["afterPreviewRetry"]["previewErrHidden"])
        self.assertFalse(out["afterPreviewRetry"]["isUnavailable"])

    def test_save_and_load_reloading_false_vs_true_feedback(self) -> None:
        out = self._run_node_scenario(
            """
            const baseData = {
              success: true,
              has_custom_override: true,
              effective: {
                native_ctx: 32768,
                total_layers: 32,
                ctx_size: 16384,
                n_gpu_layers: 32,
                kv_cache_k: "q8_0",
                kv_cache_v: "q8_0",
                flash_attention: true,
                offload_kv_cache_to_gpu: true,
                idle_ttl_minutes: 15,
                auto_evict: true,
              },
              fit: {
                fit_mode: "GPU_FULL",
                vram_total_mb: 12288,
                vram_used_est_gb: 9.4,
                ram_weights_gb: 0.0,
                effective_ram_mb: 24576,
                kv_cache_gb: 1.12,
                kv_dtype: "q8_0",
                kv_on_gpu: true,
              },
            };

            __setFetchMock(async () => ({ ok: true, data: baseData }));
            await openModelLoadSettingsDrawer("gpt-4o");

            // Save & Load when backend returns reloading: false
            __setFetchMock(async () => ({
              ok: true,
              data: Object.assign({}, baseData, {
                reloading: false,
                reload_reason: "This model is not loaded locally.",
              }),
            }));
            __elements["btn-load-settings-save-load"].dispatchEvent("click");
            await new Promise((r) => setTimeout(r, 20));
            const afterReloadFalse = {
              toast: __toasts[__toasts.length - 1],
              noticeHidden: __elements["load-settings-reload-notice"].classList.contains("hidden"),
              noticeText: __elements["load-settings-reload-notice-text"].textContent,
            };

            // Save & Load when backend returns reloading: true
            __setFetchMock(async () => ({
              ok: true,
              data: Object.assign({}, baseData, { reloading: true }),
            }));
            __elements["btn-load-settings-save-load"].dispatchEvent("click");
            await new Promise((r) => setTimeout(r, 20));
            const afterReloadTrue = {
              toast: __toasts[__toasts.length - 1],
              noticeHidden: __elements["load-settings-reload-notice"].classList.contains("hidden"),
            };

            return { afterReloadFalse, afterReloadTrue };
            """
        )
        # reloading: false -> warning toast (not green success) + visible inline notice
        self.assertEqual(out["afterReloadFalse"]["toast"]["type"], "warning")
        self.assertIn(
            "not loaded locally", out["afterReloadFalse"]["toast"]["msg"].lower()
        )
        self.assertFalse(out["afterReloadFalse"]["noticeHidden"])
        self.assertIn(
            "not loaded locally", out["afterReloadFalse"]["noticeText"].lower()
        )

        # reloading: true -> green success toast + inline notice hidden
        self.assertEqual(out["afterReloadTrue"]["toast"]["type"], "success")
        self.assertIn("reloading", out["afterReloadTrue"]["toast"]["msg"].lower())
        self.assertTrue(out["afterReloadTrue"]["noticeHidden"])


class TestPreloadOomRecoveryBackend(unittest.TestCase):
    """Verify preload error classification, OOM recovery_actions bounds, and reload engine resolution."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_home = os.environ.get("HOME")
        self._orig_userprofile = os.environ.get("USERPROFILE")
        os.environ["HOME"] = self._tmp.name
        os.environ["USERPROFILE"] = self._tmp.name
        bridge_server._clear_preload_error()

    def tearDown(self) -> None:
        bridge_server._clear_preload_error()
        if self._orig_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._orig_home
        if self._orig_userprofile is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = self._orig_userprofile
        self._tmp.cleanup()

    def test_classify_preload_error_categories_and_traceback_stripping(self) -> None:
        code, msg = bridge_server._classify_preload_error(
            "Traceback (most recent call last):\n"
            '  File "/internal/bridge.py", line 99, in run\n'
            "RuntimeError: CUDA error: out of memory",
            runtime="llama.cpp",
        )
        self.assertEqual(code, "oom")
        self.assertIn("VRAM", msg)
        self.assertNotIn("Traceback", msg)
        self.assertNotIn("/internal/bridge.py", msg)

        self.assertEqual(
            bridge_server._classify_preload_error(
                OSError("[Errno 111] Connection refused"), runtime="ollama"
            )[0],
            "runtime_unreachable",
        )
        self.assertEqual(
            bridge_server._classify_preload_error(
                TimeoutError("Request timed out"), runtime="ollama"
            )[0],
            "timeout",
        )
        self.assertEqual(
            bridge_server._classify_preload_error(
                RuntimeError("HTTP 404: model not found"), runtime="ollama"
            )[0],
            "model_not_found",
        )
        self.assertEqual(
            bridge_server._classify_preload_error(
                RuntimeError("Unexpected decoder crash"), runtime="llama.cpp"
            )[0],
            "unknown",
        )

    def test_record_preload_error_oom_emits_bounded_recovery_actions(self) -> None:
        solved_stub = {
            "recommended_ctx_size": 8192,
            "offload_layers_actual": 32,
            "n_gpu_layers": 32,
            "arch": {"num_layers": 32, "native_ctx": 32768},
        }
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 9.0),
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=_make_sample_hw(),
            ),
            patch.object(
                model_resource_manager,
                "solve_optimal_runtime_profile",
                return_value=solved_stub,
            ),
        ):
            entry = bridge_server._record_preload_error(
                "qwen2.5-coder-14b-q4_k_m.gguf",
                "llama.cpp",
                RuntimeError("CUDA out of memory"),
            )

        self.assertEqual(entry["error_code"], "oom")
        self.assertEqual(
            [a["id"] for a in entry["recovery_actions"]],
            ["lower_context", "reduce_gpu_offload", "open_load_settings"],
        )
        self.assertEqual(entry["recovery_actions"][0]["overrides"], {"ctx_size": 4096})
        self.assertEqual(
            entry["recovery_actions"][1]["overrides"], {"n_gpu_layers": 16}
        )
        self.assertIn("4096", entry["recovery_actions"][0]["label"])
        self.assertIn("16", entry["recovery_actions"][1]["label"])

        # Defensive copy check: mutating returned list must not affect stored state
        entry["recovery_actions"][0]["overrides"]["ctx_size"] = 99999
        stored = bridge_server._get_preload_error()
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored["recovery_actions"][0]["overrides"]["ctx_size"], 4096)

    def test_record_preload_error_oom_bounds_and_ollama_omission(self) -> None:
        # 1. ctx_size <= 512 omits lower_context; n_gpu_layers == 0 omits reduce_gpu_offload
        solved_min = {
            "recommended_ctx_size": 512,
            "offload_layers_actual": 0,
            "n_gpu_layers": 0,
            "arch": {"num_layers": 32, "native_ctx": 32768},
        }
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 9.0),
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=_make_sample_hw(),
            ),
            patch.object(
                model_resource_manager,
                "solve_optimal_runtime_profile",
                return_value=solved_min,
            ),
        ):
            entry_min = bridge_server._record_preload_error(
                "qwen2.5-coder-14b-q4_k_m.gguf",
                "llama.cpp",
                RuntimeError("Insufficient memory for KV cache"),
            )
        self.assertEqual(
            [a["id"] for a in entry_min["recovery_actions"]],
            ["open_load_settings"],
        )

        # 2. ctx_size=768 clamps halved value to 512; runtime='ollama' omits reduce_gpu_offload
        solved_ollama = {
            "recommended_ctx_size": 768,
            "offload_layers_actual": 24,
            "n_gpu_layers": 24,
            "arch": {"num_layers": 32, "native_ctx": 32768},
        }
        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=_make_sample_hw(),
            ),
            patch.object(
                model_resource_manager,
                "solve_optimal_runtime_profile",
                return_value=solved_ollama,
            ),
        ):
            entry_ollama = bridge_server._record_preload_error(
                "qwen2.5:14b",
                "ollama",
                RuntimeError("model requires more system memory than is available"),
            )
        self.assertEqual(entry_ollama["error_code"], "oom")
        self.assertEqual(
            [a["id"] for a in entry_ollama["recovery_actions"]],
            ["lower_context", "open_load_settings"],
        )
        self.assertEqual(
            entry_ollama["recovery_actions"][0]["overrides"], {"ctx_size": 512}
        )

    def test_record_preload_error_non_oom_has_empty_recovery_actions(self) -> None:
        entry = bridge_server._record_preload_error(
            "qwen2.5:latest",
            "ollama",
            OSError("[Errno 111] Connection refused"),
        )
        self.assertEqual(entry["error_code"], "runtime_unreachable")
        self.assertEqual(entry["recovery_actions"], [])

    def test_post_load_config_persists_recovery_and_uses_resolved_engine(self) -> None:
        fake_arch = _make_sample_arch()
        fake_hw = _make_sample_hw()
        saved_cfg: dict = {}

        def _capture_save(cfg_d, _path):
            saved_cfg.clear()
            saved_cfg.update(cfg_d)

        with (
            patch.object(bridge_server, "load_user_config", return_value={}),
            patch.object(bridge_server, "save_user_config", side_effect=_capture_save),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server,
                "_resolve_local_model_runtime",
                return_value=("ollama", None),
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=True
            ),
            patch.object(bridge_server, "set_current_model"),
            patch.object(
                bridge_server._runtime_lifecycle_mgr, "begin_load"
            ) as mock_begin_load,
        ):
            status, resp = bridge_server._handle_post_model_load_config(
                {
                    "model": "qwen2.5:14b",
                    "config": {
                        "ctx_size": 4096,
                        "kv_cache_k": "q4_0",
                        "flash_attention": True,
                        "idle_ttl_minutes": 15,
                    },
                    "load_now": True,
                }
            )
        self.assertEqual(status, 200, resp)
        self.assertTrue(resp["reloading"])
        mock_begin_load.assert_called_once()
        self.assertEqual(mock_begin_load.call_args.kwargs.get("engine"), "ollama")
        persisted = saved_cfg["model_load_configs"]["qwen2.5:14b"]
        self.assertEqual(persisted["ctx_size"], 4096)
        self.assertEqual(persisted["kv_cache_k"], "q4_0")
        self.assertTrue(persisted["flash_attention"])
        self.assertEqual(persisted["idle_ttl_minutes"], 15)


class TestPreloadOomRecoveryFrontend(unittest.TestCase):
    """Execute renderUnifiedMemoryPane & applyPreloadRecoveryAction in Node VM."""

    @classmethod
    def setUpClass(cls) -> None:
        from tests._ui_modules import read_all_ui_modules_source

        cls.node_bin = shutil.which("node")
        cls.app_js = read_all_ui_modules_source()

    def _run_memory_pane_scenario(self, scenario_js: str) -> dict:
        if not self.node_bin:
            self.skipTest("node binary not available")
        helper_block = _extract_js_block(
            self.app_js,
            "async function retryPreloadModel(",
            "function formatFitModeInfo(",
        )
        start = self.app_js.index("function renderUnifiedMemoryPane(data) {")
        end = self.app_js.index("\nfunction ", start + 40)
        render_block = self.app_js[start:end]

        runner = (
            """
const vm = require('vm');

class FakeClassList {
  constructor(owner) { this._owner = owner; this._set = new Set(); }
  add(...cs) { cs.forEach((c) => c && this._set.add(c)); }
  remove(...cs) { cs.forEach((c) => this._set.delete(c)); }
  contains(c) { return this._set.has(c); }
  toggle(c, force) {
    if (force === undefined) {
      if (this._set.has(c)) { this._set.delete(c); return false; }
      this._set.add(c); return true;
    }
    if (force) this._set.add(c); else this._set.delete(c);
    return Boolean(force);
  }
  toArray() { return Array.from(this._set); }
}

class FakeElement {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this.type = '';
    this.disabled = false;
    this.attrs = {};
    this.children = [];
    this.listeners = {};
    this.classList = new FakeClassList(this);
    this._textContent = '';
    this._innerHtmlUsed = false;
  }
  get className() { return this.classList.toArray().join(' '); }
  set className(val) {
    this.classList._set = new Set(String(val || '').split(/\\s+/).filter(Boolean));
  }
  get textContent() { return this._textContent; }
  set textContent(val) {
    this._textContent = String(val === undefined || val === null ? '' : val);
    if (this._textContent === '') {
      this.children = [];
    }
  }
  set innerHTML(_v) { this._innerHtmlUsed = true; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  appendChild(child) { this.children.push(child); return child; }
  addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); }
  dispatchEvent(evName) {
    const ev = { stopPropagation() {}, preventDefault() {} };
    (this.listeners[evName] || []).forEach((fn) => fn(ev));
  }
  querySelectorAll(sel) {
    const out = [];
    const wantTag = sel.toUpperCase();
    const walk = (node) => {
      for (const ch of node.children || []) {
        if (ch.tagName === wantTag) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
}

const elements = {};
for (const id of [
  'popover-mem-ram-val', 'popover-mem-ram-badge',
  'popover-mem-vram-val', 'popover-mem-vram-badge',
  'popover-mem-engines-val', 'popover-mem-apps-wrap',
  'popover-mem-apps-list', 'popover-mem-advisory'
]) {
  elements[id] = new FakeElement('div', id);
}

const fetchCalls = [];
let fetchMock = async () => ({ ok: true, status: 200, data: { success: true } });
const toasts = [];
const drawerOpens = [];
let menuClosedCount = 0;
let pollingTriggered = 0;
let fitCacheRefreshed = 0;

const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  Promise,
  API_BASE: 'http://127.0.0.1:8765',
  activeModel: 'qwen2.5-coder-14b-q4_k_m.gguf',
  _pendingPreloadModel: null,
  _latestMemoryStatus: null,
  _latestFitMatrixList: [],
  _activeHwProfile: 'auto_balanced',
  document: {
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => new FakeElement(tag),
    createElementNS: (_ns, tag) => new FakeElement(tag),
    body: { contains: () => true },
  },
  _formatMemGb: (mb, d = 1) => (Number(mb || 0) / 1024).toFixed(d),
  renderResidentModelsList: () => {},
  syncHardwareProfileSelects: () => {},
  updateModelTriggerStatusBadge: () => {},
  triggerActiveMemoryPolling: () => { pollingTriggered += 1; },
  refreshHardwareFitCache: () => { fitCacheRefreshed += 1; },
  refreshMemoryOptimizerPill: async () => {},
  closeCustomModelMenu: () => { menuClosedCount += 1; },
  openModelLoadSettingsDrawer: (m) => { drawerOpens.push(m); },
  showToast: (msg, type, title) => { toasts.push({ msg, type, title }); },
  fetchBridgeJson: async (path, opts) => {
    fetchCalls.push({ path, opts });
    return await fetchMock(path, opts);
  },
  __elements: elements,
  __fetchCalls: fetchCalls,
  __toasts: toasts,
  __drawerOpens: drawerOpens,
  __getCounters: () => ({ menuClosedCount, pollingTriggered, fitCacheRefreshed }),
  __setFetchMock: (fn) => { fetchMock = fn; },
};

vm.createContext(sandbox);
vm.runInContext(
"""
            + json.dumps(helper_block + "\n" + render_block)
            + """
, sandbox);

(async () => {
  const result = await vm.runInContext(`(async () => {
"""
            + scenario_js
            + """
  })()`, sandbox);
  process.stdout.write(JSON.stringify(result));
})().catch((err) => {
  process.stderr.write(String(err && err.stack ? err.stack : err));
  process.exit(1);
});
"""
        )

        proc = subprocess.run(
            [self.node_bin, "-e", runner],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM scenario failed:\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}",
        )
        return json.loads(proc.stdout)

    def test_oom_renders_recovery_buttons_merges_saved_overrides_and_opens_drawer(
        self,
    ) -> None:
        out = self._run_memory_pane_scenario(
            """
            const oomPayload = {
              avail_ram_mb: 14500,
              total_ram_mb: 32768,
              vram_total_mb: 8192,
              vram_used_mb: 7000,
              vram_free_mb: 1192,
              active_engines: [],
              preload_error: {
                model: "qwen2.5-coder-14b-q4_k_m.gguf",
                runtime: "llama.cpp",
                error_code: "oom",
                message: "Not enough GPU VRAM or system RAM to load this model. <img src=x onerror=alert(1)>",
                recovery_actions: [
                  { id: "lower_context", label: "Retry with Lower Context (4096)", overrides: { ctx_size: 4096 } },
                  { id: "reduce_gpu_offload", label: "Offload Fewer Layers (16)", overrides: { n_gpu_layers: 16 } },
                  { id: "open_load_settings", label: "Open Load Settings" },
                  { id: "malicious_action", label: "Ignore Me", overrides: { ctx_size: 1 } }
                ],
                timestamp: 1700000001.5,
              },
            };
            _latestMemoryStatus = oomPayload;
            renderUnifiedMemoryPane(oomPayload);

            const adv = __elements["popover-mem-advisory"];
            const buttons = adv.querySelectorAll("button");
            const btnSummary = buttons.map((b) => ({
              id: b.id,
              text: b.textContent,
              action: b.getAttribute("data-recovery-action"),
              classes: b.className,
              innerHtmlUsed: b._innerHtmlUsed,
            }));
            const advClasses = adv.className;

            // Click Open Load Settings -> closes popover and opens drawer
            const openBtn = buttons.find((b) => b.getAttribute("data-recovery-action") === "open_load_settings");
            openBtn.dispatchEvent("click");

            // Click Lower Context -> fetches existing saved overrides, preserves kv_cache_k/flash_attention/idle_ttl_minutes, posts load_now: true
            __setFetchMock(async (path, opts) => {
              if (!opts || !opts.method || opts.method === "GET") {
                return {
                  ok: true,
                  status: 200,
                  data: {
                    success: true,
                    saved_override: {
                      ctx_size: 8192,
                      kv_cache_k: "q4_0",
                      flash_attention: true,
                      idle_ttl_minutes: 15,
                    },
                  },
                };
              }
              return { ok: true, status: 200, data: { success: true, reloading: true } };
            });

            const lowerBtn = buttons.find((b) => b.getAttribute("data-recovery-action") === "lower_context");
            lowerBtn.dispatchEvent("click");
            await new Promise((r) => setTimeout(r, 25));

            return {
              advClasses,
              advInnerHtmlUsed: adv._innerHtmlUsed,
              btnSummary,
              drawerOpens: __drawerOpens,
              counters: __getCounters(),
              fetchCalls: __fetchCalls,
              toasts: __toasts,
            };
            """
        )

        self.assertIn("has-recovery-actions", out["advClasses"])
        self.assertFalse(out["advInnerHtmlUsed"])
        self.assertEqual(
            [b["text"] for b in out["btnSummary"]],
            [
                "Retry with Lower Context (4096)",
                "Offload Fewer Layers (16)",
                "Open Load Settings",
                "Retry Load",
            ],
        )
        # Negative control: unknown action ID was filtered out and innerHTML was never used
        self.assertTrue(all(not b["innerHtmlUsed"] for b in out["btnSummary"]))
        self.assertEqual(out["drawerOpens"], ["qwen2.5-coder-14b-q4_k_m.gguf"])
        self.assertEqual(out["counters"]["menuClosedCount"], 1)
        self.assertEqual(out["counters"]["pollingTriggered"], 1)

        # Verify GET + merged POST /api/models/load_config
        self.assertEqual(len(out["fetchCalls"]), 2)
        self.assertIn("/api/models/load_config?model=", out["fetchCalls"][0]["path"])
        post_call = out["fetchCalls"][1]
        self.assertEqual(post_call["path"], "/api/models/load_config")
        post_body = json.loads(post_call["opts"]["body"])
        self.assertTrue(post_body["load_now"])
        self.assertEqual(post_body["model"], "qwen2.5-coder-14b-q4_k_m.gguf")
        self.assertEqual(post_body["config"]["ctx_size"], 4096)
        self.assertEqual(post_body["config"]["kv_cache_k"], "q4_0")
        self.assertTrue(post_body["config"]["flash_attention"])
        self.assertEqual(post_body["config"]["idle_ttl_minutes"], 15)

    def test_non_oom_preload_error_falls_back_to_single_retry_button(self) -> None:
        out = self._run_memory_pane_scenario(
            """
            const nonOomPayload = {
              avail_ram_mb: 14500,
              total_ram_mb: 32768,
              vram_total_mb: 8192,
              vram_used_mb: 1024,
              vram_free_mb: 7168,
              active_engines: [],
              preload_error: {
                model: "qwen2.5:latest",
                runtime: "ollama",
                error_code: "runtime_unreachable",
                message: "Ollama runtime unreachable on localhost.",
                recovery_actions: [],
                timestamp: 1700000002.0,
              },
            };
            renderUnifiedMemoryPane(nonOomPayload);
            const adv = __elements["popover-mem-advisory"];
            const buttons = adv.querySelectorAll("button");
            return {
              advClasses: adv.className,
              buttons: buttons.map((b) => ({ id: b.id, text: b.textContent })),
            };
            """
        )
        self.assertNotIn("has-recovery-actions", out["advClasses"])
        self.assertEqual(
            out["buttons"],
            [{"id": "btn-popover-retry-load", "text": "Retry Load"}],
        )


class _LoadSettingsMockHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "ready": True})
                return
            if path == "/api/models/load_config":
                self._send_json(
                    {
                        "success": True,
                        "model": "qwen2.5-7b.gguf",
                        "has_custom_override": False,
                        "effective": {
                            "native_ctx": 32768,
                            "total_layers": 32,
                            "ctx_size": 8192,
                            "n_gpu_layers": 32,
                            "kv_cache_k": "q8_0",
                            "kv_cache_v": "q8_0",
                            "flash_attention": True,
                            "offload_kv_cache_to_gpu": False,
                            "idle_ttl_minutes": 15,
                            "auto_evict": True,
                        },
                        "fit": {
                            "mode": "GPU_FULL",
                            "vram_required_mb": 4200,
                            "vram_available_mb": 8192,
                            "kv_cache_mb": 512,
                            "ram_required_mb": 0,
                            "ram_available_mb": 16384,
                            "utilization_pct": 51.3,
                        },
                    }
                )
                return
            self._send_json({"success": True, "models": [], "items": [], "data": []})
            return
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


class TestModelLoadSettingsDrawerA11yBrowser(unittest.TestCase):
    """Real Chromium regression tests for #model-load-settings-drawer modal a11y & switch contrast."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            if REQUIRE_BROWSER_TESTS:
                raise AssertionError(
                    "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
                )
            raise unittest.SkipTest("Playwright not installed")
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), _LoadSettingsMockHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "_browser", None):
            cls._browser.close()
        if getattr(cls, "_pw", None):
            cls._pw.stop()
        if getattr(cls, "_server", None):
            cls._server.shutdown()
            cls._server.server_close()

    def _open_page(self):
        context = self._browser.new_context(viewport={"width": 1280, "height": 860})
        page = context.new_page()
        page.route(
            "**/api/runtime/stream*",
            lambda route: route.fulfill(
                status=200,
                content_type="text/event-stream",
                body=": ok\n\n",
            ),
        )
        page.goto(
            f"http://127.0.0.1:{self._port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_function(
            "() => typeof window.DisclosureOverlayController === 'object' "
            "&& window.DisclosureOverlayController.has('model-load-settings-drawer') "
            "&& typeof window.openModelLoadSettingsDrawer === 'function'",
            timeout=10000,
        )
        return context, page

    def test_modal_semantics_focus_trap_escape_shortcuts_and_focus_restoration(
        self,
    ) -> None:
        context, page = self._open_page()
        try:
            initial = page.evaluate(
                """() => {
                  const drawer = document.getElementById("model-load-settings-drawer");
                  const title = document.getElementById("model-load-settings-title");
                  return {
                    registered: window.DisclosureOverlayController.has("model-load-settings-drawer"),
                    hasOpenOverlay: window.DisclosureOverlayController.hasOpenOverlay(),
                    role: drawer.getAttribute("role"),
                    ariaModal: drawer.getAttribute("aria-modal"),
                    ariaLabelledby: drawer.getAttribute("aria-labelledby"),
                    ariaLabel: drawer.getAttribute("aria-label"),
                    ariaHidden: drawer.getAttribute("aria-hidden"),
                    inert: Boolean(drawer.inert || drawer.hasAttribute("inert")),
                    titleText: title ? title.textContent.trim() : "",
                  };
                }"""
            )
            self.assertTrue(initial["registered"])
            self.assertFalse(initial["hasOpenOverlay"])
            self.assertEqual(initial["role"], "dialog")
            self.assertEqual(initial["ariaModal"], "true")
            self.assertEqual(initial["ariaLabelledby"], "model-load-settings-title")
            self.assertIsNone(initial["ariaLabel"])
            self.assertEqual(initial["ariaHidden"], "true")
            self.assertTrue(initial["inert"])
            self.assertEqual(initial["titleText"], "Load Settings")

            # Open drawer from a focused trigger button
            page.evaluate(
                """async () => {
                  const trig = document.getElementById("btn-vram-inspector-toggle");
                  trig.focus();
                  await window.openModelLoadSettingsDrawer("qwen2.5-7b.gguf");
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('model-load-settings-drawer').getAttribute('data-load-state') === 'ready'",
                timeout=5000,
            )

            open_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById("model-load-settings-drawer");
                  const header = document.querySelector("header");
                  const active = document.activeElement;
                  return {
                    isOpen: window.DisclosureOverlayController.isOpen("model-load-settings-drawer"),
                    hasOpenOverlay: window.DisclosureOverlayController.hasOpenOverlay(),
                    hasOpenOverlayForEscape: typeof window.hasOpenOverlayForEscape === "function"
                      ? window.hasOpenOverlayForEscape()
                      : null,
                    shortcutBlocked: typeof window.shouldBlockGlobalShortcutForModal === "function"
                      ? window.shouldBlockGlobalShortcutForModal({ ctrlKey: true, key: "k" })
                      : null,
                    drawerHidden: drawer.classList.contains("hidden"),
                    drawerInert: Boolean(drawer.inert || drawer.hasAttribute("inert")),
                    ariaHidden: drawer.getAttribute("aria-hidden"),
                    activeInsideDrawer: drawer.contains(active),
                    activeId: active ? active.id : "",
                    backgroundInert: header ? Boolean(header.inert || header.hasAttribute("inert") || header.closest("[inert]")) : false,
                  };
                }"""
            )
            self.assertTrue(open_state["isOpen"])
            self.assertTrue(open_state["hasOpenOverlay"])
            self.assertTrue(open_state["hasOpenOverlayForEscape"])
            self.assertTrue(open_state["shortcutBlocked"])
            self.assertFalse(open_state["drawerHidden"])
            self.assertFalse(open_state["drawerInert"])
            self.assertEqual(open_state["ariaHidden"], "false")
            self.assertTrue(open_state["activeInsideDrawer"])
            self.assertEqual(open_state["activeId"], "btn-close-load-settings-drawer")
            self.assertTrue(open_state["backgroundInert"])

            # Tab forward 25 times and Shift+Tab backward 5 times: 0 stops may escape drawer
            escaped_stops = []
            for _ in range(25):
                page.keyboard.press("Tab")
                inside = page.evaluate(
                    "() => document.getElementById('model-load-settings-drawer').contains(document.activeElement)"
                )
                if not inside:
                    escaped_stops.append(
                        page.evaluate(
                            "() => document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : 'null'"
                        )
                    )
            for _ in range(5):
                page.keyboard.press("Shift+Tab")
                inside = page.evaluate(
                    "() => document.getElementById('model-load-settings-drawer').contains(document.activeElement)"
                )
                if not inside:
                    escaped_stops.append(
                        page.evaluate(
                            "() => document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : 'null'"
                        )
                    )
            self.assertEqual(
                escaped_stops,
                [],
                f"Tab focus escaped #model-load-settings-drawer: {escaped_stops}",
            )

            # Escape closes drawer and restores focus to trigger
            page.keyboard.press("Escape")
            closed_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById("model-load-settings-drawer");
                  const header = document.querySelector("header");
                  return {
                    isOpen: window.DisclosureOverlayController.isOpen("model-load-settings-drawer"),
                    hasOpenOverlay: window.DisclosureOverlayController.hasOpenOverlay(),
                    drawerHidden: drawer.classList.contains("hidden"),
                    drawerInert: Boolean(drawer.inert || drawer.hasAttribute("inert")),
                    ariaHidden: drawer.getAttribute("aria-hidden"),
                    activeId: document.activeElement ? document.activeElement.id : "",
                    backgroundInert: header ? Boolean(header.inert || header.hasAttribute("inert") || header.closest("[inert]")) : false,
                  };
                }"""
            )
            self.assertFalse(closed_state["isOpen"])
            self.assertFalse(closed_state["hasOpenOverlay"])
            self.assertTrue(closed_state["drawerHidden"])
            self.assertTrue(closed_state["drawerInert"])
            self.assertEqual(closed_state["ariaHidden"], "true")
            self.assertEqual(closed_state["activeId"], "btn-vram-inspector-toggle")
            self.assertFalse(closed_state["backgroundInert"])

            # Detached trigger fallback: focus must recover to a visible control, not BODY
            page.evaluate(
                """async () => {
                  const tempBtn = document.createElement("button");
                  tempBtn.id = "temp-load-settings-trigger";
                  tempBtn.type = "button";
                  tempBtn.textContent = "Temp";
                  document.body.appendChild(tempBtn);
                  tempBtn.focus();
                  await window.openModelLoadSettingsDrawer("qwen2.5-7b.gguf");
                  tempBtn.remove();
                }"""
            )
            page.wait_for_function(
                "() => !document.getElementById('model-load-settings-drawer').classList.contains('hidden')",
                timeout=5000,
            )
            page.keyboard.press("Escape")
            fallback_active = page.evaluate(
                """() => ({
                  tag: document.activeElement ? document.activeElement.tagName : "",
                  id: document.activeElement ? document.activeElement.id : "",
                })"""
            )
            self.assertNotEqual(fallback_active["tag"], "BODY")
            self.assertTrue(fallback_active["id"])
        finally:
            context.close()

    def test_switch_computed_contrast_exceeds_3_to_1_in_dark_and_light_themes(
        self,
    ) -> None:
        context, page = self._open_page()
        try:
            page.evaluate(
                """async () => {
                  await window.openModelLoadSettingsDrawer("qwen2.5-7b.gguf");
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('model-load-settings-drawer').getAttribute('data-load-state') === 'ready'",
                timeout=5000,
            )

            page.add_style_tag(content="* { transition: none !important; }")
            for theme in ("dark", "light"):
                page.evaluate(
                    "(t) => document.documentElement.setAttribute('data-theme', t)",
                    theme,
                )
                colors = page.evaluate(
                    """() => {
                      const parseRgb = (str) => {
                        const m = String(str).match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                        return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
                      };
                      const drawer = document.getElementById("model-load-settings-drawer");
                      const checkedSw = document.getElementById("load-settings-flash-attn");
                      const uncheckedSw = document.getElementById("load-settings-kv-offload");
                      const checkedKnob = checkedSw.querySelector(".model-load-switch-knob");
                      const uncheckedKnob = uncheckedSw.querySelector(".model-load-switch-knob");
                      return {
                        checkedAttr: checkedSw.getAttribute("aria-checked"),
                        uncheckedAttr: uncheckedSw.getAttribute("aria-checked"),
                        drawerBg: parseRgb(getComputedStyle(drawer).backgroundColor),
                        checkedBg: parseRgb(getComputedStyle(checkedSw).backgroundColor),
                        checkedKnobBg: parseRgb(getComputedStyle(checkedKnob).backgroundColor),
                        uncheckedBg: parseRgb(getComputedStyle(uncheckedSw).backgroundColor),
                        uncheckedBorder: parseRgb(getComputedStyle(uncheckedSw).borderTopColor),
                        uncheckedKnobBg: parseRgb(getComputedStyle(uncheckedKnob).backgroundColor),
                      };
                    }"""
                )
                self.assertEqual(colors["checkedAttr"], "true")
                self.assertEqual(colors["uncheckedAttr"], "false")
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["uncheckedBorder"]), tuple(colors["drawerBg"])
                    ),
                    3.0,
                    f"{theme} unchecked switch border vs drawer bg < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["uncheckedBorder"]), tuple(colors["uncheckedBg"])
                    ),
                    3.0,
                    f"{theme} unchecked switch border vs track < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["uncheckedKnobBg"]), tuple(colors["uncheckedBg"])
                    ),
                    3.0,
                    f"{theme} unchecked switch knob vs track < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["checkedBg"]), tuple(colors["drawerBg"])
                    ),
                    3.0,
                    f"{theme} checked switch track vs drawer bg < 3:1: {colors}",
                )
                self.assertGreaterEqual(
                    _contrast_ratio(
                        tuple(colors["checkedKnobBg"]), tuple(colors["checkedBg"])
                    ),
                    3.0,
                    f"{theme} checked switch knob vs track < 3:1: {colors}",
                )
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
