// HUGUR Studio ES Module: office/mcp_studio.js
import { bindDebouncedSearchInput } from "../ui/input_debounce.js";
import {
  BridgeConnectionStore,
  btnMcpDismissProbe,
  btnMcpFormatJson,
  btnMcpImportFile,
  btnMcpInspectorConnect,
  btnMcpKeepDraft,
  btnMcpMoveToVault,
  btnMcpProbeChanges,
  btnMcpReloadLatest,
  btnMcpValidateApply,
  btnMcpVaultSecret,
  fetchBridgeJson,
  formatPanelErrorMessage,
  mcpInspectorServerBadges,
  mcpInspectorServerBar,
  mcpInspectorServerStrip,
  mcpInspectorSummary,
  mcpInspectorToolsList,
  mcpJsonEditor,
  mcpJsonFileInput,
  mcpProbeStatusBanner,
  mcpProbeStatusContent,
  mcpServersCount,
  mcpStudioSplit,
  mcpToolFilterInput,
  renderPanelErrorState,
} from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import {
  __set__mcpSecretModalState,
  _mcpSecretModalState,
  _mcpVaultStorageMeta,
  _resetMcpSecretModalToVaultDefaults,
  analyzeMcpJsonInsertionPoint,
  closeMcpSecretModal,
  hideMcpSyncBanner,
  insertMcpVaultPlaceholder,
  lintMcpJsonEditor,
  loadMcpVerifiedRegistry,
  parseMcpEditorConfigForMerge,
  renderMcpJsonErrorBar,
  sanitizeMcpVaultRef,
  showMcpSyncBanner,
  updateMcpVaultStorageCopy,
} from "./mcp_registry.js";
import { API_BASE, escapeHtml } from "../state/store.js";
import { showPaiConfirm } from "../ui/modals.js";
const _officeMcpStudioHooks = {};
export function registerMcpStudioHooks(hooks = {}) {
  Object.assign(_officeMcpStudioHooks, hooks);
}
export function assertMcpStudioHooksRegistered() {
  const missing = ["get_TrustStateStore", "syncDynamicMcpPromptsToSlashCommands"].filter((k) => typeof _officeMcpStudioHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[office/mcp_studio] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let _mcpExpandedToolKeys = new Set();
export let _mcpSelectedServerName = "";
export let _mcpStudioLiveTools = [];
export let _mcpStudioProbeCache = {};
export let _mcpStudioServers = [];
export let mcpInstalledNamesSet = new Set();
export let _mcpServerErrors = {};
export let _mcpLastValidJsonSnapshot = "";
export let _mcpVaultRefsSet = new Set();

export function getInspectorServerList() {
  const byName = new Map();
  (_mcpStudioServers || []).forEach((s) => {
    byName.set(s.name, { ...s });
  });
  Object.entries(_mcpStudioProbeCache || {}).forEach(([name, probe]) => {
    if (!byName.has(name)) {
      byName.set(name, {
        name,
        transport: "stdio",
        enabled: true,
        live_connected: false,
        tools_count: probe.tools_count || 0,
        probed: true,
      });
    }
  });
  return Array.from(byName.values());
}

export function wireMcpPolicyToggles(containerEl, selectedSrv) {
  if (!containerEl || !selectedSrv) return;
  const switches = containerEl.querySelectorAll('button[role="switch"][data-flag]');
  switches.forEach((switchBtn) => {
    switchBtn.addEventListener("click", () => {
      const flag = switchBtn.getAttribute("data-flag");
      if (!flag) return;
      const currentVal = switchBtn.getAttribute("aria-checked") === "true";
      const TrustStateStore = typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore;
      if (typeof TrustStateStore !== "undefined" && typeof TrustStateStore.toggleMcpPolicy === "function") {
        TrustStateStore.toggleMcpPolicy(selectedSrv.name, { [flag]: !currentVal });
      }
    });
  });
}

export function renderMcpInspector() {
  if (!mcpInspectorServerStrip || !mcpInspectorToolsList) return;

  // Capture focus inside wiped containers before DOM updates (WCAG 2.2 SC 2.4.3)
  const prevActiveEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadStripFocus = Boolean(
    prevActiveEl &&
    typeof mcpInspectorServerStrip.contains === "function" &&
    mcpInspectorServerStrip.contains(prevActiveEl)
  );
  const hadToolsFocus = Boolean(
    !hadStripFocus &&
    prevActiveEl &&
    typeof mcpInspectorToolsList.contains === "function" &&
    mcpInspectorToolsList.contains(prevActiveEl)
  );
  const focusedServerName = hadStripFocus && prevActiveEl && prevActiveEl.dataset
    ? (prevActiveEl.dataset.server || "")
    : "";
  const focusedToolKey = hadToolsFocus && prevActiveEl && prevActiveEl.dataset
    ? (prevActiveEl.dataset.toolKey || "")
    : "";
  const focusedToolSwitch = Boolean(
    hadToolsFocus &&
    prevActiveEl &&
    ((prevActiveEl.classList &&
      typeof prevActiveEl.classList.contains === "function" &&
      prevActiveEl.classList.contains("mcp-tool-switch")) ||
      (typeof prevActiveEl.matches === "function" &&
        prevActiveEl.matches(".mcp-tool-switch")))
  );

  const servers = getInspectorServerList();
  const serverErrors = (typeof _mcpServerErrors !== "undefined" && _mcpServerErrors) ? _mcpServerErrors : {};
  const liveCount = _mcpStudioServers.filter((s) => s.live_connected).length;

  if (mcpServersCount) {
    mcpServersCount.textContent = `${liveCount} Connected`;
  }
  const ribbonMcp = document.getElementById("ribbon-mcp-count");
  if (ribbonMcp) {
    ribbonMcp.textContent = `${liveCount} Connected`;
  }

  // Ensure a valid selected server
  if (!_mcpSelectedServerName || !servers.some((s) => s.name === _mcpSelectedServerName)) {
    const firstLive = servers.find((s) => s.live_connected);
    const firstProbed = servers.find((s) => _mcpStudioProbeCache[s.name] && _mcpStudioProbeCache[s.name].ok);
    _mcpSelectedServerName = (firstLive || firstProbed || servers[0] || {}).name || "";
  }

  // Compute inspector summary
  const totalTools = servers.reduce((acc, s) => {
    if (s.live_connected) return acc + Number(s.tools_count || 0);
    const pr = _mcpStudioProbeCache[s.name];
    if (pr && pr.ok) return acc + Number(pr.tools_count || 0);
    return acc;
  }, 0);
  const transports = Array.from(new Set(servers.map((s) => (s.transport === "sse" || s.transport === "http" || s.transport === "streamable_http") ? "HTTP/SSE" : "STDIO")));
  if (mcpInspectorSummary) {
    const tLabel = transports.length ? transports.join(" & ") : "STDIO";
    mcpInspectorSummary.textContent = `${tLabel} · ${totalTools} tools total`;
  }

  // Render server selector pills and toggle tablist/tabpanel ARIA roles
  mcpInspectorServerStrip.innerHTML = "";
  let activeTabId = "";
  if (servers.length === 0) {
    if (typeof mcpInspectorServerStrip.removeAttribute === "function") {
      mcpInspectorServerStrip.removeAttribute("role");
      mcpInspectorServerStrip.removeAttribute("aria-label");
    }
    if (typeof mcpInspectorToolsList.removeAttribute === "function") {
      mcpInspectorToolsList.removeAttribute("role");
      mcpInspectorToolsList.removeAttribute("aria-labelledby");
    }
    mcpInspectorServerStrip.innerHTML = `<div class="mcp-inspector-empty-inline">No MCP servers configured. Pick a preset or edit mcp.json.</div>`;
  } else {
    mcpInspectorServerStrip.setAttribute("role", "tablist");
    mcpInspectorServerStrip.setAttribute("aria-label", "Configured MCP Servers");
    const serverFrag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
    const serverTarget = serverFrag || mcpInspectorServerStrip;
    servers.forEach((srv, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isSelected = srv.name === _mcpSelectedServerName;
      const tabId = `mcp-server-tab-${idx}`;
      if (isSelected) {
        activeTabId = tabId;
      }
      btn.id = tabId;
      btn.className = `mcp-server-pill ${isSelected ? "selected" : ""}`;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", isSelected ? "true" : "false");
      btn.setAttribute("aria-controls", "mcp-inspector-tools-list");
      btn.setAttribute("tabindex", isSelected ? "0" : "-1");
      if (btn.dataset) {
        btn.dataset.server = srv.name;
        btn.dataset.a11yEnhanced = "true";
      }

      const probe = _mcpStudioProbeCache[srv.name];
      const srvErr = serverErrors[srv.name];
      let badgeCls = "mcp-server-pill-badge";
      let badgeTxt = srv.enabled === false ? "DISABLED" : "OFFLINE";
      if (srv.live_connected) {
        badgeCls += " live";
        badgeTxt = `LIVE · ${Number(srv.tools_count || 0)} tools`;
      } else if (srvErr && srvErr.message) {
        badgeCls += " error";
        badgeTxt = srvErr.source === "probe" ? "PROBE ERR" : "ERROR";
      } else if (probe && probe.ok) {
        badgeCls += " probed";
        badgeTxt = `PROBED · ${Number(probe.tools_count || 0)} tools`;
      } else if (probe && !probe.ok) {
        badgeCls += " error";
        badgeTxt = "PROBE ERR";
      }

      btn.innerHTML = `<span>${escapeHtml(srv.name)}</span><span class="${badgeCls}">${escapeHtml(badgeTxt)}</span>`;
      btn.addEventListener("click", () => {
        _mcpSelectedServerName = srv.name;
        if (
          typeof document !== "undefined" &&
          document.activeElement &&
          typeof mcpInspectorServerStrip.contains === "function" &&
          mcpInspectorServerStrip.contains(document.activeElement) &&
          typeof btn.focus === "function"
        ) {
          btn.focus();
        }
        renderMcpInspector();
      });
      serverTarget.appendChild(btn);
    });
    if (serverFrag) mcpInspectorServerStrip.appendChild(serverFrag);

    if (
      typeof window !== "undefined" &&
      window.HugurKeyboardMenu &&
      typeof window.HugurKeyboardMenu.createRovingTablistController === "function"
    ) {
      if (!mcpInspectorServerStrip._rovingTablistController) {
        mcpInspectorServerStrip._rovingTablistController =
          window.HugurKeyboardMenu.createRovingTablistController({
            tablist: mcpInspectorServerStrip,
            tabSelector: '.mcp-server-pill[role="tab"]',
            onSelectTab: (tabEl) => {
              const nextServer = tabEl && tabEl.dataset ? tabEl.dataset.server : "";
              if (nextServer) {
                _mcpSelectedServerName = nextServer;
                renderMcpInspector();
              }
            },
          });
      } else {
        mcpInspectorServerStrip._rovingTablistController.sync();
      }
    }

    mcpInspectorToolsList.setAttribute("role", "tabpanel");
    if (activeTabId) {
      mcpInspectorToolsList.setAttribute("aria-labelledby", activeTabId);
    } else if (typeof mcpInspectorToolsList.removeAttribute === "function") {
      mcpInspectorToolsList.removeAttribute("aria-labelledby");
    }
  }

  // Resolve discovered tools for selected server before applying search filter
  const selectedSrv = servers.find((s) => s.name === _mcpSelectedServerName) || null;
  let allServerTools = [];
  if (_mcpSelectedServerName) {
    const liveToolsForSrv = (_mcpStudioLiveTools || []).filter((t) => t.server === _mcpSelectedServerName);
    if (liveToolsForSrv.length > 0) {
      allServerTools = liveToolsForSrv;
    } else if (_mcpStudioProbeCache[_mcpSelectedServerName] && Array.isArray(_mcpStudioProbeCache[_mcpSelectedServerName].tools)) {
      allServerTools = _mcpStudioProbeCache[_mcpSelectedServerName].tools;
    }
  }
  const srvExcludedSet = new Set(
    Array.isArray(selectedSrv?.excluded_tools) ? selectedSrv.excluded_tools.map((x) => String(x).trim()) : []
  );
  const srvAllowedSet = new Set(
    Array.isArray(selectedSrv?.allowed_tools) ? selectedSrv.allowed_tools.map((x) => String(x).trim()).filter(Boolean) : []
  );
  const isToolEnabledForSrv = (toolItem) => {
    if (typeof toolItem.enabled === "boolean") return toolItem.enabled;
    const tName = String(toolItem.tool || "");
    if (srvExcludedSet.has(tName)) return false;
    if (srvAllowedSet.size > 0 && !srvAllowedSet.has(tName)) return false;
    const riskRaw = String(toolItem.risk || "READ").toUpperCase();
    if (selectedSrv && selectedSrv.read_only && riskRaw !== "READ" && riskRaw !== "READ_ONLY") {
      return false;
    }
    return true;
  };
  const totalDiscoveredTools = allServerTools.length;
  const enabledToolsCount = allServerTools.filter(isToolEnabledForSrv).length;

  // Render selected server bar
  if (mcpInspectorServerBar && mcpInspectorServerBadges) {
    if (!selectedSrv) {
      mcpInspectorServerBar.classList.add("hidden");
    } else {
      mcpInspectorServerBar.classList.remove("hidden");
      const isSaved = _mcpStudioServers.some((s) => s.name === selectedSrv.name);
      const transLabel = (selectedSrv.transport === "sse" || selectedSrv.transport === "http" || selectedSrv.transport === "streamable_http") ? "HTTP/SSE" : "STDIO";
      const isEnabled = selectedSrv.enabled !== false;
      const isReadOnly = !!selectedSrv.read_only;
      const isLockdown = !!selectedSrv.lockdown_mode;
      const policyControlsHtml = isSaved
        ? `
          <div class="mcp-policy-toggle-label enable-toggle${isEnabled ? " is-active" : ""}" title="Enable or disable this MCP server">
            <span>Enabled</span>
            <button type="button" role="switch" aria-checked="${String(isEnabled)}" aria-label="Enable ${escapeHtml(selectedSrv.name)}" class="sd-switch mcp-policy-toggle-input mcp-toggle-input" data-name="${escapeHtml(selectedSrv.name)}" data-server="${escapeHtml(selectedSrv.name)}" data-flag="enabled"><span class="sd-switch-knob"></span></button>
          </div>
          <div class="mcp-policy-toggle-label readonly-toggle${isReadOnly ? " is-active" : ""}" title="Restrict this MCP server to read-only operations">
            <span>Read-Only</span>
            <button type="button" role="switch" aria-checked="${String(isReadOnly)}" aria-label="Read-Only ${escapeHtml(selectedSrv.name)}" class="sd-switch mcp-policy-toggle-input mcp-readonly-toggle" data-name="${escapeHtml(selectedSrv.name)}" data-server="${escapeHtml(selectedSrv.name)}" data-flag="read_only"><span class="sd-switch-knob"></span></button>
          </div>
          <div class="mcp-policy-toggle-label lockdown-toggle${isLockdown ? " is-active" : ""}" title="Enable strict lockdown mode for this MCP server">
            <span>Lockdown</span>
            <button type="button" role="switch" aria-checked="${String(isLockdown)}" aria-label="Lockdown ${escapeHtml(selectedSrv.name)}" class="sd-switch mcp-policy-toggle-input mcp-lockdown-toggle" data-name="${escapeHtml(selectedSrv.name)}" data-server="${escapeHtml(selectedSrv.name)}" data-flag="lockdown_mode"><span class="sd-switch-knob"></span></button>
          </div>
        `
        : [
            selectedSrv.read_only ? `<span class="mcp-policy-pill readonly">READ-ONLY</span>` : "",
            selectedSrv.lockdown_mode ? `<span class="mcp-policy-pill lockdown">LOCKDOWN</span>` : "",
          ].filter(Boolean).join(" ");
      const toolsCounterHtml = totalDiscoveredTools > 0
        ? `<span class="mcp-tools-enabled-counter" id="mcp-inspector-tools-counter" role="status" aria-live="polite" aria-atomic="true">${enabledToolsCount} of ${totalDiscoveredTools} tools enabled</span>`
        : "";
      const badges = [
        `<span class="transport-badge">${escapeHtml(transLabel)}</span>`,
        policyControlsHtml,
        toolsCounterHtml,
        selectedSrv.has_vault_secret ? `<span class="mcp-policy-pill vault" title="${escapeHtml(_mcpVaultStorageMeta.storage_summary)}">LOCAL VAULT</span>` : "",
      ].filter(Boolean).join(" ");
      mcpInspectorServerBadges.innerHTML = badges;

      if (isSaved) {
        wireMcpPolicyToggles(mcpInspectorServerBadges, selectedSrv);
      }

      if (btnMcpInspectorConnect) {
        btnMcpInspectorConnect.disabled = !isSaved;
        btnMcpInspectorConnect.textContent = selectedSrv.live_connected ? "Refresh" : "Connect";
      }
    }
  }

  // Render tools list for selected server
  const filterQ = (mcpToolFilterInput?.value || "").trim().toLowerCase();
  let tools = allServerTools;
  if (filterQ) {
    tools = tools.filter((t) => {
      const hay = `${t.tool || ""} ${t.description || ""} ${t.toolset || ""} ${t.risk || ""}`.toLowerCase();
      return hay.includes(filterQ);
    });
  }

  mcpInspectorToolsList.innerHTML = "";
  const selectedIsSaved = Boolean(selectedSrv && _mcpStudioServers.some((s) => s.name === selectedSrv.name));
  const selectedProbe = _mcpSelectedServerName ? _mcpStudioProbeCache[_mcpSelectedServerName] : null;
  const selectedRecordedErr = _mcpSelectedServerName ? serverErrors[_mcpSelectedServerName] : null;
  const activeServerError = (selectedRecordedErr && selectedRecordedErr.message)
    ? selectedRecordedErr
    : (selectedProbe && !selectedProbe.ok && selectedProbe.error
      ? { message: selectedProbe.error, source: "probe" }
      : null);

  if (activeServerError && !filterQ && (!selectedSrv || !selectedSrv.live_connected)) {
    const errBanner = document.createElement("div");
    errBanner.className = "mcp-server-error-banner";
    errBanner.setAttribute("role", "alert");
    if (errBanner.dataset) errBanner.dataset.a11yEnhanced = "true";
    const errPrefix = activeServerError.source === "probe"
      ? "Probe failed for"
      : "Could not connect to";
    const retryLabel = selectedIsSaved ? "Retry Connection" : "Retry Probe";
    errBanner.innerHTML = `
      <div class="mcp-server-error-main">
        <div class="mcp-server-error-copy">
          <svg class="mcp-server-error-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path>
            <line x1="12" y1="9" x2="12" y2="13"></line>
            <line x1="12" y1="17" x2="12.01" y2="17"></line>
          </svg>
          <span class="mcp-server-error-text">${escapeHtml(errPrefix)} <strong>${escapeHtml(_mcpSelectedServerName)}</strong>: <span class="mcp-server-error-reason">${escapeHtml(activeServerError.message)}</span></span>
        </div>
        <button type="button" class="mcp-toolbar-btn mcp-retry-connect-btn">${escapeHtml(retryLabel)}</button>
      </div>
    `;
    const retryBtn = errBanner.querySelector(".mcp-retry-connect-btn");
    if (retryBtn) {
      const targetServer = _mcpSelectedServerName;
      retryBtn.addEventListener("click", () => {
        if (selectedIsSaved) {
          if (typeof connectMcpServer === "function") {
            connectMcpServer(targetServer, retryBtn);
          }
        } else if (typeof btnMcpProbeChanges !== "undefined" && btnMcpProbeChanges) {
          btnMcpProbeChanges.click();
        }
      });
    }
    mcpInspectorToolsList.appendChild(errBanner);
  }

  if (!_mcpSelectedServerName) {
    mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">Add an MCP server in <code>mcp.json</code> to inspect its tools and JSON input schemas.</div>`;
  } else if (tools.length === 0) {
    if (filterQ) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">No tools matched "<code>${escapeHtml(filterQ)}</code>" on <strong>${escapeHtml(_mcpSelectedServerName)}</strong>.</div>`;
    } else if (activeServerError && (!selectedSrv || !selectedSrv.live_connected)) {
      // Inline error banner already rendered above with direct retry action.
    } else if (selectedSrv && !selectedSrv.live_connected) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty"><strong>${escapeHtml(_mcpSelectedServerName)}</strong> is not connected yet. Click <strong>Connect</strong>, <strong>Probe Changes</strong>, or <strong>Validate &amp; Apply</strong> to discover tools and schemas.</div>`;
    } else {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">No tools exposed by <strong>${escapeHtml(_mcpSelectedServerName)}</strong> under the current toolset/policy filters.</div>`;
    }
  } else {
    // Default expand first tool if none expanded for this server yet
    const serverPrefix = `${_mcpSelectedServerName}::`;
    const hasAnyExpanded = Array.from(_mcpExpandedToolKeys).some((k) => k.startsWith(serverPrefix));
    if (!hasAnyExpanded && tools[0]) {
      _mcpExpandedToolKeys.add(`${serverPrefix}${tools[0].tool}`);
    }

    const toolsFrag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
    const toolsTarget = toolsFrag || mcpInspectorToolsList;
    tools.forEach((t, idx) => {
      const key = `${serverPrefix}${t.tool}`;
      const isExpanded = _mcpExpandedToolKeys.has(key);
      const bodyId = `mcp-tool-card-body-${idx}`;
      const riskRaw = String(t.risk || "READ").toUpperCase();
      const riskLabel = riskRaw === "READ" ? "READ_ONLY" : riskRaw;
      const riskCls = riskRaw === "DESTRUCTIVE" ? "destructive" : (riskRaw === "WRITE" ? "write" : "read");
      const isToolEnabled = isToolEnabledForSrv(t);
      const blockedByReadOnly = Boolean(
        t.blocked_by_read_only || (selectedSrv && selectedSrv.read_only && riskRaw !== "READ" && riskRaw !== "READ_ONLY")
      );
      const schemaObj = (t.input_schema && typeof t.input_schema === "object")
        ? t.input_schema
        : ((t.inputSchema && typeof t.inputSchema === "object") ? t.inputSchema : { type: "object", properties: {} });
      const schemaStr = JSON.stringify(schemaObj, null, 2);
      const toolSwitchHtml = selectedIsSaved
        ? `<button type="button" role="switch" aria-checked="${String(isToolEnabled)}" aria-label="Toggle tool ${escapeHtml(t.tool || "")}" class="sd-switch mcp-tool-switch" data-server="${escapeHtml(selectedSrv.name)}" data-tool="${escapeHtml(t.tool || "")}" ${blockedByReadOnly ? 'disabled title="Blocked by server Read-Only policy"' : `title="${isToolEnabled ? "Disable" : "Enable"} ${escapeHtml(t.tool || "")}"`}><span class="sd-switch-knob"></span></button>`
        : "";

      const card = document.createElement("div");
      card.className = `mcp-tool-card ${isExpanded ? "expanded" : ""}${isToolEnabled ? "" : " is-disabled"}`;
      if (card.dataset) {
        card.dataset.toolName = String(t.tool || "");
        card.dataset.a11yEnhanced = "true";
      }
      card.innerHTML = `
        <div class="mcp-tool-card-row">
          <button type="button" class="mcp-tool-card-header" aria-expanded="${isExpanded ? "true" : "false"}" aria-controls="${bodyId}">
            <div class="mcp-tool-name-group">
              <svg class="mcp-tool-chevron" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"></polyline></svg>
              <span class="mcp-tool-name">${escapeHtml(t.tool || "")}</span>
            </div>
            <span class="mcp-risk-badge ${riskCls}">${escapeHtml(riskLabel)}</span>
          </button>
          ${toolSwitchHtml}
        </div>
        <div id="${bodyId}" class="mcp-tool-card-body ${isExpanded ? "" : "hidden"}">
          <p class="mcp-tool-desc">${escapeHtml(t.description || "No description provided by server.")}</p>
          <div>
            <div class="mcp-schema-label">Input Schema</div>
            <pre class="mcp-schema-pre"><code>${escapeHtml(schemaStr)}</code></pre>
          </div>
        </div>
      `;
      const headerBtn = card.querySelector(".mcp-tool-card-header");
      const bodyEl = card.querySelector(".mcp-tool-card-body");
      const toolSwitchBtn = card.querySelector(".mcp-tool-switch");
      if (headerBtn) {
        if (headerBtn.dataset) {
          headerBtn.dataset.toolKey = key;
        }
        headerBtn.addEventListener("click", () => {
          const nextExpanded = !_mcpExpandedToolKeys.has(key);
          if (nextExpanded) {
            _mcpExpandedToolKeys.add(key);
          } else {
            _mcpExpandedToolKeys.delete(key);
          }
          card.classList.toggle("expanded", nextExpanded);
          headerBtn.setAttribute("aria-expanded", nextExpanded ? "true" : "false");
          if (bodyEl) {
            bodyEl.classList.toggle("hidden", !nextExpanded);
          }
        });
      }
      if (toolSwitchBtn && toolSwitchBtn.dataset) {
        toolSwitchBtn.dataset.toolKey = key;
      }
      if (toolSwitchBtn && !blockedByReadOnly && selectedSrv) {
        toolSwitchBtn.addEventListener("click", async () => {
          if (
            toolSwitchBtn.getAttribute("aria-disabled") === "true" ||
            toolSwitchBtn.getAttribute("aria-busy") === "true"
          ) {
            return;
          }
          const currentlyOn = toolSwitchBtn.getAttribute("aria-checked") === "true";
          const nextState = !currentlyOn;
          const revertSwitch = (errorMsg = "") => {
            toolSwitchBtn.setAttribute("aria-checked", String(currentlyOn));
            card.classList.toggle("is-disabled", !currentlyOn);
            if (errorMsg) {
              showToast(`Failed to update tool policy: ${errorMsg}`, "error");
            }
          };
          toolSwitchBtn.setAttribute("aria-disabled", "true");
          toolSwitchBtn.setAttribute("aria-busy", "true");
          toolSwitchBtn.setAttribute("aria-checked", String(nextState));
          card.classList.toggle("is-disabled", !nextState);
          if (typeof (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore) === "undefined" || typeof (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore).toggleMcpTool !== "function") {
            revertSwitch("Trust state store is unavailable.");
            toolSwitchBtn.removeAttribute("aria-disabled");
            toolSwitchBtn.removeAttribute("aria-busy");
            return;
          }
          try {
            const updated = await (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore).toggleMcpTool(selectedSrv.name, t.tool, nextState);
            if (!updated) {
              revertSwitch();
            } else if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
              const counterEl = typeof document !== "undefined" ? document.getElementById("mcp-inspector-tools-counter") : null;
              const counterText = counterEl && counterEl.textContent ? counterEl.textContent.trim() : "";
              const statusLabel = nextState ? "enabled" : "disabled";
              const toolLabel = String(t.tool || "Tool");
              const announcement = counterText
                ? `${toolLabel} ${statusLabel}. ${counterText}.`
                : `${toolLabel} ${statusLabel}.`;
              window.HugurA11y.announceStatus(announcement, { force: true });
            }
          } catch (err) {
            revertSwitch((err && err.message) || "Unexpected error.");
          } finally {
            toolSwitchBtn.removeAttribute("aria-disabled");
            toolSwitchBtn.removeAttribute("aria-busy");
          }
        });
      }
      toolsTarget.appendChild(card);
    });
    if (toolsFrag) mcpInspectorToolsList.appendChild(toolsFrag);
  }

  // Restore focus only if focus was inside one of the wiped containers (WCAG 2.2 SC 2.4.3)
  if (hadStripFocus && typeof mcpInspectorServerStrip.querySelectorAll === "function") {
    const pills = Array.from(mcpInspectorServerStrip.querySelectorAll('.mcp-server-pill[role="tab"]'));
    const targetPill =
      pills.find((el) => el.dataset && el.dataset.server === focusedServerName) ||
      pills.find((el) => el.getAttribute("aria-selected") === "true") ||
      pills[0] ||
      null;
    if (targetPill && typeof targetPill.focus === "function") {
      targetPill.focus();
    }
  } else if (hadToolsFocus && typeof mcpInspectorToolsList.querySelectorAll === "function") {
    let targetEl = null;
    if (focusedToolSwitch && focusedToolKey) {
      const switchBtns = Array.from(mcpInspectorToolsList.querySelectorAll(".mcp-tool-switch"));
      targetEl =
        switchBtns.find((el) => el.dataset && el.dataset.toolKey === focusedToolKey && !el.disabled) ||
        null;
    }
    if (!targetEl && focusedToolKey) {
      const toolBtns = Array.from(mcpInspectorToolsList.querySelectorAll(".mcp-tool-card-header"));
      targetEl =
        toolBtns.find((el) => el.dataset && el.dataset.toolKey === focusedToolKey) || null;
    }
    if (targetEl && typeof targetEl.focus === "function") {
      targetEl.focus();
    } else if (typeof mcpInspectorServerStrip.querySelectorAll === "function") {
      const pills = Array.from(mcpInspectorServerStrip.querySelectorAll('.mcp-server-pill[role="tab"]'));
      const activePill =
        pills.find((el) => el.getAttribute("aria-selected") === "true") || pills[0] || null;
      if (activePill && typeof activePill.focus === "function") {
        activePill.focus();
      }
    }
  }
}

