// HUGUR Studio ES Module: ui/command_palette.js
import {
  btnSaveFile,
  chatHistorySidebar,
  chatInput,
  contextMentionsPopup,
  currentColorMode,
  headerModelSelect,
  mentionAgentsPopup,
  messagesList,
  setColorMode,
  slashCommandsPopup,
} from "../client/bridge.js";
import {
  KEYBOARD_SHORTCUTS,
  SLASH_COMMANDS,
  currentTab,
  getChatDraft,
  hasChatDraft,
  resizeChatInput,
  setChatDraft,
  showToast,
  switchTab,
  toggleSidebarCollapse,
} from "../client/lifecycle.js";
import { escapeHtml } from "../state/store.js";

const _paletteHooks = {
  archiveAllChatSessions: null,
  archiveChatSession: null,
  openArchivedChatsModal: null,
  getChatSearchSnippet: null,
  isSessionGenerating: null,
  matchChatSearchWithSnippet: null,
  matchesChatSearch: null,
  getActiveSessionId: null,
  confirmLeaveTemporaryChatIfNeeded: null,
  createNewChatSession: null,
  createNewTemporaryChatSession: null,
  discardTemporarySession: null,
  flushPendingHistoryRender: null,
  switchChatSession: null,
  getZeroArgSlashCommands: null,
  stopCurrentChatGeneration: null,
  getChatSearchDebounceMs: () => 90,
  getChatHistoryStore: null,
  getChatSessions: null,
  setChatHistoryCollapsed: null,
  getDisclosureOverlayController: null,
  getModalA11yController: null,
  getCurrentColorMode: null,
  setColorMode: null,
  getActiveModel: null,
  toggleTemporaryChatMode: null,
  createChatFolder: null,
  saveCurrentProjectFile: null,
  copyToClipboard: null,
};

export function registerCommandPaletteHooks(hooks = {}) {
  if (!hooks || typeof hooks !== "object") return;
  for (const [key, val] of Object.entries(hooks)) {
    if (key in _paletteHooks && typeof val === "function") {
      _paletteHooks[key] = val;
    }
  }
  if (hooks.DisclosureOverlayController && typeof hooks.getDisclosureOverlayController !== "function") {
    const ctrl = hooks.DisclosureOverlayController;
    _paletteHooks.getDisclosureOverlayController = () => ctrl;
  }
  if (hooks.ZERO_ARG_SLASH_COMMANDS && typeof hooks.getZeroArgSlashCommands !== "function") {
    const cmds = hooks.ZERO_ARG_SLASH_COMMANDS;
    _paletteHooks.getZeroArgSlashCommands = () => cmds;
  }
  if (typeof hooks.CHAT_SEARCH_DEBOUNCE_MS === "number") {
    const ms = hooks.CHAT_SEARCH_DEBOUNCE_MS;
    _paletteHooks.getChatSearchDebounceMs = () => ms;
  }
}

export function getMissingCommandPaletteHooks() {
  return Object.entries(_paletteHooks)
    .filter(([, fn]) => typeof fn !== "function")
    .map(([key]) => key);
}

export function assertCommandPaletteHooksRegistered() {
  const missing = getMissingCommandPaletteHooks();
  if (missing.length > 0) {
    throw new Error(`[ui/command_palette] Missing required hooks: ${missing.join(", ")}`);
  }
}

function _getActiveSessionId() {
  return typeof _paletteHooks.getActiveSessionId === "function"
    ? _paletteHooks.getActiveSessionId()
    : null;
}

function _getChatSessions() {
  const list = typeof _paletteHooks.getChatSessions === "function"
    ? _paletteHooks.getChatSessions()
    : null;
  return Array.isArray(list) ? list : [];
}

function _getChatHistoryStore() {
  return typeof _paletteHooks.getChatHistoryStore === "function"
    ? _paletteHooks.getChatHistoryStore()
    : null;
}

function _getModalA11yController() {
  return typeof _paletteHooks.getModalA11yController === "function"
    ? _paletteHooks.getModalA11yController()
    : null;
}


// ==========================================================================
// Command Palette (Ctrl+K) & Keyboard Shortcuts Help Modal (Ctrl+/)
// ==========================================================================

let _paletteFlatItems = [];
let _paletteActiveIndex = 0;
let _paletteLastAnnouncedCount = null;

