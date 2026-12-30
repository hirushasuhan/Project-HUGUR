// HUGUR Studio ES Module: ui/drawers.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// ==========================================================================
// Unified Right-Side Drawer Coordinator & Modal-Aware Escape Helper
// ==========================================================================
export function hasOpenModalForDrawerEscape() {
  const candidates = document.querySelectorAll('.modal-backdrop, [role="dialog"][aria-modal="true"]');
  for (let i = 0; i < candidates.length; i += 1) {
    const el = candidates[i];
    if (!el || el.id === "security-verification-drawer" || el.id === "branches-drawer" || el.id === "documents-drawer" || el.id === "chat-params-inspector") {
      continue;
    }
    if (el.classList.contains("hidden") || el.hasAttribute("hidden")) continue;
    if (el.style && el.style.display === "none") continue;
    if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
      const cs = window.getComputedStyle(el);
      if (cs && (cs.display === "none" || cs.visibility === "hidden")) continue;
    }
    return true;
  }
  return false;
}

export const RightDrawerCoordinator = {
  _drawers: new Map(),
  _autoCollapsedHistory: false,
  _switchingToId: null,
  _activeDrawerId: null,
  _splitHistoryMaxWidth: 1440,

  register(id, descriptor) {
    if (!id || !descriptor || typeof descriptor.close !== "function") return;
    this._drawers.set(String(id), {
      isOpen: typeof descriptor.isOpen === "function" ? descriptor.isOpen : () => false,
      close: descriptor.close,
      autoCollapseHistory: Boolean(descriptor.autoCollapseHistory),
    });
  },

  _hasOpenSplitDrawer(excludeId = "") {
    const excluded = String(excludeId || "");
    for (const [id, entry] of this._drawers.entries()) {
      if (id === excluded || !entry.autoCollapseHistory) continue;
      try {
        if (entry.isOpen()) return true;
      } catch (_) {}
    }
    return false;
  },

  _setHistoryCollapsed(collapsed) {
    if (typeof window !== "undefined" && typeof window.setChatHistoryCollapsed === "function") {
      window.setChatHistoryCollapsed(collapsed, { persist: false, restoreFocus: false });
      return;
    }
    const sidebar = document.getElementById("chat-history-sidebar");
    if (!sidebar) return;
    const shouldCollapse = Boolean(collapsed);
    sidebar.classList.toggle("collapsed", shouldCollapse);
    sidebar.inert = shouldCollapse;
    sidebar.setAttribute("aria-hidden", shouldCollapse ? "true" : "false");
    const toggleBtn = document.getElementById("btn-toggle-chat-history");
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", shouldCollapse ? "false" : "true");
    }
  },

  notifyHistoryManualToggle() {
    this._autoCollapsedHistory = false;
  },

  beforeOpen(openingId) {
    const target = String(openingId || "");
    const targetEntry = this._drawers.get(target);
    this._switchingToId = target;
    try {
      this._drawers.forEach((entry, id) => {
        if (id === target) return;
        try {
          if (entry.isOpen()) {
            entry.close({ restoreFocus: false });
          }
        } catch (_) {}
      });
    } finally {
      this._switchingToId = null;
    }

    this._activeDrawerId = target || null;

    if (targetEntry && targetEntry.autoCollapseHistory) {
      if (typeof window !== "undefined" && window.innerWidth < this._splitHistoryMaxWidth) {
        const sidebar = document.getElementById("chat-history-sidebar");
        if (sidebar && !sidebar.classList.contains("collapsed")) {
          this._autoCollapsedHistory = true;
          this._setHistoryCollapsed(true);
        }
      }
    } else if (this._autoCollapsedHistory) {
      this.afterClose(target);
    }

    if (typeof syncChatHeaderCompactMode === "function") {
      syncChatHeaderCompactMode();
    }
  },

  afterClose(closingId) {
    if (this._switchingToId) return;
    const closing = String(closingId || "");
    if (this._activeDrawerId && closing && this._activeDrawerId !== closing) {
      return;
    }
    if (this._activeDrawerId === closing) {
      this._activeDrawerId = null;
    }
    if (!this._autoCollapsedHistory) {
      if (typeof syncChatHeaderCompactMode === "function") {
        syncChatHeaderCompactMode();
      }
      return;
    }
    if (this._hasOpenSplitDrawer(closing)) return;

    this._autoCollapsedHistory = false;
    const sidebar = document.getElementById("chat-history-sidebar");
    if (
      sidebar &&
      sidebar.classList.contains("collapsed") &&
      typeof window !== "undefined" &&
      window.innerWidth > 900
    ) {
      this._setHistoryCollapsed(false);
    }
    if (typeof syncChatHeaderCompactMode === "function") {
      syncChatHeaderCompactMode();
    }
  },
};

