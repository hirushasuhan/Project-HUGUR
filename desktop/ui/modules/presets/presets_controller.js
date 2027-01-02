// HUGUR Studio ES Module: presets/presets_controller.js
import { bindDebouncedSearchInput, cancelDebouncedSearchInput } from "../ui/input_debounce.js";
import { saveChatSessions } from "../chat/bulk_select.js";
import { setPromptsDrawerOpen, syncCompareModeOptionsAndStatusBar } from "../chat/compare.js";
import { toggleBranchesDrawer } from "../chat/dag_branches.js";
import { agencyCatalog, getFilteredAgencyAgents } from "../chat/followups.js";
import { getActiveSessionObj, normalizeReasoningEffort } from "../chat/inference_params.js";
import { headerModelSelect, toggleInternet } from "../client/bridge.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import {
  __set_activeModel,
  activeModel,
  availableModels,
  closeChatToolsMenu,
  closeCustomModelMenu,
  populateModelSelectors,
} from "../models/hardware_fit.js";
import { fetchRagCollections, ragCollections, setDocumentsDrawerOpen } from "../rag/documents_drawer.js";
import { showPaiConfirm } from "../security/trust_drawer.js";
import { escapeHtml } from "../settings/updater_controller.js";
import {
  API_BASE,
  cloudProviders as storeCloudProviders,
  configuredCloudModels as storeConfiguredCloudModels,
  modelsHydratedOnce,
} from "../state/store.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";
export let activePresetId = "";
export let assistantPresets = [];


// ==========================================================================
// Custom Assistant Presets Store, Editor Drawer & Agency Clone Controller
// ==========================================================================
export const ACTIVE_PRESET_STORAGE_KEY = "hugur_active_preset_id";

activePresetId = localStorage.getItem(ACTIVE_PRESET_STORAGE_KEY) || "";
let presetMcpServersCache = [];
let _presetDrawerReturnFocusEl = null;
let _presetWarningDismissedForKey = "";
let _presetDrawerOpenToken = 0;
let _presetPreCloneSnapshot = null;
let _presetChecklistBaseline = { collections: [], mcp: [] };
const _presetChecklistUserEdits = {
  collections: new Map(),
  mcp: new Map(),
};

const PRESET_REASONING_EFFORT_LABELS = Object.freeze({
  auto: "Auto",
  off: "Off",
  low: "Low",
  medium: "Medium",
  high: "High",
});

function _setPresetDrawerEditMode(isEdit) {
  const titleEl = document.getElementById("preset-editor-title");
  if (titleEl) {
    titleEl.textContent = isEdit ? "Edit Assistant Preset" : "New Assistant Preset";
  }
  const delBtn = document.getElementById("btn-preset-delete");
  const dupBtn = document.getElementById("btn-preset-duplicate");
  const expSingleBtn = document.getElementById("btn-preset-export-single");
  if (delBtn) delBtn.classList.toggle("hidden", !isEdit);
  if (dupBtn) dupBtn.classList.toggle("hidden", !isEdit);
  if (expSingleBtn) expSingleBtn.classList.toggle("hidden", !isEdit);
}

function _setPresetChecklistSyncing(isSyncing) {
  const colStatus = document.getElementById("preset-collections-sync-status");
  const mcpStatus = document.getElementById("preset-mcp-sync-status");
  if (colStatus) colStatus.classList.toggle("hidden", !isSyncing);
  if (mcpStatus) mcpStatus.classList.toggle("hidden", !isSyncing);
}

function _computeMergedChecklistSelection(baselineItems, userEditsMap) {
  const merged = new Set(Array.isArray(baselineItems) ? baselineItems : []);
  if (userEditsMap instanceof Map) {
    userEditsMap.forEach((isChecked, value) => {
      if (isChecked) {
        merged.add(value);
      } else {
        merged.delete(value);
      }
    });
  }
  return Array.from(merged);
}

function _clearPresetClonedDraftBanner() {
  _presetPreCloneSnapshot = null;
  const banner = document.getElementById("preset-cloned-draft-banner");
  const textEl = document.getElementById("preset-cloned-draft-text");
  if (banner) banner.classList.add("hidden");
  if (textEl) {
    textEl.textContent = "";
    textEl.removeAttribute("title");
  }
}

function _showPresetClonedDraftBanner(originalName) {
  const banner = document.getElementById("preset-cloned-draft-banner");
  const textEl = document.getElementById("preset-cloned-draft-text");
  if (!banner || !textEl) return;
  const cleanName = String(originalName || "").trim();
  const msg = cleanName
    ? `Cloned as new draft. '${cleanName}' was not modified.`
    : "Cloned as new draft. Original preset was not modified.";
  textEl.textContent = msg;
  textEl.title = msg;
  banner.classList.remove("hidden");
}

function _capturePresetFormSnapshot() {
  return {
    id: (document.getElementById("preset-field-id")?.value || "").trim(),
    source_agency_id: document.getElementById("preset-field-source-agency-id")?.value || "",
    name: document.getElementById("preset-field-name")?.value || "",
    description: document.getElementById("preset-field-description")?.value || "",
    base_model: document.getElementById("preset-field-model")?.value || "auto",
    system_prompt: document.getElementById("preset-field-system-prompt")?.value || "",
    temperature: document.getElementById("preset-field-temperature")?.value ?? "0.3",
    top_p: document.getElementById("preset-field-top-p")?.value ?? "0.9",
    max_tokens: document.getElementById("preset-field-max-tokens")?.value || "",
    reasoning_effort: normalizeReasoningEffort(document.getElementById("preset-field-reasoning-effort")?.value),
    collection_ids: Array.from(
      document.querySelectorAll('#preset-collections-list input[name="preset_collection_ids"]:checked')
    ).map((el) => el.value),
    mcp_server_names: Array.from(
      document.querySelectorAll('#preset-mcp-list input[name="preset_mcp_server_names"]:checked')
    ).map((el) => el.value),
  };
}

function revertPresetClonedDraft() {
  const snap = _presetPreCloneSnapshot;
  if (!snap) {
    _clearPresetClonedDraftBanner();
    return;
  }
  const idInput = document.getElementById("preset-field-id");
  const agencyInput = document.getElementById("preset-field-source-agency-id");
  const nameInput = document.getElementById("preset-field-name");
  const descInput = document.getElementById("preset-field-description");
  const promptInput = document.getElementById("preset-field-system-prompt");
  const tempInput = document.getElementById("preset-field-temperature");
  const topPInput = document.getElementById("preset-field-top-p");
  const maxTokInput = document.getElementById("preset-field-max-tokens");
  const reasoningSelect = document.getElementById("preset-field-reasoning-effort");

  if (idInput) idInput.value = snap.id;
  if (agencyInput) agencyInput.value = snap.source_agency_id;
  if (nameInput) nameInput.value = snap.name;
  if (descInput) descInput.value = snap.description;
  if (promptInput) promptInput.value = snap.system_prompt;
  if (tempInput) tempInput.value = snap.temperature;
  if (topPInput) topPInput.value = snap.top_p;
  if (maxTokInput) maxTokInput.value = snap.max_tokens;
  if (reasoningSelect) reasoningSelect.value = normalizeReasoningEffort(snap.reasoning_effort);

  populatePresetModelSelect(snap.base_model || "auto");
  _presetChecklistBaseline = {
    collections: [...snap.collection_ids],
    mcp: [...snap.mcp_server_names],
  };
  _presetChecklistUserEdits.collections.clear();
  _presetChecklistUserEdits.mcp.clear();
  renderPresetCollectionsChecklist(snap.collection_ids);
  renderPresetMcpChecklist(snap.mcp_server_names);

  _setPresetDrawerEditMode(Boolean(snap.id));
  _clearPresetClonedDraftBanner();
  if (nameInput && typeof nameInput.focus === "function") {
    nameInput.focus();
  }
}

export function getActivePresetObject() {
  if (!activePresetId) return null;
  return assistantPresets.find((p) => p && p.id === activePresetId) || null;
}

