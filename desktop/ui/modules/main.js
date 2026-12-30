/**
 * HUGUR Studio Native ES Module Entrypoint.
 * Loaded directly by desktop/ui/index.html via <script type="module" src="modules/main.js">.
 * Zero build step, strictly offline local assets, script-src 'self' CSP compliant.
 */

import "./state/store.js";
import "./client/bridge.js";
import "./client/lifecycle.js";
import "./chat/followups.js";
import "./chat/inference_params.js";
import "./ui/drawers.js";
import "./rag/documents_drawer.js";
import "./presets/presets_controller.js";
import "./chat/history_db.js";
import "./chat/dag_branches.js";
import "./chat/archiving.js";
import "./chat/bulk_select.js";
import "./chat/import_modal.js";
import "./chat/folders.js";
import "./chat/generation.js";
import "./chat/dispatcher.js";
import "./chat/renderer.js";
import "./security/trust_drawer.js";
import "./office/virtual_office.js";
import "./models/hardware_fit.js";
import "./projects/workspace_providers.js";
import "./settings/preflight_runtime.js";
import "./diagnostics/health_logs.js";
import "./settings/updater_controller.js";
import "./cowork/cowork_controller.js";
import "./diagnostics/telemetry_bar.js";
import "./models/header_memory.js";
import "./models/model_hub.js";
import "./ui/command_palette.js";
import "./settings/local_server.js";
import "./models/load_settings_drawer.js";
import "./chat/compare.js";

import * as stateStoreMod from "./state/store.js";
import * as clientBridgeMod from "./client/bridge.js";
import * as clientLifecycleMod from "./client/lifecycle.js";
import * as chatFollowupsMod from "./chat/followups.js";
import * as chatInferenceParamsMod from "./chat/inference_params.js";
import * as uiDrawersMod from "./ui/drawers.js";
import * as ragDocumentsDrawerMod from "./rag/documents_drawer.js";
import * as presetsControllerMod from "./presets/presets_controller.js";
import * as chatHistoryDbMod from "./chat/history_db.js";
import * as chatDagBranchesMod from "./chat/dag_branches.js";
import * as chatArchivingMod from "./chat/archiving.js";
import * as chatBulkSelectMod from "./chat/bulk_select.js";
import * as chatImportModalMod from "./chat/import_modal.js";
import * as chatFoldersMod from "./chat/folders.js";
import * as chatGenerationMod from "./chat/generation.js";
import * as chatDispatcherMod from "./chat/dispatcher.js";
import * as chatRendererMod from "./chat/renderer.js";
import * as securityTrustDrawerMod from "./security/trust_drawer.js";
import * as officeVirtualOfficeMod from "./office/virtual_office.js";
import * as modelsHardwareFitMod from "./models/hardware_fit.js";
import * as projectsWorkspaceProvidersMod from "./projects/workspace_providers.js";
import * as settingsPreflightRuntimeMod from "./settings/preflight_runtime.js";
import * as diagnosticsHealthLogsMod from "./diagnostics/health_logs.js";
import * as settingsUpdaterControllerMod from "./settings/updater_controller.js";
import * as coworkControllerMod from "./cowork/cowork_controller.js";
import * as diagnosticsTelemetryBarMod from "./diagnostics/telemetry_bar.js";
import * as modelsHeaderMemoryMod from "./models/header_memory.js";
import * as modelsModelHubMod from "./models/model_hub.js";
import * as uiCommandPaletteMod from "./ui/command_palette.js";
import * as settingsLocalServerMod from "./settings/local_server.js";
import * as modelsLoadSettingsDrawerMod from "./models/load_settings_drawer.js";
import * as chatCompareMod from "./chat/compare.js";
import { registerLegacyScriptGlobals } from "./compat/globals.js";