export function isEditableKeyboardTarget(target) {
  if (!target || !(target instanceof Element)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (target.isContentEditable) return true;
  return Boolean(target.closest('[contenteditable="true"]'));
}

// === IN-CHAT FIND BAR START ===
export const CHAT_CONTENT_SURFACE_SELECTOR =
  ".msg-body, .compare-col-body, .compare-council-body, .council-collapsible";
export const CHAT_FIND_MAX_MATCHES = 2000;
const CHAT_FIND_INPUT_DEBOUNCE_MS = 100;
export const CHAT_FIND_REINDEX_DEBOUNCE_MS = 120;
export const CHAT_FIND_SKIP_TAGS = new Set([
  "SCRIPT",
  "STYLE",
  "NOSCRIPT",
  "TEXTAREA",
  "INPUT",
  "SELECT",
  "BUTTON",
  "SVG",
  "MATH",
  "IFRAME",
  "OBJECT",
  "CANVAS",
  "TEMPLATE",
]);

export const chatFindState = {
  isOpen: false,
  query: "",
  matches: [],
  activeIndex: -1,
  inputTimer: null,
  reindexTimer: null,
  scrollRafId: null,
  isMutating: false,
  observer: null,
  bodyOrder: [],
  matchesByBody: new Map(),
  dirtyBodies: new Set(),
  needsFullReindex: false,
  returnFocusEl: null,
  initialized: false,
};

export function getChatFindElements() {
  return {
    bar: document.getElementById("chat-find-bar"),
    input: document.getElementById("chat-find-input"),
    countEl: document.getElementById("chat-find-count"),
    contextEl: document.getElementById("chat-find-context"),
    prevBtn: document.getElementById("btn-chat-find-prev"),
    nextBtn: document.getElementById("btn-chat-find-next"),
    closeBtn: document.getElementById("btn-chat-find-close"),
    list: document.getElementById("messages-list"),
  };
}

export function isChatContentSurfaceElement(el) {
  if (!el || el.nodeType !== 1 || !el.classList || typeof el.classList.contains !== "function") {
    return false;
  }
  return (
    el.classList.contains("msg-body") ||
    el.classList.contains("compare-col-body") ||
    el.classList.contains("compare-council-body") ||
    el.classList.contains("council-collapsible")
  );
}

export function getChatContentSurfaceContainers(root) {
  if (!root || typeof root.querySelectorAll !== "function") return [];
  const raw = Array.from(root.querySelectorAll(CHAT_CONTENT_SURFACE_SELECTOR));
  if (raw.length <= 1) return raw;
  const seen = new Set(raw);
  return raw.filter((el) => {
    let cur = el.parentNode;
    while (cur && cur !== root) {
      if (seen.has(cur)) return false;
      cur = cur.parentNode;
    }
    return true;
  });
}

export function findChatFindAncestorByClass(el, className) {
  let cur = el && el.nodeType === 1 ? el : el?.parentNode;
  while (cur && cur.nodeType === 1) {
    if (cur.classList && typeof cur.classList.contains === "function" && cur.classList.contains(className)) {
      return cur;
    }
    cur = cur.parentNode;
  }
  return null;
}

export function getChatFindMatchContextLabel(mark) {
  if (!mark) return "";
  const compareCol = findChatFindAncestorByClass(mark, "compare-column");
  const thinkingDetails = findChatFindAncestorByClass(mark, "thinking-accordion");
  const councilCollapsible = findChatFindAncestorByClass(mark, "council-collapsible");
  const councilBlock =
    findChatFindAncestorByClass(mark, "compare-council-body") ||
    findChatFindAncestorByClass(mark, "compare-council-block");

  if (compareCol) {
    let modelName = typeof compareCol.getAttribute === "function"
      ? String(compareCol.getAttribute("data-model") || "").trim()
      : "";
    if (!modelName && typeof compareCol.querySelector === "function") {
      const modelEl = compareCol.querySelector(".compare-col-model");
      modelName = String(modelEl?.textContent || "").trim();
    }
    if (thinkingDetails) {
      return modelName ? `${modelName} \u00b7 Thinking` : "Thinking";
    }
    return modelName || "Compare";
  }

  if (councilCollapsible) {
    return "Council \u00b7 Consensus";
  }

  if (councilBlock) {
    return "Model Council";
  }

  if (thinkingDetails) {
    return "Thinking";
  }

  return "";
}

export function revealChatFindMatch(mark) {
  if (!mark) return;
  const prevMutating = chatFindState.isMutating;
  chatFindState.isMutating = true;
  try {
    let cur = mark.parentNode;
    while (cur && cur.nodeType === 1) {
      if (String(cur.tagName || "").toUpperCase() === "DETAILS") {
        if (!cur.open) {
          cur.open = true;
        }
        if (typeof cur.setAttribute === "function" && !cur.hasAttribute?.("open")) {
          cur.setAttribute("open", "");
        }
      }
      cur = cur.parentNode;
    }

    const colEl = findChatFindAncestorByClass(mark, "compare-column");
    if (colEl) {
      const grid = findChatFindAncestorByClass(colEl, "compare-columns-grid");
      const cardMsg = findChatFindAncestorByClass(colEl, "compare-turn-message");
      const isTabView = Boolean(
        (grid && grid.classList && grid.classList.contains("is-tab-view")) ||
        (cardMsg && cardMsg._compareState && cardMsg._compareState.isTabView)
      );
      if (isTabView) {
        const colIdxAttr = typeof colEl.getAttribute === "function"
          ? colEl.getAttribute("data-col-index")
          : null;
        let colIdx = colIdxAttr !== null && colIdxAttr !== "" ? Number(colIdxAttr) : -1;
        if (colIdx < 0 && grid && typeof grid.querySelectorAll === "function") {
          colIdx = Array.from(grid.querySelectorAll(".compare-column")).indexOf(colEl);
        }
        if (
          cardMsg &&
          cardMsg._compareState &&
          typeof cardMsg._compareState._syncTabViewUi === "function" &&
          colIdx >= 0
        ) {
          cardMsg._compareState.activeTabIndex = colIdx;
          cardMsg._compareState._syncTabViewUi();
        } else if (grid && typeof grid.querySelectorAll === "function") {
          const cols = Array.from(grid.querySelectorAll(".compare-column"));
          cols.forEach((cEl) => {
            cEl.classList?.toggle("is-tab-visible", cEl === colEl);
          });
          const cardRoot = cardMsg || grid.parentNode;
          if (cardRoot && typeof cardRoot.querySelectorAll === "function" && colIdx >= 0) {
            const pills = Array.from(cardRoot.querySelectorAll(".compare-tab-pill"));
            pills.forEach((pEl, i) => {
              const isActive = i === colIdx;
              pEl.classList?.toggle("is-active", isActive);
              if (typeof pEl.setAttribute === "function") {
                pEl.setAttribute("aria-pressed", isActive ? "true" : "false");
              }
            });
          }
          if (cardMsg && cardMsg._compareState && colIdx >= 0) {
            cardMsg._compareState.activeTabIndex = colIdx;
          }
        }
      }
    }

    if (chatFindState.observer && typeof chatFindState.observer.takeRecords === "function") {
      chatFindState.observer.takeRecords();
    }
  } finally {
    chatFindState.isMutating = prevMutating;
  }
}

function cancelPendingChatFindInput() {
  if (chatFindState.inputTimer !== null) {
    clearTimeout(chatFindState.inputTimer);
    chatFindState.inputTimer = null;
  }
}

function cancelPendingChatFindReindex() {
  if (chatFindState.reindexTimer !== null) {
    clearTimeout(chatFindState.reindexTimer);
    chatFindState.reindexTimer = null;
  }
  chatFindState.dirtyBodies.clear();
  chatFindState.needsFullReindex = false;
}

function cancelPendingChatFindScroll() {
  if (chatFindState.scrollRafId !== null) {
    if (typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(chatFindState.scrollRafId);
    }
    chatFindState.scrollRafId = null;
  }
}

function scheduleChatFindScroll(activeMark) {
  cancelPendingChatFindScroll();
  if (!activeMark || typeof activeMark.scrollIntoView !== "function") return;
  if (typeof requestAnimationFrame === "function") {
    chatFindState.scrollRafId = requestAnimationFrame(() => {
      chatFindState.scrollRafId = null;
      if (activeMark.isConnected !== false && typeof activeMark.scrollIntoView === "function") {
        activeMark.scrollIntoView({ block: "center" });
      }
    });
  } else {
    activeMark.scrollIntoView({ block: "center" });
  }
}

export function shouldSkipChatFindElement(el) {
  if (!el || el.nodeType !== 1) return true;
  const tag = String(el.tagName || "").toUpperCase();
  if (CHAT_FIND_SKIP_TAGS.has(tag)) return true;
  if (el.shadowRoot) return true;
  if (typeof el.getAttribute === "function") {
    if (el.getAttribute("contenteditable") === "true") return true;
    if (el.getAttribute("role") === "button") return true;
    if (el.getAttribute("data-openui-root") !== null) return true;
  }
  if (el.classList && typeof el.classList.contains === "function") {
    if (
      el.classList.contains("openui-host") ||
      el.classList.contains("btn-copy-code") ||
      el.classList.contains("code-copy-btn") ||
      el.classList.contains("code-block-header") ||
      el.classList.contains("msg-actions") ||
      el.classList.contains("msg-footer-actions") ||
      el.classList.contains("compare-col-actions") ||
      el.classList.contains("chat-find-bar") ||
      el.classList.contains("chat-find-match")
    ) {
      return true;
    }
  }
  return false;
}

export function collectChatFindTextNodes(root, out) {
  const results = Array.isArray(out) ? out : [];
  if (!root) return results;

  if (typeof document !== "undefined" && typeof document.createTreeWalker === "function") {
    const showMask =
      typeof NodeFilter !== "undefined"
        ? NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT
        : 5;
    const FILTER_ACCEPT =
      typeof NodeFilter !== "undefined" && NodeFilter.FILTER_ACCEPT
        ? NodeFilter.FILTER_ACCEPT
        : 1;
    const FILTER_REJECT =
      typeof NodeFilter !== "undefined" && NodeFilter.FILTER_REJECT
        ? NodeFilter.FILTER_REJECT
        : 2;
    const FILTER_SKIP =
      typeof NodeFilter !== "undefined" && NodeFilter.FILTER_SKIP
        ? NodeFilter.FILTER_SKIP
        : 3;

    const walker = document.createTreeWalker(root, showMask, {
      acceptNode(node) {
        if (!node) return FILTER_SKIP;
        if (node.nodeType === 1) {
          return shouldSkipChatFindElement(node) ? FILTER_REJECT : FILTER_SKIP;
        }
        if (node.nodeType === 3) {
          return node.nodeValue && node.nodeValue.length > 0 ? FILTER_ACCEPT : FILTER_SKIP;
        }
        return FILTER_SKIP;
      },
    });
    let current = walker.nextNode();
    while (current) {
      results.push(current);
      current = walker.nextNode();
    }
    return results;
  }

  // Iterative child-pointer fallback (zero Array.from childNodes copying)
  let cur = root.firstChild || (root.childNodes && root.childNodes.length ? root.childNodes[0] : null);
  if (!cur) return results;
  if ("nextSibling" in cur) {
    while (cur) {
      if (cur.nodeType === 3) {
        if (cur.nodeValue && cur.nodeValue.length > 0) {
          results.push(cur);
        }
      } else if (cur.nodeType === 1 && !shouldSkipChatFindElement(cur) && cur.firstChild) {
        cur = cur.firstChild;
        continue;
      }
      while (cur && cur !== root) {
        if (cur.nextSibling) {
          cur = cur.nextSibling;
          break;
        }
        cur = cur.parentNode;
      }
      if (!cur || cur === root) break;
    }
    return results;
  }

  // Iterative index-stack fallback for minimal DOM harnesses without nextSibling
  const stack = [{ node: root, index: 0 }];
  while (stack.length > 0) {
    const frame = stack[stack.length - 1];
    const children = frame.node.childNodes;
    if (!children || frame.index >= children.length) {
      stack.pop();
      continue;
    }
    const child = children[frame.index++];
    if (!child) continue;
    if (child.nodeType === 3) {
      if (child.nodeValue && child.nodeValue.length > 0) {
        results.push(child);
      }
    } else if (child.nodeType === 1 && !shouldSkipChatFindElement(child)) {
      if (child.childNodes && child.childNodes.length > 0) {
        stack.push({ node: child, index: 0 });
      }
    }
  }
  return results;
}

export function updateChatFindUi() {
  const { countEl, contextEl, prevBtn, nextBtn } = getChatFindElements();
  const total = chatFindState.matches.length;
  const hasQuery = chatFindState.query.length > 0;
  if (countEl) {
    if (!hasQuery) {
      countEl.textContent = "";
      countEl.classList?.remove("is-empty-result");
    } else if (total === 0) {
      countEl.textContent = "0 of 0";
      countEl.classList?.add("is-empty-result");
    } else {
      countEl.textContent = `${chatFindState.activeIndex + 1} of ${total}`;
      countEl.classList?.remove("is-empty-result");
    }
  }
  if (contextEl) {
    const activeMark =
      hasQuery && total > 0 && chatFindState.activeIndex >= 0 && chatFindState.activeIndex < total
        ? chatFindState.matches[chatFindState.activeIndex]
        : null;
    const contextLabel = activeMark ? getChatFindMatchContextLabel(activeMark) : "";
    contextEl.textContent = contextLabel;
    if (typeof contextEl.setAttribute === "function") {
      if (contextLabel) {
        contextEl.setAttribute("title", contextLabel);
      } else if (typeof contextEl.removeAttribute === "function") {
        contextEl.removeAttribute("title");
      }
    }
  }
  if (prevBtn) prevBtn.disabled = total === 0;
  if (nextBtn) nextBtn.disabled = total === 0;
}

function unwrapChatFindMarksInRoot(root) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  const marks = Array.from(root.querySelectorAll("mark.chat-find-match"));
  if (marks.length === 0) return;
  const affectedParents = new Set();
  for (let i = 0; i < marks.length; i++) {
    const mark = marks[i];
    const parent = mark.parentNode;
    if (!parent) continue;
    affectedParents.add(parent);
    while (mark.firstChild) {
      parent.insertBefore(mark.firstChild, mark);
    }
    parent.removeChild(mark);
  }
  affectedParents.forEach((parent) => {
    if (typeof parent.normalize === "function") {
      parent.normalize();
    }
  });
}

function highlightChatFindBody(body, lowerQuery, queryLen, remainingBudget) {
  const bodyMatches = [];
  if (!body || remainingBudget <= 0) return bodyMatches;
  const textNodes = collectChatFindTextNodes(body);
  for (let t = 0; t < textNodes.length && bodyMatches.length < remainingBudget; t++) {
    const node = textNodes[t];
    const parent = node.parentNode;
    if (!parent) continue;
    const text = node.nodeValue || "";
    const lowerText = text.toLowerCase();
    let searchPos = 0;
    let matchIdx = lowerText.indexOf(lowerQuery, searchPos);
    if (matchIdx === -1) continue;

    const frag = document.createDocumentFragment();
    let lastEnd = 0;
    while (matchIdx !== -1 && bodyMatches.length < remainingBudget) {
      if (matchIdx > lastEnd) {
        frag.appendChild(document.createTextNode(text.slice(lastEnd, matchIdx)));
      }
      const mark = document.createElement("mark");
      mark.className = "chat-find-match";
      mark.textContent = text.slice(matchIdx, matchIdx + queryLen);
      frag.appendChild(mark);
      bodyMatches.push(mark);
      lastEnd = matchIdx + queryLen;
      searchPos = lastEnd;
      matchIdx = lowerText.indexOf(lowerQuery, searchPos);
    }
    if (lastEnd < text.length) {
      frag.appendChild(document.createTextNode(text.slice(lastEnd)));
    }
    parent.insertBefore(frag, node);
    parent.removeChild(node);
  }
  return bodyMatches;
}

export function clearChatFindHighlights() {
  cancelPendingChatFindInput();
  cancelPendingChatFindReindex();
  cancelPendingChatFindScroll();
  const { list } = getChatFindElements();
  chatFindState.isMutating = true;
  try {
    unwrapChatFindMarksInRoot(list);
    if (chatFindState.observer && typeof chatFindState.observer.takeRecords === "function") {
      chatFindState.observer.takeRecords();
    }
  } finally {
    chatFindState.isMutating = false;
  }
  chatFindState.matches = [];
  chatFindState.activeIndex = -1;
  chatFindState.bodyOrder = [];
  chatFindState.matchesByBody.clear();
  updateChatFindUi();
}

export function setActiveChatFindMatch(index, opts) {
  const total = chatFindState.matches.length;
  if (total === 0) {
    cancelPendingChatFindScroll();
    chatFindState.activeIndex = -1;
    updateChatFindUi();
    return null;
  }
  if (chatFindState.activeIndex >= 0 && chatFindState.activeIndex < total) {
    chatFindState.matches[chatFindState.activeIndex]?.classList?.remove("is-active");
  }
  const wrapped = ((index % total) + total) % total;
  chatFindState.activeIndex = wrapped;
  const activeMark = chatFindState.matches[wrapped];
  if (activeMark) {
    activeMark.classList?.add("is-active");
    if (!(opts && opts.skipScroll)) {
      revealChatFindMatch(activeMark);
      scheduleChatFindScroll(activeMark);
    }
  }
  updateChatFindUi();
  return activeMark || null;
}

