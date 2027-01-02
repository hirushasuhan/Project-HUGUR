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
import "./ui/modals.js";
import "./ui/input_debounce.js";
import "./rag/documents_drawer.js";
import "./presets/presets_controller.js";
import "./chat/history_db.js";
import "./chat/dag_branches.js";
import "./chat/archiving.js";
import "./cowork/memory_hub.js";
import "./chat/bulk_select.js";
import "./chat/session_jobs.js";
import "./chat/tag_search.js";
import "./chat/session_export.js";
import "./chat/import_modal.js";
import "./chat/folders.js";
import "./chat/sidebar_render.js";
import "./chat/voice_dictation.js";
import "./chat/chat_setup.js";
import "./chat/generation.js";
import "./chat/dispatcher.js";
import "./chat/renderer.js";
import "./chat/python_runner.js";
import "./security/trust_drawer.js";
import "./projects/project_editor.js";
import "./office/control_plane.js";
import "./office/hire_catalog.js";
import "./office/virtual_office.js";
import "./office/skills_library.js";
import "./office/mcp_registry.js";
import "./office/mcp_studio.js";
import "./office/skill_distillation.js";
import "./models/fine_tune_lab.js";
import "./models/model_storage.js";
import "./models/hardware_fit.js";
import "./models/model_crud.js";
import "./models/model_selector.js";
import "./models/model_downloads.js";
import "./models/cloud_api_keys.js";
import "./chat/header_popovers.js";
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
import * as uiModalsMod from "./ui/modals.js";
import * as uiInputDebounceMod from "./ui/input_debounce.js";
import * as ragDocumentsDrawerMod from "./rag/documents_drawer.js";
import * as presetsControllerMod from "./presets/presets_controller.js";
import * as chatHistoryDbMod from "./chat/history_db.js";
import * as chatDagBranchesMod from "./chat/dag_branches.js";
import * as chatArchivingMod from "./chat/archiving.js";
import * as coworkMemoryHubMod from "./cowork/memory_hub.js";
import * as chatBulkSelectMod from "./chat/bulk_select.js";
import * as chatSessionJobsMod from "./chat/session_jobs.js";
import * as chatTagSearchMod from "./chat/tag_search.js";
import * as chatSessionExportMod from "./chat/session_export.js";
import * as chatImportModalMod from "./chat/import_modal.js";
import * as chatFoldersMod from "./chat/folders.js";
import * as chatSidebarRenderMod from "./chat/sidebar_render.js";
import * as chatVoiceDictationMod from "./chat/voice_dictation.js";
import * as chatSetupMod from "./chat/chat_setup.js";
import * as chatGenerationMod from "./chat/generation.js";
import * as chatDispatcherMod from "./chat/dispatcher.js";
import * as chatRendererMod from "./chat/renderer.js";
import * as chatPythonRunnerMod from "./chat/python_runner.js";
import * as securityTrustDrawerMod from "./security/trust_drawer.js";
import * as projectsProjectEditorMod from "./projects/project_editor.js";
import * as officeControlPlaneMod from "./office/control_plane.js";
import * as officeHireCatalogMod from "./office/hire_catalog.js";
import * as officeVirtualOfficeMod from "./office/virtual_office.js";
import * as officeSkillsLibraryMod from "./office/skills_library.js";
import * as officeMcpRegistryMod from "./office/mcp_registry.js";
import * as officeMcpStudioMod from "./office/mcp_studio.js";
import * as officeSkillDistillationMod from "./office/skill_distillation.js";
import * as modelsFineTuneLabMod from "./models/fine_tune_lab.js";
import * as modelsModelStorageMod from "./models/model_storage.js";
import * as modelsHardwareFitMod from "./models/hardware_fit.js";
import * as modelsModelCrudMod from "./models/model_crud.js";
import * as modelsModelSelectorMod from "./models/model_selector.js";
import * as modelsModelDownloadsMod from "./models/model_downloads.js";
import * as modelsCloudApiKeysMod from "./models/cloud_api_keys.js";
import * as chatHeaderPopoversMod from "./chat/header_popovers.js";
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
  "ui/modals.js",
  "ui/input_debounce.js",
  "rag/documents_drawer.js",
  "presets/presets_controller.js",
  "chat/history_db.js",
  "chat/dag_branches.js",
  "chat/archiving.js",
  "cowork/memory_hub.js",
  "chat/bulk_select.js",
  "chat/session_jobs.js",
  "chat/tag_search.js",
  "chat/session_export.js",
  "chat/import_modal.js",
  "chat/folders.js",
  "chat/sidebar_render.js",
  "chat/voice_dictation.js",
  "chat/chat_setup.js",
  "chat/generation.js",
  "chat/dispatcher.js",
  "chat/renderer.js",
  "chat/python_runner.js",
  "security/trust_drawer.js",
  "projects/project_editor.js",
  "office/control_plane.js",
  "office/hire_catalog.js",
  "office/virtual_office.js",
  "office/skills_library.js",
  "office/mcp_registry.js",
  "office/mcp_studio.js",
  "office/skill_distillation.js",
  "models/fine_tune_lab.js",
  "models/model_storage.js",
  "models/hardware_fit.js",
  "models/model_crud.js",
  "models/model_selector.js",
  "models/model_downloads.js",
  "models/cloud_api_keys.js",
  "chat/header_popovers.js",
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
  uiModalsMod,
  uiInputDebounceMod,
  ragDocumentsDrawerMod,
  presetsControllerMod,
  chatHistoryDbMod,
  chatDagBranchesMod,
  chatArchivingMod,
  coworkMemoryHubMod,
  chatBulkSelectMod,
  chatSessionJobsMod,
  chatTagSearchMod,
  chatSessionExportMod,
  chatImportModalMod,
  chatFoldersMod,
  chatSidebarRenderMod,
  chatVoiceDictationMod,
  chatSetupMod,
  chatGenerationMod,
  chatDispatcherMod,
  chatRendererMod,
  chatPythonRunnerMod,
  securityTrustDrawerMod,
  projectsProjectEditorMod,
  officeControlPlaneMod,
  officeHireCatalogMod,
  officeVirtualOfficeMod,
  officeSkillsLibraryMod,
  officeMcpRegistryMod,
  officeMcpStudioMod,
  officeSkillDistillationMod,
  modelsFineTuneLabMod,
  modelsModelStorageMod,
  modelsHardwareFitMod,
  modelsModelCrudMod,
  modelsModelSelectorMod,
  modelsModelDownloadsMod,
  modelsCloudApiKeysMod,
  chatHeaderPopoversMod,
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

