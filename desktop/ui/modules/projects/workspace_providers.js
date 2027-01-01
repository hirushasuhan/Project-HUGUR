// HUGUR Studio ES Module: projects/workspace_providers.js
import { onDomReady } from "../compat/globals.js";
import {
  AriaTabController,
  BridgeConnectionStore,
  SVG_ICONS,
  antigravityLog,
  btnBrowseProjFolder,
  btnCloseProjectsWorkspacesDrawer,
  btnEmptyBrowseFolder,
  btnNewFile,
  btnRefreshFiles,
  btnRetryOpenFile,
  btnRunTeam,
  btnSaveFile,
  btnToggleFileTree,
  btnToggleProjectsWorkspacesDrawer,
  btnToggleProjectsWorkspacesLabel,
  chatInput,
  codeEditorTextarea,
  createProjectForm,
  editorSplitBody,
  fetchBridgeJson,
  fileTreeContainer,
  formatPanelErrorMessage,
  headerModelSelect,
  headerProjectSelect,
  messagesList,
  preflightModal,
  projNameInput,
  projPathInput,
  projectEditorState,
  projectsListContainer,
  projectsWorkspacesDrawer,
  projectsWorkspacesDrawerBackdrop,
  renderPanelErrorState,
  savedProjectsCount,
  toggleInternet,
} from "../client/bridge.js";
import {
  _coworkFallbackPoller,
  _sseConnected,
  _supervisorPoller,
  createVisibilityDomTimer,
  invokeTauri,
  isAppWindowHidden,
  isInternetOnline,
  openOnlineConsentModal,
  registerVisibilityListener,
  renderAccessibleIconButtonHtml,
  showToast,
  switchTab,
  updateAttachmentCapabilities,
  updateChatPlaceholderForActiveModel,
} from "../client/lifecycle.js";
import {
  _coworkTasksById,
  _escapeActiveRunsSelector,
  captureActiveRunsFocusState,
  loadCoworkTasks,
  restoreActiveRunsFocusState,
  sanitizeActiveRunsDomId,
} from "../cowork/cowork_controller.js";
import { refreshRuntimeDiagnosticsSummary } from "../diagnostics/health_logs.js";
import {
  __set_activeModel,
  activeDownloadBytes,
  activeDownloadPct,
  activeDownloadSpeed,
  activeDownloadStatus,
  activeDownloadingModelTag,
  activeModel,
  availableModels,
  cancelActiveDownload,
  getModelCategoryBadge,
  hwFitCache,
  isDownloadPaused,
  isModelDownloading,
  normalizeFitModelKey,
  openApiKeyModal,
  openRemoveKeyModal,
  populateModelSelectors,
  pullModel,
  refreshHardwareFitCache,
  renderHardwareReadinessSummary,
  renderInstalledModels,
  setupHardwareReadinessControls,
  startModelDownload,
  switchModel,
  updateTriggerLabel,
  updateVirtualModelsBarActive,
} from "../models/hardware_fit.js";
import {
  __set__activeHwProfile,
  __set__hwProfileInitialized,
  _activeHwProfile,
  applyFitMatrixRows,
  syncHardwareProfileSelects,
} from "../models/header_memory.js";
import { DisclosureOverlayController, RightDrawerCoordinator } from "../ui/drawers.js";
import { ensureOfficePolling, invalidateSkillsCache, renderTeamRoster } from "../office/virtual_office.js";
import {
  __set_activeProjectFiles,
  __set_activeProjectFilesPath,
  __set_projectEditorLoadSeq,
  announceProjectEditorState,
  confirmProjectEditorTransition,
  deleteProject,
  ensureActiveProjectFilesLoaded,
  findMatchingWorkspaceFile,
  loadProjectFiles,
  normalizeWorkspaceRelPath,
  openProjectFile,
  projectEditorLoadSeq,
  resetProjectEditorState,
  saveCurrentProjectFile,
  showPaiConfirm,
  showPaiModal,
  showPaiPrompt,
  syncProjectEditorUI,
  updateActiveProjectUI,
} from "../security/trust_drawer.js";
import { callIfLoaded } from "../core/feature_loader.js";
import { showPreflightModal, switchSettingsCategoryTab } from "../settings/preflight_runtime.js";
import { escapeHtml } from "../chat/renderer.js";
import { API_BASE, sanitizeUrl } from "../state/store.js";
import {
  __set_activeProjectName,
  __set_activeProjectPath,
  __set_projectsData,
  activeProjectName,
  activeProjectPath,
  pathsMatch,
  projectsData,
} from "../chat/renderer.js";

export let _detectedPlatformOs = "unknown";


export async function loadCloudModels() {
  const res = await fetchBridgeJson("/api/cloud/config");
  if (res.ok && res.data) {
    const data = res.data;
    BridgeConnectionStore.clearFailedPanel("cloud-models");
    let providersArr = [];
    if (data.providers) {
      providersArr = Array.isArray(data.providers)
        ? data.providers
        : Object.entries(data.providers).map(([k, v]) => ({ id: k, ...v }));
      window.__cloudProviders = providersArr;
      window.__cloudHealth = data.health;
      renderCloudProvidersHub(data.providers, data.active_model, data.health);
    }
    const customList = data.configured_models || [];
    window.__configuredCloudModels = customList;
    window.__trustedLoopbackPorts = Array.isArray(data.trusted_loopback_ports)
      ? data.trusted_loopback_ports
      : [];
    window.__allowedLoopbackPorts = Array.isArray(data.allowed_loopback_ports)
      ? data.allowed_loopback_ports
      : [11434, 3001, 1234, 1337, 8000, 8080, 10000];
    renderConfiguredCloudModels(customList, data.active_model, providersArr);

    populateModelSelectors(availableModels);
    updateAttachmentCapabilities();
    if (window.__lastTeamRosterState) {
      renderTeamRoster(window.__lastTeamRosterState.roster, window.__lastTeamRosterState.availableModels);
    }
    updateVirtualModelsBarActive(data.active_model || activeModel);
    return;
  }
  console.error("Cloud config error:", res.message || res.status);
  const providersHub = document.getElementById("cloud-providers-hub");
  if (providersHub) {
    renderPanelErrorState(providersHub, {
      message: formatPanelErrorMessage("cloud providers", res),
      onRetry: loadCloudModels,
      panelKey: "cloud-models",
    });
  }
  const configuredList = document.getElementById("configured-models-list");
  if (configuredList) {
    renderPanelErrorState(configuredList, {
      message: formatPanelErrorMessage("configured cloud models", res),
      onRetry: loadCloudModels,
      panelKey: "cloud-models",
    });
  }
}

export function renderCloudProvidersHub(providers, selectedActiveModel) {
  const container = document.getElementById("cloud-providers-hub");
  if (!container) return;
  container.innerHTML = "";

  const providerList = Array.isArray(providers)
    ? providers
    : Object.entries(providers || {}).map(([k, v]) => ({ id: k, ...v }));

  const totalKeys = providerList.reduce((acc, p) => acc + (p.key_count || 0), 0);
  const hubTotalKeysEl = document.getElementById("hub-total-keys");
  if (hubTotalKeysEl) {
    hubTotalKeysEl.textContent = `${totalKeys} Key${totalKeys === 1 ? '' : 's'} Pooled`;
  }

  if (providerList.length === 0) {
    container.innerHTML = `<div class="text-muted">No free cloud providers registered.</div>`;
    return;
  }

  const online = isInternetOnline();

  providerList.forEach((pData) => {
    const pId = pData.id || pData.provider || "custom";
    const card = document.createElement("div");

    let statusClass = "status-ready";
    let statusText = "Ready";
    const health = pData.health || {};
    if (!online) {
      statusClass = "status-offline";
      statusText = "Offline (Air-Gap)";
    } else if (health.rate_limited) {
      statusClass = "status-cooldown";
      statusText = `Cooldown (${Math.round(health.cooldown_remaining_sec || 0)}s)`;
    } else if (pData.zero_key && pData.key_count === 0) {
      statusClass = "status-ready";
      statusText = "Zero-Key Ready";
    } else if (pData.key_count === 0) {
      statusClass = "status-nokey";
      statusText = "No Keys";
    }

    const providerName = pData.name || pId;
    const needsKey = (pData.key_count || 0) === 0 && !pData.zero_key;
    const hasActiveModel = online && !needsKey && (pData.models || []).includes(selectedActiveModel);
    card.className = `provider-hub-card ${hasActiveModel ? 'active-prov' : ''} ${!online ? 'is-offline-card' : ''}`.trim();
    card.setAttribute("data-provider", pId);

    const modelsHtml = (pData.models || []).map((m) => {
      const isMActive = online && !needsKey && m === selectedActiveModel;
      const pillTitle = needsKey
        ? `Add a ${escapeHtml(providerName)} API key to activate ${escapeHtml(m)}`
        : (online
          ? `Click to activate ${escapeHtml(m)}`
          : `Offline Air-Gap active — click to review Online consent and activate ${escapeHtml(m)}`);
      const lockIconHtml = needsKey
        ? `<svg class="phub-lock-icon" viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect><path d="M7 11V7a5 5 0 0 1 10 0v4"></path></svg>`
        : "";
      const extraPillClasses = `${isMActive ? " active" : ""}${needsKey ? " phub-model-pill-locked" : ""}`;
      return `<button type="button" class="phub-model-pill${extraPillClasses}" data-model="${escapeHtml(m)}"${needsKey ? ' data-needs-key="true"' : ''} aria-pressed="${isMActive ? 'true' : 'false'}" title="${pillTitle}">${lockIconHtml}<span>${escapeHtml(m)}</span></button>`;
    }).join("");

    const maskedKeys = pData.masked_keys || [];
    let keysSectionHtml;
    if (maskedKeys.length > 0) {
      keysSectionHtml = `
        <div class="phub-keys-section">
          <div class="phub-keys-header">
            <span>Configured Keys (${maskedKeys.length})</span>
          </div>
          <div class="phub-keys-list">
            ${maskedKeys.map((k) => `
              <div class="phub-key-chip" title="Active API Key">
                <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" style="flex-shrink:0;">
                  <path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"></path>
                </svg>
                <span class="phub-key-text">${escapeHtml(k.masked)}</span>
                <span class="phub-key-badge-active">ACTIVE</span>
                ${renderAccessibleIconButtonHtml({
                  label: `Remove API key ${k.masked || ""}`.trim(),
                  title: "Remove this key",
                  className: "btn-del-key-chip",
                  attrs: { "data-provider": pId, "data-key-index": k.index, "data-key-masked": k.masked || "" },
                  iconText: "&times;",
                })}
              </div>
            `).join("")}
          </div>
        </div>
      `;
    } else if (pData.zero_key && pData.key_count === 0) {
      keysSectionHtml = `
        <div class="phub-keys-section phub-zero-key-section">
          <div class="phub-no-keys-note zero-key">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" style="flex-shrink:0; vertical-align:middle; margin-right:4px;">
              <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path>
            </svg>
            <span>Public Zero-Key Provider &middot; No API key required</span>
          </div>
        </div>
      `;
    } else {
      keysSectionHtml = `
        <div class="phub-keys-section">
          <div class="phub-no-keys-note">No API key saved yet. Click &ldquo;+ Add Key&rdquo; below.</div>
        </div>
      `;
    }

    card.innerHTML = `
      <div class="phub-header">
        <div class="phub-title-row">
          <span class="phub-name">${escapeHtml(pData.name || pId)}</span>
          ${pData.is_free ? `<span class="phub-badge-free">FREE TIER</span>` : ''}
          ${pData.speed_tier === 'fast' ? `<span class="phub-badge-fast">FAST</span>` : ''}
        </div>
        <span class="phub-status-badge ${statusClass}">${statusText}</span>
      </div>
      <div class="phub-meta-row">
        <span>Keys: <strong>${pData.key_count}</strong> active</span>
        <span>RPM: ${pData.rpm_cap || pData.rpm_limit || 15} · Speed: ${pData.speed_rank || 80}/100</span>
      </div>
      ${keysSectionHtml}
      <div class="phub-models-list">
        ${modelsHtml}
      </div>
      <div class="phub-actions">
        <div class="flex-center-gap">
          <button type="button" class="btn-phub-action btn-add-key" data-provider="${pId}">+ Add Key</button>
          ${pData.key_count > 0 ? renderAccessibleIconButtonHtml({
            label: `Remove last API key for ${pData.name || pId}`,
            title: "Remove Last Key",
            className: "btn-phub-action btn-remove-key",
            attrs: { "data-provider": pId },
            iconHtml: `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" style="vertical-align:middle" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
          }) : ''}
        </div>
        <div class="flex-center-gap">
          <span class="latency-display" id="latency-${pId}" style="display:none; font-size:11px; font-weight:600; color:var(--text-main);"></span>
          <button type="button" class="btn-phub-action btn-test btn-ping-prov" data-provider="${pId}"><span class="conn-dot" id="dot-${pId}" style="width:7px;height:7px;" aria-hidden="true"></span>Ping</button>
        </div>
      </div>
    `;

    card.querySelectorAll(".phub-model-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        const targetModel = pill.getAttribute("data-model");
        if (!targetModel) return;
        if (needsKey || pill.getAttribute("data-needs-key") === "true") {
          openApiKeyModal(pId, pData, { pendingModel: targetModel });
          return;
        }
        if (!isInternetOnline()) {
          openOnlineConsentModal("internet", {
            onConfirm: () => switchModel(targetModel),
          });
          return;
        }
        switchModel(targetModel);
      });
    });

    card.querySelectorAll(".btn-del-key-chip").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const keyIdx = parseInt(btn.getAttribute("data-key-index"), 10);
        const masked = btn.getAttribute("data-key-masked") || "";
        openRemoveKeyModal(pId, pData, {
          index: Number.isNaN(keyIdx) ? -1 : keyIdx,
          masked,
          activeModel,
        });
      });
    });

    const addKeyBtn = card.querySelector(".btn-add-key");
    if (addKeyBtn) {
      addKeyBtn.addEventListener("click", () => {
        openApiKeyModal(pId, pData);
      });
    }

    const removeKeyBtn = card.querySelector(".btn-remove-key");
    if (removeKeyBtn) {
      removeKeyBtn.addEventListener("click", () => {
        openRemoveKeyModal(pId, pData, { activeModel });
      });
    }

    const pingBtn = card.querySelector(".btn-ping-prov");
    if (pingBtn) {
      pingBtn.addEventListener("click", async () => {
        if (!isInternetOnline()) {
          openOnlineConsentModal("internet", {
            onConfirm: () => {
              const refreshedBtn = document.querySelector(`#cloud-providers-hub .btn-ping-prov[data-provider="${pId}"]`);
              if (refreshedBtn) refreshedBtn.click();
            },
          });
          return;
        }
        const latSpan = card.querySelector(`#latency-${pId}`);
        const dotEl = card.querySelector(`#dot-${pId}`);
        pingBtn.disabled = true;
        if (dotEl) dotEl.className = "conn-dot testing";
        if (latSpan) {
          latSpan.textContent = "...";
          latSpan.style.display = "inline";
          latSpan.style.color = "var(--text-muted)";
        }
        try {
          const res = await fetch(`${API_BASE}/api/cloud/test_connection`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: pId }),
          });
          const testRes = await res.json();
          if (testRes.success) {
            const ms = Math.round((testRes.latency_sec || 0) * 1000);
            if (dotEl) dotEl.className = "conn-dot ok";
            if (latSpan) {
              latSpan.textContent = `${ms}ms`;
              latSpan.style.color = "var(--accent-green)";
            }
            showToast(`${pData.name} responded in ${ms}ms`, "success", "Connection Verified");
          } else {
            if (dotEl) dotEl.className = "conn-dot fail";
            if (latSpan) {
              latSpan.textContent = "Fail";
              latSpan.style.color = "var(--accent-red)";
            }
            const errMsg = testRes.message || testRes.error || "Unknown error";
            showToast(`${pData.name} ping failed: ${errMsg}`, "warning", "Ping Failed");
          }
        } catch (err) {
          if (dotEl) dotEl.className = "conn-dot fail";
          if (latSpan) {
            latSpan.textContent = "Err";
            latSpan.style.color = "var(--accent-red)";
          }
          showToast(`Ping failed: ${err.message}`, "error");
        } finally {
          pingBtn.disabled = false;
        }
      });
    }

    container.appendChild(card);
  });
}

export function renderConfiguredCloudModels(customModels, selectedActiveModel, cloudProviders) {
  const container = document.getElementById("configured-models-list");
  const countSpan = document.getElementById("configured-count");
  if (!container || !countSpan) return;

  container.innerHTML = "";

  const allActiveModels = [];
  const providersList = Array.isArray(cloudProviders) ? cloudProviders : (window.__cloudProviders || []);

  // 1. Models from connected Cloud Providers (with valid key count or zero_key/has_key)
  providersList.forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const hasKeys = (prov.key_count && prov.key_count > 0) || isZeroKey || prov.has_key;
    if (hasKeys && Array.isArray(prov.models) && prov.models.length > 0) {
      prov.models.forEach((mName) => {
        allActiveModels.push({
          model_name: mName,
          provider_name: prov.name || prov.id.toUpperCase(),
          provider_id: prov.id,
          provider_url: isZeroKey && !(prov.key_count > 0) ? "Keyless Free API" : "Connected Cloud API",
          model_type: prov.type || "chat",
          is_provider: true,
          is_zero_key: isZeroKey && !(prov.key_count > 0),
          key_count: prov.key_count || 0,
        });
      });
    }
  });

  // 2. Custom Configured Endpoints
  (customModels || []).forEach((cm) => {
    allActiveModels.push({
      model_name: cm.model_name,
      provider_name: cm.provider || "Custom Endpoint",
      provider_id: "custom",
      provider_url: cm.provider_url || "Custom Base URL",
      model_type: cm.model_type || "chat",
      is_provider: false,
    });
  });

  countSpan.textContent = `${allActiveModels.length} model${allActiveModels.length === 1 ? '' : 's'}`;

  if (allActiveModels.length === 0) {
    container.innerHTML = `<div class="text-muted">No external models configured yet. Connect a cloud provider above or use the form to add a custom endpoint!</div>`;
    return;
  }

  allActiveModels.forEach((m) => {
    const card = document.createElement("div");
    const isActive = m.model_name === selectedActiveModel;
    const badge = typeof getModelCategoryBadge === "function" ? getModelCategoryBadge(m.model_name) : { label: "General", cssClass: "general" };
    card.className = `model-card configured-model-card ${isActive ? 'active' : ''}`;
    
    card.innerHTML = `
      <div class="model-card-header">
        <div class="model-title-wrap">
          <span class="model-name font-mono-target">${escapeHtml(m.model_name)}</span>
          <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}</span>
        </div>
        <span class="type-badge ${m.model_type}">${m.model_type.toUpperCase()}</span>
      </div>
      <div class="model-meta">
        <span class="model-provider-tag">${escapeHtml(m.provider_name)}</span>
        <span class="model-endpoint-hint">${escapeHtml(m.provider_url)}</span>
      </div>
      <div class="model-actions">
        ${!isActive 
          ? `<button class="btn btn-secondary btn-sm btn-activate-cloud-model" data-name="${escapeHtml(m.model_name)}">Activate</button>` 
          : `<span class="active-badge">Active</span>`}
        ${!m.is_provider 
          ? renderAccessibleIconButtonHtml({
              label: `Delete cloud model ${m.model_name || ""}`.trim(),
              title: "Delete Model",
              className: "btn btn-secondary btn-sm btn-delete-cloud-model",
              attrs: { "data-name": m.model_name },
              iconText: "&times;",
            })
          : m.is_zero_key
            ? `<span class="provider-key-status" title="Public zero-key access via ${escapeHtml(m.provider_name)}">● Zero-Key Free</span>`
            : `<span class="provider-key-status" title="Managed by ${escapeHtml(m.provider_name)}">● Connected (${m.key_count} Key${m.key_count === 1 ? '' : 's'})</span>`}
      </div>
    `;

    const actBtn = card.querySelector(".btn-activate-cloud-model");
    if (actBtn) {
      actBtn.addEventListener("click", () => switchModel(m.model_name));
    }

    const delBtn = card.querySelector(".btn-delete-cloud-model");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await showPaiConfirm({
          title: "Delete Model Configuration",
          badge: "Models",
          badgeTone: "danger",
          message: `Delete configuration for model "${m.model_name}"?`,
          confirmText: "Delete",
          cancelText: "Cancel",
          danger: true,
        });
        if (!ok) return;
        try {
          const res = await fetch(`${API_BASE}/api/cloud/delete_model`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ model_name: m.model_name }),
          });
          let d = null;
          try {
            d = await res.json();
          } catch {
            d = null;
          }
          if (res.ok && d && d.success) {
            showToast(`Model ${m.model_name} removed`, "info");
            loadCloudModels();
          } else {
            const errMsg =
              (d && typeof d.error === "string" && d.error.trim()) ||
              (d && typeof d.message === "string" && d.message.trim()) ||
              `Failed to delete model ${m.model_name} (HTTP ${res.status})`;
            showToast(errMsg, "error", "Delete Failed");
          }
        } catch (err) {
          showToast(`Delete failed: ${err.message}`, "error");
        }
      });
    }

    container.appendChild(card);
  });
}

