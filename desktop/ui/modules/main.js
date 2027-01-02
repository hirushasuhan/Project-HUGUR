/**
 * HUGUR Studio Native ES Module Entrypoint.
 * Loaded directly by desktop/ui/index.html via <script type="module" src="modules/main.js">.
 * Zero build step, strictly offline local assets, script-src 'self' CSP compliant.
 */

import "./state/store.js";
import "./state/workspace_context_store.js";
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
import "./chat/python_runner.js";
import "./security/trust_drawer.js";
import "./office/virtual_office.js";
import "./models/hardware_fit.js";
import "./projects/workspace_providers.js";
import "./settings/preflight_runtime.js";
import "./settings/web_search.js";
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
import * as stateWorkspaceContextStoreMod from "./state/workspace_context_store.js";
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
import * as chatPythonRunnerMod from "./chat/python_runner.js";
import * as securityTrustDrawerMod from "./security/trust_drawer.js";
import * as officeVirtualOfficeMod from "./office/virtual_office.js";
import * as modelsHardwareFitMod from "./models/hardware_fit.js";
import * as projectsWorkspaceProvidersMod from "./projects/workspace_providers.js";
import * as settingsPreflightRuntimeMod from "./settings/preflight_runtime.js";
import * as settingsWebSearchMod from "./settings/web_search.js";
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
import { onDomReady, registerLegacyScriptGlobals } from "./compat/globals.js";

