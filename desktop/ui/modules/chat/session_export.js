// HUGUR Studio ES Module: chat/session_export.js
import { normalizeChatTags } from "./tag_search.js";
import {
  btnNewChat,
  chatHistoryList,
  chatHistorySearchInput,
  chatSessionIndicator,
  currentChatTitle,
  toggleInternet,
} from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { API_BASE, configuredCloudModels } from "../state/store.js";
const _chatSessionExportHooks = {};
export function registerSessionExportHooks(hooks = {}) {
  Object.assign(_chatSessionExportHooks, hooks);
}
export function assertSessionExportHooksRegistered() {
  const missing = ["__set_editingSessionId", "announceChatHistorySearchStatus", "closeAllChatExportMenus", "ensureChatHistoryReady", "ensureSessionMessagesLoaded", "ensureSessionsMessagesLoaded", "get_activeModel", "get_activeSessionId", "get_availableModels", "get_chatFolders", "get_chatSessions", "invalidateSessionSearchCache", "renderChatHistorySidebar", "saveChatSessions"].filter((k) => typeof _chatSessionExportHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/session_export] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let editingSessionReturnSelector = null;

export const AUTO_TITLE_ENABLED_KEY = "hugur_auto_title_enabled";
export const TITLE_GENERATION_MODEL_KEY = "hugur_title_model";
export const _titleRegeneratingSessions = new Set();

export function isAutoTitleEnabled() {
  try {
    return localStorage.getItem(AUTO_TITLE_ENABLED_KEY) !== "false";
  } catch {
    return true;
  }
}

export function setAutoTitleEnabled(enabled) {
  const val = Boolean(enabled);
  try {
    localStorage.setItem(AUTO_TITLE_ENABLED_KEY, val ? "true" : "false");
  } catch { /* ignore */ }
  const chkSettings = document.getElementById("setting-auto-generate-titles");
  if (chkSettings && chkSettings.checked !== val) {
    chkSettings.checked = val;
  }
}

export function getTitleGenerationModel() {
  try {
    return String(localStorage.getItem(TITLE_GENERATION_MODEL_KEY) || "").trim();
  } catch {
    return "";
  }
}

export function setTitleGenerationModel(modelName) {
  const clean = String(modelName || "").trim();
  try {
    if (clean) {
      localStorage.setItem(TITLE_GENERATION_MODEL_KEY, clean);
    } else {
      localStorage.removeItem(TITLE_GENERATION_MODEL_KEY);
    }
  } catch { /* ignore */ }
  ["select-chat-title-model", "setting-title-generation-model"].forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    if (clean && !Array.from(sel.options || []).some((opt) => opt.value === clean)) {
      const opt = document.createElement("option");
      opt.value = clean;
      opt.textContent = clean;
      sel.appendChild(opt);
    }
    sel.value = clean;
  });
}

export function populateTitleGenerationModelSelectors(models) {
  const savedModel = getTitleGenerationModel();
  const isOffline = Boolean(typeof toggleInternet !== "undefined" && toggleInternet && !toggleInternet.checked);
  const localModels = Array.isArray(models) ? models : (typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_availableModels === "function" ? _chatSessionExportHooks.get_availableModels() : globalThis.availableModels) !== "undefined" && Array.isArray((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_availableModels === "function" ? _chatSessionExportHooks.get_availableModels() : globalThis.availableModels)) ? (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_availableModels === "function" ? _chatSessionExportHooks.get_availableModels() : globalThis.availableModels) : []);
  const cloudModels = !isOffline && Array.isArray(configuredCloudModels) ? configuredCloudModels : [];

  [
    { id: "select-chat-title-model", autoLabel: "Auto (Active Model)" },
    { id: "setting-title-generation-model", autoLabel: "Auto (Active / Loaded Model)" },
  ].forEach(({ id, autoLabel }) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    sel.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = autoLabel;
    sel.appendChild(autoOpt);

    const seen = new Set([""]);
    localModels.forEach((m) => {
      const name = String(m && typeof m === "object" ? (m.name || "") : (m || "")).trim();
      if (!name || seen.has(name)) return;
      seen.add(name);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      sel.appendChild(opt);
    });

    cloudModels.forEach((cm) => {
      const name = String(cm && cm.model_name ? cm.model_name : "").trim();
      if (!name || seen.has(name)) return;
      seen.add(name);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = `${name} (Cloud)`;
      sel.appendChild(opt);
    });

    if (savedModel && !seen.has(savedModel)) {
      const customOpt = document.createElement("option");
      customOpt.value = savedModel;
      customOpt.textContent = savedModel;
      sel.appendChild(customOpt);
    }
    sel.value = savedModel;
  });
}