export function isModelAvailableForPreset(modelName) {
  const m = String(modelName || "").trim();
  if (!m) return true;
  const low = m.toLowerCase();
  if (low === "auto" || low === "auto:fast" || low === "auto:smart" || low === "fusion") {
    return true;
  }
  if (Array.isArray(availableModels) && availableModels.some((item) => item && item.name && item.name.toLowerCase() === low)) {
    return true;
  }
  const isOffline = Boolean(toggleInternet && !toggleInternet.checked);
  if (!isOffline) {
    const cloudProviders = storeCloudProviders || [];
    for (const prov of cloudProviders) {
      const hasKeys = (prov.key_count && prov.key_count > 0) || Boolean(prov.zero_key) || Boolean(prov.has_key);
      if (hasKeys && Array.isArray(prov.models) && prov.models.some((cm) => String(cm).toLowerCase() === low)) {
        return true;
      }
    }
    const customCloud = storeConfiguredCloudModels || [];
    if (customCloud.some((cm) => cm && String(cm.model_name || "").toLowerCase() === low)) {
      return true;
    }
  }
  return false;
}

export function getResolvedModelForPreset(preset) {
  if (!preset) return activeModel || "auto";
  const bound = String(preset.base_model || "auto").trim() || "auto";
  if (isModelAvailableForPreset(bound)) {
    return bound;
  }
  return "auto";
}

export function validateActivePresetResources() {
  const banner = document.getElementById("chat-preset-warning-banner");
  const textEl = document.getElementById("chat-preset-warning-text");
  if (!banner || !textEl) return [];

  const preset = getActivePresetObject();
  if (!preset) {
    banner.classList.add("hidden");
    return [];
  }

  const warnings = [];
  const boundModel = String(preset.base_model || "auto").trim() || "auto";
  const modelsLoaded = Array.isArray(availableModels) && (availableModels.length > 0 || modelsHydratedOnce);
  if (modelsLoaded && !isModelAvailableForPreset(boundModel)) {
    warnings.push(`Bound model "${boundModel}" is not installed or available — falling back to Auto routing.`);
    if (activeModel !== "auto") {
      __set_activeModel("auto");
      if (headerModelSelect) headerModelSelect.value = "auto";
    }
  }

  const boundCols = Array.isArray(preset.collection_ids) ? preset.collection_ids : [];
  if (boundCols.length > 0 && Array.isArray(ragCollections)) {
    const validColIds = new Set(ragCollections.map((c) => c && c.id).filter(Boolean));
    const missingCols = boundCols.filter((cid) => !validColIds.has(cid));
    if (missingCols.length > 0) {
      warnings.push(`Missing RAG collection${missingCols.length > 1 ? "s" : ""}: ${missingCols.join(", ")}.`);
    }
  }

  const warnKey = `${preset.id}|${warnings.join("|")}`;
  if (warnings.length > 0 && _presetWarningDismissedForKey !== warnKey) {
    textEl.textContent = warnings.join(" ");
    banner.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
  }
  return warnings;
}

export function updateActivePresetBadge() {
  const badgeWrap = document.getElementById("chat-active-preset-badge");
  const badgeText = document.getElementById("chat-engine-badge-text");
  const preset = getActivePresetObject();
  if (!badgeWrap || !badgeText) return;
  if (!preset) {
    badgeWrap.classList.add("hidden");
    badgeText.textContent = "";
    return;
  }
  const resolvedModel = getResolvedModelForPreset(preset);
  badgeText.textContent = `Preset: ${preset.name} · ${resolvedModel}`;
  badgeWrap.classList.remove("hidden");
}

export function syncPresetFromSession(session, options = {}) {
  const prevPresetId = activePresetId;
  const boundId = session && typeof session.presetId === "string" ? session.presetId.trim() : "";
  const validPreset = boundId ? assistantPresets.find((p) => p && p.id === boundId) || null : null;
  activePresetId = validPreset ? validPreset.id : boundId;
  if (prevPresetId === activePresetId && !validPreset) {
    return;
  }
  _presetWarningDismissedForKey = "";
  try {
    if (activePresetId) {
      localStorage.setItem(ACTIVE_PRESET_STORAGE_KEY, activePresetId);
    } else {
      localStorage.removeItem(ACTIVE_PRESET_STORAGE_KEY);
    }
  } catch { /* ignore */ }
  if (validPreset) {
    const resolvedModel = getResolvedModelForPreset(validPreset);
    __set_activeModel(resolvedModel);
    if (headerModelSelect) {
      const hasOpt = Array.from(headerModelSelect.options).some((o) => o.value === resolvedModel);
      if (hasOpt) {
        headerModelSelect.value = resolvedModel;
      }
    }
  }
  updateActivePresetBadge();
  validateActivePresetResources();
  if (typeof syncCompareModeOptionsAndStatusBar === "function") {
    syncCompareModeOptionsAndStatusBar();
  }
  if (!options.skipRepopulate && prevPresetId !== activePresetId && typeof populateModelSelectors === "function") {
    populateModelSelectors(availableModels || []);
  }
}

export function clearActivePreset(options = {}) {
  if (!activePresetId) return;
  activePresetId = "";
  _presetWarningDismissedForKey = "";
  const activeSession = typeof getActiveSessionObj === "function" ? getActiveSessionObj() : null;
  if (activeSession && activeSession.presetId) {
    activeSession.presetId = "";
    if (!options.skipSessionSave && typeof saveChatSessions === "function") {
      saveChatSessions(activeSession.id);
    }
  }
  try {
    localStorage.removeItem(ACTIVE_PRESET_STORAGE_KEY);
  } catch { /* ignore */ }
  updateActivePresetBadge();
  validateActivePresetResources();
  if (typeof syncCompareModeOptionsAndStatusBar === "function") {
    syncCompareModeOptionsAndStatusBar();
  }
  if (!options.skipRepopulate && typeof populateModelSelectors === "function") {
    populateModelSelectors(availableModels || []);
  }
}

export function selectAssistantPreset(presetId, options = {}) {
  const preset = assistantPresets.find((p) => p && p.id === presetId);
  if (!preset) return;
  activePresetId = preset.id;
  _presetWarningDismissedForKey = "";
  const activeSession = typeof getActiveSessionObj === "function" ? getActiveSessionObj() : null;
  if (activeSession) {
    activeSession.presetId = preset.id;
    if (!options.skipSessionSave && typeof saveChatSessions === "function") {
      saveChatSessions(activeSession.id);
    }
  }
  try {
    localStorage.setItem(ACTIVE_PRESET_STORAGE_KEY, activePresetId);
  } catch { /* ignore */ }

  const resolvedModel = getResolvedModelForPreset(preset);
  __set_activeModel(resolvedModel);
  if (headerModelSelect) {
    const hasOpt = Array.from(headerModelSelect.options).some((o) => o.value === resolvedModel);
    if (hasOpt) {
      headerModelSelect.value = resolvedModel;
    }
  }
  if (typeof closeCustomModelMenu === "function") {
    closeCustomModelMenu({ restoreFocus: options.restoreFocus !== false });
  }
  updateActivePresetBadge();
  validateActivePresetResources();
  if (typeof syncCompareModeOptionsAndStatusBar === "function") {
    syncCompareModeOptionsAndStatusBar();
  }
  if (typeof populateModelSelectors === "function") {
    populateModelSelectors(availableModels || []);
  }
  if (!options.silent && typeof showToast === "function") {
    showToast(`Switched to assistant preset "${preset.name}" (${resolvedModel}).`, "info", "Assistant Preset Active");
  }
}

export async function fetchAssistantPresets() {
  try {
    const res = await fetch(`${API_BASE}/api/presets`);
    if (!res.ok) return;
    const data = await res.json();
    if (!data.success) return;
    const hadPresets = assistantPresets.length > 0 || Boolean(activePresetId);
    assistantPresets = Array.isArray(data.presets) ? data.presets : [];
    const activeSession = typeof getActiveSessionObj === "function" ? getActiveSessionObj() : null;
    if (activeSession && typeof activeSession.presetId === "string" && activeSession.presetId.trim()) {
      activePresetId = activeSession.presetId.trim();
    }
    if (activePresetId && !assistantPresets.some((p) => p && p.id === activePresetId)) {
      activePresetId = "";
      try {
        localStorage.removeItem(ACTIVE_PRESET_STORAGE_KEY);
      } catch { /* ignore */ }
    } else if (activePresetId) {
      const activePreset = getActivePresetObject();
      if (activePreset) {
        __set_activeModel(getResolvedModelForPreset(activePreset));
      }
    }
    updateActivePresetBadge();
    validateActivePresetResources();
    if (typeof populateModelSelectors === "function" && (hadPresets || assistantPresets.length > 0 || activePresetId)) {
      populateModelSelectors(availableModels || []);
    }
  } catch { /* ignore */ }
}