export const LOADED_UI_MODULES = Object.freeze([
  "state/store.js",
  "state/workspace_context_store.js",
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
  stateWorkspaceContextStoreMod,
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
  chatPythonRunnerMod,
  securityTrustDrawerMod,
  officeVirtualOfficeMod,
  modelsHardwareFitMod,
  projectsWorkspaceProvidersMod,
  settingsPreflightRuntimeMod,
  settingsWebSearchMod,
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

// ==========================================================================
// Composition Root Wiring: Dependency Inversion for Lower Architectural Layers
// ==========================================================================

function _hydrateDeferredStartupCatalogs() {
  return Promise.allSettled([
    officeVirtualOfficeMod.loadModelStoragePath(),
    modelsHeaderMemoryMod.refreshMemoryOptimizerPill(false),
    chatRendererMod.loadProjects(),
    officeVirtualOfficeMod.loadTeamRoster(),
    securityTrustDrawerMod.TrustStateStore.syncFromServer(),
  ]);
}

stateWorkspaceContextStoreMod.WorkspaceContextStore.configureBridge({
  fetchBridgeJson: clientBridgeMod.fetchBridgeJson,
  runBridgeAction: clientBridgeMod.runBridgeAction,
  onFoldersUpdated: (opts) => {
    stateStoreMod.invokeSharedUiAction("populateCoworkRunComposerSelectors", opts);
  },
});

clientBridgeMod.registerBridgeHooks({
  onEngineHealthStateChange: diagnosticsHealthLogsMod.updateEngineHealthPopoverState,
  onMessagesScrollNearTop: chatDagBranchesMod._maybePrependHistoryOnScroll,
  onHydrateDeferredStartupCatalogs: _hydrateDeferredStartupCatalogs,
  checkServerHealth: settingsPreflightRuntimeMod.checkServerHealth,
});

clientLifecycleMod.registerLifecycleHandlers({
  get ZERO_KEY_CLOUD_PRESETS() { return projectsWorkspaceProvidersMod.ZERO_KEY_CLOUD_PRESETS; },
  get __set__agencyDirectoryRendered() { return chatFollowupsMod.__set__agencyDirectoryRendered; },
  get __set__pendingPreloadModel() { return modelsHardwareFitMod.__set__pendingPreloadModel; },
  get __set_activeModel() { return modelsHardwareFitMod.__set_activeModel; },
  get __set_openOnlineConsentModalFn() { return projectsWorkspaceProvidersMod.__set_openOnlineConsentModalFn; },
  get __set_pendingZeroKeyPreset() { return projectsWorkspaceProvidersMod.__set_pendingZeroKeyPreset; },
  get _activeOfficeSubscription() { return officeVirtualOfficeMod._activeOfficeSubscription; },
  get _agencyDirectoryRendered() { return chatFollowupsMod._agencyDirectoryRendered; },
  get _hubState() { return modelsModelHubMod._hubState; },
  get _isSoftwareUpdateActive() { return settingsUpdaterControllerMod._isSoftwareUpdateActive; },
  get _lastOfficeState() { return officeVirtualOfficeMod._lastOfficeState; },
  get _officeRenderDirty() { return officeVirtualOfficeMod._officeRenderDirty; },
  get activateProject() { return chatRendererMod.activateProject; },
  get activateZeroKeyPreset() { return projectsWorkspaceProvidersMod.activateZeroKeyPreset; },
  get activeChatJobs() { return chatDispatcherMod.activeChatJobs; },
  get activeModel() { return modelsHardwareFitMod.activeModel; },
  get activeProjectPath() { return chatRendererMod.activeProjectPath; },
  get activeSessionId() { return chatDagBranchesMod.activeSessionId; },
  get agencyCatalogLoaded() { return chatFollowupsMod.agencyCatalogLoaded; },
  get applyHealthStatusPayload() { return settingsPreflightRuntimeMod.applyHealthStatusPayload; },
  get applyMemoryStatusPayload() { return modelsHeaderMemoryMod.applyMemoryStatusPayload; },
  get applyOfficeStatusSnapshot() { return officeVirtualOfficeMod.applyOfficeStatusSnapshot; },
  get applyRuntimeLifecyclePatch() { return diagnosticsTelemetryBarMod.applyRuntimeLifecyclePatch; },
  get applySoftwareUpdateState() { return settingsUpdaterControllerMod.applySoftwareUpdateState; },
  get availableModels() { return modelsHardwareFitMod.availableModels; },
  get browseAndActivateProjectFolder() { return chatRendererMod.browseAndActivateProjectFolder; },
  get chatSessions() { return chatHistoryDbMod.chatSessions; },
  get checkServerHealth() { return settingsPreflightRuntimeMod.checkServerHealth; },
  get clearActivePreset() { return presetsControllerMod.clearActivePreset; },
  get closeChatOptionsPopover() { return modelsHardwareFitMod.closeChatOptionsPopover; },
  get currentChatAttachments() { return chatFollowupsMod.currentChatAttachments; },
  get escapeHtml() { return settingsUpdaterControllerMod.escapeHtml; },
  get finalizeAbortedChatJob() { return chatGenerationMod.finalizeAbortedChatJob; },
  get finalizeCompletedChatJob() { return chatDispatcherMod.finalizeCompletedChatJob; },
  get finalizeFailedChatJob() { return chatDispatcherMod.finalizeFailedChatJob; },
  get flushVirtualOfficeRender() { return officeVirtualOfficeMod.flushVirtualOfficeRender; },
  get getActiveModelContextWindow() { return chatFollowupsMod.getActiveModelContextWindow; },
  get handleOfficePollingError() { return officeVirtualOfficeMod.handleOfficePollingError; },
  get initRuntimeDiagnosticsConsole() { return settingsPreflightRuntimeMod.initRuntimeDiagnosticsConsole; },
  get invalidateSkillsCache() { return officeVirtualOfficeMod.invalidateSkillsCache; },
  get isLocalModelName() { return modelsHeaderMemoryMod.isLocalModelName; },
  get isSessionGenerating() { return chatBulkSelectMod.isSessionGenerating; },
  get isSkillsViewActive() { return chatFollowupsMod.isSkillsViewActive; },
  get isTemporarySession() { return chatDagBranchesMod.isTemporarySession; },
  get isVirtualOfficeVisible() { return officeVirtualOfficeMod.isVirtualOfficeVisible; },
  get latestPreflightData() { return projectsWorkspaceProvidersMod.latestPreflightData; },
  get loadAgencyCatalog() { return chatFollowupsMod.loadAgencyCatalog; },
  get loadCloudModels() { return projectsWorkspaceProvidersMod.loadCloudModels; },
  get loadCoworkData() { return coworkControllerMod.loadCoworkData; },
  get loadDoctorTelemetry() { return projectsWorkspaceProvidersMod.loadDoctorTelemetry; },
  get loadHubQueue() { return modelsModelHubMod.loadHubQueue; },
  get loadHubSearch() { return modelsModelHubMod.loadHubSearch; },
  get loadHubWatchFolders() { return modelsModelHubMod.loadHubWatchFolders; },
  get loadInstalledModels() { return modelsHardwareFitMod.loadInstalledModels; },
  get loadMcpServers() { return officeVirtualOfficeMod.loadMcpServers; },
  get loadProjects() { return chatRendererMod.loadProjects; },
  get loadSessionMessages() { return chatDagBranchesMod.loadSessionMessages; },
  get loadSkills() { return officeVirtualOfficeMod.loadSkills; },
  get loadSupervisorRuns() { return projectsWorkspaceProvidersMod.loadSupervisorRuns; },
  get loadSystemCapabilities() { return projectsWorkspaceProvidersMod.loadSystemCapabilities; },
  get loadTeamRoster() { return officeVirtualOfficeMod.loadTeamRoster; },
  get mergeUserPromptTemplatesIntoSlashCommands() { return chatCompareMod.mergeUserPromptTemplatesIntoSlashCommands; },
  get onEnterDeveloperTab() { return settingsLocalServerMod.onEnterDeveloperTab; },
  get onLeaveDeveloperTab() { return settingsLocalServerMod.onLeaveDeveloperTab; },
  get patchSidebarGeneratingState() { return chatFoldersMod.patchSidebarGeneratingState; },
  get pathsMatch() { return chatRendererMod.pathsMatch; },
  get pendingZeroKeyPreset() { return projectsWorkspaceProvidersMod.pendingZeroKeyPreset; },
  get pollHeaderMemoryStatus() { return modelsHeaderMemoryMod.pollHeaderMemoryStatus; },
  get pollSoftwareUpdateProgress() { return settingsUpdaterControllerMod.pollSoftwareUpdateProgress; },
  get populateModelSelectors() { return modelsHardwareFitMod.populateModelSelectors; },
  get projectsData() { return chatRendererMod.projectsData; },
  get refreshMemorySummaryCount() { return chatArchivingMod.refreshMemorySummaryCount; },
  get refreshRuntimeDiagnostics() { return settingsPreflightRuntimeMod.refreshRuntimeDiagnostics; },
  get renderAgencyDirectory() { return officeVirtualOfficeMod.renderAgencyDirectory; },
  get renderAgencyDivisionOptions() { return officeVirtualOfficeMod.renderAgencyDivisionOptions; },
  get renderChatAttachmentsTray() { return chatFollowupsMod.renderChatAttachmentsTray; },
  get renderChatHistorySidebar() { return chatFoldersMod.renderChatHistorySidebar; },
  get renderCloudProvidersHub() { return projectsWorkspaceProvidersMod.renderCloudProvidersHub; },
  get renderGenerationStopped() { return chatGenerationMod.renderGenerationStopped; },
  get renderTeamRoster() { return officeVirtualOfficeMod.renderTeamRoster; },
  get saveTurnToSessionById() { return chatBulkSelectMod.saveTurnToSessionById; },
  get serverContextWindow() { return chatFollowupsMod.serverContextWindow; },
  get serverVisionReady() { return modelsHardwareFitMod.serverVisionReady; },
  get setProjectsWorkspacesDrawerOpen() { return chatRendererMod.setProjectsWorkspacesDrawerOpen; },
  get setSendButtonState() { return chatGenerationMod.setSendButtonState; },
  get showSystemNotification() { return chatBulkSelectMod.showSystemNotification; },
  get switchSettingsCategoryTab() { return settingsPreflightRuntimeMod.switchSettingsCategoryTab; },
  get syncActiveModelAcrossViews() { return modelsHardwareFitMod.syncActiveModelAcrossViews; },
  get syncChatOptionsUI() { return modelsHardwareFitMod.syncChatOptionsUI; },
  get syncSendButtonForActiveSession() { return chatBulkSelectMod.syncSendButtonForActiveSession; },
  get triggerActiveMemoryPolling() { return modelsHeaderMemoryMod.triggerActiveMemoryPolling; },
  get updateAssistantError() { return chatRendererMod.updateAssistantError; },
  get updateModelTriggerStatusBadge() { return modelsHeaderMemoryMod.updateModelTriggerStatusBadge; },
  get updateTriggerLabel() { return modelsHardwareFitMod.updateTriggerLabel; },
  get updateVirtualModelsBarActive() { return modelsHardwareFitMod.updateVirtualModelsBarActive; },
  get updateZeroKeySetupBanner() { return projectsWorkspaceProvidersMod.updateZeroKeySetupBanner; },
});

diagnosticsHealthLogsMod.registerHealthLogsHandlers({
  getDisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  shouldBlockGlobalShortcutForModal: modelsModelHubMod.shouldBlockGlobalShortcutForModal,
  getReportIssueUrl: () => settingsPreflightRuntimeMod.HUGUR_REPORT_ISSUE_URL,
  navigateToSettingsDiagnostics: settingsPreflightRuntimeMod.navigateToSettingsDiagnostics,
});

diagnosticsTelemetryBarMod.registerTelemetryBarHandlers({
  getDisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  getAvailableModels: () => modelsHardwareFitMod.availableModels,
  renderInstalledModels: modelsHardwareFitMod.renderInstalledModels,
  applyMemoryStatusPayload: modelsHeaderMemoryMod.applyMemoryStatusPayload,
  refreshMemoryOptimizerPill: modelsHeaderMemoryMod.refreshMemoryOptimizerPill,
  updateModelTriggerStatusBadge: modelsHeaderMemoryMod.updateModelTriggerStatusBadge,
});

uiCommandPaletteMod.registerCommandPaletteHandlers({
  get CHAT_SEARCH_DEBOUNCE_MS() { return chatHistoryDbMod.CHAT_SEARCH_DEBOUNCE_MS; },
  get DisclosureOverlayController() { return modelsModelHubMod.DisclosureOverlayController; },
  get ZERO_ARG_SLASH_COMMANDS() { return chatFollowupsMod.ZERO_ARG_SLASH_COMMANDS; },
  get _modalA11yController() { return modelsModelHubMod._modalA11yController; },
  get activeModel() { return modelsHardwareFitMod.activeModel; },
  get activeSessionId() { return chatDagBranchesMod.activeSessionId; },
  get archiveAllChatSessions() { return chatArchivingMod.archiveAllChatSessions; },
  get archiveChatSession() { return chatArchivingMod.archiveChatSession; },
  get chatHistoryStore() { return chatHistoryDbMod.chatHistoryStore; },
  get chatSessions() { return chatHistoryDbMod.chatSessions; },
  get confirmLeaveTemporaryChatIfNeeded() { return chatDagBranchesMod.confirmLeaveTemporaryChatIfNeeded; },
  get createNewChatSession() { return chatDagBranchesMod.createNewChatSession; },
  get createNewTemporaryChatSession() { return chatDagBranchesMod.createNewTemporaryChatSession; },
  get currentColorMode() { return settingsPreflightRuntimeMod.currentColorMode; },
  get discardTemporarySession() { return chatDagBranchesMod.discardTemporarySession; },
  get escapeHtml() { return settingsUpdaterControllerMod.escapeHtml; },
  get flushPendingHistoryRender() { return chatDagBranchesMod.flushPendingHistoryRender; },
  get getChatSearchSnippet() { return chatBulkSelectMod.getChatSearchSnippet; },
  get isSessionGenerating() { return chatBulkSelectMod.isSessionGenerating; },
  get matchChatSearchWithSnippet() { return chatBulkSelectMod.matchChatSearchWithSnippet; },
  get matchesChatSearch() { return chatBulkSelectMod.matchesChatSearch; },
  get openArchivedChatsModal() { return chatArchivingMod.openArchivedChatsModal; },
  get setChatHistoryCollapsed() { return chatHistoryDbMod.setChatHistoryCollapsed; },
  get setColorMode() { return settingsPreflightRuntimeMod.setColorMode; },
  get stopCurrentChatGeneration() { return chatGenerationMod.stopCurrentChatGeneration; },
  get switchChatSession() { return chatDagBranchesMod.switchChatSession; },
});

const _rightDrawerCoordinator = uiDrawersMod.RightDrawerCoordinator;
_rightDrawerCoordinator.setLayoutSyncHandler(modelsHardwareFitMod.syncChatHeaderCompactMode);
_rightDrawerCoordinator.setHistoryCollapseHandler(chatHistoryDbMod.setChatHistoryCollapsed);

_rightDrawerCoordinator.register("security", {
  isOpen: () => {
    const el = document.getElementById("security-verification-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (securityTrustDrawerMod.TrustStateStore && typeof securityTrustDrawerMod.TrustStateStore.setDrawerOpen === "function") {
      securityTrustDrawerMod.TrustStateStore.setDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("branches", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("branches-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof chatDagBranchesMod.toggleBranchesDrawer === "function") {
      chatDagBranchesMod.toggleBranchesDrawer(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("documents", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("documents-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof ragDocumentsDrawerMod.setDocumentsDrawerOpen === "function") {
      ragDocumentsDrawerMod.setDocumentsDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("vram", {
  isOpen: () => {
    const el = document.getElementById("vram-inspector-drawer");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => {
    if (typeof diagnosticsTelemetryBarMod.setVramInspectorDrawerOpen === "function") {
      diagnosticsTelemetryBarMod.setVramInspectorDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("prompts", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("prompts-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => chatCompareMod.setPromptsDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false }),
});

_rightDrawerCoordinator.register("folder-settings", {
  isOpen: () => {
    const el = document.getElementById("folder-settings-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof chatFoldersMod.closeFolderSettingsDrawer === "function") {
      chatFoldersMod.closeFolderSettingsDrawer({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("model-load-settings", {
  isOpen: () => {
    const el = document.getElementById("model-load-settings-drawer");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => modelsLoadSettingsDrawerMod.closeModelLoadSettingsDrawer({ restoreFocus: opts.restoreFocus !== false }),
});

_rightDrawerCoordinator.register("preset-editor", {
  autoCollapseHistory: true,
  isOpen: () => {
    const el = document.getElementById("preset-editor-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof presetsControllerMod.closePresetEditorDrawer === "function") {
      presetsControllerMod.closePresetEditorDrawer({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("dev-request-inspector", {
  isOpen: () => {
    const el = document.getElementById("dev-request-inspector");
    return Boolean(el && !el.classList.contains("hidden"));
  },
  close: (opts = {}) => {
    if (typeof settingsLocalServerMod.closeDeveloperLogInspector === "function") {
      settingsLocalServerMod.closeDeveloperLogInspector({ restoreFocus: opts.restoreFocus !== false });
    }
  },
});

_rightDrawerCoordinator.register("projects-workspaces", {
  isOpen: () => {
    const el = document.getElementById("projects-workspaces-drawer");
    return Boolean(el && !el.classList.contains("collapsed"));
  },
  close: (opts = {}) => {
    if (typeof chatRendererMod.setProjectsWorkspacesDrawerOpen === "function") {
      chatRendererMod.setProjectsWorkspacesDrawerOpen(false, { restoreFocus: opts.restoreFocus !== false });
    }
  },
});

// Expose ONLY the verified legacy-script symbols required by classic <script> helpers.
registerLegacyScriptGlobals({
  API_BASE: {
    __descriptor: true,
    get: () => stateStoreMod.API_BASE,
    set: (next) => {
      stateStoreMod.__set_API_BASE(next);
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

// Initial Setup: Reveal main window immediately after bridge readiness & minimal model checks
onDomReady(async () => {
  stateStoreMod.initStoreBrowserHooks();
  clientBridgeMod._markStartupPerf("hugur:startup:dom-ready");
  clientBridgeMod._markStartupPerf("hugur:startup:a11y-visible-start");
  clientBridgeMod.initAccessibilityEnhancer({ deferHidden: true });
  clientBridgeMod._markStartupPerf("hugur:startup:a11y-visible-end");

  const isTauri = Boolean(typeof window !== "undefined" && (window.__TAURI__ || window.__TAURI_INTERNALS__));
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
  settingsPreflightRuntimeMod.applyStoredSettings();
  settingsPreflightRuntimeMod.setupSettings();
  diagnosticsHealthLogsMod.setupDeveloperLogsAndHealth();
  clientLifecycleMod.setupNavigation();
  modelsHardwareFitMod.setupCustomModelDropdown();
  chatFoldersMod.setupChat();
  modelsHardwareFitMod.setupChatToolsMenu();
  modelsHardwareFitMod.setupChatOptionsPopover();
  projectsWorkspaceProvidersMod.setupZeroKeySetupBanner();
  chatRendererMod.setupProjects();
  securityTrustDrawerMod.setupTeam();
  officeVirtualOfficeMod.setupSkills();
  officeVirtualOfficeMod.setupModels();
  modelsHardwareFitMod.setupHardwareReadinessControls();
  officeVirtualOfficeMod.setupFineTuneLab();
  modelsHardwareFitMod.setupCloudKeys();
  projectsWorkspaceProvidersMod.setupHumanizerTool();
  settingsUpdaterControllerMod.setupUpdateSystem();
  modelsHeaderMemoryMod.setupMemoryOptimizer();
  modelsModelHubMod.setupModalAccessibilityController();
  settingsLocalServerMod.setupDeveloperLocalServer();
  settingsUpdaterControllerMod.setupDesktopContextMenu();
  settingsUpdaterControllerMod.setupMessageSelectionPopover();
  uiCommandPaletteMod.setupCommandPaletteAndShortcuts();

  if (bridgeStatus && typeof bridgeStatus === "object") {
    await settingsPreflightRuntimeMod.checkServerHealth({ statusPayload: bridgeStatus });
  } else if (bridgeReady) {
    await settingsPreflightRuntimeMod.checkServerHealth();
  } else {
    clientBridgeMod.BridgeConnectionStore.markOffline("The local HUGUR bridge is unreachable.");
  }

  await clientBridgeMod.reportStartupProgress(
    bridgeReady ? "Checking AI engine & cloud readiness..." : "Bridge offline — rendering recovery actions...",
    62
  );
  let startupPreflight = null;
  const minimalModelTasks = Promise.allSettled([
    chatHistoryPromise,
    settingsPreflightRuntimeMod.checkStartupPreflight(true).then((pf) => {
      startupPreflight = pf;
    }),
    projectsWorkspaceProvidersMod.loadCloudModels(),
  ]).then(async () => {
    await projectsWorkspaceProvidersMod.ensureZeroKeyFallbackOnStartup(startupPreflight);
    projectsWorkspaceProvidersMod.updateZeroKeySetupBanner();
  });

  if (bridgeReady && typeof chatBulkSelectMod.reconcileBackendChatJobs === "function") {
    chatHistoryPromise.then(() => {
      chatBulkSelectMod.reconcileBackendChatJobs();
    });
  }

  // Never block window reveal beyond 3000ms after bridge readiness (non-blocking preflight finishes in <200ms)
  await Promise.race([minimalModelTasks, new Promise((r) => setTimeout(r, 3000))]);

  securityTrustDrawerMod.initSecurityDrawer();
  await clientBridgeMod.reportStartupProgress(bridgeReady ? "Workstation ready." : "Workstation opened (bridge offline).", 100);

  // Allow browser/WebView one paint frame so chat & banner render cleanly before window reveal
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  if (browserOverlay) {
    browserOverlay.style.display = "none";
  }
  clientBridgeMod._markStartupPerf("hugur:startup:window-ready");
  await stateStoreMod.invokeTauri("app_window_ready");

  // Defer heavy background hydration (projects, storage, team roster, MCP servers, trust state, prompt sync & hidden view a11y) until after reveal
  setTimeout(() => {
    clientBridgeMod.scheduleDeferredAccessibilityEnhancement();
    _hydrateDeferredStartupCatalogs();
    officeVirtualOfficeMod.loadMcpServers().then(() => officeVirtualOfficeMod.syncDynamicMcpPromptsToSlashCommands());
  }, 0);

  clientLifecycleMod.setupWindowLifecycleCoordinator();
});
