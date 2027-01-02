// HUGUR Studio ES Module: cowork/cowork_controller.js
import { onDomReady } from "../compat/globals.js";
import { uiActionHandlers } from "../state/store.js";
import { fetchMemoryManagerEntries, initCoworkMemoryHub } from "../chat/archiving.js";
import {
  BridgeConnectionStore,
  _escapeCssIdent,
  fetchBridgeJson,
  formatPanelErrorMessage,
  renderPanelErrorState,
  runBridgeAction,
} from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { _activeOfficeRunId, fetchOfficeStatusOnce, openSkillDistillModal } from "../office/virtual_office.js";
import { _soloTaskDispatchErrors, loadSupervisorRuns, triggerSoloTaskAutoRun, updateActiveRunsSummary } from "../projects/workspace_providers.js";
import { showPaiAlert, showPaiConfirm } from "../security/trust_drawer.js";
import { escapeHtml } from "../settings/updater_controller.js";
import { activeProjectPath, pathsMatch } from "../chat/renderer.js";
import { WorkspaceContextStore } from "../state/workspace_context_store.js";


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
  if (typeof uiActionHandlers.populateCoworkRunComposerSelectors === "function") {
    uiActionHandlers.populateCoworkRunComposerSelectors({ folders });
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

const _boundCoworkTasksContainers = new WeakSet();

function _fnv1aHex8(str) {
  let hash = 0x811c9dc5;
  const input = String(str || "");
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

export function sanitizeActiveRunsDomId(rawId) {
  const raw = String(rawId ?? "").trim();
  const safeBase = raw
    .replace(/[^A-Za-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const needsHash = !raw || safeBase !== raw;
  if (!needsHash) return safeBase;
  const prefix = safeBase || "run";
  return `${prefix}-${_fnv1aHex8(raw)}`;
}

export function _escapeActiveRunsSelector(val) {
  const str = String(val ?? "");
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(str);
  }
  if (typeof _escapeCssIdent === "function") {
    return _escapeCssIdent(str);
  }
  return str.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function _isElementInsideContainer(node, container) {
  if (!node || !container) return false;
  if (typeof container.contains === "function") {
    return container.contains(node);
  }
  let cur = node;
  while (cur) {
    if (cur === container) return true;
    cur = cur.parentNode || null;
  }
  return false;
}

function _findClosestBySelector(node, selector, stopAt) {
  if (!node) return null;
  if (typeof node.closest === "function") {
    const found = node.closest(selector);
    if (found && (!stopAt || _isElementInsideContainer(found, stopAt))) {
      return found;
    }
    return null;
  }
  const className = selector.startsWith(".") ? selector.slice(1) : "";
  let cur = node;
  while (cur && cur !== stopAt) {
    if (className && cur.classList && typeof cur.classList.contains === "function" && cur.classList.contains(className)) {
      return cur;
    }
    cur = cur.parentNode || null;
  }
  return null;
}

function _isFocusableActiveRunsControl(el) {
  if (!el || el.isConnected === false) return false;
  if (el.disabled) return false;
  if (el.classList && typeof el.classList.contains === "function" && el.classList.contains("hidden")) {
    return false;
  }
  if (typeof el.getAttribute === "function" && el.getAttribute("aria-hidden") === "true") {
    return false;
  }
  return true;
}

function _focusActiveRunsElementNoScroll(el) {
  if (!el || typeof el.focus !== "function") return false;
  try {
    el.focus({ preventScroll: true });
  } catch {
    el.focus();
  }
  return true;
}

export function captureActiveRunsFocusState(container, rowSelector = ".cowork-task-row", rowKeyAttr = "data-task-id") {
  const containerScrollTop = container && typeof container.scrollTop === "number" ? container.scrollTop : null;
  const active = typeof document !== "undefined" ? document.activeElement : null;
  if (!container || !active || !_isElementInsideContainer(active, container)) {
    return { wasInside: false, containerScrollTop };
  }
  const row = _findClosestBySelector(active, rowSelector, container);
  const rows = typeof container.querySelectorAll === "function"
    ? Array.from(container.querySelectorAll(rowSelector))
    : [];
  const rowIndex = row ? rows.indexOf(row) : -1;
  const rowId = row && typeof row.getAttribute === "function" ? (row.getAttribute(rowKeyAttr) || "") : "";
  let buttonIndexInRow = 0;
  if (row && typeof row.querySelectorAll === "function") {
    const rowButtons = Array.from(row.querySelectorAll("button"));
    const idx = rowButtons.indexOf(active);
    if (idx >= 0) buttonIndexInRow = idx;
  }
  return {
    wasInside: true,
    activeElement: active,
    focusKey: typeof active.getAttribute === "function" ? (active.getAttribute("data-focus-key") || "") : "",
    rowId,
    rowIndex,
    buttonIndexInRow,
    containerScrollTop,
  };
}

export function restoreActiveRunsFocusState(container, snapshot, rowSelector = ".cowork-task-row", rowKeyAttr = "data-task-id") {
  if (!container || !snapshot) return false;
  if (typeof snapshot.containerScrollTop === "number" && typeof container.scrollTop === "number") {
    container.scrollTop = snapshot.containerScrollTop;
  }
  if (!snapshot.wasInside) return false;

  const activeNow = typeof document !== "undefined" ? document.activeElement : null;
  if (
    snapshot.activeElement &&
    activeNow === snapshot.activeElement &&
    _isElementInsideContainer(snapshot.activeElement, container) &&
    _isFocusableActiveRunsControl(snapshot.activeElement)
  ) {
    return true;
  }

  // 1. Exact data-focus-key match inside the updated container
  if (snapshot.focusKey && typeof container.querySelector === "function") {
    const escapedKey = _escapeActiveRunsSelector(snapshot.focusKey);
    const exactMatch = container.querySelector(`[data-focus-key="${escapedKey}"]`);
    if (_isFocusableActiveRunsControl(exactMatch)) {
      if (activeNow !== exactMatch) {
        _focusActiveRunsElementNoScroll(exactMatch);
      }
      return true;
    }
  }

  // 2. Fallback: next focusable button in the same row
  if (snapshot.rowId && typeof container.querySelector === "function") {
    const escapedRowId = _escapeActiveRunsSelector(snapshot.rowId);
    const sameRow = container.querySelector(`${rowSelector}[${rowKeyAttr}="${escapedRowId}"]`);
    if (sameRow && typeof sameRow.querySelectorAll === "function") {
      const sameRowButtons = Array.from(sameRow.querySelectorAll("button")).filter(_isFocusableActiveRunsControl);
      if (sameRowButtons.length > 0) {
        const targetIdx = Math.min(Math.max(0, snapshot.buttonIndexInRow || 0), sameRowButtons.length - 1);
        return _focusActiveRunsElementNoScroll(sameRowButtons[targetIdx]);
      }
    }
  }

  // 3. Fallback: first focusable button in the adjacent row (next row, then previous row)
  if (typeof container.querySelectorAll === "function") {
    const rows = Array.from(container.querySelectorAll(rowSelector));
    if (rows.length > 0) {
      const baseIdx = snapshot.rowIndex >= 0 ? snapshot.rowIndex : 0;
      const candidateIndices = [];
      for (let offset = 0; offset < rows.length; offset += 1) {
        const nextIdx = baseIdx + offset;
        if (nextIdx >= 0 && nextIdx < rows.length) candidateIndices.push(nextIdx);
        const prevIdx = baseIdx - offset - 1;
        if (prevIdx >= 0 && prevIdx < rows.length) candidateIndices.push(prevIdx);
      }
      const seen = new Set();
      for (const idx of candidateIndices) {
        if (seen.has(idx)) continue;
        seen.add(idx);
        const rowBtns = Array.from(rows[idx].querySelectorAll("button")).filter(_isFocusableActiveRunsControl);
        if (rowBtns.length > 0) {
          return _focusActiveRunsElementNoScroll(rowBtns[0]);
        }
      }
    }
  }

  // 4. Final fallback: #cowork-active-runs-title (with tabindex="-1")
  const fallbackHeading = typeof document !== "undefined" ? document.getElementById("cowork-active-runs-title") : null;
  if (fallbackHeading) {
    if (typeof fallbackHeading.getAttribute === "function" && fallbackHeading.getAttribute("tabindex") !== "-1") {
      fallbackHeading.setAttribute("tabindex", "-1");
    }
    return _focusActiveRunsElementNoScroll(fallbackHeading);
  }
  return false;
}

onDomReady(() => {
  const heading = typeof document !== "undefined" ? document.getElementById("cowork-active-runs-title") : null;
  if (heading && typeof heading.setAttribute === "function" && !heading.hasAttribute("tabindex")) {
    heading.setAttribute("tabindex", "-1");
  }
});

function _formatCoworkTaskAriaLabel(visibleLabel, taskTitle, taskId) {
  const cleanTitle = String(taskTitle || "").trim() || `Task #${taskId}`;
  return `${visibleLabel} ${cleanTitle} (#${taskId})`;
}

function _clearContainerChildren(container) {
  while (container.firstChild) {
    container.removeChild(container.firstChild);
  }
}

function _syncElementOrder(parent, orderedNodes) {
  for (let i = 0; i < orderedNodes.length; i += 1) {
    const node = orderedNodes[i];
    const currentAtIdx = parent.children[i] || null;
    if (currentAtIdx !== node) {
      parent.insertBefore(node, currentAtIdx);
    }
  }
}

function _bindCoworkTasksDelegatedEvents(tasksTable) {
  if (!tasksTable || _boundCoworkTasksContainers.has(tasksTable)) return;
  _boundCoworkTasksContainers.add(tasksTable);
  tasksTable.addEventListener("click", async (e) => {
    const target = e.target;
    const btn = target && typeof target.closest === "function" ? target.closest("button") : target;
    if (!btn || !_isElementInsideContainer(btn, tasksTable)) return;
    const tid = btn.getAttribute("data-id");
    if (!tid) return;

    if (btn.classList.contains("btn-retry-task")) {
      if (btn.disabled) return;
      const taskObj = _coworkTasksById.get(String(tid));
      const taskTitle = taskObj?.title || "";
      btn.disabled = true;
      btn.textContent = "Retrying...";
      btn.setAttribute("aria-label", _formatCoworkTaskAriaLabel("Retrying", taskTitle, tid));
      await triggerSoloTaskAutoRun(tid, taskTitle);
      return;
    }

    if (btn.classList.contains("btn-package-cowork-skill")) {
      const ws = btn.getAttribute("data-ws") || activeProjectPath || "";
      openSkillDistillModal({ task_id: tid, project_path: ws, scope: ws ? "project" : "global", sourceBtn: btn });
      return;
    }

    if (btn.classList.contains("btn-graph-task")) {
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
      return;
    }

    if (btn.classList.contains("btn-pause-task")) {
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
      return;
    }

    if (btn.classList.contains("btn-resume-task")) {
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
      return;
    }

    if (btn.classList.contains("btn-cancel-task")) {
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
      return;
    }

    if (btn.classList.contains("btn-handoff-task")) {
      const taskObj = _coworkTasksById.get(String(tid)) || { task_id: tid, title: `Task #${tid}` };
      const openHandoff =
        typeof uiActionHandlers !== "undefined" && typeof uiActionHandlers.openCoworkHandoffModal === "function"
          ? uiActionHandlers.openCoworkHandoffModal
          : (typeof globalThis.openCoworkHandoffModal === "function" ? globalThis.openCoworkHandoffModal : null);
      if (openHandoff) {
        openHandoff(taskObj);
      }
      return;
    }

    if (btn.classList.contains("btn-complete-task")) {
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
    }
  });
}

function _createCoworkTaskRow(tid) {
  const row = document.createElement("div");
  row.className = "cowork-task-row";
  row.setAttribute("data-task-id", tid);

  const main = document.createElement("div");
  main.className = "cowork-task-main";

  const titleLine = document.createElement("div");
  titleLine.className = "cowork-task-title-line";

  const modeTag = document.createElement("span");
  modeTag.className = "cowork-run-mode-tag";
  modeTag.textContent = "Solo Task";

  const statusBadge = document.createElement("span");
  statusBadge.className = "cowork-task-status-badge";

  const titleStrong = document.createElement("strong");
  titleStrong.className = "cowork-task-title";

  const idSpan = document.createElement("span");
  idSpan.className = "font-mono text-xs text-muted cowork-task-id";

  titleLine.appendChild(modeTag);
  titleLine.appendChild(statusBadge);
  titleLine.appendChild(titleStrong);
  titleLine.appendChild(idSpan);

  const metaDiv = document.createElement("div");
  metaDiv.className = "text-xs font-mono text-muted cowork-task-meta";

  main.appendChild(titleLine);
  main.appendChild(metaDiv);

  const actions = document.createElement("div");
  actions.className = "cowork-task-actions";

  row.appendChild(main);
  row.appendChild(actions);

  row._refs = {
    main,
    titleLine,
    statusBadge,
    titleStrong,
    idSpan,
    metaDiv,
    actions,
    stallBadge: null,
    qualBadge: null,
    errorBanner: null,
    errorText: null,
    retryBtn: null,
    terminalLabel: null,
  };
  return row;
}

function _reconcileCoworkTaskRow(row, t) {
  const refs = row._refs;
  const tid = String(t.task_id ?? "");
  const taskTitle = String(t.title || "");
  const statusUpper = String(t.status || "PENDING").toUpperCase();
  const statusClass = statusUpper === "COMPLETED"
    ? "status-completed"
    : (statusUpper === "PAUSED" ? "status-paused" : (statusUpper === "STALLED_RECOVERING" || statusUpper === "FAILED" || statusUpper === "CANCELLED" ? "status-stalled" : "status-running"));
  const completedCount = (t.checklist || []).filter((i) => i.completed).length;
  const totalCount = (t.checklist || []).length;
  const isActive = statusUpper === "RUNNING" || statusUpper === "STALLED_RECOVERING";
  const isPaused = statusUpper === "PAUSED";
  const dispatchErr = _soloTaskDispatchErrors.get(tid) || "";
  const wsRaw = String(t.workspace_dir || t.folder || "").trim();
  const wsLabel = wsRaw ? wsRaw.split(/[\\/]/).filter(Boolean).pop() || wsRaw : "";
  const metaParts = [`Checklist: ${completedCount}/${totalCount} completed`];
  if (wsLabel) metaParts.push(`Workspace: ${wsLabel}`);
  if (t.last_stall_reason) metaParts.push(`Last stall: ${t.last_stall_reason}`);

  row.setAttribute("data-task-id", tid);

  const nextStatusClass = `cowork-task-status-badge ${statusClass}`;
  if (refs.statusBadge.className !== nextStatusClass) refs.statusBadge.className = nextStatusClass;
  if (refs.statusBadge.textContent !== statusUpper) refs.statusBadge.textContent = statusUpper;
  if (refs.titleStrong.textContent !== taskTitle) refs.titleStrong.textContent = taskTitle;
  const idText = `#${tid}`;
  if (refs.idSpan.textContent !== idText) refs.idSpan.textContent = idText;

  // Optional stall badge
  if (t.stall_count && t.stall_count > 0) {
    if (!refs.stallBadge) {
      refs.stallBadge = document.createElement("span");
      refs.stallBadge.className = "badge badge-subtle cowork-task-stall-badge";
      refs.titleLine.appendChild(refs.stallBadge);
    }
    const stallTitle = String(t.last_stall_reason || "");
    if (refs.stallBadge.title !== stallTitle) refs.stallBadge.title = stallTitle;
    const stallText = `Stall recoveries: ${t.stall_count}`;
    if (refs.stallBadge.textContent !== stallText) refs.stallBadge.textContent = stallText;
  } else if (refs.stallBadge) {
    if (refs.stallBadge.parentNode) refs.stallBadge.parentNode.removeChild(refs.stallBadge);
    refs.stallBadge = null;
  }

  // Optional quality badge
  if (t.quality_score && t.quality_score > 0) {
    if (!refs.qualBadge) {
      refs.qualBadge = document.createElement("span");
      refs.qualBadge.className = "badge badge-subtle cowork-task-quality-badge";
      refs.titleLine.appendChild(refs.qualBadge);
    }
    const qualText = `Quality ${(t.quality_score * 100).toFixed(0)}%`;
    if (refs.qualBadge.textContent !== qualText) refs.qualBadge.textContent = qualText;
  } else if (refs.qualBadge) {
    if (refs.qualBadge.parentNode) refs.qualBadge.parentNode.removeChild(refs.qualBadge);
    refs.qualBadge = null;
  }

  const metaText = metaParts.join(" \u00b7 ");
  if (refs.metaDiv.textContent !== metaText) refs.metaDiv.textContent = metaText;

  // Optional error banner
  if (dispatchErr) {
    if (!refs.errorBanner) {
      const banner = document.createElement("div");
      banner.className = "cowork-task-error-banner";
      banner.setAttribute("role", "alert");

      const errSpan = document.createElement("span");
      errSpan.className = "cowork-task-error-text";

      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn btn-secondary btn-xs btn-retry-task";

      banner.appendChild(errSpan);
      banner.appendChild(retryBtn);
      refs.main.appendChild(banner);
      refs.errorBanner = banner;
      refs.errorText = errSpan;
      refs.retryBtn = retryBtn;
    }
    const errMsg = `Auto-execution failed: ${dispatchErr}`;
    if (refs.errorText.textContent !== errMsg) refs.errorText.textContent = errMsg;
    refs.retryBtn.setAttribute("data-id", tid);
    refs.retryBtn.setAttribute("data-focus-key", `task:${tid}:retry`);
    if (!refs.retryBtn.disabled) {
      if (refs.retryBtn.textContent !== "Retry") refs.retryBtn.textContent = "Retry";
      refs.retryBtn.setAttribute("aria-label", _formatCoworkTaskAriaLabel("Retry", taskTitle, tid));
    }
  } else if (refs.errorBanner) {
    if (refs.errorBanner.parentNode) refs.errorBanner.parentNode.removeChild(refs.errorBanner);
    refs.errorBanner = null;
    refs.errorText = null;
    refs.retryBtn = null;
  }

  // Reconcile action buttons in place by data-focus-key
  const desiredButtons = [
    {
      focusKey: `task:${tid}:graph`,
      className: "btn btn-secondary btn-xs btn-graph-task",
      label: "Graph",
      title: "View Deep Thought Graph",
    },
    {
      focusKey: `task:${tid}:handoff`,
      className: "btn btn-secondary btn-xs btn-handoff-task",
      label: "Handoff",
      title: "Generate Cursor-style author handoff artifact",
    },
  ];
  let terminalText = "";

  if (isActive) {
    desiredButtons.push(
      { focusKey: `task:${tid}:pause`, className: "btn btn-secondary btn-xs btn-pause-task", label: "Pause" },
      { focusKey: `task:${tid}:cancel`, className: "btn btn-secondary btn-xs btn-cancel-task", label: "Cancel" },
      { focusKey: `task:${tid}:complete`, className: "btn btn-secondary btn-xs btn-complete-task", label: "Mark Done" },
    );
  } else if (isPaused) {
    desiredButtons.push(
      { focusKey: `task:${tid}:resume`, className: "btn btn-primary btn-xs btn-resume-task", label: "Resume" },
      { focusKey: `task:${tid}:cancel`, className: "btn btn-secondary btn-xs btn-cancel-task", label: "Cancel" },
    );
  } else if (statusUpper === "COMPLETED") {
    desiredButtons.push({
      focusKey: `task:${tid}:package-skill`,
      className: "btn btn-primary btn-xs btn-package-cowork-skill",
      label: "Package Skill",
      title: "Package this finished Cowork workflow into a reusable SKILL.md",
      ws: String(t.workspace_dir || ""),
    });
    terminalText = "Finished";
  } else {
    terminalText = String(t.status || "");
  }

  const existingBtnsByKey = new Map();
  Array.from(refs.actions.children).forEach((child) => {
    if (child.tagName === "BUTTON") {
      const fk = child.getAttribute("data-focus-key") || "";
      if (fk) existingBtnsByKey.set(fk, child);
    }
  });

  const orderedActionNodes = [];
  for (const spec of desiredButtons) {
    let btn = existingBtnsByKey.get(spec.focusKey);
    if (btn) {
      existingBtnsByKey.delete(spec.focusKey);
    } else {
      btn = document.createElement("button");
      btn.type = "button";
    }
    if (btn.className !== spec.className) btn.className = spec.className;
    btn.setAttribute("data-id", tid);
    btn.setAttribute("data-focus-key", spec.focusKey);
    if (spec.ws !== undefined) {
      btn.setAttribute("data-ws", spec.ws);
    }
    if (spec.title) {
      if (btn.title !== spec.title) btn.title = spec.title;
    } else if (btn.title) {
      btn.title = "";
    }
    const isBusy = btn.getAttribute("aria-busy") === "true";
    if (!isBusy) {
      if (btn.textContent !== spec.label) btn.textContent = spec.label;
      btn.setAttribute("aria-label", _formatCoworkTaskAriaLabel(spec.label, taskTitle, tid));
    }
    orderedActionNodes.push(btn);
  }

  // Remove obsolete action buttons
  existingBtnsByKey.forEach((staleBtn) => {
    if (staleBtn.parentNode) staleBtn.parentNode.removeChild(staleBtn);
  });

  // Manage trailing terminal status text span
  if (terminalText) {
    if (!refs.terminalLabel) {
      refs.terminalLabel = document.createElement("span");
      refs.terminalLabel.className = "text-xs text-muted cowork-task-terminal-label";
    }
    if (refs.terminalLabel.textContent !== terminalText) refs.terminalLabel.textContent = terminalText;
    orderedActionNodes.push(refs.terminalLabel);
  } else if (refs.terminalLabel) {
    if (refs.terminalLabel.parentNode) refs.terminalLabel.parentNode.removeChild(refs.terminalLabel);
    refs.terminalLabel = null;
  }

  _syncElementOrder(refs.actions, orderedActionNodes);
}

export async function loadCoworkTasks() {
  const tasksTable = document.getElementById("cowork-tasks-table");
  if (!tasksTable) return;

  _bindCoworkTasksDelegatedEvents(tasksTable);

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

  const focusSnapshot = captureActiveRunsFocusState(tasksTable, ".cowork-task-row", "data-task-id");

  if (Array.isArray(data.tasks) && data.tasks.length > 0) {
    data.tasks.forEach((t) => {
      if (t && t.task_id) {
        _coworkTasksById.set(String(t.task_id), t);
      }
    });

    // Remove any non-row children (e.g., prior renderPanelErrorState banner)
    const existingRowsById = new Map();
    Array.from(tasksTable.children).forEach((child) => {
      if (child.classList && child.classList.contains("cowork-task-row") && child._refs) {
        const key = child.getAttribute("data-task-id") || "";
        if (key && !existingRowsById.has(key)) {
          existingRowsById.set(key, child);
          return;
        }
      }
      if (child.parentNode) child.parentNode.removeChild(child);
    });

    const orderedRows = [];
    for (const t of data.tasks) {
      const tid = String(t.task_id ?? "");
      let row = existingRowsById.get(tid);
      if (row) {
        existingRowsById.delete(tid);
      } else {
        row = _createCoworkTaskRow(tid);
      }
      _reconcileCoworkTaskRow(row, t);
      orderedRows.push(row);
    }

    existingRowsById.forEach((staleRow) => {
      if (staleRow.parentNode) staleRow.parentNode.removeChild(staleRow);
    });

    _syncElementOrder(tasksTable, orderedRows);
  } else {
    _clearContainerChildren(tasksTable);
  }

  restoreActiveRunsFocusState(tasksTable, focusSnapshot, ".cowork-task-row", "data-task-id");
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
