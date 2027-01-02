// HUGUR Studio ES Module: chat/session_jobs.js
import { setSendButtonState } from "./generation.js";
import {
  buildHeuristicChatTitle,
  isAutoTitleEnabled,
  requestSessionTitleGeneration,
} from "./session_export.js";
import { currentChatTitle } from "../client/bridge.js";
import { invokeTauri } from "../client/lifecycle.js";
import { API_BASE } from "../state/store.js";
const _chatSessionJobsHooks = {};
export function registerSessionJobsHooks(hooks = {}) {
  Object.assign(_chatSessionJobsHooks, hooks);
}
export function assertSessionJobsHooksRegistered() {
  const missing = ["buildAssistantVersionSnapshot", "ensureMessageId", "ensureSessionMessagesLoaded", "formatBytes", "getActiveModelContextWindow", "get_MAX_STORED_THUMBNAIL_CHARS", "get_activeChatJobs", "get_activeModel", "get_activeSessionId", "get_chatHistoryStore", "get_chatSessions", "invalidateSessionSearchCache", "isErrorAssistantRecord", "isSafeImageDataUrl", "loadSessionMessages", "renderChatHistorySidebar", "streamChatJobUntilComplete", "syncRecordTopLevelFromVersion"].filter((k) => typeof _chatSessionJobsHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/session_jobs] Missing required hooks: ${missing.join(", ")}`);
  }
}


export function sanitizeAttachmentForStorage(att, includeThumbnail = true) {
  if (!att || typeof att !== "object") return att;
  const safeThumb = includeThumbnail && (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.isSafeImageDataUrl === "function" ? _chatSessionJobsHooks.isSafeImageDataUrl : globalThis.isSafeImageDataUrl)(att.thumbnail_data_url) && att.thumbnail_data_url.length <= (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_MAX_STORED_THUMBNAIL_CHARS === "function" ? _chatSessionJobsHooks.get_MAX_STORED_THUMBNAIL_CHARS() : globalThis.MAX_STORED_THUMBNAIL_CHARS)
    ? att.thumbnail_data_url
    : "";
  const tokEst = typeof att.token_estimate === "number"
    ? att.token_estimate
    : (typeof att.estimated_tokens === "number" ? att.estimated_tokens : null);
  const totalSheets = typeof att.total_sheets === "number"
    ? att.total_sheets
    : (typeof att.sheet_count === "number" && att.sheet_count > 0 ? att.sheet_count : null);
  return {
    attachment_id: att.attachment_id || "",
    session_id: att.session_id || ((typeof (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId) !== "undefined" && (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId)) ? (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId) : "default_session"),
    name: att.name || att.filename || "attachment",
    type: att.type || "file",
    mime_type: att.mime_type || "",
    size: Number(att.size) || 0,
    size_str: att.size_str || (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.formatBytes === "function" ? _chatSessionJobsHooks.formatBytes : globalThis.formatBytes)(att.size),
    char_count: Number(att.char_count) || 0,
    estimated_tokens: tokEst,
    token_estimate: tokEst,
    truncated: Boolean(att.truncated),
    truncation_reason: att.truncation_reason || "",
    total_sheets: totalSheets,
    parsed_sheets: typeof att.parsed_sheets === "number" ? att.parsed_sheets : null,
    sheet_count: typeof att.sheet_count === "number" ? att.sheet_count : (totalSheets || 0),
    page_count: typeof att.page_count === "number" ? att.page_count : 0,
    chunk_count: typeof att.chunk_count === "number" ? att.chunk_count : 0,
    fit_mode: att.fit_mode || att.recommended_fit_mode || "inline",
    recommended_fit_mode: att.recommended_fit_mode || att.fit_mode || "inline",
    exceeds_window: Boolean(att.exceeds_window),
    context_window: typeof att.context_window === "number" ? att.context_window : (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.getActiveModelContextWindow === "function" ? _chatSessionJobsHooks.getActiveModelContextWindow : globalThis.getActiveModelContextWindow)(),
    thumbnail_url: att.thumbnail_url || "",
    preview_url: att.preview_url || "",
    vault_saved: Boolean(att.vault_saved || att.attachment_id),
    source: att.source || "picker",
    preview: String(att.preview || "").slice(0, 200),
    thumbnail_data_url: safeThumb,
  };
}

export function sanitizeSessionsForStorage(sessions, includeThumbnails = true) {
  if (!Array.isArray(sessions)) return [];
  return sessions.map((ses) => {
    if (!ses || typeof ses !== "object") return ses;
    const msgs = Array.isArray(ses.messages)
      ? ses.messages.map((msg) => {
          if (!msg || typeof msg !== "object" || !Array.isArray(msg.attachments) || msg.attachments.length === 0) {
            return msg;
          }
          return {
            ...msg,
            attachments: msg.attachments.map((att) => sanitizeAttachmentForStorage(att, includeThumbnails)),
          };
        })
      : [];
    return { ...ses, messages: msgs };
  });
}

export function saveChatSessions(sessionId, options = {}) {
  const activeId = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId);
  const targetId = sessionId || activeId;
  const sessions = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatSessions === "function" ? _chatSessionJobsHooks.get_chatSessions() : globalThis.chatSessions);
  const invalidateFn = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.invalidateSessionSearchCache === "function" ? _chatSessionJobsHooks.invalidateSessionSearchCache : globalThis.invalidateSessionSearchCache);
  if (targetId && Array.isArray(sessions) && typeof invalidateFn === "function") {
    const targetSession = sessions.find((s) => s && s.id === targetId);
    if (targetSession) {
      invalidateFn(targetSession);
    }
  }
  const chatHistoryStore = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatHistoryStore === "function" ? _chatSessionJobsHooks.get_chatHistoryStore() : globalThis.chatHistoryStore);
  return chatHistoryStore.markDirty(targetId, options);
}

export function showSystemNotification(title, body) {
  try {
    const notifyEnabled = localStorage.getItem("pai_notify_complete") !== "false";
    if (!notifyEnabled) return;
    if (!("Notification" in window)) return;

    if (Notification.permission === "granted") {
      const n = new Notification(title, {
        body: body,
        icon: "icons/icon.png"
      });
      n.onclick = () => {
        window.focus();
        if (typeof invokeTauri === "function") {
          invokeTauri("app_window_unminimize");
        }
      };
    } else if (Notification.permission !== "denied") {
      Notification.requestPermission().then(perm => {
        if (perm === "granted") {
          const n = new Notification(title, {
            body: body,
            icon: "icons/icon.png"
          });
          n.onclick = () => {
            window.focus();
            if (typeof invokeTauri === "function") {
              invokeTauri("app_window_unminimize");
            }
          };
        }
      });
    }
  } catch { /* ignore */ }
}

export function saveTurnToSessionById(sessionId, userRecord, assistantRecord, options = {}) {
  let session = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatSessions === "function" ? _chatSessionJobsHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === sessionId);
  if (!session) {
    session = {
      id: sessionId || ("session_" + Date.now()),
      title: "New Conversation",
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      pinned: false,
      titleEdited: false,
      messages: [],
      _messagesLoaded: true,
    };
    (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatSessions === "function" ? _chatSessionJobsHooks.get_chatSessions() : globalThis.chatSessions).unshift(session);
  }
  if (!Array.isArray(session.messages)) {
    session.messages = [];
  }
  session._messagesLoaded = true;

  (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.ensureMessageId === "function" ? _chatSessionJobsHooks.ensureMessageId : globalThis.ensureMessageId)(assistantRecord);
  if (userRecord) (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.ensureMessageId === "function" ? _chatSessionJobsHooks.ensureMessageId : globalThis.ensureMessageId)(userRecord);

  let storedRecord;
  if (options && options.isContinue) {
    let targetIdx = -1;
    if (options.targetMsgRef) {
      targetIdx = session.messages.indexOf(options.targetMsgRef);
    }
    if (targetIdx === -1 && options.targetMsgId) {
      targetIdx = session.messages.findIndex(m => m && m.id === options.targetMsgId);
    }
    if (targetIdx === -1 && assistantRecord.turn_id) {
      targetIdx = session.messages.findIndex(m => m && m.role === "assistant" && m.turn_id === assistantRecord.turn_id);
    }
    if (targetIdx !== -1) {
      const existing = session.messages[targetIdx];
      existing.text = assistantRecord.text;
      existing.timestamp = assistantRecord.timestamp;
      existing.finish_reason = assistantRecord.finish_reason || null;
      if (assistantRecord.inference_telemetry) {
        existing.inference_telemetry = assistantRecord.inference_telemetry;
      }
      if (assistantRecord.context_telemetry) {
        existing.context_telemetry = assistantRecord.context_telemetry;
      }
      if (assistantRecord.turn_id) {
        existing.turn_id = assistantRecord.turn_id;
      }
      if (assistantRecord.task_id) {
        existing.task_id = assistantRecord.task_id;
      }
      if (assistantRecord.thinking) {
        existing.thinking = assistantRecord.thinking;
      }
      if (assistantRecord.stopped) {
        existing.stopped = true;
        if (assistantRecord.aborted) {
          existing.aborted = true;
        }
      } else {
        delete existing.stopped;
        delete existing.aborted;
      }
      delete existing.status;
      delete existing.errorText;
      if (Array.isArray(existing.versions) && existing.versions.length > 0) {
        const vIdx = typeof existing.activeVersionIndex === "number"
          ? Math.max(0, Math.min(existing.activeVersionIndex, existing.versions.length - 1))
          : existing.versions.length - 1;
        existing.versions[vIdx] = {
          ...existing.versions[vIdx],
          text: existing.text,
          finish_reason: existing.finish_reason,
          inference_telemetry: existing.inference_telemetry || existing.versions[vIdx].inference_telemetry || null,
          timestamp: existing.timestamp,
        };
      }
      storedRecord = existing;
    } else {
      session.messages.push(assistantRecord);
      storedRecord = assistantRecord;
    }
  } else if (options && options.isRegenerate) {
    let targetIdx = -1;
    if (options.targetMsgRef) {
      targetIdx = session.messages.indexOf(options.targetMsgRef);
    }
    if (targetIdx === -1 && options.targetMsgId) {
      targetIdx = session.messages.findIndex(m => m && m.id === options.targetMsgId);
    }

    if (targetIdx !== -1) {
      const existing = session.messages[targetIdx];
      if ((typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.isErrorAssistantRecord === "function" ? _chatSessionJobsHooks.isErrorAssistantRecord : globalThis.isErrorAssistantRecord)(assistantRecord)) {
        // Preserve any prior valid versions if regenerating an already-versioned reply fails
        existing.status = "error";
        existing.errorText = assistantRecord.errorText || "Execution error";
        existing.text = "";
        existing.timestamp = assistantRecord.timestamp;
        existing.userPrompt = assistantRecord.userPrompt || existing.userPrompt || (userRecord ? userRecord.text : "");
        storedRecord = existing;
      } else {
        const newSnap = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.buildAssistantVersionSnapshot === "function" ? _chatSessionJobsHooks.buildAssistantVersionSnapshot : globalThis.buildAssistantVersionSnapshot)(assistantRecord, assistantRecord.timestamp);
        const hadValidContent = !(typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.isErrorAssistantRecord === "function" ? _chatSessionJobsHooks.isErrorAssistantRecord : globalThis.isErrorAssistantRecord)(existing) && (
          (Array.isArray(existing.versions) && existing.versions.length > 0) ||
          !!(existing.text || existing.is_image || existing.is_team)
        );
        if (hadValidContent) {
          if (!Array.isArray(existing.versions) || existing.versions.length === 0) {
            existing.versions = [(typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.buildAssistantVersionSnapshot === "function" ? _chatSessionJobsHooks.buildAssistantVersionSnapshot : globalThis.buildAssistantVersionSnapshot)(existing, existing.timestamp)];
          }
          existing.versions.push(newSnap);
          existing.activeVersionIndex = existing.versions.length - 1;
        } else if (Array.isArray(existing.versions) && existing.versions.length > 0) {
          existing.versions.push(newSnap);
          existing.activeVersionIndex = existing.versions.length - 1;
        } else {
          existing.versions = [newSnap];
          existing.activeVersionIndex = 0;
        }
        delete existing.status;
        delete existing.errorText;
        existing.userPrompt = assistantRecord.userPrompt || existing.userPrompt || (userRecord ? userRecord.text : "");
        (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.syncRecordTopLevelFromVersion === "function" ? _chatSessionJobsHooks.syncRecordTopLevelFromVersion : globalThis.syncRecordTopLevelFromVersion)(existing, newSnap);
        storedRecord = existing;
      }
    } else {
      if (!(typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.isErrorAssistantRecord === "function" ? _chatSessionJobsHooks.isErrorAssistantRecord : globalThis.isErrorAssistantRecord)(assistantRecord)) {
        const snap = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.buildAssistantVersionSnapshot === "function" ? _chatSessionJobsHooks.buildAssistantVersionSnapshot : globalThis.buildAssistantVersionSnapshot)(assistantRecord, assistantRecord.timestamp);
        assistantRecord.versions = [snap];
        assistantRecord.activeVersionIndex = 0;
      }
      session.messages.push(assistantRecord);
      storedRecord = assistantRecord;
    }
  } else {
    const msgs = session.messages;
    const alreadyHasUser = userRecord && msgs && msgs.length > 0 && msgs.some(m => m === userRecord || (m.role === "user" && m.id && userRecord.id && m.id === userRecord.id) || (m.role === "user" && m.text === userRecord.text));
    if (userRecord && !alreadyHasUser) {
      session.messages.push(userRecord);
    }
    if (!(typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.isErrorAssistantRecord === "function" ? _chatSessionJobsHooks.isErrorAssistantRecord : globalThis.isErrorAssistantRecord)(assistantRecord) && (!Array.isArray(assistantRecord.versions) || assistantRecord.versions.length === 0)) {
      const snap = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.buildAssistantVersionSnapshot === "function" ? _chatSessionJobsHooks.buildAssistantVersionSnapshot : globalThis.buildAssistantVersionSnapshot)(assistantRecord, assistantRecord.timestamp);
      assistantRecord.versions = [snap];
      assistantRecord.activeVersionIndex = 0;
    }
    session.messages.push(assistantRecord);
    storedRecord = assistantRecord;
  }

  session.updatedAt = new Date().toISOString();

  if (userRecord && !session.titleEdited && (session.title === "New Conversation" || session.messages.filter(m => m.role === 'user').length <= 1)) {
    session.title = buildHeuristicChatTitle(userRecord.text || "", 60, "Conversation");
    if (currentChatTitle && session.id === (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId)) {
      currentChatTitle.textContent = session.title;
    }
  }

  if (!(options && options.skipSave)) {
    saveChatSessions(session.id);
  }
  (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.renderChatHistorySidebar === "function" ? _chatSessionJobsHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();

  // Trigger background LLM auto-titling once after the first completed user+assistant exchange
  const hasUserMsg = session.messages.some((m) => m && m.role === "user" && String(m.text || "").trim());
  const hasValidAssistantMsg = !(typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.isErrorAssistantRecord === "function" ? _chatSessionJobsHooks.isErrorAssistantRecord : globalThis.isErrorAssistantRecord)(assistantRecord) && Boolean(String(assistantRecord?.text || "").trim());
  if (
    !session.ephemeral &&
    !session.titleEdited &&
    !session._autoTitleRequested &&
    hasUserMsg &&
    hasValidAssistantMsg &&
    isAutoTitleEnabled()
  ) {
    Promise.resolve(requestSessionTitleGeneration(session.id, { force: false })).catch(() => {});
  }
  return storedRecord;
}

export function getActiveJobForSession(sessionId) {
  if (!sessionId) return undefined;
  return Array.from((typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeChatJobs === "function" ? _chatSessionJobsHooks.get_activeChatJobs() : globalThis.activeChatJobs).values()).find(j => j.targetSessionId === sessionId);
}

export function isSessionGenerating(sessionId) {
  return Boolean(getActiveJobForSession(sessionId));
}

export function syncSendButtonForActiveSession() {
  setSendButtonState(isSessionGenerating((typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId)) ? "generating" : "idle");
}

export function _sessionHasTurnForJob(session, taskId, userText, assistantText) {
  if (!session || !Array.isArray(session.messages)) return false;
  if (taskId && session.messages.some(m => m && m.role === "assistant" && m.task_id === taskId)) {
    return true;
  }
  if (!assistantText) return false;
  return session.messages.some(
    m => m && m.role === "assistant" && m.text === assistantText && (!userText || !m.userPrompt || m.userPrompt === userText)
  );
}

export async function reconcileBackendChatJobs() {
  try {
    const res = await fetch(`${API_BASE}/api/chat/jobs`);
    if (!res.ok) return;
    const data = await res.json().catch(() => null);
    if (!data || !data.success || !Array.isArray(data.jobs) || data.jobs.length === 0) return;

    let sessionsChanged = false;
    const dirtyReconciledIds = new Set();
    const jobsOldestFirst = [...data.jobs].reverse();
    const reattachedTaskIds = [];

    for (const job of jobsOldestFirst) {
      if (!job || !job.task_id || !job.session_id) continue;
      if (job.ephemeral) continue;
      const taskId = job.task_id;
      const existingJob = typeof (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeChatJobs === "function" ? _chatSessionJobsHooks.get_activeChatJobs() : globalThis.activeChatJobs) !== "undefined" ? (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeChatJobs === "function" ? _chatSessionJobsHooks.get_activeChatJobs() : globalThis.activeChatJobs).get(taskId) : null;
      if (job.compare_group_id || (existingJob && existingJob.isCompareChild)) continue;
      const sessionId = job.session_id;
      const promptText = String(job.prompt || (job.user_record && job.user_record.text) || "").trim();
      const userRecord = job.user_record || {
        role: "user",
        text: promptText,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };

      let session = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatSessions === "function" ? _chatSessionJobsHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === sessionId);
      if (!session) {
        let cleanTitle = promptText.replace(/^[/#*\-\s]+/, "").trim();
        if (cleanTitle.length > 28) cleanTitle = cleanTitle.substring(0, 28) + "...";
        session = {
          id: sessionId,
          title: cleanTitle || "Conversation",
          createdAt: job.created_at ? new Date(job.created_at * 1000).toISOString() : new Date().toISOString(),
          updatedAt: job.updated_at ? new Date(job.updated_at * 1000).toISOString() : new Date().toISOString(),
          messages: [],
          _messagesLoaded: true,
        };
        (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatSessions === "function" ? _chatSessionJobsHooks.get_chatSessions() : globalThis.chatSessions).unshift(session);
        sessionsChanged = true;
        dirtyReconciledIds.add(sessionId);
      } else {
        await (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.ensureSessionMessagesLoaded === "function" ? _chatSessionJobsHooks.ensureSessionMessagesLoaded : globalThis.ensureSessionMessagesLoaded)(session);
      }

      if (job.status === "running") {
        if ((typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeChatJobs === "function" ? _chatSessionJobsHooks.get_activeChatJobs() : globalThis.activeChatJobs).has(taskId)) continue;
        const msgs = session.messages || [];
        const lastMsg = msgs[msgs.length - 1];
        if (promptText && (!lastMsg || lastMsg.role !== "user" || lastMsg.text !== promptText)) {
          session.messages.push(userRecord);
          session.updatedAt = new Date().toISOString();
          sessionsChanged = true;
          dirtyReconciledIds.add(sessionId);
        }
        const botMsgId = "msg-reattached-" + taskId;
        const hasEventCount = typeof job.event_count === "number" && job.event_count > 0;
        const jobInfo = {
          taskId,
          targetSessionId: sessionId,
          botMsgId,
          promptToSend: promptText,
          userMsgRecord: userRecord,
          isTeam: false,
          abortController: new AbortController(),
          lastPhase: job.phase || "Reasoning and generating in background...",
          streamText: hasEventCount ? String(job.partial_text || "") : "",
          streamThink: hasEventCount ? String(job.partial_thinking || "") : "",
          streamOffset: hasEventCount ? job.event_count : 0,
          startTime: job.created_at ? job.created_at * 1000 : Date.now(),
        };
        (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeChatJobs === "function" ? _chatSessionJobsHooks.get_activeChatJobs() : globalThis.activeChatJobs).set(taskId, jobInfo);
        reattachedTaskIds.push(taskId);
      } else if (job.status === "completed" && job.result) {
        const resObj = job.result || {};
        const continueTurnId = String(job.continue_turn_id || resObj.continued_turn_id || "").trim();
        const assistantText = resObj.response || (resObj.is_image ? `[Generated Image: ${resObj.prompt}]` : `[Action Completed]`);
        if (!_sessionHasTurnForJob(session, taskId, promptText, assistantText)) {
          const existingMsg = continueTurnId
            ? ((session.messages || []).find((m) => m && m.role === "assistant" && m.turn_id === continueTurnId) || null)
            : null;
          const assistantMsgRecord = {
            role: "assistant",
            text: assistantText,
            factcheck: resObj.factcheck,
            grounding: resObj.grounding,
            is_image: !!resObj.is_image,
            image_url: resObj.image_url,
            model: resObj.model || job.model || (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeModel === "function" ? _chatSessionJobsHooks.get_activeModel() : globalThis.activeModel),
            filename: resObj.filename,
            is_team: !!resObj.is_team,
            teamData: resObj.is_team ? resObj : null,
            userPrompt: (existingMsg && existingMsg.userPrompt) || promptText,
            thinking: resObj.thinking || "",
            visual_data: resObj.visual_data || null,
            applied_skills: resObj.applied_skills || [],
            summoned_agents: resObj.summoned_agents || [],
            learned_skill: resObj.learned_skill || null,
            workflow_worthy: !!resObj.workflow_worthy,
            openui_profile: resObj.openui_profile || "off",
            openui_state: null,
            turn_id: continueTurnId || resObj.assistant_turn_id || undefined,
            task_id: taskId,
            timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          };
          if (continueTurnId) {
            saveTurnToSessionById(sessionId, null, assistantMsgRecord, {
              isContinue: true,
              targetMsgRef: existingMsg,
              targetMsgId: (existingMsg && existingMsg.id) || "",
            });
          } else {
            saveTurnToSessionById(sessionId, userRecord, assistantMsgRecord);
          }
          sessionsChanged = true;
        }
      } else if (job.status === "aborted") {
        const continueTurnId = String(job.continue_turn_id || "").trim();
        const continuePrefix = typeof job.continue_prefix === "string" ? job.continue_prefix : "";
        const partialText = String(job.partial_text || "");
        const partialThink = String(job.partial_thinking || "");
        if (continueTurnId) {
          if (partialText.trim()) {
            const existingMsg = (session.messages || []).find(
              (m) => m && m.role === "assistant" && m.turn_id === continueTurnId
            ) || null;
            const basePrefix = continuePrefix || (existingMsg ? String(existingMsg.text || "") : "");
            const combinedText = basePrefix && partialText.startsWith(basePrefix)
              ? partialText
              : (basePrefix + partialText);
            if (!_sessionHasTurnForJob(session, taskId, promptText, combinedText)) {
              const partialRecord = {
                role: "assistant",
                text: combinedText,
                thinking: partialThink,
                stopped: true,
                aborted: true,
                turn_id: continueTurnId,
                task_id: taskId,
                userPrompt: (existingMsg && existingMsg.userPrompt) || promptText,
                model: job.model || (existingMsg && existingMsg.model) || (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeModel === "function" ? _chatSessionJobsHooks.get_activeModel() : globalThis.activeModel),
                timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
              };
              saveTurnToSessionById(sessionId, null, partialRecord, {
                isContinue: true,
                targetMsgRef: existingMsg,
                targetMsgId: (existingMsg && existingMsg.id) || "",
              });
              sessionsChanged = true;
            }
          }
        } else if ((partialText.trim() || partialThink.trim()) && !_sessionHasTurnForJob(session, taskId, promptText, partialText)) {
          const partialRecord = {
            role: "assistant",
            text: partialText,
            thinking: partialThink,
            stopped: true,
            aborted: true,
            task_id: taskId,
            userPrompt: promptText,
            model: job.model || (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeModel === "function" ? _chatSessionJobsHooks.get_activeModel() : globalThis.activeModel),
            timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          };
          saveTurnToSessionById(sessionId, userRecord, partialRecord);
          sessionsChanged = true;
        }
      }
    }

    for (const sid of dirtyReconciledIds) {
      saveChatSessions(sid);
    }

    if (sessionsChanged || reattachedTaskIds.length > 0) {
      const curSession = (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_chatSessions === "function" ? _chatSessionJobsHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.get_activeSessionId === "function" ? _chatSessionJobsHooks.get_activeSessionId() : globalThis.activeSessionId));
      if (curSession) {
        (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.loadSessionMessages === "function" ? _chatSessionJobsHooks.loadSessionMessages : globalThis.loadSessionMessages)(curSession);
      }
      (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.renderChatHistorySidebar === "function" ? _chatSessionJobsHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
    }

    for (const tid of reattachedTaskIds) {
      (typeof _chatSessionJobsHooks !== "undefined" && typeof _chatSessionJobsHooks.streamChatJobUntilComplete === "function" ? _chatSessionJobsHooks.streamChatJobUntilComplete : globalThis.streamChatJobUntilComplete)(tid);
    }
  } catch (e) {
    console.debug("Could not reconcile backend chat jobs:", e);
  }
}
