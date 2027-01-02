// HUGUR Studio ES Module: chat/dag_branches.js
import { renderArchivedChatsModal } from "./archiving.js";
import {
  __set_editingSessionReturnSelector,
  __set_selectionAnchorId,
  buildHeuristicChatTitle,
  clearFailedBulkVaultBanner,
  editingSessionReturnSelector,
  exitChatSelectionMode,
  invalidateSavedChatTagsCache,
  isAutoTitleEnabled,
  isSessionGenerating,
  requestSessionTitleGeneration,
  saveChatSessions,
  selectedSessionIds,
  selectionAnchorId,
  syncChatHeaderTagsUi,
  syncSendButtonForActiveSession,
} from "./bulk_select.js";
import { _invalidateStreamingMarkdownAll, activeChatJobs, dispatchChatRequest, renderStreamingJobPreview } from "./dispatcher.js";
import {
  __set_editingSessionId,
  closeAllChatExportMenus,
  editingSessionId,
  patchSidebarActiveSession,
  renderChatHistorySidebar,
  stopActiveReadAloud,
} from "./folders.js";
import { abortPendingFollowupRequest, clearFollowupGhostText, getFollowUpPrefs, setComposerFollowupGhostText } from "./followups.js";
import { renderGenerationStopped, setSendButtonState, stopCurrentChatGeneration } from "./generation.js";
import {
  ACTIVE_CHAT_SESSION_KEY,
  __set_chatHistorySearchQuery,
  __set_chatSessions,
  cancelPendingChatHistorySearch,
  chatHistorySearchQuery,
  chatHistoryStore,
  chatSessions,
  ensureChatHistoryReady,
  ensureSessionMessagesLoaded,
  handleSidebarSearchBackfillUpdate,
} from "./history_db.js";
import { DEFAULT_CHAT_INFERENCE_PARAMS, normalizeChatInferenceParams, syncParamsInspectorFromSession } from "./inference_params.js";
import {
  __set_chatHistory,
  appendAssistantPlaceholder,
  appendUserMessage,
  buildStarterCardsHtml,
  chatHistory,
  resetAssistantBubbleToLoading,
  syncComposerContextBarFromMessages,
  updateAssistantError,
  updateAssistantMessage,
  updateAssistantMessageImage,
  updateAssistantTeamMessage,
  updateComposerContextBar,
  escapeHtml,
  formatMarkdown,
} from "./renderer.js";
import {
  __set__ignoreProgrammaticMessagesScroll,
  __set__programmaticMessagesScrollToken,
  __set_isMessagesListSticky,
  _programmaticMessagesScrollToken,
  _scrollMessagesListToBottom,
  btnClearChatSearch,
  chatHistorySearchInput,
  chatInput,
  currentChatTitle,
  isMessagesListSticky,
  messagesList,
} from "../client/bridge.js";
import {
  clearAllChatDrafts,
  clearChatDraft,
  flushChatDrafts,
  restoreChatDraftForSession,
  setChatDraft,
  showToast,
} from "../client/lifecycle.js";
import { callIfLoaded, ensureFeature, getLoadedFeatureModule, invokeLazyFeature } from "../core/feature_loader.js";
import { API_BASE, setStoredActivePresetId } from "../state/store.js";
import { clearChatFindHighlights } from "../ui/command_palette.js";
import { DisclosureOverlayController, RightDrawerCoordinator, hasOpenModalForDrawerEscape } from "../ui/drawers.js";
export let _historyRenderGen = 0;
export let activeDagState = {
  sessionId: null,
  activeTopicId: null,
  branches: [],
  activePath: [],
};
export let activeSessionId = null;
export let lastSentPrompt = "";


// ==========================================================================
// ConversationDAG: Branch Drawer, Version Switcher & Non-Destructive Actions
// ==========================================================================


export function resetActiveDagState(sessionId = null) {
  activeDagState = {
    sessionId,
    activeTopicId: null,
    branches: [],
    activePath: [],
  };
  renderBranchesDrawer();
}

export function toggleBranchesDrawer(forceOpen, options = {}) {
  const drawer = document.getElementById("branches-drawer");
  const btn = document.getElementById("btn-toggle-branches-drawer");
  if (!drawer) return;
  const shouldOpen = typeof forceOpen === "boolean"
    ? forceOpen
    : drawer.classList.contains("collapsed");
  const focusWasInsideDrawer = !shouldOpen && drawer.contains(document.activeElement);
  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("branches-drawer");

  if (shouldOpen) {
    if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
      RightDrawerCoordinator.beforeOpen("branches");
    } else {
      callIfLoaded("documents_drawer", "setDocumentsDrawerOpen", false, { restoreFocus: false });
    }
    if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.closeDrawer === "function") {
      window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: false });
    }
    callIfLoaded("compare", "setPromptsDrawerOpen", false, { restoreFocus: false });
  }

  if (managedByDisclosure) {
    if (shouldOpen) {
      // Ensure visibility: hidden removal is applied before focusing a descendant.
      DisclosureOverlayController.open("branches-drawer", {
        trigger: options.trigger || btn,
        focus: false,
      });
      void drawer.offsetWidth;
      const focusTarget =
        drawer.querySelector(".branch-card.active .branch-card-switch") ||
        drawer.querySelector(".branch-card .branch-card-switch") ||
        document.getElementById("btn-close-branches-drawer");
      if (focusTarget && typeof focusTarget.focus === "function") {
        focusTarget.focus();
      }
    } else {
      DisclosureOverlayController.close("branches-drawer", {
        restoreFocus: options.restoreFocus !== false && (Boolean(options.restoreFocus) || focusWasInsideDrawer),
      });
    }
    return;
  }

  drawer.classList.toggle("collapsed", !shouldOpen);
  drawer.inert = !shouldOpen;
  if (shouldOpen) {
    drawer.removeAttribute("inert");
  } else {
    drawer.setAttribute("inert", "");
  }
  drawer.setAttribute("aria-hidden", shouldOpen ? "false" : "true");

  if (btn) {
    btn.classList.toggle("active", shouldOpen);
    btn.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
  }

  if (shouldOpen) {
    callIfLoaded("documents_drawer", "setDocumentsDrawerOpen", false, { restoreFocus: false });
    callIfLoaded("presets", "closePresetEditorDrawer", { restoreFocus: false });
    if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.closeDrawer === "function") {
      window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: false });
    }
    callIfLoaded("compare", "setPromptsDrawerOpen", false, { restoreFocus: false });
    // Ensure visibility: hidden removal is applied before focusing a descendant.
    void drawer.offsetWidth;
    const focusTarget =
      drawer.querySelector(".branch-card.active .branch-card-switch") ||
      drawer.querySelector(".branch-card .branch-card-switch") ||
      document.getElementById("btn-close-branches-drawer");
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus();
    }
  } else if (options.restoreFocus !== false && (options.restoreFocus || focusWasInsideDrawer) && btn && typeof btn.focus === "function") {
    btn.focus();
  }
}

export function initBranchesDrawer() {
  const btnToggle = document.getElementById("btn-toggle-branches-drawer");
  const btnClose = document.getElementById("btn-close-branches-drawer");
  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("branches-drawer", {
      panel: "#branches-drawer",
      triggers: ["#btn-toggle-branches-drawer"],
      hiddenClass: "collapsed",
      activeClassOnTrigger: "active",
      initialFocus: (panel) =>
        panel.querySelector(".branch-card.active .branch-card-switch") ||
        panel.querySelector(".branch-card .branch-card-switch") ||
        document.getElementById("btn-close-branches-drawer"),
      restoreFocusFallback: "#btn-chat-tools",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: () => {
        if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.afterClose === "function") {
          RightDrawerCoordinator.afterClose("branches");
        }
      },
    });
  }
  if (btnToggle && !btnToggle.dataset.bound) {
    btnToggle.dataset.bound = "1";
    btnToggle.addEventListener("click", () => {
      callIfLoaded("hardware_fit", "closeChatToolsMenu", { restoreFocus: false });
      toggleBranchesDrawer(undefined, { trigger: btnToggle });
      if (activeSessionId && !document.getElementById("branches-drawer")?.classList.contains("collapsed")) {
        fetchAndHydrateSessionDag(activeSessionId, { updateBranchesOnly: true });
      }
    });
  }
  if (btnClose && !btnClose.dataset.bound) {
    btnClose.dataset.bound = "1";
    btnClose.addEventListener("click", () => toggleBranchesDrawer(false, { restoreFocus: true }));
  }
  if (
    typeof DisclosureOverlayController === "undefined" &&
    !document.documentElement.dataset.branchesDrawerEscBound
  ) {
    document.documentElement.dataset.branchesDrawerEscBound = "1";
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const drawer = document.getElementById("branches-drawer");
      if (!drawer || drawer.classList.contains("collapsed")) return;
      const hasOpenModal = typeof hasOpenModalForDrawerEscape === "function"
        ? hasOpenModalForDrawerEscape()
        : Boolean(document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'));
      if (hasOpenModal) return;
      e.preventDefault();
      toggleBranchesDrawer(false, { restoreFocus: true });
    });
  }
  renderBranchesDrawer();
}

export function renderBranchesDrawer(options = {}) {
  const badge = document.getElementById("branches-count-badge");
  const pillLabel = document.getElementById("branches-pill-label");
  const toggleBtn = document.getElementById("btn-toggle-branches-drawer");
  const subtitle = document.getElementById("branches-drawer-subtitle");
  const listEl = document.getElementById("branches-drawer-list");
  const drawer = document.getElementById("branches-drawer");
  const branches = Array.isArray(activeDagState.branches) ? activeDagState.branches : [];
  const count = branches.length;
  const countWord = count === 1 ? "branch" : "branches";

  const activeBranch =
    branches.find((b) => b.topic_id === activeDagState.activeTopicId || b.status === "active") ||
    branches[0] ||
    null;

  if (badge) badge.textContent = String(count);
  if (count > 0 && activeBranch) {
    const activeLabel = activeBranch.label || "Untitled Branch";
    if (pillLabel) pillLabel.textContent = activeLabel;
    if (toggleBtn) {
      toggleBtn.title = `Active branch: ${activeLabel} (${count} ${countWord}) — Toggle conversation branches drawer`;
      toggleBtn.setAttribute(
        "aria-label",
        `Branches ${count} (active: ${activeLabel})`
      );
    }
  } else {
    if (pillLabel) pillLabel.textContent = "Branches";
    if (toggleBtn) {
      toggleBtn.title = "Toggle conversation branches drawer";
      toggleBtn.setAttribute("aria-label", "Branches 0");
    }
  }
  callIfLoaded("hardware_fit", "syncChatToolsBadge");
  if (subtitle) {
    subtitle.textContent = `Conversation branches · ${count} ${countWord}`;
  }
  if (!listEl) return;

  const drawerIsOpen = drawer && !drawer.classList.contains("collapsed") && !drawer.inert;
  const activeEl = document.activeElement;
  const focusWasOnCard =
    Boolean(options.restoreDrawerFocus) ||
    (drawerIsOpen && activeEl && activeEl !== listEl && listEl.contains(activeEl));
  const focusedCard =
    activeEl && listEl.contains(activeEl) ? activeEl.closest(".branch-card") : null;
  const focusedTopicId =
    options.preferredTopicId ||
    (focusedCard ? focusedCard.getAttribute("data-topic-id") : null);
  const focusedIndex =
    typeof options.preferredIndex === "number"
      ? options.preferredIndex
      : focusedCard
        ? Array.from(listEl.querySelectorAll(".branch-card")).indexOf(focusedCard)
        : -1;

  if (count === 0) {
    listEl.innerHTML = `<div class="branches-drawer-empty">No conversation branches yet. Send a message or fork any turn to create a branch.</div>`;
    if (focusWasOnCard) {
      document.getElementById("btn-close-branches-drawer")?.focus();
    }
    return;
  }

  const labelByTopicId = new Map();
  branches.forEach((b) => {
    if (b && b.topic_id) {
      labelByTopicId.set(b.topic_id, b.label || "Untitled Branch");
    }
  });

  const isSoleBranch = count <= 1;

  listEl.innerHTML = "";
  branches.forEach((b, cardIndex) => {
    const isActive = b.topic_id === activeDagState.activeTopicId || b.status === "active";
    const turnCount = Number(b.turn_count || 0);
    const branchLabel = b.label || "Untitled Branch";

    const card = document.createElement("div");
    card.className = `branch-card${isActive ? " active" : ""}`;
    card.setAttribute("data-topic-id", b.topic_id || "");

    const head = document.createElement("div");
    head.className = "branch-card-head";

    const switchBtn = document.createElement("button");
    switchBtn.type = "button";
    switchBtn.className = "branch-card-switch";
    switchBtn.setAttribute("data-topic-id", b.topic_id || "");
    switchBtn.setAttribute("aria-current", isActive ? "true" : "false");

    const labelSpan = document.createElement("span");
    labelSpan.className = "branch-card-label";
    labelSpan.textContent = branchLabel;
    labelSpan.title = branchLabel;
    switchBtn.appendChild(labelSpan);

    if (isActive) {
      const activeBadge = document.createElement("span");
      activeBadge.className = "branch-status-badge";
      activeBadge.textContent = "Active";
      switchBtn.appendChild(activeBadge);
    }

    switchBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!b.topic_id) return;
      switchDagBranch({ topic_id: b.topic_id });
    });

    const actions = document.createElement("div");
    actions.className = "branch-card-actions";

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "branch-card-action-btn branch-card-rename";
    renameBtn.title = "Rename branch";
    renameBtn.setAttribute("aria-label", `Rename branch ${branchLabel}`);
    renameBtn.innerHTML = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>`;
    renameBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!b.topic_id) return;
      renameDagBranch(b.topic_id, branchLabel, { cardIndex });
    });

    const deleteBtn = document.createElement("button");
    deleteBtn.type = "button";
    deleteBtn.className = "branch-card-action-btn branch-card-delete";
    deleteBtn.disabled = isSoleBranch;
    deleteBtn.title = isSoleBranch
      ? "Cannot delete the only remaining branch"
      : "Delete branch";
    deleteBtn.setAttribute(
      "aria-label",
      isSoleBranch
        ? `Cannot delete ${branchLabel}: only remaining branch`
        : `Delete branch ${branchLabel}`
    );
    deleteBtn.innerHTML = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path><path d="M10 11v6"></path><path d="M14 11v6"></path><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"></path></svg>`;
    deleteBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (isSoleBranch || !b.topic_id) return;
      deleteDagBranch(b.topic_id, branchLabel, { cardIndex });
    });

    actions.appendChild(renameBtn);
    actions.appendChild(deleteBtn);

    head.appendChild(switchBtn);
    head.appendChild(actions);

    const meta = document.createElement("div");
    meta.className = "branch-card-meta";

    const lineageSpan = document.createElement("span");
    lineageSpan.className = "branch-card-lineage";
    const parentLabel = b.parent_topic_id ? labelByTopicId.get(b.parent_topic_id) : null;
    const lineageText = b.parent_topic_id
      ? parentLabel
        ? `Forked from ${parentLabel}`
        : "Forked branch"
      : "Main thread";
    lineageSpan.textContent = lineageText;
    lineageSpan.title = lineageText;

    const turnsSpan = document.createElement("span");
    turnsSpan.className = "branch-card-turns";
    turnsSpan.textContent = `${turnCount} ${turnCount === 1 ? "turn" : "turns"}`;

    meta.appendChild(lineageSpan);
    meta.appendChild(turnsSpan);

    const summary = document.createElement("p");
    summary.className = "branch-card-summary";
    summary.textContent = b.summary || "No summary recorded yet.";

    card.appendChild(head);
    card.appendChild(meta);
    card.appendChild(summary);

    card.addEventListener("click", (e) => {
      if (e.target.closest(".branch-card-actions") || e.target.closest(".branch-card-switch")) {
        return;
      }
      if (!b.topic_id) return;
      switchDagBranch({ topic_id: b.topic_id });
    });

    listEl.appendChild(card);
  });

  if (focusWasOnCard && drawerIsOpen) {
    const newCards = Array.from(listEl.querySelectorAll(".branch-card"));
    const matchingCard = focusedTopicId
      ? newCards.find((el) => el.getAttribute("data-topic-id") === focusedTopicId)
      : null;
    const nextCard =
      !matchingCard && focusedIndex >= 0 && newCards.length > 0
        ? newCards[Math.min(focusedIndex, newCards.length - 1)]
        : null;
    const restored =
      matchingCard?.querySelector(".branch-card-switch") ||
      nextCard?.querySelector(".branch-card-switch") ||
      listEl.querySelector(".branch-card.active .branch-card-switch") ||
      listEl.querySelector(".branch-card .branch-card-switch") ||
      document.getElementById("btn-close-branches-drawer");
    if (restored && typeof restored.focus === "function") {
      restored.focus();
    }
  }
}

