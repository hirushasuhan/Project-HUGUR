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
