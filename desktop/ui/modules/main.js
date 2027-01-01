/**
 * HUGUR Studio Native ES Module Entrypoint.
 * Loaded directly by desktop/ui/index.html via <script type="module" src="modules/main.js">.
 * Zero build step, strictly offline local assets, script-src 'self' CSP compliant.
 */

import "./core/feature_loader.js";
import "./state/store.js";
import "./state/workspace_context_store.js";
import "./client/bridge.js";
import "./client/lifecycle.js";
import "./chat/followups.js";
import "./chat/inference_params.js";
import "./ui/drawers.js";
import "./chat/history_db.js";
import "./chat/dag_branches.js";
import "./chat/archiving.js";
import "./chat/bulk_select.js";
import "./chat/folders.js";
import "./chat/generation.js";
import "./chat/dispatcher.js";
import "./chat/renderer.js";
import "./diagnostics/telemetry_bar.js";
import "./models/header_memory.js";
import "./ui/command_palette.js";

import * as featureLoaderMod from "./core/feature_loader.js";
import * as stateStoreMod from "./state/store.js";
import * as stateWorkspaceContextStoreMod from "./state/workspace_context_store.js";
import * as clientBridgeMod from "./client/bridge.js";
import * as clientLifecycleMod from "./client/lifecycle.js";
import * as chatFollowupsMod from "./chat/followups.js";
import * as chatInferenceParamsMod from "./chat/inference_params.js";
import * as uiDrawersMod from "./ui/drawers.js";
import * as chatHistoryDbMod from "./chat/history_db.js";
import * as chatDagBranchesMod from "./chat/dag_branches.js";
import * as chatArchivingMod from "./chat/archiving.js";
import * as chatBulkSelectMod from "./chat/bulk_select.js";
import * as chatFoldersMod from "./chat/folders.js";
import * as chatGenerationMod from "./chat/generation.js";
import * as chatDispatcherMod from "./chat/dispatcher.js";
import * as chatRendererMod from "./chat/renderer.js";
import * as diagnosticsTelemetryBarMod from "./diagnostics/telemetry_bar.js";
import * as modelsHeaderMemoryMod from "./models/header_memory.js";
import * as uiCommandPaletteMod from "./ui/command_palette.js";
import { registerLegacyScriptGlobals } from "./compat/globals.js";

export const CORE_UI_MODULES = Object.freeze([
  "core/feature_loader.js",
  "state/store.js",
  "state/workspace_context_store.js",
  "client/bridge.js",
  "client/lifecycle.js",
  "chat/followups.js",
  "chat/inference_params.js",
  "ui/drawers.js",
  "chat/history_db.js",
  "chat/dag_branches.js",
  "chat/archiving.js",
  "chat/bulk_select.js",
  "chat/folders.js",
  "chat/generation.js",
  "chat/dispatcher.js",
  "chat/renderer.js",
  "diagnostics/telemetry_bar.js",
  "models/header_memory.js",
  "ui/command_palette.js",
]);

export const LAZY_UI_MODULES = Object.freeze([
  "rag/documents_drawer.js",
  "presets/presets_controller.js",
  "chat/import_modal.js",
  "chat/python_runner.js",
  "security/trust_drawer.js",
  "office/virtual_office.js",
  "models/hardware_fit.js",
  "projects/workspace_providers.js",
  "settings/preflight_runtime.js",
  "settings/web_search.js",
  "diagnostics/health_logs.js",
  "settings/updater_controller.js",
  "cowork/cowork_controller.js",
  "models/model_hub.js",
  "settings/local_server.js",
  "models/load_settings_drawer.js",
  "chat/compare.js",
]);

export const ALL_UI_MODULES = Object.freeze([
  ...CORE_UI_MODULES,
  ...LAZY_UI_MODULES,
]);

// Backwards-compatible manifest listing all 35 domain ES modules
export const LOADED_UI_MODULES = Object.freeze([
  ...CORE_UI_MODULES.filter((m) => m !== "core/feature_loader.js"),
  ...LAZY_UI_MODULES,
]);

const DOMAIN_MODULE_NAMESPACES = [
  featureLoaderMod,
  stateStoreMod,
  stateWorkspaceContextStoreMod,
  clientBridgeMod,
  clientLifecycleMod,
  chatFollowupsMod,
  chatInferenceParamsMod,
  uiDrawersMod,
  chatHistoryDbMod,
  chatDagBranchesMod,
  chatArchivingMod,
  chatBulkSelectMod,
  chatFoldersMod,
  chatGenerationMod,
  chatDispatcherMod,
  chatRendererMod,
  diagnosticsTelemetryBarMod,
  modelsHeaderMemoryMod,
  uiCommandPaletteMod,
];

// Expose ONLY the verified legacy-script symbols required by classic <script> helpers.
registerLegacyScriptGlobals({
  API_BASE: {
    __descriptor: true,
    get: () => stateStoreMod.API_BASE,
    set: (next) => {
      stateStoreMod.__set_API_BASE(next);
    },
  },
  DisclosureOverlayController: uiDrawersMod.DisclosureOverlayController,
  RightDrawerCoordinator: uiDrawersMod.RightDrawerCoordinator,
  applyDoctorHardwareTelemetry: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "applyDoctorHardwareTelemetry", ...args),
  closeChatToolsMenu: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "closeChatToolsMenu", ...args),
  getAdaptiveStreamRenderIntervalMs: chatDispatcherMod.getAdaptiveStreamRenderIntervalMs,
  hugurOpenExternalUrl: stateStoreMod.hugurOpenExternalUrl,
  sanitizeUrl: stateStoreMod.sanitizeUrl,
  setDocumentsDrawerOpen: (...args) =>
    featureLoaderMod.invokeLazyFeature("documents_drawer", "setDocumentsDrawerOpen", ...args),
  showPaiConfirm: (...args) =>
    featureLoaderMod.invokeLazyFeature("trust_drawer", "showPaiConfirm", ...args),
  showToast: clientLifecycleMod.showToast,
  syncChatToolsBadge: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "syncChatToolsBadge", ...args),
  toggleBranchesDrawer: chatDagBranchesMod.toggleBranchesDrawer,
});

// Automated browser test harness hook (strictly inactive in production Tauri/browser & Node).
if (typeof navigator !== "undefined" && navigator.webdriver === true) {
  for (const modNs of DOMAIN_MODULE_NAMESPACES) {
    for (const key of Object.keys(modNs)) {
      if (key.startsWith("__set_")) continue;
      const setter = modNs[`__set_${key}`];
      try {
        const desc = Object.getOwnPropertyDescriptor(globalThis, key);
        if (!desc || desc.configurable) {
          if (typeof setter === "function") {
            Object.defineProperty(globalThis, key, {
              get: () => modNs[key],
              set: (next) => {
                setter(next);
              },
              configurable: true,
              enumerable: true,
            });
          } else if (modNs[key] !== undefined) {
            Object.defineProperty(globalThis, key, {
              value: modNs[key],
              writable: true,
              configurable: true,
              enumerable: true,
            });
          }
        }
      } catch {
        // Ignore read-only host globals
      }
    }
  }
}
