// HUGUR Studio ES Module: models/model_selector.js
import { populateTitleGenerationModelSelectors } from "../chat/bulk_select.js";
import {
  compareMode,
  setupCompareModeToggle,
  syncCompareModeUi,
  toggleCompareModelSelection,
} from "../chat/compare.js";
import { populateFollowUpModelSelector } from "../chat/followups.js";
import { updateVirtualModelsBarActive } from "../chat/header_popovers.js";
import {
  COMPARE_MAX_MODELS,
  headerModelSelect,
  installedModelsList,
  toggleInternet,
} from "../client/bridge.js";
import {
  isCloudModelName,
  isInternetOnline,
  openOnlineConsentModal,
  showToast,
  switchTab,
  updateChatPlaceholderForActiveModel,
} from "../client/lifecycle.js";
import { applyRuntimeLifecyclePatch } from "../diagnostics/telemetry_bar.js";
import {
  formatHwProfileLabel,
  formatLiveMemorySummary,
  hwFitCache,
  lookupModelFit,
  refreshHardwareFitCache,
} from "./hardware_fit.js";
import {
  _activeHwProfile,
  _latestFitMatrixByModel,
  formatFitModeInfo,
  formatPopoverCtxTokens,
  isLocalModelName,
  openMemoryOptimizerModal,
  refreshMemoryOptimizerPill,
  refreshModelFitMatrix,
  triggerActiveMemoryPolling,
  updateModelTriggerStatusBadge,
  updateUnifiedHeaderTrigger,
} from "./header_memory.js";
import {
  availableModels,
  isSameModelTag,
  loadInstalledModels,
  renderInstalledModels,
} from "./model_crud.js";
import { DisclosureOverlayController, _sanitizeHubErrorMessage } from "./model_hub.js";
import {
  assistantPresets,
  clearActivePreset,
  getActivePresetObject,
  getResolvedModelForPreset,
  openPresetEditorDrawer,
  selectAssistantPreset,
  updateActivePresetBadge,
  validateActivePresetResources,
} from "../presets/presets_controller.js";
import { updateZeroKeySetupBanner } from "../projects/workspace_providers.js";
import {
  API_BASE,
  cloudProviders as storeCloudProviders,
  configuredCloudModels as storeConfiguredCloudModels,
  setModelsHydratedOnce,
  escapeHtml,
} from "../state/store.js";

export let _activeTriggerLabel = "Auto (Balanced Routing)";
export let _pendingPreloadModel = null;
export let activeModel = "llama3.2:3b";
export let compareModels = (() => {
  try {
    const raw = localStorage.getItem("hugur_compare_models");
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((m) => typeof m === "string" && m.trim()).slice(0, 4) : [];
  } catch {
    return [];
  }
})();

export function getNavigableCustomModelItems() {
  const modelsCol = document.getElementById("cmd-models-col") || document.getElementById("custom-model-menu");
  if (!modelsCol) return [];
  const items = [];
  modelsCol.querySelectorAll('.cmd-option, .cmd-provider-row, [role="menuitem"]').forEach((el) => {
    const sub = el.closest(".cmd-submenu");
    if (sub) {
      const provItem = sub.closest(".cmd-provider-item");
      if (!provItem || !provItem.classList.contains("is-open")) return;
    }
    items.push(el);
  });
  return items;
}

export function focusCustomModelItem(targetEl) {
  if (!targetEl || typeof targetEl.focus !== "function") return;
  const modelsCol = document.getElementById("cmd-models-col") || document.getElementById("custom-model-menu");
  if (modelsCol) {
    modelsCol.querySelectorAll('.cmd-option.is-kb-focused, .cmd-provider-row.is-kb-focused, [role="menuitem"].is-kb-focused').forEach((el) => {
      el.classList.remove("is-kb-focused");
    });
  }
  targetEl.classList.add("is-kb-focused");
  targetEl.focus();
}

export function focusInitialCustomModelItem(preferLast = false) {
  const items = getNavigableCustomModelItems();
  if (items.length === 0) return;
  if (preferLast) {
    focusCustomModelItem(items[items.length - 1]);
    return;
  }
  const activeOpt = items.find((el) => el.classList.contains("cmd-option") && el.classList.contains("is-active"));
  focusCustomModelItem(activeOpt || items[0]);
}

let customModelMenuController = null;

export function setProviderSubmenuExpanded(provItem, expanded) {
  if (!provItem) return;
  const row = provItem.querySelector(".cmd-provider-row");
  if (row) {
    row.setAttribute("aria-expanded", expanded ? "true" : "false");
  }
}

export function activateCustomModelOption(optEl) {
  if (!optEl) return;
  if (optEl.classList.contains("is-offline-disabled") || optEl.getAttribute("aria-disabled") === "true") {
    showToast("Cloud model is disabled in complete Offline Air-Gap mode. Enable Internet to use this model.", "warning", "Offline Mode");
    return;
  }
  if (String(optEl.tagName || "").toUpperCase() === "BUTTON" && optEl.getAttribute("role") === "menuitem") {
    if (!optEl.disabled && typeof optEl.click === "function") {
      optEl.click();
    }
    return;
  }
  const presetId = optEl.getAttribute("data-preset-id");
  if (presetId && typeof selectAssistantPreset === "function") {
    selectAssistantPreset(presetId, { restoreFocus: true });
    return;
  }
  const val = optEl.getAttribute("data-value");
  if (!val) return;
  if (typeof compareMode !== "undefined" && compareMode) {
    const virtualSet = new Set(["auto", "auto:fast", "auto:smart", "fusion"]);
    if (virtualSet.has(val.toLowerCase())) {
      showToast("Select 2 to 4 concrete local or cloud models for side-by-side comparison.", "info", "Compare Mode");
      return;
    }
    if (typeof toggleCompareModelSelection === "function") {
      toggleCompareModelSelection(val);
    }
    return;
  }
  selectCustomModel(val, { restoreFocus: true });
}