// Composition-root dependency inversion wiring (strict downward layer order)
stateStoreMod.initStoreBrowserHooks();
clientLifecycleMod.initLifecycleBrowserHooks();

stateStoreMod.registerUiActionHandlers({
  setChatHistoryCollapsed: chatHistoryDbMod.setChatHistoryCollapsed,
  syncChatHeaderCompactMode: modelsHardwareFitMod.syncChatHeaderCompactMode,
});

stateWorkspaceContextStoreMod.configureWorkspaceContextBridge({
  fetchBridgeJson: clientBridgeMod.fetchBridgeJson,
  runBridgeAction: clientBridgeMod.runBridgeAction,
});

clientBridgeMod.registerBridgeHooks({
  updateEngineHealthPopoverState: diagnosticsHealthLogsMod.updateEngineHealthPopoverState,
  checkServerHealth: settingsPreflightRuntimeMod.checkServerHealth,
  maybePrependHistoryOnScroll: chatDagBranchesMod._maybePrependHistoryOnScroll,
});

diagnosticsHealthLogsMod.registerHealthLogsHooks({
  getDisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  shouldBlockGlobalShortcutForModal: modelsModelHubMod.shouldBlockGlobalShortcutForModal,
  navigateToSettingsDiagnostics: settingsPreflightRuntimeMod.navigateToSettingsDiagnostics,
  reportIssueUrl: settingsPreflightRuntimeMod.HUGUR_REPORT_ISSUE_URL,
});

