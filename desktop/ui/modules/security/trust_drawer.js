// HUGUR Studio ES Module: security/trust_drawer.js
import { fetchMemoryManagerEntries, setMemoryManagerScope } from "../chat/archiving.js";
import {
  __set__agencyDirectoryRendered,
  agencyCatalog,
  agencyCatalogLoaded,
  agencyDivisions,
  getFilteredAgencyAgentsWithTotal,
  isSkillsViewActive,
  loadAgencyCatalog,
} from "../chat/followups.js";
import {
  activeProjectName,
  activeProjectPath,
  pathsMatch,
  wireDevServerStopButtons,
} from "../chat/renderer.js";
import {
  activateProject,
  browseAndActivateProjectFolder,
  loadProjects,
} from "../projects/workspace_providers.js";
import { ensureFeature } from "../core/feature_loader.js";
import {
  AriaTabController,
  BridgeConnectionStore,
  SVG_ICONS,
  btnCopyDeliverable,
  btnRunTeam,
  btnSaveFile,
  btnSaveFileLabel,
  chatProjectBanner,
  chatProjectName,
  chatProjectPath,
  codeEditorTextarea,
  currentOpenFilename,
  editorDirtyBadge,
  editorLoadErrorBanner,
  editorLoadErrorText,
  editorStatusLive,
  fetchBridgeJson,
  fileTreeContainer,
  formatPanelErrorMessage,
  projectEditorState,
  renderPanelErrorState,
  runBridgeAction,
  teamDeliverableView,
  teamSprintForm,
  teamTargetProjNote,
  teamTaskInput,
  toggleAgTeamMode,
} from "../client/bridge.js";
import { _trackedSoloCoworkTasks, showToast, switchTab } from "../client/lifecycle.js";
import { loadCoworkData } from "../cowork/cowork_controller.js";
import { DisclosureOverlayController } from "../ui/drawers.js";
import {
  OFFICE_ROLE_UI,
  __set__activeOfficeRunId,
  __set__lastOfficeControlSnapshot,
  __set__mcpSelectedServerName,
  __set__officeAutoFollow,
  __set__selectedOfficeRole,
  _activeOfficeRunId,
  _lastOfficeControlSnapshot,
  _lastOfficeState,
  _mcpSelectedServerName,
  _mcpStudioServers,
  _officeAutoFollow,
  _selectedOfficeRole,
  currentDeliverables,
  fetchOfficeStatusOnce,
  loadMcpServers,
  loadTeamRoster,
  renderAgencyDirectory,
  renderDeliverableTab,
  renderMcpInspector,
  renderOfficeWires,
  renderVirtualOfficeStage,
  startAsyncOfficeAction,
  startAsyncTeamSprint,
  stopOfficePolling,
} from "../office/virtual_office.js";
import { _soloTaskDispatchErrors, runContinuousSupervisor, triggerSoloTaskAutoRun } from "../projects/workspace_providers.js";
import { escapeHtml, formatMarkdown, renderRichVisualCard } from "../settings/updater_controller.js";
import { API_BASE, sanitizeUrl } from "../state/store.js";
import { RightDrawerCoordinator, hasOpenModalForDrawerEscape } from "../ui/drawers.js";
export let _paiModalActiveClose = null;
export let _pendingRemoveOfficeRole = null;
export let activeProjectFiles = [];
export let activeProjectFilesPath = "";
export let deliverablesTabController = null;
export let lastAnnouncedEditorState = "";
export let projectEditorLoadSeq = 0;


// =============================================================================
// Centralized TrustStateStore & Security & Verification Drawer Controller
// =============================================================================
export const TrustStateStore = {
  pendingActions: new Map(),
  resolvedActions: new Map(),
  recentResolved: [],
  mcpServers: [],
  updateVerification: null,
  inFlightActions: new Set(),
  drawerOpen: false,
  highlightedActionId: null,
  highlightedMcpServer: null,
  _initialized: false,
  _announcedPendingIds: new Set(),

  isPending(actionId) {
    return this.pendingActions.has(String(actionId || ""));
  },

  getResolved(actionId) {
    return this.resolvedActions.get(String(actionId || "")) || null;
  },

  announcePendingApprovals(pendingArr) {
    const list = Array.isArray(pendingArr) ? pendingArr : [];
    const activeIds = new Set(list.map((item) => String(item && item.action_id ? item.action_id : "")));
    for (const prevId of Array.from(this._announcedPendingIds)) {
      if (!activeIds.has(prevId)) {
        this._announcedPendingIds.delete(prevId);
      }
    }
    const newlyAdded = [];
    for (const item of list) {
      const id = String(item && item.action_id ? item.action_id : "");
      if (!id || this._announcedPendingIds.has(id)) continue;
      this._announcedPendingIds.add(id);
      newlyAdded.push(item);
    }
    if (newlyAdded.length === 0) return;
    if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
      if (newlyAdded.length === 1) {
        const item = newlyAdded[0];
        const spec = item.spec || {};
        const label = spec.command || item.step_description || item.app || "Action requires approval";
        window.HugurA11y.announceStatus(
          `Security approval pending: ${label}. ${list.length} pending in Security Drawer.`
        );
      } else {
        window.HugurA11y.announceStatus(
          `${newlyAdded.length} new security approvals pending. ${list.length} total in Security Drawer.`
        );
      }
    }
  },

  setDrawerOpen(open, opts = {}) {
    const nextOpen = !!open;
    const drawer = document.getElementById("security-verification-drawer");
    const toggleBtn = document.getElementById("security-drawer-toggle");
    const hadFocusInside = Boolean(!nextOpen && drawer && drawer.contains(document.activeElement));

    if (nextOpen && typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
      RightDrawerCoordinator.beforeOpen("security");
    }

    this.drawerOpen = nextOpen;
    if (opts.highlightActionId) this.highlightedActionId = opts.highlightActionId;
    if (opts.highlightMcpServer) this.highlightedMcpServer = opts.highlightMcpServer;

    const managedByDisclosure =
      typeof DisclosureOverlayController !== "undefined" &&
      DisclosureOverlayController.has("security-verification-drawer");
    if (managedByDisclosure) {
      if (this.drawerOpen) {
        DisclosureOverlayController.open("security-verification-drawer", {
          trigger: opts.trigger,
          focus: opts.focus !== false,
        });
      } else {
        DisclosureOverlayController.close("security-verification-drawer", {
          restoreFocus: opts.restoreFocus !== false && (Boolean(opts.restoreFocus) || hadFocusInside),
          _fromTrustStore: true,
        });
      }
    } else {
      if (drawer) {
        drawer.classList.toggle("collapsed", !this.drawerOpen);
        drawer.inert = !this.drawerOpen;
        if (this.drawerOpen) {
          drawer.removeAttribute("inert");
        } else {
          drawer.setAttribute("inert", "");
        }
        drawer.setAttribute("aria-hidden", this.drawerOpen ? "false" : "true");
      }
      if (toggleBtn) {
        toggleBtn.classList.toggle("active", this.drawerOpen);
        toggleBtn.setAttribute("aria-expanded", String(this.drawerOpen));
      }
    }
    this.renderDrawer();
    if (this.drawerOpen) {
      if (opts.highlightMcpServer) {
        const mcpSec = document.getElementById("sd-mcp-section");
        if (mcpSec) mcpSec.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } else if (opts.highlightActionId) {
        const pendSec = document.getElementById("sd-pending-section");
        if (pendSec) pendSec.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      if (!managedByDisclosure && opts.focus !== false && drawer) {
        void drawer.offsetWidth;
        const focusTarget =
          document.getElementById("btn-close-security-drawer") ||
          drawer.querySelector("button:not([disabled]), [tabindex]:not([tabindex='-1'])");
        if (focusTarget && typeof focusTarget.focus === "function") {
          focusTarget.focus();
        }
      }
    } else if (!managedByDisclosure && opts.restoreFocus !== false && (opts.restoreFocus || hadFocusInside) && toggleBtn && typeof toggleBtn.focus === "function") {
      toggleBtn.focus();
    }
  },

  openDrawer(opts = {}) {
    this.setDrawerOpen(true, opts);
  },

  toggleDrawer() {
    this.setDrawerOpen(!this.drawerOpen);
  },

  upsertPendingAction(action, opts = {}) {
    if (!action || !action.action_id) return;
    const id = String(action.action_id);
    if (this.resolvedActions.has(id)) {
      this.syncInlineStatusStrips();
      return;
    }
    const enriched = {
      ...action,
      safety_note: action.safety_note || action.safetyNote || (
        action.kind === "terminal_command"
          ? "Mutating command can overwrite local artifacts and run package scripts."
          : action.kind === "github_action"
            ? "GitHub mutation modifies remote repository state using your vaulted PAT."
            : "Mutating workstation action requires explicit user approval."
      ),
    };
    this.pendingActions.set(id, enriched);
    if (opts.autoOpen) {
      this.setDrawerOpen(true, { highlightActionId: id });
    } else {
      this.renderDrawer();
    }
    this.syncInlineStatusStrips();
  },

  async syncFromServer() {
    try {
      const res = await fetch(`${API_BASE}/api/security/status`);
      if (!res.ok) return null;
      const data = await res.json();
      if (!data || !data.success) return null;

      this.pendingActions.clear();
      (Array.isArray(data.pending_actions) ? data.pending_actions : []).forEach((item) => {
        if (item && item.action_id) {
          this.pendingActions.set(String(item.action_id), item);
        }
      });

      this.resolvedActions.clear();
      const resMap = data.resolved_actions && typeof data.resolved_actions === "object" ? data.resolved_actions : {};
      Object.entries(resMap).forEach(([k, v]) => {
        if (k && v) this.resolvedActions.set(String(k), v);
      });
      this.recentResolved = Array.isArray(data.recent_resolved) ? data.recent_resolved : [];
      if (Array.isArray(data.mcp_servers)) {
        this.mcpServers = data.mcp_servers;
      }
      if (data.update_verification) {
        this.updateVerification = data.update_verification;
      }

      this.renderDrawer();
      this.syncInlineStatusStrips();
      renderUpdateVerificationUI(this.updateVerification);
      return data;
    } catch (err) {
      console.warn("TrustStateStore syncFromServer failed:", err);
      return null;
    }
  },

  async submitHitlDecision(actionId, approved, decisionOpts = {}) {
    const id = String(actionId || "");
    if (!id || this.inFlightActions.has(id)) return null;
    this.inFlightActions.add(id);
    this.renderDrawer();

    try {
      const res = await fetch(`${API_BASE}/api/desktop/confirm_action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action_id: id,
          approved: !!approved,
          confirm: !!approved,
          session_allow: !!decisionOpts.session_allow,
          custom_command: decisionOpts.custom_command || "",
        }),
      });
      const resp = await res.json();
      if (resp.status === "restaged" && resp.pending_confirmation && resp.pending_confirmation.action_id) {
        const restaged = resp.pending_confirmation;
        this.pendingActions.delete(id);
        this.upsertPendingAction(restaged, { autoOpen: true });
        showToast(resp.summary || "Re-staged custom command for review.", "info", "Review Required");
        return resp;
      }
      if (resp.session_allowed_prefix) {
        showToast(`Allowed "${resp.session_allowed_prefix}" for this project session.`, "success", "Session Permission");
      }

      const prev = this.pendingActions.get(id) || {};
      this.pendingActions.delete(id);
      const resolution = resp.resolution || {
        action_id: id,
        kind: prev.kind || "desktop_action",
        app: prev.app || "Desktop Action",
        command: (prev.spec && prev.spec.command) || "",
        step_description: prev.step_description || "",
        approved: !!approved,
        status: resp.status || (approved ? (resp.success ? "completed" : "failed") : "cancelled"),
        summary: resp.summary || resp.error || (approved ? "Completed." : "Action cancelled by user."),
        resolved_at: Date.now() / 1000,
      };
      this.resolvedActions.set(id, resolution);
      this.recentResolved = [resolution, ...this.recentResolved.filter((r) => String(r.action_id) !== id)].slice(0, 25);

      this.renderActionResultInChat(id, resp);
      this.syncInlineStatusStrips();
      this.renderDrawer();
      return resp;
    } catch (err) {
      showToast(`Security action failed: ${err.message}`, "error");
      return { success: false, error: err.message };
    } finally {
      this.inFlightActions.delete(id);
      this.renderDrawer();
    }
  },

  renderActionResultInChat(actionId, resp) {
    const safeId = CSS && CSS.escape ? CSS.escape(actionId) : actionId.replace(/"/g, '\\"');
    const resultSlots = document.querySelectorAll(`.security-status-result[data-action-result-id="${safeId}"]`);
    resultSlots.forEach((slot) => {
      if (resp.visual_data) {
        slot.innerHTML = renderRichVisualCard(resp.visual_data);
        wireDevServerStopButtons(slot);
        const vd = resp.visual_data;
        if (vd.kind === "terminal_dev_server") {
          if (vd.url) {
            const safeLink = sanitizeUrl(vd.url);
            const prevInfo = vd.preview && vd.preview.ok ? ` (HTTP ${vd.preview.status_code} · ${escapeHtml(vd.preview.title || "Ready")})` : "";
            const noteDiv = document.createElement("div");
            noteDiv.className = "text-xs mt-2";
            noteDiv.innerHTML = `<strong>Running Link:</strong> <a href="${escapeHtml(safeLink)}" target="_blank" rel="noopener noreferrer">${escapeHtml(vd.url)}</a>${prevInfo}`;
            slot.appendChild(noteDiv);
          } else if (vd.server_id) {
            setTimeout(() => {
              const chkBtn = slot.querySelector(".btn-refresh-dev-preview");
              if (chkBtn) chkBtn.click();
            }, 1600);
          }
        }
      } else if (resp.markdown) {
        slot.innerHTML = formatMarkdown(resp.markdown);
      } else if (resp.summary || resp.error) {
        slot.textContent = resp.summary || resp.error;
      }
    });
  },

  syncInlineStatusStrips() {
    document.querySelectorAll(".security-status-strip[data-action-id]").forEach((strip) => {
      const id = strip.getAttribute("data-action-id") || "";
      const textEl = strip.querySelector(".security-status-strip-text");
      const dotEl = strip.querySelector(".sd-indicator-dot");
      const linkEl = strip.querySelector(".security-status-strip-link");
      const resolved = this.resolvedActions.get(id);
      const pending = this.pendingActions.get(id);

      strip.classList.remove("pending", "resolved", "cancelled", "failed");
      if (dotEl) dotEl.classList.remove("amber");

      if (resolved) {
        const cls = resolved.status === "cancelled" ? "cancelled" : (resolved.status === "failed" ? "failed" : "resolved");
        strip.classList.add(cls);
        if (textEl) {
          const prefix = resolved.status === "cancelled" ? "Declined" : (resolved.status === "failed" ? "Failed" : "Approved & executed");
          textEl.textContent = `${prefix}: ${resolved.summary || resolved.command || resolved.step_description || "Resolved"}`;
        }
        if (linkEl) linkEl.textContent = "View Log";
      } else if (pending) {
        strip.classList.add("pending");
        if (dotEl) dotEl.classList.add("amber");
        if (textEl) {
          textEl.textContent = pending.kind === "terminal_command"
            ? "Terminal command awaiting approval in Security Drawer"
            : `${pending.app || "Action"} awaiting approval in Security Drawer`;
        }
        if (linkEl) linkEl.textContent = "Inspect";
      } else {
        strip.classList.add("resolved");
        if (textEl) textEl.textContent = "Action resolved (read-only history)";
        if (linkEl) linkEl.textContent = "View Log";
      }
    });
  },

  async toggleMcpPolicy(serverName, patch) {
    const studioList = typeof _mcpStudioServers !== "undefined" && Array.isArray(_mcpStudioServers) ? _mcpStudioServers : [];
    const srv =
      (Array.isArray(this.mcpServers) ? this.mcpServers.find((s) => s.name === serverName) : null) ||
      studioList.find((s) => s.name === serverName);
    if (!srv) return;
    const currentEnabled = srv.enabled !== false;
    const nextEnabled = "enabled" in patch ? !!patch.enabled : currentEnabled;
    const nextReadOnly = "read_only" in patch ? !!patch.read_only : !!srv.read_only;
    const nextLockdown = "lockdown_mode" in patch ? !!patch.lockdown_mode : !!srv.lockdown_mode;
    const nextAllowedTools = Array.isArray(patch.allowed_tools)
      ? patch.allowed_tools.map((t) => String(t).trim()).filter(Boolean)
      : (Array.isArray(srv.allowed_tools) ? srv.allowed_tools : undefined);
    const nextExcludedTools = Array.isArray(patch.excluded_tools)
      ? patch.excluded_tools.map((t) => String(t).trim()).filter(Boolean)
      : (Array.isArray(srv.excluded_tools) ? srv.excluded_tools : undefined);

    const changes = [];
    if ("enabled" in patch) changes.push(`Enabled -> ${nextEnabled ? "ON" : "OFF"}`);
    if ("read_only" in patch) changes.push(`Read-Only -> ${nextReadOnly ? "ON" : "OFF"}`);
    if ("lockdown_mode" in patch) changes.push(`Lockdown -> ${nextLockdown ? "ON" : "OFF"}`);
    if ("allowed_tools" in patch) changes.push(`Allowed Tools (${nextAllowedTools.length})`);
    if ("excluded_tools" in patch) changes.push(`Excluded Tools (${nextExcludedTools.length})`);

    const safetyWarnings = [];
    if (!nextReadOnly && nextEnabled) {
      safetyWarnings.push("Disabling Read-Only permits mutating MCP tool calls subject to ToolFirewall checks.");
    }
    if (!nextLockdown && nextEnabled) {
      safetyWarnings.push("Disabling Lockdown relaxes strict MCP containment restrictions for this server.");
    }
    if (safetyWarnings.length === 0) {
      safetyWarnings.push("Policy changes persist to mcp_servers.json and enforce confirm: true server-side.");
    }

    const ok = await showPaiConfirm({
      title: `Update MCP Policy: ${serverName}`,
      badge: "MCP Policy",
      badgeTone: (!nextReadOnly || !nextLockdown) ? "warn" : "info",
      message: `Apply policy change (${changes.join(", ")}) for MCP server "${serverName}"?`,
      safety: safetyWarnings.join(" "),
      confirmText: "Save Policy Change",
      cancelText: "Cancel",
      securityScoped: true,
    });
    if (!ok) {
      this.renderMcpPolicyMatrix();
      if (typeof renderMcpInspector === "function") renderMcpInspector();
      return;
    }

    const reqBody = {
      name: serverName,
      enabled: nextEnabled,
      read_only: nextReadOnly,
      lockdown_mode: nextLockdown,
      confirm: true,
    };
    if (nextAllowedTools !== undefined) {
      reqBody.allowed_tools = nextAllowedTools;
    }
    if (nextExcludedTools !== undefined) {
      reqBody.excluded_tools = nextExcludedTools;
    }

    try {
      const res = await fetch(`${API_BASE}/api/mcp/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Updated MCP policy for "${serverName}" (${changes.join(", ")})`, "success", "MCP Policy Saved");
        await loadMcpServers({ reason: `${serverName} policy changed` });
        await this.syncFromServer();
      } else {
        showToast(`Failed to update MCP policy: ${data.error || "Forbidden"}`, "error");
        this.renderMcpPolicyMatrix();
        if (typeof renderMcpInspector === "function") renderMcpInspector();
      }
    } catch (err) {
      showToast(`Failed to update MCP policy: ${err.message}`, "error");
      this.renderMcpPolicyMatrix();
      if (typeof renderMcpInspector === "function") renderMcpInspector();
    }
  },

  async toggleMcpTool(serverName, toolName, nextEnabled) {
    const studioList = typeof _mcpStudioServers !== "undefined" && Array.isArray(_mcpStudioServers) ? _mcpStudioServers : [];
    const srv =
      (Array.isArray(this.mcpServers) ? this.mcpServers.find((s) => s.name === serverName) : null) ||
      studioList.find((s) => s.name === serverName);
    if (!srv || !toolName) {
      const detail = !srv
        ? `Server "${serverName || "unknown"}" is no longer available.`
        : "Tool name is missing.";
      showToast(`Failed to update tool policy: ${detail}`, "error");
      const inspectorRender =
        typeof navigator !== "undefined" &&
        navigator.webdriver === true &&
        typeof globalThis.renderMcpInspector === "function"
          ? globalThis.renderMcpInspector
          : renderMcpInspector;
      if (typeof inspectorRender === "function") inspectorRender();
      return false;
    }

    const currentExcluded = Array.isArray(srv.excluded_tools)
      ? srv.excluded_tools.map((t) => String(t).trim()).filter(Boolean)
      : [];
    const currentAllowed = Array.isArray(srv.allowed_tools)
      ? srv.allowed_tools.map((t) => String(t).trim()).filter(Boolean)
      : [];

    const excludedSet = new Set(currentExcluded);
    const allowedSet = new Set(currentAllowed);
    if (nextEnabled) {
      excludedSet.delete(toolName);
      if (allowedSet.size > 0) {
        allowedSet.add(toolName);
      }
    } else {
      excludedSet.add(toolName);
      if (allowedSet.size > 0) {
        allowedSet.delete(toolName);
      }
    }

    const reqBody = {
      name: serverName,
      enabled: srv.enabled !== false,
      read_only: !!srv.read_only,
      lockdown_mode: !!srv.lockdown_mode,
      excluded_tools: Array.from(excludedSet),
      confirm: true,
    };
    if (currentAllowed.length > 0) {
      reqBody.allowed_tools = Array.from(allowedSet);
    }

    try {
      const res = await fetch(`${API_BASE}/api/mcp/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqBody),
      });
      const data = await res.json();
      if (data.success) {
        srv.excluded_tools = reqBody.excluded_tools;
        if (reqBody.allowed_tools !== undefined) {
          srv.allowed_tools = reqBody.allowed_tools;
        }
        showToast(
          `${nextEnabled ? "Enabled" : "Disabled"} tool "${toolName}" on "${serverName}"`,
          "success",
          "Tool Policy Updated",
        );
        await loadMcpServers({ reason: `${serverName} tool policy changed` });
        await this.syncFromServer();
        return true;
      }
      showToast(`Failed to update tool policy: ${data.error || "Forbidden"}`, "error");
      if (typeof renderMcpInspector === "function") renderMcpInspector();
      return false;
    } catch (err) {
      showToast(`Failed to update tool policy: ${err.message}`, "error");
      if (typeof renderMcpInspector === "function") renderMcpInspector();
      return false;
    }
  },

  renderDrawer() {
    const pendingArr = Array.from(this.pendingActions.values());
    const pendingCount = pendingArr.length;

    const toggleBtn = document.getElementById("security-drawer-toggle");
    const countBadge = document.getElementById("security-drawer-count");
    const sdPendingCount = document.getElementById("sd-pending-count");
    const sdPendingDot = document.getElementById("sd-pending-dot");
    const sdPendingList = document.getElementById("sd-pending-list");
    const sdResolvedWrap = document.getElementById("sd-resolved-wrap");
    const sdResolvedList = document.getElementById("sd-resolved-list");

    if (toggleBtn) toggleBtn.classList.toggle("has-pending", pendingCount > 0);
    if (countBadge) {
      countBadge.textContent = String(pendingCount);
      countBadge.classList.toggle("hidden", pendingCount === 0);
    }
    if (sdPendingCount) sdPendingCount.textContent = String(pendingCount);
    if (sdPendingDot) sdPendingDot.classList.toggle("hidden", pendingCount === 0);

    if (sdPendingList) {
      sdPendingList.innerHTML = "";
      if (pendingCount === 0) {
        const empty = document.createElement("div");
        empty.className = "sd-empty-state";
        empty.textContent = "No pending approvals. Mutating terminal commands, desktop actions, and MCP tool executions appear here.";
        sdPendingList.appendChild(empty);
      } else {
        pendingArr.forEach((item) => {
          const id = String(item.action_id);
          const spec = item.spec || {};
          const cmdText = spec.command || item.step_description || "Review action payload";
          const safetyText = item.safety_note || item.safetyNote || "Mutating action requires explicit confirmation.";
          const busy = this.inFlightActions.has(id);
          const isTerminal = item.kind === "terminal_command";
          const prefix = spec.prefix || String(cmdText).trim().split(/\s+/)[0] || "command";

          const card = document.createElement("div");
          card.className = `sd-approval-card${this.highlightedActionId === id ? " highlighted" : ""}`;
          card.setAttribute("data-action-id", id);

          const meta = document.createElement("div");
          meta.className = "sd-approval-meta";
          const appSpan = document.createElement("span");
          appSpan.textContent = item.app || (isTerminal ? "Terminal Command" : "Desktop Action");
          const kindSpan = document.createElement("span");
          kindSpan.textContent = isTerminal ? (spec.shell || "shell").toUpperCase() : String(item.kind || "HITL").toUpperCase();
          meta.appendChild(appSpan);
          meta.appendChild(kindSpan);

          const cmdBox = document.createElement("div");
          cmdBox.className = "sd-approval-cmd";
          cmdBox.textContent = cmdText;

          const warnBox = document.createElement("div");
          warnBox.className = "sd-safety-warning";
          const warnStrong = document.createElement("strong");
          warnStrong.textContent = "Safety Warning: ";
          warnBox.appendChild(warnStrong);
          warnBox.appendChild(document.createTextNode(safetyText));

          const actionsRow = document.createElement("div");
          actionsRow.className = "sd-approval-actions";

          const btnApprove = document.createElement("button");
          btnApprove.type = "button";
          btnApprove.className = "sd-btn-approve";
          btnApprove.disabled = busy;
          btnApprove.textContent = busy ? "Executing..." : "Approve & Execute";
          btnApprove.addEventListener("click", () => this.submitHitlDecision(id, true, {}));

          const btnDecline = document.createElement("button");
          btnDecline.type = "button";
          btnDecline.className = "sd-btn-decline";
          btnDecline.disabled = busy;
          btnDecline.textContent = "Decline";
          btnDecline.addEventListener("click", () => this.submitHitlDecision(id, false, {}));

          actionsRow.appendChild(btnApprove);
          actionsRow.appendChild(btnDecline);

          card.appendChild(meta);
          card.appendChild(cmdBox);
          card.appendChild(warnBox);
          card.appendChild(actionsRow);

          if (isTerminal) {
            const btnSession = document.createElement("button");
            btnSession.type = "button";
            btnSession.className = "sd-btn-session";
            btnSession.disabled = busy;
            btnSession.textContent = `Allow "${prefix}" for Project Session`;
            btnSession.addEventListener("click", () => this.submitHitlDecision(id, true, { session_allow: true }));
            card.appendChild(btnSession);
          }

          sdPendingList.appendChild(card);
        });
      }
    }

    this.announcePendingApprovals(pendingArr);

    if (sdResolvedWrap && sdResolvedList) {
      const recent = this.recentResolved.slice(0, 6);
      sdResolvedWrap.classList.toggle("hidden", recent.length === 0);
      sdResolvedList.innerHTML = "";
      recent.forEach((rec) => {
        const row = document.createElement("div");
        row.className = "sd-resolved-item";
        const cmdEl = document.createElement("span");
        cmdEl.className = "sd-resolved-cmd";
        cmdEl.textContent = rec.command || rec.step_description || rec.action_id;
        cmdEl.title = rec.summary || cmdEl.textContent;
        const badgeEl = document.createElement("span");
        const st = rec.status === "cancelled" ? "cancelled" : (rec.status === "failed" ? "failed" : "completed");
        badgeEl.className = `sd-resolved-badge ${st}`;
        badgeEl.textContent = st === "cancelled" ? "Declined" : (st === "failed" ? "Failed" : "Approved");
        row.appendChild(cmdEl);
        row.appendChild(badgeEl);
        sdResolvedList.appendChild(row);
      });
    }

    this.renderMcpPolicyMatrix();
  },

  renderMcpPolicyMatrix() {
    const listEl = document.getElementById("sd-mcp-matrix-body");
    if (!listEl) return;
    listEl.innerHTML = "";
    const servers = Array.isArray(this.mcpServers) ? this.mcpServers : [];
    if (servers.length === 0) {
      const empty = document.createElement("div");
      empty.className = "sd-mcp-empty";
      empty.textContent = "No MCP servers configured.";
      listEl.appendChild(empty);
      return;
    }

    servers.forEach((srv) => {
      const serverName = srv.name || "unnamed";
      const item = document.createElement("div");
      item.className = "sd-mcp-summary-item";
      item.setAttribute("role", "listitem");
      item.setAttribute("data-mcp-server", serverName);
      if (this.highlightedMcpServer && this.highlightedMcpServer === srv.name) {
        item.classList.add("sd-mcp-row-highlight");
      }

      const row = document.createElement("div");
      row.className = "sd-mcp-summary-row";

      const nameEl = document.createElement("span");
      nameEl.className = "sd-mcp-server-name";
      nameEl.textContent = serverName;
      nameEl.title = serverName;
      row.appendChild(nameEl);

      const badgesEl = document.createElement("div");
      badgesEl.className = "sd-mcp-summary-badges";

      const isEnabled = srv.enabled !== false;
      const enabledBadge = document.createElement("span");
      enabledBadge.className = `sd-mcp-badge ${isEnabled ? "is-enabled" : "is-disabled"}`;
      enabledBadge.textContent = isEnabled ? "Enabled" : "Disabled";
      badgesEl.appendChild(enabledBadge);

      if (srv.read_only) {
        const roBadge = document.createElement("span");
        roBadge.className = "sd-mcp-badge is-readonly";
        roBadge.textContent = "Read-Only";
        badgesEl.appendChild(roBadge);
      }

      if (srv.lockdown_mode) {
        const ldBadge = document.createElement("span");
        ldBadge.className = "sd-mcp-badge is-lockdown";
        ldBadge.textContent = "Lockdown";
        badgesEl.appendChild(ldBadge);
      }

      row.appendChild(badgesEl);
      item.appendChild(row);

      const manageBtn = document.createElement("button");
      manageBtn.type = "button";
      manageBtn.className = "sd-mcp-manage-btn";
      manageBtn.setAttribute("data-server", serverName);
      manageBtn.setAttribute("aria-label", `Manage ${serverName} in MCP Studio`);
      manageBtn.textContent = "Manage in MCP Studio";
      manageBtn.addEventListener("click", () => {
        if (typeof openMcpServerInStudio === "function") {
          openMcpServerInStudio(serverName);
        }
      });
      item.appendChild(manageBtn);

      listEl.appendChild(item);
    });
  },
};