// 8. Continuous Supervisor (Antigravity) & Active Runs Monitor
export const _soloTaskDispatchErrors = new Map();
let _supervisorRuns = [];
const _supervisorLogsExpanded = new Map();

function _isSupervisorActiveStatus(status) {
  const upper = String(status || "").toUpperCase();
  return upper === "RUNNING" || upper === "STOPPING";
}

function _isSoloTaskActiveStatus(status) {
  const upper = String(status || "").toUpperCase();
  return upper === "RUNNING" || upper === "PAUSED" || upper === "STALLED_RECOVERING" || upper === "PENDING";
}

export function updateActiveRunsSummary() {
  const countEl = document.getElementById("cowork-active-runs-count");
  const emptyEl = document.getElementById("cowork-active-runs-empty");
  const tasksTable = document.getElementById("cowork-tasks-table");
  const supContainer = document.getElementById("cowork-supervisor-runs");

  let activeSolo = 0;
  _coworkTasksById.forEach((t) => {
    if (t && _isSoloTaskActiveStatus(t.status)) activeSolo += 1;
  });
  let activeSup = 0;
  _supervisorRuns.forEach((r) => {
    if (r && _isSupervisorActiveStatus(r.status)) activeSup += 1;
  });
  const totalActive = activeSolo + activeSup;

  if (countEl) {
    countEl.textContent = `${totalActive} Active`;
  }
  const hasAnyRows = Boolean(
    (tasksTable && tasksTable.children.length > 0) ||
    (supContainer && supContainer.children.length > 0)
  );
  if (emptyEl) {
    emptyEl.classList.toggle("hidden", hasAnyRows);
  }
}

export async function triggerSoloTaskAutoRun(taskId) {
  const tid = String(taskId || "").trim();
  if (!tid) return false;
  try {
    const res = await fetch(`${API_BASE}/api/cowork/tasks/run_auto`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_id: tid, mode: "solo" }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.success === false) {
      const errMsg = data.error || data.message || `HTTP ${res.status} starting auto-execution`;
      _soloTaskDispatchErrors.set(tid, errMsg);
      showToast(
        `Solo task #${tid} auto-execution failed: ${errMsg}`,
        "error",
        "Auto-Execution Failed"
      );
      await loadCoworkTasks();
      return false;
    }
    _soloTaskDispatchErrors.delete(tid);
    ensureOfficePolling("", tid);
    if (!_sseConnected) {
      _coworkFallbackPoller.start(false);
    }
    await loadCoworkTasks();
    return true;
  } catch (err) {
    const errMsg = err?.message || String(err || "Network error");
    _soloTaskDispatchErrors.set(tid, errMsg);
    showToast(
      `Solo task #${tid} auto-execution failed: ${errMsg}`,
      "error",
      "Auto-Execution Failed"
    );
    await loadCoworkTasks();
    return false;
  }
}

const _boundSupervisorRunContainers = new WeakSet();

function _formatSupervisorLogsAriaLabel(taskTitle, runId) {
  const cleanTitle = String(taskTitle || "").trim() || "Continuous Supervisor";
  return `Logs for ${cleanTitle} (${runId})`;
}

function _formatSupervisorStopAriaLabel(taskTitle, runId, isStopping) {
  const cleanTitle = String(taskTitle || "").trim() || "Continuous Supervisor";
  return isStopping
    ? `Stopping ${cleanTitle} (${runId})`
    : `Stop Supervisor ${cleanTitle} (${runId})`;
}

function _sanitizeSupervisorDomId(rawId) {
  if (typeof sanitizeActiveRunsDomId === "function") {
    return sanitizeActiveRunsDomId(rawId);
  }
  const raw = String(rawId ?? "").trim();
  return raw.replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "") || "run";
}

function _escapeSupervisorSelector(val) {
  if (typeof _escapeActiveRunsSelector === "function") {
    return _escapeActiveRunsSelector(val);
  }
  const str = String(val ?? "");
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(str);
  }
  return str.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function _bindSupervisorRunsDelegatedEvents(container) {
  if (!container || _boundSupervisorRunContainers.has(container)) return;
  _boundSupervisorRunContainers.add(container);
  container.addEventListener("click", async (e) => {
    const target = e.target;
    const btn = target && typeof target.closest === "function" ? target.closest("button") : target;
    if (!btn) return;

    if (btn.classList.contains("btn-toggle-supervisor-logs")) {
      const rid = btn.getAttribute("data-run-id") || "";
      const logBox = container.querySelector(`[data-run-log-id="${_escapeSupervisorSelector(rid)}"]`);
      const nextExpanded = logBox ? logBox.classList.contains("hidden") : true;
      _supervisorLogsExpanded.set(rid, nextExpanded);
      if (logBox) {
        logBox.classList.toggle("hidden", !nextExpanded);
        if (nextExpanded) {
          logBox.scrollTop = logBox.scrollHeight;
        }
      }
      btn.setAttribute("aria-expanded", nextExpanded ? "true" : "false");
      return;
    }

    if (btn.classList.contains("btn-stop-supervisor")) {
      if (btn.disabled) return;
      const rid = btn.getAttribute("data-run-id") || "";
      if (!rid) return;
      await stopSupervisorRun(rid, btn);
    }
  });
}

function _createSupervisorRunRow(rid) {
  const row = document.createElement("div");
  row.className = "supervisor-run-row";
  row.setAttribute("data-run-id", rid);

  const header = document.createElement("div");
  header.className = "supervisor-run-header";

  const titleLine = document.createElement("div");
  titleLine.className = "cowork-task-title-line";

  const modeTag = document.createElement("span");
  modeTag.className = "cowork-run-mode-tag";
  modeTag.textContent = "Supervisor";

  const statusBadge = document.createElement("span");
  statusBadge.className = "cowork-task-status-badge";

  const titleStrong = document.createElement("strong");
  titleStrong.className = "supervisor-run-task-title";

  const metaSpan = document.createElement("span");
  metaSpan.className = "supervisor-run-meta";

  titleLine.appendChild(modeTag);
  titleLine.appendChild(statusBadge);
  titleLine.appendChild(titleStrong);
  titleLine.appendChild(metaSpan);

  const actions = document.createElement("div");
  actions.className = "cowork-task-actions";

  const toggleLogsBtn = document.createElement("button");
  toggleLogsBtn.type = "button";
  toggleLogsBtn.className = "btn btn-secondary btn-xs btn-toggle-supervisor-logs";
  toggleLogsBtn.textContent = "Logs";
  actions.appendChild(toggleLogsBtn);

  header.appendChild(titleLine);
  header.appendChild(actions);

  const logConsole = document.createElement("div");
  logConsole.className = "supervisor-telemetry-console";
  logConsole.setAttribute("role", "log");
  logConsole.setAttribute("aria-live", "polite");

  row.appendChild(header);
  row.appendChild(logConsole);

  row._refs = {
    statusBadge,
    titleStrong,
    metaSpan,
    actions,
    toggleLogsBtn,
    stopBtn: null,
    logConsole,
    renderedLogCount: 0,
    isPlaceholder: false,
    firstLogKey: "",
  };
  return row;
}

function _appendSupervisorLogEntry(logConsole, entry) {
  const line = document.createElement("div");
  const lvl = String(entry?.level || "info");
  const lvlClass = lvl === "error" ? " is-error" : (lvl === "warn" ? " is-warn" : "");
  line.className = `supervisor-log-line${lvlClass}`;

  const tsSpan = document.createElement("span");
  tsSpan.className = "supervisor-log-ts";
  tsSpan.textContent = `[${String(entry?.ts || "")}]`;
  line.appendChild(tsSpan);

  const txt = String(entry?.text || "");
  if (typeof document.createTextNode === "function") {
    line.appendChild(document.createTextNode(txt));
  } else {
    const txtSpan = document.createElement("span");
    txtSpan.className = "supervisor-log-text";
    txtSpan.textContent = txt;
    line.appendChild(txtSpan);
  }

  logConsole.appendChild(line);
}

function _reconcileSupervisorRunRow(row, run) {
  const refs = row._refs;
  const rid = String(run.run_id || "");
  const safeRunId = _sanitizeSupervisorDomId(rid);
  const consoleId = `supervisor-log-console-${safeRunId}`;
  const taskTitle = String(run.task || "Continuous Supervisor");
  const statusUpper = String(run.status || "RUNNING").toUpperCase();
  const statusClass = statusUpper === "RUNNING"
    ? "status-running"
    : (statusUpper === "STOPPING"
      ? "status-stopping"
      : (statusUpper === "COMPLETED"
        ? "status-completed"
        : (statusUpper === "FAILED" ? "status-stalled" : "status-stopped")));
  const isRunning = statusUpper === "RUNNING";
  const isStopping = statusUpper === "STOPPING";
  const canStop = isRunning || isStopping;
  const expanded = _supervisorLogsExpanded.has(rid)
    ? Boolean(_supervisorLogsExpanded.get(rid))
    : canStop;
  const currentTurn = Number(run.current_turn || 1);
  const maxTurns = Number(run.max_turns || 6);
  const logs = Array.isArray(run.logs) ? run.logs : [];

  row.setAttribute("data-run-id", rid);

  const nextStatusClass = `cowork-task-status-badge ${statusClass}`;
  if (refs.statusBadge.className !== nextStatusClass) refs.statusBadge.className = nextStatusClass;
  if (refs.statusBadge.textContent !== statusUpper) refs.statusBadge.textContent = statusUpper;
  if (refs.titleStrong.textContent !== taskTitle) refs.titleStrong.textContent = taskTitle;
  const metaText = `${rid} \u00b7 Turn ${currentTurn} of ${maxTurns}`;
  if (refs.metaSpan.textContent !== metaText) refs.metaSpan.textContent = metaText;

  // Update Logs toggle button in place
  refs.toggleLogsBtn.setAttribute("data-run-id", rid);
  refs.toggleLogsBtn.setAttribute("data-focus-key", `supervisor:${rid}:logs`);
  refs.toggleLogsBtn.setAttribute("aria-controls", consoleId);
  refs.toggleLogsBtn.setAttribute("aria-expanded", expanded ? "true" : "false");
  refs.toggleLogsBtn.setAttribute("aria-label", _formatSupervisorLogsAriaLabel(taskTitle, rid));

  // Update Stop Supervisor button in place
  if (canStop) {
    if (!refs.stopBtn) {
      const stopBtn = document.createElement("button");
      stopBtn.type = "button";
      stopBtn.className = "btn btn-secondary btn-xs btn-stop-supervisor";
      refs.actions.appendChild(stopBtn);
      refs.stopBtn = stopBtn;
    }
    refs.stopBtn.setAttribute("data-run-id", rid);
    refs.stopBtn.setAttribute("data-task-title", taskTitle);
    refs.stopBtn.setAttribute("data-focus-key", `supervisor:${rid}:stop`);
    refs.stopBtn.disabled = isStopping;
    const stopText = isStopping ? "Stopping..." : "Stop Supervisor";
    if (refs.stopBtn.textContent !== stopText) refs.stopBtn.textContent = stopText;
    refs.stopBtn.setAttribute("aria-label", _formatSupervisorStopAriaLabel(taskTitle, rid, isStopping));
  } else if (refs.stopBtn) {
    if (refs.stopBtn.parentNode) refs.stopBtn.parentNode.removeChild(refs.stopBtn);
    refs.stopBtn = null;
  }

  // Update telemetry console in place with incremental log line appends
  if (refs.logConsole.id !== consoleId) refs.logConsole.id = consoleId;
  refs.logConsole.setAttribute("data-run-log-id", rid);
  refs.logConsole.setAttribute("role", "log");
  refs.logConsole.setAttribute("aria-live", "polite");
  refs.logConsole.classList.toggle("hidden", !expanded);

  let newLinesAppended = 0;
  if (logs.length === 0) {
    if (!refs.isPlaceholder) {
      while (refs.logConsole.firstChild) {
        refs.logConsole.removeChild(refs.logConsole.firstChild);
      }
      const placeholder = document.createElement("div");
      placeholder.className = "supervisor-log-line";
      placeholder.textContent = "Waiting for supervisor telemetry...";
      refs.logConsole.appendChild(placeholder);
      refs.isPlaceholder = true;
      refs.renderedLogCount = 0;
      refs.firstLogKey = "";
    }
  } else {
    const firstKey = `${String(logs[0]?.ts || "")}|${String(logs[0]?.text || "")}|${String(logs[0]?.level || "info")}`;
    const shouldReset = refs.isPlaceholder || logs.length < refs.renderedLogCount || (refs.renderedLogCount > 0 && refs.firstLogKey !== firstKey);
    if (shouldReset) {
      while (refs.logConsole.firstChild) {
        refs.logConsole.removeChild(refs.logConsole.firstChild);
      }
      refs.renderedLogCount = 0;
      refs.isPlaceholder = false;
    }
    for (let i = refs.renderedLogCount; i < logs.length; i += 1) {
      _appendSupervisorLogEntry(refs.logConsole, logs[i]);
      newLinesAppended += 1;
    }
    refs.renderedLogCount = logs.length;
    refs.firstLogKey = firstKey;
  }

  if (newLinesAppended > 0 && expanded) {
    refs.logConsole.scrollTop = refs.logConsole.scrollHeight;
  }
}

function renderSupervisorRuns() {
  const container = document.getElementById("cowork-supervisor-runs");
  if (!container) return;

  _bindSupervisorRunsDelegatedEvents(container);

  const focusSnapshot = typeof captureActiveRunsFocusState === "function"
    ? captureActiveRunsFocusState(container, ".supervisor-run-row", "data-run-id")
    : { wasInside: false };

  if (!Array.isArray(_supervisorRuns) || _supervisorRuns.length === 0) {
    while (container.firstChild) {
      container.removeChild(container.firstChild);
    }
    if (typeof restoreActiveRunsFocusState === "function") {
      restoreActiveRunsFocusState(container, focusSnapshot, ".supervisor-run-row", "data-run-id");
    }
    updateActiveRunsSummary();
    return;
  }

  const existingRowsById = new Map();
  Array.from(container.children).forEach((child) => {
    if (child.classList && child.classList.contains("supervisor-run-row") && child._refs) {
      const key = child.getAttribute("data-run-id") || "";
      if (key && !existingRowsById.has(key)) {
        existingRowsById.set(key, child);
        return;
      }
    }
    if (child.parentNode) child.parentNode.removeChild(child);
  });

  const orderedRows = [];
  for (const run of _supervisorRuns) {
    const rid = String(run.run_id || "");
    let row = existingRowsById.get(rid);
    if (row) {
      existingRowsById.delete(rid);
    } else {
      row = _createSupervisorRunRow(rid);
    }
    _reconcileSupervisorRunRow(row, run);
    orderedRows.push(row);
  }

  existingRowsById.forEach((staleRow) => {
    if (staleRow.parentNode) staleRow.parentNode.removeChild(staleRow);
  });

  for (let i = 0; i < orderedRows.length; i += 1) {
    const row = orderedRows[i];
    const currentAtIdx = container.children[i] || null;
    if (currentAtIdx !== row) {
      container.insertBefore(row, currentAtIdx);
    }
  }

  if (typeof restoreActiveRunsFocusState === "function") {
    restoreActiveRunsFocusState(container, focusSnapshot, ".supervisor-run-row", "data-run-id");
  }

  updateActiveRunsSummary();
}

export async function loadSupervisorRuns({ fromPoller = false } = {}) {
  const container = document.getElementById("cowork-supervisor-runs");
  if (!container) {
    if (fromPoller) _supervisorPoller.stop();
    return;
  }
  const res = await fetchBridgeJson("/api/cowork/supervisor/status");
  if (!res.ok || !res.data || res.data.success === false) {
    if (fromPoller && !_supervisorRuns.some((r) => _isSupervisorActiveStatus(r.status))) {
      _supervisorPoller.stop();
    }
    return;
  }
  const runs = Array.isArray(res.data.runs) ? res.data.runs : [];
  _supervisorRuns = runs;
  renderSupervisorRuns();

  const hasActive = _supervisorRuns.some((r) => _isSupervisorActiveStatus(r.status));
  if (hasActive) {
    if (!_supervisorPoller.isRunning()) {
      _supervisorPoller.start(false);
    }
  } else {
    _supervisorPoller.stop();
  }
}

async function stopSupervisorRun(runId, triggerBtn = null) {
  const rid = String(runId || "").trim();
  if (!rid) return;
  const matchedRun = _supervisorRuns.find((r) => String(r.run_id || "") === rid);
  const taskTitle = (triggerBtn && triggerBtn.getAttribute("data-task-title"))
    || matchedRun?.task
    || "Continuous Supervisor";
  if (triggerBtn) {
    const wasFocused = typeof document !== "undefined" && document.activeElement === triggerBtn;
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Stopping...";
    triggerBtn.setAttribute("aria-label", _formatSupervisorStopAriaLabel(taskTitle, rid, true));
    if (wasFocused) {
      const row = typeof triggerBtn.closest === "function" ? triggerBtn.closest(".supervisor-run-row") : null;
      const logsBtn = row && typeof row.querySelector === "function" ? row.querySelector(".btn-toggle-supervisor-logs") : null;
      if (logsBtn && typeof logsBtn.focus === "function") {
        try {
          logsBtn.focus({ preventScroll: true });
        } catch {
          logsBtn.focus();
        }
      }
    }
  }
  try {
    const res = await fetch(`${API_BASE}/api/cowork/supervisor/stop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: rid }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.success === false) {
      showToast(data.error || "Could not stop supervisor run.", "error", "Stop Failed");
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = "Stop Supervisor";
        triggerBtn.setAttribute("aria-label", _formatSupervisorStopAriaLabel(taskTitle, rid, false));
      }
      return;
    }
    if (data.run) {
      const idx = _supervisorRuns.findIndex((r) => r.run_id === rid);
      if (idx >= 0) {
        _supervisorRuns[idx] = data.run;
      } else {
        _supervisorRuns.unshift(data.run);
      }
      renderSupervisorRuns();
    }
    showToast(`Stop requested for supervisor ${rid}.`, "info", "Stopping Supervisor");
    if (!_supervisorPoller.isRunning()) {
      _supervisorPoller.start(false);
    }
  } catch (err) {
    showToast(`Failed to stop supervisor: ${err?.message || err}`, "error", "Stop Failed");
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = "Stop Supervisor";
      triggerBtn.setAttribute("aria-label", _formatSupervisorStopAriaLabel(taskTitle, rid, false));
    }
  }
}

export async function runContinuousSupervisor({ task, project_path = "", use_team = true }) {
  if (!task) return;
  const targetPath = project_path || activeProjectPath || "";
  const ok = await showPaiConfirm({
    title: "Start Autonomous Antigravity Supervisor",
    badge: "Antigravity",
    message: `Start autonomous execution for "${task}"?`,
    safety: targetPath
      ? `Scoped to registered workspace: ${targetPath}`
      : "Runs autonomous agent steps in the background.",
    confirmText: "Start Supervisor",
    cancelText: "Cancel",
  });
  if (!ok) return;

  if (btnRunTeam) btnRunTeam.disabled = true;
  try {
    const res = await fetch(`${API_BASE}/api/antigravity/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        task,
        project_path: targetPath,
        use_team,
        confirm: true,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.success) {
      const runObj = data.run || {
        run_id: data.run_id || "run-active",
        task,
        project_dir: targetPath,
        use_team,
        status: data.status || "RUNNING",
        current_turn: 1,
        max_turns: 6,
        logs: [],
      };
      _supervisorLogsExpanded.set(runObj.run_id, true);
      _supervisorRuns = [
        runObj,
        ..._supervisorRuns.filter((r) => r.run_id !== runObj.run_id),
      ];
      renderSupervisorRuns();
      _supervisorPoller.start(false);
      showToast(data.message || "Continuous supervisor started.", "success", "Supervisor Active");
    } else {
      showToast(data.error || "Continuous supervisor failed", "error", "Supervisor Error");
    }
  } catch (err) {
    showToast(`Supervisor connection error: ${err.message}`, "error", "Supervisor Error");
  } finally {
    if (btnRunTeam) btnRunTeam.disabled = false;
  }
}