export function applyChatFindHighlights(rawQuery, opts) {
  const query = String(rawQuery || "");
  const prevIndex = chatFindState.activeIndex;
  chatFindState.query = query;
  clearChatFindHighlights();
  if (!query) {
    return 0;
  }
  const flushPending =
    typeof _paletteHooks !== "undefined" && typeof _paletteHooks.flushPendingHistoryRender === "function"
      ? _paletteHooks.flushPendingHistoryRender
      : (typeof globalThis.flushPendingHistoryRender === "function" ? globalThis.flushPendingHistoryRender : null);
  if (flushPending) {
    flushPending();
  }
  const { list } = getChatFindElements();
  if (!list || typeof list.querySelectorAll !== "function") {
    updateChatFindUi();
    return 0;
  }

  const lowerQuery = query.toLowerCase();
  const queryLen = query.length;
  const matches = [];
  const bodies = getChatContentSurfaceContainers(list);
  chatFindState.bodyOrder = bodies;

  chatFindState.isMutating = true;
  try {
    for (let b = 0; b < bodies.length; b++) {
      const body = bodies[b];
      const remaining = CHAT_FIND_MAX_MATCHES - matches.length;
      if (remaining <= 0) {
        chatFindState.matchesByBody.set(body, []);
        continue;
      }
      const bodyMatches = highlightChatFindBody(body, lowerQuery, queryLen, remaining);
      chatFindState.matchesByBody.set(body, bodyMatches);
      for (let m = 0; m < bodyMatches.length; m++) {
        matches.push(bodyMatches[m]);
      }
    }
  } finally {
    chatFindState.isMutating = false;
  }

  chatFindState.matches = matches;
  if (matches.length > 0) {
    const nextIdx = opts && opts.preserveIndex && prevIndex >= 0
      ? Math.min(prevIndex, matches.length - 1)
      : 0;
    setActiveChatFindMatch(nextIdx, { skipScroll: Boolean(opts && opts.skipScroll) });
  } else {
    chatFindState.activeIndex = -1;
    updateChatFindUi();
  }
  return matches.length;
}

function applyIncrementalChatFindHighlights(dirtyBodies, opts) {
  const query = chatFindState.query;
  if (!query) return 0;
  const { list } = getChatFindElements();
  if (!list || typeof list.querySelectorAll !== "function") {
    return applyChatFindHighlights(query, opts);
  }
  if (!dirtyBodies || dirtyBodies.size === 0) {
    return chatFindState.matches.length;
  }

  // Fall back to a full pass if any dirty body is no longer inside #messages-list
  let hasUnknownBody = chatFindState.bodyOrder.length === 0;
  for (const body of dirtyBodies) {
    if (typeof list.contains === "function" && !list.contains(body)) {
      return applyChatFindHighlights(query, opts);
    }
    if (!chatFindState.matchesByBody.has(body)) {
      hasUnknownBody = true;
    }
  }

  if (hasUnknownBody) {
    const freshBodies = getChatContentSurfaceContainers(list);
    const freshSet = new Set(freshBodies);
    chatFindState.bodyOrder = freshBodies;
    for (const existingBody of Array.from(chatFindState.matchesByBody.keys())) {
      if (!freshSet.has(existingBody)) {
        chatFindState.matchesByBody.delete(existingBody);
      }
    }
  }

  const lowerQuery = query.toLowerCase();
  const queryLen = query.length;
  const prevIndex = chatFindState.activeIndex;
  const prevActiveMark =
    prevIndex >= 0 && prevIndex < chatFindState.matches.length
      ? chatFindState.matches[prevIndex]
      : null;

  if (prevActiveMark) {
    prevActiveMark.classList?.remove("is-active");
  }

  const allMatches = [];
  chatFindState.isMutating = true;
  try {
    for (let b = 0; b < chatFindState.bodyOrder.length; b++) {
      const body = chatFindState.bodyOrder[b];
      const remaining = CHAT_FIND_MAX_MATCHES - allMatches.length;
      if (dirtyBodies.has(body)) {
        unwrapChatFindMarksInRoot(body);
        const freshMatches =
          remaining > 0 ? highlightChatFindBody(body, lowerQuery, queryLen, remaining) : [];
        chatFindState.matchesByBody.set(body, freshMatches);
        for (let m = 0; m < freshMatches.length; m++) {
          allMatches.push(freshMatches[m]);
        }
      } else {
        const existing = chatFindState.matchesByBody.get(body) || [];
        if (remaining <= 0) {
          if (existing.length > 0) {
            unwrapChatFindMarksInRoot(body);
            chatFindState.matchesByBody.set(body, []);
          }
        } else if (existing.length > remaining) {
          unwrapChatFindMarksInRoot(body);
          const trimmed = highlightChatFindBody(body, lowerQuery, queryLen, remaining);
          chatFindState.matchesByBody.set(body, trimmed);
          for (let m = 0; m < trimmed.length; m++) {
            allMatches.push(trimmed[m]);
          }
        } else {
          for (let m = 0; m < existing.length; m++) {
            allMatches.push(existing[m]);
          }
        }
      }
    }
  } finally {
    chatFindState.isMutating = false;
  }

  chatFindState.activeIndex = -1;
  chatFindState.matches = allMatches;
  if (allMatches.length > 0) {
    let nextIdx = 0;
    if (opts && opts.preserveIndex) {
      const sameIdx = prevActiveMark ? allMatches.indexOf(prevActiveMark) : -1;
      if (sameIdx !== -1) {
        nextIdx = sameIdx;
      } else if (prevIndex >= 0) {
        nextIdx = Math.min(prevIndex, allMatches.length - 1);
      }
    }
    setActiveChatFindMatch(nextIdx, { skipScroll: Boolean(opts && opts.skipScroll) });
  } else {
    cancelPendingChatFindScroll();
    updateChatFindUi();
  }
  return allMatches.length;
}

function findEnclosingMsgBody(node, list) {
  let cur = node;
  let match = null;
  while (cur && cur !== list) {
    if (isChatContentSurfaceElement(cur)) {
      match = cur;
    }
    cur = cur.parentNode;
  }
  return match;
}

function collectDirtyBodiesFromRecords(records, list) {
  const bodies = new Set();
  if (!Array.isArray(records) || records.length === 0) {
    return { full: true, bodies };
  }
  for (let i = 0; i < records.length; i++) {
    const rec = records[i];
    if (!rec) {
      return { full: true, bodies };
    }
    if (rec.removedNodes && rec.removedNodes.length > 0) {
      return { full: true, bodies };
    }
    const hasAdded = Boolean(rec.addedNodes && rec.addedNodes.length > 0);
    if (!rec.target && !hasAdded) {
      return { full: true, bodies };
    }
    if (rec.target) {
      const targetBody = findEnclosingMsgBody(rec.target, list);
      if (targetBody) {
        bodies.add(targetBody);
      }
    }
    if (hasAdded) {
      for (let j = 0; j < rec.addedNodes.length; j++) {
        const added = rec.addedNodes[j];
        if (!added) continue;
        const enclosing = findEnclosingMsgBody(added, list);
        if (enclosing) {
          bodies.add(enclosing);
        } else if (added.nodeType === 1 && typeof added.querySelectorAll === "function") {
          const nested = getChatContentSurfaceContainers(added);
          for (let k = 0; k < nested.length; k++) {
            bodies.add(nested[k]);
          }
        }
      }
    }
  }
  return { full: false, bodies };
}

export function stepChatFindMatch(delta) {
  if (!chatFindState.matches.length) return null;
  const step = Number(delta) || 1;
  return setActiveChatFindMatch(chatFindState.activeIndex + step, { skipScroll: false });
}

function scheduleChatFindInput(rawQuery) {
  cancelPendingChatFindInput();
  const query = String(rawQuery || "");
  if (!query) {
    applyChatFindHighlights("", { preserveIndex: false, skipScroll: false });
    return;
  }
  chatFindState.inputTimer = setTimeout(() => {
    chatFindState.inputTimer = null;
    if (!chatFindState.isOpen) return;
    const { input } = getChatFindElements();
    const currentVal = input ? input.value : query;
    applyChatFindHighlights(currentVal, { preserveIndex: false, skipScroll: false });
  }, CHAT_FIND_INPUT_DEBOUNCE_MS);
}

function flushPendingChatFindInput(opts) {
  if (chatFindState.inputTimer === null) return false;
  cancelPendingChatFindInput();
  const { input } = getChatFindElements();
  const currentVal = input ? input.value : "";
  if (opts && opts.backward) {
    applyChatFindHighlights(currentVal, { preserveIndex: false, skipScroll: true });
    if (chatFindState.matches.length > 0) {
      setActiveChatFindMatch(chatFindState.matches.length - 1, { skipScroll: false });
    }
  } else {
    applyChatFindHighlights(currentVal, { preserveIndex: false, skipScroll: false });
  }
  return true;
}

function scheduleChatFindReindex(records) {
  if (!chatFindState.isOpen || !chatFindState.query || chatFindState.isMutating) return;
  const { list } = getChatFindElements();
  const resolved = collectDirtyBodiesFromRecords(records, list);
  if (resolved.full) {
    chatFindState.needsFullReindex = true;
  } else {
    resolved.bodies.forEach((b) => chatFindState.dirtyBodies.add(b));
  }
  if (!chatFindState.needsFullReindex && chatFindState.dirtyBodies.size === 0) {
    return;
  }
  if (chatFindState.reindexTimer !== null) {
    clearTimeout(chatFindState.reindexTimer);
  }
  chatFindState.reindexTimer = setTimeout(() => {
    chatFindState.reindexTimer = null;
    const doFull = chatFindState.needsFullReindex;
    const dirty = new Set(chatFindState.dirtyBodies);
    chatFindState.needsFullReindex = false;
    chatFindState.dirtyBodies.clear();
    if (!chatFindState.isOpen || !chatFindState.query || chatFindState.isMutating) return;
    if (doFull) {
      applyChatFindHighlights(chatFindState.query, { preserveIndex: true, skipScroll: true });
    } else if (dirty.size > 0) {
      applyIncrementalChatFindHighlights(dirty, { preserveIndex: true, skipScroll: true });
    }
  }, CHAT_FIND_REINDEX_DEBOUNCE_MS);
}

export function stopChatFindObserver() {
  cancelPendingChatFindReindex();
  if (chatFindState.observer) {
    try {
      chatFindState.observer.disconnect();
    } catch { /* ignore */ }
    chatFindState.observer = null;
  }
}

export function startChatFindObserver() {
  stopChatFindObserver();
  if (typeof MutationObserver === "undefined") return;
  const { list } = getChatFindElements();
  if (!list) return;
  chatFindState.observer = new MutationObserver((records) => {
    if (!chatFindState.isMutating) {
      scheduleChatFindReindex(records);
    }
  });
  chatFindState.observer.observe(list, {
    childList: true,
    subtree: true,
    characterData: true,
  });
}

