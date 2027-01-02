// HUGUR Studio ES Module: office/control_plane.js
import { activeProjectPath, browseAndActivateProjectFolder } from "../chat/renderer.js";
import {
  AriaTabController,
  BridgeConnectionStore,
  btnCopyDeliverable,
  btnRunTeam,
  fetchBridgeJson,
  formatPanelErrorMessage,
  renderPanelErrorState,
  runBridgeAction,
  teamDeliverableView,
  teamSprintForm,
  teamTaskInput,
  toggleAgTeamMode,
} from "../client/bridge.js";
import { _trackedSoloCoworkTasks, showToast } from "../client/lifecycle.js";
import { loadCoworkData } from "../cowork/cowork_controller.js";
import { bindOfficeControlPlaneEvents, syncOfficeRosterSelectors } from "./hire_catalog.js";
import {
  __set__activeOfficeRunId,
  __set__lastOfficeControlSnapshot,
  __set__officeAutoFollow,
  __set__selectedOfficeRole,
  _activeOfficeRunId,
  _lastOfficeControlSnapshot,
  _lastOfficeState,
  _officeAutoFollow,
  currentDeliverables,
  renderDeliverableTab,
  renderOfficeWires,
  renderVirtualOfficeStage,
  startAsyncOfficeAction,
  startAsyncTeamSprint,
  stopOfficePolling,
} from "./virtual_office.js";
import {
  _soloTaskDispatchErrors,
  runContinuousSupervisor,
  triggerSoloTaskAutoRun,
} from "../projects/workspace_providers.js";
import { escapeHtml } from "../settings/updater_controller.js";
import { API_BASE, registerUiActionHandlers, uiActionHandlers } from "../state/store.js";

export let deliverablesTabController = null;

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

  const setCoworkRunMode = function setCoworkRunMode(mode) {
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
  registerUiActionHandlers({ setCoworkRunMode });

  modeButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      setCoworkRunMode(btn.getAttribute("data-run-mode"));
    });
  });

  if (advancedToggle && advancedPanel) {
    advancedToggle.addEventListener("click", () => {
      const willOpen = advancedPanel.classList.contains("hidden");
      advancedPanel.classList.toggle("hidden", !willOpen);
      advancedToggle.setAttribute("aria-expanded", String(willOpen));
      if (willOpen && typeof uiActionHandlers.populateCoworkRunComposerSelectors === "function") {
        uiActionHandlers.populateCoworkRunComposerSelectors();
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
        __set__activeOfficeRunId("");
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
      __set__officeAutoFollow(Boolean(autoFollowEl.checked));
      if (_lastOfficeState) {
        if (_officeAutoFollow && _lastOfficeState.active_role) {
          __set__selectedOfficeRole(_lastOfficeState.active_role);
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
    __set__lastOfficeControlSnapshot(data);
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

// Cross-module state setters
export function __set_deliverablesTabController(v) {
  deliverablesTabController = v;
}
