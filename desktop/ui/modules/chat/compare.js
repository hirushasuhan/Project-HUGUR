// HUGUR Studio ES Module: chat/compare.js
import { syncSendButtonForActiveSession } from "./bulk_select.js";
import {
  __set_activeDagState,
  activeDagState,
  activeSessionId,
  buildCleanHistoryFromMessages,
  isTemporarySession,
  renderBranchesDrawer,
  switchDagBranch,
  syncLocalSessionFromDagPath,
} from "./dag_branches.js";
import {
  _cancelStreamingMarkdownJob,
  _getStreamingMarkdownClient,
  _invalidateStreamingMarkdownJob,
  _renderIncrementalMarkdown,
  activeChatJobs,
  createAdaptiveStreamRenderScheduler,
  resetStreamingContainerState,
} from "./dispatcher.js";
import { renderChatHistorySidebar } from "./folders.js";
import {
  DEFAULT_CHAT_INFERENCE_PARAMS,
  ensureStructuredOutputValidBeforeSend,
  getActiveSessionInferenceParams,
  normalizeReasoningEffort,
  renderStructuredOutputValidationStatus,
  setParamsInspectorOpen,
} from "./inference_params.js";
import {
  COMPARE_MAX_MODELS,
  COMPARE_MIN_MODELS,
  _scrollMessagesListToBottom,
  chatInput,
  messagesList,
  toggleInternet,
} from "../client/bridge.js";
import { SLASH_COMMANDS, resizeChatInput, setChatDraft, showToast } from "../client/lifecycle.js";
import {
  __set_compareModels,
  activeModel,
  availableModels,
  closeChatToolsMenu,
  compareModels,
  openCustomModelMenu,
  populateModelSelectors,
  syncChatToolsBadge,
} from "../models/hardware_fit.js";
import { updateUnifiedHeaderTrigger } from "../models/header_memory.js";
import { DisclosureOverlayController, _modalA11yController } from "../models/model_hub.js";
import { activePresetId, getActivePresetObject } from "../presets/presets_controller.js";
import { ragSettings } from "../rag/documents_drawer.js";
import { showPaiConfirm } from "../security/trust_drawer.js";
import { escapeHtml, formatMarkdown } from "../settings/updater_controller.js";
import { API_BASE } from "../state/store.js";
import { RightDrawerCoordinator } from "../ui/drawers.js";
import { activeRagCollectionIds } from "./followups.js";
import { chatSessions } from "./history_db.js";
import {
  __set_chatHistory,
  activeProjectName,
  activeProjectPath,
  chatHistory,
} from "./renderer.js";

export let compareMode = false;

// ======================================================================
// INLINE MULTI-MODEL COMPARE (ConversationDAG Sibling Columns + Council Merge)
// =============================================================================

export function _collectConcreteAvailableModels() {
  const out = [];
  const seen = new Set();
  const add = (m) => {
    const s = String(m || "").trim();
    if (!s) return;
    const k = s.toLowerCase();
    if (k === "auto" || k === "auto:fast" || k === "auto:smart" || k === "fusion") return;
    if (!seen.has(k)) {
      seen.add(k);
      out.push(s);
    }
  };
  if (typeof activeModel === "string") add(activeModel);
  (availableModels || []).forEach((m) => add(m && m.name ? m.name : m));
  const isOffline = Boolean(toggleInternet && !toggleInternet.checked);
  if (!isOffline) {
    (window.__cloudProviders || []).forEach((p) => {
      const hasKeys = (p.key_count && p.key_count > 0) || Boolean(p.zero_key) || Boolean(p.has_key);
      if (hasKeys) (p.models || []).forEach(add);
    });
    (window.__configuredCloudModels || []).forEach((cm) => add(cm && cm.model_name));
  }
  return out;
}

let _activeComposerValidationCode = "";
let _activeComposerValidationAction = null;

export function clearComposerValidationBanner(expectedCode) {
  if (expectedCode && _activeComposerValidationCode && _activeComposerValidationCode !== expectedCode) {
    return;
  }
  _activeComposerValidationCode = "";
  _activeComposerValidationAction = null;
  const banner = document.getElementById("composer-validation-banner");
  const textEl = document.getElementById("composer-validation-banner-text");
  const actionBtn = document.getElementById("btn-composer-validation-action");
  if (banner) {
    banner.classList.add("hidden");
    banner.removeAttribute("data-validation-code");
  }
  if (textEl) {
    textEl.textContent = "";
  }
  if (actionBtn) {
    actionBtn.textContent = "";
    actionBtn.classList.add("hidden");
  }
}

export function showComposerValidationBanner({ code = "", message = "", actionLabel = "", onAction = null } = {}) {
  const banner = document.getElementById("composer-validation-banner");
  const textEl = document.getElementById("composer-validation-banner-text");
  const actionBtn = document.getElementById("btn-composer-validation-action");
  const dismissBtn = document.getElementById("btn-composer-validation-dismiss");

  _activeComposerValidationCode = String(code || "");
  _activeComposerValidationAction = typeof onAction === "function" ? onAction : null;

  if (textEl) {
    textEl.textContent = String(message || "");
  }
  if (actionBtn) {
    if (!actionBtn._boundValidationAction) {
      actionBtn._boundValidationAction = true;
      actionBtn.addEventListener("click", (e) => {
        e.preventDefault();
        if (typeof e.stopPropagation === "function") {
          e.stopPropagation();
        }
        if (typeof _activeComposerValidationAction === "function") {
          _activeComposerValidationAction();
        }
      });
    }
    if (actionLabel && typeof onAction === "function") {
      actionBtn.textContent = String(actionLabel);
      actionBtn.classList.remove("hidden");
    } else {
      actionBtn.textContent = "";
      actionBtn.classList.add("hidden");
    }
  }
  if (dismissBtn && !dismissBtn._boundValidationDismiss) {
    dismissBtn._boundValidationDismiss = true;
    dismissBtn.addEventListener("click", (e) => {
      e.preventDefault();
      clearComposerValidationBanner();
    });
  }
  if (banner) {
    if (code) {
      banner.setAttribute("data-validation-code", String(code));
    } else {
      banner.removeAttribute("data-validation-code");
    }
    banner.classList.remove("hidden");
  }
}

export function validateBeforeChatSubmit({ isTeam = false } = {}) {
  const minModels = typeof COMPARE_MIN_MODELS === "number" ? COMPARE_MIN_MODELS : 2;
  const maxModels = typeof COMPARE_MAX_MODELS === "number" ? COMPARE_MAX_MODELS : 4;
  if (compareMode && !isTeam) {
    const selectedCount = Array.isArray(compareModels) ? compareModels.length : 0;
    if (selectedCount < minModels) {
      const msg = `Compare Mode requires ${minModels} to ${maxModels} selected models (currently ${selectedCount}).`;
      showComposerValidationBanner({
        code: "compare_min_models",
        message: msg,
        actionLabel: "Select Models",
        onAction: () => {
          if (typeof openCustomModelMenu === "function") {
            openCustomModelMenu({ focusMode: "initial" });
          }
        },
      });
      return { ok: false, code: "compare_min_models", message: msg };
    }
  }

  const activeInfParams =
    typeof getActiveSessionInferenceParams === "function"
      ? getActiveSessionInferenceParams()
      : null;
  const structuredGuard =
    typeof ensureStructuredOutputValidBeforeSend === "function"
      ? ensureStructuredOutputValidBeforeSend(activeInfParams, {
          openInspector: false,
          silentToast: true,
        })
      : { ok: true, params: activeInfParams };
  if (!structuredGuard.ok) {
    const detail = structuredGuard.error || "Fix syntax errors or disable Structured Output before sending.";
    const msg = `Invalid JSON Schema: ${detail}`;
    const schemaText =
      structuredGuard.params &&
      structuredGuard.params.structured_output &&
      typeof structuredGuard.params.structured_output.schema_text === "string"
        ? structuredGuard.params.structured_output.schema_text
        : "";
    showComposerValidationBanner({
      code: "structured_output_invalid",
      message: msg,
      actionLabel: "Fix JSON Schema",
      onAction: () => {
        if (typeof setParamsInspectorOpen === "function") {
          setParamsInspectorOpen(true);
        }
        if (typeof renderStructuredOutputValidationStatus === "function") {
          renderStructuredOutputValidationStatus(schemaText);
        }
        const editorEl = document.getElementById("chat-param-schema-editor");
        editorEl?.focus();
      },
    });
    return { ok: false, code: "structured_output_invalid", message: msg };
  }

  clearComposerValidationBanner();
  return { ok: true, activeInfParams };
}

export function buildChatSubmitPayload(options = {}) {
  const opts = options && typeof options === "object" ? options : {};
  const promptText = String(opts.prompt ?? "");
  const trimmedLower = promptText.trim().toLowerCase();
  const isCompare = Boolean(opts.compareMode);
  const isTeam = !isCompare && Boolean(opts.isTeam || trimmedLower.startsWith("/swarm"));

  const chkDeepThinkMode = document.getElementById("chk-deep-think-mode");
  const chkCouncilMode = document.getElementById("chk-chat-council-mode");
  const chkPcControlMode = document.getElementById("chk-pc-control-mode");

  const resolvedDeepThink =
    typeof opts.isDeepThink === "boolean"
      ? opts.isDeepThink
      : Boolean(
          (chkDeepThinkMode && chkDeepThinkMode.checked) ||
            trimmedLower.startsWith("/deep") ||
            trimmedLower.startsWith("/tot") ||
            (!isCompare && trimmedLower.startsWith("/swarm"))
        );
  const resolvedCouncil = isCompare
    ? false
    : typeof opts.isCouncil === "boolean"
      ? opts.isCouncil
      : Boolean((chkCouncilMode && chkCouncilMode.checked) || trimmedLower.startsWith("/council"));
  const resolvedPcControl = isCompare
    ? false
    : typeof opts.isPcControl === "boolean"
      ? opts.isPcControl
      : Boolean(chkPcControlMode && chkPcControlMode.checked);

  const uiModeSelect = document.getElementById("select-openui-mode");
  const uiModeVal =
    opts.uiMode ||
    (uiModeSelect && uiModeSelect.value) ||
    (typeof localStorage !== "undefined" && localStorage.getItem("hugur_openui_mode")) ||
    "auto";

  const activeInfParams =
    opts.inferenceParams ||
    (typeof getActiveSessionInferenceParams === "function"
      ? getActiveSessionInferenceParams()
      : {
          temperature: 0.3,
          top_p: 0.9,
          max_tokens: null,
          num_ctx: null,
          reasoning_effort: "auto",
          custom_system_prompt: "",
          response_format: null,
        });

  const normalizeEffort = (raw) => {
    if (typeof normalizeReasoningEffort === "function") {
      return normalizeReasoningEffort(raw);
    }
    if (typeof raw !== "string") return "auto";
    const cleaned = raw.trim().toLowerCase();
    return cleaned === "auto" ||
      cleaned === "off" ||
      cleaned === "low" ||
      cleaned === "medium" ||
      cleaned === "high"
      ? cleaned
      : "auto";
  };

  const resolvedSessionId = opts.sessionId ?? (typeof activeSessionId !== "undefined" ? activeSessionId : "");
  const resolvedProjectPath = opts.projectPath ?? (typeof activeProjectPath !== "undefined" ? activeProjectPath : "");
  const resolvedCollectionIds = Array.isArray(opts.collectionIds)
    ? [...opts.collectionIds]
    : typeof activeRagCollectionIds !== "undefined" && Array.isArray(activeRagCollectionIds)
      ? [...activeRagCollectionIds]
      : [];

  const resolvedRagSettings =
    typeof ragSettings !== "undefined" && ragSettings && typeof ragSettings === "object"
      ? ragSettings
      : { top_k: 6, search_mode: "hybrid" };
  const resolvedRagTopK = Number.isInteger(Number(opts.ragTopK ?? resolvedRagSettings.top_k))
    ? Math.max(1, Math.min(12, Number(opts.ragTopK ?? resolvedRagSettings.top_k)))
    : 6;
  const rawRagSearchMode = String(opts.ragSearchMode ?? resolvedRagSettings.search_mode ?? "hybrid")
    .trim()
    .toLowerCase();
  const resolvedRagSearchMode = rawRagSearchMode === "keyword" ? "keyword" : "hybrid";

  const payload = {
    prompt: promptText,
    model: opts.model ?? (typeof activeModel !== "undefined" ? activeModel : "auto"),
    session_id: resolvedSessionId,
    project_path: resolvedProjectPath,
    is_team_mode: isTeam,
    is_deep_think: resolvedDeepThink,
    is_council_mode: resolvedCouncil,
    pc_control_mode: resolvedPcControl,
    ui_mode: uiModeVal,
    client_surface: "desktop_studio",
    attachments: Array.isArray(opts.attachments) ? opts.attachments : [],
    temperature: activeInfParams.temperature,
    top_p: activeInfParams.top_p,
    max_tokens: activeInfParams.max_tokens,
    num_ctx: activeInfParams.num_ctx,
    context_overflow_policy: activeInfParams.context_overflow_policy,
    repeat_penalty: activeInfParams.repeat_penalty,
    min_p: activeInfParams.min_p,
    top_k: activeInfParams.top_k,
    seed: activeInfParams.seed,
    stop: activeInfParams.stop,
    reasoning_effort: normalizeEffort(activeInfParams.reasoning_effort),
    custom_system_prompt: activeInfParams.custom_system_prompt,
    response_format: activeInfParams.response_format ?? null,
    collection_ids: resolvedCollectionIds,
    rag_top_k: resolvedRagTopK,
    rag_search_mode: resolvedRagSearchMode,
  };

  if (Array.isArray(opts.models) && opts.models.length > 0) {
    payload.models = [...opts.models];
  }

  const resolvedPresetId =
    opts.presetId !== undefined
      ? opts.presetId
      : typeof activePresetId !== "undefined"
        ? activePresetId
        : "";
  if (resolvedPresetId) {
    payload.preset_id = resolvedPresetId;
    const presetObj =
      opts.presetObj !== undefined
        ? opts.presetObj
        : typeof getActivePresetObject === "function"
          ? getActivePresetObject()
          : null;
    if (presetObj) {
      const defaultParams =
        typeof DEFAULT_CHAT_INFERENCE_PARAMS === "object" && DEFAULT_CHAT_INFERENCE_PARAMS
          ? DEFAULT_CHAT_INFERENCE_PARAMS
          : { temperature: 0.3, top_p: 0.9, max_tokens: null, reasoning_effort: "auto" };
      const defaultReasoningEffort = normalizeEffort(defaultParams.reasoning_effort);
      if (
        payload.temperature === defaultParams.temperature &&
        presetObj.temperature !== undefined &&
        presetObj.temperature !== null
      ) {
        payload.temperature = presetObj.temperature;
      }
      if (
        payload.top_p === defaultParams.top_p &&
        presetObj.top_p !== undefined &&
        presetObj.top_p !== null
      ) {
        payload.top_p = presetObj.top_p;
      }
      if (
        (payload.max_tokens === null || payload.max_tokens === undefined) &&
        presetObj.max_tokens !== undefined &&
        presetObj.max_tokens !== null
      ) {
        payload.max_tokens = presetObj.max_tokens;
      }
      if (
        payload.reasoning_effort === defaultReasoningEffort &&
        typeof presetObj.reasoning_effort === "string"
      ) {
        const presetEffort = normalizeEffort(presetObj.reasoning_effort);
        if (presetEffort !== "auto") {
          payload.reasoning_effort = presetEffort;
        }
      }
    }
  }

  if (opts.includeHistory) {
    payload.history = Array.isArray(opts.history) ? opts.history : [];
  }

  const resolvedEphemeral =
    typeof opts.isEphemeral === "boolean"
      ? opts.isEphemeral
      : typeof isTemporarySession === "function"
        ? isTemporarySession(resolvedSessionId)
        : false;
  if (resolvedEphemeral) {
    payload.ephemeral = true;
  }

  if (opts.hasExplicitParent) {
    payload.parent_turn_id = opts.parentTurnId ?? null;
  }
  if (opts.topicId) {
    payload.topic_id = opts.topicId;
  }
  if (opts.compareGroupId) {
    payload.compare_group_id = opts.compareGroupId;
  }
  if (opts.regenerate) {
    payload.regenerate = true;
  }

  return payload;
}