export function openChatFindBar(initialQuery, opts) {
  const { bar, input } = getChatFindElements();
  if (!bar || !input) return false;
  initChatFindBar();
  cancelPendingChatFindInput();
  if (!chatFindState.isOpen) {
    const active = document.activeElement;
    if (active && typeof bar.contains === "function" && !bar.contains(active)) {
      chatFindState.returnFocusEl = active;
    }
  }
  chatFindState.isOpen = true;
  bar.classList.remove("hidden");
  bar.inert = false;
  bar.setAttribute("aria-hidden", "false");
  if (typeof initialQuery === "string") {
    input.value = initialQuery;
  }
  if (typeof input.focus === "function") {
    input.focus();
  }
  if (typeof input.select === "function") {
    input.select();
  }
  startChatFindObserver();
  applyChatFindHighlights(input.value, {
    preserveIndex: false,
    skipScroll: Boolean(opts && opts.skipScroll),
  });
  return true;
}

export function closeChatFindBar(opts) {
  const { bar } = getChatFindElements();
  cancelPendingChatFindInput();
  cancelPendingChatFindScroll();
  stopChatFindObserver();
  chatFindState.isOpen = false;
  chatFindState.query = "";
  clearChatFindHighlights();
  if (bar) {
    bar.classList.add("hidden");
    bar.inert = true;
    bar.setAttribute("aria-hidden", "true");
  }
  const shouldRestore = !(opts && opts.restoreFocus === false);
  const returnTarget = chatFindState.returnFocusEl;
  chatFindState.returnFocusEl = null;
  if (shouldRestore) {
    if (returnTarget && returnTarget.isConnected && typeof returnTarget.focus === "function") {
      returnTarget.focus();
    } else {
      const composer = document.getElementById("chat-input");
      if (composer && typeof composer.focus === "function") {
        composer.focus();
      }
    }
  }
}

export function focusSidebarChatSearch() {
  if (typeof switchTab === "function" && typeof currentTab !== "undefined" && currentTab !== "chat") {
    switchTab("chat");
  }
  const sidebar = document.getElementById("chat-history-sidebar");
  if (sidebar && sidebar.classList.contains("collapsed")) {
    const setCollapsed =
      typeof _paletteHooks !== "undefined" && typeof _paletteHooks.setChatHistoryCollapsed === "function"
        ? _paletteHooks.setChatHistoryCollapsed
        : (typeof globalThis.setChatHistoryCollapsed === "function" ? globalThis.setChatHistoryCollapsed : null);
    if (setCollapsed) {
      setCollapsed(false);
    } else {
      sidebar.classList.remove("collapsed");
      sidebar.inert = false;
      sidebar.setAttribute("aria-hidden", "false");
    }
  }
  const searchInput = document.getElementById("chat-history-search");
  if (searchInput && typeof searchInput.focus === "function") {
    searchInput.focus();
    if (typeof searchInput.select === "function") {
      searchInput.select();
    }
    return true;
  }
  return false;
}

export function initChatFindBar() {
  if (chatFindState.initialized) return;
  const { input, prevBtn, nextBtn, closeBtn } = getChatFindElements();
  if (!input) return;
  chatFindState.initialized = true;
  input.addEventListener("input", () => {
    scheduleChatFindInput(input.value);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const backward = Boolean(e.shiftKey);
      if (!flushPendingChatFindInput({ backward })) {
        stepChatFindMatch(backward ? -1 : 1);
      }
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeChatFindBar({ restoreFocus: true });
    }
  });
  prevBtn?.addEventListener("click", () => {
    if (!flushPendingChatFindInput({ backward: true })) {
      stepChatFindMatch(-1);
    }
  });
  nextBtn?.addEventListener("click", () => {
    if (!flushPendingChatFindInput({ backward: false })) {
      stepChatFindMatch(1);
    }
  });
  closeBtn?.addEventListener("click", () => closeChatFindBar({ restoreFocus: true }));
}
// === IN-CHAT FIND BAR END ===

export function isElementVisibleOverlay(el) {
  if (!el) return false;
  if (el.classList.contains("hidden") || el.hasAttribute("hidden")) return false;
  if (el.style && el.style.display === "none") return false;
  return true;
}

export function hasOpenOverlayForEscape() {
  const openModals = Array.from(document.querySelectorAll(".modal-backdrop")).some(isElementVisibleOverlay);
  if (openModals) return true;
  const disclosureCtrl =
    typeof _paletteHooks !== "undefined" && typeof _paletteHooks.getDisclosureOverlayController === "function"
      ? _paletteHooks.getDisclosureOverlayController()
      : (globalThis.DisclosureOverlayController ?? null);
  if (disclosureCtrl && disclosureCtrl.hasOpenOverlay()) return true;
  if (isElementVisibleOverlay(slashCommandsPopup)) return true;
  if (isElementVisibleOverlay(mentionAgentsPopup)) return true;
  if (isElementVisibleOverlay(contextMentionsPopup)) return true;
  if (isElementVisibleOverlay(document.getElementById("custom-model-menu"))) return true;
  if (isElementVisibleOverlay(document.getElementById("engine-health-popover"))) return true;
  if (isElementVisibleOverlay(document.getElementById("desktop-context-menu"))) return true;
  if (isElementVisibleOverlay(document.getElementById("chat-find-bar"))) return true;
  if (isElementVisibleOverlay(document.getElementById("msg-selection-popover"))) return true;
  if (isElementVisibleOverlay(document.getElementById("clarification-dock"))) return true;
  const secDrawer = document.getElementById("security-verification-drawer");
  if (secDrawer && !secDrawer.classList.contains("collapsed")) return true;
  const brDrawer = document.getElementById("branches-drawer");
  if (brDrawer && !brDrawer.classList.contains("collapsed")) return true;
  const docDrawer = document.getElementById("documents-drawer");
  if (docDrawer && !docDrawer.classList.contains("collapsed")) return true;
  const promptsDrawer = document.getElementById("prompts-drawer");
  if (promptsDrawer && !promptsDrawer.classList.contains("collapsed")) return true;
  const previewDrawer = document.getElementById("artifact-preview-drawer");
  if (previewDrawer && !previewDrawer.classList.contains("collapsed")) return true;
  if (isElementVisibleOverlay(document.getElementById("vram-inspector-drawer"))) return true;
  if (isElementVisibleOverlay(document.getElementById("developer-log-drawer"))) return true;
  const mcpAppDrawer = document.getElementById("hugur-mcp-app-drawer");
  if (mcpAppDrawer && mcpAppDrawer.style && mcpAppDrawer.style.display && mcpAppDrawer.style.display !== "none") return true;
  if (window.innerWidth <= 900 && chatHistorySidebar && !chatHistorySidebar.classList.contains("collapsed")) return true;
  if (document.querySelector(".edit-msg-textarea")) return true;
  return false;
}

export function closeTopmostGenericModal() {
  const openModals = Array.from(document.querySelectorAll(".modal-backdrop")).filter(isElementVisibleOverlay);
  if (!openModals.length) return;
  const topModal = openModals[openModals.length - 1];
  const closeBtn = topModal.querySelector(".btn-close-modal, .btn-modal-close");
  if (closeBtn) {
    closeBtn.click();
  } else {
    topModal.classList.add("hidden");
    topModal.style.display = "none";
  }
}