export function renderDagVersionSwitcherHtml(turnMeta) {
  if (!turnMeta || Number(turnMeta.sibling_count || 1) <= 1) return "";
  const idx = Number(turnMeta.sibling_index || 0);
  const count = Number(turnMeta.sibling_count || 1);
  return `
    <span class="msg-version-switcher" data-turn-id="${escapeHtml(turnMeta.turn_id || "")}" title="Switch between sibling versions">
      <button type="button" class="btn-version-nav btn-version-prev" ${idx <= 0 ? "disabled" : ""} title="Previous version" aria-label="Previous version">&lt;</button>
      <span class="msg-version-label">${idx + 1} / ${count}</span>
      <button type="button" class="btn-version-nav btn-version-next" ${idx >= count - 1 ? "disabled" : ""} title="Next version" aria-label="Next version">&gt;</button>
    </span>
  `;
}

export function bindVersionSwitcher(rootEl, turnMeta) {
  if (!rootEl || !turnMeta || Number(turnMeta.sibling_count || 1) <= 1) return;
  const switcher = rootEl.querySelector(".msg-version-switcher");
  if (!switcher) return;
  const idx = Number(turnMeta.sibling_index || 0);
  const siblingIds = Array.isArray(turnMeta.sibling_ids) ? turnMeta.sibling_ids : [];
  const btnPrev = switcher.querySelector(".btn-version-prev");
  const btnNext = switcher.querySelector(".btn-version-next");
  if (btnPrev && idx > 0 && siblingIds[idx - 1]) {
    btnPrev.addEventListener("click", (e) => {
      e.stopPropagation();
      switchDagBranch({ turn_id: siblingIds[idx - 1] });
    });
  }
  if (btnNext && idx < siblingIds.length - 1 && siblingIds[idx + 1]) {
    btnNext.addEventListener("click", (e) => {
      e.stopPropagation();
      switchDagBranch({ turn_id: siblingIds[idx + 1] });
    });
  }
}

export function buildTurnSiblingSig(turnMeta) {
  if (!turnMeta) return "";
  const idx = Number(turnMeta.sibling_index || 0);
  const count = Number(turnMeta.sibling_count || 1);
  const ids = Array.isArray(turnMeta.sibling_ids)
    ? turnMeta.sibling_ids
    : (turnMeta.turn_id ? [turnMeta.turn_id] : []);
  return `${idx}:${count}:${ids.join(",")}`;
}

export function applyTurnMetaAttributes(msgEl, turnMeta) {
  if (!msgEl || !turnMeta) return;
  if (turnMeta.turn_id) {
    msgEl.setAttribute("data-turn-id", turnMeta.turn_id);
  }
  msgEl.setAttribute("data-parent-turn-id", turnMeta.parent_turn_id || "");
  msgEl.setAttribute("data-edited", turnMeta.edited ? "true" : "false");
  msgEl.setAttribute("data-sibling-sig", buildTurnSiblingSig(turnMeta));
}

export function patchMessageNodeTurnMeta(msgEl, turnMeta) {
  if (!msgEl || !turnMeta) return;
  const prevSig = msgEl.getAttribute("data-sibling-sig") || "";
  const nextSig = buildTurnSiblingSig(turnMeta);
  applyTurnMetaAttributes(msgEl, turnMeta);

  const existingSwitcher = msgEl.querySelector(".msg-version-switcher");
  const needsSwitcher = Number(turnMeta.sibling_count || 1) > 1;
  if (prevSig === nextSig && Boolean(existingSwitcher) === needsSwitcher) {
    return;
  }

  if (existingSwitcher) {
    existingSwitcher.remove();
  }
  if (!needsSwitcher) return;

  const switcherHtml = renderDagVersionSwitcherHtml(turnMeta).trim();
  if (!switcherHtml) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = switcherHtml;
  const newSwitcher = tmp.firstElementChild;
  if (!newSwitcher) return;

  if (msgEl.classList.contains("user")) {
    const header = msgEl.querySelector(".msg-header");
    const actions = header?.querySelector(".msg-actions");
    if (header) {
      if (actions) {
        header.insertBefore(newSwitcher, actions);
      } else {
        header.appendChild(newSwitcher);
      }
      bindVersionSwitcher(msgEl, turnMeta);
    }
  } else {
    const footer = msgEl.querySelector(".msg-footer-actions");
    if (footer) {
      footer.insertBefore(newSwitcher, footer.firstChild);
      bindVersionSwitcher(footer, turnMeta);
    }
  }
}

export function extractTurnMetaFromDagPath(dagPath, turnId, fallbackRole = "assistant", fallbackParentId = null) {
  if (Array.isArray(dagPath) && dagPath.length > 0) {
    let matched = null;
    if (turnId) {
      matched = dagPath.find((n) => n && n.turn_id === turnId) || null;
    }
    if (!matched && fallbackRole) {
      for (let i = dagPath.length - 1; i >= 0; i--) {
        if (dagPath[i] && dagPath[i].role === fallbackRole) {
          matched = dagPath[i];
          break;
        }
      }
    }
    if (matched) {
      return {
        turn_id: matched.turn_id,
        parent_turn_id: matched.parent_turn_id || null,
        topic_id: matched.topic_id || "",
        sibling_index: Number(matched.sibling_index || 0),
        sibling_count: Number(matched.sibling_count || 1),
        sibling_ids: Array.isArray(matched.sibling_ids) ? matched.sibling_ids : [matched.turn_id],
        edited: !!matched.edited,
      };
    }
  }
  if (turnId) {
    return {
      turn_id: turnId,
      parent_turn_id: fallbackParentId || null,
      topic_id: activeDagState.activeTopicId || "",
      sibling_index: 0,
      sibling_count: 1,
      sibling_ids: [turnId],
      edited: false,
    };
  }
  return null;
}