export function syncCompareModeOptionsAndStatusBar() {
  const isCompare = Boolean(typeof compareMode !== "undefined" && compareMode);
  const pausedToggles = [
    {
      inputId: "chk-chat-council-mode",
      labelId: "label-chat-council-mode",
      pausedTitle: "Model Council is paused while Compare Mode is active.",
    },
    {
      inputId: "chk-pc-control-mode",
      labelId: "label-pc-control-mode",
      pausedTitle: "PC Control is paused while Compare Mode is active to prevent concurrent desktop input conflicts.",
    },
  ];

  pausedToggles.forEach(({ inputId, labelId, pausedTitle }) => {
    const input = document.getElementById(inputId);
    const label = document.getElementById(labelId);
    if (label && label.dataset && label.dataset.defaultTitle === undefined) {
      label.dataset.defaultTitle = label.getAttribute("title") || "";
    }
    if (input) {
      input.disabled = isCompare;
      if (isCompare) {
        input.setAttribute("aria-disabled", "true");
      } else {
        input.removeAttribute("aria-disabled");
      }
    }
    if (label) {
      label.classList.toggle("is-compare-paused", isCompare);
      if (isCompare) {
        label.setAttribute("title", pausedTitle);
      } else if (label.dataset && label.dataset.defaultTitle !== undefined) {
        label.setAttribute("title", label.dataset.defaultTitle);
      }
    }
  });

  const statusBar = document.getElementById("composer-compare-status-bar");
  const statusLabel = document.getElementById("composer-compare-status-label");
  const chipsEl = document.getElementById("composer-compare-status-chips");
  if (!statusBar || !chipsEl) return;

  if (!isCompare) {
    statusBar.classList.add("hidden");
    chipsEl.textContent = "";
    return;
  }

  const selectedCount = Array.isArray(compareModels) ? compareModels.length : 0;
  const maxModels = typeof COMPARE_MAX_MODELS === "number" ? COMPARE_MAX_MODELS : 4;
  if (statusLabel) {
    statusLabel.textContent = `Compare (${selectedCount}/${maxModels})`;
  }

  chipsEl.textContent = "";
  const appendChip = (text, variant, titleText) => {
    const chip = document.createElement("span");
    chip.className = `composer-compare-chip ${variant}`;
    chip.textContent = text;
    if (titleText) {
      chip.setAttribute("title", titleText);
    }
    chipsEl.appendChild(chip);
  };

  const chkDeepThink = document.getElementById("chk-deep-think-mode");
  if (chkDeepThink && chkDeepThink.checked) {
    appendChip("Deep Think · Forwarded", "is-forwarded", "Deep Think is forwarded to each compared model.");
  }

  const activeInfParams =
    typeof getActiveSessionInferenceParams === "function"
      ? getActiveSessionInferenceParams()
      : null;
  if (
    activeInfParams &&
    (activeInfParams.response_format ||
      (activeInfParams.structured_output && activeInfParams.structured_output.enabled))
  ) {
    appendChip("Structured Output · Forwarded", "is-forwarded", "Structured Output schema/format is forwarded to each compared model.");
  }

  const presetObj = typeof getActivePresetObject === "function" ? getActivePresetObject() : null;
  if (typeof activePresetId !== "undefined" && activePresetId) {
    const presetName = presetObj && presetObj.name ? presetObj.name : activePresetId;
    appendChip(`Preset: ${presetName} · Forwarded`, "is-forwarded", "Active preset and parameter overrides are forwarded to each compared model.");
  }

  appendChip(
    "Model Council · Paused",
    "is-paused",
    "Model Council is paused while Compare Mode is active."
  );
  appendChip(
    "PC Control · Paused",
    "is-paused",
    "PC Control is paused while Compare Mode is active to prevent concurrent desktop input conflicts."
  );

  statusBar.classList.remove("hidden");
}

export function syncCompareModeUi() {
  const toggleBtn = document.getElementById("btn-compare-mode-toggle");
  const toggleLabel = document.getElementById("compare-mode-toggle-label");
  if (toggleBtn) {
    toggleBtn.classList.toggle("is-active", Boolean(compareMode));
    toggleBtn.setAttribute("aria-pressed", compareMode ? "true" : "false");
  }
  if (toggleLabel) {
    if (compareMode) {
      const count = compareModels.length;
      toggleLabel.textContent = count > 0
        ? `Compare · ${count} ${count === 1 ? "model" : "models"}`
        : "Compare";
    } else {
      toggleLabel.textContent = "Compare";
    }
  }
  const minModels = typeof COMPARE_MIN_MODELS === "number" ? COMPARE_MIN_MODELS : 2;
  if (!compareMode || (Array.isArray(compareModels) && compareModels.length >= minModels)) {
    clearComposerValidationBanner("compare_min_models");
  }
  syncCompareModeOptionsAndStatusBar();
  if (typeof updateUnifiedHeaderTrigger === "function") {
    updateUnifiedHeaderTrigger();
  }
}

export function toggleCompareModelSelection(modelValue) {
  const val = String(modelValue || "").trim();
  if (!val) return;
  const idx = compareModels.indexOf(val);
  if (idx >= 0) {
    compareModels.splice(idx, 1);
  } else {
    if (compareModels.length >= COMPARE_MAX_MODELS) {
      showToast(`Compare mode supports up to ${COMPARE_MAX_MODELS} models at once.`, "warning", "Compare Limit");
      return;
    }
    compareModels.push(val);
  }
  try {
    localStorage.setItem("hugur_compare_models", JSON.stringify(compareModels));
  } catch { /* ignore */ }
  syncCompareModeUi();
  populateModelSelectors(availableModels);
}

export function setupCompareModeToggle() {
  const toggleBtn = document.getElementById("btn-compare-mode-toggle");
  if (!toggleBtn || toggleBtn._boundCompareToggle) return;
  toggleBtn._boundCompareToggle = true;

  toggleBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    compareMode = !compareMode;
    if (compareMode) {
      const concrete = _collectConcreteAvailableModels();
      (typeof __set_compareModels === "function" ? __set_compareModels(compareModels.filter((m) => concrete.includes(m))) : (globalThis.compareModels = (compareModels.filter((m) => concrete.includes(m)))));
      if (compareModels.length < COMPARE_MIN_MODELS) {
        for (const cand of concrete) {
          if (!compareModels.includes(cand)) {
            compareModels.push(cand);
          }
          if (compareModels.length >= COMPARE_MIN_MODELS) break;
        }
      }
      try {
        localStorage.setItem("hugur_compare_models", JSON.stringify(compareModels));
      } catch { /* ignore */ }
    }
    syncCompareModeUi();
    populateModelSelectors(availableModels);
    if (compareMode && compareModels.length < COMPARE_MIN_MODELS) {
      openCustomModelMenu({ focusMode: "initial" });
    }
  });

  syncCompareModeUi();
}

export function _formatCompareTelemetryText(tel) {
  if (!tel || typeof tel !== "object") return "";
  const parts = [];
  if (tel.latency_ms != null && Number.isFinite(Number(tel.latency_ms))) {
    const secs = (Number(tel.latency_ms) / 1000).toFixed(1);
    parts.push(`${secs}s`);
  }
  if (tel.tokens_per_sec != null && Number.isFinite(Number(tel.tokens_per_sec)) && Number(tel.tokens_per_sec) > 0) {
    parts.push(`${Math.round(Number(tel.tokens_per_sec))} tok/s`);
  }
  return parts.join(" · ");
}

export function getCompareSiblingsForDagNode(node, turnsMap) {
  if (!node || node.role !== "assistant" || !node.compare_group_id || !turnsMap || typeof turnsMap !== "object") {
    return [];
  }
  const gid = String(node.compare_group_id || "");
  const pid = node.parent_turn_id || null;
  if (!gid) return [];
  const sibs = [];
  Object.values(turnsMap).forEach((t) => {
    if (!t || t.role !== "assistant") return;
    if (String(t.compare_group_id || "") !== gid) return;
    if ((t.parent_turn_id || null) !== pid) return;
    if (t.model === "Model Council (Merged)") return;
    sibs.push(t);
  });
  sibs.sort((a, b) => (Number(a.created_at || 0) - Number(b.created_at || 0)) || String(a.turn_id).localeCompare(String(b.turn_id)));
  return sibs;
}

export function getMergedCouncilSiblingForDagNode(node, turnsMap) {
  if (!node || !node.compare_group_id || !turnsMap || typeof turnsMap !== "object") return null;
  const gid = String(node.compare_group_id || "");
  const pid = node.parent_turn_id || null;
  const found = Object.values(turnsMap).find(
    (t) =>
      t &&
      t.role === "assistant" &&
      String(t.compare_group_id || "") === gid &&
      (t.parent_turn_id || null) === pid &&
      t.model === "Model Council (Merged)"
  );
  return found || null;
}

export function _renderCompareMarkdownInto(el, rawText) {
  if (!el) return;
  const txt = String(rawText || "");
  if (typeof formatMarkdown === "function") {
    el.innerHTML = formatMarkdown(txt);
  } else if (typeof globalThis.renderMarkdown === "function") {
    el.innerHTML = globalThis.renderMarkdown(txt);
  } else {
    el.textContent = txt;
  }
}

export function _getCompareColumnDom(cardEl, colIdx) {
  if (!cardEl || !cardEl._compareState) return null;
  const col = cardEl._compareState.columns[colIdx];
  if (!col) return null;
  if (col._dom && col._dom.colEl) {
    return col._dom;
  }
  const colEl = cardEl.querySelector(`.compare-column[data-col-index="${colIdx}"]`);
  if (!colEl) return null;
  const dom = {
    colEl,
    telEl: colEl.querySelector(".compare-col-telemetry"),
    actionsEl: colEl.querySelector(".compare-col-actions"),
    bodyEl: colEl.querySelector(".compare-col-body"),
  };
  col._dom = dom;
  return dom;
}

