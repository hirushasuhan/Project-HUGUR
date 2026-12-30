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

// Backwards-compatible manifest listing all 32 feature modules + feature_loader
export const LOADED_UI_MODULES = ALL_UI_MODULES;
