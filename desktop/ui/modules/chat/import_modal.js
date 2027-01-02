// HUGUR Studio ES Module: chat/import_modal.js
import { extractImportTags, invalidateSavedChatTagsCache, normalizeChatTags } from "./tag_search.js";
import { formatFolderAsJson, sanitizeExportFilename, triggerBlobDownload } from "./session_export.js";
import { chatHistorySidebar } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { API_BASE } from "../state/store.js";
const _chatImportModalHooks = {};
export function registerImportModalHooks(hooks = {}) {
  Object.assign(_chatImportModalHooks, hooks);
}
export function assertImportModalHooksRegistered() {
  const missing = ["closeAllChatExportMenus", "collectDescendantFolderIds", "ensureChatHistoryReady", "ensureSessionsMessagesLoaded", "fetchAndHydrateSessionDag", "get_activeSessionId", "get_chatFolders", "get_chatHistoryStore", "get_chatSessions", "loadSessionMessages", "renderChatHistorySidebar", "switchChatSession"].filter((k) => typeof _chatImportModalHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/import_modal] Missing required hooks: ${missing.join(", ")}`);
  }
}



// =========================================================================
// Guided Chat Import Modal (HUGUR, ChatGPT conversations.json, Open WebUI)
// =========================================================================
export const CHAT_IMPORT_WARN_BYTES = 25 * 1024 * 1024; // 25 MB UI responsiveness warning threshold

export const chatImportState = {
  file: null,
  fileName: "",
  fileSize: 0,
  requiresSizeConfirm: false,
  formatKey: "",
  formatLabel: "",
  items: [], // { key, id, title, createdAt, updatedAt, pinned, titleEdited, messages, rawPayload, messageCount, branchCount, isDuplicate, selected }
  skippedInvalidCount: 0,
  errorMessage: "",
  conflictMode: "skip", // "skip" | "keep_both" | "overwrite"
  isCommitting: false,
};

export function isUnsafeImportSessionId(rawId) {
  if (rawId === null || rawId === undefined) return false;
  const s = String(rawId).trim();
  if (!s) return false;
  return s.includes("..") || s.includes("/") || s.includes("\\") || s.includes("\0");
}

export function sanitizeImportSessionId(rawId) {
  const s = String(rawId || "").trim();
  if (!s) return `import_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  return s.replace(/[^a-zA-Z0-9_-]/g, "_") || `import_${Date.now()}`;
}

export function normalizeImportIsoTimestamp(val, fallbackIso) {
  if (typeof val === "string" && val.trim()) {
    const parsed = Date.parse(val.trim());
    if (!Number.isNaN(parsed)) return new Date(parsed).toISOString();
    return val.trim();
  }
  if (typeof val === "number" && Number.isFinite(val) && val > 0) {
    const ms = val > 1e12 ? val : val * 1000;
    try {
      return new Date(ms).toISOString();
    } catch {
      return fallbackIso;
    }
  }
  return fallbackIso;
}

export function extractChatGptNodeText(nodeObj) {
  if (!nodeObj || typeof nodeObj !== "object") return null;
  const msg = nodeObj.message;
  if (!msg || typeof msg !== "object") return null;
  if (msg.metadata && msg.metadata.is_visually_hidden_from_conversation) return null;
  const rawRole = String((msg.author && msg.author.role) || msg.role || "").trim().toLowerCase();
  const content = msg.content;
  let text = "";
  if (content && typeof content === "object") {
    if (Array.isArray(content.parts)) {
      const parts = [];
      for (const p of content.parts) {
        if (typeof p === "string" && p.trim()) {
          parts.push(p);
        } else if (p && typeof p === "object" && typeof p.text === "string" && p.text.trim()) {
          parts.push(p.text);
        }
      }
      text = parts.join("\n").trim();
    } else if (typeof content.text === "string") {
      text = content.text.trim();
    } else if (typeof content.result === "string") {
      text = content.result.trim();
    }
  } else if (typeof content === "string") {
    text = content.trim();
  }
  if (!text) return null;
  if (rawRole === "system") return null;
  const role = rawRole === "user" ? "user" : "assistant";
  const timestamp = msg.create_time != null
    ? normalizeImportIsoTimestamp(msg.create_time, new Date().toISOString())
    : undefined;
  return { role, text, timestamp };
}