export function _renderCompareLiveMarkdownInto(cardEl, colIdx, bodyEl, liveText) {
  if (!bodyEl) return;
  const txt = String(liveText || "");
  if (typeof _renderIncrementalMarkdown !== "function") {
    _renderCompareMarkdownInto(bodyEl, txt);
    return;
  }
  const state = cardEl && cardEl._compareState ? cardEl._compareState : null;
  const col = state && state.columns ? state.columns[colIdx] : null;
  const expectedTaskId = col && col.taskId ? String(col.taskId) : "";
  const expectedJob =
    expectedTaskId && typeof activeChatJobs !== "undefined" ? activeChatJobs.get(expectedTaskId) : null;
  const taskKey = expectedTaskId || `${(state && state.cardId) || "compare"}:col:${colIdx}`;
  const workerClient = typeof _getStreamingMarkdownClient === "function" ? _getStreamingMarkdownClient() : null;
  const isStillValid = () => {
    if (!cardEl) return false;
    if (typeof cardEl.isConnected === "boolean" && !cardEl.isConnected) return false;
    if (!state || cardEl._compareState !== state) return false;
    const currentCol = state.columns[colIdx];
    if (!currentCol || currentCol !== col) return false;
    if (currentCol.status !== "running") return false;
    if (expectedTaskId) {
      if (String(currentCol.taskId || "") !== expectedTaskId) return false;
      if (typeof activeChatJobs !== "undefined") {
        const activeJob = activeChatJobs.get(expectedTaskId);
        if (!activeJob || (expectedJob && activeJob !== expectedJob)) return false;
      }
    }
    return true;
  };
  _renderIncrementalMarkdown(bodyEl, txt, {
    taskId: taskKey,
    workerClient,
    isStillValid,
  });
}

export function _renderCompareColumnStreamTick(cardEl, colIdx) {
  if (!cardEl || !cardEl._compareState) return;
  const state = cardEl._compareState;
  const col = state.columns[colIdx];
  const dom = _getCompareColumnDom(cardEl, colIdx);
  if (!col || !dom) return;

  if (dom.telEl) {
    const sec = ((Date.now() - (col.startTime || Date.now())) / 1000).toFixed(1);
    dom.telEl.textContent = `Streaming · ${sec}s`;
  }

  if (dom.bodyEl) {
    const liveText = String(col.text || "");
    if (liveText) {
      _renderCompareLiveMarkdownInto(cardEl, colIdx, dom.bodyEl, liveText);
    } else {
      if (typeof resetStreamingContainerState === "function") {
        resetStreamingContainerState(dom.bodyEl);
      }
      dom.bodyEl.innerHTML = `<div class="compare-col-status-line">${escapeHtml(col.phase || "Generating...")}</div>`;
    }
  }
}

export function _updateCompareCardFooterState(cardEl) {
  if (!cardEl) return;
  const state = cardEl._compareState;
  if (!state) return;
  const mergeBtn = state._mergeBtn || cardEl.querySelector(".compare-merge-btn");
  if (!mergeBtn) return;
  if (!state._mergeBtn) state._mergeBtn = mergeBtn;
  const completedCount = state.columns.filter(
    (c) => c.status === "completed" && String(c.text || "").trim().length > 0
  ).length;
  const anyRunning = state.columns.some((c) => c.status === "running" || c.status === "queued");
  mergeBtn.disabled = completedCount < 2 || anyRunning || Boolean(state.merging);
  mergeBtn.textContent = state.merging ? "Synthesizing..." : "Merge with Council";
}

export function _renderCompareCouncilSynthesis(cardEl, councilResult) {
  if (!cardEl || !councilResult) return;
  const host = cardEl.querySelector(".compare-council-host");
  if (!host) return;
  const modelsList = Array.isArray(councilResult.models) ? councilResult.models.join(" + ") : "";
  const synthText = String(councilResult.synthesis || councilResult.formatted_markdown || "");
  const agreements = Array.isArray(councilResult.agreements) ? councilResult.agreements : [];
  const disagreements = Array.isArray(councilResult.disagreements) ? councilResult.disagreements : [];

  const block = document.createElement("div");
  block.className = "compare-council-block";

  const hdr = document.createElement("div");
  hdr.className = "compare-council-header";
  const badge = document.createElement("span");
  badge.className = "compare-council-badge";
  badge.textContent = modelsList ? `Model Council Synthesis · ${modelsList}` : "Model Council Synthesis";
  hdr.appendChild(badge);

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "compare-col-btn";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(synthText);
      copyBtn.textContent = "Copied";
      setTimeout(() => { copyBtn.textContent = "Copy"; }, 1200);
    } catch { /* ignore */ }
  });
  hdr.appendChild(copyBtn);
  block.appendChild(hdr);

  const bodyDiv = document.createElement("div");
  bodyDiv.className = "compare-council-body";
  _renderCompareMarkdownInto(bodyDiv, synthText);
  block.appendChild(bodyDiv);

  if (agreements.length > 0 || disagreements.length > 0) {
    const details = document.createElement("details");
    details.className = "council-collapsible";
    details.style.marginTop = "10px";
    const summary = document.createElement("summary");
    summary.textContent = `Consensus Matrix (${agreements.length} agreements, ${disagreements.length} divergences)`;
    details.appendChild(summary);
    const listWrap = document.createElement("div");
    listWrap.style.marginTop = "6px";
    agreements.slice(0, 4).forEach((ag) => {
      const p = document.createElement("p");
      p.textContent = `✓ ${ag.point || ag.summary || JSON.stringify(ag)}`;
      listWrap.appendChild(p);
    });
    disagreements.slice(0, 4).forEach((dg) => {
      const p = document.createElement("p");
      p.textContent = `≠ ${dg.topic || dg.point || dg.summary || JSON.stringify(dg)}`;
      listWrap.appendChild(p);
    });
    details.appendChild(listWrap);
    block.appendChild(details);
  }

  host.innerHTML = "";
  host.appendChild(block);
}

export function _applyCompareColumnUiState(cardEl, colIdx) {
  if (!cardEl || !cardEl._compareState) return;
  const state = cardEl._compareState;
  const col = state.columns[colIdx];
  const dom = _getCompareColumnDom(cardEl, colIdx);
  if (!col || !dom || !dom.colEl) return;

  const { colEl, telEl, actionsEl, bodyEl } = dom;
  const isSelected = Boolean(col.turnId && state.selectedTurnId && col.turnId === state.selectedTurnId);
  colEl.classList.toggle("is-selected", isSelected);

  if (telEl) {
    if (col.status === "queued") {
      telEl.textContent = "Queued (VRAM)";
    } else if (col.status === "running") {
      const sec = ((Date.now() - (col.startTime || Date.now())) / 1000).toFixed(1);
      telEl.textContent = `Streaming · ${sec}s`;
    } else if (col.status === "aborted") {
      telEl.textContent = "Stopped";
    } else if (col.status === "error") {
      telEl.textContent = "Error";
    } else {
      telEl.textContent = _formatCompareTelemetryText(col.telemetry) || "Done";
    }
  }

  let actionsChanged = false;
  if (actionsEl) {
    const isActive = col.status === "running" || col.status === "queued";
    const nextMode = isActive ? "active" : "settled";
    const prevMode = actionsEl.dataset.compareActionsMode || "";
    const hadFocus = Boolean(document.activeElement && actionsEl.contains(document.activeElement));
    const modelLabel = String(col.model || "model");

    if (prevMode !== nextMode) {
      actionsChanged = true;
      actionsEl.innerHTML = "";
      actionsEl.dataset.compareActionsMode = nextMode;
      if (nextMode === "active") {
        const stopBtn = document.createElement("button");
        stopBtn.type = "button";
        stopBtn.className = "compare-col-btn compare-btn-stop";
        stopBtn.textContent = "Stop";
        stopBtn.addEventListener("click", () => {
          const currentCol = cardEl._compareState && cardEl._compareState.columns[colIdx];
          if (currentCol && currentCol.taskId) stopCompareColumnJob(currentCol.taskId);
        });
        actionsEl.appendChild(stopBtn);
      } else {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "compare-col-btn compare-btn-retry";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", () => {
          retryCompareColumn(cardEl, colIdx);
        });
        actionsEl.appendChild(retryBtn);

        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "compare-col-btn compare-btn-copy";
        copyBtn.textContent = "Copy";
        copyBtn.addEventListener("click", async () => {
          const currentCol = cardEl._compareState && cardEl._compareState.columns[colIdx];
          try {
            await navigator.clipboard.writeText((currentCol && currentCol.text) || "");
            copyBtn.textContent = "Copied";
            setTimeout(() => { copyBtn.textContent = "Copy"; }, 1200);
          } catch { /* ignore */ }
        });
        actionsEl.appendChild(copyBtn);

        const contBtn = document.createElement("button");
        contBtn.type = "button";
        contBtn.className = "compare-col-btn compare-btn-continue";
        contBtn.textContent = "Continue with this";
        contBtn.addEventListener("click", () => {
          const currentCol = cardEl._compareState && cardEl._compareState.columns[colIdx];
          if (currentCol && currentCol.turnId) selectCompareWinner(cardEl, currentCol.turnId);
        });
        actionsEl.appendChild(contBtn);
      }
    }

    if (nextMode === "active") {
      const stopBtn = actionsEl.querySelector(".compare-btn-stop");
      if (stopBtn) {
        stopBtn.setAttribute("aria-label", `Stop ${modelLabel}`);
      }
    } else {
      const retryBtn = actionsEl.querySelector(".compare-btn-retry");
      if (retryBtn) {
        retryBtn.title = `Retry ${modelLabel} without changing sibling columns`;
        retryBtn.setAttribute("aria-label", `Retry ${modelLabel}`);
      }

      const copyBtn = actionsEl.querySelector(".compare-btn-copy");
      if (copyBtn) {
        copyBtn.disabled = !String(col.text || "").trim();
        copyBtn.setAttribute("aria-label", `Copy ${modelLabel} reply`);
      }

      const contBtn = actionsEl.querySelector(".compare-btn-continue");
      if (contBtn) {
        contBtn.classList.toggle("is-selected", isSelected);
        contBtn.setAttribute("aria-pressed", isSelected ? "true" : "false");
        contBtn.disabled = !col.turnId || col.status !== "completed";
        contBtn.setAttribute("aria-label", `Continue with this (${modelLabel})`);
      }
    }

    if (hadFocus && prevMode && prevMode !== nextMode) {
      const nextFocusTarget = actionsEl.querySelector("button:not(:disabled)");
      if (nextFocusTarget && typeof nextFocusTarget.focus === "function") {
        nextFocusTarget.focus();
      }
    }
  }

  const isActiveStatus = col.status === "running" || col.status === "queued";
  if (bodyEl) {
    if (col.status === "error") {
      if (typeof resetStreamingContainerState === "function") {
        resetStreamingContainerState(bodyEl);
      }
      bodyEl.innerHTML = `<div class="compare-col-error">${escapeHtml(col.error || "Model execution failed.")}</div>`;
    } else if (isActiveStatus) {
      const liveText = String(col.text || "");
      if (liveText) {
        _renderCompareLiveMarkdownInto(cardEl, colIdx, bodyEl, liveText);
      } else {
        if (typeof resetStreamingContainerState === "function") {
          resetStreamingContainerState(bodyEl);
        }
        bodyEl.innerHTML = `<div class="compare-col-status-line">${escapeHtml(col.phase || (col.status === "queued" ? "Queued (VRAM safety)..." : "Generating..."))}</div>`;
      }
    } else if (col.status === "aborted") {
      if (typeof resetStreamingContainerState === "function") {
        resetStreamingContainerState(bodyEl);
      }
      const partial = String(col.text || "").trim();
      if (partial) {
        _renderCompareMarkdownInto(bodyEl, partial + "\n\n*[Generation stopped]*");
      } else {
        bodyEl.innerHTML = `<div class="compare-col-status-line">Generation stopped. Click Retry to run this model again.</div>`;
      }
    } else {
      if (typeof resetStreamingContainerState === "function") {
        resetStreamingContainerState(bodyEl);
      }
      _renderCompareMarkdownInto(bodyEl, col.text || "");
    }
  }

  if (actionsChanged) {
    _updateCompareCardFooterState(cardEl);
  }
}