export function setupCustomModelDropdown() {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!trigger || !menu) return;
  if (trigger._boundCustomModelDropdown) return;
  trigger._boundCustomModelDropdown = true;

  const modelsCol = document.getElementById("cmd-models-col") || menu;
  const isMenuClosed = () =>
    menu.classList.contains("hidden") ||
    menu.hasAttribute("hidden") ||
    (typeof getComputedStyle === "function" && getComputedStyle(menu).display === "none");

  if (window.HugurKeyboardMenu && typeof window.HugurKeyboardMenu.createCompositeMenuController === "function") {
    customModelMenuController = window.HugurKeyboardMenu.createCompositeMenuController({
      trigger,
      menu: modelsCol,
      itemSelector: '.cmd-option, .cmd-provider-row, [role="menuitem"]',
      submenuTriggerSelector: '.cmd-provider-row[aria-haspopup="menu"]',
      submenuContainerSelector: '.cmd-provider-item',
      submenuSelector: '.cmd-submenu[role="menu"]',
      isOpen: () => !isMenuClosed(),
      closeOnTab: modelsCol === menu,
      onOpenMenu: ({ focusMode } = {}) => {
        openCustomModelMenu({ focusMode: focusMode || "initial" });
      },
      onCloseMenu: ({ restoreFocus = false } = {}) => {
        closeCustomModelMenu({ restoreFocus });
      },
      onOpenSubmenu: (pRow) => {
        const provItem = pRow?.closest(".cmd-provider-item");
        if (!provItem) return;
        modelsCol.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((other) => {
          if (other !== provItem) {
            other.classList.remove("is-open", "is-hovered");
            setProviderSubmenuExpanded(other, false);
          }
        });
        provItem.classList.add("is-open");
        setProviderSubmenuExpanded(provItem, true);
        positionProviderSubmenu(provItem);
      },
      onCloseSubmenu: (pRow) => {
        const provItem = pRow?.closest(".cmd-provider-item");
        if (!provItem) return;
        provItem.classList.remove("is-open", "is-hovered");
        setProviderSubmenuExpanded(provItem, false);
      },
      onActivateItem: (optEl) => {
        activateCustomModelOption(optEl);
      },
    });
  }

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (isMenuClosed()) {
      openCustomModelMenu({ focusMode: "initial" });
    } else {
      closeCustomModelMenu({ restoreFocus: true });
    }
  });

  if (typeof setupCompareModeToggle === "function") {
    setupCompareModeToggle();
  }

  if (!customModelMenuController) {
    trigger.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        if (isMenuClosed()) {
          openCustomModelMenu();
        }
        focusInitialCustomModelItem(e.key === "ArrowUp");
      } else if (e.key === "Enter" || e.key === " ") {
        if (isMenuClosed()) {
          e.preventDefault();
          e.stopPropagation();
          openCustomModelMenu();
          focusInitialCustomModelItem(false);
        }
      } else if (e.key === "Escape" && !isMenuClosed()) {
        e.preventDefault();
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
      }
    });

    menu.addEventListener("keydown", (e) => {
      if (isMenuClosed()) return;
      const tag = e.target && e.target.tagName ? String(e.target.tagName).toUpperCase() : "";
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
        return;
      }
      // Let native select/button in the memory column handle its own keys
      if (tag === "SELECT" || tag === "INPUT" || (tag === "BUTTON" && e.target.getAttribute("role") !== "menuitem")) {
        return;
      }
      const items = getNavigableCustomModelItems();
      if (items.length === 0) return;
      const currentIdx = items.indexOf(document.activeElement);

      if (e.key === "ArrowDown") {
        e.preventDefault();
        const nextIdx = currentIdx < 0 ? 0 : (currentIdx + 1) % items.length;
        focusCustomModelItem(items[nextIdx]);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        const prevIdx = currentIdx <= 0 ? items.length - 1 : currentIdx - 1;
        focusCustomModelItem(items[prevIdx]);
      } else if (e.key === "Home") {
        e.preventDefault();
        focusCustomModelItem(items[0]);
      } else if (e.key === "End") {
        e.preventDefault();
        focusCustomModelItem(items[items.length - 1]);
      } else if (e.key === "Enter" || e.key === " ") {
        const focused = document.activeElement;
        if (focused && focused.classList && focused.classList.contains("cmd-option")) {
          e.preventDefault();
          e.stopPropagation();
          activateCustomModelOption(focused);
        } else if (focused && focused.classList && focused.classList.contains("cmd-provider-row")) {
          e.preventDefault();
          e.stopPropagation();
          focused.click();
          const provItem = focused.closest(".cmd-provider-item");
          if (provItem && provItem.classList.contains("is-open")) {
            const firstSubOpt = provItem.querySelector(".cmd-submenu .cmd-option");
            if (firstSubOpt) focusCustomModelItem(firstSubOpt);
          }
        } else if (focused && String(focused.tagName || "").toUpperCase() === "BUTTON" && focused.getAttribute("role") === "menuitem") {
          e.preventDefault();
          e.stopPropagation();
          activateCustomModelOption(focused);
        }
      }
    });
  }

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("custom-model-menu", {
      panel: "#custom-model-menu",
      triggers: ["#custom-model-trigger"],
      hiddenClass: "hidden",
      useHiddenAttr: true,
      activeClassOnTrigger: "is-open",
      closeOnOutsideClick: true,
      closeOnEscape: true,
      onClose: (menuEl) => {
        if (!menuEl) return;
        menuEl.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((item) => {
          item.classList.remove("is-open");
          item.classList.remove("is-hovered");
          setProviderSubmenuExpanded(item, false);
        });
      },
    });
  }

  menu.addEventListener("focusout", (e) => {
    if (isMenuClosed()) return;
    const nextFocus = e.relatedTarget;
    if (nextFocus && (menu.contains(nextFocus) || trigger.contains(nextFocus))) {
      return;
    }
    if (nextFocus) {
      closeCustomModelMenu({ restoreFocus: false });
    }
  });
}

export function positionProviderSubmenu(provItem) {
  const sub = provItem?.querySelector(".cmd-submenu");
  if (!sub) return;
  const rect = provItem.getBoundingClientRect();
  const subW = Math.min(300, Math.max(220, window.innerWidth - 260));
  const leftPos = Math.max(12, Math.min(rect.right - 2, window.innerWidth - subW - 12));
  const maxSubH = Math.max(160, Math.min(340, window.innerHeight - 24));
  sub.style.width = `${subW}px`;
  sub.style.left = `${leftPos}px`;
  sub.style.maxHeight = `${maxSubH}px`;
  const estH = Math.min(maxSubH, Math.max(120, sub.scrollHeight || 220));
  const topPos = Math.max(8, Math.min(rect.top - 4, window.innerHeight - estH - 12));
  sub.style.top = `${topPos}px`;
}