export function parseTreeMapConversation(rawNodes, currentNodeId, mode) {
  const validMsgs = new Map();
  const rawParent = new Map();
  const rawChildren = new Map();

  for (const [nid, node] of Object.entries(rawNodes || {})) {
    if (!node || typeof node !== "object") continue;
    const key = String(nid);
    let parentId;
    let children;
    let extracted = null;
    if (mode === "chatgpt") {
      parentId = node.parent != null ? String(node.parent) : null;
      children = Array.isArray(node.children) ? node.children.filter((c) => c != null).map(String) : [];
      extracted = extractChatGptNodeText(node);
    } else {
      parentId = node.parentId != null ? String(node.parentId) : null;
      children = Array.isArray(node.childrenIds) ? node.childrenIds.filter((c) => c != null).map(String) : [];
      const rawRole = String(node.role || "").trim().toLowerCase();
      const text = typeof node.content === "string" ? node.content.trim() : String(node.content || "").trim();
      if (text && rawRole !== "system") {
        extracted = {
          role: rawRole === "user" ? "user" : "assistant",
          text,
          timestamp: node.timestamp != null ? normalizeImportIsoTimestamp(node.timestamp, new Date().toISOString()) : undefined,
        };
      }
    }
    rawParent.set(key, parentId);
    rawChildren.set(key, children);
    if (extracted) {
      validMsgs.set(key, extracted);
    }
  }

  if (validMsgs.size === 0) {
    return { activeMessages: [], totalMessageCount: 0, branchCount: 1 };
  }

  const nearestValidAncestor = (nid) => {
    const seen = new Set([nid]);
    let cur = rawParent.get(nid) || null;
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      if (validMsgs.has(cur)) return cur;
      cur = rawParent.get(cur) || null;
    }
    return null;
  };

  const validParent = new Map();
  const validChildren = new Map();
  for (const nid of validMsgs.keys()) validChildren.set(nid, []);
  const roots = [];

  for (const nid of validMsgs.keys()) {
    const anc = nearestValidAncestor(nid);
    validParent.set(nid, anc);
    if (anc === null) {
      roots.push(nid);
    } else {
      validChildren.get(anc).push(nid);
    }
  }

  // Count leaf paths (branches)
  let leafCount = 0;
  for (const nid of validMsgs.keys()) {
    const ch = validChildren.get(nid) || [];
    if (ch.length === 0) leafCount += 1;
  }
  const branchCount = Math.max(1, leafCount);

  // Determine active leaf
  let activeLeaf = null;
  if (currentNodeId && rawParent.has(String(currentNodeId))) {
    let cur = String(currentNodeId);
    const seen = new Set();
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      if (validMsgs.has(cur)) {
        activeLeaf = cur;
        break;
      }
      cur = rawParent.get(cur) || null;
    }
  }
  if (!activeLeaf) {
    let bestDepth = -1;
    const stack = roots.map((r) => [r, 0]);
    const visited = new Set();
    while (stack.length > 0) {
      const [nid, depth] = stack.pop();
      if (visited.has(nid)) continue;
      visited.add(nid);
      const ch = validChildren.get(nid) || [];
      if (ch.length === 0 && depth >= bestDepth) {
        bestDepth = depth;
        activeLeaf = nid;
      }
      for (const c of ch) stack.push([c, depth + 1]);
    }
    if (!activeLeaf) activeLeaf = validMsgs.keys().next().value;
  }

  const activeIds = [];
  const seenPath = new Set();
  let cur = activeLeaf;
  while (cur && !seenPath.has(cur) && validMsgs.has(cur)) {
    seenPath.add(cur);
    activeIds.push(cur);
    cur = validParent.get(cur) || null;
  }
  activeIds.reverse();

  const activeMessages = activeIds.map((nid) => {
    const m = validMsgs.get(nid);
    return {
      role: m.role,
      text: m.text,
      ...(m.timestamp ? { timestamp: m.timestamp } : {}),
    };
  });

  return {
    activeMessages,
    totalMessageCount: validMsgs.size,
    branchCount,
  };
}