if (typeof window !== "undefined") {
  window.RightDrawerCoordinator = RightDrawerCoordinator;
}

RightDrawerCoordinator.register("params", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("chat-params-inspector");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof setParamsInspectorOpen === "function") {
      setParamsInspectorOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("security", {
  isOpen: () => {
    const el = document.getElementById("security-verification-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof TrustStateStore !== "undefined" && typeof TrustStateStore.setDrawerOpen === "function") {
      TrustStateStore.setDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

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

RightDrawerCoordinator.register("documents", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("documents-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof setDocumentsDrawerOpen === "function") {
      setDocumentsDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("vram", {
  isOpen: () => {
    const el = document.getElementById("vram-inspector-drawer");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => {
    if (typeof setVramInspectorDrawerOpen === "function") {
      setVramInspectorDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("mcp-app", {
  isOpen: () => {
    const el = document.getElementById("hugur-mcp-app-drawer");
    return Boolean(el && el.style && el.style.display && el.style.display !== "none");
  },
  close: (opts = {}) => {
    if (
      typeof window !== "undefined" &&
      window.HugurMcpAppHost &&
      typeof window.HugurMcpAppHost.closePane === "function"
    ) {
      window.HugurMcpAppHost.closePane({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("artifact-preview", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("artifact-preview-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (window.HugurArtifactPreviewHost && typeof window.HugurArtifactPreviewHost.closeDrawer === "function") {
      window.HugurArtifactPreviewHost.closeDrawer({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("prompts", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("prompts-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => setPromptsDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false }),
});

RightDrawerCoordinator.register("folder-settings", {
  isOpen: () => {
    const el = document.getElementById("folder-settings-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof closeFolderSettingsDrawer === "function") {
      closeFolderSettingsDrawer({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("model-load-settings", {
  isOpen: () => {
    const el = document.getElementById("model-load-settings-drawer");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => closeModelLoadSettingsDrawer({ restoreFocus: opts.restoreFocus !== false }),
});

RightDrawerCoordinator.register("preset-editor", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("preset-editor-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof closePresetEditorDrawer === "function") {
      closePresetEditorDrawer({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("dev-request-inspector", {
  isOpen: () => {
    const el = document.getElementById("dev-request-inspector");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => {
    if (typeof closeDeveloperLogInspector === "function") {
      closeDeveloperLogInspector({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

RightDrawerCoordinator.register("projects-workspaces", {
  isOpen: () => {
    const el = document.getElementById("projects-workspaces-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof setProjectsWorkspacesDrawerOpen === "function") {
      setProjectsWorkspacesDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});



/**
 * Shared DisclosureOverlayController for non-modal drawers and popovers
 * (WCAG 2.2 SC 2.1.1, 2.4.3, 4.1.2).
 * Synchronizes inert + aria-hidden, multi-trigger aria-expanded/aria-controls,
 * initial focus movement, topmost Escape dismissal (yielding to active modals),
 * optional outside-click dismissal, and focus recovery across list re-renders.
 */
export const DisclosureOverlayController = (() => {
  const FOCUSABLE_SELECTOR = [
    "a[href]",
    "area[href]",
    "button:not([disabled])",
    'input:not([disabled]):not([type="hidden"])',
    "select:not([disabled])",
    "textarea:not([disabled])",
    '[contenteditable]:not([contenteditable="false"])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(", ");

  const registry = new Map(); // id -> entry
  const openStack = []; // [id, ...] (topmost at end)
  let globalListenersBound = false;

  function resolveEl(ref) {
    if (!ref) return null;
    if (typeof ref === "function") {
      try { return ref(); } catch (_) { return null; }
    }
    if (typeof ref === "string") {
      if (typeof document === "undefined") return null;
      if (ref.startsWith("#") && !/[\s.\[\]:>+~]/.test(ref.slice(1))) {
        return document.getElementById(ref.slice(1));
      }
      return document.querySelector(ref);
    }
    return ref;
  }

  function resolveTriggers(entry) {
    if (!entry || !Array.isArray(entry.triggers)) return [];
    const out = [];
    for (const ref of entry.triggers) {
      const el = resolveEl(ref);
      if (el && !out.includes(el)) out.push(el);
    }
    return out;
  }

  function isElementFocusable(el) {
    if (!el || !el.isConnected) return false;
    if (el.disabled) return false;
    if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
    if (el.closest && (el.closest(".hidden") || el.closest("[hidden]") || el.closest("[inert]"))) return false;
    if (el.getAttribute && el.getAttribute("aria-hidden") === "true") return false;
    if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
    if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
      const cs = window.getComputedStyle(el);
      if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
    }
    return true;
  }

  function getFocusableIn(container) {
    if (!container || typeof container.querySelectorAll !== "function") return [];
    return Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR)).filter(isElementFocusable);
  }

  function hasHigherPriorityModal() {
    if (typeof document === "undefined") return false;
    const candidates = document.querySelectorAll(
      '.modal-backdrop, [role="dialog"][aria-modal="true"], #chat-interactive-dock, #hugur-mcp-app-drawer, #desktop-context-menu'
    );
    for (const el of candidates) {
      if (!el || !el.isConnected) continue;
      if (
        el.id === "security-verification-drawer" ||
        el.id === "branches-drawer" ||
        el.id === "documents-drawer" ||
        el.id === "prompts-drawer" ||
        el.id === "artifact-preview-drawer"
      ) {
        continue;
      }
      if (el.classList.contains("hidden") || el.hasAttribute("hidden")) continue;
      if (el.style && el.style.display === "none") continue;
      if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden")) continue;
      }
      return true;
    }
    return false;
  }

  function applyPanelState(entry, open) {
    const panel = resolveEl(entry.panel);
    if (!panel) return null;
    const hiddenClass = entry.hiddenClass || "hidden";
    panel.classList.toggle(hiddenClass, !open);
    if (entry.useHiddenAttr) {
      if (open) {
        panel.removeAttribute("hidden");
      } else {
        panel.setAttribute("hidden", "");
      }
    }
    panel.setAttribute("aria-hidden", open ? "false" : "true");
    try { panel.inert = !open; } catch (_) {}
    if (open) {
      panel.removeAttribute("inert");
    } else {
      panel.setAttribute("inert", "");
    }

    const triggers = resolveTriggers(entry);
    for (const trig of triggers) {
      trig.setAttribute("aria-expanded", open ? "true" : "false");
      if (panel.id && !trig.getAttribute("aria-controls")) {
        trig.setAttribute("aria-controls", panel.id);
      }
      if (entry.activeClassOnTrigger) {
        trig.classList.toggle(entry.activeClassOnTrigger, open);
      }
    }
    return panel;
  }

  function isPanelOpen(entry) {
    const panel = resolveEl(entry.panel);
    if (!panel) return false;
    const hiddenClass = entry.hiddenClass || "hidden";
    if (panel.classList.contains(hiddenClass)) return false;
    if (entry.useHiddenAttr && panel.hasAttribute("hidden")) return false;
    return true;
  }

  function focusPanel(entry, panel, opts) {
    if (!panel) return;
    let target = null;
    if (typeof entry.initialFocus === "function") {
      try { target = entry.initialFocus(panel, opts); } catch (_) { target = null; }
    } else if (typeof entry.initialFocus === "string") {
      target = panel.querySelector(entry.initialFocus) || resolveEl(entry.initialFocus);
    } else if (entry.initialFocus) {
      target = entry.initialFocus;
    }
    if (!target || !isElementFocusable(target)) {
      const focusables = getFocusableIn(panel);
      target = focusables.length > 0 ? focusables[0] : null;
    }
    if (!target) {
      if (!panel.hasAttribute("tabindex")) {
        panel.setAttribute("tabindex", "-1");
      }
      target = panel;
    }
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch (_) {}
    }
  }

  function restoreTriggerFocus(entry) {
    const candidates = [
      entry.lastTrigger,
      resolveEl(entry.restoreFocusFallback),
      ...resolveTriggers(entry),
    ];
    for (const cand of candidates) {
      if (cand && isElementFocusable(cand) && typeof cand.focus === "function") {
        try {
          cand.focus();
          return cand;
        } catch (_) {}
      }
    }
    return null;
  }

  function removeFromStack(id) {
    const idx = openStack.indexOf(id);
    if (idx !== -1) openStack.splice(idx, 1);
  }

  function pushToStack(id) {
    removeFromStack(id);
    openStack.push(id);
  }

  function bindGlobalListeners() {
    if (globalListenersBound || typeof document === "undefined") return;
    globalListenersBound = true;

    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (hasHigherPriorityModal()) return;
      // Prune any overlays closed externally
      for (let i = openStack.length - 1; i >= 0; i--) {
        const entry = registry.get(openStack[i]);
        if (!entry || !isPanelOpen(entry)) {
          openStack.splice(i, 1);
        }
      }
      for (let i = openStack.length - 1; i >= 0; i--) {
        const id = openStack[i];
        const entry = registry.get(id);
        if (entry && entry.closeOnEscape !== false && isPanelOpen(entry)) {
          e.preventDefault();
          e.stopPropagation();
          if (typeof e.stopImmediatePropagation === "function") {
            e.stopImmediatePropagation();
          }
          close(id, { restoreFocus: true, reason: "escape" });
          return;
        }
      }
    });

    document.addEventListener("click", (e) => {
      if (hasHigherPriorityModal()) return;
      const target = e.target;
      for (const id of Array.from(openStack)) {
        const entry = registry.get(id);
        if (!entry || !entry.closeOnOutsideClick) continue;
        if (!isPanelOpen(entry)) {
          removeFromStack(id);
          continue;
        }
        const panel = resolveEl(entry.panel);
        const triggers = resolveTriggers(entry);
        const container = resolveEl(entry.outsideClickContainer);
        if (panel && panel.contains(target)) continue;
        if (container && container.contains(target)) continue;
        if (triggers.some((t) => t === target || (t.contains && t.contains(target)))) continue;
        close(id, { restoreFocus: false, reason: "outside-click" });
      }
    });
  }

  function register(id, config = {}) {
    if (!id) return null;
    bindGlobalListeners();
    const entry = {
      id,
      panel: config.panel || `#${id}`,
      triggers: Array.isArray(config.triggers) ? config.triggers : [],
      hiddenClass: config.hiddenClass || "hidden",
      useHiddenAttr: Boolean(config.useHiddenAttr),
      activeClassOnTrigger: config.activeClassOnTrigger || "",
      initialFocus: config.initialFocus || null,
      restoreFocusFallback: config.restoreFocusFallback || null,
      closeOnOutsideClick: Boolean(config.closeOnOutsideClick),
      outsideClickContainer: config.outsideClickContainer || null,
      closeOnEscape: config.closeOnEscape !== false,
      onOpen: typeof config.onOpen === "function" ? config.onOpen : null,
      onClose: typeof config.onClose === "function" ? config.onClose : null,
      lastTrigger: null,
    };
    registry.set(id, entry);
    // Synchronize initial DOM state without moving focus
    const currentlyOpen = isPanelOpen(entry);
    applyPanelState(entry, currentlyOpen);
    if (currentlyOpen) {
      pushToStack(id);
    }
    return entry;
  }

  function has(id) {
    return registry.has(id);
  }

  function open(id, opts = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    const panel = resolveEl(entry.panel);
    if (!panel) return false;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    const explicitTrigger = resolveEl(opts.trigger);
    if (explicitTrigger) {
      entry.lastTrigger = explicitTrigger;
    } else if (active && active !== document.body && !panel.contains(active)) {
      entry.lastTrigger = active;
    } else {
      const triggers = resolveTriggers(entry);
      if (triggers.length > 0) entry.lastTrigger = triggers[0];
    }

    applyPanelState(entry, true);
    pushToStack(id);
    if (entry.onOpen) {
      try { entry.onOpen(panel, opts); } catch (_) {}
    }
    if (opts.focus !== false) {
      focusPanel(entry, panel, opts);
    }
    return true;
  }

  function close(id, opts = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    const wasOpen = isPanelOpen(entry);
    const panel = applyPanelState(entry, false);
    removeFromStack(id);
    if (entry.onClose) {
      try { entry.onClose(panel, opts); } catch (_) {}
    }
    const shouldRestore = opts.restoreFocus !== false;
    if (wasOpen && shouldRestore) {
      restoreTriggerFocus(entry);
    }
    return wasOpen;
  }

  function toggle(id, opts = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    if (isPanelOpen(entry)) {
      return close(id, opts);
    }
    return open(id, opts);
  }

  function isOpen(id) {
    const entry = registry.get(id);
    return entry ? isPanelOpen(entry) : false;
  }

  function hasOpenOverlay() {
    for (let i = openStack.length - 1; i >= 0; i--) {
      const entry = registry.get(openStack[i]);
      if (entry && isPanelOpen(entry)) return true;
    }
    return false;
  }

  function getOpenStack() {
    return openStack.filter((id) => {
      const entry = registry.get(id);
      return Boolean(entry && isPanelOpen(entry));
    });
  }

  function closeTopmost(opts = {}) {
    const active = getOpenStack();
    if (active.length === 0) return false;
    return close(active[active.length - 1], opts);
  }

  function recoverFocus(opts = {}) {
    if (typeof document === "undefined") return null;
    const active = document.activeElement;
    const needsRecovery = Boolean(opts.force) ||
      !active ||
      active === document.body ||
      active === document.documentElement ||
      !isElementFocusable(active);
    if (!needsRecovery) return active;

    const preferred = resolveEl(opts.preferred);
    if (preferred && isElementFocusable(preferred) && typeof preferred.focus === "function") {
      try {
        preferred.focus();
        return preferred;
      } catch (_) {}
    }

    const container = resolveEl(opts.container);
    if (container && opts.itemSelector && typeof container.querySelectorAll === "function") {
      const items = Array.from(container.querySelectorAll(opts.itemSelector)).filter(isElementFocusable);
      if (items.length > 0) {
        const rawIdx = typeof opts.previousIndex === "number" && opts.previousIndex >= 0 ? opts.previousIndex : 0;
        const target = items[Math.min(rawIdx, items.length - 1)];
        if (target && typeof target.focus === "function") {
          try {
            target.focus();
            return target;
          } catch (_) {}
        }
      }
    }

    const fallbacks = Array.isArray(opts.fallbacks) ? opts.fallbacks : [];
    for (const fb of fallbacks) {
      const el = resolveEl(fb);
      if (el && isElementFocusable(el) && typeof el.focus === "function") {
        try {
          el.focus();
          return el;
        } catch (_) {}
      }
    }
    return null;
  }

  const api = {
    register,
    has,
    open,
    close,
    toggle,
    isOpen,
    hasOpenOverlay,
    getOpenStack,
    closeTopmost,
    recoverFocus,
  };

  if (typeof window !== "undefined") {
    window.DisclosureOverlayController = api;
  }
  return api;
})();


registerCompatGlobals({ hasOpenModalForDrawerEscape, RightDrawerCoordinator, DisclosureOverlayController }, "ui/drawers.js");