export function buildCommandPaletteGroups(rawQuery) {
  const q = String(rawQuery || "").trim().toLowerCase();
  const matches = (...fields) => {
    if (!q) return true;
    return fields.some((f) => String(f || "").toLowerCase().includes(q));
  };

  const groups = [];

  // 1. ACTIONS
  const actionItems = [
    {
      id: "action:new-chat",
      label: "New Chat",
      shortcut: "Ctrl+N",
      keywords: "new conversation session start chat",
      run: async () => {
        switchTab("chat");
        if (typeof _paletteHooks.confirmLeaveTemporaryChatIfNeeded === "function" && !(await _paletteHooks.confirmLeaveTemporaryChatIfNeeded())) return;
        const activeId = _getActiveSessionId();
        const prevTemp = _getChatSessions().find((s) => s.id === activeId && s.ephemeral);
        if (prevTemp && typeof _paletteHooks.discardTemporarySession === "function") _paletteHooks.discardTemporarySession(prevTemp.id);
        if (typeof _paletteHooks.createNewChatSession === "function") _paletteHooks.createNewChatSession();
      },
    },
    {
      id: "action:new-temp-chat",
      label: "New Temporary Chat",
      shortcut: "Ctrl+Shift+'",
      keywords: "temporary temp incognito ephemeral private unsaved chat",
      run: async () => {
        switchTab("chat");
        if (typeof _paletteHooks.confirmLeaveTemporaryChatIfNeeded === "function" && !(await _paletteHooks.confirmLeaveTemporaryChatIfNeeded())) return;
        const activeId = _getActiveSessionId();
        const prevTemp = _getChatSessions().find((s) => s.id === activeId && s.ephemeral);
        if (prevTemp && typeof _paletteHooks.discardTemporarySession === "function") _paletteHooks.discardTemporarySession(prevTemp.id);
        if (typeof _paletteHooks.createNewTemporaryChatSession === "function") _paletteHooks.createNewTemporaryChatSession(true);
      },
    },
    {
      id: "action:archive-current-chat",
      label: "Archive Current Chat",
      keywords: "archive hide conversation current thread chat",
      run: async () => {
        switchTab("chat");
        const activeId = _getActiveSessionId();
        if (activeId && typeof _paletteHooks.archiveChatSession === "function") {
          await _paletteHooks.archiveChatSession(activeId);
        }
      },
    },
    {
      id: "action:archive-all-chats",
      label: "Archive All Chats",
      keywords: "archive all bulk hide declutter sidebar chats",
      run: async () => {
        switchTab("chat");
        if (typeof _paletteHooks.archiveAllChatSessions === "function") {
          await _paletteHooks.archiveAllChatSessions();
        }
      },
    },
    {
      id: "action:manage-archived-chats",
      label: "Manage Archived Chats",
      keywords: "archived chats modal restore unarchive search history",
      run: () => {
        if (typeof _paletteHooks.openArchivedChatsModal === "function") {
          _paletteHooks.openArchivedChatsModal();
        }
      },
    },
    {
      id: "action:shortcuts",
      label: "Keyboard Shortcuts",
      shortcut: "Ctrl+/",
      keywords: "help hotkeys keys bindings shortcuts",
      run: () => openShortcutsHelpModal(),
    },
    {
      id: "action:toggle-theme",
      label: "Toggle Dark / Light Theme",
      shortcut: "Ctrl+Shift+D",
      keywords: "theme dark light mode appearance color",
      run: () => {
        const curMode = typeof _paletteHooks.getCurrentColorMode === "function" ? _paletteHooks.getCurrentColorMode() : "dark";
        const next = (curMode === "light") ? "dark" : "light";
        if (typeof _paletteHooks.setColorMode === "function") _paletteHooks.setColorMode(next);
        showToast(`Switched to ${next.toUpperCase()} mode theme!`, "info", "Theme Changed");
      },
    },
    {
      id: "action:toggle-sidebar",
      label: "Toggle Sidebar Rail",
      shortcut: "Ctrl+B",
      keywords: "sidebar rail collapse expand navigation",
      run: () => toggleSidebarCollapse(),
    },
  ];
  const currentActiveSessionId = _getActiveSessionId();
  if (typeof _paletteHooks.isSessionGenerating === "function" && _paletteHooks.isSessionGenerating(currentActiveSessionId)) {
    actionItems.unshift({
      id: "action:stop-generation",
      label: "Stop Active Generation",
      shortcut: "Esc",
      keywords: "stop abort cancel generation streaming",
      run: () => {
        if (typeof _paletteHooks.stopCurrentChatGeneration === "function") {
          _paletteHooks.stopCurrentChatGeneration();
        }
      },
    });
  }
  const filteredActions = actionItems.filter((a) => matches(a.label, a.shortcut, a.keywords));
  if (filteredActions.length) {
    groups.push({ title: "Actions", items: filteredActions });
  }

  // 2. SAVED CHATS (single-pass match + snippet extraction with early limit stop)
  const sessionItems = [];
  const maxSessionItems = q ? 12 : 5;
  const allSessions = _getChatSessions();
  for (let i = 0; i < allSessions.length && sessionItems.length < maxSessionItems; i++) {
    const s = allSessions[i];
    if (!s || s.ephemeral || s.archived) continue;
    let bodySnippet = "";
    if (q) {
      const titleOrDraftMatches = matches(s.title || "New Conversation", getChatDraft(s.id));
      if (typeof _paletteHooks.matchChatSearchWithSnippet === "function") {
        const res = _paletteHooks.matchChatSearchWithSnippet(s, rawQuery, 84);
        if (!titleOrDraftMatches && !res.matched) continue;
        bodySnippet = res.snippet;
      } else {
        const bodyMatched = typeof _paletteHooks.matchesChatSearch === "function" ? _paletteHooks.matchesChatSearch(s, rawQuery) : false;
        if (!titleOrDraftMatches && !bodyMatched) continue;
        bodySnippet = typeof _paletteHooks.getChatSearchSnippet === "function" ? _paletteHooks.getChatSearchSnippet(s, rawQuery, 84) : "";
      }
    }
    const isCurrent = s.id === currentActiveSessionId;
    const meta = isCurrent ? "Active" : (hasChatDraft(s.id) ? "Draft saved" : "");
    sessionItems.push({
      id: `chat:${s.id}`,
      label: s.title || "New Conversation",
      sub: bodySnippet || undefined,
      meta,
      run: async () => {
        switchTab("chat");
        const switchChatSession = (...args) => _paletteHooks.switchChatSession?.(...args);
        await switchChatSession(s.id);
        if (q && bodySnippet && typeof openChatFindBar === "function") {
          openChatFindBar(String(rawQuery || "").trim());
        } else {
          chatInput?.focus();
        }
      },
    });
  }
  if (sessionItems.length) {
    groups.push({ title: "Saved Chats", items: sessionItems });
  }

  // 3. SWITCH MODEL
  const modelItems = [];
  if (headerModelSelect && headerModelSelect.options) {
    const activeModelVal = typeof _paletteHooks.getActiveModel === "function" ? _paletteHooks.getActiveModel() : "";
    const currentVal = headerModelSelect.value || activeModelVal || "auto";
    Array.from(headerModelSelect.options).forEach((opt) => {
      const val = opt.value || "";
      const label = (opt.textContent || val).trim();
      const parentLabel = opt.parentElement && opt.parentElement.tagName === "OPTGROUP" ? (opt.parentElement.label || "") : "";
      if (!matches(label, val, parentLabel)) return;
      const isCurrent = val === currentVal;
      let meta = isCurrent ? "Current" : "";
      if (!meta) {
        meta = parentLabel.toLowerCase().includes("strategy") ? "Strategy" : (parentLabel || "Model");
      }
      modelItems.push({
        id: `model:${val}`,
        label,
        meta,
        run: () => {
          if (headerModelSelect) {
            headerModelSelect.value = val;
            headerModelSelect.dispatchEvent(new Event("change"));
          }
        },
      });
    });
  }
  const visibleModels = modelItems.slice(0, q ? 12 : 4);
  if (visibleModels.length) {
    groups.push({ title: "Switch Model", items: visibleModels });
  }

  // 4. WORKSPACE TABS
  const tabDefs = [
    { tab: "chat", label: "Chat & Reasoning", meta: "Ctrl+1" },
    { tab: "cowork", label: "AI Team Cowork", meta: "Ctrl+2" },
    { tab: "projects", label: "Projects", meta: "Ctrl+3" },
    { tab: "skills", label: "Plugins & MCPs", meta: "Ctrl+4" },
    { tab: "models", label: "Model Manager", meta: "Ctrl+5" },
    { tab: "cloud", label: "Cloud & Images", meta: "Ctrl+6" },
    { tab: "developer", label: "Developer", meta: "Ctrl+7" },
    { tab: "settings", label: "Settings & System", meta: "Ctrl+8" },
  ];
  const filteredTabs = tabDefs
    .filter((t) => matches(t.label, t.tab, "tab navigate view"))
    .map((t) => ({
      id: `tab:${t.tab}`,
      label: t.label,
      meta: currentTab === t.tab ? "Active" : t.meta,
      run: () => switchTab(t.tab),
    }));
  if (filteredTabs.length) {
    groups.push({ title: "Navigation", items: filteredTabs });
  }

  // 5. SLASH COMMANDS
  const cmdItems = (SLASH_COMMANDS || [])
    .filter((c) => matches(c.cmd, c.desc, c.cat))
    .slice(0, q ? 16 : 6)
    .map((c) => ({
      id: `cmd:${c.cmd}`,
      label: c.cmd,
      sub: c.desc,
      meta: c.cat || "Command",
      run: () => {
        switchTab("chat");
        if (chatInput) {
          const zeroArgCmds = typeof _paletteHooks.getZeroArgSlashCommands === "function" ? _paletteHooks.getZeroArgSlashCommands() : null;
          const isZeroArg = Boolean(zeroArgCmds && typeof zeroArgCmds.has === "function" && zeroArgCmds.has(String(c.cmd || "").toLowerCase()));
          chatInput.value = isZeroArg ? c.cmd : (c.cmd + (c.cmd.includes(" ") ? "" : " "));
          resizeChatInput();
          setChatDraft(_getActiveSessionId(), chatInput.value);
          chatInput.focus();
          chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
        }
      },
    }));
  if (cmdItems.length) {
    groups.push({ title: "Commands", items: cmdItems });
  }

  return groups;
}