export function createCompareTurnCardElement({
  cardId,
  compareGroupId,
  userTurnId,
  topicId,
  sessionId,
  prompt,
  attachments = [],
  columns,
  selectedTurnId = "",
  mergedCouncilResult = null,
}) {
  const wrapper = document.createElement("div");
  wrapper.id = cardId;
  wrapper.className = "message assistant compare-turn-message";
  wrapper.setAttribute("data-compare-group-id", compareGroupId || "");
  if (selectedTurnId) {
    wrapper.setAttribute("data-turn-id", selectedTurnId);
  }

  const card = document.createElement("div");
  card.className = "compare-turn-card";

  const state = {
    cardId,
    compareGroupId: compareGroupId || "",
    userTurnId: userTurnId || "",
    topicId: topicId || "",
    sessionId: sessionId || activeSessionId,
    prompt: prompt || "",
    attachments: Array.isArray(attachments) ? [...attachments] : [],
    selectedTurnId: selectedTurnId || "",
    activeTabIndex: 0,
    isTabView: false,
    merging: false,
    columns: columns.map((c) => ({
      model: c.model,
      taskId: c.taskId || "",
      turnId: c.turnId || "",
      status: c.status || "running",
      phase: c.phase || "Connecting...",
      text: c.text || "",
      error: c.error || "",
      telemetry: c.telemetry || null,
      startTime: c.startTime || Date.now(),
    })),
  };
  wrapper._compareState = state;

  const toolbar = document.createElement("div");
  toolbar.className = "compare-toolbar";
  if (state.columns.length <= 2) {
    toolbar.style.display = "none";
  }

  const pillsWrap = document.createElement("div");
  pillsWrap.className = "compare-tab-pills";

  const scrollWrap = document.createElement("div");
  scrollWrap.className = "compare-columns-scroll a11y-scroll-region";
  scrollWrap.tabIndex = 0;
  scrollWrap.setAttribute("role", "region");
  scrollWrap.setAttribute("aria-label", "Model comparison columns");

  const grid = document.createElement("div");
  grid.className = `compare-columns-grid ${state.columns.length > 2 ? "is-multi-scroll" : ""}`;

  const syncTabViewUi = () => {
    grid.classList.toggle("is-tab-view", state.isTabView);
    const cols = grid.querySelectorAll(".compare-column");
    cols.forEach((cEl, i) => {
      cEl.classList.toggle("is-tab-visible", i === state.activeTabIndex);
    });
    const pills = pillsWrap.querySelectorAll(".compare-tab-pill");
    pills.forEach((pEl, i) => {
      const isActivePill = i === state.activeTabIndex;
      pEl.classList.toggle("is-active", isActivePill);
      pEl.setAttribute("aria-pressed", isActivePill ? "true" : "false");
    });
    const nextToggleLabel = state.isTabView ? "Columns view" : "Tab view";
    if (viewToggleBtn.textContent !== nextToggleLabel) {
      viewToggleBtn.textContent = nextToggleLabel;
    }
    viewToggleBtn.setAttribute("aria-pressed", state.isTabView ? "true" : "false");
  };
  state._syncTabViewUi = syncTabViewUi;

  const safeCardId = String(cardId || compareGroupId || `compare-card-${Date.now()}`).replace(/[^a-zA-Z0-9_-]/g, "-");

  state.columns.forEach((col, idx) => {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = `compare-tab-pill ${idx === 0 ? "is-active" : ""}`;
    pill.setAttribute("aria-pressed", idx === 0 ? "true" : "false");
    pill.textContent = col.model;
    pill.addEventListener("click", () => {
      state.activeTabIndex = idx;
      syncTabViewUi();
      if (!state.isTabView) {
        const targetCol = grid.querySelector(`.compare-column[data-col-index="${idx}"]`);
        if (targetCol && typeof targetCol.scrollIntoView === "function") {
          targetCol.scrollIntoView({ behavior: "smooth", inline: "start", block: "nearest" });
        }
      }
    });
    pillsWrap.appendChild(pill);

    const modelHeadingId = `${safeCardId}-col-${idx}-model`;
    const colEl = document.createElement("article");
    colEl.className = `compare-column ${idx === 0 ? "is-tab-visible" : ""}`;
    colEl.setAttribute("data-col-index", String(idx));
    colEl.setAttribute("data-model", col.model);
    colEl.setAttribute("aria-labelledby", modelHeadingId);
    colEl.innerHTML = `
      <div class="compare-col-header">
        <div class="compare-col-meta">
          <span class="compare-col-model" id="${escapeHtml(modelHeadingId)}" title="${escapeHtml(col.model)}">${escapeHtml(col.model)}</span>
          <span class="compare-col-telemetry"></span>
        </div>
        <div class="compare-col-actions"></div>
      </div>
      <div class="compare-col-body"></div>
    `;
    col._dom = {
      colEl,
      telEl: colEl.querySelector(".compare-col-telemetry"),
      actionsEl: colEl.querySelector(".compare-col-actions"),
      bodyEl: colEl.querySelector(".compare-col-body"),
    };
    grid.appendChild(colEl);
  });

  const viewToggleBtn = document.createElement("button");
  viewToggleBtn.type = "button";
  viewToggleBtn.className = "compare-view-toggle-btn";
  viewToggleBtn.textContent = "Tab view";
  viewToggleBtn.setAttribute("aria-pressed", "false");
  viewToggleBtn.addEventListener("click", () => {
    state.isTabView = !state.isTabView;
    syncTabViewUi();
  });

  toolbar.appendChild(pillsWrap);
  toolbar.appendChild(viewToggleBtn);
  card.appendChild(toolbar);

  scrollWrap.appendChild(grid);
  card.appendChild(scrollWrap);

  const footer = document.createElement("div");
  footer.className = "compare-footer-bar";
  const hintText = state.columns.length === 2
    ? "Pick a reply to continue this branch, or synthesize both."
    : `Pick a reply to continue this branch, or synthesize all ${state.columns.length}.`;
  footer.innerHTML = `
    <span class="compare-footer-hint">${escapeHtml(hintText)}</span>
    <button type="button" class="compare-merge-btn" disabled>Merge with Council</button>
  `;
  const mergeBtn = footer.querySelector(".compare-merge-btn");
  state._mergeBtn = mergeBtn || null;
  if (mergeBtn) {
    mergeBtn.addEventListener("click", () => mergeCompareWithCouncil(wrapper));
  }
  card.appendChild(footer);

  const councilHost = document.createElement("div");
  councilHost.className = "compare-council-host";
  card.appendChild(councilHost);

  wrapper.appendChild(card);

  state.columns.forEach((_, idx) => _applyCompareColumnUiState(wrapper, idx));
  if (mergedCouncilResult) {
    _renderCompareCouncilSynthesis(wrapper, mergedCouncilResult);
  }
  return wrapper;
}

export function renderHydratedCompareTurnCard({
  activeNode,
  siblings,
  mergedCouncilNode,
  userPrompt,
  sessionId,
  metaByTurnId,
}) {
  const cols = siblings.map((sib) => {
    const localM = metaByTurnId ? (metaByTurnId.get(sib.turn_id) || {}) : {};
    return {
      model: sib.model || localM.model || "Model",
      turnId: sib.turn_id,
      status: "completed",
      text: sib.content || localM.text || "",
      telemetry: sib.compare_telemetry || localM.compare_telemetry || null,
    };
  });
  let mergedCouncilResult = null;
  if (mergedCouncilNode) {
    const mMeta = metaByTurnId ? (metaByTurnId.get(mergedCouncilNode.turn_id) || {}) : {};
    mergedCouncilResult = mMeta.council_result || {
      models: (mergedCouncilNode.compare_telemetry && mergedCouncilNode.compare_telemetry.models) || cols.map((c) => c.model),
      synthesis: mergedCouncilNode.content || "",
      agreements: [],
      disagreements: [],
    };
  }
  const el = createCompareTurnCardElement({
    cardId: `compare-turn-${activeNode.compare_group_id || activeNode.turn_id}`,
    compareGroupId: activeNode.compare_group_id || "",
    userTurnId: activeNode.parent_turn_id || "",
    topicId: activeNode.topic_id || "",
    sessionId,
    prompt: userPrompt,
    columns: cols,
    selectedTurnId: activeNode.turn_id,
    mergedCouncilResult,
  });
  const sig = `${activeNode.compare_group_id || ""}|${activeNode.turn_id || ""}|${siblings.map((s) => s.turn_id).join(",")}|${mergedCouncilNode ? mergedCouncilNode.turn_id : ""}`;
  el.setAttribute("data-compare-sig", sig);
  return el;
}

