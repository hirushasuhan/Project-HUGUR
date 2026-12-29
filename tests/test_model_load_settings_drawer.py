"""Behavioral & negative-control tests for Model Load Settings drawer UX guards and reload feedback."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO_ROOT / "research"
for p in (str(REPO_ROOT), str(RESEARCH_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import desktop.bridge_server as bridge_server  # noqa: E402
import research.model_resource_manager as model_resource_manager  # noqa: E402

INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"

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


if __name__ == "__main__":
    unittest.main()