export function positionUnifiedPopover() {
  const dropdown = document.getElementById("custom-model-dropdown");
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!dropdown || !trigger || !menu) return;

  const sidebar = document.querySelector(".sidebar, .app-sidebar");
  const sidebarRight = sidebar ? Math.ceil(sidebar.getBoundingClientRect().right) : 0;
  const minLeft = sidebarRight > 0 ? sidebarRight + 8 : 12;
  const maxAllowedW = Math.max(300, window.innerWidth - minLeft - 12);
  const popW = Math.min(620, maxAllowedW);

  const dropRect = dropdown.getBoundingClientRect();
  const desiredViewportLeft = Math.max(minLeft, Math.min(dropRect.left, window.innerWidth - popW - 12));
  const relLeft = Math.round(desiredViewportLeft - dropRect.left);

  const trigRect = trigger.getBoundingClientRect();
  const availH = Math.max(260, Math.floor(window.innerHeight - trigRect.bottom - 18));

  menu.style.width = `${popW}px`;
  menu.style.left = `${relLeft}px`;
  menu.style.maxHeight = `${availH}px`;
}

export function openCustomModelMenu(options = {}) {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  positionUnifiedPopover();
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("custom-model-menu")) {
    DisclosureOverlayController.open("custom-model-menu", {
      trigger,
      focus: !customModelMenuController && options.focusMode !== "none",
    });
  } else {
    menu.classList.remove("hidden");
    menu.removeAttribute("hidden");
    menu.setAttribute("aria-hidden", "false");
    try { menu.inert = false; } catch { /* ignore */ }
    menu.removeAttribute("inert");
    trigger.classList.add("is-open");
    trigger.setAttribute("aria-expanded", "true");
  }
  if (customModelMenuController) {
    customModelMenuController.syncRovingTabindex();
    const focusMode = options.focusMode || "initial";
    if (focusMode === "first") {
      customModelMenuController.focusFirstItem();
    } else if (focusMode === "last") {
      customModelMenuController.focusLastItem();
    } else if (focusMode !== "none") {
      customModelMenuController.focusInitialItem();
    }
  }

  // Non-blocking background refresh if cached fit data is missing or stale
  if (typeof hwFitCache !== "undefined" && typeof refreshHardwareFitCache === "function") {
    if (!hwFitCache.lastFetchedAt || (Date.now() - hwFitCache.lastFetchedAt) > 15000) {
      refreshHardwareFitCache({ force: false });
    }
  }
  // Refresh live memory status (with top external apps) and model fit matrix on open
  refreshMemoryOptimizerPill(true);
  refreshModelFitMatrix();
}

export function closeCustomModelMenu(options = {}) {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("custom-model-menu")) {
    DisclosureOverlayController.close("custom-model-menu", {
      restoreFocus: Boolean(options && options.restoreFocus),
    });
    return;
  }
  const wasOpen = !menu.classList.contains("hidden") && !menu.hasAttribute("hidden");
  menu.classList.add("hidden");
  menu.setAttribute("hidden", "");
  menu.setAttribute("aria-hidden", "true");
  try { menu.inert = true; } catch { /* ignore */ }
  menu.setAttribute("inert", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  menu.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((item) => {
    item.classList.remove("is-open");
    item.classList.remove("is-hovered");
    setProviderSubmenuExpanded(item, false);
  });
  if (options && options.restoreFocus && wasOpen && typeof trigger.focus === "function") {
    trigger.focus();
  }
}

export const MODEL_TIER_KEYWORDS = {
  reasoning: [
    "bonsai",
    "ternary",
    "r1",
    "reasoner",
    "deepseek-r1",
    "o1",
    "o3",
    "qwq",
    "thinking",
  ],
  code: ["coder", "starcoder"],
  pro: [
    "deepseek",
    "hydrogen",
    "carbon",
    "pro",
    "ultra",
    "opus",
    "sonnet",
    "70b",
    "405b",
    "large",
  ],
  fast: [
    "flash-lite",
    "instant",
    "tiny",
    "lite",
    "nano",
    "haiku",
    "1b",
    "1.5b",
    "2b",
    "e2b",
  ],
  balanced: [
    "flash",
    "versatile",
    "balanced",
    "turbo",
    "3b",
    "4b",
    "7b",
    "8b",
    "9b",
    "12b",
    "14b",
    "27b",
    "32b",
  ],
};

export const MODEL_TIER_BADGES = {
  reasoning: { label: "Reasoning", cssClass: "reasoning" },
  code: { label: "Code", cssClass: "code" },
  pro: { label: "Pro", cssClass: "pro" },
  fast: { label: "Fast", cssClass: "fast" },
  balanced: { label: "Balanced", cssClass: "balanced" },
  general: { label: "General", cssClass: "general" },
};

export const MODEL_TIER_STRATEGY = {
  reasoning: "auto:smart",
  code: "auto:smart",
  pro: "auto:smart",
  fast: "auto:fast",
  balanced: "auto",
  general: "auto",
};
if (typeof globalThis !== "undefined" && !("MODEL_TIER_STRATEGY" in globalThis)) {
  Object.assign(globalThis, { MODEL_TIER_STRATEGY });
}

export function classifyModelTier(modelName) {
  const m = String(modelName || "").toLowerCase();

  // 1. Deep Reasoning & Math models
  if (MODEL_TIER_KEYWORDS.reasoning.some((kw) => m.includes(kw))) {
    return "reasoning";
  }

  // 2. Code specialized models
  if (
    MODEL_TIER_KEYWORDS.code.some((kw) => m.includes(kw)) ||
    (m.includes("code") && !m.includes("decode"))
  ) {
    return "code";
  }

  // 3. Pro / Flagship / Frontier / High-parameter models
  if (MODEL_TIER_KEYWORDS.pro.some((kw) => m.includes(kw))) {
    return "pro";
  }

  // 4. Ultra-Fast / lightweight models (must check BEFORE regular flash!)
  if (
    MODEL_TIER_KEYWORDS.fast.some((kw) => m.includes(kw)) ||
    (m.includes("mini") && !m.includes("gemini"))
  ) {
    return "fast";
  }

  // 5. Balanced / Versatile / Medium Workhorse models
  if (MODEL_TIER_KEYWORDS.balanced.some((kw) => m.includes(kw))) {
    return "balanced";
  }

  return "general";
}

