// HUGUR Studio ES Module: chat/tag_search.js
import { escapeHtml } from "../state/store.js";
import {
  CHAT_TAGS_MAX_PER_SESSION,
  CHAT_TAG_MAX_LEN,
  CHAT_TAG_UNTAGGED_FILTER,
  activeChatTagFilters,
  btnChatHeaderTags,
  chatHeaderTagsLabel,
  chatTagFilterBar,
} from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
const _chatTagSearchHooks = {};
export function registerTagSearchHooks(hooks = {}) {
  Object.assign(_chatTagSearchHooks, hooks);
}
export function assertTagSearchHooksRegistered() {
  const missing = ["closeAllChatExportMenus", "getSessionSearchCache", "get_activeSessionId", "get_chatSessions", "renderChatHistorySidebar", "saveChatSessions"].filter((k) => typeof _chatTagSearchHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/tag_search] Missing required hooks: ${missing.join(", ")}`);
  }
}


export let activeTagPopover = null;
export let activeTagPopoverAnchor = null;
export let activeTagPopoverRow = null;
export let activeTagPopoverSessionId = null;

export function getSessionSortTimestamp(session) {
  const raw = (session && (session.updatedAt || session.createdAt)) || "";
  const ms = Date.parse(raw);
  return Number.isFinite(ms) ? ms : 0;
}

export function sortSessionsByUpdatedDesc(a, b) {
  return getSessionSortTimestamp(b) - getSessionSortTimestamp(a);
}

export function extractSnippetFromNormalizedText(sourceText, sourceLower, q, maxLen = 76) {
  if (!sourceText || !sourceLower || !q) return "";
  const idx = sourceLower.indexOf(q);
  if (idx === -1) return "";
  const limit = Number.isFinite(maxLen) && maxLen >= 16 ? Math.floor(maxLen) : 76;

  const contextBefore = Math.max(12, Math.floor((limit - q.length) / 3));
  let start = Math.max(0, idx - contextBefore);
  let end = Math.min(sourceText.length, start + limit);
  if (end - start < limit && start > 0) {
    start = Math.max(0, end - limit);
  }
  if (start > 0) {
    const nextSpace = sourceText.indexOf(" ", start);
    if (nextSpace !== -1 && nextSpace < idx && nextSpace - start <= 10) {
      start = nextSpace + 1;
    }
  }

  let excerpt = sourceText.slice(start, end).trim();
  if (start > 0) excerpt = `...${excerpt}`;
  if (end < sourceText.length) excerpt = `${excerpt}...`;
  return excerpt;
}

export function matchChatSearchWithSnippet(session, query, maxLen = 76, selectedTagFilters = null) {
  if (!session || typeof session !== "object") return { matched: false, snippet: "" };
  const parsed = typeof parseChatSearchQuery === "function"
    ? parseChatSearchQuery(query)
    : { tagTokens: [], untaggedOnly: false, textQuery: String(query || "").trim() };
  const hasTagFilters =
    (selectedTagFilters instanceof Set && selectedTagFilters.size > 0) ||
    (typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set && activeChatTagFilters.size > 0);
  if (hasTagFilters || parsed.untaggedOnly || parsed.tagTokens.length > 0) {
    if (!matchesChatSearch(session, query, selectedTagFilters)) {
      return { matched: false, snippet: "" };
    }
    const qText = parsed.textQuery.toLowerCase();
    if (!qText) return { matched: true, snippet: "" };
    const cache = typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache) === "function" ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache)(session) : null;
    const snippet = cache && cache.bodyLower
      ? extractSnippetFromNormalizedText(cache.bodyText, cache.bodyLower, qText, maxLen)
      : (typeof getChatSearchSnippet === "function" ? getChatSearchSnippet(session, parsed.textQuery, maxLen) : "");
    return { matched: true, snippet };
  }
  const q = parsed.textQuery.toLowerCase();
  if (!q) return { matched: true, snippet: "" };
  const cache = typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache) === "function" ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache)(session) : null;
  if (cache) {
    const titleMatch = Boolean(cache.titleLower && cache.titleLower.includes(q));
    const snippet = cache.bodyLower
      ? extractSnippetFromNormalizedText(cache.bodyText, cache.bodyLower, q, maxLen)
      : "";
    return {
      matched: titleMatch || snippet.length > 0,
      snippet,
    };
  }
  return {
    matched: matchesChatSearch(session, query, selectedTagFilters),
    snippet: typeof getChatSearchSnippet === "function" ? getChatSearchSnippet(session, parsed.textQuery, maxLen) : "",
  };
}

export function normalizeChatTag(raw) {
  if (typeof raw !== "string") return "";
  const maxLen = typeof CHAT_TAG_MAX_LEN === "number" ? CHAT_TAG_MAX_LEN : 32;
  let slug = raw
    .trim()
    .toLowerCase()
    .replace(/\s+/g, "-")
    .replace(/[^a-z0-9._-]/g, "")
    .replace(/-{2,}/g, "-")
    .replace(/^-+|-+$/g, "");
  if (slug.length > maxLen) {
    slug = slug.slice(0, maxLen).replace(/-+$/g, "");
  }
  return slug;
}

export function normalizeChatTags(rawTags) {
  if (!Array.isArray(rawTags)) return [];
  const maxTags = typeof CHAT_TAGS_MAX_PER_SESSION === "number" ? CHAT_TAGS_MAX_PER_SESSION : 20;
  const out = [];
  const seen = new Set();
  for (let i = 0; i < rawTags.length; i++) {
    const slug = normalizeChatTag(rawTags[i]);
    if (!slug || seen.has(slug)) continue;
    seen.add(slug);
    out.push(slug);
    if (out.length >= maxTags) break;
  }
  return out;
}

export function extractImportTags(entry, nestedChat) {
  const combined = [];
  if (entry && typeof entry === "object") {
    if (entry.meta && typeof entry.meta === "object" && Array.isArray(entry.meta.tags)) {
      combined.push(...entry.meta.tags);
    }
    if (Array.isArray(entry.tags)) {
      combined.push(...entry.tags);
    }
  }
  if (nestedChat && typeof nestedChat === "object" && nestedChat !== entry) {
    if (nestedChat.meta && typeof nestedChat.meta === "object" && Array.isArray(nestedChat.meta.tags)) {
      combined.push(...nestedChat.meta.tags);
    }
    if (Array.isArray(nestedChat.tags)) {
      combined.push(...nestedChat.tags);
    }
  }
  return normalizeChatTags(combined);
}

export function parseChatSearchQuery(query) {
  const raw = String(query || "").trim();
  if (!raw) {
    return { tagTokens: [], untaggedOnly: false, textQuery: "" };
  }
  const tokens = raw.split(/\s+/);
  const tagTokens = [];
  const textParts = [];
  let untaggedOnly = false;
  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    if (/^tag:/i.test(tok)) {
      const value = tok.slice(4);
      if (value.trim().toLowerCase() === "untagged") {
        untaggedOnly = true;
      } else {
        const slug = normalizeChatTag(value);
        if (slug && !tagTokens.includes(slug)) {
          tagTokens.push(slug);
        }
      }
    } else if (tok) {
      textParts.push(tok);
    }
  }
  return {
    tagTokens,
    untaggedOnly,
    textQuery: textParts.join(" ").trim(),
  };
}

let _cachedSavedChatTags = null;
let _cachedSavedChatTagsSessionsRef = null;
let _cachedSavedChatTagsSessionsLen = -1;
let _lastTagFilterBarEl = null;
let _lastTagFilterStructSig = null;
let _lastTagFilterFullSig = null;

export function invalidateSavedChatTagsCache() {
  _cachedSavedChatTags = null;
  _cachedSavedChatTagsSessionsRef = null;
  _cachedSavedChatTagsSessionsLen = -1;
}

export function getAllSavedChatTags() {
  const sessionsList = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions) : [];
  if (
    _cachedSavedChatTags !== null &&
    _cachedSavedChatTagsSessionsRef === sessionsList &&
    _cachedSavedChatTagsSessionsLen === sessionsList.length
  ) {
    return _cachedSavedChatTags.slice();
  }
  const counts = new Map();
  for (let i = 0; i < sessionsList.length; i++) {
    const s = sessionsList[i];
    if (!s || s.ephemeral) continue;
    const tags = normalizeChatTags(s.tags);
    for (let j = 0; j < tags.length; j++) {
      const t = tags[j];
      counts.set(t, (counts.get(t) || 0) + 1);
    }
  }
  const sorted = Array.from(counts.keys()).sort((a, b) => a.localeCompare(b));
  _cachedSavedChatTags = sorted;
  _cachedSavedChatTagsSessionsRef = sessionsList;
  _cachedSavedChatTagsSessionsLen = sessionsList.length;
  return sorted.slice();
}

export function syncChatHeaderTagsUi(session) {
  const btn = typeof btnChatHeaderTags !== "undefined" ? btnChatHeaderTags : document.getElementById("btn-chat-header-tags");
  const label = typeof chatHeaderTagsLabel !== "undefined" ? chatHeaderTagsLabel : document.getElementById("chat-header-tags-label");
  if (!btn || !label) return;
  const target =
    session ||
    (Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s && s.id === (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_activeSessionId === "function" ? _chatTagSearchHooks.get_activeSessionId() : globalThis.activeSessionId)) : null);
  if (!target || target.ephemeral) {
    btn.classList.add("hidden");
    btn.setAttribute("aria-expanded", "false");
    return;
  }
  btn.classList.remove("hidden");
  const tags = normalizeChatTags(target.tags);
  const labelText = tags.length > 0 ? `Tags (${tags.length})` : "Tags";
  label.textContent = labelText;
  btn.setAttribute("aria-label", labelText);
  btn.classList.toggle("has-tags", tags.length > 0);
  const isOpen = Boolean(
    typeof activeTagPopover !== "undefined" &&
    activeTagPopover &&
    typeof activeTagPopoverSessionId !== "undefined" &&
    activeTagPopoverSessionId === target.id &&
    typeof activeTagPopoverAnchor !== "undefined" &&
    activeTagPopoverAnchor === btn
  );
  btn.classList.toggle("is-open", isOpen);
  btn.setAttribute("aria-expanded", isOpen ? "true" : "false");
}

export function addTagToChatSession(sessionId, rawTag) {
  const session = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s && s.id === sessionId) : null;
  if (!session || session.ephemeral) return { added: false, reason: "invalid_session" };
  const slug = normalizeChatTag(rawTag);
  if (!slug) return { added: false, reason: "invalid_tag" };
  const current = normalizeChatTags(session.tags);
  if (current.includes(slug)) {
    return { added: false, reason: "duplicate", tag: slug };
  }
  const maxTags = typeof CHAT_TAGS_MAX_PER_SESSION === "number" ? CHAT_TAGS_MAX_PER_SESSION : 20;
  if (current.length >= maxTags) {
    if (typeof showToast === "function") {
      showToast(`Maximum ${maxTags} tags per conversation reached`, "info");
    }
    return { added: false, reason: "limit_reached", tag: slug };
  }
  session.tags = [...current, slug];
  invalidateSavedChatTagsCache();
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.saveChatSessions === "function" ? _chatTagSearchHooks.saveChatSessions : globalThis.saveChatSessions) === "function") {
    (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.saveChatSessions === "function" ? _chatTagSearchHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
  }
  if (session.id === (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_activeSessionId === "function" ? _chatTagSearchHooks.get_activeSessionId() : globalThis.activeSessionId)) {
    syncChatHeaderTagsUi(session);
  }
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar) === "function") {
    (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)({ preserveTagPopover: true });
  }
  if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
    window.HugurA11y.announceStatus(`Added tag ${slug}`);
  }
  return { added: true, tag: slug };
}

export function removeTagFromChatSession(sessionId, tag) {
  const session = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s && s.id === sessionId) : null;
  if (!session || session.ephemeral) return false;
  const slug = normalizeChatTag(tag);
  const current = normalizeChatTags(session.tags);
  const next = current.filter((t) => t !== slug);
  if (next.length === current.length) return false;
  session.tags = next;
  invalidateSavedChatTagsCache();
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.saveChatSessions === "function" ? _chatTagSearchHooks.saveChatSessions : globalThis.saveChatSessions) === "function") {
    (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.saveChatSessions === "function" ? _chatTagSearchHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
  }
  if (session.id === (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_activeSessionId === "function" ? _chatTagSearchHooks.get_activeSessionId() : globalThis.activeSessionId)) {
    syncChatHeaderTagsUi(session);
  }
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar) === "function") {
    (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)({ preserveTagPopover: true });
  }
  if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
    window.HugurA11y.announceStatus(`Removed tag ${slug}`);
  }
  return true;
}

export function renderChatTagFilterBar() {
  const bar = typeof chatTagFilterBar !== "undefined" ? chatTagFilterBar : (typeof document !== "undefined" && typeof document.getElementById === "function" ? document.getElementById("chat-history-tag-filter-bar") : null);
  if (!bar) return;
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const wasFocusedInBar = Boolean(activeEl && typeof bar.contains === "function" && bar.contains(activeEl));
  const focusedFilterKey = wasFocusedInBar && activeEl.dataset ? (activeEl.dataset.tagFilter || null) : null;
  const filterSet = typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set ? activeChatTagFilters : new Set();
  const untaggedKey = typeof CHAT_TAG_UNTAGGED_FILTER === "string" ? CHAT_TAG_UNTAGGED_FILTER : "__untagged__";
  const rawSessions = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions) : [];
  const savedTags =
    _cachedSavedChatTags !== null &&
    _cachedSavedChatTagsSessionsRef === rawSessions &&
    _cachedSavedChatTagsSessionsLen === rawSessions.length
      ? _cachedSavedChatTags
      : getAllSavedChatTags();
  const allTagsSet = new Set(savedTags);
  const activeKeys = [];
  for (const activeTag of filterSet) {
    activeKeys.push(activeTag);
    if (activeTag !== untaggedKey) {
      allTagsSet.add(activeTag);
    }
  }
  activeKeys.sort((a, b) => a.localeCompare(b));
  const sortedTags = Array.from(allTagsSet).sort((a, b) => a.localeCompare(b));
  const hasNonEphemeral = rawSessions.some((s) => s && !s.ephemeral);
  const isHidden = !hasNonEphemeral && sortedTags.length === 0 && activeKeys.length === 0;
  const structureSignature = JSON.stringify({ isHidden, tags: sortedTags });
  const fullSignature = JSON.stringify({ isHidden, tags: sortedTags, active: activeKeys });
  const chipCount =
    typeof bar.childElementCount === "number"
      ? bar.childElementCount
      : (Array.isArray(bar.children) ? bar.children.length : -1);
  const barHidden = Boolean(bar.classList && typeof bar.classList.contains === "function" && bar.classList.contains("hidden"));
  const domMatchesStructure = isHidden
    ? barHidden && chipCount <= 0
    : !barHidden && chipCount === sortedTags.length + 2;

  if (_lastTagFilterBarEl === bar && _lastTagFilterFullSig === fullSignature && domMatchesStructure) {
    return;
  }

  if (
    _lastTagFilterBarEl === bar &&
    _lastTagFilterStructSig === structureSignature &&
    !isHidden &&
    domMatchesStructure &&
    typeof bar.querySelectorAll === "function"
  ) {
    const chips = bar.querySelectorAll(".chat-tag-filter-chip");
    if (chips.length === sortedTags.length + 2) {
      for (let i = 0; i < chips.length; i++) {
        const chip = chips[i];
        const key = chip.dataset ? chip.dataset.tagFilter : chip.getAttribute("data-tag-filter");
        const isActive = key === "__all__" ? filterSet.size === 0 : filterSet.has(key);
        chip.classList.toggle("is-active", isActive);
        chip.setAttribute("aria-pressed", isActive ? "true" : "false");
      }
      _lastTagFilterFullSig = fullSignature;
      return;
    }
  }

  if (isHidden) {
    bar.textContent = "";
    bar.classList.add("hidden");
    _lastTagFilterBarEl = bar;
    _lastTagFilterStructSig = structureSignature;
    _lastTagFilterFullSig = fullSignature;
    return;
  }
  bar.classList.remove("hidden");
  bar.textContent = "";

  const makeChip = (label, filterKey, isActive) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `chat-tag-filter-chip${isActive ? " is-active" : ""}`;
    btn.dataset.tagFilter = filterKey;
    btn.setAttribute("aria-pressed", isActive ? "true" : "false");
    btn.textContent = label;
    btn.addEventListener("click", () => {
      if (filterKey === "__all__") {
        filterSet.clear();
      } else if (filterSet.has(filterKey)) {
        filterSet.delete(filterKey);
      } else {
        filterSet.add(filterKey);
      }
      (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)({ announceSearch: true });
    });
    btn.addEventListener("keydown", (e) => {
      const chips = Array.from(bar.querySelectorAll(".chat-tag-filter-chip"));
      const idx = chips.indexOf(btn);
      if (e.key === "ArrowRight") {
        e.preventDefault();
        chips[(idx + 1) % chips.length]?.focus();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        chips[(idx - 1 + chips.length) % chips.length]?.focus();
      } else if (e.key === "Escape" && filterSet.size > 0) {
        e.preventDefault();
        filterSet.clear();
        (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)({ announceSearch: true });
        const allChip = typeof bar.querySelector === "function"
          ? bar.querySelector('.chat-tag-filter-chip[data-tag-filter="__all__"]')
          : null;
        if (allChip && typeof allChip.focus === "function") {
          allChip.focus();
        }
      }
    });
    return btn;
  };

  bar.appendChild(makeChip("All", "__all__", filterSet.size === 0));
  bar.appendChild(makeChip("Untagged", untaggedKey, filterSet.has(untaggedKey)));
  for (let i = 0; i < sortedTags.length; i++) {
    const tag = sortedTags[i];
    bar.appendChild(makeChip(tag, tag, filterSet.has(tag)));
  }
  _lastTagFilterBarEl = bar;
  _lastTagFilterStructSig = structureSignature;
  _lastTagFilterFullSig = fullSignature;

  if (wasFocusedInBar && typeof bar.querySelectorAll === "function") {
    const recreatedChips = Array.from(bar.querySelectorAll(".chat-tag-filter-chip"));
    const matchingChip = focusedFilterKey
      ? recreatedChips.find((el) => el && el.dataset && el.dataset.tagFilter === focusedFilterKey)
      : null;
    const fallbackChip = recreatedChips.find((el) => el && el.dataset && el.dataset.tagFilter === "__all__") || null;
    const targetChip = matchingChip || fallbackChip;
    if (targetChip && typeof targetChip.focus === "function") {
      targetChip.focus();
    }
  }
}

export function closeChatTagPopover(options) {
  if (typeof activeTagPopover === "undefined") return;
  const restoreFocus = Boolean(options && options.restoreFocus);
  const anchorToFocus = restoreFocus && typeof activeTagPopoverAnchor !== "undefined" ? activeTagPopoverAnchor : null;
  if (activeTagPopover) {
    activeTagPopover.remove();
    activeTagPopover = null;
  }
  if (typeof activeTagPopoverAnchor !== "undefined" && activeTagPopoverAnchor) {
    activeTagPopoverAnchor.setAttribute("aria-expanded", "false");
    activeTagPopoverAnchor.classList.remove("is-open");
    activeTagPopoverAnchor = null;
  }
  if (typeof activeTagPopoverRow !== "undefined" && activeTagPopoverRow) {
    activeTagPopoverRow.classList.remove("menu-open");
    activeTagPopoverRow = null;
  }
  if (typeof activeTagPopoverSessionId !== "undefined") {
    activeTagPopoverSessionId = null;
  }
  if (restoreFocus) {
    let targetToFocus =
      anchorToFocus && anchorToFocus.isConnected && typeof anchorToFocus.focus === "function"
        ? anchorToFocus
        : null;
    if (!targetToFocus && typeof document !== "undefined" && typeof document.getElementById === "function") {
      const headerTagsBtn = document.getElementById("btn-chat-header-tags");
      if (
        headerTagsBtn &&
        headerTagsBtn.isConnected &&
        (!headerTagsBtn.classList || !headerTagsBtn.classList.contains("hidden")) &&
        !headerTagsBtn.disabled &&
        typeof headerTagsBtn.focus === "function"
      ) {
        targetToFocus = headerTagsBtn;
      } else {
        const searchInput = document.getElementById("chat-history-search");
        if (
          searchInput &&
          searchInput.isConnected &&
          !searchInput.disabled &&
          typeof searchInput.focus === "function"
        ) {
          targetToFocus = searchInput;
        }
      }
    }
    if (targetToFocus) {
      try {
        targetToFocus.focus();
      } catch { /* ignore */ }
    }
  }
}

export function positionChatTagPopover(popoverEl, triggerEl) {
  if (!popoverEl || !triggerEl || typeof triggerEl.getBoundingClientRect !== "function") return;
  const rect = triggerEl.getBoundingClientRect();
  const popRect = popoverEl.getBoundingClientRect();
  const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
  const vh = typeof window !== "undefined" ? window.innerHeight : 720;
  let left = rect.left;
  let top = rect.bottom + 6;
  if (left + popRect.width > vw - 8) {
    left = Math.max(8, vw - popRect.width - 8);
  }
  if (top + popRect.height > vh - 8) {
    top = Math.max(8, rect.top - popRect.height - 6);
  }
  popoverEl.style.left = `${Math.round(left)}px`;
  popoverEl.style.top = `${Math.round(top)}px`;
}

export function openChatTagPopover(sessionId, triggerBtn, rowEl) {
  const wasSame = Boolean(
    activeTagPopover &&
    activeTagPopoverSessionId === sessionId &&
    activeTagPopoverAnchor === triggerBtn
  );
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.closeAllChatExportMenus === "function" ? _chatTagSearchHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus) === "function") {
    (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.closeAllChatExportMenus === "function" ? _chatTagSearchHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  } else {
    closeChatTagPopover();
  }
  if (wasSame) return;

  const session = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions)) ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s && s.id === sessionId) : null;
  if (!session || session.ephemeral) return;

  const popover = document.createElement("div");
  popover.id = "chat-tag-editor-popover";
  popover.className = "chat-tag-popover";
  popover.setAttribute("role", "dialog");
  popover.setAttribute("aria-label", `Manage tags for ${session.title || "conversation"}`);

  const pillsWrap = document.createElement("div");
  pillsWrap.className = "chat-tag-popover-pills";

  const input = document.createElement("input");
  input.type = "text";
  input.className = "chat-tag-input";
  input.placeholder = "Add tag...";
  input.setAttribute("aria-label", "Add tag");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", "chat-tag-suggestions-listbox");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("autocomplete", "off");
  input.setAttribute("spellcheck", "false");
  input.maxLength = CHAT_TAG_MAX_LEN;

  const suggestionsWrap = document.createElement("div");
  suggestionsWrap.className = "chat-tag-suggestions";
  const suggestionsHeader = document.createElement("div");
  suggestionsHeader.className = "chat-tag-suggestions-header";
  suggestionsHeader.textContent = "Suggestions";
  const suggestionsList = document.createElement("div");
  suggestionsList.id = "chat-tag-suggestions-listbox";
  suggestionsList.className = "chat-tag-suggestions-list";
  suggestionsList.setAttribute("role", "listbox");
  suggestionsList.setAttribute("aria-label", "Tag suggestions");
  suggestionsWrap.appendChild(suggestionsHeader);
  suggestionsWrap.appendChild(suggestionsList);

  popover.appendChild(pillsWrap);
  popover.appendChild(input);
  popover.appendChild(suggestionsWrap);

  let highlightedIndex = -1;
  let currentSuggestions = [];

  const renderPopoverContents = () => {
    const liveSession = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions))
      ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s && s.id === sessionId)
      : session;
    const sessionTags = normalizeChatTags(liveSession ? liveSession.tags : []);

    pillsWrap.textContent = "";
    if (sessionTags.length === 0) {
      const emptyEl = document.createElement("span");
      emptyEl.className = "chat-tag-popover-empty";
      emptyEl.textContent = "No tags yet";
      pillsWrap.appendChild(emptyEl);
    } else {
      for (let i = 0; i < sessionTags.length; i++) {
        const tag = sessionTags[i];
        const pill = document.createElement("span");
        pill.className = "chat-tag-pill";
        const textSpan = document.createElement("span");
        textSpan.className = "chat-tag-pill-text";
        textSpan.textContent = tag;
        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "chat-tag-pill-remove";
        removeBtn.setAttribute("aria-label", `Remove ${tag} tag`);
        removeBtn.textContent = "×";
        removeBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          removeTagFromChatSession(sessionId, tag);
          renderPopoverContents();
          input.focus();
        });
        pill.appendChild(textSpan);
        pill.appendChild(removeBtn);
        pillsWrap.appendChild(pill);
      }
    }

    const typedSlug = normalizeChatTag(input.value);
    const existingTags = getAllSavedChatTags().filter(
      (t) => !sessionTags.includes(t) && (!typedSlug || t.includes(typedSlug))
    );
    const options = existingTags.map((t) => ({ tag: t, isCreate: false }));
    if (typedSlug && !sessionTags.includes(typedSlug) && !existingTags.includes(typedSlug)) {
      options.unshift({ tag: typedSlug, isCreate: true });
    }
    currentSuggestions = options.slice(0, 8);
    if (highlightedIndex >= currentSuggestions.length) {
      highlightedIndex = currentSuggestions.length > 0 ? 0 : -1;
    }

    suggestionsList.textContent = "";
    if (currentSuggestions.length === 0) {
      suggestionsWrap.classList.add("hidden");
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    } else {
      suggestionsWrap.classList.remove("hidden");
      input.setAttribute("aria-expanded", "true");
      let activeOptionId = "";
      for (let i = 0; i < currentSuggestions.length; i++) {
        const opt = currentSuggestions[i];
        const btn = document.createElement("button");
        const optionId = `chat-tag-suggestion-option-${i}`;
        btn.id = optionId;
        btn.type = "button";
        btn.className = `chat-tag-suggestion-item${i === highlightedIndex ? " is-highlighted" : ""}`;
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", i === highlightedIndex ? "true" : "false");
        btn.dataset.tagValue = opt.tag;
        if (i === highlightedIndex) {
          activeOptionId = optionId;
        }
        const nameSpan = document.createElement("span");
        nameSpan.textContent = opt.isCreate ? `Create "${opt.tag}"` : opt.tag;
        const actionSpan = document.createElement("span");
        actionSpan.className = "chat-tag-suggestion-action";
        actionSpan.textContent = "+ add";
        btn.appendChild(nameSpan);
        btn.appendChild(actionSpan);
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          addTagToChatSession(sessionId, opt.tag);
          input.value = "";
          highlightedIndex = -1;
          renderPopoverContents();
          input.focus();
        });
        suggestionsList.appendChild(btn);
      }
      if (activeOptionId) {
        input.setAttribute("aria-activedescendant", activeOptionId);
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }
    const anchorEl =
      typeof activeTagPopoverAnchor !== "undefined" && activeTagPopoverAnchor && activeTagPopoverAnchor.isConnected
        ? activeTagPopoverAnchor
        : triggerBtn;
    positionChatTagPopover(popover, anchorEl);
  };

  popover.addEventListener("click", (e) => e.stopPropagation());
  popover.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeChatTagPopover({ restoreFocus: true });
    }
  });

  input.addEventListener("input", () => {
    highlightedIndex = -1;
    renderPopoverContents();
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      if (currentSuggestions.length > 0) {
        e.preventDefault();
        highlightedIndex = (highlightedIndex + 1) % currentSuggestions.length;
        renderPopoverContents();
      }
    } else if (e.key === "ArrowUp") {
      if (currentSuggestions.length > 0) {
        e.preventDefault();
        highlightedIndex = (highlightedIndex - 1 + currentSuggestions.length) % currentSuggestions.length;
        renderPopoverContents();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      const targetTag =
        highlightedIndex >= 0 && currentSuggestions[highlightedIndex]
          ? currentSuggestions[highlightedIndex].tag
          : input.value;
      const res = addTagToChatSession(sessionId, targetTag);
      if (res.added || res.reason === "duplicate") {
        input.value = "";
        highlightedIndex = -1;
        renderPopoverContents();
      }
    } else if (e.key === "Backspace" && !input.value) {
      const liveSession = Array.isArray((typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions))
        ? (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find((s) => s && s.id === sessionId)
        : session;
      const tags = normalizeChatTags(liveSession ? liveSession.tags : []);
      if (tags.length > 0) {
        removeTagFromChatSession(sessionId, tags[tags.length - 1]);
        renderPopoverContents();
      }
    }
  });

  document.body.appendChild(popover);
  activeTagPopover = popover;
  activeTagPopoverSessionId = sessionId;
  activeTagPopoverAnchor = triggerBtn || null;
  activeTagPopoverRow = rowEl || null;
  if (rowEl) {
    rowEl.classList.add("menu-open");
  }
  if (triggerBtn) {
    triggerBtn.setAttribute("aria-expanded", "true");
    triggerBtn.classList.add("is-open");
  }
  renderPopoverContents();
  input.focus();
}

export function matchesChatSearch(session, query, selectedTagFilters) {
  if (!session || typeof session !== "object") return false;
  const _normTag = (raw) => {
    if (typeof raw !== "string") return "";
    let s = raw.trim().toLowerCase().replace(/\s+/g, "-").replace(/[^a-z0-9._-]/g, "").replace(/-{2,}/g, "-").replace(/^-+|-+$/g, "");
    if (s.length > 32) s = s.slice(0, 32).replace(/-+$/g, "");
    return s;
  };
  const sessionTags = typeof normalizeChatTags === "function"
    ? normalizeChatTags(session.tags)
    : (Array.isArray(session.tags) ? Array.from(new Set(session.tags.map(_normTag).filter(Boolean))).slice(0, 20) : []);

  const filterSet =
    selectedTagFilters instanceof Set
      ? selectedTagFilters
      : (typeof activeChatTagFilters !== "undefined" && activeChatTagFilters instanceof Set
          ? activeChatTagFilters
          : null);
  const untaggedKey = typeof CHAT_TAG_UNTAGGED_FILTER === "string" ? CHAT_TAG_UNTAGGED_FILTER : "__untagged__";

  if (filterSet && filterSet.size > 0) {
    const wantsUntagged = filterSet.has(untaggedKey);
    const matchesUntagged = wantsUntagged && sessionTags.length === 0;
    let matchesSelectedTag = false;
    for (const fTag of filterSet) {
      if (fTag === untaggedKey) continue;
      if (sessionTags.includes(fTag)) {
        matchesSelectedTag = true;
        break;
      }
    }
    if (!matchesUntagged && !matchesSelectedTag) {
      return false;
    }
  }

  let parsed;
  if (typeof parseChatSearchQuery === "function") {
    parsed = parseChatSearchQuery(query);
  } else {
    const rawQ = String(query || "").trim();
    const tagTokens = [];
    const textParts = [];
    let untaggedOnly = false;
    if (rawQ) {
      for (const tok of rawQ.split(/\s+/)) {
        if (/^tag:/i.test(tok)) {
          const val = tok.slice(4);
          if (val.trim().toLowerCase() === "untagged") {
            untaggedOnly = true;
          } else {
            const slug = _normTag(val);
            if (slug && !tagTokens.includes(slug)) tagTokens.push(slug);
          }
        } else if (tok) {
          textParts.push(tok);
        }
      }
    }
    parsed = { tagTokens, untaggedOnly, textQuery: textParts.join(" ").trim() };
  }

  if (parsed.untaggedOnly && sessionTags.length > 0) {
    return false;
  }
  if (parsed.tagTokens.length > 0) {
    for (let i = 0; i < parsed.tagTokens.length; i++) {
      if (!sessionTags.includes(parsed.tagTokens[i])) {
        return false;
      }
    }
  }

  const q = parsed.textQuery.toLowerCase();
  if (!q) return true;
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache) === "function") {
    const cache = (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache)(session);
    if (cache.titleLower && cache.titleLower.includes(q)) return true;
    return Boolean(cache.bodyLower && cache.bodyLower.includes(q));
  }
  if (typeof session.title === "string" && session.title.toLowerCase().includes(q)) {
    return true;
  }
  if (Array.isArray(session.messages)) {
    return session.messages.some((m) => m && typeof m.text === "string" && m.text.toLowerCase().includes(q));
  }
  if (typeof session.searchText === "string" && session.searchText.length > 0) {
    return session.searchText.toLowerCase().includes(q);
  }
  return false;
}

export function getChatSearchSnippet(session, query, maxLen = 76) {
  const textPart = typeof parseChatSearchQuery === "function"
    ? parseChatSearchQuery(query).textQuery
    : String(query || "").replace(/(?:^|\s)tag:\S+/gi, " ").trim();
  const q = textPart.toLowerCase();
  if (!q || !session || typeof session !== "object") return "";
  const limit = Number.isFinite(maxLen) && maxLen >= 16 ? Math.floor(maxLen) : 76;

  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache) === "function" && typeof extractSnippetFromNormalizedText === "function") {
    const cache = (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.getSessionSearchCache === "function" ? _chatTagSearchHooks.getSessionSearchCache : globalThis.getSessionSearchCache)(session);
    return extractSnippetFromNormalizedText(cache.bodyText, cache.bodyLower, q, limit);
  }

  let sourceText = "";
  if (Array.isArray(session.messages)) {
    for (let i = 0; i < session.messages.length; i++) {
      const m = session.messages[i];
      if (!m || typeof m.text !== "string") continue;
      const normalized = m.text
        .replace(/data:[a-zA-Z0-9.+/-]+;base64,[A-Za-z0-9+/=\s]+/gi, " ")
        .replace(/\s+/g, " ")
        .trim();
      if (normalized && normalized.toLowerCase().includes(q)) {
        sourceText = normalized;
        break;
      }
    }
  } else if (typeof session.searchText === "string" && session.searchText.length > 0) {
    const normalized = session.searchText.replace(/\s+/g, " ").trim();
    if (normalized.toLowerCase().includes(q)) {
      sourceText = normalized;
    }
  }

  if (!sourceText) return "";
  const idx = sourceText.toLowerCase().indexOf(q);
  if (idx === -1) return "";

  const contextBefore = Math.max(12, Math.floor((limit - q.length) / 3));
  let start = Math.max(0, idx - contextBefore);
  let end = Math.min(sourceText.length, start + limit);
  if (end - start < limit && start > 0) {
    start = Math.max(0, end - limit);
  }
  if (start > 0) {
    const nextSpace = sourceText.indexOf(" ", start);
    if (nextSpace !== -1 && nextSpace < idx && nextSpace - start <= 10) {
      start = nextSpace + 1;
    }
  }

  let excerpt = sourceText.slice(start, end).trim();
  if (start > 0) excerpt = `...${excerpt}`;
  if (end < sourceText.length) excerpt = `${excerpt}...`;
  return excerpt;
}

export function renderSearchSnippetHtml(snippet, query) {
  const text = String(snippet || "");
  if (!text) return "";
  const q = String(query || "").trim();
  if (!q) return escapeHtml(text);
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx === -1) return escapeHtml(text);
  const before = escapeHtml(text.slice(0, idx));
  const match = escapeHtml(text.slice(idx, idx + q.length));
  const after = escapeHtml(text.slice(idx + q.length));
  return `${before}<strong class="chat-history-snippet-match">${match}</strong>${after}`;
}

export function togglePinChatSession(id, e) {
  e?.stopPropagation();
  if (typeof (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.closeAllChatExportMenus === "function" ? _chatTagSearchHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus) === "function") {
    (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.closeAllChatExportMenus === "function" ? _chatTagSearchHooks.closeAllChatExportMenus : globalThis.closeAllChatExportMenus)();
  }
  const session = (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.get_chatSessions === "function" ? _chatTagSearchHooks.get_chatSessions() : globalThis.chatSessions).find(s => s.id === id);
  if (!session) return;
  session.pinned = !session.pinned;
  (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.saveChatSessions === "function" ? _chatTagSearchHooks.saveChatSessions : globalThis.saveChatSessions)(session.id);
  (typeof _chatTagSearchHooks !== "undefined" && typeof _chatTagSearchHooks.renderChatHistorySidebar === "function" ? _chatTagSearchHooks.renderChatHistorySidebar : globalThis.renderChatHistorySidebar)();
  showToast(session.pinned ? "Conversation pinned" : "Conversation unpinned", "info");
}

// Cross-module state setters
export function __set_activeTagPopover(next) {
  activeTagPopover = next;
  return activeTagPopover;
}
export function __set_activeTagPopoverAnchor(next) {
  activeTagPopoverAnchor = next;
  return activeTagPopoverAnchor;
}
export function __set_activeTagPopoverRow(next) {
  activeTagPopoverRow = next;
  return activeTagPopoverRow;
}
export function __set_activeTagPopoverSessionId(next) {
  activeTagPopoverSessionId = next;
  return activeTagPopoverSessionId;
}