diagnosticsTelemetryBarMod.registerTelemetryBarHooks({
  getAvailableModels: () => modelsHardwareFitMod.availableModels,
  renderInstalledModels: modelsHardwareFitMod.renderInstalledModels,
  applyMemoryStatusPayload: modelsHeaderMemoryMod.applyMemoryStatusPayload,
  refreshMemoryOptimizerPill: modelsHeaderMemoryMod.refreshMemoryOptimizerPill,
  updateModelTriggerStatusBadge: modelsHeaderMemoryMod.updateModelTriggerStatusBadge,
  getDisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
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
  getDisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  getModalA11yController: () => modelsModelHubMod._modalA11yController,
  getCurrentColorMode: () => settingsPreflightRuntimeMod.currentColorMode,
  setColorMode: settingsPreflightRuntimeMod.setColorMode,
  getActiveModel: () => modelsHardwareFitMod.activeModel,
});

clientLifecycleMod.registerLifecycleHooks({
  refreshMemorySummaryCount: chatArchivingMod.refreshMemorySummaryCount,
  isSessionGenerating: chatBulkSelectMod.isSessionGenerating,
  saveTurnToSessionById: chatBulkSelectMod.saveTurnToSessionById,
  showSystemNotification: chatBulkSelectMod.showSystemNotification,
  syncSendButtonForActiveSession: chatBulkSelectMod.syncSendButtonForActiveSession,
  mergeUserPromptTemplatesIntoSlashCommands: chatCompareMod.mergeUserPromptTemplatesIntoSlashCommands,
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
  activateProject: chatRendererMod.activateProject,
  getActiveProjectPath: () => chatRendererMod.activeProjectPath,
  browseAndActivateProjectFolder: chatRendererMod.browseAndActivateProjectFolder,
  loadProjects: chatRendererMod.loadProjects,
  pathsMatch: chatRendererMod.pathsMatch,
  getProjectsData: () => chatRendererMod.projectsData,
  setProjectsWorkspacesDrawerOpen: chatRendererMod.setProjectsWorkspacesDrawerOpen,
  updateAssistantError: chatRendererMod.updateAssistantError,
  loadCoworkData: coworkControllerMod.loadCoworkData,
  applyRuntimeLifecyclePatch: diagnosticsTelemetryBarMod.applyRuntimeLifecyclePatch,
  setPendingPreloadModel: modelsHardwareFitMod.__set__pendingPreloadModel,
  setActiveModel: modelsHardwareFitMod.__set_activeModel,
  getActiveModel: () => modelsHardwareFitMod.activeModel,
  getAvailableModels: () => modelsHardwareFitMod.availableModels,
  closeChatOptionsPopover: modelsHardwareFitMod.closeChatOptionsPopover,
  loadInstalledModels: modelsHardwareFitMod.loadInstalledModels,
  populateModelSelectors: modelsHardwareFitMod.populateModelSelectors,
  getServerVisionReady: () => modelsHardwareFitMod.serverVisionReady,
  syncActiveModelAcrossViews: modelsHardwareFitMod.syncActiveModelAcrossViews,
  syncChatOptionsUI: modelsHardwareFitMod.syncChatOptionsUI,
  updateTriggerLabel: modelsHardwareFitMod.updateTriggerLabel,
  updateVirtualModelsBarActive: modelsHardwareFitMod.updateVirtualModelsBarActive,
  applyMemoryStatusPayload: modelsHeaderMemoryMod.applyMemoryStatusPayload,
  isLocalModelName: modelsHeaderMemoryMod.isLocalModelName,
  pollHeaderMemoryStatus: modelsHeaderMemoryMod.pollHeaderMemoryStatus,
  triggerActiveMemoryPolling: modelsHeaderMemoryMod.triggerActiveMemoryPolling,
  updateModelTriggerStatusBadge: modelsHeaderMemoryMod.updateModelTriggerStatusBadge,
  getHubState: () => modelsModelHubMod._hubState,
  loadHubQueue: modelsModelHubMod.loadHubQueue,
  loadHubSearch: modelsModelHubMod.loadHubSearch,
  loadHubWatchFolders: modelsModelHubMod.loadHubWatchFolders,
  getActiveOfficeSubscription: () => officeVirtualOfficeMod._activeOfficeSubscription,
  getLastOfficeState: () => officeVirtualOfficeMod._lastOfficeState,
  getOfficeRenderDirty: () => officeVirtualOfficeMod._officeRenderDirty,
  applyOfficeStatusSnapshot: officeVirtualOfficeMod.applyOfficeStatusSnapshot,
  flushVirtualOfficeRender: officeVirtualOfficeMod.flushVirtualOfficeRender,
  handleOfficePollingError: officeVirtualOfficeMod.handleOfficePollingError,
  invalidateSkillsCache: officeVirtualOfficeMod.invalidateSkillsCache,
  isVirtualOfficeVisible: officeVirtualOfficeMod.isVirtualOfficeVisible,
  loadMcpServers: officeVirtualOfficeMod.loadMcpServers,
  loadSkills: officeVirtualOfficeMod.loadSkills,
  loadTeamRoster: officeVirtualOfficeMod.loadTeamRoster,
  renderAgencyDirectory: officeVirtualOfficeMod.renderAgencyDirectory,
  renderAgencyDivisionOptions: officeVirtualOfficeMod.renderAgencyDivisionOptions,
  renderTeamRoster: officeVirtualOfficeMod.renderTeamRoster,
  clearActivePreset: presetsControllerMod.clearActivePreset,
  getZeroKeyCloudPresets: () => projectsWorkspaceProvidersMod.ZERO_KEY_CLOUD_PRESETS,
  setOpenOnlineConsentModalFn: projectsWorkspaceProvidersMod.__set_openOnlineConsentModalFn,
  setPendingZeroKeyPreset: projectsWorkspaceProvidersMod.__set_pendingZeroKeyPreset,
  activateZeroKeyPreset: projectsWorkspaceProvidersMod.activateZeroKeyPreset,
  getLatestPreflightData: () => projectsWorkspaceProvidersMod.latestPreflightData,
  loadCloudModels: projectsWorkspaceProvidersMod.loadCloudModels,
  loadDoctorTelemetry: projectsWorkspaceProvidersMod.loadDoctorTelemetry,
  loadSupervisorRuns: projectsWorkspaceProvidersMod.loadSupervisorRuns,
  loadSystemCapabilities: projectsWorkspaceProvidersMod.loadSystemCapabilities,
  getPendingZeroKeyPreset: () => projectsWorkspaceProvidersMod.pendingZeroKeyPreset,
  renderCloudProvidersHub: projectsWorkspaceProvidersMod.renderCloudProvidersHub,
  updateZeroKeySetupBanner: projectsWorkspaceProvidersMod.updateZeroKeySetupBanner,
  onEnterDeveloperTab: settingsLocalServerMod.onEnterDeveloperTab,
  onLeaveDeveloperTab: settingsLocalServerMod.onLeaveDeveloperTab,
  applyHealthStatusPayload: settingsPreflightRuntimeMod.applyHealthStatusPayload,
  checkServerHealth: settingsPreflightRuntimeMod.checkServerHealth,
  initRuntimeDiagnosticsConsole: settingsPreflightRuntimeMod.initRuntimeDiagnosticsConsole,
  refreshRuntimeDiagnostics: settingsPreflightRuntimeMod.refreshRuntimeDiagnostics,
  switchSettingsCategoryTab: settingsPreflightRuntimeMod.switchSettingsCategoryTab,
  isSoftwareUpdateActive: () => settingsUpdaterControllerMod._isSoftwareUpdateActive,
  applySoftwareUpdateState: settingsUpdaterControllerMod.applySoftwareUpdateState,
  pollSoftwareUpdateProgress: settingsUpdaterControllerMod.pollSoftwareUpdateProgress,
});

