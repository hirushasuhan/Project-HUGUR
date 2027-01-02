"""Unit and regression tests for Preflight check, non-blocking Ollama boot, and startup hydration."""

import ast
import inspect
import json
import re
import shutil
import subprocess
import threading
import time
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
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    ensure_ollama_server,
    get_system_preflight,
    select_recommended_first_model,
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
        self.assertIn("recommended_first_model", data)
        self.assertIn("zero_key_cloud", data)
        self.assertTrue(data["ollama"]["running"])
        mock_running.assert_called_once()
        mock_bg_boot.assert_not_called()

        rec = data["recommended_first_model"]
        self.assertIn(rec.get("fit_tier"), ("full", "partial", "cpu"))
        self.assertTrue(rec.get("tag"))
        self.assertTrue(rec.get("fit_reason"))

        cloud = data["zero_key_cloud"]
        self.assertTrue(cloud.get("provider"))
        self.assertTrue(cloud.get("model_name"))
        self.assertIn("leave device", cloud.get("privacy_note", "").lower())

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
        app_js = read_desktop_ui_js()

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
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        app_js = read_desktop_ui_js()

        self.assertEqual(index_html.count('class="starter-prompt-card"'), 4)
        self.assertIn('id="zero-key-setup-banner"', index_html)
        self.assertIn('id="zero-key-banner-hw-row"', index_html)
        self.assertIn('id="inline-setup-progress"', index_html)
        self.assertIn('id="btn-inline-cancel-dl"', index_html)
        self.assertIn('id="btn-open-preflight-modal"', index_html)
        self.assertNotIn('id="btn-open-preflight-diagnostics"', index_html)
        self.assertNotIn("function renderInlineSetupCard(", app_js)
        self.assertIn("async function activateZeroKeyCloudSetup(", app_js)
        self.assertIn("startModelDownload({", app_js)
        self.assertIn("buildStarterCardsHtml()", app_js)

    def test_negative_control_activate_zero_key_cloud_setup_consent_cancel(self):
        """activateZeroKeyCloudSetup() must route through Online Mode consent; cancelling leaves internet disabled and no cloud model selected."""
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in this environment")

        app_js_path = get_combined_ui_js_path()
        harness = r"""
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[1], 'utf8');

function extractBlock(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  if (s === -1) throw new Error('Missing startMarker: ' + startMarker);
  const e = src.indexOf(endMarker, s);
  if (e === -1) throw new Error('Missing endMarker: ' + endMarker);
  return src.slice(s, e);
}

const consentBlock = extractBlock(
  'let pendingOnlineConsentMode = null;',
  'async function applyFactcheckState(val) {'
);
const zeroKeyBlock = extractBlock(
  'let latestPreflightData = null;',
  'let preflightRequestInFlight = null;'
);

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
  };
}

function makeEl(id, initialClasses = []) {
  const listeners = {};
  return {
    id,
    checked: false,
    disabled: false,
    textContent: '',
    innerHTML: '',
    value: '',
    dataset: {},
    classList: makeClassList(initialClasses),
    attrs: {},
    children: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k]; },
    appendChild(child) { this.children.push(child); return child; },
    contains() { return false; },
    addEventListener(ev, fn) {
      listeners[ev] = listeners[ev] || [];
      listeners[ev].push(fn);
    },
    async click() {
      for (const fn of (listeners.click || [])) {
        await fn({ stopPropagation() {}, preventDefault() {}, target: this });
      }
    },
  };
}

const elements = {
  'online-consent-modal': makeEl('online-consent-modal', ['hidden']),
  'online-consent-title': makeEl('online-consent-title'),
  'online-consent-lead': makeEl('online-consent-lead'),
  'btn-cancel-online-consent-modal': makeEl('btn-cancel-online-consent-modal'),
  'btn-close-online-consent-modal': makeEl('btn-close-online-consent-modal'),
  'btn-confirm-online-consent-modal': makeEl('btn-confirm-online-consent-modal'),
  'zero-key-setup-banner': makeEl('zero-key-setup-banner', ['hidden']),
  'zero-key-banner-title': makeEl('zero-key-banner-title'),
  'zero-key-banner-subtitle': makeEl('zero-key-banner-subtitle'),
  'zero-key-banner-hw-row': makeEl('zero-key-banner-hw-row', ['hidden']),
  'zero-key-banner-hw-text': makeEl('zero-key-banner-hw-text'),
  'zero-key-banner-rec-sep': makeEl('zero-key-banner-rec-sep', ['hidden']),
  'zero-key-banner-rec-model': makeEl('zero-key-banner-rec-model', ['hidden']),
  'zero-key-banner-fit-badge': makeEl('zero-key-banner-fit-badge', ['hidden']),
  'btn-banner-setup-local': makeEl('btn-banner-setup-local'),
  'btn-banner-switch-provider': makeEl('btn-banner-switch-provider'),
  'zero-key-provider-popover': makeEl('zero-key-provider-popover', ['hidden']),
  'btn-banner-dismiss': makeEl('btn-banner-dismiss'),
  'btn-inline-cancel-dl': makeEl('btn-inline-cancel-dl'),
};

const fetchCalls = [];
const startedDownloads = [];
const offlinePf = {
  success: true,
  ready: false,
  local_ready: false,
  hardware: { ram_total_gb: 16, vram_total_gb: 8 },
  ollama: {
    installed: true,
    running: true,
    platform: 'linux',
    platform_label: 'Linux',
    download_url: 'https://ollama.com/download/linux',
    install_command: 'curl -fsSL https://ollama.com/install.sh | sh',
    install_hint: 'Install Ollama for Linux.',
  },
  models: { count: 0, installed: [], storage: { free_gb: 48 } },
  recommended_first_model: {
    tag: 'qwen2.5-coder:7b',
    name: 'qwen2.5-coder:7b',
    size: '4.7 GB',
    desc: 'Hardware-matched coding model',
    fit_tier: 'full',
    fit_label: 'Full GPU Fit',
    fit_reason: 'Full GPU Fit',
  },
  zero_key_cloud: {
    provider: 'pollinations',
    display_name: 'Pollinations.ai',
    model_name: 'openai',
    provider_url: 'https://text.pollinations.ai/openai',
  },
  cloud: {
    internet_enabled: false,
    configured_count: 0,
    configured_models: [],
    zero_key_providers: [{ id: 'kilo', name: 'Kilo Gateway' }, { id: 'pollinations', name: 'Pollinations' }],
    has_cloud_chat: false,
  },
};

const sandbox = {
  API_BASE: 'http://127.0.0.1:8765',
  activeModel: 'auto',
  availableModels: [],
  headerModelSelect: { value: 'auto' },
  toggleInternet: makeEl('toggle-internet'),
  toggleFactcheck: makeEl('toggle-factcheck'),
  navigator: { onLine: true, platform: 'Linux', userAgent: 'Linux' },
  localStorage: { _m: {}, getItem(k) { return this._m[k] || null; }, setItem(k, v) { this._m[k] = String(v); } },
  window: { __configuredCloudModels: [], __cloudProviders: [], addEventListener() {} },
  document: {
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => makeEl(tag),
    addEventListener() {},
  },
  fetch: async (url, opts) => {
    const u = String(url);
    fetchCalls.push({ url: u, method: (opts && opts.method) || 'GET' });
    if (u.includes('/api/system/preflight')) {
      return { ok: true, json: async () => offlinePf };
    }
    return { ok: true, json: async () => ({ success: true }) };
  },
  updateComposerPrivacyBar: () => {},
  applyInternetState: async (val) => {
    fetchCalls.push({ url: '/api/settings/toggle', value: val });
    return Boolean(val);
  },
  applyFactcheckState: async (val) => {
    fetchCalls.push({ url: '/api/settings/toggle', feature: 'factcheck', value: val });
    return Boolean(val);
  },
  startModelDownload: (model) => { startedDownloads.push(model); },
  syncInlineSetupDownloadUI: () => {},
  loadCloudModels: async () => {},
  populateModelSelectors: () => {},
  updateTriggerLabel: () => {},
  updateChatPlaceholderForActiveModel: () => {},
  updateVirtualModelsBarActive: () => {},
  showToast: () => {},
  showPreflightModal: () => {},
  pullModel: () => {},
  _lifecycleHooks: { setOpenOnlineConsentModalFn: (fn) => { sandbox.openOnlineConsentModalFn = fn; } },
  console,
};

vm.createContext(sandbox);
vm.runInContext(
  zeroKeyBlock
  + '\n'
  + consentBlock
  + '\ninitOnlineConsentModal();'
  + '\nsetupZeroKeySetupBanner();'
  + '\nthis.__setLatestPreflightData = (pf) => { latestPreflightData = pf; };',
  sandbox
);

(async () => {
  sandbox.__setLatestPreflightData(offlinePf);
  sandbox.updateZeroKeySetupBanner();

  const activatedDirect = await sandbox.activateZeroKeyCloudSetup();
  const modalOpenedOnDirect = !elements['online-consent-modal'].classList.contains('hidden');
  const fetchCallsAfterDirect = fetchCalls.slice();

  await elements['btn-cancel-online-consent-modal'].click();
  const modalClosedAfterCancel = elements['online-consent-modal'].classList.contains('hidden');
  const fetchCallsAfterCancel = fetchCalls.slice();

  await elements['btn-banner-setup-local'].click();

  console.log(JSON.stringify({
    activatedDirect,
    modalOpenedOnDirect,
    modalClosedAfterCancel,
    fetchCallsAfterDirect,
    fetchCallsAfterCancel,
    toggleInternetChecked: sandbox.toggleInternet.checked,
    activeModel: sandbox.activeModel,
    bannerHidden: elements['zero-key-setup-banner'].classList.contains('hidden'),
    bannerTitle: elements['zero-key-banner-title'].textContent,
    hwText: elements['zero-key-banner-hw-text'].textContent,
    recModelText: elements['zero-key-banner-rec-model'].textContent,
    fitBadgeText: elements['zero-key-banner-fit-badge'].textContent,
    setupBtnText: elements['btn-banner-setup-local'].textContent,
    startedDownloads,
  }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", harness, str(app_js_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Node consent-cancel harness failed: {proc.stderr or proc.stdout}",
        )
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertFalse(result["activatedDirect"])
        self.assertTrue(result["modalOpenedOnDirect"])
        self.assertTrue(result["modalClosedAfterCancel"])
        self.assertEqual(result["fetchCallsAfterDirect"], [])
        self.assertEqual(result["fetchCallsAfterCancel"], [])
        self.assertFalse(result["toggleInternetChecked"])
        self.assertEqual(result["activeModel"], "auto")
        self.assertFalse(result["bannerHidden"])
        self.assertIn("Offline Mode", result["bannerTitle"])
        self.assertIn("16 GB RAM", result["hwText"])
        self.assertIn("qwen2.5-coder:7b", result["recModelText"])
        self.assertEqual(result["fitBadgeText"], "Full GPU Fit")
        self.assertIn("qwen2.5-coder:7b", result["setupBtnText"])
        self.assertEqual(len(result["startedDownloads"]), 1)
        self.assertEqual(result["startedDownloads"][0]["tag"], "qwen2.5-coder:7b")


if __name__ == "__main__":
    unittest.main()