export function updateCommandPaletteSelection(nextIndex) {
  const listEl = document.getElementById("command-palette-list");
  const input = document.getElementById("command-palette-input");
  if (!listEl || !_paletteFlatItems.length) {
    input?.removeAttribute("aria-activedescendant");
    return;
  }
  _paletteActiveIndex = ((nextIndex % _paletteFlatItems.length) + _paletteFlatItems.length) % _paletteFlatItems.length;
  const buttons = listEl.querySelectorAll(".command-palette-item");
  let activeOptionId = "";
  buttons.forEach((btn, idx) => {
    const isAct = idx === _paletteActiveIndex;
    btn.classList.toggle("active", isAct);
    btn.setAttribute("aria-selected", isAct ? "true" : "false");
    if (isAct) {
      activeOptionId = btn.id || "";
      btn.scrollIntoView({ block: "nearest" });
    }
  });
  if (input) {
    if (activeOptionId) {
      input.setAttribute("aria-activedescendant", activeOptionId);
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }
}

export function executeCommandPaletteItem(item) {
  if (!item || typeof item.run !== "function") return;
  const closeResult = closeCommandPalette({ skipRestoreFocus: true });
  item.run();

  const modalCtrl = _getModalA11yController();
  const hasOpenModal = Boolean(modalCtrl && modalCtrl.hasOpenModal());
  const appContainer = document.querySelector(".app-container");
  const active = document.activeElement;
  const focusedInsideApp = Boolean(
    appContainer &&
    active &&
    active !== document.body &&
    appContainer.contains(active)
  );

  if (!hasOpenModal && !focusedInsideApp && closeResult && closeResult.previousFocus) {
    if (modalCtrl && typeof modalCtrl.restoreFocus === "function") {
      modalCtrl.restoreFocus(closeResult.previousFocus);
    } else if (typeof closeResult.previousFocus.focus === "function") {
      try { closeResult.previousFocus.focus(); } catch { /* ignore */ }
    }
  }
}

let commandPaletteDebounceTimer = null;

export function cancelPendingCommandPaletteRender() {
  if (commandPaletteDebounceTimer !== null) {
    clearTimeout(commandPaletteDebounceTimer);
    commandPaletteDebounceTimer = null;
  }
}

export function flushPendingCommandPaletteRender() {
  if (commandPaletteDebounceTimer !== null) {
    clearTimeout(commandPaletteDebounceTimer);
    commandPaletteDebounceTimer = null;
    const modal = document.getElementById("command-palette-modal");
    const input = document.getElementById("command-palette-input");
    if (modal && !modal.classList.contains("hidden")) {
      renderCommandPalette(input ? input.value : "");
    }
  }
}

let _isRenderingCommandPalette = false;

export function handleCommandPaletteSearchBackfillUpdate() {
  if (_isRenderingCommandPalette) return;
  const modal = document.getElementById("command-palette-modal");
  const input = document.getElementById("command-palette-input");
  if (modal && !modal.classList.contains("hidden")) {
    renderCommandPalette(input ? input.value : "");
  } else {
    const historyStore = _getChatHistoryStore();
    if (historyStore && typeof historyStore.unsubscribeSearchBackfill === "function") {
      historyStore.unsubscribeSearchBackfill(handleCommandPaletteSearchBackfillUpdate);
    }
  }
}

export function renderCommandPalette(rawQuery = "", opts = {}) {
  const listEl = document.getElementById("command-palette-list");
  const input = document.getElementById("command-palette-input");
  if (!listEl) return;

  _isRenderingCommandPalette = true;
  try {
    const historyStore = _getChatHistoryStore();
    const trimmedQuery = String(rawQuery || "").trim();
    if (
      trimmedQuery &&
      historyStore &&
      typeof historyStore.needsSearchBackfill === "function" &&
      historyStore.needsSearchBackfill(_getChatSessions())
    ) {
      historyStore.ensureSearchIndexBackfill(handleCommandPaletteSearchBackfillUpdate);
    }

    const backfillState =
      historyStore && typeof historyStore.getSearchBackfillState === "function"
        ? historyStore.getSearchBackfillState()
        : { status: "idle", total: 0, indexed: 0, error: null };

    let statusBannerHtml = "";
    if (trimmedQuery && backfillState.status === "running") {
      statusBannerHtml = `<div class="command-palette-status" role="status" aria-live="polite">Indexing saved chats...</div>`;
    } else if (trimmedQuery && backfillState.status === "error") {
      statusBannerHtml = `
      <div class="command-palette-error" role="alert">
        <span>Could not index all older chats for search.</span>
        <button type="button" class="command-palette-retry-btn" aria-label="Retry indexing saved chats">Retry</button>
      </div>
    `;
    }

    const groups = buildCommandPaletteGroups(rawQuery);
    _paletteFlatItems = [];
    _paletteActiveIndex = 0;

    if (!groups.length) {
      if (statusBannerHtml) {
        listEl.innerHTML = statusBannerHtml;
        const retryBtn = listEl.querySelector(".command-palette-retry-btn");
        retryBtn?.addEventListener("click", () => {
          historyStore?.ensureSearchIndexBackfill?.(handleCommandPaletteSearchBackfillUpdate, { forceRetry: true });
        });
        return;
      }
      listEl.innerHTML = `<div class="command-palette-empty">No matching actions, chats, models, or commands.</div>`;
      input?.removeAttribute("aria-activedescendant");
      if (opts.announce !== false && _paletteLastAnnouncedCount !== 0) {
        window.HugurA11y?.announceStatus("No matching commands found.");
      }
      _paletteLastAnnouncedCount = 0;
      return;
    }

    let html = statusBannerHtml;
    let flatIdx = 0;
    groups.forEach((group, groupIdx) => {
      const groupTitleId = `command-palette-group-title-${groupIdx}`;
      html += `<div class="command-palette-group" role="group" aria-labelledby="${groupTitleId}">`;
      html += `<div id="${groupTitleId}" class="command-palette-group-title">${escapeHtml(group.title)}</div>`;
      html += `<div class="command-palette-items">`;
      group.items.forEach((item) => {
        const idx = flatIdx++;
        _paletteFlatItems.push(item);
        const isAct = idx === 0;
        const optionId = `command-palette-option-${idx}`;
        const rightHtml = item.shortcut
          ? `<kbd class="command-palette-kbd">${escapeHtml(item.shortcut)}</kbd>`
          : (item.meta ? `<span class="command-palette-item-meta">${escapeHtml(item.meta)}</span>` : "");
        const subHtml = item.sub ? `<span class="command-palette-item-sub">${escapeHtml(item.sub)}</span>` : "";
        html += `
        <button type="button" id="${optionId}" class="command-palette-item ${isAct ? "active" : ""}" role="option" aria-selected="${isAct ? "true" : "false"}" tabindex="-1" data-palette-idx="${idx}">
          <span class="command-palette-item-main">
            <span class="command-palette-item-label">${escapeHtml(item.label)}</span>
            ${subHtml}
          </span>
          ${rightHtml}
        </button>
      `;
      });
      html += `</div></div>`;
    });

    listEl.innerHTML = html;
    const retryBtn = listEl.querySelector(".command-palette-retry-btn");
    retryBtn?.addEventListener("click", () => {
      historyStore?.ensureSearchIndexBackfill?.(handleCommandPaletteSearchBackfillUpdate, { forceRetry: true });
    });
    input?.setAttribute("aria-activedescendant", "command-palette-option-0");
    const count = _paletteFlatItems.length;
    if (opts.announce !== false && count !== _paletteLastAnnouncedCount) {
      const msg = count === 1 ? "1 matching command available." : `${count} matching commands available.`;
      window.HugurA11y?.announceStatus(msg);
    }
    _paletteLastAnnouncedCount = count;

    listEl.querySelectorAll(".command-palette-item").forEach((btn) => {
      const idx = parseInt(btn.getAttribute("data-palette-idx"), 10);
      btn.addEventListener("mouseenter", () => updateCommandPaletteSelection(idx));
      btn.addEventListener("click", () => executeCommandPaletteItem(_paletteFlatItems[idx]));
    });
  } finally {
    _isRenderingCommandPalette = false;
  }
}

export function openCommandPalette() {
  const modal = document.getElementById("command-palette-modal");
  const input = document.getElementById("command-palette-input");
  if (!modal) return;
  cancelPendingCommandPaletteRender();
  closeShortcutsHelpModal({ skipRestoreFocus: true });
  const activeId = _getActiveSessionId();
  if (activeId && chatInput) {
    setChatDraft(activeId, chatInput.value);
  }
  modal.classList.remove("hidden");
  _paletteLastAnnouncedCount = null;
  if (input) {
    input.value = "";
    input.setAttribute("aria-expanded", "true");
    renderCommandPalette("", { announce: false });
    input.focus();
  }
}

export function closeCommandPalette(options = {}) {
  cancelPendingCommandPaletteRender();
  const historyStore = _getChatHistoryStore();
  if (historyStore && typeof historyStore.unsubscribeSearchBackfill === "function") {
    historyStore.unsubscribeSearchBackfill(handleCommandPaletteSearchBackfillUpdate);
  }
  const modal = document.getElementById("command-palette-modal");
  const input = document.getElementById("command-palette-input");
  if (input) {
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  _paletteLastAnnouncedCount = null;
  if (!modal) return { closed: false, previousFocus: null };
  const opts = options && typeof options === "object" && !(options instanceof Event) ? options : {};
  const modalCtrl = _getModalA11yController();
  if (modalCtrl && typeof modalCtrl.closeModal === "function") {
    return modalCtrl.closeModal(modal, opts);
  }
  modal.classList.add("hidden");
  return { closed: true, previousFocus: null };
}

export function toggleCommandPalette() {
  const modal = document.getElementById("command-palette-modal");
  if (!modal) return;
  if (modal.classList.contains("hidden")) {
    openCommandPalette();
  } else {
    closeCommandPalette();
  }
}

export function renderShortcutsHelpModal() {
  const container = document.getElementById("shortcuts-help-list");
  if (!container) return;
  const byCategory = new Map();
  KEYBOARD_SHORTCUTS.forEach((item) => {
    const cat = item.category || "General";
    if (!byCategory.has(cat)) byCategory.set(cat, []);
    byCategory.get(cat).push(item);
  });

  let html = "";
  byCategory.forEach((items, category) => {
    html += `<div class="shortcuts-help-group">`;
    html += `<div class="shortcuts-help-group-title">${escapeHtml(category)}</div>`;
    html += `<div class="shortcuts-help-rows">`;
    items.forEach((item) => {
      html += `
        <div class="shortcuts-help-row">
          <span class="shortcuts-help-desc">${escapeHtml(item.desc)}</span>
          <span class="shortcuts-help-keys"><kbd class="command-palette-kbd">${escapeHtml(item.keys)}</kbd></span>
        </div>
      `;
    });
    html += `</div></div>`;
  });
  container.innerHTML = html;
}

export function openShortcutsHelpModal() {
  const modal = document.getElementById("shortcuts-help-modal");
  if (!modal) return;
  closeCommandPalette({ skipRestoreFocus: true });
  renderShortcutsHelpModal();
  modal.classList.remove("hidden");
}

export function closeShortcutsHelpModal(options = {}) {
  const modal = document.getElementById("shortcuts-help-modal");
  if (!modal) return { closed: false, previousFocus: null };
  const opts = options && typeof options === "object" && !(options instanceof Event) ? options : {};
  const modalCtrl = _getModalA11yController();
  if (modalCtrl && typeof modalCtrl.closeModal === "function") {
    return modalCtrl.closeModal(modal, opts);
  }
  modal.classList.add("hidden");
  return { closed: true, previousFocus: null };
}

export function toggleShortcutsHelpModal() {
  const modal = document.getElementById("shortcuts-help-modal");
  if (!modal) return;
  if (modal.classList.contains("hidden")) {
    openShortcutsHelpModal();
  } else {
    closeShortcutsHelpModal();
  }
}

export function shouldBlockGlobalShortcutForModal(e) {
  const modalController = _getModalA11yController();
  const topModal = modalController
    ? modalController.getTopModal()
    : Array.from(document.querySelectorAll('.modal-backdrop, [role="dialog"][aria-modal="true"], #chat-interactive-dock'))
        .filter(isElementVisibleOverlay)
        .pop() || null;
  if (!topModal) return false;

  const modKey = Boolean(e && (e.ctrlKey || e.metaKey));
  const key = String((e && e.key) || "");

  // Allow Ctrl+K / Cmd+K to close Command Palette when it is topmost
  if (
    topModal.id === "command-palette-modal" &&
    modKey &&
    !e.shiftKey &&
    !e.altKey &&
    (key === "k" || key === "K")
  ) {
    return false;
  }

  // Allow Ctrl+/ / Cmd+/ to close Keyboard Shortcuts Help modal when it is topmost
  if (
    topModal.id === "shortcuts-help-modal" &&
    modKey &&
    !e.shiftKey &&
    !e.altKey &&
    (key === "/" || (e && e.code === "Slash"))
  ) {
    return false;
  }

  return true;
}

export function setupCommandPaletteAndShortcuts() {
  const paletteModal = document.getElementById("command-palette-modal");
  const paletteInput = document.getElementById("command-palette-input");
  const btnPaletteShortcuts = document.getElementById("btn-palette-open-shortcuts");

  const shortcutsModal = document.getElementById("shortcuts-help-modal");
  const btnCloseShortcuts = document.getElementById("btn-close-shortcuts-modal");
  const btnDoneShortcuts = document.getElementById("btn-done-shortcuts-modal");

  paletteModal?.addEventListener("click", (e) => {
    if (e.target === paletteModal) closeCommandPalette();
  });

  paletteInput?.addEventListener("input", () => {
    cancelPendingCommandPaletteRender();
    const pendingQuery = paletteInput.value;
    commandPaletteDebounceTimer = setTimeout(() => {
      commandPaletteDebounceTimer = null;
      const modal = document.getElementById("command-palette-modal");
      if (modal && !modal.classList.contains("hidden")) {
        renderCommandPalette(paletteInput.value ?? pendingQuery);
      }
    }, typeof _paletteHooks.getChatSearchDebounceMs === "function" ? _paletteHooks.getChatSearchDebounceMs() : 90);
  });

  paletteInput?.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      flushPendingCommandPaletteRender();
      updateCommandPaletteSelection(_paletteActiveIndex + 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      flushPendingCommandPaletteRender();
      updateCommandPaletteSelection(_paletteActiveIndex - 1);
    } else if (e.key === "Home") {
      flushPendingCommandPaletteRender();
      if (_paletteFlatItems.length > 0) {
        e.preventDefault();
        updateCommandPaletteSelection(0);
      }
    } else if (e.key === "End") {
      flushPendingCommandPaletteRender();
      if (_paletteFlatItems.length > 0) {
        e.preventDefault();
        updateCommandPaletteSelection(_paletteFlatItems.length - 1);
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      flushPendingCommandPaletteRender();
      if (_paletteFlatItems[_paletteActiveIndex]) {
        executeCommandPaletteItem(_paletteFlatItems[_paletteActiveIndex]);
      }
    }
  });

  btnPaletteShortcuts?.addEventListener("click", () => {
    openShortcutsHelpModal();
  });

  shortcutsModal?.addEventListener("click", (e) => {
    if (e.target === shortcutsModal) closeShortcutsHelpModal();
  });
  btnCloseShortcuts?.addEventListener("click", closeShortcutsHelpModal);
  btnDoneShortcuts?.addEventListener("click", closeShortcutsHelpModal);

  if (setupCommandPaletteAndShortcuts._globalShortcutsBound) return;
  setupCommandPaletteAndShortcuts._globalShortcutsBound = true;

  // Capture-phase Escape tracker: ensures open modals/popups take precedence over generation abort
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const modal = document.getElementById("command-palette-modal");
    if (modal && !modal.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
      closeCommandPalette();
      return;
    }
    const helpModal = document.getElementById("shortcuts-help-modal");
    if (helpModal && !helpModal.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
      closeShortcutsHelpModal();
      return;
    }
    const chatFindBar = document.getElementById("chat-find-bar");
    const hasModalBackdrop = Array.from(document.querySelectorAll(".modal-backdrop")).some(isElementVisibleOverlay);
    if (!hasModalBackdrop && isElementVisibleOverlay(chatFindBar)) {
      e.preventDefault();
      e.stopPropagation();
      if (typeof closeChatFindBar === "function") {
        closeChatFindBar({ restoreFocus: true });
      }
      return;
    }
    if (hasOpenOverlayForEscape()) {
      e.__hugurEscapeHandledOverlay = true;
    }
  }, true);

  // Desktop Global Shortcuts & Browser Interceptions
  window.addEventListener("keydown", (e) => {
    if (shouldBlockGlobalShortcutForModal(e)) return;
    const modKey = e.ctrlKey || e.metaKey;
    const target = e.target;
    const isEditableTarget = Boolean(
      target &&
        (target.isContentEditable ||
          target.closest?.("input, textarea, select, [contenteditable='true']"))
    );

    // 1. Toggle Light / Dark Mode: Ctrl + Shift + D (Ctrl + Shift + L is dedicated to Developer Logs)
    if (modKey && e.shiftKey && !e.altKey && (e.key === "D" || e.key === "d")) {
      e.preventDefault();
      const next = (currentColorMode === "light") ? "dark" : "light";
      setColorMode(next);
      showToast(`Switched to ${next.toUpperCase()} mode theme!`, "info", "Theme Changed");
      return;
    }

    // 1b. Toggle Sidebar Rail: Ctrl + B
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "b" || e.key === "B")) {
      e.preventDefault();
      toggleSidebarCollapse();
      return;
    }

    // 2. Toggle Command Palette: Ctrl + K / Cmd + K
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "k" || e.key === "K")) {
      e.preventDefault();
      toggleCommandPalette();
      return;
    }

    // 2a. In-Chat Find Bar: Ctrl + F / Cmd + F (only on Chat tab; let Projects editor handle its own find)
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "f" || e.key === "F")) {
      if (currentTab === "chat" && typeof openChatFindBar === "function") {
        e.preventDefault();
        openChatFindBar();
        return;
      }
    }

    // 2a-ii. Sidebar Saved Chats Search: Ctrl + Shift + F / Cmd + Shift + F
    if (modKey && e.shiftKey && !e.altKey && (e.key === "f" || e.key === "F")) {
      if (typeof focusSidebarChatSearch === "function") {
        e.preventDefault();
        focusSidebarChatSearch();
        return;
      }
    }

    // 2b. New Chat Session: Ctrl + N / Cmd + N
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "n" || e.key === "N")) {
      e.preventDefault();
      closeCommandPalette();
      closeShortcutsHelpModal();
      switchTab("chat");
      (async () => {
        if (typeof _paletteHooks.confirmLeaveTemporaryChatIfNeeded === "function" && !(await _paletteHooks.confirmLeaveTemporaryChatIfNeeded())) return;
        const activeId = _getActiveSessionId();
        const prevTemp = _getChatSessions().find((s) => s.id === activeId && s.ephemeral);
        if (prevTemp && typeof _paletteHooks.discardTemporarySession === "function") _paletteHooks.discardTemporarySession(prevTemp.id);
        _paletteHooks.createNewChatSession?.();
      })();
      return;
    }

    // Temporary Chat: Ctrl + Shift + Quote
    if (modKey && e.shiftKey && !e.altKey && (e.key === "'" || e.key === '"' || e.code === "Quote")) {
      e.preventDefault();
      closeCommandPalette();
      closeShortcutsHelpModal();
      switchTab("chat");
      _paletteHooks.toggleTemporaryChatMode?.();
      return;
    }

    // New Chat Folder: Ctrl + Shift + N
    if (modKey && e.shiftKey && !e.altKey && (e.key === "n" || e.key === "N")) {
      e.preventDefault();
      closeCommandPalette();
      closeShortcutsHelpModal();
      switchTab("chat");
      _paletteHooks.createChatFolder?.({ startRename: true });
      return;
    }

    // Keyboard Shortcuts Help: Ctrl + / or Cmd + /
    if (modKey && !e.shiftKey && !e.altKey && (e.key === "/" || e.code === "Slash")) {
      e.preventDefault();
      toggleShortcutsHelpModal();
      return;
    }

    // 2d. Escape: Close remaining open modal/popup first, else stop active chat generation
    if (e.key === "Escape") {
      if (e.__hugurEscapeHandledOverlay) {
        if (!e.defaultPrevented) {
          closeTopmostGenericModal();
        }
        return;
      }
      if (!e.defaultPrevented && typeof _paletteHooks.isSessionGenerating === "function" && _paletteHooks.isSessionGenerating(_getActiveSessionId())) {
        e.preventDefault();
        _paletteHooks.stopCurrentChatGeneration?.();
      }
      return;
    }

    // 3. Tab switching shortcuts: Ctrl/Cmd + 1..8 (when not inside an editable target)
    if (modKey && !e.shiftKey && !e.altKey && e.key >= "1" && e.key <= "8") {
      if (!isEditableTarget) {
        e.preventDefault();
        const tabs = ["chat", "cowork", "projects", "skills", "models", "cloud", "developer", "settings"];
        const idx = parseInt(e.key, 10) - 1;
        if (tabs[idx]) {
          switchTab(tabs[idx]);
        }
        return;
      }
    }

    // 4. Block Developer Tools and Save-As Browser Key Shortcuts
    if (
      e.key === "F12" ||
      (e.ctrlKey && e.shiftKey && ["I", "i", "J", "j", "C", "c"].includes(e.key)) ||
      (e.ctrlKey && ["u", "U", "s", "S", "p", "P"].includes(e.key))
    ) {
      // Allow Ctrl+S specifically inside code editor to save file
      if ((e.key === "s" || e.key === "S") && currentTab === "projects") {
        e.preventDefault();
        if (!btnSaveFile?.disabled) {
          _paletteHooks.saveCurrentProjectFile?.();
        }
        return;
      }
      e.preventDefault();
    }
  });
}