// Fail-fast verification that every dependency-inversion hook registry is 100% wired before onDomReady or pollers execute.
clientBridgeMod.assertBridgeHooksRegistered();
diagnosticsHealthLogsMod.assertHealthLogsHooksRegistered();
diagnosticsTelemetryBarMod.assertTelemetryBarHooksRegistered();
uiCommandPaletteMod.assertCommandPaletteHooksRegistered();
clientLifecycleMod.assertLifecycleHooksRegistered();

// Feature-domain dependency-inversion hooks (keeps circular SCC <= 24)
chatVoiceDictationMod.registerVoiceDictationHooks({
  switchSettingsCategoryTab: settingsPreflightRuntimeMod.switchSettingsCategoryTab,
  syncComposerFollowupGhost: chatFollowupsMod.syncComposerFollowupGhost,
});

coworkMemoryHubMod.registerMemoryHubHooks({
  fetchOfficeControlPlane: officeControlPlaneMod.fetchOfficeControlPlane,
  get__modalA11yController: () => modelsModelHubMod._modalA11yController,
  get_DisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
});

modelsCloudApiKeysMod.registerCloudApiKeysHooks({
  get_activeModel: () => modelsModelSelectorMod.activeModel,
  loadCloudModels: projectsWorkspaceProvidersMod.loadCloudModels,
  switchModel: modelsModelSelectorMod.switchModel,
});

