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
import "./ui/input_debounce.js";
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
import * as uiInputDebounceMod from "./ui/input_debounce.js";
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
import { onDomReady, registerLegacyScriptGlobals } from "./compat/globals.js";

export const CORE_UI_MODULES = Object.freeze([
  "core/feature_loader.js",
  "state/store.js",
  "state/workspace_context_store.js",
  "client/bridge.js",
  "client/lifecycle.js",
  "chat/followups.js",
  "chat/inference_params.js",
  "ui/drawers.js",
  "ui/input_debounce.js",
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

// Backwards-compatible manifest listing all 36 domain ES modules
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
  uiInputDebounceMod,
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

// Composition-root dependency inversion wiring (strict downward layer order)
stateStoreMod.initStoreBrowserHooks();
clientLifecycleMod.initLifecycleBrowserHooks();

stateStoreMod.registerUiActionHandlers({
  setChatHistoryCollapsed: chatHistoryDbMod.setChatHistoryCollapsed,
  syncChatHeaderCompactMode: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "syncChatHeaderCompactMode", ...args),
  dismissPreflightModal: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "dismissPreflightModal", ...args),
  closeDeleteModelModal: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "closeDeleteModelModal", ...args),
  closeApiKeyModal: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "closeApiKeyModal", ...args),
  closeRemoveKeyModal: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "closeRemoveKeyModal", ...args),
  closeMemoryOptimizerModal: modelsHeaderMemoryMod.closeMemoryOptimizerModal,
  hideChatInteractiveDock: chatRendererMod.hideChatInteractiveDock,
  closeMcpSecretModal: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "closeMcpSecretModal", ...args),
  closeAttachmentPreviewModal: chatFollowupsMod.closeAttachmentPreviewModal,
  closeChatImportModal: (...args) =>
    featureLoaderMod.callIfLoaded("import_modal", "closeChatImportModal", ...args),
  closeModelLoadSettingsDrawer: (...args) =>
    featureLoaderMod.callIfLoaded("load_settings_drawer", "closeModelLoadSettingsDrawer", ...args),
  closePromptVariablesModal: (...args) =>
    featureLoaderMod.callIfLoaded("compare", "closePromptVariablesModal", ...args),
});

stateWorkspaceContextStoreMod.configureWorkspaceContextBridge({
  fetchBridgeJson: clientBridgeMod.fetchBridgeJson,
  runBridgeAction: clientBridgeMod.runBridgeAction,
});

clientBridgeMod.registerBridgeHooks({
  updateEngineHealthPopoverState: (...args) =>
    featureLoaderMod.callIfLoaded("health_logs", "updateEngineHealthPopoverState", ...args),
  checkServerHealth: clientBridgeMod.checkServerHealth,
  maybePrependHistoryOnScroll: chatDagBranchesMod._maybePrependHistoryOnScroll,
  syncMemoryToggleUI: chatArchivingMod.syncMemoryToggleUI,
  setAutoTitleEnabled: chatBulkSelectMod.setAutoTitleEnabled,
  isAutoTitleEnabled: chatBulkSelectMod.isAutoTitleEnabled,
  populateTitleGenerationModelSelectors: chatBulkSelectMod.populateTitleGenerationModelSelectors,
  setTitleGenerationModel: chatBulkSelectMod.setTitleGenerationModel,
  getTitleGenerationModel: chatBulkSelectMod.getTitleGenerationModel,
  getAvailableModels: () => featureLoaderMod.getLoadedFeatureModule("hardware_fit")?.availableModels || [],
});

