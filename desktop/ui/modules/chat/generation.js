// HUGUR Studio ES Module: chat/generation.js
import { btnSend, chatForm, chatInput, messagesList } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { API_BASE, escapeHtml } from "../state/store.js";
const _chatGenerationHooks = {};
export function registerGenerationHooks(hooks = {}) {
  Object.assign(_chatGenerationHooks, hooks);
}
export function assertGenerationHooksRegistered() {
  const missing = ["_cancelStreamingMarkdownJob", "applyTurnMetaAttributes", "dispatchChatRequest", "getPendingAttachmentWaitLabel", "get_activeChatJobs", "get_activeModel", "get_activeSessionId", "get_chatHistory", "get_chatSessions", "get_lastSentPrompt", "hasPendingAttachmentParses", "isSessionGenerating", "patchSidebarGeneratingState", "rebuildChatHistoryFromSession", "regeneratePrompt", "renderChatHistorySidebar", "renderHybridContentIntoContainer", "saveTurnToSessionById", "stopCompareColumnJob", "syncSendButtonForActiveSession"].filter((k) => typeof _chatGenerationHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/generation] Missing required hooks: ${missing.join(", ")}`);
  }
}



// -----------------------------------------------------------------------------
// Chat Generation State & Controller Management (Per-Session Stop / Abort)
// -----------------------------------------------------------------------------

export function setSendButtonState(state) {
  if (messagesList && typeof messagesList.setAttribute === "function") {
    messagesList.setAttribute("aria-busy", state === "generating" ? "true" : "false");
  }
  if (!btnSend) return;
  if (state === "generating") {
    btnSend.classList.add("btn-stop-mode");
    btnSend.setAttribute("type", "button");
    btnSend.setAttribute("title", "Stop generation (Cancel thinking & grounding)");
    btnSend.innerHTML = `
      <svg class="stop-icon" viewBox="0 0 24 24" width="16" height="16" fill="currentColor">
        <rect x="6" y="6" width="12" height="12" rx="2"></rect>
      </svg>
    `;
    btnSend.disabled = false;
  } else {
    const waitingAttachments = typeof (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.hasPendingAttachmentParses === "function" ? _chatGenerationHooks.hasPendingAttachmentParses : globalThis.hasPendingAttachmentParses) === "function" && (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.hasPendingAttachmentParses === "function" ? _chatGenerationHooks.hasPendingAttachmentParses : globalThis.hasPendingAttachmentParses)();
    const waitLabel = waitingAttachments ? (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.getPendingAttachmentWaitLabel === "function" ? _chatGenerationHooks.getPendingAttachmentWaitLabel : globalThis.getPendingAttachmentWaitLabel)() : "";
    btnSend.classList.remove("btn-stop-mode");
    btnSend.classList.toggle("is-waiting-attachments", waitingAttachments);
    btnSend.setAttribute("type", "submit");
    btnSend.setAttribute("title", waitingAttachments ? waitLabel : "Send message");
    btnSend.setAttribute("aria-label", waitingAttachments ? waitLabel : "Send message");
    btnSend.innerHTML = `
      <svg class="send-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <line x1="12" y1="19" x2="12" y2="5"></line>
        <polyline points="5 12 12 5 19 12"></polyline>
      </svg>
    `;
    btnSend.disabled = waitingAttachments;
  }
}

export function finalizeAbortedChatJob(jobInfo, payload = {}) {
  if (!jobInfo || jobInfo._finalized) return;
  jobInfo._finalized = true;

  if (jobInfo.taskId) {
    if (typeof (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks._cancelStreamingMarkdownJob === "function" ? _chatGenerationHooks._cancelStreamingMarkdownJob : globalThis._cancelStreamingMarkdownJob) === "function") {
      (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks._cancelStreamingMarkdownJob === "function" ? _chatGenerationHooks._cancelStreamingMarkdownJob : globalThis._cancelStreamingMarkdownJob)(jobInfo.taskId);
    }
    (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeChatJobs === "function" ? _chatGenerationHooks.get_activeChatJobs() : globalThis.activeChatJobs).delete(jobInfo.taskId);
  }
  if (jobInfo.pendingKey) {
    (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeChatJobs === "function" ? _chatGenerationHooks.get_activeChatJobs() : globalThis.activeChatJobs).delete(jobInfo.pendingKey);
  }

  const isContinue = Boolean(jobInfo.isContinue);
  const continuePrefix = isContinue ? String(jobInfo.continuePrefix || "") : "";
  const payloadText = typeof payload.partial_text === "string" ? payload.partial_text : "";
  const payloadThink = typeof payload.partial_thinking === "string" ? payload.partial_thinking : "";

  let partialText;
  let hasContinuationDelta = false;
  if (isContinue) {
    const rawStream = String(jobInfo.streamText || "");
    const clientDelta = !rawStream
      ? ""
      : (continuePrefix && rawStream.startsWith(continuePrefix)
          ? rawStream.slice(continuePrefix.length)
          : rawStream);
    let serverDelta;
    if (typeof payload.continuation_delta === "string") {
      serverDelta = payload.continuation_delta;
    } else if (continuePrefix && payloadText.startsWith(continuePrefix)) {
      serverDelta = payloadText.slice(continuePrefix.length);
    } else {
      serverDelta = payloadText;
    }
    const bestDelta = serverDelta.length > clientDelta.length ? serverDelta : clientDelta;
    hasContinuationDelta = Boolean(bestDelta.trim());
    partialText = continuePrefix + bestDelta;
  } else {
    partialText = payloadText.length > (jobInfo.streamText || "").length ? payloadText : (jobInfo.streamText || "");
  }
  const partialThink = payloadThink.length > (jobInfo.streamThink || "").length ? payloadThink : (jobInfo.streamThink || "");

  let storedRecord = jobInfo.targetMsgRef || null;
  if (isContinue) {
    if (hasContinuationDelta) {
      const partialRecord = {
        role: "assistant",
        text: partialText,
        thinking: partialThink,
        stopped: true,
        aborted: true,
        turn_id: jobInfo.continueTurnId || undefined,
        task_id: jobInfo.isPendingSubmit || jobInfo.isSyncFallback ? undefined : jobInfo.taskId,
        userPrompt: jobInfo.promptToSend || "",
        model: (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeModel === "function" ? _chatGenerationHooks.get_activeModel() : globalThis.activeModel),
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };
      storedRecord = (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.saveTurnToSessionById === "function" ? _chatGenerationHooks.saveTurnToSessionById : globalThis.saveTurnToSessionById)(jobInfo.targetSessionId, null, partialRecord, {
        isContinue: true,
        targetMsgRef: jobInfo.targetMsgRef || null,
        targetMsgId: jobInfo.targetMsgId || "",
      });
    }
    if ((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId) === jobInfo.targetSessionId) {
      const curSes = (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_chatSessions === "function" ? _chatGenerationHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s.id === (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId));
      if (curSes) (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.rebuildChatHistoryFromSession === "function" ? _chatGenerationHooks.rebuildChatHistoryFromSession : globalThis.rebuildChatHistoryFromSession)(curSes);
    }
  } else if (partialText.trim() || partialThink.trim()) {
    const partialRecord = {
      role: "assistant",
      text: partialText,
      thinking: partialThink,
      stopped: true,
      aborted: true,
      task_id: jobInfo.isPendingSubmit || jobInfo.isSyncFallback ? undefined : jobInfo.taskId,
      userPrompt: jobInfo.promptToSend || "",
      model: (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeModel === "function" ? _chatGenerationHooks.get_activeModel() : globalThis.activeModel),
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };
    storedRecord = (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.saveTurnToSessionById === "function" ? _chatGenerationHooks.saveTurnToSessionById : globalThis.saveTurnToSessionById)(jobInfo.targetSessionId, jobInfo.userMsgRecord, partialRecord);

    if ((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId) === jobInfo.targetSessionId) {
      if (jobInfo.promptToSend) {
        (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_chatHistory === "function" ? _chatGenerationHooks.get_chatHistory() : globalThis.chatHistory).push({ role: "user", content: jobInfo.promptToSend });
      }
      (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_chatHistory === "function" ? _chatGenerationHooks.get_chatHistory() : globalThis.chatHistory).push({ role: "assistant", content: partialText });
    }
  }

  if ((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId) === jobInfo.targetSessionId) {
    renderGenerationStopped(jobInfo.botMsgId, jobInfo.promptToSend, {
      partialText,
      partialThinking: partialThink,
      sessionMsgRef: storedRecord || jobInfo.targetMsgRef || null,
      sessionMsgId: jobInfo.targetMsgId || "",
    });
  }

  (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.syncSendButtonForActiveSession === "function" ? _chatGenerationHooks.syncSendButtonForActiveSession : globalThis.syncSendButtonForActiveSession)();
  if (typeof (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.patchSidebarGeneratingState === "function" ? _chatGenerationHooks.patchSidebarGeneratingState : globalThis.patchSidebarGeneratingState) === "function") {
    (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.patchSidebarGeneratingState === "function" ? _chatGenerationHooks.patchSidebarGeneratingState : globalThis.patchSidebarGeneratingState)(
      jobInfo.targetSessionId,
      typeof (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.isSessionGenerating === "function" ? _chatGenerationHooks.isSessionGenerating : globalThis.isSessionGenerating) === "function" ? (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.isSessionGenerating === "function" ? _chatGenerationHooks.isSessionGenerating : globalThis.isSessionGenerating)(jobInfo.targetSessionId) : false
    );
  } else {
    (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.renderChatHistorySidebar === "function" ? _chatGenerationHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  }
}

export function stopChatGenerationForSession(sessionId, options = {}) {
  const targetId = sessionId || (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId);
  const sessionJobs = Array.from((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeChatJobs === "function" ? _chatGenerationHooks.get_activeChatJobs() : globalThis.activeChatJobs).values()).filter(
    (j) => j.targetSessionId === targetId
  );
  if (sessionJobs.length === 0) {
    if (targetId === (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId)) {
      (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.syncSendButtonForActiveSession === "function" ? _chatGenerationHooks.syncSendButtonForActiveSession : globalThis.syncSendButtonForActiveSession)();
    }
    return false;
  }

  let stoppedCompare = false;
  sessionJobs.forEach((activeJob) => {
    if (activeJob.isCompareChild) {
      stoppedCompare = true;
      (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.stopCompareColumnJob === "function" ? _chatGenerationHooks.stopCompareColumnJob : globalThis.stopCompareColumnJob)(activeJob.taskId, { silentToast: true });
      return;
    }
    try {
      activeJob.abortController?.abort();
    } catch { /* ignore */ }

    if (!activeJob.isPendingSubmit) {
      try {
        if (activeJob.isSyncFallback) {
          fetch(`${API_BASE}/api/chat/abort`, { method: "POST" }).catch(() => {});
        } else if (activeJob.taskId) {
          fetch(`${API_BASE}/api/chat/stop`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: activeJob.taskId }),
          }).catch(() => {});
        }
      } catch { /* ignore */ }
    }

    finalizeAbortedChatJob(activeJob);
  });

  if (!options || !options.silentToast) {
    showToast(
      stoppedCompare ? "Stopped all active compare generations" : "Generation stopped for this conversation",
      "info"
    );
  }
  return true;
}

export function stopCurrentChatGeneration() {
  stopChatGenerationForSession((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId), { silentToast: false });
}

export function continueFromPartialResponse(partialText, originalPrompt = "") {
  if ((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.isSessionGenerating === "function" ? _chatGenerationHooks.isSessionGenerating : globalThis.isSessionGenerating)((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId))) {
    showToast("A response is already generating in this conversation", "info");
    return;
  }
  const snippet = String(partialText || "").trim().slice(-180);
  const continuationPrompt = snippet
    ? `Continue your previous response seamlessly from where it stopped without repeating what was already written.`
    : (originalPrompt || "Continue your previous response.");
  if (chatInput) {
    chatInput.value = continuationPrompt;
    chatForm?.dispatchEvent(new Event("submit"));
  }
}

export function continueAssistantMessageInPlace(msgEl, existingText = "", extra = {}) {
  if ((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.isSessionGenerating === "function" ? _chatGenerationHooks.isSessionGenerating : globalThis.isSessionGenerating)((typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId))) {
    showToast("A response is already generating in this conversation", "info");
    return;
  }
  const turnId = (
    (msgEl && typeof msgEl.getAttribute === "function" && msgEl.getAttribute("data-turn-id")) ||
    (extra && extra.turnMeta && extra.turnMeta.turn_id) ||
    (extra && extra.sessionMsgRef && extra.sessionMsgRef.turn_id) ||
    ""
  ).trim();
  const promptForFallback = (extra && extra.userPrompt) || (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_lastSentPrompt === "function" ? _chatGenerationHooks.get_lastSentPrompt() : globalThis.lastSentPrompt) || "";
  const rawExisting = (
    (msgEl && typeof msgEl.getAttribute === "function" && msgEl.getAttribute("data-raw-content")) ||
    String(existingText || "")
  );

  // Fall back to separate continuation prompt when no persisted turn ID exists (unsaved local draft)
  if (!turnId || !msgEl || !msgEl.id) {
    continueFromPartialResponse(rawExisting, promptForFallback);
    return;
  }

  // Disable continue button immediately to prevent overlapping clicks
  const continueBtns = msgEl.querySelectorAll(".btn-continue-msg");
  continueBtns.forEach((btn) => { btn.disabled = true; });

  const body = msgEl.querySelector(".msg-body");
  if (body) {
    body.innerHTML = `
      <div class="stream-live-content"></div>
      <div class="loading-status-line">
        <span class="status-spinner"></span>
        <span class="status-note-text">Continuing response in place...</span>
      </div>
    `;
    const liveBox = body.querySelector(".stream-live-content");
    if (liveBox && rawExisting) {
      (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.renderHybridContentIntoContainer === "function" ? _chatGenerationHooks.renderHybridContentIntoContainer : globalThis.renderHybridContentIntoContainer)(liveBox, rawExisting, { isStreaming: true });
    }
  }
  if (typeof msgEl.setAttribute === "function") {
    msgEl.setAttribute("aria-busy", "true");
  }

  (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.dispatchChatRequest === "function" ? _chatGenerationHooks.dispatchChatRequest : globalThis.dispatchChatRequest)(promptForFallback || "Continue", msgEl.id, [], null, false, {
    isContinue: true,
    continueTurnId: turnId,
    continuePrefix: rawExisting,
    targetSessionId: (extra && extra.sessionId) || (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_activeSessionId === "function" ? _chatGenerationHooks.get_activeSessionId() : globalThis.activeSessionId),
    targetMsgRef: (extra && extra.sessionMsgRef) || null,
    targetMsgId: (msgEl.dataset && msgEl.dataset.sessionMsgId) || (extra && extra.sessionMsgId) || "",
  });
}

export function renderGenerationStopped(id, userPrompt = "", opts = {}) {
  if (messagesList && typeof messagesList.setAttribute === "function") {
    messagesList.setAttribute("aria-busy", "false");
  }
  const msg = opts.msgEl || document.getElementById(id);
  if (!msg) return;
  if (typeof msg.setAttribute === "function") {
    msg.setAttribute("aria-busy", "false");
  }
  if (opts.turnMeta && typeof (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.applyTurnMetaAttributes === "function" ? _chatGenerationHooks.applyTurnMetaAttributes : globalThis.applyTurnMetaAttributes) === "function") {
    (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.applyTurnMetaAttributes === "function" ? _chatGenerationHooks.applyTurnMetaAttributes : globalThis.applyTurnMetaAttributes)(msg, opts.turnMeta);
  }
  const body = msg.querySelector(".msg-body");
  if (!body) return;

  const existingLiveEl = body.querySelector(".stream-live-content");
  const existingThinkEl = body.querySelector(".stream-think-preview pre");
  const partialText = typeof opts.partialText === "string"
    ? opts.partialText
    : (existingLiveEl ? existingLiveEl.innerText : "");
  const partialThinking = typeof opts.partialThinking === "string"
    ? opts.partialThinking
    : (existingThinkEl ? existingThinkEl.textContent : "");

  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(body);
  }
  msg.classList.remove("msg-error-card");
  body.classList.remove("loading-indicator");

  const promptForRetry = userPrompt || (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.get_lastSentPrompt === "function" ? _chatGenerationHooks.get_lastSentPrompt() : globalThis.lastSentPrompt);
  const hasPartialText = Boolean(partialText && partialText.trim());
  const hasPartialThink = Boolean(partialThinking && partialThinking.trim());
  const hasAnyPartial = hasPartialText || hasPartialThink;

  body.innerHTML = "";

  if (hasPartialThink) {
    const thinkBox = document.createElement("details");
    thinkBox.className = "thinking-accordion mb-2";
    thinkBox.innerHTML = `<summary class="thinking-summary"><span>Thinking Process (Partial)</span></summary><div class="thinking-body"><pre></pre></div>`;
    const pre = thinkBox.querySelector("pre");
    if (pre) pre.textContent = partialThinking;
    body.appendChild(thinkBox);
  }

  if (hasPartialText) {
    if (typeof msg.setAttribute === "function") {
      msg.setAttribute("data-raw-content", partialText);
    }
    const contentDiv = document.createElement("div");
    contentDiv.className = "stopped-partial-content";
    (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.renderHybridContentIntoContainer === "function" ? _chatGenerationHooks.renderHybridContentIntoContainer : globalThis.renderHybridContentIntoContainer)(contentDiv, partialText, { isStreaming: false });
    body.appendChild(contentDiv);
  }

  const noticeBar = document.createElement("div");
  noticeBar.className = "stopped-notice-bar";
  const statusLabel = hasAnyPartial
    ? "Stopped by user · Partial response saved"
    : "Stopped by user";

  noticeBar.innerHTML = `
    <div class="stopped-notice-status">
      <span class="stopped-notice-dot"></span>
      <span>${escapeHtml(statusLabel)}</span>
    </div>
    <div class="stopped-notice-actions">
      ${hasPartialText ? `<button type="button" class="btn-stopped-action btn-continue-msg" title="Continue generating from partial response">Continue</button>` : ""}
      ${promptForRetry ? `<button type="button" class="btn-stopped-action btn-regenerate-msg" title="Retry generation from scratch">Retry</button>` : ""}
    </div>
  `;
  body.appendChild(noticeBar);

  const btnContinue = noticeBar.querySelector(".btn-continue-msg");
  if (btnContinue) {
    btnContinue.addEventListener("click", () => {
      const turnId = (
        msg.getAttribute("data-turn-id") ||
        (opts && opts.turnMeta && opts.turnMeta.turn_id) ||
        (opts && opts.sessionMsgRef && opts.sessionMsgRef.turn_id) ||
        ""
      ).trim();
      if (turnId) {
        continueAssistantMessageInPlace(msg, partialText, {
          turnMeta: opts && opts.turnMeta ? opts.turnMeta : null,
          sessionMsgRef: (opts && opts.sessionMsgRef) || null,
          sessionMsgId: (msg.dataset && msg.dataset.sessionMsgId) || (opts && opts.sessionMsgId) || "",
          userPrompt: promptForRetry,
        });
      } else {
        continueFromPartialResponse(partialText, promptForRetry);
      }
    });
  }

  const btnRegen = noticeBar.querySelector(".btn-regenerate-msg");
  if (btnRegen && promptForRetry) {
    btnRegen.addEventListener("click", () => (typeof _chatGenerationHooks !== "undefined" && typeof _chatGenerationHooks.regeneratePrompt === "function" ? _chatGenerationHooks.regeneratePrompt : globalThis.regeneratePrompt)(promptForRetry, {
      botMsgId: id,
      sessionMsgRef: opts?.sessionMsgRef || null,
      sessionMsgId: msg.dataset.sessionMsgId || opts?.sessionMsgId || "",
    }));
  }
}