export function detectAndParseChatImportData(parsed, existingIdSet) {
  const nowIso = new Date().toISOString();
  const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

  const isChatGptEntry = (e) => isObj(e) && isObj(e.mapping);
  const isOpenWebUiEntry = (e) =>
    isObj(e) &&
    ((isObj(e.chat) && (Array.isArray(e.chat.messages) || (isObj(e.chat.history) && isObj(e.chat.history.messages)))) ||
      (isObj(e.history) && isObj(e.history.messages)));
  const isHugurSessionEntry = (e) =>
    isObj(e) && Array.isArray(e.messages) && !isObj(e.mapping) && !isObj(e.chat);

  let formatKey = "";
  let formatLabel = "";
  let rawList = [];

  if (isObj(parsed) && Array.isArray(parsed.sessions)) {
    formatKey = "hugur_backup";
    formatLabel = "HUGUR Backup v1";
    rawList = parsed.sessions;
  } else if (isHugurSessionEntry(parsed)) {
    formatKey = "hugur_single";
    formatLabel = "HUGUR Single Chat";
    rawList = [parsed];
  } else if (isChatGptEntry(parsed)) {
    formatKey = "chatgpt";
    formatLabel = "ChatGPT Export";
    rawList = [parsed];
  } else if (isOpenWebUiEntry(parsed)) {
    formatKey = "open_webui";
    formatLabel = "Open WebUI Export";
    rawList = [parsed];
  } else if (Array.isArray(parsed) && parsed.length > 0) {
    if (parsed.some(isChatGptEntry)) {
      formatKey = "chatgpt";
      formatLabel = "ChatGPT Export";
      rawList = parsed;
    } else if (parsed.some(isOpenWebUiEntry)) {
      formatKey = "open_webui";
      formatLabel = "Open WebUI Export";
      rawList = parsed;
    } else if (parsed.some(isHugurSessionEntry)) {
      formatKey = "hugur_backup";
      formatLabel = "HUGUR Chats JSON";
      rawList = parsed;
    }
  }

  if (!formatKey) {
    throw new Error(
      "Unsupported JSON schema. Expected a HUGUR chat/backup JSON, ChatGPT conversations.json, or Open WebUI chat export."
    );
  }

  const items = [];
  let skippedInvalidCount = 0;

  for (let idx = 0; idx < rawList.length; idx++) {
    const entry = rawList[idx];
    if (!isObj(entry)) {
      skippedInvalidCount += 1;
      continue;
    }
    // Skip non-conversation folder nodes (e.g., ChatGPT / Open WebUI folders)
    if (String(entry.type || "").trim().toLowerCase() === "folder") {
      skippedInvalidCount += 1;
      continue;
    }

    const rawId = entry.id || entry.conversation_id || (isObj(entry.chat) ? entry.chat.id : null);
    if (isUnsafeImportSessionId(rawId)) {
      throw new Error(
        `Rejected unsafe session ID "${String(rawId)}" (path traversal characters are not allowed).`
      );
    }

    const sessionId = rawId
      ? sanitizeImportSessionId(rawId)
      : `import_${Date.now()}_${idx}_${Math.random().toString(36).slice(2, 6)}`;

    let title;
    let createdAt = nowIso;
    let updatedAt;
    let pinned = false;
    let titleEdited = true;
    let activeMessages;
    let messageCount;
    let branchCount;
    let rawPayload;

    if (formatKey === "chatgpt") {
      if (!isObj(entry.mapping)) {
        skippedInvalidCount += 1;
        continue;
      }
      title = String(entry.title || "ChatGPT Conversation").trim() || "ChatGPT Conversation";
      createdAt = normalizeImportIsoTimestamp(entry.create_time, nowIso);
      updatedAt = normalizeImportIsoTimestamp(entry.update_time || entry.create_time, createdAt);
      const parsedTree = parseTreeMapConversation(entry.mapping, entry.current_node, "chatgpt");
      if (parsedTree.totalMessageCount === 0) {
        skippedInvalidCount += 1;
        continue;
      }
      activeMessages = parsedTree.activeMessages;
      messageCount = parsedTree.totalMessageCount;
      branchCount = parsedTree.branchCount;
      const importedTags = typeof extractImportTags === "function" ? extractImportTags(entry, null) : [];
      rawPayload = {
        id: sessionId,
        title,
        createdAt,
        updatedAt,
        pinned: false,
        titleEdited: true,
        tags: importedTags,
        mapping: entry.mapping,
        current_node: entry.current_node || null,
      };
    } else if (formatKey === "open_webui") {
      const nestedChat = isObj(entry.chat) ? entry.chat : entry;
      title = String(entry.title || nestedChat.title || "Open WebUI Conversation").trim() || "Open WebUI Conversation";
      createdAt = normalizeImportIsoTimestamp(entry.created_at || nestedChat.timestamp, nowIso);
      updatedAt = normalizeImportIsoTimestamp(entry.updated_at || entry.created_at || nestedChat.timestamp, createdAt);
      const importedTags = typeof extractImportTags === "function" ? extractImportTags(entry, nestedChat) : [];
      if (isObj(nestedChat.history) && isObj(nestedChat.history.messages)) {
        const parsedTree = parseTreeMapConversation(
          nestedChat.history.messages,
          nestedChat.history.currentId,
          "open_webui"
        );
        if (parsedTree.totalMessageCount === 0) {
          skippedInvalidCount += 1;
          continue;
        }
        activeMessages = parsedTree.activeMessages;
        messageCount = parsedTree.totalMessageCount;
        branchCount = parsedTree.branchCount;
        rawPayload = {
          id: sessionId,
          title,
          createdAt,
          updatedAt,
          pinned: Boolean(entry.pinned),
          titleEdited: true,
          tags: importedTags,
          history: nestedChat.history,
        };
      } else if (Array.isArray(nestedChat.messages)) {
        const cleanMsgs = nestedChat.messages
          .filter((m) => isObj(m))
          .map((m) => {
            const rawRole = String(m.role || "").trim().toLowerCase();
            if (rawRole === "system") return null;
            const txt = typeof m.content === "string" ? m.content.trim() : String(m.text || m.content || "").trim();
            if (!txt) return null;
            return {
              role: rawRole === "user" ? "user" : "assistant",
              text: txt,
              ...(m.timestamp ? { timestamp: normalizeImportIsoTimestamp(m.timestamp, createdAt) } : {}),
            };
          })
          .filter(Boolean);
        if (cleanMsgs.length === 0) {
          skippedInvalidCount += 1;
          continue;
        }
        activeMessages = cleanMsgs;
        messageCount = cleanMsgs.length;
        branchCount = 1;
        rawPayload = {
          id: sessionId,
          title,
          createdAt,
          updatedAt,
          pinned: Boolean(entry.pinned),
          titleEdited: true,
          tags: importedTags,
          messages: cleanMsgs,
        };
      } else {
        skippedInvalidCount += 1;
        continue;
      }
    } else {
      // HUGUR native single or v1 bulk backup
      if (!Array.isArray(entry.messages)) {
        skippedInvalidCount += 1;
        continue;
      }
      title = String(entry.title || "New Conversation").trim() || "New Conversation";
      createdAt = normalizeImportIsoTimestamp(entry.createdAt, nowIso);
      updatedAt = normalizeImportIsoTimestamp(entry.updatedAt || entry.createdAt, createdAt);
      pinned = Boolean(entry.pinned);
      titleEdited = entry.titleEdited !== undefined ? Boolean(entry.titleEdited) : true;
      const importedTags = typeof extractImportTags === "function" ? extractImportTags(entry, null) : [];
      const cleanMsgs = entry.messages
        .filter((m) => isObj(m))
        .map((m) => {
          const rawRole = String(m.role || (m.is_user ? "user" : "assistant")).trim().toLowerCase();
          const txt = m.text !== undefined && m.text !== null ? String(m.text) : String(m.content || "");
          if (!txt.trim()) return null;
          return {
            ...m,
            role: rawRole === "user" ? "user" : "assistant",
            text: txt,
          };
        })
        .filter(Boolean);
      activeMessages = cleanMsgs;
      messageCount = cleanMsgs.length;
      branchCount = 1;
      rawPayload = {
        id: sessionId,
        title,
        createdAt,
        updatedAt,
        pinned,
        titleEdited,
        tags: importedTags,
        messages: cleanMsgs,
      };
    }

    const isDuplicate = existingIdSet.has(sessionId);
    const normalizedTags = Array.isArray(rawPayload?.tags) ? rawPayload.tags : [];
    items.push({
      key: `${sessionId}__${idx}`,
      id: sessionId,
      title,
      createdAt,
      updatedAt,
      pinned,
      titleEdited,
      tags: normalizedTags,
      messages: activeMessages,
      rawPayload,
      messageCount,
      branchCount,
      isDuplicate,
      selected: !isDuplicate,
    });
  }

  if (items.length === 0) {
    throw new Error(
      `No valid conversations found in this ${formatLabel} file${skippedInvalidCount > 0 ? ` (${skippedInvalidCount} empty or non-conversation entries skipped)` : ""}.`
    );
  }

  return {
    formatKey,
    formatLabel,
    items,
    skippedInvalidCount,
  };
}

