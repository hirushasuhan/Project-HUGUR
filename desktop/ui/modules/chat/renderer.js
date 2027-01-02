// HUGUR Studio ES Module: chat/renderer.js
import { isSessionGenerating, saveChatSessions } from "./bulk_select.js";
import { loadPromptTemplates } from "./compare.js";
import {
  __set_lastSentPrompt,
  _applyAsyncHistoryMarkdownHtml,
  _historyRenderGen,
  _observeHistoryBodyForHydration,
  activeDagState,
  activeSessionId,
  applyTurnMetaAttributes,
  bindVersionSwitcher,
  cloneOrSplitChatSession,
  deleteTurnId,
  ensureMessageId,
  enterAssistantMessageEditMode,
  forkFromTurnId,
  getActiveAssistantVersion,
  lastSentPrompt,
  loadSessionMessages,
  normalizeAssistantVersions,
  rebuildChatHistoryFromSession,
  regenerateAssistantMessage,
  renderAssistantSessionRecord,
  renderDagVersionSwitcherHtml,
  syncRecordTopLevelFromVersion,
} from "./dag_branches.js";
import { _getStreamingMarkdownClient, dispatchChatRequest, renderHybridContentIntoContainer, resetStreamingContainerState } from "./dispatcher.js";
import {
  _activeReadAloud,
  formatAudioSpeedLabel,
  getAudioSettings,
  saveAudioSettings,
  toggleReadAloudForMessage,
} from "./folders.js";
import {
  attachFollowupChipHandlers,
  buildFollowupChipsHtml,
  formatBytes,
  formatTokenCount,
  getAttachmentThumbnailUrl,
  getAttachmentTokenEstimate,
  getAttachmentTypeIconSvg,
  getFollowUpPrefs,
  getTruncationShortLabel,
  hydrateAttachmentThumbnailsInContainer,
  registerRenderedAttachmentForPreview,
} from "./followups.js";
import { continueAssistantMessageInPlace, stopCurrentChatGeneration } from "./generation.js";
import {
  extractStructuredJsonFromReply,
  getActiveSessionObj,
  normalizeContextOverflowPolicy,
  persistActiveSessionInferenceParams,
  setParamsInspectorOpen,
  syncParamsInspectorFromSession,
} from "./inference_params.js";
import {
  BridgeConnectionStore,
  SVG_ICONS,
  _scrollMessagesListToBottom,
  btnBrowseProjFolder,
  btnCloseProjectsWorkspacesDrawer,
  btnEmptyBrowseFolder,
  btnNewFile,
  btnRefreshFiles,
  btnRetryOpenFile,
  btnSaveFile,
  btnToggleFileTree,
  btnToggleProjectsWorkspacesDrawer,
  btnToggleProjectsWorkspacesLabel,
  chatForm,
  chatInput,
  codeEditorTextarea,
  createProjectForm,
  editorSplitBody,
  fetchBridgeJson,
  fileTreeContainer,
  formatPanelErrorMessage,
  headerProjectSelect,
  messagesList,
  projNameInput,
  projPathInput,
  projectEditorState,
  projectsListContainer,
  projectsWorkspacesDrawer,
  projectsWorkspacesDrawerBackdrop,
  renderPanelErrorState,
  savedProjectsCount,
} from "../client/bridge.js";
import { renderAccessibleIconButtonHtml, showToast } from "../client/lifecycle.js";
import { onDomReady } from "../compat/globals.js";
import { activeModel, syncChatOptionsUI } from "../models/hardware_fit.js";
import { DisclosureOverlayController } from "../models/model_hub.js";
import { invalidateSkillsCache, openSkillDistillModal } from "../office/virtual_office.js";
import {
  TrustStateStore,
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
  openDeliverableProjectFile,
  openProjectFile,
  projectEditorLoadSeq,
  resetProjectEditorState,
  saveCurrentProjectFile,
  showPaiModal,
  showPaiPrompt,
  syncProjectEditorUI,
  updateActiveProjectUI,
} from "../security/trust_drawer.js";
import {
  copyToClipboard,
  escapeHtml,
  formatMarkdown,
  regeneratePrompt,
  renderRichVisualCard,
} from "../settings/updater_controller.js";
import { API_BASE, currentOpenFile, sanitizeImageDataUrl, sanitizeUrl } from "../state/store.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";
import { chatSessions } from "./history_db.js";

export let activeProjectName = "";
export let activeProjectPath = "";
export let chatHistory = [];
export let projectsData = { active_project: "", projects: [] };


// -----------------------------------------------------------------------------
// Message Rendering, Editing & Regeneration
// -----------------------------------------------------------------------------
export function renderAttachmentsHtml(attachments = []) {
  if (!attachments || attachments.length === 0) return "";
  return `
    <div class="msg-attachments-row">
      ${attachments.map((att) => {
        const estTok = getAttachmentTokenEstimate(att);
        const thumbUrl = getAttachmentThumbnailUrl(att);
        const isImg = att.type === "image" || Boolean(thumbUrl);
        const previewKey = typeof registerRenderedAttachmentForPreview === "function"
          ? registerRenderedAttachmentForPreview(att)
          : "";

        if (isImg) {
          const thumbEl = thumbUrl
            ? `<img class="msg-att-image-thumb" src="${thumbUrl}" alt="${escapeHtml(att.name)}" />`
            : (att.thumbnail_url && att.attachment_id
              ? `<img class="msg-att-image-thumb" alt="${escapeHtml(att.name)}" data-att-thumb-id="${escapeHtml(att.attachment_id)}" src="" />`
              : `<div class="msg-att-image-placeholder">${getAttachmentTypeIconSvg(att)}</div>`);
          const subText = (att.source === "paste" || att.source === "pasted") ? "Pasted screenshot" : "Attached image";
          return `
            <button type="button" class="msg-att-image-card" data-action="preview-history-attachment" data-att-preview-key="${escapeHtml(previewKey)}" title="Preview ${escapeHtml(att.name)} (${escapeHtml(att.size_str || formatBytes(att.size))})" aria-label="Preview ${escapeHtml(att.name)}">
              ${thumbEl}
              <div class="msg-att-image-info">
                <div class="msg-att-image-title">${escapeHtml(att.name)} &middot; ${formatTokenCount(estTok)} tokens</div>
                <div class="msg-att-image-sub">${subText}</div>
              </div>
            </button>
          `;
        }

        const truncLabel = getTruncationShortLabel(att);
        const truncBadge = att.truncated
          ? `<span class="att-trunc-badge" title="${escapeHtml(att.truncation_reason || "Attachment content was truncated")}">${escapeHtml(truncLabel)}</span>`
          : "";
        const modeTag = att.fit_mode === "auto_chunk" ? `<span class="msg-att-mode-tag">&middot; Smart excerpts</span>` : "";
        return `
          <button type="button" class="msg-att-badge" data-action="preview-history-attachment" data-att-preview-key="${escapeHtml(previewKey)}" title="Preview ${escapeHtml(att.name)} (${escapeHtml(att.size_str || formatBytes(att.size))}${att.truncation_reason ? " — " + escapeHtml(att.truncation_reason) : ""})" aria-label="Preview ${escapeHtml(att.name)}">
            ${getAttachmentTypeIconSvg(att)}
            <span>${escapeHtml(att.name)}</span>
            <span class="msg-att-meta">&middot; ${formatTokenCount(estTok)} tokens</span>
            ${modeTag}
            ${truncBadge}
          </button>
        `;
      }).join("")}
    </div>
  `;
}

export function bindUserMessageActions(msg, text, attachments = [], turnMeta = null, options = {}) {
  const btnCopy = msg.querySelector(".btn-copy-msg");
  if (btnCopy) {
    btnCopy.addEventListener("click", () => copyToClipboard(text, btnCopy));
  }
  const btnEdit = msg.querySelector(".btn-edit-msg");
  if (btnEdit) {
    btnEdit.addEventListener("click", () => enterUserMessageEditMode(msg, attachments));
  }
  const btnFork = msg.querySelector(".btn-fork-msg");
  if (btnFork) {
    btnFork.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      forkFromTurnId(tid, text);
    });
  }
  const btnSplit = msg.querySelector(".btn-split-msg");
  if (btnSplit) {
    btnSplit.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      const sessionMsgId =
        msg.getAttribute("data-session-msg-id") ||
        (msg.dataset && msg.dataset.sessionMsgId) ||
        (options && options.sessionMsgId) ||
        (options && options.sessionMsgRef && options.sessionMsgRef.id) ||
        "";
      cloneOrSplitChatSession(activeSessionId, {
        upToTurnId: tid || null,
        messageEl: msg,
        sessionMsgRef: (options && options.sessionMsgRef) || null,
        sessionMsgId: sessionMsgId || null,
      });
    });
  }
  const btnDelete = msg.querySelector(".btn-delete-msg");
  if (btnDelete) {
    btnDelete.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      deleteTurnId(tid, msg);
    });
  }
  bindVersionSwitcher(msg, turnMeta);
}

export function appendUserMessage(text, attachments = [], turnMeta = null, options = {}) {
  messagesList?.querySelector(".starter-prompts-grid")?.remove();
  const msg = document.createElement("div");
  msg.className = "message user";
  msg.setAttribute("data-raw-prompt", text);
  const resolvedSessionMsgId =
    (options && options.sessionMsgId) ||
    (options && options.sessionMsgRef && options.sessionMsgRef.id) ||
    "";
  if (resolvedSessionMsgId) {
    msg.dataset.sessionMsgId = String(resolvedSessionMsgId);
  }
  if (turnMeta) {
    applyTurnMetaAttributes(msg, turnMeta);
  } else {
    msg.setAttribute("data-parent-turn-id", "");
    msg.setAttribute("data-edited", "false");
    msg.setAttribute("data-sibling-sig", "");
  }

  let attachmentsHtml = renderAttachmentsHtml(attachments);
  const versionSwitcherHtml = renderDagVersionSwitcherHtml(turnMeta);

  msg.innerHTML = `
    <div class="msg-header">
      <span class="avatar-badge">YOU</span>
      <span class="msg-author">User</span>
      <span class="msg-time">${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
      ${versionSwitcherHtml}
      <div class="msg-actions">
        <button type="button" class="btn-msg-action btn-edit-msg" title="Edit this instruction and create a new version">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg>
          <span>Edit</span>
        </button>
        <button type="button" class="btn-msg-action btn-copy-msg" title="Copy instruction to clipboard">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
          <span>Copy</span>
        </button>
        <button type="button" class="btn-msg-action btn-fork-msg" title="Fork a new branch from this turn">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="6" y1="3" x2="6" y2="15"></line><circle cx="18" cy="6" r="3"></circle><circle cx="6" cy="18" r="3"></circle><path d="M18 9a9 9 0 0 1-9 9"></path></svg>
          <span>Fork</span>
        </button>
        <button type="button" class="btn-msg-action btn-split-msg" title="Split history up to this turn into a new chat">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"></rect><line x1="12" y1="3" x2="12" y2="21"></line></svg>
          <span>Split</span>
        </button>
        <button type="button" class="btn-msg-action btn-delete-msg" title="Delete only this turn">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          <span>Delete</span>
        </button>
      </div>
    </div>
    <div class="msg-body">
      ${attachmentsHtml}
      <div class="user-msg-content">
        <p class="user-msg-text">${escapeHtml(text)}</p>
      </div>
    </div>
  `;
  bindUserMessageActions(msg, text, attachments, turnMeta, {
    sessionMsgRef: (options && options.sessionMsgRef) || null,
    sessionMsgId: resolvedSessionMsgId || null,
  });
  hydrateAttachmentThumbnailsInContainer(msg, attachments);
  const targetContainer = (options && options.container) || messagesList;
  targetContainer.appendChild(msg);
  if (!(options && options.skipScroll) && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
  return msg;
}

export function enterUserMessageEditMode(msg, attachments = []) {
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before editing", "info");
    return;
  }
  const bodyEl = msg.querySelector(".msg-body");
  if (!bodyEl || bodyEl.querySelector(".user-msg-edit-container")) return;

  const currentPrompt = msg.getAttribute("data-raw-prompt") || msg.querySelector(".user-msg-text")?.innerText || "";
  const attachmentsHtml = renderAttachmentsHtml(attachments);

  bodyEl.innerHTML = `
    ${attachmentsHtml}
    <div class="user-msg-edit-container">
      <textarea class="edit-msg-textarea" rows="2" placeholder="Edit instruction...">${escapeHtml(currentPrompt)}</textarea>
      <div class="edit-msg-footer">
        <span class="edit-shortcut-hint">Esc to cancel • Ctrl+Enter to save & regenerate</span>
        <div class="edit-btn-group">
          <button type="button" class="btn-edit-cancel">Cancel</button>
          <button type="button" class="btn-edit-submit">Update & Regenerate</button>
        </div>
      </div>
    </div>
  `;

  const textarea = bodyEl.querySelector(".edit-msg-textarea");
  const btnCancel = bodyEl.querySelector(".btn-edit-cancel");
  const btnSubmit = bodyEl.querySelector(".btn-edit-submit");

  if (textarea) {
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    textarea.style.height = "auto";
    textarea.style.height = Math.max(65, textarea.scrollHeight) + "px";
    textarea.addEventListener("input", () => {
      textarea.style.height = "auto";
      textarea.style.height = Math.max(65, textarea.scrollHeight) + "px";
    });
  }

  function cancelEdit() {
    bodyEl.innerHTML = `
      ${attachmentsHtml}
      <div class="user-msg-content">
        <p class="user-msg-text">${escapeHtml(currentPrompt)}</p>
      </div>
    `;
    bindUserMessageActions(msg, currentPrompt, attachments);
  }

  function submitEdit() {
    const newText = (textarea?.value || "").trim();
    if (!newText) {
      showToast("Please enter an instruction", "warning");
      return;
    }
    executeEditAndRegenerate(msg, newText, attachments);
  }

  btnCancel?.addEventListener("click", cancelEdit);
  btnSubmit?.addEventListener("click", submitEdit);

  textarea?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      cancelEdit();
    } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submitEdit();
    }
  });
}

