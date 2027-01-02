// HUGUR Studio ES Module: chat/dispatcher.js
import { isSessionGenerating, saveTurnToSessionById, showSystemNotification, syncSendButtonForActiveSession } from "./bulk_select.js";
import {
  activeDagState,
  activeSessionId,
  applyDagTreeToUi,
  buildCleanHistoryFromMessages,
  createErrorAssistantRecord,
  extractTurnMetaFromDagPath,
  generateChatMessageId,
  loadSessionMessages,
  patchMessageNodeTurnMeta,
  rebuildChatHistoryFromSession,
  renderAssistantSessionRecord,
  renderBranchesDrawer,
} from "./dag_branches.js";
import { maybeAutoReadAssistantMessage, patchSidebarGeneratingState, renderChatHistorySidebar } from "./folders.js";
import { activeRagCollectionIds, requestAndRenderFollowups } from "./followups.js";
import { finalizeAbortedChatJob, setSendButtonState } from "./generation.js";
import { DEFAULT_CHAT_INFERENCE_PARAMS, ensureStructuredOutputValidBeforeSend, getActiveSessionInferenceParams, normalizeReasoningEffort } from "./inference_params.js";
import {
  _applyInlineMd,
  _buildCodeBlockHeaderInnerHtml,
  _buildMdTableHeaderMeta,
  _isMdTableRow,
  _isMdTableSep,
  _renderMdTableRowCellsHtml,
  _splitTableCells,
  activeProjectPath,
  chatHistory,
  escapeHtml,
  formatMarkdown,
  updateAssistantError,
} from "./renderer.js";
import { _scrollMessagesListToBottom, chatForm, chatInput, isMessagesListSticky, messagesList } from "../client/bridge.js";
import { connectStatusStream, hasPendingBackgroundTasks, isAppWindowHidden } from "../client/lifecycle.js";
import { callIfLoaded, ensureFeature, ensurePreviewHost, getLoadedFeatureModule, invokeLazyFeature } from "../core/feature_loader.js";
import { refreshMemoryOptimizerPill } from "../models/header_memory.js";
import { API_BASE, getStoredActivePresetId } from "../state/store.js";
import { chatSessions } from "./history_db.js";

// -----------------------------------------------------------------------------
// Unified Chat Request Dispatcher (With Background Daemon & Bounded Poller)
// -----------------------------------------------------------------------------
export const activeChatJobs = new Map();
export const MAX_FALLBACK_CHAT_HISTORY_MESSAGES = 20;

export function hasPersistedBackendDagContext(targetSessionId, dagOptions = {}) {
  if (dagOptions && (dagOptions.hasExplicitParent || dagOptions.topicId)) {
    return true;
  }
  if (!targetSessionId || typeof activeDagState !== "object" || !activeDagState) {
    return false;
  }
  if (activeDagState.sessionId !== targetSessionId) {
    return false;
  }
  const hasActivePath = Array.isArray(activeDagState.activePath) && activeDagState.activePath.length > 0;
  const hasBranches = Array.isArray(activeDagState.branches) && activeDagState.branches.length > 0;
  return hasActivePath || hasBranches;
}