export function openChatImportModal() {
  const modal = document.getElementById("chat-import-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  modal.style.display = "";
  renderChatImportModal();
}

export function closeChatImportModal() {
  const modal = document.getElementById("chat-import-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  chatImportState.file = null;
  chatImportState.requiresSizeConfirm = false;
  chatImportState.errorMessage = "";
  chatImportState.isCommitting = false;
  const fileInput = document.getElementById("chat-import-file-input");
  if (fileInput) {
    fileInput.value = "";
  }
}

export function applyConflictModeSelectionDefaults(mode) {
  chatImportState.conflictMode = mode;
  for (const item of chatImportState.items) {
    if (item.isDuplicate) {
      item.selected = mode !== "skip";
    }
  }
}

export async function parseLoadedChatImportFile(file) {
  chatImportState.requiresSizeConfirm = false;
  chatImportState.errorMessage = "";
  chatImportState.items = [];
  chatImportState.skippedInvalidCount = 0;
  chatImportState.formatKey = "";
  chatImportState.formatLabel = "";

  let rawText;
  try {
    rawText = await file.text();
  } catch (err) {
    chatImportState.errorMessage = `Could not read file: ${err.message || err}`;
    renderChatImportModal();
    return;
  }

  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch (err) {
    chatImportState.errorMessage = `Malformed JSON: ${err.message || "Invalid syntax"}. Please select a valid .json chat export.`;
    renderChatImportModal();
    return;
  }

  try {
    await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.ensureChatHistoryReady === "function" ? _chatImportModalHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
    const existingIds = new Set(((typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions) || []).map((s) => s.id));
    const result = detectAndParseChatImportData(parsed, existingIds);
    chatImportState.formatKey = result.formatKey;
    chatImportState.formatLabel = result.formatLabel;
    chatImportState.items = result.items;
    chatImportState.skippedInvalidCount = result.skippedInvalidCount;
    applyConflictModeSelectionDefaults(chatImportState.conflictMode);
  } catch (err) {
    chatImportState.errorMessage = err.message || "Unsupported or invalid chat export file.";
  }

  renderChatImportModal();
}

export async function handleChatImportFileSelected(file) {
  if (!file) return;
  chatImportState.file = file;
  chatImportState.fileName = file.name || "import.json";
  chatImportState.fileSize = Number(file.size || 0);
  chatImportState.errorMessage = "";
  chatImportState.items = [];
  chatImportState.skippedInvalidCount = 0;
  chatImportState.formatKey = "";
  chatImportState.formatLabel = "";
  chatImportState.conflictMode = "skip";

  const lowerName = chatImportState.fileName.toLowerCase();
  if (!lowerName.endsWith(".json") && file.type && !file.type.includes("json")) {
    chatImportState.requiresSizeConfirm = false;
    chatImportState.errorMessage = "Only .json chat export files are supported. ZIP archives must be extracted first.";
    openChatImportModal();
    return;
  }

  // Validate file size before parsing (>25 MB warning)
  if (chatImportState.fileSize > CHAT_IMPORT_WARN_BYTES) {
    chatImportState.requiresSizeConfirm = true;
    openChatImportModal();
    return;
  }

  chatImportState.requiresSizeConfirm = false;
  openChatImportModal();
  await parseLoadedChatImportFile(file);
}

export function renderChatImportModal() {
  const filenameEl = document.getElementById("chat-import-filename");
  const pillEl = document.getElementById("chat-import-summary-pill");
  const sizeWarnEl = document.getElementById("chat-import-size-warning");
  const sizeWarnTextEl = document.getElementById("chat-import-size-warning-text");
  const errorEl = document.getElementById("chat-import-error-banner");
  const skippedEl = document.getElementById("chat-import-skipped-notice");
  const conflictSection = document.getElementById("chat-import-conflict-section");
  const listWrap = document.getElementById("chat-import-list-wrap");
  const listEl = document.getElementById("chat-import-list");
  const footerStatusEl = document.getElementById("chat-import-footer-status");
  const confirmBtn = document.getElementById("btn-confirm-chat-import");
  const conflictGroup = document.getElementById("chat-import-conflict-group");

  if (!filenameEl || !listEl) return;

  filenameEl.textContent = chatImportState.fileName || "No file selected";

  // Update segmented radio buttons
  if (conflictGroup) {
    conflictGroup.querySelectorAll(".chat-import-seg-btn").forEach((btn) => {
      const mode = btn.getAttribute("data-conflict-mode");
      const active = mode === chatImportState.conflictMode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });
    if (conflictGroup._rovingRadioController) {
      conflictGroup._rovingRadioController.sync();
    }
  }

  // Large file warning
  if (chatImportState.requiresSizeConfirm && chatImportState.file) {
    const mb = (chatImportState.fileSize / (1024 * 1024)).toFixed(1);
    sizeWarnTextEl.textContent = `This archive is ${mb} MB (exceeds the 25 MB recommended limit). Parsing very large exports in the browser may take a few seconds.`;
    sizeWarnEl?.classList.remove("hidden");
  } else {
    sizeWarnEl?.classList.add("hidden");
  }

  // Error banner
  if (chatImportState.errorMessage) {
    errorEl.textContent = chatImportState.errorMessage;
    errorEl?.classList.remove("hidden");
  } else {
    errorEl?.classList.add("hidden");
  }

  // Skipped notice
  if (chatImportState.skippedInvalidCount > 0 && chatImportState.items.length > 0) {
    skippedEl.textContent = `${chatImportState.skippedInvalidCount} non-conversation or empty ${chatImportState.skippedInvalidCount === 1 ? "entry" : "entries"} skipped automatically.`;
    skippedEl?.classList.remove("hidden");
  } else {
    skippedEl?.classList.add("hidden");
  }

  const hasItems = chatImportState.items.length > 0;
  conflictSection?.classList.toggle("hidden", !hasItems);
  listWrap?.classList.toggle("hidden", !hasItems);

  if (hasItems) {
    const totalMsgs = chatImportState.items.reduce((sum, it) => sum + it.messageCount, 0);
    const totalTags = chatImportState.items.reduce(
      (sum, it) => sum + (Array.isArray(it.tags) ? it.tags.length : 0),
      0
    );
    const tagSummary = totalTags > 0 ? ` · ${totalTags} ${totalTags === 1 ? "tag" : "tags"}` : "";
    pillEl.textContent = `${chatImportState.formatLabel} · ${chatImportState.items.length} ${chatImportState.items.length === 1 ? "chat" : "chats"} · ${totalMsgs} ${totalMsgs === 1 ? "message" : "messages"}${tagSummary}`;
    pillEl?.classList.remove("hidden");
  } else {
    pillEl?.classList.add("hidden");
  }

  // Render preview list safely with textContent
  listEl.textContent = "";
  if (hasItems) {
    for (const item of chatImportState.items) {
      const row = document.createElement("label");
      const dimmed = item.isDuplicate && chatImportState.conflictMode === "skip" && !item.selected;
      row.className = `chat-import-row${dimmed ? " is-dimmed" : ""}`;

      const left = document.createElement("div");
      left.className = "chat-import-row-left";

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "chat-import-checkbox";
      checkbox.checked = Boolean(item.selected);
      checkbox.disabled = item.isDuplicate && chatImportState.conflictMode === "skip";
      checkbox.addEventListener("change", () => {
        item.selected = checkbox.checked;
        renderChatImportModal();
      });

      const titleSpan = document.createElement("span");
      titleSpan.className = "chat-import-row-title";
      titleSpan.textContent = item.title;
      titleSpan.title = item.title;

      left.appendChild(checkbox);
      left.appendChild(titleSpan);

      if (item.isDuplicate) {
        const dupBadge = document.createElement("span");
        dupBadge.className = "chat-import-dup-badge";
        dupBadge.textContent = "Duplicate ID";
        left.appendChild(dupBadge);
      }

      const statsSpan = document.createElement("span");
      statsSpan.className = "chat-import-row-stats";
      const msgLabel = `${item.messageCount} ${item.messageCount === 1 ? "msg" : "msgs"}`;
      const branchLabel = `${item.branchCount} ${item.branchCount === 1 ? "branch" : "branches"}`;
      const tagCount = Array.isArray(item.tags) ? item.tags.length : 0;
      const tagLabel = tagCount > 0 ? ` · ${tagCount} ${tagCount === 1 ? "tag" : "tags"}` : "";
      statsSpan.textContent = `${msgLabel} · ${branchLabel}${tagLabel}`;

      row.appendChild(left);
      row.appendChild(statsSpan);
      listEl.appendChild(row);
    }
  }

  const selectedItems = chatImportState.items.filter(
    (it) => it.selected && !(it.isDuplicate && chatImportState.conflictMode === "skip")
  );
  const selectedCount = selectedItems.length;

  if (confirmBtn) {
    confirmBtn.disabled = !hasItems || selectedCount === 0 || chatImportState.isCommitting;
    confirmBtn.textContent = chatImportState.isCommitting
      ? "Importing..."
      : selectedCount > 0
        ? `Import ${selectedCount} ${selectedCount === 1 ? "Chat" : "Chats"}`
        : "Import Chats";
  }

  if (footerStatusEl) {
    if (chatImportState.requiresSizeConfirm) {
      footerStatusEl.textContent = "Confirm parsing to preview conversations";
    } else if (chatImportState.errorMessage) {
      footerStatusEl.textContent = "Fix or choose another .json file to continue";
    } else if (!hasItems) {
      footerStatusEl.textContent = "Select a JSON export to preview conversations";
    } else {
      const newCount = selectedItems.filter((it) => !it.isDuplicate).length;
      const dupSelected = selectedCount - newCount;
      let label = `${selectedCount} ${selectedCount === 1 ? "chat" : "chats"} selected`;
      if (dupSelected === 0 && newCount > 0) {
        label = `${newCount} new ${newCount === 1 ? "chat" : "chats"} selected`;
      } else if (dupSelected > 0 && chatImportState.conflictMode === "keep_both") {
        label = `${selectedCount} chats selected (${dupSelected} as copies)`;
      } else if (dupSelected > 0 && chatImportState.conflictMode === "overwrite") {
        label = `${selectedCount} chats selected (${dupSelected} overwrite)`;
      }
      footerStatusEl.textContent = `${label} · Syncs to IndexedDB and local DAG`;
    }
  }
}

export function allocateClientUniqueSessionId(baseId, usedSet) {
  const clean = sanitizeImportSessionId(baseId);
  if (!usedSet.has(clean)) {
    usedSet.add(clean);
    return clean;
  }
  for (let i = 1; i < 1000; i++) {
    const cand = `${clean}_copy_${i}`;
    if (!usedSet.has(cand)) {
      usedSet.add(cand);
      return cand;
    }
  }
  const fallback = `${clean}_${Date.now()}`;
  usedSet.add(fallback);
  return fallback;
}

export async function commitChatImport() {
  if (chatImportState.isCommitting) return;
  const conflictMode = chatImportState.conflictMode;
  const selectedItems = chatImportState.items.filter(
    (it) => it.selected && !(it.isDuplicate && conflictMode === "skip")
  );
  let skippedCount = chatImportState.items.length - selectedItems.length + chatImportState.skippedInvalidCount;

  if (selectedItems.length === 0) {
    showToast("No conversations selected to import.", "info");
    return;
  }

  chatImportState.isCommitting = true;
  renderChatImportModal();

  try {
    await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.ensureChatHistoryReady === "function" ? _chatImportModalHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
    const existingIds = new Set(((typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions) || []).map((s) => s.id));
    const prepared = [];

    for (const item of selectedItems) {
      let targetId = item.id;
      if (item.isDuplicate) {
        if (conflictMode === "skip") continue;
        if (conflictMode === "keep_both") {
          targetId = allocateClientUniqueSessionId(item.id, existingIds);
        }
      } else {
        existingIds.add(targetId);
      }

      const payload = {
        ...item.rawPayload,
        id: targetId,
      };
      prepared.push({
        item,
        targetId,
        payload,
      });
    }

    // 1. Sync to local bridge backend (POST /api/sessions/import)
    let backendSynced = false;
    const backendIdQueues = new Map();
    let backendErrors = [];
    try {
      const res = await fetch(`${API_BASE}/api/sessions/import`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_format: chatImportState.formatKey,
          conflict_mode: conflictMode,
          sessions: prepared.map((p) => p.payload),
        }),
      });
      const data = await res.json().catch(() => ({}));
      const hasStructuredBatchResult = Boolean(
        data &&
          (Array.isArray(data.imported) ||
            Array.isArray(data.skipped) ||
            Array.isArray(data.errors))
      );
      if (
        (res.ok && data && data.success) ||
        (res.status === 400 && hasStructuredBatchResult && !data.error)
      ) {
        backendSynced = true;
        if (Array.isArray(data.imported)) {
          for (const rec of data.imported) {
            if (!rec || !rec.id) continue;
            const origKey = rec.original_id || rec.id;
            let queue = backendIdQueues.get(origKey);
            if (!queue) {
              queue = [];
              backendIdQueues.set(origKey, queue);
            }
            queue.push(rec.id);
          }
        }
        if (Array.isArray(data.skipped) && data.skipped.length > 0) {
          skippedCount += data.skipped.length;
        }
        if (Array.isArray(data.errors) && data.errors.length > 0) {
          backendErrors = data.errors;
        }
      } else if (res.status >= 400 && res.status < 500 && data && data.error) {
        chatImportState.errorMessage = data.error;
        chatImportState.isCommitting = false;
        renderChatImportModal();
        return;
      }
    } catch (err) {
      console.debug("[ChatImport] Bridge sync unavailable; persisting to IndexedDB only:", err);
    }

    // 2. Build normalized sessions and batch-write to IndexedDB in one transaction
    let sessionsToPersist;
    if (backendSynced) {
      sessionsToPersist = [];
      for (const entry of prepared) {
        const queue =
          backendIdQueues.get(entry.targetId) ||
          (typeof sanitizeImportSessionId === "function"
            ? backendIdQueues.get(sanitizeImportSessionId(entry.targetId))
            : null);
        if (!queue || queue.length === 0) continue;
        const finalId = queue.shift();
        sessionsToPersist.push({
          id: finalId,
          title: entry.item.title,
          createdAt: entry.item.createdAt,
          updatedAt: entry.item.updatedAt,
          pinned: entry.item.pinned,
          titleEdited: entry.item.titleEdited,
          messages: entry.item.messages,
          _messagesLoaded: true,
        });
      }
    } else {
      sessionsToPersist = prepared.map((entry) => ({
        id: entry.targetId,
        title: entry.item.title,
        createdAt: entry.item.createdAt,
        updatedAt: entry.item.updatedAt,
        pinned: entry.item.pinned,
        titleEdited: entry.item.titleEdited,
        tags: typeof normalizeChatTags === "function" ? normalizeChatTags(entry.item.tags) : [],
        messages: entry.item.messages,
        _messagesLoaded: true,
      }));
    }

    if (sessionsToPersist.length > 0) {
      await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatHistoryStore === "function" ? _chatImportModalHooks.get_chatHistoryStore() : globalThis.chatHistoryStore).importSessions(sessionsToPersist);

      // 3. Merge into in-memory chatSessions list
      for (const ses of sessionsToPersist) {
        const existingIdx = (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions).findIndex((s) => s.id === ses.id);
        if (existingIdx >= 0) {
          (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions)[existingIdx] = ses;
        } else {
          (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions).unshift(ses);
        }
      }
      (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions).sort((a, b) => {
        const ta = Date.parse(a.updatedAt || a.createdAt || 0) || 0;
        const tb = Date.parse(b.updatedAt || b.createdAt || 0) || 0;
        return tb - ta;
      });
      if (typeof invalidateSavedChatTagsCache === "function") {
        invalidateSavedChatTagsCache();
      }

      (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.renderChatHistorySidebar === "function" ? _chatImportModalHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
    }
    closeChatImportModal();

    // 4. Select the first newly imported conversation and hydrate its DAG
    if (sessionsToPersist.length > 0) {
      const firstId = sessionsToPersist[0].id;
      if ((typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_activeSessionId === "function" ? _chatImportModalHooks.get_activeSessionId() : globalThis.activeSessionId) === firstId) {
        const cur = (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s.id === firstId);
        if (cur) (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.loadSessionMessages === "function" ? _chatImportModalHooks.loadSessionMessages : globalThis.loadSessionMessages)(cur);
      } else {
        await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.switchChatSession === "function" ? _chatImportModalHooks.switchChatSession : globalThis.switchChatSession)(firstId);
      }
      if (backendSynced && typeof (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.fetchAndHydrateSessionDag === "function" ? _chatImportModalHooks.fetchAndHydrateSessionDag : globalThis.fetchAndHydrateSessionDag) === "function") {
        await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.fetchAndHydrateSessionDag === "function" ? _chatImportModalHooks.fetchAndHydrateSessionDag : globalThis.fetchAndHydrateSessionDag)(firstId);
      }
    }

    const importedCount = sessionsToPersist.length;
    const skippedSuffix = skippedCount > 0 ? ` (${skippedCount} skipped)` : "";
    const syncSuffix = backendSynced ? "" : " (local IndexedDB only)";
    const errSuffix = backendErrors.length > 0 ? ` · ${backendErrors.length} backend warnings` : "";
    showToast(
      `Imported ${importedCount} ${importedCount === 1 ? "chat" : "chats"}${skippedSuffix}${syncSuffix}${errSuffix}`,
      "success"
    );
  } catch (err) {
    chatImportState.errorMessage = `Import failed: ${err.message || err}`;
    chatImportState.isCommitting = false;
    renderChatImportModal();
  }
}