export function executeEditAndRegenerate(userMsgEl, newPrompt, attachments = []) {
  if (isSessionGenerating(activeSessionId)) {
    stopCurrentChatGeneration();
  }

  const editedTurnId = userMsgEl.getAttribute("data-turn-id") || "";
  const rawParentTurnId = userMsgEl.getAttribute("data-parent-turn-id");
  const parentTurnId = rawParentTurnId ? rawParentTurnId : null;

  // Compute non-destructive ancestor history strictly prior to this user turn
  let ancestorHistory = [];
  if (editedTurnId && Array.isArray(activeDagState.activePath) && activeDagState.activePath.length > 0) {
    const idx = activeDagState.activePath.findIndex((t) => t.turn_id === editedTurnId);
    if (idx > 0) {
      ancestorHistory = activeDagState.activePath
        .slice(0, idx)
        .map((t) => ({ role: t.role, content: t.content || "" }));
    }
  } else {
    const priorEls = [];
    let prev = userMsgEl.previousElementSibling;
    while (prev) {
      if (prev.classList.contains("message") && !prev.classList.contains("welcome")) {
        priorEls.unshift(prev);
      }
      prev = prev.previousElementSibling;
    }
    ancestorHistory = priorEls
      .map((el) => {
        if (el.classList.contains("user")) {
          return { role: "user", content: el.getAttribute("data-raw-prompt") || el.querySelector(".user-msg-text")?.innerText || "" };
        }
        return { role: "assistant", content: el.getAttribute("data-raw-content") || el.querySelector(".msg-body")?.innerText || "" };
      })
      .filter((m) => m.content);
  }

  // 1. Update this user message preview in DOM (prior sibling remains preserved in backend ConversationDAG)
  userMsgEl.setAttribute("data-raw-prompt", newPrompt);
  userMsgEl.removeAttribute("data-turn-id");
  userMsgEl.setAttribute("data-sibling-sig", "");
  const attachmentsHtml = renderAttachmentsHtml(attachments);
  userMsgEl.querySelector(".msg-body").innerHTML = `
    ${attachmentsHtml}
    <div class="user-msg-content">
      <p class="user-msg-text">${escapeHtml(newPrompt)}</p>
    </div>
  `;
  bindUserMessageActions(userMsgEl, newPrompt, attachments);
  hydrateAttachmentThumbnailsInContainer(userMsgEl, attachments);

  // 2. Visually hide/clear downstream nodes for the new branch view while generating
  const canUnmount = !!(window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function");
  let nextEl = userMsgEl.nextElementSibling;
  while (nextEl) {
    const toRemove = nextEl;
    nextEl = nextEl.nextElementSibling;
    if (canUnmount) {
      window.HugurOpenUIHost.unmountContainer(toRemove);
    }
    toRemove.remove();
  }

  chatHistory = [...ancestorHistory];

  // 3. Create new Assistant placeholder
  const isTeam = false;
  const botMsgId = "msg-" + Date.now();
  appendAssistantPlaceholder(botMsgId, isTeam);

  // 4. Build user record & dispatch non-destructively with explicit parent_turn_id
  const userMsgRecord = {
    role: "user",
    text: newPrompt,
    attachments: attachments,
    parent_turn_id: parentTurnId,
    timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  };

  __set_lastSentPrompt(newPrompt);
  dispatchChatRequest(newPrompt, botMsgId, attachments, userMsgRecord, isTeam, {
    parentTurnId,
    hasExplicitParent: true,
    topicId: activeDagState.activeTopicId || "",
  });
}

export function resetAssistantBubbleToLoading(id, isTeam = false) {
  const msg = document.getElementById(id);
  if (!msg) return null;
  msg.classList.remove("msg-error-card");
  const body = msg.querySelector(".msg-body");
  if (!body) return msg;
  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(body);
  }
  const statusNote = isTeam ? "Reviewing codebase, planning WBS & synthesizing code..." : "Regenerating response...";
  body.className = "msg-body loading-indicator";
  body.innerHTML = `
    <div class="loading-status-line">
      <span class="dot-flashing"></span>
      <span class="status-note-text">${statusNote}</span>
    </div>
    <button type="button" class="btn-cancel-generating" id="btn-cancel-${id}" title="Stop generation (Cancel)">
      <svg viewBox="0 0 24 24" width="12" height="12" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1.5"></rect></svg>
      <span>Stop</span>
    </button>
  `;
  const btnCancel = body.querySelector(".btn-cancel-generating");
  if (btnCancel) {
    btnCancel.addEventListener("click", () => stopCurrentChatGeneration());
  }
  return msg;
}

export function appendAssistantPlaceholder(id, isTeam = false, options = {}) {
  const msg = document.createElement("div");
  msg.className = "message assistant";
  msg.id = id;
  const title = isTeam ? "Autonomous AI Team (4 Roles)" : "HUGUR Assistant";
  const badge = isTeam ? "TEAM" : "HUGUR";
  const statusNote = isTeam ? "Reviewing codebase, building task plan & writing code..." : "Thinking & grounding...";

  msg.innerHTML = `
    <div class="msg-header">
      <span class="avatar-badge">${badge}</span>
      <span class="msg-author">${title}</span>
      <span class="msg-time">${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
    </div>
    <div class="msg-body loading-indicator">
      <div class="loading-status-line">
        <span class="dot-flashing"></span>
        <span class="status-note-text">${statusNote}</span>
      </div>
      <button type="button" class="btn-cancel-generating" id="btn-cancel-${id}" title="Stop generation (Cancel)">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1.5"></rect></svg>
        <span>Stop</span>
      </button>
    </div>
  `;
  const btnCancel = msg.querySelector(".btn-cancel-generating");
  if (btnCancel) {
    btnCancel.addEventListener("click", () => stopCurrentChatGeneration());
  }
  const targetContainer = (options && options.container) || messagesList;
  targetContainer.appendChild(msg);
  if (!(options && options.skipScroll) && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
  return msg;
}

let _interactiveDockSubmitFn = null;

export function hideChatInteractiveDock() {
  const dock = document.getElementById("chat-interactive-dock");
  if (dock) dock.classList.add("hidden");
  _interactiveDockSubmitFn = null;
}

export function initChatInteractiveDock() {
  const dock = document.getElementById("chat-interactive-dock");
  const dismissBtn = document.getElementById("cid-dismiss-btn");
  const form = document.getElementById("cid-custom-form");
  const input = document.getElementById("cid-custom-input");
  if (!dock || dock._wired) return;
  dock._wired = true;

  dismissBtn?.addEventListener("click", hideChatInteractiveDock);
  form?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = (input?.value || "").trim();
    if (!val || typeof _interactiveDockSubmitFn !== "function") return;
    await _interactiveDockSubmitFn(val);
  });
}

export function showChatQuestionDock(questionObj) {
  if (!questionObj || !questionObj.question) return;
  initChatInteractiveDock();
  const dock = document.getElementById("chat-interactive-dock");
  const badge = document.getElementById("cid-badge");
  const title = document.getElementById("cid-title");
  const sub = document.getElementById("cid-subtitle");
  const safetyBanner = document.getElementById("cid-safety");
  const cmdPre = document.getElementById("cid-command-preview");
  const optList = document.getElementById("cid-options-list");
  const input = document.getElementById("cid-custom-input");
  const submitBtn = document.getElementById("cid-custom-submit");
  if (!dock || !optList) return;

  dock.classList.remove("permission-mode");
  if (badge) badge.textContent = "Question";
  if (title) title.textContent = questionObj.question;
  if (sub) {
    sub.textContent = "Select one of the suggested answers below or type a custom response.";
    sub.classList.remove("hidden");
  }
  if (safetyBanner) {
    safetyBanner.textContent = "";
    safetyBanner.classList.add("hidden");
  }
  cmdPre?.classList.add("hidden");
  if (input) {
    input.value = "";
    input.placeholder = "Or enter your own custom answer...";
  }
  if (submitBtn) submitBtn.textContent = "Send Answer";

  const sendReplyText = (replyVal) => {
    hideChatInteractiveDock();
    if (chatInput) {
      chatInput.value = replyVal;
      chatForm?.requestSubmit();
    }
  };
  _interactiveDockSubmitFn = async (customText) => sendReplyText(customText);

  optList.innerHTML = "";
  const opts = Array.isArray(questionObj.options) ? questionObj.options : [];
  opts.forEach((optText, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cid-option-btn";
    btn.innerHTML = `<span class="cid-option-num">${idx + 1}.</span><span>${escapeHtml(optText)}</span>`;
    btn.addEventListener("click", () => sendReplyText(optText));
    optList.appendChild(btn);
  });

  dock.classList.remove("hidden");
  input?.focus();
}

export function wireDevServerStopButtons(containerEl) {
  if (!containerEl) return;
  containerEl.querySelectorAll(".btn-stop-dev-server").forEach((btn) => {
    if (btn._wired) return;
    btn._wired = true;
    btn.addEventListener("click", async () => {
      const sid = btn.getAttribute("data-server-id") || "";
      if (!sid) return;
      btn.disabled = true;
      btn.textContent = "Stopping...";
      try {
        const res = await fetch(`${API_BASE}/api/desktop/stop_dev_server`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ server_id: sid }),
        });
        const d = await res.json();
        showToast(d.summary || d.error || "Dev server stopped", d.success ? "success" : "warning");
        btn.textContent = d.success ? "Stopped" : "Stop Failed";
      } catch (err) {
        showToast(`Failed to stop server: ${err.message}`, "error");
        btn.disabled = false;
        btn.textContent = "Stop Server";
      }
    });
  });

  containerEl.querySelectorAll(".btn-open-dev-preview").forEach((btn) => {
    if (btn._wired) return;
    btn._wired = true;
    btn.addEventListener("click", async () => {
      const targetUrl = btn.getAttribute("data-url") || "";
      const projDir = btn.getAttribute("data-cwd") || activeProjectPath || "";
      btn.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/desktop/open_preview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: targetUrl, project_dir: targetUrl ? "" : projDir, open_browser: true, inspect: true }),
        });
        const d = await res.json();
        if (d.success && d.url) {
          showToast(`Opened preview at ${d.url}`, "success", "Web Preview");
        } else {
          showToast(d.error || "Could not open web preview", "warning");
        }
      } catch (err) {
        showToast(`Preview failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });
  });

  containerEl.querySelectorAll(".btn-refresh-dev-preview").forEach((btn) => {
    if (btn._wired) return;
    btn._wired = true;
    btn.addEventListener("click", async () => {
      const sid = btn.getAttribute("data-server-id") || "";
      if (!sid) return;
      btn.disabled = true;
      btn.textContent = "Checking...";
      try {
        const res = await fetch(`${API_BASE}/api/desktop/dev_server_status?server_id=${encodeURIComponent(sid)}`);
        const d = await res.json();
        const card = btn.closest(".hugur-visual-card");
        if (d.success && d.url && card) {
          const linkRow = card.querySelector(".dev-server-url-slot");
          if (linkRow) {
            const safeU = sanitizeUrl(d.url);
            linkRow.innerHTML = `<button type="button" class="btn btn-primary btn-xs btn-open-dev-preview" data-url="${escapeHtml(safeU)}">Open ${escapeHtml(d.url)}</button>`;
            wireDevServerStopButtons(card);
          }
          showToast(`Server listening at ${d.url}`, "success", "Link Found");
        } else {
          showToast(d.running ? "Server still initializing port..." : "Server is not running.", "info");
        }
      } catch (err) {
        showToast(`Check failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Check Link";
      }
    });
  });
}

export function isResponseWorkflowWorthy(text, userPrompt = "", extra = {}) {
  if (extra && typeof extra.workflow_worthy === "boolean") {
    return extra.workflow_worthy;
  }
  const uTxt = String(userPrompt || "").trim();
  const aTxt = String(text || "").trim();
  if (!uTxt || !aTxt) return false;
  if (/^\s*(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|ayubowan|kohomada|thanks?|thank\s+you|ok|okay)\W*$/i.test(uTxt)) {
    return false;
  }
  const hasCodeFence = aTxt.includes("```") && aTxt.length >= 60;
  const hasToolTrace = Array.isArray(extra?.tool_trace) && extra.tool_trace.length > 0;
  const stepLines = aTxt.match(/^\s*(?:\d+[.)]|[-*]\s+\*\*Step)/gm) || [];
  const hasSteps = stepLines.length >= 2;
  const hasBuildOrFix = /\b(?:build|create|implement|design|refactor|fix|debug|deploy|configure|migrate|test|audit|workflow|script|api|schema|hadanna|hadamu|liyamu)\b/i.test(uTxt);
  const hasCli = /\b(?:python|pytest|unittest|cargo|npm|npx|git|docker|pip|uvicorn|fastapi|curl|powershell|SELECT\s+.+\s+FROM)\b/i.test(aTxt);
  if (/You are interacting with HUGUR AI Workstation/i.test(aTxt) && !hasCodeFence && !hasSteps) {
    return false;
  }
  return hasToolTrace || hasCodeFence || hasSteps || (hasCli && (hasBuildOrFix || aTxt.length >= 180));
}

export function renderVersionSwitcherHtml(sessionMsgRef) {
  if (!sessionMsgRef || !Array.isArray(sessionMsgRef.versions) || sessionMsgRef.versions.length <= 1) {
    return "";
  }
  const total = sessionMsgRef.versions.length;
  let idx = Number.isInteger(sessionMsgRef.activeVersionIndex) ? sessionMsgRef.activeVersionIndex : (total - 1);
  if (idx < 0) idx = 0;
  if (idx >= total) idx = total - 1;
  return `
    <div class="msg-version-switcher" role="group" aria-label="Response versions">
      <button type="button" class="btn-version-nav btn-version-prev" title="Previous version" aria-label="Previous version" ${idx <= 0 ? "disabled" : ""}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="15 18 9 12 15 6"></polyline></svg>
      </button>
      <span class="version-counter">${idx + 1} / ${total}</span>
      <button type="button" class="btn-version-nav btn-version-next" title="Next version" aria-label="Next version" ${idx >= total - 1 ? "disabled" : ""}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"></polyline></svg>
      </button>
    </div>
  `;
}

export function bindVersionSwitcherActions(body, botMsgId, sessionMsgRef) {
  if (!body || !sessionMsgRef || !Array.isArray(sessionMsgRef.versions) || sessionMsgRef.versions.length <= 1) return;
  const switchTo = (delta, triggerSelector) => {
    const total = sessionMsgRef.versions.length;
    const cur = Number.isInteger(sessionMsgRef.activeVersionIndex) ? sessionMsgRef.activeVersionIndex : (total - 1);
    const next = cur + delta;
    if (next < 0 || next >= total) return;
    sessionMsgRef.activeVersionIndex = next;
    syncRecordTopLevelFromVersion(sessionMsgRef, sessionMsgRef.versions[next]);
    saveChatSessions(activeSessionId);
    const curSes = chatSessions.find(s => s.id === activeSessionId);
    if (curSes) rebuildChatHistoryFromSession(curSes);
    renderAssistantSessionRecord(botMsgId, sessionMsgRef, { preserveScroll: true });
    const updatedMsgEl = typeof document !== "undefined" ? document.getElementById(botMsgId) : null;
    if (updatedMsgEl) {
      const preferredSel = triggerSelector || (delta < 0 ? ".btn-version-prev" : ".btn-version-next");
      const fallbackSel = preferredSel === ".btn-version-prev" ? ".btn-version-next" : ".btn-version-prev";
      const preferredBtn = updatedMsgEl.querySelector(preferredSel);
      const fallbackBtn = updatedMsgEl.querySelector(fallbackSel);
      const focusTarget =
        preferredBtn && !preferredBtn.disabled
          ? preferredBtn
          : fallbackBtn && !fallbackBtn.disabled
            ? fallbackBtn
            : null;
      if (focusTarget && typeof focusTarget.focus === "function") {
        focusTarget.focus();
      }
    }
    if (
      typeof window !== "undefined" &&
      window.HugurA11y &&
      typeof window.HugurA11y.announceStatus === "function"
    ) {
      window.HugurA11y.announceStatus(`Showing version ${next + 1} of ${total}`, { force: true });
    }
  };
  const btnPrev = body.querySelector(".btn-version-prev");
  const btnNext = body.querySelector(".btn-version-next");
  if (btnPrev) btnPrev.addEventListener("click", () => switchTo(-1, ".btn-version-prev"));
  if (btnNext) btnNext.addEventListener("click", () => switchTo(1, ".btn-version-next"));
}

let composerContextBarEventsBound = false;