export async function dispatchCompareChatRequest(promptToSend, sentAttachments, userMsgRecord) {
  const targetSessionId = activeSessionId;
  const modelsToCompare = [...compareModels].slice(0, COMPARE_MAX_MODELS);
  const cardId = "compare-" + Date.now();
  const activeInfParams = getActiveSessionInferenceParams();
  const structuredGuard =
    typeof ensureStructuredOutputValidBeforeSend === "function"
      ? ensureStructuredOutputValidBeforeSend(activeInfParams)
      : { ok: true };
  if (!structuredGuard.ok) {
    syncSendButtonForActiveSession();
    renderChatHistorySidebar();
    return;
  }

  let effectiveHistory = [];
  try {
    const activeSesObj = chatSessions.find((s) => s.id === targetSessionId);
    if (activeSesObj && Array.isArray(activeSesObj.messages) && activeSesObj.messages.length > 0) {
      const userIdx = userMsgRecord ? activeSesObj.messages.lastIndexOf(userMsgRecord) : -1;
      effectiveHistory = buildCleanHistoryFromMessages(
        activeSesObj.messages,
        userIdx >= 0 ? userIdx : activeSesObj.messages.length
      );
    } else if (Array.isArray(chatHistory)) {
      effectiveHistory = chatHistory.filter(
        (m) => m && (m.role === "user" || (m.role === "assistant" && !/^(?:Error:|Server connection error:)/i.test(String(m.content || "").trim())))
      );
    }
  } catch {
    effectiveHistory = [];
  }

  const cardEl = createCompareTurnCardElement({
    cardId,
    compareGroupId: "",
    userTurnId: "",
    topicId: activeDagState?.activeTopicId || "",
    sessionId: targetSessionId,
    prompt: promptToSend,
    attachments: sentAttachments,
    columns: modelsToCompare.map((m) => ({
      model: m,
      status: "running",
      phase: "Submitting compare turn...",
      startTime: Date.now(),
    })),
  });
  if (messagesList) {
    messagesList.querySelectorAll(".message.welcome").forEach((el) => el.remove());
    messagesList.appendChild(cardEl);
    if (typeof _scrollMessagesListToBottom === "function") {
      _scrollMessagesListToBottom();
    } else {
      messagesList.scrollTop = 1e9;
    }
  }

  const payload = buildChatSubmitPayload({
    prompt: promptToSend,
    model: modelsToCompare[0],
    models: modelsToCompare,
    sessionId: targetSessionId,
    projectPath: activeProjectPath,
    compareMode: true,
    attachments: sentAttachments,
    includeHistory: true,
    history: effectiveHistory,
    isEphemeral: typeof isTemporarySession === "function" && isTemporarySession(targetSessionId),
    presetId: typeof activePresetId !== "undefined" ? activePresetId : "",
    presetObj: typeof getActivePresetObject === "function" ? getActivePresetObject() : null,
    inferenceParams: activeInfParams,
    collectionIds: [...activeRagCollectionIds],
  });

  try {
    const submitRes = await fetch(`${API_BASE}/api/chat/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const submitData = await submitRes.json();
    if (!submitRes.ok || !submitData.success || !Array.isArray(submitData.tasks)) {
      const errMsg = submitData.error || "Compare submit failed.";
      cardEl._compareState.columns.forEach((c, idx) => {
        c.status = "error";
        c.error = errMsg;
        _applyCompareColumnUiState(cardEl, idx);
      });
      showToast(errMsg, "error", "Compare Failed");
      return;
    }

    cardEl._compareState.compareGroupId = submitData.compare_group_id || "";
    cardEl._compareState.userTurnId = submitData.user_turn_id || "";
    cardEl._compareState.topicId = submitData.topic_id || "";
    cardEl.setAttribute("data-compare-group-id", submitData.compare_group_id || "");

    const streamPromises = submitData.tasks.map((taskInfo, idx) => {
      const col = cardEl._compareState.columns[idx];
      if (!col) return Promise.resolve();
      col.taskId = taskInfo.task_id;
      col.status = taskInfo.queued ? "queued" : "running";
      col.phase = taskInfo.queued
        ? "Queued (VRAM safety) — waiting for local GPU headroom..."
        : `Generating with ${col.model}...`;
      col.startTime = Date.now();
      _applyCompareColumnUiState(cardEl, idx);

      const jobInfo = {
        taskId: taskInfo.task_id,
        isCompareChild: true,
        compareGroupId: submitData.compare_group_id || "",
        compareCardId: cardId,
        compareColIndex: idx,
        compareModel: col.model,
        sharedUserTurnId: submitData.user_turn_id || "",
        targetSessionId,
        promptToSend,
        userMsgRecord,
        abortController: new AbortController(),
        streamText: "",
        streamOffset: 0,
        startTime: Date.now(),
      };
      activeChatJobs.set(taskInfo.task_id, jobInfo);
      return streamCompareColumnJob(taskInfo.task_id, cardEl, idx);
    });

    syncSendButtonForActiveSession();
    renderChatHistorySidebar();
    await Promise.allSettled(streamPromises);
    syncSendButtonForActiveSession();
    renderChatHistorySidebar();
  } catch (err) {
    cardEl._compareState.columns.forEach((c, idx) => {
      c.status = "error";
      c.error = err.message || "Network error during compare submit";
      _applyCompareColumnUiState(cardEl, idx);
    });
    syncSendButtonForActiveSession();
  }
}

export async function streamCompareColumnJob(taskId, cardEl, colIdx) {
  const jobInfo = activeChatJobs.get(taskId);
  if (!jobInfo || !cardEl || !cardEl._compareState) return;
  const col = cardEl._compareState.columns[colIdx];
  if (!col) return;

  const scheduler = createAdaptiveStreamRenderScheduler({
    getTextLength: () => (col.text || "").length,
    canCommit: () => activeChatJobs.get(taskId) === jobInfo && col.status === "running",
    onRender: () => _renderCompareColumnStreamTick(cardEl, colIdx),
  });

  const cleanupStreamingState = () => {
    scheduler.finish();
    if (jobInfo._cancelScheduledRender === scheduler.cancel) {
      jobInfo._cancelScheduledRender = null;
    }
    if (col._cancelScheduledRender === scheduler.cancel) {
      col._cancelScheduledRender = null;
    }
    if (typeof _cancelStreamingMarkdownJob === "function") {
      _cancelStreamingMarkdownJob(taskId);
    }
    const dom = _getCompareColumnDom(cardEl, colIdx);
    if (dom && dom.bodyEl && typeof resetStreamingContainerState === "function") {
      resetStreamingContainerState(dom.bodyEl);
    }
  };

  jobInfo._cancelScheduledRender = scheduler.cancel;
  col._cancelScheduledRender = scheduler.cancel;

  try {
    const res = await fetch(
      `${API_BASE}/api/chat/stream?task_id=${encodeURIComponent(taskId)}&offset=${Number(jobInfo.streamOffset || 0)}`,
      { signal: jobInfo.abortController ? jobInfo.abortController.signal : undefined }
    );
    if (!res.ok || !res.body) {
      throw new Error(`Stream failed (HTTP ${res.status})`);
    }

    const handleEvent = (evName, rawData) => {
      if (!rawData) return;
      let payload;
      try { payload = JSON.parse(rawData); } catch { return; }
      jobInfo.streamOffset = (jobInfo.streamOffset || 0) + 1;

      if (evName === "phase" && payload.phase) {
        col.phase = payload.phase;
        if (/queued/i.test(payload.phase)) {
          col.status = "queued";
        } else {
          col.status = "running";
        }
        _applyCompareColumnUiState(cardEl, colIdx);
      } else if (evName === "reset") {
        if (typeof _invalidateStreamingMarkdownJob === "function") {
          _invalidateStreamingMarkdownJob(taskId);
        }
        scheduler.cancel();
        col.text = "";
        jobInfo.streamText = "";
        const dom = _getCompareColumnDom(cardEl, colIdx);
        if (dom && dom.bodyEl && typeof resetStreamingContainerState === "function") {
          resetStreamingContainerState(dom.bodyEl);
        }
        _applyCompareColumnUiState(cardEl, colIdx);
      } else if (evName === "token" && payload.delta) {
        const prevStatus = col.status;
        col.status = "running";
        col.text = (col.text || "") + payload.delta;
        jobInfo.streamText = col.text;
        if (prevStatus !== "running") {
          _applyCompareColumnUiState(cardEl, colIdx);
        } else {
          scheduler.schedule();
        }
      } else if (evName === "done") {
        cleanupStreamingState();
        activeChatJobs.delete(taskId);
        const r = payload.result || {};
        col.status = "completed";
        col.text = r.response || col.text || "";
        col.turnId = r.assistant_turn_id || col.turnId || "";
        col.telemetry = r.compare_telemetry || {
          latency_ms: r.latency_ms || Math.max(1, Date.now() - (col.startTime || Date.now())),
          tokens_per_sec: r.tokens_per_sec || null,
        };
        if (!cardEl._compareState.selectedTurnId && col.turnId) {
          cardEl._compareState.selectedTurnId = col.turnId;
          cardEl.setAttribute("data-turn-id", col.turnId);
        }
        if (r.topic_routing && Array.isArray(r.topic_routing.branches)) {
          const isTargetActive = activeSessionId === jobInfo.targetSessionId;
          if (Array.isArray(r.dag_active_path) && r.dag_active_path.length > 0) {
            syncLocalSessionFromDagPath(jobInfo.targetSessionId, r.dag_active_path, { forceSave: true });
          }
          if (isTargetActive) {
            (typeof __set_activeDagState === "function" ? __set_activeDagState({
              ...activeDagState,
              sessionId: jobInfo.targetSessionId,
              activeTopicId: r.topic_routing.topic_id || activeDagState.activeTopicId,
              branches: r.topic_routing.branches,
              activePath: Array.isArray(r.dag_active_path) ? r.dag_active_path : activeDagState.activePath,
            }) : (globalThis.activeDagState = ({
              ...activeDagState,
              sessionId: jobInfo.targetSessionId,
              activeTopicId: r.topic_routing.topic_id || activeDagState.activeTopicId,
              branches: r.topic_routing.branches,
              activePath: Array.isArray(r.dag_active_path) ? r.dag_active_path : activeDagState.activePath,
            })));
            renderBranchesDrawer();
            if (Array.isArray(r.dag_active_path) && r.dag_active_path.length > 0) {
              (typeof __set_chatHistory === "function" ? __set_chatHistory(r.dag_active_path
                .filter((n) => n && (n.role === "user" || n.role === "assistant"))
                .map((n) => ({ role: n.role, content: n.content || "" }))) : (globalThis.chatHistory = (r.dag_active_path
                .filter((n) => n && (n.role === "user" || n.role === "assistant"))
                .map((n) => ({ role: n.role, content: n.content || "" })))));
            }
          }
        }
        _applyCompareColumnUiState(cardEl, colIdx);
        syncSendButtonForActiveSession();
      } else if (evName === "aborted") {
        cleanupStreamingState();
        activeChatJobs.delete(taskId);
        col.status = "aborted";
        if (payload.partial_text) col.text = payload.partial_text;
        _applyCompareColumnUiState(cardEl, colIdx);
        syncSendButtonForActiveSession();
      } else if (evName === "error") {
        cleanupStreamingState();
        activeChatJobs.delete(taskId);
        col.status = "error";
        col.error = payload.error || "Execution failed";
        _applyCompareColumnUiState(cardEl, colIdx);
        syncSendButtonForActiveSession();
      }
    };

    await consumeSseStream(res.body, {
      signal: jobInfo.abortController ? jobInfo.abortController.signal : undefined,
      shouldContinue: () => !scheduler.isFinished(),
      flushTailOnEof: true,
      onEvent: (evName, data) => {
        handleEvent(evName, data);
        if (scheduler.isFinished()) return false;
      },
    });
    if (!scheduler.isFinished()) {
      cleanupStreamingState();
      activeChatJobs.delete(taskId);
      if (jobInfo.abortController?.signal?.aborted) {
        col.status = "aborted";
      } else {
        col.status = "error";
        col.error = col.error || "Stream ended unexpectedly";
      }
      _applyCompareColumnUiState(cardEl, colIdx);
      syncSendButtonForActiveSession();
    }
  } catch (err) {
    const wasAlreadyAborted = col.status === "aborted";
    cleanupStreamingState();
    activeChatJobs.delete(taskId);
    if (err && err.name === "AbortError") {
      col.status = "aborted";
      if (!wasAlreadyAborted) {
        _applyCompareColumnUiState(cardEl, colIdx);
      }
    } else {
      col.status = "error";
      col.error = err.message || "Stream connection interrupted";
      _applyCompareColumnUiState(cardEl, colIdx);
    }
    syncSendButtonForActiveSession();
  } finally {
    scheduler.cancel();
    if (jobInfo._cancelScheduledRender === scheduler.cancel) {
      jobInfo._cancelScheduledRender = null;
    }
    if (col._cancelScheduledRender === scheduler.cancel) {
      col._cancelScheduledRender = null;
    }
  }
}

export function stopCompareColumnJob(taskId, options = {}) {
  const jobInfo = activeChatJobs.get(taskId);
  if (!jobInfo) return;
  if (typeof jobInfo._cancelScheduledRender === "function") {
    try { jobInfo._cancelScheduledRender(); } catch { /* ignore */ }
    jobInfo._cancelScheduledRender = null;
  }
  if (typeof _cancelStreamingMarkdownJob === "function") {
    _cancelStreamingMarkdownJob(taskId);
  }
  try { jobInfo.abortController?.abort(); } catch { /* ignore */ }
  fetch(`${API_BASE}/api/chat/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task_id: taskId }),
  }).catch(() => {});
  activeChatJobs.delete(taskId);
  const cardEl = document.getElementById(jobInfo.compareCardId);
  if (cardEl && cardEl._compareState) {
    const col = cardEl._compareState.columns[jobInfo.compareColIndex];
    if (col) {
      if (typeof col._cancelScheduledRender === "function") {
        try { col._cancelScheduledRender(); } catch { /* ignore */ }
        col._cancelScheduledRender = null;
      }
      const dom = _getCompareColumnDom(cardEl, jobInfo.compareColIndex);
      if (dom && dom.bodyEl && typeof resetStreamingContainerState === "function") {
        resetStreamingContainerState(dom.bodyEl);
      }
      col.status = "aborted";
      _applyCompareColumnUiState(cardEl, jobInfo.compareColIndex);
    }
  }
  syncSendButtonForActiveSession();
  if (!options.silentToast) {
    showToast(`Stopped ${jobInfo.compareModel}`, "info");
  }
}

export async function retryCompareColumn(cardEl, colIdx) {
  if (!cardEl || !cardEl._compareState) return;
  const state = cardEl._compareState;
  const col = state.columns[colIdx];
  if (!col) return;

  if (typeof col._cancelScheduledRender === "function") {
    try { col._cancelScheduledRender(); } catch { /* ignore */ }
    col._cancelScheduledRender = null;
  }
  if (col.taskId) {
    const prevTaskId = col.taskId;
    const prevJob = typeof activeChatJobs !== "undefined" ? activeChatJobs.get(prevTaskId) : null;
    if (prevJob) {
      if (typeof prevJob._cancelScheduledRender === "function") {
        try { prevJob._cancelScheduledRender(); } catch { /* ignore */ }
        prevJob._cancelScheduledRender = null;
      }
      try { prevJob.abortController?.abort(); } catch { /* ignore */ }
      activeChatJobs.delete(prevTaskId);
    }
    if (typeof _cancelStreamingMarkdownJob === "function") {
      _cancelStreamingMarkdownJob(prevTaskId);
    }
  }
  const dom = _getCompareColumnDom(cardEl, colIdx);
  if (dom && dom.bodyEl && typeof resetStreamingContainerState === "function") {
    resetStreamingContainerState(dom.bodyEl);
  }

  col.taskId = "";
  col.status = "running";
  col.text = "";
  col.error = "";
  col.phase = `Retrying ${col.model}...`;
  col.startTime = Date.now();
  _applyCompareColumnUiState(cardEl, colIdx);

  const payload = buildChatSubmitPayload({
    prompt: state.prompt,
    model: col.model,
    sessionId: state.sessionId || activeSessionId,
    projectPath: activeProjectPath,
    compareMode: true,
    attachments: Array.isArray(state.attachments) ? state.attachments : [],
    includeHistory: false,
    hasExplicitParent: true,
    parentTurnId: state.userTurnId || null,
    topicId: state.topicId || "",
    compareGroupId: state.compareGroupId || "",
    regenerate: Boolean(state.userTurnId),
  });

  try {
    const res = await fetch(`${API_BASE}/api/chat/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.success || !data.task_id) {
      col.status = "error";
      col.error = data.error || "Retry submission failed";
      _applyCompareColumnUiState(cardEl, colIdx);
      return;
    }
    col.taskId = data.task_id;
    const jobInfo = {
      taskId: data.task_id,
      isCompareChild: true,
      compareGroupId: state.compareGroupId,
      compareCardId: state.cardId,
      compareColIndex: colIdx,
      compareModel: col.model,
      sharedUserTurnId: state.userTurnId,
      targetSessionId: state.sessionId || activeSessionId,
      promptToSend: state.prompt,
      abortController: new AbortController(),
      streamText: "",
      streamOffset: 0,
      startTime: Date.now(),
    };
    activeChatJobs.set(data.task_id, jobInfo);
    syncSendButtonForActiveSession();
    await streamCompareColumnJob(data.task_id, cardEl, colIdx);
  } catch (err) {
    col.status = "error";
    col.error = err.message || "Retry request failed";
    _applyCompareColumnUiState(cardEl, colIdx);
  }
}

export async function selectCompareWinner(cardEl, turnId) {
  if (!cardEl || !cardEl._compareState || !turnId) return;
  const state = cardEl._compareState;
  state.selectedTurnId = turnId;
  cardEl.setAttribute("data-turn-id", turnId);
  state.columns.forEach((_, idx) => _applyCompareColumnUiState(cardEl, idx));
  await switchDagBranch({ turn_id: turnId });
}

export async function mergeCompareWithCouncil(cardEl) {
  if (!cardEl || !cardEl._compareState) return;
  const state = cardEl._compareState;
  if (state.merging) return;

  const responses = {};
  state.columns.forEach((c) => {
    if (c.status === "completed" && String(c.text || "").trim()) {
      responses[c.model] = c.text.trim();
    }
  });
  if (Object.keys(responses).length < 2) {
    showToast("At least 2 completed model replies are required to merge with Council.", "info");
    return;
  }

  state.merging = true;
  _updateCompareCardFooterState(cardEl);
  try {
    const mergeSessionId = state.sessionId || activeSessionId;
    const mergeBody = {
      session_id: mergeSessionId,
      compare_group_id: state.compareGroupId || "",
      user_turn_id: state.userTurnId || "",
      prompt: state.prompt || "",
      responses,
    };
    if (typeof isTemporarySession === "function" && isTemporarySession(mergeSessionId)) {
      mergeBody.ephemeral = true;
    }
    const res = await fetch(`${API_BASE}/api/chat/compare/merge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(mergeBody),
    });
    const data = await res.json();
    if (!res.ok || !data.success || !data.council_result) {
      showToast(data.error || "Failed to synthesize with Model Council.", "error");
      return;
    }
    _renderCompareCouncilSynthesis(cardEl, data.council_result);
  } catch (err) {
    showToast(`Council merge error: ${err.message}`, "error");
  } finally {
    state.merging = false;
    _updateCompareCardFooterState(cardEl);
  }
}

// Prompt Templates Drawer, Slash Expansion & Fill Prompt Variables Modal
export const PROMPT_SYSTEM_VARIABLES = new Set([
  "CLIPBOARD",
  "CURRENT_DATE",
  "CURRENT_DATETIME",
  "USER_NAME",
  "WORKSPACE_PATH",
]);

let userPromptTemplates = [];
let promptTemplateUserName = "User";
export const _promptDrawerState = {
  search: "",
  scope: "all",
  category: "all",
  editingId: "",
  pendingImportItems: null,
  wired: false,
};
let _promptVarsModalSession = null;

export function normalizePromptSlug(raw) {
  const cleaned = String(raw || "")
    .trim()
    .toLowerCase()
    .replace(/^\/+/, "")
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/-{2,}/g, "-")
    .replace(/^[-_]+|[-_]+$/g, "");
  if (!cleaned) return "";
  return `/${cleaned.slice(0, 63)}`;
}

