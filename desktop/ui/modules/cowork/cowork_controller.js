// HUGUR Studio ES Module: cowork/cowork_controller.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// ============================================================================
// PAI Cowork Workstation UI Controller
// ============================================================================

export const _coworkTasksById = new Map();
let _workspaceFoldersSubscribed = false;

function _resolveActiveTargetPath(snap) {
  const sel = document.getElementById("cowork-run-folder");
  const selectedVal = sel && sel.value ? String(sel.value).trim() : "";
  if (selectedVal) return selectedVal;
  if (snap && snap.activeRunFolder) return String(snap.activeRunFolder).trim();
  if (typeof activeProjectPath !== "undefined" && activeProjectPath) {
    return String(activeProjectPath).trim();
  }
  return "";
}

function _isSameFolderPath(a, b) {
  if (!a || !b) return false;
  if (typeof pathsMatch === "function") return pathsMatch(a, b);
  return String(a).trim().toLowerCase() === String(b).trim().toLowerCase();
}

function _bindDisconnectButtons(container) {
  if (!container) return;
  container.querySelectorAll(".btn-disconnect-folder").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      const btnEl = e.currentTarget || e.target?.closest?.("button");
      const fid = btnEl?.getAttribute("data-id");
      if (!fid) return;
      const ok = await showPaiConfirm({
        title: "Disconnect Mounted Folder",
        badge: "Cowork",
        badgeTone: "warn",
        message: `Disconnect folder '${fid}'?`,
        confirmText: "Disconnect",
        cancelText: "Cancel",
        danger: true,
      });
      if (!ok) return;
      const result = await WorkspaceContextStore.disconnectFolder(fid, {
        button: btnEl,
        busyLabel: "Disconnecting...",
      });
      if (result.ok) {
        showToast(`Disconnected folder '${fid}'.`, "success", "Folder Disconnected");
      }
    });
  });
}

export function renderCoworkFoldersFromStore(snap) {
  const state = snap || WorkspaceContextStore.getSnapshot();
  const folders = Array.isArray(state.folders) ? state.folders : [];
  const activeTarget = _resolveActiveTargetPath(state);

  const errBanner = document.getElementById("cowork-folders-error-banner");
  if (errBanner) {
    if (state.lastError) {
      errBanner.textContent = state.lastError;
      errBanner.classList.remove("hidden");
    } else {
      errBanner.textContent = "";
      errBanner.classList.add("hidden");
    }
  }

  const foldersList = document.getElementById("cowork-folders-list");
  if (foldersList && !foldersList.querySelector(".bridge-inline-error")) {
    if (folders.length > 0) {
      foldersList.innerHTML = folders.map((f) => `
        <div class="cowork-card-item">
          <div>
            <div class="font-semibold text-sm">${escapeHtml(f.name)}</div>
            <div class="font-mono text-xs text-muted">${escapeHtml(f.host_path)}</div>
            <div class="text-xs text-muted" style="margin-top:2px;">Citations: <code>computer://${escapeHtml(f.folder_id)}/</code></div>
          </div>
          <button type="button" class="btn btn-secondary btn-xs btn-disconnect-folder" data-id="${escapeHtml(f.folder_id)}">Disconnect</button>
        </div>
      `).join("");
      _bindDisconnectButtons(foldersList);
    } else {
      foldersList.innerHTML = `<div class="text-xs text-muted">No folders mounted. Click '+ Mount Folder' to connect your workspace.</div>`;
    }
  }

  const hubFoldersList = document.getElementById("cowork-hub-folders-list");
  if (hubFoldersList && !hubFoldersList.querySelector(".bridge-inline-error")) {
    if (folders.length > 0) {
      hubFoldersList.innerHTML = folders.map((f, idx) => {
        const isActiveTarget = activeTarget
          ? _isSameFolderPath(activeTarget, f.host_path)
          : idx === 0;
        const activePill = isActiveTarget
          ? `<span class="cowork-active-target-pill">Active Run Target</span>`
          : "";
        return `
          <div class="cowork-hub-folder-row" data-folder-id="${escapeHtml(f.folder_id)}" data-host-path="${escapeHtml(f.host_path)}">
            <div class="cowork-hub-folder-info">
              <div class="cowork-hub-folder-heading">
                <span class="cowork-hub-folder-name">${escapeHtml(f.name)}</span>
                ${activePill}
              </div>
              <div class="cowork-hub-folder-path" title="${escapeHtml(f.host_path)}">${escapeHtml(f.host_path)}</div>
            </div>
            <button type="button" class="btn btn-secondary btn-xs btn-disconnect-folder" data-id="${escapeHtml(f.folder_id)}">Disconnect</button>
          </div>
        `;
      }).join("");
      _bindDisconnectButtons(hubFoldersList);
    } else {
      hubFoldersList.innerHTML = `<div class="text-xs text-muted">No folders mounted. Click '+ Mount Folder' to connect your workspace.</div>`;
    }
  }
}

