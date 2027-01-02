// HUGUR Studio ES Module: security/trust_drawer.js
import { showToast, switchTab } from "../client/lifecycle.js";
import { __set__mcpSelectedServerName, _mcpSelectedServerName, _mcpStudioServers, loadMcpServers, renderMcpInspector } from "../office/mcp_studio.js";
import { API_BASE, sanitizeUrl, escapeHtml } from "../state/store.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";
import { showPaiConfirm } from "../ui/modals.js";
const _securityTrustDrawerHooks = {};
export function registerTrustDrawerHooks(hooks = {}) {
  Object.assign(_securityTrustDrawerHooks, hooks);
}
export function assertTrustDrawerHooksRegistered() {
  const missing = ["formatMarkdown", "get_DisclosureOverlayController", "renderRichVisualCard", "wireDevServerStopButtons"].filter((k) => typeof _securityTrustDrawerHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[security/trust_drawer] Missing required hooks: ${missing.join(", ")}`);
  }
}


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
      typeof (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.get_DisclosureOverlayController === "function" ? _securityTrustDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" &&
      (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.get_DisclosureOverlayController === "function" ? _securityTrustDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("security-verification-drawer");
    if (managedByDisclosure) {
      if (this.drawerOpen) {
        (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.get_DisclosureOverlayController === "function" ? _securityTrustDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).open("security-verification-drawer", {
          trigger: opts.trigger,
          focus: opts.focus !== false,
        });
      } else {
        (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.get_DisclosureOverlayController === "function" ? _securityTrustDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).close("security-verification-drawer", {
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
        slot.innerHTML = (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.renderRichVisualCard === "function" ? _securityTrustDrawerHooks.renderRichVisualCard : globalThis.renderRichVisualCard)(resp.visual_data);
        (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.wireDevServerStopButtons === "function" ? _securityTrustDrawerHooks.wireDevServerStopButtons : globalThis.wireDevServerStopButtons)(slot);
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
        slot.innerHTML = (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.formatMarkdown === "function" ? _securityTrustDrawerHooks.formatMarkdown : globalThis.formatMarkdown)(resp.markdown);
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
  if (targetName && typeof _mcpSelectedServerName !== "undefined") {
    __set__mcpSelectedServerName(targetName);
  }
  if (typeof TrustStateStore !== "undefined" && typeof TrustStateStore.setDrawerOpen === "function") {
    TrustStateStore.setDrawerOpen(false, { restoreFocus: false });
  }
  if (typeof switchTab === "function") {
    switchTab("skills");
  }
  if (typeof renderMcpInspector === "function") {
    renderMcpInspector();
  }
  const splitEl = document.getElementById("mcp-studio-split");
  if (splitEl && typeof splitEl.scrollIntoView === "function") {
    splitEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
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

  if (typeof (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.get_DisclosureOverlayController === "function" ? _securityTrustDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined") {
    (typeof _securityTrustDrawerHooks !== "undefined" && typeof _securityTrustDrawerHooks.get_DisclosureOverlayController === "function" ? _securityTrustDrawerHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).register("security-verification-drawer", {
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

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("security", {
    isOpen: () => {
      const el = document.getElementById("security-verification-drawer");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof TrustStateStore !== "undefined" && typeof TrustStateStore.setDrawerOpen === "function") {
        TrustStateStore.setDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}