export async function fetchPresetMcpServers() {
  try {
    const res = await fetch(`${API_BASE}/api/mcp/list`);
    if (!res.ok) return presetMcpServersCache;
    const data = await res.json();
    const list = Array.isArray(data.servers) ? data.servers : (Array.isArray(data) ? data : []);
    presetMcpServersCache = list;
  } catch { /* ignore */ }
  return presetMcpServersCache;
}

export function populatePresetModelSelect(selectedModel) {
  const sel = document.getElementById("preset-field-model");
  if (!sel) return;
  const target = String(selectedModel || "auto").trim() || "auto";
  sel.innerHTML = "";

  const grpStrat = document.createElement("optgroup");
  grpStrat.label = "Routing Strategies";
  [
    { value: "auto", label: "Auto (Balanced Routing)" },
    { value: "auto:fast", label: "Fast (Speed Optimized)" },
    { value: "auto:smart", label: "Smart (Deep Reasoning)" },
    { value: "fusion", label: "Fusion (Multi-Model Synthesis)" },
  ].forEach((s) => {
    const opt = document.createElement("option");
    opt.value = s.value;
    opt.textContent = s.label;
    grpStrat.appendChild(opt);
  });
  sel.appendChild(grpStrat);

  if (Array.isArray(availableModels) && availableModels.length > 0) {
    const grpLocal = document.createElement("optgroup");
    grpLocal.label = "Local Models (Ollama / GGUF)";
    availableModels.forEach((m) => {
      if (!m || !m.name) return;
      const opt = document.createElement("option");
      opt.value = m.name;
      opt.textContent = `${m.name} (Local)`;
      grpLocal.appendChild(opt);
    });
    sel.appendChild(grpLocal);
  }

  const cloudProviders = storeCloudProviders || [];
  const cloudOpts = [];
  cloudProviders.forEach((prov) => {
    const hasKeys = (prov.key_count && prov.key_count > 0) || Boolean(prov.zero_key) || Boolean(prov.has_key);
    if (hasKeys && Array.isArray(prov.models)) {
      prov.models.forEach((cm) => {
        cloudOpts.push({ value: cm, label: `${cm} (${prov.name || prov.id})` });
      });
    }
  });
  (storeConfiguredCloudModels || []).forEach((cm) => {
    if (cm && cm.model_name) {
      cloudOpts.push({ value: cm.model_name, label: `${cm.model_name} (Custom Cloud)` });
    }
  });
  if (cloudOpts.length > 0) {
    const grpCloud = document.createElement("optgroup");
    grpCloud.label = "Cloud Models";
    cloudOpts.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.value;
      opt.textContent = c.label;
      grpCloud.appendChild(opt);
    });
    sel.appendChild(grpCloud);
  }

  const allVals = Array.from(sel.options).map((o) => o.value);
  if (!allVals.includes(target)) {
    const missingOpt = document.createElement("option");
    missingOpt.value = target;
    missingOpt.textContent = `${target} (Unavailable — falls back to Auto)`;
    sel.insertBefore(missingOpt, sel.firstChild);
  }
  sel.value = target;
}

export function renderPresetCollectionsChecklist(selectedIds = []) {
  const box = document.getElementById("preset-collections-list");
  if (!box) return;
  const selectedSet = new Set(Array.isArray(selectedIds) ? selectedIds : []);
  const cols = Array.isArray(ragCollections) ? ragCollections : [];
  if (cols.length === 0 && selectedSet.size === 0) {
    box.innerHTML = `<div class="preset-checklist-empty">No RAG collections created yet. Create one in Docs drawer.</div>`;
    return;
  }
  let html = "";
  const seen = new Set();
  cols.forEach((c) => {
    if (!c || !c.id) return;
    seen.add(c.id);
    const checked = selectedSet.has(c.id) ? "checked" : "";
    html += `
      <label class="preset-check-item">
        <input type="checkbox" name="preset_collection_ids" value="${escapeHtml(c.id)}" ${checked} />
        <span>${escapeHtml(c.name || c.id)}</span>
      </label>
    `;
  });
  selectedSet.forEach((cid) => {
    if (!seen.has(cid)) {
      html += `
        <label class="preset-check-item is-disabled-server">
          <input type="checkbox" name="preset_collection_ids" value="${escapeHtml(cid)}" checked />
          <span>${escapeHtml(cid)} (deleted)</span>
        </label>
      `;
    }
  });
  box.innerHTML = html;
}

export function renderPresetMcpChecklist(selectedNames = []) {
  const box = document.getElementById("preset-mcp-list");
  if (!box) return;
  const selectedSet = new Set(Array.isArray(selectedNames) ? selectedNames : []);
  const servers = Array.isArray(presetMcpServersCache) ? presetMcpServersCache : [];
  if (servers.length === 0 && selectedSet.size === 0) {
    box.innerHTML = `<div class="preset-checklist-empty">No MCP servers configured.</div>`;
    return;
  }
  let html = "";
  const seen = new Set();
  servers.forEach((srv) => {
    const name = String(srv?.name || "").trim();
    if (!name) return;
    seen.add(name);
    const enabled = Boolean(srv.enabled);
    const checked = selectedSet.has(name) ? "checked" : "";
    const statusSuffix = enabled ? "" : " (disabled globally)";
    html += `
      <label class="preset-check-item ${enabled ? "" : "is-disabled-server"}">
        <input type="checkbox" name="preset_mcp_server_names" value="${escapeHtml(name)}" ${checked} />
        <span>${escapeHtml(name + statusSuffix)}</span>
      </label>
    `;
  });
  selectedSet.forEach((name) => {
    if (!seen.has(name)) {
      html += `
        <label class="preset-check-item is-disabled-server">
          <input type="checkbox" name="preset_mcp_server_names" value="${escapeHtml(name)}" checked />
          <span>${escapeHtml(name)} (not configured)</span>
        </label>
      `;
    }
  });
  box.innerHTML = html;
}

export async function openPresetEditorDrawer(preset = null, options = {}) {
  const drawer = document.getElementById("preset-editor-drawer");
  if (!drawer) return;

  _presetDrawerReturnFocusEl = options.returnFocusEl || document.activeElement || document.getElementById("btn-new-preset-header");

  if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
    RightDrawerCoordinator.beforeOpen("preset-editor");
  }
  if (typeof setDocumentsDrawerOpen === "function") {
    setDocumentsDrawerOpen(false, { restoreFocus: false });
  }
  if (typeof toggleBranchesDrawer === "function") {
    toggleBranchesDrawer(false, { restoreFocus: false });
  }
  if (typeof setPromptsDrawerOpen === "function") {
    setPromptsDrawerOpen(false, { restoreFocus: false });
  }
  if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.closeDrawer === "function") {
    window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: false });
  }
  if (typeof closeCustomModelMenu === "function") {
    closeCustomModelMenu({ restoreFocus: false });
  }

  const openToken = ++_presetDrawerOpenToken;
  _clearPresetClonedDraftBanner();
  _presetChecklistUserEdits.collections.clear();
  _presetChecklistUserEdits.mcp.clear();

  const isEdit = Boolean(preset && preset.id);
  _setPresetDrawerEditMode(isEdit);

  const errEl = document.getElementById("preset-editor-error");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }

  const picker = document.getElementById("preset-agency-picker");
  const cloneBtn = document.getElementById("btn-preset-clone-agency");
  if (picker) picker.classList.add("hidden");
  if (cloneBtn) cloneBtn.setAttribute("aria-expanded", "false");

  const data = preset || {};
  const idInput = document.getElementById("preset-field-id");
  const agencyInput = document.getElementById("preset-field-source-agency-id");
  const nameInput = document.getElementById("preset-field-name");
  const descInput = document.getElementById("preset-field-description");
  const promptInput = document.getElementById("preset-field-system-prompt");
  const tempInput = document.getElementById("preset-field-temperature");
  const topPInput = document.getElementById("preset-field-top-p");
  const maxTokInput = document.getElementById("preset-field-max-tokens");
  const reasoningSelect = document.getElementById("preset-field-reasoning-effort");

  if (idInput) idInput.value = isEdit ? preset.id : "";
  if (agencyInput) agencyInput.value = String(data.source_agency_id || "");
  if (nameInput) nameInput.value = String(data.name || "");
  if (descInput) descInput.value = String(data.description || "");
  if (promptInput) promptInput.value = String(data.system_prompt || "");
  if (tempInput) tempInput.value = data.temperature !== undefined && data.temperature !== null ? String(data.temperature) : "0.3";
  if (topPInput) topPInput.value = data.top_p !== undefined && data.top_p !== null ? String(data.top_p) : "0.9";
  if (maxTokInput) maxTokInput.value = data.max_tokens !== undefined && data.max_tokens !== null ? String(data.max_tokens) : "";
  if (reasoningSelect) reasoningSelect.value = normalizeReasoningEffort(data.reasoning_effort);
  closePresetImportPreview({ restoreFocus: false });

  _presetChecklistBaseline = {
    collections: Array.isArray(data.collection_ids) ? [...data.collection_ids] : [],
    mcp: Array.isArray(data.mcp_server_names) ? [...data.mcp_server_names] : [],
  };

  populatePresetModelSelect(data.base_model || "auto");
  renderPresetCollectionsChecklist(_presetChecklistBaseline.collections);
  renderPresetMcpChecklist(_presetChecklistBaseline.mcp);

  drawer.classList.remove("collapsed");
  drawer.removeAttribute("inert");
  drawer.setAttribute("aria-hidden", "false");
  const headerNewBtn = document.getElementById("btn-new-preset-header");
  if (headerNewBtn) headerNewBtn.setAttribute("aria-expanded", "true");

  // Refresh collections & MCP servers asynchronously so checklists are always fresh
  _setPresetChecklistSyncing(true);
  Promise.all([
    fetchRagCollections().catch(() => {}),
    fetchPresetMcpServers().catch(() => {}),
  ]).then(() => {
    if (openToken !== _presetDrawerOpenToken || drawer.classList.contains("collapsed")) {
      return;
    }
    _setPresetChecklistSyncing(false);
    const mergedCollections = _computeMergedChecklistSelection(
      _presetChecklistBaseline.collections,
      _presetChecklistUserEdits.collections
    );
    const mergedMcps = _computeMergedChecklistSelection(
      _presetChecklistBaseline.mcp,
      _presetChecklistUserEdits.mcp
    );
    renderPresetCollectionsChecklist(mergedCollections);
    renderPresetMcpChecklist(mergedMcps);
  });

  if (nameInput && typeof nameInput.focus === "function") {
    setTimeout(() => nameInput.focus(), 20);
  }
}