export function initChatImportUi() {
  const modal = document.getElementById("chat-import-modal");
  const btnClose = document.getElementById("btn-close-chat-import-modal");
  const btnCancel = document.getElementById("btn-cancel-chat-import-modal");
  const btnConfirm = document.getElementById("btn-confirm-chat-import");
  const btnChangeFile = document.getElementById("btn-chat-import-change-file");
  const btnParseLarge = document.getElementById("btn-chat-import-parse-large");
  const conflictGroup = document.getElementById("chat-import-conflict-group");
  const importBtn = document.getElementById("btn-import-chat-history");
  const fileInput = document.getElementById("chat-import-file-input");
  const dropBanner = document.getElementById("chat-history-drop-banner");
  const sidebar =
    typeof chatHistorySidebar !== "undefined"
      ? chatHistorySidebar
      : document.getElementById("chat-history-sidebar");

  if (importBtn && fileInput) {
    importBtn.addEventListener("click", () => {
      if (typeof (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.closeAllChatExportMenus === "function" ? _chatImportModalHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus) === "function") {
        (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.closeAllChatExportMenus === "function" ? _chatImportModalHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
      }
      fileInput.value = "";
      fileInput.click();
    });
  }

  if (btnChangeFile && fileInput) {
    btnChangeFile.addEventListener("click", () => {
      fileInput.value = "";
      fileInput.click();
    });
  }

  if (fileInput) {
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      if (file) {
        handleChatImportFileSelected(file);
      }
    });
  }

  btnClose?.addEventListener("click", closeChatImportModal);
  btnCancel?.addEventListener("click", closeChatImportModal);
  btnConfirm?.addEventListener("click", commitChatImport);
  btnParseLarge?.addEventListener("click", () => {
    if (chatImportState.file) {
      parseLoadedChatImportFile(chatImportState.file);
    }
  });

  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeChatImportModal();
    });
  }

  if (conflictGroup) {
    const selectConflictMode = (btn) => {
      if (!btn) return;
      const mode = btn.getAttribute("data-conflict-mode");
      if (!mode || mode === chatImportState.conflictMode) return;
      applyConflictModeSelectionDefaults(mode);
      renderChatImportModal();
    };
    conflictGroup.addEventListener("click", (e) => {
      const btn = e.target.closest(".chat-import-seg-btn");
      selectConflictMode(btn);
    });
    if (
      window.HugurKeyboardMenu &&
      typeof window.HugurKeyboardMenu.createRovingRadiogroupController === "function"
    ) {
      conflictGroup._rovingRadioController =
        window.HugurKeyboardMenu.createRovingRadiogroupController({
          group: conflictGroup,
          radioSelector: ".chat-import-seg-btn",
          onSelect: (btn) => selectConflictMode(btn),
        });
    }
  }

  // Sidebar .json drag-and-drop support
  if (sidebar) {
    let dragDepth = 0;
    const setDragState = (active) => {
      sidebar.classList.toggle("is-drag-over", active);
      dropBanner?.classList.toggle("hidden", !active);
    };
    sidebar.addEventListener("dragenter", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes("Files")) return;
      e.preventDefault();
      dragDepth += 1;
      setDragState(true);
    });
    sidebar.addEventListener("dragover", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes("Files")) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    });
    sidebar.addEventListener("dragleave", () => {
      if (dragDepth > 0) dragDepth -= 1;
      if (dragDepth === 0) setDragState(false);
    });
    sidebar.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      dragDepth = 0;
      setDragState(false);
      const files = e.dataTransfer && e.dataTransfer.files;
      if (!files || files.length === 0) return;
      const jsonFile = Array.from(files).find((f) =>
        String(f.name || "").toLowerCase().endsWith(".json")
      ) || files[0];
      if (jsonFile) {
        handleChatImportFileSelected(jsonFile);
      }
    });
  }
}