function _ensureWorkspaceFoldersSubscription() {
  if (_workspaceFoldersSubscribed) return;
  _workspaceFoldersSubscribed = true;
  WorkspaceContextStore.subscribe((snap) => {
    renderCoworkFoldersFromStore(snap);
  });
}

export async function loadCoworkFolders() {
  _ensureWorkspaceFoldersSubscription();
  const foldersList = document.getElementById("cowork-folders-list");
  const hubFoldersList = document.getElementById("cowork-hub-folders-list");
  if (!foldersList && !hubFoldersList) return;

  const { ok, res, folders } = await WorkspaceContextStore.refreshFolders();
  if (!ok) {
    console.error("Error loading cowork folders:", res?.message || res?.status);
    if (foldersList) {
      renderPanelErrorState(foldersList, {
        message: formatPanelErrorMessage("connected folders", res),
        onRetry: loadCoworkFolders,
        panelKey: "cowork-folders",
      });
    }
    if (hubFoldersList) {
      renderPanelErrorState(hubFoldersList, {
        message: formatPanelErrorMessage("connected folders", res),
        onRetry: loadCoworkFolders,
        panelKey: "cowork-folders",
      });
    }
    return;
  }

  BridgeConnectionStore.clearFailedPanel("cowork-folders");
  if (foldersList && foldersList.querySelector(".bridge-inline-error")) {
    foldersList.textContent = "";
  }
  if (hubFoldersList && hubFoldersList.querySelector(".bridge-inline-error")) {
    hubFoldersList.textContent = "";
  }
  renderCoworkFoldersFromStore({ ...WorkspaceContextStore.getSnapshot(), folders });
  if (typeof window.populateCoworkRunComposerSelectors === "function") {
    window.populateCoworkRunComposerSelectors({ folders });
  }
}

export async function loadCoworkMemory() {
  const memoryList = document.getElementById("cowork-memory-list");
  if (!memoryList) return;
  if (typeof initCoworkMemoryHub === "function") {
    initCoworkMemoryHub();
  }
  if (typeof fetchMemoryManagerEntries === "function") {
    await fetchMemoryManagerEntries({ surface: "cowork" });
  }
}