officeSkillDistillationMod.registerSkillDistillationHooks({
  get_activeProjectPath: () => chatRendererMod.activeProjectPath,
  invalidateSkillsCache: officeSkillsLibraryMod.invalidateSkillsCache,
  syncChatOptionsUI: modelsHardwareFitMod.syncChatOptionsUI,
});

projectsProjectEditorMod.registerProjectEditorHooks({
  activateProject: chatRendererMod.activateProject,
  get_activeProjectName: () => chatRendererMod.activeProjectName,
  get_activeProjectPath: () => chatRendererMod.activeProjectPath,
  loadProjects: chatRendererMod.loadProjects,
  pathsMatch: chatRendererMod.pathsMatch,
});

officeMcpRegistryMod.registerMcpRegistryHooks({
  get__modalA11yController: () => modelsModelHubMod._modalA11yController,
  get_activeProjectPath: () => chatRendererMod.activeProjectPath,
});

officeMcpStudioMod.registerMcpStudioHooks({
  get_TrustStateStore: () => securityTrustDrawerMod.TrustStateStore,
  syncDynamicMcpPromptsToSlashCommands: officeSkillsLibraryMod.syncDynamicMcpPromptsToSlashCommands,
});

securityTrustDrawerMod.registerTrustDrawerHooks({
  formatMarkdown: settingsUpdaterControllerMod.formatMarkdown,
  get_DisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  renderRichVisualCard: settingsUpdaterControllerMod.renderRichVisualCard,
  wireDevServerStopButtons: chatRendererMod.wireDevServerStopButtons,
});

chatTagSearchMod.registerTagSearchHooks({
  closeAllChatExportMenus: chatFoldersMod.closeAllChatExportMenus,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  getSessionSearchCache: chatHistoryDbMod.getSessionSearchCache,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
  saveChatSessions: chatSessionJobsMod.saveChatSessions,
});

modelsLoadSettingsDrawerMod.registerLoadSettingsDrawerHooks({
  formatLoadSettingsFitMode: modelsHeaderMemoryMod.formatLoadSettingsFitMode,
  get__hubState: () => modelsModelHubMod._hubState,
  get__modalA11yController: () => modelsModelHubMod._modalA11yController,
  get_activeModel: () => modelsHardwareFitMod.activeModel,
  get_availableModels: () => modelsHardwareFitMod.availableModels,
  get_DisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  loadInstalledModels: modelsHardwareFitMod.loadInstalledModels,
  refreshHardwareFitCache: modelsHardwareFitMod.refreshHardwareFitCache,
});

