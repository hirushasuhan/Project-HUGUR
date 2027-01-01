"""Unit and negative-control tests for instant chat reveal, OS-aware preflight, and zero-key cloud fallback."""

import json
import os
import shutil
import socket
import subprocess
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
import urllib.request
from pathlib import Path
from unittest import mock

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from . import _bootstrap  # noqa: E402, F401

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DESKTOP_DIR = REPO_ROOT / "desktop"

from desktop import bridge_server as bs  # noqa: E402
from research import cloud_ai, net_guard  # noqa: E402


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
        app_js = read_desktop_ui_js()
        index_html = (DESKTOP_DIR / "ui" / "index.html").read_text(encoding="utf-8")

        dom_ready_marker = app_js.index("hugur:startup:dom-ready")
        dom_start = app_js.rindex(
            'document.addEventListener("DOMContentLoaded"', 0, dom_ready_marker
        )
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

        helper_marker = (
            "function _hydrateDeferredStartupCatalogs()"
            if "function _hydrateDeferredStartupCatalogs()" in app_js
            else "function hydrateDeferredStartupCatalogs()"
        )
        helper_start = app_js.index(helper_marker)
        helper_end = app_js.index("\n}", helper_start)
        helper_block = app_js[helper_start:helper_end]
        for non_blocking_fn in (
            "loadProjects()",
            "loadSkills()",
            "loadAgencyCatalog()",
            "loadMcpServers()",
        ):
            self.assertNotIn(
                non_blocking_fn,
                startup_block[:reveal_idx],
                f"{non_blocking_fn} must not block app_window_ready",
            )
        self.assertIn(
            "loadProjects()",
            helper_block,
            "loadProjects() must be deferred in hydrateDeferredStartupCatalogs",
        )
        self.assertIn(
            "loadMcpServers()",
            startup_block[reveal_idx:] + helper_block,
            "loadMcpServers() must be deferred until after app_window_ready",
        )
        for required_id in (
            'id="zero-key-setup-banner"',
            'id="btn-banner-setup-local"',
            'id="btn-banner-switch-provider"',
            'id="btn-banner-dismiss"',
            'id="btn-open-preflight-modal"',
        ):
            self.assertIn(required_id, index_html)

    def test_negative_control_offline_no_keys_zero_outbound_calls(self):
        """With internet disabled by default and no API keys, zero outbound calls occur."""
        orig_cfg_dir = os.environ.get("PAI_CONFIG_DIR")
        orig_internet = os.environ.get("PAI_INTERNET_ENABLED")
        orig_factcheck = bs.is_factcheck_enabled()
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                os.environ["PAI_CONFIG_DIR"] = tmpdir
                os.environ.pop("PAI_INTERNET_ENABLED", None)
                internet_on, factcheck_on = bs.init_desktop_privacy_state()
                self.assertFalse(internet_on)
                self.assertFalse(factcheck_on)

                empty_cloud_cfg = {"configured_models": [], "providers": {}}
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
                    mock.patch.object(
                        cloud_ai, "load_cloud_config", return_value=empty_cloud_cfg
                    ),
                    mock.patch.object(
                        urllib.request, "urlopen", side_effect=AssertionError("urlopen")
                    ) as mock_urlopen,
                    mock.patch.object(
                        urllib.request.OpenerDirector,
                        "open",
                        side_effect=AssertionError("opener.open"),
                    ) as mock_opener_open,
                    mock.patch.object(
                        net_guard,
                        "guarded_urlopen",
                        side_effect=AssertionError("guarded_urlopen"),
                    ) as mock_guarded_open,
                    mock.patch.object(
                        socket,
                        "create_connection",
                        side_effect=AssertionError("create_connection"),
                    ) as mock_sock_conn,
                    mock.patch.object(
                        socket,
                        "getaddrinfo",
                        side_effect=AssertionError("getaddrinfo"),
                    ) as mock_dns,
                ):
                    preflight = bs.get_system_preflight()
                    self.assertTrue(preflight["success"])
                    self.assertFalse(preflight["ready"])
                    self.assertFalse(preflight["local_ready"])
                    self.assertFalse(preflight["cloud"]["internet_enabled"])
                    self.assertFalse(preflight["cloud"]["has_cloud_chat"])

                    for model_name in (
                        "auto",
                        "openai",
                        "nvidia/nemotron-3-super-120b-a12b:free",
                        "gpt-oss-20b",
                    ):
                        self.assertFalse(bs._can_route_model_via_cloud(model_name))
                        ok, reply, _, err = bs._call_cloud_chat_with_fallback(
                            model_name, "hello offline world"
                        )
                        self.assertFalse(ok)
                        self.assertEqual(reply, "")
                        self.assertTrue(err)

                    for prov, model_name in (
                        ("pollinations", "openai"),
                        ("kilo", "nvidia/nemotron-3-super-120b-a12b:free"),
                        (None, "auto"),
                    ):
                        ok_q, msg_q = cloud_ai.query_cloud_ai(
                            prompt="hello offline world",
                            model=model_name,
                            provider=prov,
                        )
                        self.assertFalse(ok_q)
                        self.assertTrue(msg_q)

                    self.assertEqual(mock_urlopen.call_count, 0)
                    self.assertEqual(mock_opener_open.call_count, 0)
                    self.assertEqual(mock_guarded_open.call_count, 0)
                    self.assertEqual(mock_sock_conn.call_count, 0)
                    self.assertEqual(mock_dns.call_count, 0)
            finally:
                if orig_cfg_dir is not None:
                    os.environ["PAI_CONFIG_DIR"] = orig_cfg_dir
                else:
                    os.environ.pop("PAI_CONFIG_DIR", None)
                if orig_internet is not None:
                    os.environ["PAI_INTERNET_ENABLED"] = orig_internet
                else:
                    os.environ.pop("PAI_INTERNET_ENABLED", None)
                bs.set_factcheck_enabled(orig_factcheck)

    def test_negative_control_ui_offline_default_and_consent_cancel(self):
        """UI stays offline by default and consent-cancel triggers zero API or cloud calls."""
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
  'btn-composer-privacy-action': makeEl('btn-composer-privacy-action'),
  'zero-key-setup-banner': makeEl('zero-key-setup-banner', ['hidden']),
  'zero-key-banner-title': makeEl('zero-key-banner-title'),
  'zero-key-banner-subtitle': makeEl('zero-key-banner-subtitle'),
  'btn-banner-setup-local': makeEl('btn-banner-setup-local'),
  'btn-banner-switch-provider': makeEl('btn-banner-switch-provider'),
  'zero-key-provider-popover': makeEl('zero-key-provider-popover', ['hidden']),
  'btn-banner-dismiss': makeEl('btn-banner-dismiss'),
};

