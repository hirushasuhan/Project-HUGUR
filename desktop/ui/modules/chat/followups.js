// HUGUR Studio ES Module: chat/followups.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// -----------------------------------------------------------------------------
// Async Follow-Up Suggestions & Composer Tab Ghost Text
// -----------------------------------------------------------------------------

export const FOLLOWUP_PREF_KEYS = {
  autoGenerate: "hugur_auto_followups",
  keepInChat: "hugur_keep_followups",
  insertOnClick: "hugur_insert_followup",
  model: "hugur_followup_model",
};

let activeFollowupAbortController = null;
let activeFollowupRequestSeq = 0;
let activeFollowupGhostText = "";

export function getFollowUpPrefs() {
  let autoGenerate = true;
  let keepInChat = false;
  let insertOnClick = false;
  let model = "";
  try {
    const rawAuto = localStorage.getItem(FOLLOWUP_PREF_KEYS.autoGenerate);
    autoGenerate = rawAuto === null ? true : rawAuto !== "0";
    keepInChat = localStorage.getItem(FOLLOWUP_PREF_KEYS.keepInChat) === "1";
    insertOnClick = localStorage.getItem(FOLLOWUP_PREF_KEYS.insertOnClick) === "1";
    model = String(localStorage.getItem(FOLLOWUP_PREF_KEYS.model) || "").trim();
  } catch (_) {}
  const chkAuto = document.getElementById("chk-auto-followups");
  const chkKeep = document.getElementById("chk-keep-followups");
  const chkInsert = document.getElementById("chk-insert-followup");
  const selModel = document.getElementById("select-followup-model");
  if (chkAuto) autoGenerate = !!chkAuto.checked;
  if (chkKeep) keepInChat = !!chkKeep.checked;
  if (chkInsert) insertOnClick = !!chkInsert.checked;
  if (selModel) model = String(selModel.value || "").trim();
  return { autoGenerate, keepInChat, insertOnClick, model };
}

export function abortPendingFollowupRequest() {
  activeFollowupRequestSeq += 1;
  if (activeFollowupAbortController) {
    try {
      activeFollowupAbortController.abort();
    } catch (_) {}
    activeFollowupAbortController = null;
  }
}

let isChatInputComposing = false;

export function syncComposerFollowupGhost() {
  const ghostEl = document.getElementById("chat-followup-ghost");
  const ghostTextEl = document.getElementById("chat-followup-ghost-text");
  const ghostHintEl = document.getElementById("chat-followup-ghost-hint");
  if (!ghostEl || !ghostTextEl || !chatInput) return;

  const GHOST_HINT_ID = "chat-followup-ghost-hint";
  const prefs = getFollowUpPrefs();
  const slashOpen = Boolean(slashCommandsPopup && !slashCommandsPopup.classList.contains("hidden"));
  const mentionOpen = Boolean(mentionAgentsPopup && !mentionAgentsPopup.classList.contains("hidden"));
  const contextOpen = Boolean(contextMentionsPopup && !contextMentionsPopup.classList.contains("hidden"));
  const isRecording = Boolean(chatForm && chatForm.classList.contains("is-recording"));
  const isGenerating = typeof isSessionGenerating === "function" && isSessionGenerating(activeSessionId);
  const canShow = Boolean(
    prefs.autoGenerate &&
    activeFollowupGhostText &&
    chatInput.value === "" &&
    !isChatInputComposing &&
    !slashOpen &&
    !mentionOpen &&
    !contextOpen &&
    !isRecording &&
    !isGenerating
  );

  if (canShow) {
    ghostTextEl.textContent = activeFollowupGhostText;
    ghostEl.classList.remove("hidden");
    chatInput.classList.add("has-followup-ghost");
    if (ghostHintEl) {
      ghostHintEl.textContent = `Suggested follow-up: ${activeFollowupGhostText}. Press Right Arrow to insert or Escape to dismiss.`;
      const describedByTokens = String(chatInput.getAttribute("aria-describedby") || "")
        .split(/\s+/)
        .filter(Boolean);
      if (!describedByTokens.includes(GHOST_HINT_ID)) {
        describedByTokens.push(GHOST_HINT_ID);
        chatInput.setAttribute("aria-describedby", describedByTokens.join(" "));
      }
    }
  } else {
    ghostTextEl.textContent = "";
    ghostEl.classList.add("hidden");
    chatInput.classList.remove("has-followup-ghost");
    if (ghostHintEl) {
      ghostHintEl.textContent = "";
    }
    const remainingTokens = String(chatInput.getAttribute("aria-describedby") || "")
      .split(/\s+/)
      .filter((token) => token && token !== GHOST_HINT_ID);
    if (remainingTokens.length > 0) {
      chatInput.setAttribute("aria-describedby", remainingTokens.join(" "));
    } else {
      chatInput.removeAttribute("aria-describedby");
    }
  }
}

export function setComposerFollowupGhostText(text) {
  activeFollowupGhostText = String(text || "").trim();
  syncComposerFollowupGhost();
}

export function clearFollowupGhostText() {
  activeFollowupGhostText = "";
  syncComposerFollowupGhost();
}

export function clearRenderedFollowupChips({ force = false } = {}) {
  if (!messagesList) return;
  if (!force && getFollowUpPrefs().keepInChat) return;
  messagesList.querySelectorAll(".msg-followups-row").forEach((el) => el.remove());
}

export function buildFollowupChipsHtml(followUps) {
  if (!Array.isArray(followUps) || followUps.length === 0) return "";
  const clean = followUps
    .map((item) => String(item || "").trim())
    .filter(Boolean)
    .slice(0, 4);
  if (!clean.length) return "";
  const buttons = clean
    .map(
      (promptText) => `
      <button type="button" class="followup-chip-btn" data-followup-prompt="${escapeHtml(promptText)}" title="${escapeHtml(promptText)}">
        <span class="followup-chip-text">${escapeHtml(promptText)}</span>
        <svg class="followup-chip-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <line x1="5" y1="12" x2="19" y2="12"></line>
          <polyline points="12 5 19 12 12 19"></polyline>
        </svg>
      </button>`
    )
    .join("");
  return `<div class="msg-followups-row" role="group" aria-label="Suggested follow-up prompts">${buttons}</div>`;
}

export function handleFollowupChipClick(promptText) {
  const clean = String(promptText || "").trim();
  if (!clean || !chatInput) return;
  const prefs = getFollowUpPrefs();
  clearFollowupGhostText();

  if (prefs.insertOnClick) {
    chatInput.value = clean;
    resizeChatInput();
    setChatDraft(activeSessionId, clean);
    chatInput.focus();
    chatInput.setSelectionRange(clean.length, clean.length);
    syncComposerFollowupGhost();
    return;
  }

  if (typeof isSessionGenerating === "function" && isSessionGenerating(activeSessionId)) {
    return;
  }
  chatInput.value = clean;
  resizeChatInput();
  if (chatForm) {
    chatForm.dispatchEvent(new Event("submit"));
  }
}

export function attachFollowupChipHandlers(container) {
  if (!container) return;
  container.querySelectorAll(".followup-chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const promptText = btn.getAttribute("data-followup-prompt") || "";
      handleFollowupChipClick(promptText);
    });
  });
}

export function renderFollowupChipsForMessageEl(msgEl, followUps) {
  if (!msgEl || !Array.isArray(followUps) || followUps.length === 0) return;
  if (!getFollowUpPrefs().autoGenerate) return;
  const body = msgEl.querySelector(".msg-body");
  if (!body) return;
  const existing = body.querySelector(".msg-followups-row");
  if (existing) existing.remove();
  const chipsHtml = buildFollowupChipsHtml(followUps);
  if (!chipsHtml) return;
  const footer = body.querySelector(".msg-footer-actions");
  if (footer) {
    footer.insertAdjacentHTML("afterend", chipsHtml);
  } else {
    body.insertAdjacentHTML("beforeend", chipsHtml);
  }
  const row = body.querySelector(".msg-followups-row");
  attachFollowupChipHandlers(row);
  if (typeof isMessagesListSticky !== "undefined" && isMessagesListSticky) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else if (messagesList) {
      messagesList.scrollTop = 1e9;
    }
  }
}

export function populateFollowUpModelSelector(models) {
  const sel = document.getElementById("select-followup-model");
  if (!sel) return;
  let savedVal = "";
  try {
    savedVal = String(localStorage.getItem(FOLLOWUP_PREF_KEYS.model) || "").trim();
  } catch (_) {}
  const prevVal = savedVal || sel.value || "";
  sel.innerHTML = "";
  const optAuto = document.createElement("option");
  optAuto.value = "";
  optAuto.textContent = "Same as Chat";
  sel.appendChild(optAuto);

  const seen = new Set();
  (Array.isArray(models) ? models : []).forEach((m) => {
    const name = String((m && m.name) || "").trim();
    if (!name || seen.has(name)) return;
    seen.add(name);
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    sel.appendChild(opt);
  });

  if (prevVal && !seen.has(prevVal)) {
    const optSaved = document.createElement("option");
    optSaved.value = prevVal;
    optSaved.textContent = prevVal;
    sel.appendChild(optSaved);
  }
  sel.value = prevVal;
}

export async function requestAndRenderFollowups(targetSessionId, storedRecord, botMsgId, userPrompt) {
  const prefs = getFollowUpPrefs();
  if (!prefs.autoGenerate) return;
  if (!storedRecord || storedRecord.is_image || isErrorAssistantRecord(storedRecord)) return;
  const assistantText = String(storedRecord.text || "").trim();
  const cleanUserPrompt = String(userPrompt || storedRecord.userPrompt || "").trim();
  if (!assistantText || !cleanUserPrompt) return;
  if (activeSessionId !== targetSessionId) return;

  abortPendingFollowupRequest();
  const seq = activeFollowupRequestSeq;
  const controller = new AbortController();
  activeFollowupAbortController = controller;

  const modelToUse = prefs.model || storedRecord.model || activeModel || "";
  try {
    const resp = await fetch(`${API_BASE}/api/chat/followups`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_prompt: cleanUserPrompt,
        assistant_response: assistantText,
        model: modelToUse,
        max_suggestions: 4,
      }),
      signal: controller.signal,
    });
    if (!resp.ok) return;
    const data = await resp.json().catch(() => null);
    if (!data || !Array.isArray(data.follow_ups)) return;
    const followUps = data.follow_ups
      .map((s) => String(s || "").trim())
      .filter(Boolean)
      .slice(0, 4);
    if (!followUps.length) return;

    // Abort if superseded, user switched sessions, disabled feature, or started generating
    if (seq !== activeFollowupRequestSeq) return;
    if (!getFollowUpPrefs().autoGenerate) return;
    if (activeSessionId !== targetSessionId) return;
    if (typeof isSessionGenerating === "function" && isSessionGenerating(targetSessionId)) return;

    storedRecord.follow_ups = followUps;
    const activeVer = getActiveAssistantVersion(storedRecord);
    if (activeVer && activeVer !== storedRecord) {
      activeVer.follow_ups = followUps;
    }
    saveChatSessions(targetSessionId);

    let msgEl = botMsgId ? document.getElementById(botMsgId) : null;
    if (!msgEl && storedRecord.id && messagesList) {
      msgEl = messagesList.querySelector(`.message.assistant[data-session-msg-id="${storedRecord.id}"]`);
    }
    if (msgEl) {
      renderFollowupChipsForMessageEl(msgEl, followUps);
    }
    setComposerFollowupGhostText(followUps[0]);
  } catch (_) {
    // Fail silently on network errors, aborts, timeouts, or malformed JSON
  } finally {
    if (activeFollowupAbortController === controller) {
      activeFollowupAbortController = null;
    }
  }
}