export function appendLog(line) {
  if (!antigravityLog) return;
  antigravityLog.classList.remove("hidden");
  const div = document.createElement("div");
  div.className = "log-line info";
  div.textContent = `[${new Date().toLocaleTimeString()}] ${line}`;
  antigravityLog.appendChild(div);
  antigravityLog.scrollTop = antigravityLog.scrollHeight;
}

// 9. Opt-in Labs: Humanizer & AI Detector Tool
export function setupHumanizerTool() {
  document.getElementById("btn-tools-back-humanizer")?.addEventListener("click", () => {
    switchTab("settings");
    if (typeof switchSettingsCategoryTab === "function") {
      switchSettingsCategoryTab("integrations");
    }
  });
  const inputEl = document.getElementById("humanizer-input-text");
  const outputEl = document.getElementById("humanizer-output-text");
  const countsEl = document.getElementById("humanizer-input-counts");
  const statusEl = document.getElementById("humanizer-status-tag");
  const noteBar = document.getElementById("humanizer-note-bar");
  const heatmapBox = document.getElementById("humanizer-heatmap-box");
  const patternsBox = document.getElementById("humanizer-patterns-box");
  const grammarBox = document.getElementById("humanizer-grammar-box");
  const plagiarismBox = document.getElementById("humanizer-plagiarism-box");
  const sourceCardEl = document.getElementById("hm-source-card");
  const fileInputEl = document.getElementById("humanizer-file-input");
  const loadedFilePill = document.getElementById("hm-loaded-file-pill");
  if (!inputEl || !outputEl) return;

  const statusPillEl = document.getElementById("hm-engine-status-pill");
  const refreshHumanizerStatus = async () => {
    if (!statusPillEl) return;
    try {
      const res = await fetch(`${API_BASE}/api/tools/status`);
      const st = await res.json();
      statusPillEl.classList.remove("ready", "offline");
      if (st.recommended_mode === "hybrid") {
        statusPillEl.classList.add("ready");
        const lpTag = st.logprob_model ? ` + Logprobs (${st.logprob_model})` : "";
        statusPillEl.textContent = `Hybrid Ready: ${st.humanizer_model || "Active AI"}${lpTag}`;
      } else {
        statusPillEl.classList.add("offline");
        statusPillEl.textContent = "Offline Deterministic Mode";
      }
    } catch {
      statusPillEl.classList.remove("ready");
      statusPillEl.classList.add("offline");
      statusPillEl.textContent = "Offline Deterministic Mode";
    }
  };
  window._refreshHumanizerStatus = refreshHumanizerStatus;
  refreshHumanizerStatus();

  const updateInputCounts = () => {
    const val = inputEl.value || "";
    const trimmed = val.trim();
    const words = trimmed ? trimmed.split(/\s+/).length : 0;
    const sents = trimmed ? trimmed.split(/[.!?。！？]+(?:\s+|$)/).filter(Boolean).length : 0;
    if (countsEl) countsEl.textContent = `${words} words · ${sents} sentences`;
  };
  inputEl.addEventListener("input", updateInputCounts);

  AriaTabController.createTablist({
    container: ".humanizer-subtabs",
    tabSelector: ".humanizer-subtab",
    idPrefix: "hm-tab",
    label: "Humanizer output views",
    getKey: (btn) => btn.getAttribute("data-hm-tab"),
    getPanel: (key) => document.getElementById(`hm-pane-${key}`),
  });

  const getRiskClass = (prob) => {
    const p = Number(prob || 0);
    if (p >= 60) return "risk-ai";
    if (p >= 35) return "risk-mixed";
    return "risk-human";
  };

  const applyRiskClasses = (el, cls) => {
    if (!el) return;
    el.classList.remove("risk-ai", "risk-mixed", "risk-human");
    if (cls) el.classList.add(cls);
  };

  const renderDetectorReport = (report, beforeScore = null, semanticCheck = null) => {
    const bannerEl = document.getElementById("hm-verdict-banner");
    const bannerDot = document.getElementById("hm-banner-dot");
    const bannerTitle = document.getElementById("hm-banner-title");
    const bannerSub = document.getElementById("hm-banner-sub");
    const bannerPct = document.getElementById("hm-banner-pct");
    const bannerFill = document.getElementById("hm-banner-bar-fill");
    const bannerCompare = document.getElementById("hm-banner-compare");
    const aiCardEl = document.getElementById("hm-stat-ai-card");
    const fidCardEl = document.getElementById("hm-stat-fidelity-card");
    const srcCardEl = document.getElementById("hm-source-card");
    const outCardEl = document.getElementById("hm-output-card");
    const srcPillEl = document.getElementById("hm-source-risk-pill");
    const outPillEl = document.getElementById("hm-output-risk-pill");

    const aiScoreEl = document.getElementById("hm-stat-ai-score");
    const deltaEl = document.getElementById("hm-stat-ai-delta");
    const verdictEl = document.getElementById("hm-stat-verdict");
    const fidelityEl = document.getElementById("hm-stat-fidelity");
    const anchorsEl = document.getElementById("hm-stat-anchors");
    const ecodEl = document.getElementById("hm-stat-ecod");
    const knnEl = document.getElementById("hm-stat-knn");
    const burstEl = document.getElementById("hm-stat-burstiness");
    const zippyEl = document.getElementById("hm-stat-zippy");

    const m = report?.metrics || {};
    const aiProb = typeof report?.ai_probability === "number" ? report.ai_probability : 0;
    const riskCls = getRiskClass(aiProb);

    // Update top color-coded verdict banner
    if (bannerEl) {
      bannerEl.classList.remove("hidden");
      applyRiskClasses(bannerEl, riskCls);
      applyRiskClasses(bannerDot, riskCls);
      if (bannerPct) bannerPct.textContent = `${aiProb.toFixed(1)}%`;
      if (bannerFill) {
        bannerFill.style.width = `${Math.max(3, Math.min(100, aiProb))}%`;
        applyRiskClasses(bannerFill, riskCls);
      }
      if (bannerTitle) {
        if (riskCls === "risk-ai") bannerTitle.textContent = "HIGH AI PROBABILITY — LIKELY AI-GENERATED";
        else if (riskCls === "risk-mixed") bannerTitle.textContent = "MODERATE / MIXED AI SIGNALS";
        else bannerTitle.textContent = "HUMAN-LIKE — LOW AI DETECTION RISK";
      }
      if (bannerSub) {
        bannerSub.textContent =
          `Verdict: ${report?.verdict || "--"} (${report?.confidence || "Low"} confidence) · ` +
          `Avg sentence: ${m.avg_sentence_length ?? "--"} words · Burstiness CV: ${m.burstiness_cv ?? "--"} · ` +
          `Tells: ${m.ai_tell_count ?? 0}`;
      }
      if (bannerCompare) {
        if (typeof beforeScore === "number") {
          const bCls = getRiskClass(beforeScore);
          bannerCompare.classList.remove("hidden");
          bannerCompare.innerHTML =
            `<span class="hm-risk-pill ${bCls}">Before: ${beforeScore.toFixed(1)}% AI</span>` +
            `<span>&rarr;</span>` +
            `<span class="hm-risk-pill ${riskCls}">After: ${aiProb.toFixed(1)}% AI</span>`;
        } else {
          bannerCompare.classList.add("hidden");
          bannerCompare.innerHTML = "";
        }
      }
    }

    // Update source / output card pills & accent borders
    if (typeof beforeScore === "number") {
      const bCls = getRiskClass(beforeScore);
      applyRiskClasses(srcCardEl, bCls);
      if (srcPillEl) {
        srcPillEl.classList.remove("hidden");
        applyRiskClasses(srcPillEl, bCls);
        srcPillEl.textContent = `${beforeScore.toFixed(1)}% AI`;
      }
      applyRiskClasses(outCardEl, riskCls);
      if (outPillEl) {
        outPillEl.classList.remove("hidden");
        applyRiskClasses(outPillEl, riskCls);
        outPillEl.textContent = `${aiProb.toFixed(1)}% AI`;
      }
    } else {
      applyRiskClasses(srcCardEl, riskCls);
      if (srcPillEl) {
        srcPillEl.classList.remove("hidden");
        applyRiskClasses(srcPillEl, riskCls);
        srcPillEl.textContent = `${aiProb.toFixed(1)}% AI`;
      }
      applyRiskClasses(outCardEl, null);
      if (outPillEl) outPillEl.classList.add("hidden");
    }

    applyRiskClasses(aiCardEl, riskCls);
    if (aiScoreEl) aiScoreEl.textContent = `${aiProb.toFixed(1)}%`;
    if (verdictEl) verdictEl.textContent = `${report?.verdict || "--"} (${report?.confidence || "Low"} conf.)`;

    if (deltaEl) {
      if (typeof beforeScore === "number") {
        const diff = beforeScore - aiProb;
        deltaEl.classList.remove("hidden", "good", "warn");
        deltaEl.classList.add(diff > 0 ? "good" : "warn");
        deltaEl.textContent = diff >= 0 ? `-${diff.toFixed(1)}% AI` : `+${Math.abs(diff).toFixed(1)}%`;
      } else {
        deltaEl.classList.add("hidden");
      }
    }

    if (fidelityEl && anchorsEl) {
      if (semanticCheck) {
        const fid = Number(semanticCheck.fidelity_score || 0);
        fidelityEl.textContent = `${fid.toFixed(1)}%`;
        applyRiskClasses(fidCardEl, fid >= 80 ? "risk-human" : (fid >= 60 ? "risk-mixed" : "risk-ai"));
        const missCount = Array.isArray(semanticCheck.missing_anchors) ? semanticCheck.missing_anchors.length : 0;
        const polWarn = Array.isArray(semanticCheck.polarity_warnings) ? semanticCheck.polarity_warnings.length : 0;
        anchorsEl.textContent = (missCount === 0 && polWarn === 0)
          ? `Anchors ${semanticCheck.anchor_retention}% · Meaning preserved`
          : `${missCount} missing anchor(s), ${polWarn} polarity warning(s)`;
      } else {
        fidelityEl.textContent = "--%";
        applyRiskClasses(fidCardEl, null);
        anchorsEl.textContent = `Watermarks found: ${m.watermarks_found ?? 0}`;
      }
    }

    if (ecodEl) ecodEl.textContent = `${m.ecod_score ?? "--"} / ${m.copod_score ?? "--"}`;
    if (knnEl) knnEl.textContent = m.logprob_model
      ? `Model Predictability Top-5: ${Math.round((m.logprob_top5_rate || 0) * 100)}% (${m.logprob_model})`
      : `Style Margin: ${m.knn_ai_margin ?? "--"}`;
    if (burstEl) burstEl.textContent = `CV ${m.burstiness_cv ?? "--"}`;
    if (zippyEl) zippyEl.textContent = `Pattern Entropy: ${m.zippy_entropy ?? "--"} | Tells: ${m.ai_tell_count ?? 0}`;

    const sents = Array.isArray(report?.sentence_analysis) ? report.sentence_analysis : [];
    if (heatmapBox) {
      if (sents.length === 0) {
        heatmapBox.innerHTML = `<div class="text-muted text-sm">No sentences analyzed.</div>`;
      } else {
        const legendHtml = `
          <div class="hm-heatmap-legend">
            <span class="hm-legend-item"><span class="hm-legend-dot ai"></span>Red: Likely AI (&ge;60%)</span>
            <span class="hm-legend-item"><span class="hm-legend-dot mixed"></span>Amber: Mixed (35–59%)</span>
            <span class="hm-legend-item"><span class="hm-legend-dot human"></span>Green: Human-Like (&lt;35%)</span>
          </div>
        `;
        const rowsHtml = sents.map((s) => {
          const cls = s.label === "ai" ? "ai" : (s.label === "mixed" ? "mixed" : "human");
          const badgeLabel = s.label === "ai" ? "AI" : (s.label === "mixed" ? "MIXED" : "HUMAN");
          const flagsHtml = (s.flags || []).map((f) => `<span class="hm-flag-pill">${escapeHtml(f)}</span>`).join("");
          return `
            <div class="hm-sentence-item ${cls}">
              <div class="hm-sent-meta">
                <span>Sentence ${Number(s.index) + 1} (${Number(s.word_count)} words)</span>
                <span class="hm-sent-score-badge ${cls}">${Number(s.ai_score).toFixed(1)}% ${badgeLabel}</span>
              </div>
              <div>${escapeHtml(s.text || "")}</div>
              ${flagsHtml ? `<div class="hm-flag-row">${flagsHtml}</div>` : ""}
            </div>
          `;
        }).join("");
        heatmapBox.innerHTML = legendHtml + rowsHtml;
      }
    }
  };

  const renderPatternsAndChanges = (report, changes = []) => {
    if (!patternsBox) return;
    const patterns = Array.isArray(report?.detected_patterns) ? report.detected_patterns : [];
    const chunks = [];
    if (patterns.length > 0) {
      chunks.push(`<div class="text-xs font-semibold text-muted mb-1">DETECTED AI PATTERNS (${patterns.length})</div>`);
      patterns.forEach((p) => {
        chunks.push(`
          <div class="hm-pattern-card">
            <div class="flex-between">
              <strong>${escapeHtml(p.category || "Pattern")}</strong>
              <span class="tool-tag">x${Number(p.count || 1)}</span>
            </div>
            <div class="text-muted text-xs mt-1">${escapeHtml(p.pattern || "")}${p.sample ? ` — "${escapeHtml(p.sample)}"` : ""}</div>
          </div>
        `);
      });
    } else {
      chunks.push(`<div class="hm-pattern-card text-muted">No stock AI patterns flagged in analyzed text.</div>`);
    }

    if (Array.isArray(changes) && changes.length > 0) {
      chunks.push(`<div class="text-xs font-semibold text-muted mt-2 mb-1">SENTENCE EDITS (${changes.length})</div>`);
      changes.forEach((c) => {
        chunks.push(`
          <div class="hm-pattern-card">
            <div class="text-xs hm-diff-before"><strong>Before:</strong> ${escapeHtml(c.original || "")}</div>
            <div class="text-xs hm-diff-after mt-1"><strong>After:</strong> ${escapeHtml(c.rewritten || "")}</div>
          </div>
        `);
      });
    }
    patternsBox.innerHTML = chunks.join("");
  };

  const btnDetect = document.getElementById("btn-run-ai-detect");
  const btnGrammar = document.getElementById("btn-run-grammar-check");
  const btnPlagiarism = document.getElementById("btn-run-plagiarism-check");
  const btnHumanize = document.getElementById("btn-run-humanize");
  const btnRedetect = document.getElementById("btn-humanizer-redetect");
  const btnUpload = document.getElementById("btn-humanizer-upload");
  const btnExportTxt = document.getElementById("btn-humanizer-export-txt");
  const origOutputPlaceholder = outputEl.getAttribute("placeholder") || "";
  let hmBusy = false;
  let lastGrammarTarget = "input";
  let lastGrammarFixed = "";

  const parseToolJson = async (res) => {
    const raw = await res.text();
    let parsed;
    try {
      parsed = raw ? JSON.parse(raw) : null;
    } catch {
      parsed = null;
    }
    if (!res.ok) {
      const msg = (parsed && (parsed.error || parsed.message)) || `HTTP ${res.status}${raw ? `: ${raw.slice(0, 140)}` : ""}`;
      throw new Error(msg);
    }
    if (!parsed || typeof parsed !== "object") {
      throw new Error("Invalid response received from local bridge server.");
    }
    return parsed;
  };

  const setHumanizerBusy = (busy, kind = "humanize") => {
    hmBusy = busy;
    [btnDetect, btnGrammar, btnPlagiarism, btnHumanize, btnRedetect, btnUpload].forEach((b) => {
      if (!b) return;
      b.disabled = busy;
      b.classList.toggle("is-busy", busy);
    });
    if (btnHumanize) {
      if (!btnHumanize.dataset.origLabel) btnHumanize.dataset.origLabel = btnHumanize.textContent || "Humanize Text";
      btnHumanize.textContent = busy && kind === "humanize" ? "Humanizing..." : btnHumanize.dataset.origLabel;
    }
    if (btnDetect) {
      if (!btnDetect.dataset.origLabel) btnDetect.dataset.origLabel = btnDetect.textContent || "Detect AI";
      btnDetect.textContent = busy && kind === "detect" ? "Analyzing..." : btnDetect.dataset.origLabel;
    }
    if (btnGrammar) {
      if (!btnGrammar.dataset.origLabel) btnGrammar.dataset.origLabel = btnGrammar.textContent || "Grammar";
      btnGrammar.textContent = busy && kind === "grammar" ? "Checking..." : btnGrammar.dataset.origLabel;
    }
    if (btnPlagiarism) {
      if (!btnPlagiarism.dataset.origLabel) btnPlagiarism.dataset.origLabel = btnPlagiarism.textContent || "Plagiarism";
      btnPlagiarism.textContent = busy && kind === "plagiarism" ? "Scanning..." : btnPlagiarism.dataset.origLabel;
    }
  };

  const renderGrammarReport = (data, targetKind = "input") => {
    if (!grammarBox) return;
    lastGrammarTarget = targetKind;
    lastGrammarFixed = String(data?.corrected_text || "");
    const score = Number(data?.grammar_score ?? 100);
    const risk = data?.risk_level || (score >= 88 ? "human" : score >= 68 ? "mixed" : "ai");
    const issues = Array.isArray(data?.issues) ? data.issues : [];
    const headerHtml = `
      <div class="hm-summary-strip risk-${escapeHtml(risk)}">
        <div>
          <strong>Grammar Score: ${score.toFixed(1)}%</strong>
          <span class="text-xs text-muted"> · ${escapeHtml(data?.verdict || "")} (${issues.length} issue(s))</span>
        </div>
        ${lastGrammarFixed ? `<button type="button" id="btn-apply-grammar-fixes" class="btn btn-secondary btn-xs">Apply Safe Auto-Fixes (${targetKind === "output" ? "Output" : "Source"})</button>` : ""}
      </div>
    `;
    const listHtml = issues.length === 0
      ? `<div class="hm-pattern-card text-muted">No grammar, agreement, or mechanics issues detected.</div>`
      : issues.map((it) => `
          <div class="hm-pattern-card">
            <div class="flex-between">
              <strong>${escapeHtml(it.rule || "Grammar")}</strong>
              <span class="hm-sev-badge ${escapeHtml(it.severity || "warning")}">${escapeHtml(it.severity || "warning")}</span>
            </div>
            <div class="text-xs hm-diff-before mt-1"><strong>Found:</strong> "${escapeHtml(it.original || "")}"</div>
            ${it.suggestion ? `<div class="text-xs hm-diff-after mt-1"><strong>Suggestion:</strong> "${escapeHtml(it.suggestion)}"</div>` : ""}
            <div class="text-xs text-muted mt-1">${escapeHtml(it.message || "")}</div>
          </div>
        `).join("");
    grammarBox.innerHTML = headerHtml + listHtml;
    document.getElementById("btn-apply-grammar-fixes")?.addEventListener("click", () => {
      if (!lastGrammarFixed) return;
      if (lastGrammarTarget === "output" && outputEl.value.trim()) {
        outputEl.value = lastGrammarFixed;
      } else {
        inputEl.value = lastGrammarFixed;
        updateInputCounts();
      }
      showToast("Applied grammar auto-fixes cleanly.", "success", "Grammar Check");
    });
  };

  const renderPlagiarismReport = (data) => {
    if (!plagiarismBox) return;
    const origScore = Number(data?.originality_score ?? 100);
    const simPct = Number(data?.similarity_percent ?? 0);
    const risk = data?.risk_level || (simPct >= 35 ? "ai" : simPct >= 15 ? "mixed" : "human");
    const sources = Array.isArray(data?.matched_sources) ? data.matched_sources : [];
    const flagged = Array.isArray(data?.flagged_passages) ? data.flagged_passages : [];

    const headerHtml = `
      <div class="hm-summary-strip risk-${escapeHtml(risk)}">
        <div>
          <strong>Originality: ${origScore.toFixed(1)}%</strong>
          <span class="text-xs text-muted"> · Similarity Overlap: ${simPct.toFixed(1)}% · ${escapeHtml(data?.verdict || "")}</span>
        </div>
        <span class="tool-tag">${data?.web_checked ? "Live Web + Shingling" : "Local Shingling"}</span>
      </div>
      <div class="text-xs text-muted mb-2">${escapeHtml(data?.status_note || "")} (Longest matching run: ${Number(data?.longest_shared_words || 0)} words)</div>
    `;

    const srcHtml = sources.length === 0
      ? `<div class="hm-pattern-card text-muted">No significant verbatim or paraphrase matches found.</div>`
      : sources.map((s) => {
          const safeUrl = s.url ? sanitizeUrl(s.url) : "";
          const phrases = Array.isArray(s.matched_phrases) && s.matched_phrases.length
            ? `<div class="text-xs text-muted mt-1">Matched phrases: ${s.matched_phrases.map((p) => `"${escapeHtml(p)}"`).join(", ")}</div>`
            : "";
          return `
            <div class="hm-pattern-card">
              <div class="flex-between">
                <strong>${escapeHtml(s.title || "Source")}</strong>
                <span class="tool-tag">${Number(s.similarity_pct || 0).toFixed(1)}% match</span>
              </div>
              ${safeUrl && safeUrl !== "#" ? `<div class="text-xs mt-1"><a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(s.url)}</a></div>` : ""}
              ${s.snippet ? `<div class="text-xs text-muted mt-1">${escapeHtml(s.snippet)}</div>` : ""}
              ${phrases}
            </div>
          `;
        }).join("");

    const flagHtml = flagged.length
      ? `<div class="text-xs font-semibold text-muted mt-2 mb-1">FLAGGED OVERLAPPING SENTENCES (${flagged.length})</div>` +
        flagged.map((f) => `
          <div class="hm-pattern-card">
            <div class="flex-between">
              <span class="text-xs font-semibold">Sentence ${Number(f.index) + 1}</span>
              <span class="hm-sev-badge warning">${Number(f.overlap_pct || 0).toFixed(1)}%</span>
            </div>
            <div class="text-xs mt-1">${escapeHtml(f.text || "")}</div>
          </div>
        `).join("")
      : "";

    plagiarismBox.innerHTML = headerHtml + srcHtml + flagHtml;
  };

  const handleUploadedToolFile = async (file) => {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) {
      showToast("File exceeds 10 MiB upload limit.", "error", "File Upload");
      return;
    }
    setHumanizerBusy(true, "detect");
    if (statusEl) {
      window.HugurA11y?.setStatusBanner?.(statusEl, { isError: false });
      statusEl.textContent = `Extracting ${file.name}...`;
    }
    try {
      const base64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Failed to read selected file."));
        reader.readAsDataURL(file);
      });
      const res = await fetch(`${API_BASE}/api/tools/extract_file`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: file.name, base64 }),
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "File extraction failed.");
      inputEl.value = data.content || "";
      updateInputCounts();
      if (loadedFilePill) {
        loadedFilePill.classList.remove("hidden");
        loadedFilePill.innerHTML = `<span>Loaded: <strong>${escapeHtml(data.filename || file.name)}</strong> (${Number(data.word_count || 0)} words · ${escapeHtml((data.type || "txt").toUpperCase())})</span><button type="button" class="btn btn-secondary btn-xs" id="btn-clear-loaded-file">Dismiss</button>`;
        document.getElementById("btn-clear-loaded-file")?.addEventListener("click", () => {
          loadedFilePill.classList.add("hidden");
          loadedFilePill.innerHTML = "";
        });
      }
      if (statusEl) statusEl.textContent = `Loaded ${file.name}`;
      if (noteBar) noteBar.textContent = `Extracted ${Number(data.char_count || 0)} characters from ${file.name}. Click Detect AI, Grammar, Plagiarism, or Humanize Text.`;
      showToast(`Extracted text from ${file.name}`, "success", "Document Loaded");
    } catch (err) {
      if (statusEl) {
        window.HugurA11y?.setStatusBanner?.(statusEl, { isError: true });
        statusEl.textContent = "Error";
      }
      showToast(`Could not extract file: ${err.message}`, "error", "File Upload");
    } finally {
      if (fileInputEl) fileInputEl.value = "";
      setHumanizerBusy(false);
    }
  };

  btnUpload?.addEventListener("click", () => fileInputEl?.click());
  fileInputEl?.addEventListener("change", (e) => {
    const f = e.target?.files?.[0];
    if (f) handleUploadedToolFile(f);
  });
  if (sourceCardEl) {
    ["dragenter", "dragover"].forEach((ev) => {
      sourceCardEl.addEventListener(ev, (e) => {
        e.preventDefault();
        sourceCardEl.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach((ev) => {
      sourceCardEl.addEventListener(ev, (e) => {
        e.preventDefault();
        sourceCardEl.classList.remove("drag-over");
      });
    });
    sourceCardEl.addEventListener("drop", (e) => {
      const f = e.dataTransfer?.files?.[0];
      if (f) handleUploadedToolFile(f);
    });
  }

  const runGrammarCheck = async () => {
    if (hmBusy) return;
    const outTxt = outputEl.value.trim();
    const inTxt = inputEl.value.trim();
    const targetKind = outTxt ? "output" : "input";
    const txt = outTxt || inTxt;
    if (!txt) {
      showToast("Paste text or load a document before checking grammar.", "warning", "Grammar Check");
      inputEl.focus();
      return;
    }
    const tone = document.getElementById("humanizer-tone-select")?.value || "standard";
    setHumanizerBusy(true, "grammar");
    if (statusEl) {
      window.HugurA11y?.setStatusBanner?.(statusEl, { isError: false });
      statusEl.textContent = "Checking grammar...";
    }
    try {
      const res = await fetch(`${API_BASE}/api/tools/grammar`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: txt, tone, use_llm: true }),
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Grammar check failed.");
      renderGrammarReport(data, targetKind);
      document.querySelector('.humanizer-subtab[data-hm-tab="grammar"]')?.click();
      if (statusEl) statusEl.textContent = `Grammar ${data.grammar_score}% (${data.issue_count} issue(s))`;
      if (noteBar) noteBar.textContent = `Checked ${targetKind} grammar: ${data.verdict} (${data.grammar_score}%).`;
    } catch (err) {
      if (statusEl) {
        window.HugurA11y?.setStatusBanner?.(statusEl, { isError: true });
        statusEl.textContent = "Error";
      }
      showToast(`Grammar check failed: ${err.message}`, "error");
    } finally {
      setHumanizerBusy(false);
    }
  };

  const runPlagiarismCheck = async () => {
    if (hmBusy) return;
    const outTxt = outputEl.value.trim();
    const inTxt = inputEl.value.trim();
    const txt = outTxt || inTxt;
    if (!txt) {
      showToast("Paste text or load a document before checking plagiarism.", "warning", "Plagiarism Check");
      inputEl.focus();
      return;
    }
    setHumanizerBusy(true, "plagiarism");
    if (statusEl) {
      window.HugurA11y?.setStatusBanner?.(statusEl, { isError: false });
      statusEl.textContent = "Scanning originality & web matches...";
    }
    try {
      const res = await fetch(`${API_BASE}/api/tools/plagiarism`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: txt,
          reference_text: outTxt && inTxt ? inTxt : "",
          allow_web: true,
        }),
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Plagiarism check failed.");
      renderPlagiarismReport(data);
      document.querySelector('.humanizer-subtab[data-hm-tab="plagiarism"]')?.click();
      if (statusEl) statusEl.textContent = `Originality ${data.originality_score}% (${data.similarity_percent}% overlap)`;
      if (noteBar) noteBar.textContent = data.status_note || `Originality: ${data.originality_score}%`;
    } catch (err) {
      if (statusEl) {
        window.HugurA11y?.setStatusBanner?.(statusEl, { isError: true });
        statusEl.textContent = "Error";
      }
      showToast(`Plagiarism check failed: ${err.message}`, "error");
    } finally {
      setHumanizerBusy(false);
    }
  };

  const runDetect = async (targetText) => {
    if (hmBusy) return;
    const txt = (targetText !== undefined ? targetText : inputEl.value).trim();
    if (!txt) {
      if (statusEl) statusEl.textContent = "Enter text first";
      if (noteBar) noteBar.textContent = "Paste or type text in the left box before running Detect AI.";
      inputEl.focus();
      showToast("Please paste or enter text to analyze.", "warning", "AI Detector");
      return;
    }
    setHumanizerBusy(true, "detect");
    if (statusEl) {
      window.HugurA11y?.setStatusBanner?.(statusEl, { isError: false });
      statusEl.textContent = "Analyzing...";
    }
    if (noteBar) {
      window.HugurA11y?.setStatusBanner?.(noteBar, { isError: false });
      noteBar.textContent = "Analyzing writing patterns, text entropy & local model predictability...";
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 90000);
    try {
      const res = await fetch(`${API_BASE}/api/tools/detect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: txt }),
        signal: controller.signal,
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Detection failed.");
      renderDetectorReport(data, null, null);
      renderPatternsAndChanges(data, []);
      if (statusEl) statusEl.textContent = `Detected (${data.ai_probability}% AI)`;
      if (noteBar) {
        const wm = data.watermark_stats?.total_removed || 0;
        noteBar.textContent = wm > 0
          ? `Warning: ${wm} hidden zero-width/tracking character(s) found in source text.`
          : "Analyzed with statistical pattern scoring, text entropy, and local model predictability.";
      }
      document.querySelector('.humanizer-subtab[data-hm-tab="heatmap"]')?.click();
    } catch (err) {
      const msg = err?.name === "AbortError" ? "Detection timed out after 90s." : (err?.message || "Unknown error");
      if (statusEl) {
        window.HugurA11y?.setStatusBanner?.(statusEl, { isError: true });
        statusEl.textContent = "Error";
      }
      if (noteBar) {
        window.HugurA11y?.setStatusBanner?.(noteBar, { isError: true });
        noteBar.textContent = `Error: ${msg}`;
      }
      showToast(`AI Detection failed: ${msg}`, "error");
    } finally {
      clearTimeout(timer);
      setHumanizerBusy(false);
    }
  };

  const runHumanize = async () => {
    if (hmBusy) return;
    const txt = inputEl.value.trim();
    if (!txt) {
      if (statusEl) statusEl.textContent = "Enter text first";
      if (noteBar) noteBar.textContent = "Paste or type text in the left box before clicking Humanize Text.";
      inputEl.focus();
      showToast("Please enter text to humanize.", "warning", "Humanizer");
      return;
    }
    const mode = document.getElementById("humanizer-mode-select")?.value || "hybrid";
    const tone = document.getElementById("humanizer-tone-select")?.value || "standard";
    const strength = document.getElementById("humanizer-strength-select")?.value || "balanced";
    const protectedTerms = document.getElementById("humanizer-protected-input")?.value || "";
    const voiceSample = document.getElementById("humanizer-voice-sample")?.value || "";

    setHumanizerBusy(true, "humanize");
    document.querySelector('.humanizer-subtab[data-hm-tab="output"]')?.click();
    outputEl.value = "";
    outputEl.setAttribute(
      "placeholder",
      mode === "hybrid"
        ? "Running Hybrid Adversarial v2 tournament across paragraphs... Please wait."
        : "Humanizing text locally..."
    );
    const startMs = Date.now();
    const tickTimer = createVisibilityDomTimer(() => {
      const sec = Math.max(1, Math.floor((Date.now() - startMs) / 1000));
      if (btnHumanize) btnHumanize.textContent = `Humanizing... ${sec}s`;
      if (statusEl) {
        statusEl.textContent = mode === "hybrid"
          ? `Running Adversarial Tournament (${sec}s)...`
          : `Humanizing (${sec}s)...`;
      }
    }, 1000);
    if (statusEl) statusEl.textContent = mode === "hybrid" ? "Running Adversarial Tournament..." : "Humanizing...";
    if (noteBar) {
      noteBar.textContent = mode === "hybrid"
        ? "Generating adversarial candidates + SemanticGuard verification via active model..."
        : "Applying deterministic meaning-locked rewrite...";
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 180000);
    try {
      const res = await fetch(`${API_BASE}/api/tools/humanize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: txt,
          mode,
          tone,
          strength,
          protected_terms: protectedTerms,
          voice_sample: voiceSample,
        }),
        signal: controller.signal,
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Humanization failed.");

      outputEl.value = data.humanized_text || "";
      const beforeProb = data.before?.ai_probability;
      renderDetectorReport(data.after, beforeProb, data.semantic_check);
      renderPatternsAndChanges(data.before, data.changes || []);
      if (data.grammar_summary && grammarBox) {
        renderGrammarReport({
          grammar_score: data.grammar_summary.grammar_score,
          issue_count: data.grammar_summary.issue_count,
          verdict: data.grammar_summary.issue_count === 0 ? "Clean Grammar" : "Reviewed",
          issues: [],
          corrected_text: data.humanized_text || "",
        }, "output");
      }
      if (data.paraphrase_originality && plagiarismBox) {
        renderPlagiarismReport({
          originality_score: data.paraphrase_originality.originality_score,
          similarity_percent: data.paraphrase_originality.source_overlap_pct,
          longest_shared_words: data.paraphrase_originality.longest_shared_words,
          verdict: data.paraphrase_originality.source_overlap_pct < 15 ? "High Originality" : "Moderate Overlap",
          web_checked: false,
          matched_sources: [],
          flagged_passages: [],
          status_note: "Source-vs-Output paraphrase overlap checked automatically. Click 'Plagiarism' for live web source scan.",
        });
      }
      document.querySelector('.humanizer-subtab[data-hm-tab="output"]')?.click();

      const wm = data.watermark_stats?.total_removed || 0;
      const hist = Array.isArray(data.pass_history)
        ? data.pass_history.map((h) => `${h.stage}: ${h.ai_score}%`).join(" → ")
        : "";
      const notes = [`Engine: ${data.engine_used}`];
      if (hist) notes.push(hist);
      if (data.grammar_summary) notes.push(`Grammar: ${data.grammar_summary.grammar_score}%`);
      if (data.paraphrase_originality) notes.push(`Originality vs Source: ${data.paraphrase_originality.originality_score}%`);
      if (wm > 0) notes.push(`Scrubbed ${wm} hidden watermark(s)`);
      if (data.fallback_note) notes.push(data.fallback_note);
      if (noteBar) {
        window.HugurA11y?.setStatusBanner?.(noteBar, { isError: false });
        noteBar.textContent = notes.join(" · ");
      }
      if (statusEl) {
        window.HugurA11y?.setStatusBanner?.(statusEl, { isError: false });
        statusEl.textContent = `Complete (${beforeProb}% → ${data.after?.ai_probability}% AI)`;
      }
    } catch (err) {
      const msg = err?.name === "AbortError"
        ? "Request timed out after 180s. Try shorter paragraphs or Deterministic mode."
        : (err?.message || "Unknown error");
      if (statusEl) {
        window.HugurA11y?.setStatusBanner?.(statusEl, { isError: true });
        statusEl.textContent = "Error";
      }
      if (noteBar) {
        window.HugurA11y?.setStatusBanner?.(noteBar, { isError: true });
        noteBar.textContent = `Error: ${msg}`;
      }
      showToast(`Humanization failed: ${msg}`, "error");
    } finally {
      tickTimer.stop();
      clearTimeout(timeoutId);
      outputEl.setAttribute("placeholder", origOutputPlaceholder);
      setHumanizerBusy(false);
    }
  };

  btnDetect?.addEventListener("click", () => runDetect());
  btnGrammar?.addEventListener("click", () => runGrammarCheck());
  btnPlagiarism?.addEventListener("click", () => runPlagiarismCheck());
  btnHumanize?.addEventListener("click", () => runHumanize());
  btnExportTxt?.addEventListener("click", () => {
    const out = outputEl.value || inputEl.value;
    if (!out.trim()) {
      showToast("No text to export yet.", "info");
      return;
    }
    const blob = new Blob([out], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "hugur_humanized_output.txt";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  });
  btnRedetect?.addEventListener("click", () => {
    const out = outputEl.value.trim();
    if (!out) {
      showToast("Humanize text first before re-detecting.", "info");
      return;
    }
    runDetect(out);
  });
  document.getElementById("btn-humanizer-copy")?.addEventListener("click", async () => {
    const out = outputEl.value;
    if (!out) return;
    if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
      showToast("Could not copy humanized text to clipboard.", "error");
      return;
    }
    try {
      await navigator.clipboard.writeText(out);
      showToast("Humanized text copied to clipboard.", "success", "Copied");
    } catch {
      showToast("Could not copy humanized text to clipboard.", "error");
    }
  });
  document.getElementById("btn-humanizer-clear")?.addEventListener("click", () => {
    inputEl.value = "";
    outputEl.value = "";
    updateInputCounts();
    if (noteBar) noteBar.textContent = "";
    if (statusEl) statusEl.textContent = "Ready";
    if (loadedFilePill) {
      loadedFilePill.classList.add("hidden");
      loadedFilePill.innerHTML = "";
    }
    if (grammarBox) grammarBox.innerHTML = `<div class="text-muted text-sm">Run <strong>Grammar</strong> or <strong>Humanize Text</strong> to inspect subject-verb concord, articles, mechanics, and 1-click auto-fixes.</div>`;
    if (plagiarismBox) plagiarismBox.innerHTML = `<div class="text-muted text-sm">Run <strong>Plagiarism</strong> or <strong>Humanize Text</strong> to check n-gram originality, paraphrase distance against source, and live web matches.</div>`;
    document.getElementById("hm-verdict-banner")?.classList.add("hidden");
    document.getElementById("hm-source-risk-pill")?.classList.add("hidden");
    document.getElementById("hm-output-risk-pill")?.classList.add("hidden");
    document.getElementById("hm-stat-ai-delta")?.classList.add("hidden");
    applyRiskClasses(document.getElementById("hm-stat-ai-card"), null);
    applyRiskClasses(document.getElementById("hm-stat-fidelity-card"), null);
    applyRiskClasses(document.getElementById("hm-source-card"), null);
    applyRiskClasses(document.getElementById("hm-output-card"), null);
    const aiScoreEl = document.getElementById("hm-stat-ai-score");
    if (aiScoreEl) aiScoreEl.textContent = "--%";
    const fidelityEl = document.getElementById("hm-stat-fidelity");
    if (fidelityEl) fidelityEl.textContent = "--%";
    const verdictEl = document.getElementById("hm-stat-verdict");
    if (verdictEl) verdictEl.textContent = "Run Detect or Humanize";
  });
  document.getElementById("btn-humanizer-load-sample")?.addEventListener("click", () => {
    inputEl.value =
      "It is worth noting that modern neural architectures are not just statistical predictors, but a pivotal cornerstone in today's ever-evolving technological landscape. Moreover, these robust and seamless systems leverage multifaceted embeddings to bolster accuracy by 34.5% across 12 benchmarks (Smith et al., 2025) — underscoring a groundbreaking paradigm shift. Furthermore, researchers must delve into intricate trade-offs in order to foster transparent, reliable, and scalable deployments. Ultimately, this serves as a testament to how thoughtful engineering shapes the future.";
    updateInputCounts();
  });
}