export function syncLocalSessionFromDagPath(sessionId, activePath, options = {}) {
  const session = chatSessions.find((s) => s.id === sessionId);
  if (!session || !Array.isArray(activePath)) return false;
  const oldMessages = Array.isArray(session.messages) ? session.messages : [];
  const oldByTurnId = new Map();
  const oldByRoleText = new Map();
  oldMessages.forEach((m) => {
    if (m && m.turn_id) oldByTurnId.set(m.turn_id, m);
    if (m && m.role && m.text) oldByRoleText.set(`${m.role}::${m.text}`, m);
  });

  let lastUserPrompt = "";
  let changed = oldMessages.length !== activePath.length;
  const nextMessages = activePath.map((node, idx) => {
    const prev = oldByTurnId.get(node.turn_id) || oldByRoleText.get(`${node.role}::${node.content}`) || {};
    if (node.role === "user") {
      lastUserPrompt = node.content || "";
    }
    const siblingIds = Array.isArray(node.sibling_ids) ? node.sibling_ids : [node.turn_id];
    const nextRec = {
      ...prev,
      role: node.role,
      text: node.content || "",
      turn_id: node.turn_id,
      parent_turn_id: node.parent_turn_id || null,
      topic_id: node.topic_id || "",
      edited: !!node.edited,
      sibling_index: node.sibling_index || 0,
      sibling_count: node.sibling_count || 1,
      sibling_ids: siblingIds,
      userPrompt: node.role === "assistant" ? (lastUserPrompt || prev.userPrompt || "") : undefined,
      timestamp: prev.timestamp || new Date((node.created_at || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };
    if (!changed) {
      const cur = oldMessages[idx];
      const curSibs = Array.isArray(cur?.sibling_ids) ? cur.sibling_ids : [];
      if (
        !cur ||
        cur.role !== nextRec.role ||
        cur.text !== nextRec.text ||
        cur.turn_id !== nextRec.turn_id ||
        (cur.parent_turn_id || null) !== nextRec.parent_turn_id ||
        (cur.topic_id || "") !== nextRec.topic_id ||
        !!cur.edited !== nextRec.edited ||
        Number(cur.sibling_index || 0) !== Number(nextRec.sibling_index || 0) ||
        Number(cur.sibling_count || 1) !== Number(nextRec.sibling_count || 1) ||
        curSibs.length !== siblingIds.length ||
        curSibs.some((id, sIdx) => id !== siblingIds[sIdx])
      ) {
        changed = true;
      }
    }
    return nextRec;
  });
  session.messages = nextMessages;
  session._messagesLoaded = true;
  if (changed || options.forceSave) {
    const _saveSessions =
      typeof navigator !== "undefined" &&
      navigator.webdriver === true &&
      typeof globalThis.saveChatSessions === "function"
        ? globalThis.saveChatSessions
        : saveChatSessions;
    _saveSessions(sessionId);
    return true;
  }
  return false;
}

const _compareHydrationStateBySession = new Map();

export function applyDagTreeToUi(sessionId, dagData, options = {}) {
  if (!dagData || activeSessionId !== sessionId) return;
  activeDagState = {
    sessionId,
    activeTopicId: dagData.active_topic_id || null,
    branches: Array.isArray(dagData.branches) ? dagData.branches : [],
    activePath: Array.isArray(dagData.active_path) ? dagData.active_path : [],
  };
  renderBranchesDrawer();

  if (options.updateBranchesOnly) return;

  const ongoingJob = Array.from(activeChatJobs.values()).find((j) => j.targetSessionId === sessionId);
  if (ongoingJob) return;

  const hasBackendTurns =
    activeDagState.activePath.length > 0 ||
    Boolean(dagData.has_turns) ||
    Number(dagData.turn_count || 0) > 0 ||
    Object.keys(dagData.turns || {}).length > 0;
  const session = chatSessions.find((s) => s.id === sessionId);
  if (!hasBackendTurns && session && Array.isArray(session.messages) && session.messages.length > 0 && !options.forceEmpty) {
    // Keep localStorage fallback if backend has no persisted turns yet
    return;
  }

  syncLocalSessionFromDagPath(sessionId, activeDagState.activePath, { forceSave: !!options.forceSave });

  const renderedSessionId = messagesList.getAttribute("data-session-id") || "";
  const isCrossSessionDom = Boolean(renderedSessionId && renderedSessionId !== sessionId);
  messagesList.setAttribute("data-session-id", sessionId || "");

  if (activeDagState.activePath.length === 0) {
    if (typeof _cancelPendingHistoryRender === "function") {
      _cancelPendingHistoryRender();
    }
    const existingNonWelcome = messagesList.querySelectorAll(".message:not(.welcome)");
    const hasWelcome = !!messagesList.querySelector(".message.welcome");
    if (isCrossSessionDom || existingNonWelcome.length > 0 || !hasWelcome) {
      if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
        window.HugurOpenUIHost.unmountContainer(messagesList);
      }
      messagesList.innerHTML = `
        <div class="message assistant welcome">
          <div class="msg-header">
            <span class="avatar-badge">HUGUR</span>
            <span class="msg-author">HUGUR AI Assistant</span>
            <span class="msg-time">Just now</span>
          </div>
          <div class="msg-body">
            <p>Hello! I am your native <strong>HUGUR AI</strong> companion.</p>
            <p>I can solve complex coding problems, manage project files, orchestrate an autonomous 7-role AI engineering team, verify claims against real-time web knowledge, and synthesize images.</p>
          </div>
        </div>
      `;
    }
    __set_chatHistory([]);
    setSendButtonState("idle");
    updateComposerContextBar(null);
    return;
  }

  if (isCrossSessionDom) {
    if (typeof _cancelPendingHistoryRender === "function") {
      _cancelPendingHistoryRender();
    }
  } else if (typeof _stopPendingHistoryChunkPrepend === "function") {
    _stopPendingHistoryChunkPrepend();
  }

  // Remove welcome placeholder if transitioning from empty state to active turns
  messagesList.querySelectorAll(".message.welcome").forEach((el) => el.remove());

  const hydratedSession = chatSessions.find((s) => s.id === sessionId);
  const metaByTurnId = new Map();
  (hydratedSession?.messages || []).forEach((m) => {
    if (m && m.turn_id) metaByTurnId.set(m.turn_id, m);
  });

  const existingNodes = Array.from(messagesList.children).filter(
    (el) => el.classList && el.classList.contains("message") && !el.classList.contains("welcome")
  );
  const activePath = activeDagState.activePath;

  const hasCompareNodes = activePath.some(
    (n) => n && n.role === "assistant" && Boolean(n.compare_group_id)
  );
  if (hasCompareNodes && typeof getLoadedFeatureModule === "function" && !getLoadedFeatureModule("compare") && !options._compareHydrationRetried) {
    const _cmpMap =
      typeof _compareHydrationStateBySession !== "undefined" && _compareHydrationStateBySession instanceof Map
        ? _compareHydrationStateBySession
        : (applyDagTreeToUi._compareHydrationStateBySession || (applyDagTreeToUi._compareHydrationStateBySession = new Map()));
    const _cmpKey = String(sessionId || "__default__");
    let _cmpState = _cmpMap.get(_cmpKey);
    if (!_cmpState) {
      if (_cmpMap.size >= 64) {
        const oldestKey = _cmpMap.keys().next().value;
        if (oldestKey !== undefined) _cmpMap.delete(oldestKey);
      }
      _cmpState = { failures: 0, inFlight: false, circuitOpen: false };
      _cmpMap.set(_cmpKey, _cmpState);
    }
    const MAX_COMPARE_HYDRATION_FAILURES = 3;
    if (!_cmpState.inFlight && _cmpState.failures < MAX_COMPARE_HYDRATION_FAILURES) {
      _cmpState.inFlight = true;
      console.warn("[dag_branches] Compare turns detected before compare feature loaded; loading compare module to re-hydrate.");
      ensureFeature("compare")
        .then(() => {
          _cmpState.failures = 0;
          _cmpState.inFlight = false;
          _cmpState.circuitOpen = false;
          if (activeSessionId === sessionId) {
            applyDagTreeToUi(sessionId, dagData, {
              ...options,
              forceSave: false,
              _compareHydrationRetried: true,
            });
          }
        })
        .catch((err) => {
          _cmpState.inFlight = false;
          _cmpState.failures += 1;
          if (_cmpState.failures >= MAX_COMPARE_HYDRATION_FAILURES && !_cmpState.circuitOpen) {
            _cmpState.circuitOpen = true;
            console.warn(
              `[dag_branches] Compare feature failed to load ${_cmpState.failures} times for session "${_cmpKey}"; pausing automatic compare hydration retries.`,
              err
            );
          } else {
            console.warn("[dag_branches] Failed to lazy-load compare feature for DAG hydration:", err);
          }
        });
    }
  }

  const buildNodeTurnMeta = (node) => ({
    turn_id: node.turn_id,
    parent_turn_id: node.parent_turn_id || null,
    topic_id: node.topic_id || "",
    sibling_index: Number(node.sibling_index || 0),
    sibling_count: Number(node.sibling_count || 1),
    sibling_ids: Array.isArray(node.sibling_ids) ? node.sibling_ids : [node.turn_id],
    edited: !!node.edited,
  });

  // Match shared prefix in place to preserve DOM nodes and mounted OpenUI hosts.
  // Never reuse existing DOM nodes if messagesList was rendered for a different session.
  const activeEditContainers = !isCrossSessionDom
    ? messagesList.querySelectorAll(".user-msg-edit-container, .assistant-msg-edit-container")
    : [];
  let activeEditMessageEls = null;
  if (activeEditContainers.length > 0) {
    activeEditMessageEls = new Set();
    for (let i = 0; i < activeEditContainers.length; i++) {
      const msgHost = activeEditContainers[i].closest(".message");
      if (msgHost) activeEditMessageEls.add(msgHost);
    }
  }
  let prefixLen = 0;
  while (!isCrossSessionDom && prefixLen < existingNodes.length && prefixLen < activePath.length) {
    const el = existingNodes[prefixLen];
    const node = activePath[prefixLen];
    const elRole = el.classList.contains("user") ? "user" : (el.classList.contains("assistant") ? "assistant" : "");
    if (elRole !== node.role) break;
    if (el.getAttribute("data-needs-rebind") === "true") break;
    if (activeEditMessageEls && activeEditMessageEls.has(el)) break;

    const elTurnId = el.getAttribute("data-turn-id") || "";
    if (elTurnId && node.turn_id && elTurnId !== node.turn_id) break;

    const _compareMod = getLoadedFeatureModule("compare");
    const compareSibsForCheck = typeof _compareMod?.getCompareSiblingsForDagNode === "function"
      ? _compareMod.getCompareSiblingsForDagNode(node, dagData.turns)
      : [];
    const isCompareNode = compareSibsForCheck.length >= 2;
    const isCompareEl = el.classList.contains("compare-turn-message");
    if (isCompareNode !== isCompareEl) break;
    if (isCompareNode) {
      const mergedCheck = _compareMod.getMergedCouncilSiblingForDagNode(node, dagData.turns);
      const expectedCompareSig = `${node.compare_group_id || ""}|${node.turn_id || ""}|${compareSibsForCheck.map((s) => s.turn_id).join(",")}|${mergedCheck ? mergedCheck.turn_id : ""}`;
      if ((el.getAttribute("data-compare-sig") || "") !== expectedCompareSig) break;
      prefixLen++;
      continue;
    }

    const nodeContent = String(node.content || "");
    const elContent = elRole === "user"
      ? (el.getAttribute("data-raw-prompt") ?? "")
      : (el.getAttribute("data-raw-content") ?? "");
    const isCompletedBotMatch = !!(options.completedBotMsgId && el.id === options.completedBotMsgId);
    if (!isCompletedBotMatch && elContent !== nodeContent) break;

    const turnMeta = buildNodeTurnMeta(node);
    const needsMetaPatch =
      elTurnId !== String(turnMeta.turn_id || "") ||
      (el.getAttribute("data-parent-turn-id") || "") !== String(turnMeta.parent_turn_id || "") ||
      (el.getAttribute("data-edited") === "true") !== !!turnMeta.edited ||
      (el.getAttribute("data-sibling-sig") || "") !== buildTurnSiblingSig(turnMeta);

    if (needsMetaPatch) {
      patchMessageNodeTurnMeta(el, turnMeta);
    }
    prefixLen++;
  }

  let didMutateDom = false;

  // Unmount OpenUI and remove divergent suffix nodes
  if (prefixLen < existingNodes.length) {
    didMutateDom = true;
    const canUnmount = !!(window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function");
    for (let i = prefixLen; i < existingNodes.length; i++) {
      const removedEl = existingNodes[i];
      if (canUnmount) {
        window.HugurOpenUIHost.unmountContainer(removedEl);
      }
      removedEl.remove();
    }
  }

  // Batch-render any new suffix nodes into a single DocumentFragment commit
  if (prefixLen < activePath.length) {
    didMutateDom = true;
    let lastUserPrompt = "";
    for (let i = 0; i < prefixLen; i++) {
      if (activePath[i].role === "user") {
        lastUserPrompt = activePath[i].content || "";
      }
    }

    const frag = document.createDocumentFragment();
    for (let i = prefixLen; i < activePath.length; i++) {
      const node = activePath[i];
      const localMeta = metaByTurnId.get(node.turn_id) || {};
      const turnMeta = buildNodeTurnMeta(node);

      if (node.role === "user") {
        lastUserPrompt = node.content || "";
        appendUserMessage(node.content || "", localMeta.attachments || [], turnMeta, {
          container: frag,
          skipScroll: true,
        });
      } else if (node.role === "assistant") {
        const _compareMod = getLoadedFeatureModule("compare");
        const compareSibs = typeof _compareMod?.getCompareSiblingsForDagNode === "function"
          ? _compareMod.getCompareSiblingsForDagNode(node, dagData.turns)
          : [];
        if (compareSibs.length >= 2) {
          const mergedCouncilNode = _compareMod.getMergedCouncilSiblingForDagNode(node, dagData.turns);
          const compareEl = _compareMod.renderHydratedCompareTurnCard({
            activeNode: node,
            siblings: compareSibs,
            mergedCouncilNode,
            userPrompt: lastUserPrompt || localMeta.userPrompt || "",
            sessionId,
            metaByTurnId,
          });
          frag.appendChild(compareEl);
          continue;
        }
        const botId = "dag-msg-" + (node.turn_id || Math.random().toString(36).substring(2, 8));
        const botEl = appendAssistantPlaceholder(botId, !!localMeta.is_team, {
          container: frag,
          skipScroll: true,
        });
        if (localMeta.is_image) {
          updateAssistantMessageImage(botId, localMeta.image_url, node.content || localMeta.text, localMeta.model, localMeta.filename, {
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
            rawContent: node.content || localMeta.text || "",
          });
        } else if (localMeta.is_team && localMeta.teamData) {
          updateAssistantTeamMessage(botId, localMeta.teamData, lastUserPrompt || localMeta.userPrompt || "", {
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
            rawContent: node.content || localMeta.text || "",
          });
        } else {
          updateAssistantMessage(
            botId,
            node.content || "",
            localMeta.factcheck || null,
            localMeta.grounding || [],
            lastUserPrompt || localMeta.userPrompt || "",
            localMeta.thinking || "",
            {
              visual_data: localMeta.visual_data || null,
              pending_confirmation: localMeta.pending_confirmation || null,
              pending_mcp_confirmation: localMeta.pending_mcp_confirmation || null,
              mcp_confirmation_resolution: localMeta.mcp_confirmation_resolution || null,
              workflow_worthy: localMeta.workflow_worthy,
              applied_skills: localMeta.applied_skills,
              summoned_agents: localMeta.summoned_agents,
              learned_skill: localMeta.learned_skill,
              document_citations: localMeta.document_citations || [],
              rag_meta: localMeta.rag_meta || null,
              openui_state: localMeta.openui_state || null,
              inference_telemetry: localMeta.inference_telemetry || null,
              context_telemetry: localMeta.context_telemetry || null,
              finish_reason: localMeta.finish_reason || (localMeta.inference_telemetry && localMeta.inference_telemetry.finish_reason) || null,
              structured_output: !!localMeta.structured_output,
              response_format: localMeta.response_format || null,
              sessionMsgRef: localMeta,
              sessionId,
              turnMeta,
              msgEl: botEl,
              skipScroll: true,
            }
          );
        }
      }
    }
    messagesList.appendChild(frag);
  }

  __set_chatHistory([]);
  for (let i = 0; i < activePath.length; i++) {
    const node = activePath[i];
    if (node.role === "user" || node.role === "assistant") {
      chatHistory.push({ role: node.role, content: node.content || "" });
    }
  }

  syncComposerContextBarFromMessages(hydratedSession?.messages || []);
  setSendButtonState("idle");
  if (didMutateDom && messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

export async function fetchAndHydrateSessionDag(sessionId, options = {}) {
  if (!sessionId) return null;
  try {
    const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(sessionId)}/dag`);
    if (!res.ok) return null;
    const data = await res.json();
    if (data && data.success) {
      applyDagTreeToUi(sessionId, data, options);
      return data;
    }
  } catch (err) {
    console.debug("Session DAG hydration skipped (using localStorage fallback):", err);
  }
  return null;
}

export async function switchDagBranch({ topic_id = "", turn_id = "" } = {}) {
  if (!activeSessionId) return;
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before switching branches", "info");
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/branches/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...(topic_id ? { topic_id } : {}),
        ...(turn_id ? { turn_id } : {}),
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to switch branch", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
  } catch (err) {
    showToast(`Branch switch error: ${err.message}`, "error");
  }
}

export async function forkFromTurnId(turnId, previewText = "") {
  if (!activeSessionId || !turnId) {
    showToast("Save or reload this turn before forking a branch", "info");
    return;
  }
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before forking", "info");
    return;
  }
  const cleanPreview = String(previewText || "").replace(/\s+/g, " ").trim().slice(0, 36);
  const defaultLabel = cleanPreview ? `Fork: ${cleanPreview}` : "Forked Branch";
  const label = await invokeLazyFeature("trust_drawer", "showPaiPrompt", {
    title: "Fork Conversation Branch",
    badge: "Conversation Branch",
    message: "Create a new branch rooted at this turn without modifying the original thread.",
    placeholder: "Branch label (e.g., Index Optimization)",
    defaultValue: defaultLabel,
    confirmText: "Create Fork",
    cancelText: "Cancel",
  });
  if (label === null) return;

  try {
    const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/branches/fork`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ turn_id: turnId, label: String(label || "").trim() || defaultLabel }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to fork branch", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
    toggleBranchesDrawer(true);
    showToast(`Forked branch "${data.branch?.label || label}"`, "success");
  } catch (err) {
    showToast(`Fork failed: ${err.message}`, "error");
  }
}

export async function cloneOrSplitChatSession(sourceSessionId, options = {}) {
  if (typeof ensureChatHistoryReady === "function") {
    await ensureChatHistoryReady();
  }
  const sourceSession = Array.isArray(chatSessions)
    ? chatSessions.find((s) => s && s.id === sourceSessionId)
    : null;
  if (!sourceSession) return null;

  if (typeof isSessionGenerating === "function" && isSessionGenerating(sourceSession.id)) {
    showToast("Please wait or stop current generation before cloning or splitting", "info");
    return null;
  }

  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  if (typeof ensureSessionMessagesLoaded === "function") {
    await ensureSessionMessagesLoaded(sourceSession);
  }

  const opts = options && typeof options === "object" ? options : {};
  let upToTurnId = String(opts.upToTurnId || "").trim() || null;
  const hasExplicitIndex = typeof opts.upToMessageIndex === "number" && Number.isFinite(opts.upToMessageIndex);
  const explicitSessionMsgId =
    String(
      opts.sessionMsgId ||
      (opts.sessionMsgRef && opts.sessionMsgRef.id) ||
      (opts.messageEl && typeof opts.messageEl.getAttribute === "function"
        ? opts.messageEl.getAttribute("data-session-msg-id")
        : "") ||
      (opts.messageEl && opts.messageEl.dataset ? opts.messageEl.dataset.sessionMsgId : "") ||
      ""
    ).trim() || null;
  const isSplit = Boolean(
    opts.mode === "split" ||
    upToTurnId ||
    hasExplicitIndex ||
    explicitSessionMsgId ||
    opts.messageEl ||
    opts.sessionMsgRef
  );

  const baseTitle = String(sourceSession.title || "Conversation").trim() || "Conversation";
  const defaultTitle =
    typeof opts.title === "string" && opts.title.trim()
      ? opts.title.trim()
      : `${baseTitle} (${isSplit ? "Split" : "Copy"})`;

  const sourceMsgs = Array.isArray(sourceSession.messages) ? sourceSession.messages : [];
  const cloneMsgRecord = (msg) => {
    try {
      return JSON.parse(JSON.stringify(msg));
    } catch {
      return { ...msg };
    }
  };

  let resolvedLocalIdx = -1;
  if (isSplit) {
    if (hasExplicitIndex && sourceMsgs.length > 0) {
      resolvedLocalIdx = Math.max(0, Math.min(sourceMsgs.length - 1, Math.floor(opts.upToMessageIndex)));
    }
    if (resolvedLocalIdx < 0 && upToTurnId) {
      resolvedLocalIdx = sourceMsgs.findIndex((m) => m && String(m.turn_id || "").trim() === upToTurnId);
    }
    if (resolvedLocalIdx < 0 && opts.sessionMsgRef) {
      resolvedLocalIdx = sourceMsgs.indexOf(opts.sessionMsgRef);
    }
    if (resolvedLocalIdx < 0 && explicitSessionMsgId) {
      resolvedLocalIdx = sourceMsgs.findIndex((m) => m && String(m.id || "").trim() === explicitSessionMsgId);
    }
    if (!upToTurnId && resolvedLocalIdx >= 0) {
      const recoveredTurnId = String(sourceMsgs[resolvedLocalIdx]?.turn_id || "").trim();
      if (recoveredTurnId) {
        upToTurnId = recoveredTurnId;
      }
    }
    if (!upToTurnId && resolvedLocalIdx < 0) {
      showToast("Unable to split from this message yet. Wait for it to finish syncing and try again.", "error");
      return null;
    }
  }

  let newId = null;
  let newTitle = defaultTitle;
  let clonedMessages = null;
  let useLocalFallback = Boolean(sourceSession.ephemeral) || (isSplit && !upToTurnId);

  if (!useLocalFallback) {
    try {
      const payload = {
        title: defaultTitle,
        mode: isSplit ? "split" : "clone",
      };
      if (upToTurnId) {
        payload.up_to_turn_id = upToTurnId;
      }
      const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(sourceSession.id)}/clone`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data && data.success && data.session && data.session.id) {
        newId = String(data.session.id);
        newTitle = String(data.session.title || defaultTitle).trim() || defaultTitle;
        const localByTurnId = new Map();
        const localById = new Map();
        for (const sm of sourceMsgs) {
          if (!sm || typeof sm !== "object") continue;
          const smTid = String(sm.turn_id || "").trim();
          if (smTid && !localByTurnId.has(smTid)) {
            localByTurnId.set(smTid, sm);
          }
          const smId = String(sm.id || "").trim();
          if (smId && !localById.has(smId)) {
            localById.set(smId, sm);
          }
        }
        const backendMsgs = Array.isArray(data.session.messages) ? data.session.messages : [];
        clonedMessages = backendMsgs.map((bm) => {
          const rec = cloneMsgRecord(bm);
          const srcTid = String(rec.source_turn_id || "").trim();
          const bmTid = String(rec.turn_id || "").trim();
          const bmId = String(rec.id || "").trim();
          const matchingLocal =
            (srcTid ? localByTurnId.get(srcTid) : null) ||
            (bmTid ? localByTurnId.get(bmTid) : null) ||
            (bmId ? localById.get(bmId) : null) ||
            null;
          if (matchingLocal && typeof matchingLocal === "object" && matchingLocal.role === rec.role) {
            if (rec.attachments === undefined && Array.isArray(matchingLocal.attachments)) {
              rec.attachments = cloneMsgRecord(matchingLocal.attachments);
            }
          }
          return rec;
        });
      } else if (res.status === 404) {
        // Source session or turn exists only in client IndexedDB; fall back to local slicing.
        useLocalFallback = true;
      } else {
        showToast(data.error || `Failed to ${isSplit ? "split" : "clone"} conversation`, "error");
        return null;
      }
    } catch (err) {
      console.debug("[ChatClone] Bridge unavailable; falling back to local IndexedDB clone:", err);
      useLocalFallback = true;
    }
  }

  if (useLocalFallback) {
    let endIdx = sourceMsgs.length - 1;
    if (isSplit) {
      if (resolvedLocalIdx < 0) {
        showToast("Unable to split from this message yet. Wait for it to finish syncing and try again.", "error");
        return null;
      }
      endIdx = resolvedLocalIdx;
    }
    const sliced = endIdx >= 0 ? sourceMsgs.slice(0, endIdx + 1) : [];
    clonedMessages = sliced.map((m) => cloneMsgRecord(m));
    newId = "session_" + Date.now() + "_" + Math.random().toString(36).substring(2, 6);
  }

  const nowIso = new Date().toISOString();
  const clonedInferenceParams =
    typeof normalizeChatInferenceParams === "function"
      ? normalizeChatInferenceParams(sourceSession.inferenceParams)
      : sourceSession.inferenceParams && typeof sourceSession.inferenceParams === "object"
        ? cloneMsgRecord(sourceSession.inferenceParams)
        : {
            custom_system_prompt: "",
            temperature: 0.3,
            top_p: 0.9,
            max_tokens: null,
            num_ctx: null,
          };

  const preservedAttachmentCount = Array.isArray(clonedMessages)
    ? clonedMessages.reduce(
        (sum, m) => sum + (m && Array.isArray(m.attachments) ? m.attachments.length : 0),
        0
      )
    : 0;
  const splitOrigin = isSplit
    ? {
        sourceSessionId: sourceSession.id,
        sourceTitle: baseTitle,
        messageCount: Array.isArray(clonedMessages) ? clonedMessages.length : 0,
        attachmentCount: preservedAttachmentCount,
        historySource: useLocalFallback ? "local" : "synced",
        dismissed: false,
      }
    : null;

  const newSession = {
    id: newId,
    title: newTitle,
    createdAt: nowIso,
    updatedAt: nowIso,
    pinned: false,
    titleEdited: true,
    archived: false,
    archivedAt: null,
    messageCount: Array.isArray(clonedMessages) ? clonedMessages.length : 0,
    searchText: "",
    searchIndexed: false,
    ephemeral: false,
    folderId: sourceSession.folderId ?? null,
    tags: Array.isArray(sourceSession.tags) ? [...sourceSession.tags] : [],
    messages: Array.isArray(clonedMessages) ? clonedMessages : [],
    _messagesLoaded: true,
    presetId: sourceSession.presetId || "",
    inferenceParams: clonedInferenceParams,
    ...(splitOrigin ? { splitOrigin } : {}),
  };

  chatSessions.unshift(newSession);
  await saveChatSessions(newSession.id, { immediate: true });
  await switchChatSession(newSession.id, { skipTempConfirm: Boolean(sourceSession.ephemeral) });
  showToast(
    isSplit ? "Split conversation into new chat" : "Cloned conversation into new chat",
    "success"
  );
  return newSession;
}

export async function renameDagBranch(topicId, currentLabel = "", options = {}) {
  if (!activeSessionId || !topicId) return;
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before renaming a branch", "info");
    return;
  }
  const newLabel = await invokeLazyFeature("trust_drawer", "showPaiPrompt", {
    title: "Rename Branch",
    badge: "Conversation Branch",
    message: "Enter a new label for this conversation branch.",
    placeholder: "Branch label (e.g., Index Optimization)",
    defaultValue: currentLabel || "",
    confirmText: "Rename",
    cancelText: "Cancel",
  });
  if (newLabel === null) return;
  const trimmed = String(newLabel || "").trim();
  if (!trimmed) {
    showToast("Branch label cannot be empty", "error");
    return;
  }
  if (trimmed === String(currentLabel || "").trim()) return;

  try {
    const res = await fetch(
      `${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/branches/${encodeURIComponent(topicId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label: trimmed }),
      }
    );
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to rename branch", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { updateBranchesOnly: true });
    renderBranchesDrawer({
      restoreDrawerFocus: true,
      preferredTopicId: topicId,
      preferredIndex: options.cardIndex,
    });
    showToast(`Renamed branch to "${data.branch?.label || trimmed}"`, "success");
  } catch (err) {
    showToast(`Branch rename failed: ${err.message}`, "error");
  }
}

export async function deleteDagBranch(topicId, branchLabel = "", options = {}) {
  if (!activeSessionId || !topicId) return;
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before deleting a branch", "info");
    return;
  }
  if (!Array.isArray(activeDagState.branches) || activeDagState.branches.length <= 1) {
    showToast("Cannot delete the only remaining branch", "info");
    return;
  }
  const displayLabel = branchLabel || "Untitled Branch";
  const ok = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
    title: "Delete Branch",
    badge: "Conversation Branch",
    badgeTone: "danger",
    message: `Delete branch "${displayLabel}"? Turns unique to this branch will be removed, while shared parent turns and child branches will be preserved.`,
    confirmText: "Delete",
    cancelText: "Cancel",
  });
  if (!ok) return;

  try {
    const res = await fetch(
      `${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/branches/${encodeURIComponent(topicId)}`,
      {
        method: "DELETE",
      }
    );
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to delete branch", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
    renderBranchesDrawer({
      restoreDrawerFocus: true,
      preferredIndex: typeof options.cardIndex === "number" ? options.cardIndex : 0,
    });
    showToast(`Deleted branch "${displayLabel}"`, "success");
  } catch (err) {
    showToast(`Branch delete failed: ${err.message}`, "error");
  }
}

