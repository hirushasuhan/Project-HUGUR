/**
 * HUGUR Studio — Pluggable Web Search Settings & Chat Options Provider Indicator.
 *
 * Manages:
 *  - Loading non-secret search config & boolean has_api_key status from GET /api/search/config
 *  - Conditional Endpoint URL / local-network opt-in / masked API key fields
 *  - Live connection test via POST /api/search/test
 *  - Saving settings & encrypted API key via POST /api/search/config
 *  - Displaying active provider beside the Internet toggle in Chat Options with Settings shortcut
 */

import { onDomReady } from "../compat/globals.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import { closeChatOptionsPopover } from "../models/hardware_fit.js";
import { switchSettingsCategoryTab } from "./preflight_runtime.js";
import { API_BASE } from "../state/store.js";

function _apiBase() {
  if (typeof API_BASE === "string") {
    return API_BASE;
  }
  if (typeof globalThis !== "undefined" && typeof globalThis.API_BASE === "string") {
    return globalThis.API_BASE;
  }
  return "";
}

function _notify(message, tone = "info") {
  if (typeof showToast === "function") {
    showToast(message, tone);
  } else if (typeof globalThis !== "undefined" && typeof globalThis.showToast === "function") {
    globalThis.showToast(message, tone);
  }
}

const PROVIDER_META = {
  duckduckgo: {
    label: "DuckDuckGo Lite (Built-in)",
    shortLabel: "DuckDuckGo Lite",
    supportsEndpoint: false,
    showApiKey: false,
    requiresApiKey: false,
    endpointLabel: "",
    endpointPlaceholder: "",
  },
  searxng: {
    label: "SearXNG (Self-Hosted)",
    shortLabel: "SearXNG",
    supportsEndpoint: true,
    showApiKey: true,
    requiresApiKey: false,
    endpointLabel: "SearXNG Endpoint URL",
    endpointPlaceholder: "http://127.0.0.1:8080/search",
  },
  brave: {
    label: "Brave Search",
    shortLabel: "Brave Search",
    supportsEndpoint: false,
    showApiKey: true,
    requiresApiKey: true,
    endpointLabel: "",
    endpointPlaceholder: "",
  },
  tavily: {
    label: "Tavily",
    shortLabel: "Tavily",
    supportsEndpoint: false,
    showApiKey: true,
    requiresApiKey: true,
    endpointLabel: "",
    endpointPlaceholder: "",
  },
  exa: {
    label: "Exa",
    shortLabel: "Exa",
    supportsEndpoint: false,
    showApiKey: true,
    requiresApiKey: true,
    endpointLabel: "",
    endpointPlaceholder: "",
  },
  kagi: {
    label: "Kagi",
    shortLabel: "Kagi",
    supportsEndpoint: false,
    showApiKey: true,
    requiresApiKey: true,
    endpointLabel: "",
    endpointPlaceholder: "",
  },
  custom_http: {
    label: "Custom HTTP",
    shortLabel: "Custom HTTP",
    supportsEndpoint: true,
    showApiKey: true,
    requiresApiKey: false,
    endpointLabel: "Custom HTTP Endpoint URL",
    endpointPlaceholder: "https://search.example.com/api/search",
  },
};

let _providerKeysMap = {};
let _wired = false;

function _getMeta(providerId) {
  return PROVIDER_META[providerId] || PROVIDER_META.duckduckgo;
}

function _setStatusPill(text, tone = "default") {
  const pill = document.getElementById("web-search-status-pill");
  if (!pill) return;
  pill.textContent = text;
  pill.classList.remove("verified", "error", "live");
  if (tone === "verified") {
    pill.classList.add("verified");
  } else if (tone === "error") {
    pill.classList.add("error");
  }
}

function _setFeedback(text, tone = "info") {
  const el = document.getElementById("web-search-feedback");
  if (!el) return;
  if (!text) {
    el.textContent = "";
    el.classList.add("hidden");
    el.classList.remove("success", "error");
    return;
  }
  el.textContent = text;
  el.classList.remove("hidden", "success", "error");
  if (tone === "success") el.classList.add("success");
  if (tone === "error") el.classList.add("error");
}

function _syncChatOptionsProviderLabel(providerId) {
  const el = document.getElementById("chat-opt-search-provider-name");
  if (!el) return;
  const meta = _getMeta(providerId);
  el.textContent = meta.shortLabel;
  el.title = meta.label;
}