// 12. Native Desktop Context Menu & Message Selection Popover (Core Chat & Shell Surface)

export function formatSelectionAsBlockquote(rawText) {
  const normalized = String(rawText || "").replace(/\r\n?/g, "\n").trim();
  if (!normalized) return "";
  return normalized
    .split("\n")
    .map((line) => (line.trim() ? `> ${line}` : ">"))
    .join("\n");
}

export function insertQuoteIntoChatInput(selectedText, mode = "ask") {
  const quoteBlock = formatSelectionAsBlockquote(selectedText);
  if (!quoteBlock) return false;
  if (typeof switchTab === "function") {
    switchTab("chat");
  }
  const inputEl = chatInput || document.getElementById("chat-input");
  if (!inputEl) return false;

  const existingDraft = String(inputEl.value || "");
  const trimmedDraft = existingDraft.trim();
  let nextValue;
  if (mode === "explain") {
    nextValue = trimmedDraft
      ? `${quoteBlock}\n\nExplain this:\n${existingDraft}`
      : `${quoteBlock}\n\nExplain this in detail.`;
  } else {
    nextValue = trimmedDraft
      ? `${quoteBlock}\n\n${existingDraft}`
      : `${quoteBlock}\n\n`;
  }

  inputEl.value = nextValue;
  inputEl.dispatchEvent(new Event("input", { bubbles: true }));
  inputEl.focus();
  if (typeof inputEl.setSelectionRange === "function") {
    const endPos = inputEl.value.length;
    inputEl.setSelectionRange(endPos, endPos);
  }
  return true;
}