export function closePresetEditorDrawer(options = {}) {
  _cancelPresetAgencyPickerPending();
  const drawer = document.getElementById("preset-editor-drawer");
  if (!drawer) return;
  _presetDrawerOpenToken += 1;
  _setPresetChecklistSyncing(false);
  _clearPresetClonedDraftBanner();
  const wasOpen = !drawer.classList.contains("collapsed");
  const hadFocusInside = drawer.contains(document.activeElement);
  drawer.classList.add("collapsed");
  drawer.setAttribute("inert", "");
  drawer.setAttribute("aria-hidden", "true");
  const picker = document.getElementById("preset-agency-picker");
  const cloneBtn = document.getElementById("btn-preset-clone-agency");
  if (picker) picker.classList.add("hidden");
  if (cloneBtn) cloneBtn.setAttribute("aria-expanded", "false");
  closePresetImportPreview({ restoreFocus: false });
  const headerNewBtn = document.getElementById("btn-new-preset-header");
  if (headerNewBtn) headerNewBtn.setAttribute("aria-expanded", "false");
  if (wasOpen && typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.afterClose === "function") {
    RightDrawerCoordinator.afterClose("preset-editor");
  }
  if (options.restoreFocus !== false && (options.restoreFocus || hadFocusInside)) {
    const toolsBtn = document.getElementById("btn-chat-tools");
    const candidates = [_presetDrawerReturnFocusEl, headerNewBtn, toolsBtn];
    const target = candidates.find(
      (el) =>
        el &&
        document.contains(el) &&
        typeof el.focus === "function" &&
        !el.closest(".hidden") &&
        !el.closest("[inert]")
    );
    if (target) {
      target.focus();
    }
  }
}

export function collectPresetFormPayload() {
  const name = (document.getElementById("preset-field-name")?.value || "").trim();
  const description = (document.getElementById("preset-field-description")?.value || "").trim();
  const base_model = (document.getElementById("preset-field-model")?.value || "auto").trim() || "auto";
  const system_prompt = (document.getElementById("preset-field-system-prompt")?.value || "").trim();
  const rawTemp = document.getElementById("preset-field-temperature")?.value;
  const rawTopP = document.getElementById("preset-field-top-p")?.value;
  const rawMaxTok = (document.getElementById("preset-field-max-tokens")?.value || "").trim();
  const reasoning_effort = normalizeReasoningEffort(document.getElementById("preset-field-reasoning-effort")?.value);
  const source_agency_id = (document.getElementById("preset-field-source-agency-id")?.value || "").trim();

  const collection_ids = Array.from(
    document.querySelectorAll('#preset-collections-list input[name="preset_collection_ids"]:checked')
  ).map((el) => el.value);
  const mcp_server_names = Array.from(
    document.querySelectorAll('#preset-mcp-list input[name="preset_mcp_server_names"]:checked')
  ).map((el) => el.value);

  return {
    name,
    description,
    base_model,
    system_prompt,
    temperature: rawTemp !== "" && rawTemp !== undefined ? Number(rawTemp) : 0.3,
    top_p: rawTopP !== "" && rawTopP !== undefined ? Number(rawTopP) : 0.9,
    max_tokens: rawMaxTok !== "" ? Number(rawMaxTok) : null,
    reasoning_effort,
    collection_ids,
    mcp_server_names,
    source_agency_id,
  };
}

export async function savePresetFromEditor(e) {
  if (e && typeof e.preventDefault === "function") e.preventDefault();
  const errEl = document.getElementById("preset-editor-error");
  const saveBtn = document.getElementById("btn-preset-save");
  const payload = collectPresetFormPayload();
  if (!payload.name) {
    if (errEl) {
      errEl.textContent = "Preset name is required.";
      errEl.classList.remove("hidden");
    }
    document.getElementById("preset-field-name")?.focus();
    return;
  }
  if (errEl) errEl.classList.add("hidden");

  const editId = (document.getElementById("preset-field-id")?.value || "").trim();
  const url = editId ? `${API_BASE}/api/presets/${encodeURIComponent(editId)}` : `${API_BASE}/api/presets`;
  const method = editId ? "PUT" : "POST";

  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = "Saving...";
  }
  try {
    const res = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success || !data.preset) {
      throw new Error(data.error || `Failed to save preset (HTTP ${res.status}).`);
    }
    await fetchAssistantPresets();
    selectAssistantPreset(data.preset.id, { silent: true, restoreFocus: false });
    closePresetEditorDrawer({ restoreFocus: true });
    if (typeof showToast === "function") {
      showToast(
        editId ? `Updated preset "${data.preset.name}".` : `Saved preset "${data.preset.name}".`,
        "success",
        "Assistant Preset Saved"
      );
    }
  } catch (err) {
    if (errEl) {
      errEl.textContent = err.message || "Failed to save preset.";
      errEl.classList.remove("hidden");
    }
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = "Save Preset";
    }
  }
}

export async function duplicatePresetFromEditor() {
  const payload = collectPresetFormPayload();
  if (!payload.name) return;
  payload.name = `${payload.name} (Copy)`.slice(0, 80);
  try {
    const res = await fetch(`${API_BASE}/api/presets`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success || !data.preset) {
      throw new Error(data.error || "Failed to duplicate preset.");
    }
    await fetchAssistantPresets();
    openPresetEditorDrawer(data.preset);
    if (typeof showToast === "function") {
      showToast(`Duplicated preset as "${data.preset.name}".`, "success", "Preset Duplicated");
    }
  } catch (err) {
    const errEl = document.getElementById("preset-editor-error");
    if (errEl) {
      errEl.textContent = err.message || "Failed to duplicate preset.";
      errEl.classList.remove("hidden");
    }
  }
}

