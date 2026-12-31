// HUGUR Studio ES Module: ui/drawers.js
import { toggleBranchesDrawer } from "../chat/dag_branches.js";
import { closeFolderSettingsDrawer } from "../chat/folders.js";
import { closeAttachmentPreviewModal } from "../chat/followups.js";
import { setParamsInspectorOpen } from "../chat/inference_params.js";
import { hideChatInteractiveDock } from "../chat/renderer.js";
import { ensureContainerAccessibilityEnhanced } from "../client/bridge.js";
import { callIfLoaded, getLoadedFeatureModule } from "../core/feature_loader.js";
import { setVramInspectorDrawerOpen } from "../diagnostics/telemetry_bar.js";
import { closeMemoryOptimizerModal } from "../models/header_memory.js";
import { closeCommandPalette, closeShortcutsHelpModal } from "./command_palette.js";

// ==========================================================================
// Unified Right-Side Drawer Coordinator & Modal-Aware Escape Helper
// ==========================================================================
export function hasOpenModalForDrawerEscape() {
  const candidates = document.querySelectorAll('.modal-backdrop, [role="dialog"][aria-modal="true"]');
  for (let i = 0; i < candidates.length; i += 1) {
    const el = candidates[i];
    if (!el || el.id === "security-verification-drawer" || el.id === "branches-drawer" || el.id === "documents-drawer" || el.id === "chat-params-inspector" || el.id === "projects-workspaces-drawer") {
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
      } catch { /* ignore */ }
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
        } catch { /* ignore */ }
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

    callIfLoaded("hardware_fit", "syncChatHeaderCompactMode");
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
      callIfLoaded("hardware_fit", "syncChatHeaderCompactMode");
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
    callIfLoaded("hardware_fit", "syncChatHeaderCompactMode");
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
    const trustStore = getLoadedFeatureModule("trust_drawer")?.TrustStateStore;
    if (trustStore && typeof trustStore.setDrawerOpen === "function") {
      trustStore.setDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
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
    callIfLoaded("documents_drawer", "setDocumentsDrawerOpen", false, { restoreFocus: opts.restoreFocus !== false });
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
  close: (opts = {}) => callIfLoaded("compare", "setPromptsDrawerOpen", false, { restoreFocus: opts.restoreFocus !== false }),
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
  close: (opts = {}) => callIfLoaded("load_settings_drawer", "closeModelLoadSettingsDrawer", { restoreFocus: opts.restoreFocus !== false }),
});

RightDrawerCoordinator.register("preset-editor", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("preset-editor-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    callIfLoaded("presets", "closePresetEditorDrawer", { restoreFocus: opts.restoreFocus !== false });
  },
});