chatInferenceParamsMod.registerInferenceParamsHooks({
  clearComposerValidationBanner: chatCompareMod.clearComposerValidationBanner,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_chatFolders: () => chatHistoryDbMod.chatFolders,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  get_DisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  resolveSessionInferenceParams: chatFoldersMod.resolveSessionInferenceParams,
  saveChatSessions: chatBulkSelectMod.saveChatSessions,
  syncCompareModeOptionsAndStatusBar: chatCompareMod.syncCompareModeOptionsAndStatusBar,
});


chatHeaderPopoversMod.registerHeaderPopoversHooks({
  classifyModelTier: modelsModelSelectorMod.classifyModelTier,
  ensureChatHistoryReady: chatHistoryDbMod.ensureChatHistoryReady,
  get_activeModel: () => modelsModelSelectorMod.activeModel,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_DisclosureOverlayController: () => modelsModelHubMod.DisclosureOverlayController,
  get_MODEL_TIER_STRATEGY: () => modelsModelSelectorMod.MODEL_TIER_STRATEGY,
  isTemporarySession: chatDagBranchesMod.isTemporarySession,
  syncCompareModeOptionsAndStatusBar: chatCompareMod.syncCompareModeOptionsAndStatusBar,
  toggleTemporaryChatMode: chatDagBranchesMod.toggleTemporaryChatMode,
});

modelsModelDownloadsMod.registerModelDownloadsHooks({
  dismissInlineSetupCard: projectsWorkspaceProvidersMod.dismissInlineSetupCard,
  fetchRagCollections: ragDocumentsDrawerMod.fetchRagCollections,
  get_latestRecommendedModels: () => modelsModelCrudMod.latestRecommendedModels,
  get_loadModelStoragePath: () => modelsModelStorageMod.loadModelStoragePath,
  hideDownloadWidgets: modelsModelCrudMod.hideDownloadWidgets,
  isSameModelTag: modelsModelCrudMod.isSameModelTag,
  loadInstalledModels: modelsModelCrudMod.loadInstalledModels,
  loadRecommendedModels: modelsModelCrudMod.loadRecommendedModels,
  renderRecommendedModels: modelsModelCrudMod.renderRecommendedModels,
  resetInlineSetupDownloadUI: projectsWorkspaceProvidersMod.resetInlineSetupDownloadUI,
  switchModel: modelsModelSelectorMod.switchModel,
  syncDownloadUI: modelsModelCrudMod.syncDownloadUI,
});

chatSessionExportMod.registerSessionExportHooks({
  __set_editingSessionId: chatFoldersMod.__set_editingSessionId,
  announceChatHistorySearchStatus: chatFoldersMod.announceChatHistorySearchStatus,
  closeAllChatExportMenus: chatFoldersMod.closeAllChatExportMenus,
  ensureChatHistoryReady: chatHistoryDbMod.ensureChatHistoryReady,
  ensureSessionMessagesLoaded: chatHistoryDbMod.ensureSessionMessagesLoaded,
  ensureSessionsMessagesLoaded: chatHistoryDbMod.ensureSessionsMessagesLoaded,
  get_activeModel: () => modelsHardwareFitMod.activeModel,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_availableModels: () => modelsHardwareFitMod.availableModels,
  get_chatFolders: () => chatHistoryDbMod.chatFolders,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  invalidateSessionSearchCache: chatHistoryDbMod.invalidateSessionSearchCache,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
  saveChatSessions: chatSessionJobsMod.saveChatSessions,
});

chatImportModalMod.registerImportModalHooks({
  closeAllChatExportMenus: chatFoldersMod.closeAllChatExportMenus,
  collectDescendantFolderIds: chatFoldersMod.collectDescendantFolderIds,
  ensureChatHistoryReady: chatHistoryDbMod.ensureChatHistoryReady,
  ensureSessionsMessagesLoaded: chatHistoryDbMod.ensureSessionsMessagesLoaded,
  fetchAndHydrateSessionDag: chatDagBranchesMod.fetchAndHydrateSessionDag,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_chatFolders: () => chatHistoryDbMod.chatFolders,
  get_chatHistoryStore: () => chatHistoryDbMod.chatHistoryStore,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  loadSessionMessages: chatDagBranchesMod.loadSessionMessages,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
  switchChatSession: chatDagBranchesMod.switchChatSession,
});