export function openMcpServerInStudio(serverName) {
  const targetName = String(serverName || "").trim();
  const applySelectionAndFocus = () => {
    if (targetName && typeof _mcpSelectedServerName !== "undefined") {
      if (typeof __set__mcpSelectedServerName === "function") {
        __set__mcpSelectedServerName(targetName);
      } else {
        globalThis._mcpSelectedServerName = targetName;
      }
    }
    if (typeof renderMcpInspector === "function") {
      renderMcpInspector();
    }
    const focusTarget =
      (targetName
        ? Array.from(document.querySelectorAll("#mcp-inspector-server-strip .mcp-server-pill")).find(
            (el) => el.dataset && el.dataset.server === targetName
          )
        : null) ||
      document.querySelector('#mcp-inspector-server-badges [role="switch"]');
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus();
    }
  };
  applySelectionAndFocus();
  if (typeof TrustStateStore !== "undefined" && typeof TrustStateStore.setDrawerOpen === "function") {
    TrustStateStore.setDrawerOpen(false, { restoreFocus: false });
  }
  if (typeof switchTab === "function") {
    switchTab("skills");
  }
  const ensureAndSelect = async () => {
    if (typeof ensureFeature === "function") {
      await ensureFeature("virtual_office");
    }
    if (typeof loadMcpServers === "function") {
      await loadMcpServers(true);
    }
    applySelectionAndFocus();
  };
  ensureAndSelect().catch(() => {});
  const splitEl = document.getElementById("mcp-studio-split");
  if (splitEl && typeof splitEl.scrollIntoView === "function") {
    splitEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

export function renderUpdateVerificationUI(updateData) {
  if (!updateData) return;
  const verif = updateData.verification || updateData;
  const sig = verif.signature || { status: "pending", label: "Not Checked" };
  const dig = verif.digest || { status: "pending", label: "Not Checked" };
  const root = verif.trust_root || { status: "ready", label: "Local Key Ready" };
  const targetVer = updateData.target_version || updateData.latest_version || updateData.current_version || window.__pai_active_version || "";

  const applyTone = (el, status, label) => {
    if (!el) return;
    el.textContent = label || "Not Checked";
    el.classList.remove("ok", "warn", "err", "muted");
    if (status === "verified") el.classList.add("ok");
    else if (status === "not_present" || status === "simulated") el.classList.add("warn");
    else if (status === "failed" || status === "missing") el.classList.add("err");
    else el.classList.add("muted");
  };

  const verLabelEl = document.getElementById("sd-update-version-label");
  if (verLabelEl && targetVer) {
    verLabelEl.textContent = String(targetVer).startsWith("v") ? String(targetVer) : `v${targetVer}`;
  }

  applyTone(document.getElementById("sd-verif-signature"), sig.status, sig.label);
  applyTone(document.getElementById("sd-verif-digest"), dig.status, dig.label);
  applyTone(document.getElementById("sd-verif-trust-root"), root.status, root.label);

  applyTone(document.getElementById("modal-verif-signature"), sig.status, sig.label);
  applyTone(document.getElementById("modal-verif-digest"), dig.status, dig.label);
  applyTone(document.getElementById("modal-verif-trust-root"), root.status, root.label);

  const modalBadge = document.getElementById("modal-security-badge") || document.getElementById("modal-update-security-badge");
  if (modalBadge) {
    modalBadge.classList.remove("badge-success", "badge-warn", "badge-danger", "badge-info");
    if (sig.status === "verified") {
      modalBadge.textContent = "Ed25519 Signed & Verified";
      modalBadge.classList.add("badge-success");
    } else if (sig.status === "simulated") {
      modalBadge.textContent = "Simulated Build (Dev Test)";
      modalBadge.classList.add("badge-warn");
    } else if (sig.status === "not_present" && dig.status === "verified") {
      modalBadge.textContent = "SHA-256 Verified (Unsigned)";
      modalBadge.classList.add("badge-warn");
    } else if (sig.status === "failed" || dig.status === "failed") {
      modalBadge.textContent = "Verification Failed";
      modalBadge.classList.add("badge-danger");
    } else {
      modalBadge.textContent = "Pending Download Verification";
      modalBadge.classList.add("badge-info");
    }
  }

  const readySub = document.getElementById("update-ready-desc") || document.getElementById("update-ready-sub");
  if (readySub && updateData.status === "ready") {
    if (sig.status === "verified") {
      readySub.textContent = "Ed25519 signature and SHA-256 digest verified against trust.json. Restart HUGUR Studio to apply.";
    } else if (sig.status === "simulated") {
      readySub.textContent = "Simulated developer update staged (no cryptographic signature checked). Restart to test flow.";
    } else {
      readySub.textContent = "SHA-256 digest verified (unsigned GitHub release archive — no manifest.sig). Restart HUGUR Studio to apply.";
    }
  }
}

export function initSecurityDrawer() {
  if (TrustStateStore._initialized) return;
  TrustStateStore._initialized = true;

  const toggleBtn = document.getElementById("security-drawer-toggle");
  const closeBtn = document.getElementById("btn-close-security-drawer");
  const modePill = document.getElementById("sd-mode-pill");

  const updateResponsiveMode = () => {
    const isNarrow = window.innerWidth <= 1320;
    if (modePill) modePill.textContent = isNarrow ? "OVERLAY" : "DOCKED";
  };
  updateResponsiveMode();
  window.addEventListener("resize", updateResponsiveMode);

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("security-verification-drawer", {
      panel: "#security-verification-drawer",
      triggers: ["#security-drawer-toggle"],
      hiddenClass: "collapsed",
      activeClassOnTrigger: "active",
      initialFocus: "#btn-close-security-drawer",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: (_panel, opts) => {
        TrustStateStore.drawerOpen = false;
        if (!opts || !opts._fromTrustStore) {
          TrustStateStore.renderDrawer();
        }
      },
    });
  }

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      TrustStateStore.setDrawerOpen(!TrustStateStore.drawerOpen, { trigger: toggleBtn });
      if (TrustStateStore.drawerOpen) {
        TrustStateStore.syncFromServer();
      }
    });
  }
  if (closeBtn) {
    closeBtn.addEventListener("click", () => TrustStateStore.setDrawerOpen(false, { restoreFocus: true }));
  }

  // Collapse cleanly on initial load without stealing focus (Escape handled by DisclosureOverlayController)
  TrustStateStore.setDrawerOpen(false, { restoreFocus: false });
}