export async function dispatchChatRequest(promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam, options = {}) {
  const opts = (options && typeof options === "object") ? options : {};
  const regenContext = opts.isRegenerate ? opts : null;
  const continueContext = opts.isContinue ? opts : null;
  const dagOptions = opts;
  const targetSessionId = (continueContext && continueContext.targetSessionId) || (regenContext && regenContext.targetSessionId) || activeSessionId;
  const isRegenerate = !!(regenContext && regenContext.isRegenerate);
  const isContinue = !!(continueContext && continueContext.isContinue && continueContext.continueTurnId);
  const saveOpts = isContinue ? {
    isContinue: true,
    targetMsgRef: continueContext.targetMsgRef || null,
    targetMsgId: continueContext.targetMsgId || "",
  } : (isRegenerate ? {
    isRegenerate: true,
    targetMsgRef: regenContext.targetMsgRef || null,
    targetMsgId: regenContext.targetMsgId || "",
  } : {});
  const jobAbortController = new AbortController();
  const pendingKey = `pending_${botMsgId}`;

  const pendingJobInfo = {
    taskId: pendingKey,
    pendingKey,
    isPendingSubmit: true,
    targetSessionId,
    botMsgId,
    promptToSend,
    userMsgRecord,
    isTeam,
    isRegenerate,
    isContinue,
    continueTurnId: isContinue ? continueContext.continueTurnId : "",
    continuePrefix: isContinue ? String(continueContext.continuePrefix || "") : "",
    targetMsgRef: (continueContext?.targetMsgRef || regenContext?.targetMsgRef) || null,
    targetMsgId: (continueContext?.targetMsgId || regenContext?.targetMsgId) || "",
    abortController: jobAbortController,
    lastPhase: isContinue ? "Continuing response in place..." : "Submitting request...",
    streamText: isContinue ? String(continueContext.continuePrefix || "") : "",
    streamThink: "",
    streamOffset: 0,
    startTime: Date.now(),
  };
  activeChatJobs.set(pendingKey, pendingJobInfo);
  syncSendButtonForActiveSession();
  if (typeof patchSidebarGeneratingState === "function") {
    patchSidebarGeneratingState(targetSessionId, true);
  } else {
    renderChatHistorySidebar();
  }

  const chkDeepThinkMode = document.getElementById("chk-deep-think-mode");
  const chkCouncilMode = document.getElementById("chk-chat-council-mode");
  const chkPcControlMode = document.getElementById("chk-pc-control-mode");
  const trimmedLower = promptToSend.trim().toLowerCase();
  const isDeepThink = (chkDeepThinkMode && chkDeepThinkMode.checked) || trimmedLower.startsWith("/deep") || trimmedLower.startsWith("/tot") || trimmedLower.startsWith("/swarm");
  const isCouncil = (chkCouncilMode && chkCouncilMode.checked) || trimmedLower.startsWith("/council");
  const isPcControl = !!(chkPcControlMode && chkPcControlMode.checked);

  const omitClientHistory = hasPersistedBackendDagContext(targetSessionId, dagOptions);

  // Build bounded fallback history strictly before the target turn only when the backend
  // does not already have persisted DAG state or explicit DAG selectors for this session.
  let effectiveHistory = [];
  if (!omitClientHistory) {
    if (isRegenerate && Array.isArray(regenContext.effectiveHistory)) {
      effectiveHistory = regenContext.effectiveHistory;
    } else if (Array.isArray(dagOptions.historyOverride)) {
      effectiveHistory = [...dagOptions.historyOverride];
    } else {
      try {
        const activeSesObj = chatSessions.find(s => s.id === targetSessionId);
        if (activeSesObj && Array.isArray(activeSesObj.messages) && activeSesObj.messages.length > 0) {
          const userIdx = userMsgRecord ? activeSesObj.messages.lastIndexOf(userMsgRecord) : -1;
          effectiveHistory = buildCleanHistoryFromMessages(
            activeSesObj.messages,
            userIdx >= 0 ? userIdx : activeSesObj.messages.length
          );
        } else if (Array.isArray(chatHistory)) {
          effectiveHistory = chatHistory.filter(m => m && (m.role === "user" || (m.role === "assistant" && !/^(?:Error:|Server connection error:)/i.test(String(m.content || "").trim()))));
        }
      } catch {
        effectiveHistory = [];
      }
    }
    if (effectiveHistory.length > MAX_FALLBACK_CHAT_HISTORY_MESSAGES) {
      effectiveHistory = effectiveHistory.slice(-MAX_FALLBACK_CHAT_HISTORY_MESSAGES);
    }
  }

  try {
    const uiModeSelect = document.getElementById("select-openui-mode");
    const uiModeVal = (uiModeSelect && uiModeSelect.value) || localStorage.getItem("hugur_openui_mode") || "auto";
    const activeInfParams = getActiveSessionInferenceParams();
    const structuredGuard =
      typeof ensureStructuredOutputValidBeforeSend === "function"
        ? ensureStructuredOutputValidBeforeSend(activeInfParams)
        : { ok: true };
    if (!structuredGuard.ok) {
      activeChatJobs.delete(pendingKey);
      syncSendButtonForActiveSession();
      if (typeof patchSidebarGeneratingState === "function") {
        patchSidebarGeneratingState(
          targetSessionId,
          typeof isSessionGenerating === "function" ? isSessionGenerating(targetSessionId) : false
        );
      } else {
        renderChatHistorySidebar();
      }
      return;
    }
    pendingJobInfo.structuredOutputActive = Boolean(activeInfParams.response_format);
    pendingJobInfo.responseFormat = activeInfParams.response_format || null;
    const targetSessionObj = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === targetSessionId) : null;
    const isEphemeralSession = Boolean(targetSessionObj && targetSessionObj.ephemeral);
    const _getMod = (name) => (typeof getLoadedFeatureModule === "function" ? getLoadedFeatureModule(name) : null);
    const _readFallbackPresetId = () =>
      typeof getStoredActivePresetId === "function" ? getStoredActivePresetId() : (globalThis.activePresetId || "");
    const _headerModelSelect = typeof document !== "undefined" ? document.getElementById("header-model-select") : null;
    const _hwModInitial = _getMod("hardware_fit");
    const _presetsModInitial = _getMod("presets");
    const _hasInitialModel = Boolean(
      (_hwModInitial ? _hwModInitial.activeModel : (_headerModelSelect && _headerModelSelect.value) || globalThis.activeModel)
    );
    const _candidatePresetId =
      (_presetsModInitial ? _presetsModInitial.activePresetId : _readFallbackPresetId()) ||
      (targetSessionObj && typeof targetSessionObj.presetId === "string" ? targetSessionObj.presetId.trim() : "") ||
      "";
    if (typeof ensureFeature === "function") {
      const _neededFeatures = [];
      if (!_hwModInitial && !_hasInitialModel) {
        _neededFeatures.push("hardware_fit");
      }
      if (_candidatePresetId && !_presetsModInitial) {
        _neededFeatures.push("presets");
      }
      if (activeRagCollectionIds && activeRagCollectionIds.size > 0 && !_getMod("documents_drawer")) {
        _neededFeatures.push("documents_drawer");
      }
      if (_neededFeatures.length > 0) {
        await Promise.allSettled(_neededFeatures.map((name) => ensureFeature(name)));
      }
    }
    const _compareMod = _getMod("compare");
    const _hwMod = _getMod("hardware_fit");
    const _presetsMod = _getMod("presets");
    const _ragMod = _getMod("documents_drawer");
    const _activeModel =
      (_hwMod ? _hwMod.activeModel : (_headerModelSelect && _headerModelSelect.value) || globalThis.activeModel) ||
      (_headerModelSelect && _headerModelSelect.value) ||
      "";
    const _activePresetId =
      (_presetsMod ? _presetsMod.activePresetId : _readFallbackPresetId()) || null;
    const _ragSettings = _ragMod ? _ragMod.ragSettings : globalThis.ragSettings;
    const _buildChatSubmitPayload = _compareMod
      ? (typeof _compareMod.buildChatSubmitPayload === "function" ? _compareMod.buildChatSubmitPayload : null)
      : (typeof globalThis.buildChatSubmitPayload === "function" ? globalThis.buildChatSubmitPayload : null);
    const _getActivePresetObject = _presetsMod
      ? (typeof _presetsMod.getActivePresetObject === "function" ? _presetsMod.getActivePresetObject : null)
      : (typeof globalThis.getActivePresetObject === "function" ? globalThis.getActivePresetObject : null);
    const payload =
      _buildChatSubmitPayload
        ? _buildChatSubmitPayload({
            prompt: promptToSend,
            model: _activeModel,
            sessionId: targetSessionId,
            projectPath: activeProjectPath,
            isTeam,
            compareMode: false,
            isDeepThink,
            isCouncil,
            isPcControl,
            uiMode: uiModeVal,
            attachments: sentAttachments,
            inferenceParams: activeInfParams,
            collectionIds: [...activeRagCollectionIds],
            presetId: _activePresetId,
            presetObj: _getActivePresetObject ? _getActivePresetObject() : null,
            includeHistory: !omitClientHistory,
            history: effectiveHistory,
            isEphemeral: isEphemeralSession,
            hasExplicitParent: Boolean(dagOptions.hasExplicitParent),
            parentTurnId: dagOptions.parentTurnId ?? null,
            topicId: dagOptions.topicId || "",
            regenerate: Boolean(dagOptions.regenerate || isRegenerate),
          })
        : {
            prompt: promptToSend,
            model: _activeModel,
            session_id: targetSessionId,
            project_path: activeProjectPath,
            is_team_mode: isTeam || trimmedLower.startsWith("/swarm"),
            is_deep_think: isDeepThink,
            is_council_mode: isCouncil,
            pc_control_mode: isPcControl,
            ui_mode: uiModeVal,
            client_surface: "desktop_studio",
            attachments: sentAttachments,
            temperature: activeInfParams.temperature,
            top_p: activeInfParams.top_p,
            max_tokens: activeInfParams.max_tokens,
            num_ctx: activeInfParams.num_ctx,
            context_overflow_policy: activeInfParams.context_overflow_policy,
            custom_system_prompt: activeInfParams.custom_system_prompt,
            response_format: activeInfParams.response_format,
            collection_ids: [...activeRagCollectionIds],
            rag_top_k:
              _ragSettings && Number.isInteger(Number(_ragSettings.top_k))
                ? Math.max(1, Math.min(12, Number(_ragSettings.top_k)))
                : 6,
            rag_search_mode:
              _ragSettings && _ragSettings.search_mode === "keyword"
                ? "keyword"
                : "hybrid",
          };
    // Preserve advanced sampling parameters (#500), reasoning_effort (#508), regenerate (#428), ephemeral (#480), and continue_turn_id (#473)
    if (activeInfParams.repeat_penalty !== undefined) payload.repeat_penalty = activeInfParams.repeat_penalty;
    if (activeInfParams.min_p !== undefined) payload.min_p = activeInfParams.min_p;
    if (activeInfParams.top_k !== undefined) payload.top_k = activeInfParams.top_k;
    if (activeInfParams.seed !== undefined) payload.seed = activeInfParams.seed;
    if (activeInfParams.stop !== undefined) payload.stop = activeInfParams.stop;
    if (_activePresetId && !payload.preset_id) {
      payload.preset_id = _activePresetId;
    }
    if (payload.reasoning_effort === undefined && activeInfParams.reasoning_effort !== undefined) {
      payload.reasoning_effort = activeInfParams.reasoning_effort;
      if (_activePresetId) {
        const presetObj = _getActivePresetObject ? _getActivePresetObject() : null;
        if (
          presetObj &&
          payload.reasoning_effort === DEFAULT_CHAT_INFERENCE_PARAMS.reasoning_effort &&
          typeof presetObj.reasoning_effort === "string"
        ) {
          const presetEffort = normalizeReasoningEffort(presetObj.reasoning_effort);
          if (presetEffort !== "auto") {
            payload.reasoning_effort = presetEffort;
          }
        }
      }
    }
    if (!omitClientHistory && payload.history === undefined) {
      payload.history = effectiveHistory;
    }
    if (isEphemeralSession) {
      payload.ephemeral = true;
    }
    if (dagOptions.hasExplicitParent && payload.parent_turn_id === undefined) {
      payload.parent_turn_id = dagOptions.parentTurnId ?? null;
    }
    if (dagOptions.topicId && !payload.topic_id) {
      payload.topic_id = dagOptions.topicId;
    }
    if (dagOptions.regenerate || isRegenerate) {
      payload.regenerate = true;
    }
    if (isContinue && continueContext.continueTurnId) {
      payload.continue_turn_id = continueContext.continueTurnId;
    }

    const serializedPayload = JSON.stringify(payload);
    let isAsync = false;
    let taskId = null;
    let submitRejectedError = null;
    try {
      const submitRes = await fetch(`${API_BASE}/api/chat/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: jobAbortController.signal,
        body: serializedPayload
      });
      if (submitRes.ok) {
        const submitData = await submitRes.json();
        if (submitData.success && submitData.task_id) {
          isAsync = true;
          taskId = submitData.task_id;
        }
      } else {
        const status = Number(submitRes.status || 0);
        const shouldFallbackToSync =
          status === 404 ||
          status === 405 ||
          status === 501 ||
          status >= 500;
        if (!shouldFallbackToSync) {
          let errText = `Request rejected (HTTP ${status || "error"})`;
          try {
            const rawText = typeof submitRes.text === "function"
              ? await submitRes.text()
              : "";
            if (rawText) {
              try {
                const errData = JSON.parse(rawText);
                if (errData && typeof errData.error === "string" && errData.error.trim()) {
                  errText = errData.error.trim();
                } else if (errData && typeof errData.message === "string" && errData.message.trim()) {
                  errText = errData.message.trim();
                } else {
                  errText = rawText.trim();
                }
              } catch {
                if (rawText.trim()) errText = rawText.trim();
              }
            } else if (typeof submitRes.json === "function") {
              const errData = await submitRes.json();
              if (errData && typeof errData.error === "string" && errData.error.trim()) {
                errText = errData.error.trim();
              } else if (errData && typeof errData.message === "string" && errData.message.trim()) {
                errText = errData.message.trim();
              }
            }
          } catch {
            // Keep default HTTP status message
          }
          submitRejectedError = errText;
        }
      }
    } catch (e) {
      if (e && e.name === "AbortError") {
        finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      console.warn("Async submit failed, falling back to synchronous chat:", e);
    }

    if (submitRejectedError !== null) {
      pendingJobInfo.isPendingSubmit = false;
      activeChatJobs.delete(pendingKey);
      const errorRecord = createErrorAssistantRecord(submitRejectedError, promptToSend, regenContext?.targetMsgId || "");
      const storedErr = saveTurnToSessionById(targetSessionId, userMsgRecord, errorRecord, saveOpts);
      const activeSes = chatSessions.find(s => s.id === targetSessionId);
      if (activeSes && activeSessionId === targetSessionId) {
        rebuildChatHistoryFromSession(activeSes);
      }
      if (activeSessionId === targetSessionId) {
        updateAssistantError(botMsgId, submitRejectedError, promptToSend, { sessionMsgRef: storedErr, preserveScroll: isRegenerate });
      }
      return;
    }

    if (isAsync && taskId) {
      if (jobAbortController.signal.aborted || pendingJobInfo._finalized) {
        fetch(`${API_BASE}/api/chat/stop`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_id: taskId }),
        }).catch(() => {});
        finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      activeChatJobs.delete(pendingKey);
      pendingJobInfo.taskId = taskId;
      pendingJobInfo.isPendingSubmit = false;
      pendingJobInfo.lastPhase = "Reasoning and generating in background...";
      activeChatJobs.set(taskId, pendingJobInfo);
      if (typeof patchSidebarGeneratingState === "function") {
        patchSidebarGeneratingState(targetSessionId, true);
      } else {
        renderChatHistorySidebar();
      }
      await streamChatJobUntilComplete(taskId);
      return;
    }

    // Fallback: Synchronous fetch (isolated in activeChatJobs under pendingKey)
    pendingJobInfo.isPendingSubmit = false;
    pendingJobInfo.isSyncFallback = true;
    const res = await fetch(`${API_BASE}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: jobAbortController.signal,
      body: serializedPayload,
    });

    const data = await res.json();
    if (data.success) {
      const assistantTurnMeta = extractTurnMetaFromDagPath(
        data.dag_active_path,
        data.assistant_turn_id,
        "assistant",
        data.user_turn_id || null
      );
      const assistantMsgRecord = {
        id: (regenContext && regenContext.targetMsgId) || generateChatMessageId("amsg"),
        role: "assistant",
        text: data.response || (data.is_image ? `[Generated Image: ${data.prompt}]` : `[Action Completed]`),
        factcheck: data.factcheck,
        grounding: data.grounding,
        document_citations: data.document_citations || [],
        rag_meta: data.rag_meta || null,
        is_image: !!data.is_image,
        image_url: data.image_url,
        model: data.model || _activeModel,
        filename: data.filename,
        is_team: !!data.is_team,
        teamData: data.is_team ? data : null,
        thinking: data.thinking || "",
        visual_data: data.visual_data || null,
        applied_skills: data.applied_skills || [],
        summoned_agents: data.summoned_agents || [],
        learned_skill: data.learned_skill || null,
        workflow_worthy: !!data.workflow_worthy,
        auto_saved_memory: data.auto_saved_memory || null,
        council_result: data.council_result || null,
        pending_confirmation: data.pending_confirmation || null,
        pending_mcp_confirmation: data.pending_mcp_confirmation || null,
        pending_question: data.pending_question || null,
        desktop_steps: data.desktop_steps || null,
        tool_trace: data.tool_trace || null,
        requires_pc_control: !!data.requires_pc_control,
        deep_think_used: !!data.deep_think_used,
        thought_graph_mermaid: data.thought_graph_mermaid || null,
        context_budget: data.context_budget || null,
        inference_telemetry: data.inference_telemetry || null,
        context_telemetry: data.context_telemetry || null,
        structured_output: Boolean(data.structured_output || pendingJobInfo.structuredOutputActive),
        response_format: data.response_format || pendingJobInfo.responseFormat || null,
        userPrompt: promptToSend,
        turn_id: data.assistant_turn_id || undefined,
        parent_turn_id: data.user_turn_id || undefined,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      };
      if (data.user_turn_id && userMsgRecord) {
        userMsgRecord.turn_id = data.user_turn_id;
      }
      const willSyncDag = Array.isArray(data.dag_active_path) && data.dag_active_path.length > 0 && activeSessionId === targetSessionId && !isSessionGenerating(targetSessionId);
      const storedRecord = saveTurnToSessionById(targetSessionId, userMsgRecord, assistantMsgRecord, {
        ...saveOpts,
        skipSave: willSyncDag,
      });
      const activeSes = chatSessions.find(s => s.id === targetSessionId);
      if (activeSes && activeSessionId === targetSessionId) {
        rebuildChatHistoryFromSession(activeSes);
      }
      if (activeSessionId === targetSessionId) {
        renderAssistantSessionRecord(botMsgId, storedRecord, {
          preserveScroll: isRegenerate,
          turnMeta: assistantTurnMeta,
        });
        if (!data.is_image && typeof maybeAutoReadAssistantMessage === "function") {
          maybeAutoReadAssistantMessage(botMsgId, storedRecord?.content || data.response || "");
        }
        if (data.is_team && activeProjectPath) {
          if (typeof callIfLoaded === "function") {
            callIfLoaded("trust_drawer", "loadProjectFiles", activeProjectPath);
          } else if (typeof globalThis.loadProjectFiles === "function") {
            globalThis.loadProjectFiles(activeProjectPath);
          }
        }
        if (messagesList && typeof messagesList.setAttribute === "function") {
          messagesList.setAttribute("aria-busy", "false");
        }
        if (window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
          window.HugurA11y.announceStatus(
            data.is_image
              ? "Assistant generated an image."
              : data.is_team
                ? "AI Team response complete."
                : "Assistant reply complete."
          );
        }
        if (Array.isArray(data.dag_active_path) && data.dag_active_path.length > 0) {
          applyDagTreeToUi(targetSessionId, {
            active_topic_id: data.topic_routing?.topic_id || activeDagState.activeTopicId,
            branches: data.topic_routing?.branches || activeDagState.branches,
            active_path: data.dag_active_path,
          }, { forceSave: willSyncDag, completedBotMsgId: botMsgId });
        } else {
          if (data.user_turn_id) {
            const botEl = document.getElementById(botMsgId);
            const prevUserEl = botEl?.previousElementSibling;
            if (prevUserEl && prevUserEl.classList.contains("user") && !prevUserEl.getAttribute("data-turn-id")) {
              patchMessageNodeTurnMeta(prevUserEl, {
                turn_id: data.user_turn_id,
                parent_turn_id: userMsgRecord?.parent_turn_id || null,
                sibling_index: 0,
                sibling_count: 1,
                sibling_ids: [data.user_turn_id],
                edited: false,
              });
            }
          }
          if (data.topic_routing?.branches) {
            activeDagState.branches = data.topic_routing.branches;
            activeDagState.activeTopicId = data.topic_routing.topic_id || activeDagState.activeTopicId;
            renderBranchesDrawer();
          }
        }
      }
    } else {
      if (data.aborted) {
        finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      activeChatJobs.delete(pendingKey);
      const errText = data.error || "Execution error";
      const errorRecord = createErrorAssistantRecord(errText, promptToSend, regenContext?.targetMsgId || "");
      const storedErr = saveTurnToSessionById(targetSessionId, userMsgRecord, errorRecord, saveOpts);
      const activeSes = chatSessions.find(s => s.id === targetSessionId);
      if (activeSes && activeSessionId === targetSessionId) {
        rebuildChatHistoryFromSession(activeSes);
      }
      if (activeSessionId === targetSessionId) {
        updateAssistantError(botMsgId, errText, promptToSend, { sessionMsgRef: storedErr, preserveScroll: isRegenerate });
      }
    }
  } catch (err) {
    if ((err && err.name === "AbortError") || jobAbortController.signal.aborted) {
      finalizeAbortedChatJob(pendingJobInfo);
      return;
    }
    activeChatJobs.delete(pendingKey);
    const errText = `Server connection error: ${err.message}`;
    const connErrRecord = createErrorAssistantRecord(errText, promptToSend, regenContext?.targetMsgId || "");
    const storedErr = saveTurnToSessionById(targetSessionId, userMsgRecord, connErrRecord, saveOpts);
    const activeSes = chatSessions.find(s => s.id === targetSessionId);
    if (activeSes && activeSessionId === targetSessionId) {
      rebuildChatHistoryFromSession(activeSes);
    }
    if (activeSessionId === targetSessionId) {
      updateAssistantError(botMsgId, errText, promptToSend, { sessionMsgRef: storedErr, preserveScroll: isRegenerate });
    }
  } finally {
    if (pendingJobInfo.isPendingSubmit || pendingJobInfo.isSyncFallback) {
      activeChatJobs.delete(pendingKey);
    }
    syncSendButtonForActiveSession();
    renderChatHistorySidebar();
    if (activeSessionId === targetSessionId) {
      chatInput?.focus();
    }
    refreshMemoryOptimizerPill(false);
  }
}