export async function deletePresetFromEditor() {
  const editId = (document.getElementById("preset-field-id")?.value || "").trim();
  if (!editId) return;
  const preset = assistantPresets.find((p) => p && p.id === editId);
  const presetName = (preset?.name || document.getElementById("preset-field-name")?.value || editId).trim() || editId;
  if (typeof showPaiConfirm === "function") {
    const ok = await showPaiConfirm({
      title: `Delete Preset "${presetName}"`,
      badge: "Preset",
      badgeTone: "neutral",
      message: `Delete "${presetName}"? Any active chat using it will return to your default model.`,
      safety: "This permanently deletes the preset and its system prompt.",
      confirmText: "Delete Preset",
      cancelText: "Cancel",
      danger: true,
    });
    if (!ok) return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/presets/${encodeURIComponent(editId)}`, {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) {
      throw new Error(data.error || "Failed to delete preset.");
    }
    if (activePresetId === editId) {
      clearActivePreset({ skipRepopulate: true });
    }
    await fetchAssistantPresets();
    closePresetEditorDrawer({ restoreFocus: true });
    if (typeof showToast === "function") {
      showToast(`Deleted preset "${preset?.name || editId}".`, "info", "Preset Deleted");
    }
  } catch (err) {
    const errEl = document.getElementById("preset-editor-error");
    if (errEl) {
      errEl.textContent = err.message || "Failed to delete preset.";
      errEl.classList.remove("hidden");
    }
  }
}

export async function cloneAgencyRoleIntoPresetDrawer(agentId, options = {}) {
  const id = String(agentId || "").trim();
  if (!id) return;
  try {
    const res = await fetch(`${API_BASE}/api/agents/catalog?id=${encodeURIComponent(id)}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success || !data.agent) {
      throw new Error(data.error || `Could not load Agency role "${id}".`);
    }
    const ag = data.agent;
    if (options.switchToChat !== false && typeof switchTab === "function") {
      switchTab("chat");
    }
    if (options.fillInPlace) {
      const idInput = document.getElementById("preset-field-id");
      const nameInput = document.getElementById("preset-field-name");
      const descInput = document.getElementById("preset-field-description");
      const promptInput = document.getElementById("preset-field-system-prompt");
      const agencyInput = document.getElementById("preset-field-source-agency-id");
      const existingEditId = (idInput?.value || "").trim();
      if (existingEditId) {
        _presetPreCloneSnapshot = _capturePresetFormSnapshot();
        const savedPreset = Array.isArray(assistantPresets)
          ? assistantPresets.find((p) => p && p.id === existingEditId)
          : null;
        const originalLabel = savedPreset?.name || _presetPreCloneSnapshot.name || "";
        if (idInput) idInput.value = "";
        _setPresetDrawerEditMode(false);
        _showPresetClonedDraftBanner(originalLabel);
      }
      if (nameInput) nameInput.value = String(ag.name || "").slice(0, 80);
      if (descInput) descInput.value = String(ag.description || "").slice(0, 500);
      if (promptInput) promptInput.value = String(ag.system_prompt || ag.prompt || ag.description || "").slice(0, 8000);
      if (agencyInput) agencyInput.value = String(ag.id || id);
      const picker = document.getElementById("preset-agency-picker");
      const cloneBtn = document.getElementById("btn-preset-clone-agency");
      if (picker) picker.classList.add("hidden");
      if (cloneBtn) cloneBtn.setAttribute("aria-expanded", "false");
      if (nameInput) nameInput.focus();
    } else {
      await openPresetEditorDrawer({
        name: String(ag.name || "").slice(0, 80),
        description: String(ag.description || "").slice(0, 500),
        base_model: "auto",
        system_prompt: String(ag.system_prompt || ag.prompt || ag.description || "").slice(0, 8000),
        temperature: 0.3,
        top_p: 0.9,
        max_tokens: null,
        collection_ids: [],
        mcp_server_names: [],
        source_agency_id: String(ag.id || id),
      });
    }
    if (typeof showToast === "function") {
      showToast(`Loaded "${ag.name}" into Preset Editor. Choose a model and save.`, "info", "Cloned from Agency");
    }
  } catch (err) {
    if (typeof showToast === "function") {
      showToast(err.message || "Failed to clone Agency role.", "error");
    }
  }
}

let _presetAgencyPickerFetchSeq = 0;
let _presetAgencyPickerAbortController = null;

function _cancelPresetAgencyPickerPending() {
  cancelDebouncedSearchInput("preset-agency-picker-search");
  _presetAgencyPickerFetchSeq += 1;
  if (_presetAgencyPickerAbortController) {
    try {
      _presetAgencyPickerAbortController.abort();
    } catch { /* ignore */ }
    _presetAgencyPickerAbortController = null;
  }
}

export async function renderPresetAgencyPickerList(query = "") {
  const listEl = document.getElementById("preset-agency-picker-list");
  if (!listEl) return;
  const reqSeq = ++_presetAgencyPickerFetchSeq;
  if (_presetAgencyPickerAbortController) {
    try {
      _presetAgencyPickerAbortController.abort();
    } catch { /* ignore */ }
    _presetAgencyPickerAbortController = null;
  }
  let items = [];
  if (typeof getFilteredAgencyAgents === "function" && Array.isArray(agencyCatalog) && agencyCatalog.length > 0) {
    items = getFilteredAgencyAgents(query, "all", 25);
  } else {
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    _presetAgencyPickerAbortController = controller;
    try {
      const fetchOpts = controller ? { signal: controller.signal } : undefined;
      const res = await fetch(`${API_BASE}/api/agents/catalog?q=${encodeURIComponent(query)}&limit=25`, fetchOpts);
      if (reqSeq !== _presetAgencyPickerFetchSeq) return;
      const data = await res.json().catch(() => ({}));
      if (reqSeq !== _presetAgencyPickerFetchSeq) return;
      if (data.success && Array.isArray(data.agents)) {
        items = data.agents;
      }
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (reqSeq !== _presetAgencyPickerFetchSeq) return;
    } finally {
      if (_presetAgencyPickerAbortController === controller) {
        _presetAgencyPickerAbortController = null;
      }
    }
  }
  if (reqSeq !== _presetAgencyPickerFetchSeq) return;
  listEl.textContent = "";
  if (!items.length) {
    const emptyEl = document.createElement("div");
    emptyEl.className = "preset-checklist-empty";
    emptyEl.textContent = "No matching Agency roles found.";
    if (emptyEl.dataset) emptyEl.dataset.a11yEnhanced = "true";
    listEl.appendChild(emptyEl);
    return;
  }
  const setSelectedAgencyOption = (targetBtn) => {
    listEl.querySelectorAll(".preset-agency-option").forEach((el) => {
      el.setAttribute("aria-selected", el === targetBtn ? "true" : "false");
    });
  };
  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  const target = frag || listEl;
  items.forEach((ag, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "preset-agency-option";
    btn.setAttribute("role", "option");
    btn.setAttribute("aria-selected", idx === 0 ? "true" : "false");
    btn.tabIndex = idx === 0 ? 0 : -1;
    btn.setAttribute("data-agency-id", String(ag.id || ""));
    if (btn.dataset) btn.dataset.a11yEnhanced = "true";

    const nameSpan = document.createElement("span");
    nameSpan.textContent = String(ag.name || "");
    const subSpan = document.createElement("span");
    subSpan.className = "preset-agency-option-sub";
    subSpan.textContent = `@${String(ag.short_alias || ag.id || "")} · ${String(ag.division || "")}`;
    btn.appendChild(nameSpan);
    btn.appendChild(subSpan);

    btn.addEventListener("click", () => {
      setSelectedAgencyOption(btn);
      if (listEl._rovingListboxController) {
        listEl._rovingListboxController.sync(btn);
      }
      cloneAgencyRoleIntoPresetDrawer(btn.getAttribute("data-agency-id"), {
        switchToChat: false,
        fillInPlace: true,
      });
    });
    target.appendChild(btn);
  });
  if (frag) listEl.appendChild(frag);
  if (
    !listEl._rovingListboxController &&
    window.HugurKeyboardMenu &&
    typeof window.HugurKeyboardMenu.createRovingListboxController === "function"
  ) {
    listEl._rovingListboxController = window.HugurKeyboardMenu.createRovingListboxController({
      listbox: listEl,
      optionSelector: ".preset-agency-option",
      onSelect: (optEl) => {
        setSelectedAgencyOption(optEl);
      },
      onActivate: (optEl) => {
        setSelectedAgencyOption(optEl);
        cloneAgencyRoleIntoPresetDrawer(optEl.getAttribute("data-agency-id"), {
          switchToChat: false,
          fillInPlace: true,
        });
      },
    });
  } else if (listEl._rovingListboxController) {
    listEl._rovingListboxController.sync();
  }
}

export const _presetImportState = {
  items: [],
  conflictMode: "skip",
  maxItems: 100,
  returnFocusEl: null,
};

export function _slugifyPresetFilename(name) {
  const cleaned = String(name || "preset")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  return cleaned || "preset";
}

