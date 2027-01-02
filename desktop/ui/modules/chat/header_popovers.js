// HUGUR Studio ES Module: chat/header_popovers.js
import { headerModelSelect } from "../client/bridge.js";
import { switchTab } from "../client/lifecycle.js";
import { registerUiActionHandlers } from "../state/store.js";
const _chatHeaderPopoversHooks = {};
export function registerHeaderPopoversHooks(hooks = {}) {
  Object.assign(_chatHeaderPopoversHooks, hooks);
}
export function assertHeaderPopoversHooksRegistered() {
  const missing = ["classifyModelTier", "ensureChatHistoryReady", "get_DisclosureOverlayController", "get_MODEL_TIER_STRATEGY", "get_activeModel", "get_activeSessionId", "isTemporarySession", "syncCompareModeOptionsAndStatusBar", "toggleTemporaryChatMode"].filter((k) => typeof _chatHeaderPopoversHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/header_popovers] Missing required hooks: ${missing.join(", ")}`);
  }
}


export function classifyModelStrategy(modelName) {
  if (!modelName) return "auto";
  const m = String(modelName).toLowerCase();
  if (m === "auto" || m === "pai-auto") return "auto";
  if (m === "auto:fast" || m === "fast") return "auto:fast";
  if (m === "auto:smart" || m === "smart") return "auto:smart";
  if (m === "fusion" || m === "auto:fusion") return "fusion";

  const classifyModelTier = typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.classifyModelTier === "function" ? _chatHeaderPopoversHooks.classifyModelTier : globalThis.classifyModelTier;
  const MODEL_TIER_STRATEGY = typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_MODEL_TIER_STRATEGY === "function" ? _chatHeaderPopoversHooks.get_MODEL_TIER_STRATEGY() : globalThis.MODEL_TIER_STRATEGY;
  const tier = classifyModelTier(modelName);
  return MODEL_TIER_STRATEGY[tier] || "auto";
}

export const CHAT_OPTION_MODE_CHIPS = [
  { id: "toggle-internet", label: "Internet" },
  { id: "toggle-factcheck", label: "Fact-Check" },
  { id: "chk-deep-think-mode", label: "Deep Think" },
  { id: "chk-chat-council-mode", label: "Model Council" },
  { id: "chk-pc-control-mode", label: "PC Control" },
];

export function positionHeaderFloatingPopover(triggerEl, panelEl) {
  if (!triggerEl || !panelEl || typeof window === "undefined") return;
  panelEl.classList.add("floating");
  const triggerRect = triggerEl.getBoundingClientRect();
  const margin = 8;
  const vw = window.innerWidth || document.documentElement?.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement?.clientHeight || 800;

  const top = Math.round(triggerRect.bottom + 6);
  const maxHeight = Math.max(120, Math.floor(vh - top - margin));
  panelEl.style.maxHeight = `${maxHeight}px`;

  const panelRect = panelEl.getBoundingClientRect();
  const panelWidth = panelRect.width || 260;

  let left = triggerRect.right - panelWidth;
  if (left + panelWidth > vw - margin) {
    left = vw - panelWidth - margin;
  }
  if (left < margin) {
    left = margin;
  }

  panelEl.style.left = `${Math.round(left)}px`;
  panelEl.style.top = `${top}px`;
  panelEl.style.right = "auto";
}

export function syncChatToolsBadge() {
  const aggregateBadge = document.getElementById("chat-tools-badge");
  if (!aggregateBadge) return;
  const badgeIds = [
    "branches-count-badge",
    "documents-active-count-badge",
    "preview-count-badge",
    "prompts-count-badge",
  ];
  let total = 0;
  badgeIds.forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    const val = parseInt(String(el.textContent || "0").trim(), 10);
    if (!Number.isNaN(val) && val > 0) {
      total += val;
    }
  });
  aggregateBadge.textContent = String(total);
  aggregateBadge.classList.toggle("hidden", total === 0);
  const trigger = document.getElementById("btn-chat-tools");
  if (trigger) {
    trigger.setAttribute("aria-label", total > 0 ? `Tools ${total}` : "Tools");
  }
}

export function closeChatToolsMenu({ restoreFocus = false } = {}) {
  const menu = document.getElementById("chat-tools-menu");
  const trigger = document.getElementById("btn-chat-tools");
  const exportMenu = document.getElementById("chat-header-export-menu");
  const exportBtn = document.getElementById("btn-export-current-chat");
  if (exportMenu) exportMenu.classList.add("hidden");
  if (exportBtn) exportBtn.setAttribute("aria-expanded", "false");
  if (!menu || !trigger) return;
  if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-tools-menu")) {
    (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).close("chat-tools-menu", { restoreFocus });
    return;
  }
  const wasOpen = !menu.classList.contains("hidden");
  menu.classList.add("hidden");
  menu.setAttribute("aria-hidden", "true");
  try { menu.inert = true; } catch { /* ignore */ }
  menu.setAttribute("inert", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) {
    trigger.focus();
  }
}

export function syncChatHeaderCompactMode() {
  const headerBar = document.querySelector(".chat-header-bar");
  if (!headerBar || typeof window === "undefined") return;
  const mainCol = document.querySelector(".chat-main-column");
  const barWidth = headerBar.clientWidth || 0;
  const mainColWidth = mainCol ? mainCol.clientWidth : barWidth;
  const anyRightDrawerOpen = Boolean(
    document.querySelector(
      "#chat-params-inspector:not(.collapsed), #documents-drawer:not(.collapsed), #branches-drawer:not(.collapsed), #prompts-drawer:not(.collapsed), #artifact-preview-drawer:not(.collapsed), #preset-editor-drawer:not(.collapsed)"
    )
  );
  const shouldCompact =
    window.innerWidth <= 1024 ||
    (barWidth > 0 && barWidth <= 760) ||
    (anyRightDrawerOpen &&
      (window.innerWidth < 1440 ||
        (barWidth > 0 && barWidth <= 920) ||
        (mainColWidth > 0 && mainColWidth <= 760)));
  headerBar.classList.toggle("is-compact", shouldCompact);
}

export function setupChatToolsMenu() {
  const trigger = document.getElementById("btn-chat-tools");
  const menu = document.getElementById("chat-tools-menu");

  registerUiActionHandlers({
    syncChatToolsBadge,
    closeChatToolsMenu,
    syncChatHeaderCompactMode,
  });

  if (trigger && menu) {
    if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined") {
      (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).register("chat-tools-menu", {
        panel: "#chat-tools-menu",
        triggers: ["#btn-chat-tools"],
        hiddenClass: "hidden",
        activeClassOnTrigger: "is-open",
        initialFocus: "#btn-toggle-branches-drawer",
        closeOnOutsideClick: true,
        outsideClickContainer: "#chat-tools-wrapper",
        closeOnEscape: true,
        onOpen: (panel) => {
          positionHeaderFloatingPopover(trigger, panel);
        },
        onClose: () => {
          const exportMenu = document.getElementById("chat-header-export-menu");
          const exportBtn = document.getElementById("btn-export-current-chat");
          if (exportMenu) exportMenu.classList.add("hidden");
          if (exportBtn) exportBtn.setAttribute("aria-expanded", "false");
        },
      });
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-tools-menu")) {
        (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).toggle("chat-tools-menu", { trigger });
        return;
      }
      const willOpen = menu.classList.contains("hidden");
      menu.classList.toggle("hidden", !willOpen);
      menu.setAttribute("aria-hidden", String(!willOpen));
      try { menu.inert = !willOpen; } catch { /* ignore */ }
      if (willOpen) {
        menu.removeAttribute("inert");
        positionHeaderFloatingPopover(trigger, menu);
      } else {
        menu.setAttribute("inert", "");
      }
      trigger.classList.toggle("is-open", willOpen);
      trigger.setAttribute("aria-expanded", String(willOpen));
    });

    trigger.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-tools-menu")) {
          (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).open("chat-tools-menu", { trigger });
        } else {
          trigger.click();
        }
      }
    });

    menu.addEventListener("keydown", (e) => {
      if (e.defaultPrevented) return;
      if (e.target && typeof e.target.closest === "function" && e.target.closest("#chat-header-export-menu")) {
        return;
      }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
      const items = Array.from(menu.querySelectorAll(".chat-tools-menu-item"))
        .filter((el) => !el.disabled && !el.closest(".hidden"));
      if (items.length === 0) return;
      const idx = items.indexOf(document.activeElement);
      e.preventDefault();
      if (e.key === "Home") {
        items[0].focus();
      } else if (e.key === "End") {
        items[items.length - 1].focus();
      } else if (e.key === "ArrowDown") {
        items[(idx + 1) % items.length].focus();
      } else if (e.key === "ArrowUp") {
        items[(idx - 1 + items.length) % items.length].focus();
      }
    });
  }

  syncChatToolsBadge();
  syncChatHeaderCompactMode();

  if (typeof window !== "undefined") {
    const repositionOpenHeaderPopovers = () => {
      syncChatHeaderCompactMode();
      const toolsMenu = document.getElementById("chat-tools-menu");
      const toolsBtn = document.getElementById("btn-chat-tools");
      if (toolsMenu && toolsBtn && !toolsMenu.classList.contains("hidden")) {
        positionHeaderFloatingPopover(toolsBtn, toolsMenu);
      }
      const optsPopover = document.getElementById("chat-options-popover");
      const optsBtn = document.getElementById("btn-chat-options");
      if (optsPopover && optsBtn && !optsPopover.classList.contains("hidden")) {
        positionHeaderFloatingPopover(optsBtn, optsPopover);
      }
    };
    window.addEventListener("resize", repositionOpenHeaderPopovers);
    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(() => syncChatHeaderCompactMode());
      const headerBar = document.querySelector(".chat-header-bar");
      const mainCol = document.querySelector(".chat-main-column");
      if (headerBar) ro.observe(headerBar);
      if (mainCol) ro.observe(mainCol);
    }
  }
}

export function closeChatOptionsPopover({ restoreFocus = false } = {}) {
  const popover = document.getElementById("chat-options-popover");
  const trigger = document.getElementById("btn-chat-options");
  if (!popover || !trigger) return;
  if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-options-popover")) {
    (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).close("chat-options-popover", { restoreFocus });
    return;
  }
  const wasOpen = !popover.classList.contains("hidden");
  popover.classList.add("hidden");
  popover.setAttribute("aria-hidden", "true");
  try { popover.inert = true; } catch { /* ignore */ }
  popover.setAttribute("inert", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) {
    trigger.focus();
  }
}

export function syncChatOptionsUI() {
  const chipsContainer = document.getElementById("chat-active-mode-chips");
  const badge = document.getElementById("chat-options-badge");
  const activeModes = [];

  CHAT_OPTION_MODE_CHIPS.forEach((mode) => {
    const input = document.getElementById(mode.id);
    if (input && input.checked) {
      activeModes.push({ ...mode, input });
    }
  });

  const btnTempChat = document.getElementById("btn-toggle-temp-chat");
  const isTempActive =
    (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.isTemporarySession === "function" ? _chatHeaderPopoversHooks.isTemporarySession : globalThis.isTemporarySession) === "function" && (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.isTemporarySession === "function" ? _chatHeaderPopoversHooks.isTemporarySession : globalThis.isTemporarySession)((typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_activeSessionId === "function" ? _chatHeaderPopoversHooks.get_activeSessionId() : globalThis.activeSessionId))) ||
    Boolean(btnTempChat && btnTempChat.getAttribute("aria-pressed") === "true");
  if (isTempActive) {
    activeModes.push({
      id: "btn-toggle-temp-chat",
      label: "Temp Chat",
      onRemove: async () => {
        if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.ensureChatHistoryReady === "function" ? _chatHeaderPopoversHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady) === "function") {
          await (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.ensureChatHistoryReady === "function" ? _chatHeaderPopoversHooks.ensureChatHistoryReady : globalThis.ensureChatHistoryReady)();
        }
        if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.toggleTemporaryChatMode === "function" ? _chatHeaderPopoversHooks.toggleTemporaryChatMode : globalThis.toggleTemporaryChatMode) === "function") {
          await (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.toggleTemporaryChatMode === "function" ? _chatHeaderPopoversHooks.toggleTemporaryChatMode : globalThis.toggleTemporaryChatMode)();
        }
      },
    });
  }

  if (chipsContainer) {
    const prevRemoveBtns = Array.from(chipsContainer.querySelectorAll(".chat-mode-chip-remove"));
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    const hadFocusInChips = Boolean(activeEl && chipsContainer.contains(activeEl));
    const prevIdx = hadFocusInChips ? prevRemoveBtns.indexOf(activeEl) : -1;

    chipsContainer.textContent = "";
    activeModes.forEach((mode) => {
      const chip = document.createElement("span");
      chip.className = "chat-mode-chip";
      chip.dataset.modeId = mode.id;

      const textSpan = document.createElement("span");
      textSpan.textContent = mode.label;

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "chat-mode-chip-remove";
      removeBtn.setAttribute("aria-label", `Disable ${mode.label}`);
      removeBtn.title = `Disable ${mode.label}`;
      removeBtn.textContent = "×";
      removeBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof mode.onRemove === "function") {
          mode.onRemove();
          return;
        }
        if (mode.input) {
          mode.input.checked = false;
          mode.input.dispatchEvent(new Event("change"));
        }
      });

      chip.appendChild(textSpan);
      chip.appendChild(removeBtn);
      chipsContainer.appendChild(chip);
    });

    if (hadFocusInChips && typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined") {
      (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).recoverFocus({
        container: chipsContainer,
        itemSelector: ".chat-mode-chip-remove",
        previousIndex: prevIdx >= 0 ? prevIdx : 0,
        fallbacks: ["#btn-chat-options", "#chat-input"],
        force: true,
      });
    }
  }

  if (badge) {
    badge.textContent = String(activeModes.length);
    badge.classList.toggle("hidden", activeModes.length === 0);
  }
  if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.syncCompareModeOptionsAndStatusBar === "function" ? _chatHeaderPopoversHooks.syncCompareModeOptionsAndStatusBar : globalThis.syncCompareModeOptionsAndStatusBar) === "function") {
    (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.syncCompareModeOptionsAndStatusBar === "function" ? _chatHeaderPopoversHooks.syncCompareModeOptionsAndStatusBar : globalThis.syncCompareModeOptionsAndStatusBar)();
  }
}

export function setupChatOptionsPopover() {
  const trigger = document.getElementById("btn-chat-options");
  const popover = document.getElementById("chat-options-popover");

  if (trigger && popover) {
    if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined") {
      (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).register("chat-options-popover", {
        panel: "#chat-options-popover",
        triggers: ["#btn-chat-options"],
        hiddenClass: "hidden",
        activeClassOnTrigger: "is-open",
        initialFocus: "#toggle-internet",
        closeOnOutsideClick: true,
        outsideClickContainer: "#chat-options-wrapper",
        closeOnEscape: true,
        onOpen: (panel) => {
          positionHeaderFloatingPopover(trigger, panel);
        },
      });
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      if (typeof (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController) !== "undefined" && (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).has("chat-options-popover")) {
        (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_DisclosureOverlayController === "function" ? _chatHeaderPopoversHooks.get_DisclosureOverlayController() : globalThis.DisclosureOverlayController).toggle("chat-options-popover", { trigger });
        return;
      }
      const willOpen = popover.classList.contains("hidden");
      popover.classList.toggle("hidden", !willOpen);
      if (willOpen) {
        positionHeaderFloatingPopover(trigger, popover);
      }
      trigger.classList.toggle("is-open", willOpen);
      trigger.setAttribute("aria-expanded", String(willOpen));
    });
  }

  ["chk-deep-think-mode", "chk-chat-council-mode", "chk-pc-control-mode"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("change", () => syncChatOptionsUI());
    }
  });

  const btnMoreSettings = document.getElementById("btn-chat-options-more-settings");
  if (btnMoreSettings) {
    btnMoreSettings.addEventListener("click", () => {
      closeChatOptionsPopover({ restoreFocus: false });
      if (typeof switchTab === "function") {
        switchTab("settings");
      }
    });
  }

  syncChatOptionsUI();
}

export function updateVirtualModelsBarActive(modelName) {
  const current = modelName || (typeof _chatHeaderPopoversHooks !== "undefined" && typeof _chatHeaderPopoversHooks.get_activeModel === "function" ? _chatHeaderPopoversHooks.get_activeModel() : globalThis.activeModel) || "auto";

  // Synchronize header dropdown to match active model if present
  if (headerModelSelect && headerModelSelect.value !== current) {
    const matchingOpt = Array.from(headerModelSelect.options).find(opt => opt.value === current);
    if (matchingOpt) {
      headerModelSelect.value = current;
    }
  }
}