export const _streamContainerStates = new WeakMap();
export const _hybridSlotStates = new WeakMap();
export const _streamThinkStates = new WeakMap();
let _streamingMarkdownClient = null;

export function _getStreamingMarkdownClient() {
  if (!_streamingMarkdownClient && typeof window !== "undefined" && window.HugurMarkdownCore && typeof window.HugurMarkdownCore.createStreamingParseClient === "function") {
    _streamingMarkdownClient = window.HugurMarkdownCore.createStreamingParseClient({
      workerUrl: "markdown_worker.js",
    });
  }
  return _streamingMarkdownClient;
}

export function _invalidateStreamingMarkdownJob(taskId) {
  if (_streamingMarkdownClient && taskId) {
    _streamingMarkdownClient.invalidate(taskId);
  }
}

export function _cancelStreamingMarkdownJob(taskId) {
  if (_streamingMarkdownClient && taskId) {
    _streamingMarkdownClient.cancel(taskId);
  }
}

export function _invalidateStreamingMarkdownAll() {
  if (_streamingMarkdownClient) {
    _streamingMarkdownClient.invalidateAll();
  }
}

export function resetStreamingContainerState(containerEl) {
  if (!containerEl) return;
  _streamContainerStates.delete(containerEl);
  _hybridSlotStates.delete(containerEl);
  if (typeof _streamThinkStates !== "undefined") {
    _streamThinkStates.delete(containerEl);
  }
  delete containerEl._hugurLastMode;
  delete containerEl._hugurLastMdRaw;
  if (containerEl.children && containerEl.children.length) {
    for (let i = 0; i < containerEl.children.length; i++) {
      const child = containerEl.children[i];
      _streamContainerStates.delete(child);
      _hybridSlotStates.delete(child);
      if (typeof _streamThinkStates !== "undefined") {
        _streamThinkStates.delete(child);
      }
      delete child._hugurLastMode;
      delete child._hugurLastMdRaw;
    }
  }
}