export async function deleteTurnId(turnId, msgEl = null) {
  if (!activeSessionId) return;
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before deleting", "info");
    return;
  }
  const ok = await invokeLazyFeature("trust_drawer", "showPaiConfirm", {
    title: "Delete Message",
    badge: "Single Turn",
    badgeTone: "danger",
    message: "Delete only this message? Subsequent turns in the conversation will be preserved and re-linked.",
    confirmText: "Delete",
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;

  if (!turnId) {
    // Offline/localStorage-only fallback if turn was never persisted to backend DAG
    if (msgEl) {
      const idx = Array.from(messagesList.querySelectorAll(".message:not(.welcome)")).indexOf(msgEl);
      msgEl.remove();
      const ses = chatSessions.find((s) => s.id === activeSessionId);
      if (ses && Array.isArray(ses.messages) && idx >= 0 && idx < ses.messages.length) {
        ses.messages.splice(idx, 1);
        saveChatSessions(activeSessionId);
      }
      if (idx >= 0 && idx < chatHistory.length) {
        chatHistory.splice(idx, 1);
      }
    }
    return;
  }

  try {
    const res = await fetch(
      `${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/turns/${encodeURIComponent(turnId)}`,
      { method: "DELETE" }
    );
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to delete message", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
    showToast("Message deleted", "info");
  } catch (err) {
    showToast(`Delete failed: ${err.message}`, "error");
  }
}

export function enterAssistantMessageEditMode(msgEl, currentText, extra = {}) {
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before editing", "info");
    return;
  }
  const bodyEl = msgEl?.querySelector(".msg-body");
  if (!bodyEl || bodyEl.querySelector(".assistant-msg-edit-container")) return;

  const turnId = msgEl.getAttribute("data-turn-id") || (extra?.turnMeta?.turn_id) || "";
  const originalHtml = bodyEl.innerHTML;
  const rawText = msgEl.getAttribute("data-raw-content") || currentText || "";

  bodyEl.innerHTML = `
    <div class="assistant-msg-edit-container">
      <textarea class="edit-msg-textarea" rows="5" placeholder="Edit assistant response...">${escapeHtml(rawText)}</textarea>
      <div class="edit-msg-footer">
        <span class="edit-shortcut-hint">Esc to cancel • Ctrl+Enter to save</span>
        <div class="edit-btn-group">
          <button type="button" class="btn-edit-cancel">Cancel</button>
          <button type="button" class="btn-edit-submit">Save</button>
        </div>
      </div>
    </div>
  `;

  const textarea = bodyEl.querySelector(".edit-msg-textarea");
  const btnCancel = bodyEl.querySelector(".btn-edit-cancel");
  const btnSubmit = bodyEl.querySelector(".btn-edit-submit");

  if (textarea) {
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    textarea.style.height = "auto";
    textarea.style.height = Math.max(96, textarea.scrollHeight) + "px";
    textarea.addEventListener("input", () => {
      textarea.style.height = "auto";
      textarea.style.height = Math.max(96, textarea.scrollHeight) + "px";
    });
  }

  function cancelEdit() {
    bodyEl.innerHTML = originalHtml;
    msgEl.setAttribute("data-needs-rebind", "true");
    const curSes = chatSessions.find((s) => s.id === activeSessionId);
    if (activeDagState.sessionId === activeSessionId && activeDagState.activePath.length > 0) {
      applyDagTreeToUi(activeSessionId, {
        active_topic_id: activeDagState.activeTopicId,
        branches: activeDagState.branches,
        active_path: activeDagState.activePath,
      });
    } else if (curSes) {
      loadSessionMessages(curSes);
    }
  }

  async function saveEdit() {
    const newText = (textarea?.value || "").trim();
    if (!newText) {
      showToast("Assistant response cannot be empty", "warning");
      return;
    }
    if (btnSubmit) btnSubmit.disabled = true;

    if (turnId && activeSessionId) {
      try {
        const res = await fetch(
          `${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/turns/${encodeURIComponent(turnId)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ content: newText }),
          }
        );
        const data = await res.json();
        if (!res.ok || !data.success) {
          if (btnSubmit) btnSubmit.disabled = false;
          showToast(data.error || "Failed to save edited reply", "error");
          return;
        }
        applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
        showToast("Assistant reply updated", "success");
        return;
      } catch (err) {
        if (btnSubmit) btnSubmit.disabled = false;
        showToast(`Edit failed: ${err.message}`, "error");
        return;
      }
    }

    // Fallback when turn is only in local client storage
    if (extra && extra.sessionMsgRef) {
      extra.sessionMsgRef.text = newText;
      saveChatSessions((extra && extra.sessionId) || activeSessionId);
    }
    const idx = Array.from(messagesList.querySelectorAll(".message:not(.welcome)")).indexOf(msgEl);
    if (idx >= 0 && idx < chatHistory.length) {
      chatHistory[idx] = { role: "assistant", content: newText };
    }
    const curSes = chatSessions.find((s) => s.id === activeSessionId);
    if (curSes) loadSessionMessages(curSes);
  }

  btnCancel?.addEventListener("click", cancelEdit);
  btnSubmit?.addEventListener("click", saveEdit);
  textarea?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      cancelEdit();
    } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      saveEdit();
    }
  });
}

export function regenerateAssistantMessage(msgEl, promptForRetry, opts = {}) {
  if (isSessionGenerating(activeSessionId)) {
    stopCurrentChatGeneration();
  }
  const parentUserTurnId = msgEl?.getAttribute("data-parent-turn-id") || "";
  if (!parentUserTurnId) {
    Promise.resolve(
      invokeLazyFeature("updater_controller", "regeneratePrompt", promptForRetry, {
        botMsgId: msgEl?.id || "",
        sessionMsgRef: opts?.sessionMsgRef || null,
        sessionMsgId: msgEl?.dataset?.sessionMsgId || "",
      })
    ).catch((err) => {
      console.warn("[dag_branches] Failed to invoke regeneratePrompt:", err);
    });
    return;
  }

  // Visually clear this assistant message and any downstream messages for the new sibling reply
  const canUnmount = !!(window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function");
  let cur = msgEl;
  while (cur) {
    const next = cur.nextElementSibling;
    if (canUnmount) {
      window.HugurOpenUIHost.unmountContainer(cur);
    }
    cur.remove();
    cur = next;
  }

  const isTeam = false;
  const botMsgId = "msg-" + Date.now();
  appendAssistantPlaceholder(botMsgId, isTeam);

  const userMsgRecord = {
    role: "user",
    text: promptForRetry,
    turn_id: parentUserTurnId,
    timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };

  lastSentPrompt = promptForRetry;
  dispatchChatRequest(promptForRetry, botMsgId, [], userMsgRecord, isTeam, {
    parentTurnId: parentUserTurnId,
    hasExplicitParent: true,
    topicId: activeDagState.activeTopicId || "",
    regenerate: true,
  });
}

export function clearChatHistorySearch(rerender = true) {
  cancelPendingChatHistorySearch();
  if (
    typeof chatHistoryStore !== "undefined" &&
    typeof chatHistoryStore.unsubscribeSearchBackfill === "function" &&
    typeof handleSidebarSearchBackfillUpdate === "function"
  ) {
    chatHistoryStore.unsubscribeSearchBackfill(handleSidebarSearchBackfillUpdate);
  }
  const hadActiveQuery = Boolean((chatHistorySearchQuery || "").trim());
  __set_chatHistorySearchQuery("");
  if (chatHistorySearchInput) {
    chatHistorySearchInput.value = "";
  }
  btnClearChatSearch?.classList.add("hidden");
  if (rerender) {
    renderChatHistorySidebar({ announceSearch: hadActiveQuery });
  }
}

export const TEMP_CHAT_DEFAULT_KEY = "pai_temp_chat_default";

export function isTemporaryChatDefaultEnabled() {
  try {
    return localStorage.getItem(TEMP_CHAT_DEFAULT_KEY) === "true";
  } catch {
    return false;
  }
}

export function isTemporaryChatUrlParamEnabled() {
  try {
    if (typeof window === "undefined" || !window.location) return false;
    const params = new URLSearchParams(window.location.search || "");
    return String(params.get("temporary-chat") || "").toLowerCase() === "true";
  } catch {
    return false;
  }
}

export function isTemporarySession(sessionOrId) {
  if (!sessionOrId) return false;
  if (typeof sessionOrId === "object") {
    return Boolean(sessionOrId.ephemeral);
  }
  const found = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === sessionOrId) : null;
  return Boolean(found && found.ephemeral);
}

export function syncTemporaryChatUi(sessionOverride = null) {
  const ses = sessionOverride || (Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null);
  const isTemp = Boolean(ses && ses.ephemeral);
  const banner = document.getElementById("temporary-chat-banner");
  const btnHeaderToggle = document.getElementById("btn-toggle-temp-chat");
  const btnSidebarTemp = document.getElementById("btn-new-temp-chat");

  if (banner) {
    banner.classList.toggle("hidden", !isTemp);
  }
  if (btnHeaderToggle) {
    btnHeaderToggle.setAttribute("aria-pressed", isTemp ? "true" : "false");
    btnHeaderToggle.classList.toggle("is-active", isTemp);
  }
  if (btnSidebarTemp) {
    btnSidebarTemp.classList.toggle("is-active", isTemp);
  }
  if (currentChatTitle && ses) {
    currentChatTitle.textContent = isTemp ? (ses.title || "Temporary Chat") : (ses.title || "New Conversation");
  }
  callIfLoaded("hardware_fit", "syncChatOptionsUI");
}

export function syncArchivedChatUi(sessionOverride = null) {
  const ses = sessionOverride || (Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null);
  const isArchived = Boolean(ses && !ses.ephemeral && ses.archived);
  const banner = document.getElementById("archived-chat-banner");
  const restoreBtn = document.getElementById("btn-restore-archived-chat");

  if (!banner) {
    if (restoreBtn) {
      restoreBtn.disabled = !isArchived;
    }
    return;
  }

  const a11y = typeof window !== "undefined" && window.HugurA11y ? window.HugurA11y : null;

  if (!isArchived) {
    if (banner.dataset) banner.dataset.announcedArchivedSessionId = "";
    if (a11y && typeof a11y.hideBanner === "function") {
      a11y.hideBanner(banner, {
        fallbacks: ["#messages-list"],
        disableControls: restoreBtn ? [restoreBtn] : [],
      });
    } else {
      const active = typeof document !== "undefined" ? document.activeElement : null;
      if (active && (active === banner || (typeof banner.contains === "function" && banner.contains(active)))) {
        const input = document.getElementById("chat-input");
        if (input && !input.disabled && typeof input.focus === "function") {
          input.focus();
        }
      }
      banner.classList.add("hidden");
      if (restoreBtn) {
        restoreBtn.disabled = true;
      }
    }
    return;
  }

  const sessionKey = String(ses && ses.id ? ses.id : "__archived__");
  const wasHidden = banner.classList.contains("hidden");
  const isNewArchivedSession = !banner.dataset || banner.dataset.announcedArchivedSessionId !== sessionKey;
  const copyEl = typeof banner.querySelector === "function" ? banner.querySelector(".archived-chat-banner-copy") : null;
  const noticeText =
    (copyEl && copyEl.textContent && copyEl.textContent.replace(/\s+/g, " ").trim()) ||
    "Archived Chat. Hidden from Saved Chats. Sending a reply restores this chat.";

  if (a11y && typeof a11y.syncBannerVisibility === "function") {
    a11y.syncBannerVisibility(banner, true, {
      disableControls: restoreBtn ? [restoreBtn] : [],
      announce: wasHidden || isNewArchivedSession ? noticeText : "",
      announceWhenVisible: isNewArchivedSession,
    });
  } else {
    banner.classList.remove("hidden");
    if (restoreBtn) {
      restoreBtn.disabled = false;
    }
    if ((wasHidden || isNewArchivedSession) && a11y && typeof a11y.announceStatus === "function") {
      a11y.announceStatus(noticeText);
    }
  }
  if (banner.dataset) {
    banner.dataset.announcedArchivedSessionId = sessionKey;
  }
}

export function syncSplitOriginUi(sessionOverride = null) {
  const ses = sessionOverride || (Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null);
  const origin = ses && ses.splitOrigin && typeof ses.splitOrigin === "object" ? ses.splitOrigin : null;
  const shouldShow = Boolean(origin && !origin.dismissed);
  const banner = document.getElementById("split-origin-banner");
  if (!banner) return;

  banner.classList.toggle("hidden", !shouldShow);
  if (!shouldShow) return;

  const textEl = document.getElementById("split-origin-banner-text");
  const badgeEl = document.getElementById("split-origin-banner-badge");
  const viewSourceBtn = document.getElementById("btn-split-origin-view-source");

  const sourceTitle = String(origin.sourceTitle || "Conversation").trim() || "Conversation";
  const msgCount = Number.isFinite(Number(origin.messageCount)) ? Math.max(0, Math.floor(Number(origin.messageCount))) : 0;
  const attCount = Number.isFinite(Number(origin.attachmentCount)) ? Math.max(0, Math.floor(Number(origin.attachmentCount))) : 0;

  if (textEl) {
    textEl.textContent = "";
    textEl.appendChild(document.createTextNode("Split from "));
    const strongTitle = document.createElement("strong");
    strongTitle.className = "split-origin-banner-title";
    strongTitle.textContent = sourceTitle;
    textEl.appendChild(strongTitle);
    const msgLabel = msgCount === 1 ? "message" : "messages";
    let suffix = ` \u00b7 ${msgCount} ${msgLabel}`;
    if (attCount > 0) {
      const attLabel = attCount === 1 ? "attachment" : "attachments";
      suffix += ` \u00b7 ${attCount} ${attLabel} preserved`;
    }
    textEl.appendChild(document.createTextNode(suffix));
  }

  if (badgeEl) {
    badgeEl.textContent = origin.historySource === "synced" ? "Synced History" : "Local History";
  }

  if (viewSourceBtn) {
    const sourceId = String(origin.sourceSessionId || "").trim();
    const hasSource = Boolean(
      sourceId &&
      Array.isArray(chatSessions) &&
      chatSessions.some((s) => s && s.id === sourceId)
    );
    viewSourceBtn.classList.toggle("hidden", !hasSource);
    viewSourceBtn.dataset.sourceSessionId = hasSource ? sourceId : "";
  }
}

export function discardTemporarySession(sessionId) {
  if (!sessionId || !Array.isArray(chatSessions)) return;
  const idx = chatSessions.findIndex((s) => s && s.id === sessionId && s.ephemeral);
  if (idx >= 0) {
    chatSessions.splice(idx, 1);
    if (typeof fetch === "function" && typeof API_BASE !== "undefined") {
      fetch(`${API_BASE}/api/chat/sessions/ephemeral/close`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId }),
      }).catch(() => {});
    }
  }
}

export async function confirmLeaveTemporaryChatIfNeeded() {
  const activeSes = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null;
  if (!activeSes || !activeSes.ephemeral) return true;
  const hasMessages = Array.isArray(activeSes.messages) && activeSes.messages.length > 0;
  if (!hasMessages) return true;
  const confirmOpts = {
    title: "Leave Temporary Chat?",
    badge: "Unsaved",
    badgeTone: "warning",
    message: "This temporary chat is not saved to history or memory. Leaving now will discard its messages unless you click Save Chat first.",
    confirmText: "Discard & Leave",
    cancelText: "Stay",
    danger: true,
  };
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      if (typeof invokeLazyFeature === "function") {
        const result = await invokeLazyFeature("trust_drawer", "showPaiConfirm", confirmOpts);
        if (typeof result === "boolean") return result;
      } else if (typeof globalThis.showPaiConfirm === "function") {
        return Boolean(await globalThis.showPaiConfirm(confirmOpts));
      }
    } catch (err) {
      console.warn(
        `[dag_branches] Failed to load leave-temporary-chat confirmation dialog (attempt ${attempt + 1}/2):`,
        err
      );
    }
  }
  // Intentionally fail closed: returning false protects unsaved temporary chat
  // messages from silent data loss if trust_drawer fails to load, while offering
  // an explicit "Force Leave" recovery action in the toast so users are never trapped.
  if (typeof showToast === "function") {
    const sessionIdToDiscard = activeSes.id;
    showToast(
      "Could not open leave confirmation dialog. Stayed in temporary chat to protect unsaved messages. Click Save Chat to keep them or Force Leave to discard.",
      "error",
      "Temporary Chat",
      null,
      {
        actionLabel: "Force Leave",
        onAction: () => {
          discardTemporarySession(sessionIdToDiscard);
          const saved = Array.isArray(chatSessions) ? chatSessions.filter((s) => s && !s.ephemeral) : [];
          if (saved.length > 0 && typeof switchChatSession === "function") {
            void switchChatSession(saved[0].id, { skipTempConfirm: true });
          } else if (typeof createNewChatSession === "function") {
            createNewChatSession(true, { ephemeral: false });
          }
        },
      }
    );
  }
  return false;
}

export function createNewTemporaryChatSession(render = true) {
  return createNewChatSession(render, { ephemeral: true });
}

export async function toggleTemporaryChatMode() {
  const activeSes = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null;
  if (activeSes && activeSes.ephemeral) {
    if (!(await confirmLeaveTemporaryChatIfNeeded())) return;
    discardTemporarySession(activeSes.id);
    const saved = chatSessions.filter((s) => s && !s.ephemeral);
    if (saved.length > 0) {
      await switchChatSession(saved[0].id, { skipTempConfirm: true });
    } else {
      createNewChatSession(true, { ephemeral: false });
    }
    return;
  }
  createNewTemporaryChatSession(true);
}

export async function promoteTemporaryChatSession() {
  const ses = Array.isArray(chatSessions) ? chatSessions.find((s) => s && s.id === activeSessionId) : null;
  if (!ses || !ses.ephemeral) return false;

  const saveBtn = document.getElementById("btn-save-temp-chat");
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = "Saving...";
  }
  try {
    const messagesPayload = Array.isArray(ses.messages) ? ses.messages.map((m) => ({ ...m })) : [];
    const res = await fetch(`${API_BASE}/api/chat/sessions/promote`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: ses.id,
        title: ses.title || "",
        created_at: ses.createdAt || new Date().toISOString(),
        updated_at: new Date().toISOString(),
        messages: messagesPayload,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }

    ses.ephemeral = false;
    if (data.title && (!ses.titleEdited || ses.title === "Temporary Chat")) {
      ses.title = data.title;
    } else if (ses.title === "Temporary Chat") {
      const firstUser = messagesPayload.find((m) => m && m.role === "user" && String(m.text || "").trim());
      if (firstUser) {
        ses.title = buildHeuristicChatTitle(firstUser.text, 60, "New Conversation");
      } else {
        ses.title = "New Conversation";
      }
    }
    ses.updatedAt = new Date().toISOString();
    await saveChatSessions(ses.id, { immediate: true });
    syncTemporaryChatUi(ses);
    renderChatHistorySidebar();
    if (!ses.titleEdited && isAutoTitleEnabled() && messagesPayload.some((m) => m && m.role === "user" && String(m.text || "").trim())) {
      Promise.resolve(requestSessionTitleGeneration(ses.id, { force: false })).catch(() => {});
    }
    if (typeof showToast === "function") {
      showToast("Temporary chat promoted and saved to history.", "success", "Chat Saved");
    }
    return true;
  } catch (err) {
    console.warn("Failed to promote temporary chat:", err);
    if (typeof showToast === "function") {
      showToast(`Could not save temporary chat: ${err.message || "Unknown error"}`, "error", "Save Failed");
    }
    return false;
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = "Save Chat";
    }
  }
}

export function createNewChatSession(render = true) {
  const opts = arguments.length > 1 && arguments[1] && typeof arguments[1] === "object" ? arguments[1] : {};
  const isEphemeral = typeof opts.ephemeral === "boolean"
    ? opts.ephemeral
    : (typeof isTemporaryChatDefaultEnabled === "function" ? isTemporaryChatDefaultEnabled() : false);
  const activeIsTemp = typeof isTemporarySession === "function" && isTemporarySession(activeSessionId);
  if (activeSessionId && chatInput && !activeIsTemp) {
    setChatDraft(activeSessionId, chatInput.value);
  }
  if (typeof flushChatDrafts === "function") flushChatDrafts();
  const newId = (isEphemeral ? "temp_session_" : "session_") + Date.now() + "_" + Math.random().toString(36).substring(2, 6);
  const defaultTitle = isEphemeral ? "Temporary Chat" : "New Conversation";
  const newSession = {
    id: newId,
    title: defaultTitle,
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    pinned: false,
    titleEdited: false,
    archived: false,
    archivedAt: null,
    messageCount: 0,
    searchText: "",
    searchIndexed: true,
    ephemeral: isEphemeral,
    folderId: null,
    tags: [],
    messages: [],
    _messagesLoaded: true,
    presetId: "",
    inferenceParams:
      typeof normalizeChatInferenceParams === "function"
        ? normalizeChatInferenceParams(DEFAULT_CHAT_INFERENCE_PARAMS)
        : {
            custom_system_prompt: "",
            temperature: 0.3,
            top_p: 0.9,
            max_tokens: null,
            num_ctx: null,
          },
  };
  chatSessions.unshift(newSession);
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  activeSessionId = newId;
  if (!isEphemeral) {
    saveChatSessions(newId);
  }
  if (typeof syncParamsInspectorFromSession === "function") {
    syncParamsInspectorFromSession(newSession);
  }
  if (typeof getLoadedFeatureModule === "function") {
    const presetsMod = getLoadedFeatureModule("presets");
    if (presetsMod && typeof presetsMod.syncPresetFromSession === "function") {
      presetsMod.syncPresetFromSession(newSession);
    } else if (typeof setStoredActivePresetId === "function") {
      setStoredActivePresetId(
        newSession && typeof newSession.presetId === "string" ? newSession.presetId.trim() : ""
      );
    }
  } else if (typeof globalThis.syncPresetFromSession === "function") {
    globalThis.syncPresetFromSession(newSession);
  }
  if (typeof syncChatHeaderTagsUi === "function") {
    syncChatHeaderTagsUi(newSession);
  }
  if (typeof restoreChatDraftForSession === "function") {
    if (isEphemeral && chatInput) {
      chatInput.value = "";
    } else {
      restoreChatDraftForSession(newId);
    }
  }

  __set_chatHistory([]);
  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(messagesList);
  }
  messagesList.setAttribute("data-session-id", newId);
  messagesList.innerHTML = `
    <div class="message assistant welcome">
      <div class="msg-header">
        <span class="avatar-badge">HUGUR</span>
        <span class="msg-author">HUGUR Studio Assistant</span>
        <span class="msg-time">Just now</span>
      </div>
      <div class="msg-body">
        <p>Hello! I am your native <strong>HUGUR Studio</strong> companion.</p>
        <p>I can solve complex coding problems, manage project files, orchestrate an autonomous 7-role AI engineering team, verify claims against real-time web knowledge, and synthesize images.</p>
      </div>
    </div>
    ${typeof buildStarterCardsHtml === "function" ? buildStarterCardsHtml() : ""}
  `;

  if (currentChatTitle) {
    currentChatTitle.textContent = defaultTitle;
  }
  if (typeof syncTemporaryChatUi === "function") {
    syncTemporaryChatUi(newSession);
  }
  if (typeof syncArchivedChatUi === "function") {
    syncArchivedChatUi(newSession);
  }
  if (typeof syncSplitOriginUi === "function") {
    syncSplitOriginUi(newSession);
  }
  resetActiveDagState(newId);

  if (render) {
    renderChatHistorySidebar();
    chatInput?.focus();
  }
  syncSendButtonForActiveSession();
}

export function generateChatMessageId(prefix = "msg") {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).substring(2, 8)}`;
}

export function ensureMessageId(record) {
  if (!record || typeof record !== "object") return "";
  if (!record.id) {
    record.id = generateChatMessageId(record.role === "user" ? "umsg" : "amsg");
  }
  return record.id;
}

export function isErrorAssistantRecord(record) {
  if (!record || record.role !== "assistant") return false;
  if (record.status === "error") return true;
  if (typeof record.text === "string") {
    const trimmed = record.text.trim();
    if (/^(?:Error:|Server connection error:)/i.test(trimmed)) {
      return true;
    }
  }
  return false;
}

export function buildAssistantVersionSnapshot(src = {}, fallbackTimestamp = "") {
  return {
    text: typeof src.text === "string" ? src.text : (typeof src.response === "string" ? src.response : ""),
    thinking: src.thinking || "",
    grounding: Array.isArray(src.grounding) ? src.grounding : (src.grounding || null),
    factcheck: src.factcheck || null,
    is_image: !!src.is_image,
    image_url: src.image_url || null,
    model: src.model || null,
    filename: src.filename || null,
    is_team: !!src.is_team,
    teamData: src.teamData || (src.is_team ? src : null),
    visual_data: src.visual_data || null,
    applied_skills: Array.isArray(src.applied_skills) ? src.applied_skills : [],
    summoned_agents: Array.isArray(src.summoned_agents) ? src.summoned_agents : [],
    learned_skill: src.learned_skill || null,
    workflow_worthy: !!src.workflow_worthy,
    openui_profile: src.openui_profile || "off",
    openui_state: src.openui_state || null,
    pending_confirmation: src.pending_confirmation || null,
    pending_mcp_confirmation: src.pending_mcp_confirmation || null,
    mcp_confirmation_resolution: src.mcp_confirmation_resolution || null,
    pending_question: src.pending_question || null,
    auto_saved_memory: src.auto_saved_memory || null,
    council_result: src.council_result || null,
    desktop_steps: src.desktop_steps || null,
    tool_trace: src.tool_trace || null,
    requires_pc_control: !!src.requires_pc_control,
    deep_think_used: !!src.deep_think_used,
    thought_graph_mermaid: src.thought_graph_mermaid || null,
    context_budget: src.context_budget || null,
    document_citations: Array.isArray(src.document_citations) ? src.document_citations : [],
    rag_meta: src.rag_meta || null,
    inference_telemetry: src.inference_telemetry || null,
    context_telemetry: src.context_telemetry || null,
    structured_output: !!src.structured_output,
    response_format: src.response_format || null,
    follow_ups: Array.isArray(src.follow_ups) ? src.follow_ups : [],
    timestamp: src.timestamp || fallbackTimestamp || new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
}

export function syncRecordTopLevelFromVersion(record, version) {
  if (!record || !version) return;
  record.text = version.text || "";
  record.thinking = version.thinking || "";
  record.grounding = version.grounding || null;
  record.factcheck = version.factcheck || null;
  record.is_image = !!version.is_image;
  record.image_url = version.image_url || null;
  record.model = version.model || record.model || null;
  record.filename = version.filename || null;
  record.is_team = !!version.is_team;
  record.teamData = version.teamData || null;
  record.visual_data = version.visual_data || null;
  record.applied_skills = Array.isArray(version.applied_skills) ? version.applied_skills : [];
  record.summoned_agents = Array.isArray(version.summoned_agents) ? version.summoned_agents : [];
  record.learned_skill = version.learned_skill || null;
  record.workflow_worthy = !!version.workflow_worthy;
  record.openui_profile = version.openui_profile || "off";
  record.openui_state = version.openui_state || null;
  record.pending_confirmation = version.pending_confirmation || null;
  record.pending_mcp_confirmation = version.pending_mcp_confirmation || null;
  record.mcp_confirmation_resolution = version.mcp_confirmation_resolution || null;
  record.document_citations = Array.isArray(version.document_citations) ? version.document_citations : [];
  record.rag_meta = version.rag_meta || null;
  record.inference_telemetry = version.inference_telemetry || null;
  record.context_telemetry = version.context_telemetry || null;
  record.structured_output = !!version.structured_output;
  record.response_format = version.response_format || null;
  record.follow_ups = Array.isArray(version.follow_ups) ? version.follow_ups : (Array.isArray(record.follow_ups) ? record.follow_ups : []);
  record.timestamp = version.timestamp || record.timestamp;
}

export function normalizeAssistantVersions(record) {
  if (!record || record.role !== "assistant") return record;
  ensureMessageId(record);
  if (isErrorAssistantRecord(record)) {
    return record;
  }
  if (Array.isArray(record.versions) && record.versions.length > 0) {
    let idx = Number.isInteger(record.activeVersionIndex) ? record.activeVersionIndex : (record.versions.length - 1);
    if (idx < 0) idx = 0;
    if (idx >= record.versions.length) idx = record.versions.length - 1;
    record.activeVersionIndex = idx;
    syncRecordTopLevelFromVersion(record, record.versions[idx]);
  }
  return record;
}

export function getActiveAssistantVersion(record) {
  if (!record || record.role !== "assistant") return null;
  if (Array.isArray(record.versions) && record.versions.length > 0) {
    let idx = Number.isInteger(record.activeVersionIndex) ? record.activeVersionIndex : (record.versions.length - 1);
    if (idx < 0) idx = 0;
    if (idx >= record.versions.length) idx = record.versions.length - 1;
    return record.versions[idx];
  }
  return record;
}

export function buildCleanHistoryFromMessages(messages, stopBeforeIndex = null) {
  if (!Array.isArray(messages) || messages.length === 0) return [];
  const limit = (typeof stopBeforeIndex === "number" && stopBeforeIndex >= 0)
    ? Math.min(stopBeforeIndex, messages.length)
    : messages.length;
  const out = [];
  for (let i = 0; i < limit; i++) {
    const m = messages[i];
    if (!m) continue;
    if (m.role === "user") {
      const txt = m.text || m.content || "";
      if (txt) out.push({ role: "user", content: txt });
    } else if (m.role === "assistant") {
      if (isErrorAssistantRecord(m)) continue;
      const activeVer = getActiveAssistantVersion(m);
      const txt = (activeVer && (activeVer.text || activeVer.content)) || "";
      if (txt) out.push({ role: "assistant", content: txt });
    }
  }
  return out;
}

export function rebuildChatHistoryFromSession(session) {
  if (!session || !Array.isArray(session.messages)) {
    __set_chatHistory([]);
    return chatHistory;
  }
  __set_chatHistory(buildCleanHistoryFromMessages(session.messages));
  return chatHistory;
}

export function createErrorAssistantRecord(errText, promptToSend = "", existingId = "") {
  const cleanErr = String(errText || "Execution error").replace(/^(?:Error:\s*)+/i, "").trim() || "Execution error";
  return {
    id: existingId || generateChatMessageId("amsg"),
    role: "assistant",
    status: "error",
    errorText: cleanErr,
    text: "",
    userPrompt: promptToSend || "",
    timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
}

export function renderAssistantSessionRecord(botId, item, opts = {}) {
  if (!item) return;
  normalizeAssistantVersions(item);
  const msgEl = (opts && opts.msgEl) || document.getElementById(botId);
  if (msgEl) {
    msgEl.dataset.sessionMsgId = ensureMessageId(item);
    const timeEl = msgEl.querySelector(".msg-time");
    const activeVer = getActiveAssistantVersion(item);
    if (timeEl && (activeVer?.timestamp || item.timestamp)) {
      timeEl.textContent = activeVer?.timestamp || item.timestamp;
    }
  }

  if (isErrorAssistantRecord(item)) {
    const rawErr = item.errorText || item.text || "Execution error";
    updateAssistantError(botId, rawErr, item.userPrompt || "", {
      msgEl,
      sessionMsgRef: item,
      preserveScroll: !!opts.preserveScroll,
      skipScroll: !!opts.skipScroll,
    });
    return;
  }

  const active = getActiveAssistantVersion(item) || item;
  const resolvedTurnMeta = opts.turnMeta || (item.turn_id ? {
    turn_id: item.turn_id,
    parent_turn_id: item.parent_turn_id || null,
    topic_id: item.topic_id || "",
    sibling_index: Number(item.sibling_index || 0),
    sibling_count: Number(item.sibling_count || 1),
    sibling_ids: Array.isArray(item.sibling_ids) ? item.sibling_ids : [item.turn_id],
    edited: !!item.edited,
  } : null);

  if (active.is_image) {
    updateAssistantMessageImage(botId, active.image_url, active.text, active.model, active.filename, {
      msgEl,
      sessionMsgRef: item,
      turnMeta: resolvedTurnMeta,
      rawContent: active.text || "",
      preserveScroll: !!opts.preserveScroll,
      skipScroll: !!opts.skipScroll,
    });
  } else if (active.is_team && active.teamData) {
    updateAssistantTeamMessage(botId, active.teamData, item.userPrompt || "", {
      msgEl,
      sessionMsgRef: item,
      turnMeta: resolvedTurnMeta,
      rawContent: active.text || "",
      preserveScroll: !!opts.preserveScroll,
      skipScroll: !!opts.skipScroll,
    });
  } else if (active.stopped || active.aborted || item.stopped || item.aborted) {
    renderGenerationStopped(botId, item.userPrompt || "", {
      partialText: active.text || "",
      partialThinking: active.thinking || "",
      msgEl,
      sessionMsgRef: item,
      skipScroll: !!opts.skipScroll,
      turnMeta: resolvedTurnMeta,
    });
  } else {
    updateAssistantMessage(botId, active.text, active.factcheck, active.grounding, item.userPrompt || "", active.thinking || "", {
      auto_saved_memory: active.auto_saved_memory || null,
      visual_data: active.visual_data || null,
      pending_confirmation: active.pending_confirmation || null,
      pending_mcp_confirmation: active.pending_mcp_confirmation || null,
      mcp_confirmation_resolution: active.mcp_confirmation_resolution || null,
      pending_question: active.pending_question || null,
      council_result: active.council_result || null,
      desktop_steps: active.desktop_steps || null,
      tool_trace: active.tool_trace || null,
      requires_pc_control: !!active.requires_pc_control,
      deep_think_used: !!active.deep_think_used,
      thought_graph_mermaid: active.thought_graph_mermaid || null,
      context_budget: active.context_budget || null,
      document_citations: active.document_citations || [],
      rag_meta: active.rag_meta || null,
      inference_telemetry: active.inference_telemetry || null,
      context_telemetry: active.context_telemetry || null,
      finish_reason: active.finish_reason || (active.inference_telemetry && active.inference_telemetry.finish_reason) || null,
      structured_output: !!active.structured_output,
      response_format: active.response_format || null,
      workflow_worthy: active.workflow_worthy,
      applied_skills: active.applied_skills,
      summoned_agents: active.summoned_agents,
      learned_skill: active.learned_skill,
      openui_state: active.openui_state || null,
      follow_ups: Array.isArray(active.follow_ups)
        ? active.follow_ups
        : (Array.isArray(item.follow_ups) ? item.follow_ups : []),
      isLatestAssistant: opts.isLatestAssistant !== undefined ? !!opts.isLatestAssistant : true,
      sessionMsgRef: item,
      sessionId: (opts && opts.sessionId) || activeSessionId,
      turnMeta: resolvedTurnMeta,
      fromHistoryReload: !!opts.fromHistoryReload,
      deferRichHydration: !!opts.deferRichHydration,
      useWorkerMarkdown: !!opts.useWorkerMarkdown,
      forceSyncMarkdown: !!opts.forceSyncMarkdown,
      historyRenderGen: opts.historyRenderGen,
      msgEl,
      preserveScroll: !!opts.preserveScroll,
      skipScroll: !!opts.skipScroll,
    });
  }
}

export function loadSessionMessages(session) {
  if (!session) return;
  if (typeof _cancelPendingHistoryRender === "function") {
    _cancelPendingHistoryRender();
  }
  abortPendingFollowupRequest();
  clearFollowupGhostText();
  if (typeof stopActiveReadAloud === "function") {
    stopActiveReadAloud({ reason: "silent" });
  }
  if (typeof syncParamsInspectorFromSession === "function") {
    syncParamsInspectorFromSession(session);
  }
  if (typeof _invalidateStreamingMarkdownAll === "function") {
    _invalidateStreamingMarkdownAll();
  }
  __set_isMessagesListSticky(true);
  if (currentChatTitle) {
    currentChatTitle.textContent = session.title || "New Conversation";
  }
  if (typeof syncTemporaryChatUi === "function") {
    syncTemporaryChatUi(session);
  }
  if (typeof syncArchivedChatUi === "function") {
    syncArchivedChatUi(session);
  }
  if (typeof syncChatHeaderTagsUi === "function") {
    syncChatHeaderTagsUi(session);
  }

  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(messagesList);
  }
  if (typeof clearChatFindHighlights === "function") {
    clearChatFindHighlights();
  }
  if (typeof syncSplitOriginUi === "function") {
    syncSplitOriginUi(session);
  }
  messagesList.setAttribute("data-session-id", session.id || "");
  __set__ignoreProgrammaticMessagesScroll(true);
  messagesList.innerHTML = "";
  __set_chatHistory([]);

  if (activeDagState.sessionId !== session.id) {
    resetActiveDagState(session.id);
  }
  if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.setActiveSession === "function") {
    window.HugurArtifactPreviewHost.setActiveSession(session.id, session.messages || []);
  }

  const ongoingJob = Array.from(activeChatJobs.values()).find(j => j.targetSessionId === session.id);

  if ((!session.messages || session.messages.length === 0) && !ongoingJob) {
    messagesList.innerHTML = `
      <div class="message assistant welcome">
        <div class="msg-header">
          <span class="avatar-badge">HUGUR</span>
          <span class="msg-author">HUGUR Studio Assistant</span>
          <span class="msg-time">Just now</span>
        </div>
        <div class="msg-body">
          <p>Hello! I am your native <strong>HUGUR Studio</strong> companion.</p>
          <p>I can solve complex coding problems, manage project files, orchestrate an autonomous 7-role AI engineering team, verify claims against real-time web knowledge, and synthesize images.</p>
        </div>
      </div>
      ${typeof buildStarterCardsHtml === "function" ? buildStarterCardsHtml() : ""}
    `;
    setSendButtonState("idle");
    updateComposerContextBar(null);
    fetchAndHydrateSessionDag(session.id);
    return;
  }

  let latestRestoredFollowUps = [];
  const totalMessages = Array.isArray(session.messages) ? session.messages.length : 0;
  if (totalMessages > 0) {
    let lastAssistantIdx = -1;
    for (let i = totalMessages - 1; i >= 0; i--) {
      const m = session.messages[i];
      if (m && m.role === "assistant" && !isErrorAssistantRecord(m) && !m.is_image && !m.stopped && !m.aborted) {
        lastAssistantIdx = i;
        break;
      }
    }
    if (lastAssistantIdx >= 0) {
      const lastItem = session.messages[lastAssistantIdx];
      normalizeAssistantVersions(lastItem);
      const activeVer = getActiveAssistantVersion(lastItem) || lastItem;
      const fups = Array.isArray(activeVer.follow_ups)
        ? activeVer.follow_ups
        : (Array.isArray(lastItem.follow_ups) ? lastItem.follow_ups : []);
      if (fups.length > 0) latestRestoredFollowUps = fups;
    }

    const tailWindow = typeof HISTORY_TAIL_WINDOW_SIZE === "number" ? HISTORY_TAIL_WINDOW_SIZE : 16;
    let tailStart = Math.max(0, totalMessages - tailWindow);
    if (ongoingJob && ongoingJob.isRegenerate && ongoingJob.targetMsgId) {
      for (let i = 0; i < tailStart; i++) {
        if (session.messages[i] && session.messages[i].id === ongoingJob.targetMsgId) {
          tailStart = i;
          break;
        }
      }
    }

    const renderGen = ++_historyRenderGen;
    if (typeof _ensureHistoryHydrationObserver === "function") {
      _ensureHistoryHydrationObserver();
    }

    const frag = document.createDocumentFragment();
    _renderHistoryMessageRange(session, tailStart, totalMessages, frag, {
      gen: renderGen,
      lastAssistantIdx,
      ongoingJob,
      deferRichHydration: true,
      useWorkerMarkdown: true,
      forceSyncMarkdown: false,
    });
    messagesList.appendChild(frag);
    rebuildChatHistoryFromSession(session);

    if (tailStart > 0) {
      _historyRenderState = {
        gen: renderGen,
        sessionId: session.id || "",
        session,
        messages: session.messages,
        nextEndIdx: tailStart,
        lastAssistantIdx,
        ongoingJob,
        timerId: null,
        timerType: null,
        flushing: false,
      };
      _scheduleNextHistoryChunk(_historyRenderState);
    }
  }
  if (!ongoingJob && latestRestoredFollowUps.length > 0 && getFollowUpPrefs().autoGenerate) {
    setComposerFollowupGhostText(latestRestoredFollowUps[0]);
  }
  syncComposerContextBarFromMessages(session.messages || []);

  if (ongoingJob) {
    let botMsgEl = document.getElementById(ongoingJob.botMsgId);
    if (!botMsgEl && ongoingJob.isRegenerate && ongoingJob.targetMsgId) {
      botMsgEl = messagesList.querySelector(`.message.assistant[data-session-msg-id="${ongoingJob.targetMsgId}"]`);
      if (botMsgEl) botMsgEl.id = ongoingJob.botMsgId;
    }
    if (!botMsgEl) {
      botMsgEl = appendAssistantPlaceholder(ongoingJob.botMsgId, ongoingJob.isTeam, { skipScroll: true });
    } else if (ongoingJob.isRegenerate) {
      resetAssistantBubbleToLoading(ongoingJob.botMsgId, ongoingJob.isTeam);
    }
    if (botMsgEl && ongoingJob.lastPhase) {
      const thText = botMsgEl.querySelector(".status-note-text") || botMsgEl.querySelector(".thinking-stage-text");
      if (thText) thText.textContent = ongoingJob.lastPhase;
    }
    if (ongoingJob.streamText || ongoingJob.streamThink) {
      renderStreamingJobPreview(ongoingJob);
    }
    setSendButtonState("generating");
    fetchAndHydrateSessionDag(session.id, { updateBranchesOnly: true });
  } else {
    setSendButtonState("idle");
    fetchAndHydrateSessionDag(session.id);
  }

  if (messagesList) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }
}

const HISTORY_TAIL_WINDOW_SIZE = 16;
const HISTORY_PREPEND_CHUNK_SIZE = 16;
const HISTORY_LAZY_HYDRATION_ROOT_MARGIN = "400px 0px 400px 0px";

let _historyRenderState = null;
let _historyHydrationObserver = null;

function _clearHistoryChunkTimer(state) {
  if (!state || state.timerId == null) return;
  const id = state.timerId;
  const kind = state.timerType;
  state.timerId = null;
  state.timerType = null;
  try {
    if (kind === "idle" && typeof cancelIdleCallback === "function") {
      cancelIdleCallback(id);
    } else if (kind === "raf" && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(id);
    } else if (typeof clearTimeout === "function") {
      clearTimeout(id);
    }
  } catch { /* ignore */ }
}

function _stopPendingHistoryChunkPrepend() {
  if (_historyRenderState) {
    _clearHistoryChunkTimer(_historyRenderState);
    _historyRenderState = null;
  }
}

function _cancelPendingHistoryRender() {
  _historyRenderGen += 1;
  _stopPendingHistoryChunkPrepend();
  if (_historyHydrationObserver && typeof _historyHydrationObserver.disconnect === "function") {
    try {
      _historyHydrationObserver.disconnect();
    } catch { /* ignore */ }
  }
  _historyHydrationObserver = null;
  if (typeof _invalidateStreamingMarkdownAll === "function") {
    _invalidateStreamingMarkdownAll();
  }
}

function _ensureHistoryHydrationObserver() {
  if (_historyHydrationObserver) return _historyHydrationObserver;
  if (
    typeof window !== "undefined" &&
    window.HugurRichRender &&
    typeof window.HugurRichRender.createViewportHydrator === "function"
  ) {
    _historyHydrationObserver = window.HugurRichRender.createViewportHydrator(messagesList, {
      rootMargin: HISTORY_LAZY_HYDRATION_ROOT_MARGIN,
      threshold: 0,
    });
  }
  return _historyHydrationObserver;
}

export function _observeHistoryBodyForHydration(body) {
  if (!body) return;
  const obs = _ensureHistoryHydrationObserver();
  if (obs && typeof obs.observe === "function") {
    obs.observe(body);
    return;
  }
  if (
    typeof window !== "undefined" &&
    window.HugurRichRender &&
    typeof window.HugurRichRender.hydrateContainer === "function"
  ) {
    window.HugurRichRender.hydrateContainer(body, { once: true });
  }
}

function _anchorMessagesScrollAfterHeightChange(prevScrollHeight, prevScrollTop, wasSticky) {
  if (!messagesList) return;
  if (wasSticky) {
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = messagesList.scrollHeight || 0;
    }
    return;
  }
  const nextScrollHeight = messagesList.scrollHeight || 0;
  const heightDelta = nextScrollHeight - prevScrollHeight;
  if (heightDelta !== 0) {
    __set__ignoreProgrammaticMessagesScroll(true);
    messagesList.scrollTop = Math.max(0, prevScrollTop + heightDelta);
    if (typeof requestAnimationFrame === "function") {
      const token = __set__programmaticMessagesScrollToken(_programmaticMessagesScrollToken + 1);
      requestAnimationFrame(() => {
        if (_programmaticMessagesScrollToken === token) {
          __set__ignoreProgrammaticMessagesScroll(false);
        }
      });
    } else {
      __set__ignoreProgrammaticMessagesScroll(false);
    }
  }
}

export function _applyAsyncHistoryMarkdownHtml(body, slot, parsedHtml, msgEl) {
  if (!body || !slot) return;
  const wasSticky = !!isMessagesListSticky;
  const prevScrollTop = !wasSticky && messagesList ? (messagesList.scrollTop || 0) : 0;
  const shouldAnchorNonSticky =
    !wasSticky &&
    Boolean(messagesList) &&
    typeof msgEl?.offsetTop === "number" &&
    msgEl.offsetTop < prevScrollTop;
  const prevScrollHeight = shouldAnchorNonSticky ? (messagesList.scrollHeight || 0) : 0;

  slot.innerHTML = typeof parsedHtml === "string" ? parsedHtml : "";
  if (typeof slot.removeAttribute === "function") {
    slot.removeAttribute("data-md-pending");
  }
  if (msgEl) {
    delete msgEl._hugurRawMdText;
  }

  if (
    typeof window !== "undefined" &&
    window.HugurRichRender &&
    typeof window.HugurRichRender.resetHydrationState === "function"
  ) {
    window.HugurRichRender.resetHydrationState(body);
  }
  _observeHistoryBodyForHydration(body);

  if (messagesList) {
    if (wasSticky) {
      _anchorMessagesScrollAfterHeightChange(0, 0, true);
    } else if (shouldAnchorNonSticky) {
      _anchorMessagesScrollAfterHeightChange(prevScrollHeight, prevScrollTop, false);
    }
  }
}

function _renderHistoryMessageRange(session, startIdx, endIdx, targetFrag, ctx) {
  const msgs = Array.isArray(session && session.messages) ? session.messages : [];
  const safeStart = Math.max(0, startIdx);
  const safeEnd = Math.min(msgs.length, endIdx);
  const ongoingJob = ctx && ctx.ongoingJob ? ctx.ongoingJob : null;
  for (let idx = safeStart; idx < safeEnd; idx++) {
    const item = msgs[idx];
    if (!item) continue;
    const turnMeta = item.turn_id ? {
      turn_id: item.turn_id,
      parent_turn_id: item.parent_turn_id || null,
      topic_id: item.topic_id || "",
      sibling_index: Number(item.sibling_index || 0),
      sibling_count: Number(item.sibling_count || 1),
      sibling_ids: Array.isArray(item.sibling_ids) ? item.sibling_ids : [item.turn_id],
      edited: !!item.edited,
    } : null;
    if (item.role === "user") {
      ensureMessageId(item);
      const uEl = appendUserMessage(item.text, item.attachments || [], turnMeta, {
        container: targetFrag,
        skipScroll: true,
        sessionMsgRef: item,
        sessionMsgId: item.id,
      });
      if (uEl) uEl.dataset.sessionMsgId = item.id;
    } else if (item.role === "assistant") {
      normalizeAssistantVersions(item);
      const isLatestAssistant = idx === ctx.lastAssistantIdx;
      const botId = (ongoingJob && ongoingJob.isRegenerate && ongoingJob.targetMsgId && ongoingJob.targetMsgId === item.id)
        ? ongoingJob.botMsgId
        : ("hist-msg-" + Math.random().toString(36).substring(2, 8));
      const botEl = appendAssistantPlaceholder(botId, item.is_team, {
        container: targetFrag,
        skipScroll: true,
      });
      renderAssistantSessionRecord(botId, item, {
        msgEl: botEl,
        sessionId: session.id,
        preserveScroll: true,
        skipScroll: true,
        fromHistoryReload: true,
        deferRichHydration: Boolean(ctx && ctx.deferRichHydration),
        useWorkerMarkdown: Boolean(ctx && ctx.useWorkerMarkdown),
        forceSyncMarkdown: Boolean(ctx && ctx.forceSyncMarkdown),
        historyRenderGen: ctx ? ctx.gen : undefined,
        isLatestAssistant,
        turnMeta,
      });
    }
  }
}

function _prependNextHistoryChunk(state, opts) {
  if (!state || state !== _historyRenderState || state.gen !== _historyRenderGen) return false;
  if (!messagesList || state.nextEndIdx <= 0) {
    if (_historyRenderState === state) _historyRenderState = null;
    return false;
  }
  if (state.sessionId && messagesList.getAttribute("data-session-id") !== String(state.sessionId)) {
    _cancelPendingHistoryRender();
    return false;
  }

  _clearHistoryChunkTimer(state);
  const chunkSize =
    opts && typeof opts.chunkSize === "number" && opts.chunkSize > 0
      ? opts.chunkSize
      : HISTORY_PREPEND_CHUNK_SIZE;
  const chunkEnd = state.nextEndIdx;
  const chunkStart = Math.max(0, chunkEnd - chunkSize);

  const wasSticky = !!isMessagesListSticky;
  const prevScrollHeight = !wasSticky ? (messagesList.scrollHeight || 0) : 0;
  const prevScrollTop = !wasSticky ? (messagesList.scrollTop || 0) : 0;

  const frag = document.createDocumentFragment();
  _renderHistoryMessageRange(state.session, chunkStart, chunkEnd, frag, {
    gen: state.gen,
    lastAssistantIdx: state.lastAssistantIdx,
    ongoingJob: state.ongoingJob,
    deferRichHydration: true,
    useWorkerMarkdown: !(opts && opts.forceSyncMarkdown),
    forceSyncMarkdown: Boolean(opts && opts.forceSyncMarkdown),
  });

  if (messagesList.firstChild) {
    messagesList.insertBefore(frag, messagesList.firstChild);
  } else {
    messagesList.appendChild(frag);
  }

  _anchorMessagesScrollAfterHeightChange(prevScrollHeight, prevScrollTop, wasSticky);

  state.nextEndIdx = chunkStart;
  if (state.nextEndIdx <= 0) {
    if (_historyRenderState === state) _historyRenderState = null;
    return false;
  }
  return true;
}

function _scheduleNextHistoryChunk(state) {
  if (!state || state !== _historyRenderState || state.gen !== _historyRenderGen) return;
  if (state.nextEndIdx <= 0 || state.timerId != null) return;

  const runChunk = () => {
    state.timerId = null;
    state.timerType = null;
    if (state !== _historyRenderState || state.gen !== _historyRenderGen) return;
    const hasMore = _prependNextHistoryChunk(state);
    if (hasMore && state === _historyRenderState && state.gen === _historyRenderGen) {
      _scheduleNextHistoryChunk(state);
    }
  };

  if (typeof requestIdleCallback === "function") {
    state.timerType = "idle";
    state.timerId = requestIdleCallback(runChunk, { timeout: 150 });
  } else if (typeof setTimeout === "function") {
    state.timerType = "timeout";
    state.timerId = setTimeout(runChunk, 16);
  }
}

export function _maybePrependHistoryOnScroll() {
  const state = _historyRenderState;
  if (!state || state.gen !== _historyRenderGen || state.nextEndIdx <= 0) return;
  const hasMore = _prependNextHistoryChunk(state);
  if (hasMore && state === _historyRenderState && state.gen === _historyRenderGen) {
    _scheduleNextHistoryChunk(state);
  }
}

export function flushPendingHistoryRender() {
  const state = _historyRenderState;
  if (state && state.gen === _historyRenderGen && state.nextEndIdx > 0) {
    _clearHistoryChunkTimer(state);
    _prependNextHistoryChunk(state, {
      chunkSize: state.nextEndIdx,
      forceSyncMarkdown: true,
    });
  }
  if (messagesList && typeof messagesList.querySelectorAll === "function") {
    const pendingSlots = messagesList.querySelectorAll('.msg-md-async-slot[data-md-pending="true"]');
    for (let i = 0; i < pendingSlots.length; i++) {
      const slot = pendingSlots[i];
      const msgEl = typeof slot.closest === "function" ? slot.closest(".message") : null;
      const bodyEl = typeof slot.closest === "function" ? slot.closest(".msg-body") : null;
      const rawText = msgEl && typeof msgEl._hugurRawMdText === "string"
        ? msgEl._hugurRawMdText
        : (slot.textContent || "");
      const syncHtml = formatMarkdown(rawText);
      slot.innerHTML = syncHtml;
      if (typeof slot.removeAttribute === "function") {
        slot.removeAttribute("data-md-pending");
      }
      if (msgEl) delete msgEl._hugurRawMdText;
      if (bodyEl) {
        if (
          typeof window !== "undefined" &&
          window.HugurRichRender &&
          typeof window.HugurRichRender.resetHydrationState === "function"
        ) {
          window.HugurRichRender.resetHydrationState(bodyEl);
        }
        _observeHistoryBodyForHydration(bodyEl);
      }
    }
  }
}

export async function switchChatSession(id) {
  const options = arguments.length > 1 && arguments[1] && typeof arguments[1] === "object" ? arguments[1] : {};
  await ensureChatHistoryReady();
  if (id === activeSessionId) return;
  const session = chatSessions.find(s => s.id === id);
  if (!session) return;
  if (!options.skipTempConfirm) {
    if (typeof confirmLeaveTemporaryChatIfNeeded === "function" && !(await confirmLeaveTemporaryChatIfNeeded())) return;
    const prevTemp = chatSessions.find(s => s.id === activeSessionId && s.ephemeral);
    if (prevTemp && prevTemp.id !== id && typeof discardTemporarySession === "function") {
      discardTemporarySession(prevTemp.id);
    }
  }
  if (typeof _cancelPendingHistoryRender === "function") {
    _cancelPendingHistoryRender();
  }
  if (typeof _invalidateStreamingMarkdownAll === "function") {
    _invalidateStreamingMarkdownAll();
  }
  const activeIsTemp = typeof isTemporarySession === "function" && isTemporarySession(activeSessionId);
  if (activeSessionId && chatInput && !activeIsTemp) {
    setChatDraft(activeSessionId, chatInput.value);
  }
  if (typeof flushChatDrafts === "function") flushChatDrafts();
  const prevSessionId = activeSessionId;
  if (typeof activateChatSession === "function") {
    activateChatSession(session);
  } else {
    activeSessionId = id;
  }
  if (typeof patchSidebarActiveSession === "function") {
    patchSidebarActiveSession(prevSessionId, id);
  } else {
    renderChatHistorySidebar();
  }
  await ensureSessionMessagesLoaded(session);
  if (activeSessionId !== id) return;
  loadSessionMessages(session);
}

export function activateChatSession(session) {
  if (!session || !session.id) return false;
  activeSessionId = session.id;
  if (!session.ephemeral) {
    try {
      localStorage.setItem(ACTIVE_CHAT_SESSION_KEY, session.id);
    } catch { /* ignore */ }
  }
  if (typeof syncParamsInspectorFromSession === "function") {
    syncParamsInspectorFromSession(session);
  }
  if (typeof getLoadedFeatureModule === "function") {
    const presetsMod = getLoadedFeatureModule("presets");
    if (presetsMod && typeof presetsMod.syncPresetFromSession === "function") {
      presetsMod.syncPresetFromSession(session);
    } else if (typeof setStoredActivePresetId === "function") {
      setStoredActivePresetId(
        session && typeof session.presetId === "string" ? session.presetId.trim() : ""
      );
    }
  } else if (typeof globalThis.syncPresetFromSession === "function") {
    globalThis.syncPresetFromSession(session);
  }
  if (typeof restoreChatDraftForSession === "function") {
    restoreChatDraftForSession(session.id);
  }
  if (typeof syncTemporaryChatUi === "function") {
    syncTemporaryChatUi(session);
  }
  if (typeof syncArchivedChatUi === "function") {
    syncArchivedChatUi(session);
  }
  if (typeof syncSplitOriginUi === "function") {
    syncSplitOriginUi(session);
  }
  if (typeof syncChatHeaderTagsUi === "function") {
    syncChatHeaderTagsUi(session);
  }
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  return true;
}

export async function activateFallbackChatSession() {
  const remainingActive = Array.isArray(chatSessions)
    ? chatSessions.filter((s) => s && !s.ephemeral && !s.archived)
    : [];
  if (remainingActive.length > 0) {
    const nextSession = remainingActive[0];
    activateChatSession(nextSession);
    await ensureSessionMessagesLoaded(nextSession);
    if (activeSessionId === nextSession.id) {
      loadSessionMessages(nextSession);
    }
    return nextSession;
  }
  activeSessionId = null;
  createNewChatSession(false, { ephemeral: false });
  return Array.isArray(chatSessions)
    ? chatSessions.find((s) => s && s.id === activeSessionId) || null
    : null;
}

export async function deleteChatSession(id, e) {
  e?.stopPropagation();
  await ensureChatHistoryReady();
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  if (typeof editingSessionId !== "undefined" && editingSessionId === id) {
    __set_editingSessionId(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      __set_editingSessionReturnSelector(null);
    }
  }
  if (typeof clearChatDraft === "function") {
    clearChatDraft(id);
  }
  __set_chatSessions(chatSessions.filter(s => s.id !== id));
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  if (typeof selectedSessionIds !== "undefined") {
    selectedSessionIds.delete(id);
  }
  if (typeof selectionAnchorId !== "undefined" && selectionAnchorId === id) {
    __set_selectionAnchorId(null);
  }
  await chatHistoryStore.deleteSession(id);
  if (id) {
    fetch(`${API_BASE}/api/chat/attachments/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: id, confirm: true }),
    }).catch(() => {});
  }
  if (activeSessionId === id) {
    await activateFallbackChatSession();
  }
  renderChatHistorySidebar();
  if (typeof renderArchivedChatsModal === "function") {
    const archModal = document.getElementById("archived-chats-modal");
    if (archModal && !archModal.classList.contains("hidden")) {
      renderArchivedChatsModal();
    }
  }
  showToast("Conversation deleted", "info");
}

export async function clearAllChatSessions() {
  await ensureChatHistoryReady();
  if (typeof closeAllChatExportMenus === "function") {
    closeAllChatExportMenus();
  }
  if (typeof editingSessionId !== "undefined") {
    __set_editingSessionId(null);
    if (typeof editingSessionReturnSelector !== "undefined") {
      __set_editingSessionReturnSelector(null);
    }
  }
  if (typeof clearChatHistorySearch === "function") {
    clearChatHistorySearch(false);
  }
  if (typeof clearAllChatDrafts === "function") {
    clearAllChatDrafts();
  }
  __set_chatSessions([]);
  if (typeof invalidateSavedChatTagsCache === "function") {
    invalidateSavedChatTagsCache();
  }
  activeSessionId = null;
  if (typeof exitChatSelectionMode === "function") {
    exitChatSelectionMode({ announce: false });
  }
  if (typeof clearFailedBulkVaultBanner === "function") {
    clearFailedBulkVaultBanner();
  }
  await chatHistoryStore.clearAll();
  fetch(`${API_BASE}/api/chat/attachments/delete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clear_all: true, confirm: true }),
  }).catch(() => {});
  createNewChatSession();
  if (typeof renderArchivedChatsModal === "function") {
    const archModal = document.getElementById("archived-chats-modal");
    if (archModal && !archModal.classList.contains("hidden")) {
      renderArchivedChatsModal();
    }
  }
  showToast("All chat history cleared", "info");
}

// Cross-module state setters
export function __set__historyRenderGen(next) {
  _historyRenderGen = next;
  return _historyRenderGen;
}
export function __set_activeDagState(next) {
  activeDagState = next;
  return activeDagState;
}
export function __set_activeSessionId(next) {
  activeSessionId = next;
  return activeSessionId;
}
export function __set_lastSentPrompt(next) {
  lastSentPrompt = next;
  return lastSentPrompt;
}

if (typeof RightDrawerCoordinator !== "undefined") {
  RightDrawerCoordinator.register("branches", {
    autoCollapseHistory: true,
    isOpen: () => {
      const el = document.getElementById("branches-drawer");
      return Boolean(el && !el.classList.contains("collapsed"));
    },
    close: (opts = {}) => {
      if (typeof toggleBranchesDrawer === "function") {
        toggleBranchesDrawer(false, { restoreFocus: opts.restoreFocus !== false });
      }
    },
  });
}
