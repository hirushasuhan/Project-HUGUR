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

  const CHAT_CONTENT_SURFACE_SELECTOR =
    ".msg-body, .compare-col-body, .compare-council-body, .council-collapsible";
  const CHAT_FIND_MAX_MATCHES = 2000;
  const CHAT_FIND_INPUT_DEBOUNCE_MS = 100;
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
    const getNodeFilter = () => h.NodeFilter || (typeof NodeFilter !== "undefined" ? NodeFilter : undefined);
    const setTimer = (fn, ms) => (typeof h.setTimeout === "function" ? h.setTimeout(fn, ms) : setTimeout(fn, ms));
    const clearTimer = (id) => (typeof h.clearTimeout === "function" ? h.clearTimeout(id) : clearTimeout(id));
    const getRaf = () =>
      typeof h.requestAnimationFrame === "function"
        ? h.requestAnimationFrame
        : typeof requestAnimationFrame === "function"
          ? requestAnimationFrame
          : null;
    const getCancelRaf = () =>
      typeof h.cancelAnimationFrame === "function"
        ? h.cancelAnimationFrame
        : typeof cancelAnimationFrame === "function"
          ? cancelAnimationFrame
          : null;
    const getCurrentTab = () => (typeof h.getCurrentTab === "function" ? h.getCurrentTab() : h.currentTab);
    const invokeApplyHighlights = (rawQuery, opts) => {
      if (typeof h.applyChatFindHighlights === "function") {
        return h.applyChatFindHighlights(rawQuery, opts);
      }
      return applyChatFindHighlights(rawQuery, opts);
    };

    const chatFindState = {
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

    function getChatFindElements() {
      const doc = getDoc();
      return {
        bar: doc ? doc.getElementById("chat-find-bar") : null,
        input: doc ? doc.getElementById("chat-find-input") : null,
        countEl: doc ? doc.getElementById("chat-find-count") : null,
        contextEl: doc ? doc.getElementById("chat-find-context") : null,
        prevBtn: doc ? doc.getElementById("btn-chat-find-prev") : null,
        nextBtn: doc ? doc.getElementById("btn-chat-find-next") : null,
        closeBtn: doc ? doc.getElementById("btn-chat-find-close") : null,
        list: doc ? doc.getElementById("messages-list") : null,
      };
    }

    function cancelPendingChatFindInput() {
      if (chatFindState.inputTimer !== null) {
        clearTimer(chatFindState.inputTimer);
        chatFindState.inputTimer = null;
      }
    }

    function cancelPendingChatFindReindex() {
      if (chatFindState.reindexTimer !== null) {
        clearTimer(chatFindState.reindexTimer);
        chatFindState.reindexTimer = null;
      }
      chatFindState.dirtyBodies.clear();
      chatFindState.needsFullReindex = false;
    }

    function cancelPendingChatFindScroll() {
      if (chatFindState.scrollRafId !== null) {
        const cancelRaf = getCancelRaf();
        if (cancelRaf) {
          cancelRaf(chatFindState.scrollRafId);
        }
        chatFindState.scrollRafId = null;
      }
    }

    function scheduleChatFindScroll(activeMark) {
      cancelPendingChatFindScroll();
      if (!activeMark || typeof activeMark.scrollIntoView !== "function") return;
      const raf = getRaf();
      if (raf) {
        chatFindState.scrollRafId = raf(() => {
          chatFindState.scrollRafId = null;
          if (activeMark.isConnected !== false && typeof activeMark.scrollIntoView === "function") {
            activeMark.scrollIntoView({ block: "center" });
          }
        });
      } else {
        activeMark.scrollIntoView({ block: "center" });
      }
    }

    function getChatContentSurfaceContainers(rootEl) {
      if (!rootEl || typeof rootEl.querySelectorAll !== "function") return [];
      const raw = Array.from(rootEl.querySelectorAll(CHAT_CONTENT_SURFACE_SELECTOR));
      if (raw.length <= 1) return raw;
      const seen = new Set(raw);
      return raw.filter((el) => {
        let cur = el.parentNode;
        while (cur && cur !== rootEl) {
          if (seen.has(cur)) return false;
          cur = cur.parentNode;
        }
        return true;
      });
    }

    function findChatFindAncestorByClass(el, className) {
      let cur = el && el.nodeType === 1 ? el : el?.parentNode;
      while (cur && cur.nodeType === 1) {
        if (cur.classList && typeof cur.classList.contains === "function" && cur.classList.contains(className)) {
          return cur;
        }
        cur = cur.parentNode;
      }
      return null;
    }

    function getChatFindMatchContextLabel(mark) {
      if (!mark) return "";
      const compareCol = findChatFindAncestorByClass(mark, "compare-column");
      const thinkingDetails = findChatFindAncestorByClass(mark, "thinking-accordion");
      const councilCollapsible = findChatFindAncestorByClass(mark, "council-collapsible");
      const councilBlock =
        findChatFindAncestorByClass(mark, "compare-council-body") ||
        findChatFindAncestorByClass(mark, "compare-council-block");

      if (compareCol) {
        let modelName =
          typeof compareCol.getAttribute === "function"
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

    function revealChatFindMatch(mark) {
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
            const colIdxAttr =
              typeof colEl.getAttribute === "function" ? colEl.getAttribute("data-col-index") : null;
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

    function collectChatFindTextNodes(rootNode, out) {
      const results = Array.isArray(out) ? out : [];
      if (!rootNode) return results;

      const doc = getDoc();
      if (doc && typeof doc.createTreeWalker === "function") {
        const NF = getNodeFilter();
        const showMask = NF ? NF.SHOW_ELEMENT | NF.SHOW_TEXT : 5;
        const FILTER_ACCEPT = NF && NF.FILTER_ACCEPT ? NF.FILTER_ACCEPT : 1;
        const FILTER_REJECT = NF && NF.FILTER_REJECT ? NF.FILTER_REJECT : 2;
        const FILTER_SKIP = NF && NF.FILTER_SKIP ? NF.FILTER_SKIP : 3;

        const walker = doc.createTreeWalker(rootNode, showMask, {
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
      let cur =
        rootNode.firstChild ||
        (rootNode.childNodes && rootNode.childNodes.length ? rootNode.childNodes[0] : null);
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
          while (cur && cur !== rootNode) {
            if (cur.nextSibling) {
              cur = cur.nextSibling;
              break;
            }
            cur = cur.parentNode;
          }
          if (!cur || cur === rootNode) break;
        }
        return results;
      }

      // Iterative index-stack fallback for minimal DOM harnesses without nextSibling
      const stack = [{ node: rootNode, index: 0 }];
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

    function updateChatFindUi() {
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

    function unwrapChatFindMarksInRoot(rootEl) {
      if (!rootEl || typeof rootEl.querySelectorAll !== "function") return;
      const marks = Array.from(rootEl.querySelectorAll("mark.chat-find-match"));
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
      const doc = getDoc();
      const bodyMatches = [];
      if (!body || !doc || remainingBudget <= 0) return bodyMatches;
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

        const frag = doc.createDocumentFragment();
        let lastEnd = 0;
        while (matchIdx !== -1 && bodyMatches.length < remainingBudget) {
          if (matchIdx > lastEnd) {
            frag.appendChild(doc.createTextNode(text.slice(lastEnd, matchIdx)));
          }
          const mark = doc.createElement("mark");
          mark.className = "chat-find-match";
          mark.textContent = text.slice(matchIdx, matchIdx + queryLen);
          frag.appendChild(mark);
          bodyMatches.push(mark);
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
      return bodyMatches;
    }

    function clearChatFindHighlights() {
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

    function setActiveChatFindMatch(index, opts) {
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

    function applyChatFindHighlights(rawQuery, opts) {
      const query = String(rawQuery || "");
      const prevIndex = chatFindState.activeIndex;
      chatFindState.query = query;
      clearChatFindHighlights();
      if (!query) {
        return 0;
      }
      if (typeof h.flushPendingHistoryRender === "function") {
        h.flushPendingHistoryRender();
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
        const nextIdx =
          opts && opts.preserveIndex && prevIndex >= 0 ? Math.min(prevIndex, matches.length - 1) : 0;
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
        return invokeApplyHighlights(query, opts);
      }
      if (!dirtyBodies || dirtyBodies.size === 0) {
        return chatFindState.matches.length;
      }

      let hasUnknownBody = chatFindState.bodyOrder.length === 0;
      for (const body of dirtyBodies) {
        if (typeof list.contains === "function" && !list.contains(body)) {
          return invokeApplyHighlights(query, opts);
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
      while (cur && cur !== list) {
        if (
          cur.nodeType === 1 &&
          cur.classList &&
          typeof cur.classList.contains === "function" &&
          (cur.classList.contains("msg-body") ||
            cur.classList.contains("compare-col-body") ||
            cur.classList.contains("compare-council-body") ||
            cur.classList.contains("council-collapsible"))
        ) {
          return cur;
        }
        cur = cur.parentNode;
      }
      return null;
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
              const nested = added.querySelectorAll(".msg-body");
              for (let k = 0; k < nested.length; k++) {
                bodies.add(nested[k]);
              }
            }
          }
        }
      }
      return { full: false, bodies };
    }

    function stepChatFindMatch(delta) {
      if (!chatFindState.matches.length) return null;
      const step = Number(delta) || 1;
      return setActiveChatFindMatch(chatFindState.activeIndex + step, { skipScroll: false });
    }

    function scheduleChatFindInput(rawQuery) {
      cancelPendingChatFindInput();
      const query = String(rawQuery || "");
      if (!query) {
        invokeApplyHighlights("", { preserveIndex: false, skipScroll: false });
        return;
      }
      chatFindState.inputTimer = setTimer(() => {
        chatFindState.inputTimer = null;
        if (!chatFindState.isOpen) return;
        const { input } = getChatFindElements();
        const currentVal = input ? input.value : query;
        invokeApplyHighlights(currentVal, { preserveIndex: false, skipScroll: false });
      }, CHAT_FIND_INPUT_DEBOUNCE_MS);
    }

    function flushPendingChatFindInput(opts) {
      if (chatFindState.inputTimer === null) return false;
      cancelPendingChatFindInput();
      const { input } = getChatFindElements();
      const currentVal = input ? input.value : "";
      if (opts && opts.backward) {
        invokeApplyHighlights(currentVal, { preserveIndex: false, skipScroll: true });
        if (chatFindState.matches.length > 0) {
          setActiveChatFindMatch(chatFindState.matches.length - 1, { skipScroll: false });
        }
      } else {
        invokeApplyHighlights(currentVal, { preserveIndex: false, skipScroll: false });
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
        clearTimer(chatFindState.reindexTimer);
      }
      chatFindState.reindexTimer = setTimer(() => {
        chatFindState.reindexTimer = null;
        const doFull = chatFindState.needsFullReindex;
        const dirty = new Set(chatFindState.dirtyBodies);
        chatFindState.needsFullReindex = false;
        chatFindState.dirtyBodies.clear();
        if (!chatFindState.isOpen || !chatFindState.query || chatFindState.isMutating) return;
        if (doFull) {
          invokeApplyHighlights(chatFindState.query, { preserveIndex: true, skipScroll: true });
        } else if (dirty.size > 0) {
          applyIncrementalChatFindHighlights(dirty, { preserveIndex: true, skipScroll: true });
        }
      }, CHAT_FIND_REINDEX_DEBOUNCE_MS);
    }

    function stopChatFindObserver() {
      cancelPendingChatFindReindex();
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
      chatFindState.observer = new MO((records) => {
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

    function initChatFindBar() {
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

    function openChatFindBar(initialQuery, opts) {
      const doc = getDoc();
      const { bar, input } = getChatFindElements();
      if (!bar || !input) return false;
      initChatFindBar();
      cancelPendingChatFindInput();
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
      invokeApplyHighlights(input.value, {
        preserveIndex: false,
        skipScroll: Boolean(opts && opts.skipScroll),
      });
      return true;
    }

    function closeChatFindBar(opts) {
      const doc = getDoc();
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
      CHAT_FIND_INPUT_DEBOUNCE_MS,
      CHAT_FIND_REINDEX_DEBOUNCE_MS,
      chatFindState,
      getChatFindElements,
      cancelPendingChatFindInput,
      cancelPendingChatFindReindex,
      cancelPendingChatFindScroll,
      scheduleChatFindScroll,
      shouldSkipChatFindElement,
      collectChatFindTextNodes,
      updateChatFindUi,
      unwrapChatFindMarksInRoot,
      highlightChatFindBody,
      clearChatFindHighlights,
      setActiveChatFindMatch,
      applyChatFindHighlights,
      applyIncrementalChatFindHighlights,
      getChatContentSurfaceContainers,
      findChatFindAncestorByClass,
      getChatFindMatchContextLabel,
      revealChatFindMatch,
      findEnclosingMsgBody,
      collectDirtyBodiesFromRecords,
      stepChatFindMatch,
      scheduleChatFindInput,
      flushPendingChatFindInput,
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
    CHAT_CONTENT_SURFACE_SELECTOR,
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