export function _advanceMarkdownStreamBoundary(text, state) {
  const len = text.length;
  let pos = state.scanPos;

  while (pos < len) {
    const nlIdx = text.indexOf("\n", pos);
    if (nlIdx === -1) {
      break;
    }
    const rawEnd = nlIdx > pos && text.charCodeAt(nlIdx - 1) === 13 ? nlIdx - 1 : nlIdx;
    const line = text.slice(pos, rawEnd);
    const lineEnd = nlIdx + 1;

    if (state.inFence) {
      const closeIdx = line.indexOf("```");
      if (closeIdx !== -1) {
        state.inFence = false;
        const afterClose = line.slice(closeIdx + 3);
        if (/```[a-zA-Z0-9_-]*$/.test(afterClose)) {
          state.inFence = true;
        } else if (!afterClose.trim()) {
          state.committedEnd = lineEnd;
        }
      }
    } else if (/```[a-zA-Z0-9_-]*$/.test(line)) {
      state.inFence = true;
    } else if (!line.trim()) {
      state.committedEnd = lineEnd;
    }

    pos = lineEnd;
  }

  state.scanPos = pos;
  state.lastText = text;
  return state.committedEnd;
}

export function _appendHtmlBefore(containerEl, html, beforeNode) {
  if (!html) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = html;
  if (typeof document.createDocumentFragment === "function") {
    const frag = document.createDocumentFragment();
    while (tmp.firstChild) {
      frag.appendChild(tmp.firstChild);
    }
    containerEl.insertBefore(frag, beforeNode);
  } else {
    while (tmp.firstChild) {
      containerEl.insertBefore(tmp.firstChild, beforeNode);
    }
  }
}

export function _trimCodeElementWhitespace(codeEl) {
  if (!codeEl) return;
  const kids = codeEl.childNodes || codeEl.children;
  if (!kids) return;
  // Trim leading whitespace across leading text nodes
  while (codeEl.firstChild) {
    const first = codeEl.firstChild;
    const raw = typeof first.data === "string" ? first.data : (first.textContent || "");
    const trimmed = raw.replace(/^\s+/, "");
    if (!trimmed) {
      codeEl.removeChild(first);
      continue;
    }
    if (trimmed !== raw) {
      if (typeof first.data === "string") first.data = trimmed;
      else first.textContent = trimmed;
    }
    break;
  }
  // Trim trailing whitespace across trailing text nodes
  while (codeEl.lastChild || (codeEl.children && codeEl.children.length)) {
    const last = codeEl.lastChild || codeEl.children[codeEl.children.length - 1];
    if (!last) break;
    const raw = typeof last.data === "string" ? last.data : (last.textContent || "");
    const trimmed = raw.replace(/\s+$/, "");
    if (!trimmed) {
      codeEl.removeChild(last);
      continue;
    }
    if (trimmed !== raw) {
      if (typeof last.data === "string") last.data = trimmed;
      else last.textContent = trimmed;
    }
    break;
  }
}

export function _appendInlineHtmlNodes(parentEl, html, beforeNode) {
  const inserted = [];
  if (!html) return inserted;
  const tmp = document.createElement("div");
  tmp.innerHTML = html;
  while (tmp.firstChild) {
    const node = tmp.firstChild;
    if (beforeNode) parentEl.insertBefore(node, beforeNode);
    else parentEl.appendChild(node);
    inserted.push(node);
  }
  return inserted;
}

export function _createActiveMarkdownBlock(tailText) {
  if (!tailText) return null;
  let blockStart = 0;
  const len = tailText.length;
  while (blockStart < len) {
    const nl = tailText.indexOf("\n", blockStart);
    if (nl === -1) return null;
    const rawEnd = nl > blockStart && tailText.charCodeAt(nl - 1) === 13 ? nl - 1 : nl;
    if (!tailText.slice(blockStart, rawEnd).trim()) {
      blockStart = nl + 1;
      continue;
    }
    break;
  }
  if (blockStart >= len) return null;

  const firstNl = tailText.indexOf("\n", blockStart);
  if (firstNl === -1) return null;
  const firstRawEnd = firstNl > blockStart && tailText.charCodeAt(firstNl - 1) === 13 ? firstNl - 1 : firstNl;
  const firstLine = tailText.slice(blockStart, firstRawEnd);
  const firstTrim = firstLine.trim();

  // 1. Fenced code block: opening ```lang\n
  const fenceMatch = firstLine.match(/^```([a-zA-Z0-9_-]*)$/);
  if (fenceMatch) {
    const rawLang = (fenceMatch[1] || "").trim();
    const language = escapeHtml(rawLang || "code");
    const wrapper = document.createElement("div");
    wrapper.className = "code-block-wrapper";
    const headerEl = document.createElement("div");
    headerEl.className = "code-block-header";
    headerEl.innerHTML = _buildCodeBlockHeaderInnerHtml(language);
    const preEl = document.createElement("pre");
    preEl.className = "a11y-scroll-region";
    preEl.setAttribute("tabindex", "0");
    preEl.setAttribute("role", "region");
    preEl.setAttribute("aria-label", rawLang ? `Code block (${rawLang})` : "Code block");
    const codeEl = document.createElement("code");
    codeEl.className = `language-${rawLang || "code"} font-mono-target`;
    preEl.appendChild(codeEl);
    wrapper.appendChild(headerEl);
    wrapper.appendChild(preEl);
    return {
      type: "code",
      rawLang,
      rootEl: wrapper,
      headerEl,
      codeEl,
      previewNode: null,
      blockStart,
      consumedPos: firstNl + 1,
      lastPreviewText: "",
      closed: false,
      afterNodes: [],
      lastAfterText: "",
    };
  }

  // 2. Markdown table: header + separator lines
  const escFirst = escapeHtml(firstLine);
  if (_isMdTableRow(escFirst)) {
    const secondNl = tailText.indexOf("\n", firstNl + 1);
    if (secondNl === -1) return null;
    const secondRawEnd = secondNl > firstNl + 1 && tailText.charCodeAt(secondNl - 1) === 13 ? secondNl - 1 : secondNl;
    const secondLine = tailText.slice(firstNl + 1, secondRawEnd);
    if (!_isMdTableSep(escapeHtml(secondLine))) return null;

    const headers = _splitTableCells(escFirst);
    const headerMeta = _buildMdTableHeaderMeta(headers);
    const wrapEl = document.createElement("div");
    wrapEl.className = "a11y-scroll-region md-table-wrap";
    wrapEl.setAttribute("tabindex", "0");
    wrapEl.setAttribute("role", "region");
    wrapEl.setAttribute("aria-label", "Chat data table");
    const tableEl = document.createElement("table");
    tableEl.className = "md-table";
    const captionEl = document.createElement("caption");
    captionEl.className = "sr-only";
    captionEl.textContent = "Chat data table";
    const theadEl = document.createElement("thead");
    const headTr = document.createElement("tr");
    headTr.innerHTML = headers.map((h) => `<th scope="col">${_applyInlineMd(h)}</th>`).join("");
    theadEl.appendChild(headTr);
    const tbodyEl = document.createElement("tbody");
    tableEl.appendChild(captionEl);
    tableEl.appendChild(theadEl);
    tableEl.appendChild(tbodyEl);
    wrapEl.appendChild(tableEl);
    return {
      type: "table",
      rootEl: wrapEl,
      tbodyEl,
      headerMeta,
      previewTr: null,
      blockStart,
      consumedPos: secondNl + 1,
      lastPreviewText: "",
      closed: false,
      afterNodes: [],
      lastAfterText: "",
    };
  }

  // 3. Blockquote: > ...
  if (firstTrim.startsWith("> ")) {
    const bqEl = document.createElement("blockquote");
    return {
      type: "blockquote",
      rootEl: bqEl,
      lineCount: 0,
      previewNodes: [],
      blockStart,
      consumedPos: blockStart,
      lastPreviewText: "",
      closed: false,
      afterNodes: [],
      lastAfterText: "",
    };
  }

  // 4. Unordered list: - ... or * ...
  if (/^[-*]\s+/.test(firstTrim)) {
    const ulEl = document.createElement("ul");
    ulEl.className = "md-list";
    return {
      type: "ul",
      rootEl: ulEl,
      itemRe: /^[-*]\s+/,
      previewLi: null,
      blockStart,
      consumedPos: blockStart,
      lastPreviewText: "",
      closed: false,
      afterNodes: [],
      lastAfterText: "",
    };
  }

  // 5. Ordered list: 1. ...
  if (/^\d+\.\s+/.test(firstTrim)) {
    const olEl = document.createElement("ol");
    olEl.className = "md-list";
    return {
      type: "ol",
      rootEl: olEl,
      itemRe: /^\d+\.\s+/,
      previewLi: null,
      blockStart,
      consumedPos: blockStart,
      lastPreviewText: "",
      closed: false,
      afterNodes: [],
      lastAfterText: "",
    };
  }

  return null;
}

export function _updateActiveMarkdownBlock(active, tailText, tailEl) {
  if (!active.closed) {
    if (active.type === "code") {
      const remaining = tailText.slice(active.consumedPos);
      const closeRel = remaining.indexOf("```");
      if (closeRel !== -1) {
        const beforeClose = remaining.slice(0, closeRel);
        if (beforeClose) {
          const textNode = document.createTextNode(beforeClose);
          if (active.previewNode && active.previewNode.parentNode === active.codeEl) {
            active.codeEl.insertBefore(textNode, active.previewNode);
          } else {
            active.codeEl.appendChild(textNode);
          }
        }
        if (active.previewNode && active.previewNode.parentNode === active.codeEl) {
          active.codeEl.removeChild(active.previewNode);
        }
        active.previewNode = null;
        active.lastPreviewText = "";
        _trimCodeElementWhitespace(active.codeEl);
        active.consumedPos += closeRel + 3;
        active.closed = true;
        const mdCore = typeof window !== "undefined" ? window.HugurMarkdownCore : null;
        if (
          mdCore &&
          typeof mdCore._isRunnablePythonCodeBlock === "function" &&
          mdCore._isRunnablePythonCodeBlock(active.rawLang)
        ) {
          active.rootEl.setAttribute("data-runnable", "true");
          active.rootEl.setAttribute("data-run-lang", "python");
          if (active.headerEl) {
            active.headerEl.innerHTML = _buildCodeBlockHeaderInnerHtml(
              escapeHtml(active.rawLang || "code"),
              "",
              true,
            );
          }
        }
        if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.onStreamingCodeBlockClosed === "function") {
          const nextRoot = window.HugurRichRender.onStreamingCodeBlockClosed(active.rootEl, active.codeEl, active.rawLang);
          if (nextRoot) active.rootEl = nextRoot;
        }
      } else {
        const lastNl = tailText.lastIndexOf("\n");
        if (lastNl >= active.consumedPos) {
          const completedChunk = tailText.slice(active.consumedPos, lastNl + 1);
          const textNode = document.createTextNode(completedChunk);
          if (active.previewNode && active.previewNode.parentNode === active.codeEl) {
            active.codeEl.insertBefore(textNode, active.previewNode);
          } else {
            active.codeEl.appendChild(textNode);
          }
          active.consumedPos = lastNl + 1;
        }
        const rem = tailText.slice(active.consumedPos);
        if (rem) {
          if (!active.previewNode) {
            active.previewNode = document.createTextNode(rem);
            active.codeEl.appendChild(active.previewNode);
            active.lastPreviewText = rem;
          } else if (rem !== active.lastPreviewText) {
            if (typeof active.previewNode.data === "string") active.previewNode.data = rem;
            else active.previewNode.textContent = rem;
            active.lastPreviewText = rem;
          }
        } else if (active.previewNode) {
          if (active.previewNode.parentNode === active.codeEl) {
            active.codeEl.removeChild(active.previewNode);
          }
          active.previewNode = null;
          active.lastPreviewText = "";
        }
      }
    } else if (active.type === "table") {
      while (active.consumedPos < tailText.length) {
        const nl = tailText.indexOf("\n", active.consumedPos);
        if (nl === -1) break;
        const rawEnd = nl > active.consumedPos && tailText.charCodeAt(nl - 1) === 13 ? nl - 1 : nl;
        const rawLine = tailText.slice(active.consumedPos, rawEnd);
        const escLine = escapeHtml(rawLine);
        if (_isMdTableRow(escLine)) {
          const tr = document.createElement("tr");
          tr.innerHTML = _renderMdTableRowCellsHtml(escLine, active.headerMeta);
          if (active.previewTr && active.previewTr.parentNode === active.tbodyEl) {
            active.tbodyEl.insertBefore(tr, active.previewTr);
          } else {
            active.tbodyEl.appendChild(tr);
          }
          active.consumedPos = nl + 1;
        } else {
          if (active.previewTr && active.previewTr.parentNode === active.tbodyEl) {
            active.tbodyEl.removeChild(active.previewTr);
          }
          active.previewTr = null;
          active.lastPreviewText = "";
          active.closed = true;
          break;
        }
      }
      if (!active.closed) {
        const rem = tailText.slice(active.consumedPos);
        const escRem = escapeHtml(rem);
        if (rem && _isMdTableRow(escRem)) {
          if (!active.previewTr) {
            active.previewTr = document.createElement("tr");
            active.tbodyEl.appendChild(active.previewTr);
          }
          if (rem !== active.lastPreviewText) {
            active.previewTr.innerHTML = _renderMdTableRowCellsHtml(escRem, active.headerMeta);
            active.lastPreviewText = rem;
          }
        } else if (active.previewTr) {
          if (active.previewTr.parentNode === active.tbodyEl) {
            active.tbodyEl.removeChild(active.previewTr);
          }
          active.previewTr = null;
          active.lastPreviewText = "";
        }
      }
    } else if (active.type === "ul" || active.type === "ol") {
      while (active.consumedPos < tailText.length) {
        const nl = tailText.indexOf("\n", active.consumedPos);
        if (nl === -1) break;
        const rawEnd = nl > active.consumedPos && tailText.charCodeAt(nl - 1) === 13 ? nl - 1 : nl;
        const trimmed = tailText.slice(active.consumedPos, rawEnd).trim();
        if (active.itemRe.test(trimmed)) {
          const li = document.createElement("li");
          li.innerHTML = _applyInlineMd(escapeHtml(trimmed.replace(active.itemRe, "")));
          if (active.previewLi && active.previewLi.parentNode === active.rootEl) {
            active.rootEl.insertBefore(li, active.previewLi);
          } else {
            active.rootEl.appendChild(li);
          }
          active.consumedPos = nl + 1;
        } else {
          if (active.previewLi && active.previewLi.parentNode === active.rootEl) {
            active.rootEl.removeChild(active.previewLi);
          }
          active.previewLi = null;
          active.lastPreviewText = "";
          active.closed = true;
          break;
        }
      }
      if (!active.closed) {
        const rem = tailText.slice(active.consumedPos);
        const remTrim = rem.trim();
        if (active.itemRe.test(remTrim)) {
          if (!active.previewLi) {
            active.previewLi = document.createElement("li");
            active.rootEl.appendChild(active.previewLi);
          }
          if (rem !== active.lastPreviewText) {
            active.previewLi.innerHTML = _applyInlineMd(escapeHtml(remTrim.replace(active.itemRe, "")));
            active.lastPreviewText = rem;
          }
        } else if (active.previewLi) {
          if (active.previewLi.parentNode === active.rootEl) {
            active.rootEl.removeChild(active.previewLi);
          }
          active.previewLi = null;
          active.lastPreviewText = "";
        }
      }
    } else if (active.type === "blockquote") {
      while (active.consumedPos < tailText.length) {
        const nl = tailText.indexOf("\n", active.consumedPos);
        if (nl === -1) break;
        const rawEnd = nl > active.consumedPos && tailText.charCodeAt(nl - 1) === 13 ? nl - 1 : nl;
        const trimmed = tailText.slice(active.consumedPos, rawEnd).trim();
        if (trimmed.startsWith("> ")) {
          if (active.previewNodes.length) {
            for (let k = 0; k < active.previewNodes.length; k++) {
              const pn = active.previewNodes[k];
              if (pn.parentNode === active.rootEl) active.rootEl.removeChild(pn);
            }
            active.previewNodes = [];
            active.lastPreviewText = "";
          }
          if (active.lineCount > 0) {
            active.rootEl.appendChild(document.createElement("br"));
          }
          _appendInlineHtmlNodes(active.rootEl, _applyInlineMd(escapeHtml(trimmed.slice(2))), null);
          active.lineCount++;
          active.consumedPos = nl + 1;
        } else {
          if (active.previewNodes.length) {
            for (let k = 0; k < active.previewNodes.length; k++) {
              const pn = active.previewNodes[k];
              if (pn.parentNode === active.rootEl) active.rootEl.removeChild(pn);
            }
            active.previewNodes = [];
            active.lastPreviewText = "";
          }
          active.closed = true;
          break;
        }
      }
      if (!active.closed) {
        const rem = tailText.slice(active.consumedPos);
        if (rem !== active.lastPreviewText) {
          if (active.previewNodes.length) {
            for (let k = 0; k < active.previewNodes.length; k++) {
              const pn = active.previewNodes[k];
              if (pn.parentNode === active.rootEl) active.rootEl.removeChild(pn);
            }
            active.previewNodes = [];
          }
          const remTrim = rem.trim();
          if (remTrim.startsWith("> ")) {
            if (active.lineCount > 0) {
              const br = document.createElement("br");
              active.rootEl.appendChild(br);
              active.previewNodes.push(br);
            }
            const nodes = _appendInlineHtmlNodes(active.rootEl, _applyInlineMd(escapeHtml(remTrim.slice(2))), null);
            for (let k = 0; k < nodes.length; k++) {
              active.previewNodes.push(nodes[k]);
            }
          }
          active.lastPreviewText = rem;
        }
      }
    }
  }

  if (active.closed && tailEl) {
    const afterText = tailText.slice(active.consumedPos);
    if (afterText !== active.lastAfterText) {
      if (active.afterNodes.length) {
        for (let k = 0; k < active.afterNodes.length; k++) {
          const an = active.afterNodes[k];
          if (an.parentNode === tailEl) tailEl.removeChild(an);
        }
        active.afterNodes = [];
      }
      if (afterText.trim()) {
        active.afterNodes = _appendInlineHtmlNodes(tailEl, formatMarkdown(afterText), null);
      }
      active.lastAfterText = afterText;
    }
  }
}

