// HUGUR Studio ES Module: chat/chat_setup.js
import { unarchiveChatSession } from "./archiving.js";
import { buildHeuristicChatTitle, isSessionGenerating, saveChatSessions } from "./bulk_select.js";
import {
  compareMode,
  dispatchCompareChatRequest,
  setupPromptsDrawer,
  validateBeforeChatSubmit,
} from "./compare.js";
import {
  __set_lastSentPrompt,
  activeSessionId,
  confirmLeaveTemporaryChatIfNeeded,
  createNewTemporaryChatSession,
  discardTemporarySession,
  ensureMessageId,
} from "./dag_branches.js";
import { dispatchChatRequest } from "./dispatcher.js";
import {
  __set_currentChatAttachments,
  abortPendingFollowupRequest,
  activeFollowupGhostText,
  activeRagCollectionIds,
  chatAutocompleteController,
  clearFollowupGhostText,
  clearRenderedFollowupChips,
  currentChatAttachments,
  getFollowUpPrefs,
  getPendingAttachmentWaitLabel,
  hasPendingAttachmentParses,
  parseAndAddAttachment,
  renderChatAttachmentsTray,
  savePinnedChatAttachments,
  setupContextAutocomplete,
  setupMentionAutocomplete,
  setupPcControlBar,
  setupSlashCommands,
  syncAttachmentSendGuardState,
  syncComposerFollowupGhost,
} from "./followups.js";
import { stopCurrentChatGeneration } from "./generation.js";
import { chatSessions, ensureChatHistoryReady, initChatHistory } from "./history_db.js";
import { initChatParamsInspector } from "./inference_params.js";
import {
  __set_chatHistory,
  activateProject,
  activeProjectPath,
  appendAssistantPlaceholder,
  appendUserMessage,
  chatHistory,
  enterUserMessageEditMode,
  updateAssistantMessage,
} from "./renderer.js";
import { renderChatHistorySidebar } from "./sidebar_render.js";
import { initAudioSettings, initLocalVoiceDictation } from "./voice_dictation.js";
import {
  btnAttachFile,
  btnClearChatProj,
  btnSend,
  chatDropOverlay,
  chatFileInput,
  chatForm,
  chatInput,
  contextMentionsPopup,
  currentChatTitle,
  mentionAgentsPopup,
  messagesList,
  slashCommandsPopup,
  teamTaskInput,
  toggleFactcheck,
  toggleInternet,
} from "../client/bridge.js";
import {
  KEYBOARD_SHORTCUTS,
  clearChatDraft,
  isVisionModelName,
  resizeChatInput,
  setChatDraft,
  showToast,
  switchTab,
  updateAttachmentCapabilities,
  updateChatPlaceholderForActiveModel,
} from "../client/lifecycle.js";
import { activeModel } from "../models/hardware_fit.js";
import { initSkillDistillModal, openSkillDistillModal } from "../office/virtual_office.js";
import { buildStarterCardsHtml } from "../projects/workspace_providers.js";
import { uiActionHandlers } from "../state/store.js";

export let isChatInputComposing = false;