export async function exportAssistantPresetsJson(presetId = null) {
  const id = String(presetId || "").trim();
  const url = id
    ? `${API_BASE}/api/presets/export?id=${encodeURIComponent(id)}`
    : `${API_BASE}/api/presets/export`;
  try {
    const res = await fetch(url);
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success || !Array.isArray(data.presets)) {
      throw new Error(data.error || `Failed to export presets (HTTP ${res.status}).`);
    }
    const envelope = {
      schema_version: data.schema_version || 1,
      format: data.format || "hugur-assistant-presets",
      presets: data.presets,
    };
    const dateStamp = new Date().toISOString().slice(0, 10);
    const filename =
      id && data.presets[0]?.name
        ? `hugur-preset-${_slugifyPresetFilename(data.presets[0].name)}-${dateStamp}.json`
        : `hugur-presets-${dateStamp}.json`;
    const blob = new Blob([JSON.stringify(envelope, null, 2)], {
      type: "application/json",
    });
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(objUrl);
    if (typeof showToast === "function") {
      const count = data.presets.length;
      showToast(
        id && data.presets[0]?.name
          ? `Exported preset "${data.presets[0].name}" as JSON.`
          : `Exported ${count} ${count === 1 ? "assistant preset" : "assistant presets"} as JSON.`,
        "success",
        "Export Presets"
      );
    }
  } catch (err) {
    if (typeof showToast === "function") {
      showToast(err.message || "Failed to export presets.", "error", "Export Presets");
    }
  }
}

export function _mapSinglePresetImportEntry(entry) {
  if (!entry || typeof entry !== "object" || Array.isArray(entry)) return null;
  const meta = entry.meta && typeof entry.meta === "object" ? entry.meta : {};
  const params = entry.params && typeof entry.params === "object" ? entry.params : {};
  const infParams = entry.inference_params && typeof entry.inference_params === "object" ? entry.inference_params : {};
  const loadParams = entry.load_params && typeof entry.load_params === "object" ? entry.load_params : {};

  const opFields = {};
  if (entry.operation && typeof entry.operation === "object" && Array.isArray(entry.operation.fields)) {
    entry.operation.fields.forEach((f) => {
      if (f && typeof f === "object" && typeof f.key === "string") {
        opFields[f.key] = f.value;
      }
    });
  }

  const firstPresent = (...vals) => {
    for (const v of vals) {
      if (v !== undefined && v !== null && v !== "") return v;
    }
    return null;
  };

  const rawName = firstPresent(entry.name, entry.title, entry.id);
  const name = String(rawName || "").trim().slice(0, 80);
  if (!name) return null;

  const description = String(firstPresent(entry.description, meta.description, entry.summary) || "").trim().slice(0, 500);
  const base_model = String(
    firstPresent(entry.base_model, entry.base_model_id, entry.model, opFields["llm.modelKey"], loadParams.model) || "auto"
  ).trim().slice(0, 160) || "auto";
  const system_prompt = String(
    firstPresent(
      entry.system_prompt,
      params.system,
      params.system_prompt,
      infParams.pre_prompt,
      infParams.system_prompt,
      opFields["llm.prediction.systemPrompt"],
      entry.system
    ) || ""
  ).trim().slice(0, 8000);

  const rawTemp = firstPresent(entry.temperature, params.temperature, infParams.temperature, opFields["llm.prediction.temperature"]);
  const tempNum = rawTemp !== null ? Number(rawTemp) : 0.3;
  const temperature = Number.isFinite(tempNum) ? Math.max(0, Math.min(2, tempNum)) : 0.3;

  const rawTopP = firstPresent(entry.top_p, params.top_p, infParams.top_p, opFields["llm.prediction.topPSampling"]);
  const topPNum = rawTopP !== null ? Number(rawTopP) : 0.9;
  const top_p = Number.isFinite(topPNum) && topPNum > 0 ? Math.min(1, topPNum) : 0.9;

  const rawMaxTok = firstPresent(
    entry.max_tokens,
    params.max_tokens,
    params.num_predict,
    infParams.max_tokens,
    infParams.max_predicted_tokens,
    infParams.n_predict,
    opFields["llm.prediction.maxPredictedTokens"]
  );
  let max_tokens = null;
  if (rawMaxTok !== null) {
    const n = Number(rawMaxTok);
    if (Number.isFinite(n) && n > 0) {
      max_tokens = Math.min(131072, Math.floor(n));
    }
  }

  const rawReasoningEffort = firstPresent(
    entry.reasoning_effort,
    params.reasoning_effort,
    infParams.reasoning_effort,
    opFields["llm.prediction.reasoningEffort"]
  );
  const reasoning_effort = normalizeReasoningEffort(rawReasoningEffort);

  const colSet = new Set();
  if (Array.isArray(entry.collection_ids)) {
    entry.collection_ids.forEach((c) => {
      const s = String(c || "").trim().slice(0, 120);
      if (s && colSet.size < 64) colSet.add(s);
    });
  } else if (Array.isArray(meta.knowledge)) {
    meta.knowledge.forEach((k) => {
      const ref = typeof k === "string" ? k : (k && typeof k === "object" ? (k.id || k.collection_name || k.name) : "");
      const s = String(ref || "").trim().slice(0, 120);
      if (s && colSet.size < 64) colSet.add(s);
    });
  }

  const mcpSet = new Set();
  if (Array.isArray(entry.mcp_server_names)) {
    entry.mcp_server_names.forEach((m) => {
      const s = String(m || "").trim().slice(0, 120);
      if (s && mcpSet.size < 64) mcpSet.add(s);
    });
  }

  return {
    name,
    description,
    base_model,
    system_prompt,
    temperature,
    top_p,
    max_tokens,
    reasoning_effort,
    collection_ids: Array.from(colSet),
    mcp_server_names: Array.from(mcpSet),
    source_agency_id: String(entry.source_agency_id || "").trim().slice(0, 120),
  };
}

export function parsePresetImportFilePayload(parsed) {
  let rawList = null;
  if (Array.isArray(parsed)) {
    rawList = parsed;
  } else if (parsed && typeof parsed === "object") {
    if (Array.isArray(parsed.presets)) {
      rawList = parsed.presets;
    } else if (Array.isArray(parsed.models)) {
      rawList = parsed.models;
    } else if (Array.isArray(parsed.data)) {
      rawList = parsed.data;
    } else if (
      "name" in parsed ||
      "id" in parsed ||
      "system_prompt" in parsed ||
      "base_model" in parsed ||
      "base_model_id" in parsed ||
      "params" in parsed ||
      "inference_params" in parsed ||
      "operation" in parsed
    ) {
      rawList = [parsed];
    }
  }
  if (!Array.isArray(rawList)) {
    return { error: "Unsupported JSON format. Expected HUGUR, Open WebUI, or LM Studio preset JSON." };
  }
  if (rawList.length > _presetImportState.maxItems) {
    return { error: `Import exceeds maximum of ${_presetImportState.maxItems} presets per upload.` };
  }
  const normalized = [];
  rawList.forEach((entry) => {
    const mapped = _mapSinglePresetImportEntry(entry);
    if (mapped) normalized.push(mapped);
  });
  if (normalized.length === 0) {
    return { error: "No valid assistant presets found in the selected JSON file." };
  }
  return { items: normalized };
}

export function _computePresetImportWarnings(item) {
  const warnings = [];
  const boundCols = Array.isArray(item.collection_ids) ? item.collection_ids : [];
  if (boundCols.length > 0 && Array.isArray(ragCollections)) {
    const validCols = new Set(ragCollections.map((c) => c && c.id).filter(Boolean));
    const missingCols = boundCols.filter((cid) => !validCols.has(cid));
    if (missingCols.length > 0) {
      warnings.push(
        `Missing RAG collection${missingCols.length > 1 ? "s" : ""}: ${missingCols.join(", ")}`
      );
    }
  }

  const boundModel = String(item.base_model || "auto").trim() || "auto";
  const modelsLoaded = Array.isArray(availableModels) && (availableModels.length > 0 || modelsHydratedOnce);
  if (boundModel.toLowerCase() !== "auto" && modelsLoaded && !isModelAvailableForPreset(boundModel)) {
    warnings.push(`Model ${boundModel} not installed, will use Auto`);
  }

  const boundMcps = Array.isArray(item.mcp_server_names) ? item.mcp_server_names : [];
  if (boundMcps.length > 0 && Array.isArray(presetMcpServersCache)) {
    const knownMcps = new Set(presetMcpServersCache.map((s) => String(s?.name || "").trim()).filter(Boolean));
    const missingMcps = boundMcps.filter((m) => !knownMcps.has(m));
    if (missingMcps.length > 0) {
      warnings.push(
        `Missing MCP server${missingMcps.length > 1 ? "s" : ""}: ${missingMcps.join(", ")}`
      );
    }
  }
  return warnings;
}