export function _renderIncrementalMarkdown(containerEl, raw, opts = {}) {
  let state = _streamContainerStates.get(containerEl);
  const needsReset =
    !state ||
    state.mode !== "markdown" ||
    !state.tailEl ||
    state.tailEl.parentNode !== containerEl ||
    !raw.startsWith(state.lastText);

  if (needsReset) {
    containerEl.innerHTML = "";
    const tailEl = document.createElement("div");
    tailEl.className = "stream-md-tail";
    containerEl.appendChild(tailEl);
    state = {
      mode: "markdown",
      committedEnd: 0,
      scanPos: 0,
      inFence: false,
      lastText: "",
      lastTailText: "",
      tailEl,
      activeBlock: null,
    };
    _streamContainerStates.set(containerEl, state);
  }

  if (raw === state.lastText) {
    return;
  }

  const prevCommittedEnd = state.committedEnd;
  const nextCommittedEnd = _advanceMarkdownStreamBoundary(raw, state);
  if (nextCommittedEnd > prevCommittedEnd) {
    const newlyCommitted = raw.slice(prevCommittedEnd, nextCommittedEnd);
    if (state.activeBlock && typeof _updateActiveMarkdownBlock === "function") {
      _updateActiveMarkdownBlock(state.activeBlock, newlyCommitted, state.tailEl);
      if (state.activeBlock.type === "code" && !state.activeBlock.closed && typeof _trimCodeElementWhitespace === "function") {
        _trimCodeElementWhitespace(state.activeBlock.codeEl);
      }
      containerEl.insertBefore(state.activeBlock.rootEl, state.tailEl);
      if (state.activeBlock.afterNodes && state.activeBlock.afterNodes.length) {
        for (let k = 0; k < state.activeBlock.afterNodes.length; k++) {
          containerEl.insertBefore(state.activeBlock.afterNodes[k], state.tailEl);
        }
      }
      state.activeBlock = null;
      state.tailEl.innerHTML = "";
      state.lastTailText = "";
      if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.hydrateContainer === "function") {
        window.HugurRichRender.hydrateContainer(containerEl);
      }
    } else if (newlyCommitted.trim()) {
      const workerClient = opts && opts.workerClient ? opts.workerClient : null;
      const workerThreshold =
        opts && typeof opts.workerCommitThreshold === "number" ? opts.workerCommitThreshold : 512;
      const useWorkerForCommit =
        !!workerClient &&
        typeof workerClient.requestChunkParse === "function" &&
        (typeof workerClient.canUseWorker !== "function" || workerClient.canUseWorker()) &&
        newlyCommitted.length >= workerThreshold;

      if (useWorkerForCommit) {
        const placeholder = document.createElement("div");
        placeholder.className = "stream-md-committed-pending";
        containerEl.insertBefore(placeholder, state.tailEl);
        const taskKey = (opts && opts.taskId) || "__md_chunk__";
        const isStillValid = opts && typeof opts.isStillValid === "function" ? opts.isStillValid : null;
        workerClient.requestChunkParse(taskKey, newlyCommitted, (html) => {
          if (isStillValid && !isStillValid()) return;
          if (placeholder.parentNode !== containerEl) return;
          if (html) {
            _appendHtmlBefore(containerEl, html, placeholder);
          }
          if (placeholder.parentNode === containerEl) {
            containerEl.removeChild(placeholder);
          }
          if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.hydrateContainer === "function") {
            window.HugurRichRender.hydrateContainer(containerEl);
          }
          if (typeof _scrollMessagesListIfSticky === "function") {
            _scrollMessagesListIfSticky();
          }
        });
      } else {
        _appendHtmlBefore(containerEl, formatMarkdown(newlyCommitted), state.tailEl);
        if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.hydrateContainer === "function") {
          window.HugurRichRender.hydrateContainer(containerEl);
        }
      }
    }
  }

  const tailText = raw.slice(nextCommittedEnd);
  if (tailText !== state.lastTailText) {
    if (!tailText) {
      state.activeBlock = null;
      state.tailEl.innerHTML = "";
      state.lastTailText = "";
      return;
    }

    if (!state.activeBlock && typeof _createActiveMarkdownBlock === "function") {
      const created = _createActiveMarkdownBlock(tailText);
      if (created) {
        state.tailEl.innerHTML = "";
        state.tailEl.appendChild(created.rootEl);
        state.activeBlock = created;
      }
    }

    if (state.activeBlock && typeof _updateActiveMarkdownBlock === "function") {
      _updateActiveMarkdownBlock(state.activeBlock, tailText, state.tailEl);
    } else {
      state.tailEl.innerHTML = formatMarkdown(tailText);
    }
    state.lastTailText = tailText;
  }
}

export function _getOpenUIActionCallbacks() {
  return {
    onContinueChat: (msgText) => {
      if (!msgText || isSessionGenerating(activeSessionId)) return;
      if (chatInput) {
        chatInput.value = msgText;
        chatForm?.requestSubmit();
      }
    },
    onConfirmMutation: async (toolName, args, hitlInfo) => {
      return invokeLazyFeature("trust_drawer", "showPaiConfirm", {
        title: "Approve OpenUI Action",
        badge: "ToolBroker",
        badgeTone: "warn",
        message: `Execute "${toolName}" from interactive card?`,
        safety: (hitlInfo && hitlInfo.reason) || "Mutating action requires explicit confirmation.",
        code: JSON.stringify(args || {}, null, 2),
        confirmText: "Approve & Execute",
        cancelText: "Decline",
      });
    },
  };
}

export function renderHybridContentIntoContainer(containerEl, text, opts = {}) {
  if (!containerEl) return false;
  const host = window.HugurOpenUIHost;
  const raw = String(text || "").replace(/<\/?openui_generative_ui_spec\b[^>]*>/gi, "");
  const isStreaming = !!opts.isStreaming;
  const preParsedSegments = Array.isArray(opts.parsedSegments)
    ? opts.parsedSegments.map((segment) => {
      if (!segment || segment.type !== "markdown") return segment;
      const content = String(segment.content || "").replace(/<\/?openui_generative_ui_spec\b[^>]*>/gi, "");
      if (content === segment.content) return segment;
      // Worker-rendered blocks still contain the original wrapper, so re-render cleaned content.
      const cleaned = { ...segment, content };
      delete cleaned.blocks;
      return cleaned;
    })
    : null;
  let containerState = _streamContainerStates.get(containerEl);

  const hasOpenUIInput = preParsedSegments
    ? preParsedSegments.some((s) => s && s.type === "openui")
    : Boolean(
        (window.HugurMarkdownCore && typeof window.HugurMarkdownCore.hasOpenUISegments === "function" && window.HugurMarkdownCore.hasOpenUISegments(raw)) ||
        (host && typeof host.hasOpenUISegments === "function" && host.hasOpenUISegments(raw))
      );

  if (hasOpenUIInput && !host && typeof ensurePreviewHost === "function") {
    ensurePreviewHost("openui")
      .then((loadedHost) => {
        if (loadedHost && containerEl.isConnected) {
          renderHybridContentIntoContainer(containerEl, text, opts);
        }
      })
      .catch(() => {});
  }

  if (!host || !hasOpenUIInput) {
    if (containerState && containerState.mode === "hybrid") {
      if (host) host.unmountContainer(containerEl);
      resetStreamingContainerState(containerEl);
    }
    if (isStreaming) {
      _renderIncrementalMarkdown(containerEl, raw, opts);
      return false;
    }
    if (host) host.unmountContainer(containerEl);
    const hasPlainDom =
      (containerEl.childNodes && containerEl.childNodes.length > 0) ||
      (containerEl.children && containerEl.children.length > 0) ||
      !!containerEl.innerHTML;
    const unchangedPlain =
      !containerState &&
      containerEl._hugurLastMode === "plain" &&
      containerEl._hugurLastMdRaw === raw &&
      (raw === "" || hasPlainDom);
    if (!unchangedPlain) {
      resetStreamingContainerState(containerEl);
      containerEl.innerHTML = formatMarkdown(raw);
      containerEl._hugurLastMode = "plain";
      containerEl._hugurLastMdRaw = raw;
      if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.hydrateContainer === "function") {
        window.HugurRichRender.hydrateContainer(containerEl);
      }
    }
    return false;
  }

  if (!containerState || containerState.mode !== "hybrid") {
    if (containerState) {
      resetStreamingContainerState(containerEl);
      containerEl.innerHTML = "";
    }
    containerState = {
      mode: "hybrid",
      parseState: { committedOffset: 0, committedPrefix: "", committedSegments: [] },
    };
    _streamContainerStates.set(containerEl, containerState);
  }

  const segments = preParsedSegments || host.parseHybridSegments(raw, isStreaming, containerState.parseState);
  if (!segments.length) {
    const hasPlainDom =
      (containerEl.childNodes && containerEl.childNodes.length > 0) ||
      (containerEl.children && containerEl.children.length > 0) ||
      !!containerEl.innerHTML;
    const unchangedPlain =
      containerEl._hugurLastMode === "plain" &&
      containerEl._hugurLastMdRaw === raw &&
      (raw === "" || hasPlainDom);
    if (!unchangedPlain) {
      resetStreamingContainerState(containerEl);
      containerEl.innerHTML = formatMarkdown(raw);
      containerEl._hugurLastMode = "plain";
      containerEl._hugurLastMdRaw = raw;
    }
    return false;
  }

  if (containerEl._hugurLastMode === "plain") {
    containerEl.innerHTML = "";
    delete containerEl._hugurLastMdRaw;
  }
  containerEl._hugurLastMode = "hybrid";

  // Remove excess trailing nodes if segment count shrank
  while (containerEl.children.length > segments.length) {
    const last = containerEl.lastElementChild;
    if (last) {
      host.unmountContainer(last);
      resetStreamingContainerState(last);
      containerEl.removeChild(last);
    }
  }

  let hasOpenUI = false;
  const { onContinueChat, onConfirmMutation } =
    typeof _getOpenUIActionCallbacks === "function"
      ? _getOpenUIActionCallbacks()
      : {
          onContinueChat: (msgText) => {
            if (!msgText || isSessionGenerating(activeSessionId)) return;
            if (chatInput) {
              chatInput.value = msgText;
              chatForm?.requestSubmit();
            }
          },
          onConfirmMutation: async (toolName, args, hitlInfo) => {
            return invokeLazyFeature("trust_drawer", "showPaiConfirm", {
              title: "Approve OpenUI Action",
              badge: "ToolBroker",
              badgeTone: "warn",
              message: `Execute "${toolName}" from interactive card?`,
              safety: (hitlInfo && hitlInfo.reason) || "Mutating action requires explicit confirmation.",
              code: JSON.stringify(args || {}, null, 2),
              confirmText: "Approve & Execute",
              cancelText: "Decline",
            });
          },
        };

  segments.forEach((seg, idx) => {
    let slot = containerEl.children[idx];
    if (slot && slot.getAttribute("data-seg-type") !== seg.type) {
      host.unmountContainer(slot);
      resetStreamingContainerState(slot);
      const replacement = document.createElement("div");
      containerEl.replaceChild(replacement, slot);
      slot = replacement;
    }
    if (!slot) {
      slot = document.createElement("div");
      containerEl.appendChild(slot);
    }
    slot.setAttribute("data-seg-idx", String(idx));
    slot.setAttribute("data-seg-type", seg.type);

    const prevSlot = _hybridSlotStates.get(slot);
    if (seg.type === "openui") {
      hasOpenUI = true;
      slot.className = "hugur-openui-slot";
      const segStreaming = isStreaming && !seg.complete;
      const segInitial =
        opts.initialState && typeof opts.initialState === "object" && Object.prototype.hasOwnProperty.call(opts.initialState, String(idx))
          ? opts.initialState[String(idx)]
          : (idx === 0 ? opts.initialState : undefined);
      slot._hugurLastContent = seg.content;
      slot._hugurLastStreaming = segStreaming;
      host.mountOrUpdate(slot, {
        response: seg.content,
        isStreaming: segStreaming,
        initialState: segInitial || undefined,
        onStateUpdate: typeof opts.onStateUpdate === "function"
          ? (nextState) => opts.onStateUpdate(idx, nextState)
          : undefined,
        onContinueChat,
        onConfirmMutation,
      });
      _hybridSlotStates.set(slot, {
        type: "openui",
        content: seg.content,
        isStreaming: segStreaming,
      });
    } else {
      slot.className = "hugur-md-seg";
      const isTrailingStreamingMd = isStreaming && idx === segments.length - 1;
      if (prevSlot && prevSlot.type === "markdown" && prevSlot.content === seg.content) {
        if (prevSlot.isStreaming !== isTrailingStreamingMd) {
          _hybridSlotStates.set(slot, {
            type: "markdown",
            content: seg.content,
            isStreaming: isTrailingStreamingMd,
          });
        }
        return;
      }
      if (isTrailingStreamingMd) {
        _renderIncrementalMarkdown(slot, seg.content, opts);
      } else {
        resetStreamingContainerState(slot);
        slot.innerHTML = Array.isArray(seg.blocks) ? seg.blocks.join("\n") : formatMarkdown(seg.content);
        if (typeof window !== "undefined" && window.HugurRichRender && typeof window.HugurRichRender.hydrateContainer === "function") {
          window.HugurRichRender.hydrateContainer(slot);
        }
      }
      _hybridSlotStates.set(slot, {
        type: "markdown",
        content: seg.content,
        isStreaming: isTrailingStreamingMd,
      });
    }
  });

  if (!isStreaming) {
    containerState.parseState = { committedOffset: 0, committedPrefix: "", committedSegments: [] };
  }

  return hasOpenUI;
}