export function showPaiModal(options = {}) {
  const modal = document.getElementById("pai-dialog-modal");
  if (!modal) {
    return Promise.resolve(options.mode === "prompt" ? null : false);
  }

  if (typeof _paiModalActiveClose === "function") {
    _paiModalActiveClose(options.mode === "prompt" ? null : false);
  }

  const titleEl = document.getElementById("pai-dialog-title");
  const badgeEl = document.getElementById("pai-dialog-badge");
  const msgEl = document.getElementById("pai-dialog-message");
  const safetyEl = document.getElementById("pai-dialog-safety");
  const codeEl = document.getElementById("pai-dialog-code");
  const inputWrapEl = document.getElementById("pai-dialog-input-wrap");
  const inputEl = document.getElementById("pai-dialog-input");
  const inputToggleEl = document.getElementById("pai-dialog-input-toggle");
  const copyBtn = document.getElementById("pai-dialog-copy");
  const cancelBtn = document.getElementById("pai-dialog-cancel");
  const secondaryBtn = document.getElementById("pai-dialog-secondary");
  const confirmBtn = document.getElementById("pai-dialog-confirm");
  const closeBtn = document.getElementById("pai-dialog-close");

  const mode = options.mode || "confirm";
  const previousFocus = document.activeElement;

  if (titleEl) titleEl.textContent = options.title || "HUGUR Studio";

  if (badgeEl) {
    badgeEl.classList.remove("hidden", "badge-danger", "badge-warn");
    if (options.badge) {
      badgeEl.textContent = options.badge;
      if (options.badgeTone === "danger") badgeEl.classList.add("badge-danger");
      else if (options.badgeTone === "warn") badgeEl.classList.add("badge-warn");
    } else {
      badgeEl.textContent = "";
      badgeEl.classList.add("hidden");
    }
  }

  if (msgEl) {
    if (options.message) {
      msgEl.textContent = options.message;
      msgEl.classList.remove("hidden");
      modal.setAttribute("aria-describedby", "pai-dialog-message");
    } else {
      msgEl.textContent = "";
      msgEl.classList.add("hidden");
      modal.removeAttribute("aria-describedby");
    }
  }

  if (safetyEl) {
    const resolvedSafetyText = String(options.safety || options.safetyNote || "").trim();
    const secBadges = new Set(["toolbroker", "toolfirewall", "mcp", "mcp policy", "security", "hitl", "terminal"]);
    const isSecurityPrompt = !!(
      options.securityScoped ||
      options.badgeTone === "warn" ||
      options.badgeTone === "danger" ||
      (options.badge && secBadges.has(String(options.badge).toLowerCase()))
    );
    const finalSafetyText = resolvedSafetyText || (
      isSecurityPrompt ? "Security-scoped action requires explicit confirmation before execution." : ""
    );
    if (finalSafetyText) {
      safetyEl.textContent = finalSafetyText;
      safetyEl.classList.remove("hidden");
    } else {
      safetyEl.textContent = "";
      safetyEl.classList.add("hidden");
    }
  }

  if (codeEl) {
    if (options.code) {
      codeEl.textContent = options.code;
      codeEl.classList.remove("hidden");
    } else {
      codeEl.textContent = "";
      codeEl.classList.add("hidden");
    }
  }

  if (copyBtn) {
    if (options.code) {
      copyBtn.textContent = "Copy";
      copyBtn.classList.remove("hidden");
    } else {
      copyBtn.classList.add("hidden");
    }
  }

  const isSecretPrompt = mode === "prompt" && (
    Boolean(options.secret) ||
    Boolean(options.maskInput) ||
    options.inputType === "password"
  );

  if (inputWrapEl && inputEl) {
    if (mode === "prompt") {
      inputEl.type = isSecretPrompt ? "password" : (options.inputType || "text");
      inputEl.value = options.defaultValue || "";
      inputEl.placeholder = options.placeholder || "";
      inputEl.classList.toggle("has-secret-toggle", isSecretPrompt);
      if (isSecretPrompt) {
        inputEl.setAttribute("autocomplete", "new-password");
        inputEl.spellcheck = false;
      } else {
        inputEl.setAttribute("autocomplete", "off");
      }
      if (inputToggleEl) {
        inputToggleEl.setAttribute("aria-pressed", "false");
        inputToggleEl.setAttribute("aria-label", "Show secret value");
        inputToggleEl.classList.toggle("hidden", !isSecretPrompt);
      }
      inputWrapEl.classList.remove("hidden");
    } else {
      inputEl.value = "";
      inputEl.type = "text";
      inputEl.classList.remove("has-secret-toggle");
      if (inputToggleEl) {
        inputToggleEl.classList.add("hidden");
        inputToggleEl.setAttribute("aria-pressed", "false");
        inputToggleEl.setAttribute("aria-label", "Show secret value");
      }
      inputWrapEl.classList.add("hidden");
    }
  }

  if (cancelBtn) {
    cancelBtn.textContent = options.cancelText || "Cancel";
    if (mode === "alert") {
      cancelBtn.classList.add("hidden");
    } else {
      cancelBtn.classList.remove("hidden");
    }
  }

  if (secondaryBtn) {
    secondaryBtn.classList.remove("btn-danger-outline", "btn-secondary");
    if (options.secondaryText) {
      secondaryBtn.textContent = options.secondaryText;
      secondaryBtn.classList.add(options.secondaryDanger ? "btn-danger-outline" : "btn-secondary");
      secondaryBtn.classList.remove("hidden");
    } else {
      secondaryBtn.textContent = "";
      secondaryBtn.classList.add("hidden");
    }
  }

  if (confirmBtn) {
    confirmBtn.textContent = options.confirmText || (mode === "alert" ? "OK" : "Confirm");
    confirmBtn.classList.remove("btn-danger-solid");
    if (options.danger) {
      confirmBtn.classList.add("btn-danger-solid");
    }
  }

  const isAlertDialog = Boolean(options.danger || options.badgeTone === "danger" || options.badgeTone === "warn");
  modal.setAttribute("role", isAlertDialog ? "alertdialog" : "dialog");
  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;

    const cleanup = (result) => {
      if (settled) return;
      settled = true;
      _paiModalActiveClose = null;
      if (inputEl) {
        inputEl.value = "";
        inputEl.type = "text";
        inputEl.classList.remove("has-secret-toggle");
      }
      if (inputToggleEl) {
        inputToggleEl.classList.add("hidden");
        inputToggleEl.setAttribute("aria-pressed", "false");
        inputToggleEl.setAttribute("aria-label", "Show secret value");
        inputToggleEl.removeEventListener("click", onInputToggle);
      }
      modal.classList.add("hidden");
      modal.setAttribute("role", "dialog");
      if (secondaryBtn) {
        secondaryBtn.classList.add("hidden");
      }
      modal.removeEventListener("click", onBackdropClick);
      confirmBtn?.removeEventListener("click", onConfirm);
      secondaryBtn?.removeEventListener("click", onSecondary);
      cancelBtn?.removeEventListener("click", onCancel);
      closeBtn?.removeEventListener("click", onCancel);
      copyBtn?.removeEventListener("click", onCopy);
      inputEl?.removeEventListener("keydown", onInputKeyDown);
      if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
        try { previousFocus.focus(); } catch { /* ignore */ }
      } else if (document.body && typeof document.body.focus === "function") {
        try { document.body.focus(); } catch { /* ignore */ }
      }
      resolve(result);
    };

    _paiModalActiveClose = cleanup;

    const onConfirm = () => {
      if (options.confirmResult !== undefined) {
        cleanup(options.confirmResult);
      } else if (mode === "prompt") {
        const promptValue = inputEl ? inputEl.value : "";
        cleanup(promptValue);
      } else {
        cleanup(true);
      }
    };

    const onSecondary = () => {
      cleanup(options.secondaryResult !== undefined ? options.secondaryResult : "secondary");
    };

    const onInputToggle = () => {
      if (!inputEl || !inputToggleEl) return;
      const reveal = inputEl.type === "password";
      inputEl.type = reveal ? "text" : "password";
      inputToggleEl.setAttribute("aria-pressed", reveal ? "true" : "false");
      inputToggleEl.setAttribute("aria-label", reveal ? "Hide secret value" : "Show secret value");
    };

    const onCancel = () => {
      if (options.cancelResult !== undefined) {
        cleanup(options.cancelResult);
      } else {
        cleanup(mode === "prompt" ? null : false);
      }
    };

    const onCopy = async () => {
      if (!options.code || !copyBtn) return;
      try {
        await navigator.clipboard.writeText(options.code);
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
          if (!settled) copyBtn.textContent = "Copy";
        }, 1600);
      } catch {
        copyBtn.textContent = "Copy failed";
      }
    };

    const onBackdropClick = (e) => {
      if (e.target === modal) {
        onCancel();
      }
    };

    const onInputKeyDown = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        onConfirm();
      }
    };

    modal.addEventListener("click", onBackdropClick);
    confirmBtn?.addEventListener("click", onConfirm);
    secondaryBtn?.addEventListener("click", onSecondary);
    cancelBtn?.addEventListener("click", onCancel);
    closeBtn?.addEventListener("click", onCancel);
    copyBtn?.addEventListener("click", onCopy);
    inputEl?.addEventListener("keydown", onInputKeyDown);
    if (isSecretPrompt && inputToggleEl) {
      inputToggleEl.addEventListener("click", onInputToggle);
    }

    setTimeout(() => {
      if (settled) return;
      if (mode === "prompt" && inputEl) {
        inputEl.focus();
        inputEl.select();
      } else if (options.danger) {
        if (cancelBtn && !cancelBtn.classList.contains("hidden") && !cancelBtn.disabled) {
          cancelBtn.focus();
        } else if (closeBtn && !closeBtn.disabled) {
          closeBtn.focus();
        } else if (typeof modal.focus === "function") {
          if (!modal.hasAttribute("tabindex")) modal.setAttribute("tabindex", "-1");
          modal.focus();
        }
      } else if (confirmBtn && !confirmBtn.disabled) {
        confirmBtn.focus();
      }
    }, 10);
  });
}

export function showPaiConfirm(options) {
  return showPaiModal({ ...options, mode: "confirm" });
}

export function showPaiPrompt(options) {
  return showPaiModal({ ...options, mode: "prompt" });
}

export function showPaiAlert(options) {
  return showPaiModal({ ...options, mode: "alert" });
}