export function isBuiltInSlashCommand(normalizedCmd) {
  if (!normalizedCmd) return false;
  const low = normalizedCmd.toLowerCase();
  return SLASH_COMMANDS.some(
    (entry) => !entry._dynamic && !entry._isPromptTemplate && String(entry.cmd || "").toLowerCase() === low
  );
}

export function parsePromptVariableOptions(rawSpec) {
  const optMatch = rawSpec.match(/options\s*=\s*(\[[^\]]*\])/i);
  if (!optMatch) return [];
  const bracketStr = optMatch[1];
  try {
    const parsed = JSON.parse(bracketStr);
    if (Array.isArray(parsed)) {
      return parsed.map((v) => String(v)).filter((v) => v.length > 0);
    }
  } catch {
    // Fallback for single-quoted or unquoted comma-separated options
    const inner = bracketStr.slice(1, -1).trim();
    if (!inner) return [];
    return inner
      .split(",")
      .map((s) => s.trim().replace(/^['"]|['"]$/g, ""))
      .filter((v) => v.length > 0);
  }
  return [];
}

export function parsePromptVariableQuotedAttr(rawSpec, attrName) {
  const re = new RegExp(`${attrName}\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^:\\s]+))`, "i");
  const m = rawSpec.match(re);
  if (!m) return "";
  return m[1] !== undefined ? m[1] : m[2] !== undefined ? m[2] : (m[3] || "");
}

export function parsePromptTemplateVariables(content) {
  const text = String(content || "");
  const tokenRe = /\{\{\s*([^{}]+?)\s*\}\}/g;
  const systemVars = new Set();
  const customMap = new Map();
  const displayChips = [];
  const seenChips = new Set();

  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    const inner = String(match[1] || "").trim();
    if (!inner) continue;
    const pipeIdx = inner.indexOf("|");
    const rawName = (pipeIdx >= 0 ? inner.slice(0, pipeIdx) : inner).trim();
    const rawSpec = pipeIdx >= 0 ? inner.slice(pipeIdx + 1).trim() : "";
    if (!rawName) continue;

    if (PROMPT_SYSTEM_VARIABLES.has(rawName)) {
      systemVars.add(rawName);
      const chip = `{{${rawName}}}`;
      if (!seenChips.has(chip)) {
        seenChips.add(chip);
        displayChips.push(chip);
      }
      continue;
    }

    const chip = `{{${rawName}}}`;
    if (!seenChips.has(chip)) {
      seenChips.add(chip);
      displayChips.push(chip);
    }

    let fieldType = "text";
    let required = false;
    let options = [];
    let defaultVal = "";
    let placeholder = "";

    if (rawSpec) {
      const lowerSpec = rawSpec.toLowerCase();
      const headType = lowerSpec.split(":")[0].trim();
      if (["text", "textarea", "select", "date"].includes(headType)) {
        fieldType = headType;
      }
      if (/(^|:|\s)required($|:|\s)/i.test(rawSpec)) {
        required = true;
      }
      options = parsePromptVariableOptions(rawSpec);
      if (options.length > 0 && fieldType === "text") {
        fieldType = "select";
      }
      defaultVal = parsePromptVariableQuotedAttr(rawSpec, "default");
      placeholder = parsePromptVariableQuotedAttr(rawSpec, "placeholder");
    }

    const existing = customMap.get(rawName);
    if (!existing) {
      customMap.set(rawName, {
        name: rawName,
        label: rawName.replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
        type: fieldType,
        required,
        options,
        defaultValue: defaultVal,
        placeholder,
      });
    } else {
      if (required) existing.required = true;
      if (existing.type === "text" && fieldType !== "text") existing.type = fieldType;
      if (options.length > 0 && existing.options.length === 0) existing.options = options;
      if (defaultVal && !existing.defaultValue) existing.defaultValue = defaultVal;
      if (placeholder && !existing.placeholder) existing.placeholder = placeholder;
    }
  }

  return {
    systemVars,
    customVars: Array.from(customMap.values()),
    displayChips,
  };
}

export async function resolvePromptSystemVariables(systemVarsSet) {
  const now = new Date();
  const pad2 = (n) => String(n).padStart(2, "0");
  const dateStr = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
  const datetimeStr = `${dateStr} ${pad2(now.getHours())}:${pad2(now.getMinutes())}:${pad2(now.getSeconds())}`;

  const values = {
    CURRENT_DATE: dateStr,
    CURRENT_DATETIME: datetimeStr,
    USER_NAME: promptTemplateUserName || "User",
    WORKSPACE_PATH: activeProjectPath || "(no workspace attached)",
    CLIPBOARD: "",
  };
  let clipboardStatus = "";

  // Read clipboard strictly on explicit invocation of a template containing {{CLIPBOARD}}
  if (systemVarsSet && systemVarsSet.has("CLIPBOARD")) {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.readText === "function") {
        const clipText = await navigator.clipboard.readText();
        values.CLIPBOARD = typeof clipText === "string" ? clipText : "";
        if (values.CLIPBOARD) {
          const lineCount = values.CLIPBOARD.split(/\r?\n/).length;
          clipboardStatus = `Clipboard: ${lineCount} ${lineCount === 1 ? "line" : "lines"} attached`;
        } else {
          clipboardStatus = "Clipboard: empty";
        }
      } else {
        clipboardStatus = "Clipboard: unavailable";
      }
    } catch {
      values.CLIPBOARD = "";
      clipboardStatus = "Clipboard: unavailable";
    }
  }

  return { values, clipboardStatus };
}

export function substitutePromptTemplate(content, systemValues, customValues) {
  return String(content || "").replace(/\{\{\s*([^{}]+?)\s*\}\}/g, (full, inner) => {
    const trimmed = String(inner || "").trim();
    const pipeIdx = trimmed.indexOf("|");
    const name = (pipeIdx >= 0 ? trimmed.slice(0, pipeIdx) : trimmed).trim();
    if (!name) return full;
    if (Object.prototype.hasOwnProperty.call(systemValues, name)) {
      return systemValues[name];
    }
    if (Object.prototype.hasOwnProperty.call(customValues, name)) {
      return customValues[name];
    }
    return full;
  });
}

export function mergeUserPromptTemplatesIntoSlashCommands() {
  for (let i = SLASH_COMMANDS.length - 1; i >= 0; i--) {
    if (SLASH_COMMANDS[i]._isPromptTemplate) SLASH_COMMANDS.splice(i, 1);
  }
  const existingSet = new Set(SLASH_COMMANDS.map((c) => String(c.cmd || "").toLowerCase()));
  (userPromptTemplates || []).forEach((tpl) => {
    const cmd = String(tpl && tpl.command ? tpl.command : "").trim();
    if (!cmd) return;
    const low = cmd.toLowerCase();
    // Never overwrite built-in commands or earlier colliding entries
    if (existingSet.has(low)) return;
    SLASH_COMMANDS.push({
      cmd,
      desc: tpl.description || tpl.title || "Saved Prompt Template",
      cat: tpl.scope === "workspace" ? "Prompt · Workspace" : "Prompt",
      _dynamic: true,
      _isPromptTemplate: true,
      _template: tpl,
    });
    existingSet.add(low);
  });
}

export function insertExpandedPromptIntoComposer(expandedText, options = {}) {
  if (!chatInput) return;
  const text = String(expandedText || "");
  if (options.fromSlash || !chatInput.value.trim() || chatInput.value.trim().startsWith("/")) {
    chatInput.value = text;
  } else {
    const sep = chatInput.value.endsWith("\n") ? "\n" : "\n\n";
    chatInput.value = `${chatInput.value}${sep}${text}`;
  }
  resizeChatInput();
  setChatDraft(activeSessionId, chatInput.value);
  chatInput.focus();
  chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
}

export async function invokePromptTemplate(template, options = {}) {
  if (!template || typeof template.content !== "string") return;
  const fromSlash = Boolean(options.fromSlash);
  const triggerEl = options.triggerEl || (fromSlash ? chatInput : document.activeElement);
  const priorDraft = chatInput ? chatInput.value : "";
  const parsed = parsePromptTemplateVariables(template.content);
  const { values: sysValues, clipboardStatus } = await resolvePromptSystemVariables(
    parsed.systemVars
  );

  if (parsed.customVars.length === 0) {
    const expanded = substitutePromptTemplate(template.content, sysValues, {});
    insertExpandedPromptIntoComposer(expanded, { fromSlash });
    return;
  }

  openPromptVariablesModal({
    template,
    parsed,
    sysValues,
    clipboardStatus,
    priorDraft,
    fromSlash,
    triggerEl,
  });
}

export function openPromptVariablesModal(session) {
  const modal = document.getElementById("prompt-variables-modal");
  const cmdEl = document.getElementById("prompt-vars-modal-cmd");
  const autoChip = document.getElementById("prompt-vars-auto-chip");
  const autoChipText = document.getElementById("prompt-vars-auto-chip-text");
  const fieldsContainer = document.getElementById("prompt-vars-fields");
  const errorEl = document.getElementById("prompt-vars-error");
  if (!modal || !fieldsContainer) return;

  _promptVarsModalSession = session;
  if (cmdEl) cmdEl.textContent = session.template.command || "/prompt";
  if (errorEl) {
    errorEl.textContent = "";
    errorEl.classList.add("hidden");
  }

  // Auto-resolved system variables preview chip
  const summaryParts = [];
  if (session.parsed.systemVars.has("CLIPBOARD") && session.clipboardStatus) {
    summaryParts.push(session.clipboardStatus);
  }
  if (session.parsed.systemVars.has("CURRENT_DATE")) {
    summaryParts.push(`Date: ${session.sysValues.CURRENT_DATE}`);
  }
  if (session.parsed.systemVars.has("CURRENT_DATETIME")) {
    summaryParts.push(`Time: ${session.sysValues.CURRENT_DATETIME}`);
  }
  if (session.parsed.systemVars.has("USER_NAME")) {
    summaryParts.push(`User: ${session.sysValues.USER_NAME}`);
  }
  if (session.parsed.systemVars.has("WORKSPACE_PATH")) {
    summaryParts.push(`Workspace: ${session.sysValues.WORKSPACE_PATH}`);
  }
  if (autoChip && autoChipText) {
    if (summaryParts.length > 0) {
      autoChipText.textContent = summaryParts.join(" · ");
      autoChip.classList.remove("hidden");
    } else {
      autoChip.classList.add("hidden");
    }
  }

  // Render typed custom variable fields
  fieldsContainer.innerHTML = "";
  let firstControl = null;

  session.parsed.customVars.forEach((v, idx) => {
    const group = document.createElement("div");
    group.className = "prompt-var-field-group";

    const fieldId = `prompt-var-input-${idx}`;
    const label = document.createElement("label");
    label.className = "prompt-var-field-label";
    label.setAttribute("for", fieldId);
    label.textContent = v.label;
    if (v.required) {
      const reqMark = document.createElement("span");
      reqMark.className = "prompt-var-required-mark";
      reqMark.textContent = "*";
      reqMark.setAttribute("aria-hidden", "true");
      label.appendChild(reqMark);
    }
    group.appendChild(label);

    let control;
    if (v.type === "select" && v.options.length > 0) {
      control = document.createElement("select");
      control.className = "prompt-var-control";
      v.options.forEach((optVal) => {
        const opt = document.createElement("option");
        opt.value = optVal;
        opt.textContent = optVal;
        if (v.defaultValue && optVal === v.defaultValue) {
          opt.selected = true;
        }
        control.appendChild(opt);
      });
    } else if (v.type === "textarea") {
      control = document.createElement("textarea");
      control.className = "prompt-var-control prompt-var-control-textarea";
      control.rows = 3;
      control.value = v.defaultValue || "";
      if (v.placeholder) control.placeholder = v.placeholder;
    } else if (v.type === "date") {
      control = document.createElement("input");
      control.type = "date";
      control.className = "prompt-var-control";
      control.value = v.defaultValue || session.sysValues.CURRENT_DATE || "";
    } else {
      control = document.createElement("input");
      control.type = "text";
      control.className = "prompt-var-control";
      control.value = v.defaultValue || "";
      if (v.placeholder) control.placeholder = v.placeholder;
    }

    control.id = fieldId;
    control.dataset.varName = v.name;
    control.dataset.varRequired = v.required ? "true" : "false";
    if (v.required) {
      control.required = true;
      control.setAttribute("aria-required", "true");
    }

    if (!firstControl) firstControl = control;
    group.appendChild(control);
    fieldsContainer.appendChild(group);
  });

  modal.classList.remove("hidden");
  if (firstControl && typeof firstControl.focus === "function") {
    firstControl.focus();
  }
}

export function closePromptVariablesModal(options = {}) {
  const modal = document.getElementById("prompt-variables-modal");
  const session = _promptVarsModalSession;
  _promptVarsModalSession = null;

  const cancelled = Boolean(options && options.cancelled);
  const openedFromChatInput = Boolean(
    session &&
      (session.fromSlash ||
        (chatInput && session.triggerEl === chatInput))
  );

  let closeResult = null;
  if (modal) {
    if (_modalA11yController && typeof _modalA11yController.closeModal === "function") {
      closeResult = _modalA11yController.closeModal(modal, {
        skipRestoreFocus: !cancelled || openedFromChatInput,
      });
    } else {
      modal.classList.add("hidden");
    }
  }

  if (cancelled && session && chatInput) {
    // Always preserve prior draft text untouched even when focus returns to a drawer trigger
    chatInput.value = session.priorDraft;
    resizeChatInput();
    setChatDraft(activeSessionId, chatInput.value);
    const previousFocus = closeResult && closeResult.previousFocus;
    if (openedFromChatInput || (!session.triggerEl && previousFocus === chatInput)) {
      chatInput.focus();
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
    } else if (
      session.triggerEl &&
      session.triggerEl.isConnected &&
      document.activeElement !== session.triggerEl &&
      typeof session.triggerEl.focus === "function"
    ) {
      try { session.triggerEl.focus(); } catch { /* ignore */ }
    }
  }
}