export function _updateStreamThinkPre(pre, text) {
  if (!pre) return;
  const nextText = String(text || "");
  const st = typeof _streamThinkStates !== "undefined" ? _streamThinkStates.get(pre) : null;
  if (st && nextText === st.lastText && (!st.textNode || st.textNode.parentNode === pre)) {
    return;
  }
  if (
    st &&
    st.textNode &&
    st.textNode.parentNode === pre &&
    nextText.length > st.renderedLen &&
    nextText.startsWith(st.lastText)
  ) {
    const delta = nextText.slice(st.renderedLen);
    if (typeof st.textNode.appendData === "function") {
      st.textNode.appendData(delta);
    } else if (typeof document.createTextNode === "function") {
      pre.appendChild(document.createTextNode(delta));
    } else {
      pre.textContent = nextText;
    }
    st.renderedLen = nextText.length;
    st.lastText = nextText;
    return;
  }

  if (typeof document.createTextNode === "function") {
    while (pre.firstChild) {
      pre.removeChild(pre.firstChild);
    }
    const textNode = document.createTextNode(nextText);
    pre.appendChild(textNode);
    if (typeof _streamThinkStates !== "undefined") {
      _streamThinkStates.set(pre, {
        textNode,
        renderedLen: nextText.length,
        lastText: nextText,
      });
    }
  } else {
    pre.textContent = nextText;
    if (typeof _streamThinkStates !== "undefined") {
      _streamThinkStates.set(pre, {
        textNode: null,
        renderedLen: nextText.length,
        lastText: nextText,
      });
    }
  }
}