export function formatInferenceTelemetry(telemetry) {
  if (!telemetry || typeof telemetry !== "object") return null;
  const parts = [];
  const tps = Number(telemetry.tokens_per_sec);
  if (Number.isFinite(tps) && tps > 0) {
    parts.push(`${tps.toFixed(1)} tok/s`);
  }
  const ttftMs = Number(telemetry.ttft_ms);
  if (Number.isFinite(ttftMs) && ttftMs > 0) {
    parts.push(`${(ttftMs / 1000).toFixed(2)}s TTFT`);
  }
  const compTok = Number(telemetry.completion_tokens);
  if (Number.isFinite(compTok) && compTok > 0) {
    parts.push(`${Math.round(compTok).toLocaleString()} tok`);
  }
  const totalMs = Number(telemetry.total_duration_ms);
  if (parts.length === 0 && Number.isFinite(totalMs) && totalMs > 0) {
    parts.push(`${(totalMs / 1000).toFixed(2)}s`);
  }
  if (parts.length === 0) return null;

  const tipParts = [];
  const promptTok = Number(telemetry.prompt_tokens);
  if (Number.isFinite(promptTok) && promptTok >= 0 && telemetry.prompt_tokens !== null && telemetry.prompt_tokens !== undefined) {
    tipParts.push(`Prompt: ${Math.round(promptTok).toLocaleString()} tok`);
  }
  const loadMs = Number(telemetry.load_duration_ms);
  if (Number.isFinite(loadMs) && loadMs > 0) {
    tipParts.push(`Load: ${(loadMs / 1000).toFixed(2)}s`);
  }
  if (Number.isFinite(totalMs) && totalMs > 0) {
    tipParts.push(`Total: ${(totalMs / 1000).toFixed(2)}s`);
  }
  if (telemetry.engine && telemetry.engine !== "unknown") {
    tipParts.push(`Engine: ${telemetry.engine}`);
  }
  if (telemetry.model) {
    tipParts.push(`Model: ${telemetry.model}`);
  }
  return {
    text: parts.join(" · "),
    tooltip: tipParts.length > 0 ? tipParts.join(" · ") : parts.join(" · "),
  };
}

export function formatContextSectionLabel(rawKey) {
  const cleaned = String(rawKey || "section")
    .replace(/[_-]+/g, " ")
    .trim();
  if (!cleaned) return "Section";
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

export function setComposerContextPopoverOpen(open, opts) {
  const bar = document.getElementById("composer-context-bar");
  const popover = document.getElementById("composer-context-popover");
  const btnSummary = document.getElementById("btn-composer-context-summary");
  const btnToggle = document.getElementById("btn-composer-context-breakdown");
  if (!bar || !popover) return;
  const shouldOpen = !!open;
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("composer-context-popover")) {
    if (shouldOpen) {
      DisclosureOverlayController.open("composer-context-popover", opts || {});
    } else {
      DisclosureOverlayController.close("composer-context-popover", opts || {});
    }
    return;
  }
  popover.classList.toggle("hidden", !shouldOpen);
  popover.setAttribute("aria-hidden", String(!shouldOpen));
  try { popover.inert = !shouldOpen; } catch { /* ignore */ }
  if (shouldOpen) {
    if (typeof popover.removeAttribute === "function") popover.removeAttribute("inert");
  } else {
    popover.setAttribute("inert", "");
  }
  bar.classList.toggle("popover-open", shouldOpen);
  if (btnSummary) btnSummary.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
  if (btnToggle) btnToggle.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
}

let _lastComposerCtxTelemetry = null;

export function _applyModelCtxUpdateToComposerBar(detail) {
  const nextCtx = Number(detail && detail.ctxSize);
  if (!Number.isFinite(nextCtx) || nextCtx <= 0) return;
  const fromParams = Boolean(detail && (detail.source === "params" || detail.exact));
  const targetModel = String((detail && detail.model) || "").trim().toLowerCase();
  const curModel = String(activeModel || "").trim().toLowerCase();
  if (!fromParams && targetModel && curModel && targetModel !== curModel) return;
  const roundedCtx = Math.round(nextCtx);
  const ctxSelect = document.getElementById("chat-param-num-ctx");
  if (!fromParams && ctxSelect && Array.from(ctxSelect.options || []).some((o) => Number(o.value) === roundedCtx)) {
    const prevVal = ctxSelect.value;
    if (prevVal !== "" && Number(prevVal) < roundedCtx) {
      ctxSelect.value = String(roundedCtx);
      if (typeof persistActiveSessionInferenceParams === "function") {
        persistActiveSessionInferenceParams({ num_ctx: roundedCtx });
      }
    }
  }
  const prev = (_lastComposerCtxTelemetry && typeof _lastComposerCtxTelemetry === "object")
    ? { ..._lastComposerCtxTelemetry }
    : {};
  const usedRaw = Number(prev.total_tokens_est);
  const used = Number.isFinite(usedRaw) && usedRaw >= 0 ? Math.round(usedRaw) : 0;
  const reserve = Math.max(256, Math.min(Math.max(512, Math.floor(roundedCtx / 3)), Math.floor(roundedCtx / 2)));
  const headroom = 512;
  const availInput = Math.max(256, roundedCtx - reserve - headroom);
  const updated = {
    ...prev,
    num_ctx: roundedCtx,
    total_tokens_est: used,
    reserved_output_tokens: reserve,
    context_headroom_tokens: headroom,
    available_input_tokens: availInput,
    utilization_pct: Math.min(100, (used / roundedCtx) * 100),
    context_length_exceeded: prev.overflow_policy === "stop_at_limit" ? used > availInput : false,
  };
  updateComposerContextBar(updated);
}

export function initComposerContextBarEvents() {
  if (
    typeof window !== "undefined" &&
    typeof window.addEventListener === "function" &&
    typeof document !== "undefined" &&
    document.documentElement &&
    document.documentElement.dataset &&
    !document.documentElement.dataset.hugurModelCtxBound
  ) {
    document.documentElement.dataset.hugurModelCtxBound = "1";
    window.addEventListener("hugur:model-ctx-updated", (ev) => {
      _applyModelCtxUpdateToComposerBar(ev && ev.detail);
    });
  }
  if (composerContextBarEventsBound) return;
  const bar = document.getElementById("composer-context-bar");
  const btnSummary = document.getElementById("btn-composer-context-summary");
  const btnToggle = document.getElementById("btn-composer-context-breakdown");
  if (!bar) return;
  composerContextBarEventsBound = true;

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("composer-context-popover", {
      panel: "#composer-context-popover",
      triggers: ["#btn-composer-context-summary", "#btn-composer-context-breakdown"],
      hiddenClass: "hidden",
      closeOnOutsideClick: true,
      outsideClickContainer: "#composer-context-bar",
      closeOnEscape: true,
      onOpen: () => {
        const b = document.getElementById("composer-context-bar");
        if (b) b.classList.add("popover-open");
      },
      onClose: () => {
        const b = document.getElementById("composer-context-bar");
        if (b) b.classList.remove("popover-open");
      },
    });
  }

  const toggleHandler = (e) => {
    e.stopPropagation();
    const popover = document.getElementById("composer-context-popover");
    if (!popover) return;
    setComposerContextPopoverOpen(popover.classList.contains("hidden"), { trigger: e.currentTarget });
  };
  if (btnSummary) btnSummary.addEventListener("click", toggleHandler);
  if (btnToggle) btnToggle.addEventListener("click", toggleHandler);
}

onDomReady(() => initComposerContextBarEvents());

let _composerOverflowBannerEventsBound = false;
let _dismissedOverflowBannerSig = "";
let _activeOverflowBannerNextPolicy = "stop_at_limit";

export function initComposerOverflowBannerEvents() {
  if (_composerOverflowBannerEventsBound) return;
  _composerOverflowBannerEventsBound = true;

  const switchBtn = document.getElementById("btn-composer-overflow-switch-policy");
  const openParamsBtn = document.getElementById("btn-composer-overflow-open-params");
  const dismissBtn = document.getElementById("btn-composer-overflow-dismiss");

  if (switchBtn) {
    switchBtn.addEventListener("click", () => {
      const nextPolicy = normalizeContextOverflowPolicy(_activeOverflowBannerNextPolicy);
      const merged = persistActiveSessionInferenceParams({
        context_overflow_policy: nextPolicy,
      });
      syncParamsInspectorFromSession(getActiveSessionObj() || { inferenceParams: merged });
      const labelMap = {
        truncate_middle: "Truncate middle",
        rolling_window: "Rolling window",
        stop_at_limit: "Stop at limit",
      };
      if (typeof showToast === "function") {
        showToast(
          `Context Overflow Policy switched to ${labelMap[merged.context_overflow_policy] || merged.context_overflow_policy}.`,
          "info"
        );
      }
      const banner = document.getElementById("composer-overflow-banner");
      if (banner) {
        if (banner.dataset) banner.dataset.lastAnnouncedOverflow = "";
        if (
          typeof window !== "undefined" &&
          window.HugurA11y &&
          typeof window.HugurA11y.hideBanner === "function"
        ) {
          window.HugurA11y.hideBanner(banner, {
            fallbacks: ["#btn-composer-context-summary", "#messages-list"],
          });
        } else {
          const active = typeof document !== "undefined" ? document.activeElement : null;
          if (active && (active === banner || (typeof banner.contains === "function" && banner.contains(active)))) {
            const input = document.getElementById("chat-input");
            if (input && !input.disabled && typeof input.focus === "function") {
              input.focus();
            }
          }
          banner.classList.add("hidden");
        }
      }
    });
  }

  if (openParamsBtn) {
    openParamsBtn.addEventListener("click", () => {
      setParamsInspectorOpen(true);
      const ctxSelect = document.getElementById("chat-param-num-ctx");
      if (ctxSelect && typeof ctxSelect.focus === "function") {
        ctxSelect.focus();
      }
    });
  }

  if (dismissBtn) {
    dismissBtn.addEventListener("click", () => {
      const banner = document.getElementById("composer-overflow-banner");
      if (banner) {
        _dismissedOverflowBannerSig = banner.dataset.overflowSig || "__dismissed__";
        if (banner.dataset) banner.dataset.lastAnnouncedOverflow = "";
        if (
          typeof window !== "undefined" &&
          window.HugurA11y &&
          typeof window.HugurA11y.hideBanner === "function"
        ) {
          window.HugurA11y.hideBanner(banner, {
            fallbacks: ["#btn-composer-context-summary", "#messages-list"],
            announce: "Context overflow warning dismissed.",
          });
        } else {
          const active = typeof document !== "undefined" ? document.activeElement : null;
          if (active && (active === banner || (typeof banner.contains === "function" && banner.contains(active)))) {
            const input = document.getElementById("chat-input");
            if (input && !input.disabled && typeof input.focus === "function") {
              input.focus();
            }
          }
          banner.classList.add("hidden");
        }
      }
    });
  }
}

export function updateComposerOverflowBanner(ctxTelemetry, options) {
  initComposerOverflowBannerEvents();
  const banner = document.getElementById("composer-overflow-banner");
  const textEl = document.getElementById("composer-overflow-banner-text");
  const switchBtn = document.getElementById("btn-composer-overflow-switch-policy");
  if (!banner || !textEl) return;

  const hideOverflowBanner = () => {
    if (banner.dataset) banner.dataset.lastAnnouncedOverflow = "";
    if (
      typeof window !== "undefined" &&
      window.HugurA11y &&
      typeof window.HugurA11y.hideBanner === "function"
    ) {
      window.HugurA11y.hideBanner(banner, {
        fallbacks: ["#btn-composer-context-summary", "#messages-list"],
      });
    } else {
      const active = typeof document !== "undefined" ? document.activeElement : null;
      if (active && (active === banner || (typeof banner.contains === "function" && banner.contains(active)))) {
        const input = document.getElementById("chat-input");
        if (input && !input.disabled && typeof input.focus === "function") {
          input.focus();
        }
      }
      banner.classList.add("hidden");
    }
  };

  const opts = options && typeof options === "object" ? options : {};
  const finishReason = String(opts.finishReason || "").trim().toLowerCase();

  if (!ctxTelemetry || typeof ctxTelemetry !== "object") {
    hideOverflowBanner();
    banner.dataset.overflowSig = "";
    return;
  }

  const compactedRaw = Number(ctxTelemetry.compacted_turns);
  const compacted = Number.isFinite(compactedRaw) && compactedRaw > 0 ? Math.round(compactedRaw) : 0;
  const droppedRaw = Number(ctxTelemetry.dropped_turns);
  const dropped = Number.isFinite(droppedRaw) && droppedRaw > 0 ? Math.round(droppedRaw) : 0;
  const exceeded = Boolean(ctxTelemetry.context_length_exceeded) || finishReason === "context_length_reached";
  const policy = normalizeContextOverflowPolicy(ctxTelemetry.overflow_policy);
  const numCtxRaw = Number(ctxTelemetry.num_ctx);
  const numCtxStr = Number.isFinite(numCtxRaw) && numCtxRaw > 0 ? Math.round(numCtxRaw).toLocaleString() : "";
  const totalTokRaw = Number(ctxTelemetry.total_tokens_est);
  const totalTokStr = Number.isFinite(totalTokRaw) && totalTokRaw > 0 ? Math.round(totalTokRaw).toLocaleString() : "";
  const inputBudgetRaw = Number(ctxTelemetry.available_input_tokens);
  const outputReserveRaw = Number(ctxTelemetry.reserved_output_tokens);
  const headroomRaw = Number(ctxTelemetry.context_headroom_tokens);
  const inputBudgetStr = Number.isFinite(inputBudgetRaw) && inputBudgetRaw > 0 ? Math.round(inputBudgetRaw).toLocaleString() : "";
  const outputReserveStr = Number.isFinite(outputReserveRaw) && outputReserveRaw > 0 ? Math.round(outputReserveRaw).toLocaleString() : "";
  const headroomStr = Number.isFinite(headroomRaw) && headroomRaw >= 0 ? Math.round(headroomRaw).toLocaleString() : "";
  const budgetDetail = inputBudgetStr && outputReserveStr && headroomStr
    ? `${totalTokStr || numCtxStr} > ${inputBudgetStr} input budget (${outputReserveStr} output + ${headroomStr} headroom reserved)`
    : "";

  const utilPctRaw = Number(ctxTelemetry.utilization_pct);
  const utilPct = Number.isFinite(utilPctRaw) ? utilPctRaw : (
    Number.isFinite(numCtxRaw) && numCtxRaw > 0 && Number.isFinite(totalTokRaw)
      ? (totalTokRaw / numCtxRaw) * 100
      : 0
  );

  if (!exceeded && compacted <= 0 && dropped <= 0) {
    hideOverflowBanner();
    banner.dataset.overflowSig = "";
    return;
  }
  // Do not warn "Context limit reached" when background phase-compaction ran
  // while the context window is still well below capacity (e.g. 49%).
  if (!exceeded && dropped <= 0 && utilPct < 85) {
    hideOverflowBanner();
    banner.dataset.overflowSig = "";
    return;
  }

  const sig = `${activeSessionId || ""}:${policy}:${compacted}:${dropped}:${exceeded ? 1 : 0}:${totalTokStr}:${numCtxStr}:${inputBudgetStr}`;
  banner.dataset.overflowSig = sig;
  if (_dismissedOverflowBannerSig && _dismissedOverflowBannerSig === sig) {
    hideOverflowBanner();
    return;
  }

  let message = "";
  let severity = "warning";
  let nextPolicy = "stop_at_limit";
  let nextPolicyLabel = "Switch to Stop at limit";

  if (exceeded && (policy === "stop_at_limit" || finishReason === "context_length_reached")) {
    severity = "danger";
    nextPolicy = "truncate_middle";
    nextPolicyLabel = "Switch to Truncate middle";
    message = numCtxStr
      ? `Stopped at context limit (${budgetDetail || `${totalTokStr || numCtxStr} / ${numCtxStr} tokens`}). Increase Context Length or switch policy to continue.`
      : "Stopped at context limit. Increase Context Length or switch policy to continue.";
  } else if (policy === "rolling_window" && dropped > 0) {
    const turnWord = dropped === 1 ? "turn" : "turns";
    message = numCtxStr
      ? `Rolling window: ${dropped} oldest ${turnWord} dropped to fit ${numCtxStr} tokens.`
      : `Rolling window: ${dropped} oldest ${turnWord} dropped to fit context budget.`;
  } else if (compacted > 0 || dropped > 0) {
    const parts = [];
    if (compacted > 0) {
      parts.push(`${compacted} middle ${compacted === 1 ? "turn" : "turns"} compacted`);
    }
    if (dropped > 0) {
      parts.push(`${dropped} ${dropped === 1 ? "turn" : "turns"} truncated`);
    }
    message = numCtxStr
      ? `Context limit reached: ${parts.join(" and ")} to fit ${numCtxStr} tokens.`
      : `Context limit reached: ${parts.join(" and ")}.`;
  } else if (exceeded) {
    severity = "danger";
    message = numCtxStr
      ? `Context budget exceeded (${budgetDetail || `${totalTokStr || numCtxStr} / ${numCtxStr} tokens`}).`
      : "Context budget exceeded.";
  }

  _activeOverflowBannerNextPolicy = nextPolicy;
  banner.setAttribute("data-severity", severity);
  textEl.textContent = message;
  if (switchBtn) {
    switchBtn.textContent = nextPolicyLabel;
  }
  const wasHidden = banner.classList.contains("hidden");
  const announceKey = `${severity}:${message}`;
  const shouldAnnounce =
    Boolean(message) &&
    (wasHidden || !banner.dataset || banner.dataset.lastAnnouncedOverflow !== announceKey);
  banner.classList.remove("hidden");
  if (shouldAnnounce) {
    if (banner.dataset) banner.dataset.lastAnnouncedOverflow = announceKey;
    if (typeof window !== "undefined" && window.HugurA11y) {
      if (severity === "danger" && typeof window.HugurA11y.announceAlert === "function") {
        window.HugurA11y.announceAlert(message);
      } else if (typeof window.HugurA11y.announceStatus === "function") {
        window.HugurA11y.announceStatus(message);
      }
    }
  }
}