export function setupPcControlBar() {
  const chkAutoFollowups = document.getElementById("chk-auto-followups");
  if (chkAutoFollowups) {
    const savedAuto = localStorage.getItem(FOLLOWUP_PREF_KEYS.autoGenerate);
    chkAutoFollowups.checked = savedAuto === null ? true : savedAuto !== "0";
    chkAutoFollowups.addEventListener("change", () => {
      const enabled = !!chkAutoFollowups.checked;
      localStorage.setItem(FOLLOWUP_PREF_KEYS.autoGenerate, enabled ? "1" : "0");
      if (!enabled) {
        abortPendingFollowupRequest();
        clearFollowupGhostText();
        clearRenderedFollowupChips({ force: true });
      } else {
        const curSes = chatSessions.find((s) => s.id === activeSessionId);
        if (curSes) loadSessionMessages(curSes);
      }
    });
  }

  const chkKeepFollowups = document.getElementById("chk-keep-followups");
  if (chkKeepFollowups) {
    chkKeepFollowups.checked = localStorage.getItem(FOLLOWUP_PREF_KEYS.keepInChat) === "1";
    chkKeepFollowups.addEventListener("change", () => {
      localStorage.setItem(FOLLOWUP_PREF_KEYS.keepInChat, chkKeepFollowups.checked ? "1" : "0");
    });
  }

  const chkInsertFollowup = document.getElementById("chk-insert-followup");
  if (chkInsertFollowup) {
    chkInsertFollowup.checked = localStorage.getItem(FOLLOWUP_PREF_KEYS.insertOnClick) === "1";
    chkInsertFollowup.addEventListener("change", () => {
      localStorage.setItem(FOLLOWUP_PREF_KEYS.insertOnClick, chkInsertFollowup.checked ? "1" : "0");
    });
  }

  const selFollowupModel = document.getElementById("select-followup-model");
  if (selFollowupModel) {
    const savedModel = localStorage.getItem(FOLLOWUP_PREF_KEYS.model) || "";
    if (savedModel) {
      populateFollowUpModelSelector(availableModels || []);
      selFollowupModel.value = savedModel;
    }
    selFollowupModel.addEventListener("change", () => {
      localStorage.setItem(FOLLOWUP_PREF_KEYS.model, String(selFollowupModel.value || "").trim());
    });
  }

  const chkCitations = document.getElementById("chk-show-citations");
  if (chkCitations) {
    const savedShow = localStorage.getItem("hugur_show_citations");
    const showCit = savedShow !== "0";
    chkCitations.checked = showCit;
    document.body.classList.toggle("hide-web-citations", !showCit);
    chkCitations.addEventListener("change", () => {
      const enabled = !!chkCitations.checked;
      localStorage.setItem("hugur_show_citations", enabled ? "1" : "0");
      document.body.classList.toggle("hide-web-citations", !enabled);
      showToast(enabled ? "Web Citations drawer enabled (collapsed until clicked)" : "Web Citations hidden in chat", "info");
    });
  }

  const selOpenUI = document.getElementById("select-openui-mode");
  if (selOpenUI) {
    const savedMode = localStorage.getItem("hugur_openui_mode") || "auto";
    if (["auto", "interactive", "markdown"].includes(savedMode)) {
      selOpenUI.value = savedMode;
    }
    selOpenUI.addEventListener("change", () => {
      const nextMode = selOpenUI.value || "auto";
      localStorage.setItem("hugur_openui_mode", nextMode);
      const labelMap = {
        auto: "UI Output: Auto (Charts, Forms & Tables when helpful)",
        interactive: "UI Output: Interactive OpenUI Mode",
        markdown: "UI Output: Plain Markdown / Text Only",
      };
      showToast(labelMap[nextMode] || `UI Output: ${nextMode}`, "info");
    });
  }

  const chkPc = document.getElementById("chk-pc-control-mode");
  const btnAbort = document.getElementById("btn-pc-abort");
  if (!chkPc) return;

  // Sync initial status from bridge
  fetch(`${API_BASE}/api/desktop/capabilities`)
    .then((r) => r.json())
    .then((d) => {
      if (d && d.success) {
        chkPc.checked = !!d.control_enabled;
        if (btnAbort) btnAbort.classList.toggle("hidden", !d.control_enabled);
        syncChatOptionsUI();
      }
    })
    .catch(() => {});

  chkPc.addEventListener("change", async () => {
    const wantOn = chkPc.checked;
    if (wantOn) {
      const ok = await showPaiConfirm({
        title: "Enable PC Control Mode",
        badge: "Desktop Control",
        badgeTone: "warn",
        message:
          "HUGUR Studio will be allowed to inspect Windows UI elements and control mouse/keyboard on your desktop.",
        safety:
          "Safety: Outbound Send actions always pause for Approve & Send, and moving your mouse to the top-left corner (0,0) triggers an immediate emergency stop.",
        confirmText: "Enable PC Control",
        cancelText: "Cancel",
      });
      if (!ok) {
        chkPc.checked = false;
        syncChatOptionsUI();
        return;
      }
    }
    try {
      const res = await fetch(`${API_BASE}/api/desktop/control_toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: wantOn, confirm: wantOn }),
      });
      const data = await res.json();
      if (data.success) {
        chkPc.checked = !!data.control_enabled;
        if (btnAbort) btnAbort.classList.toggle("hidden", !data.control_enabled);
        syncChatOptionsUI();
        showToast(
          data.control_enabled ? "PC Control Mode enabled (0,0 corner = Emergency Stop)" : "PC Control Mode disabled",
          data.control_enabled ? "info" : "success"
        );
      } else {
        chkPc.checked = !wantOn;
        syncChatOptionsUI();
        showToast(data.error || "Failed to toggle PC Control Mode", "error");
      }
    } catch (err) {
      chkPc.checked = !wantOn;
      syncChatOptionsUI();
      showToast(`PC Control error: ${err.message}`, "error");
    }
  });

  if (btnAbort) {
    btnAbort.addEventListener("click", async () => {
      try {
        await fetch(`${API_BASE}/api/desktop/abort`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        showToast("Emergency Stop signal sent to PC Automation.", "warning");
      } catch (_) {}
    });
  }
}

export const ZERO_ARG_SLASH_COMMANDS = new Set([
  "/clear", "/temporary", "/temp", "/team", "/supervisor", "/antigravity",
  "/internet on", "/internet off", "/factcheck on", "/factcheck off",
  "/mcp", "/plugins", "/skills", "/models", "/settings",
  "/search", "/web", "/tools", "/humanize", "/humanizer", "/detector",
  "/projects", "/help", "/wifi", "/doctor", "/disk", "/network",
  "/battery", "/processes", "/time", "/github status", "/ci", "/pr",
  "/deps", "/release-radar", "/scope"
]);

export class ChatAutocompleteController {
  constructor(inputEl, statusEl) {
    this.inputEl = inputEl;
    this.statusEl = statusEl;
    this.popups = new Map();
    this.activeKey = null;
    this._announceTimer = null;
    this._outsideClickBound = false;
  }

  register(key, { popupEl, listEl, optionIdPrefix, onClose } = {}) {
    if (!popupEl || !listEl) return;
    this.popups.set(key, {
      popupEl,
      listEl,
      optionIdPrefix: optionIdPrefix || `${key}-option`,
      activeIndex: 0,
      onClose: typeof onClose === "function" ? onClose : null,
    });
    if (!this._outsideClickBound) {
      this._outsideClickBound = true;
      document.addEventListener("click", (e) => {
        if (!this.activeKey) return;
        const activePopup = this.popups.get(this.activeKey);
        if (!activePopup) return;
        const path = typeof e.composedPath === "function" ? e.composedPath() : [];
        const insidePopup = activePopup.popupEl.contains(e.target) || path.includes(activePopup.popupEl);
        const onInput = e.target === this.inputEl || path.includes(this.inputEl);
        if (!insidePopup && !onInput) {
          this.close(this.activeKey);
        }
      });
    }
  }

  isOpen(key) {
    const entry = this.popups.get(key);
    return Boolean(entry && !entry.popupEl.classList.contains("hidden"));
  }

  isAnyOpen() {
    return this.activeKey !== null && this.isOpen(this.activeKey);
  }

  getActiveIndex(key) {
    const entry = this.popups.get(key);
    return entry ? entry.activeIndex : 0;
  }

  setActiveIndex(key, index, { sync = true, scroll = true } = {}) {
    const entry = this.popups.get(key);
    if (!entry) return;
    entry.activeIndex = Math.max(0, index);
    if (sync) {
      this.syncActiveItem(key, { scroll });
    }
  }

  getOptionId(key, index) {
    const entry = this.popups.get(key);
    const prefix = entry ? entry.optionIdPrefix : `${key}-option`;
    return `${prefix}-${index}`;
  }

  getOptions(key) {
    const entry = this.popups.get(key);
    if (!entry) return [];
    return Array.from(entry.listEl.querySelectorAll('[role="option"]'));
  }

  getActiveOption(key) {
    const options = this.getOptions(key);
    const entry = this.popups.get(key);
    if (!entry || !options.length) return null;
    const idx = Math.max(0, Math.min(entry.activeIndex, options.length - 1));
    return options[idx] || null;
  }

  open(key) {
    const entry = this.popups.get(key);
    if (!entry) return;
    if (this.activeKey && this.activeKey !== key) {
      this.close(this.activeKey);
    }
    this.activeKey = key;
    entry.popupEl.classList.remove("hidden");
    if (this.inputEl) {
      this.inputEl.setAttribute("aria-expanded", "true");
      if (entry.listEl.id) {
        this.inputEl.setAttribute("aria-controls", entry.listEl.id);
      }
    }
    this.syncActiveItem(key, { scroll: false });
  }

  close(key, { restoreFocus = false } = {}) {
    const entry = this.popups.get(key);
    if (!entry) return;
    const wasOpen = !entry.popupEl.classList.contains("hidden");
    entry.popupEl.classList.add("hidden");
    if (this.activeKey === key) {
      this.activeKey = null;
      if (this.inputEl) {
        this.inputEl.setAttribute("aria-expanded", "false");
        this.inputEl.removeAttribute("aria-controls");
        this.inputEl.removeAttribute("aria-activedescendant");
      }
      this.clearAnnouncement();
    }
    if (wasOpen && entry.onClose) {
      entry.onClose();
    }
    if (restoreFocus && this.inputEl) {
      this.inputEl.focus();
    }
  }

  closeAll({ restoreFocus = false } = {}) {
    for (const key of this.popups.keys()) {
      this.close(key, { restoreFocus: false });
    }
    if (restoreFocus && this.inputEl) {
      this.inputEl.focus();
    }
  }

  syncActiveItem(key, { scroll = true } = {}) {
    const entry = this.popups.get(key);
    if (!entry) return null;
    const options = this.getOptions(key);
    if (!options.length) {
      entry.activeIndex = 0;
      if (this.activeKey === key && this.inputEl) {
        this.inputEl.removeAttribute("aria-activedescendant");
      }
      return null;
    }
    entry.activeIndex = Math.max(0, Math.min(entry.activeIndex, options.length - 1));
    let activeEl = null;
    options.forEach((item, idx) => {
      if (!item.id) {
        item.id = this.getOptionId(key, idx);
      }
      const isActive = idx === entry.activeIndex;
      item.classList.toggle("active", isActive);
      item.setAttribute("aria-selected", isActive ? "true" : "false");
      if (isActive) {
        activeEl = item;
        if (scroll && typeof item.scrollIntoView === "function") {
          item.scrollIntoView({ block: "nearest" });
        }
      }
    });
    if (this.activeKey === key && this.inputEl) {
      if (activeEl && activeEl.id) {
        this.inputEl.setAttribute("aria-activedescendant", activeEl.id);
      } else {
        this.inputEl.removeAttribute("aria-activedescendant");
      }
    }
    return activeEl;
  }

  moveActive(key, delta) {
    const entry = this.popups.get(key);
    if (!entry) return null;
    const options = this.getOptions(key);
    if (!options.length) return null;
    entry.activeIndex = (entry.activeIndex + delta + options.length) % options.length;
    return this.syncActiveItem(key, { scroll: true });
  }

  announce(message, { delayMs = 150 } = {}) {
    if (!this.statusEl) return;
    if (this._announceTimer) {
      clearTimeout(this._announceTimer);
      this._announceTimer = null;
    }
    const text = String(message || "").trim();
    if (!text) {
      this.statusEl.textContent = "";
      return;
    }
    const applyText = () => {
      this._announceTimer = null;
      if (!this.statusEl) return;
      if (this.statusEl.textContent === text) {
        this.statusEl.textContent = "";
        requestAnimationFrame(() => {
          if (this.statusEl) this.statusEl.textContent = text;
        });
      } else {
        this.statusEl.textContent = text;
      }
    };
    if (delayMs <= 0) {
      applyText();
    } else {
      this._announceTimer = setTimeout(applyText, delayMs);
    }
  }

  clearAnnouncement() {
    if (this._announceTimer) {
      clearTimeout(this._announceTimer);
      this._announceTimer = null;
    }
    if (this.statusEl) {
      this.statusEl.textContent = "";
    }
  }
}

export const chatAutocompleteController = new ChatAutocompleteController(chatInput, chatAutocompleteStatus);

export function setupSlashCommands() {
  if (!slashCommandsPopup || !slashCommandsList || !chatInput) return;

  chatAutocompleteController.register("slash", {
    popupEl: slashCommandsPopup,
    listEl: slashCommandsList,
    optionIdPrefix: "slash-option",
  });

  function renderSlashList(filterText = "") {
    const raw = String(filterText || "");
    const q = raw.trim().toLowerCase();
    const hasWhitespace = /\s/.test(raw);
    const filtered = SLASH_COMMANDS.filter((item) => {
      const cmdLow = item.cmd.toLowerCase();
      const descLow = (item.desc || "").toLowerCase();
      if (!q) return true;
      if (hasWhitespace) {
        // After typing whitespace (e.g. "/youtube open music"), only show multi-word commands that match
        return cmdLow.startsWith(q) || (cmdLow.includes(" ") && cmdLow.includes(q));
      }
      return cmdLow.includes(q) || descLow.includes(q);
    });

    slashCommandsList.innerHTML = "";
    if (filtered.length === 0) {
      slashCommandsList.innerHTML = `<div class="slash-item empty">No matching slash commands</div>`;
      chatAutocompleteController.setActiveIndex("slash", 0, { sync: true, scroll: false });
      activeSlashIndex = 0;
      return { hasMatches: false, count: 0 };
    }

    const shown = filtered.slice(0, 40);
    let nextIdx = Math.min(chatAutocompleteController.getActiveIndex("slash"), shown.length - 1);
    if (nextIdx < 0) nextIdx = 0;
    chatAutocompleteController.setActiveIndex("slash", nextIdx, { sync: false });
    activeSlashIndex = nextIdx;

    shown.forEach((item, idx) => {
      const el = document.createElement("div");
      const isSelected = idx === nextIdx;
      el.id = chatAutocompleteController.getOptionId("slash", idx);
      el.setAttribute("role", "option");
      el.setAttribute("aria-selected", isSelected ? "true" : "false");
      el.className = `slash-item ${isSelected ? "active" : ""}`;
      el.innerHTML = `
        <div class="slash-item-left">
          <span class="slash-cmd-pill font-mono-target">${escapeHtml(item.cmd)}</span>
          <span class="slash-cmd-desc">${escapeHtml(item.desc)}</span>
        </div>
        <span class="slash-cmd-cat">${escapeHtml(item.cat)}</span>
      `;
      el.addEventListener("click", () => {
        applySlashCommand(item.cmd);
      });
      el.addEventListener("mouseenter", () => {
        chatAutocompleteController.setActiveIndex("slash", idx, { scroll: false });
        activeSlashIndex = idx;
      });
      slashCommandsList.appendChild(el);
    });
    chatAutocompleteController.syncActiveItem("slash", { scroll: false });
    return { hasMatches: true, count: filtered.length };
  }

  function applySlashCommand(cmd) {
    const lowerCmd = String(cmd || "").trim().toLowerCase();
    const matchedEntry = SLASH_COMMANDS.find(
      (c) => String(c.cmd || "").toLowerCase() === lowerCmd
    );
    if (matchedEntry && matchedEntry._isPromptTemplate && matchedEntry._template) {
      chatAutocompleteController.close("slash", { restoreFocus: false });
      if (typeof invokePromptTemplate === "function") {
        invokePromptTemplate(matchedEntry._template, { fromSlash: true });
        return;
      }
    }
    const isZeroArg = ZERO_ARG_SLASH_COMMANDS.has(lowerCmd);
    chatInput.value = isZeroArg ? cmd : (cmd + (cmd.includes(" ") ? "" : " "));
    chatAutocompleteController.close("slash", { restoreFocus: true });
    resizeChatInput();
    setChatDraft(activeSessionId, chatInput.value);
    chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
  }

  chatInput.addEventListener("input", () => {
    resizeChatInput();
    setChatDraft(activeSessionId, chatInput.value);
    syncComposerFollowupGhost();

    const val = chatInput.value;
    if (val.startsWith("/")) {
      chatAutocompleteController.setActiveIndex("slash", 0, { sync: false });
      activeSlashIndex = 0;
      const { hasMatches, count } = renderSlashList(val);
      // Hide popup automatically once arguments begin (e.g. "/youtube open music") so Enter submits normally
      if (/\s/.test(val) && !hasMatches) {
        chatAutocompleteController.close("slash");
      } else {
        chatAutocompleteController.open("slash");
        chatAutocompleteController.announce(
          hasMatches
            ? `${count} matching slash ${count === 1 ? "command" : "commands"} available.`
            : "No matching slash commands."
        );
      }
    } else {
      chatAutocompleteController.close("slash");
    }
  });

  chatInput.addEventListener("keydown", (e) => {
    if (!chatAutocompleteController.isOpen("slash")) return;

    const items = chatAutocompleteController.getOptions("slash");
    if (!items.length) {
      if (e.key === "Escape") {
        e.preventDefault();
        chatAutocompleteController.close("slash", { restoreFocus: true });
      } else if (e.key === "Enter" && !e.shiftKey) {
        chatAutocompleteController.close("slash");
      }
      return;
    }

    if (e.key === "ArrowDown") {
      e.preventDefault();
      chatAutocompleteController.moveActive("slash", 1);
      activeSlashIndex = chatAutocompleteController.getActiveIndex("slash");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      chatAutocompleteController.moveActive("slash", -1);
      activeSlashIndex = chatAutocompleteController.getActiveIndex("slash");
    } else if (e.key === "Tab") {
      const activeOption = chatAutocompleteController.getActiveOption("slash");
      const activeEl = activeOption ? activeOption.querySelector(".slash-cmd-pill") : null;
      if (activeEl) {
        e.preventDefault();
        applySlashCommand(activeEl.textContent.trim());
      }
    } else if (e.key === "Enter" && !e.shiftKey) {
      const activeOption = chatAutocompleteController.getActiveOption("slash");
      const activeEl = activeOption ? activeOption.querySelector(".slash-cmd-pill") : null;
      if (activeEl) {
        const selectedCmd = activeEl.textContent.trim();
        const currentTrimmed = chatInput.value.trim().toLowerCase();
        // If user already typed an exact standalone command or full command + args, hide popup and let form submit
        if (
          (currentTrimmed === selectedCmd.toLowerCase() && ZERO_ARG_SLASH_COMMANDS.has(selectedCmd.toLowerCase())) ||
          /\s/.test(chatInput.value) && currentTrimmed !== "/internet" && currentTrimmed !== "/factcheck" && currentTrimmed !== "/github"
        ) {
          chatAutocompleteController.close("slash");
          return;
        }
        e.preventDefault();
        applySlashCommand(selectedCmd);
      }
    } else if (e.key === "Escape") {
      e.preventDefault();
      chatAutocompleteController.close("slash", { restoreFocus: true });
    }
  });
}

// 2b. @Agent Mentions Autocomplete & Agency Directory (283 Specialist Roles)
let agencyCatalog = [];
let agencyDivisions = [];
let agencyCatalogLoaded = false;
let agencyCatalogInFlight = null;
let _agencyDirectoryRendered = false;
let activeMentionIndex = 0;
let activeMentionDivision = "all";
let currentMentionRange = null; // { start, end, query }

export function isSkillsViewActive() {
  const view = document.getElementById("view-skills");
  if (view) return view.classList.contains("active");
  return currentTab === "skills";
}

export async function loadAgencyCatalog(forceRefresh = false) {
  if (agencyCatalogLoaded && !forceRefresh && agencyCatalog.length > 0) return agencyCatalog;
  if (agencyCatalogInFlight && !forceRefresh) return agencyCatalogInFlight;
  const requestPromise = (async () => {
    const grid = document.getElementById("agency-catalog-grid");
    let res;
    if (typeof fetchBridgeJson === "function") {
      res = await fetchBridgeJson("/api/agents/catalog?limit=600");
    } else {
      try {
        const raw = await fetch(`${API_BASE}/api/agents/catalog?limit=600`);
        const data = await raw.json();
        res = { ok: true, data };
      } catch (err) {
        res = { ok: false, message: err && err.message ? err.message : String(err) };
      }
    }
    if (res.ok && res.data && res.data.success && Array.isArray(res.data.agents)) {
      agencyCatalog = res.data.agents;
      agencyDivisions = Array.isArray(res.data.divisions) ? res.data.divisions : [];
      agencyCatalogLoaded = true;
      if (
        typeof BridgeConnectionStore !== "undefined" &&
        BridgeConnectionStore &&
        typeof BridgeConnectionStore.clearFailedPanel === "function"
      ) {
        BridgeConnectionStore.clearFailedPanel("agency-catalog");
      }
      if (typeof isSkillsViewActive === "function" ? isSkillsViewActive() : true) {
        renderAgencyDivisionOptions();
        renderAgencyDirectory();
        _agencyDirectoryRendered = true;
      } else {
        _agencyDirectoryRendered = false;
      }
      if (typeof renderHireCatalogDivisionOptions === "function") renderHireCatalogDivisionOptions();
      if (typeof renderHireCatalogResults === "function") renderHireCatalogResults();
      return agencyCatalog;
    }
    console.warn("Agency catalog load skipped/failed:", res.message || res.status);
    if (grid && typeof renderPanelErrorState === "function") {
      renderPanelErrorState(grid, {
        message:
          typeof formatPanelErrorMessage === "function"
            ? formatPanelErrorMessage("the specialist agents directory", res)
            : "Unable to load the specialist agents directory.",
        onRetry: () => loadAgencyCatalog(true),
        panelKey: "agency-catalog",
      });
    }
    return agencyCatalog;
  })();
  agencyCatalogInFlight = requestPromise;
  try {
    return await requestPromise;
  } finally {
    if (agencyCatalogInFlight === requestPromise) {
      agencyCatalogInFlight = null;
    }
  }
}

export function getFilteredAgencyAgentsWithTotal(query = "", division = "all", limit = 45) {
  const q = String(query || "").trim().replace(/^@/, "").toLowerCase();
  const divFilter = String(division || "all").toLowerCase();
  const scored = [];
  for (const ag of agencyCatalog) {
    const agDiv = String(ag.division || "").toLowerCase();
    if (divFilter !== "all" && agDiv !== divFilter) continue;
    const aid = String(ag.id || "").toLowerCase();
    const shortA = String(ag.short_alias || aid).toLowerCase();
    const eccAliases = Array.isArray(ag.ecc_aliases) ? ag.ecc_aliases.map((x) => String(x).toLowerCase()) : [];
    const name = String(ag.name || "").toLowerCase();
    const desc = String(ag.description || "").toLowerCase();
    const tags = Array.isArray(ag.tags) ? ag.tags.join(" ").toLowerCase() : "";
    if (!q) {
      scored.push([agDiv === "engineering" ? 1 : agDiv === "design" ? 2 : agDiv === "security" ? 3 : agDiv === "testing" ? 4 : 10, shortA, ag]);
      continue;
    }
    let score = 0;
    if (shortA === q || aid === q || eccAliases.includes(q)) score = 100;
    else if (shortA.startsWith(q) || aid.startsWith(q) || eccAliases.some((a) => a.startsWith(q))) score = 85;
    else if (shortA.includes(q) || aid.includes(q) || eccAliases.some((a) => a.includes(q))) score = 65;
    else if (name.includes(q)) score = 55;
    else if (tags.includes(q) || agDiv.includes(q)) score = 35;
    else if (desc.includes(q)) score = 20;
    if (score > 0) scored.push([-score, shortA, ag]);
  }
  scored.sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : a[1].localeCompare(b[1])));
  const total = scored.length;
  const numericLimit = Number(limit);
  const sliced = Number.isFinite(numericLimit) && numericLimit >= 0 ? scored.slice(0, numericLimit) : scored;
  return {
    items: sliced.map((item) => item[2]),
    total,
  };
}

export function getFilteredAgencyAgents(query = "", division = "all", limit = 45) {
  return getFilteredAgencyAgentsWithTotal(query, division, limit).items;
}

export function setupMentionAutocomplete() {
  if (!mentionAgentsPopup || !mentionAgentsList || !chatInput) return;

  chatAutocompleteController.register("mention", {
    popupEl: mentionAgentsPopup,
    listEl: mentionAgentsList,
    optionIdPrefix: "mention-option",
    onClose: () => {
      currentMentionRange = null;
    },
  });

  function getDivisionDefinitions() {
    return [
      { id: "all", label: `All (${agencyCatalog.length})`, announceLabel: "All divisions" },
      { id: "engineering", label: "Engineering", announceLabel: "Engineering" },
      { id: "design", label: "Design & UI", announceLabel: "Design and UI" },
      { id: "security", label: "Security", announceLabel: "Security" },
      { id: "testing", label: "Testing & QA", announceLabel: "Testing and QA" },
      { id: "product", label: "Product", announceLabel: "Product" },
      { id: "project-management", label: "PM", announceLabel: "Project Management" },
      { id: "specialized", label: "Specialized", announceLabel: "Specialized" },
    ];
  }

  function detectMentionAtCursor() {
    const pos = typeof chatInput.selectionStart === "number" ? chatInput.selectionStart : chatInput.value.length;
    const before = chatInput.value.slice(0, pos);
    const m = before.match(/(?:^|[\s(\["'])@([a-zA-Z0-9_-]*)$/);
    if (!m) return null;
    const atPos = pos - m[1].length - 1;
    return { start: atPos, end: pos, query: m[1] || "" };
  }

  function renderDivisionChips({ preserveFocusDivision = null } = {}) {
    if (!mentionDivisionPills) return;
    const topDivs = getDivisionDefinitions();
    const existingChips = Array.from(mentionDivisionPills.querySelectorAll(".mention-div-chip"));
    const canUpdateInPlace =
      existingChips.length === topDivs.length &&
      existingChips.every((el, idx) => el.dataset.division === topDivs[idx].id);

    if (canUpdateInPlace) {
      topDivs.forEach((d, idx) => {
        const btn = existingChips[idx];
        const isPressed = activeMentionDivision === d.id;
        btn.classList.toggle("active", isPressed);
        btn.setAttribute("aria-pressed", isPressed ? "true" : "false");
        btn.textContent = d.label;
      });
      return;
    }

    const focusedDivision =
      preserveFocusDivision ||
      (document.activeElement && mentionDivisionPills.contains(document.activeElement)
        ? document.activeElement.dataset.division
        : null);

    mentionDivisionPills.innerHTML = "";
    topDivs.forEach((d) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isPressed = activeMentionDivision === d.id;
      btn.className = `mention-div-chip ${isPressed ? "active" : ""}`;
      btn.dataset.division = d.id;
      btn.setAttribute("aria-pressed", isPressed ? "true" : "false");
      btn.textContent = d.label;
      btn.addEventListener("click", () => {
        activeMentionDivision = d.id;
        chatAutocompleteController.setActiveIndex("mention", 0, { sync: false });
        activeMentionIndex = 0;
        renderDivisionChips({ preserveFocusDivision: d.id });
        renderMentionList(currentMentionRange ? currentMentionRange.query : "", { announceImmediate: true });
      });
      mentionDivisionPills.appendChild(btn);
    });

    if (focusedDivision) {
      const targetBtn = mentionDivisionPills.querySelector(
        `.mention-div-chip[data-division="${CSS.escape(focusedDivision)}"]`
      );
      if (targetBtn) {
        targetBtn.focus();
      }
    }
  }

  if (mentionDivisionPills) {
    mentionDivisionPills.addEventListener("keydown", (e) => {
      if (!chatAutocompleteController.isOpen("mention")) return;
      const chips = Array.from(mentionDivisionPills.querySelectorAll(".mention-div-chip"));
      const currentIdx = chips.indexOf(document.activeElement);

      if (e.key === "Escape") {
        e.preventDefault();
        e.stopImmediatePropagation();
        chatAutocompleteController.close("mention", { restoreFocus: true });
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopImmediatePropagation();
        const options = chatAutocompleteController.getOptions("mention");
        if (options.length > 1) {
          chatAutocompleteController.moveActive("mention", e.key === "ArrowDown" ? 1 : -1);
          activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
        } else {
          chatAutocompleteController.syncActiveItem("mention");
          activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
        }
        chatInput.focus();
      } else if (e.key === "Tab") {
        if (!e.shiftKey && currentIdx === chips.length - 1) {
          e.preventDefault();
          chatInput.focus();
        } else if (e.shiftKey && currentIdx === 0) {
          e.preventDefault();
          chatInput.focus();
        }
      }
    });
  }

  function insertMentionHandle(handle) {
    const val = chatInput.value;
    const range = currentMentionRange || { start: val.length, end: val.length };
    const before = val.slice(0, range.start);
    const after = val.slice(range.end);
    const inserted = `@${handle} `;
    chatInput.value = before + inserted + after;
    const nextCursor = (before + inserted).length;
    chatAutocompleteController.close("mention", { restoreFocus: true });
    currentMentionRange = null;
    chatInput.setSelectionRange(nextCursor, nextCursor);
    chatInput.style.height = "auto";
    chatInput.style.height = `${Math.max(Math.min(chatInput.scrollHeight, 150), 42)}px`;
  }

  function renderMentionList(queryText = "", { announceImmediate = false } = {}) {
    if (!agencyCatalogLoaded) {
      mentionAgentsList.innerHTML = `<div class="slash-item empty">Loading Agency Specialist catalog...</div>`;
      chatAutocompleteController.syncActiveItem("mention", { scroll: false });
      loadAgencyCatalog().then(() => {
        if (chatAutocompleteController.isOpen("mention")) {
          renderDivisionChips();
          renderMentionList(queryText);
        }
      });
      return;
    }

    const filtered = getFilteredAgencyAgents(queryText, activeMentionDivision, 40);
    if (mentionPopupTitle) {
      mentionPopupTitle.textContent = `Specialist Agency Agents (${filtered.length} matching / ${agencyCatalog.length} total)`;
    }

    const divDef = getDivisionDefinitions().find((d) => d.id === activeMentionDivision);
    const divSuffix = activeMentionDivision !== "all" && divDef ? ` in ${divDef.announceLabel}` : "";

    mentionAgentsList.innerHTML = "";
    if (filtered.length === 0) {
      mentionAgentsList.innerHTML = `<div class="slash-item empty">No matching @agent found</div>`;
      chatAutocompleteController.setActiveIndex("mention", 0, { sync: true, scroll: false });
      activeMentionIndex = 0;
      chatAutocompleteController.announce(
        `No matching specialist agents found${divSuffix}.`,
        { delayMs: announceImmediate ? 0 : 150 }
      );
      return;
    }

    let nextIdx = Math.min(chatAutocompleteController.getActiveIndex("mention"), filtered.length - 1);
    if (nextIdx < 0) nextIdx = 0;
    chatAutocompleteController.setActiveIndex("mention", nextIdx, { sync: false });
    activeMentionIndex = nextIdx;

    filtered.forEach((ag, idx) => {
      const handle = ag.short_alias || ag.id;
      const el = document.createElement("div");
      const isSelected = idx === nextIdx;
      el.id = chatAutocompleteController.getOptionId("mention", idx);
      el.setAttribute("role", "option");
      el.setAttribute("aria-selected", isSelected ? "true" : "false");
      el.className = `slash-item ${isSelected ? "active" : ""}`;
      el.dataset.handle = handle;
      el.innerHTML = `
        <div class="slash-item-left" style="min-width: 0; flex: 1;">
          <span class="slash-cmd-pill font-mono-target">@${escapeHtml(handle)}</span>
          <span class="slash-cmd-desc" style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
            <strong>${escapeHtml(ag.name)}</strong> &mdash; ${escapeHtml(ag.description || "")}
          </span>
        </div>
        <div class="mention-agent-badges">
          <span class="mention-role-slot">${escapeHtml(ag.nexus_role || "specialist")}</span>
          <span class="slash-cmd-cat">${escapeHtml(ag.division || "general")}</span>
        </div>
      `;
      el.addEventListener("mousedown", (e) => {
        e.preventDefault();
        insertMentionHandle(handle);
      });
      el.addEventListener("mouseenter", () => {
        chatAutocompleteController.setActiveIndex("mention", idx, { scroll: false });
        activeMentionIndex = idx;
      });
      mentionAgentsList.appendChild(el);
    });

    chatAutocompleteController.syncActiveItem("mention", { scroll: false });
    chatAutocompleteController.announce(
      `${filtered.length} matching specialist ${filtered.length === 1 ? "agent" : "agents"}${divSuffix}.`,
      { delayMs: announceImmediate ? 0 : 150 }
    );
  }

  function refreshMentionPopup() {
    const det = detectMentionAtCursor();
    if (det) {
      currentMentionRange = det;
      chatAutocompleteController.setActiveIndex("mention", 0, { sync: false });
      activeMentionIndex = 0;
      chatAutocompleteController.open("mention");
      renderDivisionChips();
      renderMentionList(det.query);
    } else {
      currentMentionRange = null;
      chatAutocompleteController.close("mention");
    }
  }

  chatInput.addEventListener("input", refreshMentionPopup);
  chatInput.addEventListener("click", refreshMentionPopup);
  chatInput.addEventListener("keydown", (e) => {
    if (!chatAutocompleteController.isOpen("mention")) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.close("mention", { restoreFocus: true });
      return;
    }

    if (e.key === "Tab" && !e.shiftKey) {
      const targetChip =
        mentionDivisionPills &&
        (mentionDivisionPills.querySelector('.mention-div-chip[aria-pressed="true"]') ||
          mentionDivisionPills.querySelector(".mention-div-chip"));
      if (targetChip) {
        e.preventDefault();
        e.stopImmediatePropagation();
        targetChip.focus();
        return;
      }
    }

    const items = chatAutocompleteController.getOptions("mention");
    if (!items.length) return;

    if (e.key === "ArrowDown") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.moveActive("mention", 1);
      activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.moveActive("mention", -1);
      activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
    } else if (e.key === "Enter" && !e.shiftKey) {
      const activeEl = chatAutocompleteController.getActiveOption("mention");
      const h = activeEl ? activeEl.dataset.handle : "";
      if (h) {
        e.preventDefault();
        e.stopImmediatePropagation();
        insertMentionHandle(h);
      }
    }
  });
}

// 2c. #Context Mentions Autocomplete (Saved RAG Collections & Webpage URLs)
let activeContextIndex = 0;
let currentContextRange = null; // { start, end, query }

export function detectContextAtCursor(value, cursorPos) {
  const text = typeof value === "string" ? value : (chatInput ? chatInput.value : "");
  const pos = typeof cursorPos === "number"
    ? cursorPos
    : (chatInput && typeof chatInput.selectionStart === "number" ? chatInput.selectionStart : text.length);
  const before = text.slice(0, pos);
  const m = before.match(/(?:^|[\s(\["'])#([^\s]*)$/);
  if (!m) return null;
  const hashPos = pos - m[1].length - 1;
  return { start: hashPos, end: pos, query: m[1] || "" };
}

export function isContextUrlQuery(query) {
  const q = String(query || "").trim().toLowerCase();
  return q.startsWith("http://") || q.startsWith("https://") || q.startsWith("www.");
}

export function normalizeContextUrl(query) {
  const q = String(query || "").trim();
  if (!q) return "";
  if (q.toLowerCase().startsWith("www.")) return `https://${q}`;
  return q;
}

export function toggleRagCollectionById(collectionId) {
  const cid = String(collectionId || "").trim();
  if (!cid) return false;
  if (!Array.isArray(activeRagCollectionIds)) activeRagCollectionIds = [];
  let isNowActive = false;
  if (activeRagCollectionIds.includes(cid)) {
    activeRagCollectionIds = activeRagCollectionIds.filter((id) => id !== cid);
    isNowActive = false;
  } else {
    activeRagCollectionIds.push(cid);
    isNowActive = true;
  }
  if (typeof saveActiveRagCollections === "function") saveActiveRagCollections();
  if (typeof renderRagCollectionsList === "function") renderRagCollectionsList();
  if (typeof renderChatAttachmentsTray === "function") renderChatAttachmentsTray();
  return isNowActive;
}

export async function attachUrlToChat(rawUrl) {
  const normalizedUrl = normalizeContextUrl(rawUrl);
  if (!normalizedUrl) return false;
  const pendingList = (typeof pendingAttachmentParses !== "undefined" && Array.isArray(pendingAttachmentParses))
    ? pendingAttachmentParses
    : null;
  const totalCount = (Array.isArray(currentChatAttachments) ? currentChatAttachments.length : 0)
    + (pendingList ? pendingList.length : 0);
  if (totalCount >= MAX_ATTACHMENTS_PER_MESSAGE) {
    if (typeof showToast === "function") {
      showToast(`Maximum ${MAX_ATTACHMENTS_PER_MESSAGE} attachments per message.`, "warning");
    }
    return false;
  }

  let displayLabel = normalizedUrl.replace(/^https?:\/\//i, "");
  if (displayLabel.length > 96) {
    displayLabel = displayLabel.slice(0, 93) + "...";
  }

  const pendingId = `pending-url-${Date.now()}-${++pendingAttachmentSeq}`;
  const abortController = typeof AbortController === "function" ? new AbortController() : null;
  const pendingEntry = {
    id: pendingId,
    name: displayLabel,
    size: 0,
    size_str: "Webpage",
    isImage: false,
    stage: "Fetching webpage...",
    source: "url",
    reader: null,
    abortController,
    canceled: false,
  };

  const cleanupPendingEntry = () => {
    if (pendingList) {
      const idx = pendingList.findIndex((p) => p && p.id === pendingId);
      if (idx !== -1) pendingList.splice(idx, 1);
    }
    if (typeof renderChatAttachmentsTray === "function") renderChatAttachmentsTray();
    if (typeof syncAttachmentSendGuardState === "function") syncAttachmentSendGuardState();
  };

  if (pendingList) pendingList.push(pendingEntry);
  if (typeof attachmentInspectorCollapsed !== "undefined") {
    attachmentInspectorCollapsed = false;
  }
  if (typeof renderChatAttachmentsTray === "function") renderChatAttachmentsTray();
  if (typeof syncAttachmentSendGuardState === "function") syncAttachmentSendGuardState({ announce: true });

  try {
    const targetSid = (typeof activeSessionId !== "undefined" && activeSessionId) ? activeSessionId : "default_session";
    const isEphemeralUrl = typeof isTemporarySession === "function" ? isTemporarySession(targetSid) : false;
    const res = await fetch(`${API_BASE}/api/chat/attach_url`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: abortController ? abortController.signal : undefined,
      body: JSON.stringify({
        url: normalizedUrl,
        session_id: targetSid,
        ephemeral: isEphemeralUrl,
        model: (typeof activeModel !== "undefined" && activeModel) ? activeModel : "",
      }),
    });
    let data = {};
    try {
      data = await res.json();
    } catch (_) {
      data = { success: false, error: `HTTP ${res.status}` };
    }
    if (pendingEntry.canceled) {
      cleanupPendingEntry();
      return false;
    }
    if (res.ok && data && data.success) {
      if (typeof data.context_window === "number" && data.context_window >= 2048) {
        serverContextWindow = data.context_window;
      }
      const isAutoRag = !!(data.auto_rag && data.rag_doc_id);
      const estTokens = typeof data.token_estimate === "number"
        ? data.token_estimate
        : (typeof data.estimated_tokens === "number"
          ? data.estimated_tokens
          : Math.max(1, Math.ceil((data.char_count || 0) / 4)));
      const attObj = {
        attachment_id: data.attachment_id || "",
        session_id: data.session_id || ((typeof activeSessionId !== "undefined" && activeSessionId) ? activeSessionId : "default_session"),
        name: data.display_name || data.filename || displayLabel,
        url: data.url || normalizedUrl,
        type: data.type || "txt",
        mime_type: data.mime_type || "text/plain",
        size: data.size || 0,
        size_str: formatBytes(data.size || 0),
        char_count: data.char_count || 0,
        estimated_tokens: estTokens,
        token_estimate: estTokens,
        truncated: Boolean(data.truncated),
        truncation_reason: data.truncation_reason || "",
        total_sheets: null,
        parsed_sheets: null,
        sheet_count: 0,
        page_count: 0,
        chunk_count: typeof data.chunk_count === "number" ? data.chunk_count : 0,
        rag_doc_id: data.rag_doc_id || "",
        auto_rag: isAutoRag,
        retrieval_mode: data.retrieval_mode || "",
        fit_mode: data.fit_mode || data.recommended_fit_mode || "inline",
        recommended_fit_mode: data.recommended_fit_mode || data.fit_mode || "inline",
        exceeds_window: Boolean(data.exceeds_window),
        context_window: data.context_window || getActiveModelContextWindow(),
        thumbnail_url: "",
        preview_url: data.preview_url || "",
        vault_saved: Boolean(data.vault_saved || data.attachment_id),
        content: "",
        image_base64: null,
        thumbnail_data_url: "",
        source: "url",
        preview: data.preview || "",
      };
      currentChatAttachments.push(attObj);
      if (typeof savePinnedChatAttachments === "function") savePinnedChatAttachments();
      attachmentInspectorCollapsed = false;
      cleanupPendingEntry();
      if (typeof showToast === "function") {
        const modeNote = isAutoRag
          ? ` · ${data.chunk_count} section${data.chunk_count === 1 ? "" : "s"} indexed`
          : ` · ${formatTokenCount(estTokens)} tokens`;
        showToast(`Attached webpage: ${attObj.name}${modeNote}`, "success");
      }
      return true;
    }
    cleanupPendingEntry();
    const errTitle = data && data.code === "INTERNET_DISABLED" ? "Offline Air-Gap" : "Web Attach Failed";
    if (typeof showToast === "function") {
      showToast((data && data.error) || `Failed to attach ${displayLabel}`, "error", errTitle);
    }
    return false;
  } catch (err) {
    cleanupPendingEntry();
    if (!pendingEntry.canceled && (!err || err.name !== "AbortError")) {
      if (typeof showToast === "function") {
        showToast(`Error attaching ${displayLabel}: ${err && err.message ? err.message : String(err)}`, "error");
      }
    }
    return false;
  }
}

export function setupContextAutocomplete() {
  const popupEl = document.getElementById("context-mentions-popup");
  const listEl = document.getElementById("context-mentions-list");
  const offlineNoticeEl = document.getElementById("context-mentions-offline-notice");
  const emptyNoticeEl = document.getElementById("context-mentions-empty");
  if (!popupEl || !listEl || !chatInput) return;

  chatAutocompleteController.register("context", {
    popupEl,
    listEl,
    optionIdPrefix: "context-option",
    onClose: () => {
      currentContextRange = null;
      if (offlineNoticeEl) {
        offlineNoticeEl.classList.add("hidden");
        offlineNoticeEl.textContent = "";
      }
      if (emptyNoticeEl) {
        emptyNoticeEl.classList.add("hidden");
        emptyNoticeEl.textContent = "";
      }
      listEl.classList.remove("hidden");
    },
  });

  function removeCurrentContextToken() {
    const val = chatInput.value;
    const range = currentContextRange || detectContextAtCursor(val);
    if (!range) return;
    let before = val.slice(0, range.start);
    let after = val.slice(range.end);
    if (before.endsWith(" ") && after.startsWith(" ")) {
      after = after.slice(1);
    }
    chatInput.value = before + after;
    const nextCursor = before.length;
    if (typeof chatInput.setSelectionRange === "function") {
      chatInput.setSelectionRange(nextCursor, nextCursor);
    }
    if (typeof resizeChatInput === "function") resizeChatInput();
    if (typeof setChatDraft === "function" && typeof activeSessionId !== "undefined") {
      setChatDraft(activeSessionId, chatInput.value);
    }
  }

  function applyContextOption(optionEl) {
    if (!optionEl) return;
    const actionType = optionEl.dataset.contextAction || "";
    if (actionType === "enable-online") {
      chatAutocompleteController.close("context", { restoreFocus: false });
      currentContextRange = null;
      const privacyBtn = document.getElementById("btn-composer-privacy-action");
      if (privacyBtn && typeof privacyBtn.click === "function") {
        privacyBtn.click();
      } else if (typeof openOnlineConsentModal === "function") {
        openOnlineConsentModal("internet");
      }
      return;
    }
    if (actionType === "attach-url") {
      const targetUrl = optionEl.dataset.url || "";
      removeCurrentContextToken();
      chatAutocompleteController.close("context", { restoreFocus: true });
      currentContextRange = null;
      if (targetUrl) {
        attachUrlToChat(targetUrl);
      }
      return;
    }
    if (actionType === "toggle-collection") {
      const cid = optionEl.dataset.colId || "";
      const cname = optionEl.dataset.colName || "collection";
      const nowActive = toggleRagCollectionById(cid);
      removeCurrentContextToken();
      chatAutocompleteController.close("context", { restoreFocus: true });
      currentContextRange = null;
      chatAutocompleteController.announce(
        `${nowActive ? "Activated" : "Deactivated"} collection ${cname}.`,
        { delayMs: 0 }
      );
    }
  }

  function renderContextList(queryText = "") {
    const rawQuery = String(queryText || "").trim();
    const isUrl = isContextUrlQuery(rawQuery);
    const online = typeof isInternetOnline === "function" ? isInternetOnline() : false;

    if (
      typeof ragCollectionsLoadedOnce !== "undefined" &&
      !ragCollectionsLoadedOnce &&
      typeof ragCollectionsLoading !== "undefined" &&
      !ragCollectionsLoading &&
      typeof fetchRagCollections === "function"
    ) {
      fetchRagCollections().then(() => {
        if (chatAutocompleteController.isOpen("context") && currentContextRange) {
          renderContextList(currentContextRange.query);
        }
      });
    }

    const cols = typeof ragCollections !== "undefined" && Array.isArray(ragCollections) ? ragCollections : [];
    const activeIds = typeof activeRagCollectionIds !== "undefined" && Array.isArray(activeRagCollectionIds)
      ? activeRagCollectionIds
      : [];
    const qLower = rawQuery.toLowerCase();
    const matchedCols = (isUrl || !qLower)
      ? cols
      : cols.filter((c) => String(c && c.name ? c.name : "").toLowerCase().includes(qLower));

    listEl.innerHTML = "";
    if (offlineNoticeEl) {
      offlineNoticeEl.classList.add("hidden");
      offlineNoticeEl.textContent = "";
    }
    if (emptyNoticeEl) {
      emptyNoticeEl.classList.add("hidden");
      emptyNoticeEl.textContent = "";
    }
    const optionEntries = [];

    if (isUrl) {
      const normalizedUrl = normalizeContextUrl(rawQuery);
      if (online) {
        const urlEl = document.createElement("div");
        urlEl.setAttribute("role", "option");
        urlEl.className = "slash-item context-item context-url-item";
        urlEl.dataset.contextAction = "attach-url";
        urlEl.dataset.url = normalizedUrl;
        urlEl.innerHTML = `
          <div class="context-item-left">
            <svg class="context-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <circle cx="12" cy="12" r="10"></circle>
              <line x1="2" y1="12" x2="22" y2="12"></line>
              <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path>
            </svg>
            <span class="context-item-name">Attach web page</span>
            <span class="context-item-url" title="${escapeHtml(normalizedUrl)}">${escapeHtml(normalizedUrl)}</span>
          </div>
          <span class="context-item-badge">Fetch URL</span>
        `;
        optionEntries.push(urlEl);
        listEl.appendChild(urlEl);
      } else {
        if (offlineNoticeEl) {
          offlineNoticeEl.textContent =
            "Internet access is disabled in Local-Only mode. Enable Online mode to fetch web pages.";
          offlineNoticeEl.classList.remove("hidden");
        }
        const enableEl = document.createElement("div");
        enableEl.setAttribute("role", "option");
        enableEl.className = "slash-item context-item context-offline-option";
        enableEl.dataset.contextAction = "enable-online";
        enableEl.innerHTML = `
          <div class="context-item-left">
            <svg class="context-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <circle cx="12" cy="12" r="10"></circle>
              <line x1="2" y1="12" x2="22" y2="12"></line>
              <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path>
            </svg>
            <span class="context-item-name">Enable Online mode...</span>
            <span class="context-item-url" title="${escapeHtml(normalizedUrl)}">Fetch ${escapeHtml(normalizedUrl)}</span>
          </div>
          <span class="context-item-badge">Online</span>
        `;
        optionEntries.push(enableEl);
        listEl.appendChild(enableEl);
      }
    }

    if (matchedCols.length > 0) {
      const groupEl = document.createElement("div");
      groupEl.setAttribute("role", "group");
      groupEl.setAttribute("aria-labelledby", "context-collections-group-label");
      groupEl.className = "context-collections-group";

      const sectionLabel = document.createElement("div");
      sectionLabel.id = "context-collections-group-label";
      sectionLabel.setAttribute("role", "presentation");
      sectionLabel.className = "context-section-label";
      sectionLabel.textContent = "Saved Collections";
      groupEl.appendChild(sectionLabel);

      matchedCols.forEach((col) => {
        const isActive = activeIds.includes(col.id);
        const fileCount = Number(col.file_count || 0);
        const fileLabel = `(${fileCount} ${fileCount === 1 ? "file" : "files"})`;
        const rowEl = document.createElement("div");
        rowEl.setAttribute("role", "option");
        rowEl.className = "slash-item context-item context-collection-item";
        rowEl.dataset.contextAction = "toggle-collection";
        rowEl.dataset.colId = String(col.id || "");
        rowEl.dataset.colName = String(col.name || "");
        rowEl.innerHTML = `
          <div class="context-item-left">
            <svg class="context-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
            </svg>
            <span class="context-item-name">${escapeHtml(col.name || "Untitled Collection")}</span>
            <span class="context-item-meta">${escapeHtml(fileLabel)}</span>
          </div>
          ${isActive ? `<span class="context-active-badge">&#10003; Active</span>` : ""}
        `;
        optionEntries.push(rowEl);
        groupEl.appendChild(rowEl);
      });
      listEl.appendChild(groupEl);
    } else if (!isUrl && emptyNoticeEl) {
      emptyNoticeEl.textContent = cols.length === 0
        ? "No saved collections yet. Paste #https://... to attach a webpage."
        : "No matching collections. Type #https://... to attach a webpage.";
      emptyNoticeEl.classList.remove("hidden");
    }

    listEl.classList.toggle("hidden", optionEntries.length === 0);

    optionEntries.forEach((optEl, idx) => {
      optEl.id = chatAutocompleteController.getOptionId("context", idx);
      optEl.setAttribute("aria-selected", idx === 0 ? "true" : "false");
      optEl.addEventListener("mousedown", (e) => {
        e.preventDefault();
        applyContextOption(optEl);
      });
      optEl.addEventListener("mouseenter", () => {
        chatAutocompleteController.setActiveIndex("context", idx, { scroll: false });
        activeContextIndex = idx;
      });
    });

    if (optionEntries.length > 0) {
      let nextIdx = Math.min(chatAutocompleteController.getActiveIndex("context"), optionEntries.length - 1);
      if (nextIdx < 0) nextIdx = 0;
      chatAutocompleteController.setActiveIndex("context", nextIdx, { sync: false });
      activeContextIndex = nextIdx;
      chatAutocompleteController.syncActiveItem("context", { scroll: false });
    } else {
      chatAutocompleteController.setActiveIndex("context", 0, { sync: true, scroll: false });
      activeContextIndex = 0;
    }

    const totalMatches = optionEntries.length;
    if (isUrl && !online) {
      chatAutocompleteController.announce(
        matchedCols.length > 0
          ? `Internet access disabled. Enable Online option and ${matchedCols.length} saved ${matchedCols.length === 1 ? "collection" : "collections"} available.`
          : "Internet access disabled. Enable Online option available."
      );
    } else if (totalMatches > 0) {
      chatAutocompleteController.announce(
        `${totalMatches} context ${totalMatches === 1 ? "option" : "options"} available.`
      );
    } else {
      chatAutocompleteController.announce("No matching collections.");
    }
  }

  function refreshContextPopup() {
    const det = detectContextAtCursor();
    if (det) {
      currentContextRange = det;
      chatAutocompleteController.setActiveIndex("context", 0, { sync: false });
      activeContextIndex = 0;
      chatAutocompleteController.open("context");
      renderContextList(det.query);
    } else {
      currentContextRange = null;
      chatAutocompleteController.close("context");
    }
  }

  chatInput.addEventListener("input", refreshContextPopup);
  chatInput.addEventListener("click", refreshContextPopup);
  chatInput.addEventListener("keydown", (e) => {
    if (!chatAutocompleteController.isOpen("context")) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.close("context", { restoreFocus: true });
      return;
    }

    const items = chatAutocompleteController.getOptions("context");
    if (!items.length) {
      if (e.key === "Enter" && !e.shiftKey) {
        chatAutocompleteController.close("context");
      }
      return;
    }

    if (e.key === "ArrowDown") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.moveActive("context", 1);
      activeContextIndex = chatAutocompleteController.getActiveIndex("context");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.moveActive("context", -1);
      activeContextIndex = chatAutocompleteController.getActiveIndex("context");
    } else if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
      const activeEl = chatAutocompleteController.getActiveOption("context");
      if (activeEl) {
        e.preventDefault();
        e.stopImmediatePropagation();
        applyContextOption(activeEl);
      }
    }
  });
}

export function formatBytes(bytes) {
  if (!bytes || bytes === 0) return "0 B";
  const k = 1024;
  const sizes = ["B", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
}

export const MAX_SINGLE_ATTACHMENT_BYTES = 50 * 1024 * 1024;
export const MAX_ATTACHMENTS_PER_MESSAGE = 10;
export const MAX_TOTAL_ATTACHMENT_BYTES = 100 * 1024 * 1024;
export const MAX_STORED_THUMBNAIL_CHARS = 16000;

export function formatTokenCount(tokens) {
  const n = Math.max(0, Math.round(Number(tokens) || 0));
  if (n >= 1000000) return `${(n / 1000000).toFixed(1).replace(/\.0$/, "")}M`;
  if (n >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(n);
}

export const PINNED_ATTACHMENTS_STORAGE_KEY = "hugur_pinned_chat_attachments";
export const ACTIVE_RAG_COLLECTIONS_STORAGE_KEY = "hugur_active_rag_collections";

let ragCollections = [];
let activeRagCollectionIds = [];
let ragEmbeddingStatus = {
  available: false,
  model: "",
  mode: "fts5_bm25",
  recommended_model: "nomic-embed-text",
};
let ragTargetUploadCollectionId = "";
let ragCollectionsLoading = false;
let ragCollectionsLoadedOnce = false;
let ragCollectionsError = "";
let ragPendingUploads = [];
let ragPendingUploadSeq = 0;
let ragSettings = {
  chunk_size: 1200,
  chunk_overlap: 200,
  top_k: 6,
  search_mode: "hybrid",
};

export const DEFAULT_RAG_EMBEDDING_MODEL_META = {
  name: "nomic-embed-text",
  tag: "nomic-embed-text",
  size: "274 MB",
  desc: "Nomic Embed Text - Local semantic embeddings for document search",
  category: "Embeddings",
  model_type: "embedding",
};

export function loadPersistedRagState() {
  try {
    const rawCols = localStorage.getItem(ACTIVE_RAG_COLLECTIONS_STORAGE_KEY);
    if (rawCols) {
      const parsedCols = JSON.parse(rawCols);
      if (Array.isArray(parsedCols)) {
        activeRagCollectionIds = parsedCols.filter(id => typeof id === "string" && id.trim());
      }
    }
  } catch (_) {
    activeRagCollectionIds = [];
  }
  try {
    const rawAtts = localStorage.getItem(PINNED_ATTACHMENTS_STORAGE_KEY);
    if (rawAtts) {
      const parsedAtts = JSON.parse(rawAtts);
      if (Array.isArray(parsedAtts)) {
        currentChatAttachments = parsedAtts.filter(a => a && typeof a === "object" && a.name);
      }
    }
  } catch (_) {
    currentChatAttachments = [];
  }
}

export function savePinnedChatAttachments() {
  try {
    const toPersist = (currentChatAttachments || [])
      .filter(att => att && !att.image_base64 && att.type !== "image")
      .map(att => ({
        ...stripAttachmentForStorage(att),
        content: att.auto_rag && att.rag_doc_id ? "" : String(att.content || "").slice(0, 15000),
      }));
    localStorage.setItem(PINNED_ATTACHMENTS_STORAGE_KEY, JSON.stringify(toPersist));
  } catch (_) {}
}

export function saveActiveRagCollections() {
  try {
    localStorage.setItem(ACTIVE_RAG_COLLECTIONS_STORAGE_KEY, JSON.stringify(activeRagCollectionIds || []));
  } catch (_) {}
}

export function updateDocumentsActiveBadge() {
  const badge = document.getElementById("documents-active-count-badge");
  if (!badge) return;
  const attCount = Array.isArray(currentChatAttachments) ? currentChatAttachments.length : 0;
  const colCount = Array.isArray(activeRagCollectionIds) ? activeRagCollectionIds.length : 0;
  badge.textContent = String(attCount + colCount);
  if (typeof syncChatToolsBadge === "function") {
    syncChatToolsBadge();
  }
}

export function formatTokensCompact(tokens) {
  const n = Number(tokens) || 0;
  if (n >= 1000) {
    const k = n / 1000;
    return (k >= 10 ? k.toFixed(0) : k.toFixed(1)) + "k";
  }
  return String(n);
}

export function getActiveModelContextWindow() {
  if (typeof serverContextWindow === "number" && serverContextWindow >= 2048) {
    return serverContextWindow;
  }
  const m = String(typeof activeModel !== "undefined" ? activeModel : "").toLowerCase();
  if (m.includes("gemini")) return 128000;
  if (m.includes("claude")) return 128000;
  if (m.includes("gpt-4")) return 128000;
  if (m.includes("qwen2.5") || m.includes("qwen3") || m.includes("gemma3") || m.includes("llama4")) return 32768;
  return 16384;
}

export function getAttachmentTokenEstimate(att) {
  if (!att || typeof att !== "object") return 0;
  if (typeof att.token_estimate === "number" && att.token_estimate >= 0) {
    return att.token_estimate;
  }
  if (typeof att.estimated_tokens === "number" && att.estimated_tokens >= 0) {
    return att.estimated_tokens;
  }
  return att.type === "image" ? 512 : Math.max(1, Math.ceil((Number(att.char_count) || 0) / 4));
}

export function isSafeImageDataUrl(url) {
  return typeof url === "string" && /^data:image\/(png|jpeg|jpg|webp|gif|bmp);base64,[A-Za-z0-9+/=]+$/i.test(url);
}

export function getAttachmentThumbnailUrl(att) {
  if (!att) return "";
  if (isSafeImageDataUrl(att.thumbnail_data_url)) return att.thumbnail_data_url;
  if (att.type === "image" && typeof att.image_base64 === "string" && att.image_base64.length > 0) {
    const mime = /^image\/(png|jpeg|jpg|webp|gif|bmp)$/i.test(att.mime_type || "") ? att.mime_type : "image/png";
    const candidate = `data:${mime};base64,${att.image_base64}`;
    if (isSafeImageDataUrl(candidate)) return candidate;
  }
  return "";
}

export function getAttachmentTypeIconSvg(att) {
  if (att && att.source === "url") {
    return `<svg class="att-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path></svg>`;
  }
  const ext = String(att?.type || (att?.name || "").split(".").pop() || "").toLowerCase();
  if (ext === "xlsx" || ext === "xls" || ext === "csv") {
    return `<svg class="att-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"></rect><line x1="3" y1="9" x2="21" y2="9"></line><line x1="3" y1="15" x2="21" y2="15"></line><line x1="9" y1="3" x2="9" y2="21"></line></svg>`;
  }
  if (ext === "image" || ["png", "jpg", "jpeg", "webp", "gif", "bmp"].includes(ext)) {
    return `<svg class="att-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>`;
  }
  return `<svg class="att-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>`;
}

export function getTruncationShortLabel(att) {
  if (!att || !att.truncated) return "";
  if (typeof att.total_sheets === "number" && typeof att.parsed_sheets === "number" && att.total_sheets > att.parsed_sheets) {
    return `${att.parsed_sheets} of ${att.total_sheets} sheets`;
  }
  return "Truncated";
}

export function createCompressedThumbnailDataUrl(dataUrl, maxDim = 160, quality = 0.72) {
  return new Promise((resolve) => {
    if (!isSafeImageDataUrl(dataUrl)) {
      resolve("");
      return;
    }
    try {
      const img = new Image();
      img.onload = () => {
        try {
          const w = img.naturalWidth || img.width || 1;
          const h = img.naturalHeight || img.height || 1;
          const scale = Math.min(1, maxDim / Math.max(w, h));
          const tw = Math.max(1, Math.round(w * scale));
          const th = Math.max(1, Math.round(h * scale));
          const canvas = document.createElement("canvas");
          canvas.width = tw;
          canvas.height = th;
          const ctx = canvas.getContext("2d");
          if (!ctx) {
            resolve(dataUrl.length <= MAX_STORED_THUMBNAIL_CHARS ? dataUrl : "");
            return;
          }
          ctx.drawImage(img, 0, 0, tw, th);
          let thumb = canvas.toDataURL("image/jpeg", quality);
          if (thumb.length > MAX_STORED_THUMBNAIL_CHARS) {
            thumb = canvas.toDataURL("image/jpeg", 0.5);
          }
          resolve(thumb.length <= MAX_STORED_THUMBNAIL_CHARS && isSafeImageDataUrl(thumb) ? thumb : "");
        } catch (_) {
          resolve(dataUrl.length <= MAX_STORED_THUMBNAIL_CHARS ? dataUrl : "");
        }
      };
      img.onerror = () => resolve(dataUrl.length <= MAX_STORED_THUMBNAIL_CHARS ? dataUrl : "");
      img.src = dataUrl;
    } catch (_) {
      resolve(dataUrl.length <= MAX_STORED_THUMBNAIL_CHARS ? dataUrl : "");
    }
  });
}

export function stripAttachmentForStorage(att) {
  if (!att || typeof att !== "object") return att;
  const estTok = getAttachmentTokenEstimate(att);
  const totalSheets = typeof att.total_sheets === "number"
    ? att.total_sheets
    : (typeof att.sheet_count === "number" && att.sheet_count > 0 ? att.sheet_count : null);
  const safeThumb = isSafeImageDataUrl(att.thumbnail_data_url) && att.thumbnail_data_url.length <= MAX_STORED_THUMBNAIL_CHARS
    ? att.thumbnail_data_url
    : "";
  return {
    attachment_id: att.attachment_id || "",
    session_id: att.session_id || ((typeof activeSessionId !== "undefined" && activeSessionId) ? activeSessionId : "default_session"),
    name: att.name || att.filename || "document",
    type: att.type || "file",
    mime_type: att.mime_type || "",
    size: Number(att.size) || 0,
    size_str: att.size_str || formatBytes(att.size || 0),
    char_count: Number(att.char_count) || 0,
    token_estimate: estTok,
    estimated_tokens: estTok,
    truncated: Boolean(att.truncated),
    truncation_reason: att.truncation_reason || "",
    total_sheets: totalSheets,
    parsed_sheets: typeof att.parsed_sheets === "number" ? att.parsed_sheets : null,
    page_count: Number(att.page_count) || 0,
    sheet_count: typeof att.sheet_count === "number" ? att.sheet_count : (totalSheets || 0),
    chunk_count: Number(att.chunk_count) || 0,
    rag_doc_id: att.rag_doc_id || "",
    auto_rag: Boolean(att.auto_rag),
    retrieval_mode: att.retrieval_mode || "",
    fit_mode: att.fit_mode || att.recommended_fit_mode || "inline",
    recommended_fit_mode: att.recommended_fit_mode || att.fit_mode || "inline",
    exceeds_window: Boolean(att.exceeds_window),
    context_window: att.context_window || (typeof getActiveContextWindowTokens === "function" ? getActiveContextWindowTokens() : getActiveModelContextWindow()),
    thumbnail_url: att.thumbnail_url || "",
    preview_url: att.preview_url || "",
    thumbnail_data_url: safeThumb,
    preview: String(att.preview || "").slice(0, 200),
    source: att.source || "picker",
    vault_saved: Boolean(att.vault_saved || att.attachment_id),
  };
}

export async function loadAttachmentThumbnailIntoElement(att, imgEl) {
  if (!att || !imgEl || !att.thumbnail_url) return;
  const cacheKey = att.attachment_id || att.thumbnail_url;
  if (attachmentThumbCache.has(cacheKey)) {
    imgEl.src = attachmentThumbCache.get(cacheKey);
    return;
  }
  try {
    const url = att.thumbnail_url.startsWith("http") ? att.thumbnail_url : `${API_BASE}${att.thumbnail_url}`;
    const res = await fetch(url);
    if (!res.ok) return;
    const blob = await res.blob();
    const dataUrl = await new Promise((resolve) => {
      const fr = new FileReader();
      fr.onload = () => resolve(typeof fr.result === "string" ? fr.result : "");
      fr.onerror = () => resolve("");
      fr.readAsDataURL(blob);
    });
    if (dataUrl && isSafeImageDataUrl(dataUrl)) {
      attachmentThumbCache.set(cacheKey, dataUrl);
      imgEl.src = dataUrl;
    }
  } catch (_) {}
}

export function hydrateAttachmentThumbnailsInContainer(container, attachments) {
  if (!container || !Array.isArray(attachments) || attachments.length === 0) return;
  const byId = new Map();
  attachments.forEach((a) => {
    if (a && a.attachment_id && a.thumbnail_url) byId.set(a.attachment_id, a);
  });
  container.querySelectorAll("img[data-att-thumb-id]").forEach((imgEl) => {
    const aid = imgEl.getAttribute("data-att-thumb-id");
    const att = byId.get(aid);
    if (att) loadAttachmentThumbnailIntoElement(att, imgEl);
  });
}

let pendingAttachmentParses = [];
let pendingAttachmentSeq = 0;
export const renderedAttachmentPreviewRegistry = new Map();
let renderedAttachmentPreviewSeq = 0;
let attachmentPreviewAbortController = null;
let attachmentPreviewRequestSeq = 0;
let attachmentPreviewModalWired = false;

export function hasPendingAttachmentParses() {
  return Array.isArray(pendingAttachmentParses) && pendingAttachmentParses.length > 0;
}

export function getPendingAttachmentCount() {
  return Array.isArray(pendingAttachmentParses) ? pendingAttachmentParses.length : 0;
}

export function getPendingAttachmentWaitLabel() {
  const count = getPendingAttachmentCount();
  if (count <= 0) return "";
  return count === 1
    ? "Waiting for 1 attachment to finish..."
    : `Waiting for ${count} attachments to finish...`;
}

export function syncAttachmentSendGuardState(options = {}) {
  const count = getPendingAttachmentCount();
  const waitLabel = getPendingAttachmentWaitLabel();
  const waitStatusEl = document.getElementById("composer-attachment-wait-status");
  if (waitStatusEl) {
    if (count > 0) {
      waitStatusEl.textContent = waitLabel;
      waitStatusEl.classList.remove("hidden");
    } else {
      waitStatusEl.textContent = "";
      waitStatusEl.classList.add("hidden");
    }
  }
  if (typeof setSendButtonState === "function") {
    const generating = typeof isSessionGenerating === "function" && isSessionGenerating(activeSessionId);
    setSendButtonState(generating ? "generating" : "idle");
  }
  if (options && options.announce && count > 0 && window.HugurA11yLive && typeof window.HugurA11yLive.announceStatus === "function") {
    window.HugurA11yLive.announceStatus(waitLabel, { force: Boolean(options.force) });
  }
}

export function cancelPendingAttachment(pendingId) {
  if (!pendingId) return;
  const idx = pendingAttachmentParses.findIndex((p) => p && p.id === pendingId);
  if (idx === -1) return;
  const entry = pendingAttachmentParses[idx];
  entry.canceled = true;
  pendingAttachmentParses.splice(idx, 1);
  try {
    if (entry.reader && entry.reader.readyState === 1) {
      entry.reader.abort();
    }
  } catch (_) {}
  try {
    if (entry.abortController) {
      entry.abortController.abort();
    }
  } catch (_) {}
  renderChatAttachmentsTray();
  syncAttachmentSendGuardState();
  if (window.HugurA11yLive && typeof window.HugurA11yLive.announceStatus === "function") {
    window.HugurA11yLive.announceStatus(`Canceled attachment ${entry.name || ""}`.trim(), { force: true });
  }
}

export function registerRenderedAttachmentForPreview(att) {
  if (!att || typeof att !== "object") return "";
  const key = att.attachment_id
    ? `att:${att.attachment_id}:${++renderedAttachmentPreviewSeq}`
    : `att:local:${++renderedAttachmentPreviewSeq}`;
  renderedAttachmentPreviewRegistry.set(key, att);
  if (renderedAttachmentPreviewRegistry.size > 200) {
    const oldestKey = renderedAttachmentPreviewRegistry.keys().next().value;
    if (oldestKey !== undefined) renderedAttachmentPreviewRegistry.delete(oldestKey);
  }
  return key;
}

export function buildAttachmentPreviewMetaText(att) {
  if (!att || typeof att !== "object") return "";
  const isImg = att.type === "image";
  const tok = getAttachmentTokenEstimate(att);
  const parts = [];
  if (isImg) {
    if (att.size_str || att.size) parts.push(att.size_str || formatBytes(att.size));
    parts.push(`${tok.toLocaleString()} tokens`);
  } else {
    if (att.page_count > 0) parts.push(`${att.page_count} page${att.page_count === 1 ? "" : "s"}`);
    else if (att.sheet_count > 0) parts.push(`${att.sheet_count} sheet${att.sheet_count === 1 ? "" : "s"}`);
    else if (att.size_str || att.size) parts.push(att.size_str || formatBytes(att.size));
    if (att.chunk_count > 0) parts.push(`${att.chunk_count} section${att.chunk_count === 1 ? "" : "s"} indexed`);
    parts.push(`${tok.toLocaleString()} tokens`);
  }
  return parts.join(" · ");
}

export function closeAttachmentPreviewModal() {
  attachmentPreviewRequestSeq++;
  if (attachmentPreviewAbortController) {
    try {
      attachmentPreviewAbortController.abort();
    } catch (_) {}
    attachmentPreviewAbortController = null;
  }
  const modal = document.getElementById("attachment-preview-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.style.display = "none";
}

export function ensureAttachmentPreviewModalWired() {
  if (attachmentPreviewModalWired) return;
  const modal = document.getElementById("attachment-preview-modal");
  if (!modal) return;
  attachmentPreviewModalWired = true;
  const closeBtn = document.getElementById("btn-close-attachment-preview");
  if (closeBtn) {
    closeBtn.addEventListener("click", closeAttachmentPreviewModal);
  }
  modal.addEventListener("click", (e) => {
    if (e.target === modal) {
      closeAttachmentPreviewModal();
    }
  });
}

export async function openAttachmentPreviewModal(att) {
  if (!att || typeof att !== "object") return;
  ensureAttachmentPreviewModalWired();
  const modal = document.getElementById("attachment-preview-modal");
  const titleEl = document.getElementById("attachment-preview-title");
  const metaEl = document.getElementById("attachment-preview-meta");
  const iconEl = document.getElementById("attachment-preview-icon");
  const truncEl = document.getElementById("attachment-preview-truncation");
  const imgWrap = document.getElementById("attachment-preview-image-wrap");
  const imgEl = document.getElementById("attachment-preview-image");
  const textWrap = document.getElementById("attachment-preview-text-wrap");
  const textEl = document.getElementById("attachment-preview-text");
  const noteEl = document.getElementById("attachment-preview-note");
  const noteTextEl = document.getElementById("attachment-preview-note-text");
  if (!modal || !titleEl) return;

  if (attachmentPreviewAbortController) {
    try {
      attachmentPreviewAbortController.abort();
    } catch (_) {}
    attachmentPreviewAbortController = null;
  }
  const reqSeq = ++attachmentPreviewRequestSeq;

  const isImg = att.type === "image";
  titleEl.textContent = att.name || att.filename || "Attachment";
  if (metaEl) metaEl.textContent = buildAttachmentPreviewMetaText(att);
  if (iconEl) iconEl.innerHTML = getAttachmentTypeIconSvg(att);

  if (truncEl) {
    if (att.truncated) {
      truncEl.textContent = att.truncation_reason || "Attachment content was truncated to fit processing limits.";
      truncEl.classList.remove("hidden");
    } else {
      truncEl.textContent = "";
      truncEl.classList.add("hidden");
    }
  }

  if (isImg) {
    if (textWrap) textWrap.classList.add("hidden");
    if (noteEl) noteEl.classList.add("hidden");
    if (imgWrap && imgEl) {
      imgEl.alt = att.name || "Attached image";
      imgEl.removeAttribute("src");
      imgWrap.classList.remove("hidden");
      let fullImgSrc = "";
      if (typeof att.image_base64 === "string" && att.image_base64.length > 0) {
        const mime = /^image\/(png|jpeg|jpg|webp|gif|bmp)$/i.test(att.mime_type || "") ? att.mime_type : "image/png";
        const candidate = `data:${mime};base64,${att.image_base64}`;
        if (isSafeImageDataUrl(candidate)) fullImgSrc = candidate;
      }
      if (!fullImgSrc && isSafeImageDataUrl(att.thumbnail_data_url)) {
        fullImgSrc = att.thumbnail_data_url;
      }
      if (fullImgSrc) {
        imgEl.src = fullImgSrc;
      } else if (att.thumbnail_url) {
        loadAttachmentThumbnailIntoElement(att, imgEl);
      }
    }
  } else {
    if (imgWrap) imgWrap.classList.add("hidden");
    if (textWrap && textEl) {
      textWrap.classList.remove("hidden");
      const localPreview = String(att.preview || "").trim() || String(att.content || "").trim().slice(0, 2000);
      if (localPreview) {
        textEl.textContent = localPreview;
      } else {
        const previewPath = att.preview_url || (
          att.session_id && att.attachment_id
            ? `/api/chat/attachments/${encodeURIComponent(att.session_id)}/${encodeURIComponent(att.attachment_id)}/preview`
            : ""
        );
        if (previewPath) {
          textEl.textContent = "Loading preview...";
          const controller = new AbortController();
          attachmentPreviewAbortController = controller;
          const fetchUrl = previewPath.startsWith("http") ? previewPath : `${API_BASE}${previewPath}`;
          fetch(fetchUrl, { signal: controller.signal })
            .then((res) => (res.ok ? res.json() : null))
            .then((data) => {
              if (reqSeq !== attachmentPreviewRequestSeq) return;
              const fetchedAtt = data && data.success && data.attachment ? data.attachment : null;
              if (fetchedAtt) {
                if (typeof fetchedAtt.preview === "string" && fetchedAtt.preview.trim()) {
                  att.preview = fetchedAtt.preview;
                  textEl.textContent = fetchedAtt.preview;
                } else {
                  textEl.textContent = "No text excerpt available for this attachment.";
                }
                if (metaEl) {
                  metaEl.textContent = buildAttachmentPreviewMetaText({ ...att, ...fetchedAtt });
                }
                if (truncEl && fetchedAtt.truncated && fetchedAtt.truncation_reason) {
                  truncEl.textContent = fetchedAtt.truncation_reason;
                  truncEl.classList.remove("hidden");
                }
              } else {
                textEl.textContent = "Preview unavailable for this attachment.";
              }
            })
            .catch((err) => {
              if (reqSeq !== attachmentPreviewRequestSeq || (err && err.name === "AbortError")) return;
              textEl.textContent = "Could not load attachment preview.";
            });
        } else {
          textEl.textContent = "No text excerpt available for this attachment.";
        }
      }
    }
    if (noteEl && noteTextEl) {
      const fitMode = att.fit_mode || att.recommended_fit_mode || "inline";
      if (fitMode === "auto_chunk" || att.auto_rag) {
        noteTextEl.textContent = "Smart excerpts sends the most relevant sections to stay within context limits";
      } else {
        noteTextEl.textContent = "Full file sends the entire extracted text in your prompt";
      }
      noteEl.classList.remove("hidden");
    }
  }

  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

export function renderChatAttachmentsTray() {
  if (typeof updateDocumentsActiveBadge === "function") updateDocumentsActiveBadge();
  if (!chatAttachmentsTray) return;
  const atts = Array.isArray(currentChatAttachments) ? currentChatAttachments : [];
  const pending = (typeof pendingAttachmentParses !== "undefined" && Array.isArray(pendingAttachmentParses))
    ? pendingAttachmentParses
    : [];
  const activeCols = (typeof activeRagCollectionIds !== "undefined" && Array.isArray(activeRagCollectionIds) ? activeRagCollectionIds : [])
    .map(cid => {
      const found = (typeof ragCollections !== "undefined" && Array.isArray(ragCollections) ? ragCollections : []).find(c => c.id === cid);
      return found ? { id: found.id, name: found.name, file_count: found.file_count || 0 } : null;
    })
    .filter(Boolean);

  if (atts.length === 0 && pending.length === 0 && activeCols.length === 0) {
    chatAttachmentsTray.innerHTML = "";
    chatAttachmentsTray.classList.add("hidden");
    return;
  }
  chatAttachmentsTray.classList.remove("hidden");
  const ctxWin = typeof getActiveContextWindowTokens === "function"
    ? getActiveContextWindowTokens()
    : getActiveModelContextWindow();
  const visionReady = typeof hasVisionModelInstalled === "function" ? hasVisionModelInstalled() : false;
  const fmtTokens = typeof formatTokensCompact === "function" ? formatTokensCompact : formatTokenCount;
  const isCollapsed = typeof attachmentInspectorCollapsed !== "undefined" && Boolean(attachmentInspectorCollapsed);

  const colHtml = activeCols.map((col) => `
    <div class="chat-attachment-chip is-collection-chip" title="Active Local Collection: ${escapeHtml(col.name)} (${col.file_count} files)">
      <span class="rag-status-dot" aria-hidden="true"></span>
      <span class="att-name">Collection: ${escapeHtml(col.name)} · Active</span>
      ${renderAccessibleIconButtonHtml({
        label: `Deactivate collection ${col.name || ""}`.trim(),
        title: "Deactivate collection",
        className: "att-remove",
        attrs: { "data-action": "deactivate-rag-collection", "data-col-id": String(col.id) },
        iconText: "&times;",
      })}
    </div>
  `).join("");

  let dockHtml = "";
  const totalDockCount = atts.length + pending.length;
  if (totalDockCount > 0) {
    let effectiveContextTokens = 0;
    atts.forEach((att) => {
      const tok = getAttachmentTokenEstimate(att);
      const effectiveFitMode = att.fit_mode || att.recommended_fit_mode || (att.auto_rag ? "auto_chunk" : "inline");
      if (att.type !== "image" && effectiveFitMode === "auto_chunk") {
        // Smart excerpts injects top-k sections (~1.6k tokens) instead of the entire file
        effectiveContextTokens += Math.min(tok, Math.max(1200, Math.round(ctxWin * 0.12)));
      } else {
        effectiveContextTokens += tok;
      }
    });
    const pct = Math.min(100, Math.round((effectiveContextTokens / Math.max(1, ctxWin)) * 100));
    const overCtx = effectiveContextTokens > ctxWin;
    const hasImages = atts.some((a) => a.type === "image") || pending.some((p) => p.isImage);

    const pendingRowsHtml = pending.map((item) => `
      <div class="aid-row aid-row-pending" data-pending-id="${escapeHtml(item.id)}">
        <div class="aid-row-main">
          <div class="aid-thumb-box" aria-hidden="true">${getAttachmentTypeIconSvg({ name: item.name, type: item.isImage ? "image" : "file" })}</div>
          <div class="aid-meta">
            <div class="aid-name-row">
              <span class="aid-filename" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
              <span class="aid-pending-size">${escapeHtml(item.size_str || formatBytes(item.size))}</span>
            </div>
            <div class="aid-pending-progress-row">
              <div class="aid-pending-progress-track" role="progressbar" aria-label="${escapeHtml(item.stage || "Reading file...")} ${escapeHtml(item.name)}">
                <div class="aid-pending-progress-bar"></div>
              </div>
              <span class="aid-pending-stage">${escapeHtml(item.stage || "Reading file...")}</span>
            </div>
          </div>
        </div>
        <div class="aid-row-actions">
          <button type="button" class="aid-cancel-btn" data-action="cancel-pending-attachment" data-pending-id="${escapeHtml(item.id)}" aria-label="Cancel ${escapeHtml(item.name)}">Cancel</button>
        </div>
      </div>
    `).join("");

    const rowsHtml = atts.map((att, idx) => {
      const isImg = att.type === "image";
      const isRag = !isImg && !!(att.auto_rag && att.chunk_count > 0);
      const tok = getAttachmentTokenEstimate(att);
      const tokStr = `${formatTokenCount(tok)} tokens`;
      const isPasted = att.source === "paste" || att.source === "pasted";
      const fitMode = att.fit_mode || att.recommended_fit_mode || "inline";
      const isAutoChunk = fitMode === "auto_chunk";
      const showModeToggle = !isImg && (att.exceeds_window || tok > Math.round(ctxWin * 0.4) || isAutoChunk);
      const truncLabel = getTruncationShortLabel(att);
      const thumbUrl = getAttachmentThumbnailUrl(att);

      let subMetaHtml = "";
      if (isImg) {
        subMetaHtml = `${escapeHtml(att.size_str || formatBytes(att.size))} &middot; ${tokStr}`;
      } else {
        const parts = [];
        if (att.page_count > 0) parts.push(`${att.page_count} page${att.page_count === 1 ? "" : "s"}`);
        else if (att.sheet_count > 0) parts.push(`${att.sheet_count} sheet${att.sheet_count === 1 ? "" : "s"}`);
        else parts.push(escapeHtml(att.size_str || formatBytes(att.size)));
        if (isRag || att.chunk_count > 0) {
          parts.push(`${att.chunk_count} section${att.chunk_count === 1 ? "" : "s"} indexed`);
        }
        parts.push(tokStr);
        if (att.exceeds_window || tok > ctxWin) {
          parts.push(`<span class="aid-exceeds" title="This file is larger than the active model's context window. Use Smart excerpts to send the most relevant sections.">Over context limit</span>`);
        }
        subMetaHtml = parts.join(" &middot; ");
      }

      const thumbInnerHtml = isImg
        ? (thumbUrl
          ? `<img alt="${escapeHtml(att.name)}" data-att-thumb-id="${escapeHtml(att.attachment_id || "")}" src="${thumbUrl}" />`
          : `<img alt="${escapeHtml(att.name)}" data-att-thumb-id="${escapeHtml(att.attachment_id || "")}" src="" />`)
        : getAttachmentTypeIconSvg(att);

      const thumbHtml = `<button type="button" class="aid-thumb-box aid-thumb-trigger" data-action="preview-chat-attachment" data-att-idx="${idx}" title="Preview ${escapeHtml(att.name)}" aria-label="Preview ${escapeHtml(att.name)}">${thumbInnerHtml}</button>`;

      const truncBadgeHtml = att.truncated
        ? `<span class="att-trunc-badge" title="${escapeHtml(att.truncation_reason || "Attachment content was truncated")}">${escapeHtml(truncLabel)}</span>`
        : "";

      const modeToggleHtml = showModeToggle ? `
        <div class="aid-mode-toggle" role="group" aria-label="Context fit mode for ${escapeHtml(att.name)}">
          <button type="button" class="aid-mode-btn ${isAutoChunk ? "active" : ""}" aria-pressed="${isAutoChunk ? "true" : "false"}" data-action="set-chat-attachment-fit-mode" data-att-idx="${idx}" data-fit-mode="auto_chunk" title="Sends the most relevant sections to stay within context limits">Smart excerpts</button>
          <button type="button" class="aid-mode-btn ${!isAutoChunk ? "active" : ""}" aria-pressed="${!isAutoChunk ? "true" : "false"}" data-action="set-chat-attachment-fit-mode" data-att-idx="${idx}" data-fit-mode="inline" title="Sends the entire extracted file in your prompt">Full file</button>
        </div>
      ` : "";

      return `
        <div class="aid-row ${att.truncated ? "is-truncated" : ""}" data-attachment-id="${escapeHtml(att.attachment_id || "")}">
          <div class="aid-row-main">
            ${thumbHtml}
            <div class="aid-meta">
              <div class="aid-name-row">
                <span class="aid-filename" title="${escapeHtml(att.name)}">${escapeHtml(att.name)}</span>
                ${truncBadgeHtml}
                ${isPasted ? `<span class="aid-source-badge">Pasted</span>` : ""}
              </div>
              <div class="aid-submeta">${subMetaHtml}</div>
            </div>
          </div>
          <div class="aid-row-actions">
            ${modeToggleHtml}
            <button type="button" class="aid-preview-btn" data-action="preview-chat-attachment" data-att-idx="${idx}" aria-label="Preview ${escapeHtml(att.name)}">Preview</button>
            ${renderAccessibleIconButtonHtml({
              label: `Remove ${att.name || "attachment"}`.trim(),
              title: "Remove attachment",
              className: "aid-remove-btn",
              attrs: { "data-action": "remove-chat-attachment", "data-att-idx": String(idx) },
              iconHtml: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12"></path></svg>`,
            })}
          </div>
        </div>
      `;
    }).join("");

    const visionLabel = visionReady
      ? `<span class="aid-vision-pill"><span class="aid-status-dot"></span><span>Vision Ready</span></span>`
      : (hasImages
        ? `<span class="aid-vision-pill"><span class="aid-status-dot warn"></span><span>No Vision Model</span></span>`
        : `<span class="aid-vision-pill aid-vision-pill-neutral"><span>Text model</span></span>`);

    dockHtml = `
      <section class="attachment-inspector-dock ${isCollapsed ? "collapsed" : ""}" id="attachment-inspector-dock">
        <div class="aid-header">
          <div class="aid-header-left">
            <span class="aid-title">Attachments (${totalDockCount}) &middot; Saved locally</span>
            ${visionLabel}
          </div>
          <div class="aid-header-right">
            <div class="aid-ctx-meter" title="Estimated prompt attachment tokens vs active model context window">
              <span>Context ${fmtTokens(effectiveContextTokens)} / ${fmtTokens(ctxWin)} tokens</span>
              <div class="aid-ctx-bar"><div class="aid-ctx-fill ${overCtx ? "over" : ""}" style="width: ${pct}%;"></div></div>
            </div>
            ${renderAccessibleIconButtonHtml({
              label: "Toggle Attachment Inspector",
              title: "Collapse or expand attachment inspector",
              className: "aid-collapse-btn",
              attrs: { "data-action": "toggle-attachment-inspector-dock" },
              iconHtml: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M18 15l-6-6-6 6"></path></svg>`,
            })}
          </div>
        </div>
        <div class="aid-rows" id="aid-rows">${pendingRowsHtml}${rowsHtml}</div>
      </section>
    `;
  }

  chatAttachmentsTray.innerHTML = dockHtml + colHtml;

  if (typeof AriaTabController !== "undefined" && typeof AriaTabController.syncAriaPressed === "function") {
    chatAttachmentsTray.querySelectorAll(".aid-mode-toggle").forEach((group) => {
      const modeBtns = group.querySelectorAll(".aid-mode-btn");
      AriaTabController.syncAriaPressed(modeBtns, (btn) => btn.classList.contains("active"));
    });
  }

  if (atts.length > 0 && typeof hydrateAttachmentThumbnailsInContainer === "function") {
    hydrateAttachmentThumbnailsInContainer(chatAttachmentsTray, atts);
  }
}

export function toggleAttachmentInspectorDock() {
  attachmentInspectorCollapsed = !attachmentInspectorCollapsed;
  renderChatAttachmentsTray();
}

export function setChatAttachmentFitMode(idx, mode) {
  if (idx >= 0 && idx < currentChatAttachments.length && (mode === "auto_chunk" || mode === "inline")) {
    currentChatAttachments[idx].fit_mode = mode;
    savePinnedChatAttachments();
    renderChatAttachmentsTray();
  }
}

export function deactivateRagCollection(colId) {
  if (!colId) return;
  activeRagCollectionIds = activeRagCollectionIds.filter(id => id !== colId);
  saveActiveRagCollections();
  renderRagCollectionsList();
  renderChatAttachmentsTray();
}

export function removeChatAttachment(idx) {
  if (idx >= 0 && idx < currentChatAttachments.length) {
    const removed = currentChatAttachments.splice(idx, 1)[0];
    savePinnedChatAttachments();
    renderChatAttachmentsTray();
    if (removed && removed.attachment_id) {
      fetch(`${API_BASE}/api/chat/attachments/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: removed.session_id || activeSessionId || "default_session",
          attachment_id: removed.attachment_id,
        }),
      }).catch(() => {});
    }
  }
}

export async function parseAndAddAttachment(file, options = {}) {
  if (!file) return;
  const opts = typeof options === "string" ? { source: options } : (options || {});
  const sourceVal = opts.source || "picker";
  const rawName = file.name || (file.type && file.type.startsWith("image/") ? `pasted-image-${Date.now()}.${(file.type.split("/")[1] || "png").replace("jpeg", "jpg")}` : `attachment-${Date.now()}.txt`);
  const ext = rawName.split(".").pop().toLowerCase();
  const isImageFile = ["png", "jpg", "jpeg", "webp", "gif", "bmp"].includes(ext) || (String(file.type || "").startsWith("image/") && !String(file.type || "").toLowerCase().includes("svg"));
  if (isImageFile && !hasVisionModelInstalled()) {
    showToast(
      "Image attachment disabled: Install a local vision model (e.g. gemma3:12b, qwen2.5vl, MiniCPM-V, Pixtral, or LLaVA) or configure a cloud vision API key to attach images.",
      "warning",
      "Vision Model Required"
    );
    return;
  }
  const pendingList = (typeof pendingAttachmentParses !== "undefined" && Array.isArray(pendingAttachmentParses))
    ? pendingAttachmentParses
    : null;
  const pendingCount = pendingList ? pendingList.length : 0;
  if (currentChatAttachments.length + pendingCount >= MAX_ATTACHMENTS_PER_MESSAGE) {
    showToast(`Maximum ${MAX_ATTACHMENTS_PER_MESSAGE} attachments per message reached.`, "warning", "Attachment Limit");
    return;
  }
  if (file.size > MAX_SINGLE_ATTACHMENT_BYTES) {
    showToast(`File ${rawName} is too large (> 50MB)`, "warning");
    return;
  }
  const currentTotalBytes =
    currentChatAttachments.reduce((sum, a) => sum + (Number(a.size) || 0), 0) +
    (pendingList ? pendingList.reduce((sum, p) => sum + (Number(p.size) || 0), 0) : 0);
  if (currentTotalBytes + (Number(file.size) || 0) > MAX_TOTAL_ATTACHMENT_BYTES) {
    showToast(`Total attachment payload exceeds 100 MB limit for a single message.`, "warning", "Payload Limit");
    return;
  }

  const abortController = typeof AbortController === "function" ? new AbortController() : { signal: undefined, abort() {} };
  const pendingSeqVal = typeof pendingAttachmentSeq !== "undefined" ? ++pendingAttachmentSeq : 0;
  const pendingId = `pending-att-${Date.now()}-${pendingSeqVal}`;
  const reader = new FileReader();
  const pendingEntry = {
    id: pendingId,
    name: rawName,
    size: Number(file.size) || 0,
    size_str: formatBytes(file.size || 0),
    isImage: isImageFile,
    source: sourceVal,
    stage: "Reading file...",
    abortController,
    reader,
    canceled: false,
  };

  const cleanupPendingEntry = () => {
    if (pendingList) {
      const idx = pendingList.findIndex((p) => p && p.id === pendingId);
      if (idx !== -1) {
        pendingList.splice(idx, 1);
      }
    }
    if (typeof renderChatAttachmentsTray === "function") renderChatAttachmentsTray();
    if (typeof syncAttachmentSendGuardState === "function") syncAttachmentSendGuardState();
  };

  if (pendingList) {
    pendingList.push(pendingEntry);
  }
  if (typeof attachmentInspectorCollapsed !== "undefined") {
    attachmentInspectorCollapsed = false;
  }
  if (typeof renderChatAttachmentsTray === "function") renderChatAttachmentsTray();
  if (typeof syncAttachmentSendGuardState === "function") syncAttachmentSendGuardState({ announce: true });

  return new Promise((resolve) => {
    reader.onload = async () => {
      if (pendingEntry.canceled) {
        cleanupPendingEntry();
        resolve();
        return;
      }
      try {
        pendingEntry.stage = "Extracting text...";
        renderChatAttachmentsTray();
        const resultStr = reader.result;
        const commaIdx = resultStr.indexOf(",");
        const base64Data = commaIdx >= 0 ? resultStr.substring(commaIdx + 1) : resultStr;
        const targetSid = (typeof activeSessionId !== "undefined" && activeSessionId) ? activeSessionId : "default_session";
        const isEphemeralUpload = typeof isTemporarySession === "function" ? isTemporarySession(targetSid) : false;
        const res = await fetch(`${API_BASE}/api/chat/parse_file`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: abortController.signal,
          body: JSON.stringify({
            name: rawName,
            size: file.size,
            mime_type: file.type || "",
            session_id: targetSid,
            ephemeral: isEphemeralUpload,
            model: (typeof activeModel !== "undefined" && activeModel) ? activeModel : "",
            source: sourceVal,
            base64: base64Data
          })
        });
        const data = await res.json();
        if (pendingEntry.canceled) {
          cleanupPendingEntry();
          resolve();
          return;
        }
        if (data.success) {
          if (typeof data.context_window === "number" && data.context_window >= 2048) {
            serverContextWindow = data.context_window;
          } else if (data.context_window) {
            serverContextWindow = Number(data.context_window) || serverContextWindow;
          }
          const mimeType = data.mime_type || file.type || (isImageFile ? `image/${ext === "jpg" ? "jpeg" : (ext || "png")}` : "text/plain");
          const isImg = data.type === "image" || isImageFile;
          const isAutoRag = !!(data.auto_rag && data.rag_doc_id);
          let thumbUrl = "";
          if (isImg && typeof createCompressedThumbnailDataUrl === "function") {
            const rawDataUrl = isSafeImageDataUrl(resultStr)
              ? resultStr
              : (data.image_base64 ? `data:${mimeType};base64,${data.image_base64}` : "");
            if (rawDataUrl) {
              thumbUrl = await createCompressedThumbnailDataUrl(rawDataUrl);
            }
          }
          if (pendingEntry.canceled) {
            cleanupPendingEntry();
            resolve();
            return;
          }
          const estTokens = typeof data.token_estimate === "number"
            ? data.token_estimate
            : (typeof data.estimated_tokens === "number"
              ? data.estimated_tokens
              : (isImg ? 512 : Math.max(1, Math.ceil((data.char_count || 0) / 4))));
          const totalSheets = typeof data.total_sheets === "number"
            ? data.total_sheets
            : (typeof data.sheet_count === "number" && data.sheet_count > 0 ? data.sheet_count : null);
          const attObj = {
            attachment_id: data.attachment_id || "",
            session_id: data.session_id || ((typeof activeSessionId !== "undefined" && activeSessionId) ? activeSessionId : "default_session"),
            name: data.filename || rawName,
            type: data.type || (isImg ? "image" : "file"),
            mime_type: mimeType,
            size: data.size || file.size,
            size_str: formatBytes(data.size || file.size),
            char_count: data.char_count || 0,
            estimated_tokens: estTokens,
            token_estimate: estTokens,
            truncated: Boolean(data.truncated),
            truncation_reason: data.truncation_reason || "",
            total_sheets: totalSheets,
            parsed_sheets: typeof data.parsed_sheets === "number" ? data.parsed_sheets : null,
            sheet_count: typeof data.sheet_count === "number" ? data.sheet_count : (totalSheets || 0),
            page_count: typeof data.page_count === "number" ? data.page_count : 0,
            chunk_count: typeof data.chunk_count === "number" ? data.chunk_count : 0,
            rag_doc_id: data.rag_doc_id || "",
            auto_rag: isAutoRag,
            retrieval_mode: data.retrieval_mode || "",
            fit_mode: data.fit_mode || data.recommended_fit_mode || "inline",
            recommended_fit_mode: data.recommended_fit_mode || data.fit_mode || "inline",
            exceeds_window: Boolean(data.exceeds_window),
            context_window: data.context_window || getActiveModelContextWindow(),
            thumbnail_url: data.thumbnail_url || "",
            preview_url: data.preview_url || "",
            vault_saved: Boolean(data.vault_saved || data.attachment_id),
            content: data.content || "",
            image_base64: data.image_base64 || null,
            thumbnail_data_url: thumbUrl,
            source: data.source || sourceVal,
            preview: data.preview || ""
          };
          currentChatAttachments.push(attObj);
          savePinnedChatAttachments();
          attachmentInspectorCollapsed = false;
          cleanupPendingEntry();
          if (data.truncated && data.truncation_reason) {
            showToast(`Attached ${attObj.name} (${data.truncation_reason})`, "warning");
          } else {
            const modeNote = isAutoRag
              ? ` · ${data.chunk_count} section${data.chunk_count === 1 ? "" : "s"} indexed`
              : (attObj.fit_mode === "auto_chunk" ? " · Smart excerpts" : "");
            showToast(`Saved locally: ${attObj.name} (${attObj.size_str}${modeNote})`, "success");
          }
        } else {
          cleanupPendingEntry();
          showToast(`Failed to attach ${rawName}: ${data.error || "Unknown error"}`, "error");
        }
      } catch (err) {
        cleanupPendingEntry();
        if (!pendingEntry.canceled && (!err || err.name !== "AbortError")) {
          showToast(`Error attaching ${rawName}: ${err.message}`, "error");
        }
      }
      resolve();
    };
    reader.onerror = () => {
      cleanupPendingEntry();
      if (!pendingEntry.canceled) {
        showToast(`Could not read ${rawName}`, "error");
      }
      resolve();
    };
    reader.onabort = () => {
      cleanupPendingEntry();
      resolve();
    };
    reader.readAsDataURL(file);
  });
}


registerCompatGlobals({ getFollowUpPrefs, abortPendingFollowupRequest, syncComposerFollowupGhost, setComposerFollowupGhostText, clearFollowupGhostText, clearRenderedFollowupChips, buildFollowupChipsHtml, handleFollowupChipClick, attachFollowupChipHandlers, renderFollowupChipsForMessageEl, populateFollowUpModelSelector, requestAndRenderFollowups, setupPcControlBar, setupSlashCommands, isSkillsViewActive, loadAgencyCatalog, getFilteredAgencyAgentsWithTotal, getFilteredAgencyAgents, setupMentionAutocomplete, detectContextAtCursor, isContextUrlQuery, normalizeContextUrl, toggleRagCollectionById, attachUrlToChat, setupContextAutocomplete, formatBytes, formatTokenCount, loadPersistedRagState, savePinnedChatAttachments, saveActiveRagCollections, updateDocumentsActiveBadge, formatTokensCompact, getActiveModelContextWindow, getAttachmentTokenEstimate, isSafeImageDataUrl, getAttachmentThumbnailUrl, getAttachmentTypeIconSvg, getTruncationShortLabel, createCompressedThumbnailDataUrl, stripAttachmentForStorage, loadAttachmentThumbnailIntoElement, hydrateAttachmentThumbnailsInContainer, hasPendingAttachmentParses, getPendingAttachmentCount, getPendingAttachmentWaitLabel, syncAttachmentSendGuardState, cancelPendingAttachment, registerRenderedAttachmentForPreview, buildAttachmentPreviewMetaText, closeAttachmentPreviewModal, ensureAttachmentPreviewModalWired, openAttachmentPreviewModal, renderChatAttachmentsTray, toggleAttachmentInspectorDock, setChatAttachmentFitMode, deactivateRagCollection, removeChatAttachment, parseAndAddAttachment, ChatAutocompleteController, FOLLOWUP_PREF_KEYS, ZERO_ARG_SLASH_COMMANDS, chatAutocompleteController, MAX_SINGLE_ATTACHMENT_BYTES, MAX_ATTACHMENTS_PER_MESSAGE, MAX_TOTAL_ATTACHMENT_BYTES, MAX_STORED_THUMBNAIL_CHARS, PINNED_ATTACHMENTS_STORAGE_KEY, ACTIVE_RAG_COLLECTIONS_STORAGE_KEY, DEFAULT_RAG_EMBEDDING_MODEL_META, renderedAttachmentPreviewRegistry }, "chat/followups.js");
defineGlobalState("activeFollowupAbortController", () => activeFollowupAbortController, (__v) => { activeFollowupAbortController = __v; });
defineGlobalState("activeFollowupRequestSeq", () => activeFollowupRequestSeq, (__v) => { activeFollowupRequestSeq = __v; });
defineGlobalState("activeFollowupGhostText", () => activeFollowupGhostText, (__v) => { activeFollowupGhostText = __v; });
defineGlobalState("agencyCatalog", () => agencyCatalog, (__v) => { agencyCatalog = __v; });
defineGlobalState("agencyDivisions", () => agencyDivisions, (__v) => { agencyDivisions = __v; });
defineGlobalState("agencyCatalogLoaded", () => agencyCatalogLoaded, (__v) => { agencyCatalogLoaded = __v; });
defineGlobalState("agencyCatalogInFlight", () => agencyCatalogInFlight, (__v) => { agencyCatalogInFlight = __v; });
defineGlobalState("_agencyDirectoryRendered", () => _agencyDirectoryRendered, (__v) => { _agencyDirectoryRendered = __v; });
defineGlobalState("activeMentionIndex", () => activeMentionIndex, (__v) => { activeMentionIndex = __v; });
defineGlobalState("activeMentionDivision", () => activeMentionDivision, (__v) => { activeMentionDivision = __v; });
defineGlobalState("currentMentionRange", () => currentMentionRange, (__v) => { currentMentionRange = __v; });
defineGlobalState("activeContextIndex", () => activeContextIndex, (__v) => { activeContextIndex = __v; });
defineGlobalState("currentContextRange", () => currentContextRange, (__v) => { currentContextRange = __v; });
defineGlobalState("ragCollections", () => ragCollections, (__v) => { ragCollections = __v; });
defineGlobalState("activeRagCollectionIds", () => activeRagCollectionIds, (__v) => { activeRagCollectionIds = __v; });
defineGlobalState("ragEmbeddingStatus", () => ragEmbeddingStatus, (__v) => { ragEmbeddingStatus = __v; });
defineGlobalState("ragTargetUploadCollectionId", () => ragTargetUploadCollectionId, (__v) => { ragTargetUploadCollectionId = __v; });
defineGlobalState("ragCollectionsLoading", () => ragCollectionsLoading, (__v) => { ragCollectionsLoading = __v; });
defineGlobalState("ragCollectionsLoadedOnce", () => ragCollectionsLoadedOnce, (__v) => { ragCollectionsLoadedOnce = __v; });
defineGlobalState("ragCollectionsError", () => ragCollectionsError, (__v) => { ragCollectionsError = __v; });
defineGlobalState("ragPendingUploads", () => ragPendingUploads, (__v) => { ragPendingUploads = __v; });
defineGlobalState("ragPendingUploadSeq", () => ragPendingUploadSeq, (__v) => { ragPendingUploadSeq = __v; });
defineGlobalState("ragSettings", () => ragSettings, (__v) => { ragSettings = __v; });
defineGlobalState("pendingAttachmentParses", () => pendingAttachmentParses, (__v) => { pendingAttachmentParses = __v; });
defineGlobalState("pendingAttachmentSeq", () => pendingAttachmentSeq, (__v) => { pendingAttachmentSeq = __v; });
defineGlobalState("renderedAttachmentPreviewSeq", () => renderedAttachmentPreviewSeq, (__v) => { renderedAttachmentPreviewSeq = __v; });
defineGlobalState("attachmentPreviewAbortController", () => attachmentPreviewAbortController, (__v) => { attachmentPreviewAbortController = __v; });
defineGlobalState("attachmentPreviewRequestSeq", () => attachmentPreviewRequestSeq, (__v) => { attachmentPreviewRequestSeq = __v; });
defineGlobalState("attachmentPreviewModalWired", () => attachmentPreviewModalWired, (__v) => { attachmentPreviewModalWired = __v; });
defineGlobalState("isChatInputComposing", () => isChatInputComposing, (__v) => { isChatInputComposing = __v; });