export async function deleteProject(folderPath) {
  const ok = await showPaiConfirm({
    title: "Remove Project Workspace",
    badge: "Workspace",
    message: "Are you sure you want to remove this project workspace?",
    safety: "Your files on disk will NOT be deleted.",
    confirmText: "Remove",
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetch(`${API_BASE}/api/projects/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: folderPath }),
    });
    const data = await res.json();
    if (data.success) {
      showToast("Project workspace removed", "info");
      await loadProjects();
    }
  } catch (err) {
    showToast(`Delete error: ${err.message}`, "error");
  }
}

export function updateActiveProjectUI() {
  const headerProjControl = document.getElementById("header-project-control");
  const headerProjSelect = document.getElementById("header-project-select");
  const clearProjBtn = document.getElementById("btn-header-clear-project");

  if (activeProjectPath && activeProjectName) {
    const fullTooltip = `Active Project: ${activeProjectName} (${activeProjectPath})`;
    if (chatProjectBanner) {
      chatProjectBanner.classList.remove("hidden");
    }
    if (chatProjectName) {
      chatProjectName.textContent = activeProjectName;
    }
    if (chatProjectPath) {
      chatProjectPath.textContent = activeProjectPath;
    }
    if (headerProjControl) {
      headerProjControl.title = fullTooltip;
    }
    if (headerProjSelect) {
      headerProjSelect.title = fullTooltip;
    }
    if (clearProjBtn) {
      clearProjBtn.classList.remove("hidden");
      clearProjBtn.title = `Detach ${activeProjectName} (${activeProjectPath})`;
      clearProjBtn.setAttribute("aria-label", `Detach active project ${activeProjectName}`);
    }
    if (teamTargetProjNote) {
      teamTargetProjNote.textContent = `Target: ${activeProjectName} (${activeProjectPath})`;
    }
  } else {
    if (chatProjectBanner) {
      chatProjectBanner.classList.add("hidden");
    }
    if (headerProjControl) {
      headerProjControl.title = "No Active Project (Global)";
    }
    if (headerProjSelect) {
      headerProjSelect.title = "No Active Project (Global)";
    }
    if (clearProjBtn) {
      clearProjBtn.classList.add("hidden");
      clearProjBtn.title = "Detach active project";
      clearProjBtn.setAttribute("aria-label", "Detach active project");
    }
    if (teamTargetProjNote) {
      teamTargetProjNote.textContent = "Target: Active project directory";
    }
  }
  if (typeof window.populateCoworkRunComposerSelectors === "function") {
    window.populateCoworkRunComposerSelectors();
  }
}

export function normalizeWorkspaceRelPath(relPath) {
  return String(relPath || "")
    .trim()
    .replace(/\\/g, "/")
    .replace(/^(\.\/)+/, "")
    .replace(/^\/+/, "");
}

export function findMatchingWorkspaceFile(candidateRelPath) {
  const target = normalizeWorkspaceRelPath(candidateRelPath).toLowerCase();
  if (!target) return "";
  for (const rel of activeProjectFiles) {
    if (normalizeWorkspaceRelPath(rel).toLowerCase() === target) {
      return rel;
    }
  }
  return "";
}

export function hasUnsavedProjectEditorChanges() {
  return Boolean(
    projectEditorState.filePath &&
    (projectEditorState.isDirty || projectEditorState.isNewUnsaved)
  );
}

export function announceProjectEditorState(message, isError = false) {
  const text = String(message || "").trim();
  if (!text) return;
  if (editorStatusLive) {
    editorStatusLive.textContent = text;
  }
  if (text === lastAnnouncedEditorState && !isError) return;
  lastAnnouncedEditorState = text;
  if (typeof window !== "undefined" && window.HugurA11y) {
    if (isError && typeof window.HugurA11y.announceAlert === "function") {
      window.HugurA11y.announceAlert(text);
    } else if (typeof window.HugurA11y.announceStatus === "function") {
      window.HugurA11y.announceStatus(text);
    }
  }
}

export function syncProjectEditorUI() {
  const hasFile = Boolean(projectEditorState.filePath);
  const showUnsaved = Boolean(hasFile && (projectEditorState.isDirty || projectEditorState.isNewUnsaved));
  const matchesActiveProject = Boolean(
    projectEditorState.projectPath &&
    activeProjectPath &&
    pathsMatch(projectEditorState.projectPath, activeProjectPath)
  );

  if (currentOpenFilename) {
    currentOpenFilename.textContent = hasFile ? projectEditorState.filePath : "Select a file to view or edit";
  }

  if (editorDirtyBadge) {
    editorDirtyBadge.classList.toggle("hidden", !showUnsaved);
  }

  if (editorLoadErrorBanner && editorLoadErrorText) {
    if (projectEditorState.loadError) {
      editorLoadErrorText.textContent = projectEditorState.loadError;
      editorLoadErrorBanner.classList.remove("hidden");
    } else {
      editorLoadErrorText.textContent = "";
      editorLoadErrorBanner.classList.add("hidden");
    }
  }

  if (codeEditorTextarea) {
    const shouldBeReadOnly = !hasFile || projectEditorState.isLoading || Boolean(projectEditorState.loadError);
    if (shouldBeReadOnly) {
      codeEditorTextarea.setAttribute("readonly", "true");
    } else {
      codeEditorTextarea.removeAttribute("readonly");
    }
  }

  if (btnSaveFile) {
    const canSave = Boolean(
      hasFile &&
      matchesActiveProject &&
      !projectEditorState.isLoading &&
      !projectEditorState.isSaving &&
      !projectEditorState.loadError &&
      (projectEditorState.isDirty || projectEditorState.isNewUnsaved)
    );
    btnSaveFile.disabled = !canSave;
    btnSaveFile.setAttribute("aria-busy", projectEditorState.isSaving ? "true" : "false");
  }

  if (btnSaveFileLabel) {
    btnSaveFileLabel.textContent = projectEditorState.isSaving ? "Saving..." : "Save Changes";
  }

  document.querySelectorAll(".file-item").forEach((el) => {
    const isCurrent = Boolean(
      hasFile &&
      matchesActiveProject &&
      ((el.dataset && el.dataset.relPath === projectEditorState.filePath) || el.title === projectEditorState.filePath)
    );
    el.classList.toggle("active", isCurrent);
    el.classList.toggle("is-dirty", isCurrent && showUnsaved);
    el.setAttribute("aria-current", isCurrent ? "true" : "false");
    const existingDot = el.querySelector(".file-item-dirty-dot");
    if (isCurrent && showUnsaved) {
      if (!existingDot) {
        const dot = document.createElement("span");
        dot.className = "file-item-dirty-dot";
        dot.setAttribute("aria-hidden", "true");
        el.appendChild(dot);
      }
    } else if (existingDot) {
      existingDot.remove();
    }
  });
}

export function resetProjectEditorState() {
  projectEditorLoadSeq += 1;
  projectEditorState.projectPath = "";
  projectEditorState.filePath = "";
  projectEditorState.savedContent = "";
  projectEditorState.isDirty = false;
  projectEditorState.isNewUnsaved = false;
  projectEditorState.isLoading = false;
  projectEditorState.isSaving = false;
  projectEditorState.loadError = "";
  lastAnnouncedEditorState = "";

  if (codeEditorTextarea) {
    codeEditorTextarea.value = "";
    codeEditorTextarea.placeholder = "File content will appear here when opened...";
  }
  syncProjectEditorUI();
}

export async function saveCurrentProjectFile() {
  if (projectEditorState.isSaving || projectEditorState.isLoading) {
    return false;
  }
  const targetProjectPath = projectEditorState.projectPath;
  const targetFilePath = projectEditorState.filePath;
  if (!targetProjectPath || !targetFilePath || projectEditorState.loadError) {
    return false;
  }
  if (!activeProjectPath || !pathsMatch(targetProjectPath, activeProjectPath)) {
    const msg = "Save blocked: the open file does not belong to the active project workspace.";
    showToast(msg, "error", "Workspace Mismatch");
    announceProjectEditorState(msg, true);
    return false;
  }
  if (!projectEditorState.isDirty && !projectEditorState.isNewUnsaved) {
    return true;
  }

  const contentToSave = codeEditorTextarea ? codeEditorTextarea.value : "";
  projectEditorState.isSaving = true;
  syncProjectEditorUI();
  announceProjectEditorState(`Saving ${targetFilePath}...`);

  try {
    const res = await fetch(`${API_BASE}/api/projects/file/save`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: targetProjectPath,
        file: targetFilePath,
        content: contentToSave,
      }),
    });
    const data = await res.json();
    const stillSameFile =
      pathsMatch(projectEditorState.projectPath, targetProjectPath) &&
      projectEditorState.filePath === targetFilePath;

    if (res.ok && data && data.success === true) {
      if (stillSameFile) {
        projectEditorState.savedContent = contentToSave;
        projectEditorState.isNewUnsaved = false;
        projectEditorState.isDirty = Boolean(
          codeEditorTextarea && codeEditorTextarea.value !== projectEditorState.savedContent
        );
      }
      showToast(`Saved file "${targetFilePath}" successfully!`, "success", "File Saved");
      announceProjectEditorState(`Saved ${targetFilePath}.`);
      loadProjectFiles(targetProjectPath);
      return true;
    }

    const errMsg = (data && data.error) || `Failed to save file (HTTP ${res.status})`;
    showToast(errMsg, "error");
    announceProjectEditorState(errMsg, true);
    return false;
  } catch (err) {
    const errMsg = `Save error: ${err.message}`;
    showToast(errMsg, "error");
    announceProjectEditorState(errMsg, true);
    return false;
  } finally {
    projectEditorState.isSaving = false;
    syncProjectEditorUI();
  }
}

export async function confirmProjectEditorTransition(actionDescription) {
  if (projectEditorState.isSaving) {
    showToast("Please wait for the current file save to finish.", "warning");
    return false;
  }
  if (!hasUnsavedProjectEditorChanges()) {
    return true;
  }
  const projectLabel = activeProjectName || projectEditorState.projectPath || "this workspace";
  const choice = await showPaiModal({
    title: "Unsaved Changes",
    badge: "Editor",
    message: `${projectEditorState.filePath} has unsaved edits in ${projectLabel}. Save your changes before ${actionDescription}?`,
    cancelText: "Cancel",
    cancelResult: "cancel",
    secondaryText: "Discard Changes",
    secondaryDanger: true,
    secondaryResult: "discard",
    confirmText: "Save & Continue",
    confirmResult: "save",
  });
  if (choice === "discard") {
    return true;
  }
  if (choice === "save") {
    return await saveCurrentProjectFile();
  }
  return false;
}

export async function ensureActiveProjectFilesLoaded(folderPath) {
  if (!folderPath) return;
  if (pathsMatch(activeProjectFilesPath, folderPath) && activeProjectFiles.length > 0) {
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/projects/files?path=${encodeURIComponent(folderPath)}`);
    const data = await res.json();
    if (res.ok && data && data.success && Array.isArray(data.files) && pathsMatch(folderPath, activeProjectPath)) {
      activeProjectFiles = data.files
        .map((f) => (typeof f === "string" ? f : (f.relative_path || f.name || "")))
        .filter(Boolean);
      activeProjectFilesPath = folderPath;
    }
  } catch { /* ignore */ }
}

export async function openDeliverableProjectFile(projPath, filePath) {
  const targetProject = projPath || activeProjectPath;
  switchTab("projects");
  if (!filePath) return false;
  if (targetProject && !pathsMatch(targetProject, activeProjectPath)) {
    const activated = await activateProject(targetProject);
    if (!activated) return false;
    return await openProjectFile(targetProject, filePath, null, { skipUnsavedGuard: true });
  }
  return await openProjectFile(targetProject, filePath);
}

export async function loadProjectFiles(folderPath) {
  if (!folderPath || !fileTreeContainer) return;
  const fallbackError = "Could not load project files. Check that the folder exists and try again.";
  const renderLoadError = (rawMessage) => {
    const cleanMessage = typeof rawMessage === "string" ? rawMessage.trim() : "";
    const message = cleanMessage || fallbackError;
    fileTreeContainer.innerHTML = `
      <div class="file-tree-empty file-tree-error" role="alert">
        <p class="error-text">${escapeHtml(message)}</p>
        <button type="button" class="btn btn-secondary btn-sm" data-action="retry-load-files">Retry</button>
      </div>
    `;
    const retryBtn = fileTreeContainer.querySelector("[data-action='retry-load-files']");
    if (retryBtn) {
      retryBtn.addEventListener("click", () => {
        loadProjectFiles(folderPath);
      });
    }
  };

  fileTreeContainer.innerHTML = `<div class="file-tree-empty text-muted">Loading project files...</div>`;
  try {
    const res = await fetch(`${API_BASE}/api/projects/files?path=${encodeURIComponent(folderPath)}`);
    const data = await res.json();
    if (data && data.success) {
      if (pathsMatch(folderPath, activeProjectPath)) {
        activeProjectFiles = (data.files || [])
          .map((f) => (typeof f === "string" ? f : (f.relative_path || f.name || "")))
          .filter(Boolean);
        activeProjectFilesPath = folderPath;
      }
      renderFileTree(data.files, folderPath);
    } else {
      renderLoadError(data && data.error);
    }
  } catch (err) {
    renderLoadError(err && err.message);
  }
}

export function renderFileTree(files, basePath) {
  if (!files || files.length === 0) {
    fileTreeContainer.innerHTML = `
      <div class="file-tree-empty text-muted">
        <p class="mb-2">No code or text files found in project.</p>
        <button type="button" class="btn btn-secondary btn-sm" data-action="create-first-file">Create First File</button>
      </div>
    `;
    return;
  }

  fileTreeContainer.innerHTML = "";
  const fragment = document.createDocumentFragment();
  const isDirtyOpen = typeof hasUnsavedProjectEditorChanges === "function" ? hasUnsavedProjectEditorChanges() : false;
  const openEditorFile = typeof projectEditorState !== "undefined" ? projectEditorState.filePath : (typeof globalThis.currentOpenFile !== "undefined" ? globalThis.currentOpenFile : (typeof window !== "undefined" && typeof window.currentOpenFile !== "undefined" ? window.currentOpenFile : ""));
  const openEditorProj = typeof projectEditorState !== "undefined" ? projectEditorState.projectPath : "";

  files.forEach((f) => {
    const relPath = typeof f === "string" ? f : (f.relative_path || f.name);
    const displayName = typeof f === "string" ? f : (f.relative_path || f.name);
    const projectMatches =
      !openEditorProj ||
      (typeof pathsMatch === "function" ? pathsMatch(basePath, openEditorProj) : basePath === openEditorProj);
    const isCurrent = Boolean(openEditorFile && projectMatches && relPath === openEditorFile);
    const item = document.createElement("button");
    item.type = "button";
    item.className = `file-item ${isCurrent ? "active" : ""}${isCurrent && isDirtyOpen ? " is-dirty" : ""}`;
    item.title = relPath;
    item.dataset.relPath = relPath;
    item.setAttribute("aria-current", isCurrent ? "true" : "false");
    item.innerHTML = `${SVG_ICONS.file} <span class="font-mono-target">${escapeHtml(displayName)}</span>`;
    if (isCurrent && isDirtyOpen) {
      const dot = document.createElement("span");
      dot.className = "file-item-dirty-dot";
      dot.setAttribute("aria-hidden", "true");
      item.appendChild(dot);
    }
    item.addEventListener("click", () => openProjectFile(basePath, relPath, item));
    fragment.appendChild(item);
  });

  fileTreeContainer.appendChild(fragment);
}

export async function openProjectFile(basePath, filename, itemElem, options = {}) {
  if (!basePath || !filename) return false;
  const relFile = typeof filename === "string" ? filename : (filename.relative_path || filename.name);
  if (!relFile) return false;

  const editorState = typeof projectEditorState !== "undefined" ? projectEditorState : null;
  const samePath = (a, b) => (typeof pathsMatch === "function" ? pathsMatch(a, b) : a === b);
  const isSameOpenFile = Boolean(
    editorState &&
    samePath(basePath, editorState.projectPath) &&
    relFile === editorState.filePath
  );

  if (isSameOpenFile && !editorState.loadError && !options.forceReload) {
    return true;
  }

  if (
    !options.skipUnsavedGuard &&
    (!isSameOpenFile || options.forceReload) &&
    typeof confirmProjectEditorTransition === "function"
  ) {
    const canProceed = await confirmProjectEditorTransition(`opening ${relFile}`);
    if (!canProceed) return false;
  }

  const loadSeq = typeof projectEditorLoadSeq === "number" ? ++projectEditorLoadSeq : 0;
  if (editorState) {
    editorState.projectPath = basePath;
    editorState.filePath = relFile;
    editorState.savedContent = "";
    editorState.isDirty = false;
    editorState.isNewUnsaved = false;
    editorState.isLoading = true;
    editorState.isSaving = false;
    editorState.loadError = "";
  } else if (typeof globalThis.currentOpenFile !== "undefined") {
    globalThis.currentOpenFile = relFile;
  } else if (typeof window !== "undefined" && typeof window.currentOpenFile !== "undefined") {
    window.currentOpenFile = relFile;
  }

  if (codeEditorTextarea) {
    codeEditorTextarea.value = "";
    codeEditorTextarea.placeholder = "Loading file content...";
  }
  if (typeof syncProjectEditorUI === "function") {
    syncProjectEditorUI();
  } else {
    let targetElem = itemElem || null;
    document.querySelectorAll(".file-item").forEach((el) => {
      el.classList.remove("active");
      el.setAttribute("aria-current", "false");
      if (!targetElem && ((el.dataset && el.dataset.relPath === relFile) || el.title === relFile)) {
        targetElem = el;
      }
    });
    if (targetElem) {
      targetElem.classList.add("active");
      targetElem.setAttribute("aria-current", "true");
    }
    if (currentOpenFilename) currentOpenFilename.textContent = relFile;
    if (codeEditorTextarea) codeEditorTextarea.setAttribute("readonly", "true");
    if (btnSaveFile) btnSaveFile.setAttribute("disabled", "true");
  }

  try {
    const res = await fetch(`${API_BASE}/api/projects/file/content?path=${encodeURIComponent(basePath)}&file=${encodeURIComponent(relFile)}`);
    const data = await res.json();
    if (typeof projectEditorLoadSeq === "number" && loadSeq !== projectEditorLoadSeq) return false;

    if ((res.ok === undefined || res.ok) && data && data.success) {
      const content = data.content !== undefined ? data.content : "";
      if (editorState) {
        editorState.savedContent = content;
        editorState.isLoading = false;
        editorState.isDirty = false;
        editorState.isNewUnsaved = false;
        editorState.loadError = "";
      }
      if (codeEditorTextarea) {
        codeEditorTextarea.value = content;
        codeEditorTextarea.placeholder = "File content will appear here when opened...";
      }
      if (typeof syncProjectEditorUI === "function") {
        syncProjectEditorUI();
      } else {
        if (codeEditorTextarea) codeEditorTextarea.removeAttribute("readonly");
      }
      if (typeof announceProjectEditorState === "function") {
        announceProjectEditorState(`Opened ${relFile}.`);
      }
      return true;
    }

    const errMsg = (data && data.error) || `Unable to display file content (HTTP ${res.status})`;
    if (editorState) {
      editorState.isLoading = false;
      editorState.savedContent = "";
      editorState.isDirty = false;
      editorState.isNewUnsaved = false;
      editorState.loadError = errMsg;
    }
    if (codeEditorTextarea) {
      codeEditorTextarea.value = "";
      codeEditorTextarea.placeholder = "File could not be loaded.";
    }
    if (typeof syncProjectEditorUI === "function") {
      syncProjectEditorUI();
    }
    showToast(errMsg, "warning", "File Notice");
    if (typeof announceProjectEditorState === "function") {
      announceProjectEditorState(`Failed to load ${relFile}: ${errMsg}`, true);
    }
    return false;
  } catch (err) {
    if (typeof projectEditorLoadSeq === "number" && loadSeq !== projectEditorLoadSeq) return false;
    const errMsg = `Connection error: ${err.message}`;
    if (editorState) {
      editorState.isLoading = false;
      editorState.savedContent = "";
      editorState.isDirty = false;
      editorState.isNewUnsaved = false;
      editorState.loadError = errMsg;
    }
    if (codeEditorTextarea) {
      codeEditorTextarea.value = "";
      codeEditorTextarea.placeholder = "File could not be loaded.";
    }
    if (typeof syncProjectEditorUI === "function") {
      syncProjectEditorUI();
    }
    showToast(`Failed to load file: ${err.message}`, "error");
    if (typeof announceProjectEditorState === "function") {
      announceProjectEditorState(`Failed to load ${relFile}: ${errMsg}`, true);
    }
    return false;
  }
}

// 4. AI Team System (FIPA-ACL Multi-Agent SDLC)
export function setupTeam() {
  deliverablesTabController = AriaTabController.createTablist({
    container: ".deliverables-tab-bar",
    tabSelector: ".deliv-tab-btn",
    idPrefix: "deliv-tab",
    label: "Sprint deliverables",
    getKey: (btn) => btn.getAttribute("data-tab"),
    sharedPanel: teamDeliverableView,
    onSelect: (tab) => renderDeliverableTab(tab),
  });

  btnCopyDeliverable.addEventListener("click", () => {
    const activeTab = document.querySelector(".deliverables-tab-bar .deliv-tab-btn.active")?.getAttribute("data-tab") || "code";
    let text = "";
    if (activeTab === "plan") text = currentDeliverables.plan;
    else if (activeTab === "specialist") text = currentDeliverables.specialist;
    else if (activeTab === "qa") text = currentDeliverables.qa;
    else if (activeTab === "explore") text = (currentDeliverables.explorer_findings || "") + "\n\n" + (currentDeliverables.citations || []).join("\n");
    else if (activeTab === "debug") text = JSON.stringify(currentDeliverables.debug_report || {}, null, 2);
    else if (activeTab === "code") {
      text = Object.entries(currentDeliverables.code || {})
        .map(([fname, c]) => `=== File: ${fname} ===\n${c}\n`)
        .join("\n\n");
    }
    if (text) {
      navigator.clipboard.writeText(text);
      showToast("Copied deliverables to clipboard!", "success");
    }
  });

  const btnQuickScout = document.getElementById("btn-team-quick-scout");
  if (btnQuickScout) {
    btnQuickScout.addEventListener("click", async () => {
      const q = teamTaskInput.value.trim() || "project codebase structure";
      await startAsyncOfficeAction(`${API_BASE}/api/team/explore`, {
        query: q,
        project_dir: activeProjectPath || "",
        async_mode: true,
      }, {
        triggerBtn: btnQuickScout,
        startLabel: `Scouting codebase symbols for "${q}"...`,
        doneTitle: "Codebase Scout Complete",
        deliverableTab: "explore",
      });
    });
  }

  const btnQuickDebug = document.getElementById("btn-team-quick-debug");
  if (btnQuickDebug) {
    btnQuickDebug.addEventListener("click", async () => {
      const bug = teamTaskInput.value.trim() || "Diagnose runtime defect or gameplay/UI bug in codebase";
      await startAsyncOfficeAction(`${API_BASE}/api/team/debug`, {
        bug: bug,
        project_dir: activeProjectPath || "",
        async_mode: true,
      }, {
        triggerBtn: btnQuickDebug,
        startLabel: `Triaging defect in Virtual Software Office: "${bug}"...`,
        doneTitle: "Defect Triage & Repair Done",
        deliverableTab: "debug",
      });
    });
  }

  const openWebPreviewFromUi = async (btnEl) => {
    const srvUrl = (_lastOfficeState && _lastOfficeState.preview_url) || "";
    if (!srvUrl && !activeProjectPath) {
      const picked = await browseAndActivateProjectFolder();
      if (!picked || !activeProjectPath) {
        showToast("Select or activate a web project folder first to preview in browser.", "info", "Web Preview");
        return;
      }
    }
    if (btnEl) btnEl.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/desktop/open_preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: srvUrl, project_dir: activeProjectPath || "", open_browser: true, inspect: true }),
      });
      const d = await res.json();
      if (d.success && d.url) {
        let browserOpened = Boolean(d.opened);
        if (!browserOpened) {
          try {
            const win = window.open(d.url, "_blank", "noopener,noreferrer");
            if (win) browserOpened = true;
          } catch { /* ignore */ }
        }
        const entryNote = d.entry_file && d.entry_file !== "index.html" ? ` [${d.entry_file}]` : "";
        const titleNote = d.preview && d.preview.ok ? ` (${d.preview.title || "HTTP " + d.preview.status_code})` : "";
        const msg = browserOpened
          ? `Preview opened at ${d.url}${entryNote}${titleNote}`
          : `Preview server ready at ${d.url}${entryNote}${titleNote} (open URL in browser if it did not auto-focus)`;
        showToast(msg, browserOpened ? "success" : "info", "Browser Preview");
      } else {
        showToast(d.error || "Could not launch web preview.", "warning", "Browser Preview");
      }
    } catch (err) {
      showToast(`Preview failed: ${err.message}`, "error");
    } finally {
      if (btnEl) btnEl.disabled = false;
    }
  };
  document.getElementById("btn-office-preview-web")?.addEventListener("click", (e) => openWebPreviewFromUi(e.currentTarget));
  document.getElementById("btn-deliv-preview-web")?.addEventListener("click", (e) => openWebPreviewFromUi(e.currentTarget));

  // Unified Run Composer mode & collapsible Advanced Options
  let coworkRunMode = "team";
  const modeButtons = document.querySelectorAll("#cowork-run-mode-group [data-run-mode]");
  const advancedToggle = document.getElementById("cowork-advanced-toggle");
  const advancedPanel = document.getElementById("cowork-advanced-panel");
  const supervisorTeamOpt = document.getElementById("cowork-supervisor-team-opt");
  const btnRunTeamLabel = document.getElementById("btn-run-team-label");

  window.setCoworkRunMode = function setCoworkRunMode(mode) {
    const valid = ["team", "solo", "supervisor"].includes(mode) ? mode : "team";
    coworkRunMode = valid;
    modeButtons.forEach((btn) => {
      const isActive = btn.getAttribute("data-run-mode") === valid;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-pressed", String(isActive));
    });
    if (supervisorTeamOpt) {
      supervisorTeamOpt.classList.toggle("hidden", valid !== "supervisor");
    }
    if (btnRunTeamLabel) {
      btnRunTeamLabel.textContent = "Start Run";
    }
  };

  modeButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      window.setCoworkRunMode(btn.getAttribute("data-run-mode"));
    });
  });

  if (advancedToggle && advancedPanel) {
    advancedToggle.addEventListener("click", () => {
      const willOpen = advancedPanel.classList.contains("hidden");
      advancedPanel.classList.toggle("hidden", !willOpen);
      advancedToggle.setAttribute("aria-expanded", String(willOpen));
      if (willOpen && typeof window.populateCoworkRunComposerSelectors === "function") {
        window.populateCoworkRunComposerSelectors();
      }
    });
  }

  teamSprintForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const task = teamTaskInput?.value?.trim() || "";
    if (!task) return;

    const rbSelect = document.getElementById("team-runbook-select");
    const runbook = rbSelect ? rbSelect.value : "auto";
    const modelSel = document.getElementById("cowork-run-model");
    const taskModel = modelSel ? modelSel.value : "";
    const folderSel = document.getElementById("cowork-run-folder");
    const targetFolder = (folderSel && folderSel.value) || activeProjectPath || "";
    const checklistRaw = document.getElementById("cowork-run-checklist")?.value || "";
    const checklist = checklistRaw.split("\n").map((s) => s.trim()).filter(Boolean);

    if (coworkRunMode === "team") {
      await startAsyncTeamSprint({
        task,
        project_dir: targetFolder,
        runbook,
        model: taskModel,
        cowork_task_id: "",
      });
      return;
    }

    if (coworkRunMode === "solo") {
      const title = task.length > 72 ? `${task.slice(0, 69)}...` : task;
      if (btnRunTeam) btnRunTeam.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/cowork/tasks/create`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title,
            goal: task,
            folder: targetFolder,
            mode: "solo",
            runbook,
            model: taskModel,
            auto_run: true,
            checklist,
          }),
        });
        const data = await res.json();
        if (data.success) {
          const taskId = data.task?.task_id || "1";
          showToast(`Dispatched solo task #${taskId}: '${title}'`, "success", "Solo Task Dispatched");
          _soloTaskDispatchErrors.delete(String(taskId));
          loadCoworkData();
          _trackedSoloCoworkTasks.set(taskId, { title });
          triggerSoloTaskAutoRun(taskId, title);
        } else {
          showToast(`Failed to dispatch solo task: ${data.error || "Unknown error"}`, "error", "Dispatch Error");
        }
      } catch (err) {
        showToast(`Failed to dispatch solo task: ${err.message || err}`, "error", "Dispatch Error");
      } finally {
        if (btnRunTeam) btnRunTeam.disabled = false;
      }
      return;
    }

    if (coworkRunMode === "supervisor") {
      await runContinuousSupervisor({
        task,
        project_path: targetFolder,
        use_team: toggleAgTeamMode ? toggleAgTeamMode.checked : true,
      });
    }
  });

  const btnCancelOffice = document.getElementById("btn-office-cancel-run");
  if (btnCancelOffice) {
    btnCancelOffice.addEventListener("click", async () => {
      const targetRunId = _activeOfficeRunId;
      btnCancelOffice.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/team/cancel`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ run_id: targetRunId }),
        });
        const data = await res.json().catch(() => ({}));
        stopOfficePolling();
        (typeof __set__activeOfficeRunId === "function" ? __set__activeOfficeRunId("") : (globalThis._activeOfficeRunId = ("")));
        if (btnRunTeam) btnRunTeam.disabled = false;
        if (data && data.roles) {
          renderVirtualOfficeStage(data);
        } else if (_lastOfficeState) {
          _lastOfficeState.status = "CANCELLED";
          _lastOfficeState.error = "Sprint stopped by user.";
          renderVirtualOfficeStage(_lastOfficeState);
        }
        showToast("Team sprint stopped cleanly.", "info", "Sprint Cancelled");
      } catch (err) {
        showToast(`Failed to stop sprint: ${err.message}`, "error");
      } finally {
        btnCancelOffice.disabled = false;
      }
    });
  }

  const autoFollowEl = document.getElementById("office-auto-follow");
  if (autoFollowEl) {
    autoFollowEl.addEventListener("change", () => {
      (typeof __set__officeAutoFollow === "function" ? __set__officeAutoFollow(Boolean(autoFollowEl.checked)) : (globalThis._officeAutoFollow = (Boolean(autoFollowEl.checked))));
      if (_lastOfficeState) {
        if (_officeAutoFollow && _lastOfficeState.active_role) {
          (typeof __set__selectedOfficeRole === "function" ? __set__selectedOfficeRole(_lastOfficeState.active_role) : (globalThis._selectedOfficeRole = (_lastOfficeState.active_role)));
        }
        renderVirtualOfficeStage(_lastOfficeState);
      }
    });
  }

  window.addEventListener("resize", () => {
    if (_lastOfficeState) {
      requestAnimationFrame(() => renderOfficeWires(_lastOfficeState.current_handoff || null));
    }
  });

  bindOfficeControlPlaneEvents();
}


export async function fetchOfficeControlPlane() {
  const q = activeProjectPath ? `?project_dir=${encodeURIComponent(activeProjectPath)}` : "";
  const res = await fetchBridgeJson(`/api/team/office_control${q}`, { timeoutMs: 8000 });
  if (res.ok && res.data && res.data.success !== false) {
    BridgeConnectionStore.clearFailedPanel("office-control");
    const data = res.data;
    (typeof __set__lastOfficeControlSnapshot === "function" ? __set__lastOfficeControlSnapshot(data) : (globalThis._lastOfficeControlSnapshot = (data)));
    if (data.org_chart) {
      syncOfficeRosterSelectors(data.org_chart);
    }
    renderOfficeControlPanes(data);
    return data;
  }

  const errDetail =
    (res.data && typeof res.data.error === "string" && res.data.error.trim()) ||
    res.message ||
    "The local HUGUR bridge is unreachable.";
  _lastRenderedTicketsSig = "__error__";
  _lastRenderedRoutinesSig = "__error__";
  _lastRenderedParaSig = "__error__";
  renderPanelErrorState(document.getElementById("office-ticket-board"), {
    message: formatPanelErrorMessage("the ticket queue", errDetail),
    panelKey: "office-control",
    onRetry: fetchOfficeControlPlane,
  });
  renderPanelErrorState(document.getElementById("office-routines-list"), {
    message: formatPanelErrorMessage("scheduled routines", errDetail),
    panelKey: "office-control",
    onRetry: fetchOfficeControlPlane,
  });
  renderPanelErrorState(document.getElementById("office-para-list"), {
    message: formatPanelErrorMessage("team memory", errDetail),
    panelKey: "office-control",
    onRetry: fetchOfficeControlPlane,
  });
  return null;
}

let _lastRenderedTicketsSig = "";
let _lastRenderedRoutinesSig = "";
let _lastRenderedParaSig = "";
let _officeControlPanesBound = false;

export function ensureOfficeControlPaneListeners() {
  if (_officeControlPanesBound) return;
  _officeControlPanesBound = true;
  const boardEl = document.getElementById("office-ticket-board");
  if (boardEl) {
    boardEl.addEventListener("click", async (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-run-ticket]") : null;
      if (!btn) return;
      const tid = btn.getAttribute("data-run-ticket") || "";
      const title = btn.getAttribute("data-ticket-title") || tid;
      if (teamTaskInput) teamTaskInput.value = title;
      await startAsyncTeamSprint({
        task: title || tid,
        project_dir: activeProjectPath || "",
        runbook: "auto",
        model: "",
        cowork_task_id: "",
      });
    });
  }
  const routinesEl = document.getElementById("office-routines-list");
  if (routinesEl) {
    routinesEl.addEventListener("click", async (ev) => {
      const toggleBtn = ev.target && ev.target.closest ? ev.target.closest("[data-toggle-routine]") : null;
      if (toggleBtn) {
        const rid = toggleBtn.getAttribute("data-toggle-routine");
        const result = await runBridgeAction("/api/team/routine", {
          body: { action: "toggle", routine_id: rid },
          button: toggleBtn,
          busyLabel: "Updating...",
          errorTitle: "Routine Update Failed",
          errorMessage: "Could not update the routine status.",
        });
        if (result.ok) {
          await fetchOfficeControlPlane();
        }
        return;
      }
      const checkBtn = ev.target && ev.target.closest ? ev.target.closest("[data-check-routine]") : null;
      if (checkBtn) {
        const rid = checkBtn.getAttribute("data-check-routine");
        const result = await runBridgeAction("/api/team/routine", {
          body: { action: "trigger_check", routine_id: rid, project_dir: activeProjectPath || "" },
          button: checkBtn,
          busyLabel: "Checking...",
          errorTitle: "Routine Check Failed",
          errorMessage: "Could not check routine readiness.",
        });
        if (result.ok) {
          const rdata = result.data || {};
          showToast(rdata.reason || (rdata.allowed ? "Routine due — ready to execute." : "Routine skipped (idle workspace)."), "info", "Routine Gate");
          await fetchOfficeControlPlane();
        }
      }
    });
  }
}

export function _focusAdjacentOfficeControl(container, preferredIdx, selector, fallbackIds) {
  if (container && typeof container.querySelectorAll === "function") {
    const controls = Array.from(container.querySelectorAll(selector)).filter((el) => !el.disabled);
    if (controls.length > 0) {
      const idx = Math.max(0, Math.min(Number(preferredIdx) || 0, controls.length - 1));
      if (typeof controls[idx].focus === "function") {
        controls[idx].focus();
        return controls[idx];
      }
    }
  }
  if (Array.isArray(fallbackIds)) {
    for (let i = 0; i < fallbackIds.length; i += 1) {
      const fb = document.getElementById(fallbackIds[i]);
      if (fb && !fb.disabled && typeof fb.focus === "function") {
        fb.focus();
        return fb;
      }
    }
  }
  return null;
}

export function buildOfficeTicketRowHtml(tk) {
  const st = String(tk.status || "todo");
  const blockers = Array.isArray(tk.blocked_by) && tk.blocked_by.length > 0
    ? `<span class="office-skill-chip" data-ticket-field="blockers">blocked by: ${escapeHtml(tk.blocked_by.join(", "))}</span>`
    : "";
  const ownerName = tk.checked_out_by || tk.checkout_owner || "";
  const ownerTag = ownerName
    ? `<span class="office-skill-chip" data-ticket-field="owner">lock: ${escapeHtml(ownerName)}</span>`
    : `<span class="text-xs text-muted" data-ticket-field="owner">${escapeHtml(tk.assignee_role || "")}</span>`;
  const runBtn = st !== "done"
    ? `<button type="button" class="btn btn-secondary btn-xs" data-run-ticket="${escapeHtml(tk.ticket_id)}" data-ticket-title="${escapeHtml(tk.title || "")}">Run</button>`
    : "";
  return `
    <div class="office-ticket-row" data-ticket-id="${escapeHtml(tk.ticket_id)}">
      <div class="office-ticket-main">
        <span class="office-ticket-id">${escapeHtml(tk.ticket_id)}</span>
        <span class="office-ticket-status ${escapeHtml(st)}">${escapeHtml(st)}</span>
        <span class="truncate" data-ticket-field="title" title="${escapeHtml(tk.title || "")}">${escapeHtml(tk.title || "")}</span>
        ${ownerTag}
        ${blockers}
      </div>
      <div class="flex-center-gap" data-ticket-field="actions">${runBtn}</div>
    </div>
  `;
}

export function patchOfficeTicketRow(rowEl, tk) {
  const tid = String(tk.ticket_id || "");
  const st = String(tk.status || "todo");
  const title = String(tk.title || "");
  const ownerName = tk.checked_out_by || tk.checkout_owner || "";
  const blockersList = Array.isArray(tk.blocked_by) && tk.blocked_by.length > 0 ? tk.blocked_by : [];
  let removedFocusedRunBtn = false;

  if (rowEl.getAttribute("data-ticket-id") !== tid) {
    rowEl.setAttribute("data-ticket-id", tid);
  }
  const mainEl = rowEl.querySelector(".office-ticket-main");
  if (mainEl) {
    const idEl = mainEl.querySelector(".office-ticket-id");
    if (idEl && idEl.textContent !== tid) idEl.textContent = tid;

    const statusEl = mainEl.querySelector(".office-ticket-status");
    if (statusEl) {
      const nextStatusCls = `office-ticket-status ${st}`;
      if (statusEl.className !== nextStatusCls) statusEl.className = nextStatusCls;
      if (statusEl.textContent !== st) statusEl.textContent = st;
    }

    const titleEl = mainEl.querySelector('[data-ticket-field="title"]') || mainEl.querySelector(".truncate");
    if (titleEl) {
      if (titleEl.textContent !== title) titleEl.textContent = title;
      if (titleEl.title !== title) titleEl.title = title;
    }

    let ownerEl = mainEl.querySelector('[data-ticket-field="owner"]');
    if (!ownerEl) {
      ownerEl = document.createElement("span");
      ownerEl.setAttribute("data-ticket-field", "owner");
      mainEl.appendChild(ownerEl);
    }
    const nextOwnerCls = ownerName ? "office-skill-chip" : "text-xs text-muted";
    const nextOwnerTxt = ownerName ? `lock: ${ownerName}` : String(tk.assignee_role || "");
    if (ownerEl.className !== nextOwnerCls) ownerEl.className = nextOwnerCls;
    if (ownerEl.textContent !== nextOwnerTxt) ownerEl.textContent = nextOwnerTxt;

    let blockersEl = mainEl.querySelector('[data-ticket-field="blockers"]');
    if (blockersList.length > 0) {
      const nextBlockersTxt = `blocked by: ${blockersList.join(", ")}`;
      if (!blockersEl) {
        blockersEl = document.createElement("span");
        blockersEl.className = "office-skill-chip";
        blockersEl.setAttribute("data-ticket-field", "blockers");
        mainEl.appendChild(blockersEl);
      }
      if (blockersEl.textContent !== nextBlockersTxt) blockersEl.textContent = nextBlockersTxt;
    } else if (blockersEl) {
      blockersEl.remove();
    }
  }

  const actionsEl = rowEl.querySelector('[data-ticket-field="actions"]') || rowEl.querySelector(".flex-center-gap");
  if (actionsEl) {
    let runBtn = actionsEl.querySelector("[data-run-ticket]");
    if (st !== "done") {
      if (!runBtn) {
        runBtn = document.createElement("button");
        runBtn.type = "button";
        runBtn.className = "btn btn-secondary btn-xs";
        runBtn.textContent = "Run";
        actionsEl.appendChild(runBtn);
      }
      if (runBtn.getAttribute("data-run-ticket") !== tid) runBtn.setAttribute("data-run-ticket", tid);
      if (runBtn.getAttribute("data-ticket-title") !== title) runBtn.setAttribute("data-ticket-title", title);
    } else if (runBtn) {
      if (typeof document !== "undefined" && document.activeElement === runBtn) {
        removedFocusedRunBtn = true;
      }
      runBtn.remove();
    }
  }

  return { removedFocusedRunBtn };
}

export function buildOfficeRoutineRowHtml(rt) {
  const rid = String(rt.id || "");
  const st = String(rt.status || "active");
  const gateTag = (rt.activity_gated || rt.require_workspace_activity)
    ? `<span class="office-skill-chip" data-routine-field="gate">activity-gated</span>`
    : "";
  return `
    <div class="office-ticket-row" data-routine-id="${escapeHtml(rid)}">
      <div class="office-ticket-main">
        <span class="office-ticket-id">${escapeHtml(rid)}</span>
        <span class="office-ticket-status ${st === "active" ? "done" : "blocked"}">${escapeHtml(st)}</span>
        <span data-routine-field="title">${escapeHtml(rt.title || "")}</span>
        <span class="text-xs text-muted" data-routine-field="meta">${escapeHtml(rt.assignee_role || "")} · ${escapeHtml(rt.cadence || "daily")}</span>
        ${gateTag}
      </div>
      <div class="flex-center-gap">
        <button type="button" class="btn btn-secondary btn-xs" data-check-routine="${escapeHtml(rid)}">Check</button>
        <button type="button" class="btn btn-secondary btn-xs" data-toggle-routine="${escapeHtml(rid)}">${st === "active" ? "Pause" : "Activate"}</button>
      </div>
    </div>
  `;
}

export function patchOfficeRoutineRow(rowEl, rt) {
  const rid = String(rt.id || "");
  const st = String(rt.status || "active");
  const title = String(rt.title || "");
  const metaText = `${rt.assignee_role || ""} · ${rt.cadence || "daily"}`;
  const isGated = Boolean(rt.activity_gated || rt.require_workspace_activity);

  if (rowEl.getAttribute("data-routine-id") !== rid) {
    rowEl.setAttribute("data-routine-id", rid);
  }
  const mainEl = rowEl.querySelector(".office-ticket-main");
  if (mainEl) {
    const idEl = mainEl.querySelector(".office-ticket-id");
    if (idEl && idEl.textContent !== rid) idEl.textContent = rid;

    const statusEl = mainEl.querySelector(".office-ticket-status");
    if (statusEl) {
      const nextStatusCls = `office-ticket-status ${st === "active" ? "done" : "blocked"}`;
      if (statusEl.className !== nextStatusCls) statusEl.className = nextStatusCls;
      if (statusEl.textContent !== st) statusEl.textContent = st;
    }

    const titleEl = mainEl.querySelector('[data-routine-field="title"]');
    if (titleEl && titleEl.textContent !== title) titleEl.textContent = title;

    const metaEl = mainEl.querySelector('[data-routine-field="meta"]');
    if (metaEl && metaEl.textContent !== metaText) metaEl.textContent = metaText;

    let gateEl = mainEl.querySelector('[data-routine-field="gate"]');
    if (isGated) {
      if (!gateEl) {
        gateEl = document.createElement("span");
        gateEl.className = "office-skill-chip";
        gateEl.setAttribute("data-routine-field", "gate");
        gateEl.textContent = "activity-gated";
        mainEl.appendChild(gateEl);
      }
    } else if (gateEl) {
      gateEl.remove();
    }
  }

  const checkBtn = rowEl.querySelector("[data-check-routine]");
  if (checkBtn && checkBtn.getAttribute("data-check-routine") !== rid) {
    checkBtn.setAttribute("data-check-routine", rid);
  }
  const toggleBtn = rowEl.querySelector("[data-toggle-routine]");
  if (toggleBtn) {
    if (toggleBtn.getAttribute("data-toggle-routine") !== rid) {
      toggleBtn.setAttribute("data-toggle-routine", rid);
    }
    const nextToggleLabel = st === "active" ? "Pause" : "Activate";
    if (toggleBtn.textContent !== nextToggleLabel) {
      toggleBtn.textContent = nextToggleLabel;
    }
  }
}

export function renderOfficeControlPanes(data) {
  ensureOfficeControlPaneListeners();
  const ctrl = data || _lastOfficeControlSnapshot || {};
  const ticketsSnap = (ctrl.tickets && Array.isArray(ctrl.tickets.tickets)) ? ctrl.tickets : ((_lastOfficeState && _lastOfficeState.tickets) || {});
  const tickets = Array.isArray(ticketsSnap.tickets) ? ticketsSnap.tickets : [];
  const countEl = document.getElementById("office-ticket-count");
  if (countEl && countEl.textContent !== String(tickets.length)) {
    countEl.textContent = String(tickets.length);
  }

  const boardEl = document.getElementById("office-ticket-board");
  if (boardEl) {
    const ticketsSig = tickets.map((tk) => [
      tk.ticket_id || "",
      tk.status || "todo",
      tk.title || "",
      tk.checked_out_by || tk.checkout_owner || "",
      tk.assignee_role || "",
      Array.isArray(tk.blocked_by) ? tk.blocked_by.join(",") : "",
    ].join("|")).join("\n");
    if (ticketsSig !== _lastRenderedTicketsSig || boardEl.childElementCount === 0) {
      _lastRenderedTicketsSig = ticketsSig;
      const focusedTicketCtrl = (typeof document !== "undefined" && document.activeElement && boardEl.contains(document.activeElement))
        ? document.activeElement
        : null;
      const focusedTicketRow = focusedTicketCtrl && focusedTicketCtrl.closest ? focusedTicketCtrl.closest("[data-ticket-id]") : null;
      const focusedTicketIdx = focusedTicketRow ? Array.from(boardEl.children).indexOf(focusedTicketRow) : 0;

      if (tickets.length === 0) {
        boardEl.innerHTML = `<div class="text-xs text-muted">Start a sprint or add a ticket above to track ownership and blockers.</div>`;
        if (focusedTicketCtrl) {
          _focusAdjacentOfficeControl(boardEl, 0, "[data-run-ticket]", ["btn-add-ticket", "office-ctrl-tab-tickets"]);
        }
      } else {
        const existingById = new Map();
        Array.from(boardEl.children).forEach((child) => {
          const tid = child.getAttribute && child.getAttribute("data-ticket-id");
          if (tid) existingById.set(tid, child);
          else child.remove();
        });
        const seenIds = new Set();
        let lostFocusedRunBtn = false;
        tickets.forEach((tk, idx) => {
          const tid = String(tk.ticket_id || idx);
          seenIds.add(tid);
          const rowSig = [
            tid,
            tk.status || "todo",
            tk.title || "",
            tk.checked_out_by || tk.checkout_owner || "",
            tk.assignee_role || "",
            Array.isArray(tk.blocked_by) ? tk.blocked_by.join(",") : "",
          ].join("|");
          let rowEl = existingById.get(tid);
          if (!rowEl) {
            const tmp = document.createElement("div");
            tmp.innerHTML = buildOfficeTicketRowHtml(tk).trim();
            rowEl = tmp.firstElementChild;
            if (rowEl) {
              rowEl.dataset.ticketSig = rowSig;
              boardEl.appendChild(rowEl);
            }
          } else if (rowEl.dataset.ticketSig !== rowSig) {
            const patchRes = patchOfficeTicketRow(rowEl, tk);
            if (patchRes.removedFocusedRunBtn) lostFocusedRunBtn = true;
            rowEl.dataset.ticketSig = rowSig;
          }
          if (rowEl && boardEl.children[idx] !== rowEl) {
            boardEl.insertBefore(rowEl, boardEl.children[idx] || null);
          }
        });
        existingById.forEach((el, tid) => {
          if (!seenIds.has(tid)) el.remove();
        });
        if (focusedTicketCtrl) {
          if (lostFocusedRunBtn || !focusedTicketCtrl.isConnected || focusedTicketCtrl.disabled) {
            _focusAdjacentOfficeControl(boardEl, focusedTicketIdx, "[data-run-ticket]", ["btn-add-ticket", "office-ctrl-tab-tickets"]);
          } else if (document.activeElement !== focusedTicketCtrl && typeof focusedTicketCtrl.focus === "function") {
            focusedTicketCtrl.focus();
          }
        }
      }
    }
  }

  const routinesEl = document.getElementById("office-routines-list");
  const routines = Array.isArray(ctrl.routines) ? ctrl.routines : (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.routines) || [];
  if (routinesEl && Array.isArray(routines)) {
    const routinesSig = routines.map((rt) => [
      rt.id || "",
      rt.status || "active",
      rt.title || "",
      rt.assignee_role || "",
      rt.cadence || "daily",
      (rt.activity_gated || rt.require_workspace_activity) ? "1" : "0",
    ].join("|")).join("\n");
    if (routinesSig !== _lastRenderedRoutinesSig || routinesEl.childElementCount === 0) {
      _lastRenderedRoutinesSig = routinesSig;
      const focusedRoutineCtrl = (typeof document !== "undefined" && document.activeElement && routinesEl.contains(document.activeElement))
        ? document.activeElement
        : null;
      const focusedRoutineRow = focusedRoutineCtrl && focusedRoutineCtrl.closest ? focusedRoutineCtrl.closest("[data-routine-id]") : null;
      const focusedRoutineIdx = focusedRoutineRow ? Array.from(routinesEl.children).indexOf(focusedRoutineRow) : 0;

      if (routines.length === 0) {
        routinesEl.innerHTML = `<div class="text-xs text-muted">No scheduled routines yet. Routines gate automatically on workspace activity.</div>`;
        if (focusedRoutineCtrl) {
          _focusAdjacentOfficeControl(routinesEl, 0, "[data-toggle-routine], [data-check-routine]", ["btn-add-routine", "office-ctrl-tab-routines"]);
        }
      } else {
        const existingById = new Map();
        Array.from(routinesEl.children).forEach((child) => {
          const rid = child.getAttribute && child.getAttribute("data-routine-id");
          if (rid) existingById.set(rid, child);
          else child.remove();
        });
        const seenIds = new Set();
        routines.forEach((rt, idx) => {
          const rid = String(rt.id || idx);
          seenIds.add(rid);
          const rowSig = [
            rid,
            rt.status || "active",
            rt.title || "",
            rt.assignee_role || "",
            rt.cadence || "daily",
            (rt.activity_gated || rt.require_workspace_activity) ? "1" : "0",
          ].join("|");
          let rowEl = existingById.get(rid);
          if (!rowEl) {
            const tmp = document.createElement("div");
            tmp.innerHTML = buildOfficeRoutineRowHtml(rt).trim();
            rowEl = tmp.firstElementChild;
            if (rowEl) {
              rowEl.dataset.routineSig = rowSig;
              routinesEl.appendChild(rowEl);
            }
          } else if (rowEl.dataset.routineSig !== rowSig) {
            patchOfficeRoutineRow(rowEl, rt);
            rowEl.dataset.routineSig = rowSig;
          }
          if (rowEl && routinesEl.children[idx] !== rowEl) {
            routinesEl.insertBefore(rowEl, routinesEl.children[idx] || null);
          }
        });
        existingById.forEach((el, rid) => {
          if (!seenIds.has(rid)) el.remove();
        });
        if (focusedRoutineCtrl) {
          if (!focusedRoutineCtrl.isConnected || focusedRoutineCtrl.disabled) {
            _focusAdjacentOfficeControl(routinesEl, focusedRoutineIdx, "[data-toggle-routine], [data-check-routine]", ["btn-add-routine", "office-ctrl-tab-routines"]);
          } else if (document.activeElement !== focusedRoutineCtrl && typeof focusedRoutineCtrl.focus === "function") {
            focusedRoutineCtrl.focus();
          }
        }
      }
    }
  }

  const paraEl = document.getElementById("office-para-list");
  const para = ctrl.para_memory || ctrl.para || (_lastOfficeControlSnapshot && (_lastOfficeControlSnapshot.para_memory || _lastOfficeControlSnapshot.para)) || null;
  if (paraEl && para) {
    let paraSig;
    try { paraSig = JSON.stringify(para); } catch { paraSig = String(Date.now()); }
    if (paraSig !== _lastRenderedParaSig || paraEl.childElementCount === 0) {
      _lastRenderedParaSig = paraSig;
      const rows = [];
      if (para.layers) {
        ["projects", "areas", "resources", "daily"].forEach((layer) => {
          (para.layers[layer] || []).forEach((it) => {
            rows.push(`
              <div class="office-ticket-row">
                <div class="office-ticket-main">
                  <span class="office-ticket-status">${escapeHtml(layer)}</span>
                  <span class="office-ticket-id">${escapeHtml(it.name || "")}</span>
                  <span class="truncate text-xs text-muted">${escapeHtml((it.preview || "").replace(/\s+/g, " "))}</span>
                </div>
              </div>
            `);
          });
        });
      } else {
        ["projects", "areas", "resources", "archives"].forEach((layer) => {
          (para[layer] || []).forEach((it) => {
            rows.push(`
              <div class="office-ticket-row">
                <div class="office-ticket-main">
                  <span class="office-ticket-status">${escapeHtml(layer)}</span>
                  <span class="office-ticket-id">${escapeHtml(it.slug || "")}</span>
                  <span class="truncate text-xs text-muted">${escapeHtml((it.summary || "").replace(/\s+/g, " "))}</span>
                </div>
              </div>
            `);
          });
        });
        (para.daily || []).forEach((it) => {
          rows.push(`
            <div class="office-ticket-row">
              <div class="office-ticket-main">
                <span class="office-ticket-status">daily</span>
                <span class="office-ticket-id">${escapeHtml(it.date || "")}</span>
                <span class="truncate text-xs text-muted">${escapeHtml((it.excerpt || "").replace(/\s+/g, " "))}</span>
              </div>
            </div>
          `);
        });
      }
      paraEl.innerHTML = rows.length > 0 ? rows.join("") : `<div class="text-xs text-muted">Team Memory stores durable project facts across sessions in local app data.</div>`;
    }
  }
}

let _liveOfficeOrgChart = {};
let _selectedHireCatalogAgent = null;
let _lastOfficeRosterKeySig = "";

export const OFFICE_VALID_SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,47}$/;
export const OFFICE_ASSIGNEE_BASE_ORDER = [
  "senior_developer",
  "specialist_developer",
  "planner",
  "explorer",
  "qa_engineer",
  "debugger",
  "project_manager",
];
export const OFFICE_REPORTS_TO_BASE_ORDER = [
  "project_manager",
  "planner",
  "senior_developer",
  "specialist_developer",
  "explorer",
  "qa_engineer",
  "debugger",
];

export function normalizeOfficeRoleSlug(rawSlug, fallbackTitle = "") {
  const candidates = [rawSlug, fallbackTitle];
  for (const cand of candidates) {
    let s = String(cand || "")
      .trim()
      .toLowerCase()
      .replace(/^@+/, "")
      .replace(/[^a-z0-9_-]+/g, "_")
      .replace(/^[^a-z0-9]+/, "")
      .replace(/[_-]+$/, "")
      .slice(0, 48)
      .replace(/[_-]+$/, "");
    if (!s || s === "all" || s === "coordinator") {
      if (s === "all" || s === "coordinator") {
        s = `specialist_${s}`.slice(0, 48);
      } else {
        continue;
      }
    }
    if (s.length < 2) {
      s = `${s}_agent`;
    }
    if (OFFICE_VALID_SLUG_RE.test(s) && s !== "all" && s !== "coordinator") {
      return s;
    }
  }
  return "specialist";
}

export function normalizeOfficeDesiredSkills(skillsInput) {
  const rawList = Array.isArray(skillsInput)
    ? skillsInput
    : String(skillsInput || "").split(",");
  const seen = new Set();
  const out = [];
  for (const item of rawList) {
    const cleaned = String(item || "").trim().replace(/[^a-zA-Z0-9_\-/:.]/g, "");
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
    if (out.length >= 12) break;
  }
  return out;
}

export function buildCatalogHirePayload(ag, reportsTo = "project_manager") {
  const slug = normalizeOfficeRoleSlug(ag?.short_alias || ag?.id || "", ag?.name || "");
  const title = String(ag?.name || ag?.short_alias || ag?.id || slug).trim().slice(0, 80);
  const charter = String(ag?.description || ag?.vibe || `Specialist agent owning ${title}.`).trim().slice(0, 600);
  const desired_skills = normalizeOfficeDesiredSkills(ag?.tags || []);
  return {
    action: "hire",
    role: slug,
    title,
    charter,
    reports_to: reportsTo || "project_manager",
    desired_skills,
  };
}

export function isCatalogAgentStaffed(ag) {
  if (!ag || !_liveOfficeOrgChart) return false;
  const slug = normalizeOfficeRoleSlug(ag.short_alias || ag.id || "", ag.name || "");
  if (Object.prototype.hasOwnProperty.call(_liveOfficeOrgChart, slug)) return true;
  const altUnderscore = slug.replace(/-/g, "_");
  if (Object.prototype.hasOwnProperty.call(_liveOfficeOrgChart, altUnderscore)) return true;
  const rawId = String(ag.id || "").trim().toLowerCase();
  if (rawId && Object.prototype.hasOwnProperty.call(_liveOfficeOrgChart, rawId)) return true;
  return false;
}

export function _formatOfficeRoleOptionLabel(roleId, entry) {
  if (OFFICE_ROLE_UI[roleId] && (!entry || !entry.custom)) {
    return OFFICE_ROLE_UI[roleId].shortTitle;
  }
  const title = entry && entry.title ? String(entry.title).trim() : "";
  return title || String(roleId || "").replace(/[_-]+/g, " ");
}

export function _syncSelectOptionsPreservingSelection(selectEl, options, fallbackVal) {
  if (!selectEl || !Array.isArray(options) || options.length === 0) return;
  const currentOpts = Array.from(selectEl.options);
  const sameOptions =
    currentOpts.length === options.length &&
    currentOpts.every((opt, idx) => opt.value === options[idx].value && opt.textContent === options[idx].label);
  if (sameOptions) return;

  const prevVal = selectEl.value;
  const validValues = new Set(options.map((o) => o.value));
  selectEl.innerHTML = "";
  options.forEach((o) => {
    const opt = document.createElement("option");
    opt.value = o.value;
    opt.textContent = o.label;
    selectEl.appendChild(opt);
  });
  if (prevVal && validValues.has(prevVal)) {
    selectEl.value = prevVal;
  } else if (fallbackVal && validValues.has(fallbackVal)) {
    selectEl.value = fallbackVal;
  } else if (options.length > 0) {
    selectEl.value = options[0].value;
  }
}

export function updateTeamRosterHeadingCount(count) {
  const headingEl = document.getElementById("team-roster-heading");
  const n = Number(count || 0);
  if (headingEl && n > 0) {
    headingEl.textContent = `Collaborative AI Engineering Roster (${n} ${n === 1 ? "Role" : "Roles"})`;
  }
}

export function syncOfficeRosterSelectors(rosterSource) {
  if (!rosterSource) return;
  const normalizedMap = {};
  if (Array.isArray(rosterSource)) {
    rosterSource.forEach((item) => {
      if (!item || !item.role) return;
      const rid = String(item.role).trim();
      if (!rid) return;
      normalizedMap[rid] = item;
    });
  } else if (typeof rosterSource === "object") {
    Object.entries(rosterSource).forEach(([rid, entry]) => {
      const key = String((entry && entry.role) || rid || "").trim();
      if (!key) return;
      normalizedMap[key] = entry && typeof entry === "object" ? { role: key, ...entry } : { role: key };
    });
  }
  const roleKeys = Object.keys(normalizedMap);
  if (roleKeys.length === 0) return;

  _liveOfficeOrgChart = normalizedMap;

  const buildOrderedOptions = (baseOrder, labelPrefix = "") => {
    const ordered = [];
    const seen = new Set();
    baseOrder.forEach((rid) => {
      if (Object.prototype.hasOwnProperty.call(normalizedMap, rid)) {
        seen.add(rid);
        ordered.push({
          value: rid,
          label: `${labelPrefix}${_formatOfficeRoleOptionLabel(rid, normalizedMap[rid])}`,
        });
      }
    });
    const extras = roleKeys
      .filter((rid) => !seen.has(rid))
      .sort((a, b) =>
        _formatOfficeRoleOptionLabel(a, normalizedMap[a]).localeCompare(
          _formatOfficeRoleOptionLabel(b, normalizedMap[b])
        )
      );
    extras.forEach((rid) => {
      ordered.push({
        value: rid,
        label: `${labelPrefix}${_formatOfficeRoleOptionLabel(rid, normalizedMap[rid])}`,
      });
    });
    return ordered;
  };

  const assigneeOptions = buildOrderedOptions(OFFICE_ASSIGNEE_BASE_ORDER);
  const reportsToOptions = buildOrderedOptions(OFFICE_REPORTS_TO_BASE_ORDER, "Reports to: ");

  _syncSelectOptionsPreservingSelection(
    document.getElementById("ticket-new-assignee"),
    assigneeOptions,
    "senior_developer"
  );
  _syncSelectOptionsPreservingSelection(
    document.getElementById("routine-new-role"),
    assigneeOptions,
    "qa_engineer"
  );
  _syncSelectOptionsPreservingSelection(
    document.getElementById("hire-reports-to"),
    reportsToOptions,
    "project_manager"
  );

  updateTeamRosterHeadingCount(roleKeys.length);

  const nextKeySig = roleKeys.slice().sort().join("|");
  if (nextKeySig !== _lastOfficeRosterKeySig) {
    _lastOfficeRosterKeySig = nextKeySig;
    renderHireCatalogResults();
    if (agencyCatalogLoaded && document.getElementById("agency-catalog-grid")) {
      const gridEl = document.getElementById("agency-catalog-grid");
      if (typeof isSkillsViewActive === "function" && !isSkillsViewActive() && (!gridEl || gridEl.children.length === 0)) {
        (typeof __set__agencyDirectoryRendered === "function" ? __set__agencyDirectoryRendered(false) : (globalThis._agencyDirectoryRendered = (false)));
      } else {
        renderAgencyDirectory();
        (typeof __set__agencyDirectoryRendered === "function" ? __set__agencyDirectoryRendered(true) : (globalThis._agencyDirectoryRendered = (true)));
      }
    }
  }
}

export const HIRE_CATALOG_PAGE_SIZE = 60;
let _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
let _lastHireCatalogFilterSig = "";

export function updateHireCatalogSearchPlaceholder() {
  const searchEl = document.getElementById("hire-catalog-search");
  if (!searchEl || agencyCatalog.length <= 0) return;
  searchEl.placeholder = `Search ${agencyCatalog.length} catalog roles (e.g. security, frontend, @ai-generated-code-auditor)...`;
}

export function renderHireCatalogDivisionOptions() {
  updateHireCatalogSearchPlaceholder();
  const divSelect = document.getElementById("hire-catalog-division");
  if (!divSelect) return;
  const currentVal = divSelect.value || "all";
  divSelect.innerHTML = `<option value="all">All Divisions (${agencyCatalog.length})</option>`;
  agencyDivisions.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.division;
    opt.textContent = `${d.division.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())} (${d.count})`;
    divSelect.appendChild(opt);
  });
  const hasPrev = Array.from(divSelect.options).some((o) => o.value === currentVal);
  divSelect.value = hasPrev ? currentVal : "all";
}

export function getHireCatalogAgentKey(ag) {
  if (!ag) return "";
  return String(ag.id || ag.short_alias || "");
}

export function setOfficeHireDrawerOpen(open, options = {}) {
  const hireDrawer = document.getElementById("office-hire-drawer");
  const triggerBtn = document.getElementById("btn-office-hire-agent");
  if (!hireDrawer) return;
  const isOpen = Boolean(open);
  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("office-hire-drawer");
  if (managedByDisclosure) {
    if (isOpen) {
      DisclosureOverlayController.open("office-hire-drawer", {
        trigger: options.trigger || triggerBtn,
        focus: options.focusSearch !== false,
      });
    } else {
      DisclosureOverlayController.close("office-hire-drawer", {
        restoreFocus: options.restoreFocus !== false,
      });
    }
    return;
  }
  hireDrawer.classList.toggle("hidden", !isOpen);
  hireDrawer.setAttribute("aria-hidden", isOpen ? "false" : "true");
  try { hireDrawer.inert = !isOpen; } catch { /* ignore */ }
  if (isOpen) {
    hireDrawer.removeAttribute("inert");
  } else {
    hireDrawer.setAttribute("inert", "");
  }
  if (triggerBtn) {
    triggerBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
  }
  if (isOpen) {
    _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
    loadAgencyCatalog().then(() => {
      renderHireCatalogDivisionOptions();
      renderHireCatalogResults();
    });
    renderHireCatalogDivisionOptions();
    renderHireCatalogResults();
    if (options.focusSearch !== false) {
      document.getElementById("hire-catalog-search")?.focus();
    }
  } else if (options.restoreFocus !== false && triggerBtn && triggerBtn.isConnected) {
    triggerBtn.focus();
  }
}

export function clearHireCatalogSelection(clearInputs = false) {
  const activeEl = document.activeElement;
  const clearBtn = document.getElementById("btn-clear-hire-catalog");
  const listEl = document.getElementById("hire-catalog-results");
  const shouldFocusSearch = Boolean(
    activeEl && (activeEl === clearBtn || (listEl && listEl.contains(activeEl)))
  );

  _selectedHireCatalogAgent = null;
  const metaEl = document.getElementById("hire-catalog-meta");
  if (metaEl) metaEl.textContent = "Pick a catalog role or enter a custom specialist below";
  if (clearBtn) clearBtn.classList.add("hidden");
  if (clearInputs) {
    const titleEl = document.getElementById("hire-role-title");
    const charterEl = document.getElementById("hire-charter");
    const skillsEl = document.getElementById("hire-skills");
    if (titleEl) titleEl.value = "";
    if (charterEl) charterEl.value = "";
    if (skillsEl) skillsEl.value = "";
  }
  renderHireCatalogResults();
  if (shouldFocusSearch) {
    const searchEl = document.getElementById("hire-catalog-search");
    if (searchEl && !searchEl.closest(".hidden")) {
      searchEl.focus();
    }
  }
}

export function selectHireCatalogAgent(ag) {
  if (!ag) return;
  const listEl = document.getElementById("hire-catalog-results");
  const prevItems = listEl ? Array.from(listEl.querySelectorAll(".office-hire-catalog-item")) : [];
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadFocusInList = Boolean(listEl && activeEl && listEl.contains(activeEl));
  const prevIndex = hadFocusInList ? prevItems.indexOf(activeEl) : -1;

  _selectedHireCatalogAgent = ag;
  const payload = buildCatalogHirePayload(ag, document.getElementById("hire-reports-to")?.value || "project_manager");
  const titleEl = document.getElementById("hire-role-title");
  const charterEl = document.getElementById("hire-charter");
  const skillsEl = document.getElementById("hire-skills");
  if (titleEl) titleEl.value = payload.title;
  if (charterEl) charterEl.value = payload.charter;
  if (skillsEl) skillsEl.value = payload.desired_skills.join(", ");

  const handle = ag.short_alias || ag.id || payload.role;
  const metaEl = document.getElementById("hire-catalog-meta");
  const clearBtn = document.getElementById("btn-clear-hire-catalog");
  if (metaEl) metaEl.textContent = `Selected @${handle} (fields editable)`;
  if (clearBtn) clearBtn.classList.remove("hidden");
  renderHireCatalogResults();

  if (hadFocusInList && typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.recoverFocus({
      container: listEl,
      preferred: () => listEl?.querySelector(".office-hire-catalog-item.selected"),
      itemSelector: ".office-hire-catalog-item",
      previousIndex: prevIndex >= 0 ? prevIndex : 0,
      fallbacks: ["#hire-role-title", "#hire-catalog-search", "#btn-office-hire-agent"],
      force: true,
    });
  }
}

export function renderHireCatalogResults(options = {}) {
  const listEl = document.getElementById("hire-catalog-results");
  const emptyEl = document.getElementById("hire-catalog-empty");
  const footerEl = document.getElementById("hire-catalog-footer");
  const loadMoreBtn = document.getElementById("btn-hire-catalog-load-more");
  const metaEl = document.getElementById("hire-catalog-meta");
  if (!listEl) return;

  updateHireCatalogSearchPlaceholder();

  const activeEl = document.activeElement;
  const hadFocusInList = Boolean(activeEl && listEl.contains(activeEl));
  const focusedKey = hadFocusInList ? activeEl.getAttribute("data-agent-key") || "" : "";

  if (!agencyCatalogLoaded && agencyCatalog.length === 0) {
    listEl.innerHTML = "";
    listEl.classList.add("hidden");
    if (footerEl) footerEl.classList.add("hidden");
    if (emptyEl) {
      emptyEl.textContent = "Loading specialist catalog...";
      emptyEl.classList.remove("hidden");
    }
    return;
  }

  const searchEl = document.getElementById("hire-catalog-search");
  const divEl = document.getElementById("hire-catalog-division");
  const q = searchEl ? searchEl.value : "";
  const div = divEl ? divEl.value : "all";
  const filterSig = `${div}\0${q}`;
  if (options.resetPagination || filterSig !== _lastHireCatalogFilterSig) {
    _lastHireCatalogFilterSig = filterSig;
    _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
  }
  const { items: matches, total } = getFilteredAgencyAgentsWithTotal(q, div, _hireCatalogVisibleLimit);

  if (metaEl) {
    const countSummary = `Showing ${matches.length} of ${total} role${total === 1 ? "" : "s"}`;
    if (_selectedHireCatalogAgent) {
      const selHandle = _selectedHireCatalogAgent.short_alias || _selectedHireCatalogAgent.id || "";
      metaEl.textContent = `Selected @${selHandle} (fields editable) · ${countSummary}`;
    } else {
      metaEl.textContent = countSummary;
    }
  }

  if (matches.length === 0) {
    listEl.innerHTML = "";
    listEl.classList.add("hidden");
    if (footerEl) footerEl.classList.add("hidden");
    const emptyMsg = "No matching catalog roles. You can still enter a custom specialist below.";
    if (emptyEl) {
      emptyEl.textContent = emptyMsg;
      emptyEl.classList.remove("hidden");
    }
    if (options.announce) {
      window.HugurA11y?.announceStatus?.(`0 matching catalog roles. ${emptyMsg}`);
    }
    return;
  }

  if (emptyEl) emptyEl.classList.add("hidden");
  listEl.classList.remove("hidden");

  const selectedId = getHireCatalogAgentKey(_selectedHireCatalogAgent);
  const matchKeys = matches.map((ag) => getHireCatalogAgentKey(ag));
  let tabTargetKey = "";
  if (hadFocusInList && focusedKey && matchKeys.includes(focusedKey)) {
    tabTargetKey = focusedKey;
  } else if (selectedId && matchKeys.includes(selectedId)) {
    tabTargetKey = selectedId;
  } else if (matchKeys.length > 0) {
    tabTargetKey = matchKeys[0];
  }

  listEl.innerHTML = "";
  let focusRestoreBtn = null;
  let firstNewOptionBtn = null;
  const previousCount = Number.isInteger(options.previousCount) ? options.previousCount : -1;
  matches.forEach((ag, idx) => {
    const key = matchKeys[idx];
    const handle = ag.short_alias || ag.id;
    const isSelected = Boolean(selectedId && (ag.id === selectedId || ag.short_alias === selectedId));
    const isTabTarget = key ? key === tabTargetKey : idx === 0;
    const staffed = isCatalogAgentStaffed(ag);
    const item = document.createElement("button");
    item.type = "button";
    item.className = `office-hire-catalog-item${isSelected ? " selected" : ""}`;
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", isSelected ? "true" : "false");
    item.setAttribute("data-agent-key", key);
    item.tabIndex = isTabTarget ? 0 : -1;
    item.innerHTML = `
      <div class="office-hire-catalog-item-head">
        <span class="office-hire-catalog-item-name">${escapeHtml(ag.name || handle)}</span>
        ${staffed ? `<span class="office-staffed-badge">Staffed</span>` : ""}
      </div>
      <div class="office-hire-catalog-item-meta">@${escapeHtml(handle)} &bull; ${escapeHtml(ag.division || "")}</div>
      <div class="office-hire-catalog-item-desc">${escapeHtml(ag.description || ag.vibe || "")}</div>
    `;
    item.addEventListener("click", () => selectHireCatalogAgent(ag));
    listEl.appendChild(item);
    if (hadFocusInList && isTabTarget) {
      focusRestoreBtn = item;
    }
    if (options.fromLoadMore && previousCount >= 0 && idx === previousCount) {
      firstNewOptionBtn = item;
    }
  });

  const remaining = Math.max(0, total - matches.length);
  if (footerEl && loadMoreBtn) {
    if (remaining > 0) {
      const nextBatch = Math.min(HIRE_CATALOG_PAGE_SIZE, remaining);
      loadMoreBtn.textContent = `Load ${nextBatch} more role${nextBatch === 1 ? "" : "s"} (${remaining} remaining)`;
      footerEl.classList.remove("hidden");
    } else {
      footerEl.classList.add("hidden");
    }
  }

  if (focusRestoreBtn && !listEl.closest(".hidden")) {
    focusRestoreBtn.focus({ preventScroll: true });
  } else if (options.fromLoadMore && remaining === 0 && firstNewOptionBtn && !listEl.closest(".hidden")) {
    Array.from(listEl.querySelectorAll('[role="option"]')).forEach((opt) => {
      opt.tabIndex = opt === firstNewOptionBtn ? 0 : -1;
    });
    firstNewOptionBtn.focus({ preventScroll: true });
  }

  if (options.announce) {
    const countLabel = `Showing ${matches.length} of ${total} catalog role${total === 1 ? "" : "s"}`;
    window.HugurA11y?.announceStatus?.(countLabel);
  }
}

export function bindOfficeControlPlaneEvents() {
  AriaTabController.createTablist({
    container: "#office-ctrl-tabs",
    tabSelector: "[data-ctrl-tab]",
    idPrefix: "office-ctrl-tab",
    label: "Office control plane views",
    getKey: (btn) => btn.getAttribute("data-ctrl-tab"),
    getPanel: (key) => document.getElementById(`office-ctrl-pane-${key}`),
    onSelect: (target) => {
      if (target === "routines" || target === "para") fetchOfficeControlPlane();
    },
  });
  document.getElementById("btn-refresh-office-ctrl")?.addEventListener("click", () => fetchOfficeControlPlane());

  const hireDrawer = document.getElementById("office-hire-drawer");
  const hireToggleBtn = document.getElementById("btn-office-hire-agent");
  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("office-hire-drawer", {
      panel: "#office-hire-drawer",
      triggers: ["#btn-office-hire-agent"],
      hiddenClass: "hidden",
      initialFocus: "#hire-catalog-search",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onOpen: () => {
        _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
        loadAgencyCatalog().then(() => {
          renderHireCatalogDivisionOptions();
          renderHireCatalogResults();
        });
        renderHireCatalogDivisionOptions();
        renderHireCatalogResults();
      },
    });
  }
  hireToggleBtn?.addEventListener("click", () => {
    if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("office-hire-drawer")) {
      DisclosureOverlayController.toggle("office-hire-drawer", { trigger: hireToggleBtn });
      return;
    }
    const isOpening = hireDrawer ? hireDrawer.classList.contains("hidden") : false;
    setOfficeHireDrawerOpen(isOpening, { restoreFocus: !isOpening });
  });
  document.getElementById("btn-cancel-hire-agent")?.addEventListener("click", () => {
    setOfficeHireDrawerOpen(false, { restoreFocus: true });
  });
  hireDrawer?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) {
      const hasOpenModal = typeof hasOpenModalForDrawerEscape === "function"
        ? hasOpenModalForDrawerEscape()
        : Boolean(document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'));
      if (hasOpenModal) return;
      e.preventDefault();
      e.stopPropagation();
      setOfficeHireDrawerOpen(false, { restoreFocus: true });
    }
  });
  document.getElementById("hire-catalog-results")?.addEventListener("keydown", (e) => {
    const navKeys = ["ArrowDown", "ArrowUp", "Home", "End"];
    if (!navKeys.includes(e.key)) return;
    const listEl = e.currentTarget;
    const options = Array.from(listEl.querySelectorAll('[role="option"]'));
    if (options.length === 0) return;
    const currentIdx = options.indexOf(document.activeElement);
    let nextIdx = currentIdx;
    if (e.key === "ArrowDown") {
      nextIdx = currentIdx < 0 ? 0 : (currentIdx + 1) % options.length;
    } else if (e.key === "ArrowUp") {
      nextIdx = currentIdx < 0 ? options.length - 1 : (currentIdx - 1 + options.length) % options.length;
    } else if (e.key === "Home") {
      nextIdx = 0;
    } else if (e.key === "End") {
      nextIdx = options.length - 1;
    }
    e.preventDefault();
    options.forEach((opt, idx) => {
      opt.tabIndex = idx === nextIdx ? 0 : -1;
    });
    options[nextIdx].focus();
  });
  document.getElementById("hire-catalog-search")?.addEventListener("input", () => {
    renderHireCatalogResults({ announce: true, resetPagination: true });
  });
  document.getElementById("hire-catalog-division")?.addEventListener("change", () => {
    renderHireCatalogResults({ announce: true, resetPagination: true });
  });
  document.getElementById("btn-hire-catalog-load-more")?.addEventListener("click", () => {
    const listEl = document.getElementById("hire-catalog-results");
    const prevCount = listEl ? listEl.querySelectorAll('[role="option"]').length : 0;
    _hireCatalogVisibleLimit += HIRE_CATALOG_PAGE_SIZE;
    renderHireCatalogResults({ announce: true, fromLoadMore: true, previousCount: prevCount });
  });
  document.getElementById("btn-clear-hire-catalog")?.addEventListener("click", () => {
    clearHireCatalogSelection(true);
  });
  document.getElementById("hire-role-title")?.addEventListener("input", (e) => {
    if (_selectedHireCatalogAgent) {
      const expected = String(_selectedHireCatalogAgent.name || _selectedHireCatalogAgent.short_alias || "").trim();
      if (String(e.target.value || "").trim() !== expected) {
        clearHireCatalogSelection(false);
      }
    }
  });
  document.getElementById("btn-confirm-hire-agent")?.addEventListener("click", async (e) => {
    const confirmBtn = e.currentTarget;
    if (confirmBtn && confirmBtn.disabled) return;
    const title = (document.getElementById("hire-role-title")?.value || "").trim();
    const reports_to = document.getElementById("hire-reports-to")?.value || "project_manager";
    const charter = (document.getElementById("hire-charter")?.value || "").trim().slice(0, 600);
    const skillsRaw = (document.getElementById("hire-skills")?.value || "").trim();
    if (!title) {
      showToast("Enter a title for the new specialist role.", "warning");
      return;
    }
    const slug = _selectedHireCatalogAgent
      ? normalizeOfficeRoleSlug(_selectedHireCatalogAgent.short_alias || _selectedHireCatalogAgent.id || "", title)
      : normalizeOfficeRoleSlug(title, "specialist");
    const desired_skills = normalizeOfficeDesiredSkills(skillsRaw);

    if (confirmBtn) {
      confirmBtn.disabled = true;
      confirmBtn.textContent = "Adding...";
    }
    try {
      const res = await fetch(`${API_BASE}/api/team/hire`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "hire", role: slug, title, charter, reports_to, desired_skills }),
      });
      const d = await res.json().catch(() => ({}));
      if (d.success) {
        if (d.org_chart) syncOfficeRosterSelectors(d.org_chart);
        clearHireCatalogSelection(true);
        setOfficeHireDrawerOpen(false, { restoreFocus: true });
        showToast(`Added ${title} to the Office Org Chart.`, "success", "Specialist Hired");
        await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
      } else {
        showToast(d.error || "Failed to hire specialist.", "error");
      }
    } catch (err) {
      showToast(`Failed to hire specialist: ${err.message}`, "error");
    } finally {
      if (confirmBtn) {
        confirmBtn.disabled = false;
        confirmBtn.textContent = "Add to Org";
      }
    }
  });

  document.getElementById("btn-office-toggle-pause")?.addEventListener("click", async (ev) => {
    const pauseBtn = ev.currentTarget || document.getElementById("btn-office-toggle-pause");
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const cur = roles[_selectedOfficeRole] || {};
    const isPaused = cur.lifecycle_state === "paused" || String(cur.status || "").toUpperCase() === "PAUSED";
    const action = isPaused ? "resume" : "pause";
    const result = await runBridgeAction("/api/team/hire", {
      body: { action, role: _selectedOfficeRole },
      button: pauseBtn,
      busyLabel: isPaused ? "Resuming..." : "Pausing...",
      errorTitle: "Desk Lifecycle Failed",
      errorMessage: "Could not update desk lifecycle.",
    });
    if (result.ok) {
      showToast(`${_selectedOfficeRole} ${action}d.`, "info", "Org Lifecycle");
      await fetchOfficeStatusOnce(_activeOfficeRunId, "");
    }
  });

  const hideRemoveConfirmBar = ({ restoreFocus = false } = {}) => {
    _pendingRemoveOfficeRole = null;
    const barEl = document.getElementById("office-remove-confirm-bar");
    if (barEl) barEl.classList.add("hidden");
    if (restoreFocus) {
      const removeBtn = document.getElementById("btn-office-remove-agent");
      if (removeBtn && !removeBtn.classList.contains("hidden")) {
        removeBtn.focus();
      }
    }
  };

  document.getElementById("btn-office-remove-agent")?.addEventListener("click", () => {
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const roleId = _selectedOfficeRole && roles[_selectedOfficeRole] ? _selectedOfficeRole : "";
    const cur = roleId ? roles[roleId] : null;
    if (!cur || cur.custom !== true) return;
    _pendingRemoveOfficeRole = roleId;
    const barEl = document.getElementById("office-remove-confirm-bar");
    const textEl = document.getElementById("office-remove-confirm-text");
    const roleTitle = String(cur.title || roleId);
    if (textEl) {
      textEl.textContent = `Remove ${roleTitle} from the office floor? This specialist can be re-hired anytime.`;
    }
    if (barEl) {
      barEl.classList.remove("hidden");
      document.getElementById("btn-office-cancel-remove")?.focus();
    }
  });

  document.getElementById("btn-office-cancel-remove")?.addEventListener("click", () => {
    hideRemoveConfirmBar({ restoreFocus: true });
  });

  document.getElementById("office-remove-confirm-bar")?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) {
      e.preventDefault();
      e.stopPropagation();
      hideRemoveConfirmBar({ restoreFocus: true });
    }
  });

  document.getElementById("btn-office-confirm-remove")?.addEventListener("click", async (ev) => {
    const confirmBtn = ev.currentTarget || document.getElementById("btn-office-confirm-remove");
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const targetRole = _pendingRemoveOfficeRole || _selectedOfficeRole;
    const cur = (targetRole && roles[targetRole]) || (_liveOfficeOrgChart && _liveOfficeOrgChart[targetRole]) || null;
    if (!targetRole || !cur || cur.custom !== true) {
      hideRemoveConfirmBar();
      return;
    }
    const undoSnapshot = {
      role: targetRole,
      title: String(cur.title || targetRole),
      charter: String(cur.charter || ""),
      reports_to: String(cur.reports_to || "project_manager"),
      desired_skills: Array.isArray(cur.desired_skills) ? cur.desired_skills.slice() : [],
    };
    const result = await runBridgeAction("/api/team/hire", {
      body: { action: "remove", role: targetRole },
      button: confirmBtn,
      busyLabel: "Removing...",
      errorTitle: "Desk Removal Failed",
      errorMessage: "Could not remove specialist desk.",
    });
    if (!result.ok) return;

    hideRemoveConfirmBar();
    (typeof __set__selectedOfficeRole === "function" ? __set__selectedOfficeRole("project_manager") : (globalThis._selectedOfficeRole = ("project_manager")));

    const nextOrgChart = result.data && result.data.org_chart ? result.data.org_chart : null;
    if (_lastOfficeState && _lastOfficeState.roles) {
      delete _lastOfficeState.roles[targetRole];
      Object.values(_lastOfficeState.roles).forEach((entry) => {
        if (entry && entry.reports_to === targetRole) {
          entry.reports_to = "project_manager";
        }
      });
      if (nextOrgChart) {
        _lastOfficeState.org_chart = nextOrgChart;
        if (_lastOfficeState.office_control) {
          _lastOfficeState.office_control.org_chart = nextOrgChart;
        }
      }
    }
    if (_lastOfficeControlSnapshot && nextOrgChart) {
      _lastOfficeControlSnapshot.org_chart = nextOrgChart;
    }
    if (nextOrgChart) {
      syncOfficeRosterSelectors(nextOrgChart);
    }
    if (_lastOfficeState) {
      renderVirtualOfficeStage(_lastOfficeState);
    }
    if (agencyCatalogLoaded && document.getElementById("agency-catalog-grid")) {
      renderAgencyDirectory();
    }

    let undoInFlight = false;
    showToast(
      `Removed ${undoSnapshot.title} from the office floor.`,
      "info",
      "Desk Removed",
      8000,
      {
        actionLabel: "Undo",
        onAction: async () => {
          if (undoInFlight) return;
          undoInFlight = true;
          try {
            const res = await fetch(`${API_BASE}/api/team/hire`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                action: "hire",
                role: undoSnapshot.role,
                title: undoSnapshot.title,
                charter: undoSnapshot.charter,
                reports_to: undoSnapshot.reports_to,
                desired_skills: undoSnapshot.desired_skills,
              }),
            });
            const d = await res.json().catch(() => ({}));
            if (res.ok && d.success) {
              (typeof __set__selectedOfficeRole === "function" ? __set__selectedOfficeRole(undoSnapshot.role) : (globalThis._selectedOfficeRole = (undoSnapshot.role)));
              if (d.org_chart) {
                syncOfficeRosterSelectors(d.org_chart);
              }
              if (agencyCatalogLoaded && document.getElementById("agency-catalog-grid")) {
                renderAgencyDirectory();
              }
              showToast(`Restored ${undoSnapshot.title} to the office floor.`, "success", "Specialist Restored");
              await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
            } else {
              showToast(d.error || "Could not restore removed specialist.", "error", "Undo Failed");
            }
          } catch (err) {
            showToast(`Could not restore removed specialist: ${err.message}`, "error", "Undo Failed");
          } finally {
            undoInFlight = false;
          }
        },
      }
    );

    await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
  });

  document.getElementById("btn-office-raise-budget")?.addEventListener("click", async (ev) => {
    const budgetBtn = ev.currentTarget || document.getElementById("btn-office-raise-budget");
    const cur = (_lastOfficeState && _lastOfficeState.budget) || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.budget) || {};
    const nextCalls = Math.min(200, Math.max(12, Number(cur.calls_limit || 28) + 12));
    const nextTokens = Math.min(2000000, Math.max(40000, Number(cur.token_budget || 120000) + 60000));
    const result = await runBridgeAction("/api/team/budget", {
      body: { calls_limit: nextCalls, token_budget: nextTokens },
      button: budgetBtn,
      busyLabel: "Updating...",
      errorTitle: "Budget Update Failed",
      errorMessage: "Could not raise the sprint budget.",
    });
    if (result.ok) {
      showToast(`Raised sprint cap to ${nextCalls} calls / ${Math.round(nextTokens / 1000)}k tokens.`, "success", "Budget Guardrail");
      await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane()]);
    }
  });

  document.getElementById("btn-add-ticket")?.addEventListener("click", async (ev) => {
    const addTicketBtn = ev.currentTarget || document.getElementById("btn-add-ticket");
    const titleEl = document.getElementById("ticket-new-title");
    const roleEl = document.getElementById("ticket-new-assignee");
    const title = (titleEl?.value || "").trim();
    if (!title) return;
    const result = await runBridgeAction("/api/team/ticket", {
      body: { action: "create", title, assignee_role: roleEl?.value || "senior_developer" },
      button: addTicketBtn,
      busyLabel: "Adding...",
      errorTitle: "Ticket Creation Failed",
      errorMessage: "Could not create the ticket.",
    });
    if (result.ok) {
      if (titleEl) titleEl.value = "";
      renderOfficeControlPanes(result.data);
    }
  });

  document.getElementById("btn-add-routine")?.addEventListener("click", async (ev) => {
    const addRoutineBtn = ev.currentTarget || document.getElementById("btn-add-routine");
    const titleEl = document.getElementById("routine-new-title");
    const roleEl = document.getElementById("routine-new-role");
    const title = (titleEl?.value || "").trim();
    if (!title) return;
    const result = await runBridgeAction("/api/team/routine", {
      body: { action: "create", title, assignee_role: roleEl?.value || "qa_engineer", require_workspace_activity: true },
      button: addRoutineBtn,
      busyLabel: "Adding...",
      errorTitle: "Routine Creation Failed",
      errorMessage: "Could not create the scheduled routine.",
    });
    if (result.ok) {
      if (titleEl) titleEl.value = "";
      await fetchOfficeControlPlane();
    }
  });

  document.getElementById("btn-open-team-memory-hub")?.addEventListener("click", async () => {
    const memoryTab = document.getElementById("cowork-tab-memory");
    if (memoryTab) {
      memoryTab.click();
    }
    if (typeof setMemoryManagerScope === "function") {
      setMemoryManagerScope("team");
    }
    if (typeof fetchMemoryManagerEntries === "function") {
      await fetchMemoryManagerEntries({ surface: "cowork" });
    }
  });
}

// Cross-module state setters
export function __set__paiModalActiveClose(next) {
  _paiModalActiveClose = next;
  return _paiModalActiveClose;
}
export function __set__pendingRemoveOfficeRole(next) {
  _pendingRemoveOfficeRole = next;
  return _pendingRemoveOfficeRole;
}
export function __set_activeProjectFiles(next) {
  activeProjectFiles = next;
  return activeProjectFiles;
}
export function __set_activeProjectFilesPath(next) {
  activeProjectFilesPath = next;
  return activeProjectFilesPath;
}
export function __set_deliverablesTabController(next) {
  deliverablesTabController = next;
  return deliverablesTabController;
}
export function __set_lastAnnouncedEditorState(next) {
  lastAnnouncedEditorState = next;
  return lastAnnouncedEditorState;
}
export function __set_projectEditorLoadSeq(next) {
  projectEditorLoadSeq = next;
  return projectEditorLoadSeq;
}