export function getModelCategoryBadge(modelName) {
  const tier = classifyModelTier(modelName);
  return { ...(MODEL_TIER_BADGES[tier] || MODEL_TIER_BADGES.general) };
}

export function updateTriggerLabel(labelText) {
  _activeTriggerLabel = labelText || "Auto (Balanced Routing)";
  updateUnifiedHeaderTrigger();
  if (typeof updateModelTriggerStatusBadge === "function") {
    updateModelTriggerStatusBadge();
  }
}

export function selectCustomModel(modelValue, options = {}) {
  if (!headerModelSelect) return;
  const isOffline = (toggleInternet && !toggleInternet.checked);
  if (isOffline) {
    const cloudProviders = (typeof storeCloudProviders !== "undefined" ? storeCloudProviders : (typeof window !== "undefined" ? window.__cloudProviders : globalThis.__cloudProviders)) || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    ((typeof storeConfiguredCloudModels !== "undefined" ? storeConfiguredCloudModels : (typeof window !== "undefined" ? window.__configuredCloudModels : globalThis.__configuredCloudModels)) || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(modelValue)) {
      showToast("Cloud models are disabled while Offline Air-Gap Mode is active.", "warning", "Offline Mode");
      return;
    }
  }
  if (!options.keepPreset && typeof clearActivePreset === "function") {
    clearActivePreset({ skipRepopulate: true });
  }
  headerModelSelect.value = modelValue;
  activeModel = modelValue;
  headerModelSelect.dispatchEvent(new Event("change"));
  closeCustomModelMenu({ restoreFocus: options.restoreFocus !== false });
  populateModelSelectors(availableModels);
}