export function _createWarningTriangleIcon() {
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "13");
  svg.setAttribute("height", "13");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svgNS, "path");
  path.setAttribute("d", "M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z");
  const l1 = document.createElementNS(svgNS, "line");
  l1.setAttribute("x1", "12");
  l1.setAttribute("y1", "9");
  l1.setAttribute("x2", "12");
  l1.setAttribute("y2", "13");
  const l2 = document.createElementNS(svgNS, "line");
  l2.setAttribute("x1", "12");
  l2.setAttribute("y1", "17");
  l2.setAttribute("x2", "12.01");
  l2.setAttribute("y2", "17");
  svg.appendChild(path);
  svg.appendChild(l1);
  svg.appendChild(l2);
  return svg;
}

function closePresetImportPreview(options = {}) {
  _presetImportState.items = [];
  const panel = document.getElementById("preset-import-preview-panel");
  const form = document.getElementById("preset-editor-form");
  const errEl = document.getElementById("preset-import-error");
  const drawer = document.getElementById("preset-editor-drawer");
  const wasOpen = Boolean(panel && !panel.classList.contains("hidden"));
  const hadFocusInside = Boolean(panel && panel.contains(document.activeElement));
  if (panel) panel.classList.add("hidden");
  if (form) {
    form.classList.remove("is-import-preview-open");
    form.removeAttribute("inert");
    form.removeAttribute("aria-hidden");
  }
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  const returnFocusEl = _presetImportState.returnFocusEl;
  _presetImportState.returnFocusEl = null;
  const shouldRestore =
    options.restoreFocus !== false &&
    (options.restoreFocus === true || wasOpen || hadFocusInside);
  if (shouldRestore && drawer && !drawer.classList.contains("collapsed")) {
    const btnImportJson = document.getElementById("btn-preset-import-json");
    const closeDrawerBtn = document.getElementById("btn-close-preset-drawer");
    const candidates = [returnFocusEl, btnImportJson, closeDrawerBtn];
    const target = candidates.find(
      (el) =>
        el &&
        document.contains(el) &&
        typeof el.focus === "function" &&
        !el.disabled &&
        !el.closest(".hidden") &&
        !el.closest("[inert]")
    );
    if (target) {
      target.focus();
    }
  }
}

export function renderPresetImportPreview() {
  const panel = document.getElementById("preset-import-preview-panel");
  const summaryEl = document.getElementById("preset-import-summary");
  const listEl = document.getElementById("preset-import-list");
  const confirmBtn = document.getElementById("btn-preset-import-confirm");
  const form = document.getElementById("preset-editor-form");
  if (!panel || !listEl) return;

  const items = _presetImportState.items || [];
  if (items.length === 0) {
    closePresetImportPreview({ restoreFocus: false });
    return;
  }

  const existingNames = new Set(
    (assistantPresets || []).map((p) => String(p?.name || "").trim().toLowerCase()).filter(Boolean)
  );
  const seenInBatch = new Set();
  const mode = _presetImportState.conflictMode || "skip";

  let newCount = 0;
  let existingCount = 0;
  listEl.innerHTML = "";

  items.forEach((item) => {
    const key = item.name.trim().toLowerCase();
    const isExisting = existingNames.has(key) || seenInBatch.has(key);
    seenInBatch.add(key);
    if (isExisting) {
      existingCount += 1;
    } else {
      newCount += 1;
    }

    const row = document.createElement("div");
    row.className = `preset-import-row${isExisting ? " is-existing" : ""}`;

    const topRow = document.createElement("div");
    topRow.className = "preset-import-row-top";

    const nameSpan = document.createElement("span");
    nameSpan.className = "preset-import-row-name";
    nameSpan.textContent = item.name;
    nameSpan.title = item.name;

    const badge = document.createElement("span");
    badge.className = `preset-import-badge${isExisting ? " is-existing" : ""}`;
    if (!isExisting) {
      badge.textContent = "New";
    } else if (mode === "overwrite") {
      badge.textContent = "Overwrite";
    } else if (mode === "rename") {
      badge.textContent = "Rename";
    } else {
      badge.textContent = "Name exists";
    }

    topRow.appendChild(nameSpan);
    topRow.appendChild(badge);
    row.appendChild(topRow);

    const reasoningEffort = normalizeReasoningEffort(item.reasoning_effort);
    if (reasoningEffort !== "auto") {
      const metaRow = document.createElement("div");
      metaRow.className = "preset-import-row-meta";
      const reasoningTag = document.createElement("span");
      reasoningTag.className = "preset-import-meta-tag";
      const effortLabel = PRESET_REASONING_EFFORT_LABELS[reasoningEffort] || reasoningEffort;
      reasoningTag.textContent = `Reasoning: ${effortLabel}`;
      metaRow.appendChild(reasoningTag);
      row.appendChild(metaRow);
    }

    const warnings = _computePresetImportWarnings(item);
    warnings.forEach((msg) => {
      const warnDiv = document.createElement("div");
      warnDiv.className = "preset-import-warning";
      warnDiv.appendChild(_createWarningTriangleIcon());
      const warnText = document.createElement("span");
      warnText.textContent = msg;
      warnDiv.appendChild(warnText);
      row.appendChild(warnDiv);
    });

    listEl.appendChild(row);
  });

  if (summaryEl) {
    window.HugurA11y?.setStatusBanner?.(summaryEl, { isError: false });
    summaryEl.textContent = `${newCount} new · ${existingCount} existing`;
  }

  const conflictGroup = document.getElementById("preset-conflict-mode-group");
  document.querySelectorAll("#preset-conflict-mode-group .preset-conflict-option").forEach((btn) => {
    const isActive = btn.getAttribute("data-conflict-mode") === mode;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-checked", isActive ? "true" : "false");
    btn.setAttribute("tabindex", isActive ? "0" : "-1");
  });
  conflictGroup?._rovingRadioController?.sync();

  const actionableCount = mode === "skip" ? newCount : items.length;
  if (confirmBtn) {
    confirmBtn.disabled = actionableCount === 0;
    confirmBtn.textContent =
      actionableCount === 0
        ? "Nothing to Import"
        : `Import ${actionableCount} ${actionableCount === 1 ? "Preset" : "Presets"}`;
  }

  panel.classList.remove("hidden");
  if (form) {
    form.classList.add("is-import-preview-open");
    form.setAttribute("inert", "");
    form.setAttribute("aria-hidden", "true");
  }
}

function openPresetImportPreview(items, options = {}) {
  const drawer = document.getElementById("preset-editor-drawer");
  const activeEl = document.activeElement;
  const btnImportJson = document.getElementById("btn-preset-import-json");
  const candidateActive =
    activeEl &&
    drawer &&
    drawer.contains(activeEl) &&
    activeEl !== document.body &&
    !activeEl.closest("#preset-import-preview-panel") &&
    !activeEl.closest(".hidden") &&
    !activeEl.closest("[inert]")
      ? activeEl
      : null;
  _presetImportState.returnFocusEl =
    options.returnFocusEl || candidateActive || btnImportJson || null;
  _presetImportState.items = Array.isArray(items) ? items : [];
  _presetImportState.conflictMode = "skip";
  const errEl = document.getElementById("preset-import-error");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  renderPresetImportPreview();
  const scrollWrap = document.querySelector("#preset-editor-drawer .preset-drawer-scroll");
  if (scrollWrap) scrollWrap.scrollTop = 0;
  const panel = document.getElementById("preset-import-preview-panel");
  if (panel && !panel.classList.contains("hidden")) {
    const confirmBtn = document.getElementById("btn-preset-import-confirm");
    const activeRadio = document.querySelector(
      '#preset-conflict-mode-group .preset-conflict-option[aria-checked="true"]'
    );
    const cancelBtn = document.getElementById("btn-preset-import-cancel");
    const focusTarget =
      (confirmBtn && !confirmBtn.disabled ? confirmBtn : null) ||
      activeRadio ||
      cancelBtn;
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus();
    }
  }
}