export function _scrollMessagesListIfSticky() {
  // Write-only auto-scroll guarded by passive scroll listener stickiness state (zero forced layout reads)
  if (messagesList && isMessagesListSticky) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

export function getAdaptiveStreamRenderIntervalMs(textLength) {
  const len = Number(textLength || 0);
  if (len >= 4096) return 100;
  if (len >= 2048) return 75;
  return 50;
}

export function createAdaptiveStreamRenderScheduler(options) {
  const impl =
    typeof HugurSseStream !== "undefined" &&
    HugurSseStream &&
    typeof HugurSseStream.createAdaptiveStreamRenderScheduler === "function"
      ? HugurSseStream.createAdaptiveStreamRenderScheduler
      : null;
  if (!impl) {
    throw new Error("HugurSseStream.createAdaptiveStreamRenderScheduler is unavailable");
  }
  return impl({
    getIntervalMs:
      typeof getAdaptiveStreamRenderIntervalMs === "function"
        ? getAdaptiveStreamRenderIntervalMs
        : undefined,
    ...(options || {}),
  });
}

export function renderStreamingJobPreview(jobInfo) {
  if (!jobInfo || activeSessionId !== jobInfo.targetSessionId) return;
  const botMsgEl = document.getElementById(jobInfo.botMsgId);
  if (!botMsgEl) return;
  const body = botMsgEl.querySelector(".msg-body");
  if (!body) return;

  // Use passive scroll stickiness when available (zero layout reads); otherwise read scroll proximity strictly before any DOM writes
  const shouldAutoScroll =
    typeof isMessagesListSticky === "boolean"
      ? isMessagesListSticky
      : !!(jobInfo.streamText && messagesList) &&
        (messagesList.scrollHeight - messagesList.scrollTop - messagesList.clientHeight) < 220;

  if (messagesList && typeof messagesList.setAttribute === "function") {
    messagesList.setAttribute("aria-busy", "true");
  }
  if (typeof botMsgEl.setAttribute === "function") {
    botMsgEl.setAttribute("aria-busy", "true");
  }

  let statusLine = body.querySelector(".loading-status-line");
  if (statusLine && jobInfo.lastPhase) {
    const noteEl = statusLine.querySelector(".status-note-text");
    if (noteEl && noteEl.textContent !== jobInfo.lastPhase) {
      noteEl.textContent = jobInfo.lastPhase;
    }
  }

  if (jobInfo.streamThink) {
    let thinkBox = body.querySelector(".stream-think-preview");
    if (!thinkBox) {
      thinkBox = document.createElement("details");
      thinkBox.className = "thinking-accordion mb-2 stream-think-preview";
      const summary = document.createElement("summary");
      summary.className = "thinking-summary";
      const summarySpan = document.createElement("span");
      summarySpan.textContent = "Thinking Process (Streaming...)";
      summary.appendChild(summarySpan);
      const thinkBody = document.createElement("div");
      thinkBody.className = "thinking-body";
      const preEl = document.createElement("pre");
      preEl.className = "a11y-scroll-region";
      preEl.setAttribute("tabindex", "0");
      preEl.setAttribute("role", "region");
      preEl.setAttribute("aria-label", "Streaming thinking process");
      thinkBody.appendChild(preEl);
      thinkBox.appendChild(summary);
      thinkBox.appendChild(thinkBody);
      body.insertBefore(thinkBox, body.firstChild);
    }
    const pre = thinkBox.querySelector("pre");
    if (pre) {
      if (typeof _updateStreamThinkPre === "function") {
        _updateStreamThinkPre(pre, jobInfo.streamThink);
      } else if (pre.textContent !== jobInfo.streamThink) {
        pre.textContent = jobInfo.streamThink;
      }
    }
  } else {
    const staleThinkBox = body.querySelector(".stream-think-preview");
    if (staleThinkBox) {
      const stalePre = staleThinkBox.querySelector("pre");
      if (stalePre && typeof _streamThinkStates !== "undefined") _streamThinkStates.delete(stalePre);
      if (staleThinkBox.parentNode) staleThinkBox.parentNode.removeChild(staleThinkBox);
    }
  }

  if (jobInfo.streamText) {
    let liveBox = body.querySelector(".stream-live-content");
    if (!liveBox) {
      liveBox = document.createElement("div");
      liveBox.className = "stream-live-content";
      if (statusLine) {
        body.insertBefore(liveBox, statusLine);
      } else {
        body.appendChild(liveBox);
      }
    }

    const client = typeof _getStreamingMarkdownClient === "function" ? _getStreamingMarkdownClient() : null;
    const taskKey = jobInfo.taskId || jobInfo.botMsgId;
    const isStillValid = () =>
      activeSessionId === jobInfo.targetSessionId &&
      (!jobInfo.taskId || typeof activeChatJobs === "undefined" || activeChatJobs.get(jobInfo.taskId) === jobInfo);
    const hasOpenUI =
      typeof window !== "undefined" &&
      window.HugurMarkdownCore &&
      typeof window.HugurMarkdownCore.hasOpenUISegments === "function"
        ? window.HugurMarkdownCore.hasOpenUISegments(jobInfo.streamText)
        : typeof window !== "undefined" &&
            window.HugurOpenUIHost &&
            typeof window.HugurOpenUIHost.hasOpenUISegments === "function"
          ? window.HugurOpenUIHost.hasOpenUISegments(jobInfo.streamText)
          : false;

    if (hasOpenUI && client && (typeof client.canUseWorker !== "function" || client.canUseWorker())) {
      client.requestParse(taskKey, jobInfo.streamText, true, (parsed) => {
        if (!isStillValid()) return;
        const currentBotEl = document.getElementById(jobInfo.botMsgId);
        if (!currentBotEl) return;
        const currentLiveBox = currentBotEl.querySelector(".stream-live-content");
        if (!currentLiveBox) return;
        renderHybridContentIntoContainer(currentLiveBox, jobInfo.streamText, {
          isStreaming: true,
          parsedSegments: parsed && Array.isArray(parsed.segments) ? parsed.segments : undefined,
          taskId: taskKey,
          workerClient: client,
          isStillValid,
        });
        if (typeof _scrollMessagesListIfSticky === "function") {
          _scrollMessagesListIfSticky();
        } else if (shouldAutoScroll && messagesList) {
          messagesList.scrollTop = 1e9;
        }
      });
    } else {
      renderHybridContentIntoContainer(liveBox, jobInfo.streamText, {
        isStreaming: true,
        taskId: taskKey,
        workerClient: client,
        isStillValid,
      });
      if (shouldAutoScroll) {
        if (typeof _scrollMessagesListIfSticky === "function") {
          _scrollMessagesListIfSticky();
        } else if (messagesList) {
          messagesList.scrollTop = 1e9;
        }
      }
    }
  }
}

export function finalizeCompletedChatJob(taskId, jobInfo, result) {
  if (typeof _cancelStreamingMarkdownJob === "function") {
    _cancelStreamingMarkdownJob(taskId);
  }
  activeChatJobs.delete(taskId);
  const res = result || {};
  const assistantMsgRecord = {
    id: jobInfo.targetMsgId || generateChatMessageId("amsg"),
    role: "assistant",
    text: res.response || (res.is_image ? `[Generated Image: ${res.prompt}]` : `[Action Completed]`),
    factcheck: res.factcheck,
    grounding: res.grounding,
    is_image: !!res.is_image,
    image_url: res.image_url,
    model: res.model || (getLoadedFeatureModule("hardware_fit")?.activeModel || ""),
    filename: res.filename,
    is_team: !!res.is_team,
    teamData: res.is_team ? res : null,
    userPrompt: jobInfo.promptToSend,
    thinking: res.thinking || "",
    visual_data: res.visual_data || null,
    applied_skills: res.applied_skills || [],
    summoned_agents: res.summoned_agents || [],
    learned_skill: res.learned_skill || null,
    document_citations: res.document_citations || [],
    rag_meta: res.rag_meta || null,
    workflow_worthy: !!res.workflow_worthy,
    auto_saved_memory: res.auto_saved_memory || null,
    council_result: res.council_result || null,
    pending_confirmation: res.pending_confirmation || null,
    pending_mcp_confirmation: res.pending_mcp_confirmation || null,
    pending_question: res.pending_question || null,
    desktop_steps: res.desktop_steps || null,
    tool_trace: res.tool_trace || null,
    requires_pc_control: !!res.requires_pc_control,
    deep_think_used: !!res.deep_think_used,
    thought_graph_mermaid: res.thought_graph_mermaid || null,
    context_budget: res.context_budget || null,
    openui_profile: res.openui_profile || "off",
    openui_state: null,
    task_id: taskId,
    inference_telemetry: res.inference_telemetry || null,
    context_telemetry: res.context_telemetry || null,
    finish_reason: res.finish_reason || (res.inference_telemetry && res.inference_telemetry.finish_reason) || null,
    structured_output: Boolean(res.structured_output || jobInfo.structuredOutputActive),
    response_format: res.response_format || jobInfo.responseFormat || null,
    follow_ups: Array.isArray(res.follow_ups) ? res.follow_ups : [],
    turn_id: res.assistant_turn_id || undefined,
    parent_turn_id: res.user_turn_id || undefined,
    timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
  if (res.user_turn_id && jobInfo.userMsgRecord) {
    jobInfo.userMsgRecord.turn_id = res.user_turn_id;
  }

  const willSyncDag =
    activeSessionId === jobInfo.targetSessionId &&
    Array.isArray(res.dag_active_path) &&
    res.dag_active_path.length > 0 &&
    !isSessionGenerating(jobInfo.targetSessionId);

  const saveOpts = jobInfo.isContinue ? {
    isContinue: true,
    targetMsgRef: jobInfo.targetMsgRef || null,
    targetMsgId: jobInfo.targetMsgId || "",
    skipSave: willSyncDag,
  } : (jobInfo.isRegenerate ? {
    isRegenerate: true,
    targetMsgRef: jobInfo.targetMsgRef || null,
    targetMsgId: jobInfo.targetMsgId || "",
    skipSave: willSyncDag,
  } : { skipSave: willSyncDag });
  const storedRecord = saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, assistantMsgRecord, saveOpts);

  if (activeSessionId === jobInfo.targetSessionId) {
    const curSes = chatSessions.find((s) => s.id === activeSessionId);
    if (curSes) rebuildChatHistoryFromSession(curSes);
    const assistantTurnMeta = extractTurnMetaFromDagPath(
      res.dag_active_path,
      res.assistant_turn_id,
      "assistant",
      res.user_turn_id || null
    );
    const botMsgEl = document.getElementById(jobInfo.botMsgId);
    if (botMsgEl) botMsgEl.setAttribute("aria-busy", "false");
    if (!botMsgEl) {
      if (curSes) loadSessionMessages(curSes);
    } else {
      renderAssistantSessionRecord(jobInfo.botMsgId, storedRecord, {
        sessionId: jobInfo.targetSessionId,
        preserveScroll: !!(jobInfo.isRegenerate || jobInfo.isContinue),
        turnMeta: assistantTurnMeta,
      });
      if (res.is_team && activeProjectPath) {
        callIfLoaded("trust_drawer", "loadProjectFiles", activeProjectPath);
      }
    }
    if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.registerAssistantMessage === "function") {
      const completedText =
        (storedRecord && typeof storedRecord.text === "string" && storedRecord.text) ||
        (assistantMsgRecord && typeof assistantMsgRecord.text === "string" && assistantMsgRecord.text) ||
        "";
      if (completedText) {
        window.HugurArtifactPreviewHost.registerAssistantMessage(completedText, {
          sessionId: jobInfo.targetSessionId,
          messageId: (storedRecord && storedRecord.id) || jobInfo.botMsgId || "",
          autoOpen: true,
        });
      }
    }
    syncSendButtonForActiveSession();
    if (window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
      window.HugurA11y.announceStatus(
        res.is_image
          ? "Assistant generated an image."
          : res.is_team
            ? "AI Team response complete."
            : "Assistant reply complete."
      );
    }
    if (Array.isArray(res.dag_active_path) && res.dag_active_path.length > 0) {
      applyDagTreeToUi(jobInfo.targetSessionId, {
        active_topic_id: res.topic_routing?.topic_id || activeDagState.activeTopicId,
        branches: res.topic_routing?.branches || activeDagState.branches,
        active_path: res.dag_active_path,
      }, { forceSave: willSyncDag, completedBotMsgId: jobInfo.botMsgId });
    } else {
      if (res.user_turn_id && botMsgEl) {
        const prevUserEl = botMsgEl.previousElementSibling;
        if (prevUserEl && prevUserEl.classList.contains("user") && !prevUserEl.getAttribute("data-turn-id")) {
          patchMessageNodeTurnMeta(prevUserEl, {
            turn_id: res.user_turn_id,
            parent_turn_id: jobInfo.userMsgRecord?.parent_turn_id || null,
            sibling_index: 0,
            sibling_count: 1,
            sibling_ids: [res.user_turn_id],
            edited: false,
          });
        }
      }
      if (res.topic_routing?.branches) {
        activeDagState.branches = res.topic_routing.branches;
        activeDagState.activeTopicId = res.topic_routing.topic_id || activeDagState.activeTopicId;
        renderBranchesDrawer();
      }
    }
    if (!res.is_image && !res.stopped && !res.aborted) {
      requestAndRenderFollowups(
        jobInfo.targetSessionId,
        storedRecord || assistantMsgRecord,
        jobInfo.botMsgId,
        jobInfo.promptToSend
      );
    }
  }

  if (isAppWindowHidden() || activeSessionId !== jobInfo.targetSessionId) {
    const shortQ = jobInfo.promptToSend.length > 40 ? jobInfo.promptToSend.substring(0, 40) + "..." : jobInfo.promptToSend;
    showSystemNotification("HUGUR Studio: Answer Ready", `Completed response for: "${shortQ}"`);
  }
  if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
    connectStatusStream("disconnected");
  }
  refreshMemoryOptimizerPill(false);
}

export function finalizeFailedChatJob(taskId, jobInfo, errText) {
  if (typeof _cancelStreamingMarkdownJob === "function") {
    _cancelStreamingMarkdownJob(taskId);
  }
  activeChatJobs.delete(taskId);
  const saveOpts = jobInfo.isRegenerate ? {
    isRegenerate: true,
    targetMsgRef: jobInfo.targetMsgRef || null,
    targetMsgId: jobInfo.targetMsgId || "",
  } : {};
  const errorRecord = createErrorAssistantRecord(errText, jobInfo.promptToSend, jobInfo.targetMsgId || "");
  const storedErr = saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, errorRecord, saveOpts);

  if (activeSessionId === jobInfo.targetSessionId) {
    const curSes = chatSessions.find((s) => s.id === activeSessionId);
    if (curSes) rebuildChatHistoryFromSession(curSes);
    const botMsgEl = document.getElementById(jobInfo.botMsgId);
    if (!botMsgEl) {
      if (curSes) loadSessionMessages(curSes);
    } else {
      updateAssistantError(jobInfo.botMsgId, errText, jobInfo.promptToSend, {
        sessionMsgRef: storedErr,
        preserveScroll: !!jobInfo.isRegenerate,
      });
    }
    chatInput?.focus();
  }
  syncSendButtonForActiveSession();
}