export function buildHeuristicChatTitle(text, maxLen = 60, fallback = "Conversation") {
  const raw = String(text || "").trim();
  if (!raw) return fallback;
  const boilerplateRe = /^(?:traceback\s*\(most recent call last\):?|file\s+["']|at\s+\S+\s*\(|caused by:|during handling of the above exception|the above exception was the direct cause|[-=]{3,}\s*$)/i;
  const errorLineRe = /^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Failure|Fault)|Error|Fatal|Panic|AssertionError|TypeError|KeyError|ValueError|RuntimeError)\b/i;

  const prose = raw.replace(/```[\s\S]*?```/g, " ");
  const rawLines = raw.split(/\r?\n/).map((ln) => ln.trim()).filter((ln) => ln && !ln.startsWith("```"));
  const startsWithTrace = rawLines.length > 0 && boilerplateRe.test(rawLines[0]);
  const proseLines = prose.split(/\r?\n/).map((ln) => ln.trim()).filter((ln) => ln && !boilerplateRe.test(ln));

  let candidate;
  if (proseLines.length > 0 && !startsWithTrace) {
    candidate = proseLines[0];
    if (candidate.length < 8 && proseLines.length > 1) {
      candidate = `${candidate} ${proseLines[1]}`;
    }
  } else {
    const errLine = [...rawLines].reverse().find((ln) => errorLineRe.test(ln));
    if (errLine) {
      candidate = errLine;
    } else {
      const nonBp = rawLines.filter((ln) => !boilerplateRe.test(ln));
      candidate = nonBp[0] || rawLines[0] || "";
    }
  }

  candidate = Array.from(candidate, (ch) => {
    const code = ch.charCodeAt(0);
    return code <= 0x1f || code === 0x7f ? " " : ch;
  })
    .join("")
    .replace(/\s+/g, " ")
    .replace(/^[/#*\->`\s"'\u201c\u201d]+/, "")
    .replace(/["'`\u201c\u201d]+$/, "")
    .replace(/\s+/g, " ")
    .trim();

  if (!candidate) return fallback;
  if (candidate.length <= maxLen) return candidate;
  const limit = Math.max(4, maxLen - 3);
  let cut = candidate.slice(0, limit).trimEnd();
  const lastSpace = cut.lastIndexOf(" ");
  if (lastSpace >= Math.max(8, Math.floor(limit / 2))) {
    cut = cut.slice(0, lastSpace).replace(/[ ,;:-]+$/, "");
  }
  return `${cut}...`;
}

export function setSessionTitleRegeneratingState(sessionId, isLoading, triggerEl = null) {
  if (isLoading) {
    _titleRegeneratingSessions.add(sessionId);
  } else {
    _titleRegeneratingSessions.delete(sessionId);
  }
  const headerBtn = document.getElementById("btn-regenerate-chat-title");
  if (headerBtn && sessionId === (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeSessionId === "function" ? _chatSessionExportHooks.get_activeSessionId() : globalThis.activeSessionId)) {
    headerBtn.classList.toggle("is-loading", Boolean(isLoading));
    headerBtn.disabled = Boolean(isLoading);
    headerBtn.setAttribute("aria-busy", isLoading ? "true" : "false");
  }
  if (triggerEl && triggerEl !== headerBtn && triggerEl.classList) {
    triggerEl.classList.toggle("is-loading", Boolean(isLoading));
    triggerEl.disabled = Boolean(isLoading);
    triggerEl.setAttribute("aria-busy", isLoading ? "true" : "false");
  }
  if (typeof chatHistoryList !== "undefined" && chatHistoryList && typeof chatHistoryList.querySelectorAll === "function") {
    const rows = Array.from(chatHistoryList.querySelectorAll(".chat-history-item"));
    const matchingRow = rows.find((el) => el.dataset?.sessionId === sessionId);
    const rowBtn = matchingRow ? matchingRow.querySelector(".btn-regenerate-title-session") : null;
    if (rowBtn) {
      rowBtn.classList.toggle("is-loading", Boolean(isLoading));
      rowBtn.disabled = Boolean(isLoading);
      rowBtn.setAttribute("aria-busy", isLoading ? "true" : "false");
    }
  }
}

export async function requestSessionTitleGeneration(sessionId, options = {}) {
  const force = Boolean(options && options.force);
  const triggerEl = options && options.triggerEl ? options.triggerEl : null;
  const session = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s.id === sessionId);
  if (!session) return null;

  if (!force && (!isAutoTitleEnabled() || session.titleEdited || session.ephemeral)) {
    return null;
  }

  const rawMsgs = Array.isArray(session.messages) ? session.messages : [];
  const compactMessages = rawMsgs
    .filter((m) => m && (m.role === "user" || m.role === "assistant") && String(m.text || m.content || "").trim())
    .slice(0, 6)
    .map((m) => ({
      role: m.role,
      text: String(m.text || m.content || ""),
    }));

  if (!compactMessages.some((m) => m.role === "user")) {
    if (force && typeof showToast === "function") {
      showToast("Send a message first to generate a title.", "info", "Regenerate Title");
    }
    return null;
  }

  session._titleGenSeq = (session._titleGenSeq || 0) + 1;
  const reqSeq = session._titleGenSeq;
  if (!force) {
    session._autoTitleRequested = true;
  }

  if (force) {
    setSessionTitleRegeneratingState(session.id, true, triggerEl);
  }

  try {
    const res = await fetch(`${API_BASE}/api/chat/title`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: session.id,
        messages: compactMessages,
        model: getTitleGenerationModel(),
        active_model: typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeModel === "function" ? _chatSessionExportHooks.get_activeModel() : globalThis.activeModel) !== "undefined" ? String((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeModel === "function" ? _chatSessionExportHooks.get_activeModel() : globalThis.activeModel) || "") : "",
        force,
        ephemeral: Boolean(session.ephemeral),
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }

    const latestSession = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s.id === sessionId);
    if (!latestSession) return null;
    if (latestSession._titleGenSeq !== reqSeq) {
      return null;
    }
    if (!force && (latestSession.titleEdited || data.skipped_edited)) {
      return null;
    }

    const nextTitle = String(data.title || "").trim();
    if (nextTitle) {
      latestSession.title = nextTitle;
      if (force) {
        latestSession.titleEdited = false;
      }
      latestSession.updatedAt = new Date().toISOString();
      if (typeof currentChatTitle !== "undefined" && currentChatTitle && latestSession.id === (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeSessionId === "function" ? _chatSessionExportHooks.get_activeSessionId() : globalThis.activeSessionId)) {
        currentChatTitle.textContent = latestSession.title;
      }
      if (!latestSession.ephemeral) {
        (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.saveChatSessions === "function" ? _chatSessionExportHooks.saveChatSessions : globalThis.saveChatSessions)(latestSession.id);
      }
      (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.renderChatHistorySidebar === "function" ? _chatSessionExportHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
      if (force && typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.announceChatHistorySearchStatus === "function" ? _chatSessionExportHooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus) === "function") {
        (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.announceChatHistorySearchStatus === "function" ? _chatSessionExportHooks.announceChatHistorySearchStatus : globalThis.announceChatHistorySearchStatus)(`Conversation title updated to ${latestSession.title}`);
      }
    }
    return data;
  } catch {
    const latestSession = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s.id === sessionId);
    if (latestSession && latestSession._titleGenSeq === reqSeq && (force || !latestSession.titleEdited)) {
      const firstUser = compactMessages.find((m) => m.role === "user");
      if (firstUser && (force || latestSession.title === "New Conversation" || latestSession.title === "Temporary Chat")) {
        const fallbackTitle = buildHeuristicChatTitle(firstUser.text, 60, "Conversation");
        latestSession.title = fallbackTitle;
        if (typeof currentChatTitle !== "undefined" && currentChatTitle && latestSession.id === (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeSessionId === "function" ? _chatSessionExportHooks.get_activeSessionId() : globalThis.activeSessionId)) {
          currentChatTitle.textContent = fallbackTitle;
        }
        if (!latestSession.ephemeral) {
          (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.saveChatSessions === "function" ? _chatSessionExportHooks.saveChatSessions : globalThis.saveChatSessions)(latestSession.id);
        }
        (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.renderChatHistorySidebar === "function" ? _chatSessionExportHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
      }
    }
    return null;
  } finally {
    if (force) {
      setSessionTitleRegeneratingState(sessionId, false, triggerEl);
    }
  }
}

export function renameChatSession(id, rawTitle) {
  const session = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === id);
  if (!session) return false;
  const trimmed = (rawTitle || "").trim();
  if (!trimmed) return false;
  session.title = trimmed;
  session.titleEdited = true;
  session._titleGenSeq = (session._titleGenSeq || 0) + 1;
  if (typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.invalidateSessionSearchCache === "function" ? _chatSessionExportHooks.invalidateSessionSearchCache : globalThis.invalidateSessionSearchCache) === "function") {
    (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.invalidateSessionSearchCache === "function" ? _chatSessionExportHooks.invalidateSessionSearchCache : globalThis.invalidateSessionSearchCache)(session);
  }
  if (currentChatTitle && session.id === (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeSessionId === "function" ? _chatSessionExportHooks.get_activeSessionId() : globalThis.activeSessionId)) {
    currentChatTitle.textContent = session.title;
  }
  (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.saveChatSessions === "function" ? _chatSessionExportHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
  (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.renderChatHistorySidebar === "function" ? _chatSessionExportHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  return true;
}


export function getSidebarRenameReturnSelector(sessionId) {
  const active = document.activeElement;
  if (active && typeof active.closest === "function") {
    const row = active.closest(".chat-history-item");
    if (row && row.dataset?.sessionId === sessionId) {
      if (active.matches(".btn-rename-session") || active.closest(".btn-rename-session")) {
        return ".btn-rename-session";
      }
      if (active.matches(".chat-history-select-btn") || active.closest(".chat-history-select-btn")) {
        return ".chat-history-select-btn";
      }
    }
  }
  return ".chat-history-select-btn";
}

export function restoreSidebarRenameFocus(sessionId, preferredSelector = null) {
  if (chatHistoryList && typeof chatHistoryList.querySelectorAll === "function") {
    const rows = Array.from(chatHistoryList.querySelectorAll(".chat-history-item"));
    const matchingRow = rows.find((el) => el.dataset?.sessionId === sessionId);
    if (matchingRow) {
      const target =
        (preferredSelector && matchingRow.querySelector(preferredSelector)) ||
        matchingRow.querySelector(".btn-rename-session") ||
        matchingRow.querySelector(".chat-history-select-btn");
      if (target && typeof target.focus === "function") {
        target.focus();
        return;
      }
    }
  }
  if (
    typeof chatHistorySearchInput !== "undefined" &&
    chatHistorySearchInput &&
    chatHistorySearchInput.isConnected &&
    !chatHistorySearchInput.disabled &&
    typeof chatHistorySearchInput.focus === "function"
  ) {
    chatHistorySearchInput.focus();
    return;
  }
  if (
    typeof btnNewChat !== "undefined" &&
    btnNewChat &&
    btnNewChat.isConnected &&
    !btnNewChat.disabled &&
    typeof btnNewChat.focus === "function"
  ) {
    btnNewChat.focus();
  }
}

export function startSidebarRename(sessionId, returnSelector = null) {
  (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.closeAllChatExportMenus === "function" ? _chatSessionExportHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  const session = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === sessionId);
  if (!session) return;
  editingSessionReturnSelector = returnSelector || getSidebarRenameReturnSelector(sessionId);
  (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.__set_editingSessionId === "function" ? _chatSessionExportHooks.__set_editingSessionId : globalThis.__set_editingSessionId)(sessionId);
  (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.renderChatHistorySidebar === "function" ? _chatSessionExportHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  const input = chatHistoryList?.querySelector(".chat-history-rename-input");
  if (input) {
    input.focus();
    input.select();
  }
}

export function startHeaderTitleRename() {
  if (!currentChatTitle || !chatSessionIndicator) return;
  if (chatSessionIndicator.querySelector(".current-chat-title-input")) return;
  const session = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_activeSessionId === "function" ? _chatSessionExportHooks.get_activeSessionId() : globalThis.activeSessionId));
  if (!session) return;

  (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.closeAllChatExportMenus === "function" ? _chatSessionExportHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  const originalTitle = session.title || "New Conversation";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "current-chat-title-input";
  input.value = originalTitle;
  input.setAttribute("aria-label", "Edit current conversation title");
  input.maxLength = 120;

  const btnRegenHeader = document.getElementById("btn-regenerate-chat-title");
  currentChatTitle.classList.add("hidden");
  if (btnRegenHeader) btnRegenHeader.classList.add("hidden");
  chatSessionIndicator.appendChild(input);
  input.focus();
  input.select();

  let finished = false;
  const cleanup = (restoreFocus = false) => {
    if (input.parentNode) input.remove();
    currentChatTitle.classList.remove("hidden");
    if (btnRegenHeader) btnRegenHeader.classList.remove("hidden");
    if (restoreFocus) currentChatTitle.focus();
  };
  const commit = (restoreFocus = false) => {
    if (finished) return;
    finished = true;
    const next = input.value.trim();
    cleanup(false);
    if (next && next !== originalTitle) {
      renameChatSession(session.id, next);
      showToast("Conversation renamed", "info");
    } else if (next) {
      session.titleEdited = true;
      (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.saveChatSessions === "function" ? _chatSessionExportHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
    }
    if (restoreFocus && currentChatTitle.isConnected) {
      currentChatTitle.focus();
    }
  };
  const cancel = () => {
    if (finished) return;
    finished = true;
    cleanup(true);
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      commit(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      cancel();
    }
  });
  input.addEventListener("blur", () => commit(false));
}

export function sanitizeExportFilename(rawName, fallback = "hugur-chat") {
  let cleaned = Array.from(String(rawName || ""), (ch) => {
    const code = ch.charCodeAt(0);
    return code <= 0x1f || code === 0x7f ? "" : ch;
  })
    .join("")
    .replace(/[/\\<>:"|?*]+/g, "-")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^[.\-\s]+|[.\-\s]+$/g, "");
  if (cleaned.length > 64) {
    cleaned = cleaned.substring(0, 64).replace(/[.-]+$/, "");
  }
  return cleaned || fallback;
}

export function stripBase64ImagesFromMarkdown(text) {
  if (typeof text !== "string") return "";
  return text
    .replace(/!\[([^\]]*)\]\(data:image\/[^)]+\)/gi, (_m, alt) => `[Image omitted${alt ? `: ${alt}` : ""}]`)
    .replace(/data:image\/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+/gi, "[image data omitted]");
}

export function formatSessionAsMarkdown(session) {
  const title = session.title || "New Conversation";
  const lines = [
    `# ${title}`,
    "",
    `- **Session ID:** ${session.id || ""}`,
    `- **Created:** ${session.createdAt || "Unknown"}`,
    `- **Updated:** ${session.updatedAt || "Unknown"}`,
    `- **Pinned:** ${session.pinned ? "Yes" : "No"}`,
    "",
    "---",
    ""
  ];

  const messages = Array.isArray(session.messages) ? session.messages : [];
  if (messages.length === 0) {
    lines.push("_No messages in this conversation._", "");
    return lines.join("\n");
  }

  messages.forEach(msg => {
    if (!msg || typeof msg !== "object") return;
    const roleLabel = msg.role === "user" ? "User" : (msg.role === "assistant" ? "Assistant" : String(msg.role || "Message"));
    const ts = msg.timestamp ? ` (${msg.timestamp})` : "";
    lines.push(`## ${roleLabel}${ts}`, "");

    if (msg.is_image) {
      const caption = stripBase64ImagesFromMarkdown(msg.text || "").trim();
      const fileLabel = msg.filename ? `: ${msg.filename}` : "";
      lines.push(`_[Generated image${fileLabel} — binary image data omitted]_`);
      if (caption) lines.push("", caption);
    } else {
      const body = stripBase64ImagesFromMarkdown(msg.text || "").trim();
      lines.push(body || "_(empty message)_");
    }

    if (Array.isArray(msg.attachments) && msg.attachments.length > 0) {
      const names = msg.attachments
        .map(att => (att && (att.name || att.filename)) || "attachment")
        .filter(Boolean);
      if (names.length > 0) {
        lines.push("", `_Attachments: ${names.join(", ")}_`);
      }
    }

    lines.push("");
  });

  return lines.join("\n");
}

export function formatSessionAsJson(session) {
  const payload = {
    id: session.id,
    title: session.title || "New Conversation",
    createdAt: session.createdAt || null,
    updatedAt: session.updatedAt || null,
    pinned: Boolean(session.pinned),
    titleEdited: Boolean(session.titleEdited),
    archived: Boolean(session.archived),
    archivedAt: session.archived ? (session.archivedAt || null) : null,
    folderId:
      session && typeof session.folderId === "string" && session.folderId.trim()
        ? session.folderId.trim()
        : null,
    tags: typeof normalizeChatTags === "function" ? normalizeChatTags(session.tags) : [],
    exportedAt: new Date().toISOString(),
    messages: Array.isArray(session.messages) ? session.messages : []
  };
  return JSON.stringify(payload, null, 2);
}

export function formatAllSessionsAsJson(sessions, folders) {
  const sessionList = Array.isArray(sessions)
    ? sessions.map((s) => {
        const clean = s && typeof s === "object" ? { ...s } : {};
        delete clean._searchCache;
        delete clean._messagesLoaded;
        clean.folderId =
          s && typeof s.folderId === "string" && s.folderId.trim()
            ? s.folderId.trim()
            : null;
        clean.tags = typeof normalizeChatTags === "function" ? normalizeChatTags(s && s.tags) : [];
        return clean;
      })
    : [];
  const folderList = Array.isArray(folders)
    ? folders
    : (typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders) !== "undefined" && Array.isArray((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders)) ? (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders) : []);
  const payload = {
    version: 2,
    exportedAt: new Date().toISOString(),
    folderCount: folderList.length,
    sessionCount: sessionList.length,
    folders: folderList,
    sessions: sessionList
  };
  return JSON.stringify(payload, null, 2);
}