function _syncConditionalFields(providerId) {
  const meta = _getMeta(providerId);
  const endpointRow = document.getElementById("web-search-endpoint-row");
  const endpointLabel = document.getElementById("web-search-endpoint-label");
  const endpointInput = document.getElementById("setting-web-search-endpoint");
  const apiKeyRow = document.getElementById("web-search-api-key-row");
  const apiKeyLabel = document.getElementById("web-search-api-key-label");
  const apiKeyInput = document.getElementById("setting-web-search-api-key");
  const clearKeyBtn = document.getElementById("btn-clear-web-search-key");

  if (endpointRow) {
    endpointRow.classList.toggle("hidden", !meta.supportsEndpoint);
  }
  if (endpointLabel && meta.endpointLabel) {
    endpointLabel.textContent = meta.endpointLabel;
  }
  if (endpointInput && meta.endpointPlaceholder) {
    endpointInput.placeholder = meta.endpointPlaceholder;
  }

  const hasSavedKey = Boolean(_providerKeysMap[providerId]);
  if (apiKeyRow) {
    apiKeyRow.classList.toggle("hidden", !meta.showApiKey);
  }
  if (apiKeyLabel) {
    apiKeyLabel.textContent = meta.requiresApiKey
      ? `${meta.shortLabel} API Key`
      : `${meta.shortLabel} Bearer Token / API Key (Optional)`;
  }
  if (apiKeyInput) {
    apiKeyInput.placeholder = hasSavedKey
      ? "•••••••••••••••• (Saved — leave blank to keep)"
      : meta.requiresApiKey
        ? `Enter ${meta.shortLabel} API key`
        : "Optional Bearer token or API key";
  }
  if (clearKeyBtn) {
    clearKeyBtn.classList.toggle("hidden", !hasSavedKey);
  }
}

function _collectFormPayload() {
  const providerEl = document.getElementById("setting-web-search-provider");
  const countEl = document.getElementById("setting-web-search-result-count");
  const endpointEl = document.getElementById("setting-web-search-endpoint");
  const allowPrivateEl = document.getElementById("setting-web-search-allow-private");
  const domainsEl = document.getElementById("setting-web-search-domains");
  const fallbackEl = document.getElementById("setting-web-search-fallback");
  const apiKeyEl = document.getElementById("setting-web-search-api-key");

  const payload = {
    provider: providerEl ? providerEl.value : "duckduckgo",
    result_count: countEl ? Number(countEl.value) || 5 : 5,
    endpoint_url: endpointEl ? endpointEl.value.trim() : "",
    allow_private_endpoint: Boolean(allowPrivateEl && allowPrivateEl.checked),
    domain_filter_text: domainsEl ? domainsEl.value.trim() : "",
    fallback_to_builtin: fallbackEl ? Boolean(fallbackEl.checked) : true,
  };
  const rawKey = apiKeyEl ? apiKeyEl.value.trim() : "";
  if (rawKey) {
    payload.api_key = rawKey;
  }
  return payload;
}

function _applyConfigToUI(cfg) {
  if (!cfg || typeof cfg !== "object") return;
  const provider = String(cfg.provider || "duckduckgo");
  _providerKeysMap = cfg.provider_keys && typeof cfg.provider_keys === "object"
    ? { ...cfg.provider_keys }
    : {};

  const providerEl = document.getElementById("setting-web-search-provider");
  const countEl = document.getElementById("setting-web-search-result-count");
  const endpointEl = document.getElementById("setting-web-search-endpoint");
  const allowPrivateEl = document.getElementById("setting-web-search-allow-private");
  const domainsEl = document.getElementById("setting-web-search-domains");
  const fallbackEl = document.getElementById("setting-web-search-fallback");

  if (providerEl) providerEl.value = provider;
  if (countEl) {
    const rc = String(cfg.result_count || 5);
    const hasOpt = Array.from(countEl.options).some((o) => o.value === rc);
    if (!hasOpt) {
      const opt = document.createElement("option");
      opt.value = rc;
      opt.textContent = `${rc} results`;
      countEl.appendChild(opt);
    }
    countEl.value = rc;
  }
  if (endpointEl) endpointEl.value = String(cfg.endpoint_url || "");
  if (allowPrivateEl) allowPrivateEl.checked = Boolean(cfg.allow_private_endpoint);
  if (domainsEl) domainsEl.value = String(cfg.domain_filter_text || "");
  if (fallbackEl) fallbackEl.checked = cfg.fallback_to_builtin !== false;

  _syncConditionalFields(provider);
  _syncChatOptionsProviderLabel(provider);

  const meta = _getMeta(provider);
  if (provider === "duckduckgo") {
    _setStatusPill(`${meta.shortLabel} · Default`, "default");
  } else if (cfg.has_api_key || !meta.requiresApiKey) {
    _setStatusPill(`${meta.shortLabel} · Configured`, "verified");
  } else {
    _setStatusPill(`${meta.shortLabel} · API Key Required`, "error");
  }
}

export async function loadWebSearchConfig() {
  try {
    const resp = await fetch(`${_apiBase()}/api/search/config`);
    const data = await resp.json();
    if (data && data.success && data.config) {
      _applyConfigToUI(data.config);
    }
  } catch {
    // Bridge offline or starting up; keep default UI state
  }
}