export async function streamChatJobUntilComplete(taskId) {
  const jobInfo = activeChatJobs.get(taskId);
  if (!jobInfo) return;

  const scheduler = createAdaptiveStreamRenderScheduler({
    getTextLength: () => (jobInfo.streamText || "").length,
    onRender: () => renderStreamingJobPreview(jobInfo),
  });

  try {
    const offset = Number(jobInfo.streamOffset || 0);
    const sig = jobInfo.abortController ? jobInfo.abortController.signal : undefined;
    const res = await fetch(`${API_BASE}/api/chat/stream?task_id=${encodeURIComponent(taskId)}&offset=${offset}`, {
      signal: sig,
    });
    if (!res.ok || !res.body) {
      await pollChatJobUntilComplete(taskId);
      return;
    }

    const handleEvent = (evName, rawData) => {
      if (!rawData) return;
      let payload;
      try {
        payload = JSON.parse(rawData);
      } catch {
        return;
      }
      jobInfo.streamOffset = (jobInfo.streamOffset || 0) + 1;

      if (evName === "phase" && payload.phase) {
        jobInfo.lastPhase = payload.phase;
        scheduler.schedule();
      } else if (evName === "reset") {
        if (typeof _invalidateStreamingMarkdownJob === "function") {
          _invalidateStreamingMarkdownJob(taskId);
        }
        scheduler.cancel();
        jobInfo.streamText = "";
        jobInfo.streamThink = "";
        const botMsgEl = document.getElementById(jobInfo.botMsgId);
        const liveBox = botMsgEl?.querySelector(".stream-live-content");
        if (liveBox) {
          window.HugurOpenUIHost?.unmountContainer(liveBox);
          resetStreamingContainerState(liveBox);
          liveBox.innerHTML = "";
          delete liveBox._hugurLastMdRaw;
          delete liveBox._hugurLastMode;
        }
        const thinkBox = botMsgEl?.querySelector(".stream-think-preview");
        if (thinkBox) {
          const pre = thinkBox.querySelector("pre");
          if (pre) {
            if (typeof _streamThinkStates !== "undefined") _streamThinkStates.delete(pre);
            pre.textContent = "";
          }
          if (thinkBox.parentNode) thinkBox.parentNode.removeChild(thinkBox);
        }
        scheduler.markRendered();
        renderStreamingJobPreview(jobInfo);
      } else if (evName === "think" && payload.delta) {
        jobInfo.streamThink = (jobInfo.streamThink || "") + payload.delta;
        scheduler.schedule();
      } else if (evName === "token" && payload.delta) {
        jobInfo.streamText = (jobInfo.streamText || "") + payload.delta;
        scheduler.schedule();
      } else if (evName === "done") {
        scheduler.finish();
        if (typeof _cancelStreamingMarkdownJob === "function") {
          _cancelStreamingMarkdownJob(taskId);
        }
        if (!activeChatJobs.has(taskId)) return;
        finalizeCompletedChatJob(taskId, jobInfo, payload.result || {});
      } else if (evName === "aborted") {
        scheduler.finish();
        if (typeof _cancelStreamingMarkdownJob === "function") {
          _cancelStreamingMarkdownJob(taskId);
        }
        if (!activeChatJobs.has(taskId)) return;
        finalizeAbortedChatJob(jobInfo, payload);
      } else if (evName === "error") {
        scheduler.finish();
        if (typeof _cancelStreamingMarkdownJob === "function") {
          _cancelStreamingMarkdownJob(taskId);
        }
        if (!activeChatJobs.has(taskId)) return;
        const errText = payload.error || "Execution error in background engine";
        if (typeof finalizeFailedChatJob === "function") {
          finalizeFailedChatJob(taskId, jobInfo, errText);
        } else {
          activeChatJobs.delete(taskId);
          const errorRecord = typeof createErrorAssistantRecord === "function"
            ? createErrorAssistantRecord(errText, jobInfo.promptToSend, jobInfo.targetMsgId || "")
            : {
                role: "assistant",
                status: "error",
                errorText: String(errText || "Execution error"),
                text: "",
                userPrompt: jobInfo.promptToSend || "",
                timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
              };
          if (typeof saveTurnToSessionById === "function") {
            saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, errorRecord);
          }
          if (activeSessionId === jobInfo.targetSessionId && typeof updateAssistantError === "function") {
            updateAssistantError(jobInfo.botMsgId, errText, jobInfo.promptToSend);
          }
          if (typeof syncSendButtonForActiveSession === "function") {
            syncSendButtonForActiveSession();
          } else if (typeof setSendButtonState === "function") {
            setSendButtonState("idle");
          }
          if (typeof renderChatHistorySidebar === "function") renderChatHistorySidebar();
        }
      }
    };

    await consumeSseStream(res.body, {
      signal: sig,
      shouldContinue: () => !scheduler.isFinished(),
      onEvent: (evName, data) => {
        handleEvent(evName, data);
        if (scheduler.isFinished()) return false;
      },
    });
    if (scheduler.isFinished()) return;

    scheduler.flushNow();

    if (!scheduler.isFinished() && activeChatJobs.has(taskId)) {
      await pollChatJobUntilComplete(taskId);
    }
  } catch (err) {
    scheduler.cancel();
    if ((err && err.name === "AbortError") || jobInfo.abortController?.signal?.aborted) {
      finalizeAbortedChatJob(jobInfo);
      return;
    }
    if (activeChatJobs.has(taskId)) {
      await pollChatJobUntilComplete(taskId);
    }
  } finally {
    scheduler.cancel();
  }
}

export function sleepAbortable(ms, signal) {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve();
    }, Math.max(0, ms));
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    if (signal) {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

export function pollChatJobUntilComplete(taskId) {
  const jobInfo = activeChatJobs.get(taskId);
  if (!jobInfo) return Promise.resolve();

  const cfg = (typeof window !== "undefined" && window.__HUGUR_POLL_CONFIG__) || {};
  const maxConsecutiveFailures = Number(cfg.maxConsecutiveFailures) > 0 ? Number(cfg.maxConsecutiveFailures) : 5;
  const idleTimeoutMs = Number(cfg.idleTimeoutMs) > 0 ? Number(cfg.idleTimeoutMs) : 180000;
  const pollIntervalMs = Number(cfg.pollIntervalMs) >= 0 ? Number(cfg.pollIntervalMs) : 1200;
  const hiddenPollIntervalMs = Number(cfg.hiddenPollIntervalMs) > 0
    ? Number(cfg.hiddenPollIntervalMs)
    : Math.max(pollIntervalMs, 5000);
  const backoffScheduleMs = Array.isArray(cfg.backoffScheduleMs) && cfg.backoffScheduleMs.length > 0
    ? cfg.backoffScheduleMs
    : [500, 1000, 1500, 2000];

  let consecutiveFailures = 0;
  let lastProgressAt = Date.now();
  let lastObservedPhase = jobInfo.lastPhase || "";
  let lastObservedTextLen = (jobInfo.streamText || "").length;
  let lastObservedThinkLen = (jobInfo.streamThink || "").length;
  let lastObservedStatus = "";

  return new Promise((resolve) => {
    let settled = false;
    let poller = null;
    const abortSig = jobInfo.abortController?.signal;

    const finish = () => {
      if (settled) return;
      settled = true;
      if (abortSig) abortSig.removeEventListener("abort", onAbort);
      if (poller) {
        poller.stop();
        if (jobInfo.poller === poller) jobInfo.poller = null;
      }
      resolve();
    };

    const onAbort = () => {
      finalizeAbortedChatJob(jobInfo);
      finish();
    };

    if (abortSig) {
      if (abortSig.aborted) {
        onAbort();
        return;
      }
      abortSig.addEventListener("abort", onAbort, { once: true });
    }

    const runPollTick = async (ctx) => {
      while (!settled && activeChatJobs.has(taskId)) {
        if (abortSig?.aborted || jobInfo._finalized) {
          finalizeAbortedChatJob(jobInfo);
          finish();
          return;
        }

        let failedThisTick;
        try {
          const res = await fetch(`${API_BASE}/api/chat/status?task_id=${encodeURIComponent(taskId)}`, {
            signal: abortSig,
          });

          if (res.status === 404) {
            finalizeFailedChatJob(
              taskId,
              jobInfo,
              "Local engine job was not found (bridge may have restarted). Your prompt was kept and this error is excluded from chat history."
            );
            finish();
            return;
          }

          if (res.status === 403) {
            finalizeFailedChatJob(
              taskId,
              jobInfo,
              "Bridge rejected chat status polling (HTTP 403). Check your local session token or origin."
            );
            finish();
            return;
          }

          if (!res.ok) {
            failedThisTick = true;
          } else {
            const data = await res.json();
            if (!data || !data.success || !data.task) {
              failedThisTick = true;
            } else {
              consecutiveFailures = 0;
              const task = data.task;
              const status = task.status;

              if (jobInfo.abortController?.signal?.aborted || jobInfo._finalized || status === "aborted") {
                finalizeAbortedChatJob(jobInfo, {
                  partial_text: task.partial_text,
                  partial_thinking: task.partial_thinking,
                  continue_turn_id: task.continue_turn_id,
                  continue_prefix: task.continue_prefix,
                });
                finish();
                return;
              }

              if (status === "completed") {
                if (chatInput) chatInput.disabled = false;
                finalizeCompletedChatJob(taskId, jobInfo, task.result || {});
                finish();
                return;
              }

              if (status === "error") {
                const errText = task.error || "Execution error in background engine";
                finalizeFailedChatJob(taskId, jobInfo, errText);
                finish();
                return;
              }

              const nextPhase = task.phase || "Reasoning and generating in background...";
              const nextTextLen = (task.partial_text || "").length;
              const nextThinkLen = (task.partial_thinking || "").length;
              const madeProgress = (
                nextPhase !== lastObservedPhase ||
                nextTextLen > lastObservedTextLen ||
                nextThinkLen > lastObservedThinkLen ||
                (status && status !== lastObservedStatus)
              );

              if (madeProgress) {
                lastProgressAt = Date.now();
                lastObservedPhase = nextPhase;
                lastObservedTextLen = Math.max(lastObservedTextLen, nextTextLen);
                lastObservedThinkLen = Math.max(lastObservedThinkLen, nextThinkLen);
                lastObservedStatus = status || lastObservedStatus;
              }

              if (status === "running" || status === "queued" || status === "pending") {
                jobInfo.lastPhase = nextPhase;
                if (task.partial_text) {
                  const candidateText = jobInfo.isContinue
                    ? ((jobInfo.continuePrefix || "") + task.partial_text)
                    : task.partial_text;
                  if (candidateText.length > (jobInfo.streamText || "").length) {
                    jobInfo.streamText = candidateText;
                  }
                }
                if (task.partial_thinking && task.partial_thinking.length > (jobInfo.streamThink || "").length) {
                  jobInfo.streamThink = task.partial_thinking;
                }
                if (!ctx?.hidden && !isAppWindowHidden()) {
                  renderStreamingJobPreview(jobInfo);
                }
              }

              if (Date.now() - lastProgressAt >= idleTimeoutMs) {
                finalizeFailedChatJob(
                  taskId,
                  jobInfo,
                  "Connection to local engine timed out with no progress updates. Your prompt was kept and this error is excluded from chat history."
                );
                finish();
                return;
              }

              // Healthy non-terminal poll: return so createManagedPoller schedules the next tick
              return;
            }
          }
        } catch (e) {
          if ((e && e.name === "AbortError") || jobInfo.abortController?.signal?.aborted) {
            finalizeAbortedChatJob(jobInfo);
            finish();
            return;
          }
          console.warn("Poll status tick error:", e);
          failedThisTick = true;
        }

        if (failedThisTick) {
          consecutiveFailures += 1;
          if (consecutiveFailures >= maxConsecutiveFailures) {
            finalizeFailedChatJob(
              taskId,
              jobInfo,
              `Connection to local engine timed out after ${maxConsecutiveFailures} retries. Your prompt was kept and this error is excluded from chat history.`
            );
            finish();
            return;
          }
          const delayIdx = Math.min(consecutiveFailures - 1, backoffScheduleMs.length - 1);
          await sleepAbortable(backoffScheduleMs[delayIdx], abortSig);
        }
      }

      if (!activeChatJobs.has(taskId)) {
        finish();
      }
    };

    if (typeof createManagedPoller === "function") {
      poller = createManagedPoller({
        name: `chatJob:${taskId}`,
        intervalMs: Math.max(1, pollIntervalMs),
        hiddenIntervalMs: hiddenPollIntervalMs,
        immediate: true,
        run: runPollTick,
        onError: (e) => {
          console.warn("Poll status tick error:", e);
        },
      });
      jobInfo.poller = poller;
    } else {
      (async () => {
        while (!settled && activeChatJobs.has(taskId)) {
          await runPollTick({ hidden: isAppWindowHidden(), reason: "interval" });
          if (settled || !activeChatJobs.has(taskId)) break;
          await sleepAbortable(isAppWindowHidden() ? hiddenPollIntervalMs : pollIntervalMs, abortSig);
        }
        finish();
      })();
    }
  });
}