chatGenerationMod.registerGenerationHooks({
  _cancelStreamingMarkdownJob: chatDispatcherMod._cancelStreamingMarkdownJob,
  applyTurnMetaAttributes: chatDagBranchesMod.applyTurnMetaAttributes,
  dispatchChatRequest: chatDispatcherMod.dispatchChatRequest,
  get_activeChatJobs: () => chatDispatcherMod.activeChatJobs,
  get_activeModel: () => modelsHardwareFitMod.activeModel,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_chatHistory: () => chatRendererMod.chatHistory,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  get_lastSentPrompt: () => chatDagBranchesMod.lastSentPrompt,
  getPendingAttachmentWaitLabel: chatFollowupsMod.getPendingAttachmentWaitLabel,
  hasPendingAttachmentParses: chatFollowupsMod.hasPendingAttachmentParses,
  isSessionGenerating: chatBulkSelectMod.isSessionGenerating,
  patchSidebarGeneratingState: chatFoldersMod.patchSidebarGeneratingState,
  rebuildChatHistoryFromSession: chatDagBranchesMod.rebuildChatHistoryFromSession,
  regeneratePrompt: settingsUpdaterControllerMod.regeneratePrompt,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
  renderHybridContentIntoContainer: chatDispatcherMod.renderHybridContentIntoContainer,
  saveTurnToSessionById: chatBulkSelectMod.saveTurnToSessionById,
  stopCompareColumnJob: chatCompareMod.stopCompareColumnJob,
  syncSendButtonForActiveSession: chatBulkSelectMod.syncSendButtonForActiveSession,
});

chatSessionJobsMod.registerSessionJobsHooks({
  buildAssistantVersionSnapshot: chatDagBranchesMod.buildAssistantVersionSnapshot,
  ensureMessageId: chatDagBranchesMod.ensureMessageId,
  ensureSessionMessagesLoaded: chatHistoryDbMod.ensureSessionMessagesLoaded,
  formatBytes: chatFollowupsMod.formatBytes,
  get_activeChatJobs: () => chatDispatcherMod.activeChatJobs,
  get_activeModel: () => modelsHardwareFitMod.activeModel,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_chatHistoryStore: () => chatHistoryDbMod.chatHistoryStore,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  get_MAX_STORED_THUMBNAIL_CHARS: () => chatFollowupsMod.MAX_STORED_THUMBNAIL_CHARS,
  getActiveModelContextWindow: chatFollowupsMod.getActiveModelContextWindow,
  invalidateSessionSearchCache: chatHistoryDbMod.invalidateSessionSearchCache,
  isErrorAssistantRecord: chatDagBranchesMod.isErrorAssistantRecord,
  isSafeImageDataUrl: chatFollowupsMod.isSafeImageDataUrl,
  loadSessionMessages: chatDagBranchesMod.loadSessionMessages,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
  streamChatJobUntilComplete: chatDispatcherMod.streamChatJobUntilComplete,
  syncRecordTopLevelFromVersion: chatDagBranchesMod.syncRecordTopLevelFromVersion,
});