export function setupMessageSelectionPopover() {
  const popover = document.getElementById("msg-selection-popover");
  const btnAsk = document.getElementById("btn-sel-popover-ask");
  const btnExplain = document.getElementById("btn-sel-popover-explain");
  if (!popover || popover._hugurSelectionPopoverWired) return;
  popover._hugurSelectionPopoverWired = true;

  let currentSelectionText = "";

  function hidePopover() {
    if (!popover.classList.contains("hidden")) {
      popover.classList.add("hidden");
    }
    currentSelectionText = "";
  }

  function isEditableOrExcludedNode(node) {
    const el = node && node.nodeType === 1 ? node : node?.parentElement;
    if (!el || typeof el.closest !== "function") return true;
    if (
      el.closest(
        "input, textarea, [contenteditable='true'], .msg-header, .msg-footer-actions, .code-copy-btn, .btn-copy-code, .compare-col-header, .compare-col-actions, .compare-toolbar, .compare-footer-bar, .compare-council-header, summary, button, #msg-selection-popover"
      )
    ) {
      return true;
    }
    return false;
  }

  function updatePopoverFromSelection() {
    const sel = window.getSelection ? window.getSelection() : null;
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
      hidePopover();
      return;
    }
    const text = sel.toString().trim();
    if (!text) {
      hidePopover();
      return;
    }
    const range = sel.getRangeAt(0);
    const commonEl = range.commonAncestorContainer.nodeType === 1
      ? range.commonAncestorContainer
      : range.commonAncestorContainer.parentElement;
    if (!commonEl || typeof commonEl.closest !== "function") {
      hidePopover();
      return;
    }
    const surface = commonEl.closest(CHAT_CONTENT_SURFACE_SELECTOR);
    const startEl = range.startContainer.nodeType === 1
      ? range.startContainer
      : range.startContainer.parentElement;
    const endEl = range.endContainer.nodeType === 1
      ? range.endContainer
      : range.endContainer.parentElement;
    const startCol = startEl && typeof startEl.closest === "function"
      ? startEl.closest(".compare-column")
      : null;
    const endCol = endEl && typeof endEl.closest === "function"
      ? endEl.closest(".compare-column")
      : null;
    if (
      !surface ||
      !surface.closest(".message") ||
      startCol !== endCol ||
      isEditableOrExcludedNode(range.startContainer) ||
      isEditableOrExcludedNode(range.endContainer)
    ) {
      hidePopover();
      return;
    }

    const rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      hidePopover();
      return;
    }

    currentSelectionText = text;
    popover.classList.remove("hidden");

    const popW = popover.offsetWidth || 152;
    const popH = popover.offsetHeight || 36;
    const margin = 8;
    const viewportW = window.innerWidth || 1280;
    const viewportH = window.innerHeight || 720;

    let left = rect.left + (rect.width / 2) - (popW / 2);
    let top = rect.top - popH - 8;
    if (top < margin) {
      top = rect.bottom + 8;
    }
    left = Math.max(margin, Math.min(left, viewportW - popW - margin));
    top = Math.max(margin, Math.min(top, viewportH - popH - margin));

    popover.style.left = `${Math.round(left)}px`;
    popover.style.top = `${Math.round(top)}px`;
  }

  document.addEventListener("mouseup", (e) => {
    if (popover.contains(e.target)) return;
    setTimeout(updatePopoverFromSelection, 0);
  });

  document.addEventListener("keyup", (e) => {
    if (e.key === "Escape") {
      hidePopover();
      return;
    }
    if (popover.contains(e.target)) return;
    updatePopoverFromSelection();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !popover.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
      hidePopover();
    }
  });

  document.addEventListener("mousedown", (e) => {
    if (!popover.contains(e.target)) {
      hidePopover();
    }
  });

  const msgContainer = messagesList || document.getElementById("messages-list");
  if (msgContainer) {
    msgContainer.addEventListener("scroll", hidePopover, { passive: true });
  }
  window.addEventListener("scroll", hidePopover, { passive: true });
  window.addEventListener("resize", hidePopover);
  window.addEventListener("blur", hidePopover);

  btnAsk?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const quoted = currentSelectionText || (window.getSelection ? window.getSelection().toString().trim() : "");
    hidePopover();
    window.getSelection?.()?.removeAllRanges();
    insertQuoteIntoChatInput(quoted, "ask");
  });

  btnExplain?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const quoted = currentSelectionText || (window.getSelection ? window.getSelection().toString().trim() : "");
    hidePopover();
    window.getSelection?.()?.removeAllRanges();
    insertQuoteIntoChatInput(quoted, "explain");
  });
}

export function setupDesktopContextMenu() {
  if (setupDesktopContextMenu._wired) return;
  setupDesktopContextMenu._wired = true;

  const ctxMenu = document.getElementById("desktop-context-menu");
  const ctxCopy = document.getElementById("ctx-copy");
  const ctxCut = document.getElementById("ctx-cut");
  const ctxPaste = document.getElementById("ctx-paste");
  const ctxQuoteChat = document.getElementById("ctx-quote-chat");
  const ctxExplainSelection = document.getElementById("ctx-explain-selection");
  const ctxWebSearch = document.getElementById("ctx-web-search");
  const ctxSearchDivider = document.getElementById("ctx-search-divider");
  const ctxSelectAll = document.getElementById("ctx-select-all");

  let activeTarget = null;
  let activeSelectedText = "";

  function getMenuItems() {
    return ctxMenu ? Array.from(ctxMenu.querySelectorAll(".ctx-item")) : [];
  }

  function getFocusableItems() {
    return getMenuItems().filter((btn) => btn.style.display !== "none" && !btn.disabled);
  }

  function setRovingFocus(targetBtn) {
    getMenuItems().forEach((btn) => {
      btn.setAttribute("tabindex", btn === targetBtn ? "0" : "-1");
    });
    if (targetBtn) targetBtn.focus();
  }

  function hideContextMenu(options = {}) {
    if (!ctxMenu || ctxMenu.classList.contains("hidden")) return;
    const { restoreFocus = false } = options || {};
    ctxMenu.classList.add("hidden");
    getMenuItems().forEach((btn) => btn.setAttribute("tabindex", "-1"));
    if (restoreFocus && activeTarget && activeTarget.isConnected && typeof activeTarget.focus === "function") {
      activeTarget.focus();
    }
  }

  // Intercept Right-Click Globally to Eliminate Browser Devtools/Save-As Menu
  window.addEventListener("contextmenu", (e) => {
    e.preventDefault(); // Eliminates default browser context menu (Inspect, Save as, etc.)

    activeTarget = e.target;
    activeSelectedText = window.getSelection() ? window.getSelection().toString().trim() : "";

    const isEditable = activeTarget && (
      activeTarget.tagName === "INPUT" ||
      activeTarget.tagName === "TEXTAREA" ||
      activeTarget.isContentEditable
    );

    // If neither editable nor has selected text, keep clean desktop window feel (no popup)
    if (!isEditable && !activeSelectedText) {
      hideContextMenu({ restoreFocus: false });
      return;
    }

    if (!ctxMenu) return;

    // Toggle menu actions
    if (ctxCut) ctxCut.style.display = isEditable ? "flex" : "none";
    if (ctxPaste) ctxPaste.style.display = isEditable ? "flex" : "none";
    if (ctxCopy) ctxCopy.disabled = !activeSelectedText && !isEditable;

    if (activeSelectedText) {
      if (ctxQuoteChat) ctxQuoteChat.style.display = "flex";
      if (ctxExplainSelection) ctxExplainSelection.style.display = "flex";
      if (ctxWebSearch) {
        ctxWebSearch.style.display = "flex";
        const shortQ = activeSelectedText.length > 20 ? activeSelectedText.slice(0, 18) + "..." : activeSelectedText;
        const textSpan = document.getElementById("ctx-web-search-text");
        if (textSpan) textSpan.textContent = `Search Web for "${shortQ}"`;
      }
      if (ctxSearchDivider) ctxSearchDivider.style.display = "block";
    } else {
      if (ctxQuoteChat) ctxQuoteChat.style.display = "none";
      if (ctxExplainSelection) ctxExplainSelection.style.display = "none";
      if (ctxWebSearch) ctxWebSearch.style.display = "none";
      if (ctxSearchDivider) ctxSearchDivider.style.display = "none";
    }

    // Position context menu
    ctxMenu.classList.remove("hidden");
    const menuWidth = ctxMenu.offsetWidth || 200;
    const menuHeight = ctxMenu.offsetHeight || 160;
    let posX = e.clientX;
    let posY = e.clientY;

    // Keyboard-triggered contextmenu (Shift+F10 / ContextMenu key) reports (0, 0)
    if (posX === 0 && posY === 0 && activeTarget && typeof activeTarget.getBoundingClientRect === "function") {
      const rect = activeTarget.getBoundingClientRect();
      posX = rect.left + Math.min(24, rect.width / 2);
      posY = rect.bottom + 4;
    }

    if (posX + menuWidth > window.innerWidth) posX = window.innerWidth - menuWidth - 8;
    if (posY + menuHeight > window.innerHeight) posY = window.innerHeight - menuHeight - 8;

    ctxMenu.style.left = `${Math.max(8, posX)}px`;
    ctxMenu.style.top = `${Math.max(8, posY)}px`;

    // Move roving focus to the first visible enabled item
    const focusable = getFocusableItems();
    if (focusable.length > 0) {
      setRovingFocus(focusable[0]);
    }
  });

  // Keyboard navigation within context menu (WAI-ARIA APG Menu pattern)
  ctxMenu?.addEventListener("keydown", (e) => {
    if (ctxMenu.classList.contains("hidden")) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      hideContextMenu({ restoreFocus: true });
      return;
    }

    if (e.key === "Tab") {
      e.preventDefault();
      hideContextMenu({ restoreFocus: true });
      return;
    }

    const focusable = getFocusableItems();
    if (focusable.length === 0) return;

    const currentIndex = focusable.indexOf(document.activeElement);

    if (e.key === "ArrowDown") {
      e.preventDefault();
      const nextIndex = currentIndex === -1 ? 0 : (currentIndex + 1) % focusable.length;
      setRovingFocus(focusable[nextIndex]);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const prevIndex = currentIndex === -1 ? focusable.length - 1 : (currentIndex - 1 + focusable.length) % focusable.length;
      setRovingFocus(focusable[prevIndex]);
    } else if (e.key === "Home") {
      e.preventDefault();
      setRovingFocus(focusable[0]);
    } else if (e.key === "End") {
      e.preventDefault();
      setRovingFocus(focusable[focusable.length - 1]);
    }
  });

  // Hide context menu on click, blur, or resize
  window.addEventListener("click", () => hideContextMenu({ restoreFocus: false }));
  window.addEventListener("blur", () => hideContextMenu({ restoreFocus: false }));
  window.addEventListener("resize", () => hideContextMenu({ restoreFocus: false }));

  // Context Actions
  ctxCopy?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeSelectedText) {
      _paletteHooks.copyToClipboard?.(activeSelectedText);
    } else if (activeTarget && typeof activeTarget.value === "string") {
      _paletteHooks.copyToClipboard?.(activeTarget.value);
    }
  });

  ctxCut?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.value === "string") {
      const start = activeTarget.selectionStart || 0;
      const end = activeTarget.selectionEnd || activeTarget.value.length;
      const sel = activeTarget.value.substring(start, end);
      if (sel) {
        _paletteHooks.copyToClipboard?.(sel);
        activeTarget.setRangeText("", start, end, "end");
        activeTarget.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
  });

  ctxPaste?.addEventListener("click", async () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.value === "string") {
      try {
        const text = await navigator.clipboard?.readText();
        if (text) {
          const start = activeTarget.selectionStart || activeTarget.value.length;
          const end = activeTarget.selectionEnd || start;
          activeTarget.setRangeText(text, start, end, "end");
          activeTarget.dispatchEvent(new Event("input", { bubbles: true }));
        }
      } catch {
        showToast("Please press Ctrl+V to paste into field", "info");
      }
    }
  });

  ctxQuoteChat?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      insertQuoteIntoChatInput(activeSelectedText, "ask");
    }
  });

  ctxExplainSelection?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      insertQuoteIntoChatInput(activeSelectedText, "explain");
    }
  });

  ctxWebSearch?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      switchTab("chat");
      if (chatInput) {
        chatInput.value = `/web ${activeSelectedText}`;
        chatInput.focus();
      }
    }
  });

  ctxSelectAll?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.select === "function") {
      activeTarget.focus();
      activeTarget.select();
    } else {
      window.getSelection()?.selectAllChildren(document.body);
    }
  });
}