export function updateGithubTokenStorageCopy(isWin) {
  const storageEl = document.getElementById("github-token-storage-copy");
  if (!storageEl) return;
  storageEl.textContent = isWin
    ? "protected with Windows Credential Protection"
    : "stored locally with owner-only file permissions";
}

export function applyPlatformOsCopy(platformOs) {
  const norm = String(platformOs || "").trim().toLowerCase();
  if (norm) _detectedPlatformOs = norm;
  const isWin = _detectedPlatformOs === "windows";
  const vramLabel = document.getElementById("doc-vram-label");
  if (vramLabel) {
    vramLabel.textContent = isWin ? "GPU VRAM & WDDM Headroom:" : "GPU VRAM Headroom:";
  }
  updateGithubTokenStorageCopy(isWin);
}

export async function loadSystemCapabilities() {
  try {
    const res = await fetch(`${API_BASE}/api/system/capabilities`);
    if (!res.ok) return null;
    const caps = await res.json();
    window.__HUGUR_CAPABILITIES__ = caps;
    applySystemCapabilitiesToUI(caps);
    return caps;
  } catch (err) {
    console.warn("Could not load system capabilities:", err);
    return null;
  }
}

export function applySystemCapabilitiesToUI(caps) {
  if (!caps || typeof caps !== "object") return;
  const isWin = caps.os_family === "windows";
  updateGithubTokenStorageCopy(isWin);
  const de = caps.desktop_environment || (isWin ? "Windows" : "Linux");
  const traySupported = caps.tray_supported !== false;
  const notifSupported = caps.notifications_available !== false;

  const titleEl = document.getElementById("lifecycle-card-title");
  if (titleEl) {
    titleEl.textContent = isWin
      ? "Application Lifecycle & Background Task Tray"
      : "Application Lifecycle & System Tray";
  }

  const descEl = document.getElementById("lifecycle-card-desc");
  if (descEl) {
    descEl.textContent = isWin
      ? "Configure whether closing the window keeps HUGUR Studio running in the background (Windows Task Tray) or terminates the app completely."
      : `Configure whether closing the window keeps HUGUR Studio running in the background (${de} System Tray) or terminates the app completely.`;
  }

  const trayHintEl = document.getElementById("lifecycle-tray-hint");
  if (trayHintEl) {
    trayHintEl.textContent = isWin
      ? "When set to Run in Background, clicking [X] minimizes HUGUR Studio to the Windows Taskbar Notification Area (System Tray). Cowork multi-agent teams, thinking, and background chat tasks continue running uninterrupted without consuming high CPU."
      : `When set to Run in Background, clicking [X] minimizes HUGUR Studio to the ${de} StatusNotifier tray. Cowork multi-agent teams, thinking, and background chat tasks continue running uninterrupted without consuming high CPU.`;
  }

  const trayRadio = document.querySelector('input[name="setting-close-behavior"][value="tray"]');
  const exitRadio = document.querySelector('input[name="setting-close-behavior"][value="exit"]');
  const trayPill = document.getElementById("pill-close-tray");
  const trayDisabledReason = document.getElementById("lifecycle-tray-disabled-reason");

  if (trayRadio) {
    trayRadio.disabled = !traySupported;
    if (!traySupported) {
      if (trayRadio.checked && exitRadio) {
        exitRadio.checked = true;
        localStorage.setItem("pai_close_behavior", "exit");
        invokeTauri("set_close_behavior", { toTray: false });
      }
      if (trayPill) {
        trayPill.style.opacity = "0.55";
        trayPill.style.cursor = "not-allowed";
      }
      if (trayDisabledReason) {
        trayDisabledReason.textContent =
          caps.tray_reason ||
          `System tray is not available in ${de}. Closing the window will quit HUGUR Studio cleanly.`;
        trayDisabledReason.classList.remove("hidden");
      }
    } else {
      if (trayPill) {
        trayPill.style.opacity = "";
        trayPill.style.cursor = "";
      }
      if (trayDisabledReason) {
        trayDisabledReason.textContent = "";
        trayDisabledReason.classList.add("hidden");
      }
    }
  }

  const notifyLabel = document.getElementById("lifecycle-notify-label");
  const notifyCheckbox = document.getElementById("setting-notify-complete");
  const notifyReason = document.getElementById("lifecycle-notify-disabled-reason");
  if (notifyLabel) {
    notifyLabel.textContent = isWin
      ? "Show Windows Desktop Notification when a background task or Cowork sprint completes"
      : `Show ${de} Desktop Notification when a background task or Cowork sprint completes`;
  }
  if (notifyCheckbox) {
    notifyCheckbox.disabled = !notifSupported;
    if (!notifSupported) {
      notifyCheckbox.checked = false;
      if (notifyReason) {
        notifyReason.textContent = "Desktop notification daemon is not available in this session.";
        notifyReason.classList.remove("hidden");
      }
    } else if (notifyReason) {
      notifyReason.textContent = "";
      notifyReason.classList.add("hidden");
    }
  }

  const metaEl = document.getElementById("lifecycle-desktop-env-meta");
  if (metaEl && !isWin) {
    const ownMode = caps.ollama_service_ownership?.mode || "stopped";
    const portalLabel = caps.portal_available ? "XDG Portal active" : `Picker: ${caps.folder_picker_backend || "fallback"}`;
    metaEl.textContent = `Desktop: ${de} (${caps.session_type || "unknown"}) · ${portalLabel} · Ollama service: ${ownMode}`;
    metaEl.classList.remove("hidden");
  }
}