export function updateComposerContextBar(ctxTelemetry, options) {
  initComposerContextBarEvents();
  const bar = document.getElementById("composer-context-bar");
  if (!bar) return;

  if (!ctxTelemetry || typeof ctxTelemetry !== "object") {
    _lastComposerCtxTelemetry = null;
    bar.classList.add("hidden");
    setComposerContextPopoverOpen(false, { restoreFocus: false });
    if (typeof updateComposerOverflowBanner === "function") {
      updateComposerOverflowBanner(null, options);
    }
    return;
  }

  const numCtx = Number(ctxTelemetry.num_ctx);
  if (!Number.isFinite(numCtx) || numCtx <= 0) {
    _lastComposerCtxTelemetry = null;
    bar.classList.add("hidden");
    setComposerContextPopoverOpen(false, { restoreFocus: false });
    if (typeof updateComposerOverflowBanner === "function") {
      updateComposerOverflowBanner(null, options);
    }
    return;
  }
  _lastComposerCtxTelemetry = { ...ctxTelemetry };

  if (typeof updateComposerOverflowBanner === "function") {
    updateComposerOverflowBanner(ctxTelemetry, options);
  }

  const usedRaw = Number(ctxTelemetry.total_tokens_est);
  const used = Number.isFinite(usedRaw) && usedRaw >= 0 ? Math.round(usedRaw) : 0;
  const utilRaw = Number(ctxTelemetry.utilization_pct);
  const pct = Number.isFinite(utilRaw) && utilRaw >= 0
    ? Math.min(100, utilRaw)
    : Math.min(100, (used / numCtx) * 100);
  const pctRounded = Math.round(pct);
  const level = pct >= 90 ? "critical" : (pct >= 75 ? "warning" : "normal");

  bar.setAttribute("data-level", level);
  bar.classList.remove("hidden");

  const modeRaw = String(ctxTelemetry.context_mode || "").trim();
  const modeLabel = modeRaw ? `${modeRaw.charAt(0).toUpperCase()}${modeRaw.slice(1)} mode` : "";
  const summaryParts = [
    `Context ${used.toLocaleString()} / ${Math.round(numCtx).toLocaleString()} tok`,
    `${pctRounded}%`,
  ];
  if (modeLabel) summaryParts.push(modeLabel);

  const summaryEl = document.getElementById("composer-context-summary");
  if (summaryEl) summaryEl.textContent = summaryParts.join(" · ");

  const fillEl = document.getElementById("composer-context-fill");
  if (fillEl) fillEl.style.width = `${pct.toFixed(1)}%`;

  const trackEl = document.getElementById("composer-context-track");
  if (trackEl) trackEl.setAttribute("aria-valuenow", String(pctRounded));

  const metaEl = document.getElementById("composer-context-popover-meta");
  if (metaEl) {
    const metaBits = [`${used.toLocaleString()} / ${Math.round(numCtx).toLocaleString()} tok`];
    if (ctxTelemetry.tier) metaBits.push(String(ctxTelemetry.tier));
    metaEl.textContent = metaBits.join(" · ");
  }

  const sectionsEl = document.getElementById("composer-context-sections");
  if (sectionsEl) {
    sectionsEl.innerHTML = "";
    const sections = (ctxTelemetry.sections && typeof ctxTelemetry.sections === "object")
      ? Object.entries(ctxTelemetry.sections)
        .filter(([, v]) => Number.isFinite(Number(v)) && Number(v) > 0)
        .sort((a, b) => Number(b[1]) - Number(a[1]))
      : [];
    if (sections.length === 0) {
      const emptyRow = document.createElement("div");
      emptyRow.className = "composer-context-section-row";
      const emptyName = document.createElement("span");
      emptyName.className = "composer-context-section-name";
      emptyName.textContent = "No section breakdown recorded";
      emptyRow.appendChild(emptyName);
      sectionsEl.appendChild(emptyRow);
    } else {
      sections.forEach(([key, val]) => {
        const tokCount = Math.round(Number(val));
        const sharePct = numCtx > 0 ? Math.round((tokCount / numCtx) * 100) : 0;
        const row = document.createElement("div");
        row.className = "composer-context-section-row";
        const nameEl = document.createElement("span");
        nameEl.className = "composer-context-section-name";
        nameEl.textContent = formatContextSectionLabel(key);
        const valEl = document.createElement("span");
        valEl.className = "composer-context-section-val";
        valEl.textContent = `${tokCount.toLocaleString()} tok (${sharePct}%)`;
        row.appendChild(nameEl);
        row.appendChild(valEl);
        sectionsEl.appendChild(row);
      });
    }
  }

  const footerEl = document.getElementById("composer-context-footer");
  if (footerEl) {
    footerEl.innerHTML = "";
    const compacted = Number(ctxTelemetry.compacted_turns);
    const compactedCount = Number.isFinite(compacted) && compacted >= 0 ? Math.round(compacted) : 0;
    const dropped = Number(ctxTelemetry.dropped_turns);
    const droppedCount = Number.isFinite(dropped) && dropped >= 0 ? Math.round(dropped) : 0;
    const leftSpan = document.createElement("span");
    leftSpan.textContent = droppedCount > 0
      ? `Compacted turns: ${compactedCount} · Dropped: ${droppedCount}`
      : `Compacted turns: ${compactedCount}`;
    footerEl.appendChild(leftSpan);

    const saved = Number(ctxTelemetry.saved_tokens_est);
    if (Number.isFinite(saved) && saved > 0) {
      const rightSpan = document.createElement("span");
      rightSpan.textContent = `Saved: ${Math.round(saved).toLocaleString()} tok`;
      footerEl.appendChild(rightSpan);
    }
  }
}

export function syncComposerContextBarFromMessages(messages) {
  if (!Array.isArray(messages) || messages.length === 0) {
    updateComposerContextBar(null);
    return;
  }
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m && m.role === "assistant" && m.context_telemetry && typeof m.context_telemetry === "object") {
      updateComposerContextBar(m.context_telemetry, { finishReason: m.finish_reason });
      return;
    }
  }
  updateComposerContextBar(null);
}