export function setPromptsDrawerOpen(isOpen, options = {}) {
  const drawer = document.getElementById("prompts-drawer");
  const btn = document.getElementById("btn-toggle-prompts-drawer");
  if (!drawer) return;
  const open = Boolean(isOpen);
  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("prompts-drawer");
  if (open) {
    if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
      RightDrawerCoordinator.beforeOpen("prompts");
    }
    if (managedByDisclosure) {
      DisclosureOverlayController.open("prompts-drawer", {
        trigger: options.trigger || btn,
        focus: options.focus !== false,
      });
    } else {
      drawer.classList.remove("collapsed");
      drawer.removeAttribute("inert");
      drawer.inert = false;
      drawer.setAttribute("aria-hidden", "false");
      if (btn) {
        btn.classList.add("active");
        btn.setAttribute("aria-expanded", "true");
      }
    }
    loadPromptTemplates();
  } else {
    const hadFocusInside = drawer.contains(document.activeElement);
    const shouldRestore = options.restoreFocus !== false && (Boolean(options.restoreFocus) || hadFocusInside);
    if (managedByDisclosure) {
      DisclosureOverlayController.close("prompts-drawer", {
        restoreFocus: shouldRestore,
      });
    } else {
      drawer.classList.add("collapsed");
      drawer.setAttribute("inert", "");
      drawer.inert = true;
      drawer.setAttribute("aria-hidden", "true");
      if (btn) {
        btn.classList.remove("active");
        btn.setAttribute("aria-expanded", "false");
      }
      if (shouldRestore && btn && typeof btn.focus === "function") {
        btn.focus();
      }
    }
  }
}

export async function loadPromptTemplates() {
  try {
    const pq = encodeURIComponent(activeProjectPath || "");
    const res = await fetch(`${API_BASE}/api/prompts?project_path=${pq}`);
    if (!res.ok) return;
    const data = await res.json();
    if (!data || !data.success) return;
    userPromptTemplates = Array.isArray(data.prompts) ? data.prompts : [];
    if (data.user_name) promptTemplateUserName = String(data.user_name);
    updatePromptsCountBadge();
    renderPromptsCategoryFilter();
    renderPromptsDrawerList();
    mergeUserPromptTemplatesIntoSlashCommands();
  } catch {
    // Non-fatal: bridge may still be starting up
  }
}

export function updatePromptsCountBadge() {
  const badge = document.getElementById("prompts-count-badge");
  if (badge) {
    badge.textContent = String((userPromptTemplates || []).length);
  }
  if (typeof syncChatToolsBadge === "function") {
    syncChatToolsBadge();
  }
}

export function renderPromptsCategoryFilter() {
  const selectEl = document.getElementById("prompts-category-filter");
  if (!selectEl) return;
  const prev = _promptDrawerState.category || "all";
  const cats = Array.from(
    new Set(
      (userPromptTemplates || [])
        .map((t) => String(t.category || "General").trim())
        .filter(Boolean)
    )
  ).sort((a, b) => a.localeCompare(b));

  selectEl.innerHTML = "";
  const allOpt = document.createElement("option");
  allOpt.value = "all";
  allOpt.textContent = "All Categories";
  selectEl.appendChild(allOpt);

  cats.forEach((cat) => {
    const opt = document.createElement("option");
    opt.value = cat;
    opt.textContent = cat;
    selectEl.appendChild(opt);
  });

  if (prev !== "all" && cats.includes(prev)) {
    selectEl.value = prev;
  } else {
    _promptDrawerState.category = "all";
    selectEl.value = "all";
  }
}