export const LOADED_UI_MODULES = Object.freeze([
  "state/store.js",
  "client/bridge.js",
  "client/lifecycle.js",
  "chat/followups.js",
  "chat/inference_params.js",
  "ui/drawers.js",
  "rag/documents_drawer.js",
  "presets/presets_controller.js",
  "chat/history_db.js",
  "chat/dag_branches.js",
  "chat/archiving.js",
  "chat/bulk_select.js",
  "chat/import_modal.js",
  "chat/folders.js",
  "chat/generation.js",
  "chat/dispatcher.js",
  "chat/renderer.js",
  "security/trust_drawer.js",
  "office/virtual_office.js",
  "models/hardware_fit.js",
  "projects/workspace_providers.js",
  "settings/preflight_runtime.js",
  "diagnostics/health_logs.js",
  "settings/updater_controller.js",
  "cowork/cowork_controller.js",
  "diagnostics/telemetry_bar.js",
  "models/header_memory.js",
  "models/model_hub.js",
  "ui/command_palette.js",
  "settings/local_server.js",
  "models/load_settings_drawer.js",
  "chat/compare.js",
]);

const DOMAIN_MODULE_NAMESPACES = [
  stateStoreMod,
  clientBridgeMod,
  clientLifecycleMod,
  chatFollowupsMod,
  chatInferenceParamsMod,
  uiDrawersMod,
  ragDocumentsDrawerMod,
  presetsControllerMod,
  chatHistoryDbMod,
  chatDagBranchesMod,
  chatArchivingMod,
  chatBulkSelectMod,
  chatImportModalMod,
  chatFoldersMod,
  chatGenerationMod,
  chatDispatcherMod,
  chatRendererMod,
  securityTrustDrawerMod,
  officeVirtualOfficeMod,
  modelsHardwareFitMod,
  projectsWorkspaceProvidersMod,
  settingsPreflightRuntimeMod,
  diagnosticsHealthLogsMod,
  settingsUpdaterControllerMod,
  coworkControllerMod,
  diagnosticsTelemetryBarMod,
  modelsHeaderMemoryMod,
  modelsModelHubMod,
  uiCommandPaletteMod,
  settingsLocalServerMod,
  modelsLoadSettingsDrawerMod,
  chatCompareMod,
];

// Expose ONLY the verified legacy-script symbols required by classic <script> helpers.
registerLegacyScriptGlobals({
  API_BASE: {
    __descriptor: true,
    get: () => stateStoreMod.uiState.API_BASE,
    set: (next) => {
      stateStoreMod.uiState.API_BASE = next;
    },
  },
  DisclosureOverlayController: modelsModelHubMod.DisclosureOverlayController,
  RightDrawerCoordinator: uiDrawersMod.RightDrawerCoordinator,
  applyDoctorHardwareTelemetry: projectsWorkspaceProvidersMod.applyDoctorHardwareTelemetry,
  closeChatToolsMenu: modelsHardwareFitMod.closeChatToolsMenu,
  getAdaptiveStreamRenderIntervalMs: chatDispatcherMod.getAdaptiveStreamRenderIntervalMs,
  hugurOpenExternalUrl: stateStoreMod.hugurOpenExternalUrl,
  sanitizeUrl: stateStoreMod.sanitizeUrl,
  setDocumentsDrawerOpen: ragDocumentsDrawerMod.setDocumentsDrawerOpen,
  showPaiConfirm: securityTrustDrawerMod.showPaiConfirm,
  showToast: clientLifecycleMod.showToast,
  syncChatToolsBadge: modelsHardwareFitMod.syncChatToolsBadge,
  toggleBranchesDrawer: chatDagBranchesMod.toggleBranchesDrawer,
});

// Automated browser test harness hook (strictly inactive in production Tauri/browser & Node).
if (typeof navigator !== "undefined" && navigator.webdriver === true) {
  for (const modNs of DOMAIN_MODULE_NAMESPACES) {
    for (const [key, value] of Object.entries(modNs)) {
      if (value === undefined) continue;
      try {
        const desc = Object.getOwnPropertyDescriptor(globalThis, key);
        if (!desc || desc.configurable) {
          Object.defineProperty(globalThis, key, {
            value,
            writable: true,
            configurable: true,
            enumerable: true,
          });
        }
      } catch {
        // Ignore read-only host globals
      }
    }
  }
  for (const key of Object.keys(stateStoreMod.uiState)) {
    try {
      const desc = Object.getOwnPropertyDescriptor(globalThis, key);
      if (!desc || desc.configurable) {
        Object.defineProperty(globalThis, key, {
          get: () => stateStoreMod.uiState[key],
          set: (next) => {
            stateStoreMod.uiState[key] = next;
          },
          configurable: true,
          enumerable: true,
        });
      }
    } catch {
      // Ignore read-only host globals
    }
  }
}