export function renderInlineFitMatrix(matrixRows, deepSnap, isWinPlatform) {
  const snap = deepSnap || {};
  const tierBadge = document.getElementById("hw-compute-tier-badge");
  const tier = (snap.budget && snap.budget.compute_tier) || "BALANCED";
  if (tierBadge) {
    const spillRisk = snap.vram_spillover_risk != null ? snap.vram_spillover_risk : snap.wddm_spillover_risk;
    const spillTag = spillRisk ? (isWinPlatform ? " | WDDM SPILL" : " | VRAM SPILL") : "";
    tierBadge.textContent = `TIER: ${tier}${spillTag}`;
    tierBadge.className = "badge " + (tier === "COMPRESSED" ? "badge-unverified" : "badge-info");
  }
  const advEl = document.getElementById("hw-inline-advisory");
  if (advEl) {
    const advs = Array.isArray(snap.advisories) ? snap.advisories : [];
    if (advs.length > 0) {
      advEl.textContent = advs.join(" | ");
      advEl.classList.remove("hidden");
      advEl.classList.add("warn");
    } else {
      advEl.classList.add("hidden");
    }
  }
  const listEl = document.getElementById("hw-fit-matrix-list");
  if (!listEl) return;
  listEl.replaceChildren();
  const rows = Array.isArray(matrixRows) ? matrixRows : [];
  if (rows.length === 0) {
    const emptyMsg = document.createElement("div");
    emptyMsg.className = "hw-fit-meta";
    emptyMsg.textContent = "No local GGUF/Ollama models found for KV-cache sizing.";
    listEl.appendChild(emptyMsg);
    return;
  }
  rows.slice(0, 6).forEach((m) => {
    const row = document.createElement("div");
    row.className = "hw-fit-row";
    const top = document.createElement("div");
    top.className = "hw-fit-row-top";
    const titleEl = document.createElement("strong");
    titleEl.textContent = m.model || m.model_id || m.name || "model";
    const badgeEl = document.createElement("span");
    badgeEl.className = "badge " + (m.fit_mode === "GPU_FULL" ? "badge-verified" : m.fit_mode === "LOW_HEADROOM_WARN" ? "badge-contradicted" : "badge-unverified");
    badgeEl.textContent = m.fit_mode || "UNKNOWN";
    top.appendChild(titleEl);
    top.appendChild(badgeEl);
    const metaEl = document.createElement("div");
    metaEl.className = "hw-fit-meta";
    metaEl.textContent = `ctx=${m.recommended_ctx_size ?? "?"} · kv=${m.kv_dtype || "q8_0"} (${m.kv_cache_gb ?? "?"} GB) · layers=${m.n_gpu_layers ?? "?"} · cache_ram=${m.cache_ram_mb ?? 0} MB`;
    row.appendChild(top);
    row.appendChild(metaEl);
    listEl.appendChild(row);
  });
}

export function applyDoctorHardwareTelemetry(data, options) {
  if (!data || typeof data !== "object") return;
  const opts = options || {};
  const hw = data.hardware || {};
  const deep = data.deep_hardware || {};
  const deepCpu = deep.cpu || {};
  const deepMem = deep.memory || {};
  if (data.platform_os && typeof applyPlatformOsCopy === "function") {
    applyPlatformOsCopy(data.platform_os);
  }
  const detectedOs = typeof _detectedPlatformOs !== "undefined" ? _detectedPlatformOs : "";
  const isWinPlatform =
    detectedOs === "windows" ||
    String(data.platform_os || "").toLowerCase() === "windows" ||
    String(deep.os_backend || "").toLowerCase() === "win32";

  const elPlatform = document.getElementById("doc-platform");
  const platformText = hw.os || data.platform || deep.os || (typeof window !== "undefined" && window.__HUGUR_CAPABILITIES__?.os_family);
  if (elPlatform && (platformText || data.hardware)) {
    elPlatform.textContent = platformText || "Unknown OS";
  }

  const elCpu = document.getElementById("doc-cpu");
  if (elCpu) {
    const cpuName = hw.cpu || deepCpu.name;
    const isaOn = Object.keys(deepCpu.isa || {}).filter((k) => deepCpu.isa[k]).join(",");
    elCpu.textContent = cpuName
      ? `${cpuName} (${deepCpu.physical_cores || hw.cores || "?"}C/${deepCpu.logical_cores || hw.threads || "?"}T${isaOn ? ", " + isaOn.toUpperCase() : ""})`
      : "Multi-Core CPU";
  }

  const elGpu = document.getElementById("doc-gpu");
  if (elGpu) {
    if (Array.isArray(hw.gpus) && hw.gpus.length > 0) {
      elGpu.textContent = hw.gpus.join(", ");
    } else if (deep.gpu && Array.isArray(deep.gpu.gpus) && deep.gpu.gpus.length > 0) {
      elGpu.textContent = deep.gpu.gpus
        .map((g) => (g.vram_total_mb ? `${g.name || "Graphics Adapter"} (${(g.vram_total_mb / 1024).toFixed(1)} GB VRAM)` : g.name || "Graphics Adapter"))
        .join(", ");
    } else if (data.hardware) {
      elGpu.textContent = "Graphics Controller";
    }
  }

  const elRam = document.getElementById("doc-ram");
  const ramObj = data.ram || (deepMem.total_phys_mb != null
    ? {
        total_gb: Math.round((deepMem.total_phys_mb / 1024) * 100) / 100,
        available_gb: deepMem.avail_phys_mb != null ? Math.round((deepMem.avail_phys_mb / 1024) * 100) / 100 : null,
        commit_pct: deepMem.commit_pct,
      }
    : {});
  if (elRam) {
    const avGb = ramObj.available_gb != null ? `${ramObj.available_gb} GB Free` : "";
    const comPct = ramObj.commit_pct != null ? ` | Commit ${ramObj.commit_pct}%` : "";
    const totalGb = hw.ram_total_gb || ramObj.total_gb;
    if (totalGb) {
      elRam.textContent = `${totalGb} GB Total (${avGb}${comPct})`;
    } else if (data.ram || data.hardware) {
      elRam.textContent = "16 GB";
    }
  }

  const elVram = document.getElementById("doc-vram");
  if (elVram && deep.gpu) {
    const gpus = (deep.gpu && deep.gpu.gpus) || [];
    const g0 = gpus[0] || {};
    if (g0.vram_free_mb != null && g0.vram_total_mb != null) {
      const tempStr = g0.temp_c != null ? `, ${g0.temp_c}°C` : "";
      const spillRisk = deep.vram_spillover_risk != null ? deep.vram_spillover_risk : deep.wddm_spillover_risk;
      const spill = spillRisk ? (isWinPlatform ? " [WDDM Spill Risk]" : " [VRAM Spill Risk]") : "";
      elVram.textContent = `${g0.vram_free_mb} / ${g0.vram_total_mb} MB Free${tempStr}${spill}`;
    } else {
      elVram.textContent = g0.name ? `${g0.name} (Shared/Vulkan)` : "Shared Graphics";
    }
  }

  const inlineProfSel = document.getElementById("setting-hw-profile");
  if (inlineProfSel && !opts.keepProfile && data.profile) {
    inlineProfSel.value = data.profile;
    if (typeof _activeHwProfile !== "undefined") {
      (typeof __set__activeHwProfile === "function" ? __set__activeHwProfile(data.profile) : (globalThis._activeHwProfile = (data.profile)));
      (typeof __set__hwProfileInitialized === "function" ? __set__hwProfileInitialized(true) : (globalThis._hwProfileInitialized = (true)));
    }
    if (typeof syncHardwareProfileSelects === "function") {
      syncHardwareProfileSelects(data.profile);
    }
  }

  if (Array.isArray(data.fit_matrix)) {
    if (typeof applyFitMatrixRows === "function") {
      applyFitMatrixRows(data.fit_matrix);
    }
    renderInlineFitMatrix(data.fit_matrix, deep, isWinPlatform);
  }

  const elStorage = document.getElementById("doc-storage");
  const storageObj = hw.storage || deep.storage;
  if (elStorage) {
    if (storageObj && storageObj.free_gb != null && storageObj.total_gb != null) {
      elStorage.textContent = `${storageObj.free_gb} GB Free / ${storageObj.total_gb} GB Total (${storageObj.drive})`;
    } else if (data.hardware) {
      elStorage.textContent = "Disk Storage Ready";
    }
  }

  const elModel = document.getElementById("doc-model");
  if (elModel && (data.active_model || data.hardware)) {
    elModel.textContent = data.active_model || (typeof activeModel !== "undefined" ? activeModel : "");
  }

  const elPython = document.getElementById("doc-python");
  if (elPython && (data.python_version || data.hardware)) {
    elPython.textContent = data.python_version || "3.14";
  }
}

if (typeof window !== "undefined") {
  window.applyDoctorHardwareTelemetry = applyDoctorHardwareTelemetry;
}

export async function loadDoctorTelemetry(opts) {
  try {
    const freshParam = opts && opts.fresh ? "&fresh=1" : "";
    const res = await fetch(`${API_BASE}/api/doctor?include_fit_matrix=1${freshParam}`);
    const data = await res.json();
    const deep = data.deep_hardware || {};
    applyDoctorHardwareTelemetry(data);

    refreshRuntimeDiagnosticsSummary();

    // Refresh shared hardware cache & update Settings concise read-only summary
    setupHardwareReadinessControls();
    window.__refreshSettingsInlineMatrix = (profOverride) =>
      refreshHardwareFitCache({ profileOverride: profOverride || null, force: true });
    if (deep && Object.keys(deep).length > 0) {
      hwFitCache.deepHardware = deep;
      if (data.profile) {
        hwFitCache.profile = data.profile;
      }
      if (Array.isArray(data.fit_matrix)) {
        hwFitCache.fitMatrix = data.fit_matrix;
        hwFitCache.fitByModel = new Map();
        data.fit_matrix.forEach((row) => {
          const key = normalizeFitModelKey(row.model || row.model_id || row.name);
          if (key) hwFitCache.fitByModel.set(key, row);
        });
        hwFitCache.lastFetchedAt = Date.now();
      }
      renderHardwareReadinessSummary();
    }
    if (!Array.isArray(data.fit_matrix)) {
      refreshHardwareFitCache({ force: Boolean(opts && opts.fresh) });
    } else if (Array.isArray(availableModels) && availableModels.length > 0) {
      renderInstalledModels(availableModels);
      populateModelSelectors(availableModels);
    }
  } catch (err) {
    console.error("Telemetry error:", err);
  }
}

export const WEATHER_SVGS = {
  clear_day: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="12" cy="12" r="5" fill="#F59E0B"/>
    <path d="M12 2v2.5M12 19.5V22M4.93 4.93l1.77 1.77M17.3 17.3l1.77 1.77M2 12h2.5M19.5 12H22M6.7 17.3l-1.77 1.77M19.07 4.93l-1.77 1.77" stroke="#FBBF24" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  clear_night: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" fill="#FBBF24" stroke="#F59E0B" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="19" cy="4" r="1" fill="#38BDF8"/>
    <circle cx="16" cy="7" r="0.75" fill="#38BDF8"/>
  </svg>`,
  partly_cloudy_day: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="8.5" cy="8.5" r="4" fill="#F59E0B"/>
    <path d="M8.5 2.5v1.5M4.6 4.6l1.1 1.1M2.5 8.5H4M12.4 4.6l-1.1 1.1" stroke="#FBBF24" stroke-width="1.5" stroke-linecap="round"/>
    <path d="M6 17.5A4.5 4.5 0 0 1 10.5 13H11a4.8 4.8 0 0 1 9.4 1.2 3.2 3.2 0 0 1-1.4 6.3H6a4.5 4.5 0 0 1 0-9z" fill="#38BDF8" fill-opacity="0.9" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
  </svg>`,
  partly_cloudy_night: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M12 3a5 5 0 0 0 5 5 5 5 0 0 0 1.2-.15A6 6 0 0 1 11 11a6 6 0 0 1 1-8z" fill="#FBBF24" stroke="#F59E0B" stroke-width="0.8"/>
    <path d="M6 17.5A4.5 4.5 0 0 1 10.5 13H11a4.8 4.8 0 0 1 9.4 1.2 3.2 3.2 0 0 1-1.4 6.3H6a4.5 4.5 0 0 1 0-9z" fill="#38BDF8" fill-opacity="0.85" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
  </svg>`,
  clear: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="12" cy="12" r="5" fill="#F59E0B"/>
    <path d="M12 2v2.5M12 19.5V22M4.93 4.93l1.77 1.77M17.3 17.3l1.77 1.77M2 12h2.5M19.5 12H22M6.7 17.3l-1.77 1.77M19.07 4.93l-1.77 1.77" stroke="#FBBF24" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  partly_cloudy: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="8.5" cy="8.5" r="4" fill="#F59E0B"/>
    <path d="M8.5 2.5v1.5M4.6 4.6l1.1 1.1M2.5 8.5H4M12.4 4.6l-1.1 1.1" stroke="#FBBF24" stroke-width="1.5" stroke-linecap="round"/>
    <path d="M6 17.5A4.5 4.5 0 0 1 10.5 13H11a4.8 4.8 0 0 1 9.4 1.2 3.2 3.2 0 0 1-1.4 6.3H6a4.5 4.5 0 0 1 0-9z" fill="#38BDF8" fill-opacity="0.9" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
  </svg>`,
  cloudy: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 17a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 9.5a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#94A3B8" stroke="#64748B" stroke-width="1.5" stroke-linejoin="round"/>
  </svg>`,
  rain: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 13.5a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 6a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#64748B" stroke="#475569" stroke-width="1.2" stroke-linejoin="round"/>
    <path d="M8 16.5l-1.2 3.5M12 16.5l-1.2 3.5M16 16.5l-1.2 3.5" stroke="#0284C7" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  showers: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 13.5a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 6a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#38BDF8" fill-opacity="0.8" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
    <path d="M7.5 16.5l-1 3M11.5 16.5l-1 3M15.5 16.5l-1 3" stroke="#38BDF8" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  thunderstorm: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 12.5a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 5a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#475569" stroke="#334155" stroke-width="1.2" stroke-linejoin="round"/>
    <path d="M11.5 11l-2 4h3l-1.5 5 4.5-6h-3l1.5-3z" fill="#F59E0B" stroke="#FBBF24" stroke-width="0.8" stroke-linejoin="round"/>
  </svg>`,
  fog: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M4 8h16M3 12h18M5 16h14" stroke="#94A3B8" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
};