export function populateModelSelectors(models) {
  if (typeof setModelsHydratedOnce === "function") setModelsHydratedOnce(true);
  if (typeof populateFollowUpModelSelector === "function") {
    populateFollowUpModelSelector(models);
  }
  const isOffline = (toggleInternet && !toggleInternet.checked);
  let currentVal = activeModel || (headerModelSelect ? headerModelSelect.value : "auto");
  if (isOffline) {
    const cloudProviders = (typeof storeCloudProviders !== "undefined" ? storeCloudProviders : (typeof window !== "undefined" ? window.__cloudProviders : globalThis.__cloudProviders)) || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    ((typeof storeConfiguredCloudModels !== "undefined" ? storeConfiguredCloudModels : (typeof window !== "undefined" ? window.__configuredCloudModels : globalThis.__configuredCloudModels)) || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(currentVal)) {
      const local = (models || []).find(m => m.name && !allCloudModels.includes(m.name));
      currentVal = local ? local.name : "auto";
      activeModel = currentVal;
    }
  }

  if (typeof populateTitleGenerationModelSelectors === "function") {
    populateTitleGenerationModelSelectors(models || []);
  }

  if (!headerModelSelect) return;
  headerModelSelect.innerHTML = "";
  let hasSelected = false;
  let activeDisplayLabel = "";

  const menuEl = document.getElementById("custom-model-menu");
  const modelsColEl = document.getElementById("cmd-models-col") || menuEl;
  const menuWasOpen = Boolean(menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden"));
  let focusedOptionValue = null;
  let focusedProviderId = null;
  let focusedMenuItemId = null;
  if (menuWasOpen && modelsColEl && document.activeElement && modelsColEl.contains(document.activeElement)) {
    if (document.activeElement.classList && document.activeElement.classList.contains("cmd-option")) {
      focusedOptionValue = document.activeElement.getAttribute("data-value");
    } else if (document.activeElement.classList && document.activeElement.classList.contains("cmd-provider-row")) {
      const prov = document.activeElement.closest(".cmd-provider-item");
      focusedProviderId = prov ? prov.getAttribute("data-provider-id") : null;
    } else if (document.activeElement.getAttribute && document.activeElement.getAttribute("role") === "menuitem" && document.activeElement.id) {
      focusedMenuItemId = document.activeElement.id;
    }
  }
  if (modelsColEl) modelsColEl.innerHTML = "";

  // 1. Intelligent Strategy Presets (Auto / Fast / Smart / Fusion)
  const grpStrategies = document.createElement("optgroup");
  grpStrategies.label = "Strategy Presets";
  const virtualModels = [
    { value: "auto", label: "Auto (Balanced Routing)" },
    { value: "auto:fast", label: "Fast (Speed Optimized)" },
    { value: "auto:smart", label: "Smart (Deep Reasoning / R1)" },
    { value: "fusion", label: "Fusion (Multi-Model Synthesis)" },
  ];

  let stratHtml = `<div class="cmd-group" role="group" aria-label="Strategy Presets"><div class="cmd-group-title" aria-hidden="true">Strategy Presets</div>`;
  virtualModels.forEach((vm) => {
    const opt = document.createElement("option");
    opt.value = vm.value;
    opt.textContent = vm.label;
    const isAct = (vm.value === currentVal && !hasSelected);
    if (isAct) {
      opt.selected = true;
      activeModel = vm.value;
      hasSelected = true;
      activeDisplayLabel = vm.label;
    }
    grpStrategies.appendChild(opt);

    stratHtml += `
      <div class="cmd-option ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" tabindex="-1" data-value="${escapeHtml(vm.value)}">
        <div class="cmd-opt-main">
          <span class="cmd-opt-name">${escapeHtml(vm.label)}</span>
        </div>
        ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
      </div>
    `;
  });
  stratHtml += `</div>`;
  headerModelSelect.appendChild(grpStrategies);

  // 2. Active Cloud Models (Cascading Hover Submenus by Provider Company!)
  const cloudProviders = (typeof storeCloudProviders !== "undefined" ? storeCloudProviders : (typeof window !== "undefined" ? window.__cloudProviders : globalThis.__cloudProviders)) || [];
  let cloudHtml = "";

  cloudProviders.forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const hasKeys = (prov.key_count && prov.key_count > 0) || isZeroKey || Boolean(prov.has_key);
    const modelsList = prov.models || [];
    if (hasKeys && modelsList.length > 0) {
      const grpProv = document.createElement("optgroup");
      const provTitle = prov.name || prov.id.toUpperCase();
      const submenuId = `cmd-submenu-${String(prov.id || "provider").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
      grpProv.label = `${provTitle} (${isZeroKey && !prov.key_count ? 'Zero-Key Cloud' : 'Cloud'}${isOffline ? ' - Offline' : ''})`;

      let subItemsHtml = "";
      modelsList.forEach((mName) => {
        const opt = document.createElement("option");
        opt.value = mName;
        const badge = getModelCategoryBadge(mName);
        if (isOffline) {
          opt.disabled = true;
          opt.textContent = `${mName} (${badge.label} Cloud - Offline)`;
        } else {
          opt.textContent = `${mName} (${badge.label} Cloud)`;
        }
        const isAct = (mName === currentVal && !hasSelected && !isOffline);
        if (isAct) {
          opt.selected = true;
          activeModel = mName;
          hasSelected = true;
          activeDisplayLabel = (isZeroKey && mName === prov.default_model)
            ? provTitle
            : `${mName} (${provTitle})`;
        }
        grpProv.appendChild(opt);

        const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
        const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
        const optTitle = isOffline ? "Offline Mode: Cloud model disabled" : mName;
        const isCmpChecked = isCompareActive && activeCompareModels.includes(mName);
        const optRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
        const optAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
        subItemsHtml += `
          <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${optRole}" aria-checked="${optAriaChecked}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${escapeHtml(mName)}" title="${escapeHtml(optTitle)}">
            <div class="cmd-opt-main">
              ${isCompareActive ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>` : ''}
              <span class="cmd-opt-name">${escapeHtml(mName)}</span>
              <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
            </div>
            ${(!isCompareActive && isAct) ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
          </div>
        `;
      });
      headerModelSelect.appendChild(grpProv);

      const provHasActiveModel = modelsList.includes(currentVal);
      const statusDotText = isOffline
        ? "● Offline (Disabled)"
        : isZeroKey && !(prov.key_count > 0)
          ? "● Zero-Key Free"
          : "● Connected";
      cloudHtml += `
        <div class="cmd-provider-item ${provHasActiveModel ? 'has-active-child' : ''}" data-provider-id="${escapeHtml(prov.id)}" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
          <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="${escapeHtml(submenuId)}" tabindex="-1">
            <div class="cmd-provider-left">
              <span class="cmd-provider-bullet" aria-hidden="true"></span>
              <span class="cmd-provider-title">${escapeHtml(provTitle)}</span>
              <span class="cmd-count-badge">${modelsList.length}</span>
            </div>
            <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
          </div>
          <!-- Flyout Submenu on Hover, Click, or ArrowRight -->
          <div class="cmd-submenu" id="${escapeHtml(submenuId)}" role="menu" aria-label="${escapeHtml(provTitle)} Models">
            <div class="cmd-submenu-header" aria-hidden="true">
              <span>${escapeHtml(provTitle)} Models</span>
              <span class="cmd-active-key-dot" title="${isOffline ? 'Offline - Disconnected' : statusDotText}">${statusDotText}</span>
            </div>
            <div class="cmd-submenu-list">
              ${subItemsHtml}
            </div>
          </div>
        </div>
      `;
    }
  });

  // 3. Configured Custom Cloud Endpoints
  const cloudList = (typeof storeConfiguredCloudModels !== "undefined" ? storeConfiguredCloudModels : (typeof window !== "undefined" ? window.__configuredCloudModels : globalThis.__configuredCloudModels)) || [];
  if (cloudList.length > 0) {
    const grpCloud = document.createElement("optgroup");
    grpCloud.label = `Custom Cloud Endpoints${isOffline ? ' (Offline)' : ''}`;
    let customSubHtml = "";
    cloudList.forEach((cm) => {
      const opt = document.createElement("option");
      opt.value = cm.model_name;
      const badge = cm.model_type === "image" ? { label: "Image", cssClass: "pro" } : getModelCategoryBadge(cm.model_name);
      if (isOffline) {
        opt.disabled = true;
        opt.textContent = `${cm.model_name} (${badge.label} - Offline)`;
      } else {
        opt.textContent = `${cm.model_name} (${badge.label})`;
      }
      const isAct = (cm.model_name === currentVal && !hasSelected && !isOffline);
      if (isAct) {
        opt.selected = true;
        activeModel = cm.model_name;
        hasSelected = true;
        activeDisplayLabel = `${cm.model_name} (Custom)`;
      }
      grpCloud.appendChild(opt);

      const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
      const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
      const customOptTitle = isOffline ? "Offline Mode: Custom endpoint disabled" : cm.model_name;
      const isCmpChecked = isCompareActive && activeCompareModels.includes(cm.model_name);
      const optRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
      const optAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
      customSubHtml += `
        <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${optRole}" aria-checked="${optAriaChecked}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${escapeHtml(cm.model_name)}" title="${escapeHtml(customOptTitle)}">
          <div class="cmd-opt-main">
            ${isCompareActive ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>` : ''}
            <span class="cmd-opt-name">${escapeHtml(cm.model_name)}</span>
            <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
          </div>
          ${(!isCompareActive && isAct) ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
        </div>
      `;
    });
    headerModelSelect.appendChild(grpCloud);

    cloudHtml += `
      <div class="cmd-provider-item" data-provider-id="custom" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
        <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="cmd-submenu-custom" tabindex="-1">
          <div class="cmd-provider-left">
            <span class="cmd-provider-bullet custom" aria-hidden="true"></span>
            <span class="cmd-provider-title">Custom Endpoints</span>
            <span class="cmd-count-badge">${cloudList.length}</span>
          </div>
          <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
        </div>
        <div class="cmd-submenu" id="cmd-submenu-custom" role="menu" aria-label="Custom Cloud Endpoints">
          <div class="cmd-submenu-header" aria-hidden="true">
            <span>Custom Cloud Endpoints</span>
            <span class="cmd-active-key-dot" title="${isOffline ? 'Offline - Disconnected' : 'Connected'}">${isOffline ? '● Offline (Disabled)' : '● Connected'}</span>
          </div>
          <div class="cmd-submenu-list">
            ${customSubHtml}
          </div>
        </div>
      </div>
    `;
  }

  // 4. Local Installed Models (Ollama) — enriched with live VRAM fit & context size
  let localHtml = "";
  if (models && models.length > 0) {
    const grpLocal = document.createElement("optgroup");
    grpLocal.label = "Local Installed Models (Ollama)";
    localHtml += `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div>`;

    const _sameTag = (a, b) => (typeof isSameModelTag === "function" ? isSameModelTag(a, b) : a === b);
    const hasExactLocalMatch = models.some((m) => _sameTag(m.name, currentVal));
    models.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.name;
      const badge = getModelCategoryBadge(m.name);
      const fitInfo = _latestFitMatrixByModel[m.name] || (typeof lookupModelFit === "function" ? lookupModelFit(m.name) : null);
      const fitFmt = fitInfo ? formatFitModeInfo(fitInfo.fit_mode) : null;
      const ctxStr = fitInfo ? formatPopoverCtxTokens(fitInfo.recommended_ctx_size) : "";
      const kvStr = fitInfo ? `KV ${Number(fitInfo.kv_cache_gb ?? 0).toFixed(1)} GB` : "";
      opt.textContent = fitFmt
        ? `${m.name} · ${fitFmt.label} (${ctxStr} ctx, ${kvStr})`
        : `${m.name} (${badge.label} Tier)`;
      const isAct = (hasExactLocalMatch ? _sameTag(m.name, currentVal) : Boolean(m.is_active)) && !hasSelected;
      if (isAct) {
        opt.selected = true;
        activeModel = m.name;
        hasSelected = true;
        activeDisplayLabel = m.name;
      }
      grpLocal.appendChild(opt);

      const subMeta = fitInfo
        ? `${ctxStr} ctx · ${kvStr}`
        : `${badge.label} Tier`;
      const rightBadgeHtml = fitFmt
        ? `<span class="cmd-fit-badge ${fitFmt.cssClass}" title="${escapeHtml(fitInfo.advisory || fitFmt.label)}">${escapeHtml(fitFmt.label)}</span>`
        : `<span class="cmd-fit-badge">${escapeHtml(badge.label)}</span>`;

      const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
      const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
      const isCmpChecked = isCompareActive && activeCompareModels.includes(m.name);
      const localRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
      const localAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
      localHtml += `
        <div class="cmd-option is-local-model ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${localRole}" aria-checked="${localAriaChecked}" tabindex="-1" data-value="${escapeHtml(m.name)}">
          <div class="cmd-local-left">
            ${isCompareActive
              ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>`
              : `<span class="cmd-local-check-slot">${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}</span>`
            }
            <div class="cmd-local-meta">
              <span class="cmd-opt-name">${escapeHtml(m.name)}</span>
              <span class="cmd-opt-sub">${escapeHtml(subMeta)}</span>
            </div>
          </div>
          ${rightBadgeHtml}
        </div>
      `;
    });
    localHtml += `</div>`;
    headerModelSelect.appendChild(grpLocal);
  } else {
    localHtml = `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div><div class="cmd-empty-local-hint" id="cmd-no-local-models-hint">No local models installed — using Auto routing fallback.</div></div>`;
  }

  // 0. Custom Assistants Group (Top of #custom-model-menu)
  const presetsList = (typeof assistantPresets !== "undefined" && Array.isArray(assistantPresets))
    ? assistantPresets
    : [];
  const activePresetObj = typeof getActivePresetObject === "function" ? getActivePresetObject() : null;
  let presetsHtml = `<div class="cmd-group" role="group" aria-label="Custom Assistants"><div class="cmd-group-header-row"><div class="cmd-group-title" aria-hidden="true">Custom Assistants</div><button type="button" class="cmd-new-preset-btn" id="cmd-new-preset-btn" role="menuitem" tabindex="-1">+ New Preset</button></div>`;
  if (presetsList.length > 0) {
    presetsList.forEach((p) => {
      const isPresetAct = Boolean(activePresetObj && activePresetObj.id === p.id);
      const subModel = p.base_model || "auto";
      presetsHtml += `
        <div class="cmd-preset-row">
          <div class="cmd-option is-preset-option ${isPresetAct ? "is-active" : ""}" role="menuitemradio" aria-checked="${isPresetAct ? "true" : "false"}" tabindex="-1" data-preset-id="${escapeHtml(p.id)}">
            <div class="cmd-opt-main">
              <span class="cmd-opt-name">${escapeHtml(p.name)}</span>
              <span class="cmd-opt-sub">${escapeHtml(subModel)}</span>
            </div>
            ${isPresetAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ""}
          </div>
          <button type="button" class="cmd-preset-edit-btn" data-edit-preset-id="${escapeHtml(p.id)}" role="menuitem" tabindex="-1" aria-label="Edit preset ${escapeHtml(p.name)}">Edit</button>
        </div>
      `;
    });
  } else {
    presetsHtml += `<div class="cmd-presets-empty">No saved presets yet. Click + New Preset to bundle model, prompt &amp; tools.</div>`;
  }
  presetsHtml += `</div>`;

  // Assemble left column of unified popover (Custom Assistants first, then Local Models, Routing Strategies & Cloud Providers)
  if (modelsColEl) {
    let fullMenuHtml = "";
    const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
    const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
    const maxCompareModels = typeof COMPARE_MAX_MODELS !== "undefined" ? COMPARE_MAX_MODELS : 4;
    if (isCompareActive) {
      fullMenuHtml += `
        <div class="cmd-compare-banner" id="cmd-compare-banner" role="group" aria-label="Compare Mode Actions">
          <span class="cmd-compare-banner-title">Compare (${activeCompareModels.length}/${maxCompareModels})</span>
          <div class="cmd-compare-banner-actions">
            <button type="button" class="cmd-compare-banner-btn" id="cmd-compare-clear-btn" role="menuitem" tabindex="-1">Clear</button>
            <button type="button" class="cmd-compare-banner-btn is-primary" id="cmd-compare-done-btn" role="menuitem" tabindex="-1">Done</button>
          </div>
        </div>
      `;
    }
    fullMenuHtml += `${presetsHtml}<div class="cmd-divider" role="separator"></div>`;
    if (localHtml) {
      fullMenuHtml += `${localHtml}<div class="cmd-divider" role="separator"></div>`;
    }
    fullMenuHtml += stratHtml;
    if (cloudHtml) {
      fullMenuHtml += `<div class="cmd-divider" role="separator"></div><div class="cmd-group" role="group" aria-label="Cloud AI Providers"><div class="cmd-group-title" aria-hidden="true">Cloud AI Providers (Hover / Click)</div>${cloudHtml}</div>`;
    }
    const footerProfileLabel = typeof formatHwProfileLabel === "function"
      ? formatHwProfileLabel((typeof hwFitCache !== "undefined" && hwFitCache.profile) || _activeHwProfile)
      : _activeHwProfile;
    const footerMemSummary = typeof formatLiveMemorySummary === "function"
      ? formatLiveMemorySummary()
      : "";
    fullMenuHtml += `
      <div class="cmd-hw-footer" id="cmd-hw-footer" role="group" aria-label="Hardware and Model Actions">
        <div class="cmd-hw-footer-status">
          <span>KV: ${escapeHtml(footerProfileLabel)}</span>
          <span>${escapeHtml(footerMemSummary)}</span>
        </div>
        <div class="cmd-hw-footer-actions">
          <button type="button" class="cmd-hw-footer-btn" id="cmd-footer-optimize-btn" role="menuitem" tabindex="-1">Optimize Memory</button>
          <button type="button" class="cmd-hw-footer-btn" id="cmd-footer-models-btn" role="menuitem" tabindex="-1">Model Manager</button>
        </div>
      </div>
    `;
    modelsColEl.innerHTML = fullMenuHtml;

    const menuNewPresetBtn = modelsColEl.querySelector("#cmd-new-preset-btn");
    if (menuNewPresetBtn) {
      menuNewPresetBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof openPresetEditorDrawer === "function") {
          openPresetEditorDrawer(null, { returnFocusEl: document.getElementById("custom-model-trigger") });
        }
      });
    }
    modelsColEl.querySelectorAll(".cmd-preset-edit-btn").forEach((editBtn) => {
      editBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const pid = editBtn.getAttribute("data-edit-preset-id");
        const targetPreset = presetsList.find((p) => p && p.id === pid);
        if (targetPreset && typeof openPresetEditorDrawer === "function") {
          openPresetEditorDrawer(targetPreset, { returnFocusEl: document.getElementById("custom-model-trigger") });
        }
      });
    });
    const cmpClearBtn = modelsColEl.querySelector("#cmd-compare-clear-btn");
    if (cmpClearBtn) {
      cmpClearBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof compareModels !== "undefined") {
          compareModels = [];
        }
        try { localStorage.setItem("hugur_compare_models", "[]"); } catch { /* ignore */ }
        if (typeof syncCompareModeUi === "function") {
          syncCompareModeUi();
        }
        populateModelSelectors(availableModels);
      });
    }
    const cmpDoneBtn = modelsColEl.querySelector("#cmd-compare-done-btn");
    if (cmpDoneBtn) {
      cmpDoneBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
      });
    }

    const footerOptBtn = modelsColEl.querySelector("#cmd-footer-optimize-btn");
    if (footerOptBtn) {
      footerOptBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu();
        if (typeof openMemoryOptimizerModal === "function") {
          openMemoryOptimizerModal();
        }
      });
    }
    const footerModelsBtn = modelsColEl.querySelector("#cmd-footer-models-btn");
    if (footerModelsBtn) {
      footerModelsBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu();
        if (typeof switchTab === "function") {
          switchTab("models");
        }
      });
    }

    // Provider flyout interaction: click-to-pin & hover grace period
    modelsColEl.querySelectorAll(".cmd-provider-item").forEach((provItem) => {
      let leaveTimer = null;
      provItem.addEventListener("mouseenter", () => {
        if (leaveTimer) {
          clearTimeout(leaveTimer);
          leaveTimer = null;
        }
        provItem.classList.add("is-hovered");
        setProviderSubmenuExpanded(provItem, true);
        positionProviderSubmenu(provItem);
      });
      provItem.addEventListener("mouseleave", () => {
        leaveTimer = setTimeout(() => {
          provItem.classList.remove("is-hovered");
          if (!provItem.classList.contains("is-open")) {
            setProviderSubmenuExpanded(provItem, false);
          }
        }, 220); // 220ms grace buffer so diagonal mouse movement never loses flyout
      });
    });

    if (!modelsColEl.dataset.scrollBound) {
      modelsColEl.dataset.scrollBound = "1";
      modelsColEl.addEventListener("scroll", () => {
        const activeSub = modelsColEl.querySelector(".cmd-provider-item.is-hovered, .cmd-provider-item.is-open");
        if (activeSub) positionProviderSubmenu(activeSub);
      }, { passive: true });
      window.addEventListener("resize", () => {
        if (menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden")) {
          positionUnifiedPopover();
          const activeSub = modelsColEl.querySelector(".cmd-provider-item.is-hovered, .cmd-provider-item.is-open");
          if (activeSub) positionProviderSubmenu(activeSub);
        }
      });
    }

    // Click on provider row toggles/pins submenu open
    modelsColEl.querySelectorAll(".cmd-provider-row").forEach((pRow) => {
      pRow.addEventListener("click", (e) => {
        e.stopPropagation();
        const item = pRow.closest(".cmd-provider-item");
        if (!item) return;
        const isOpen = item.classList.contains("is-open");
        modelsColEl.querySelectorAll(".cmd-provider-item.is-open").forEach((other) => {
          if (other !== item) {
            other.classList.remove("is-open");
            setProviderSubmenuExpanded(other, false);
          }
        });
        if (isOpen) {
          item.classList.remove("is-open");
          setProviderSubmenuExpanded(item, false);
        } else {
          item.classList.add("is-open");
          setProviderSubmenuExpanded(item, true);
          positionProviderSubmenu(item);
        }
      });
    });

    // Attach click events on all .cmd-option items
    modelsColEl.querySelectorAll(".cmd-option").forEach((optEl) => {
      optEl.addEventListener("click", (e) => {
        e.stopPropagation();
        activateCustomModelOption(optEl);
      });
    });

    if (customModelMenuController) {
      customModelMenuController.syncRovingTabindex();
    }

    if (menuWasOpen && (focusedOptionValue || focusedProviderId || focusedMenuItemId)) {
      let restoreEl = null;
      if (focusedOptionValue) {
        modelsColEl.querySelectorAll(".cmd-option").forEach((el) => {
          if (!restoreEl && el.getAttribute("data-value") === focusedOptionValue) {
            restoreEl = el;
          }
        });
      } else if (focusedProviderId) {
        modelsColEl.querySelectorAll(".cmd-provider-item").forEach((item) => {
          if (!restoreEl && item.getAttribute("data-provider-id") === focusedProviderId) {
            restoreEl = item.querySelector(".cmd-provider-row");
          }
        });
      } else if (focusedMenuItemId) {
        restoreEl = modelsColEl.querySelector(`#${focusedMenuItemId}`);
      }
      if (restoreEl && typeof restoreEl.focus === "function") {
        restoreEl.focus();
      }
    }
  }

  // If nothing selected, choose first available model option
  if (!hasSelected && headerModelSelect.options.length > 0) {
    headerModelSelect.options[0].selected = true;
    activeModel = headerModelSelect.options[0].value;
    activeDisplayLabel = headerModelSelect.options[0].textContent;
  }

  const activePresetForLabel = typeof getActivePresetObject === "function" ? getActivePresetObject() : null;
  if (activePresetForLabel) {
    const resolvedModelLabel = typeof getResolvedModelForPreset === "function"
      ? getResolvedModelForPreset(activePresetForLabel)
      : (activeDisplayLabel || currentVal || "auto");
    updateTriggerLabel(`${activePresetForLabel.name} · ${resolvedModelLabel}`);
  } else {
    updateTriggerLabel(activeDisplayLabel || currentVal || "Auto (Balanced Routing)");
  }
  if (typeof updateActivePresetBadge === "function") {
    updateActivePresetBadge();
  }
  if (typeof validateActivePresetResources === "function") {
    validateActivePresetResources();
  }
  updateChatPlaceholderForActiveModel();
  updateVirtualModelsBarActive(activeModel);
}