featureLoaderMod.registerBeforeFeatureInit("health_logs", (healthLogsMod) => {
  if (!healthLogsMod || typeof healthLogsMod.registerHealthLogsHooks !== "function") return;
  healthLogsMod.registerHealthLogsHooks({
    getDisclosureOverlayController: () => uiDrawersMod.DisclosureOverlayController,
    shouldBlockGlobalShortcutForModal: uiCommandPaletteMod.shouldBlockGlobalShortcutForModal,
    navigateToSettingsDiagnostics: (...args) =>
      featureLoaderMod.invokeLazyFeature("preflight_runtime", "navigateToSettingsDiagnostics", ...args),
    reportIssueUrl:
      featureLoaderMod.getLoadedFeatureModule("preflight_runtime")?.HUGUR_REPORT_ISSUE_URL ||
      "https://github.com/hirushasuhan/Project-HUGUR/issues/new/choose",
  });
  healthLogsMod.assertHealthLogsHooksRegistered();
});

diagnosticsTelemetryBarMod.registerTelemetryBarHooks({
  getAvailableModels: () => featureLoaderMod.getLoadedFeatureModule("hardware_fit")?.availableModels || [],
  renderInstalledModels: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "renderInstalledModels", ...args),
  applyMemoryStatusPayload: modelsHeaderMemoryMod.applyMemoryStatusPayload,
  refreshMemoryOptimizerPill: modelsHeaderMemoryMod.refreshMemoryOptimizerPill,
  updateModelTriggerStatusBadge: modelsHeaderMemoryMod.updateModelTriggerStatusBadge,
  getDisclosureOverlayController: () => uiDrawersMod.DisclosureOverlayController,
});

uiCommandPaletteMod.registerCommandPaletteHooks({
  archiveAllChatSessions: chatArchivingMod.archiveAllChatSessions,
  archiveChatSession: chatArchivingMod.archiveChatSession,
  openArchivedChatsModal: chatArchivingMod.openArchivedChatsModal,
  getChatSearchSnippet: chatBulkSelectMod.getChatSearchSnippet,
  isSessionGenerating: chatBulkSelectMod.isSessionGenerating,
  matchChatSearchWithSnippet: chatBulkSelectMod.matchChatSearchWithSnippet,
  matchesChatSearch: chatBulkSelectMod.matchesChatSearch,
  getActiveSessionId: () => chatDagBranchesMod.activeSessionId,
  confirmLeaveTemporaryChatIfNeeded: chatDagBranchesMod.confirmLeaveTemporaryChatIfNeeded,
  createNewChatSession: chatDagBranchesMod.createNewChatSession,
  createNewTemporaryChatSession: chatDagBranchesMod.createNewTemporaryChatSession,
  discardTemporarySession: chatDagBranchesMod.discardTemporarySession,
  flushPendingHistoryRender: chatDagBranchesMod.flushPendingHistoryRender,
  switchChatSession: chatDagBranchesMod.switchChatSession,
  getZeroArgSlashCommands: () => chatFollowupsMod.ZERO_ARG_SLASH_COMMANDS,
  stopCurrentChatGeneration: chatGenerationMod.stopCurrentChatGeneration,
  getChatSearchDebounceMs: () => chatHistoryDbMod.CHAT_SEARCH_DEBOUNCE_MS,
  getChatHistoryStore: () => chatHistoryDbMod.chatHistoryStore,
  getChatSessions: () => chatHistoryDbMod.chatSessions,
  setChatHistoryCollapsed: chatHistoryDbMod.setChatHistoryCollapsed,
  getDisclosureOverlayController: () => uiDrawersMod.DisclosureOverlayController,
  getModalA11yController: () => uiDrawersMod._modalA11yController,
  getCurrentColorMode: () => clientBridgeMod.currentColorMode,
  setColorMode: clientBridgeMod.setColorMode,
  getActiveModel: () => featureLoaderMod.getLoadedFeatureModule("hardware_fit")?.activeModel || "",
  toggleTemporaryChatMode: chatDagBranchesMod.toggleTemporaryChatMode,
  createChatFolder: chatFoldersMod.createChatFolder,
  saveCurrentProjectFile: (...args) =>
    featureLoaderMod.callIfLoaded("trust_drawer", "saveCurrentProjectFile", ...args),
  copyToClipboard: chatRendererMod.copyToClipboard,
});