export async function loadCoworkVoiceProfile() {
  const voiceBox = document.getElementById("cowork-voice-summary");
  if (!voiceBox) return;

  const res = await fetchBridgeJson("/api/cowork/voice");
  if (!res.ok || !res.data || res.data.success === false) {
    console.error("Error loading cowork writing style:", res.message || res.status);
    renderPanelErrorState(voiceBox, {
      message: formatPanelErrorMessage("writing style profile", res),
      onRetry: loadCoworkVoiceProfile,
      panelKey: "cowork-voice",
    });
    return;
  }

  BridgeConnectionStore.clearFailedPanel("cowork-voice");
  const data = res.data;
  if (data.profile) {
    const p = data.profile;
    voiceBox.innerHTML = `
      <div class="flex-between mb-2">
        <strong class="text-xs">Author Persona Active (${p.sample_count} sample${p.sample_count !== 1 ? "s" : ""})</strong>
        <button type="button" class="btn btn-secondary btn-xs btn-reset-style" title="Reset calibrated persona">Reset</button>
      </div>
      <div class="text-xs mb-1">Vocabulary Richness: <strong>${p.metrics.type_token_ratio}</strong> &bull; Avg Sentence: <strong>${p.metrics.mean_sentence_length} words</strong></div>
      <div class="text-xs text-muted mb-2">Tone: <strong>${escapeHtml(p.metrics.preferred_tone || "Standard")}</strong></div>
      <div class="text-xs text-muted"><strong>Guidelines:</strong></div>
      <ul class="text-xs" style="padding-left:16px; margin:4px 0;">
        ${(p.guidelines || []).map((g) => `<li>${escapeHtml(g)}</li>`).join("")}
      </ul>
    `;

    voiceBox.querySelector(".btn-reset-style")?.addEventListener("click", async (e) => {
      const btnEl = e.currentTarget || e.target?.closest?.("button");
      const ok = await showPaiConfirm({
        title: "Reset Writing Style Persona",
        badge: "Style Persona",
        badgeTone: "warn",
        message: "Reset author writing style persona to default?",
        confirmText: "Reset",
        cancelText: "Cancel",
        danger: true,
      });
      if (!ok) return;
      const result = await runBridgeAction("/api/cowork/voice/delete", {
        button: btnEl,
        busyLabel: "Resetting...",
        errorTitle: "Style Reset Failed",
        errorMessage: "Could not reset writing style persona.",
      });
      if (result.ok) {
        showToast("Writing style persona reset.", "success", "Style Reset");
        await loadCoworkVoiceProfile();
      }
    });
  } else {
    voiceBox.innerHTML = `<div class="text-xs text-muted">No writing style calibrated yet. Click 'Calibrate Style' to train your authentic persona.</div>`;
  }
}

