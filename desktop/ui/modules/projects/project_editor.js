// HUGUR Studio ES Module: projects/project_editor.js
import {
  SVG_ICONS,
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
  fileTreeContainer,
  projectEditorState,
  teamTargetProjNote,
} from "../client/bridge.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import {
  API_BASE,
  currentOpenFile,
  setCurrentOpenFile,
  uiActionHandlers,
  escapeHtml,
} from "../state/store.js";
import { showPaiConfirm, showPaiModal } from "../ui/modals.js";
const _projectsProjectEditorHooks = {};
export function registerProjectEditorHooks(hooks = {}) {
  Object.assign(_projectsProjectEditorHooks, hooks);
}
export function assertProjectEditorHooksRegistered() {
  const missing = ["activateProject", "get_activeProjectName", "get_activeProjectPath", "loadProjects", "pathsMatch"].filter((k) => typeof _projectsProjectEditorHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[projects/project_editor] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let activeProjectFiles = [];
export let activeProjectFilesPath = "";
export let lastAnnouncedEditorState = "";
export let projectEditorLoadSeq = 0;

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
      await (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.loadProjects === "function" ? _projectsProjectEditorHooks.loadProjects : globalThis.loadProjects)();
    }
  } catch (err) {
    showToast(`Delete error: ${err.message}`, "error");
  }
}

export function updateActiveProjectUI() {
  const headerProjControl = document.getElementById("header-project-control");
  const headerProjSelect = document.getElementById("header-project-select");
  const clearProjBtn = document.getElementById("btn-header-clear-project");

  if ((typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath) && (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName)) {
    const fullTooltip = `Active Project: ${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName)} (${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath)})`;
    if (chatProjectBanner) {
      chatProjectBanner.classList.remove("hidden");
    }
    if (chatProjectName) {
      chatProjectName.textContent = (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName);
    }
    if (chatProjectPath) {
      chatProjectPath.textContent = (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath);
    }
    if (headerProjControl) {
      headerProjControl.title = fullTooltip;
    }
    if (headerProjSelect) {
      headerProjSelect.title = fullTooltip;
    }
    if (clearProjBtn) {
      clearProjBtn.classList.remove("hidden");
      clearProjBtn.title = `Detach ${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName)} (${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath)})`;
      clearProjBtn.setAttribute("aria-label", `Detach active project ${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName)}`);
    }
    if (teamTargetProjNote) {
      teamTargetProjNote.textContent = `Target: ${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName)} (${(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath)})`;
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
  if (typeof uiActionHandlers.populateCoworkRunComposerSelectors === "function") {
    uiActionHandlers.populateCoworkRunComposerSelectors();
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
    (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath) &&
    (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(projectEditorState.projectPath, (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath))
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
  if (!(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath) || !(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(targetProjectPath, (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath))) {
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
      (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(projectEditorState.projectPath, targetProjectPath) &&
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
  const projectLabel = (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectName === "function" ? _projectsProjectEditorHooks.get_activeProjectName() : globalThis.activeProjectName) || projectEditorState.projectPath || "this workspace";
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
  if ((typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(activeProjectFilesPath, folderPath) && activeProjectFiles.length > 0) {
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/projects/files?path=${encodeURIComponent(folderPath)}`);
    const data = await res.json();
    if (res.ok && data && data.success && Array.isArray(data.files) && (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(folderPath, (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath))) {
      activeProjectFiles = data.files
        .map((f) => (typeof f === "string" ? f : (f.relative_path || f.name || "")))
        .filter(Boolean);
      activeProjectFilesPath = folderPath;
    }
  } catch { /* ignore */ }
}

export async function openDeliverableProjectFile(projPath, filePath) {
  const targetProject = projPath || (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath);
  switchTab("projects");
  if (!filePath) return false;
  if (targetProject && !(typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(targetProject, (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath))) {
    const activated = await (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.activateProject === "function" ? _projectsProjectEditorHooks.activateProject : globalThis.activateProject)(targetProject);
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
      if ((typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(folderPath, (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.get_activeProjectPath === "function" ? _projectsProjectEditorHooks.get_activeProjectPath() : globalThis.activeProjectPath))) {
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
  const openEditorFile = typeof projectEditorState !== "undefined" ? projectEditorState.filePath : (currentOpenFile || "");
  const openEditorProj = typeof projectEditorState !== "undefined" ? projectEditorState.projectPath : "";

  files.forEach((f) => {
    const relPath = typeof f === "string" ? f : (f.relative_path || f.name);
    const displayName = typeof f === "string" ? f : (f.relative_path || f.name);
    const projectMatches =
      !openEditorProj ||
      (typeof (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch) === "function" ? (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(basePath, openEditorProj) : basePath === openEditorProj);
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
  const samePath = (a, b) => (typeof (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch) === "function" ? (typeof _projectsProjectEditorHooks !== "undefined" && typeof _projectsProjectEditorHooks.pathsMatch === "function" ? _projectsProjectEditorHooks.pathsMatch : globalThis.pathsMatch)(a, b) : a === b);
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
  } else {
    if (typeof setCurrentOpenFile === "function") setCurrentOpenFile(relFile);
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

// Cross-module state setters
export function __set_activeProjectFiles(v) {
  activeProjectFiles = v;
}
export function __set_activeProjectFilesPath(v) {
  activeProjectFilesPath = v;
}
export function __set_lastAnnouncedEditorState(v) {
  lastAnnouncedEditorState = v;
}
export function __set_projectEditorLoadSeq(v) {
  projectEditorLoadSeq = v;
}