export function updateAssistantMessage(id, text, factcheck, grounding, userPrompt = "", thinking = "", extra = {}) {
  const msg = (extra && extra.msgEl) || document.getElementById(id);
  if (!msg) return;
  msg.classList.remove("msg-error-card");
  if (extra && extra.sessionMsgRef) {
    msg.dataset.sessionMsgId = ensureMessageId(extra.sessionMsgRef);
  }
  const body = msg.querySelector(".msg-body");
  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(body);
  }
  const existingLiveBox = body.querySelector(".stream-live-content");
  if (existingLiveBox) {
    resetStreamingContainerState(existingLiveBox);
  }
  body.classList.remove("loading-indicator");

  let html;
  let wasAsyncWorkerMarkdown = false;
  const visualData = extra && extra.visual_data;
  const isStructuredOutput = Boolean(extra && (extra.structured_output || extra.response_format));
  const structuredEval = isStructuredOutput ? extractStructuredJsonFromReply(text) : null;
  const usesHybridOpenUI = !visualData && !isStructuredOutput && !!(window.HugurOpenUIHost && window.HugurOpenUIHost.hasOpenUISegments(text));
  if (visualData && typeof visualData === "object") {
    html = renderRichVisualCard(visualData);
    // Keep concise Markdown details collapsible below graphical dashboard so answers stay clean
    if (visualData.kind && text) {
      html += `
        <details class="thinking-accordion mt-2">
          <summary class="thinking-summary">
            <span>View Full Text Report &amp; Copyable Details</span>
          </summary>
          <div class="thinking-body visual-raw-md">${formatMarkdown(text)}</div>
        </details>
      `;
    }
  } else if (usesHybridOpenUI) {
    html = `<div class="msg-hybrid-content"></div>`;
  } else if (isStructuredOutput && structuredEval && structuredEval.valid) {
    html = `<pre class="structured-json-pre font-mono-target"><code>${escapeHtml(structuredEval.jsonText)}</code></pre>`;
  } else if (extra && extra.fromHistoryReload && extra.useWorkerMarkdown && !extra.forceSyncMarkdown) {
    const workerClient = typeof _getStreamingMarkdownClient === "function" ? _getStreamingMarkdownClient() : null;
    if (workerClient && typeof workerClient.requestChunkParse === "function") {
      const expectedGen = extra.historyRenderGen;
      const expectedSessionId = (extra && extra.sessionId) || activeSessionId || "";
      let resolvedSync = false;
      let syncHtml = "";
      workerClient.requestChunkParse(`hist:${expectedSessionId || "default"}`, text, (parsedHtml) => {
        if (!wasAsyncWorkerMarkdown) {
          resolvedSync = true;
          syncHtml = typeof parsedHtml === "string" ? parsedHtml : "";
          return;
        }
        if (expectedGen !== undefined && typeof _historyRenderGen === "number" && expectedGen !== _historyRenderGen) {
          return;
        }
        if (messagesList && expectedSessionId && messagesList.getAttribute("data-session-id") !== String(expectedSessionId)) {
          return;
        }
        if (!body || body.isConnected === false) return;
        const slot = body.querySelector(".msg-md-async-slot");
        if (!slot) return;
        if (typeof _applyAsyncHistoryMarkdownHtml === "function") {
          _applyAsyncHistoryMarkdownHtml(body, slot, parsedHtml, msg);
        } else {
          slot.innerHTML = typeof parsedHtml === "string" ? parsedHtml : "";
          if (typeof slot.removeAttribute === "function") slot.removeAttribute("data-md-pending");
        }
      });
      if (resolvedSync) {
        html = syncHtml;
      } else {
        wasAsyncWorkerMarkdown = true;
        msg._hugurRawMdText = String(text || "");
        html = `<div class="msg-md-async-slot" data-md-pending="true"><p>${escapeHtml(text || "")}</p></div>`;
      }
    } else {
      html = formatMarkdown(text);
    }
  } else {
    html = formatMarkdown(text);
  }

  const msgHeaderEl = msg.querySelector(".msg-header");
  if (msgHeaderEl) {
    const prevStructuredActions = msgHeaderEl.querySelector(".msg-structured-actions");
    if (prevStructuredActions) prevStructuredActions.remove();
    if (isStructuredOutput && structuredEval) {
      const actionsWrap = document.createElement("div");
      actionsWrap.className = "msg-structured-actions";
      const badgeEl = document.createElement("span");
      badgeEl.className = `structured-json-badge ${structuredEval.valid ? "valid" : "invalid"}`;
      badgeEl.title = structuredEval.valid
        ? "Response parsed as valid JSON"
        : "Response could not be parsed as valid JSON";
      const dotEl = document.createElement("span");
      dotEl.className = "structured-json-dot";
      dotEl.setAttribute("aria-hidden", "true");
      badgeEl.appendChild(dotEl);
      badgeEl.appendChild(document.createTextNode(structuredEval.valid ? "Valid JSON" : "Invalid JSON"));
      actionsWrap.appendChild(badgeEl);

      const copyJsonBtn = document.createElement("button");
      copyJsonBtn.type = "button";
      copyJsonBtn.className = "btn-msg-action btn-copy-json";
      copyJsonBtn.title = "Copy JSON payload to clipboard";
      copyJsonBtn.innerHTML = `<svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg><span>Copy JSON</span>`;
      copyJsonBtn.addEventListener("click", () => {
        copyToClipboard(structuredEval.jsonText || String(text || ""), copyJsonBtn);
      });
      actionsWrap.appendChild(copyJsonBtn);
      msgHeaderEl.appendChild(actionsWrap);
    }
  }

  if (extra && extra.tool_trace && Array.isArray(extra.tool_trace) && extra.tool_trace.length > 0) {
    const traceLines = extra.tool_trace.map((t) => {
      const st = t.ok ? "OK" : (t.hitl_required ? "HITL_REQUIRED" : "ERR");
      return `#${t.turn || "?"} [${st}] ${t.tool || ""} (${t.ms || 0} ms) args=${JSON.stringify(t.args || {})}`;
    }).join("\n");
    const ctxNote = extra.context_telemetry
      ? ` · ctx ${extra.context_telemetry.total_tokens_est}/${extra.context_telemetry.num_ctx} (${extra.context_telemetry.utilization_pct}%)`
      : "";
    html = `
      <details class="thinking-accordion mb-2">
        <summary class="thinking-summary">
          <svg class="thinking-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polyline points="16 18 22 12 16 6"></polyline><polyline points="8 6 2 12 8 18"></polyline></svg>
          <span>MCP Tool Execution Timeline (${extra.tool_trace.length} calls${escapeHtml(ctxNote)})</span>
        </summary>
        <div class="thinking-body">
          <pre>${escapeHtml(traceLines)}</pre>
        </div>
      </details>
    ` + html;
  }

  const mcpResolution = extra && extra.mcp_confirmation_resolution && typeof extra.mcp_confirmation_resolution === "object"
    ? extra.mcp_confirmation_resolution
    : null;
  const pendingMcp = !mcpResolution && extra && extra.pending_mcp_confirmation && typeof extra.pending_mcp_confirmation === "object"
    ? extra.pending_mcp_confirmation
    : null;

  if (mcpResolution || pendingMcp) {
    const isResolvedCard = Boolean(mcpResolution);
    const cardData = mcpResolution || pendingMcp;
    const argsObj = (cardData.arguments && typeof cardData.arguments === "object") ? cardData.arguments : {};
    const argFieldCount = Object.keys(argsObj).length;
    const argFieldLabel = `${argFieldCount} field${argFieldCount === 1 ? "" : "s"}`;
    const argsJsonStr = JSON.stringify(argsObj, null, 2);
    const rawRisk = String(cardData.risk || "WRITE").toUpperCase();
    const riskBadgeLabel = rawRisk.includes("DESTRUCTIVE")
      ? "DESTRUCTIVE"
      : (rawRisk === "READ" || rawRisk === "READ_ONLY" ? "READ_ONLY" : "WRITE");
    const riskBadgeCls = riskBadgeLabel === "DESTRUCTIVE"
      ? "destructive"
      : (riskBadgeLabel === "READ_ONLY" ? "read" : "write");
    const argsPanelId = `hitl-mcp-args-${Date.now()}-${Math.floor(Math.random() * 100000)}`;
    const allowedStateClasses = new Set(["is-approved", "is-session-approved", "is-denied", "is-blocked"]);
    const resolvedStateCls = isResolvedCard
      ? (allowedStateClasses.has(mcpResolution.stateCls)
          ? mcpResolution.stateCls
          : (mcpResolution.decision === "session_approved"
              ? "is-session-approved"
              : (mcpResolution.decision === "approved"
                  ? "is-approved"
                  : (mcpResolution.decision === "blocked" ? "is-blocked" : "is-denied"))))
      : "";
    const resolvedBadgeText = isResolvedCard
      ? String(
          mcpResolution.badgeText ||
            (mcpResolution.decision === "session_approved"
              ? "Allowed (Session)"
              : (mcpResolution.decision === "approved"
                  ? "Allowed Once"
                  : (mcpResolution.decision === "blocked" ? "Blocked by Policy" : "Denied")))
        )
      : "";
    const cardClasses = isResolvedCard
      ? `hitl-action-card mt-2 is-resolved ${resolvedStateCls}`
      : "hitl-action-card mt-2";
    const cardTitle = isResolvedCard ? "MCP Tool Approval" : "MCP Tool Approval Required";
    const detailSuffix = isResolvedCard
      ? String(mcpResolution.outcomeText || "Completed.")
      : String(cardData.reason || "Side-effect or tainted tool execution");
    const isDangerState = resolvedStateCls === "is-denied" || resolvedStateCls === "is-blocked";
    const shieldIconSvg = isDangerState
      ? `<svg class="hitl-shield-icon" aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`
      : `<svg class="hitl-shield-icon" aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path><polyline points="9 12 11 14 15 10"></polyline></svg>`;
    const argsExpandedAttr = isResolvedCard ? "false" : "true";
    const argsBodyCls = isResolvedCard
      ? "hitl-args-body a11y-scroll-region hidden"
      : "hitl-args-body a11y-scroll-region";
    const actionsHtml = isResolvedCard
      ? ""
      : `
        <div class="hitl-error-notice hidden" role="alert"></div>
        <div class="hitl-actions mt-2">
          <button type="button" class="btn btn-primary btn-xs btn-approve-mcp-tool" data-mcp-decision="allow_once">Allow Once</button>
          <button type="button" class="btn btn-secondary btn-xs btn-always-allow-mcp-tool" data-mcp-decision="allow_session">Always Allow (Session)</button>
          <button type="button" class="btn btn-danger-outline btn-xs btn-deny-mcp-tool" data-mcp-decision="deny">Deny</button>
        </div>
      `;
    html += `
      <div class="${cardClasses}" role="region" aria-label="${escapeHtml(cardTitle)}" tabindex="-1">
        <div class="hitl-header-row">
          <div class="hitl-header-title">
            ${shieldIconSvg}
            <span class="hitl-header">${escapeHtml(cardTitle)}</span>
            <span class="mcp-risk-badge ${riskBadgeCls}">${escapeHtml(riskBadgeLabel)}</span>
          </div>
          <span class="hitl-status-badge${isResolvedCard ? "" : " hidden"}">${escapeHtml(resolvedBadgeText)}</span>
        </div>
        <div class="hitl-detail">Tool: <code>${escapeHtml(cardData.server || "")}:${escapeHtml(cardData.tool || "")}</code> — ${escapeHtml(detailSuffix)}</div>
        <div class="hitl-args-panel">
          <button type="button" class="hitl-args-toggle" aria-expanded="${argsExpandedAttr}" aria-controls="${argsPanelId}">
            <span class="hitl-args-toggle-left">
              <svg class="hitl-args-chevron" aria-hidden="true" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"></polyline></svg>
              <span>Arguments (JSON)</span>
            </span>
            <span class="hitl-args-count">${escapeHtml(argFieldLabel)}</span>
          </button>
          <div id="${argsPanelId}" class="${argsBodyCls}" tabindex="0" role="region" aria-label="Tool arguments JSON">
            <pre class="hitl-args-pre"><code>${escapeHtml(argsJsonStr)}</code></pre>
          </div>
        </div>
        ${actionsHtml}
      </div>
    `;
  }

  if (extra && extra.thought_graph_mermaid && extra.thought_graph_mermaid.trim()) {
    const budgetInfo = extra.context_budget
      ? ` · ctx ${extra.context_budget.num_ctx} (${extra.context_budget.tier || "BALANCED"})`
      : "";
    const thoughtGraphSource = extra.thought_graph_mermaid.trim();
    const thoughtGraphBody = (
      typeof window !== "undefined" &&
      window.HugurMarkdownCore &&
      typeof window.HugurMarkdownCore._buildMermaidBlockHtml === "function"
    )
      ? window.HugurMarkdownCore._buildMermaidBlockHtml(thoughtGraphSource, true)
      : `<pre>${escapeHtml(thoughtGraphSource)}</pre>`;
    html = `
      <details class="thinking-accordion deep-tree-accordion mb-2">
        <summary class="thinking-summary">
          <svg class="thinking-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="5" r="2.5"></circle><circle cx="6" cy="18" r="2.5"></circle><circle cx="18" cy="18" r="2.5"></circle><line x1="11" y1="7.3" x2="7" y2="15.7"></line><line x1="13" y1="7.3" x2="17" y2="15.7"></line></svg>
          <span>Deep Thought Graph${escapeHtml(budgetInfo)}</span>
        </summary>
        <div class="thinking-body">
          ${thoughtGraphBody}
        </div>
      </details>
    ` + html;
  }

  if (thinking && thinking.trim()) {
    html = `
      <details class="thinking-accordion mb-2">
        <summary class="thinking-summary">
          <svg class="thinking-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><path d="M12 16v-4"></path><path d="M12 8h.01"></path></svg>
          <span>Thought Process & Reasoning Trace</span>
        </summary>
        <div class="thinking-body">
          <pre>${escapeHtml(thinking.trim())}</pre>
        </div>
      </details>
    ` + html;
  }

  if (extra && extra.auto_saved_memory) {
    html = `
      <button type="button" class="auto-memory-pill mb-2" title="Click to manage memories">
        <span>Memory saved: <strong>${escapeHtml(extra.auto_saved_memory.key)}</strong> (${escapeHtml(extra.auto_saved_memory.content)})</span>
      </button>
    ` + html;
  }

  if (extra && extra.learned_skill) {
    const ls = extra.learned_skill;
    const verb = ls.evolved ? "Skill Evolved" : "Skill Learned";
    html = `
      <div class="learned-skill-pill mb-2">
        <span>${verb}: <strong>${escapeHtml(ls.name || ls.skill_id)}</strong> (Use #${Number(ls.usage_count || 1)})</span>
      </div>
    ` + html;
  }

  if (extra && Array.isArray(extra.summoned_agents) && extra.summoned_agents.length > 0) {
    const agentPills = extra.summoned_agents.map(a => `@${escapeHtml(a.short_alias || a.id)} (${escapeHtml(a.name)})`).join(" + ");
    html = `
      <div class="learned-skill-pill mb-2">
        <span>Active Agency Role(s): <strong>${agentPills}</strong></span>
      </div>
    ` + html;
  }

  if (extra && Array.isArray(extra.applied_skills) && extra.applied_skills.length > 0) {
    const names = extra.applied_skills.slice(0, 4).map(s => escapeHtml(s.name || s.id)).join(", ");
    html = `
      <div class="applied-skills-bar mb-2">
        <span>Applied Skills: <strong>${names}</strong></span>
      </div>
    ` + html;
  }

  if (extra && extra.council_result) {
    const cr = extra.council_result;
    const modelsStr = (cr.models || []).join(" + ");
    html = `
      <div class="council-badge-box mb-2">
        <span class="council-status-tag">Model Council Deliberation (${escapeHtml(modelsStr)})</span>
      </div>
    ` + html;

    if (cr.agreements && cr.agreements.length > 0) {
      html += `
        <details class="council-collapsible mt-3">
          <summary class="council-summary">
            <span>View Multi-Model Agreement & Divergence Matrix</span>
            <span class="fc-toggle-hint">Details ▾</span>
          </summary>
          <div class="council-details-content p-3 text-xs">
            <div class="mb-2"><strong>Cross-Model Convergence:</strong></div>
            <ul class="mb-3" style="padding-left:18px;">
              ${cr.agreements.map(a => `<li><strong>${escapeHtml(a.finding)}</strong> <span class="text-muted">(${escapeHtml(a.evidence || '')})</span></li>`).join("")}
            </ul>
            ${cr.disagreements && cr.disagreements.length > 0 ? `
              <div class="mb-2"><strong>Divergence Points:</strong></div>
              <ul class="mb-3" style="padding-left:18px;">
                ${cr.disagreements.map(d => `<li><strong>${escapeHtml(d.topic)}:</strong> <span class="text-muted">${escapeHtml(d.why_differ || '')}</span></li>`).join("")}
              </ul>
            ` : ""}
            ${cr.unique_discoveries && cr.unique_discoveries.length > 0 ? `
              <div class="mb-2"><strong>Unique Specialized Discoveries:</strong></div>
              <ul style="padding-left:18px;">
                ${cr.unique_discoveries.map(u => `<li><strong>${escapeHtml(u.model)}:</strong> ${escapeHtml(u.finding)}</li>`).join("")}
              </ul>
            ` : ""}
          </div>
        </details>
      `;
    }
  }

  if (extra && Array.isArray(extra.document_citations) && extra.document_citations.length > 0) {
    const docCites = extra.document_citations;
    html += `
      <details class="doc-citations-collapsible" open>
        <summary class="doc-citations-summary">
          <span class="doc-citations-summary-left">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>
            <span>Document Citations (${docCites.length})</span>
          </span>
          <span class="fc-toggle-hint">Passages &#9662;</span>
        </summary>
        <div class="doc-citations-list">
          ${docCites.map(c => {
            const chunkLabel = `Chunk ${Number(c.chunk_index || 1)}`;
            const headingPart = c.heading ? ` · ${c.heading}` : "";
            const scoreNum = typeof c.score === "number" && c.score > 0 ? ` · ${Math.round(c.score * 100)}%` : "";
            return `
              <div class="doc-citation-card">
                <div class="doc-citation-header">
                  <span class="doc-citation-filename">${escapeHtml(c.filename || "document")}</span>
                  <span class="doc-citation-meta">${escapeHtml(chunkLabel + headingPart + scoreNum)}</span>
                </div>
                <p class="doc-citation-excerpt">${escapeHtml(c.excerpt || "")}</p>
              </div>
            `;
          }).join("")}
        </div>
      </details>
    `;
  }

  if (grounding && grounding.length > 0) {
    const _decodeCitTitle = (rawTitle) => {
      const s = String(rawTitle || "");
      if (!s.includes("&")) return s;
      const tmp = document.createElement("textarea");
      tmp.innerHTML = s;
      return tmp.value;
    };
    html += `
      <details class="grounding-collapsible">
        <summary class="grounding-summary">
          <span class="grounding-summary-left">${SVG_ICONS.globe} <span>Web Citations (${grounding.length})</span></span>
          <span class="fc-toggle-hint">Show Sources &#9662;</span>
        </summary>
        <div class="grounding-badge-list">
          ${grounding.map(g => {
            const cleanTitle = _decodeCitTitle(g.title || g.url);
            const host = (() => { try { return new URL(sanitizeUrl(g.url)).hostname.replace(/^www\./, ""); } catch { return ""; } })();
            return `<a href="${escapeHtml(sanitizeUrl(g.url))}" target="_blank" rel="noopener noreferrer" class="grounding-pill" title="${escapeHtml(g.url || "")}">${escapeHtml(cleanTitle)}${host ? `<span class="grounding-host">${escapeHtml(host)}</span>` : ""}</a>`;
          }).join("")}
        </div>
      </details>
    `;
  }

  if (factcheck && (factcheck.report || (factcheck.claims && factcheck.claims.length > 0))) {
    const trustPct = (typeof factcheck.score === "number")
      ? Math.round(factcheck.score * 100)
      : (factcheck.fidelity !== undefined ? factcheck.fidelity : 0);
    const trustClass = trustPct >= 70 ? "trust-high" : (trustPct >= 35 ? "trust-med" : "trust-low");

    const meterHtml = `
      <div class="fc-meter-bar-container">
        <div class="fc-meter-header">
          <span class="fc-meter-label">Information Trust & Calibration</span>
          <span class="fc-meter-value ${trustClass}">${trustPct}% Confidence</span>
        </div>
        <div class="fc-meter-track">
          <div class="fc-meter-fill ${trustClass}" style="width: ${trustPct}%;"></div>
        </div>
      </div>
    `;

    let detailsContent = "";
    if (factcheck.claims && factcheck.claims.length > 0) {
      detailsContent = `
        ${meterHtml}
        <div class="factcheck-claims-list">
          ${factcheck.claims.map((c) => {
            const isV = c.verdict === "VERIFIED";
            const isC = c.verdict === "CONTRADICTED";
            const badgeClass = isV ? "badge-verified" : (isC ? "badge-contradicted" : "badge-unverified");
            const badgeLabel = isV ? "Verified" : (isC ? "Potential Hallucination" : "Unverified");
            const badgeIcon = isV
              ? `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" style="display:inline-block;vertical-align:middle;margin-right:2px;"><polyline points="20 6 9 17 4 12"></polyline></svg>`
              : (isC
                ? `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" style="display:inline-block;vertical-align:middle;margin-right:2px;"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>`
                : `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" style="display:inline-block;vertical-align:middle;margin-right:2px;"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`);
            const confPct = Math.round((c.confidence || 0) * 100);
            const citeLinks = (c.citations || []).map(cite => 
              `<a href="${escapeHtml(sanitizeUrl(cite.url))}" target="_blank" rel="noopener noreferrer" class="cite-link" title="${escapeHtml(cite.url)}">${escapeHtml(cite.title || cite.url)}</a>`
            ).join(" ");
            return `
              <div class="claim-item">
                <div class="claim-header">
                  <span class="claim-verdict ${badgeClass}">${badgeIcon} ${badgeLabel}</span>
                  <span class="claim-conf">Confidence: ${confPct}%</span>
                </div>
                <div class="claim-statement">${escapeHtml(c.statement)}</div>
                ${c.notes ? `<div class="claim-note"><span class="text-muted">Note:</span> ${escapeHtml(c.notes)}</div>` : ""}
                ${citeLinks ? `<div class="claim-sources"><span class="text-muted">Sources:</span> ${citeLinks}</div>` : ""}
              </div>
            `;
          }).join("")}
        </div>
      `;
    } else if (factcheck.report) {
      const cleanReport = factcheck.report
        .replace(/^─+/gm, "")
        .replace(/(?:(?:\u{1F6E1}\uFE0F?)\s*)?FACT-CHECK & WEB GROUNDING ENGINE \(Live Verification\):?/iu, "")
        .trim();
      detailsContent = `
        ${meterHtml}
        <div class="factcheck-body font-mono-target">${escapeHtml(cleanReport)}</div>
      `;
    }

    html += `
      <details class="factcheck-collapsible ${trustClass}">
        <summary class="factcheck-summary">
          <div class="fc-summary-left">
            <span class="fc-icon">${SVG_ICONS.shield}</span>
            <span class="fc-title">Live Verification Audit</span>
            <span class="fc-score-badge ${trustClass}">Trust: ${trustPct}%</span>
          </div>
          <span class="fc-toggle-hint">View Verification ▾</span>
        </summary>
        <div class="factcheck-content">
          ${detailsContent}
        </div>
      </details>
    `;
  }

  const promptForRetry = userPrompt || lastSentPrompt;
  const pending = extra && extra.pending_confirmation;
  if (pending && pending.action_id) {
    const isResolved = TrustStateStore.getResolved(pending.action_id);
    const isActivePending = !isResolved && !pending.resolved && (
      !extra.fromHistoryReload || TrustStateStore.isPending(pending.action_id)
    );
    const stripStateClass = isResolved
      ? (isResolved.status === "cancelled" ? "cancelled" : (isResolved.status === "failed" ? "failed" : "resolved"))
      : (isActivePending ? "pending" : "resolved");
    const stripLabel = isResolved
      ? `${isResolved.status === "cancelled" ? "Action declined" : (isResolved.status === "failed" ? "Action failed" : "Approved & executed")}: ${isResolved.summary || pending.step_description || "Resolved"}`
      : (isActivePending
        ? (pending.kind === "terminal_command"
          ? "Terminal command awaiting approval in Security Drawer"
          : `${pending.app || "Action"} awaiting approval in Security Drawer`)
        : "Action already resolved in previous session");
    html += `
      <div class="security-status-strip ${stripStateClass}" data-action-id="${escapeHtml(pending.action_id)}" data-purpose="security-status-strip">
        <div class="security-status-strip-left">
          <span class="sd-indicator-dot ${stripStateClass === "pending" ? "amber" : ""}"></span>
          <span class="security-status-strip-text">${escapeHtml(stripLabel)}</span>
        </div>
        <button type="button" class="security-status-strip-link btn-inspect-security-action" data-action-id="${escapeHtml(pending.action_id)}">${stripStateClass === "pending" ? "Inspect" : "View Log"}</button>
      </div>
      <div class="security-status-result hitl-status-note" data-action-result-id="${escapeHtml(pending.action_id)}"></div>
    `;
  } else if (extra && extra.requires_pc_control && promptForRetry) {
    html += `
      <div class="hitl-confirm-card">
        <div class="hitl-confirm-desc">Enable PC Control Mode to allow UI inspection and mouse/keyboard execution for this request.</div>
        <div class="hitl-confirm-actions">
          <button type="button" class="btn-hitl-approve btn-enable-pc-control">Enable PC Control &amp; Retry</button>
        </div>
      </div>
    `;
  }

  const turnMeta = (extra && extra.turnMeta) || null;
  msg.setAttribute("data-raw-content", String(text || ""));
  if (turnMeta) {
    applyTurnMetaAttributes(msg, turnMeta);
  } else {
    msg.setAttribute("data-edited", "false");
    msg.setAttribute("data-sibling-sig", "");
  }
  const hasLocalVersions = !!(extra && extra.sessionMsgRef && Array.isArray(extra.sessionMsgRef.versions) && extra.sessionMsgRef.versions.length > 1);
  const versionSwitcherHtml = hasLocalVersions
    ? renderVersionSwitcherHtml(extra.sessionMsgRef)
    : renderDagVersionSwitcherHtml(turnMeta);
  const showSaveSkillBtn = !!(promptForRetry && isResponseWorkflowWorthy(text, promptForRetry, extra));
  const telemetryView = formatInferenceTelemetry(extra && extra.inference_telemetry);
  const telemetryHtml = telemetryView
    ? `<span class="msg-footer-telemetry" title="${escapeHtml(telemetryView.tooltip)}">${escapeHtml(telemetryView.text)}</span>`
    : "";
  const finishReason = String(
    (extra && (extra.finish_reason || (extra.inference_telemetry && extra.inference_telemetry.finish_reason))) || ""
  ).trim().toLowerCase();
  const isTruncated = finishReason === "length";
  const isContextLimitReached = finishReason === "context_length_reached";
  const allAssistantMsgs = messagesList
    ? Array.from(messagesList.querySelectorAll(".message.assistant"))
    : [];
  const isLatestAssistant =
    allAssistantMsgs.length === 0 ||
    allAssistantMsgs[allAssistantMsgs.length - 1] === msg ||
    !msg.isConnected;
  const showContinueBtn = isLatestAssistant && !isContextLimitReached && Boolean(String(text || "").trim());
  const sessionBusy = typeof isSessionGenerating === "function" && isSessionGenerating((extra && extra.sessionId) || activeSessionId);
  const truncationNoticeHtml = isContextLimitReached
    ? `<span class="msg-truncation-notice" role="status">Stopped at context limit</span>`
    : (isTruncated
      ? `<span class="msg-truncation-notice" role="status">Truncated at token limit</span>`
      : "");
  html += `
    <div class="msg-footer-actions${versionSwitcherHtml ? " has-version-switcher" : ""}${isTruncated ? " has-truncation-notice" : ""}">
      ${versionSwitcherHtml}
      ${truncationNoticeHtml}
      <div class="msg-footer-right msg-footer-btn-group">
        ${showContinueBtn ? `
          <button type="button" class="btn-msg-action btn-continue-msg${isTruncated ? " is-truncated" : ""}" title="${isTruncated ? "Continue truncated response in place" : "Continue assistant response in place"}"${sessionBusy ? " disabled" : ""}>
            <span>Continue</span>
          </button>
        ` : ""}
        <button type="button" class="btn-msg-action btn-copy-msg" title="Copy response to clipboard">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
          <span>Copy</span>
        </button>
        <button type="button" class="btn-msg-action btn-edit-assistant-msg" title="Edit assistant reply in place">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg>
          <span>Edit</span>
        </button>
        ${promptForRetry ? `
          <button type="button" class="btn-msg-action btn-regenerate-msg" title="Generate a new sibling reply under the same prompt">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
            <span>Regenerate</span>
          </button>
        ` : ""}
        <button type="button" class="btn-msg-action btn-fork-msg" title="Fork a new branch from this reply">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="6" y1="3" x2="6" y2="15"></line><circle cx="18" cy="6" r="3"></circle><circle cx="6" cy="18" r="3"></circle><path d="M18 9a9 9 0 0 1-9 9"></path></svg>
          <span>Fork</span>
        </button>
        <button type="button" class="btn-msg-action btn-split-msg" title="Split history up to this turn into a new chat">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"></rect><line x1="12" y1="3" x2="12" y2="21"></line></svg>
          <span>Split</span>
        </button>
        <button type="button" class="btn-msg-action btn-delete-msg" title="Delete only this reply">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          <span>Delete</span>
        </button>
        ${showSaveSkillBtn ? `
          <button type="button" class="btn-msg-action btn-save-chat-skill" title="Distill this reusable workflow into a SKILL.md bundle">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>
            <span>Save Skill</span>
          </button>
        ` : ""}
        <button type="button" class="btn-msg-action btn-read-aloud-msg" aria-pressed="false" title="Read this assistant reply aloud locally">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path><path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path></svg>
          <span class="read-aloud-label">Read Aloud</span>
        </button>
        <select class="read-aloud-speed-select hidden" aria-label="Read aloud playback speed" title="Playback speed">
          <option value="0.75">0.75x</option>
          <option value="1" selected>1.0x</option>
          <option value="1.25">1.25x</option>
          <option value="1.5">1.5x</option>
          <option value="2">2.0x</option>
        </select>
      </div>
      ${telemetryHtml}
    </div>
  `;

  const followupPrefs = getFollowUpPrefs();
  const extraFollowUps = Array.isArray(extra && extra.follow_ups) ? extra.follow_ups : [];
  const shouldRenderFollowups = Boolean(
    followupPrefs.autoGenerate &&
    extraFollowUps.length > 0 &&
    (followupPrefs.keepInChat || (extra && extra.isLatestAssistant !== false))
  );
  if (shouldRenderFollowups) {
    html += buildFollowupChipsHtml(extraFollowUps);
  }

  if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.resetHydrationState === "function") {
    window.HugurRichRender.resetHydrationState(body);
  }
  body.innerHTML = html;

  if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.hydrateContainer === "function") {
    if (extra && extra.fromHistoryReload && extra.deferRichHydration) {
      if (!wasAsyncWorkerMarkdown) {
        if (typeof _observeHistoryBodyForHydration === "function") {
          _observeHistoryBodyForHydration(body);
        } else {
          window.HugurRichRender.hydrateContainer(body, { once: true });
        }
      }
    } else {
      window.HugurRichRender.hydrateContainer(body);
    }
  }

  if (extra && extra.context_telemetry && typeof extra.context_telemetry === "object") {
    updateComposerContextBar(extra.context_telemetry, { finishReason });
  }

  if (usesHybridOpenUI) {
    const hybridHost = body.querySelector(".msg-hybrid-content");
    if (hybridHost) {
      const hasRenderedUI = renderHybridContentIntoContainer(hybridHost, text, {
        isStreaming: false,
        initialState: (extra && extra.openui_state) || undefined,
        onStateUpdate: (segIdx, nextState) => {
          if (extra && extra.sessionMsgRef) {
            const cur = (extra.sessionMsgRef.openui_state && typeof extra.sessionMsgRef.openui_state === "object")
              ? extra.sessionMsgRef.openui_state
              : {};
            cur[String(segIdx)] = nextState;
            extra.sessionMsgRef.openui_state = cur;
            saveChatSessions((extra && extra.sessionId) || activeSessionId);
          }
        },
      });
      const syncTrailingOpenUISource = () => {
        const hasFallbackSlot = Boolean(
          hybridHost.querySelector('.hugur-openui-slot[data-openui-state="error"]')
        );
        const existingTrailing = hybridHost.querySelector(
          'details.hugur-openui-source-details[data-hugur-trailing-source="1"]'
        );
        if (hasFallbackSlot || !hasRenderedUI) {
          if (existingTrailing) existingTrailing.remove();
          return;
        }
        if (existingTrailing) return;
        const srcDetails = document.createElement("details");
        srcDetails.className = "hugur-openui-source-details";
        srcDetails.setAttribute("data-hugur-trailing-source", "1");
        const sum = document.createElement("summary");
        sum.textContent = "View OpenUI Source";
        const pre = document.createElement("pre");
        pre.className = "hugur-openui-source-pre a11y-scroll-region";
        pre.setAttribute("tabindex", "0");
        pre.setAttribute("role", "region");
        pre.setAttribute("aria-label", "OpenUI source");
        pre.textContent = String(text || "").replace(/<\/?openui_generative_ui_spec\b[^>]*>/gi, "");
        srcDetails.appendChild(sum);
        srcDetails.appendChild(pre);
        hybridHost.appendChild(srcDetails);
      };
      syncTrailingOpenUISource();
      if (!hybridHost._hugurTrailingSourceListenerAttached) {
        hybridHost._hugurTrailingSourceListenerAttached = true;
        hybridHost.addEventListener("hugur-openui-state-change", syncTrailingOpenUISource);
      }
    }
  }

  const hitlCard = body.querySelector(".hitl-action-card");
  if (hitlCard) {
    const argsToggleBtn = hitlCard.querySelector(".hitl-args-toggle");
    const argsBodyEl = hitlCard.querySelector(".hitl-args-body");
    if (argsToggleBtn && argsBodyEl) {
      argsToggleBtn.addEventListener("click", () => {
        const isExpanded = argsToggleBtn.getAttribute("aria-expanded") === "true";
        argsToggleBtn.setAttribute("aria-expanded", String(!isExpanded));
        argsBodyEl.classList.toggle("hidden", isExpanded);
      });
    }
  }
  const activePendingMcp =
    typeof pendingMcp !== "undefined"
      ? pendingMcp
      : (extra && !extra.mcp_confirmation_resolution && extra.pending_mcp_confirmation && typeof extra.pending_mcp_confirmation === "object"
          ? extra.pending_mcp_confirmation
          : null);
  if (hitlCard && activePendingMcp) {
    const pm = activePendingMcp;
    const argsToggleBtn = hitlCard.querySelector(".hitl-args-toggle");
    const argsBodyEl = hitlCard.querySelector(".hitl-args-body");
    const headerTitleEl = hitlCard.querySelector(".hitl-header");
    const actionsRowEl = hitlCard.querySelector(".hitl-actions");
    const errorNoticeEl = hitlCard.querySelector(".hitl-error-notice");
    const btnAllowOnce = hitlCard.querySelector(".btn-approve-mcp-tool");
    const btnAllowSession = hitlCard.querySelector(".btn-always-allow-mcp-tool");
    const btnDeny = hitlCard.querySelector(".btn-deny-mcp-tool");
    const allActionBtns = [btnAllowOnce, btnAllowSession, btnDeny].filter(Boolean);
    const noteEl = hitlCard.querySelector(".hitl-detail");
    const statusBadgeEl = hitlCard.querySelector(".hitl-status-badge");
    let decisionLocked = false;

    const isFocusInActionButtons = () => {
      const activeEl = typeof document !== "undefined" ? document.activeElement : null;
      if (!activeEl) return false;
      return allActionBtns.some(
        (b) => b === activeEl || (typeof b.contains === "function" && b.contains(activeEl)),
      );
    };

    const focusCardOrComposer = () => {
      if (hitlCard && hitlCard.isConnected !== false && typeof hitlCard.focus === "function") {
        hitlCard.focus({ preventScroll: true });
        return;
      }
      const fallbackInput =
        (typeof document !== "undefined" && typeof document.getElementById === "function"
          ? document.getElementById("chat-input")
          : null) || (typeof chatInput !== "undefined" ? chatInput : null);
      if (fallbackInput && typeof fallbackInput.focus === "function") {
        fallbackInput.focus({ preventScroll: true });
      }
    };

    const setButtonsDisabled = (disabled) => {
      allActionBtns.forEach((b) => {
        b.disabled = disabled;
      });
    };

    const updateDetailLine = (suffixText) => {
      if (!noteEl) return;
      noteEl.textContent = "";
      if (typeof document !== "undefined" && typeof document.createTextNode === "function") {
        noteEl.appendChild(document.createTextNode("Tool: "));
        const codeEl = document.createElement("code");
        codeEl.textContent = `${pm.server || ""}:${pm.tool || ""}`;
        noteEl.appendChild(codeEl);
        noteEl.appendChild(document.createTextNode(` — ${suffixText}`));
      } else {
        noteEl.textContent = `Tool: ${pm.server || ""}:${pm.tool || ""} — ${suffixText}`;
      }
    };

    const persistMcpResolution = (resolution) => {
      if (extra) {
        extra.pending_mcp_confirmation = null;
        extra.mcp_confirmation_resolution = resolution;
      }
      const msgRef = extra && extra.sessionMsgRef;
      if (msgRef && typeof msgRef === "object") {
        const activeVer = typeof getActiveAssistantVersion === "function"
          ? getActiveAssistantVersion(msgRef)
          : null;
        if (activeVer && activeVer !== msgRef) {
          activeVer.pending_mcp_confirmation = null;
          activeVer.mcp_confirmation_resolution = resolution;
          if (typeof syncRecordTopLevelFromVersion === "function") {
            syncRecordTopLevelFromVersion(msgRef, activeVer);
          } else {
            msgRef.pending_mcp_confirmation = null;
            msgRef.mcp_confirmation_resolution = resolution;
          }
        } else {
          msgRef.pending_mcp_confirmation = null;
          msgRef.mcp_confirmation_resolution = resolution;
        }
      }
      if (typeof saveChatSessions === "function") {
        saveChatSessions((extra && extra.sessionId) || activeSessionId, { immediate: true });
      }
    };

    const restoreTriggerFocusIfOnCard = (triggerBtn) => {
      const activeEl = typeof document !== "undefined" ? document.activeElement : null;
      if (
        activeEl === hitlCard &&
        triggerBtn &&
        triggerBtn.isConnected !== false &&
        !triggerBtn.disabled &&
        typeof triggerBtn.focus === "function"
      ) {
        triggerBtn.focus({ preventScroll: true });
      }
    };

    const showInlineError = (badgeText, errMessage, { switchToRetry = false, triggerBtn = null } = {}) => {
      setButtonsDisabled(false);
      restoreTriggerFocusIfOnCard(triggerBtn);
      hitlCard.classList.add("is-error");
      if (statusBadgeEl) {
        statusBadgeEl.textContent = badgeText;
        statusBadgeEl.classList.remove("hidden");
      }
      if (errorNoticeEl) {
        errorNoticeEl.textContent = errMessage;
        errorNoticeEl.classList.remove("hidden");
      }
      if (switchToRetry && btnAllowOnce) {
        btnAllowOnce.textContent = "Retry";
      }
    };

    const clearInlineError = () => {
      hitlCard.classList.remove("is-error");
      if (errorNoticeEl) {
        errorNoticeEl.textContent = "";
        errorNoticeEl.classList.add("hidden");
      }
      if (statusBadgeEl && !decisionLocked) {
        statusBadgeEl.textContent = "";
        statusBadgeEl.classList.add("hidden");
      }
    };

    const finalizeCard = (decision, stateCls, badgeText, detailText, announceOpts = null) => {
      decisionLocked = true;
      if (isFocusInActionButtons()) {
        focusCardOrComposer();
      }
      setButtonsDisabled(true);
      clearInlineError();
      hitlCard.classList.add("is-resolved", stateCls);
      hitlCard.setAttribute("aria-label", "MCP Tool Approval");
      if (headerTitleEl) {
        headerTitleEl.textContent = "MCP Tool Approval";
      }
      if (statusBadgeEl) {
        statusBadgeEl.textContent = badgeText;
        statusBadgeEl.classList.remove("hidden");
      }
      if (detailText) {
        updateDetailLine(detailText);
      }
      if (argsToggleBtn && argsBodyEl) {
        argsToggleBtn.setAttribute("aria-expanded", "false");
        argsBodyEl.classList.add("hidden");
      }
      if (actionsRowEl) {
        actionsRowEl.remove();
      }
      if (errorNoticeEl) {
        errorNoticeEl.remove();
      }
      const resolution = {
        decision,
        badgeText,
        stateCls,
        server: String(pm.server || ""),
        tool: String(pm.tool || ""),
        risk: String(pm.risk || "WRITE"),
        arguments: (pm.arguments && typeof pm.arguments === "object") ? pm.arguments : {},
        reason: String(pm.reason || ""),
        outcomeText: String(detailText || ""),
        resolvedAt: new Date().toISOString(),
      };
      persistMcpResolution(resolution);
      if (typeof window !== "undefined" && window.HugurA11y) {
        const isAlertOutcome =
          Boolean(announceOpts && announceOpts.isAlert) ||
          decision === "blocked" ||
          badgeText === "Blocked by Policy" ||
          badgeText === "Blocked / Error";
        const announcementText = (announceOpts && announceOpts.announcement)
          ? String(announceOpts.announcement)
          : `${badgeText}: ${pm.server}:${pm.tool}`;
        if (isAlertOutcome && typeof window.HugurA11y.announceAlert === "function") {
          window.HugurA11y.announceAlert(announcementText, { force: true });
        } else if (!isAlertOutcome && typeof window.HugurA11y.announceStatus === "function") {
          window.HugurA11y.announceStatus(announcementText, { force: true });
        }
      }
    };

    const executeDecision = async (mode, triggerBtn = null) => {
      if (decisionLocked) return;
      clearInlineError();
      if (isFocusInActionButtons()) {
        focusCardOrComposer();
      }
      setButtonsDisabled(true);
      try {
        const payload = mode === "deny"
          ? {
              server: pm.server,
              tool: pm.tool,
              arguments: pm.arguments || {},
              tainted: !!pm.tainted,
              deny: true,
              reason: pm.reason || "Denied by user",
            }
          : {
              server: pm.server,
              tool: pm.tool,
              arguments: pm.arguments || {},
              tainted: !!pm.tainted,
              confirm: true,
              allow_session: mode === "allow_session",
            };
        const res = await fetch(`${API_BASE}/api/mcp/call_tool`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        let d = {};
        try {
          d = await res.json();
        } catch {
          d = { success: false, error: `HTTP ${res.status} ${res.statusText || "Error"}`.trim() };
        }
        const errMsg = String(
          (d && (d.error || d.message || (d.success === false ? d.result : ""))) ||
          `HTTP ${res.status} ${res.statusText || "Error"}`
        ).trim() || "Execution failed";

        if (mode === "deny") {
          if (!res.ok || !d || d.success !== true) {
            showInlineError("Deny Failed", `Failed to record denial: ${errMsg}`, {
              switchToRetry: false,
              triggerBtn,
            });
            showToast(`Deny failed: ${errMsg}`, "error", "MCP Tool Deny Failed");
            return;
          }
          showToast(`Denied ${pm.server}:${pm.tool}`, "info", "MCP Tool Denied", null, { announce: false });
          finalizeCard(
            "denied",
            "is-denied",
            "Denied",
            "Denied (logged to ToolFirewall).",
            { isAlert: false, announcement: `MCP tool ${pm.server}:${pm.tool} Denied.` },
          );
          return;
        }
        if (res.ok && d && d.success === true) {
          const isSess = mode === "allow_session" && d.session_approved !== false;
          const decision = isSess ? "session_approved" : "approved";
          const badge = isSess ? "Allowed (Session)" : "Allowed Once";
          showToast(
            isSess ? `Executed & allowed for session: ${pm.server}:${pm.tool}` : `Executed ${pm.server}:${pm.tool}`,
            "success",
            "",
            null,
            { announce: false },
          );
          finalizeCard(
            decision,
            isSess ? "is-session-approved" : "is-approved",
            badge,
            String(d.result || "Completed."),
            { isAlert: false, announcement: `MCP tool ${pm.server}:${pm.tool} ${badge}.` },
          );
        } else if (res.status === 403) {
          showToast(errMsg || "Blocked by policy", "error", "MCP Policy Blocked", null, { announce: false });
          finalizeCard(
            "blocked",
            "is-blocked",
            "Blocked by Policy",
            `Blocked by policy: ${errMsg}`,
            { isAlert: true, announcement: `MCP tool ${pm.server}:${pm.tool} Blocked by Policy: ${errMsg}` },
          );
        } else {
          showInlineError("Execution Failed", errMsg, { switchToRetry: true, triggerBtn });
          showToast(errMsg || "Tool failed", "error");
        }
      } catch (err) {
        const netMsg = (err && err.message) ? err.message : "Network error";
        showInlineError(
          mode === "deny" ? "Deny Failed" : "Execution Failed",
          mode === "deny" ? `Failed to record denial: ${netMsg}` : `MCP execution failed: ${netMsg}`,
          { switchToRetry: mode !== "deny", triggerBtn },
        );
        showToast(
          mode === "deny" ? `Deny failed: ${netMsg}` : `MCP execution failed: ${netMsg}`,
          "error",
        );
      }
    };

    if (btnAllowOnce) {
      btnAllowOnce.addEventListener("click", () => executeDecision("allow_once", btnAllowOnce));
    }
    if (btnAllowSession) {
      btnAllowSession.addEventListener("click", () => executeDecision("allow_session", btnAllowSession));
    }
    if (btnDeny) {
      btnDeny.addEventListener("click", () => executeDecision("deny", btnDeny));
    }
  }

  const statusStrip = body.querySelector(".security-status-strip[data-action-id]");
  if (statusStrip && pending && pending.action_id) {
    const actionId = pending.action_id;
    const inspectBtn = statusStrip.querySelector(".btn-inspect-security-action");
    if (inspectBtn) {
      inspectBtn.addEventListener("click", () => {
        TrustStateStore.openDrawer({ highlightActionId: actionId });
      });
    }
    if (extra && extra.fromHistoryReload) {
      // Reconcile reloaded history against server truth instead of resurrecting stale approval buttons
      TrustStateStore.syncFromServer();
    } else if (!pending.resolved) {
      TrustStateStore.upsertPendingAction(pending, { autoOpen: true });
    }
  }

  if (extra && extra.pending_question && !pending) {
    showChatQuestionDock(extra.pending_question);
  }
  wireDevServerStopButtons(body);

  const btnEnablePc = body.querySelector(".btn-enable-pc-control");
  if (btnEnablePc && promptForRetry) {
    btnEnablePc.addEventListener("click", async () => {
      btnEnablePc.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/desktop/control_toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: true, confirm: true }),
        });
        const data = await res.json();
        if (data.success) {
          const chkPc = document.getElementById("chk-pc-control-mode");
          const btnAbort = document.getElementById("btn-pc-abort");
          if (chkPc) chkPc.checked = true;
          if (btnAbort) btnAbort.classList.remove("hidden");
          syncChatOptionsUI();
          regeneratePrompt(promptForRetry, {
            botMsgId: id,
            sessionMsgRef: (extra && extra.sessionMsgRef) || null,
            sessionMsgId: msg.dataset.sessionMsgId || "",
          });
        } else {
          btnEnablePc.disabled = false;
        }
      } catch {
        btnEnablePc.disabled = false;
      }
    });
  }

  const btnContinue = body.querySelector(".btn-continue-msg");
  if (btnContinue) {
    btnContinue.addEventListener("click", () => {
      continueAssistantMessageInPlace(msg, text, {
        ...extra,
        userPrompt: promptForRetry,
      });
    });
  }
  if (isLatestAssistant && allAssistantMsgs.length > 1) {
    for (let i = 0; i < allAssistantMsgs.length - 1; i++) {
      const prevMsg = allAssistantMsgs[i];
      if (!prevMsg || prevMsg === msg) continue;
      prevMsg.querySelectorAll(".msg-footer-actions .btn-continue-msg").forEach((el) => el.remove());
      prevMsg.querySelectorAll(".msg-footer-actions .msg-truncation-notice").forEach((el) => el.remove());
    }
  }

  const btnCopy = body.querySelector(".btn-copy-msg");
  if (btnCopy) {
    btnCopy.addEventListener("click", () => copyToClipboard(text, btnCopy));
  }

  const btnEditAssistant = body.querySelector(".btn-edit-assistant-msg");
  if (btnEditAssistant) {
    btnEditAssistant.addEventListener("click", () => enterAssistantMessageEditMode(msg, text, extra));
  }

  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regenerateAssistantMessage(msg, promptForRetry, {
      sessionMsgRef: (extra && extra.sessionMsgRef) || null,
    }));
  }

  const btnFork = body.querySelector(".btn-fork-msg");
  if (btnFork) {
    btnFork.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      forkFromTurnId(tid, promptForRetry || text);
    });
  }

  const btnSplit = body.querySelector(".btn-split-msg");
  if (btnSplit) {
    btnSplit.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      const sessionMsgId =
        msg.getAttribute("data-session-msg-id") ||
        (msg.dataset && msg.dataset.sessionMsgId) ||
        (extra && extra.sessionMsgRef && extra.sessionMsgRef.id) ||
        "";
      cloneOrSplitChatSession(activeSessionId, {
        upToTurnId: tid || null,
        messageEl: msg,
        sessionMsgRef: (extra && extra.sessionMsgRef) || null,
        sessionMsgId: sessionMsgId || null,
      });
    });
  }

  const btnDelete = body.querySelector(".btn-delete-msg");
  if (btnDelete) {
    btnDelete.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      deleteTurnId(tid, msg);
    });
  }

  if (hasLocalVersions) {
    bindVersionSwitcherActions(body, id, extra && extra.sessionMsgRef);
  } else {
    bindVersionSwitcher(body, turnMeta);
  }

  const btnSaveSkill = body.querySelector(".btn-save-chat-skill");
  if (btnSaveSkill && promptForRetry) {
    btnSaveSkill.addEventListener("click", () => {
      openSkillDistillModal({
        prompt: promptForRetry,
        response: text,
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
        sourceBtn: btnSaveSkill,
      });
    });
  }

  attachFollowupChipHandlers(body.querySelector(".msg-followups-row"));

  const btnReadAloud = body.querySelector(".btn-read-aloud-msg");
  const readAloudSpeedSelect = body.querySelector(".read-aloud-speed-select");
  if (readAloudSpeedSelect) {
    readAloudSpeedSelect.value = String(getAudioSettings().ttsSpeed);
    readAloudSpeedSelect.addEventListener("change", () => {
      const nextSpeed = Number(readAloudSpeedSelect.value || 1);
      saveAudioSettings({ ttsSpeed: nextSpeed });
      if (_activeReadAloud && _activeReadAloud.btnEl === btnReadAloud && _activeReadAloud.audio) {
        _activeReadAloud.audio.playbackRate = nextSpeed;
        const lbl = btnReadAloud?.querySelector(".read-aloud-label");
        if (lbl) lbl.textContent = `Stop (${formatAudioSpeedLabel(nextSpeed)})`;
      }
    });
  }
  if (btnReadAloud) {
    btnReadAloud.addEventListener("click", () => {
      toggleReadAloudForMessage(msg, text, btnReadAloud, readAloudSpeedSelect);
    });
  }

  if (!(extra && (extra.preserveScroll || extra.skipScroll)) && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

export function updateAssistantTeamMessage(id, data, userPrompt = "", options = {}) {
  const msg = (options && options.msgEl) || document.getElementById(id);
  if (!msg) return;
  msg.classList.remove("msg-error-card");
  if (options && options.sessionMsgRef) {
    msg.dataset.sessionMsgId = ensureMessageId(options.sessionMsgRef);
  }
  const body = msg.querySelector(".msg-body");
  body.classList.remove("loading-indicator");
  const turnMeta = (options && options.turnMeta) || null;
  msg.setAttribute("data-raw-content", String((options && options.rawContent !== undefined) ? options.rawContent : (data?.response || "")));
  if (turnMeta) {
    applyTurnMetaAttributes(msg, turnMeta);
  }

  let filesHtml = "";
  if (data.saved_files && data.saved_files.length > 0) {
    filesHtml = `
      <div class="chat-team-files-list">
        ${data.saved_files.map(f => `<button type="button" class="team-file-pill" data-action="open-team-file" data-project-path="${escapeHtml(activeProjectPath || "")}" data-file-path="${escapeHtml(f)}" aria-label="Open project file ${escapeHtml(f)}" aria-current="${f === (typeof projectEditorState !== "undefined" ? projectEditorState.filePath : (currentOpenFile || "")) ? "true" : "false"}">${SVG_ICONS.file} ${escapeHtml(f)}</button>`).join("")}
      </div>
    `;
  }

  const promptForRetry = userPrompt || lastSentPrompt;
  const showTeamSaveSkill = !!(promptForRetry && (data.workflow_worthy !== false));
  const versionSwitcherHtml = typeof renderDagVersionSwitcherHtml === "function" ? renderDagVersionSwitcherHtml(turnMeta) : "";
  body.innerHTML = `
    <div class="chat-team-summary">
      <div class="chat-team-header">
        <span class="chat-team-title">${SVG_ICONS.users} Multi-Agent Team Sprint Completed</span>
        <span class="active-badge">4 Roles Synchronized</span>
      </div>
      <div>${formatMarkdown(data.response)}</div>
      ${filesHtml ? `<div class="mt-2"><strong>Saved Code Files (Click to inspect):</strong>${filesHtml}</div>` : ""}
      <div class="msg-footer-actions">
        ${versionSwitcherHtml}
        <div class="msg-footer-right msg-footer-btn-group">
          <button type="button" class="btn-msg-action btn-copy-msg" title="Copy team summary">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            <span>Copy</span>
          </button>
          ${promptForRetry ? `
            <button type="button" class="btn-msg-action btn-regenerate-msg" title="Re-run collaborative team workflow">
              <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
              <span>Regenerate</span>
            </button>
          ` : ""}
          ${showTeamSaveSkill ? `
            <button type="button" class="btn-msg-action btn-save-chat-skill" title="Distill team workflow into a reusable Skill">
              <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>
              <span>Save Skill</span>
            </button>
          ` : ""}
          <button type="button" class="btn-msg-action btn-read-aloud-msg" aria-pressed="false" title="Read this team summary aloud locally">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path><path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path></svg>
            <span class="read-aloud-label">Read Aloud</span>
          </button>
          <select class="read-aloud-speed-select hidden" aria-label="Read aloud playback speed" title="Playback speed">
            <option value="0.75">0.75x</option>
            <option value="1" selected>1.0x</option>
            <option value="1.25">1.25x</option>
            <option value="1.5">1.5x</option>
            <option value="2">2.0x</option>
          </select>
        </div>
      </div>
    </div>
  `;

  body.querySelectorAll(".team-file-pill").forEach((pillBtn) => {
    pillBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const projPath = pillBtn.getAttribute("data-project-path") || activeProjectPath;
      const filePath = pillBtn.getAttribute("data-file-path");
      await openDeliverableProjectFile(projPath, filePath);
    });
  });

  const btnCopy = body.querySelector(".btn-copy-msg");
  if (btnCopy) {
    btnCopy.addEventListener("click", () => copyToClipboard(data.response, btnCopy));
  }
  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regeneratePrompt(promptForRetry, {
      botMsgId: id,
      sessionMsgRef: (options && options.sessionMsgRef) || null,
      sessionMsgId: msg.dataset.sessionMsgId || "",
      isTeam: true,
    }));
  }
  bindVersionSwitcher(body, turnMeta);

  const btnSaveSkill = body.querySelector(".btn-save-chat-skill");
  if (btnSaveSkill && promptForRetry) {
    btnSaveSkill.addEventListener("click", () => {
      openSkillDistillModal({
        prompt: promptForRetry,
        response: data.response || "",
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
        sourceBtn: btnSaveSkill,
      });
    });
  }

  const btnTeamReadAloud = body.querySelector(".btn-read-aloud-msg");
  const teamSpeedSelect = body.querySelector(".read-aloud-speed-select");
  if (teamSpeedSelect) {
    teamSpeedSelect.value = String(getAudioSettings().ttsSpeed);
    teamSpeedSelect.addEventListener("change", () => {
      const nextSpeed = Number(teamSpeedSelect.value || 1);
      saveAudioSettings({ ttsSpeed: nextSpeed });
      if (_activeReadAloud && _activeReadAloud.btnEl === btnTeamReadAloud && _activeReadAloud.audio) {
        _activeReadAloud.audio.playbackRate = nextSpeed;
        const lbl = btnTeamReadAloud?.querySelector(".read-aloud-label");
        if (lbl) lbl.textContent = `Stop (${formatAudioSpeedLabel(nextSpeed)})`;
      }
    });
  }
  if (btnTeamReadAloud) {
    btnTeamReadAloud.addEventListener("click", () => {
      toggleReadAloudForMessage(msg, data.response || "", btnTeamReadAloud, teamSpeedSelect);
    });
  }

  if (!(options && (options.preserveScroll || options.skipScroll)) && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

export async function saveGeneratedImageAs(dataUrl, filename, btnEl) {
  const safeName = filename || `pai-image-${Date.now()}.png`;
  const origHtml = btnEl ? btnEl.innerHTML : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "Choose Folder...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/image/save_as`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data_url: dataUrl, filename: safeName }),
    });
    const out = await res.json().catch(() => ({}));
    if (res.ok && out.success) {
      if (typeof showToast === "function") {
        showToast(`Image saved to: ${out.saved_path}`, "success", "Saved");
      }
      if (btnEl) {
        btnEl.textContent = "Saved ✓";
        setTimeout(() => {
          btnEl.innerHTML = origHtml;
          btnEl.disabled = false;
        }, 2000);
        return;
      }
    } else if (!out.cancelled) {
      if (typeof showToast === "function") {
        showToast(out.error || "Could not save image to selected folder.", "error", "Save Failed");
      }
    }
  } catch (err) {
    if (typeof showToast === "function") {
      showToast(`Save failed: ${err.message || err}`, "error", "Save Failed");
    }
  }
  if (btnEl) {
    btnEl.innerHTML = origHtml;
    btnEl.disabled = false;
  }
}