export function formatFolderAsJson(folder, allFolders, allSessions) {
  const folderList = Array.isArray(allFolders)
    ? allFolders
    : (typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders) !== "undefined" && Array.isArray((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders)) ? (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders) : []);
  const sessionList = Array.isArray(allSessions)
    ? allSessions
    : (typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions) !== "undefined" && Array.isArray((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions) : []);
  const targetId = folder && folder.id ? folder.id : null;
  const subtreeIds = new Set();
  if (targetId) {
    subtreeIds.add(targetId);
    let added = true;
    while (added) {
      added = false;
      for (const f of folderList) {
        if (f && f.id && !subtreeIds.has(f.id) && f.parentId && subtreeIds.has(f.parentId)) {
          subtreeIds.add(f.id);
          added = true;
        }
      }
    }
  }
  const exportedFolders = folderList.filter((f) => f && subtreeIds.has(f.id));
  const exportedSessions = sessionList
    .filter((s) => s && s.folderId && subtreeIds.has(s.folderId))
    .map((s) => {
      const clean = s && typeof s === "object" ? { ...s } : {};
      delete clean._searchCache;
      delete clean._messagesLoaded;
      clean.folderId = s.folderId || null;
      clean.tags = typeof normalizeChatTags === "function" ? normalizeChatTags(s.tags) : [];
      return clean;
    });
  const payload = {
    version: 2,
    exportedAt: new Date().toISOString(),
    exportedFolderId: targetId,
    exportedFolderName: (folder && folder.name) || "Folder",
    folderCount: exportedFolders.length,
    sessionCount: exportedSessions.length,
    folders: exportedFolders,
    sessions: exportedSessions,
  };
  return JSON.stringify(payload, null, 2);
}