clientLifecycleMod.registerLifecycleHooks({
  refreshMemorySummaryCount: chatArchivingMod.refreshMemorySummaryCount,
  isSessionGenerating: chatBulkSelectMod.isSessionGenerating,
  saveTurnToSessionById: chatBulkSelectMod.saveTurnToSessionById,
  showSystemNotification: chatBulkSelectMod.showSystemNotification,
  syncSendButtonForActiveSession: chatBulkSelectMod.syncSendButtonForActiveSession,
  mergeUserPromptTemplatesIntoSlashCommands: (...args) =>
    featureLoaderMod.callIfLoaded("compare", "mergeUserPromptTemplatesIntoSlashCommands", ...args),
  getActiveSessionId: () => chatDagBranchesMod.activeSessionId,
  isTemporarySession: chatDagBranchesMod.isTemporarySession,
  loadSessionMessages: chatDagBranchesMod.loadSessionMessages,
  getActiveChatJobs: () => chatDispatcherMod.activeChatJobs,
  finalizeCompletedChatJob: chatDispatcherMod.finalizeCompletedChatJob,
  finalizeFailedChatJob: chatDispatcherMod.finalizeFailedChatJob,
  patchSidebarGeneratingState: chatFoldersMod.patchSidebarGeneratingState,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
  setAgencyDirectoryRendered: chatFollowupsMod.__set__agencyDirectoryRendered,
  getAgencyDirectoryRendered: () => chatFollowupsMod._agencyDirectoryRendered,
  getAgencyCatalogLoaded: () => chatFollowupsMod.agencyCatalogLoaded,
  getCurrentChatAttachments: () => chatFollowupsMod.currentChatAttachments,
  getActiveModelContextWindow: chatFollowupsMod.getActiveModelContextWindow,
  isSkillsViewActive: chatFollowupsMod.isSkillsViewActive,
  loadAgencyCatalog: chatFollowupsMod.loadAgencyCatalog,
  renderChatAttachmentsTray: chatFollowupsMod.renderChatAttachmentsTray,
  getServerContextWindow: () => chatFollowupsMod.serverContextWindow,
  finalizeAbortedChatJob: chatGenerationMod.finalizeAbortedChatJob,
  renderGenerationStopped: chatGenerationMod.renderGenerationStopped,
  setSendButtonState: chatGenerationMod.setSendButtonState,
  getChatSessions: () => chatHistoryDbMod.chatSessions,
  activateProject: (...args) =>
    featureLoaderMod.invokeLazyFeature("workspace_providers", "activateProject", ...args),
  getActiveProjectPath: () => chatRendererMod.activeProjectPath,
  browseAndActivateProjectFolder: (...args) =>
    featureLoaderMod.invokeLazyFeature("workspace_providers", "browseAndActivateProjectFolder", ...args),
  loadProjects: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "loadProjects", ...args),
  pathsMatch: chatRendererMod.pathsMatch,
  getProjectsData: () => chatRendererMod.projectsData,
  setProjectsWorkspacesDrawerOpen: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "setProjectsWorkspacesDrawerOpen", ...args),
  updateAssistantError: chatRendererMod.updateAssistantError,
  loadCoworkData: (...args) =>
    featureLoaderMod.callIfLoaded("cowork", "loadCoworkData", ...args),
  applyRuntimeLifecyclePatch: diagnosticsTelemetryBarMod.applyRuntimeLifecyclePatch,
  setPendingPreloadModel: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "__set__pendingPreloadModel", ...args),
  setActiveModel: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "__set_activeModel", ...args),
  getActiveModel: () => featureLoaderMod.getLoadedFeatureModule("hardware_fit")?.activeModel || "",
  getAvailableModels: () => featureLoaderMod.getLoadedFeatureModule("hardware_fit")?.availableModels || [],
  closeChatOptionsPopover: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "closeChatOptionsPopover", ...args),
  loadInstalledModels: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "loadInstalledModels", ...args),
  populateModelSelectors: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "populateModelSelectors", ...args),
  getServerVisionReady: () => Boolean(featureLoaderMod.getLoadedFeatureModule("hardware_fit")?.serverVisionReady),
  syncActiveModelAcrossViews: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "syncActiveModelAcrossViews", ...args),
  syncChatOptionsUI: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "syncChatOptionsUI", ...args),
  updateTriggerLabel: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "updateTriggerLabel", ...args),
  updateVirtualModelsBarActive: (...args) =>
    featureLoaderMod.callIfLoaded("hardware_fit", "updateVirtualModelsBarActive", ...args),
  applyMemoryStatusPayload: modelsHeaderMemoryMod.applyMemoryStatusPayload,
  isLocalModelName: modelsHeaderMemoryMod.isLocalModelName,
  pollHeaderMemoryStatus: modelsHeaderMemoryMod.pollHeaderMemoryStatus,
  triggerActiveMemoryPolling: modelsHeaderMemoryMod.triggerActiveMemoryPolling,
  updateModelTriggerStatusBadge: modelsHeaderMemoryMod.updateModelTriggerStatusBadge,
  getHubState: () => featureLoaderMod.getLoadedFeatureModule("model_hub")?._hubState || null,
  loadHubQueue: (...args) =>
    featureLoaderMod.callIfLoaded("model_hub", "loadHubQueue", ...args),
  loadHubSearch: (...args) =>
    featureLoaderMod.callIfLoaded("model_hub", "loadHubSearch", ...args),
  loadHubWatchFolders: (...args) =>
    featureLoaderMod.callIfLoaded("model_hub", "loadHubWatchFolders", ...args),
  getActiveOfficeSubscription: () =>
    featureLoaderMod.getLoadedFeatureModule("virtual_office")?._activeOfficeSubscription || null,
  getLastOfficeState: () =>
    featureLoaderMod.getLoadedFeatureModule("virtual_office")?._lastOfficeState || null,
  getOfficeRenderDirty: () =>
    Boolean(featureLoaderMod.getLoadedFeatureModule("virtual_office")?._officeRenderDirty),
  applyOfficeStatusSnapshot: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "applyOfficeStatusSnapshot", ...args),
  flushVirtualOfficeRender: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "flushVirtualOfficeRender", ...args),
  handleOfficePollingError: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "handleOfficePollingError", ...args),
  invalidateSkillsCache: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "invalidateSkillsCache", ...args),
  isVirtualOfficeVisible: (...args) =>
    Boolean(featureLoaderMod.callIfLoaded("virtual_office", "isVirtualOfficeVisible", ...args)),
  loadMcpServers: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "loadMcpServers", ...args),
  loadSkills: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "loadSkills", ...args),
  loadTeamRoster: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "loadTeamRoster", ...args),
  renderAgencyDirectory: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "renderAgencyDirectory", ...args),
  renderAgencyDivisionOptions: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "renderAgencyDivisionOptions", ...args),
  renderTeamRoster: (...args) =>
    featureLoaderMod.callIfLoaded("virtual_office", "renderTeamRoster", ...args),
  clearActivePreset: (...args) =>
    featureLoaderMod.callIfLoaded("presets", "clearActivePreset", ...args),
  getZeroKeyCloudPresets: () =>
    featureLoaderMod.getLoadedFeatureModule("workspace_providers")?.ZERO_KEY_CLOUD_PRESETS || [],
  setOpenOnlineConsentModalFn: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "__set_openOnlineConsentModalFn", ...args),
  setPendingZeroKeyPreset: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "__set_pendingZeroKeyPreset", ...args),
  activateZeroKeyPreset: (...args) =>
    featureLoaderMod.invokeLazyFeature("workspace_providers", "activateZeroKeyPreset", ...args),
  getLatestPreflightData: () =>
    featureLoaderMod.getLoadedFeatureModule("workspace_providers")?.latestPreflightData || null,
  loadCloudModels: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "loadCloudModels", ...args),
  loadDoctorTelemetry: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "loadDoctorTelemetry", ...args),
  loadSupervisorRuns: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "loadSupervisorRuns", ...args),
  loadSystemCapabilities: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "loadSystemCapabilities", ...args),
  getPendingZeroKeyPreset: () =>
    featureLoaderMod.getLoadedFeatureModule("workspace_providers")?.pendingZeroKeyPreset || null,
  renderCloudProvidersHub: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "renderCloudProvidersHub", ...args),
  updateZeroKeySetupBanner: (...args) =>
    featureLoaderMod.callIfLoaded("workspace_providers", "updateZeroKeySetupBanner", ...args),
  onEnterDeveloperTab: (...args) =>
    featureLoaderMod.callIfLoaded("local_server", "onEnterDeveloperTab", ...args),
  onLeaveDeveloperTab: (...args) =>
    featureLoaderMod.callIfLoaded("local_server", "onLeaveDeveloperTab", ...args),
  applyHealthStatusPayload: clientBridgeMod.applyHealthStatusPayload,
  checkServerHealth: clientBridgeMod.checkServerHealth,
  initRuntimeDiagnosticsConsole: (...args) =>
    featureLoaderMod.callIfLoaded("preflight_runtime", "initRuntimeDiagnosticsConsole", ...args),
  refreshRuntimeDiagnostics: (...args) =>
    featureLoaderMod.callIfLoaded("preflight_runtime", "refreshRuntimeDiagnostics", ...args),
  switchSettingsCategoryTab: (...args) =>
    featureLoaderMod.invokeLazyFeature("preflight_runtime", "switchSettingsCategoryTab", ...args),
  isSoftwareUpdateActive: () =>
    Boolean(featureLoaderMod.getLoadedFeatureModule("updater_controller")?._isSoftwareUpdateActive),
  applySoftwareUpdateState: (...args) =>
    featureLoaderMod.callIfLoaded("updater_controller", "applySoftwareUpdateState", ...args),
  pollSoftwareUpdateProgress: (...args) =>
    featureLoaderMod.callIfLoaded("updater_controller", "pollSoftwareUpdateProgress", ...args),
  areTabFeaturesLoaded: featureLoaderMod.areTabFeaturesLoaded,
  ensureTabFeatures: featureLoaderMod.ensureTabFeatures,
});