export function updateAssistantMessageImage(id, dataUrl, prompt, model, filename, options = {}) {
  const msg = (options && options.msgEl) || document.getElementById(id);
  if (!msg) return;
  msg.classList?.remove("msg-error-card");
  if (options && options.sessionMsgRef && msg.dataset) {
    msg.dataset.sessionMsgId = ensureMessageId(options.sessionMsgRef);
  }
  const body = msg.querySelector(".msg-body");
  body.classList.remove("loading-indicator");
  const safeDataUrl = sanitizeImageDataUrl(dataUrl);
  const turnMeta = (options && options.turnMeta) || null;
  if (typeof msg.setAttribute === "function") {
    msg.setAttribute("data-raw-content", String((options && options.rawContent !== undefined) ? options.rawContent : (prompt || "")));
  }
  if (turnMeta && typeof applyTurnMetaAttributes === "function") {
    applyTurnMetaAttributes(msg, turnMeta);
  }
  const versionSwitcherHtml = typeof renderDagVersionSwitcherHtml === "function" ? renderDagVersionSwitcherHtml(turnMeta) : "";

  body.innerHTML = `
    <div class="chat-image-card">
      <div class="image-preview-wrap">
        <button type="button" class="generated-chat-image-btn" aria-label="Open full-size image: ${escapeHtml(prompt || "Generated image")}" title="Open full-size image">
          <img class="generated-chat-image" />
        </button>
      </div>
      <div class="image-actions">
        <div class="image-info">
          <span class="image-prompt-badge">"${escapeHtml(prompt)}"</span>
          <span class="image-model-badge">${SVG_ICONS.image} ${escapeHtml(model)}</span>
        </div>
        <button type="button" class="btn btn-sm btn-download-image" title="Choose Desktop or any folder to save image">
          <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"></path><polyline points="17 21 17 13 7 13 7 21"></polyline><polyline points="7 3 7 8 15 8"></polyline></svg>
          Save to Desktop / Folder...
        </button>
      </div>
      <div class="msg-footer-actions">
        ${versionSwitcherHtml}
        <button type="button" class="btn-msg-action btn-regenerate-msg" title="Re-generate image">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
          <span>Regenerate</span>
        </button>
      </div>
    </div>
  `;

  const imgBtnEl = body.querySelector(".generated-chat-image-btn");
  const imgEl = body.querySelector(".generated-chat-image");
  if (imgEl) {
    imgEl.alt = String(prompt || "");
    if (safeDataUrl) {
      imgEl.src = safeDataUrl;
    }
  }
  const openTarget = imgBtnEl || imgEl;
  if (openTarget && safeDataUrl) {
    openTarget.addEventListener("click", () => {
      window.open(safeDataUrl, "_blank");
    });
  } else if (imgBtnEl && !safeDataUrl) {
    imgBtnEl.disabled = true;
  }
  const btnSaveImg = body.querySelector(".btn-download-image");
  if (btnSaveImg) {
    if (safeDataUrl) {
      btnSaveImg.addEventListener("click", () => saveGeneratedImageAs(safeDataUrl, filename, btnSaveImg));
    } else {
      btnSaveImg.disabled = true;
    }
  }
  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regeneratePrompt(`/image ${prompt}`, {
      botMsgId: id,
      sessionMsgRef: (options && options.sessionMsgRef) || null,
      sessionMsgId: msg.dataset.sessionMsgId || "",
    }));
  }
  if (typeof bindVersionSwitcher === "function") {
    bindVersionSwitcher(body, turnMeta);
  }

  if (!(options && (options.preserveScroll || options.skipScroll)) && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

export function formatFriendlyChatError(rawErr) {
  let msg = String(rawErr || "An unexpected error occurred.").trim();
  msg = msg.replace(/^(?:Error:\s*)+/i, "").replace(/^Image generation failed:\s*/i, "").trim();
  const low = msg.toLowerCase();
  if (low.includes("excluded from chat history") || low.includes("local engine")) {
    return msg;
  }
  if (low.includes("ggml_cuda_init") || low.includes("load_backend:") || low.includes("ram graph capacity")) {
    return "Not enough free RAM/VRAM right now to run this heavy image model locally. Try clicking the RAM button (top-right) -> 'Optimize & Free Memory Now', switch to lighter 'sd-turbo', or enable Internet for Free Cloud FLUX.";
  }
  if (low.includes("timed out") || low.includes("timeout")) {
    return "The AI model took too long to respond on this request. If running a large 27B/FLUX model, try clicking RAM -> 'Optimize & Free Memory Now' first or click Retry below.";
  }
  if (low.includes("402") || low.includes("rate-limit") || low.includes("cooldown") || low.includes("temporarily busy")) {
    return msg;
  }
  if (low.includes("offline mode") || low.includes("internet access is disabled")) {
    return "Internet is currently turned OFF (Offline Mode). Enable the Internet toggle at the top bar or switch to an installed local model.";
  }
  msg = msg.replace(/[A-Za-z]:\\Users\\[^\\\s]+/gi, "<user>");
  if (msg.length > 280) {
    msg = msg.slice(0, 277) + "...";
  }
  return msg;
}

export function dismissAssistantErrorCard(botMsgId, sessionMsgRef = null) {
  const msg = document.getElementById(botMsgId);
  const sessionMsgId = (sessionMsgRef && sessionMsgRef.id) || (msg && msg.dataset.sessionMsgId) || "";
  const session = chatSessions.find(s => s.id === activeSessionId);

  if (session && Array.isArray(session.messages)) {
    let idx = sessionMsgRef ? session.messages.indexOf(sessionMsgRef) : -1;
    if (idx === -1 && sessionMsgId) {
      idx = session.messages.findIndex(m => m && m.id === sessionMsgId);
    }
    if (idx !== -1) {
      const rec = session.messages[idx];
      if (rec && Array.isArray(rec.versions) && rec.versions.length > 0) {
        // Restore prior valid version if this was a failed regeneration of an existing answer
        delete rec.status;
        delete rec.errorText;
        normalizeAssistantVersions(rec);
        saveChatSessions(session.id);
        rebuildChatHistoryFromSession(session);
        renderAssistantSessionRecord(botMsgId, rec, { sessionId: session.id, preserveScroll: true });
        return;
      }
      session.messages.splice(idx, 1);
      session.updatedAt = new Date().toISOString();
      saveChatSessions(session.id);
      rebuildChatHistoryFromSession(session);
    }
  }

  if (msg) {
    if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
      window.HugurOpenUIHost.unmountContainer(msg);
    }
    msg.remove();
  }

  if (session && (!session.messages || session.messages.length === 0)) {
    loadSessionMessages(session);
  }
}