export function syncActiveModelAcrossViews(modelName) {
  activeModel = modelName;
  if (Array.isArray(availableModels)) {
    availableModels.forEach((m) => {
      if (m && typeof m === "object") {
        m.is_active = isSameModelTag(m.name, modelName);
      }
    });
  }
  if (headerModelSelect) {
    headerModelSelect.value = modelName;
  }
  if (typeof renderInstalledModels === "function" && installedModelsList && Array.isArray(availableModels)) {
    renderInstalledModels(availableModels);
  }
  if (typeof populateModelSelectors === "function") {
    populateModelSelectors(availableModels || []);
  }
  document.querySelectorAll(".phub-model-pill").forEach((pill) => {
    const isLocked = pill.getAttribute("data-needs-key") === "true";
    const isMatch = !isLocked && pill.getAttribute("data-model") === modelName;
    pill.classList.toggle("active", isMatch);
    pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
  });
  document.querySelectorAll(".provider-hub-card").forEach((card) => {
    const hasActivePill = Boolean(card.querySelector(".phub-model-pill.active"));
    card.classList.toggle("active-prov", hasActivePill);
  });
}

export async function switchModel(modelName) {
  if (!isInternetOnline() && isCloudModelName(modelName)) {
    openOnlineConsentModal("internet", {
      onConfirm: () => switchModel(modelName),
    });
    return { ok: false, reason: "consent_required" };
  }
  const shouldPreload = isLocalModelName(modelName);
  try {
    if (shouldPreload) {
      _pendingPreloadModel = modelName;
      updateModelTriggerStatusBadge();
    } else {
      _pendingPreloadModel = null;
    }
    const res = await fetch(`${API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: modelName, preload: shouldPreload }),
    });
    const contentType = (res.headers && res.headers.get("content-type")) || "";
    let data = null;
    if (contentType.toLowerCase().includes("application/json")) {
      try {
        data = await res.json();
      } catch {
        data = null;
      }
    }
    if (!res.ok || !data || !data.success) {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
      const errMsg =
        (data && typeof data.error === "string" && data.error.trim()) ||
        (res.ok
          ? `Failed to switch model to ${modelName}.`
          : `Could not switch to ${modelName} (bridge returned HTTP ${res.status}).`);
      showToast(errMsg, "error", "Model Switch Failed");
      return { ok: false, reason: res.ok ? "api_error" : "http_error", error: errMsg };
    }
    if (typeof syncActiveModelAcrossViews === "function") {
      syncActiveModelAcrossViews(modelName);
    } else {
      activeModel = modelName;
      if (headerModelSelect) headerModelSelect.value = modelName;
      document.querySelectorAll(".phub-model-pill").forEach((pill) => {
        const isLocked = pill.getAttribute("data-needs-key") === "true";
        const isMatch = !isLocked && pill.getAttribute("data-model") === modelName;
        pill.classList.toggle("active", isMatch);
        pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
      });
    }
    if (typeof updateTriggerLabel === "function") updateTriggerLabel(modelName);
    updateChatPlaceholderForActiveModel();
    updateVirtualModelsBarActive(modelName);
    if (data.lifecycle && typeof applyRuntimeLifecyclePatch === "function") {
      applyRuntimeLifecyclePatch(data.lifecycle);
    }
    if (data.preloading) {
      _pendingPreloadModel = data.loading_model || modelName;
      updateModelTriggerStatusBadge();
      triggerActiveMemoryPolling(true);
      showToast(`Loading ${modelName} into GPU memory...`, "info", "Preloading Model");
    } else {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
      showToast(`Model switched to ${modelName}`, "success");
    }
    loadInstalledModels({ forceFit: true });
    if (typeof updateZeroKeySetupBanner === "function") {
      updateZeroKeySetupBanner();
    }
    return { ok: true, preloading: Boolean(data.preloading) };
  } catch (err) {
    _pendingPreloadModel = null;
    updateModelTriggerStatusBadge();
    const errMsg = _sanitizeHubErrorMessage(err, `Failed to switch model to ${modelName}.`);
    showToast(errMsg, "error", "Model Switch Failed");
    return { ok: false, reason: "network_error", error: errMsg };
  }
}

// Cross-module state setters
export function __set__activeTriggerLabel(next) {
  _activeTriggerLabel = next;
  return _activeTriggerLabel;
}
export function __set__pendingPreloadModel(next) {
  _pendingPreloadModel = next;
  return _pendingPreloadModel;
}
export function __set_activeModel(next) {
  activeModel = next;
  return activeModel;
}
export function __set_compareModels(next) {
  compareModels = next;
  return compareModels;
}