async function handleTestWebSearch() {
  const testBtn = document.getElementById("btn-test-web-search");
  const payload = _collectFormPayload();
  const meta = _getMeta(payload.provider);
  if (testBtn) testBtn.disabled = true;
  _setStatusPill(`${meta.shortLabel} · Testing...`, "default");
  _setFeedback(`Testing ${meta.label}...`, "info");

  try {
    const resp = await fetch(`${_apiBase()}/api/search/test`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (data && data.success) {
      const ms = Number(data.latency_ms) || 0;
      const count = Number(data.result_count) || 0;
      _setStatusPill(`${meta.shortLabel} · Verified (${ms} ms)`, "verified");
      _setFeedback(
        data.message || `${meta.label} verified (${count} results, ${ms} ms).`,
        "success"
      );
      _notify(data.message || "Search connection verified.", "success");
    } else {
      const errMsg = (data && (data.error || data.message)) || "Connection test failed.";
      _setStatusPill(`${meta.shortLabel} · Error`, "error");
      _setFeedback(errMsg, "error");
      _notify(errMsg, "error");
    }
  } catch (err) {
    const errMsg = `Connection test failed: ${err && err.message ? err.message : "Network error"}`;
    _setStatusPill(`${meta.shortLabel} · Error`, "error");
    _setFeedback(errMsg, "error");
    _notify(errMsg, "error");
  } finally {
    if (testBtn) testBtn.disabled = false;
  }
}

async function handleSaveWebSearch() {
  const saveBtn = document.getElementById("btn-save-web-search");
  const apiKeyEl = document.getElementById("setting-web-search-api-key");
  const payload = _collectFormPayload();
  if (saveBtn) saveBtn.disabled = true;

  try {
    const resp = await fetch(`${_apiBase()}/api/search/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (data && data.success) {
      if (apiKeyEl) apiKeyEl.value = "";
      if (data.config) _applyConfigToUI(data.config);
      _setFeedback(data.message || "Web search settings saved.", "success");
      _notify(data.message || "Web search settings saved.", "success");
    } else {
      const errMsg = (data && (data.error || data.message)) || "Failed to save search settings.";
      _setFeedback(errMsg, "error");
      _notify(errMsg, "error");
    }
  } catch (err) {
    const errMsg = `Failed to save search settings: ${err && err.message ? err.message : "Network error"}`;
    _setFeedback(errMsg, "error");
    _notify(errMsg, "error");
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function handleClearApiKey() {
  const providerEl = document.getElementById("setting-web-search-provider");
  const apiKeyEl = document.getElementById("setting-web-search-api-key");
  const payload = _collectFormPayload();
  payload.clear_api_key = true;
  delete payload.api_key;

  try {
    const resp = await fetch(`${_apiBase()}/api/search/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (data && data.success) {
      if (apiKeyEl) apiKeyEl.value = "";
      if (data.config) _applyConfigToUI(data.config);
      const prov = providerEl ? providerEl.value : "duckduckgo";
      _setFeedback(`API key cleared for ${_getMeta(prov).shortLabel}.`, "info");
      _notify("Search API key cleared.", "info");
    } else {
      const errMsg = (data && data.error) || "Failed to clear API key.";
      _setFeedback(errMsg, "error");
      _notify(errMsg, "error");
    }
  } catch {
    _notify("Failed to clear API key.", "error");
  }
}

function openWebSearchSettingsFromChatOptions() {
  if (typeof closeChatOptionsPopover === "function") {
    closeChatOptionsPopover({ restoreFocus: false });
  }
  if (typeof switchTab === "function") {
    switchTab("settings");
  }
  if (typeof switchSettingsCategoryTab === "function") {
    switchSettingsCategoryTab("integrations");
  }
  const card = document.getElementById("settings-web-search-card");
  if (card && typeof card.scrollIntoView === "function") {
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  const providerSelect = document.getElementById("setting-web-search-provider");
  if (providerSelect && typeof providerSelect.focus === "function") {
    providerSelect.focus();
  }
}

export function setupWebSearchSettings() {
  if (_wired) return;
  _wired = true;

  const providerEl = document.getElementById("setting-web-search-provider");
  const testBtn = document.getElementById("btn-test-web-search");
  const saveBtn = document.getElementById("btn-save-web-search");
  const clearKeyBtn = document.getElementById("btn-clear-web-search-key");
  const shortcutBtn = document.getElementById("btn-chat-opt-configure-search");

  providerEl?.addEventListener("change", () => {
    const prov = providerEl.value;
    _syncConditionalFields(prov);
    _setFeedback("");
  });

  testBtn?.addEventListener("click", () => {
    handleTestWebSearch();
  });

  saveBtn?.addEventListener("click", () => {
    handleSaveWebSearch();
  });

  clearKeyBtn?.addEventListener("click", () => {
    handleClearApiKey();
  });

  shortcutBtn?.addEventListener("click", () => {
    openWebSearchSettingsFromChatOptions();
  });

  loadWebSearchConfig();
}

onDomReady(setupWebSearchSettings);