export function triggerBlobDownload(content, filename, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const a = document.createElement("a");
  const url = URL.createObjectURL(blob);
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

export async function exportChatSession(sessionId, format = "md") {
  await (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.ensureChatHistoryReady === "function" ? _chatSessionExportHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const session = (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === sessionId);
  if (!session) {
    showToast("No conversation selected to export.", "info");
    return;
  }
  await (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.ensureSessionMessagesLoaded === "function" ? _chatSessionExportHooks.ensureSessionMessagesLoaded : globalThis.ensureSessionMessagesLoaded)(session);
  const baseName = sanitizeExportFilename(session.title, "hugur-chat");
  if (format === "json") {
    const jsonText = formatSessionAsJson(session);
    (globalThis.triggerBlobDownload || triggerBlobDownload)(jsonText, `${baseName}.json`, "application/json;charset=utf-8");
    showToast(`Exported "${session.title || "Conversation"}" as JSON`, "success");
  } else {
    const mdText = formatSessionAsMarkdown(session);
    (globalThis.triggerBlobDownload || triggerBlobDownload)(mdText, `${baseName}.md`, "text/markdown;charset=utf-8");
    showToast(`Exported "${session.title || "Conversation"}" as Markdown`, "success");
  }
}

export async function exportAllChatSessions() {
  await (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.ensureChatHistoryReady === "function" ? _chatSessionExportHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const savedSessions = Array.isArray((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatSessions === "function" ? _chatSessionExportHooks.get_chatSessions() : globalThis.chatSessions).filter((s) => s && !s.ephemeral) : [];
  if (savedSessions.length === 0) {
    showToast("No saved conversations to export.", "info");
    return;
  }
  await (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.ensureSessionsMessagesLoaded === "function" ? _chatSessionExportHooks.ensureSessionsMessagesLoaded : globalThis.ensureSessionsMessagesLoaded)(savedSessions, { skipSearchPrime: true });
  const dateTag = new Date().toISOString().slice(0, 10);
  const filename = sanitizeExportFilename(`hugur-chats-backup-${dateTag}`, "hugur-chats-backup") + ".json";
  const foldersArg = typeof (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders) !== "undefined" && Array.isArray((typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders)) ? (typeof _chatSessionExportHooks !== "undefined" && typeof _chatSessionExportHooks.get_chatFolders === "function" ? _chatSessionExportHooks.get_chatFolders() : globalThis.chatFolders) : [];
  const jsonText = formatAllSessionsAsJson(savedSessions, foldersArg);
  (globalThis.triggerBlobDownload || triggerBlobDownload)(jsonText, filename, "application/json;charset=utf-8");
  showToast(`Exported ${savedSessions.length} saved conversation${savedSessions.length === 1 ? "" : "s"} as JSON`, "success");
}

// Cross-module state setters
export function __set_editingSessionReturnSelector(next) {
  editingSessionReturnSelector = next;
  return editingSessionReturnSelector;
}
