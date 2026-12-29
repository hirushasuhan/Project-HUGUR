/**
 * Hugur In-Chat Find Bar UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurChatFindBar (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurChatFindBar = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  const CHAT_FIND_MAX_MATCHES = 2000;
  const CHAT_FIND_REINDEX_DEBOUNCE_MS = 120;
  const CHAT_FIND_SKIP_TAGS = new Set([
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

  function isElementVisibleOverlay(el) {
    if (!el) return false;
    if (el.classList && el.classList.contains("hidden")) return false;
    if (typeof el.hasAttribute === "function" && el.hasAttribute("hidden")) return false;
    if (el.style && el.style.display === "none") return false;
    return true;
  }

  function createChatFindBar(host) {
    const h = host || root || {};
    const getDoc = () => h.document || (root && root.document);
    const getWin = () => h.window || root || {};
    const getMutationObserver = () =>
      h.MutationObserver || (typeof MutationObserver !== "undefined" ? MutationObserver : undefined);
    const setTimer = (fn, ms) => (typeof h.setTimeout === "function" ? h.setTimeout(fn, ms) : setTimeout(fn, ms));
    const clearTimer = (id) => (typeof h.clearTimeout === "function" ? h.clearTimeout(id) : clearTimeout(id));
    const getCurrentTab = () => (typeof h.getCurrentTab === "function" ? h.getCurrentTab() : h.currentTab);

    const chatFindState = {
      isOpen: false,
      query: "",
      matches: [],
      activeIndex: -1,
      reindexTimer: null,
      isMutating: false,
      observer: null,
      returnFocusEl: null,
      initialized: false,
    };

    function getChatFindElements() {
      const doc = getDoc();
      return {
        bar: doc ? doc.getElementById("chat-find-bar") : null,
        input: doc ? doc.getElementById("chat-find-input") : null,
        countEl: doc ? doc.getElementById("chat-find-count") : null,
        prevBtn: doc ? doc.getElementById("btn-chat-find-prev") : null,
        nextBtn: doc ? doc.getElementById("btn-chat-find-next") : null,
        closeBtn: doc ? doc.getElementById("btn-chat-find-close") : null,
        list: doc ? doc.getElementById("messages-list") : null,
      };
    }

    function shouldSkipChatFindElement(el) {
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
          el.classList.contains("code-block-header") ||
          el.classList.contains("msg-actions") ||
          el.classList.contains("chat-find-bar") ||
          el.classList.contains("chat-find-match")
        ) {
          return true;
        }
      }
      return false;
    }

    function collectChatFindTextNodes(rootNode, out) {
      const results = Array.isArray(out) ? out : [];
      if (!rootNode || !rootNode.childNodes) return results;
      const children = Array.from(rootNode.childNodes);
      for (let i = 0; i < children.length; i++) {
        const child = children[i];
        if (!child) continue;
        if (child.nodeType === 3) {
          if (child.nodeValue && child.nodeValue.length > 0) {
            results.push(child);
          }
        } else if (child.nodeType === 1) {
          if (!shouldSkipChatFindElement(child)) {
            collectChatFindTextNodes(child, results);
          }
        }
      }
      return results;
    }

    function updateChatFindUi() {
      const { countEl, prevBtn, nextBtn } = getChatFindElements();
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
      if (prevBtn) prevBtn.disabled = total === 0;
      if (nextBtn) nextBtn.disabled = total === 0;
    }

    function clearChatFindHighlights() {
      const { list } = getChatFindElements();
      const affectedParents = new Set();
      chatFindState.isMutating = true;
      try {
        if (list && typeof list.querySelectorAll === "function") {
          const marks = Array.from(list.querySelectorAll("mark.chat-find-match"));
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
      } finally {
        chatFindState.isMutating = false;
      }
      chatFindState.matches = [];
      chatFindState.activeIndex = -1;
      updateChatFindUi();
    }

    function setActiveChatFindMatch(index, opts) {
      const total = chatFindState.matches.length;
      if (total === 0) {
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
        if (!(opts && opts.skipScroll) && typeof activeMark.scrollIntoView === "function") {
          activeMark.scrollIntoView({ block: "center" });
        }
      }
      updateChatFindUi();
      return activeMark || null;
    }

    function applyChatFindHighlights(rawQuery, opts) {
      const doc = getDoc();
      const query = String(rawQuery || "");
      const prevIndex = chatFindState.activeIndex;
      chatFindState.query = query;
      clearChatFindHighlights();
      if (!query) {
        return 0;
      }
      const { list } = getChatFindElements();
      if (!list || typeof list.querySelectorAll !== "function") {
        updateChatFindUi();
        return 0;
      }

      const lowerQuery = query.toLowerCase();
      const queryLen = query.length;
      const matches = [];
      const bodies = Array.from(list.querySelectorAll(".msg-body"));

      chatFindState.isMutating = true;
      try {
        for (let b = 0; b < bodies.length && matches.length < CHAT_FIND_MAX_MATCHES; b++) {
          const textNodes = collectChatFindTextNodes(bodies[b]);
          for (let t = 0; t < textNodes.length && matches.length < CHAT_FIND_MAX_MATCHES; t++) {
            const node = textNodes[t];
            const parent = node.parentNode;
            if (!parent) continue;
            const text = node.nodeValue || "";
            const lowerText = text.toLowerCase();
            let searchPos = 0;
            let matchIdx = lowerText.indexOf(lowerQuery, searchPos);
            if (matchIdx === -1) continue;

            const frag = doc.createDocumentFragment();
            let lastEnd = 0;
            while (matchIdx !== -1 && matches.length < CHAT_FIND_MAX_MATCHES) {
              if (matchIdx > lastEnd) {
                frag.appendChild(doc.createTextNode(text.slice(lastEnd, matchIdx)));
              }
              const mark = doc.createElement("mark");
              mark.className = "chat-find-match";
              mark.textContent = text.slice(matchIdx, matchIdx + queryLen);
              frag.appendChild(mark);
              matches.push(mark);
              lastEnd = matchIdx + queryLen;
              searchPos = lastEnd;
              matchIdx = lowerText.indexOf(lowerQuery, searchPos);
            }
            if (lastEnd < text.length) {
              frag.appendChild(doc.createTextNode(text.slice(lastEnd)));
            }
            parent.insertBefore(frag, node);
            parent.removeChild(node);
          }
        }
      } finally {
        chatFindState.isMutating = false;
      }

      chatFindState.matches = matches;
      if (matches.length > 0) {
        const nextIdx =
          opts && opts.preserveIndex && prevIndex >= 0 ? Math.min(prevIndex, matches.length - 1) : 0;
        setActiveChatFindMatch(nextIdx, { skipScroll: Boolean(opts && opts.skipScroll) });
      } else {
        chatFindState.activeIndex = -1;
        updateChatFindUi();
      }
      return matches.length;
    }

    function stepChatFindMatch(delta) {
      if (!chatFindState.matches.length) return null;
      const step = Number(delta) || 1;
      return setActiveChatFindMatch(chatFindState.activeIndex + step, { skipScroll: false });
    }

    function scheduleChatFindReindex() {
      if (!chatFindState.isOpen || !chatFindState.query || chatFindState.isMutating) return;
      if (chatFindState.reindexTimer) {
        clearTimer(chatFindState.reindexTimer);
      }
      chatFindState.reindexTimer = setTimer(() => {
        chatFindState.reindexTimer = null;
        if (!chatFindState.isOpen || !chatFindState.query || chatFindState.isMutating) return;
        applyChatFindHighlights(chatFindState.query, { preserveIndex: true, skipScroll: true });
      }, CHAT_FIND_REINDEX_DEBOUNCE_MS);
    }

    function stopChatFindObserver() {
      if (chatFindState.reindexTimer) {
        clearTimer(chatFindState.reindexTimer);
        chatFindState.reindexTimer = null;
      }
      if (chatFindState.observer) {
        try {
          chatFindState.observer.disconnect();
        } catch (_) {}
        chatFindState.observer = null;
      }
    }

    function startChatFindObserver() {
      stopChatFindObserver();
      const MO = getMutationObserver();
      if (typeof MO === "undefined") return;
      const { list } = getChatFindElements();
      if (!list) return;
      chatFindState.observer = new MO(() => {
        if (!chatFindState.isMutating) {
          scheduleChatFindReindex();
        }
      });
      chatFindState.observer.observe(list, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    }

    function initChatFindBar() {
      if (chatFindState.initialized) return;
      const { input, prevBtn, nextBtn, closeBtn } = getChatFindElements();
      if (!input) return;
      chatFindState.initialized = true;
      input.addEventListener("input", () => {
        applyChatFindHighlights(input.value, { preserveIndex: false, skipScroll: false });
      });
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          stepChatFindMatch(e.shiftKey ? -1 : 1);
        } else if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          closeChatFindBar({ restoreFocus: true });
        }
      });
      prevBtn?.addEventListener("click", () => stepChatFindMatch(-1));
      nextBtn?.addEventListener("click", () => stepChatFindMatch(1));
      closeBtn?.addEventListener("click", () => closeChatFindBar({ restoreFocus: true }));
    }

    function openChatFindBar(initialQuery, opts) {
      const doc = getDoc();
      const { bar, input } = getChatFindElements();
      if (!bar || !input) return false;
      initChatFindBar();
      if (!chatFindState.isOpen) {
        const active = doc ? doc.activeElement : null;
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

    function closeChatFindBar(opts) {
      const doc = getDoc();
      const { bar } = getChatFindElements();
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
          const composer = doc ? doc.getElementById("chat-input") : null;
          if (composer && typeof composer.focus === "function") {
            composer.focus();
          }
        }
      }
    }

    function focusSidebarChatSearch() {
      const doc = getDoc();
      const curTab = getCurrentTab();
      if (typeof h.switchTab === "function" && typeof curTab !== "undefined" && curTab !== "chat") {
        h.switchTab("chat");
      }
      const sidebar = doc ? doc.getElementById("chat-history-sidebar") : null;
      if (sidebar && sidebar.classList.contains("collapsed")) {
        if (typeof h.setChatHistoryCollapsed === "function") {
          h.setChatHistoryCollapsed(false);
        } else {
          sidebar.classList.remove("collapsed");
          sidebar.inert = false;
          sidebar.setAttribute("aria-hidden", "false");
        }
      }
      const searchInput = doc ? doc.getElementById("chat-history-search") : null;
      if (searchInput && typeof searchInput.focus === "function") {
        searchInput.focus();
        if (typeof searchInput.select === "function") {
          searchInput.select();
        }
        return true;
      }
      return false;
    }

    function hasOpenOverlayForEscape() {
      const doc = getDoc();
      const win = getWin();
      if (!doc) return false;
      const openModals = Array.from(doc.querySelectorAll(".modal-backdrop")).some(isElementVisibleOverlay);
      if (openModals) return true;
      const disclosure = h.DisclosureOverlayController || (root && root.DisclosureOverlayController);
      if (disclosure && typeof disclosure.hasOpenOverlay === "function" && disclosure.hasOpenOverlay()) return true;
      if (isElementVisibleOverlay(h.slashCommandsPopup)) return true;
      if (isElementVisibleOverlay(h.mentionAgentsPopup)) return true;
      if (isElementVisibleOverlay(h.contextMentionsPopup)) return true;
      if (isElementVisibleOverlay(doc.getElementById("custom-model-menu"))) return true;
      if (isElementVisibleOverlay(doc.getElementById("engine-health-popover"))) return true;
      if (isElementVisibleOverlay(doc.getElementById("desktop-context-menu"))) return true;
      if (isElementVisibleOverlay(doc.getElementById("chat-find-bar"))) return true;
      if (isElementVisibleOverlay(doc.getElementById("msg-selection-popover"))) return true;
      if (isElementVisibleOverlay(doc.getElementById("clarification-dock"))) return true;
      const secDrawer = doc.getElementById("security-verification-drawer");
      if (secDrawer && !secDrawer.classList.contains("collapsed")) return true;
      const brDrawer = doc.getElementById("branches-drawer");
      if (brDrawer && !brDrawer.classList.contains("collapsed")) return true;
      const docDrawer = doc.getElementById("documents-drawer");
      if (docDrawer && !docDrawer.classList.contains("collapsed")) return true;
      const promptsDrawer = doc.getElementById("prompts-drawer");
      if (promptsDrawer && !promptsDrawer.classList.contains("collapsed")) return true;
      const previewDrawer = doc.getElementById("artifact-preview-drawer");
      if (previewDrawer && !previewDrawer.classList.contains("collapsed")) return true;
      if (isElementVisibleOverlay(doc.getElementById("vram-inspector-drawer"))) return true;
      if (isElementVisibleOverlay(doc.getElementById("developer-log-drawer"))) return true;
      const mcpAppDrawer = doc.getElementById("hugur-mcp-app-drawer");
      if (mcpAppDrawer && mcpAppDrawer.style && mcpAppDrawer.style.display && mcpAppDrawer.style.display !== "none") {
        return true;
      }
      if (win.innerWidth <= 900 && h.chatHistorySidebar && !h.chatHistorySidebar.classList.contains("collapsed")) {
        return true;
      }
      if (doc.querySelector(".edit-msg-textarea")) return true;
      return false;
    }

    return {
      CHAT_FIND_MAX_MATCHES,
      CHAT_FIND_REINDEX_DEBOUNCE_MS,
      chatFindState,
      getChatFindElements,
      shouldSkipChatFindElement,
      collectChatFindTextNodes,
      updateChatFindUi,
      clearChatFindHighlights,
      setActiveChatFindMatch,
      applyChatFindHighlights,
      stepChatFindMatch,
      scheduleChatFindReindex,
      stopChatFindObserver,
      startChatFindObserver,
      openChatFindBar,
      closeChatFindBar,
      focusSidebarChatSearch,
      initChatFindBar,
      isElementVisibleOverlay,
      hasOpenOverlayForEscape,
    };
  }

  let _defaultInstance = createChatFindBar(root);

  function bindHost(host) {
    _defaultInstance = createChatFindBar(host);
    return _defaultInstance;
  }

  return {
    CHAT_FIND_MAX_MATCHES,
    CHAT_FIND_REINDEX_DEBOUNCE_MS,
    isElementVisibleOverlay,
    createChatFindBar,
    bindHost,
    get chatFindState() {
      return _defaultInstance.chatFindState;
    },
    getChatFindElements: (...a) => _defaultInstance.getChatFindElements(...a),
    shouldSkipChatFindElement: (...a) => _defaultInstance.shouldSkipChatFindElement(...a),
    collectChatFindTextNodes: (...a) => _defaultInstance.collectChatFindTextNodes(...a),
    updateChatFindUi: (...a) => _defaultInstance.updateChatFindUi(...a),
    clearChatFindHighlights: (...a) => _defaultInstance.clearChatFindHighlights(...a),
    setActiveChatFindMatch: (...a) => _defaultInstance.setActiveChatFindMatch(...a),
    applyChatFindHighlights: (...a) => _defaultInstance.applyChatFindHighlights(...a),
    stepChatFindMatch: (...a) => _defaultInstance.stepChatFindMatch(...a),
    scheduleChatFindReindex: (...a) => _defaultInstance.scheduleChatFindReindex(...a),
    stopChatFindObserver: (...a) => _defaultInstance.stopChatFindObserver(...a),
    startChatFindObserver: (...a) => _defaultInstance.startChatFindObserver(...a),
    openChatFindBar: (...a) => _defaultInstance.openChatFindBar(...a),
    closeChatFindBar: (...a) => _defaultInstance.closeChatFindBar(...a),
    focusSidebarChatSearch: (...a) => _defaultInstance.focusSidebarChatSearch(...a),
    initChatFindBar: (...a) => _defaultInstance.initChatFindBar(...a),
    hasOpenOverlayForEscape: (...a) => _defaultInstance.hasOpenOverlayForEscape(...a),
  };
});
