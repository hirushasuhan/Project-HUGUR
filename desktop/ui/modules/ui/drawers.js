// HUGUR Studio ES Module: ui/drawers.js
import { setPromptsDrawerOpen } from "../chat/compare.js";
import { toggleBranchesDrawer } from "../chat/dag_branches.js";
import { closeFolderSettingsDrawer } from "../chat/folders.js";
import { setParamsInspectorOpen } from "../chat/inference_params.js";
import { setProjectsWorkspacesDrawerOpen } from "../chat/renderer.js";
import { setVramInspectorDrawerOpen } from "../diagnostics/telemetry_bar.js";
import { syncChatHeaderCompactMode } from "../models/hardware_fit.js";
import { closeModelLoadSettingsDrawer } from "../models/load_settings_drawer.js";
import { closePresetEditorDrawer } from "../presets/presets_controller.js";
import { setDocumentsDrawerOpen } from "../rag/documents_drawer.js";
import { TrustStateStore } from "../security/trust_drawer.js";
import { closeDeveloperLogInspector } from "../settings/local_server.js";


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