export async function exportChatFolder(folderId) {
  await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.ensureChatHistoryReady === "function" ? _chatImportModalHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
  const foldersArr = typeof (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatFolders === "function" ? _chatImportModalHooks.get_chatFolders() : globalThis.chatFolders) !== "undefined" && Array.isArray((typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatFolders === "function" ? _chatImportModalHooks.get_chatFolders() : globalThis.chatFolders)) ? (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatFolders === "function" ? _chatImportModalHooks.get_chatFolders() : globalThis.chatFolders) : [];
  const folder = foldersArr.find((f) => f && f.id === folderId);
  if (!folder) {
    showToast("Folder not found.", "info");
    return;
  }
  const subtreeIds = (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.collectDescendantFolderIds === "function" ? _chatImportModalHooks.collectDescendantFolderIds : globalThis.collectDescendantFolderIds)(folderId, foldersArr);
  subtreeIds.add(folderId);
  const targetSessions = (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions).filter((s) => s && s.folderId && subtreeIds.has(s.folderId));
  await (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.ensureSessionsMessagesLoaded === "function" ? _chatImportModalHooks.ensureSessionsMessagesLoaded : globalThis.ensureSessionsMessagesLoaded)(targetSessions, { skipSearchPrime: true });
  const baseName = sanitizeExportFilename(`${folder.name || "folder"}-folder`, "hugur-folder");
  const jsonText = formatFolderAsJson(folder, foldersArr, (typeof _chatImportModalHooks !== "undefined" && typeof _chatImportModalHooks.get_chatSessions === "function" ? _chatImportModalHooks.get_chatSessions() : globalThis.chatSessions));
  triggerBlobDownload(jsonText, `${baseName}.json`, "application/json;charset=utf-8");
  showToast(
    `Exported folder "${folder.name}" (${targetSessions.length} chat${targetSessions.length === 1 ? "" : "s"}) as JSON`,
    "success"
  );
}