chatBulkSelectMod.registerBulkSelectHooks({
  __set_chatSessions: chatHistoryDbMod.__set_chatSessions,
  __set_editingSessionId: chatFoldersMod.__set_editingSessionId,
  activateFallbackChatSession: chatDagBranchesMod.activateFallbackChatSession,
  announceChatHistorySearchStatus: chatFoldersMod.announceChatHistorySearchStatus,
  closeAllChatExportMenus: chatFoldersMod.closeAllChatExportMenus,
  ensureChatHistoryReady: chatHistoryDbMod.ensureChatHistoryReady,
  ensureSessionsMessagesLoaded: chatHistoryDbMod.ensureSessionsMessagesLoaded,
  get_activeSessionId: () => chatDagBranchesMod.activeSessionId,
  get_chatFolders: () => chatHistoryDbMod.chatFolders,
  get_chatHistoryStore: () => chatHistoryDbMod.chatHistoryStore,
  get_chatSessions: () => chatHistoryDbMod.chatSessions,
  get_editingSessionId: () => chatFoldersMod.editingSessionId,
  get_lastRenderedVisibleSessionIds: () => chatFoldersMod.lastRenderedVisibleSessionIds,
  getFolderById: chatFoldersMod.getFolderById,
  patchSidebarSelectionState: chatFoldersMod.patchSidebarSelectionState,
  renderChatHistorySidebar: chatFoldersMod.renderChatHistorySidebar,
});

chatVoiceDictationMod.assertVoiceDictationHooksRegistered();
coworkMemoryHubMod.assertMemoryHubHooksRegistered();
modelsCloudApiKeysMod.assertCloudApiKeysHooksRegistered();
officeSkillDistillationMod.assertSkillDistillationHooksRegistered();
projectsProjectEditorMod.assertProjectEditorHooksRegistered();
officeMcpRegistryMod.assertMcpRegistryHooksRegistered();
officeMcpStudioMod.assertMcpStudioHooksRegistered();
securityTrustDrawerMod.assertTrustDrawerHooksRegistered();
chatTagSearchMod.assertTagSearchHooksRegistered();
modelsLoadSettingsDrawerMod.assertLoadSettingsDrawerHooksRegistered();
chatInferenceParamsMod.assertInferenceParamsHooksRegistered();
chatHeaderPopoversMod.assertHeaderPopoversHooksRegistered();
modelsModelDownloadsMod.assertModelDownloadsHooksRegistered();
chatSessionExportMod.assertSessionExportHooksRegistered();
chatImportModalMod.assertImportModalHooksRegistered();
chatGenerationMod.assertGenerationHooksRegistered();
chatSessionJobsMod.assertSessionJobsHooksRegistered();
chatBulkSelectMod.assertBulkSelectHooksRegistered();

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
  showPaiConfirm: uiModalsMod.showPaiConfirm,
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

export function hydrateDeferredStartupCatalogs() {
  Promise.allSettled([
    modelsModelStorageMod.loadModelStoragePath(),
    modelsHeaderMemoryMod.refreshMemoryOptimizerPill(false),
    chatRendererMod.loadProjects(),
    officeVirtualOfficeMod.loadTeamRoster(),
    securityTrustDrawerMod.TrustStateStore.syncFromServer(),
  ]);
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
  settingsPreflightRuntimeMod.applyStoredSettings();
  settingsPreflightRuntimeMod.setupSettings();
  diagnosticsHealthLogsMod.setupDeveloperLogsAndHealth();
  clientLifecycleMod.setupNavigation();
  modelsHardwareFitMod.setupCustomModelDropdown();
  chatSetupMod.setupChat();
  modelsHardwareFitMod.setupChatToolsMenu();
  modelsHardwareFitMod.setupChatOptionsPopover();
  projectsWorkspaceProvidersMod.setupZeroKeySetupBanner();
  chatRendererMod.setupProjects();
  officeControlPlaneMod.setupTeam();
  officeVirtualOfficeMod.setupSkills();
  modelsModelStorageMod.setupModels();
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
  await clientLifecycleMod.invokeTauri("app_window_ready");

  // Defer heavy background hydration (projects, storage, team roster, MCP servers, trust state, prompt sync & hidden view a11y) until after reveal
  setTimeout(() => {
    clientBridgeMod.scheduleDeferredAccessibilityEnhancement();
    hydrateDeferredStartupCatalogs();
    officeVirtualOfficeMod.loadMcpServers().then(() => officeVirtualOfficeMod.syncDynamicMcpPromptsToSlashCommands());
  }, 0);

  clientLifecycleMod.setupWindowLifecycleCoordinator();
});