export async function loadCoworkTasks() {
  const tasksTable = document.getElementById("cowork-tasks-table");
  if (!tasksTable) return;

  const res = await fetchBridgeJson("/api/cowork/tasks");
  if (!res.ok || !res.data || res.data.success === false) {
    console.error("Error loading cowork tasks:", res.message || res.status);
    renderPanelErrorState(tasksTable, {
      message: formatPanelErrorMessage("cowork tasks", res),
      onRetry: loadCoworkTasks,
      panelKey: "cowork-tasks",
    });
    return;
  }

  BridgeConnectionStore.clearFailedPanel("cowork-tasks");
  const data = res.data;
  _coworkTasksById.clear();

  if (Array.isArray(data.tasks) && data.tasks.length > 0) {
    data.tasks.forEach((t) => {
      if (t && t.task_id) {
        _coworkTasksById.set(String(t.task_id), t);
      }
    });

    tasksTable.innerHTML = data.tasks.map((t) => {
      const statusUpper = String(t.status || "PENDING").toUpperCase();
      const statusClass = statusUpper === "COMPLETED"
        ? "status-completed"
        : (statusUpper === "PAUSED" ? "status-paused" : (statusUpper === "STALLED_RECOVERING" || statusUpper === "FAILED" || statusUpper === "CANCELLED" ? "status-stalled" : "status-running"));
      const completedCount = (t.checklist || []).filter((i) => i.completed).length;
      const totalCount = (t.checklist || []).length;
      const stallBadge = (t.stall_count && t.stall_count > 0)
        ? `<span class="badge badge-subtle" title="${escapeHtml(t.last_stall_reason || "")}">Stall recoveries: ${t.stall_count}</span>`
        : "";
      const qualBadge = (t.quality_score && t.quality_score > 0)
        ? `<span class="badge badge-subtle">Quality ${(t.quality_score * 100).toFixed(0)}%</span>`
        : "";
      const isActive = statusUpper === "RUNNING" || statusUpper === "STALLED_RECOVERING";
      const isPaused = statusUpper === "PAUSED";
      const dispatchErr = _soloTaskDispatchErrors.get(String(t.task_id)) || "";
      const wsRaw = String(t.workspace_dir || t.folder || "").trim();
      const wsLabel = wsRaw ? wsRaw.split(/[\\/]/).filter(Boolean).pop() || wsRaw : "";
      const metaParts = [`Checklist: ${completedCount}/${totalCount} completed`];
      if (wsLabel) metaParts.push(`Workspace: ${escapeHtml(wsLabel)}`);
      if (t.last_stall_reason) metaParts.push(`Last stall: ${escapeHtml(t.last_stall_reason)}`);
      const errorBannerHtml = dispatchErr
        ? `
          <div class="cowork-task-error-banner" role="alert">
            <span class="cowork-task-error-text">Auto-execution failed: ${escapeHtml(dispatchErr)}</span>
            <button type="button" class="btn btn-secondary btn-xs btn-retry-task" data-id="${escapeHtml(t.task_id)}">Retry</button>
          </div>
        `
        : "";
      return `
        <div class="cowork-task-row" data-task-id="${escapeHtml(t.task_id)}">
          <div class="cowork-task-main">
            <div class="cowork-task-title-line">
              <span class="cowork-run-mode-tag">Solo Task</span>
              <span class="cowork-task-status-badge ${statusClass}">${escapeHtml(statusUpper)}</span>
              <strong>${escapeHtml(t.title)}</strong>
              <span class="font-mono text-xs text-muted">#${escapeHtml(t.task_id)}</span>
              ${stallBadge}
              ${qualBadge}
            </div>
            <div class="text-xs font-mono text-muted">${metaParts.join(" &middot; ")}</div>
            ${errorBannerHtml}
          </div>
          <div class="cowork-task-actions">
            <button type="button" class="btn btn-secondary btn-xs btn-graph-task" data-id="${escapeHtml(t.task_id)}" title="View Deep Thought Graph">Graph</button>
            <button type="button" class="btn btn-secondary btn-xs btn-handoff-task" data-id="${escapeHtml(t.task_id)}" title="Generate Cursor-style author handoff artifact">Handoff</button>
            ${isActive ? `
              <button type="button" class="btn btn-secondary btn-xs btn-pause-task" data-id="${escapeHtml(t.task_id)}">Pause</button>
              <button type="button" class="btn btn-secondary btn-xs btn-cancel-task" data-id="${escapeHtml(t.task_id)}">Cancel</button>
              <button type="button" class="btn btn-secondary btn-xs btn-complete-task" data-id="${escapeHtml(t.task_id)}">Mark Done</button>
            ` : (isPaused ? `
              <button type="button" class="btn btn-primary btn-xs btn-resume-task" data-id="${escapeHtml(t.task_id)}">Resume</button>
              <button type="button" class="btn btn-secondary btn-xs btn-cancel-task" data-id="${escapeHtml(t.task_id)}">Cancel</button>
            ` : (statusUpper === "COMPLETED" ? `
              <button type="button" class="btn btn-primary btn-xs btn-package-cowork-skill" data-id="${escapeHtml(t.task_id)}" data-ws="${escapeHtml(t.workspace_dir || "")}" title="Package this finished Cowork workflow into a reusable SKILL.md">Package Skill</button>
              <span class="text-xs text-muted">Finished</span>
            ` : `<span class="text-xs text-muted">${escapeHtml(t.status)}</span>`))}
          </div>
        </div>
      `;
    }).join("");

    tasksTable.querySelectorAll(".btn-retry-task").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tid = btn.getAttribute("data-id");
        if (!tid) return;
        btn.disabled = true;
        btn.textContent = "Retrying...";
        const taskObj = _coworkTasksById.get(String(tid));
        await triggerSoloTaskAutoRun(tid, taskObj?.title || "");
      });
    });

    tasksTable.querySelectorAll(".btn-package-cowork-skill").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const btnEl = e.currentTarget || e.target?.closest?.("button");
        const tid = btnEl?.getAttribute("data-id");
        const ws = btnEl?.getAttribute("data-ws") || activeProjectPath || "";
        openSkillDistillModal({ task_id: tid, project_path: ws, scope: ws ? "project" : "global", sourceBtn: btnEl });
      });
    });

    tasksTable.querySelectorAll(".btn-graph-task").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        const btnEl = e.currentTarget || e.target?.closest?.("button");
        const tid = btnEl?.getAttribute("data-id");
        if (!tid) return;
        const gres = await fetchBridgeJson(`/api/cowork/tasks/graph?task_id=${encodeURIComponent(tid)}`);
        if (!gres.ok || !gres.data) {
          showToast(gres.message || "Could not load thought graph.", "error", "Graph Error");
          return;
        }
        const gdata = gres.data;
        if (gdata.success && gdata.mermaid) {
          await showPaiAlert({
            title: `Thought Graph (#${tid})`,
            badge: "Reasoning Tree",
            message: "Mermaid thought graph generated for this Cowork session.",
            code: gdata.mermaid,
            confirmText: "Close",
          });
        } else {
          showToast(`No Thought Graph recorded yet for task #${tid}.`, "info", "Thought Graph");
        }
      });
    });

    tasksTable.querySelectorAll(".btn-pause-task").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tid = btn.getAttribute("data-id");
        const result = await runBridgeAction("/api/cowork/tasks/pause", {
          body: { task_id: tid },
          button: btn,
          busyLabel: "Pausing...",
          errorTitle: "Pause Task Failed",
          errorMessage: "Could not pause the task.",
        });
        if (result.ok) {
          await loadCoworkTasks();
        }
      });
    });

    tasksTable.querySelectorAll(".btn-resume-task").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tid = btn.getAttribute("data-id");
        const result = await runBridgeAction("/api/cowork/tasks/resume", {
          body: { task_id: tid },
          button: btn,
          busyLabel: "Resuming...",
          errorTitle: "Resume Task Failed",
          errorMessage: "Could not resume the task.",
        });
        if (result.ok) {
          await loadCoworkTasks();
        }
      });
    });

    tasksTable.querySelectorAll(".btn-cancel-task").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tid = btn.getAttribute("data-id");
        const result = await runBridgeAction("/api/cowork/tasks/cancel", {
          body: { task_id: tid },
          button: btn,
          busyLabel: "Cancelling...",
          errorTitle: "Cancel Task Failed",
          errorMessage: "Could not cancel the task.",
        });
        if (result.ok) {
          await loadCoworkTasks();
        }
      });
    });

    tasksTable.querySelectorAll(".btn-handoff-task").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const btnEl = e.currentTarget || e.target?.closest?.("button");
        const tid = btnEl?.getAttribute("data-id");
        if (!tid) return;
        const taskObj = _coworkTasksById.get(String(tid)) || { task_id: tid, title: `Task #${tid}` };
        if (typeof window.openCoworkHandoffModal === "function") {
          window.openCoworkHandoffModal(taskObj);
        }
      });
    });

    tasksTable.querySelectorAll(".btn-complete-task").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tid = btn.getAttribute("data-id");
        const result = await runBridgeAction("/api/cowork/tasks/complete", {
          body: { task_id: tid, summary: "Completed by user in UI" },
          button: btn,
          busyLabel: "Completing...",
          errorTitle: "Complete Task Failed",
          errorMessage: "Could not mark the task complete.",
        });
        if (result.ok) {
          await loadCoworkTasks();
        }
      });
    });
  } else {
    tasksTable.innerHTML = "";
  }
  updateActiveRunsSummary();
}

export async function loadCoworkData() {
  const foldersList = document.getElementById("cowork-folders-list");
  const memoryList = document.getElementById("cowork-memory-list");
  const voiceBox = document.getElementById("cowork-voice-summary");
  const tasksTable = document.getElementById("cowork-tasks-table");
  const supervisorRuns = document.getElementById("cowork-supervisor-runs");

  if (!foldersList && !memoryList && !voiceBox && !tasksTable && !supervisorRuns) return;

  await Promise.all([
    loadCoworkFolders(),
    loadCoworkMemory(),
    loadCoworkVoiceProfile(),
    loadCoworkTasks(),
    loadSupervisorRuns(),
  ]);

  // 5. Refresh live Virtual Software Office floor state
  fetchOfficeStatusOnce(_activeOfficeRunId, "");
}


registerCompatGlobals({ renderCoworkFoldersFromStore, loadCoworkFolders, loadCoworkMemory, loadCoworkVoiceProfile, loadCoworkTasks, loadCoworkData, _coworkTasksById }, "cowork/cowork_controller.js");