const fetchCalls = [];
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
    fetchCalls.push({ url: String(url), method: (opts && opts.method) || 'GET' });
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
  loadCloudModels: async () => {},
  populateModelSelectors: () => {},
  updateTriggerLabel: () => {},
  updateChatPlaceholderForActiveModel: () => {},
  updateVirtualModelsBarActive: () => {},
  showToast: () => {},
  showPreflightModal: () => {},
  pullModel: () => {},
  console,
};

vm.createContext(sandbox);
sandbox._lc = sandbox;
sandbox.__set_openOnlineConsentModalFn = (fn) => {
  sandbox.openOnlineConsentModalFn = fn;
};
vm.runInContext(
  zeroKeyBlock
  + '\n'
  + consentBlock
  + '\ninitOnlineConsentModal();'
  + '\nsetupZeroKeySetupBanner();'
  + '\nthis.__ZERO_KEY_CLOUD_PRESETS = ZERO_KEY_CLOUD_PRESETS;'
  + '\nthis.__setLatestPreflightData = (pf) => { latestPreflightData = pf; };',
  sandbox
);

(async () => {
  const offlinePf = {
    success: true,
    ready: false,
    local_ready: false,
    ollama: {
      installed: false,
      running: false,
      platform: 'linux',
      platform_label: 'Linux',
      download_url: 'https://ollama.com/download/linux',
      install_command: 'curl -fsSL https://ollama.com/install.sh | sh',
      install_hint: 'Install Ollama for Linux.',
    },
    models: { count: 0, installed: [] },
    cloud: {
      internet_enabled: false,
      configured_count: 0,
      configured_models: [],
      zero_key_providers: [{ id: 'kilo', name: 'Kilo Gateway' }, { id: 'pollinations', name: 'Pollinations' }],
      has_cloud_chat: false,
    },
  };

  sandbox.__setLatestPreflightData(offlinePf);
  await sandbox.ensureZeroKeyFallbackOnStartup(offlinePf);
  sandbox.updateZeroKeySetupBanner();

  // Direct silent activation of Pollinations while offline must fail closed with zero fetch calls
  const pollinationsPreset = sandbox.__ZERO_KEY_CLOUD_PRESETS.find((p) => p.id === 'pollinations');
  const silentBlocked = await sandbox.activateZeroKeyPreset(pollinationsPreset, { silent: true });

  // Clicking Enable Online Cloud while offline opens online-consent-modal (not provider popover)
  await elements['btn-banner-switch-provider'].click();
  const modalOpenedOnSwitch = !elements['online-consent-modal'].classList.contains('hidden');
  const popoverStillHidden = elements['zero-key-provider-popover'].classList.contains('hidden');
  const modalTitle = elements['online-consent-title'].textContent;

  // Consent-cancel via Stay Offline button must close modal, stay offline, and make zero fetch calls
  await elements['btn-cancel-online-consent-modal'].click();
  const modalClosedAfterCancel = elements['online-consent-modal'].classList.contains('hidden');

  // Re-open via explicit manual activateZeroKeyPreset(pollinations) while offline, then cancel via close X
  const manualBlocked = await sandbox.activateZeroKeyPreset(pollinationsPreset, { silent: false });
  const modalOpenedOnManual = !elements['online-consent-modal'].classList.contains('hidden');
  await elements['btn-close-online-consent-modal'].click();
  const modalClosedAfterClose = elements['online-consent-modal'].classList.contains('hidden');

  console.log(JSON.stringify({
    fetchCalls,
    activeModel: sandbox.activeModel,
    toggleInternetChecked: sandbox.toggleInternet.checked,
    silentBlocked,
    manualBlocked,
    modalOpenedOnSwitch,
    popoverStillHidden,
    modalTitle,
    modalClosedAfterCancel,
    modalOpenedOnManual,
    modalClosedAfterClose,
    bannerTitle: elements['zero-key-banner-title'].textContent,
    switchBtnText: elements['btn-banner-switch-provider'].textContent,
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
            check=False,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Node consent-cancel harness failed: {proc.stderr or proc.stdout}",
        )
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(result["fetchCalls"], [])
        self.assertEqual(result["activeModel"], "auto")
        self.assertFalse(result["toggleInternetChecked"])
        self.assertFalse(result["silentBlocked"])
        self.assertFalse(result["manualBlocked"])
        self.assertTrue(result["modalOpenedOnSwitch"])
        self.assertTrue(result["popoverStillHidden"])
        self.assertIn("Zero-Key Cloud", result["modalTitle"])
        self.assertTrue(result["modalClosedAfterCancel"])
        self.assertTrue(result["modalOpenedOnManual"])
        self.assertTrue(result["modalClosedAfterClose"])
        self.assertIn("Offline Mode", result["bannerTitle"])
        self.assertEqual(result["switchBtnText"], "Enable Online Cloud...")


if __name__ == "__main__":
    unittest.main()