export function updateAssistantError(id, errText, promptForRetry = "", opts = {}) {
  if (messagesList && typeof messagesList.setAttribute === "function") {
    messagesList.setAttribute("aria-busy", "false");
  }
  const msg = (opts && opts.msgEl) || document.getElementById(id);
  if (!msg) return;
  if (typeof msg.setAttribute === "function") {
    msg.setAttribute("aria-busy", "false");
  }
  msg.classList?.add("msg-error-card");
  if (opts && opts.sessionMsgRef && msg.dataset) {
    msg.dataset.sessionMsgId = ensureMessageId(opts.sessionMsgRef);
  }
  const body = msg.querySelector(".msg-body");
  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(body);
  }
  body.classList.remove("loading-indicator");
  const p = promptForRetry || (opts?.sessionMsgRef?.userPrompt) || lastSentPrompt;
  const friendly = formatFriendlyChatError(errText);
  if (window.HugurA11y && typeof window.HugurA11y.announceAlert === "function") {
    window.HugurA11y.announceAlert(`Assistant error: ${friendly}`);
  }
  body.innerHTML = `
    <div class="friendly-error-card">
      <p class="error-text">${escapeHtml(friendly)}</p>
    </div>
    <div class="msg-error-actions">
      ${p ? `<button type="button" class="btn-error-retry" title="Retry this request">Retry</button>` : ""}
      <button type="button" class="btn-error-dismiss" title="Dismiss this error card">Dismiss</button>
    </div>
  `;
  const btnRetry = body.querySelector(".btn-error-retry");
  if (btnRetry && p) {
    btnRetry.addEventListener("click", () => regeneratePrompt(p, {
      botMsgId: id,
      sessionMsgRef: (opts && opts.sessionMsgRef) || null,
      sessionMsgId: msg.dataset.sessionMsgId || "",
    }));
  }
  const btnDismiss = body.querySelector(".btn-error-dismiss");
  if (btnDismiss) {
    btnDismiss.addEventListener("click", () => dismissAssistantErrorCard(id, (opts && opts.sessionMsgRef) || null));
  }
  if (!(opts && (opts.preserveScroll || opts.skipScroll)) && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

// 3. Project Workspace System with Native Windows Folder Picker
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

function setProjectFileTreeCollapsed(collapsed) {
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

export function setupProjects() {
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

      __set_projectEditorLoadSeq(projectEditorLoadSeq + (1));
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

export function normalizePath(p) {
  if (!p || typeof p !== "string") return "";
  let norm = p.trim().replace(/\\/g, "/").replace(/\/+$/, "");
  if (/^[a-zA-Z]:/.test(norm)) {
    norm = norm[0].toUpperCase() + norm.slice(1);
  }
  return norm;
}

export function pathsMatch(p1, p2) {
  if (!p1 && !p2) return true;
  if (!p1 || !p2) return false;
  return normalizePath(p1).toLowerCase() === normalizePath(p2).toLowerCase();
}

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
    projectsData = data;
    activeProjectPath = data.active_project || "";
    const activeObj = (data.projects || []).find(p => pathsMatch(p.path, activeProjectPath));
    activeProjectName = activeObj ? activeObj.name : (activeProjectPath ? activeProjectPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace" : "");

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
    if (typeof loadPromptTemplates === "function") {
      loadPromptTemplates();
    }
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
      activeProjectPath = resolvedPath;

      // Refresh projects list to keep all components completely synchronized
      try {
        const listRes = await fetch(`${API_BASE}/api/projects`);
        const listData = await listRes.json();
        if (listData && (listData.success || Array.isArray(listData.projects))) {
          projectsData = listData;
        }
      } catch { /* ignore */ }

      const projObj = (projectsData.projects || []).find(p => pathsMatch(p.path, activeProjectPath));
      activeProjectName = projObj ? projObj.name : (activeProjectPath ? activeProjectPath.split(/[/\\]/).filter(Boolean).pop() || "Workspace" : "");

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
export function __set_activeProjectName(next) {
  activeProjectName = next;
  return activeProjectName;
}
export function __set_activeProjectPath(next) {
  activeProjectPath = next;
  return activeProjectPath;
}
export function __set_chatHistory(next) {
  chatHistory = next;
  return chatHistory;
}
export function __set_projectsData(next) {
  projectsData = next;
  return projectsData;
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("projects-workspaces", {
    isOpen: () => {
      const el = document.getElementById("projects-workspaces-drawer");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof setProjectsWorkspacesDrawerOpen === "function") {
        setProjectsWorkspacesDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}