export async function confirmPresetImport() {
  const items = _presetImportState.items;
  if (!Array.isArray(items) || items.length === 0) return;
  const confirmBtn = document.getElementById("btn-preset-import-confirm");
  const errEl = document.getElementById("preset-import-error");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  if (confirmBtn) {
    confirmBtn.disabled = true;
    confirmBtn.textContent = "Importing...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/presets/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        presets: items,
        conflict_mode: _presetImportState.conflictMode || "skip",
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) {
      throw new Error(data.error || `Import failed (HTTP ${res.status}).`);
    }
    closePresetImportPreview({ restoreFocus: true });
    await fetchAssistantPresets();
    const parts = [];
    if (data.created) parts.push(`${data.created} created`);
    if (data.overwritten) parts.push(`${data.overwritten} overwritten`);
    if (data.renamed) parts.push(`${data.renamed} renamed`);
    if (data.skipped) parts.push(`${data.skipped} skipped`);
    const summary = parts.length > 0 ? parts.join(", ") : `${Number(data.imported || 0)} imported`;
    if (typeof showToast === "function") {
      showToast(`Preset import complete: ${summary}.`, "success", "Import Presets");
    }
  } catch (err) {
    if (errEl) {
      errEl.textContent = err.message || "Failed to import presets.";
      errEl.classList.remove("hidden");
    }
    if (typeof showToast === "function") {
      showToast(err.message || "Failed to import presets.", "error", "Import Presets");
    }
    renderPresetImportPreview();
  }
}

export function initAssistantPresets() {
  const drawer = document.getElementById("preset-editor-drawer");
  if (!drawer || drawer._wiredPresets) return;
  drawer._wiredPresets = true;

  document.getElementById("btn-new-preset-header")?.addEventListener("click", (e) => {
    const triggerEl = e.currentTarget;
    if (typeof closeChatToolsMenu === "function") {
      closeChatToolsMenu({ restoreFocus: false });
    }
    openPresetEditorDrawer(null, { returnFocusEl: triggerEl });
  });
  document.getElementById("btn-close-preset-drawer")?.addEventListener("click", () => {
    closePresetEditorDrawer({ restoreFocus: true });
  });
  document.getElementById("btn-edit-active-preset")?.addEventListener("click", (e) => {
    const preset = getActivePresetObject();
    if (preset) openPresetEditorDrawer(preset, { returnFocusEl: e.currentTarget });
  });
  document.getElementById("btn-clear-active-preset")?.addEventListener("click", () => {
    clearActivePreset();
  });
  document.getElementById("btn-preset-warning-edit")?.addEventListener("click", (e) => {
    const preset = getActivePresetObject();
    if (preset) openPresetEditorDrawer(preset, { returnFocusEl: e.currentTarget });
  });
  document.getElementById("btn-preset-warning-dismiss")?.addEventListener("click", () => {
    const preset = getActivePresetObject();
    const textEl = document.getElementById("chat-preset-warning-text");
    if (preset && textEl) {
      _presetWarningDismissedForKey = `${preset.id}|${textEl.textContent}`;
    }
    document.getElementById("chat-preset-warning-banner")?.classList.add("hidden");
  });
  document.getElementById("preset-editor-form")?.addEventListener("submit", savePresetFromEditor);
  document.getElementById("btn-preset-revert-clone")?.addEventListener("click", revertPresetClonedDraft);
  document.getElementById("preset-collections-list")?.addEventListener("change", (e) => {
    const input = e.target;
    if (input && input.matches && input.matches('input[type="checkbox"][name="preset_collection_ids"]')) {
      _presetChecklistUserEdits.collections.set(input.value, Boolean(input.checked));
    }
  });
  document.getElementById("preset-mcp-list")?.addEventListener("change", (e) => {
    const input = e.target;
    if (input && input.matches && input.matches('input[type="checkbox"][name="preset_mcp_server_names"]')) {
      _presetChecklistUserEdits.mcp.set(input.value, Boolean(input.checked));
    }
  });
  document.getElementById("btn-preset-delete")?.addEventListener("click", deletePresetFromEditor);
  document.getElementById("btn-preset-duplicate")?.addEventListener("click", duplicatePresetFromEditor);
  document.getElementById("btn-preset-export-single")?.addEventListener("click", () => {
    const editId = (document.getElementById("preset-field-id")?.value || "").trim();
    if (editId) exportAssistantPresetsJson(editId);
  });
  document.getElementById("btn-preset-export-all")?.addEventListener("click", () => {
    exportAssistantPresetsJson(null);
  });

  const btnImportJson = document.getElementById("btn-preset-import-json");
  const importFileInput = document.getElementById("preset-import-file-input");
  if (btnImportJson && importFileInput) {
    btnImportJson.addEventListener("click", () => {
      importFileInput.value = "";
      importFileInput.click();
    });
    importFileInput.addEventListener("change", async () => {
      const file = importFileInput.files && importFileInput.files[0];
      if (!file) return;
      try {
        const text = await file.text();
        const parsed = JSON.parse(text);
        const result = parsePresetImportFilePayload(parsed);
        if (result.error) {
          if (typeof showToast === "function") {
            showToast(result.error, "error", "Import Presets");
          }
          return;
        }
        await Promise.all([
          fetchRagCollections().catch(() => {}),
          fetchPresetMcpServers().catch(() => {}),
        ]);
        openPresetImportPreview(result.items, { returnFocusEl: btnImportJson });
      } catch {
        if (typeof showToast === "function") {
          showToast("Invalid JSON file. Please select a valid preset JSON export.", "error", "Import Presets");
        }
      }
    });
  }

  const conflictGroup = document.getElementById("preset-conflict-mode-group");
  if (conflictGroup) {
    const selectPresetConflictMode = (btn) => {
      if (!btn) return;
      const nextMode = btn.getAttribute("data-conflict-mode") || "skip";
      if (["skip", "overwrite", "rename"].includes(nextMode)) {
        _presetImportState.conflictMode = nextMode;
        renderPresetImportPreview();
      }
    };
    conflictGroup.querySelectorAll(".preset-conflict-option").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectPresetConflictMode(btn);
      });
    });
    if (
      window.HugurKeyboardMenu &&
      typeof window.HugurKeyboardMenu.createRovingRadiogroupController === "function"
    ) {
      conflictGroup._rovingRadioController =
        window.HugurKeyboardMenu.createRovingRadiogroupController({
          group: conflictGroup,
          radioSelector: ".preset-conflict-option",
          onSelect: (btn) => selectPresetConflictMode(btn),
        });
    }
  }

  document.getElementById("btn-preset-import-cancel")?.addEventListener("click", () => {
    closePresetImportPreview({ restoreFocus: true });
  });
  document.getElementById("btn-preset-import-confirm")?.addEventListener("click", () => {
    confirmPresetImport();
  });

  const cloneAgencyBtn = document.getElementById("btn-preset-clone-agency");
  const agencyPicker = document.getElementById("preset-agency-picker");
  const agencySearch = document.getElementById("preset-agency-picker-search");
  if (cloneAgencyBtn && agencyPicker) {
    cloneAgencyBtn.addEventListener("click", () => {
      const willOpen = agencyPicker.classList.contains("hidden");
      _cancelPresetAgencyPickerPending();
      agencyPicker.classList.toggle("hidden", !willOpen);
      cloneAgencyBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      if (willOpen) {
        if (agencySearch) agencySearch.value = "";
        renderPresetAgencyPickerList("");
        agencySearch?.focus();
      }
    });
  }
  if (agencySearch) {
    bindDebouncedSearchInput(agencySearch, () => {
      renderPresetAgencyPickerList(agencySearch.value);
    });
  }

  drawer.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !drawer.classList.contains("collapsed")) {
      e.preventDefault();
      e.stopPropagation();
      const previewPanel = document.getElementById("preset-import-preview-panel");
      if (previewPanel && !previewPanel.classList.contains("hidden")) {
        closePresetImportPreview({ restoreFocus: true });
        return;
      }
      closePresetEditorDrawer({ restoreFocus: true });
    }
  });

  fetchAssistantPresets();
}

// Cross-module state setters
export function __set_activePresetId(next) {
  activePresetId = next;
  return activePresetId;
}
export function __set_assistantPresets(next) {
  assistantPresets = next;
  return assistantPresets;
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("preset-editor", {
    autoCollapseHistory: true,
    isOpen: () => {
      const el = document.getElementById("preset-editor-drawer");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof closePresetEditorDrawer === "function") {
        closePresetEditorDrawer({ restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}