export async function loadMcpServers(options = {}) {
  if (!mcpStudioSplit && !mcpJsonEditor) return;
  const forceOverwriteEditor = Boolean(
    options && typeof options === "object" && options.forceOverwriteEditor === true
  );
  const externalReason =
    options && typeof options === "object" && typeof options.reason === "string"
      ? options.reason
      : "";
  const [cfgRes, toolsRes] = await Promise.all([
    fetchBridgeJson("/api/mcp/config_json"),
    fetchBridgeJson("/api/mcp/tools?limit=100&include_disabled=1"),
  ]);
  if (cfgRes.ok && cfgRes.data && cfgRes.data.success) {
    const cfgData = cfgRes.data;
    updateMcpVaultStorageCopy(cfgData);
    const srvList = cfgData.servers || [];
    _mcpStudioServers = srvList;
    srvList.forEach((s) => {
      if (s && s.name && s.live_connected) {
        delete _mcpServerErrors[s.name];
      }
    });
    if (typeof (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore) !== "undefined") {
      (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore).mcpServers = Array.isArray(srvList) ? srvList : [];
      (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.get_TrustStateStore === "function" ? _officeMcpStudioHooks.get_TrustStateStore() : globalThis.TrustStateStore).renderMcpPolicyMatrix();
    }
    mcpInstalledNamesSet = new Set(srvList.map((s) => String(s.name || "").toLowerCase()));
    _mcpVaultRefsSet = new Set(
      (Array.isArray(cfgData.vault_refs) ? cfgData.vault_refs : [])
        .map((r) => String(r || "").trim().toLowerCase())
        .filter(Boolean)
    );
    const prevSnapshot = _mcpLastValidJsonSnapshot;
    const formattedCfg = JSON.stringify(cfgData.config || { mcpServers: {} }, null, 2);
    const currentEditorVal = mcpJsonEditor ? String(mcpJsonEditor.value || "") : "";
    const hasEditorText = Boolean(currentEditorVal.trim());
    const isDirtyDraft = Boolean(
      mcpJsonEditor &&
      hasEditorText &&
      (prevSnapshot ? currentEditorVal !== prevSnapshot : currentEditorVal !== formattedCfg)
    );
    const backendChanged = Boolean(
      prevSnapshot &&
      formattedCfg !== prevSnapshot &&
      currentEditorVal !== formattedCfg
    );
    _mcpLastValidJsonSnapshot = formattedCfg;
    if (mcpJsonEditor) {
      if (forceOverwriteEditor || !isDirtyDraft) {
        mcpJsonEditor.value = formattedCfg;
        hideMcpSyncBanner();
        lintMcpJsonEditor();
      } else {
        lintMcpJsonEditor();
        if (backendChanged) {
          showMcpSyncBanner(externalReason);
        }
      }
    }
    if (toolsRes.ok && toolsRes.data && toolsRes.data.success && Array.isArray(toolsRes.data.tools)) {
      _mcpStudioLiveTools = toolsRes.data.tools;
    }
    BridgeConnectionStore.clearFailedPanel("mcp-servers");
    renderMcpInspector();
    loadMcpVerifiedRegistry(false);
    return;
  }
  console.error("Failed to load MCP studio config:", cfgRes.message || cfgRes.status);
  if (mcpInspectorServerStrip) {
    if (typeof mcpInspectorServerStrip.removeAttribute === "function") {
      mcpInspectorServerStrip.removeAttribute("role");
      mcpInspectorServerStrip.removeAttribute("aria-label");
    }
    mcpInspectorServerStrip.innerHTML = `<div class="mcp-inspector-empty-inline mcp-bridge-offline-note">Bridge offline — unable to load MCP servers.</div>`;
  }
  if (mcpInspectorServerBar) {
    mcpInspectorServerBar.classList.add("hidden");
  }
  if (mcpInspectorSummary) {
    mcpInspectorSummary.textContent = "Bridge offline";
  }
  if (mcpInspectorToolsList) {
    if (typeof mcpInspectorToolsList.removeAttribute === "function") {
      mcpInspectorToolsList.removeAttribute("role");
      mcpInspectorToolsList.removeAttribute("aria-labelledby");
    }
    renderPanelErrorState(mcpInspectorToolsList, {
      message: formatPanelErrorMessage("MCP servers", cfgRes),
      onRetry: () => loadMcpServers(options),
      panelKey: "mcp-servers",
    });
  } else {
    BridgeConnectionStore.registerFailedPanel("mcp-servers", () => loadMcpServers(options));
  }
  const registryGrid = document.getElementById("mcp-verified-registry-grid");
  if (registryGrid && (registryGrid.querySelector(".loading-spinner") || registryGrid.children.length === 0 || String(registryGrid.textContent || "").includes("Loading"))) {
    renderPanelErrorState(registryGrid, {
      message: formatPanelErrorMessage("the verified MCP registry", cfgRes),
      onRetry: () => loadMcpVerifiedRegistry(false),
      panelKey: "mcp-registry",
    });
  }
}