// Weather telemetry is strictly on-demand via /weather [city] in Chat (no startup polling).

let preflightPollTimer = null;


export let latestPreflightData = null;
export let openOnlineConsentModalFn = null;
export let pendingZeroKeyPreset = null;
export let preflightDismissed = false;
let zeroKeyAutoRegistered = false;


export function isZeroKeyOnlineConsented(pf) {
  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    return false;
  }
  if (pf && pf.cloud && typeof pf.cloud.internet_enabled === "boolean") {
    return Boolean(pf.cloud.internet_enabled);
  }
  return Boolean(typeof toggleInternet !== "undefined" && toggleInternet && toggleInternet.checked);
}

export const ZERO_KEY_BANNER_DISMISSED_KEY = "hugur_zero_key_banner_dismissed";
export const ZERO_KEY_CLOUD_PRESETS = [
  {
    id: "kilo",
    name: "Kilo Gateway",
    shortLabel: "Kilo Gateway (Zero-Key)",
    model_name: "nvidia/nemotron-3-super-120b-a12b:free",
    provider_url: "https://api.kilo.ai/api/gateway/v1",
    model_type: "chat",
  },
  {
    id: "llm7",
    name: "LLM7.io",
    shortLabel: "LLM7.io (Zero-Key)",
    model_name: "gpt-oss-20b",
    provider_url: "https://api.llm7.io/v1",
    model_type: "chat",
  },
  {
    id: "ovh",
    name: "OVH AI",
    shortLabel: "OVH AI (Zero-Key)",
    model_name: "Meta-Llama-3_3-70B-Instruct",
    provider_url: "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
    model_type: "chat",
  },
  {
    id: "aihorde",
    name: "AI Horde",
    shortLabel: "AI Horde (Zero-Key)",
    model_name: "koboldcpp/Mixtral-8x7B-Instruct-v0.1",
    provider_url: "https://oai.aihorde.net/v1",
    model_type: "chat",
  },
  {
    id: "pollinations",
    name: "Pollinations",
    shortLabel: "Pollinations (Zero-Key)",
    model_name: "openai",
    provider_url: "https://text.pollinations.ai/openai",
    model_type: "chat",
  },
];

export function findZeroKeyPresetForModel(modelName) {
  const m = String(modelName || "").trim();
  if (!m) return null;
  const direct = ZERO_KEY_CLOUD_PRESETS.find((p) => p.model_name === m);
  if (direct) return direct;
  const providers = window.__cloudProviders || [];
  const matchedProv = providers.find((p) => p.zero_key && Array.isArray(p.models) && p.models.includes(m));
  if (matchedProv) {
    const byId = ZERO_KEY_CLOUD_PRESETS.find((p) => p.id === matchedProv.id);
    if (byId) return byId;
    return {
      id: matchedProv.id,
      name: String(matchedProv.name || matchedProv.id || "Zero-Key Cloud").replace(/\s*\(Zero-Key.*\)$/i, ""),
      shortLabel: matchedProv.name || `${matchedProv.id} (Zero-Key)`,
      model_name: m,
      provider_url: "",
      model_type: "chat",
    };
  }
  return null;
}

export function getOllamaOsGuidance(pf) {
  const ol = (pf && pf.ollama) || {};
  if (ol.platform_label && ol.download_url) {
    return {
      platform: ol.platform || "desktop",
      label: ol.platform_label,
      downloadUrl: ol.download_url,
      installCommand: ol.install_command || "",
      installHint: ol.install_hint || `Install Ollama for ${ol.platform_label} to run local AI models offline.`,
    };
  }
  const ua = (typeof navigator !== "undefined" ? `${navigator.platform || ""} ${navigator.userAgent || ""}` : "").toLowerCase();
  if (ua.includes("linux")) {
    return {
      platform: "linux",
      label: "Linux",
      downloadUrl: "https://ollama.com/download/linux",
      installCommand: "curl -fsSL https://ollama.com/install.sh | sh",
      installHint: "Run the official Linux install script in your terminal or visit ollama.com/download/linux.",
    };
  }
  if (ua.includes("mac") || ua.includes("darwin")) {
    return {
      platform: "macos",
      label: "macOS",
      downloadUrl: "https://ollama.com/download/mac",
      installCommand: "brew install ollama",
      installHint: "Download Ollama for macOS or run brew install ollama.",
    };
  }
  return {
    platform: "windows",
    label: "Windows",
    downloadUrl: "https://ollama.com/download/windows",
    installCommand: "winget install Ollama.Ollama",
    installHint: "Download the Ollama Windows installer or run winget install Ollama.Ollama.",
  };
}