export function setupChat() {
  initChatHistory();
  initChatParamsInspector();
  initLocalVoiceDictation();
  initAudioSettings();
  setupSlashCommands();
  setupPromptsDrawer();
  setupMentionAutocomplete();
  setupContextAutocomplete();
  setupPcControlBar();
  initSkillDistillModal();
  updateChatPlaceholderForActiveModel();
  updateAttachmentCapabilities();

  const btnDistillSession = document.getElementById("btn-distill-chat-session");
  if (btnDistillSession) {
    btnDistillSession.addEventListener("click", () => {
      if (!Array.isArray(chatHistory) || chatHistory.length < 2) {
        showToast("Have at least one completed workflow turn in this chat before distilling a session skill.", "info", "Nothing to Distill");
        return;
      }
      openSkillDistillModal({
        history: chatHistory,
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
      });
    });
  }

  // Attach File Button & File Input
  if (btnAttachFile && chatFileInput) {
    btnAttachFile.addEventListener("click", () => {
      updateAttachmentCapabilities();
      chatFileInput.click();
    });
    chatFileInput.addEventListener("change", async (e) => {
      if (e.target.files && e.target.files.length > 0) {
        for (const file of e.target.files) {
          await parseAndAddAttachment(file);
        }
        chatFileInput.value = "";
      }
    });
  }

  // Drag and Drop Overlay on Chat Container
  const chatContainer = document.querySelector(".chat-container");
  if (chatContainer && chatDropOverlay) {
    let dragCounter = 0;
    chatContainer.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragCounter++;
      chatDropOverlay.classList.remove("hidden");
    });
    chatContainer.addEventListener("dragover", (e) => {
      e.preventDefault();
    });
    chatContainer.addEventListener("dragleave", (e) => {
      e.preventDefault();
      dragCounter--;
      if (dragCounter <= 0) {
        dragCounter = 0;
        chatDropOverlay.classList.add("hidden");
      }
    });
    chatContainer.addEventListener("drop", async (e) => {
      e.preventDefault();
      dragCounter = 0;
      chatDropOverlay.classList.add("hidden");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        for (const file of e.dataTransfer.files) {
          await parseAndAddAttachment(file, "dropped");
        }
      }
    });
  }

  // Clipboard Paste Handler (Screenshots & Files via Ctrl+V)
  const handleChatPaste = async (e) => {
    if (!e || e.__hugurPasteHandled) return;
    const cd = e.clipboardData || window.clipboardData;
    if (!cd) return;

    const pastedFiles = [];
    if (cd.items && cd.items.length > 0) {
      for (const item of Array.from(cd.items)) {
        if (item.kind === "file") {
          const f = item.getAsFile();
          if (f) pastedFiles.push(f);
        }
      }
    } else if (cd.files && cd.files.length > 0) {
      for (const f of Array.from(cd.files)) {
        if (f) pastedFiles.push(f);
      }
    }

    if (pastedFiles.length === 0) return;
    e.__hugurPasteHandled = true;
    e.preventDefault();

    const now = new Date();
    const stamp = [
      String(now.getHours()).padStart(2, "0"),
      String(now.getMinutes()).padStart(2, "0"),
      String(now.getSeconds()).padStart(2, "0"),
    ].join("");

    for (let i = 0; i < pastedFiles.length; i++) {
      const rawFile = pastedFiles[i];
      const mime = String(rawFile.type || "").toLowerCase();
      const origName = (rawFile.name || "").trim();
      const isGenericName = !origName || /^image\.(png|jpe?g|webp|gif|bmp)$/i.test(origName) || origName === "blob";
      let finalFile = rawFile;
      if (mime.startsWith("image/") && isGenericName) {
        const ext = mime.includes("jpeg") ? "jpg" : (mime.split("/")[1] || "png").replace(/[^a-z0-9]/g, "");
        const suffix = pastedFiles.length > 1 ? `-${i + 1}` : "";
        const friendlyName = `pasted-screenshot-${stamp}${suffix}.${ext || "png"}`;
        try {
          finalFile = new File([rawFile], friendlyName, { type: rawFile.type || "image/png" });
        } catch {
          // Fallback if File constructor is unavailable in older WebViews
          finalFile = rawFile;
        }
      }
      await parseAndAddAttachment(finalFile, { source: "paste" });
    }
  };

  if (chatInput) {
    chatInput.addEventListener("paste", handleChatPaste);
  }
  if (chatContainer) {
    chatContainer.addEventListener("paste", handleChatPaste);
  }

  // Direct click interceptor on Send/Stop button for instant per-session cancellation
  btnSend.addEventListener("click", (e) => {
    if (isSessionGenerating(activeSessionId)) {
      e.preventDefault();
      e.stopPropagation();
      stopCurrentChatGeneration();
    }
  });

  chatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await ensureChatHistoryReady();
    if (isSessionGenerating(activeSessionId)) {
      stopCurrentChatGeneration();
      return;
    }
    if (typeof hasPendingAttachmentParses === "function" && hasPendingAttachmentParses()) {
      const waitLabel = getPendingAttachmentWaitLabel();
      syncAttachmentSendGuardState({ announce: true, force: true });
      if (typeof showToast === "function" && waitLabel) {
        showToast(waitLabel, "info");
      }
      return;
    }
    if (chatAutocompleteController.isAnyOpen()) {
      chatAutocompleteController.closeAll();
    }
    const prompt = chatInput.value.trim();
    if (!prompt && currentChatAttachments.length === 0 && activeRagCollectionIds.length === 0) return;

    // Intercept client-side interactive slash commands
    const lowerPrompt = prompt.toLowerCase();
    if (lowerPrompt === "/clear") {
      __set_chatHistory([]);
      const actSession = chatSessions.find(s => s.id === activeSessionId);
      if (actSession) {
        actSession.messages = [];
        actSession._messagesLoaded = true;
        actSession.updatedAt = new Date().toISOString();
        saveChatSessions(activeSessionId);
      }
      if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
        window.HugurOpenUIHost.unmountContainer(messagesList);
      }
      messagesList.innerHTML = `
        <div class="message assistant welcome">
          <div class="msg-header">
            <span class="avatar-badge">HUGUR</span>
            <span class="msg-author">HUGUR Studio Assistant</span>
            <span class="msg-time">Just now</span>
          </div>
          <div class="msg-body">
            <p>Conversation cleared. Ready for your next instruction!</p>
          </div>
        </div>
        ${typeof buildStarterCardsHtml === "function" ? buildStarterCardsHtml() : ""}
      `;
      chatInput.value = "";
      showToast("Conversation cleared", "info");
      return;
    }
    if (lowerPrompt === "/temporary" || lowerPrompt === "/temp") {
      chatInput.value = "";
      if (!(await confirmLeaveTemporaryChatIfNeeded())) return;
      const prevTemp = chatSessions.find((s) => s.id === activeSessionId && s.ephemeral);
      if (prevTemp) discardTemporarySession(prevTemp.id);
      createNewTemporaryChatSession(true);
      showToast("Started Temporary Chat (not saved to history or memory)", "info", "Temporary Chat");
      return;
    }
    if (lowerPrompt === "/team") {
      chatInput.value = "";
      switchTab("cowork");
      uiActionHandlers.switchCoworkSubnav?.("sessions");
      if (typeof uiActionHandlers.setCoworkRunMode === "function") uiActionHandlers.setCoworkRunMode("team");
      setTimeout(() => teamTaskInput?.focus(), 60);
      return;
    }
    if (lowerPrompt === "/antigravity" || lowerPrompt === "/supervisor") {
      chatInput.value = "";
      switchTab("antigravity");
      setTimeout(() => teamTaskInput?.focus(), 60);
      return;
    }
    if (lowerPrompt === "/internet" || lowerPrompt === "/internet on" || lowerPrompt === "/internet off") {
      const val = lowerPrompt === "/internet" ? !toggleInternet.checked : lowerPrompt.endsWith("on");
      toggleInternet.checked = val;
      toggleInternet.dispatchEvent(new Event("change"));
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/factcheck" || lowerPrompt === "/factcheck on" || lowerPrompt === "/factcheck off") {
      const val = lowerPrompt === "/factcheck" ? !toggleFactcheck.checked : lowerPrompt.endsWith("on");
      toggleFactcheck.checked = val;
      toggleFactcheck.dispatchEvent(new Event("change"));
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/deep" || lowerPrompt === "/deep on" || lowerPrompt === "/deep off") {
      const chkDeep = document.getElementById("chk-deep-think-mode");
      if (chkDeep) {
        const val = lowerPrompt === "/deep" ? !chkDeep.checked : lowerPrompt.endsWith("on");
        chkDeep.checked = val;
        chkDeep.dispatchEvent(new Event("change"));
        showToast(`Deep Think mode ${chkDeep.checked ? "enabled" : "disabled"}`, "info");
      }
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/council" || lowerPrompt === "/council on" || lowerPrompt === "/council off") {
      const chkCouncil = document.getElementById("chk-chat-council-mode");
      if (chkCouncil) {
        const val = lowerPrompt === "/council" ? !chkCouncil.checked : lowerPrompt.endsWith("on");
        chkCouncil.checked = val;
        chkCouncil.dispatchEvent(new Event("change"));
        showToast(`Model Council mode ${chkCouncil.checked ? "enabled" : "disabled"}`, "info");
      }
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/desktop" || lowerPrompt === "/desktop on" || lowerPrompt === "/desktop off") {
      const chkPc = document.getElementById("chk-pc-control-mode");
      if (chkPc) {
        const val = lowerPrompt === "/desktop" ? !chkPc.checked : lowerPrompt.endsWith("on");
        chkPc.checked = val;
        chkPc.dispatchEvent(new Event("change"));
      }
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/mcp" || lowerPrompt === "/plugins" || lowerPrompt === "/skills") {
      switchTab("skills");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/models") {
      switchTab("models");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/settings") {
      switchTab("settings");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/search" || lowerPrompt === "/web") {
      chatInput.value = "/web ";
      chatInput.focus();
      showToast("Type a query after /web (e.g. /web Python 3.14 features) and press Enter.", "info", "Web Grounding");
      return;
    }
    if (lowerPrompt === "/tools") {
      switchTab("settings");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/humanize" || lowerPrompt === "/humanizer" || lowerPrompt === "/detector") {
      switchTab("humanizer");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/projects") {
      switchTab("projects");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/image" || lowerPrompt === "/img") {
      chatInput.value = "";
      appendUserMessage(prompt);
      const botId = "msg-" + Date.now();
      appendAssistantPlaceholder(botId, false);
      const isVision = isVisionModelName(activeModel);
      const modelNote = isVision
        ? `Currently active model **\`${activeModel}\`** is a **Vision Understanding model** (it inspects and analyzes uploaded images, but cannot synthesize new images).\n\n`
        : `Currently active model **\`${activeModel}\`** is a **Local Language model**.\n\n`;
      const imgHelpText = `### How to Generate AI Images with \`/image\`\n\n` +
        modelNote +
        `To generate photorealistic images:\n` +
        `1. Provide a descriptive prompt with the command:\n` +
        `   \`\`\`text\n` +
        `   /image a majestic tree in a misty forest at dawn, cinematic lighting\n` +
        `   \`\`\`\n` +
        `2. Enable an Image Generator:\n` +
        `   - **Local Models:** Install **\`sd-turbo\`** or **\`stable-diffusion-v1-5\`** from the Local AI Models tab.\n` +
        `   - **Cloud AI:** Connect **Google Imagen 3** (via Gemini key) or **OpenAI DALL-E 3** in Settings & 3rd-Party Cloud AI.\n\n` +
        `*Tip:* To inspect or ask questions about an existing image using **${activeModel}**, attach the image file using the attach button and type your question!`;
      updateAssistantMessage(botId, imgHelpText, null, []);
      return;
    }
    if (lowerPrompt === "/help") {
      chatInput.value = "";
      resizeChatInput();
      clearChatDraft(activeSessionId);
      appendUserMessage("/help");
      const botId = "msg-" + Date.now();
      appendAssistantPlaceholder(botId, false);
      const shortcutsMd = KEYBOARD_SHORTCUTS.map((s) => `- \`${s.keys}\` : ${s.desc}`).join("\n");
      const helpText = `### Available Slash Commands\n\n` +
        `- \`/mail <to/topic>\` : Draft email & open Gmail/Outlook compose with Subject and Body\n` +
        `- \`/youtube <query>\` or \`/yt\` : Search or play video/music on YouTube in browser\n` +
        `- \`/open <app/site/folder>\` : Safely launch apps, shortcuts, or folders\n` +
        `- \`/whatsapp\` / \`/telegram\` : Draft and stage messages safely with approval\n` +
        `- \`/internet [on|off]\` : Toggle real-time web grounding and RAG\n` +
        `- \`/factcheck [on|off]\` : Toggle automated claim verification and audit engine\n` +
        `- \`/team\` / \`/swarm <goal>\` : Open AI Team Cowork Run Composer or dispatch autonomous swarm\n` +
        `- \`/deep <prompt>\` / \`/tot <goal>\` : Run deep reasoning or Tree-of-Thoughts exploration\n` +
        `- \`/ps <cmd>\` / \`/cmd <cmd>\` : Run PowerShell or CMD terminal commands safely\n` +
        `- \`/wifi\` / \`/doctor\` / \`/disk\` / \`/time\` : Live PC telemetry & hardware diagnostics\n` +
        `- \`/image <prompt>\` : Synthesize image with Local FLUX/SD or Cloud Imagen/DALL-E\n` +
        `- \`/weather [city]\` : Fetch live real-time Open-Meteo weather forecast\n` +
        `- \`/web <query>\` : Search Wikipedia & DuckDuckGo with live web citations\n` +
        `- \`/mcp\`, \`/models\`, \`/projects\`, \`/clear\` : Navigate tools or clear chat\n\n` +
        `### Keyboard Shortcuts\n\n` +
        `${shortcutsMd}\n\n` +
        `*Tip:* Type \`/\` to pick a command with \`Tab\`/\`Enter\`, or press \`Ctrl+K\` to open the Command Palette!`;
      updateAssistantMessage(botId, helpText, null, []);
      return;
    }

    const isTeam = false;

    if (isSessionGenerating(activeSessionId)) {
      stopCurrentChatGeneration();
      return;
    }

    const preSendCheck =
      typeof validateBeforeChatSubmit === "function"
        ? validateBeforeChatSubmit({ isTeam })
        : { ok: true };
    if (!preSendCheck.ok) {
      return;
    }

    const promptToSend = prompt || "Please analyze and summarize the attached document(s).";
    const sentAttachments = [...currentChatAttachments];
    // Keep pinned document attachments active across turns; clear one-shot images only
    __set_currentChatAttachments(currentChatAttachments.filter(att => att && !att.image_base64));
    savePinnedChatAttachments();
    renderChatAttachmentsTray();

    abortPendingFollowupRequest();
    clearFollowupGhostText();
    clearRenderedFollowupChips();

    __set_lastSentPrompt(promptToSend);
    chatInput.value = "";
    resizeChatInput();
    clearChatDraft(activeSessionId);

    const activeArchivedSession = Array.isArray(chatSessions)
      ? chatSessions.find((s) => s && s.id === activeSessionId && !s.ephemeral && s.archived)
      : null;
    if (activeArchivedSession && typeof unarchiveChatSession === "function") {
      await unarchiveChatSession(activeArchivedSession.id, null, { silentToast: true });
      if (typeof showToast === "function") {
        showToast(`Restored "${activeArchivedSession.title || "Conversation"}" to Saved Chats`, "info");
      }
    }

    const userMsgEl = appendUserMessage(promptToSend, sentAttachments);

    const userMsgRecord = {
      role: "user",
      text: promptToSend,
      attachments: sentAttachments,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    };
    if (typeof ensureMessageId === "function") {
      ensureMessageId(userMsgRecord);
    }
    if (userMsgEl && userMsgRecord.id) {
      userMsgEl.dataset.sessionMsgId = userMsgRecord.id;
    }

    // Save user message immediately to session so switching chats retains it
    let currentSession = chatSessions.find(s => s.id === activeSessionId);
    if (!currentSession) {
      currentSession = {
        id: activeSessionId || ("session_" + Date.now()),
        title: buildHeuristicChatTitle(promptToSend, 60, "New Conversation"),
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        pinned: false,
        titleEdited: false,
        messages: [],
        _messagesLoaded: true,
      };
      chatSessions.unshift(currentSession);
    }
    if (!Array.isArray(currentSession.messages)) {
      currentSession.messages = [];
    }
    currentSession._messagesLoaded = true;
    currentSession.messages.push(userMsgRecord);
    currentSession.updatedAt = new Date().toISOString();
    if (!currentSession.titleEdited && (currentSession.title === "New Conversation" || currentSession.messages.filter(m => m.role === 'user').length <= 1)) {
      currentSession.title = buildHeuristicChatTitle(promptToSend, 60, "Conversation");
      if (currentChatTitle) currentChatTitle.textContent = currentSession.title;
    }
    saveChatSessions(currentSession.id);
    renderChatHistorySidebar();

    if (compareMode && !isTeam) {
      await dispatchCompareChatRequest(promptToSend, sentAttachments, userMsgRecord);
      return;
    }

    const botMsgId = "msg-" + Date.now();
    appendAssistantPlaceholder(botMsgId, isTeam);

    const _dispatchChatReq =
      typeof navigator !== "undefined" &&
      navigator.webdriver === true &&
      typeof globalThis.dispatchChatRequest === "function"
        ? globalThis.dispatchChatRequest
        : dispatchChatRequest;
    await _dispatchChatReq(promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam);
  });

  chatInput.addEventListener("compositionstart", () => {
    isChatInputComposing = true;
    syncComposerFollowupGhost();
  });
  chatInput.addEventListener("compositionend", () => {
    isChatInputComposing = false;
    syncComposerFollowupGhost();
  });

  chatInput.addEventListener("keydown", (e) => {
    const slashOpen = slashCommandsPopup && !slashCommandsPopup.classList.contains("hidden");
    const mentionOpen = mentionAgentsPopup && !mentionAgentsPopup.classList.contains("hidden");
    const contextOpen = contextMentionsPopup && !contextMentionsPopup.classList.contains("hidden");
    if (slashOpen || mentionOpen || contextOpen) return;
    const isRecording = Boolean(chatForm && chatForm.classList.contains("is-recording"));
    const isGenerating = typeof isSessionGenerating === "function" && isSessionGenerating(activeSessionId);
    const canActOnFollowupGhost = Boolean(
      !e.shiftKey &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      !e.isComposing &&
      !isChatInputComposing &&
      chatInput.value === "" &&
      activeFollowupGhostText &&
      getFollowUpPrefs().autoGenerate &&
      !isRecording &&
      !isGenerating
    );
    if (e.key === "ArrowRight" && canActOnFollowupGhost) {
      e.preventDefault();
      const acceptedGhostText = activeFollowupGhostText;
      clearFollowupGhostText();
      chatInput.value = acceptedGhostText;
      resizeChatInput();
      setChatDraft(activeSessionId, chatInput.value);
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
      if (window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
        window.HugurA11y.announceStatus("Follow-up suggestion inserted into composer.");
      }
      return;
    }
    if (e.key === "Escape" && canActOnFollowupGhost) {
      e.preventDefault();
      e.stopPropagation();
      clearFollowupGhostText();
      if (window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
        window.HugurA11y.announceStatus("Follow-up suggestion dismissed.");
      }
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      chatForm.dispatchEvent(new Event("submit"));
    } else if (e.key === "ArrowUp" && chatInput.value === "") {
      const userMsgs = messagesList.querySelectorAll(".message.user");
      if (userMsgs.length > 0) {
        const lastUserMsg = userMsgs[userMsgs.length - 1];
        e.preventDefault();
        enterUserMessageEditMode(lastUserMsg);
      }
    }
  });

  if (btnClearChatProj) {
    btnClearChatProj.addEventListener("click", () => {
      activateProject("");
    });
  }
}

// Cross-module state setters
export function __set_isChatInputComposing(next) {
  isChatInputComposing = next;
  return isChatInputComposing;
}
