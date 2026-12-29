/**
 * Hugur Chat DAG & Dispatch UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurChatDag (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurChatDag = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  let _host = null;

  function bindHost(host) {
    _host = host || null;
  }

  function _ctx(hostOverride) {
    return hostOverride || _host || root || {};
  }

  function _get(h, getterName, propName, fallback) {
    if (typeof h[getterName] === "function") return h[getterName]();
    if (propName in h) return h[propName];
    return fallback;
  }

  function hasPersistedBackendDagContext(targetSessionId, dagOptions = {}, hostOverride = null) {
    const h = _ctx(hostOverride);
    const activeDagState = _get(h, "getActiveDagState", "activeDagState", null);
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

  async function dispatchChatRequest(
    promptToSend,
    botMsgId,
    sentAttachments,
    userMsgRecord,
    isTeam,
    options = {},
    hostOverride = null
  ) {
    const h = _ctx(hostOverride);
    const getActiveSessionId = () => _get(h, "getActiveSessionId", "activeSessionId", null);
    const activeChatJobs = _get(h, "getActiveChatJobs", "activeChatJobs", new Map());
    const chatSessions = _get(h, "getChatSessions", "chatSessions", []);
    const chatHistory = _get(h, "getChatHistory", "chatHistory", []);
    const activeDagState = _get(h, "getActiveDagState", "activeDagState", null);
    const activeModel = _get(h, "getActiveModel", "activeModel", "");
    const activeProjectPath = _get(h, "getActiveProjectPath", "activeProjectPath", "");
    const activeRagCollectionIds = _get(h, "getActiveRagCollectionIds", "activeRagCollectionIds", []);
    const activePresetId = _get(h, "getActivePresetId", "activePresetId", "");
    const apiBase = _get(h, "getApiBase", "API_BASE", "");
    const maxFallback = _get(h, "getMaxFallbackChatHistoryMessages", "MAX_FALLBACK_CHAT_HISTORY_MESSAGES", 20);
    const defaultInfParams = _get(h, "getDefaultChatInferenceParams", "DEFAULT_CHAT_INFERENCE_PARAMS", {
      temperature: 0.3,
      top_p: 0.9,
      max_tokens: null,
    });
    const doc = h.document || (root && root.document);
    const storage = h.localStorage || (root && root.localStorage);
    const fetchFn = h.fetch || (root && root.fetch);
    const messagesList = _get(h, "getMessagesList", "messagesList", null);
    const chatInput = _get(h, "getChatInput", "chatInput", null);
    const consoleObj = h.console || console;

    const opts = options && typeof options === "object" ? options : {};
    const regenContext = opts.isRegenerate ? opts : null;
    const continueContext = opts.isContinue ? opts : null;
    const dagOptions = opts;
    const targetSessionId =
      (continueContext && continueContext.targetSessionId) ||
      (regenContext && regenContext.targetSessionId) ||
      getActiveSessionId();
    const isRegenerate = !!(regenContext && regenContext.isRegenerate);
    const isContinue = !!(continueContext && continueContext.isContinue && continueContext.continueTurnId);
    const saveOpts = isContinue
      ? {
          isContinue: true,
          targetMsgRef: continueContext.targetMsgRef || null,
          targetMsgId: continueContext.targetMsgId || "",
        }
      : isRegenerate
        ? {
            isRegenerate: true,
            targetMsgRef: regenContext.targetMsgRef || null,
            targetMsgId: regenContext.targetMsgId || "",
          }
        : {};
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
    if (typeof h.syncSendButtonForActiveSession === "function") h.syncSendButtonForActiveSession();
    if (typeof h.renderChatHistorySidebar === "function") h.renderChatHistorySidebar();

    const chkDeepThinkMode = doc ? doc.getElementById("chk-deep-think-mode") : null;
    const chkCouncilMode = doc ? doc.getElementById("chk-chat-council-mode") : null;
    const chkPcControlMode = doc ? doc.getElementById("chk-pc-control-mode") : null;
    const trimmedLower = promptToSend.trim().toLowerCase();
    const isDeepThink =
      (chkDeepThinkMode && chkDeepThinkMode.checked) ||
      trimmedLower.startsWith("/deep") ||
      trimmedLower.startsWith("/tot") ||
      trimmedLower.startsWith("/swarm");
    const isCouncil = (chkCouncilMode && chkCouncilMode.checked) || trimmedLower.startsWith("/council");
    const isPcControl = !!(chkPcControlMode && chkPcControlMode.checked);

    const omitClientHistory = hasPersistedBackendDagContext(targetSessionId, dagOptions, h);

    let effectiveHistory = [];
    if (!omitClientHistory) {
      if (isRegenerate && Array.isArray(regenContext.effectiveHistory)) {
        effectiveHistory = regenContext.effectiveHistory;
      } else if (Array.isArray(dagOptions.historyOverride)) {
        effectiveHistory = [...dagOptions.historyOverride];
      } else {
        try {
          const activeSesObj = chatSessions.find((s) => s.id === targetSessionId);
          if (activeSesObj && Array.isArray(activeSesObj.messages) && activeSesObj.messages.length > 0) {
            const userIdx = userMsgRecord ? activeSesObj.messages.lastIndexOf(userMsgRecord) : -1;
            effectiveHistory = h.buildCleanHistoryFromMessages(
              activeSesObj.messages,
              userIdx >= 0 ? userIdx : activeSesObj.messages.length
            );
          } else if (Array.isArray(chatHistory)) {
            effectiveHistory = chatHistory.filter(
              (m) =>
                m &&
                (m.role === "user" ||
                  (m.role === "assistant" && !/^(?:Error:|Server connection error:)/i.test(String(m.content || "").trim())))
            );
          }
        } catch (_) {
          effectiveHistory = [];
        }
      }
      if (effectiveHistory.length > maxFallback) {
        effectiveHistory = effectiveHistory.slice(-maxFallback);
      }
    }

    try {
      const uiModeSelect = doc ? doc.getElementById("select-openui-mode") : null;
      const uiModeVal =
        (uiModeSelect && uiModeSelect.value) ||
        (storage && typeof storage.getItem === "function" ? storage.getItem("hugur_openui_mode") : null) ||
        "auto";
      const activeInfParams = h.getActiveSessionInferenceParams();
      const structuredGuard =
        typeof h.ensureStructuredOutputValidBeforeSend === "function"
          ? h.ensureStructuredOutputValidBeforeSend(activeInfParams)
          : { ok: true };
      if (!structuredGuard.ok) {
        activeChatJobs.delete(pendingKey);
        if (typeof h.syncSendButtonForActiveSession === "function") h.syncSendButtonForActiveSession();
        if (typeof h.renderChatHistorySidebar === "function") h.renderChatHistorySidebar();
        return;
      }
      pendingJobInfo.structuredOutputActive = Boolean(activeInfParams.response_format);
      pendingJobInfo.responseFormat = activeInfParams.response_format || null;
      const targetSessionObj = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === targetSessionId) : null;
      const isEphemeralSession = Boolean(targetSessionObj && targetSessionObj.ephemeral);
      const buildChatSubmitPayload =
        typeof h.buildChatSubmitPayload === "function"
          ? h.buildChatSubmitPayload
          : root && typeof root.buildChatSubmitPayload === "function"
            ? root.buildChatSubmitPayload
            : null;
      const payload = buildChatSubmitPayload
        ? buildChatSubmitPayload({
            prompt: promptToSend,
            model: activeModel,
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
            presetId: activePresetId,
            presetObj: typeof h.getActivePresetObject === "function" ? h.getActivePresetObject() : null,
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
            model: activeModel,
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
            custom_system_prompt: activeInfParams.custom_system_prompt,
            response_format: activeInfParams.response_format,
            collection_ids: [...activeRagCollectionIds],
          };

      if (activeInfParams.repeat_penalty !== undefined) payload.repeat_penalty = activeInfParams.repeat_penalty;
      if (activeInfParams.min_p !== undefined) payload.min_p = activeInfParams.min_p;
      if (activeInfParams.top_k !== undefined) payload.top_k = activeInfParams.top_k;
      if (activeInfParams.seed !== undefined) payload.seed = activeInfParams.seed;
      if (activeInfParams.stop !== undefined) payload.stop = activeInfParams.stop;
      if (activeInfParams.reasoning_effort !== undefined) {
        payload.reasoning_effort = activeInfParams.reasoning_effort;
        if (activePresetId) {
          const presetObj = typeof h.getActivePresetObject === "function" ? h.getActivePresetObject() : null;
          if (
            presetObj &&
            payload.reasoning_effort === defaultInfParams.reasoning_effort &&
            typeof presetObj.reasoning_effort === "string" &&
            typeof h.normalizeReasoningEffort === "function"
          ) {
            const presetEffort = h.normalizeReasoningEffort(presetObj.reasoning_effort);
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
        const submitRes = await fetchFn(`${apiBase}/api/chat/submit`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: jobAbortController.signal,
          body: serializedPayload,
        });
        if (submitRes.ok) {
          const submitData = await submitRes.json();
          if (submitData.success && submitData.task_id) {
            isAsync = true;
            taskId = submitData.task_id;
          }
        } else {
          const status = Number(submitRes.status || 0);
          const shouldFallbackToSync = status === 404 || status === 405 || status === 501 || status >= 500;
          if (!shouldFallbackToSync) {
            let errText = `Request rejected (HTTP ${status || "error"})`;
            try {
              const rawText = typeof submitRes.text === "function" ? await submitRes.text() : "";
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
                } catch (_) {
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
            } catch (_) {}
            submitRejectedError = errText;
          }
        }
      } catch (e) {
        if (e && e.name === "AbortError") {
          if (typeof h.finalizeAbortedChatJob === "function") h.finalizeAbortedChatJob(pendingJobInfo);
          return;
        }
        if (consoleObj && typeof consoleObj.warn === "function") {
          consoleObj.warn("Async submit failed, falling back to synchronous chat:", e);
        }
      }

      if (submitRejectedError !== null) {
        pendingJobInfo.isPendingSubmit = false;
        activeChatJobs.delete(pendingKey);
        const errorRecord = h.createErrorAssistantRecord(submitRejectedError, promptToSend, regenContext?.targetMsgId || "");
        const storedErr = h.saveTurnToSessionById(targetSessionId, userMsgRecord, errorRecord, saveOpts);
        const activeSes = chatSessions.find((s) => s.id === targetSessionId);
        if (activeSes && getActiveSessionId() === targetSessionId && typeof h.rebuildChatHistoryFromSession === "function") {
          h.rebuildChatHistoryFromSession(activeSes);
        }
        if (getActiveSessionId() === targetSessionId && typeof h.updateAssistantError === "function") {
          h.updateAssistantError(botMsgId, submitRejectedError, promptToSend, {
            sessionMsgRef: storedErr,
            preserveScroll: isRegenerate,
          });
        }
        return;
      }

      if (isAsync && taskId) {
        if (jobAbortController.signal.aborted || pendingJobInfo._finalized) {
          fetchFn(`${apiBase}/api/chat/stop`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: taskId }),
          }).catch(() => {});
          if (typeof h.finalizeAbortedChatJob === "function") h.finalizeAbortedChatJob(pendingJobInfo);
          return;
        }
        activeChatJobs.delete(pendingKey);
        pendingJobInfo.taskId = taskId;
        pendingJobInfo.isPendingSubmit = false;
        pendingJobInfo.lastPhase = "Reasoning and generating in background...";
        activeChatJobs.set(taskId, pendingJobInfo);
        if (typeof h.renderChatHistorySidebar === "function") h.renderChatHistorySidebar();
        if (typeof h.streamChatJobUntilComplete === "function") {
          await h.streamChatJobUntilComplete(taskId);
        }
        return;
      }

      // Fallback: Synchronous fetch
      pendingJobInfo.isPendingSubmit = false;
      pendingJobInfo.isSyncFallback = true;
      const res = await fetchFn(`${apiBase}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: jobAbortController.signal,
        body: serializedPayload,
      });

      const data = await res.json();
      if (data.success) {
        const assistantTurnMeta = h.extractTurnMetaFromDagPath(
          data.dag_active_path,
          data.assistant_turn_id,
          "assistant",
          data.user_turn_id || null
        );
        const assistantMsgRecord = {
          id: (regenContext && regenContext.targetMsgId) || h.generateChatMessageId("amsg"),
          role: "assistant",
          text: data.response || (data.is_image ? `[Generated Image: ${data.prompt}]` : `[Action Completed]`),
          factcheck: data.factcheck,
          grounding: data.grounding,
          document_citations: data.document_citations || [],
          rag_meta: data.rag_meta || null,
          is_image: !!data.is_image,
          image_url: data.image_url,
          model: data.model || activeModel,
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
          timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        };
        if (data.user_turn_id && userMsgRecord) {
          userMsgRecord.turn_id = data.user_turn_id;
        }
        const willSyncDag =
          Array.isArray(data.dag_active_path) &&
          data.dag_active_path.length > 0 &&
          getActiveSessionId() === targetSessionId &&
          !h.isSessionGenerating(targetSessionId);
        const storedRecord = h.saveTurnToSessionById(targetSessionId, userMsgRecord, assistantMsgRecord, {
          ...saveOpts,
          skipSave: willSyncDag,
        });
        const activeSes = chatSessions.find((s) => s.id === targetSessionId);
        if (activeSes && getActiveSessionId() === targetSessionId && typeof h.rebuildChatHistoryFromSession === "function") {
          h.rebuildChatHistoryFromSession(activeSes);
        }
        if (getActiveSessionId() === targetSessionId) {
          h.renderAssistantSessionRecord(botMsgId, storedRecord, {
            preserveScroll: isRegenerate,
            turnMeta: assistantTurnMeta,
          });
          if (!data.is_image && typeof h.maybeAutoReadAssistantMessage === "function") {
            h.maybeAutoReadAssistantMessage(botMsgId, storedRecord?.content || data.response || "");
          }
          if (data.is_team && activeProjectPath && typeof h.loadProjectFiles === "function") {
            h.loadProjectFiles(activeProjectPath);
          }
          if (messagesList && typeof messagesList.setAttribute === "function") {
            messagesList.setAttribute("aria-busy", "false");
          }
          const a11y = h.HugurA11y || (root && root.HugurA11y);
          if (a11y && typeof a11y.announceStatus === "function") {
            a11y.announceStatus(
              data.is_image
                ? "Assistant generated an image."
                : data.is_team
                  ? "AI Team response complete."
                  : "Assistant reply complete."
            );
          }
          if (Array.isArray(data.dag_active_path) && data.dag_active_path.length > 0) {
            h.applyDagTreeToUi(
              targetSessionId,
              {
                active_topic_id: data.topic_routing?.topic_id || activeDagState.activeTopicId,
                branches: data.topic_routing?.branches || activeDagState.branches,
                active_path: data.dag_active_path,
              },
              { forceSave: willSyncDag, completedBotMsgId: botMsgId }
            );
          } else {
            if (data.user_turn_id && doc) {
              const botEl = doc.getElementById(botMsgId);
              const prevUserEl = botEl?.previousElementSibling;
              if (prevUserEl && prevUserEl.classList.contains("user") && !prevUserEl.getAttribute("data-turn-id")) {
                h.patchMessageNodeTurnMeta(prevUserEl, {
                  turn_id: data.user_turn_id,
                  parent_turn_id: userMsgRecord?.parent_turn_id || null,
                  sibling_index: 0,
                  sibling_count: 1,
                  sibling_ids: [data.user_turn_id],
                  edited: false,
                });
              }
            }
            if (data.topic_routing?.branches && activeDagState) {
              activeDagState.branches = data.topic_routing.branches;
              activeDagState.activeTopicId = data.topic_routing.topic_id || activeDagState.activeTopicId;
              if (typeof h.renderBranchesDrawer === "function") h.renderBranchesDrawer();
            }
          }
        }
      } else {
        if (data.aborted) {
          if (typeof h.finalizeAbortedChatJob === "function") h.finalizeAbortedChatJob(pendingJobInfo);
          return;
        }
        activeChatJobs.delete(pendingKey);
        const errText = data.error || "Execution error";
        const errorRecord = h.createErrorAssistantRecord(errText, promptToSend, regenContext?.targetMsgId || "");
        const storedErr = h.saveTurnToSessionById(targetSessionId, userMsgRecord, errorRecord, saveOpts);
        const activeSes = chatSessions.find((s) => s.id === targetSessionId);
        if (activeSes && getActiveSessionId() === targetSessionId && typeof h.rebuildChatHistoryFromSession === "function") {
          h.rebuildChatHistoryFromSession(activeSes);
        }
        if (getActiveSessionId() === targetSessionId && typeof h.updateAssistantError === "function") {
          h.updateAssistantError(botMsgId, errText, promptToSend, {
            sessionMsgRef: storedErr,
            preserveScroll: isRegenerate,
          });
        }
      }
    } catch (err) {
      if ((err && err.name === "AbortError") || jobAbortController.signal.aborted) {
        if (typeof h.finalizeAbortedChatJob === "function") h.finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      activeChatJobs.delete(pendingKey);
      const errText = `Server connection error: ${err.message}`;
      const connErrRecord = h.createErrorAssistantRecord(errText, promptToSend, regenContext?.targetMsgId || "");
      const storedErr = h.saveTurnToSessionById(targetSessionId, userMsgRecord, connErrRecord, saveOpts);
      const activeSes = chatSessions.find((s) => s.id === targetSessionId);
      if (activeSes && getActiveSessionId() === targetSessionId && typeof h.rebuildChatHistoryFromSession === "function") {
        h.rebuildChatHistoryFromSession(activeSes);
      }
      if (getActiveSessionId() === targetSessionId && typeof h.updateAssistantError === "function") {
        h.updateAssistantError(botMsgId, errText, promptToSend, {
          sessionMsgRef: storedErr,
          preserveScroll: isRegenerate,
        });
      }
    } finally {
      if (pendingJobInfo.isPendingSubmit || pendingJobInfo.isSyncFallback) {
        activeChatJobs.delete(pendingKey);
      }
      if (typeof h.syncSendButtonForActiveSession === "function") h.syncSendButtonForActiveSession();
      if (typeof h.renderChatHistorySidebar === "function") h.renderChatHistorySidebar();
      if (getActiveSessionId() === targetSessionId) {
        chatInput?.focus();
      }
      if (typeof h.refreshMemoryOptimizerPill === "function") h.refreshMemoryOptimizerPill(false);
    }
  }

  function regeneratePrompt(promptOrTarget, targetOpts = {}, hostOverride = null) {
    const h = _ctx(hostOverride);
    const activeSessionId = _get(h, "getActiveSessionId", "activeSessionId", null);
    const chatSessions = _get(h, "getChatSessions", "chatSessions", []);
    const activeDagState = _get(h, "getActiveDagState", "activeDagState", null);
    const lastSentPrompt = _get(h, "getLastSentPrompt", "lastSentPrompt", "");
    const toggleTeamMode = _get(h, "getToggleTeamMode", "toggleTeamMode", null);
    const doc = h.document || (root && root.document);
    const messagesList = _get(h, "getMessagesList", "messagesList", null);

    if (typeof h.isSessionGenerating === "function" && h.isSessionGenerating(activeSessionId)) {
      if (typeof h.showToast === "function") {
        h.showToast("Please wait or stop current generation before regenerating", "info");
      }
      return;
    }
    if (typeof h.abortPendingFollowupRequest === "function") h.abortPendingFollowupRequest();
    if (typeof h.clearFollowupGhostText === "function") h.clearFollowupGhostText();
    if (typeof h.clearRenderedFollowupChips === "function") h.clearRenderedFollowupChips();

    let promptHint = "";
    let opts = targetOpts || {};
    if (promptOrTarget && typeof promptOrTarget === "object") {
      opts = promptOrTarget;
      promptHint = opts.prompt || opts.promptToRetry || "";
    } else {
      promptHint = String(promptOrTarget || "");
    }

    const session = chatSessions.find((s) => s.id === activeSessionId);
    const messages = session && Array.isArray(session.messages) ? session.messages : [];

    let targetIdx = -1;
    if (typeof opts.msgIndex === "number" && opts.msgIndex >= 0 && opts.msgIndex < messages.length) {
      targetIdx = opts.msgIndex;
    }
    if (targetIdx === -1 && opts.sessionMsgRef) {
      targetIdx = messages.indexOf(opts.sessionMsgRef);
    }
    if (targetIdx === -1 && opts.sessionMsgId) {
      targetIdx = messages.findIndex((m) => m && m.id === opts.sessionMsgId);
    }
    if (targetIdx === -1 && opts.botMsgId && doc) {
      const el = doc.getElementById(opts.botMsgId);
      const sid = el?.dataset?.sessionMsgId;
      if (sid) {
        targetIdx = messages.findIndex((m) => m && m.id === sid);
      }
    }
    if (targetIdx === -1 && messages.length > 0 && !opts.botMsgId) {
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messages[i] && messages[i].role === "assistant") {
          targetIdx = i;
          break;
        }
      }
    }

    const targetRecord = targetIdx >= 0 ? messages[targetIdx] : opts.sessionMsgRef || null;
    const targetMsgId = targetRecord ? h.ensureMessageId(targetRecord) : opts.sessionMsgId || "";

    let userIdx = -1;
    const searchStart = targetIdx > 0 ? targetIdx - 1 : messages.length - 1;
    for (let i = searchStart; i >= 0; i--) {
      if (messages[i] && messages[i].role === "user") {
        userIdx = i;
        break;
      }
    }
    const userRecord = userIdx >= 0 ? messages[userIdx] : null;
    const promptToSend =
      promptHint || (targetRecord && targetRecord.userPrompt) || (userRecord && userRecord.text) || lastSentPrompt;

    if (!promptToSend) {
      if (typeof h.showToast === "function") {
        h.showToast("No previous instruction to regenerate", "info");
      }
      return;
    }

    const historyCutoff = userIdx >= 0 ? userIdx : targetIdx >= 0 ? targetIdx : messages.length;
    const effectiveHistory = h.buildCleanHistoryFromMessages(messages, historyCutoff);
    const attachments = userRecord && Array.isArray(userRecord.attachments) ? userRecord.attachments : [];
    const isTeam =
      typeof opts.isTeam === "boolean"
        ? opts.isTeam
        : !!(targetRecord && targetRecord.is_team) || !!(toggleTeamMode && toggleTeamMode.checked);

    let botMsgId = opts.botMsgId || "";
    let botMsgEl = botMsgId && doc ? doc.getElementById(botMsgId) : null;
    if (!botMsgEl && targetMsgId && messagesList) {
      botMsgEl = messagesList.querySelector(`.message.assistant[data-session-msg-id="${targetMsgId}"]`);
      if (botMsgEl) {
        if (!botMsgEl.id) botMsgEl.id = "msg-" + Date.now();
        botMsgId = botMsgEl.id;
      }
    }
    if (!botMsgEl && messagesList) {
      const allBotEls = messagesList.querySelectorAll(".message.assistant:not(.welcome)");
      if (allBotEls.length > 0) {
        botMsgEl = allBotEls[allBotEls.length - 1];
        if (!botMsgEl.id) botMsgEl.id = "msg-" + Date.now();
        botMsgId = botMsgEl.id;
      }
    }

    const normalizeDagId = (val) => (typeof val === "string" ? val.trim() : "");
    const hasMatchingDagState =
      typeof activeDagState === "object" &&
      activeDagState !== null &&
      Boolean(activeSessionId) &&
      activeDagState.sessionId === activeSessionId;
    const activeDagPath =
      hasMatchingDagState && Array.isArray(activeDagState.activePath) ? activeDagState.activePath : [];

    let parentTurnId =
      normalizeDagId(opts.parentTurnId) ||
      normalizeDagId(botMsgEl?.getAttribute?.("data-parent-turn-id")) ||
      normalizeDagId(targetRecord?.parent_turn_id) ||
      normalizeDagId(userRecord?.turn_id);

    let matchedDagNode = null;
    if (!parentTurnId && activeDagPath.length > 0) {
      const targetTurnId =
        normalizeDagId(botMsgEl?.getAttribute?.("data-turn-id")) || normalizeDagId(targetRecord?.turn_id);
      if (targetTurnId) {
        const dagTargetIdx = activeDagPath.findIndex((n) => n && normalizeDagId(n.turn_id) === targetTurnId);
        if (dagTargetIdx >= 0) {
          matchedDagNode = activeDagPath[dagTargetIdx];
          parentTurnId = normalizeDagId(matchedDagNode.parent_turn_id);
          if (!parentTurnId) {
            for (let i = dagTargetIdx - 1; i >= 0; i--) {
              if (activeDagPath[i] && activeDagPath[i].role === "user" && normalizeDagId(activeDagPath[i].turn_id)) {
                parentTurnId = normalizeDagId(activeDagPath[i].turn_id);
                break;
              }
            }
          }
        }
      }
      if (!parentTurnId) {
        const expectedPrompt = String((userRecord && userRecord.text) || promptToSend || "").trim();
        if (expectedPrompt) {
          for (let i = activeDagPath.length - 1; i >= 0; i--) {
            const node = activeDagPath[i];
            if (
              node &&
              node.role === "user" &&
              normalizeDagId(node.turn_id) &&
              String(node.content || "").trim() === expectedPrompt
            ) {
              matchedDagNode = node;
              parentTurnId = normalizeDagId(node.turn_id);
              break;
            }
          }
        }
      }
    }

    const topicId =
      normalizeDagId(opts.topicId) ||
      normalizeDagId(targetRecord?.topic_id) ||
      normalizeDagId(userRecord?.topic_id) ||
      normalizeDagId(matchedDagNode?.topic_id) ||
      (hasMatchingDagState ? normalizeDagId(activeDagState.activeTopicId) : "");

    if (botMsgEl) {
      h.resetAssistantBubbleToLoading(botMsgId, isTeam);
    } else {
      botMsgId = "msg-" + Date.now();
      h.appendAssistantPlaceholder(botMsgId, isTeam);
    }

    const dispatchOptions = {
      isRegenerate: true,
      regenerate: true,
      targetSessionId: activeSessionId,
      targetMsgRef: targetRecord,
      targetMsgId: targetMsgId,
      effectiveHistory,
    };
    if (parentTurnId) {
      dispatchOptions.hasExplicitParent = true;
      dispatchOptions.parentTurnId = parentTurnId;
    }
    if (topicId) {
      dispatchOptions.topicId = topicId;
    }

    if (typeof h.setLastSentPrompt === "function") {
      h.setLastSentPrompt(promptToSend);
    } else if ("lastSentPrompt" in h) {
      h.lastSentPrompt = promptToSend;
    }
    const dispatchFn = typeof h.dispatchChatRequest === "function" ? h.dispatchChatRequest : null;
    if (dispatchFn) {
      dispatchFn(promptToSend, botMsgId, attachments, userRecord, isTeam, dispatchOptions);
    } else {
      dispatchChatRequest(promptToSend, botMsgId, attachments, userRecord, isTeam, dispatchOptions, h);
    }
  }

  return {
    bindHost,
    hasPersistedBackendDagContext,
    dispatchChatRequest,
    regeneratePrompt,
  };
});