export async function connectMcpServer(srvName, triggerBtn = null) {
  if (!srvName) return;
  if (btnMcpInspectorConnect) {
    btnMcpInspectorConnect.disabled = true;
    btnMcpInspectorConnect.textContent = "Connecting...";
  }
  if (triggerBtn && triggerBtn !== btnMcpInspectorConnect) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Connecting...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/mcp/connect`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: srvName, confirm: true }),
    });
    const d = await res.json();
    if (d.success) {
      delete _mcpStudioProbeCache[srvName];
      delete _mcpServerErrors[srvName];
      showToast(`"${srvName}" live (${d.live.tools_count} tools, ${d.live.resources_count} resources)`, "success");
      await loadMcpServers(true);
      (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.syncDynamicMcpPromptsToSlashCommands === "function" ? _officeMcpStudioHooks.syncDynamicMcpPromptsToSlashCommands : globalThis.syncDynamicMcpPromptsToSlashCommands)();
    } else {
      const errMsg = String(d.error || "Connection failed.");
      _mcpServerErrors[srvName] = { message: errMsg, source: "connect" };
      showToast(`Failed to connect "${srvName}": ${errMsg}`, "error");
    }
  } catch (err) {
    const errMsg = String((err && err.message) || "Connection request failed.");
    _mcpServerErrors[srvName] = { message: errMsg, source: "connect" };
    showToast(`Connect error: ${errMsg}`, "error");
  } finally {
    renderMcpInspector();
  }
}

export function setupMcpForm() {
  if (!mcpJsonEditor) return;

  mcpJsonEditor.addEventListener("input", () => lintMcpJsonEditor());
  mcpJsonEditor.addEventListener("paste", () => {
    setTimeout(() => {
      const res = lintMcpJsonEditor();
      if (res.secrets && res.secrets.length > 0) {
        showToast(
          `Detected ${res.secrets.length} plaintext secret(s) in pasted mcp.json — click "Move to Local Secret Vault" to store safely.`,
          "warning",
          "Local Secret Vault"
        );
      }
    }, 0);
  });

  if (btnMcpImportFile && mcpJsonFileInput) {
    btnMcpImportFile.addEventListener("click", () => mcpJsonFileInput.click());
    mcpJsonFileInput.addEventListener("change", (ev) => {
      const file = ev.target?.files?.[0];
      if (!file) return;
      if (file.size > 512 * 1024) {
        showToast("mcp.json file exceeds 512 KB limit.", "error");
        ev.target.value = "";
        return;
      }
      const preGuard = parseMcpEditorConfigForMerge("importing a file");
      if (!preGuard.ok || !preGuard.doc) {
        ev.target.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const imported = JSON.parse(String(reader.result || ""));
          if (!imported || typeof imported !== "object" || !imported.mcpServers || typeof imported.mcpServers !== "object" || Array.isArray(imported.mcpServers)) {
            showToast('Imported file must contain a top-level "mcpServers" object.', "error");
            return;
          }
          const guard = parseMcpEditorConfigForMerge("importing a file");
          if (!guard.ok || !guard.doc) return;
          const current = guard.doc;
          const importedNames = Object.keys(imported.mcpServers);
          if (importedNames.length === 0) {
            showToast("Imported mcp.json contains no server entries.", "warning");
            return;
          }
          for (const srvName of importedNames) {
            current.mcpServers[srvName] = imported.mcpServers[srvName];
          }
          mcpJsonEditor.value = JSON.stringify(current, null, 2);
          const lint = lintMcpJsonEditor();
          if (lint.secrets && lint.secrets.length > 0) {
            showToast(
              `Imported ${importedNames.length} server(s) from "${file.name}". Detected ${lint.secrets.length} plaintext secret(s) — click "Move to Local Secret Vault" before applying.`,
              "warning",
              "External mcp.json Imported"
            );
          } else {
            showToast(
              `Merged ${importedNames.length} server(s) from "${file.name}" into canonical mcp.json. Review and click Probe Changes or Validate & Apply.`,
              "info",
              "External mcp.json Imported"
            );
          }
        } catch (err) {
          showToast(`Invalid JSON in "${file.name}": ${err.message}`, "error");
        }
      };
      reader.onerror = () => showToast(`Failed to read "${file.name}"`, "error");
      reader.readAsText(file);
      ev.target.value = "";
    });
  }

  if (btnMcpFormatJson) {
    btnMcpFormatJson.addEventListener("click", () => {
      try {
        const parsed = JSON.parse(mcpJsonEditor.value || "{}");
        mcpJsonEditor.value = JSON.stringify(parsed, null, 2);
        lintMcpJsonEditor();
        showToast("Formatted mcp.json", "info");
      } catch (err) {
        lintMcpJsonEditor();
        showToast(`Cannot format invalid JSON: ${err.message}`, "error");
      }
    });
  }

  const mcpSecretModal = document.getElementById("mcp-secret-modal");
  const mcpSecretForm = document.getElementById("mcp-secret-modal-form");
  const mcpSecretRefInput = document.getElementById("mcp-secret-ref-input");
  const mcpSecretValueInput = document.getElementById("mcp-secret-value-input");
  const mcpSecretPlaceholderCode = document.getElementById("mcp-secret-placeholder-code");
  const btnToggleMcpSecretVis = document.getElementById("btn-toggle-mcp-secret-visibility");
  const btnMcpPlaceCursor = document.getElementById("btn-mcp-secret-place-cursor");
  const btnMcpPlaceCopy = document.getElementById("btn-mcp-secret-place-copy");
  const mcpSecretPlacementHint = document.getElementById("mcp-secret-placement-hint");
  const mcpSecretModalError = document.getElementById("mcp-secret-modal-error");
  const btnCloseMcpSecretModal = document.getElementById("btn-close-mcp-secret-modal");
  const btnCancelMcpSecretModal = document.getElementById("btn-cancel-mcp-secret-modal");
  const btnSaveMcpSecretModal = document.getElementById("btn-save-mcp-secret-modal");

  const updateMcpSecretPlaceholderPreview = () => {
    if (!mcpSecretPlaceholderCode) return;
    const clean = sanitizeMcpVaultRef(mcpSecretRefInput?.value || "") || "github_token";
    mcpSecretPlaceholderCode.textContent = `\${VAULT:${clean}}`;
  };

  const mcpSecretPlacementGroup = document.getElementById("mcp-secret-placement-group");
  let mcpSecretPlacementRadioController = null;

  const setMcpSecretPlacement = (mode) => {
    const resolved = (mode === "cursor" && _mcpSecretModalState.canInsert) ? "cursor" : "copy";
    _mcpSecretModalState.placement = resolved;
    if (btnMcpPlaceCursor) {
      btnMcpPlaceCursor.classList.toggle("active", resolved === "cursor");
      btnMcpPlaceCursor.setAttribute("aria-checked", resolved === "cursor" ? "true" : "false");
    }
    if (btnMcpPlaceCopy) {
      btnMcpPlaceCopy.classList.toggle("active", resolved === "copy");
      btnMcpPlaceCopy.setAttribute("aria-checked", resolved === "copy" ? "true" : "false");
    }
    if (btnSaveMcpSecretModal) {
      btnSaveMcpSecretModal.textContent = resolved === "cursor" ? "Save & Insert" : "Save & Copy";
    }
    if (mcpSecretPlacementRadioController) {
      mcpSecretPlacementRadioController.sync();
    }
  };

  const showMcpSecretError = (msg) => {
    if (!mcpSecretModalError) return;
    if (msg) {
      mcpSecretModalError.textContent = msg;
      mcpSecretModalError.classList.remove("hidden");
    } else {
      mcpSecretModalError.textContent = "";
      mcpSecretModalError.classList.add("hidden");
    }
  };

  const mcpSecretReuseCheck = document.getElementById("mcp-secret-reuse-check");
  const openMcpSecretModal = () => {
    if (!mcpSecretModal) return;
    _resetMcpSecretModalToVaultDefaults();
    const selStart = mcpJsonEditor.selectionStart ?? mcpJsonEditor.value.length;
    const selEnd = mcpJsonEditor.selectionEnd ?? selStart;
    const analysis = analyzeMcpJsonInsertionPoint(mcpJsonEditor.value || "", selStart, selEnd);

    __set__mcpSecretModalState({
      mode: "vault",
      registryItem: null,
      hasExistingRef: false,
      selectionStart: selStart,
      selectionEnd: selEnd,
      placement: analysis.canInsert ? "cursor" : "copy",
      canInsert: analysis.canInsert,
      previousFocus: document.activeElement,
    });

    if (mcpSecretRefInput) {
      mcpSecretRefInput.value = "";
      mcpSecretRefInput.readOnly = false;
    }
    if (mcpSecretValueInput) {
      mcpSecretValueInput.value = "";
      mcpSecretValueInput.type = "password";
      mcpSecretValueInput.disabled = false;
    }
    if (btnToggleMcpSecretVis) {
      btnToggleMcpSecretVis.setAttribute("aria-pressed", "false");
      btnToggleMcpSecretVis.setAttribute("aria-label", "Show secret value");
      btnToggleMcpSecretVis.disabled = false;
    }
    if (btnMcpPlaceCursor) {
      btnMcpPlaceCursor.textContent = analysis.label;
      btnMcpPlaceCursor.disabled = !analysis.canInsert;
    }
    if (mcpSecretPlacementHint) {
      if (analysis.reason) {
        mcpSecretPlacementHint.textContent = analysis.reason;
        mcpSecretPlacementHint.classList.remove("hidden");
      } else {
        mcpSecretPlacementHint.textContent = "";
        mcpSecretPlacementHint.classList.add("hidden");
      }
    }
    showMcpSecretError("");
    updateMcpSecretPlaceholderPreview();
    updateMcpVaultStorageCopy();
    setMcpSecretPlacement(analysis.canInsert ? "cursor" : "copy");

    mcpSecretModal.classList.remove("hidden");
    setTimeout(() => {
      if (mcpSecretRefInput && !mcpSecretModal.classList.contains("hidden")) {
        mcpSecretRefInput.focus();
      }
    }, 10);
  };

  if (mcpSecretReuseCheck) {
    mcpSecretReuseCheck.addEventListener("change", () => {
      if (_mcpSecretModalState.mode !== "registry") return;
      const reuse = !!mcpSecretReuseCheck.checked;
      showMcpSecretError("");
      if (mcpSecretValueInput) {
        mcpSecretValueInput.disabled = reuse;
        if (reuse) {
          mcpSecretValueInput.value = "";
          mcpSecretValueInput.type = "password";
        }
      }
      if (btnToggleMcpSecretVis) {
        btnToggleMcpSecretVis.disabled = reuse;
        if (reuse) {
          btnToggleMcpSecretVis.setAttribute("aria-pressed", "false");
          btnToggleMcpSecretVis.setAttribute("aria-label", "Show secret value");
        }
      }
      if (btnSaveMcpSecretModal) {
        btnSaveMcpSecretModal.textContent = reuse ? "Add Server" : "Vault & Add Server";
      }
    });
  }

  if (mcpSecretRefInput) {
    mcpSecretRefInput.addEventListener("input", () => {
      updateMcpSecretPlaceholderPreview();
      showMcpSecretError("");
    });
  }
  if (mcpSecretValueInput) {
    mcpSecretValueInput.addEventListener("input", () => showMcpSecretError(""));
  }
  if (btnToggleMcpSecretVis && mcpSecretValueInput) {
    btnToggleMcpSecretVis.addEventListener("click", () => {
      const reveal = mcpSecretValueInput.type === "password";
      mcpSecretValueInput.type = reveal ? "text" : "password";
      btnToggleMcpSecretVis.setAttribute("aria-pressed", reveal ? "true" : "false");
      btnToggleMcpSecretVis.setAttribute("aria-label", reveal ? "Hide secret value" : "Show secret value");
    });
  }
  if (btnMcpPlaceCursor) {
    btnMcpPlaceCursor.addEventListener("click", () => {
      if (_mcpSecretModalState.canInsert) setMcpSecretPlacement("cursor");
    });
  }
  if (btnMcpPlaceCopy) {
    btnMcpPlaceCopy.addEventListener("click", () => setMcpSecretPlacement("copy"));
  }
  if (
    mcpSecretPlacementGroup &&
    window.HugurKeyboardMenu &&
    typeof window.HugurKeyboardMenu.createRovingRadiogroupController === "function"
  ) {
    mcpSecretPlacementRadioController =
      window.HugurKeyboardMenu.createRovingRadiogroupController({
        group: mcpSecretPlacementGroup,
        radioSelector: ".mcp-secret-placement-btn",
        onSelect: (btn) => {
          const mode = btn.getAttribute("data-placement");
          if (mode === "cursor" && !_mcpSecretModalState.canInsert) return;
          if (mode) setMcpSecretPlacement(mode);
        },
      });
  }
  btnCloseMcpSecretModal?.addEventListener("click", () => closeMcpSecretModal());
  btnCancelMcpSecretModal?.addEventListener("click", () => closeMcpSecretModal());
  mcpSecretModal?.addEventListener("click", (ev) => {
    if (ev.target === mcpSecretModal) closeMcpSecretModal();
  });

  if (mcpSecretForm) {
    mcpSecretForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const cleanRef = sanitizeMcpVaultRef(mcpSecretRefInput?.value || "");
      const secretVal = (mcpSecretValueInput?.value || "").trim();

      if (_mcpSecretModalState.mode === "registry" && _mcpSecretModalState.registryItem) {
        const item = _mcpSecretModalState.registryItem;
        const reuseExisting = Boolean(_mcpSecretModalState.hasExistingRef && mcpSecretReuseCheck?.checked);
        const envVarLabel = item.secret_env_var || "API token";
        if (!cleanRef) {
          showMcpSecretError("Enter a valid reference name (letters, numbers, underscores, or hyphens).");
          mcpSecretRefInput?.focus();
          return;
        }
        if (!reuseExisting && !secretVal) {
          showMcpSecretError(`Paste your ${envVarLabel} to store in Local Secret Vault.`);
          mcpSecretValueInput?.focus();
          return;
        }
        if (btnSaveMcpSecretModal) {
          btnSaveMcpSecretModal.disabled = true;
          btnSaveMcpSecretModal.textContent = reuseExisting ? "Adding Server..." : "Vaulting & Adding...";
        }
        showMcpSecretError("");
        try {
          const res = await fetch(`${API_BASE}/api/mcp/save`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: item.name,
              transport: item.transport || "stdio",
              command: item.command || item.remote_url || "",
              description: item.description || "",
              credential_ref: cleanRef,
              secret_value: reuseExisting ? "" : secretVal,
              secret_env_var: item.secret_env_var || "",
              toolsets: Array.isArray(item.toolsets) ? item.toolsets : [],
              read_only: !!item.supports_read_only,
              lockdown_mode: item.supports_lockdown !== false,
              confirm: true,
            }),
          });
          let d = null;
          try {
            d = await res.json();
          } catch {
            d = null;
          }
          if (!res.ok || !d || !d.success) {
            const errMsg =
              (d && d.error) ||
              `Could not save "${item.title || item.name}" (HTTP ${res.status}). Check your input and try again.`;
            showMcpSecretError(errMsg);
            if (btnSaveMcpSecretModal) {
              btnSaveMcpSecretModal.disabled = false;
              btnSaveMcpSecretModal.textContent = reuseExisting ? "Add Server" : "Vault & Add Server";
            }
            return;
          }
          mcpInstalledNamesSet.add(String(item.name || "").toLowerCase());
          _mcpVaultRefsSet.add(cleanRef.toLowerCase());
          closeMcpSecretModal({ restoreFocus: false });
          showToast(
            reuseExisting
              ? `Added verified MCP server "${item.name}" using existing Local Secret Vault reference.`
              : `Added verified MCP server "${item.name}" and vaulted ${envVarLabel}.`,
            "success",
            "Local Secret Vault"
          );
          await loadMcpServers({ reason: `${item.name} added from registry` });
        } catch (err) {
          const detail = err && err.message ? err.message : "Unable to reach the local HUGUR bridge.";
          showMcpSecretError(`Bridge error: ${detail} Check that the local bridge is running and try again.`);
          if (btnSaveMcpSecretModal) {
            btnSaveMcpSecretModal.disabled = false;
            btnSaveMcpSecretModal.textContent = reuseExisting ? "Add Server" : "Vault & Add Server";
          }
        }
        return;
      }

      if (!cleanRef) {
        showMcpSecretError("Enter a valid reference name (letters, numbers, underscores, or hyphens).");
        mcpSecretRefInput?.focus();
        return;
      }
      if (!secretVal) {
        showMcpSecretError("Paste a secret value to store in Local Secret Vault.");
        mcpSecretValueInput?.focus();
        return;
      }
      if (btnSaveMcpSecretModal) btnSaveMcpSecretModal.disabled = true;
      showMcpSecretError("");
      try {
        const res = await fetch(`${API_BASE}/api/mcp/vault_secret`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ref: cleanRef, value: secretVal }),
        });
        const d = await res.json();
        if (!d.success) {
          showMcpSecretError(d.error || "Failed to store secret in Local Secret Vault.");
          if (btnSaveMcpSecretModal) btnSaveMcpSecretModal.disabled = false;
          return;
        }
        _mcpVaultRefsSet.add(String(d.ref || cleanRef).toLowerCase());
        updateMcpVaultStorageCopy(d);
        const placeholder = d.placeholder || `\${VAULT:${d.ref || cleanRef}}`;
        const shouldInsert = _mcpSecretModalState.placement === "cursor" && _mcpSecretModalState.canInsert;
        const savedStart = _mcpSecretModalState.selectionStart;
        const savedEnd = _mcpSecretModalState.selectionEnd;

        closeMcpSecretModal();

        if (shouldInsert) {
          const result = insertMcpVaultPlaceholder(
            mcpJsonEditor.value || "",
            savedStart,
            savedEnd,
            placeholder
          );
          if (result.inserted) {
            mcpJsonEditor.value = result.text;
            mcpJsonEditor.selectionStart = mcpJsonEditor.selectionEnd = result.cursorPos;
            lintMcpJsonEditor();
            showToast(
              `Saved secret to Local Secret Vault and inserted ${placeholder}`,
              "success",
              "Local Secret Vault"
            );
            return;
          }
        }

        let copied = false;
        try {
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            await navigator.clipboard.writeText(placeholder);
            copied = true;
          }
        } catch {
          copied = false;
        }
        showToast(
          copied
            ? `Saved secret to Local Secret Vault and copied ${placeholder}`
            : `Saved secret to Local Secret Vault. Reference: ${placeholder}`,
          "success",
          "Local Secret Vault"
        );
      } catch (err) {
        showMcpSecretError(`Vault error: ${err.message}`);
        if (btnSaveMcpSecretModal) btnSaveMcpSecretModal.disabled = false;
      }
    });
  }

  if (btnMcpVaultSecret) {
    btnMcpVaultSecret.addEventListener("click", () => {
      openMcpSecretModal();
    });
  }

  if (btnMcpMoveToVault) {
    btnMcpMoveToVault.addEventListener("click", async () => {
      const lint = lintMcpJsonEditor();
      if (!lint.parsed || !lint.secrets || lint.secrets.length === 0) return;
      btnMcpMoveToVault.disabled = true;
      let moved = 0;
      try {
        for (const item of lint.secrets) {
          const res = await fetch(`${API_BASE}/api/mcp/vault_secret`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ref: item.suggestedRef, value: item.secretValue }),
          });
          const d = await res.json();
          if (!d.success) {
            showToast(d.error || `Failed to vault ${item.key}`, "error");
            continue;
          }
          updateMcpVaultStorageCopy(d);
          const srvObj = lint.parsed.mcpServers[item.server];
          if (srvObj && srvObj[item.location]) {
            srvObj[item.location][item.key] = `${item.prefix}${d.placeholder}`;
            moved += 1;
          }
        }
        mcpJsonEditor.value = JSON.stringify(lint.parsed, null, 2);
        lintMcpJsonEditor();
        if (moved > 0) {
          showToast(`Moved ${moved} secret(s) to Local Secret Vault and replaced with \${VAULT:<ref>} placeholders.`, "success", "Local Secret Vault");
        }
      } catch (err) {
        showToast(`Vault migration error: ${err.message}`, "error");
      } finally {
        btnMcpMoveToVault.disabled = false;
      }
    });
  }

  if (btnMcpProbeChanges) {
    btnMcpProbeChanges.addEventListener("click", async () => {
      const lint = lintMcpJsonEditor();
      if (!lint.valid || !lint.parsed) {
        showToast(
          lint.secrets && lint.secrets.length > 0
            ? "Move detected plaintext secrets to Local Secret Vault before probing."
            : "Fix JSON errors in mcp.json before probing.",
          "warning"
        );
        return;
      }

      btnMcpProbeChanges.disabled = true;
      btnMcpProbeChanges.textContent = "Probing...";
      try {
        const res = await fetch(`${API_BASE}/api/mcp/probe`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, confirm: true }),
        });
        const d = await res.json();
        if (!d.success) {
          renderMcpJsonErrorBar(d.error || "Probe validation failed");
          showToast(d.error || "Probe failed", "error");
          return;
        }
        const results = Array.isArray(d.results) ? d.results : [];
        results.forEach((r) => {
          if (r && r.name) {
            _mcpStudioProbeCache[r.name] = r;
            if (r.ok) {
              delete _mcpServerErrors[r.name];
            } else {
              _mcpServerErrors[r.name] = {
                message: String(r.error || "Probe failed."),
                source: "probe",
              };
            }
          }
        });
        if (results.length > 0 && results[0].name) {
          _mcpSelectedServerName = results[0].name;
        }
        if (mcpProbeStatusBanner && mcpProbeStatusContent) {
          if (results.length === 0) {
            mcpProbeStatusContent.innerHTML = `<div class="mcp-probe-row">Probe Before Apply: No enabled servers found to probe.</div>`;
          } else {
            mcpProbeStatusContent.innerHTML = results.map((r) => (
              r.ok
                ? `<div class="mcp-probe-row ok">✓ ${escapeHtml(r.name)}: ${Number(r.tools_count || 0)} tools discovered (read-only probe OK)</div>`
                : `<div class="mcp-probe-row err">✗ ${escapeHtml(r.name)}: ${escapeHtml(r.error || "Probe failed")}</div>`
            )).join("");
          }
          mcpProbeStatusBanner.classList.remove("hidden");
        }
        renderMcpInspector();
        const okCount = results.filter((r) => r.ok).length;
        showToast(`Probed ${results.length} server(s): ${okCount} succeeded.`, okCount === results.length ? "success" : "warning", "Probe Complete");
      } catch (err) {
        showToast(`Probe error: ${err.message}`, "error");
      } finally {
        btnMcpProbeChanges.disabled = false;
        btnMcpProbeChanges.textContent = "Probe Changes";
      }
    });
  }

  if (btnMcpDismissProbe && mcpProbeStatusBanner) {
    btnMcpDismissProbe.addEventListener("click", () => {
      mcpProbeStatusBanner.classList.add("hidden");
    });
  }

  if (btnMcpValidateApply) {
    btnMcpValidateApply.addEventListener("click", async () => {
      const lint = lintMcpJsonEditor();
      if (!lint.valid || !lint.parsed) {
        showToast(
          lint.secrets && lint.secrets.length > 0
            ? "Move detected plaintext secrets to Local Secret Vault before applying."
            : "Fix JSON errors in mcp.json before applying.",
          "warning"
        );
        return;
      }

      btnMcpValidateApply.disabled = true;
      btnMcpValidateApply.textContent = "Validating...";
      try {
        // 1. Dry-run validate & compute server diff
        const dryRes = await fetch(`${API_BASE}/api/mcp/config_json`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, dry_run: true }),
        });
        const dryData = await dryRes.json();
        if (!dryData.success) {
          renderMcpJsonErrorBar(dryData.error || "Validation failed");
          showToast(dryData.error || "mcp.json validation failed", "error");
          return;
        }

        const diff = dryData.diff || { added: [], modified: [], removed: [], unchanged: [] };
        const diffLines = [];
        if (diff.added.length) diffLines.push(`+ Added (${diff.added.length}): ${diff.added.join(", ")}`);
        if (diff.modified.length) diffLines.push(`~ Modified (${diff.modified.length}): ${diff.modified.join(", ")}`);
        if (diff.removed.length) diffLines.push(`- Removed (${diff.removed.length}): ${diff.removed.join(", ")}`);
        if (!diffLines.length) diffLines.push("No server changes detected (config is already up to date).");

        const ok = await showPaiConfirm({
          title: "Apply mcp.json Configuration",
          badge: "MCP Sync",
          badgeTone: "warn",
          message: "Apply validated mcp.json changes and automatically reconnect added or modified servers?",
          safety: diffLines.join(" | "),
          confirmText: "Approve & Apply",
          cancelText: "Cancel",
        });
        if (!ok) return;

        // 2. Apply & reconnect changed servers
        btnMcpValidateApply.textContent = "Applying...";
        const applyRes = await fetch(`${API_BASE}/api/mcp/config_json`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, confirm: true, connect_changed: true }),
        });
        const applyData = await applyRes.json();
        if (!applyData.success) {
          showToast(applyData.error || "Failed to apply mcp.json", "error");
          return;
        }

        _mcpLastValidJsonSnapshot = JSON.stringify(lint.parsed, null, 2);

        if (Array.isArray(diff.removed)) {
          diff.removed.forEach((removedName) => {
            delete _mcpServerErrors[removedName];
            delete _mcpStudioProbeCache[removedName];
          });
        }

        const recon = applyData.reconnect_results || {};
        const reconNames = Object.keys(recon);
        const reconOk = reconNames.filter((n) => recon[n] && recon[n].connected);
        const reconErr = reconNames.filter((n) => !recon[n] || !recon[n].connected);
        reconOk.forEach((n) => {
          delete _mcpServerErrors[n];
        });
        reconErr.forEach((n) => {
          const detail = recon[n] && recon[n].error ? String(recon[n].error) : "Failed to connect server.";
          _mcpServerErrors[n] = { message: detail, source: "reconnect" };
        });
        if (reconErr.length > 0) {
          if (!_mcpSelectedServerName || !reconErr.includes(_mcpSelectedServerName)) {
            _mcpSelectedServerName = reconErr[0];
          }
        } else if (reconOk.length > 0) {
          _mcpSelectedServerName = reconOk[0];
        }
        reconNames.forEach((n) => {
          delete _mcpStudioProbeCache[n];
        });

        await loadMcpServers({ forceOverwriteEditor: true });
        (typeof _officeMcpStudioHooks !== "undefined" && typeof _officeMcpStudioHooks.syncDynamicMcpPromptsToSlashCommands === "function" ? _officeMcpStudioHooks.syncDynamicMcpPromptsToSlashCommands : globalThis.syncDynamicMcpPromptsToSlashCommands)();

        if (reconErr.length > 0) {
          showToast(
            `Saved mcp.json (${reconOk.length} connected, ${reconErr.length} failed: ${reconErr.join(", ")}).`,
            "warning",
            "MCP Config Applied"
          );
        } else if (reconOk.length > 0) {
          showToast(`Saved mcp.json and connected: ${reconOk.join(", ")}.`, "success", "MCP Synced");
        } else {
          showToast("Saved mcp.json configuration.", "success", "MCP Saved");
        }
      } catch (err) {
        showToast(`Apply error: ${err.message}`, "error");
      } finally {
        btnMcpValidateApply.disabled = false;
        btnMcpValidateApply.textContent = "Validate & Apply";
      }
    });
  }

  if (btnMcpReloadLatest) {
    btnMcpReloadLatest.addEventListener("click", () => {
      if (!mcpJsonEditor || !_mcpLastValidJsonSnapshot) return;
      mcpJsonEditor.value = _mcpLastValidJsonSnapshot;
      hideMcpSyncBanner();
      lintMcpJsonEditor();
      if (typeof mcpJsonEditor.focus === "function") {
        mcpJsonEditor.focus();
      }
      showToast("Reloaded latest canonical mcp.json configuration.", "info", "MCP Config Reloaded");
    });
  }

  if (btnMcpKeepDraft) {
    btnMcpKeepDraft.addEventListener("click", () => {
      hideMcpSyncBanner();
    });
  }

  if (mcpToolFilterInput) {
    bindDebouncedSearchInput(mcpToolFilterInput, () => renderMcpInspector());
  }

  if (btnMcpInspectorConnect) {
    btnMcpInspectorConnect.addEventListener("click", async () => {
      const srvName = _mcpSelectedServerName;
      if (!srvName) return;
      await connectMcpServer(srvName, btnMcpInspectorConnect);
    });
  }
}

// Cross-module state setters
export function __set__mcpExpandedToolKeys(next) {
  _mcpExpandedToolKeys = next;
  return _mcpExpandedToolKeys;
}
export function __set__mcpSelectedServerName(next) {
  _mcpSelectedServerName = next;
  return _mcpSelectedServerName;
}
export function __set__mcpStudioLiveTools(next) {
  _mcpStudioLiveTools = next;
  return _mcpStudioLiveTools;
}
export function __set__mcpStudioProbeCache(next) {
  _mcpStudioProbeCache = next;
  return _mcpStudioProbeCache;
}
export function __set__mcpStudioServers(next) {
  _mcpStudioServers = next;
  return _mcpStudioServers;
}