export function renderPromptsDrawerList() {
  const listEl = document.getElementById("prompts-drawer-list");
  if (!listEl) return;

  const q = String(_promptDrawerState.search || "").trim().toLowerCase();
  const scopeFilter = _promptDrawerState.scope || "all";
  const catFilter = _promptDrawerState.category || "all";

  const filtered = (userPromptTemplates || []).filter((tpl) => {
    if (scopeFilter !== "all" && tpl.scope !== scopeFilter) return false;
    if (catFilter !== "all" && (tpl.category || "General") !== catFilter) return false;
    if (!q) return true;
    const hay = `${tpl.command || ""} ${tpl.title || ""} ${tpl.description || ""} ${tpl.category || ""} ${tpl.content || ""}`.toLowerCase();
    return hay.includes(q);
  });

  listEl.innerHTML = "";
  if (filtered.length === 0) {
    const empty = document.createElement("div");
    empty.className = "prompts-drawer-empty";
    empty.textContent = (userPromptTemplates || []).length === 0
      ? "No saved prompt templates yet. Click + New Prompt or Import JSON to build your library."
      : "No prompt templates match your current search or filter.";
    listEl.appendChild(empty);
    return;
  }

  filtered.forEach((tpl) => {
    const card = document.createElement("div");
    card.className = "prompt-card";
    card.dataset.promptId = tpl.id || "";
    card.dataset.promptCommand = tpl.command || "";

    const top = document.createElement("div");
    top.className = "prompt-card-top";

    const cmdGroup = document.createElement("div");
    cmdGroup.className = "prompt-card-cmd-group";

    const cmdPill = document.createElement("span");
    cmdPill.className = "prompt-card-cmd";
    cmdPill.textContent = tpl.command || "/prompt";
    cmdGroup.appendChild(cmdPill);

    if (tpl.scope === "workspace") {
      const wsBadge = document.createElement("span");
      wsBadge.className = "prompt-card-scope-badge";
      wsBadge.textContent = "Workspace";
      cmdGroup.appendChild(wsBadge);
    }

    const actions = document.createElement("div");
    actions.className = "prompt-card-actions";

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "prompt-card-action-btn";
    editBtn.title = `Edit ${tpl.command}`;
    editBtn.setAttribute("aria-label", `Edit ${tpl.command}`);
    editBtn.innerHTML = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>`;
    editBtn.addEventListener("click", () => openPromptEditor(tpl));

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "prompt-card-action-btn";
    delBtn.title = `Delete ${tpl.command}`;
    delBtn.setAttribute("aria-label", `Delete ${tpl.command}`);
    delBtn.innerHTML = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`;
    delBtn.addEventListener("click", () => deletePromptTemplate(tpl));

    const runBtn = document.createElement("button");
    runBtn.type = "button";
    runBtn.className = "prompt-card-action-btn run-prompt-btn";
    runBtn.title = `Run ${tpl.command}`;
    runBtn.setAttribute("aria-label", `Run ${tpl.command}`);
    runBtn.innerHTML = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>`;
    runBtn.addEventListener("click", () => invokePromptTemplate(tpl, { fromSlash: false, triggerEl: runBtn }));

    actions.appendChild(editBtn);
    actions.appendChild(delBtn);
    actions.appendChild(runBtn);

    top.appendChild(cmdGroup);
    top.appendChild(actions);
    card.appendChild(top);

    const desc = document.createElement("p");
    desc.className = "prompt-card-desc";
    desc.textContent = tpl.description || tpl.title || "";
    if (desc.textContent) card.appendChild(desc);

    const parsed = parsePromptTemplateVariables(tpl.content || "");
    if (parsed.displayChips.length > 0) {
      const varsWrap = document.createElement("div");
      varsWrap.className = "prompt-card-vars";
      parsed.displayChips.slice(0, 6).forEach((chipText) => {
        const chip = document.createElement("span");
        chip.className = "prompt-var-chip";
        chip.textContent = chipText;
        varsWrap.appendChild(chip);
      });
      card.appendChild(varsWrap);
    }

    listEl.appendChild(card);
  });
}

export function updatePromptCommandFeedback() {
  const cmdInput = document.getElementById("prompt-form-command");
  const previewEl = document.getElementById("prompt-command-preview");
  const warnEl = document.getElementById("prompt-command-collision-warning");
  if (!cmdInput) return;
  const slug = normalizePromptSlug(cmdInput.value);
  if (previewEl) {
    previewEl.textContent = slug
      ? `Normalized trigger: ${slug}`
      : "Enter a slash trigger (lowercase letters, digits, '-' or '_')";
  }
  if (warnEl) {
    if (slug && isBuiltInSlashCommand(slug)) {
      warnEl.textContent = `Warning: "${slug}" collides with a built-in HUGUR command. Built-in commands take precedence in slash autocomplete—choose a unique trigger.`;
      warnEl.classList.remove("hidden");
    } else {
      warnEl.textContent = "";
      warnEl.classList.add("hidden");
    }
  }
}

export function openPromptEditor(template = null) {
  const panel = document.getElementById("prompt-editor-panel");
  const importPanel = document.getElementById("prompt-import-preview-panel");
  const heading = document.getElementById("prompt-editor-heading");
  const idInput = document.getElementById("prompt-form-id");
  const cmdInput = document.getElementById("prompt-form-command");
  const titleInput = document.getElementById("prompt-form-title");
  const catInput = document.getElementById("prompt-form-category");
  const scopeSelect = document.getElementById("prompt-form-scope");
  const descInput = document.getElementById("prompt-form-description");
  const contentInput = document.getElementById("prompt-form-content");
  const errEl = document.getElementById("prompt-form-error");
  const delBtn = document.getElementById("btn-delete-prompt-editing");
  if (!panel) return;

  if (importPanel) importPanel.classList.add("hidden");
  _promptDrawerState.pendingImportItems = null;

  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }

  const wsOpt = scopeSelect ? scopeSelect.querySelector('option[value="workspace"]') : null;
  if (wsOpt) {
    wsOpt.disabled = !activeProjectPath;
    wsOpt.textContent = activeProjectPath
      ? `Workspace (${activeProjectName || "Active Project"})`
      : "Workspace (Attach a project first)";
  }

  if (template) {
    _promptDrawerState.editingId = template.id || "";
    if (heading) heading.textContent = `Edit ${template.command}`;
    if (idInput) idInput.value = template.id || "";
    if (cmdInput) cmdInput.value = template.command || "";
    if (titleInput) titleInput.value = template.title || "";
    if (catInput) catInput.value = template.category || "General";
    if (scopeSelect) scopeSelect.value = template.scope === "workspace" && activeProjectPath ? "workspace" : "global";
    if (descInput) descInput.value = template.description || "";
    if (contentInput) contentInput.value = template.content || "";
    if (delBtn) delBtn.classList.remove("hidden");
  } else {
    _promptDrawerState.editingId = "";
    if (heading) heading.textContent = "New Prompt Template";
    if (idInput) idInput.value = "";
    if (cmdInput) cmdInput.value = "";
    if (titleInput) titleInput.value = "";
    if (catInput) catInput.value = "Engineering";
    if (scopeSelect) scopeSelect.value = "global";
    if (descInput) descInput.value = "";
    if (contentInput) contentInput.value = "";
    if (delBtn) delBtn.classList.add("hidden");
  }

  panel.classList.remove("hidden");
  updatePromptCommandFeedback();
  if (cmdInput) cmdInput.focus();
}

export function closePromptEditor() {
  const panel = document.getElementById("prompt-editor-panel");
  if (panel) panel.classList.add("hidden");
  _promptDrawerState.editingId = "";
}

export async function deletePromptTemplate(template) {
  if (!template) return;
  if (typeof showPaiConfirm === "function") {
    const commandLabel = String(template.command || template.title || template.id || "this template").trim() || "this template";
    const scopeLabel = template.scope === "workspace" ? "workspace" : "global";
    const ok = await showPaiConfirm({
      title: `Delete Prompt Template "${commandLabel}"`,
      badge: "Prompt Template",
      badgeTone: "neutral",
      message: `Delete the ${scopeLabel} prompt template "${commandLabel}"?`,
      safety: "This permanently removes the slash command from your library.",
      confirmText: "Delete Template",
      cancelText: "Cancel",
      danger: true,
    });
    if (!ok) return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/prompts/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: template.id || "",
        command: template.command || "",
        scope: template.scope || "global",
        project_path: template.scope === "workspace" ? activeProjectPath || "" : "",
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to delete prompt template.", "error", "Prompts");
      return;
    }
    if (_promptDrawerState.editingId && _promptDrawerState.editingId === template.id) {
      closePromptEditor();
    }
    showToast(`Deleted ${template.command}`, "info", "Prompts");
    await loadPromptTemplates();
  } catch {
    showToast("Failed to delete prompt template.", "error", "Prompts");
  }
}

export function exportPromptTemplatesJson() {
  const exportPayload = (userPromptTemplates || []).map((tpl) => ({
    command: tpl.command,
    title: tpl.title || tpl.command,
    description: tpl.description || "",
    content: tpl.content || "",
    category: tpl.category || "General",
    scope: tpl.scope || "global",
    tags: Array.isArray(tpl.tags) ? tpl.tags : [],
  }));
  const blob = new Blob([JSON.stringify(exportPayload, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `hugur-prompts-${new Date().toISOString().slice(0, 10)}.json`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  showToast(`Exported ${exportPayload.length} prompt templates.`, "success", "Prompts");
}

export function showPromptImportPreview(rawItems) {
  const panel = document.getElementById("prompt-import-preview-panel");
  const summaryEl = document.getElementById("prompt-import-summary");
  const listEl = document.getElementById("prompt-import-list");
  if (!panel || !listEl) return;
  closePromptEditor();

  const existingCmds = new Set(
    (userPromptTemplates || [])
      .filter((t) => t.scope === "global")
      .map((t) => String(t.command || "").toLowerCase())
  );

  const normalizedPreview = [];
  rawItems.forEach((entry) => {
    if (!entry || typeof entry !== "object") return;
    const cmd = normalizePromptSlug(entry.command || entry.trigger || "");
    const content = String(entry.content || entry.prompt || "").trim();
    if (!cmd || !content) return;
    normalizedPreview.push({
      command: cmd,
      title: String(entry.title || entry.name || cmd).trim(),
      description: String(entry.description || "").trim(),
      content,
      category: String(entry.category || "Imported").trim(),
      tags: Array.isArray(entry.tags) ? entry.tags : [],
      duplicate: existingCmds.has(cmd.toLowerCase()),
    });
  });

  if (normalizedPreview.length === 0) {
    showToast("No valid prompt templates found in the selected JSON file.", "warning", "Import Prompts");
    return;
  }

  _promptDrawerState.pendingImportItems = normalizedPreview;
  const newCount = normalizedPreview.filter((i) => !i.duplicate).length;
  const dupCount = normalizedPreview.length - newCount;
  if (summaryEl) {
    summaryEl.textContent = `${newCount} new · ${dupCount} existing`;
  }

  listEl.innerHTML = "";
  normalizedPreview.forEach((item) => {
    const row = document.createElement("div");
    row.className = "prompt-import-item";
    const cmdSpan = document.createElement("span");
    cmdSpan.className = "font-mono-target";
    cmdSpan.textContent = item.command;
    const statusSpan = document.createElement("span");
    statusSpan.className = "prompt-import-item-status";
    statusSpan.textContent = item.duplicate ? "Skip (exists)" : "Import";
    row.appendChild(cmdSpan);
    row.appendChild(statusSpan);
    listEl.appendChild(row);
  });

  panel.classList.remove("hidden");
}

export function setupPromptsDrawer() {
  if (_promptDrawerState.wired) return;
  _promptDrawerState.wired = true;

  const btnToggle = document.getElementById("btn-toggle-prompts-drawer");
  const btnClose = document.getElementById("btn-close-prompts-drawer");
  const btnNew = document.getElementById("btn-new-prompt");
  const btnImport = document.getElementById("btn-import-prompts");
  const btnExport = document.getElementById("btn-export-prompts");
  const fileInput = document.getElementById("prompts-import-file-input");
  const searchInput = document.getElementById("prompts-search-input");
  const catSelect = document.getElementById("prompts-category-filter");
  const editorForm = document.getElementById("prompt-editor-panel");
  const cmdInput = document.getElementById("prompt-form-command");
  const contentInput = document.getElementById("prompt-form-content");
  const btnCloseEditor = document.getElementById("btn-close-prompt-editor");
  const btnCancelEditor = document.getElementById("btn-cancel-prompt-editor");
  const btnDeleteEditing = document.getElementById("btn-delete-prompt-editing");
  const btnCancelImport = document.getElementById("btn-cancel-prompt-import");
  const btnConfirmImport = document.getElementById("btn-confirm-prompt-import");

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("prompts-drawer", {
      panel: "#prompts-drawer",
      triggers: ["#btn-toggle-prompts-drawer"],
      hiddenClass: "collapsed",
      activeClassOnTrigger: "active",
      initialFocus: "#prompts-search-input",
      restoreFocusFallback: "#btn-chat-tools",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: () => {
        if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.afterClose === "function") {
          RightDrawerCoordinator.afterClose("prompts");
        }
      },
    });
  }

  if (btnToggle) {
    btnToggle.addEventListener("click", () => {
      if (typeof closeChatToolsMenu === "function") {
        closeChatToolsMenu({ restoreFocus: false });
      }
      const drawer = document.getElementById("prompts-drawer");
      const isClosed = !drawer || drawer.classList.contains("collapsed");
      setPromptsDrawerOpen(isClosed, { trigger: btnToggle });
    });
  }
  if (btnClose) {
    btnClose.addEventListener("click", () => setPromptsDrawerOpen(false, { restoreFocus: true }));
  }
  if (btnNew) {
    btnNew.addEventListener("click", () => openPromptEditor(null));
  }
  if (btnCloseEditor) btnCloseEditor.addEventListener("click", closePromptEditor);
  if (btnCancelEditor) btnCancelEditor.addEventListener("click", closePromptEditor);

  if (btnDeleteEditing) {
    btnDeleteEditing.addEventListener("click", () => {
      const tpl = (userPromptTemplates || []).find((t) => t.id === _promptDrawerState.editingId);
      if (tpl) deletePromptTemplate(tpl);
    });
  }

  if (cmdInput) {
    cmdInput.addEventListener("input", updatePromptCommandFeedback);
  }

  // Variable helper chips insert placeholder at cursor position in #prompt-form-content
  document.querySelectorAll("#prompt-helper-chips .prompt-helper-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (!contentInput) return;
      const snippet = chip.getAttribute("data-insert-var") || "";
      const start = contentInput.selectionStart ?? contentInput.value.length;
      const end = contentInput.selectionEnd ?? contentInput.value.length;
      contentInput.value =
        contentInput.value.slice(0, start) + snippet + contentInput.value.slice(end);
      const nextPos = start + snippet.length;
      contentInput.focus();
      contentInput.setSelectionRange(nextPos, nextPos);
    });
  });

  if (editorForm) {
    editorForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("prompt-form-error");
      const setErr = (msg) => {
        if (!errEl) return;
        errEl.textContent = msg || "";
        errEl.classList.toggle("hidden", !msg);
      };
      setErr("");

      const rawCmd = (document.getElementById("prompt-form-command")?.value || "").trim();
      const slug = normalizePromptSlug(rawCmd);
      const content = document.getElementById("prompt-form-content")?.value || "";
      const scope = document.getElementById("prompt-form-scope")?.value || "global";

      if (!slug) {
        setErr("Please enter a valid slash command trigger (e.g. /review).");
        return;
      }
      if (!content.trim()) {
        setErr("Prompt template content cannot be empty.");
        return;
      }
      if (scope === "workspace" && !activeProjectPath) {
        setErr("Attach an active project workspace before saving a workspace-scoped prompt.");
        return;
      }

      const payload = {
        id: document.getElementById("prompt-form-id")?.value || "",
        command: slug,
        title: (document.getElementById("prompt-form-title")?.value || "").trim(),
        description: (document.getElementById("prompt-form-description")?.value || "").trim(),
        category: (document.getElementById("prompt-form-category")?.value || "General").trim() || "General",
        scope,
        content,
        project_path: scope === "workspace" ? activeProjectPath || "" : "",
      };

      try {
        const res = await fetch(`${API_BASE}/api/prompts`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
          setErr(data.error || "Failed to save prompt template.");
          return;
        }
        closePromptEditor();
        showToast(`Saved prompt ${data.prompt.command}`, "success", "Prompts");
        await loadPromptTemplates();
      } catch {
        setErr("Unable to reach bridge server to save prompt.");
      }
    });
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      _promptDrawerState.search = searchInput.value || "";
      renderPromptsDrawerList();
    });
  }

  document.querySelectorAll("#prompts-scope-pills .prompt-scope-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      const nextScope = pill.getAttribute("data-prompt-scope") || "all";
      _promptDrawerState.scope = nextScope;
      document.querySelectorAll("#prompts-scope-pills .prompt-scope-pill").forEach((p) => {
        const isActive = p === pill;
        p.classList.toggle("active", isActive);
        p.setAttribute("aria-pressed", isActive ? "true" : "false");
      });
      renderPromptsDrawerList();
    });
  });

  if (catSelect) {
    catSelect.addEventListener("change", () => {
      _promptDrawerState.category = catSelect.value || "all";
      renderPromptsDrawerList();
    });
  }

  if (btnExport) {
    btnExport.addEventListener("click", exportPromptTemplatesJson);
  }

  if (btnImport && fileInput) {
    btnImport.addEventListener("click", () => {
      fileInput.value = "";
      fileInput.click();
    });
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      try {
        const text = await file.text();
        const parsed = JSON.parse(text);
        const list = Array.isArray(parsed)
          ? parsed
          : Array.isArray(parsed?.prompts)
            ? parsed.prompts
            : Array.isArray(parsed?.templates)
              ? parsed.templates
              : Array.isArray(parsed?.data)
                ? parsed.data
                : null;
        if (!list) {
          showToast("Unsupported JSON format. Expected an array of prompt templates.", "error", "Import Prompts");
          return;
        }
        showPromptImportPreview(list);
      } catch {
        showToast("Invalid JSON file.", "error", "Import Prompts");
      }
    });
  }

  if (btnCancelImport) {
    btnCancelImport.addEventListener("click", () => {
      _promptDrawerState.pendingImportItems = null;
      const panel = document.getElementById("prompt-import-preview-panel");
      if (panel) panel.classList.add("hidden");
    });
  }

  if (btnConfirmImport) {
    btnConfirmImport.addEventListener("click", async () => {
      const items = _promptDrawerState.pendingImportItems;
      if (!Array.isArray(items) || items.length === 0) return;
      try {
        const res = await fetch(`${API_BASE}/api/prompts/import`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            prompts: items,
            scope: "global",
            mode: "skip",
          }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
          showToast(data.error || "Import failed.", "error", "Import Prompts");
          return;
        }
        _promptDrawerState.pendingImportItems = null;
        const panel = document.getElementById("prompt-import-preview-panel");
        if (panel) panel.classList.add("hidden");
        const importedCount = Number(data.imported || 0);
        showToast(
          `Imported ${importedCount} ${importedCount === 1 ? "prompt template" : "prompt templates"}${data.skipped ? ` (${data.skipped} existing skipped)` : ""}.`,
          "success",
          "Import Prompts"
        );
        await loadPromptTemplates();
      } catch {
        showToast("Failed to import prompt templates.", "error", "Import Prompts");
      }
    });
  }

  // Fill Prompt Variables Modal wiring
  const varsModal = document.getElementById("prompt-variables-modal");
  const varsForm = document.getElementById("prompt-vars-form");
  const btnCloseVars = document.getElementById("btn-close-prompt-vars-modal");
  const btnCancelVars = document.getElementById("btn-cancel-prompt-vars");

  if (btnCloseVars) {
    btnCloseVars.addEventListener("click", () => closePromptVariablesModal({ cancelled: true }));
  }
  if (btnCancelVars) {
    btnCancelVars.addEventListener("click", () => closePromptVariablesModal({ cancelled: true }));
  }
  if (varsModal) {
    varsModal.addEventListener("click", (e) => {
      if (e.target === varsModal) {
        closePromptVariablesModal({ cancelled: true });
      }
    });
  }

  if (varsForm) {
    const clearPromptVarFieldError = (ctrl) => {
      if (!ctrl || typeof ctrl.removeAttribute !== "function") return;
      ctrl.removeAttribute("aria-invalid");
      if (ctrl.getAttribute("aria-describedby") === "prompt-vars-error") {
        ctrl.removeAttribute("aria-describedby");
      }
    };

    const handlePromptVarEdit = (e) => {
      const target = e.target;
      if (!target || typeof target.matches !== "function" || !target.matches("[data-var-name]")) {
        return;
      }
      clearPromptVarFieldError(target);
      const errEl = document.getElementById("prompt-vars-error");
      if (errEl && !varsForm.querySelector('[data-var-name][aria-invalid="true"]')) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }
    };

    varsForm.addEventListener("input", handlePromptVarEdit);
    varsForm.addEventListener("change", handlePromptVarEdit);

    varsForm.addEventListener("submit", (e) => {
      e.preventDefault();
      if (!_promptVarsModalSession) return;
      const errEl = document.getElementById("prompt-vars-error");
      const controls = Array.from(varsForm.querySelectorAll("[data-var-name]"));
      const customValues = {};
      const missing = [];

      controls.forEach((ctrl) => {
        const name = ctrl.dataset.varName;
        const req = ctrl.dataset.varRequired === "true";
        const val = String(ctrl.value || "");
        if (req && !val.trim()) {
          missing.push(name);
          ctrl.setAttribute("aria-invalid", "true");
          ctrl.setAttribute("aria-describedby", "prompt-vars-error");
        } else {
          clearPromptVarFieldError(ctrl);
        }
        customValues[name] = val;
      });

      if (missing.length > 0) {
        if (errEl) {
          errEl.textContent = `Please fill required field(s): ${missing.join(", ")}`;
          errEl.classList.remove("hidden");
        }
        const firstMissing = controls.find(
          (c) => c.dataset.varRequired === "true" && !String(c.value || "").trim()
        );
        if (firstMissing && typeof firstMissing.focus === "function") {
          firstMissing.focus();
        }
        return;
      }

      if (errEl) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }

      const session = _promptVarsModalSession;
      const expanded = substitutePromptTemplate(
        session.template.content,
        session.sysValues,
        customValues
      );
      closePromptVariablesModal({ cancelled: false });
      insertExpandedPromptIntoComposer(expanded, { fromSlash: session.fromSlash });
    });
  }

  // Initial load so saved prompts appear in slash autocomplete immediately
  loadPromptTemplates();
}

// Cross-module state setters
export function __set_compareMode(next) {
  compareMode = next;
  return compareMode;
}