RightDrawerCoordinator.register("dev-request-inspector", {
  isOpen: () => {
    const el = document.getElementById("dev-request-inspector");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => {
    callIfLoaded("local_server", "closeDeveloperLogInspector", { restoreFocus: opts.restoreFocus !== false });
  },
});

RightDrawerCoordinator.register("projects-workspaces", {
  isOpen: () => {
    const el = document.getElementById("projects-workspaces-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    callIfLoaded("workspace_providers", "setProjectsWorkspacesDrawerOpen", false, { restoreFocus: opts.restoreFocus !== false });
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
      try { return ref(); } catch { return null; }
    }
    if (typeof ref === "string") {
      if (typeof document === "undefined") return null;
      if (ref.startsWith("#") && !/[\s.[\]:>+~]/.test(ref.slice(1))) {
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

  function resolveInertTargets(entry, panel) {
    if (!entry || !Array.isArray(entry.inertTargets) || entry.inertTargets.length === 0) {
      return [];
    }
    const out = [];
    for (const ref of entry.inertTargets) {
      const el = resolveEl(ref);
      if (!el || out.includes(el)) continue;
      if (panel && (el === panel || (typeof el.contains === "function" && el.contains(panel)))) {
        continue;
      }
      out.push(el);
    }
    return out;
  }

  function applyInertTargets(entry, panel, shouldInert) {
    if (!entry || !entry._inertedState) return;
    if (shouldInert) {
      const targets = resolveInertTargets(entry, panel);
      for (const el of targets) {
        if (entry._inertedState.has(el)) continue;
        const alreadyInert = Boolean(el.inert) || (typeof el.hasAttribute === "function" && el.hasAttribute("inert"));
        if (alreadyInert) continue;
        const prevAriaHidden = typeof el.getAttribute === "function" ? el.getAttribute("aria-hidden") : null;
        entry._inertedState.set(el, { prevAriaHidden });
        try { el.inert = true; } catch { /* ignore */ }
        if (typeof el.setAttribute === "function") {
          el.setAttribute("inert", "");
          el.setAttribute("aria-hidden", "true");
        }
      }
      return;
    }

    for (const [el, prev] of entry._inertedState.entries()) {
      if (!el) continue;
      try { el.inert = false; } catch { /* ignore */ }
      if (typeof el.removeAttribute === "function") {
        el.removeAttribute("inert");
        if (prev && prev.prevAriaHidden !== null) {
          el.setAttribute("aria-hidden", prev.prevAriaHidden);
        } else {
          el.removeAttribute("aria-hidden");
        }
      }
    }
    entry._inertedState.clear();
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
        (el.id === "artifact-preview-drawer" && !el.classList.contains("fullscreen")) ||
        el.id === "projects-workspaces-drawer"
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

  function applyPanelState(entry, shouldOpen, opts = {}) {
    const panel = resolveEl(entry.panel);
    if (!panel) return null;
    const hiddenClass = entry.hiddenClass || "hidden";
    panel.classList.toggle(hiddenClass, !shouldOpen);
    if (entry.useHiddenAttr) {
      if (shouldOpen) {
        panel.removeAttribute("hidden");
      } else {
        panel.setAttribute("hidden", "");
      }
    }
    panel.setAttribute("aria-hidden", shouldOpen ? "false" : "true");
    try { panel.inert = !shouldOpen; } catch { /* ignore */ }
    if (shouldOpen) {
      panel.removeAttribute("inert");
    } else {
      panel.setAttribute("inert", "");
    }
    applyInertTargets(entry, panel, shouldOpen && opts.inertBackground !== false);

    const triggers = resolveTriggers(entry);
    for (const trig of triggers) {
      trig.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
      if (panel.id && !trig.getAttribute("aria-controls")) {
        trig.setAttribute("aria-controls", panel.id);
      }
      if (entry.activeClassOnTrigger) {
        trig.classList.toggle(entry.activeClassOnTrigger, shouldOpen);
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
      try { target = entry.initialFocus(panel, opts); } catch { target = null; }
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
      try { target.focus(); } catch { /* ignore */ }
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
        } catch { /* ignore */ }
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
      if ((e.key !== "Escape" && e.key !== "Tab") || e.defaultPrevented) return;
      if (hasHigherPriorityModal()) return;
      // Prune any overlays closed externally
      for (let i = openStack.length - 1; i >= 0; i--) {
        const entry = registry.get(openStack[i]);
        if (!entry || !isPanelOpen(entry)) {
          openStack.splice(i, 1);
        }
      }
      if (e.key === "Escape") {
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
        return;
      }

      if (e.key === "Tab") {
        const active = typeof document !== "undefined" ? document.activeElement : null;
        for (let i = openStack.length - 1; i >= 0; i--) {
          const entry = registry.get(openStack[i]);
          if (!entry || !isPanelOpen(entry)) continue;
          const panel = resolveEl(entry.panel);
          if (!panel) continue;
          if (!entry.trapFocus) {
            if (active && typeof panel.contains === "function" && panel.contains(active)) {
              return;
            }
            continue;
          }
          const focusables = getFocusableIn(panel);
          if (focusables.length === 0) {
            e.preventDefault();
            if (!panel.hasAttribute("tabindex")) {
              panel.setAttribute("tabindex", "-1");
            }
            if (typeof panel.focus === "function") {
              try { panel.focus(); } catch { /* ignore */ }
            }
            return;
          }
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (!panel.contains(active)) {
            e.preventDefault();
            const target = e.shiftKey ? last : first;
            if (target && typeof target.focus === "function") {
              try { target.focus(); } catch { /* ignore */ }
            }
            return;
          }
          if (e.shiftKey) {
            if (active === first || active === panel) {
              e.preventDefault();
              if (typeof last.focus === "function") {
                try { last.focus(); } catch { /* ignore */ }
              }
            }
          } else if (active === last) {
            e.preventDefault();
            if (typeof first.focus === "function") {
              try { first.focus(); } catch { /* ignore */ }
            }
          }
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
    const existing = registry.get(id);
    if (existing && existing._inertedState && existing._inertedState.size > 0) {
      applyInertTargets(existing, resolveEl(existing.panel), false);
    }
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
      trapFocus: Boolean(config.trapFocus),
      inertTargets: Array.isArray(config.inertTargets) ? config.inertTargets : [],
      onOpen: typeof config.onOpen === "function" ? config.onOpen : null,
      onClose: typeof config.onClose === "function" ? config.onClose : null,
      lastTrigger: null,
      _inertedState: new Map(),
    };
    registry.set(id, entry);
    // Synchronize initial DOM state without moving focus
    const currentlyOpen = isPanelOpen(entry);
    applyPanelState(entry, currentlyOpen, { inertBackground: false });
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

    applyPanelState(entry, true, opts);
    pushToStack(id);
    if (entry.onOpen) {
      try { entry.onOpen(panel, opts); } catch { /* ignore */ }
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
      try { entry.onClose(panel, opts); } catch { /* ignore */ }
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
      } catch { /* ignore */ }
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
          } catch { /* ignore */ }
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
        } catch { /* ignore */ }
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

export let _modalA11yInitialized = false;
export let _modalA11yController = null;

export function setupModalAccessibilityController() {
  if (_modalA11yInitialized) return _modalA11yController;
  _modalA11yInitialized = true;

  const FOCUSABLE_SELECTOR = [
    "a[href]",
    "area[href]",
    "button:not([disabled])",
    'input:not([disabled]):not([type="hidden"])',
    "select:not([disabled])",
    "textarea:not([disabled])",
    "iframe",
    "object",
    "embed",
    '[contenteditable]:not([contenteditable="false"])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(", ");

  const MANAGED_DIALOG_SELECTOR = '.modal-backdrop, [role="dialog"][aria-modal="true"]:not(#artifact-preview-drawer):not(#projects-workspaces-drawer), #chat-interactive-dock, #cowork-handoff-modal';
  const DESTRUCTIVE_SELECTOR = ".btn-danger, .btn-danger-solid";
  const DESTRUCTIVE_MODAL_IDS = new Set([
    "model-delete-confirm-modal",
    "api-key-remove-modal",
  ]);
  const SKIP_INERT_TAGS = new Set(["SCRIPT", "STYLE", "LINK", "META", "TEMPLATE", "NOSCRIPT"]);
  const INERT_EXEMPT_ATTR =
    (typeof window !== "undefined" &&
      window.HugurA11y &&
      typeof window.HugurA11y.INERT_EXEMPT_ATTR === "string" &&
      window.HugurA11y.INERT_EXEMPT_ATTR) ||
    "data-a11y-inert-exempt";
  const INERT_EXEMPT_SELECTOR = `[${INERT_EXEMPT_ATTR}="true"]`;

  const openStack = []; // [{ modal, previousFocus }]
  const focusHistory = [];
  const inertedElements = new Set();

  function isInertExempt(el) {
    if (!el) return false;
    if (typeof el.getAttribute === "function" && el.getAttribute(INERT_EXEMPT_ATTR) === "true") {
      return true;
    }
    if (typeof el.matches === "function" && el.matches(INERT_EXEMPT_SELECTOR)) {
      return true;
    }
    if (typeof el.querySelector === "function" && el.querySelector(INERT_EXEMPT_SELECTOR)) {
      return true;
    }
    return false;
  }

  function recordFocus(el) {
    if (!el || el === document || el === window) return;
    if (focusHistory[focusHistory.length - 1] !== el) {
      focusHistory.push(el);
      if (focusHistory.length > 20) focusHistory.shift();
    }
  }

  function clearInert(el) {
    if (!el) return;
    try { el.inert = false; } catch { /* ignore */ }
    el.removeAttribute("inert");
  }

  function applyInert(el) {
    if (!el) return;
    try { el.inert = true; } catch { /* ignore */ }
    el.setAttribute("inert", "");
  }

  function syncInertState() {
    const desiredInert = new Set();

    if (openStack.length > 0) {
      const topModal = openStack[openStack.length - 1].modal;
      if (topModal && isModalVisible(topModal)) {
        const toastContainer = document.getElementById("toast-container");
        const livePolite = document.getElementById("hugur-a11y-live-polite");
        const liveAssertive = document.getElementById("hugur-a11y-live-assertive");
        const ancestors = new Set();

        let cur = topModal;
        while (cur && cur !== document.body && cur !== document.documentElement) {
          ancestors.add(cur);
          cur = cur.parentElement;
        }

        for (const node of ancestors) {
          const parent = node.parentElement;
          if (!parent) continue;
          for (const sibling of parent.children) {
            if (ancestors.has(sibling)) continue;
            if (SKIP_INERT_TAGS.has(sibling.tagName)) continue;
            if (isInertExempt(sibling)) continue;
            if (toastContainer && (sibling === toastContainer || sibling.contains(toastContainer))) continue;
            if (livePolite && (sibling === livePolite || sibling.contains(livePolite))) continue;
            if (liveAssertive && (sibling === liveAssertive || sibling.contains(liveAssertive))) continue;
            desiredInert.add(sibling);
          }
        }
      }
    }

    for (const el of Array.from(inertedElements)) {
      if (!desiredInert.has(el)) {
        clearInert(el);
        inertedElements.delete(el);
      }
    }

    for (const el of desiredInert) {
      if (!inertedElements.has(el) && !el.inert && !el.hasAttribute("inert")) {
        applyInert(el);
        inertedElements.add(el);
      }
    }
  }

  function isDestructiveControl(el) {
    return Boolean(el && typeof el.matches === "function" && el.matches(DESTRUCTIVE_SELECTOR));
  }

  function isDestructiveModal(modal) {
    if (!modal) return false;
    if (DESTRUCTIVE_MODAL_IDS.has(modal.id)) return true;
    if (modal.getAttribute("role") === "alertdialog") return true;
    const focusables = getFocusableElements(modal);
    return focusables.some((el) => isDestructiveControl(el));
  }

  document.addEventListener("focusin", (e) => {
    const target = e.target;
    if (openStack.length > 0) {
      const topModal = openStack[openStack.length - 1].modal;
      if (topModal && isModalVisible(topModal) && target && !topModal.contains(target)) {
        const toastContainer = document.getElementById("toast-container");
        if (!toastContainer || !toastContainer.contains(target)) {
          focusIntoModal(topModal);
          return;
        }
      }
    }
    recordFocus(target);
  }, true);

  function isModalVisible(modal) {
    if (!modal || !modal.isConnected) return false;
    if (modal.classList.contains("hidden")) return false;
    if (modal.style && modal.style.display === "none") return false;
    return true;
  }

  function getFocusableElements(container) {
    if (!container) return [];
    const nodes = Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR));
    const visible = nodes.filter((el) => {
      if (!el || !el.isConnected) return false;
      if (el.getAttribute("tabindex") === "-1" || el.tabIndex < 0) return false;
      if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
      if (el.closest(".hidden") || el.closest("[hidden]")) return false;
      if (el.closest("[inert]")) return false;
      if (el.getAttribute("aria-hidden") === "true") return false;
      if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
      if (typeof window.getComputedStyle === "function") {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
        if (el.offsetParent === null && (!cs || cs.position !== "fixed")) return false;
      }
      return true;
    });

    const checkedRadios = new Map();
    for (const el of visible) {
      if (el.tagName === "INPUT" && el.type === "radio" && el.name && el.checked) {
        checkedRadios.set(el.name, el);
      }
    }

    return visible.filter((el) => {
      if (el.tagName === "INPUT" && el.type === "radio" && el.name) {
        const checked = checkedRadios.get(el.name);
        if (checked && checked !== el) return false;
      }
      return true;
    });
  }

  function findPreviousFocusFor(modal) {
    const active = document.activeElement;
    if (active && active !== document.body && !modal.contains(active)) {
      return active;
    }
    for (let i = focusHistory.length - 1; i >= 0; i--) {
      const candidate = focusHistory[i];
      if (candidate && candidate.isConnected && !modal.contains(candidate)) {
        return candidate;
      }
    }
    return active && !modal.contains(active) ? active : null;
  }

  function focusIntoModal(modal) {
    if (!modal) return;
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    const focusables = getFocusableElements(modal);
    let target;
    if (isDestructiveModal(modal)) {
      target =
        focusables.find(
          (el) =>
            !isDestructiveControl(el) &&
            (/cancel/i.test(el.id || "") || el.classList.contains("btn-secondary"))
        ) ||
        focusables.find((el) => !isDestructiveControl(el)) ||
        modal;
    } else {
      target = focusables.length > 0 ? focusables[0] : modal;
    }
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch { /* ignore */ }
    }
  }

  function restoreFocus(previousFocus) {
    if (openStack.length > 0) {
      const top = openStack[openStack.length - 1].modal;
      if (top && isModalVisible(top)) {
        if (
          previousFocus &&
          top.contains(previousFocus) &&
          previousFocus.isConnected &&
          !previousFocus.disabled &&
          typeof previousFocus.focus === "function"
        ) {
          try {
            previousFocus.focus();
            if (document.activeElement === previousFocus) return;
          } catch { /* ignore */ }
        }
        if (!top.contains(document.activeElement)) {
          focusIntoModal(top);
        }
        return;
      }
    }
    if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
      try {
        previousFocus.focus();
        return;
      } catch { /* ignore */ }
    }
    if (document.body && typeof document.body.focus === "function") {
      try { document.body.focus(); } catch { /* ignore */ }
    }
  }

  function onModalOpened(modal) {
    if (typeof ensureContainerAccessibilityEnhanced === "function") {
      ensureContainerAccessibilityEnhanced(modal);
    }
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    const existingIdx = openStack.findIndex((entry) => entry.modal === modal);
    if (existingIdx !== -1) {
      syncInertState();
      return;
    }

    const previousFocus = findPreviousFocusFor(modal);
    openStack.push({ modal, previousFocus });
    syncInertState();

    if (
      !modal.contains(document.activeElement) ||
      (isDestructiveModal(modal) && isDestructiveControl(document.activeElement))
    ) {
      focusIntoModal(modal);
    }
  }

  function onModalClosed(modal, options = {}) {
    if (modal.classList.contains("hidden") && modal.style && modal.style.display) {
      modal.style.display = "";
    }
    const idx = openStack.findIndex((entry) => entry.modal === modal);
    if (idx === -1) {
      syncInertState();
      return null;
    }
    const [entry] = openStack.splice(idx, 1);
    syncInertState();
    if (!options.skipRestoreFocus) {
      restoreFocus(entry.previousFocus);
    }
    return entry.previousFocus || null;
  }

  function closeModalSync(modal, options = {}) {
    if (!modal) return null;
    return onModalClosed(modal, options);
  }

  _modalA11yController = {
    closeModalSync,
    restoreFocus,
    hasOpenModal: () =>
      openStack.length > 0 ||
      Array.from(document.querySelectorAll(MANAGED_DIALOG_SELECTOR)).some(isModalVisible),
  };

  function syncOpenModals() {
    const allModals = Array.from(document.querySelectorAll(MANAGED_DIALOG_SELECTOR));
    // Remove closed modals first
    let lastClosed = null;
    for (let i = openStack.length - 1; i >= 0; i--) {
      if (!isModalVisible(openStack[i].modal)) {
        const [entry] = openStack.splice(i, 1);
        lastClosed = entry;
      }
    }
    // Add newly visible modals
    for (const modal of allModals) {
      if (isModalVisible(modal) && !openStack.some((e) => e.modal === modal)) {
        onModalOpened(modal);
      }
    }
    syncInertState();
    if (lastClosed) {
      restoreFocus(lastClosed.previousFocus);
    }
  }

  const CONFIRMATION_MODAL_IDS = new Set([
    "online-consent-modal",
    "pai-dialog-modal",
    "model-delete-confirm-modal",
    "api-key-remove-modal",
    "settings-reset-confirm-modal",
  ]);

  function closeModalById(modal) {
    if (!modal) return;
    switch (modal.id) {
      case "preflight-modal":
        if (getLoadedFeatureModule("workspace_providers")?.dismissPreflightModal) {
          callIfLoaded("workspace_providers", "dismissPreflightModal");
          return;
        }
        break;
      case "model-delete-confirm-modal":
        callIfLoaded("hardware_fit", "closeDeleteModelModal");
        return;
      case "settings-reset-confirm-modal":
        if (typeof window._closeSettingsResetModal === "function") {
          window._closeSettingsResetModal();
        }
        return;
      case "model-install-modal": {
        const btn = document.getElementById("btn-close-install-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "writing-style-modal": {
        const btn = document.getElementById("btn-close-style-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "cowork-handoff-modal":
        if (typeof window.closeCoworkHandoffModal === "function") {
          window.closeCoworkHandoffModal();
          return;
        }
        break;
      case "api-key-modal":
        if (getLoadedFeatureModule("hardware_fit")?.closeApiKeyModal) {
          callIfLoaded("hardware_fit", "closeApiKeyModal");
          return;
        }
        break;
      case "api-key-remove-modal":
        callIfLoaded("hardware_fit", "closeRemoveKeyModal");
        return;
      case "online-consent-modal": {
        const btn = document.getElementById("btn-close-online-consent-modal");
        if (btn && !btn.disabled) {
          btn.click();
          return;
        }
        const cancelBtn = document.getElementById("btn-cancel-online-consent-modal");
        if (cancelBtn && !cancelBtn.disabled) {
          cancelBtn.click();
          return;
        }
        return;
      }
      case "update-modal": {
        const btn = document.getElementById("btn-close-update-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "pai-dialog-modal": {
        const btn = document.getElementById("pai-dialog-close");
        if (btn && !btn.disabled) {
          btn.click();
          return;
        }
        const cancelBtn = document.getElementById("pai-dialog-cancel");
        if (cancelBtn && !cancelBtn.disabled) {
          cancelBtn.click();
          return;
        }
        return;
      }
      case "memory-optimizer-modal":
        if (typeof closeMemoryOptimizerModal === "function") {
          closeMemoryOptimizerModal();
          return;
        }
        break;
      case "chat-interactive-dock":
        if (typeof hideChatInteractiveDock === "function") {
          hideChatInteractiveDock();
          return;
        }
        break;
      case "mcp-secret-modal":
        if (getLoadedFeatureModule("virtual_office")?.closeMcpSecretModal) {
          callIfLoaded("virtual_office", "closeMcpSecretModal");
          return;
        }
        break;
      case "skill-distill-modal": {
        const btn = document.getElementById("btn-close-skill-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "attachment-preview-modal":
        if (typeof closeAttachmentPreviewModal === "function") {
          closeAttachmentPreviewModal();
          return;
        }
        break;
      case "command-palette-modal":
        if (typeof closeCommandPalette === "function") {
          closeCommandPalette();
          return;
        }
        break;
      case "shortcuts-help-modal":
        if (typeof closeShortcutsHelpModal === "function") {
          closeShortcutsHelpModal();
          return;
        }
        break;
      case "chat-import-modal":
        if (getLoadedFeatureModule("import_modal")?.closeChatImportModal) {
          callIfLoaded("import_modal", "closeChatImportModal");
          return;
        }
        break;
      case "hub-import-drawer":
        if (typeof window.closeHubImportDrawer === "function") {
          window.closeHubImportDrawer();
          return;
        }
        break;
      case "model-load-settings-drawer":
        if (getLoadedFeatureModule("load_settings_drawer")?.closeModelLoadSettingsDrawer) {
          callIfLoaded("load_settings_drawer", "closeModelLoadSettingsDrawer");
          return;
        }
        break;
      case "prompt-variables-modal":
        if (getLoadedFeatureModule("compare")?.closePromptVariablesModal) {
          callIfLoaded("compare", "closePromptVariablesModal", { cancelled: true });
          return;
        }
        break;
      case "hugur-mcp-app-drawer":
        if (window.HugurMcpAppHost && typeof window.HugurMcpAppHost.closePane === "function") {
          window.HugurMcpAppHost.closePane();
          return;
        }
        break;
      default:
        break;
    }

    if (CONFIRMATION_MODAL_IDS.has(modal.id)) {
      return;
    }

    const fallbackClose = modal.querySelector(".btn-close-modal");
    if (fallbackClose) {
      fallbackClose.click();
    }
    if (isModalVisible(modal)) {
      modal.classList.add("hidden");
      modal.style.display = "none";
    }
  }

  const modals = Array.from(document.querySelectorAll(MANAGED_DIALOG_SELECTOR));
  const observer = new MutationObserver((mutations) => {
    const seen = new Set();
    for (const m of mutations) {
      if (m.target && !seen.has(m.target)) {
        seen.add(m.target);
        if (isModalVisible(m.target)) {
          onModalOpened(m.target);
        } else {
          onModalClosed(m.target);
        }
      }
    }
  });

  for (const modal of modals) {
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    observer.observe(modal, { attributes: true, attributeFilter: ["class", "style"] });
    if (isModalVisible(modal)) {
      onModalOpened(modal);
    }
  }

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" && e.key !== "Tab") return;

    syncOpenModals();
    if (openStack.length === 0) return;

    const topEntry = openStack[openStack.length - 1];
    const topModal = topEntry && topEntry.modal;
    if (!topModal || !isModalVisible(topModal)) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeModalById(topModal);
      syncOpenModals();
      if (
        isModalVisible(topModal) &&
        (!topModal.contains(document.activeElement) ||
          (document.activeElement && document.activeElement.disabled))
      ) {
        focusIntoModal(topModal);
      }
      return;
    }

    if (e.key === "Tab") {
      const focusables = getFocusableElements(topModal);
      if (focusables.length === 0) {
        e.preventDefault();
        focusIntoModal(topModal);
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;

      if (!topModal.contains(active)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
        return;
      }

      if (e.shiftKey) {
        if (active === first || active === topModal) {
          e.preventDefault();
          last.focus();
        }
      } else if (active === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }, true);

  function getTopModal() {
    syncOpenModals();
    if (openStack.length === 0) return null;
    const topModal = openStack[openStack.length - 1].modal;
    return topModal && isModalVisible(topModal) ? topModal : null;
  }

  function hasOpenModal() {
    return getTopModal() !== null;
  }

  function closeModal(modal, options = {}) {
    if (!modal) return { closed: false, previousFocus: null };
    const skipRestoreFocus = Boolean(
      options && typeof options === "object" && !(options instanceof Event) && options.skipRestoreFocus
    );

    let idx = openStack.findIndex((entry) => entry.modal === modal);
    let wasOpen = idx !== -1;
    let previousFocus = null;

    if (!wasOpen && isModalVisible(modal)) {
      wasOpen = true;
      previousFocus = findPreviousFocusFor(modal);
    }

    modal.classList.add("hidden");
    if (modal.style && modal.style.display) {
      modal.style.display = "";
    }

    idx = openStack.findIndex((entry) => entry.modal === modal);
    if (idx !== -1) {
      const [entry] = openStack.splice(idx, 1);
      previousFocus = entry.previousFocus || previousFocus;
    }

    if (wasOpen) {
      syncInertState();
      if (!skipRestoreFocus) {
        restoreFocus(previousFocus);
      }
    }

    return { closed: wasOpen, previousFocus };
  }

  _modalA11yController = {
    hasOpenModal,
    getTopModal,
    closeModal,
    closeModalSync,
    restoreFocus,
  };
  return _modalA11yController;
}

// Cross-module state setters
export function __set__modalA11yController(next) {
  _modalA11yController = next;
  return _modalA11yController;
}
export function __set__modalA11yInitialized(next) {
  _modalA11yInitialized = next;
  return _modalA11yInitialized;
}