export async function activateZeroKeyPreset(preset, { silent = false } = {}) {
  if (!preset || !preset.model_name || !preset.provider_url) return false;
  if (!isZeroKeyOnlineConsented(latestPreflightData)) {
    const consentModalFn =
      typeof openOnlineConsentModalFn === "function"
        ? openOnlineConsentModalFn
        : typeof globalThis.openOnlineConsentModalFn === "function"
          ? globalThis.openOnlineConsentModalFn
          : typeof openOnlineConsentModal === "function"
            ? openOnlineConsentModal
            : null;
    if (!silent && consentModalFn) {
      consentModalFn("zero_key_cloud", preset);
    }
    return false;
  }
  try {
    const saveRes = await fetch(`${API_BASE}/api/cloud/save_model`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model_name: preset.model_name,
        provider_url: preset.provider_url,
        api_key: "",
        model_type: preset.model_type || "chat",
        provider: preset.id,
      }),
    });
    const saveData = await saveRes.json().catch(() => ({}));
    const isBuiltinZeroKey = (window.__cloudProviders || []).some((p) => p.id === preset.id && p.zero_key);
    if ((!saveRes.ok || !saveData.success) && !isBuiltinZeroKey) {
      if (!silent) {
        showToast(saveData.error || `Failed to activate ${preset.name}.`, "error");
      }
      return false;
    }

    const switchRes = await fetch(`${API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: preset.model_name }),
    });
    const switchData = await switchRes.json().catch(() => ({}));
    if (switchRes.ok && switchData.success) {
      (typeof __set_activeModel === "function" ? __set_activeModel(preset.model_name) : (globalThis.activeModel = (preset.model_name)));
    }

    await loadCloudModels();
    if (headerModelSelect) {
      headerModelSelect.value = preset.model_name;
    }
    populateModelSelectors(availableModels);
    updateTriggerLabel(preset.shortLabel || `${preset.name} (Zero-Key)`);
    updateChatPlaceholderForActiveModel();
    updateVirtualModelsBarActive(activeModel);
    updateZeroKeySetupBanner();
    if (!silent) {
      showToast(`Switched to ${preset.shortLabel || preset.name}`, "success", "Zero-Key Cloud");
    }
    return true;
  } catch (err) {
    console.warn("Zero-key preset activation warning:", err);
    if (!silent) {
      showToast(`Failed to switch provider: ${err.message}`, "error");
    }
    return false;
  }
}

export async function ensureZeroKeyFallbackOnStartup(pf) {
  if (zeroKeyAutoRegistered) return;
  const localModels = (pf && pf.models && Array.isArray(pf.models.installed))
    ? pf.models.installed
    : (availableModels || []);
  if (localModels.length > 0) {
    // Returning user with local Ollama models: select local model and keep banner hidden.
    return;
  }

  if (!isZeroKeyOnlineConsented(pf)) {
    return;
  }

  const configuredCloud = (window.__configuredCloudModels && window.__configuredCloudModels.length > 0)
    ? window.__configuredCloudModels
    : ((pf && pf.cloud && Array.isArray(pf.cloud.configured_models)) ? pf.cloud.configured_models : []);
  const hasSavedCloudChat = configuredCloud.some((cm) => (cm.model_type || "chat").toLowerCase() === "chat");
  const hasUserApiKeys = (window.__cloudProviders || []).some((p) => !p.zero_key && (p.key_count || 0) > 0);

  if (hasSavedCloudChat || hasUserApiKeys) {
    // Respect user's already-configured cloud model; ensure a valid model is selected if activeModel is still "auto".
    if ((!activeModel || activeModel === "auto") && configuredCloud.length > 0) {
      const firstChat = configuredCloud.find((cm) => (cm.model_type || "chat").toLowerCase() === "chat");
      if (firstChat && firstChat.model_name) {
        (typeof __set_activeModel === "function" ? __set_activeModel(firstChat.model_name) : (globalThis.activeModel = (firstChat.model_name)));
        populateModelSelectors(availableModels);
      }
    }
    return;
  }

  zeroKeyAutoRegistered = true;
  const defaultPreset = ZERO_KEY_CLOUD_PRESETS[0]; // Kilo Gateway
  await activateZeroKeyPreset(defaultPreset, { silent: true });
}

let zeroKeyProviderMenuController = null;

export function renderZeroKeyProviderPopover() {
  const popover = document.getElementById("zero-key-provider-popover");
  if (!popover) return;
  popover.innerHTML = "";
  const activePreset = findZeroKeyPresetForModel(activeModel);

  ZERO_KEY_CLOUD_PRESETS.forEach((preset) => {
    const btn = document.createElement("button");
    btn.type = "button";
    const isAct = Boolean(activePreset && activePreset.id === preset.id);
    btn.className = `zero-key-provider-option${isAct ? " is-active" : ""}`;
    btn.setAttribute("role", "menuitem");
    btn.setAttribute("tabindex", "-1");
    btn.dataset.providerId = preset.id;

    const nameSpan = document.createElement("span");
    nameSpan.textContent = preset.shortLabel;
    const metaSpan = document.createElement("span");
    metaSpan.className = "zero-key-provider-meta";
    metaSpan.textContent = isAct ? "Active" : preset.model_name;

    btn.appendChild(nameSpan);
    btn.appendChild(metaSpan);
    btn.addEventListener("click", async () => {
      closeZeroKeyProviderPopover({ restoreFocus: true });
      await activateZeroKeyPreset(preset, { silent: false });
    });
    popover.appendChild(btn);
  });

  const divider = document.createElement("div");
  divider.className = "zero-key-provider-divider";
  divider.setAttribute("role", "separator");
  popover.appendChild(divider);

  const manageBtn = document.createElement("button");
  manageBtn.type = "button";
  manageBtn.className = "zero-key-provider-option";
  manageBtn.setAttribute("role", "menuitem");
  manageBtn.setAttribute("tabindex", "-1");
  manageBtn.textContent = "Configure Custom Cloud Keys...";
  manageBtn.addEventListener("click", () => {
    closeZeroKeyProviderPopover({ restoreFocus: false });
    if (typeof switchTab === "function") switchTab("cloud");
  });
  popover.appendChild(manageBtn);

  if (zeroKeyProviderMenuController && typeof zeroKeyProviderMenuController.syncRovingTabindex === "function") {
    zeroKeyProviderMenuController.syncRovingTabindex();
  }
}

export function openZeroKeyProviderPopover(options = {}) {
  const popover = document.getElementById("zero-key-provider-popover");
  const trigger = document.getElementById("btn-banner-switch-provider");
  if (!popover || !trigger) return;
  renderZeroKeyProviderPopover();
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("zero-key-provider-popover")) {
    DisclosureOverlayController.open("zero-key-provider-popover", {
      trigger,
      focus: !zeroKeyProviderMenuController,
    });
  } else {
    popover.classList.remove("hidden");
    popover.setAttribute("aria-hidden", "false");
    try { popover.inert = false; } catch { /* ignore */ }
    popover.removeAttribute("inert");
    trigger.setAttribute("aria-expanded", "true");
  }
  if (zeroKeyProviderMenuController) {
    zeroKeyProviderMenuController.syncRovingTabindex();
    const focusMode = options.focusMode || "first";
    if (focusMode === "last") {
      zeroKeyProviderMenuController.focusLastItem();
    } else if (focusMode === "initial") {
      zeroKeyProviderMenuController.focusInitialItem();
    } else if (focusMode !== "none") {
      zeroKeyProviderMenuController.focusFirstItem();
    }
  }
}

export function closeZeroKeyProviderPopover(options = {}) {
  const popover = document.getElementById("zero-key-provider-popover");
  const trigger = document.getElementById("btn-banner-switch-provider");
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("zero-key-provider-popover")) {
    DisclosureOverlayController.close("zero-key-provider-popover", {
      restoreFocus: Boolean(options && options.restoreFocus),
    });
    return;
  }
  if (popover) {
    popover.classList.add("hidden");
    popover.setAttribute("aria-hidden", "true");
    try { popover.inert = true; } catch { /* ignore */ }
    popover.setAttribute("inert", "");
  }
  if (trigger) trigger.setAttribute("aria-expanded", "false");
}

export function formatInlineHardwareSummary(data) {
  const hw = (data && data.hardware) || {};
  const parts = [];
  if (hw.ram_total_gb) {
    parts.push(`${Math.round(Number(hw.ram_total_gb))} GB RAM`);
  }
  if (hw.vram_total_gb && Number(hw.vram_total_gb) > 0) {
    parts.push(`${Number(hw.vram_total_gb).toFixed(Number(hw.vram_total_gb) % 1 === 0 ? 0 : 1)} GB VRAM`);
  } else if (Array.isArray(hw.gpus) && hw.gpus.length > 0) {
    const m = String(hw.gpus[0]).match(/(\d+(?:\.\d+)?)\s*GB\s*VRAM/i);
    if (m) parts.push(`${m[1]} GB VRAM`);
  }
  const freeGb = (data && data.models && data.models.storage && data.models.storage.free_gb)
    ?? (hw.storage && hw.storage.free_gb);
  if (freeGb !== undefined && freeGb !== null && Number(freeGb) > 0) {
    parts.push(`${Math.round(Number(freeGb))} GB Free`);
  }
  if (parts.length === 0) {
    return "";
  }
  return `Detected: ${parts.join(" · ")}`;
}

export function resolveZeroKeySetupPreset(presetOrBtn) {
  if (presetOrBtn && typeof presetOrBtn === "object" && presetOrBtn.model_name && presetOrBtn.provider_url) {
    return presetOrBtn;
  }
  const cloudCfg = latestPreflightData && latestPreflightData.zero_key_cloud;
  if (cloudCfg && cloudCfg.provider) {
    const matched = ZERO_KEY_CLOUD_PRESETS.find((p) => p.id === cloudCfg.provider);
    if (matched) return matched;
  }
  return ZERO_KEY_CLOUD_PRESETS[0];
}

export async function activateZeroKeyCloudSetup(presetOrBtn) {
  const preset = resolveZeroKeySetupPreset(presetOrBtn);
  if (!isZeroKeyOnlineConsented(latestPreflightData)) {
    const consentModalFn =
      typeof openOnlineConsentModalFn === "function"
        ? openOnlineConsentModalFn
        : typeof globalThis.openOnlineConsentModalFn === "function"
          ? globalThis.openOnlineConsentModalFn
          : null;
    if (consentModalFn) {
      consentModalFn("zero_key_cloud", preset);
    } else if (typeof openOnlineConsentModal === "function") {
      openOnlineConsentModal("zero_key_cloud", preset);
    }
    return false;
  }
  return await activateZeroKeyPreset(preset, { silent: false });
}

export function syncComposerStatusStripVisibility() {
  const banner = document.getElementById("zero-key-setup-banner");
  const privacyBar = document.getElementById("composer-privacy-bar");
  if (!privacyBar) return;
  const setupVisible = Boolean(banner && !banner.classList.contains("hidden"));
  privacyBar.classList.toggle("hidden", setupVisible);
  if (typeof privacyBar.setAttribute === "function") {
    privacyBar.setAttribute("aria-hidden", setupVisible ? "true" : "false");
  }
}

export function updateZeroKeySetupBanner() {
  const banner = document.getElementById("zero-key-setup-banner");
  if (!banner) return;
  const titleEl = document.getElementById("zero-key-banner-title");
  const subtitleEl = document.getElementById("zero-key-banner-subtitle");
  const setupBtn = document.getElementById("btn-banner-setup-local");
  const switchBtn = document.getElementById("btn-banner-switch-provider");
  const hwRowEl = document.getElementById("zero-key-banner-hw-row");
  const hwTextEl = document.getElementById("zero-key-banner-hw-text");
  const recSepEl = document.getElementById("zero-key-banner-rec-sep");
  const recModelEl = document.getElementById("zero-key-banner-rec-model");
  const fitBadgeEl = document.getElementById("zero-key-banner-fit-badge");

  const hasLocalModels = Array.isArray(availableModels) && availableModels.length > 0;
  if (hasLocalModels) {
    banner.classList.add("hidden");
    banner.classList.remove("is-offline");
    closeZeroKeyProviderPopover();
    syncComposerStatusStripVisibility();
    return;
  }

  const sessionDismissed = typeof preflightDismissed !== "undefined" && Boolean(preflightDismissed);
  const downloadingNow = (typeof isModelDownloading !== "undefined" && Boolean(isModelDownloading))
    || (typeof isDownloadPaused !== "undefined" && Boolean(isDownloadPaused));
  if (sessionDismissed && !downloadingNow) {
    banner.classList.add("hidden");
    closeZeroKeyProviderPopover();
    syncComposerStatusStripVisibility();
    return;
  }

  const isOffline = !isZeroKeyOnlineConsented(latestPreflightData);
  const osGuidance = getOllamaOsGuidance(latestPreflightData);
  const olRunning = Boolean(latestPreflightData && latestPreflightData.ollama && latestPreflightData.ollama.running);
  const olInstalled = Boolean(latestPreflightData && latestPreflightData.ollama && latestPreflightData.ollama.installed);
  const rec = (latestPreflightData && latestPreflightData.recommended_first_model) || null;
  const hwSummary = formatInlineHardwareSummary(latestPreflightData);

  if (hwRowEl) {
    const showHw = Boolean(hwSummary || rec);
    hwRowEl.classList.toggle("hidden", !showHw);
    if (hwTextEl) {
      hwTextEl.textContent = hwSummary;
      hwTextEl.classList.toggle("hidden", !hwSummary);
    }
    if (recSepEl) {
      recSepEl.classList.toggle("hidden", !(hwSummary && rec));
    }
    if (recModelEl) {
      if (rec) {
        recModelEl.textContent = `Recommended: ${rec.name || rec.tag} (${rec.size || "Compact"})`;
        recModelEl.classList.remove("hidden");
      } else {
        recModelEl.textContent = "";
        recModelEl.classList.add("hidden");
      }
    }
    if (fitBadgeEl) {
      fitBadgeEl.classList.remove("fit-full", "fit-partial", "fit-cpu");
      if (rec) {
        const tierClass = rec.fit_tier === "full" ? "fit-full" : (rec.fit_tier === "partial" ? "fit-partial" : "fit-cpu");
        const fitLabel = rec.fit_label || (rec.fit_tier === "full" ? "Full GPU Fit" : (rec.fit_tier === "partial" ? "Partial GPU Offload" : "CPU Fit"));
        fitBadgeEl.textContent = fitLabel;
        fitBadgeEl.classList.add(tierClass);
        fitBadgeEl.classList.remove("hidden");
        if (typeof fitBadgeEl.setAttribute === "function") {
          fitBadgeEl.setAttribute("title", rec.fit_reason || fitLabel);
        }
      } else {
        fitBadgeEl.textContent = "";
        fitBadgeEl.classList.add("hidden");
      }
    }
  }

  if (isOffline) {
    banner.classList.remove("hidden");
    banner.classList.add("is-offline");
    let detailTooltip;
    if (olRunning) {
      if (titleEl) {
        titleEl.textContent = "Offline Mode · Download a local model";
      }
      detailTooltip = "Local-only default is active. Download your hardware-matched model in 1 click for private offline chat, or opt in to Online Mode to use zero-key cloud providers.";
      if (subtitleEl) {
        subtitleEl.textContent = detailTooltip;
      }
      if (setupBtn) {
        setupBtn.textContent = rec ? `Download ${rec.name || rec.tag} (1-Click)` : "Download Local Model (1-Click)";
      }
    } else if (olInstalled) {
      if (titleEl) {
        titleEl.textContent = `Offline Mode · Ollama stopped (${osGuidance.label})`;
      }
      detailTooltip = `Local-only default is active. Ollama is installed on ${osGuidance.label} but not running — start Ollama for private offline chat, or opt in to Online Mode to use zero-key cloud providers.`;
      if (subtitleEl) {
        subtitleEl.textContent = detailTooltip;
      }
      if (setupBtn) {
        setupBtn.textContent = "Start Ollama Engine";
      }
    } else {
      if (titleEl) {
        titleEl.textContent = "Offline Mode · Ollama required";
      }
      detailTooltip = `Local-only default is active. Install Ollama for ${osGuidance.label} to chat privately offline, or opt in to Online Mode to use zero-key cloud providers.`;
      if (subtitleEl) {
        subtitleEl.textContent = detailTooltip;
      }
      if (setupBtn) {
        setupBtn.textContent = `Install Ollama (${osGuidance.label})`;
      }
    }
    if (titleEl && typeof titleEl.setAttribute === "function") {
      const fullTitle = hwSummary ? `${detailTooltip} (${hwSummary})` : detailTooltip;
      titleEl.setAttribute("title", fullTitle);
    }
    if (switchBtn) {
      switchBtn.textContent = "Enable Online Cloud...";
      switchBtn.classList.remove("hidden");
    }
    closeZeroKeyProviderPopover();
    if (downloadingNow && typeof syncInlineSetupDownloadUI === "function") {
      syncInlineSetupDownloadUI(Boolean(typeof isDownloadPaused !== "undefined" && isDownloadPaused));
    }
    syncComposerStatusStripVisibility();
    return;
  }

  let isDismissed = false;
  try {
    isDismissed = localStorage.getItem(ZERO_KEY_BANNER_DISMISSED_KEY) === "1";
  } catch { /* ignore */ }
  if (isDismissed && !downloadingNow) {
    banner.classList.add("hidden");
    closeZeroKeyProviderPopover();
    syncComposerStatusStripVisibility();
    return;
  }

  const activePreset = findZeroKeyPresetForModel(activeModel);
  const configuredCloud = window.__configuredCloudModels || [];
  const hasCustomPaidKey = (window.__cloudProviders || []).some((p) => !p.zero_key && (p.key_count || 0) > 0);
  const usingCustomNonZeroModel = !activePreset
    && activeModel
    && activeModel !== "auto"
    && (configuredCloud.some((cm) => cm.model_name === activeModel && !ZERO_KEY_CLOUD_PRESETS.some((p) => p.id === cm.provider)) || hasCustomPaidKey);

  if (usingCustomNonZeroModel && !downloadingNow) {
    banner.classList.add("hidden");
    closeZeroKeyProviderPopover();
    syncComposerStatusStripVisibility();
    return;
  }

  const displayPreset = activePreset || ZERO_KEY_CLOUD_PRESETS[0];
  banner.classList.remove("hidden", "is-offline");
  const cloudSubtitle = `No API key or download needed. Prompts route via ${displayPreset.name} (free cloud) until local Ollama is installed.`;
  if (titleEl) {
    titleEl.textContent = `Online · Zero-Key Cloud (${displayPreset.name})`;
    if (typeof titleEl.setAttribute === "function") {
      titleEl.setAttribute("title", cloudSubtitle);
    }
  }
  if (subtitleEl) {
    subtitleEl.textContent = cloudSubtitle;
  }
  if (setupBtn) {
    if (olRunning) {
      setupBtn.textContent = rec ? `Download ${rec.name || rec.tag} (1-Click)` : "Download Local Model";
    } else {
      setupBtn.textContent = "Set Up Local AI";
    }
  }
  if (switchBtn) {
    switchBtn.textContent = "Switch Provider";
    switchBtn.classList.remove("hidden");
  }
  if (downloadingNow && typeof syncInlineSetupDownloadUI === "function") {
    syncInlineSetupDownloadUI(Boolean(typeof isDownloadPaused !== "undefined" && isDownloadPaused));
  }
  syncComposerStatusStripVisibility();
}

export function setupZeroKeySetupBanner() {
  const setupBtn = document.getElementById("btn-banner-setup-local");
  const switchBtn = document.getElementById("btn-banner-switch-provider");
  const popover = document.getElementById("zero-key-provider-popover");
  const dismissBtn = document.getElementById("btn-banner-dismiss");
  const cancelDlBtn = document.getElementById("btn-inline-cancel-dl");

  if (setupBtn) {
    setupBtn.addEventListener("click", async () => {
      closeZeroKeyProviderPopover();
      let pf = latestPreflightData;
      try {
        const res = await fetch(`${API_BASE}/api/system/preflight`);
        const fresh = await res.json();
        if (fresh && fresh.success) {
          latestPreflightData = fresh;
          pf = fresh;
        }
      } catch { /* ignore */ }

      if (pf && pf.ollama && pf.ollama.running && ((pf.models && pf.models.count) || 0) === 0) {
        const rec = pf.recommended_first_model || {
          tag: "llama3.2:3b",
          name: "llama3.2:3b",
          size: "2.0 GB",
          desc: "Hardware-matched local AI model.",
        };
        const targetTag = rec.tag || rec.name || "llama3.2:3b";
        if (typeof startModelDownload === "function") {
          startModelDownload({
            tag: targetTag,
            name: rec.name || targetTag,
            size: rec.size || "2.0 GB",
            desc: rec.desc || "Hardware-matched local AI model.",
          });
          if (typeof syncInlineSetupDownloadUI === "function") {
            syncInlineSetupDownloadUI(false);
          }
        } else {
          showToast(`Downloading ${targetTag} in the background — you can keep chatting while it installs.`, "info", "Local AI Setup");
          pullModel(targetTag);
        }
        return;
      }

      if (pf && pf.success) {
        showPreflightModal(pf, true);
      } else {
        const fallbackOs = getOllamaOsGuidance(null);
        showPreflightModal({
          success: true,
          ready: false,
          python: { version: "3.12", status: "healthy" },
          ollama: {
            installed: false,
            running: false,
            platform: fallbackOs.platform,
            platform_label: fallbackOs.label,
            download_url: fallbackOs.downloadUrl,
            install_command: fallbackOs.installCommand,
            install_hint: fallbackOs.installHint,
          },
          models: { count: 0, installed: [] },
        }, true);
      }
    });
  }

  if (switchBtn && popover) {
    if (typeof DisclosureOverlayController !== "undefined") {
      DisclosureOverlayController.register("zero-key-provider-popover", {
        panel: "#zero-key-provider-popover",
        triggers: ["#btn-banner-switch-provider"],
        hiddenClass: "hidden",
        initialFocus: '[role="menuitem"]',
        closeOnOutsideClick: true,
        closeOnEscape: true,
      });
    }

    if (
      typeof window !== "undefined" &&
      window.HugurKeyboardMenu &&
      typeof window.HugurKeyboardMenu.createCompositeMenuController === "function"
    ) {
      zeroKeyProviderMenuController = window.HugurKeyboardMenu.createCompositeMenuController({
        trigger: switchBtn,
        menu: popover,
        itemSelector: '[role="menuitem"]',
        isOpen: () => !popover.classList.contains("hidden"),
        closeOnTab: true,
        onOpenMenu: ({ focusMode } = {}) => {
          if (!isZeroKeyOnlineConsented(latestPreflightData)) {
            closeZeroKeyProviderPopover({ restoreFocus: false });
            activateZeroKeyCloudSetup(ZERO_KEY_CLOUD_PRESETS[0]);
            return;
          }
          openZeroKeyProviderPopover({ focusMode: focusMode || "first" });
        },
        onCloseMenu: ({ restoreFocus = false } = {}) => {
          closeZeroKeyProviderPopover({ restoreFocus });
        },
      });
    }

    switchBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!isZeroKeyOnlineConsented(latestPreflightData)) {
        closeZeroKeyProviderPopover({ restoreFocus: false });
        activateZeroKeyCloudSetup(ZERO_KEY_CLOUD_PRESETS[0]);
        return;
      }
      const willOpen = popover.classList.contains("hidden");
      if (willOpen) {
        openZeroKeyProviderPopover({ focusMode: "first" });
      } else {
        closeZeroKeyProviderPopover({ restoreFocus: true });
      }
    });
  }

  if (cancelDlBtn) {
    cancelDlBtn.addEventListener("click", () => {
      if (typeof cancelActiveDownload === "function") {
        cancelActiveDownload();
      }
    });
  }

  if (dismissBtn) {
    dismissBtn.addEventListener("click", () => {
      if (typeof preflightDismissed !== "undefined") {
        preflightDismissed = true;
      }
      if (isZeroKeyOnlineConsented(latestPreflightData)) {
        try {
          localStorage.setItem(ZERO_KEY_BANNER_DISMISSED_KEY, "1");
        } catch { /* ignore */ }
      }
      const banner = document.getElementById("zero-key-setup-banner");
      const wasFocused = typeof document !== "undefined" && document.activeElement === dismissBtn;
      if (banner) banner.classList.add("hidden");
      closeZeroKeyProviderPopover();
      syncComposerStatusStripVisibility();
      if (wasFocused) {
        const privacyAction = document.getElementById("btn-composer-privacy-action");
        if (privacyAction && typeof privacyAction.focus === "function") {
          privacyAction.focus();
        }
      }
    });
  }

  window.addEventListener("online", updateZeroKeySetupBanner);
  window.addEventListener("offline", updateZeroKeySetupBanner);
  updateZeroKeySetupBanner();
}

let preflightRequestInFlight = null;

export function fetchSystemPreflight() {
  if (!preflightRequestInFlight) {
    preflightRequestInFlight = fetch(`${API_BASE}/api/system/preflight`)
      .then((res) => res.json())
      .finally(() => {
        preflightRequestInFlight = null;
      });
  }
  return preflightRequestInFlight;
}

export function stopPreflightPolling() {
  if (preflightPollTimer) {
    preflightPollTimer.stop();
    preflightPollTimer = null;
  }
}

export function dismissPreflightModal() {
  preflightDismissed = true;
  stopPreflightPolling();
  if (preflightModal) {
    preflightModal.classList.add("hidden");
  }
}

export function startPreflightPolling() {
  if (preflightPollTimer || preflightDismissed || isAppWindowHidden()) return;
  preflightPollTimer = createManagedPoller({
    name: "preflightStatus",
    intervalMs: 1500,
    hiddenIntervalMs: null,
    run: async () => {
      if (preflightDismissed || isAppWindowHidden() || !preflightModal || preflightModal.classList.contains("hidden")) {
        stopPreflightPolling();
        return;
      }
      try {
        const data = await fetchSystemPreflight();
        if (preflightDismissed || !preflightModal || preflightModal.classList.contains("hidden")) {
          stopPreflightPolling();
          return;
        }
        if (data && data.success) {
          showPreflightModal(data);
          if (data.ollama && data.ollama.running) {
            stopPreflightPolling();
          }
        }
      } catch { /* ignore */ }
    },
  });
}

registerVisibilityListener((hidden) => {
  if (hidden) {
    stopPreflightPolling();
  } else if (!preflightDismissed && preflightModal && !preflightModal.classList.contains("hidden")) {
    startPreflightPolling();
  }
});

// 10. Startup Preflight Check & Inline Chat Onboarding
export const STARTER_PROMPTS = [
  {
    title: "Debug a code snippet",
    desc: "Find the root cause and propose a clean fix",
    prompt: "Debug a code snippet: Find the root cause and propose a clean fix",
  },
  {
    title: "Summarize a document",
    desc: "Extract key decisions, risks, and action items",
    prompt: "Summarize a document: Extract key decisions, risks, and action items",
  },
  {
    title: "Compare architectures",
    desc: "Evaluate tradeoffs across performance and cost",
    prompt: "Compare architectures: Evaluate tradeoffs across performance and cost",
  },
  {
    title: "Draft a quick script",
    desc: "Write a tested Python utility for local files",
    prompt: "Draft a quick script: Write a tested Python utility for local files",
  },
];

export function buildStarterCardsHtml() {
  const cards = STARTER_PROMPTS.map((item) => `
    <button type="button" class="starter-prompt-card" data-prompt="${escapeHtml(item.prompt)}">
      <span class="starter-prompt-title">${escapeHtml(item.title)}</span>
      <span class="starter-prompt-desc">${escapeHtml(item.desc)}</span>
    </button>
  `).join("");
  return `<div class="starter-prompts-grid" id="starter-prompts-grid" role="group" aria-label="Starter prompt suggestions">${cards}</div>`;
}

onDomReady(() => {
  if (messagesList) {
    messagesList.addEventListener("click", (e) => {
      const card = e.target.closest(".starter-prompt-card");
      if (!card || !chatInput) return;
      const promptText = card.getAttribute("data-prompt") || "";
      if (!promptText) return;
      chatInput.value = promptText;
      chatInput.dispatchEvent(new Event("input", { bubbles: true }));
      chatInput.focus();
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
    });
  }
});

export function dismissInlineSetupCard() {
  preflightDismissed = true;
  stopPreflightPolling();
  resetInlineSetupDownloadUI("");
  const banner = document.getElementById("zero-key-setup-banner");
  if (banner) banner.classList.add("hidden");
  closeZeroKeyProviderPopover();
  syncComposerStatusStripVisibility();
}

export function syncInlineSetupDownloadUI(isPaused = false) {
  const banner = document.getElementById("zero-key-setup-banner");
  if (!banner) return;
  const actionsEl = banner.querySelector("#inline-setup-actions");
  const progressEl = banner.querySelector("#inline-setup-progress");
  const errorEl = banner.querySelector("#inline-setup-error");
  if (!progressEl) return;

  if (isModelDownloading || isDownloadPaused) {
    banner.classList.remove("hidden");
    syncComposerStatusStripVisibility();
    if (actionsEl) actionsEl.classList.add("hidden");
    if (errorEl) errorEl.classList.add("hidden");
    progressEl.classList.remove("hidden");

    const statusEl = banner.querySelector("#inline-setup-dl-status");
    const pctEl = banner.querySelector("#inline-setup-dl-pct");
    const barEl = banner.querySelector("#inline-setup-dl-bar");
    const metaEl = banner.querySelector("#inline-setup-dl-meta");

    const tag = activeDownloadingModelTag || "model";
    if (statusEl) {
      statusEl.textContent = activeDownloadStatus || (isPaused ? `Paused ${tag}` : `Downloading ${tag}...`);
    }
    if (pctEl) pctEl.textContent = `${activeDownloadPct}%`;
    if (barEl) barEl.style.width = `${activeDownloadPct}%`;
    if (metaEl) {
      const metaParts = [];
      if (activeDownloadBytes) metaParts.push(activeDownloadBytes);
      if (activeDownloadSpeed) metaParts.push(activeDownloadSpeed);
      metaEl.textContent = metaParts.join(" · ") || "Preparing...";
    }
  }
}

export function resetInlineSetupDownloadUI(errorMsg = "") {
  const banner = document.getElementById("zero-key-setup-banner");
  if (!banner) return;
  const actionsEl = banner.querySelector("#inline-setup-actions");
  const progressEl = banner.querySelector("#inline-setup-progress");
  const errorEl = banner.querySelector("#inline-setup-error");
  if (progressEl) progressEl.classList.add("hidden");
  if (actionsEl) actionsEl.classList.remove("hidden");
  if (errorEl) {
    if (errorMsg) {
      errorEl.textContent = errorMsg;
      errorEl.classList.remove("hidden");
    } else {
      errorEl.textContent = "";
      errorEl.classList.add("hidden");
    }
  }
}

function updateProjectsWorkspaceToggleLabel(projects, activePath) {
  const list = Array.isArray(projects) ? projects : [];
  const count = list.length;
  const activeObj = activePath ? list.find((p) => pathsMatch(p.path, activePath)) : null;
  const activeLabel = activePath
    ? (activeObj && activeObj.name) || activePath.split(/[/\\]/).filter(Boolean).pop() || "Workspace"
    : "";

  if (btnToggleProjectsWorkspacesLabel) {
    btnToggleProjectsWorkspacesLabel.textContent = activeLabel
      ? `Workspaces: ${activeLabel}`
      : `Workspaces (${count})`;
  }
  if (btnToggleProjectsWorkspacesDrawer) {
    btnToggleProjectsWorkspacesDrawer.title = activeLabel
      ? `Active workspace: ${activeLabel} (${count} saved). Click to manage or switch workspaces.`
      : `Manage or switch project workspaces (${count} saved)`;
  }
}

const PROJECTS_WORKSPACES_DRAWER_INERT_TARGETS = [
  "#view-projects > .panel-header",
  "#view-projects > .projects-layout",
];
const projectsWorkspacesFallbackInertState = new Map();

function syncProjectsWorkspacesFallbackInert(open) {
  if (open) {
    for (const selector of PROJECTS_WORKSPACES_DRAWER_INERT_TARGETS) {
      const el = document.querySelector(selector);
      if (!el || projectsWorkspacesFallbackInertState.has(el)) continue;
      const alreadyInert = Boolean(el.inert) || el.hasAttribute("inert");
      if (alreadyInert) continue;
      projectsWorkspacesFallbackInertState.set(el, {
        prevAriaHidden: el.getAttribute("aria-hidden"),
      });
      try { el.inert = true; } catch { /* ignore */ }
      el.setAttribute("inert", "");
      el.setAttribute("aria-hidden", "true");
    }
    return;
  }

  for (const [el, prev] of projectsWorkspacesFallbackInertState.entries()) {
    if (!el) continue;
    try { el.inert = false; } catch { /* ignore */ }
    el.removeAttribute("inert");
    if (prev && prev.prevAriaHidden !== null) {
      el.setAttribute("aria-hidden", prev.prevAriaHidden);
    } else {
      el.removeAttribute("aria-hidden");
    }
  }
  projectsWorkspacesFallbackInertState.clear();
}

export function setProjectsWorkspacesDrawerOpen(open, options = {}) {
  const shouldOpen = Boolean(open);
  const drawer = projectsWorkspacesDrawer || document.getElementById("projects-workspaces-drawer");
  const backdrop = projectsWorkspacesDrawerBackdrop || document.getElementById("projects-workspaces-drawer-backdrop");
  const toggleBtn = btnToggleProjectsWorkspacesDrawer || document.getElementById("btn-toggle-projects-workspaces-drawer");
  if (!drawer) return;

  if (shouldOpen && typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
    RightDrawerCoordinator.beforeOpen("projects-workspaces");
  }

  const useController =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("projects-workspaces-drawer");

  if (useController) {
    if (shouldOpen) {
      DisclosureOverlayController.open("projects-workspaces-drawer", {
        trigger: options.trigger || toggleBtn || null,
        focus: options.focus !== false,
        inertBackground: options.inertBackground !== false,
      });
    } else {
      DisclosureOverlayController.close("projects-workspaces-drawer", {
        restoreFocus: Boolean(options.restoreFocus),
      });
    }
  } else {
    drawer.classList.toggle("collapsed", !shouldOpen);
    drawer.setAttribute("aria-hidden", shouldOpen ? "false" : "true");
    try { drawer.inert = !shouldOpen; } catch { /* ignore */ }
    if (shouldOpen) {
      drawer.removeAttribute("inert");
    } else {
      drawer.setAttribute("inert", "");
    }
    syncProjectsWorkspacesFallbackInert(shouldOpen && options.inertBackground !== false);
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
      toggleBtn.classList.toggle("active", shouldOpen);
    }
    if (backdrop) {
      backdrop.classList.toggle("hidden", !shouldOpen);
    }
    if (!shouldOpen && options.restoreFocus && toggleBtn && typeof toggleBtn.focus === "function") {
      toggleBtn.focus();
    }
  }
}

export function setProjectFileTreeCollapsed(collapsed) {
  const isCollapsed = Boolean(collapsed);
  const splitBody = editorSplitBody || document.getElementById("editor-split-body");
  const pane = fileTreeContainer || document.getElementById("file-tree-container");
  const toggleBtn = btnToggleFileTree || document.getElementById("btn-toggle-file-tree");

  if (splitBody) {
    splitBody.classList.toggle("file-tree-collapsed", isCollapsed);
  }
  if (pane) {
    pane.setAttribute("aria-hidden", isCollapsed ? "true" : "false");
    try { pane.inert = isCollapsed; } catch { /* ignore */ }
    if (isCollapsed) {
      pane.setAttribute("inert", "");
    } else {
      pane.removeAttribute("inert");
    }
  }
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-expanded", isCollapsed ? "false" : "true");
    toggleBtn.classList.toggle("active", !isCollapsed);
    toggleBtn.title = isCollapsed ? "Show project file tree" : "Hide project file tree";
  }
}

let _projectsSetupDone = false;

export function setupProjects() {
  if (_projectsSetupDone) return;
  _projectsSetupDone = true;
  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("projects-workspaces-drawer", {
      panel: "#projects-workspaces-drawer",
      triggers: ["#btn-toggle-projects-workspaces-drawer"],
      hiddenClass: "collapsed",
      activeClassOnTrigger: "active",
      initialFocus: "#btn-close-projects-workspaces-drawer",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      trapFocus: true,
      inertTargets: PROJECTS_WORKSPACES_DRAWER_INERT_TARGETS,
      onOpen: () => {
        const backdrop = projectsWorkspacesDrawerBackdrop || document.getElementById("projects-workspaces-drawer-backdrop");
        if (backdrop) backdrop.classList.remove("hidden");
      },
      onClose: () => {
        const backdrop = projectsWorkspacesDrawerBackdrop || document.getElementById("projects-workspaces-drawer-backdrop");
        if (backdrop) backdrop.classList.add("hidden");
      },
    });
  }

  if (btnToggleProjectsWorkspacesDrawer) {
    btnToggleProjectsWorkspacesDrawer.addEventListener("click", () => {
      const drawer = projectsWorkspacesDrawer || document.getElementById("projects-workspaces-drawer");
      const currentlyCollapsed = !drawer || drawer.classList.contains("collapsed");
      setProjectsWorkspacesDrawerOpen(currentlyCollapsed, {
        trigger: btnToggleProjectsWorkspacesDrawer,
        restoreFocus: !currentlyCollapsed,
      });
    });
  }

  if (btnCloseProjectsWorkspacesDrawer) {
    btnCloseProjectsWorkspacesDrawer.addEventListener("click", () => {
      setProjectsWorkspacesDrawerOpen(false, { restoreFocus: true });
    });
  }

  if (projectsWorkspacesDrawerBackdrop) {
    projectsWorkspacesDrawerBackdrop.addEventListener("click", () => {
      setProjectsWorkspacesDrawerOpen(false, { restoreFocus: true });
    });
  }

  if (btnToggleFileTree) {
    btnToggleFileTree.addEventListener("click", () => {
      const splitBody = editorSplitBody || document.getElementById("editor-split-body");
      const isCurrentlyCollapsed = Boolean(splitBody && splitBody.classList.contains("file-tree-collapsed"));
      setProjectFileTreeCollapsed(!isCurrentlyCollapsed);
    });
  }

  setProjectsWorkspacesDrawerOpen(false, { restoreFocus: false });
  setProjectFileTreeCollapsed(false);

  createProjectForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = projNameInput.value.trim();
    const folderPath = projPathInput.value.trim();
    if (!name || !folderPath) return;

    try {
      const res = await fetch(`${API_BASE}/api/projects/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, path: folderPath }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Saved project "${name}"`, "success", "Workspace Added");
        projNameInput.value = "";
        projPathInput.value = "";
        await loadProjects();
        const activated = await activateProject(folderPath);
        if (activated) {
          setProjectsWorkspacesDrawerOpen(false, { restoreFocus: false });
        }
      } else {
        showToast(data.error || "Failed to save project", "error");
      }
    } catch (err) {
      showToast(`Error saving project: ${err.message}`, "error");
    }
  });

  btnBrowseProjFolder.addEventListener("click", async () => {
    const origHtml = btnBrowseProjFolder.innerHTML;
    btnBrowseProjFolder.disabled = true;
    btnBrowseProjFolder.textContent = "Browsing...";
    try {
      const initPath = projPathInput ? projPathInput.value.trim() : "";
      const picked = await openNativeFolderDialog("Select Project Workspace Folder", initPath, projPathInput);
      if (picked && picked.path) {
        const folderPath = picked.path;
        const folderName = picked.name || folderPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
        projPathInput.value = folderPath;
        projNameInput.value = folderName;
        // Automatically save and activate the picked project folder immediately
        await fetch(`${API_BASE}/api/projects/save`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: folderName, path: folderPath }),
        });
        await loadProjects();
        const activated = await activateProject(folderPath);
        if (activated) {
          setProjectsWorkspacesDrawerOpen(false, { restoreFocus: false });
        }
        showToast(`Workspace activated: ${folderName}`, "success", "Active Project");
      }
    } catch (err) {
      console.error("Browse error:", err);
    } finally {
      btnBrowseProjFolder.disabled = false;
      btnBrowseProjFolder.innerHTML = origHtml;
    }
  });

  btnEmptyBrowseFolder.addEventListener("click", async () => {
    await browseAndActivateProjectFolder();
  });

  btnRefreshFiles.addEventListener("click", () => {
    if (activeProjectPath) {
      loadProjectFiles(activeProjectPath);
      showToast("Refreshed project file tree", "info");
    }
  });

  if (codeEditorTextarea) {
    codeEditorTextarea.addEventListener("input", () => {
      if (!projectEditorState.filePath || projectEditorState.isLoading || projectEditorState.loadError) {
        return;
      }
      const wasDirty = projectEditorState.isDirty;
      const nextDirty = codeEditorTextarea.value !== projectEditorState.savedContent;
      projectEditorState.isDirty = nextDirty;
      syncProjectEditorUI();
      if (nextDirty && !wasDirty) {
        announceProjectEditorState(`Unsaved changes in ${projectEditorState.filePath}.`);
      } else if (!nextDirty && wasDirty && !projectEditorState.isNewUnsaved) {
        announceProjectEditorState(`All changes reverted in ${projectEditorState.filePath}.`);
      }
    });
  }

  if (btnRetryOpenFile) {
    btnRetryOpenFile.addEventListener("click", async () => {
      if (!projectEditorState.projectPath || !projectEditorState.filePath) return;
      await openProjectFile(projectEditorState.projectPath, projectEditorState.filePath, null, {
        skipUnsavedGuard: true,
        forceReload: true,
      });
    });
  }

  btnNewFile.addEventListener("click", async () => {
    if (!activeProjectPath) {
      showToast("Please activate a project first", "warning");
      return;
    }
    const canProceed = await confirmProjectEditorTransition("creating a new file");
    if (!canProceed) return;

    await ensureActiveProjectFilesLoaded(activeProjectPath);

    let defaultName = "";
    while (true) {
      const fname = await showPaiPrompt({
        title: "Create New File",
        badge: "Workspace",
        message: "Enter a new filename inside the active workspace.",
        placeholder: "e.g. index.html or utils.js",
        defaultValue: defaultName,
        confirmText: "Create File",
        cancelText: "Cancel",
      });
      if (!fname || !fname.trim()) return;

      const normalizedName = normalizeWorkspaceRelPath(fname);
      if (!normalizedName) return;

      const existingMatch = findMatchingWorkspaceFile(normalizedName);
      if (existingMatch) {
        const collisionChoice = await showPaiModal({
          title: "File Already Exists",
          badge: "Workspace",
          message: `"${existingMatch}" already exists in ${activeProjectName || "this workspace"}. Opening a blank buffer would overwrite it on save.`,
          cancelText: "Cancel",
          cancelResult: "cancel",
          secondaryText: "Choose Different Name",
          secondaryDanger: false,
          secondaryResult: "rename",
          confirmText: "Open Existing File",
          confirmResult: "open",
        });
        if (collisionChoice === "open") {
          await openProjectFile(activeProjectPath, existingMatch, null, { skipUnsavedGuard: true });
          return;
        }
        if (collisionChoice === "rename") {
          defaultName = normalizedName;
          continue;
        }
        return;
      }

      __set_projectEditorLoadSeq(projectEditorLoadSeq + 1);
      projectEditorState.projectPath = activeProjectPath;
      projectEditorState.filePath = normalizedName;
      projectEditorState.savedContent = "";
      projectEditorState.isDirty = false;
      projectEditorState.isNewUnsaved = true;
      projectEditorState.isLoading = false;
      projectEditorState.isSaving = false;
      projectEditorState.loadError = "";

      if (codeEditorTextarea) {
        codeEditorTextarea.value = "";
        codeEditorTextarea.placeholder = "File content will appear here when opened...";
      }
      syncProjectEditorUI();
      announceProjectEditorState(`Created unsaved file ${normalizedName}.`);
      codeEditorTextarea?.focus();
      return;
    }
  });

  btnSaveFile.addEventListener("click", async () => {
    await saveCurrentProjectFile();
  });
}

export async function openNativeFolderDialog(dialogTitle = "Select Project Workspace Folder", initialPath = "", manualInputEl = null) {
  try {
    const res = await fetch(`${API_BASE}/api/utils/select_folder`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: dialogTitle, initial_path: initialPath }),
    });
    const data = await res.json();
    if (data.success && data.path) {
      return data;
    }
    if (data && data.error_code === "dialog_unavailable") {
      showToast(
        data.error || "Native folder picker is unavailable on this host. Please enter the folder path manually.",
        "warning",
        "Manual Path Entry"
      );
      if (
        manualInputEl &&
        manualInputEl.id === "proj-path-input" &&
        typeof setProjectsWorkspacesDrawerOpen === "function"
      ) {
        const viewProjects = document.getElementById("view-projects");
        if (viewProjects && viewProjects.classList.contains("active")) {
          setProjectsWorkspacesDrawerOpen(true, { focus: false });
        }
      }
      if (manualInputEl && typeof manualInputEl.focus === "function") {
        manualInputEl.focus();
        if (typeof manualInputEl.select === "function") manualInputEl.select();
      }
      return null;
    }
  } catch (err) {
    console.error("Folder dialog error:", err);
  }
  return null;
}

export async function openNativeFileDialog(dialogTitle = "Select Local GGUF Model", initialPath = "") {
  try {
    const res = await fetch(`${API_BASE}/api/utils/select_file`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: dialogTitle, initial_path: initialPath }),
    });
    const data = await res.json();
    if (data.success && data.path) {
      return data;
    }
  } catch (err) {
    console.error("File dialog error:", err);
  }
  return null;
}

export { normalizePath, pathsMatch } from "../chat/renderer.js";

export async function browseAndActivateProjectFolder() {
  try {
    const manualInput = projPathInput || document.getElementById("proj-path-input");
    const picked = await openNativeFolderDialog("Select Project Workspace Folder", activeProjectPath || "", manualInput);
    if (picked && picked.path) {
      const folderPath = picked.path;
      const folderName = picked.name || folderPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
      const saveRes = await fetch(`${API_BASE}/api/projects/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: folderName, path: folderPath }),
      });
      const saveData = await saveRes.json();
      const targetPath = (saveData && saveData.project && saveData.project.path) ? saveData.project.path : folderPath;
      await activateProject(targetPath);
      return true;
    }
  } catch (e) {
    console.error("Browse & activate error:", e);
  }
  return false;
}

