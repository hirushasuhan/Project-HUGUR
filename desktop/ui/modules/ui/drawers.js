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

  register(id, descriptor) {
    if (!id || !descriptor || typeof descriptor.close !== "function") return;
    this._drawers.set(String(id), {
      isOpen: typeof descriptor.isOpen === "function" ? descriptor.isOpen : () => false,
      close: descriptor.close,
    });
  },

  beforeOpen(openingId) {
    const target = String(openingId || "");
    this._drawers.forEach((entry, id) => {
      if (id === target) return;
      try {
        if (entry.isOpen()) {
          entry.close({ restoreFocus: false });
        }
      } catch (_) {}
    });
  },
};

if (typeof window !== "undefined") {
  window.RightDrawerCoordinator = RightDrawerCoordinator;
}

RightDrawerCoordinator.register("params", {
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


registerCompatGlobals({ hasOpenModalForDrawerEscape, RightDrawerCoordinator }, "ui/drawers.js");
