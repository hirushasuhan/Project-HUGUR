// HUGUR Studio ES Module: cowork/cowork_controller.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// ============================================================================
// PAI Cowork Workstation UI Controller
// ============================================================================

export const _coworkTasksById = new Map();

export async function loadCoworkFolders() {
  const foldersList = document.getElementById("cowork-folders-list");
  if (!foldersList) return;

  const res = await fetchBridgeJson("/api/cowork/folders");
  if (!res.ok || !res.data || res.data.success === false) {
    console.error("Error loading cowork folders:", res.message || res.status);
    renderPanelErrorState(foldersList, {
      message: formatPanelErrorMessage("connected folders", res),
      onRetry: loadCoworkFolders,
      panelKey: "cowork-folders",
    });
    return;
  }

  BridgeConnectionStore.clearFailedPanel("cowork-folders");
  const data = res.data;
  if (Array.isArray(data.folders) && data.folders.length > 0) {
    foldersList.innerHTML = data.folders.map((f) => `
      <div class="cowork-card-item">
        <div>
          <div class="font-semibold text-sm">${escapeHtml(f.name)}</div>
          <div class="font-mono text-xs text-muted">${escapeHtml(f.host_path)}</div>
          <div class="text-xs text-muted" style="margin-top:2px;">Citations: <code>computer://${escapeHtml(f.folder_id)}/</code></div>
        </div>
        <button type="button" class="btn btn-secondary btn-xs btn-disconnect-folder" data-id="${escapeHtml(f.folder_id)}">Disconnect</button>
      </div>
    `).join("");

    foldersList.querySelectorAll(".btn-disconnect-folder").forEach((btn) => {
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
        const result = await runBridgeAction("/api/cowork/folders/disconnect", {
          body: { folder_id: fid },
          button: btnEl,
          busyLabel: "Disconnecting...",
          errorTitle: "Disconnect Failed",
          errorMessage: "Could not disconnect folder.",
        });
        if (result.ok) {
          showToast(`Disconnected folder '${fid}'.`, "success", "Folder Disconnected");
          await loadCoworkFolders();
        }
      });
    });
  } else {
    foldersList.innerHTML = `<div class="text-xs text-muted">No folders mounted. Click '+ Mount Folder' to connect your workspace.</div>`;
  }
}

export async function loadCoworkMemory() {
  const memoryList = document.getElementById("cowork-memory-list");
  const memoryCount = document.getElementById("cowork-memory-count");
  if (!memoryList) return;

  const res = await fetchBridgeJson("/api/cowork/memory");
  if (!res.ok || !res.data || res.data.success === false || !res.data.memory) {
    console.error("Error loading cowork memory:", res.message || res.status);
    if (memoryCount) memoryCount.textContent = "Unavailable";
    renderPanelErrorState(memoryList, {
      message: formatPanelErrorMessage("persistent memory entries", res),
      onRetry: loadCoworkMemory,
      panelKey: "cowork-memory",
    });
    return;
  }

  BridgeConnectionStore.clearFailedPanel("cowork-memory");
  const data = res.data;
  const allEntries = [];
  for (const [cat, items] of Object.entries(data.memory)) {
    if (Array.isArray(items)) {
      items.forEach((item) => allEntries.push({ cat, ...item }));
    }
  }
  if (memoryCount) memoryCount.textContent = `${allEntries.length} entries`;

  if (allEntries.length > 0) {
    memoryList.innerHTML = allEntries.map((entry) => `
      <div class="cowork-card-item">
        <div>
          <span class="badge badge-subtle" style="text-transform:uppercase; font-size:10px;">${escapeHtml(entry.cat)}</span>
          <strong style="margin-left:4px; font-size:12px;">${escapeHtml(entry.key)}:</strong>
          <div class="text-xs" style="margin-top:2px;">${escapeHtml(entry.content)}</div>
        </div>
        ${renderAccessibleIconButtonHtml({
          label: `Delete memory ${entry.key || ""}`.trim(),
          title: "Delete memory",
          className: "btn-clear-proj btn-del-mem",
          attrs: { "data-cat": entry.cat, "data-key": entry.key },
          iconText: "&times;",
        })}
      </div>
    `).join("");

    memoryList.querySelectorAll(".btn-del-mem").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        const btnEl = e.currentTarget || e.target?.closest?.("button");
        const cat = btnEl?.getAttribute("data-cat");
        const k = btnEl?.getAttribute("data-key");
        if (!cat || !k) return;
        const ok = await showPaiConfirm({
          title: "Delete Memory Entry",
          badge: "Cowork",
          message: `Delete memory entry '${k}' from ${String(cat).toUpperCase()}? This action cannot be undone.`,
          confirmText: "Delete",
          cancelText: "Cancel",
          danger: true,
        });
        if (!ok) return;
        const result = await runBridgeAction("/api/cowork/memory/delete", {
          body: { mem_type: cat, key: k },
          button: btnEl,
          busyLabel: "",
          errorTitle: "Delete Memory Failed",
          errorMessage: "Could not delete memory entry.",
        });
        if (result.ok) {
          showToast(`Deleted memory entry '${k}'.`, "success", "Memory Deleted");
          await loadCoworkMemory();
        }
      });
    });
  } else {
    memoryList.innerHTML = `<div class="text-xs text-muted">No memory entries yet. Use chat to say "Remember that..." or "Don't use...".</div>`;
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
      return `
        <div class="cowork-task-row">
          <div>
            <div class="flex-center-gap mb-1">
              <span class="cowork-task-status-badge ${statusClass}">${escapeHtml(t.status)}</span>
              <strong>${escapeHtml(t.title)}</strong>
              <span class="font-mono text-xs text-muted">#${escapeHtml(t.task_id)}</span>
              ${stallBadge}
              ${qualBadge}
            </div>
            <div class="text-xs text-muted">${escapeHtml(t.goal)}</div>
            <div class="text-xs font-mono" style="margin-top:4px;">Checklist: ${completedCount}/${totalCount} completed${t.last_stall_reason ? ` · Last stall: ${escapeHtml(t.last_stall_reason)}` : ""}</div>
          </div>
          <div class="flex-center-gap">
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
    tasksTable.innerHTML = `
      <div class="empty-state-box">
        <svg class="empty-state-icon" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <rect x="2" y="7" width="20" height="14" rx="2" ry="2"></rect>
          <path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"></path>
        </svg>
        <div class="empty-state-title">No Active Task Sessions</div>
        <div class="empty-state-subtitle">Dispatch an autonomous agent workflow using &lsquo;New Task Session&rsquo; above.</div>
      </div>
    `;
  }
}

export async function loadCoworkData() {
  const foldersList = document.getElementById("cowork-folders-list");
  const memoryList = document.getElementById("cowork-memory-list");
  const voiceBox = document.getElementById("cowork-voice-summary");
  const tasksTable = document.getElementById("cowork-tasks-table");

  if (!foldersList && !memoryList && !voiceBox && !tasksTable) return;

  await Promise.all([
    loadCoworkFolders(),
    loadCoworkMemory(),
    loadCoworkVoiceProfile(),
    loadCoworkTasks(),
  ]);

  // 5. Refresh live Virtual Software Office floor state
  fetchOfficeStatusOnce(_activeOfficeRunId, "");
}


registerCompatGlobals({ loadCoworkFolders, loadCoworkMemory, loadCoworkVoiceProfile, loadCoworkTasks, loadCoworkData, _coworkTasksById }, "cowork/cowork_controller.js");
