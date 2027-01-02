// HUGUR Studio ES Module: models/cloud_api_keys.js
import {
  btnToggleKeyVis,
  cfgApiKey,
  cfgModelName,
  cfgProviderUrl,
  cloudForm,
} from "../client/bridge.js";
import { isInternetOnline, openOnlineConsentModal, showToast } from "../client/lifecycle.js";
import {
  API_BASE,
  allowedLoopbackPorts as storeAllowedLoopbackPorts,
  setTrustedLoopbackPorts,
  trustedLoopbackPorts as storeTrustedLoopbackPorts,
  escapeHtml,
} from "../state/store.js";
const _modelsCloudApiKeysHooks = {};
export function registerCloudApiKeysHooks(hooks = {}) {
  Object.assign(_modelsCloudApiKeysHooks, hooks);
}
export function assertCloudApiKeysHooksRegistered() {
  const missing = ["get_activeModel", "loadCloudModels", "switchModel"].filter((k) => typeof _modelsCloudApiKeysHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[models/cloud_api_keys] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let pendingRemoveProviderId = null;
export let pendingRemoveProviderName = null;

// 7. Cloud Keys & Config
export function setupCloudKeys() {
  // Wire GitHub PAT save/clear + initial status load
  const ghInput = document.getElementById("github-token-input");
  const ghSaveBtn = document.getElementById("btn-save-github-token");
  const ghClearBtn = document.getElementById("btn-clear-github-token");
  const ghBadge = document.getElementById("github-token-status");
  const refreshGhStatus = async () => {
    try {
      const r = await fetch(`${API_BASE}/api/github/config`);
      const d = await r.json();
      if (ghBadge && d && d.success) {
        ghBadge.textContent = d.configured ? `Configured (${d.source}: ${d.masked})` : "Using Git Credential Manager / None";
      }
    } catch { /* ignore */ }
  };
  refreshGhStatus();
  if (ghSaveBtn && ghInput) {
    ghSaveBtn.addEventListener("click", async () => {
      const tok = ghInput.value.trim();
      if (!tok) { showToast("Enter a GitHub token first.", "warn"); return; }
      const r = await fetch(`${API_BASE}/api/github/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: tok }),
      });
      const d = await r.json();
      if (d.success) {
        ghInput.value = "";
        showToast(d.message || "GitHub token saved.", "success");
        refreshGhStatus();
      } else {
        showToast(d.error || "Invalid token", "error");
      }
    });
  }
  if (ghClearBtn) {
    ghClearBtn.addEventListener("click", async () => {
      await fetch(`${API_BASE}/api/github/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: "" }),
      });
      showToast("GitHub token cleared.", "info");
      refreshGhStatus();
    });
  }
  const btnTestCloudModel = document.getElementById("btn-test-cloud-model");
  const cloudConnDot = document.getElementById("cloud-conn-dot");
  const cloudConnStatus = document.getElementById("cloud-conn-status");
  const btnTestCloudLabel = document.getElementById("btn-test-cloud-label");
  const btnFetchCloudModels = document.getElementById("btn-fetch-cloud-models");
  const btnFetchCloudModelsLabel = document.getElementById("btn-fetch-cloud-models-label");
  const cloudDiscoverStatus = document.getElementById("cloud-discover-status");
  const cloudDiscoverNotice = document.getElementById("cloud-discover-notice");
  const cloudModelPicker = document.getElementById("cloud-model-picker");
  const btnToggleModelPicker = document.getElementById("btn-toggle-model-picker");
  const cfgModelSearch = document.getElementById("cfg-model-search");
  const cloudDiscoveredModelsList = document.getElementById("cloud-discovered-models-list");
  const cloudTrustPortRow = document.getElementById("cloud-trust-port-row");
  const cfgTrustLoopbackPort = document.getElementById("cfg-trust-loopback-port");
  const cloudTrustPortText = document.getElementById("cloud-trust-port-text");
  let selectedPresetProv = "custom";
  let selectedPresetZero = false;
  let discoveredCloudModels = [];

  const DEFAULT_LOCAL_LOOPBACK_PORTS = [11434, 3001, 1234, 1337, 8000, 8080, 10000];

  const parseLoopbackPort = (rawUrl) => {
    const clean = (rawUrl || "").trim();
    if (!clean) return null;
    try {
      const parsed = new URL(clean);
      const host = (parsed.hostname || "").toLowerCase();
      if (host !== "127.0.0.1" && host !== "localhost" && host !== "::1" && host !== "[::1]") {
        return null;
      }
      const port = parsed.port
        ? Number(parsed.port)
        : parsed.protocol === "https:"
          ? 443
          : 80;
      return Number.isInteger(port) && port >= 1 && port <= 65535 ? port : null;
    } catch {
      return null;
    }
  };

  const getAllowedLocalLoopbackPorts = () => {
    const fromServer = Array.isArray(storeAllowedLoopbackPorts) && storeAllowedLoopbackPorts.length > 0
      ? storeAllowedLoopbackPorts
      : DEFAULT_LOCAL_LOOPBACK_PORTS;
    const trusted = Array.isArray(storeTrustedLoopbackPorts)
      ? storeTrustedLoopbackPorts
      : [];
    return new Set([...DEFAULT_LOCAL_LOOPBACK_PORTS, ...fromServer, ...trusted]);
  };

  const isAllowedLocalLoopbackUrl = (rawUrl) => {
    const port = parseLoopbackPort(rawUrl);
    if (port === null) return false;
    if (getAllowedLocalLoopbackPorts().has(port)) return true;
    return Boolean(cfgTrustLoopbackPort?.checked) && port >= 1024;
  };

  const syncCustomPortTrustVisibility = (forceShow = false, attention = false) => {
    if (!cloudTrustPortRow) return;
    const port = parseLoopbackPort(cfgProviderUrl?.value || "");
    const allowed = getAllowedLocalLoopbackPorts();
    const isCustomLoopback = port !== null && !allowed.has(port);
    if (isCustomLoopback || forceShow) {
      cloudTrustPortRow.hidden = false;
      cloudTrustPortRow.classList.toggle("needs-attention", Boolean(attention));
      if (cloudTrustPortText) {
        cloudTrustPortText.textContent =
          port !== null
            ? `Trust custom localhost port :${port}`
            : "Trust custom localhost port";
      }
    } else {
      cloudTrustPortRow.hidden = true;
      cloudTrustPortRow.classList.remove("needs-attention");
      if (cfgTrustLoopbackPort) cfgTrustLoopbackPort.checked = false;
    }
  };

  const setDiscoverStatus = (state, text = "") => {
    if (!cloudDiscoverStatus) return;
    cloudDiscoverStatus.textContent = "";
    cloudDiscoverStatus.className = state
      ? `cloud-discover-status ${state}`
      : "cloud-discover-status";
    if (!text) return;
    const dot = document.createElement("span");
    dot.className = "cloud-discover-status-dot";
    dot.setAttribute("aria-hidden", "true");
    cloudDiscoverStatus.appendChild(dot);
    cloudDiscoverStatus.appendChild(document.createTextNode(text));
  };

  const setDiscoverNotice = (text = "", isError = false) => {
    if (!cloudDiscoverNotice) return;
    if (!text) {
      cloudDiscoverNotice.hidden = true;
      cloudDiscoverNotice.textContent = "";
      cloudDiscoverNotice.classList.remove("error");
      return;
    }
    cloudDiscoverNotice.hidden = false;
    cloudDiscoverNotice.classList.toggle("error", Boolean(isError));
    cloudDiscoverNotice.textContent = text;
  };

  const setPickerExpanded = (expanded) => {
    if (!cloudModelPicker || !btnToggleModelPicker) return;
    const show = Boolean(expanded) && discoveredCloudModels.length > 0;
    cloudModelPicker.hidden = !show;
    btnToggleModelPicker.setAttribute("aria-expanded", String(show));
  };

  const renderDiscoveredModelOptions = (filterQuery = "") => {
    if (!cloudDiscoveredModelsList) return;
    cloudDiscoveredModelsList.textContent = "";
    const q = (filterQuery || "").trim().toLowerCase();
    const currentSelected = (cfgModelName?.value || "").trim();
    const filtered = discoveredCloudModels.filter((m) =>
      !q ? true : m.toLowerCase().includes(q)
    );
    if (!filtered.length) {
      const emptyLi = document.createElement("li");
      emptyLi.className = "cloud-model-empty";
      emptyLi.textContent = q
        ? `No discovered models matching "${filterQuery.trim()}".`
        : "No models returned by endpoint.";
      cloudDiscoveredModelsList.appendChild(emptyLi);
      return;
    }
    filtered.forEach((modelId) => {
      const li = document.createElement("li");
      li.setAttribute("role", "presentation");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cloud-model-option";
      btn.setAttribute("role", "option");
      const isSelected = modelId === currentSelected;
      btn.setAttribute("aria-selected", String(isSelected));
      if (isSelected) btn.classList.add("is-selected");

      const labelSpan = document.createElement("span");
      labelSpan.textContent = modelId;
      btn.appendChild(labelSpan);

      if (isSelected) {
        const svgNS = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(svgNS, "svg");
        svg.setAttribute("class", "cloud-model-option-check");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("fill", "none");
        svg.setAttribute("stroke", "currentColor");
        svg.setAttribute("stroke-width", "2.2");
        svg.setAttribute("aria-hidden", "true");
        const poly = document.createElementNS(svgNS, "polyline");
        poly.setAttribute("points", "20 6 9 17 4 12");
        svg.appendChild(poly);
        btn.appendChild(svg);
      }

      btn.addEventListener("click", () => {
        if (cfgModelName) cfgModelName.value = modelId;
        renderDiscoveredModelOptions(cfgModelSearch?.value || "");
        resetCloudConnIndicator();
      });
      li.appendChild(btn);
      cloudDiscoveredModelsList.appendChild(li);
    });
  };

  const setCloudConnIndicator = (state, text = "") => {
    if (cloudConnDot) {
      cloudConnDot.className = state ? `conn-dot ${state}` : "conn-dot";
    }
    if (cloudConnStatus) {
      cloudConnStatus.className = state ? `conn-status-text ${state}` : "conn-status-text";
      cloudConnStatus.textContent = text;
    }
  };

  const resetCloudConnIndicator = () => {
    setCloudConnIndicator("", "");
    if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Test Connection";
  };

  [cfgModelName, cfgProviderUrl, cfgApiKey].forEach((inp) => {
    inp?.addEventListener("input", resetCloudConnIndicator);
  });
  cfgProviderUrl?.addEventListener("input", () => {
    syncCustomPortTrustVisibility(false, false);
    setDiscoverNotice("");
  });
  cfgModelName?.addEventListener("input", () => {
    if (discoveredCloudModels.length > 0) {
      renderDiscoveredModelOptions(cfgModelSearch?.value || "");
    }
  });
  cfgModelSearch?.addEventListener("input", () => {
    renderDiscoveredModelOptions(cfgModelSearch.value);
  });
  btnToggleModelPicker?.addEventListener("click", () => {
    const isOpen = btnToggleModelPicker.getAttribute("aria-expanded") === "true";
    setPickerExpanded(!isOpen);
  });
  document.querySelectorAll('input[name="model-type"]').forEach((r) => {
    r.addEventListener("change", resetCloudConnIndicator);
  });

  document.querySelectorAll(".preset-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".preset-pill").forEach((other) => {
        other.setAttribute("aria-pressed", String(other === btn));
      });
      cfgModelName.value = btn.getAttribute("data-name") || "";
      cfgProviderUrl.value = btn.getAttribute("data-url") || "";
      selectedPresetProv = btn.getAttribute("data-prov") || "custom";
      selectedPresetZero = btn.getAttribute("data-zero") === "true";
      const isLocalPreset = btn.getAttribute("data-local") === "true";
      cfgApiKey.dataset.zeroKey = selectedPresetZero ? "true" : "false";
      const mtype = btn.getAttribute("data-type") || "chat";
      const radio = document.querySelector(`input[name="model-type"][value="${mtype}"]`);
      if (radio) radio.checked = true;
      discoveredCloudModels = [];
      if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
      setPickerExpanded(false);
      setDiscoverStatus("", "");
      setDiscoverNotice("");
      syncCustomPortTrustVisibility(false, false);
      resetCloudConnIndicator();
      if (isLocalPreset) {
        cfgApiKey.value = "";
      } else if (selectedPresetZero) {
        cfgApiKey.value = "zero-key-open";
      } else {
        cfgApiKey.value = "";
        cfgApiKey.focus();
      }
    });
  });

  btnFetchCloudModels?.addEventListener("click", async () => {
    const providerUrl = cfgProviderUrl.value.trim();
    const apiKey = cfgApiKey.value.trim();
    const trustPort = Boolean(cfgTrustLoopbackPort?.checked);
    const isLoopbackTarget = parseLoopbackPort(providerUrl) !== null;

    if (!providerUrl) {
      setDiscoverStatus("fail", "Missing URL");
      showToast("Please enter a Provider / Base URL first.", "warning");
      return;
    }

    if (!isInternetOnline() && !isLoopbackTarget) {
      openOnlineConsentModal("internet");
      return;
    }

    btnFetchCloudModels.disabled = true;
    if (btnFetchCloudModelsLabel) btnFetchCloudModelsLabel.textContent = "Fetching...";
    setDiscoverStatus("loading", "Fetching /models...");
    setDiscoverNotice("");

    try {
      const res = await fetch(`${API_BASE}/api/cloud/discover_models`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider_url: providerUrl,
          api_key: apiKey,
          provider: selectedPresetProv || "custom",
          trust_loopback_port: trustPort,
        }),
      });
      const data = await res.json();
      const ms = Math.round((data.latency_sec || 0) * 1000);
      if (data.success) {
        discoveredCloudModels = Array.isArray(data.models) ? data.models : [];
        if (typeof data.trusted_port === "number") {
          const prev = Array.isArray(storeTrustedLoopbackPorts)
            ? storeTrustedLoopbackPorts
            : [];
          if (!prev.includes(data.trusted_port)) {
            setTrustedLoopbackPorts([...prev, data.trusted_port]);
          }
          syncCustomPortTrustVisibility(false, false);
        }
        if (cfgModelSearch) cfgModelSearch.value = "";
        if (discoveredCloudModels.length > 0) {
          if (cfgModelName && !cfgModelName.value.trim()) {
            cfgModelName.value = discoveredCloudModels[0];
          }
          if (btnToggleModelPicker) btnToggleModelPicker.hidden = false;
          renderDiscoveredModelOptions("");
          setPickerExpanded(true);
          const plural = discoveredCloudModels.length === 1 ? "model" : "models";
          setDiscoverStatus("ok", `${discoveredCloudModels.length} ${plural} found in ${ms}ms`);
          setDiscoverNotice("");
        } else {
          if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
          setPickerExpanded(false);
          setDiscoverStatus("warn", `0 models in ${ms}ms`);
          setDiscoverNotice(
            "Endpoint responded but returned no models. Enter a model ID manually in Model Name."
          );
        }
      } else if (data.needs_loopback_trust) {
        discoveredCloudModels = [];
        if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
        setPickerExpanded(false);
        syncCustomPortTrustVisibility(true, true);
        setDiscoverStatus("warn", `Port :${data.loopback_port} needs trust`);
        setDiscoverNotice(data.error || "Enable 'Trust custom localhost port' and retry Fetch Models.");
      } else {
        discoveredCloudModels = [];
        if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
        setPickerExpanded(false);
        const isUnsupported = Boolean(data.unsupported);
        setDiscoverStatus(isUnsupported ? "warn" : "fail", isUnsupported ? "/models unavailable" : "Discovery failed");
        setDiscoverNotice(
          data.error || "Could not fetch /models. You can still type the model ID manually.",
          !isUnsupported
        );
      }
    } catch (err) {
      discoveredCloudModels = [];
      if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
      setPickerExpanded(false);
      setDiscoverStatus("fail", "Discovery error");
      setDiscoverNotice(`Could not query /models (${err.message}). Enter the model ID manually.`, true);
    } finally {
      btnFetchCloudModels.disabled = false;
      if (btnFetchCloudModelsLabel) btnFetchCloudModelsLabel.textContent = "Fetch Models";
    }
  });

  btnTestCloudModel?.addEventListener("click", async () => {
    const modelName = cfgModelName.value.trim();
    const providerUrl = cfgProviderUrl.value.trim();
    let apiKey = cfgApiKey.value.trim();
    const modelType = document.querySelector('input[name="model-type"]:checked')?.value || "chat";
    const trustPort = Boolean(cfgTrustLoopbackPort?.checked);
    const isLoopbackGw = isAllowedLocalLoopbackUrl(providerUrl);
    if (!apiKey && (selectedPresetZero || isLoopbackGw)) {
      apiKey = "zero-key-open";
    }

    if (!providerUrl) {
      setCloudConnIndicator("fail", "Missing URL");
      showToast("Please enter a Provider / Base URL first.", "warning");
      return;
    }

    if (!isInternetOnline() && !isLoopbackGw) {
      openOnlineConsentModal("internet");
      return;
    }

    btnTestCloudModel.disabled = true;
    if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Pinging...";
    setCloudConnIndicator("testing", "Pinging endpoint...");

    try {
      const res = await fetch(`${API_BASE}/api/cloud/test_connection`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: selectedPresetProv || "custom",
          model_name: modelName,
          provider_url: providerUrl,
          api_key: apiKey,
          model_type: modelType,
          trust_loopback_port: trustPort,
        }),
      });
      const data = await res.json();
      if (data.success) {
        const ms = Math.round((data.latency_sec || 0) * 1000);
        setCloudConnIndicator("ok", `Connected · ${ms}ms`);
        if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Test Connection";
        showToast(data.message || `Connection verified in ${ms}ms`, "success", "Connection OK");
      } else {
        const errMsg = data.message || data.error || "Connection failed";
        const shortErr = errMsg.length > 48 ? `${errMsg.slice(0, 45)}...` : errMsg;
        setCloudConnIndicator("fail", `Failed · ${shortErr}`);
        if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Retry Test";
        showToast(errMsg, "error", "Connection Failed");
      }
    } catch (err) {
      setCloudConnIndicator("fail", `Error · ${err.message}`);
      if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Retry Test";
      showToast(`Connection test error: ${err.message}`, "error");
    } finally {
      btnTestCloudModel.disabled = false;
    }
  });

  btnToggleKeyVis?.addEventListener("click", () => {
    if (!cfgApiKey) return;
    const willShow = cfgApiKey.type === "password";
    cfgApiKey.type = willShow ? "text" : "password";
    btnToggleKeyVis.setAttribute("aria-pressed", String(willShow));
    btnToggleKeyVis.setAttribute("aria-label", willShow ? "Hide API key" : "Show API key");
  });

  cloudForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const modelName = cfgModelName.value.trim();
    const providerUrl = cfgProviderUrl.value.trim();
    let apiKey = cfgApiKey.value.trim();
    const modelType = document.querySelector('input[name="model-type"]:checked')?.value || "chat";
    const trustPort = Boolean(cfgTrustLoopbackPort?.checked);
    const isLoopbackGw = isAllowedLocalLoopbackUrl(providerUrl);
    if (!apiKey && (selectedPresetZero || isLoopbackGw)) {
      apiKey = "zero-key-open";
    }

    if (!modelName || !providerUrl || !apiKey) {
      showToast("Please fill in model name, provider URL, and API key", "warning");
      return;
    }

    try {
      const res = await fetch(`${API_BASE}/api/cloud/save_model`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model_name: modelName,
          provider_url: providerUrl,
          api_key: apiKey,
          model_type: modelType,
          provider: selectedPresetProv || "custom",
          trust_loopback_port: trustPort,
        }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Cloud model "${modelName}" configured & activated!`, "success", "Model Connected");
        cfgApiKey.value = "";
        (typeof _modelsCloudApiKeysHooks !== "undefined" && typeof _modelsCloudApiKeysHooks.loadCloudModels === "function" ? _modelsCloudApiKeysHooks.loadCloudModels : globalThis.loadCloudModels)();
      } else {
        showToast(data.error || "Failed to save cloud model", "error");
      }
    } catch (err) {
      showToast(`Save error: ${err.message}`, "error");
    }
  });

  initApiKeyModals();
}

export const PROVIDER_KEY_LINKS = {
  groq: { name: "Groq Cloud Console", url: "https://console.groq.com/keys" },
  cerebras: { name: "Cerebras Cloud Dashboard", url: "https://cloud.cerebras.ai/" },
  gemini: { name: "Google AI Studio", url: "https://aistudio.google.com/app/apikey" },
  nvidia: { name: "NVIDIA NIM Build Portal", url: "https://build.nvidia.com/settings/api-keys" },
  huggingface: { name: "HuggingFace Tokens", url: "https://huggingface.co/settings/tokens" },
  deepseek: { name: "DeepSeek Open Platform", url: "https://platform.deepseek.com/api_keys" },
  openrouter: { name: "OpenRouter Key Management", url: "https://openrouter.ai/keys" },
  mistral: { name: "Mistral La Plateforme", url: "https://console.mistral.ai/api-keys/" },
  cohere: { name: "Cohere Dashboard", url: "https://dashboard.cohere.com/api-keys" },
  zhipu: { name: "Z.ai / Zhipu API Console", url: "https://z.ai/manage-apikey/apikey-list" },
  siliconflow: { name: "SiliconFlow Console", url: "https://siliconflow.com" },
  ollama_cloud: { name: "Ollama Cloud Keys", url: "https://ollama.com/settings/keys" },
  cloudflare: { name: "Cloudflare Workers AI", url: "https://dash.cloudflare.com" },
  kilo: { name: "Kilo AI Gateway (Optional Key)", url: "https://app.kilo.ai" },
  ovh: { name: "OVH AI Endpoints", url: "https://endpoints.ai.cloud.ovh.net" },
  llm7: { name: "LLM7.io Free Token", url: "https://llm7.io" },
  aihorde: { name: "AI Horde Priority Key", url: "https://aihorde.net/register" },
  pollinations: { name: "Pollinations.ai", url: "https://enter.pollinations.ai/" },
  together: { name: "Together AI Settings", url: "https://api.together.xyz/settings/api-keys" },
};

let pendingRemoveKeyIndex = -1;
let pendingRemoveKeyMasked = null;
let pendingKeyActivationModel = null;

export function openApiKeyModal(pId, pData, options = {}) {
  const modal = document.getElementById("api-key-modal");
  const provIdInp = document.getElementById("key-modal-provider-id");
  const titleEl = document.getElementById("api-key-modal-title");
  const subtitleEl = document.getElementById("api-key-modal-subtitle");
  const pendingBannerEl = document.getElementById("key-modal-pending-banner");
  const keyInp = document.getElementById("key-modal-input");
  const helpEl = document.getElementById("key-modal-help");

  if (!modal || !provIdInp || !keyInp) return;

  const provName = pData?.name || pId.toUpperCase();
  const pendingModel =
    options && typeof options.pendingModel === "string"
      ? options.pendingModel.trim()
      : "";
  pendingKeyActivationModel = pendingModel || null;

  provIdInp.value = pId;
  if (titleEl) titleEl.textContent = `Add API Key - ${provName}`;
  if (subtitleEl) subtitleEl.textContent = `Add an API key to the ${provName} provider pool.`;
  if (pendingBannerEl) {
    if (pendingKeyActivationModel) {
      pendingBannerEl.textContent = `Saving a key will automatically activate ${pendingKeyActivationModel}.`;
      pendingBannerEl.classList.remove("hidden");
    } else {
      pendingBannerEl.textContent = "";
      pendingBannerEl.classList.add("hidden");
    }
  }

  keyInp.value = "";
  keyInp.type = "password";
  const btnModalToggleVis = document.getElementById("btn-toggle-modal-key-visibility");
  if (btnModalToggleVis) {
    btnModalToggleVis.setAttribute("aria-pressed", "false");
    btnModalToggleVis.setAttribute("aria-label", "Show API key");
  }
  const iconEye = document.getElementById("icon-eye-key");
  if (iconEye) {
    iconEye.innerHTML = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
  }

  if (helpEl) {
    const linkInfo = PROVIDER_KEY_LINKS[pId.toLowerCase()] || (pData?.signup_url ? { name: pData?.name || pId, url: pData.signup_url } : null);
    if (linkInfo && linkInfo.url) {
      helpEl.innerHTML = `Need a key? Get one for free at <a href="${escapeHtml(linkInfo.url)}" target="_blank" rel="noopener noreferrer" style="color: var(--accent-blue); text-decoration: underline;">${escapeHtml(linkInfo.name)}</a>.`;
    } else {
      helpEl.textContent = "Your API key is encrypted and stored in your local HUGUR configuration.";
    }
  }

  modal.classList.remove("hidden");
  modal.style.display = "flex";
  setTimeout(() => keyInp.focus(), 60);
}

export function closeApiKeyModal() {
  const modal = document.getElementById("api-key-modal");
  const pendingBannerEl = document.getElementById("key-modal-pending-banner");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  if (pendingBannerEl) {
    pendingBannerEl.textContent = "";
    pendingBannerEl.classList.add("hidden");
  }
  pendingKeyActivationModel = null;
}

export function openRemoveKeyModal(pId, pData, targetKey = null) {
  const modal = document.getElementById("api-key-remove-modal");
  const descEl = document.getElementById("remove-key-modal-desc");
  const warnEl = document.getElementById("remove-key-modal-warning");
  if (!modal) return;
  pendingRemoveProviderId = pId;
  pendingRemoveProviderName = pData?.name || pId.toUpperCase();

  const hasExplicitIndex =
    targetKey &&
    targetKey.index !== undefined &&
    targetKey.index !== null &&
    !Number.isNaN(Number(targetKey.index));
  pendingRemoveKeyIndex = hasExplicitIndex ? Number(targetKey.index) : -1;

  const maskedList = Array.isArray(pData?.masked_keys) ? pData.masked_keys : [];
  let maskedLabel =
    targetKey && typeof targetKey.masked === "string" && targetKey.masked.trim()
      ? targetKey.masked.trim()
      : "";
  if (!maskedLabel && maskedList.length > 0) {
    const fallbackEntry =
      pendingRemoveKeyIndex >= 0 && pendingRemoveKeyIndex < maskedList.length
        ? maskedList[pendingRemoveKeyIndex]
        : maskedList[maskedList.length - 1];
    if (fallbackEntry && typeof fallbackEntry.masked === "string") {
      maskedLabel = fallbackEntry.masked.trim();
    }
  }
  pendingRemoveKeyMasked = maskedLabel || null;

  if (descEl) {
    if (pendingRemoveKeyMasked) {
      descEl.textContent = `Remove saved API key ${pendingRemoveKeyMasked} from ${pendingRemoveProviderName}? You will need to re-enter this key to restore it to the pool.`;
    } else {
      descEl.textContent = `Are you sure you want to remove the most recently added API key from the ${pendingRemoveProviderName} pool?`;
    }
  }

  if (warnEl) {
    const keyCount =
      typeof pData?.key_count === "number" ? pData.key_count : maskedList.length;
    const isFinalKey = keyCount <= 1 && !pData?.zero_key;
    const currentActive =
      (targetKey && typeof targetKey.activeModel === "string" && targetKey.activeModel.trim()) ||
      (typeof (typeof _modelsCloudApiKeysHooks !== "undefined" && typeof _modelsCloudApiKeysHooks.get_activeModel === "function" ? _modelsCloudApiKeysHooks.get_activeModel() : globalThis.activeModel) === "string" && (typeof _modelsCloudApiKeysHooks !== "undefined" && typeof _modelsCloudApiKeysHooks.get_activeModel === "function" ? _modelsCloudApiKeysHooks.get_activeModel() : globalThis.activeModel).trim()) ||
      (typeof window !== "undefined" && typeof window.activeModel === "string" && window.activeModel.trim()) ||
      "";
    const ownsActiveModel =
      Boolean(currentActive) &&
      Array.isArray(pData?.models) &&
      pData.models.includes(currentActive);

    if (isFinalKey && ownsActiveModel) {
      warnEl.textContent = `Warning: Removing the final key for ${pendingRemoveProviderName} means the currently active model (${currentActive}) will no longer have credentials.`;
      warnEl.classList.remove("hidden");
    } else {
      warnEl.textContent = "";
      warnEl.classList.add("hidden");
    }
  }

  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

export function closeRemoveKeyModal() {
  const modal = document.getElementById("api-key-remove-modal");
  const warnEl = document.getElementById("remove-key-modal-warning");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  if (warnEl) {
    warnEl.textContent = "";
    warnEl.classList.add("hidden");
  }
  pendingRemoveProviderId = null;
  pendingRemoveProviderName = null;
  pendingRemoveKeyIndex = -1;
  pendingRemoveKeyMasked = null;
}

export function initApiKeyModals() {
  const keyModal = document.getElementById("api-key-modal");
  const keyForm = document.getElementById("api-key-modal-form");
  const btnCloseKey = document.getElementById("btn-close-key-modal");
  const btnCancelKey = document.getElementById("btn-cancel-key-modal");
  const btnToggleVis = document.getElementById("btn-toggle-modal-key-visibility");
  const keyInp = document.getElementById("key-modal-input");

  btnCloseKey?.addEventListener("click", closeApiKeyModal);
  btnCancelKey?.addEventListener("click", closeApiKeyModal);
  keyModal?.addEventListener("click", (e) => {
    if (e.target === keyModal) closeApiKeyModal();
  });

  btnToggleVis?.addEventListener("click", () => {
    if (!keyInp) return;
    const isPass = keyInp.type === "password";
    keyInp.type = isPass ? "text" : "password";
    btnToggleVis.setAttribute("aria-pressed", String(isPass));
    btnToggleVis.setAttribute("aria-label", isPass ? "Hide API key" : "Show API key");
    const iconEye = document.getElementById("icon-eye-key");
    if (iconEye) {
      iconEye.innerHTML = isPass
        ? '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>'
        : '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
    }
  });

  keyForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const provId = document.getElementById("key-modal-provider-id")?.value;
    const keyVal = keyInp?.value?.trim();
    if (!provId || !keyVal) return;

    const submitBtn = document.getElementById("btn-save-key-modal");
    if (submitBtn) submitBtn.disabled = true;

    try {
      const modelToActivate = pendingKeyActivationModel;
      const res = await fetch(`${API_BASE}/api/cloud/add_key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provId, key: keyVal, api_key: keyVal }),
      });
      let resData = null;
      try {
        resData = await res.json();
      } catch {
        resData = null;
      }
      if (res.ok && resData && resData.success) {
        closeApiKeyModal();
        showToast(resData.message || `API Key added to ${provId.toUpperCase()} pool (${resData.key_count || 1} keys active)`, "success", "Pool Expanded");
        await (typeof _modelsCloudApiKeysHooks !== "undefined" && typeof _modelsCloudApiKeysHooks.loadCloudModels === "function" ? _modelsCloudApiKeysHooks.loadCloudModels : globalThis.loadCloudModels)();
        if (modelToActivate) {
          await (typeof _modelsCloudApiKeysHooks !== "undefined" && typeof _modelsCloudApiKeysHooks.switchModel === "function" ? _modelsCloudApiKeysHooks.switchModel : globalThis.switchModel)(modelToActivate);
        }
      } else {
        showToast(`Failed to add key: ${(resData && (resData.error || resData.message)) || `HTTP ${res.status}`}`, "error");
      }
    } catch (err) {
      showToast(`Error adding key: ${err.message}`, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  // Remove Key Modal
  const remModal = document.getElementById("api-key-remove-modal");
  const btnCloseRem = document.getElementById("btn-close-remove-key-modal");
  const btnCancelRem = document.getElementById("btn-cancel-remove-key-modal");
  const btnConfirmRem = document.getElementById("btn-confirm-remove-key-modal");

  btnCloseRem?.addEventListener("click", closeRemoveKeyModal);
  btnCancelRem?.addEventListener("click", closeRemoveKeyModal);
  remModal?.addEventListener("click", (e) => {
    if (e.target === remModal) closeRemoveKeyModal();
  });

  btnConfirmRem?.addEventListener("click", async () => {
    if (!pendingRemoveProviderId) return;
    const pId = pendingRemoveProviderId;
    const pName = pendingRemoveProviderName;
    const keyIdx = pendingRemoveKeyIndex;
    const maskedLabel = pendingRemoveKeyMasked;
    btnConfirmRem.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/cloud/remove_key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: pId, key_index: keyIdx }),
      });
      let resData = null;
      try {
        resData = await res.json();
      } catch {
        resData = null;
      }
      if (res.ok && resData && resData.success) {
        closeRemoveKeyModal();
        const keyMsg = maskedLabel
          ? `Removed API key ${maskedLabel} from ${pName} (${resData.remaining_keys || 0} remaining)`
          : `Key removed from ${pName} (${resData.remaining_keys || 0} remaining)`;
        showToast(keyMsg, "info", "Key Removed");
        (typeof _modelsCloudApiKeysHooks !== "undefined" && typeof _modelsCloudApiKeysHooks.loadCloudModels === "function" ? _modelsCloudApiKeysHooks.loadCloudModels : globalThis.loadCloudModels)();
      } else {
        showToast(`Failed to remove key: ${(resData && (resData.error || resData.message)) || `HTTP ${res.status}`}`, "error");
      }
    } catch (err) {
      showToast(`Error removing key: ${err.message}`, "error");
    } finally {
      btnConfirmRem.disabled = false;
    }
  });
}

// Cross-module state setters
export function __set_pendingRemoveProviderId(next) {
  pendingRemoveProviderId = next;
  return pendingRemoveProviderId;
}
export function __set_pendingRemoveProviderName(next) {
  pendingRemoveProviderName = next;
  return pendingRemoveProviderName;
}