export async function loadProjects() {
  const res = await fetchBridgeJson("/api/projects");
  if (res.ok && res.data && (res.data.success || Array.isArray(res.data.projects))) {
    const data = res.data;
    __set_projectsData(data);
    __set_activeProjectPath(data.active_project || "");
    const activeObj = (data.projects || []).find(p => pathsMatch(p.path, activeProjectPath));
    __set_activeProjectName(activeObj ? activeObj.name : (activeProjectPath ? activeProjectPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace" : ""));

    if (projectEditorState.projectPath && !pathsMatch(projectEditorState.projectPath, activeProjectPath)) {
      resetProjectEditorState();
    }

    BridgeConnectionStore.clearFailedPanel("projects");
    renderProjectsList(data.projects || [], activeProjectPath);
    populateHeaderProjectDropdown(data.projects || [], activeProjectPath);
    updateActiveProjectUI();

    if (activeProjectPath) {
      loadProjectFiles(activeProjectPath);
    }
    callIfLoaded("compare", "loadPromptTemplates");
    return;
  }
  console.error("Failed to load projects:", res.message || res.status);
  if (projectsListContainer) {
    renderPanelErrorState(projectsListContainer, {
      message: formatPanelErrorMessage("saved projects", res),
      onRetry: loadProjects,
      panelKey: "projects",
    });
  }
}

export function populateHeaderProjectDropdown(projects, activePath) {
  headerProjectSelect.innerHTML = `<option value="">No Active Project (Global)</option>`;
  let matchedIndex = -1;

  const projList = Array.isArray(projects) ? projects : [];

  projList.forEach((p, idx) => {
    const opt = document.createElement("option");
    opt.value = p.path;
    // Show folder name clearly
    opt.textContent = p.name;
    opt.title = `${p.name} (${p.path})`;
    if (activePath && pathsMatch(p.path, activePath)) {
      opt.selected = true;
      matchedIndex = idx + 1; // 1-based index (0 is No Active Project)
    }
    headerProjectSelect.appendChild(opt);
  });

  // If activePath is set, but not in projList, add it dynamically!
  if (activePath && matchedIndex < 0) {
    const opt = document.createElement("option");
    opt.value = activePath;
    const folderName = activePath.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
    opt.textContent = folderName;
    opt.title = `${folderName} (${activePath})`;
    opt.selected = true;
    headerProjectSelect.appendChild(opt);
    matchedIndex = headerProjectSelect.options.length - 1;
  }

  const addOpt = document.createElement("option");
  addOpt.value = "__NEW_PROJECT__";
  addOpt.textContent = "+ Add / Open Project Folder...";
  headerProjectSelect.appendChild(addOpt);

  if (activePath && matchedIndex > 0) {
    headerProjectSelect.selectedIndex = matchedIndex;
    const activeObj = projList.find(p => pathsMatch(p.path, activePath));
    const displayName = activeObj ? activeObj.name : activePath.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
    headerProjectSelect.title = `Active Project: ${displayName} (${activePath})`;
  } else {
    headerProjectSelect.selectedIndex = 0;
    headerProjectSelect.title = "No Active Project (Global)";
  }
}

export function renderProjectsList(projects, activePath) {
  savedProjectsCount.textContent = (projects || []).length;
  updateProjectsWorkspaceToggleLabel(projects || [], activePath);
  if (!projects || projects.length === 0) {
    projectsListContainer.innerHTML = `<div class="text-muted text-sm" style="padding: 10px;">No projects saved yet. Create one below or click Browse.</div>`;
    return;
  }

  projectsListContainer.innerHTML = "";
  projects.forEach((p) => {
    const isActive = pathsMatch(p.path, activePath);
    const card = document.createElement("div");
    card.className = `project-card ${isActive ? "active" : ""}`;
    card.innerHTML = `
      <div class="project-card-header">
        <span class="project-card-name">${escapeHtml(p.name)}</span>
        ${isActive ? `<span class="project-card-badge">ACTIVE</span>` : ""}
      </div>
      <div class="project-card-path" title="${escapeHtml(p.path)}">${escapeHtml(p.path)}</div>
      <div class="project-card-actions">
        ${!isActive ? `<button type="button" class="btn btn-secondary btn-sm btn-activate-proj" data-path="${escapeHtml(p.path)}">Set Active</button>` : ""}
        ${renderAccessibleIconButtonHtml({
          label: `Delete project ${p.name || p.path || ""}`.trim(),
          title: "Delete project",
          className: "btn btn-secondary btn-sm btn-del-proj",
          attrs: { "data-path": p.path },
          iconText: "&times;",
        })}
      </div>
    `;

    const actBtn = card.querySelector(".btn-activate-proj");
    if (actBtn) {
      actBtn.addEventListener("click", async () => {
        const activated = await activateProject(p.path);
        if (activated) {
          setProjectsWorkspacesDrawerOpen(false, { restoreFocus: false });
        }
      });
    }
    const delBtn = card.querySelector(".btn-del-proj");
    if (delBtn) {
      delBtn.addEventListener("click", () => deleteProject(p.path));
    }

    projectsListContainer.appendChild(card);
  });
}

export async function activateProject(folderPath, options = {}) {
  const nextPath = folderPath || "";
  const isSwitchingWorkspace = !pathsMatch(nextPath, activeProjectPath || "");
  if (isSwitchingWorkspace && !options.skipUnsavedGuard) {
    const targetObj = (projectsData.projects || []).find(p => pathsMatch(p.path, nextPath));
    const targetLabel = nextPath
      ? (targetObj ? targetObj.name : (nextPath.split(/[/\\]/).filter(Boolean).pop() || nextPath))
      : "Global mode";
    const actionDesc = nextPath ? `switching to ${targetLabel}` : "switching to Global mode";
    const canProceed = await confirmProjectEditorTransition(actionDesc);
    if (!canProceed) return false;
  }

  try {
    const res = await fetch(`${API_BASE}/api/projects/set_active`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: folderPath }),
    });
    const data = await res.json();
    if (data && (data.success || data.active_project !== undefined)) {
      const resolvedPath = data.active_project !== undefined ? data.active_project : folderPath;
      const didChangeProject = !pathsMatch(resolvedPath || "", activeProjectPath || "");
      __set_activeProjectPath(resolvedPath);

      // Refresh projects list to keep all components completely synchronized
      try {
        const listRes = await fetch(`${API_BASE}/api/projects`);
        const listData = await listRes.json();
        if (listData && (listData.success || Array.isArray(listData.projects))) {
          __set_projectsData(listData);
        }
      } catch { /* ignore */ }

      const projObj = (projectsData.projects || []).find(p => pathsMatch(p.path, activeProjectPath));
      __set_activeProjectName(projObj ? projObj.name : (activeProjectPath ? activeProjectPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace" : ""));

      if (didChangeProject || !activeProjectPath) {
        __set_activeProjectFiles([]);
        __set_activeProjectFilesPath("");
        resetProjectEditorState();
      }

      updateActiveProjectUI();
      renderProjectsList(projectsData.projects || [], activeProjectPath);
      populateHeaderProjectDropdown(projectsData.projects || [], activeProjectPath);

      if (activeProjectPath) {
        showToast(`Workspace set to: ${activeProjectName}`, "success", "Active Project");
        loadProjectFiles(activeProjectPath);
      }
      invalidateSkillsCache();
      if (!activeProjectPath) {
        showToast("Switched to Global mode (no active project)", "info");
        fileTreeContainer.innerHTML = `
          <div class="file-tree-empty">
            <p class="text-muted mb-3">No active project workspace selected.</p>
            <button type="button" class="btn btn-primary btn-sm" id="btn-empty-browse-folder-2">
              ${SVG_ICONS.folder} <span>Select Project Folder</span>
            </button>
          </div>
        `;
        document.getElementById("btn-empty-browse-folder-2")?.addEventListener("click", browseAndActivateProjectFolder);
        resetProjectEditorState();
      }
      return true;
    }
    return false;
  } catch (err) {
    showToast(`Failed to activate project: ${err.message}`, "error");
    return false;
  }
}




// Cross-module state setters
export function __set__detectedPlatformOs(next) {
  _detectedPlatformOs = next;
  return _detectedPlatformOs;
}
export function __set_latestPreflightData(next) {
  latestPreflightData = next;
  return latestPreflightData;
}
export function __set_openOnlineConsentModalFn(next) {
  openOnlineConsentModalFn = next;
  return openOnlineConsentModalFn;
}
export function __set_pendingZeroKeyPreset(next) {
  pendingZeroKeyPreset = next;
  return pendingZeroKeyPreset;
}
export function __set_preflightDismissed(next) {
  preflightDismissed = next;
  return preflightDismissed;
}