// Fail-fast verification that every dependency-inversion hook registry is 100% wired before onDomReady or pollers execute.
clientBridgeMod.assertBridgeHooksRegistered();
diagnosticsTelemetryBarMod.assertTelemetryBarHooksRegistered();
uiCommandPaletteMod.assertCommandPaletteHooksRegistered();
clientLifecycleMod.assertLifecycleHooksRegistered();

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

const _hydratedDeferredCatalogs = new Set();

export function hydrateDeferredStartupCatalogs(options = {}) {
  const includeMemoryPill = options?.includeMemoryPill !== false;
  const tasks = [];
  if (
    includeMemoryPill &&
    !_hydratedDeferredCatalogs.has("memory_pill") &&
    typeof modelsHeaderMemoryMod.refreshMemoryOptimizerPill === "function"
  ) {
    _hydratedDeferredCatalogs.add("memory_pill");
    tasks.push(modelsHeaderMemoryMod.refreshMemoryOptimizerPill(false));
  }
  if (featureLoaderMod.isFeatureLoaded("workspace_providers")) {
    const wpMod = featureLoaderMod.getLoadedFeatureModule("workspace_providers");
    if (!_hydratedDeferredCatalogs.has("projects") && typeof wpMod?.loadProjects === "function") {
      _hydratedDeferredCatalogs.add("projects");
      tasks.push(wpMod.loadProjects());
    }
  }
  if (featureLoaderMod.isFeatureLoaded("virtual_office")) {
    const voMod = featureLoaderMod.getLoadedFeatureModule("virtual_office");
    if (!_hydratedDeferredCatalogs.has("model_storage_path") && typeof voMod?.loadModelStoragePath === "function") {
      _hydratedDeferredCatalogs.add("model_storage_path");
      tasks.push(voMod.loadModelStoragePath());
    }
    if (!_hydratedDeferredCatalogs.has("team_roster") && typeof voMod?.loadTeamRoster === "function") {
      _hydratedDeferredCatalogs.add("team_roster");
      tasks.push(voMod.loadTeamRoster());
    }
    if (!_hydratedDeferredCatalogs.has("mcp_servers") && typeof voMod?.loadMcpServers === "function") {
      _hydratedDeferredCatalogs.add("mcp_servers");
      tasks.push(
        Promise.resolve(voMod.loadMcpServers()).then(() => {
          voMod?.syncDynamicMcpPromptsToSlashCommands?.();
        })
      );
    }
  }
  const trustStore = featureLoaderMod.getLoadedFeatureModule("trust_drawer")?.TrustStateStore;
  if (
    !_hydratedDeferredCatalogs.has("trust_state") &&
    trustStore &&
    typeof trustStore.syncFromServer === "function"
  ) {
    _hydratedDeferredCatalogs.add("trust_state");
    tasks.push(trustStore.syncFromServer());
  }
  return Promise.allSettled(tasks);
}

// Initial Setup: Reveal main window immediately after bridge readiness & minimal model checks
onDomReady(async () => {
  clientBridgeMod._markStartupPerf("hugur:startup:dom-ready");
  clientBridgeMod._markStartupPerf("hugur:startup:a11y-visible-start");
  clientBridgeMod.initAccessibilityEnhancer({ deferHidden: true });
  clientBridgeMod._markStartupPerf("hugur:startup:a11y-visible-end");

  const isTauri = Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  const browserOverlay = document.getElementById("startup-resource-overlay");
  if (!isTauri && browserOverlay) {
    browserOverlay.style.display = "flex";
  }

  // Start local IndexedDB chat history hydration immediately so it overlaps with bridge config & readiness
  clientBridgeMod._markStartupPerf("hugur:startup:chat-history-start");
  const chatHistoryPromise = typeof chatHistoryDbMod.ensureChatHistoryReady === "function"
    ? chatHistoryDbMod.ensureChatHistoryReady({ deferBackendReconcile: true })
    : Promise.resolve();
  chatHistoryPromise.then(
    () => clientBridgeMod._markStartupPerf("hugur:startup:chat-history-end"),
    () => clientBridgeMod._markStartupPerf("hugur:startup:chat-history-end")
  );

  await clientBridgeMod.reportStartupProgress("Connecting local HUGUR bridge server...", 24);
  await stateStoreMod.initBridgeConfig();

  const btnBridgeReconnect = document.getElementById("btn-bridge-reconnect");
  if (btnBridgeReconnect && !btnBridgeReconnect._wired) {
    btnBridgeReconnect._wired = true;
    btnBridgeReconnect.addEventListener("click", () => {
      clientBridgeMod.BridgeConnectionStore.reconnect();
    });
  }

  clientBridgeMod._markStartupPerf("hugur:startup:bridge-ready-start");
  const bridgeStatus = await clientBridgeMod.waitForBridgeReady(12, 220);
  clientBridgeMod._markStartupPerf("hugur:startup:bridge-ready-end");
  const bridgeReady = Boolean(bridgeStatus);
  if (!bridgeReady) {
    clientBridgeMod.BridgeConnectionStore.markOffline("The local HUGUR bridge is unreachable.");
  }

  clientLifecycleMod.setupDesktopTitlebar();
  clientBridgeMod.applyStoredSettings();
  clientLifecycleMod.setupNavigation();
  chatFoldersMod.setupChat();
  modelsHeaderMemoryMod.setupMemoryOptimizer();
  if (typeof uiCommandPaletteMod.setupCommandPaletteAndShortcuts === "function") {
    uiCommandPaletteMod.setupCommandPaletteAndShortcuts();
  }
  if (typeof uiCommandPaletteMod.setupDesktopContextMenu === "function") {
    uiCommandPaletteMod.setupDesktopContextMenu();
  }
  if (typeof uiCommandPaletteMod.setupMessageSelectionPopover === "function") {
    uiCommandPaletteMod.setupMessageSelectionPopover();
  }
  if (typeof uiDrawersMod.setupModalAccessibilityController === "function") {
    uiDrawersMod.setupModalAccessibilityController();
  }
  if (typeof featureLoaderMod.setupLazyFeatureTriggers === "function") {
    featureLoaderMod.setupLazyFeatureTriggers();
  }

  if (bridgeStatus && typeof bridgeStatus === "object") {
    await clientBridgeMod.checkServerHealth({ statusPayload: bridgeStatus });
  } else if (bridgeReady) {
    await clientBridgeMod.checkServerHealth();
  } else {
    clientBridgeMod.BridgeConnectionStore.markOffline("The local HUGUR bridge is unreachable.");
  }

  await clientBridgeMod.reportStartupProgress(
    bridgeReady ? "Checking AI engine & chat workspace readiness..." : "Bridge offline — rendering recovery actions...",
    62
  );
  const minimalModelTasks = Promise.allSettled([
    chatHistoryPromise,
  ]);

  if (bridgeReady && typeof chatBulkSelectMod.reconcileBackendChatJobs === "function") {
    chatHistoryPromise.then(() => {
      chatBulkSelectMod.reconcileBackendChatJobs();
    });
  }

  // Never block window reveal beyond 3000ms after bridge readiness
  await Promise.race([minimalModelTasks, new Promise((r) => setTimeout(r, 3000))]);

  await clientBridgeMod.reportStartupProgress(bridgeReady ? "Workstation ready." : "Workstation opened (bridge offline).", 100);

  // Allow browser/WebView one paint frame so chat & banner render cleanly before window reveal
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  if (browserOverlay) {
    browserOverlay.style.display = "none";
  }
  clientBridgeMod._markStartupPerf("hugur:startup:window-ready");
  await clientLifecycleMod.invokeTauri("app_window_ready");

  // Defer heavy background hydration (projects, storage, team roster, MCP servers, trust state, prompt sync, hidden view a11y & low-priority idle prefetch) until after reveal
  setTimeout(() => {
    clientBridgeMod.scheduleDeferredAccessibilityEnhancement();
    hydrateDeferredStartupCatalogs().then((results) => {
      if (!Array.isArray(results)) return;
      for (const res of results) {
        if (res && res.status === "rejected") {
          console.warn("[startup] Deferred catalog hydration task failed:", res.reason);
        }
      }
    });
    const prefetchPromise =
      typeof featureLoaderMod.scheduleIdleFeaturePrefetch === "function"
        ? featureLoaderMod.scheduleIdleFeaturePrefetch()
        : Promise.resolve();
    if (typeof window === "undefined" || !window.__HUGUR_DISABLE_IDLE_PREFETCH__) {
      featureLoaderMod.ensureFeature("preflight_runtime")
        .then((mod) => mod?.checkStartupPreflight(true))
        .then((pf) => featureLoaderMod.invokeLazyFeature("workspace_providers", "ensureZeroKeyFallbackOnStartup", pf))
        .then(() => featureLoaderMod.callIfLoaded("workspace_providers", "updateZeroKeySetupBanner"))
        .catch(() => {});
      Promise.resolve(prefetchPromise)
        .then(() => hydrateDeferredStartupCatalogs({ includeMemoryPill: false }))
        .then((results) => {
          if (!Array.isArray(results)) return;
          for (const res of results) {
            if (res && res.status === "rejected") {
              console.warn("[startup] Post-prefetch deferred catalog hydration task failed:", res.reason);
            }
          }
        })
        .catch(() => {});
    }
  }, 0);

  clientLifecycleMod.setupWindowLifecycleCoordinator();
});
