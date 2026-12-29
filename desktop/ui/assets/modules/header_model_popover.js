/**
 * Hugur Unified Header Model Dropdown & Memory Popover UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurHeaderModelPopover (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurHeaderModelPopover = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  function _defaultEscapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function createHeaderModelPopover(host) {
    const h = host || root || {};
    if (typeof h.escapeHtml !== "function") {
      h.escapeHtml = _defaultEscapeHtml;
    }
    if (!h.window) {
      h.window = h;
    }

function getNavigableCustomModelItems() {
  const modelsCol = h.document.getElementById("cmd-models-col") || h.document.getElementById("custom-model-menu");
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

function focusCustomModelItem(targetEl) {
  if (!targetEl || typeof targetEl.focus !== "function") return;
  const modelsCol = h.document.getElementById("cmd-models-col") || h.document.getElementById("custom-model-menu");
  if (modelsCol) {
    modelsCol.querySelectorAll('.cmd-option.is-kb-focused, .cmd-provider-row.is-kb-focused, [role="menuitem"].is-kb-focused').forEach((el) => {
      el.classList.remove("is-kb-focused");
    });
  }
  targetEl.classList.add("is-kb-focused");
  targetEl.focus();
}

function focusInitialCustomModelItem(preferLast = false) {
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

function setProviderSubmenuExpanded(provItem, expanded) {
  if (!provItem) return;
  const row = provItem.querySelector(".cmd-provider-row");
  if (row) {
    row.setAttribute("aria-expanded", expanded ? "true" : "false");
  }
}

function activateCustomModelOption(optEl) {
  if (!optEl) return;
  if (optEl.classList.contains("is-offline-disabled") || optEl.getAttribute("aria-disabled") === "true") {
    h.showToast("Cloud model is disabled in complete Offline Air-Gap mode. Enable Internet to use this model.", "warning", "Offline Mode");
    return;
  }
  if (String(optEl.tagName || "").toUpperCase() === "BUTTON" && optEl.getAttribute("role") === "menuitem") {
    if (!optEl.disabled && typeof optEl.click === "function") {
      optEl.click();
    }
    return;
  }
  const presetId = optEl.getAttribute("data-preset-id");
  if (presetId && typeof h.selectAssistantPreset === "function") {
    h.selectAssistantPreset(presetId, { restoreFocus: true });
    return;
  }
  const val = optEl.getAttribute("data-value");
  if (!val) return;
  if (typeof h.compareMode !== "undefined" && h.compareMode) {
    const virtualSet = new Set(["auto", "auto:fast", "auto:smart", "fusion"]);
    if (virtualSet.has(val.toLowerCase())) {
      h.showToast("Select 2 to 4 concrete local or cloud models for side-by-side comparison.", "info", "Compare Mode");
      return;
    }
    if (typeof h.toggleCompareModelSelection === "function") {
      h.toggleCompareModelSelection(val);
    }
    return;
  }
  selectCustomModel(val, { restoreFocus: true });
}

function setupCustomModelDropdown() {
  const trigger = h.document.getElementById("custom-model-trigger");
  const menu = h.document.getElementById("custom-model-menu");
  if (!trigger || !menu) return;
  if (trigger._boundCustomModelDropdown) return;
  trigger._boundCustomModelDropdown = true;

  const modelsCol = h.document.getElementById("cmd-models-col") || menu;
  const isMenuClosed = () =>
    menu.classList.contains("hidden") ||
    menu.hasAttribute("hidden") ||
    (typeof h.getComputedStyle === "function" && h.getComputedStyle(menu).display === "none");

  if (h.window.HugurKeyboardMenu && typeof h.window.HugurKeyboardMenu.createCompositeMenuController === "function") {
    customModelMenuController = h.window.HugurKeyboardMenu.createCompositeMenuController({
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

  if (typeof h.setupCompareModeToggle === "function") {
    h.setupCompareModeToggle();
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
      const currentIdx = items.indexOf(h.document.activeElement);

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
        const focused = h.document.activeElement;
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

  if (typeof h.DisclosureOverlayController !== "undefined") {
    h.DisclosureOverlayController.register("custom-model-menu", {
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

function positionProviderSubmenu(provItem) {
  const sub = provItem?.querySelector(".cmd-submenu");
  if (!sub) return;
  const rect = provItem.getBoundingClientRect();
  const subW = Math.min(300, Math.max(220, h.window.innerWidth - 260));
  const leftPos = Math.max(12, Math.min(rect.right - 2, h.window.innerWidth - subW - 12));
  const maxSubH = Math.max(160, Math.min(340, h.window.innerHeight - 24));
  sub.style.width = `${subW}px`;
  sub.style.left = `${leftPos}px`;
  sub.style.maxHeight = `${maxSubH}px`;
  const estH = Math.min(maxSubH, Math.max(120, sub.scrollHeight || 220));
  const topPos = Math.max(8, Math.min(rect.top - 4, h.window.innerHeight - estH - 12));
  sub.style.top = `${topPos}px`;
}

function positionUnifiedPopover() {
  const dropdown = h.document.getElementById("custom-model-dropdown");
  const trigger = h.document.getElementById("custom-model-trigger");
  const menu = h.document.getElementById("custom-model-menu");
  if (!dropdown || !trigger || !menu) return;

  const sidebar = h.document.querySelector(".sidebar, .app-sidebar");
  const sidebarRight = sidebar ? Math.ceil(sidebar.getBoundingClientRect().right) : 0;
  const minLeft = sidebarRight > 0 ? sidebarRight + 8 : 12;
  const maxAllowedW = Math.max(300, h.window.innerWidth - minLeft - 12);
  const popW = Math.min(620, maxAllowedW);

  const dropRect = dropdown.getBoundingClientRect();
  const desiredViewportLeft = Math.max(minLeft, Math.min(dropRect.left, h.window.innerWidth - popW - 12));
  const relLeft = Math.round(desiredViewportLeft - dropRect.left);

  const trigRect = trigger.getBoundingClientRect();
  const availH = Math.max(260, Math.floor(h.window.innerHeight - trigRect.bottom - 18));

  menu.style.width = `${popW}px`;
  menu.style.left = `${relLeft}px`;
  menu.style.maxHeight = `${availH}px`;
}

function openCustomModelMenu(options = {}) {
  const trigger = h.document.getElementById("custom-model-trigger");
  const menu = h.document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  positionUnifiedPopover();
  if (typeof h.DisclosureOverlayController !== "undefined" && h.DisclosureOverlayController.has("custom-model-menu")) {
    h.DisclosureOverlayController.open("custom-model-menu", {
      trigger,
      focus: !customModelMenuController && options.focusMode !== "none",
    });
  } else {
    menu.classList.remove("hidden");
    menu.removeAttribute("hidden");
    menu.setAttribute("aria-hidden", "false");
    try { menu.inert = false; } catch (_) {}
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
  if (h.hwFitCache && typeof h.refreshHardwareFitCache === "function") {
    if (!h.hwFitCache.lastFetchedAt || (Date.now() - h.hwFitCache.lastFetchedAt) > 15000) {
      h.refreshHardwareFitCache({ force: false });
    }
  }
  // Refresh live memory status (with top external apps) and model fit matrix on open
  refreshMemoryOptimizerPill(true);
  refreshModelFitMatrix();
}

function closeCustomModelMenu(options = {}) {
  const trigger = h.document.getElementById("custom-model-trigger");
  const menu = h.document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  if (typeof h.DisclosureOverlayController !== "undefined" && h.DisclosureOverlayController.has("custom-model-menu")) {
    h.DisclosureOverlayController.close("custom-model-menu", {
      restoreFocus: Boolean(options && options.restoreFocus),
    });
    return;
  }
  const wasOpen = !menu.classList.contains("hidden") && !menu.hasAttribute("hidden");
  menu.classList.add("hidden");
  menu.setAttribute("hidden", "");
  menu.setAttribute("aria-hidden", "true");
  try { menu.inert = true; } catch (_) {}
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

const MODEL_TIER_KEYWORDS = {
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

const MODEL_TIER_BADGES = {
  reasoning: { label: "Reasoning", cssClass: "reasoning" },
  code: { label: "Code", cssClass: "code" },
  pro: { label: "Pro", cssClass: "pro" },
  fast: { label: "Fast", cssClass: "fast" },
  balanced: { label: "Balanced", cssClass: "balanced" },
  general: { label: "General", cssClass: "general" },
};

const MODEL_TIER_STRATEGY = {
  reasoning: "auto:smart",
  code: "auto:smart",
  pro: "auto:smart",
  fast: "auto:fast",
  balanced: "auto",
  general: "auto",
};

function classifyModelTier(modelName) {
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

function getModelCategoryBadge(modelName) {
  const tier = classifyModelTier(modelName);
  return { ...(MODEL_TIER_BADGES[tier] || MODEL_TIER_BADGES.general) };
}

function updateTriggerLabel(labelText) {
  _activeTriggerLabel = labelText || "Auto (Balanced Routing)";
  updateUnifiedHeaderTrigger();
  if (typeof updateModelTriggerStatusBadge === "function") {
    updateModelTriggerStatusBadge();
  }
}

function selectCustomModel(modelValue, options = {}) {
  if (!h.headerModelSelect) return;
  const isOffline = (h.toggleInternet && !h.toggleInternet.checked);
  if (isOffline) {
    const cloudProviders = h.window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (h.window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(modelValue)) {
      h.showToast("Cloud models are disabled while Offline Air-Gap Mode is active.", "warning", "Offline Mode");
      return;
    }
  }
  if (!options.keepPreset && typeof h.clearActivePreset === "function") {
    h.clearActivePreset({ skipRepopulate: true });
  }
  h.headerModelSelect.value = modelValue;
  h.activeModel = modelValue;
  h.headerModelSelect.dispatchEvent(new h.Event("change"));
  closeCustomModelMenu({ restoreFocus: options.restoreFocus !== false });
  populateModelSelectors(h.availableModels);
}

function populateModelSelectors(models) {
  h.window.__modelsHydratedOnce = true;
  if (typeof h.populateFollowUpModelSelector === "function") {
    h.populateFollowUpModelSelector(models);
  }
  const isOffline = (h.toggleInternet && !h.toggleInternet.checked);
  let currentVal = h.activeModel || (h.headerModelSelect ? h.headerModelSelect.value : "auto");
  if (isOffline) {
    const cloudProviders = h.window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (h.window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(currentVal)) {
      const local = (models || []).find(m => m.name && !allCloudModels.includes(m.name));
      currentVal = local ? local.name : "auto";
      h.activeModel = currentVal;
    }
  }

  if (typeof h.populateTitleGenerationModelSelectors === "function") {
    h.populateTitleGenerationModelSelectors(models || []);
  }

  if (!h.headerModelSelect) return;
  h.headerModelSelect.innerHTML = "";
  let hasSelected = false;
  let activeDisplayLabel = "";

  const menuEl = h.document.getElementById("custom-model-menu");
  const modelsColEl = h.document.getElementById("cmd-models-col") || menuEl;
  const menuWasOpen = Boolean(menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden"));
  let focusedOptionValue = null;
  let focusedProviderId = null;
  let focusedMenuItemId = null;
  if (menuWasOpen && modelsColEl && h.document.activeElement && modelsColEl.contains(h.document.activeElement)) {
    if (h.document.activeElement.classList && h.document.activeElement.classList.contains("cmd-option")) {
      focusedOptionValue = h.document.activeElement.getAttribute("data-value");
    } else if (h.document.activeElement.classList && h.document.activeElement.classList.contains("cmd-provider-row")) {
      const prov = h.document.activeElement.closest(".cmd-provider-item");
      focusedProviderId = prov ? prov.getAttribute("data-provider-id") : null;
    } else if (h.document.activeElement.getAttribute && h.document.activeElement.getAttribute("role") === "menuitem" && h.document.activeElement.id) {
      focusedMenuItemId = h.document.activeElement.id;
    }
  }
  if (modelsColEl) modelsColEl.innerHTML = "";

  // 1. Intelligent Strategy Presets (Auto / Fast / Smart / Fusion)
  const grpStrategies = h.document.createElement("optgroup");
  grpStrategies.label = "Strategy Presets";
  const virtualModels = [
    { value: "auto", label: "Auto (Balanced Routing)" },
    { value: "auto:fast", label: "Fast (Speed Optimized)" },
    { value: "auto:smart", label: "Smart (Deep Reasoning / R1)" },
    { value: "fusion", label: "Fusion (Multi-Model Synthesis)" },
  ];

  let stratHtml = `<div class="cmd-group" role="group" aria-label="Strategy Presets"><div class="cmd-group-title" aria-hidden="true">Strategy Presets</div>`;
  virtualModels.forEach((vm) => {
    const opt = h.document.createElement("option");
    opt.value = vm.value;
    opt.textContent = vm.label;
    const isAct = (vm.value === currentVal && !hasSelected);
    if (isAct) {
      opt.selected = true;
      h.activeModel = vm.value;
      hasSelected = true;
      activeDisplayLabel = vm.label;
    }
    grpStrategies.appendChild(opt);

    stratHtml += `
      <div class="cmd-option ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" tabindex="-1" data-value="${h.escapeHtml(vm.value)}">
        <div class="cmd-opt-main">
          <span class="cmd-opt-name">${h.escapeHtml(vm.label)}</span>
        </div>
        ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
      </div>
    `;
  });
  stratHtml += `</div>`;
  h.headerModelSelect.appendChild(grpStrategies);

  // 2. Active Cloud Models (Cascading Hover Submenus by Provider Company!)
  const cloudProviders = h.window.__cloudProviders || [];
  let cloudHtml = "";

  cloudProviders.forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const hasKeys = (prov.key_count && prov.key_count > 0) || isZeroKey || Boolean(prov.has_key);
    const modelsList = prov.models || [];
    if (hasKeys && modelsList.length > 0) {
      const grpProv = h.document.createElement("optgroup");
      const provTitle = prov.name || prov.id.toUpperCase();
      const submenuId = `cmd-submenu-${String(prov.id || "provider").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
      grpProv.label = `${provTitle} (${isZeroKey && !prov.key_count ? 'Zero-Key Cloud' : 'Cloud'}${isOffline ? ' - Offline' : ''})`;

      let subItemsHtml = "";
      modelsList.forEach((mName) => {
        const opt = h.document.createElement("option");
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
          h.activeModel = mName;
          hasSelected = true;
          activeDisplayLabel = (isZeroKey && mName === prov.default_model)
            ? provTitle
            : `${mName} (${provTitle})`;
        }
        grpProv.appendChild(opt);

        const isCompareActive = typeof h.compareMode !== "undefined" && Boolean(h.compareMode);
        const activeCompareModels = typeof h.compareModels !== "undefined" && Array.isArray(h.compareModels) ? h.compareModels : [];
        const optTitle = isOffline ? "Offline Mode: Cloud model disabled" : mName;
        const isCmpChecked = isCompareActive && activeCompareModels.includes(mName);
        const optRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
        const optAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
        subItemsHtml += `
          <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${optRole}" aria-checked="${optAriaChecked}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${h.escapeHtml(mName)}" title="${h.escapeHtml(optTitle)}">
            <div class="cmd-opt-main">
              ${isCompareActive ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>` : ''}
              <span class="cmd-opt-name">${h.escapeHtml(mName)}</span>
              <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
            </div>
            ${(!isCompareActive && isAct) ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
          </div>
        `;
      });
      h.headerModelSelect.appendChild(grpProv);

      const provHasActiveModel = modelsList.includes(currentVal);
      const statusDotText = isOffline
        ? "● Offline (Disabled)"
        : isZeroKey && !(prov.key_count > 0)
          ? "● Zero-Key Free"
          : "● Connected";
      cloudHtml += `
        <div class="cmd-provider-item ${provHasActiveModel ? 'has-active-child' : ''}" data-provider-id="${h.escapeHtml(prov.id)}" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
          <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="${h.escapeHtml(submenuId)}" tabindex="-1">
            <div class="cmd-provider-left">
              <span class="cmd-provider-bullet" aria-hidden="true"></span>
              <span class="cmd-provider-title">${h.escapeHtml(provTitle)}</span>
              <span class="cmd-count-badge">${modelsList.length}</span>
            </div>
            <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
          </div>
          <!-- Flyout Submenu on Hover, Click, or ArrowRight -->
          <div class="cmd-submenu" id="${h.escapeHtml(submenuId)}" role="menu" aria-label="${h.escapeHtml(provTitle)} Models">
            <div class="cmd-submenu-header" aria-hidden="true">
              <span>${h.escapeHtml(provTitle)} Models</span>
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
  const cloudList = h.window.__configuredCloudModels || [];
  if (cloudList.length > 0) {
    const grpCloud = h.document.createElement("optgroup");
    grpCloud.label = `Custom Cloud Endpoints${isOffline ? ' (Offline)' : ''}`;
    let customSubHtml = "";
    cloudList.forEach((cm) => {
      const opt = h.document.createElement("option");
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
        h.activeModel = cm.model_name;
        hasSelected = true;
        activeDisplayLabel = `${cm.model_name} (Custom)`;
      }
      grpCloud.appendChild(opt);

      const isCompareActive = typeof h.compareMode !== "undefined" && Boolean(h.compareMode);
      const activeCompareModels = typeof h.compareModels !== "undefined" && Array.isArray(h.compareModels) ? h.compareModels : [];
      const customOptTitle = isOffline ? "Offline Mode: Custom endpoint disabled" : cm.model_name;
      const isCmpChecked = isCompareActive && activeCompareModels.includes(cm.model_name);
      const optRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
      const optAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
      customSubHtml += `
        <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${optRole}" aria-checked="${optAriaChecked}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${h.escapeHtml(cm.model_name)}" title="${h.escapeHtml(customOptTitle)}">
          <div class="cmd-opt-main">
            ${isCompareActive ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>` : ''}
            <span class="cmd-opt-name">${h.escapeHtml(cm.model_name)}</span>
            <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
          </div>
          ${(!isCompareActive && isAct) ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
        </div>
      `;
    });
    h.headerModelSelect.appendChild(grpCloud);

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
    const grpLocal = h.document.createElement("optgroup");
    grpLocal.label = "Local Installed Models (Ollama)";
    localHtml += `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div>`;

    const _sameTag = (a, b) => (typeof h.isSameModelTag === "function" ? h.isSameModelTag(a, b) : a === b);
    const hasExactLocalMatch = models.some((m) => _sameTag(m.name, currentVal));
    models.forEach((m) => {
      const opt = h.document.createElement("option");
      opt.value = m.name;
      const badge = getModelCategoryBadge(m.name);
      const fitInfo = _latestFitMatrixByModel[m.name] || (typeof h.lookupModelFit === "function" ? h.lookupModelFit(m.name) : null);
      const fitFmt = fitInfo ? formatFitModeInfo(fitInfo.fit_mode) : null;
      const ctxStr = fitInfo ? formatPopoverCtxTokens(fitInfo.recommended_ctx_size) : "";
      const kvStr = fitInfo ? `KV ${Number(fitInfo.kv_cache_gb ?? 0).toFixed(1)} GB` : "";
      opt.textContent = fitFmt
        ? `${m.name} · ${fitFmt.label} (${ctxStr} ctx, ${kvStr})`
        : `${m.name} (${badge.label} Tier)`;
      const isAct = (hasExactLocalMatch ? _sameTag(m.name, currentVal) : Boolean(m.is_active)) && !hasSelected;
      if (isAct) {
        opt.selected = true;
        h.activeModel = m.name;
        hasSelected = true;
        activeDisplayLabel = m.name;
      }
      grpLocal.appendChild(opt);

      const subMeta = fitInfo
        ? `${ctxStr} ctx · ${kvStr}`
        : `${badge.label} Tier`;
      const rightBadgeHtml = fitFmt
        ? `<span class="cmd-fit-badge ${fitFmt.cssClass}" title="${h.escapeHtml(fitInfo.advisory || fitFmt.label)}">${h.escapeHtml(fitFmt.label)}</span>`
        : `<span class="cmd-fit-badge">${h.escapeHtml(badge.label)}</span>`;

      const isCompareActive = typeof h.compareMode !== "undefined" && Boolean(h.compareMode);
      const activeCompareModels = typeof h.compareModels !== "undefined" && Array.isArray(h.compareModels) ? h.compareModels : [];
      const isCmpChecked = isCompareActive && activeCompareModels.includes(m.name);
      const localRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
      const localAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
      localHtml += `
        <div class="cmd-option is-local-model ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${localRole}" aria-checked="${localAriaChecked}" tabindex="-1" data-value="${h.escapeHtml(m.name)}">
          <div class="cmd-local-left">
            ${isCompareActive
              ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>`
              : `<span class="cmd-local-check-slot">${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}</span>`
            }
            <div class="cmd-local-meta">
              <span class="cmd-opt-name">${h.escapeHtml(m.name)}</span>
              <span class="cmd-opt-sub">${h.escapeHtml(subMeta)}</span>
            </div>
          </div>
          ${rightBadgeHtml}
        </div>
      `;
    });
    localHtml += `</div>`;
    h.headerModelSelect.appendChild(grpLocal);
  } else {
    localHtml = `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div><div class="cmd-empty-local-hint" id="cmd-no-local-models-hint">No local models installed — using Auto routing fallback.</div></div>`;
  }

  // 0. Custom Assistants Group (Top of #custom-model-menu)
  const presetsList = (typeof h.assistantPresets !== "undefined" && Array.isArray(h.assistantPresets))
    ? h.assistantPresets
    : [];
  const activePresetObj = typeof h.getActivePresetObject === "function" ? h.getActivePresetObject() : null;
  let presetsHtml = `<div class="cmd-group" role="group" aria-label="Custom Assistants"><div class="cmd-group-header-row"><div class="cmd-group-title" aria-hidden="true">Custom Assistants</div><button type="button" class="cmd-new-preset-btn" id="cmd-new-preset-btn" role="menuitem" tabindex="-1">+ New Preset</button></div>`;
  if (presetsList.length > 0) {
    presetsList.forEach((p) => {
      const isPresetAct = Boolean(activePresetObj && activePresetObj.id === p.id);
      const subModel = p.base_model || "auto";
      presetsHtml += `
        <div class="cmd-preset-row">
          <div class="cmd-option is-preset-option ${isPresetAct ? "is-active" : ""}" role="menuitemradio" aria-checked="${isPresetAct ? "true" : "false"}" tabindex="-1" data-preset-id="${h.escapeHtml(p.id)}">
            <div class="cmd-opt-main">
              <span class="cmd-opt-name">${h.escapeHtml(p.name)}</span>
              <span class="cmd-opt-sub">${h.escapeHtml(subModel)}</span>
            </div>
            ${isPresetAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ""}
          </div>
          <button type="button" class="cmd-preset-edit-btn" data-edit-preset-id="${h.escapeHtml(p.id)}" role="menuitem" tabindex="-1" aria-label="Edit preset ${h.escapeHtml(p.name)}">Edit</button>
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
    const isCompareActive = typeof h.compareMode !== "undefined" && Boolean(h.compareMode);
    const activeCompareModels = typeof h.compareModels !== "undefined" && Array.isArray(h.compareModels) ? h.compareModels : [];
    const maxCompareModels = typeof h.COMPARE_MAX_MODELS !== "undefined" ? h.COMPARE_MAX_MODELS : 4;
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
    const footerProfileLabel = typeof h.formatHwProfileLabel === "function"
      ? h.formatHwProfileLabel((h.hwFitCache && h.hwFitCache.profile) || _activeHwProfile)
      : _activeHwProfile;
    const footerMemSummary = typeof h.formatLiveMemorySummary === "function"
      ? h.formatLiveMemorySummary()
      : "";
    fullMenuHtml += `
      <div class="cmd-hw-footer" id="cmd-hw-footer" role="group" aria-label="Hardware and Model Actions">
        <div class="cmd-hw-footer-status">
          <span>KV: ${h.escapeHtml(footerProfileLabel)}</span>
          <span>${h.escapeHtml(footerMemSummary)}</span>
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
        if (typeof h.openPresetEditorDrawer === "function") {
          h.openPresetEditorDrawer(null, { returnFocusEl: h.document.getElementById("custom-model-trigger") });
        }
      });
    }
    modelsColEl.querySelectorAll(".cmd-preset-edit-btn").forEach((editBtn) => {
      editBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const pid = editBtn.getAttribute("data-edit-preset-id");
        const targetPreset = presetsList.find((p) => p && p.id === pid);
        if (targetPreset && typeof h.openPresetEditorDrawer === "function") {
          h.openPresetEditorDrawer(targetPreset, { returnFocusEl: h.document.getElementById("custom-model-trigger") });
        }
      });
    });
    const cmpClearBtn = modelsColEl.querySelector("#cmd-compare-clear-btn");
    if (cmpClearBtn) {
      cmpClearBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof h.compareModels !== "undefined") {
          h.compareModels = [];
        }
        try { localStorage.setItem("hugur_compare_models", "[]"); } catch (_) {}
        if (typeof h.syncCompareModeUi === "function") {
          h.syncCompareModeUi();
        }
        populateModelSelectors(h.availableModels);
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
        if (typeof h.openMemoryOptimizerModal === "function") {
          h.openMemoryOptimizerModal();
        }
      });
    }
    const footerModelsBtn = modelsColEl.querySelector("#cmd-footer-models-btn");
    if (footerModelsBtn) {
      footerModelsBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu();
        if (typeof h.switchTab === "function") {
          h.switchTab("models");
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
      h.window.addEventListener("resize", () => {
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
  if (!hasSelected && h.headerModelSelect.options.length > 0) {
    h.headerModelSelect.options[0].selected = true;
    h.activeModel = h.headerModelSelect.options[0].value;
    activeDisplayLabel = h.headerModelSelect.options[0].textContent;
  }

  const activePresetForLabel = typeof h.getActivePresetObject === "function" ? h.getActivePresetObject() : null;
  if (activePresetForLabel) {
    const resolvedModelLabel = typeof h.getResolvedModelForPreset === "function"
      ? h.getResolvedModelForPreset(activePresetForLabel)
      : (activeDisplayLabel || currentVal || "auto");
    updateTriggerLabel(`${activePresetForLabel.name} · ${resolvedModelLabel}`);
  } else {
    updateTriggerLabel(activeDisplayLabel || currentVal || "Auto (Balanced Routing)");
  }
  if (typeof h.updateActivePresetBadge === "function") {
    h.updateActivePresetBadge();
  }
  if (typeof h.validateActivePresetResources === "function") {
    h.validateActivePresetResources();
  }
  h.updateChatPlaceholderForActiveModel();
  h.updateVirtualModelsBarActive(h.activeModel);
}

function syncActiveModelAcrossViews(modelName) {
  h.activeModel = modelName;
  if (Array.isArray(h.availableModels)) {
    h.availableModels.forEach((m) => {
      if (m && typeof m === "object") {
        m.is_active = typeof h.isSameModelTag === "function" ? h.isSameModelTag(m.name, modelName) : m.name === modelName;
      }
    });
  }
  if (h.headerModelSelect) {
    h.headerModelSelect.value = modelName;
  }
  if (typeof h.renderInstalledModels === "function" && h.installedModelsList && Array.isArray(h.availableModels)) {
    h.renderInstalledModels(h.availableModels);
  }
  if (typeof populateModelSelectors === "function") {
    populateModelSelectors(h.availableModels || []);
  }
  h.document.querySelectorAll(".phub-model-pill").forEach((pill) => {
    const isMatch = pill.getAttribute("data-model") === modelName;
    pill.classList.toggle("active", isMatch);
    pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
  });
}


let _latestMemoryStatus = null;
let _memOptTimer = null;
let _latestFitMatrixList = [];
let _latestFitMatrixByModel = {};
let _activeHwProfile = "auto_balanced";
let _hwProfileInitialized = false;
let _activeTriggerLabel = "Auto (Balanced Routing)";
let _memEjectInFlight = false;

function _formatMemGb(mb, decimals = 1) {
  return (Number(mb || 0) / 1024).toFixed(decimals);
}

const MEM_POLL_ACTIVE_MS = 5000;
let _pendingPreloadModel = null;
let _lastShownPreloadErrorTs = null;
let _memFastPollsRemaining = 0;

function modelNamesMatch(a, b) {
  const na = String(a || "").trim().toLowerCase();
  const nb = String(b || "").trim().toLowerCase();
  if (!na || !nb) return false;
  if (na === nb) return true;
  if (!na.includes(":") && `${na}:latest` === nb) return true;
  if (!nb.includes(":") && `${nb}:latest` === na) return true;
  return false;
}

function isLocalModelName(modelName) {
  const clean = String(modelName || "").trim();
  if (!clean) return false;
  const low = clean.toLowerCase();
  if (low === "auto" || low === "auto:fast" || low === "auto:smart" || low === "fusion") {
    return false;
  }
  const cloudProviders = h.window.__cloudProviders || [];
  for (const prov of cloudProviders) {
    if (Array.isArray(prov.models) && prov.models.some((m) => modelNamesMatch(m, clean))) {
      return false;
    }
  }
  const configuredCloud = h.window.__configuredCloudModels || [];
  if (configuredCloud.some((cm) => modelNamesMatch(cm.model_name, clean))) {
    return false;
  }
  return true;
}

function getNormalizedLoadedModels(memStatus) {
  if (!memStatus) return [];
  const src = Array.isArray(memStatus.ollama_models_detail) && memStatus.ollama_models_detail.length > 0
    ? memStatus.ollama_models_detail
    : (Array.isArray(memStatus.ollama_loaded_models) ? memStatus.ollama_loaded_models : []);
  return src
    .map((entry) => {
      if (typeof entry === "string") {
        return { name: entry, engine: "ollama", vram_mb: 0, size_mb: 0 };
      }
      if (entry && typeof entry === "object" && entry.name) {
        return {
          ...entry,
          engine: entry.engine || "ollama",
          vram_mb: Number(entry.vram_mb || 0),
        };
      }
      return null;
    })
    .filter(Boolean);
}

function getResidentModelEntry(modelName, memStatus) {
  if (!modelName || !memStatus) return null;
  const loaded = getNormalizedLoadedModels(memStatus);
  const hit = loaded.find((m) => modelNamesMatch(m.name, modelName));
  if (hit) return hit;
  if (memStatus.llama_running) {
    const low = String(modelName).toLowerCase();
    if (low.includes("ternary-bonsai") || low.endsWith(".gguf")) {
      return { name: modelName, engine: "llama.cpp", vram_mb: Number(memStatus.vram_used_mb || 0), size_mb: 0 };
    }
  }
  return null;
}

function hasAnyResidentLocalModel(memStatus) {
  if (!memStatus) return false;
  return getNormalizedLoadedModels(memStatus).length > 0 || Boolean(memStatus.llama_running);
}

function getResidencySignature(memStatus) {
  if (!memStatus) return "";
  const names = getNormalizedLoadedModels(memStatus)
    .map((m) => `${m.name}:${Number(m.vram_mb || 0).toFixed(0)}`)
    .sort()
    .join(",");
  return `${names}|llama:${memStatus.llama_running ? 1 : 0}|load:${memStatus.loading_model || ""}`;
}

function updateModelTriggerStatusBadge() {
  const badge = h.document.getElementById("cmd-model-status-badge");
  if (!badge) return;

  const current = h.activeModel || (h.headerModelSelect ? h.headerModelSelect.value : "");
  if (!isLocalModelName(current)) {
    badge.classList.add("hidden");
    badge.classList.remove("is-loaded", "is-loading", "is-standby", "is-error");
    return;
  }

  const loadingName = (_latestMemoryStatus && _latestMemoryStatus.loading_model) || _pendingPreloadModel;
  const isLoading = Boolean(loadingName && modelNamesMatch(loadingName, current));
  const preloadErr = _latestMemoryStatus && _latestMemoryStatus.preload_error && typeof _latestMemoryStatus.preload_error === "object"
    ? _latestMemoryStatus.preload_error
    : null;
  const hasPreloadError = Boolean(preloadErr && preloadErr.model && modelNamesMatch(preloadErr.model, current));
  const isLoaded = Boolean(getResidentModelEntry(current, _latestMemoryStatus));

  badge.classList.remove("hidden", "is-loaded", "is-loading", "is-standby", "is-error");
  if (isLoading) {
    badge.textContent = "Loading";
    badge.classList.add("is-loading");
    badge.title = `Warming ${current} weights into memory...`;
  } else if (hasPreloadError) {
    badge.textContent = "Load Failed";
    badge.classList.add("is-error");
    badge.title = preloadErr.message || `Failed to load ${current}`;
  } else if (isLoaded) {
    badge.textContent = "Loaded";
    badge.classList.add("is-loaded");
    badge.title = `${current} is resident in GPU/RAM memory`;
  } else {
    badge.textContent = "Standby";
    badge.classList.add("is-standby");
    badge.title = `${current} is installed on disk (not loaded in VRAM)`;
  }
}

async function retryPreloadModel(modelName, triggerBtn = null) {
  const target = String(modelName || h.activeModel || "").trim();
  if (!target) return;
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Retrying...";
  }
  _pendingPreloadModel = target;
  if (_latestMemoryStatus && typeof _latestMemoryStatus === "object") {
    _latestMemoryStatus = { ..._latestMemoryStatus, preload_error: null, loading_model: target };
  }
  updateModelTriggerStatusBadge();
  if (_latestMemoryStatus) {
    renderUnifiedMemoryPane(_latestMemoryStatus);
  }
  try {
    const res = await h.fetch(`${h.API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: target, preload: true }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    if (data.preloading) {
      _pendingPreloadModel = data.loading_model || target;
      updateModelTriggerStatusBadge();
      triggerActiveMemoryPolling(true);
      h.showToast(`Retrying load for ${target}...`, "info", "Preloading Model");
    } else {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
    }
  } catch (err) {
    _pendingPreloadModel = null;
    updateModelTriggerStatusBadge();
    h.showToast(`Failed to retry loading ${target}: ${err.message}`, "error", "Retry Failed");
    await refreshMemoryOptimizerPill(false);
  } finally {
    if (triggerBtn && h.document.body.contains(triggerBtn)) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = "Retry Load";
    }
  }
}

function formatFitModeInfo(fitMode) {
  const mode = String(fitMode || "").toUpperCase();
  if (mode === "GPU_FULL") return { label: "GPU Full", cssClass: "fit-gpu fit-gpu-full" };
  if (mode === "GPU_PARTIAL" || mode === "HYBRID_GPU_RAM_OFFLOAD") return { label: "Hybrid Split", cssClass: "fit-hybrid" };
  if (mode === "CPU_RAM_ONLY") return { label: "CPU Only", cssClass: "fit-hybrid" };
  if (mode === "LOW_HEADROOM_WARN") return { label: "Low Headroom", cssClass: "fit-warn fit-low-headroom" };
  if (mode === "INVALID_GGUF") return { label: "Invalid GGUF", cssClass: "fit-warn fit-low-headroom" };
  return { label: "Checking Fit", cssClass: "fit-hybrid" };
}

function formatLoadSettingsFitMode(fitMode, spillRisk = false) {
  const mode = String(fitMode || "").toUpperCase();
  const base = formatFitModeInfo(mode);
  if (mode === "GPU_FULL") {
    return spillRisk
      ? { label: "Fits in GPU memory (spillover risk)", statusClass: "fit-warn", shortLabel: base.label }
      : { label: "Fits in GPU memory", statusClass: "fit-ok", shortLabel: base.label };
  }
  if (mode === "GPU_PARTIAL" || mode === "HYBRID_GPU_RAM_OFFLOAD") {
    return spillRisk
      ? { label: "Split across GPU and RAM (spillover risk)", statusClass: "fit-warn", shortLabel: base.label }
      : { label: "Split across GPU and RAM", statusClass: "fit-warn", shortLabel: base.label };
  }
  if (mode === "CPU_RAM_ONLY") {
    return { label: "CPU memory only", statusClass: "fit-warn", shortLabel: base.label };
  }
  if (mode === "LOW_HEADROOM_WARN") {
    return { label: "Low memory headroom", statusClass: "fit-danger", shortLabel: base.label };
  }
  if (mode === "INVALID_GGUF") {
    return { label: "Unreadable model file", statusClass: "fit-danger", shortLabel: base.label };
  }
  return { label: "Checking memory fit...", statusClass: "fit-neutral", shortLabel: base.label };
}

function formatPopoverCtxTokens(ctxSize) {
  const n = Number(ctxSize || 0);
  if (!n || Number.isNaN(n)) return "?";
  if (n >= 1024) return `${Math.round(n / 1024)}k`;
  return String(n);
}

function syncHardwareProfileSelects(profileVal) {
  if (!profileVal) return;
  const popSel = h.document.getElementById("popover-hw-profile");
  if (popSel && popSel.value !== profileVal) popSel.value = profileVal;
  const setSel = h.document.getElementById("setting-hw-profile");
  if (setSel && setSel.value !== profileVal) setSel.value = profileVal;
}

function applyFitMatrixRows(rows) {
  _latestFitMatrixList = Array.isArray(rows) ? rows : [];
  const nextMap = {};
  _latestFitMatrixList.forEach((row) => {
    const key = row && (row.model || row.model_id || row.name);
    if (key) nextMap[key] = row;
  });
  _latestFitMatrixByModel = nextMap;
  updateUnifiedHeaderTrigger();
  if (Array.isArray(h.availableModels) && h.availableModels.length > 0) {
    populateModelSelectors(h.availableModels);
  }
  if (_latestMemoryStatus) {
    renderUnifiedMemoryPane(_latestMemoryStatus);
  }
}

function updateUnifiedHeaderTrigger() {
  const trigger = h.document.getElementById("custom-model-trigger");
  const lblEl = h.document.getElementById("cmd-trigger-text");
  const fitSep = h.document.getElementById("cmd-trigger-fit-sep");
  const fitEl = h.document.getElementById("cmd-trigger-fit");
  const memEl = h.document.getElementById("cmd-trigger-mem");
  const warnEl = h.document.getElementById("cmd-trigger-warn");
  const barFill = h.document.getElementById("header-vram-bar-fill");

  let displayName = _activeTriggerLabel || h.activeModel || "Auto (Balanced Routing)";
  const isCompareActive = typeof h.compareMode !== "undefined" && Boolean(h.compareMode);
  const activeCompareModels = typeof h.compareModels !== "undefined" && Array.isArray(h.compareModels) ? h.compareModels : [];
  if (isCompareActive) {
    if (activeCompareModels.length >= 2) {
      const head = activeCompareModels.slice(0, 2).join(" + ");
      displayName = activeCompareModels.length > 2 ? `${head} (+${activeCompareModels.length - 2})` : head;
    } else if (activeCompareModels.length === 1) {
      displayName = `${activeCompareModels[0]} + pick 1 more`;
    } else {
      displayName = "Select 2–4 models...";
    }
  }
  if (lblEl) {
    lblEl.textContent = displayName;
    lblEl.setAttribute("title", displayName);
  }

  const activeFit = _latestFitMatrixByModel[h.activeModel] || null;
  if (fitEl && fitSep) {
    if (activeFit) {
      const fmt = formatFitModeInfo(activeFit.fit_mode);
      fitEl.textContent = fmt.label;
      fitEl.className = `cmd-trigger-fit ${fmt.cssClass}`;
      fitEl.classList.remove("hidden");
      fitSep.classList.remove("hidden");
    } else {
      fitEl.textContent = "";
      fitEl.classList.add("hidden");
      fitSep.classList.add("hidden");
    }
  }

  if (memEl && _latestMemoryStatus) {
    const availMb = Number(_latestMemoryStatus.avail_ram_mb || 0);
    const totalRamMb = Number(_latestMemoryStatus.total_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const vramTotalMb = _latestMemoryStatus.vram_total_mb != null
      ? Number(_latestMemoryStatus.vram_total_mb)
      : (_latestMemoryStatus.vram_mb != null ? Number(_latestMemoryStatus.vram_mb) : 0);
    const hasVram = Number.isFinite(vramTotalMb) && vramTotalMb > 0;
    const vramUsedMb = _latestMemoryStatus.vram_used_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_used_mb))
      ? Number(_latestMemoryStatus.vram_used_mb)
      : null;
    const vramFreeMb = _latestMemoryStatus.vram_free_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_free_mb))
      ? Number(_latestMemoryStatus.vram_free_mb)
      : (hasVram && vramUsedMb != null ? Math.max(0, vramTotalMb - vramUsedMb) : null);

    let vramStr = "CPU";
    let pct = 0;
    if (hasVram && vramUsedMb != null) {
      vramStr = `${_formatMemGb(vramUsedMb, 1)}/${_formatMemGb(vramTotalMb, 1)}G VRAM`;
      pct = Math.max(0, Math.min(100, (vramUsedMb / vramTotalMb) * 100));
    } else if (hasVram) {
      vramStr = `${_formatMemGb(vramTotalMb, 1)}G VRAM`;
      pct = 0;
    } else if (vramUsedMb != null && vramUsedMb > 0) {
      vramStr = `${_formatMemGb(vramUsedMb, 1)}G VRAM`;
      pct = totalRamMb > 0 ? Math.max(8, Math.min(100, (vramUsedMb / totalRamMb) * 100)) : 40;
    } else if (totalRamMb > 0) {
      const usedRamMb = Math.max(0, totalRamMb - availMb);
      pct = Math.max(0, Math.min(100, (usedRamMb / totalRamMb) * 100));
    }
    memEl.textContent = `${availGb}G RAM · ${vramStr}`;
    const vramTight = hasVram && vramFreeMb != null && (vramFreeMb < 1024 || (vramFreeMb / vramTotalMb) < 0.15);
    const isMemLow = Boolean(availMb < 1500 || vramTight);
    const isVramCrit = Boolean(hasVram && pct >= 95);
    const isVramWarn = Boolean(hasVram && pct >= 80 && pct < 95);
    if (trigger) {
      trigger.classList.toggle("mem-low", isMemLow);
    }
    if (barFill) {
      barFill.style.width = `${pct.toFixed(0)}%`;
      barFill.classList.toggle("vram-crit", isVramCrit);
      barFill.classList.toggle("vram-warn", isVramWarn);
    }
    if (warnEl) {
      warnEl.classList.remove("is-crit");
      warnEl.textContent = "";
      if (isVramCrit || isVramWarn || isMemLow) {
        const shortText = isVramCrit ? "\u26a0 Crit" : (isVramWarn ? "\u26a0 High" : "\u26a0 Low");
        const detailText = isVramCrit ? "ical VRAM" : (isVramWarn ? " VRAM" : " memory");
        warnEl.appendChild(h.document.createTextNode(shortText));
        const detailSpan = h.document.createElement("span");
        detailSpan.className = "cmd-trigger-warn-detail";
        detailSpan.textContent = detailText;
        warnEl.appendChild(detailSpan);
        if (isVramCrit) {
          warnEl.classList.add("is-crit");
        }
        warnEl.classList.remove("hidden");
      } else {
        warnEl.classList.add("hidden");
      }
    }
  }

  updateModelTriggerStatusBadge();

  if (trigger) {
    const ariaParts = [`Model: ${displayName}`];
    const statusBadge = h.document.getElementById("cmd-model-status-badge");
    if (statusBadge && !statusBadge.classList.contains("hidden") && statusBadge.textContent.trim()) {
      ariaParts.push(statusBadge.textContent.trim());
    }
    if (memEl && memEl.textContent.trim()) {
      ariaParts.push(memEl.textContent.trim());
    }
    const warningLabels = [];
    if (barFill && barFill.classList.contains("vram-crit")) {
      warningLabels.push("Critical VRAM");
    } else if (barFill && barFill.classList.contains("vram-warn")) {
      warningLabels.push("High VRAM");
    }
    if (trigger.classList.contains("mem-low")) {
      warningLabels.push("Low memory");
    }
    if (warningLabels.length > 0) {
      ariaParts.push(`Warning: ${warningLabels.join(", ")}`);
    }
    trigger.setAttribute("aria-label", ariaParts.join(" · "));
  }
}

function renderUnifiedMemoryPane(data) {
  if (!data) return;
  const ramValEl = h.document.getElementById("popover-mem-ram-val");
  const ramBadgeEl = h.document.getElementById("popover-mem-ram-badge");
  const vramValEl = h.document.getElementById("popover-mem-vram-val");
  const vramBadgeEl = h.document.getElementById("popover-mem-vram-badge");
  const enginesValEl = h.document.getElementById("popover-mem-engines-val");
  const appsWrapEl = h.document.getElementById("popover-mem-apps-wrap");
  const appsListEl = h.document.getElementById("popover-mem-apps-list");
  const advEl = h.document.getElementById("popover-mem-advisory");

  const availMb = Number(data.avail_ram_mb || 0);
  const totalGb = (Number(data.total_ram_mb || 0) / 1024).toFixed(1);
  const availGb = (availMb / 1024).toFixed(1);
  const ramState = availMb >= 2048 ? { text: "Healthy", cls: "healthy" } : (availMb >= 1024 ? { text: "Tight", cls: "warning" } : { text: "Critical", cls: "error" });

  if (ramValEl) ramValEl.textContent = `${availGb} GB free / ${totalGb} GB`;
  if (ramBadgeEl) {
    ramBadgeEl.textContent = ramState.text;
    ramBadgeEl.className = `cmd-mem-badge ${ramState.cls}`;
  }

  const totalVramMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : Number(data.vram_mb || 0);
  const hasVram = Number.isFinite(totalVramMb) && totalVramMb > 0;
  const vramUsedMb = data.vram_used_mb != null && Number.isFinite(Number(data.vram_used_mb)) ? Number(data.vram_used_mb) : null;
  const sampleFit = _latestFitMatrixList.length > 0 ? _latestFitMatrixList[0] : null;
  const freeVramMb = data.vram_free_mb != null && Number.isFinite(Number(data.vram_free_mb))
    ? Number(data.vram_free_mb)
    : (hasVram && vramUsedMb != null
      ? Math.max(0, totalVramMb - vramUsedMb)
      : (sampleFit && sampleFit.vram_free_mb != null ? Number(sampleFit.vram_free_mb) : null));
  if (vramValEl) {
    if (hasVram && vramUsedMb != null) {
      vramValEl.textContent = `${_formatMemGb(vramUsedMb, 1)} / ${_formatMemGb(totalVramMb, 1)} GB used (${_formatMemGb(freeVramMb, 1)} GB free)`;
    } else if (hasVram && freeVramMb != null && freeVramMb >= 0) {
      vramValEl.textContent = `${(freeVramMb / 1024).toFixed(1)} GB free / ${(totalVramMb / 1024).toFixed(1)} GB`;
    } else if (hasVram) {
      vramValEl.textContent = `${(totalVramMb / 1024).toFixed(1)} GB dedicated`;
    } else {
      vramValEl.textContent = "Shared / CPU (Vulkan)";
    }
  }
  if (vramBadgeEl) {
    const vramTight = hasVram && freeVramMb != null && (freeVramMb < 1024 || (freeVramMb / totalVramMb) < 0.15);
    vramBadgeEl.textContent = hasVram ? (vramTight ? "Tight" : "Ready") : "CPU";
    vramBadgeEl.className = `cmd-mem-badge ${vramTight ? "warning" : "healthy"}`;
  }

  if (enginesValEl) {
    const engines = Array.isArray(data.active_engines) ? data.active_engines : [];
    enginesValEl.textContent = engines.length > 0 ? engines.join(", ") : "Idle (none resident)";
  }

  renderResidentModelsList(data);

  const topApps = Array.isArray(data.top_external_apps) ? data.top_external_apps : [];
  if (appsWrapEl && appsListEl) {
    if (topApps.length > 0) {
      appsWrapEl.classList.remove("hidden");
      appsListEl.textContent = topApps
        .map((a) => `${String(a.name || "app")}: ${Number(a.ram_mb || 0).toFixed(0)} MB`)
        .join(" | ");
    } else {
      appsWrapEl.classList.add("hidden");
      appsListEl.textContent = "";
    }
  }

  syncHardwareProfileSelects(_activeHwProfile);

  if (advEl) {
    const preloadErr = data.preload_error && typeof data.preload_error === "object" && data.preload_error.message
      ? data.preload_error
      : null;
    if (preloadErr) {
      advEl.textContent = "";
      advEl.className = "cmd-mem-advisory error";
      const bodyEl = h.document.createElement("div");
      bodyEl.className = "cmd-mem-advisory-body";

      const iconSvg = h.document.createElementNS("http://www.w3.org/2000/svg", "svg");
      iconSvg.setAttribute("class", "cmd-mem-advisory-icon");
      iconSvg.setAttribute("viewBox", "0 0 24 24");
      iconSvg.setAttribute("width", "15");
      iconSvg.setAttribute("height", "15");
      iconSvg.setAttribute("fill", "none");
      iconSvg.setAttribute("stroke", "currentColor");
      iconSvg.setAttribute("stroke-width", "2");
      iconSvg.setAttribute("aria-hidden", "true");
      const circle = h.document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", "12");
      circle.setAttribute("cy", "12");
      circle.setAttribute("r", "10");
      const line1 = h.document.createElementNS("http://www.w3.org/2000/svg", "line");
      line1.setAttribute("x1", "12");
      line1.setAttribute("y1", "8");
      line1.setAttribute("x2", "12");
      line1.setAttribute("y2", "12");
      const line2 = h.document.createElementNS("http://www.w3.org/2000/svg", "line");
      line2.setAttribute("x1", "12");
      line2.setAttribute("y1", "16");
      line2.setAttribute("x2", "12.01");
      line2.setAttribute("y2", "16");
      iconSvg.appendChild(circle);
      iconSvg.appendChild(line1);
      iconSvg.appendChild(line2);

      const textEl = h.document.createElement("span");
      textEl.className = "cmd-mem-advisory-text";
      const errModel = String(preloadErr.model || h.activeModel || "local model");
      textEl.textContent = `Preload failed for ${errModel}: ${String(preloadErr.message)}`;

      bodyEl.appendChild(iconSvg);
      bodyEl.appendChild(textEl);

      const retryBtn = h.document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "cmd-mem-retry-btn";
      retryBtn.id = "btn-popover-retry-load";
      retryBtn.textContent = "Retry Load";
      retryBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        retryPreloadModel(errModel, retryBtn);
      });

      advEl.appendChild(bodyEl);
      advEl.appendChild(retryBtn);
    } else if (data.freed_mb && Number(data.freed_mb) > 0) {
      const actionsTxt = Array.isArray(data.actions) && data.actions.length ? ` · ${data.actions.join(" · ")}` : "";
      advEl.textContent = `Reclaimed ${data.freed_mb} MB RAM${actionsTxt}`;
      advEl.className = `cmd-mem-advisory${availMb < 1500 ? " warn" : ""}`;
    } else if (data.advisory) {
      advEl.textContent = data.advisory;
      advEl.className = "cmd-mem-advisory warn";
    } else if (availMb > 0 && availMb < 1500) {
      advEl.textContent = "Low free RAM detected. Click Optimize & Free Memory before loading large models.";
      advEl.className = "cmd-mem-advisory warn";
    } else {
      advEl.textContent = "";
      advEl.className = "cmd-mem-advisory hidden";
    }
  }
}

function applyMemoryStatusPayload(data) {
  if (!data || !data.success) return null;
  const prevSig = getResidencySignature(_latestMemoryStatus);
  _latestMemoryStatus = data;
  if (h.hwFitCache) {
    h.hwFitCache.memoryStatus = data;
  }

  if (data.loading_model) {
    _pendingPreloadModel = data.loading_model;
  } else if (Object.prototype.hasOwnProperty.call(data, "loading_model") && _pendingPreloadModel) {
    _pendingPreloadModel = null;
  }

  const preloadErr = data.preload_error && typeof data.preload_error === "object" ? data.preload_error : null;
  if (preloadErr && preloadErr.timestamp && preloadErr.timestamp !== _lastShownPreloadErrorTs) {
    _lastShownPreloadErrorTs = preloadErr.timestamp;
    const errModel = preloadErr.model || h.activeModel || "local model";
    const errMsg = preloadErr.message || "Could not warm model into memory.";
    if (typeof h.showToast === "function") {
      h.showToast(`Preload failed for ${errModel}: ${errMsg}`, "error", "Model Load Failed");
    }
  }
  updateUnifiedHeaderTrigger();
  renderUnifiedMemoryPane(data);
  if (typeof h.renderRuntimeTelemetry === "function") {
    h.renderRuntimeTelemetry(data);
  }

  const ejectBtn = h.document.getElementById("btn-header-eject-model");
  const anyResident = hasAnyResidentLocalModel(data);
  if (ejectBtn) {
    const wasFocused = typeof h.document !== "undefined" && h.document.activeElement === ejectBtn;
    ejectBtn.classList.toggle("hidden", !anyResident);
    if (anyResident) {
      const loadedNames = getNormalizedLoadedModels(data).map((m) => m.name);
      if (data.llama_running) loadedNames.push("llama.cpp");
      ejectBtn.title = `Unload resident model(s): ${loadedNames.join(", ")}`;
    } else if (wasFocused && typeof h.DisclosureOverlayController !== "undefined") {
      h.DisclosureOverlayController.recoverFocus({
        fallbacks: ["#custom-model-trigger", "#chat-input"],
        force: true,
      });
    }
  }

  const nextSig = getResidencySignature(data);
  if (
    prevSig !== nextSig &&
    typeof h.renderInstalledModels === "function" &&
    Array.isArray(h.availableModels) &&
    h.availableModels.length > 0
  ) {
    h.renderInstalledModels(h.availableModels);
  }
  // Coexistence hook: if a legacy or workbench #header-memory-pill is mounted, keep it in sync
  const legacyPill = h.document.getElementById("header-memory-pill");
  const legacyPillText = h.document.getElementById("header-memory-text");
  if (legacyPill || legacyPillText) {
    const availMb = Number(data.avail_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const vramTotalMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : Number(data.vram_mb || 0);
    const vramUsedMb = data.vram_used_mb != null && Number.isFinite(Number(data.vram_used_mb)) ? Number(data.vram_used_mb) : null;
    const vramGb = vramTotalMb > 0
      ? (vramUsedMb != null ? `${_formatMemGb(vramUsedMb, 1)}/${_formatMemGb(vramTotalMb, 1)}G` : `${_formatMemGb(vramTotalMb, 1)}G`)
      : "CPU";
    if (legacyPillText) legacyPillText.textContent = `RAM ${availGb}G · ${vramGb}`;
    if (legacyPill) legacyPill.classList.toggle("mem-low", availMb < 1500);
  }
  if (typeof h.window.__hugurOnMemoryStatus === "function") {
    try {
      h.window.__hugurOnMemoryStatus(data);
    } catch (_) {}
  }
  const footerStatus = h.document.querySelector("#cmd-hw-footer .cmd-hw-footer-status span:last-child");
  if (footerStatus && typeof h.formatLiveMemorySummary === "function") {
    footerStatus.textContent = h.formatLiveMemorySummary();
  }
  return data;
}

function scheduleNextMemoryPoll() {
  if (_memOptTimer) {
    clearTimeout(_memOptTimer);
    _memOptTimer = null;
  }
  const isActiveTransition = Boolean(
    _memEjectInFlight ||
    _pendingPreloadModel ||
    (_latestMemoryStatus && _latestMemoryStatus.loading_model) ||
    _memFastPollsRemaining > 0
  );
  if (!isActiveTransition) return;
  _memOptTimer = setTimeout(async () => {
    if (_memFastPollsRemaining > 0) _memFastPollsRemaining -= 1;
    if (typeof h.isAppWindowHidden === "function" && h.isAppWindowHidden()) {
      scheduleNextMemoryPoll();
      return;
    }
    await refreshMemoryOptimizerPill(false);
    scheduleNextMemoryPoll();
  }, MEM_POLL_ACTIVE_MS);
}

function triggerActiveMemoryPolling(immediate = false) {
  _memFastPollsRemaining = Math.max(_memFastPollsRemaining, 2);
  if (immediate) {
    refreshMemoryOptimizerPill(false).finally(() => scheduleNextMemoryPoll());
  } else {
    scheduleNextMemoryPoll();
  }
}

function renderUnifiedMemoryUnavailable() {
  const ramValEl = h.document.getElementById("popover-mem-ram-val");
  const ramBadgeEl = h.document.getElementById("popover-mem-ram-badge");
  const vramValEl = h.document.getElementById("popover-mem-vram-val");
  const vramBadgeEl = h.document.getElementById("popover-mem-vram-badge");
  const memEl = h.document.getElementById("cmd-trigger-mem");
  if (ramValEl && ramValEl.textContent === "Checking RAM...") {
    ramValEl.textContent = "Unavailable (bridge offline)";
  }
  if (ramBadgeEl && ramBadgeEl.textContent === "--") {
    ramBadgeEl.textContent = "Offline";
    ramBadgeEl.className = "cmd-mem-badge warning";
  }
  if (vramValEl && vramValEl.textContent === "Checking VRAM...") {
    vramValEl.textContent = "Unavailable";
  }
  if (vramBadgeEl && vramBadgeEl.textContent === "--") {
    vramBadgeEl.textContent = "--";
    vramBadgeEl.className = "cmd-mem-badge";
  }
  if (memEl && !_latestMemoryStatus) {
    memEl.textContent = "RAM --";
  }
}

async function pollHeaderMemoryStatus() {
  return refreshMemoryOptimizerPill(false);
}

async function refreshModelFitMatrix(profileOverride = null) {
  try {
    let prof = profileOverride || _activeHwProfile || "auto_balanced";
    if (!profileOverride && !_hwProfileInitialized) {
      try {
        const dRes = await h.fetch(`${h.API_BASE}/api/hardware/deep_status`);
        const dJson = await dRes.json();
        if (dJson && dJson.profile) {
          prof = dJson.profile;
          _activeHwProfile = prof;
        }
      } catch (_) {}
      _hwProfileInitialized = true;
      syncHardwareProfileSelects(prof);
    }
    const res = await h.fetch(`${h.API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(prof)}`);
    const data = await res.json();
    if (!data || !data.success) return null;
    if (data.profile) {
      _activeHwProfile = data.profile;
      syncHardwareProfileSelects(data.profile);
    }
    applyFitMatrixRows(data.matrix || []);
    return data;
  } catch (_) {
    return null;
  }
}

async function refreshMemoryOptimizerPill(includeApps = false) {
  if (
    !includeApps
    && h._runtimeSseConnected
    && h._lastRuntimeSnapshot
  ) {
    return h._lastRuntimeSnapshot;
  }
  try {
    const res = await h.fetch(`${h.API_BASE}/api/system/memory_status${includeApps ? "?apps=1" : ""}`);
    const data = await res.json();
    const applied = applyMemoryStatusPayload(data);
    if (!applied && !_latestMemoryStatus) {
      renderUnifiedMemoryUnavailable();
    }
    return applied;
  } catch (_) {
    if (!_latestMemoryStatus) {
      renderUnifiedMemoryUnavailable();
    }
    return null;
  }
}

function renderResidentModelsList(data) {
  const listEl = h.document.getElementById("mem-pop-engines-list");
  const ejectAllBtn = h.document.getElementById("btn-eject-all-models");
  if (!data) return;

  let resident = Array.isArray(data.resident_models) ? data.resident_models : null;
  if (!resident) {
    resident = [];
    const olList = Array.isArray(data.ollama_loaded_models) ? data.ollama_loaded_models : [];
    for (const mName of olList) {
      resident.push({ name: String(mName), engine: "ollama", vram_mb: null, size_mb: null, status: "resident" });
    }
    if (data.llama_running) {
      resident.push({ name: "llama.cpp (Bonsai 2.5)", engine: "llama.cpp", vram_mb: null, size_mb: null, status: "running" });
    }
  }

  if (listEl) {
    const prevBtns = Array.from(listEl.querySelectorAll(".mem-pop-eject-btn"));
    const activeEl = typeof h.document !== "undefined" ? h.document.activeElement : null;
    const hadFocusInList = Boolean(activeEl && listEl.contains(activeEl));
    const prevIdx = hadFocusInList ? prevBtns.indexOf(activeEl) : -1;

    listEl.textContent = "";
    for (const item of resident) {
      const eng = String(item.engine || "ollama").toLowerCase();
      const rawName = String(item.name || "").trim();
      if (!rawName) continue;

      const row = h.document.createElement("div");
      row.className = "mem-pop-engine-row";

      const info = h.document.createElement("div");
      info.className = "mem-pop-engine-info";

      const nameEl = h.document.createElement("div");
      nameEl.className = "mem-pop-engine-name";
      nameEl.textContent = eng === "ollama" ? `${rawName} (Ollama)` : rawName;
      nameEl.title = nameEl.textContent;

      const metaEl = h.document.createElement("div");
      metaEl.className = "mem-pop-engine-meta";
      if (eng === "ollama") {
        const mVram = Number(item.vram_mb || 0);
        const mSize = Number(item.size_mb || 0);
        if (mVram >= 1024) {
          metaEl.textContent = `${_formatMemGb(mVram, 1)} GB VRAM`;
        } else if (mVram > 0) {
          metaEl.textContent = `${Math.round(mVram)} MB VRAM`;
        } else if (mSize >= 1024) {
          metaEl.textContent = `${_formatMemGb(mSize, 1)} GB RAM`;
        } else if (mSize > 0) {
          metaEl.textContent = `${Math.round(mSize)} MB RAM`;
        } else {
          metaEl.textContent = "Resident";
        }
      } else {
        metaEl.textContent = item.status === "running" ? "Active sidecar" : "Idle";
      }

      info.appendChild(nameEl);
      info.appendChild(metaEl);

      const btn = h.document.createElement("button");
      btn.type = "button";
      btn.className = "mem-pop-eject-btn";
      btn.textContent = eng === "llama.cpp" ? "Stop" : "Eject";
      btn.disabled = _memEjectInFlight;
      btn.setAttribute("data-eject-engine", eng);
      btn.setAttribute("data-eject-model", rawName);
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        ejectResidentModel({ model: rawName, engine: eng, ejectAll: false, triggerBtn: btn });
      });

      row.appendChild(info);
      row.appendChild(btn);
      listEl.appendChild(row);
    }

    if (hadFocusInList && typeof h.DisclosureOverlayController !== "undefined") {
      h.DisclosureOverlayController.recoverFocus({
        container: listEl,
        itemSelector: ".mem-pop-eject-btn:not([disabled])",
        previousIndex: prevIdx >= 0 ? prevIdx : 0,
        fallbacks: ["#btn-popover-optimize-mem", "#popover-hw-profile", "#custom-model-trigger"],
        force: true,
      });
    }
  }

  if (ejectAllBtn) {
    ejectAllBtn.disabled = _memEjectInFlight || resident.length === 0;
  }
}

async function ejectResidentModel({ model = "", engine = "ollama", ejectAll = false, triggerBtn = null } = {}) {
  if (_memEjectInFlight) return;
  _memEjectInFlight = true;
  const ejectAllBtn = h.document.getElementById("btn-eject-all-models");
  const headerEjectBtn = h.document.getElementById("btn-header-eject-model");
  const listEl = h.document.getElementById("mem-pop-engines-list");
  const activeBefore = typeof h.document !== "undefined" ? h.document.activeElement : null;
  const triggerWasHeaderEject = Boolean(
    triggerBtn === headerEjectBtn || activeBefore === headerEjectBtn
  );
  const prevListBtns = listEl ? Array.from(listEl.querySelectorAll(".mem-pop-eject-btn")) : [];
  const triggerListIdx = triggerBtn ? prevListBtns.indexOf(triggerBtn) : (activeBefore ? prevListBtns.indexOf(activeBefore) : -1);
  const triggerHadFocus = Boolean(
    triggerBtn && (activeBefore === triggerBtn || (listEl && activeBefore && listEl.contains(activeBefore)))
  ) || Boolean(ejectAll && activeBefore === ejectAllBtn) || triggerWasHeaderEject;

  const triggerLabelEl = triggerBtn ? (triggerBtn.querySelector("span") || triggerBtn) : null;
  const prevLabel = triggerLabelEl ? triggerLabelEl.textContent : "";

  if (triggerBtn) {
    triggerBtn.disabled = true;
    if (triggerLabelEl) {
      triggerLabelEl.textContent = engine === "llama.cpp" ? "Stopping..." : "Ejecting...";
    }
  }
  if (ejectAllBtn) {
    ejectAllBtn.disabled = true;
    if (ejectAll) ejectAllBtn.textContent = "Ejecting...";
  }

  try {
    const res = await h.fetch(`${h.API_BASE}/api/models/eject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: ejectAll ? "" : model,
        engine: ejectAll ? "ollama" : engine,
        eject_all: Boolean(ejectAll),
      }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    if (data.status && typeof data.status === "object") {
      applyMemoryStatusPayload({ success: true, ...data.status });
    } else {
      await refreshMemoryOptimizerPill(false);
    }
    const evictedModels = Array.isArray(data.evicted_models)
      ? data.evicted_models
      : (Array.isArray(data.evicted) ? data.evicted : []);
    const stoppedLlama = Boolean(data.stopped_llama);
    const evictedCount = typeof data.evicted_count === "number"
      ? data.evicted_count
      : (evictedModels.length + (stoppedLlama ? 1 : 0));
    const nothingEvicted = typeof data.nothing_evicted === "boolean"
      ? data.nothing_evicted
      : evictedCount === 0;

    if (nothingEvicted) {
      if (ejectAll) {
        h.showToast("No resident local models were loaded in memory.", "info", "Nothing to Eject");
      } else if (engine === "llama.cpp") {
        h.showToast("llama.cpp sidecar was not running.", "info", "Nothing to Stop");
      } else {
        h.showToast(`${model || "Model"} was not resident in memory.`, "info", "Not Loaded");
      }
    } else if (ejectAll) {
      h.showToast("Ejected all resident local models.", "success", "VRAM Cleared");
    } else if (engine === "llama.cpp") {
      h.showToast("Stopped llama.cpp sidecar.", "success", "Engine Stopped");
    } else {
      h.showToast(`Ejected ${evictedModels[0] || model} from memory.`, "success", "Model Ejected");
    }
  } catch (err) {
    h.showToast(`Failed to eject model: ${err.message}`, "error");
    await refreshMemoryOptimizerPill(false);
  } finally {
    _memEjectInFlight = false;
    if (triggerBtn && h.document.body.contains(triggerBtn)) {
      triggerBtn.disabled = false;
      if (triggerLabelEl) triggerLabelEl.textContent = prevLabel;
    }
    if (ejectAllBtn) {
      ejectAllBtn.textContent = "Eject All";
    }
    if (_latestMemoryStatus) {
      renderResidentModelsList(_latestMemoryStatus);
    }
    if (triggerHadFocus && typeof h.DisclosureOverlayController !== "undefined") {
      if (triggerWasHeaderEject && headerEjectBtn && headerEjectBtn.classList.contains("hidden")) {
        h.DisclosureOverlayController.recoverFocus({
          fallbacks: ["#custom-model-trigger", "#chat-input"],
          force: true,
        });
      } else {
        h.DisclosureOverlayController.recoverFocus({
          container: listEl,
          itemSelector: ".mem-pop-eject-btn:not([disabled])",
          previousIndex: triggerListIdx >= 0 ? triggerListIdx : 0,
          fallbacks: ["#btn-popover-optimize-mem", "#popover-hw-profile", "#custom-model-trigger", "#chat-input"],
        });
      }
    }
    triggerActiveMemoryPolling(false);
  }
}

async function applyHardwareResourceProfile(nextProf, source = "popover") {
  if (!nextProf) return;
  try {
    const r = await h.fetch(`${h.API_BASE}/api/hardware/tune_profile`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: nextProf }),
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || "Profile update failed");
    _activeHwProfile = j.profile || nextProf;
    _hwProfileInitialized = true;
    syncHardwareProfileSelects(_activeHwProfile);
    await refreshModelFitMatrix(_activeHwProfile);
    if (typeof h.window.__refreshSettingsInlineMatrix === "function") {
      await h.window.__refreshSettingsInlineMatrix(_activeHwProfile);
    }
    h.showToast(`KV & Context Profile set to ${_activeHwProfile}`, "success");
  } catch (err) {
    syncHardwareProfileSelects(_activeHwProfile);
    h.showToast(`Could not save profile: ${err.message}`, "error");
  }
}

async function runSharedMemoryOptimization({
  triggerBtn = null,
  idleLabel = "Optimize Memory",
  busyLabel = "Optimizing RAM & VRAM...",
  refreshSettings = false,
} = {}) {
  const popBtn = h.document.getElementById("btn-popover-optimize-mem");
  const setBtn = h.document.getElementById("btn-settings-optimize-mem");
  if (popBtn) popBtn.disabled = true;
  if (setBtn) setBtn.disabled = true;
  if (triggerBtn) triggerBtn.textContent = busyLabel;

  try {
    const res = await h.fetch(`${h.API_BASE}/api/system/optimize_memory`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stop_all_engines: true }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || "Memory optimization failed");
    }
    _latestMemoryStatus = data;
    if (h.hwFitCache) {
      h.hwFitCache.memoryStatus = data;
    }
    updateUnifiedHeaderTrigger();
    renderUnifiedMemoryPane(data);
    if (data.snapshot && typeof h.renderRuntimeTelemetry === "function") {
      h.renderRuntimeTelemetry(data.snapshot);
    }
    await Promise.allSettled([
      refreshMemoryOptimizerPill(true),
      refreshModelFitMatrix(_activeHwProfile),
      typeof h.refreshHardwareFitCache === "function" ? h.refreshHardwareFitCache({ force: true }) : Promise.resolve(),
    ]);
    if (refreshSettings && typeof h.loadDoctorTelemetry === "function") {
      await h.loadDoctorTelemetry({ fresh: true });
    } else if (typeof h.window.__refreshSettingsInlineMatrix === "function") {
      await h.window.__refreshSettingsInlineMatrix(_activeHwProfile);
    }
    h.showToast(
      Number(data.freed_mb || 0) > 0
        ? `Freed ${data.freed_mb} MB RAM (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`
        : `Engines cleared & working sets trimmed (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`,
      "success",
      "Memory Optimized"
    );
    return data;
  } catch (err) {
    h.showToast(`Memory optimization error: ${err.message}`, "error");
    return null;
  } finally {
    if (popBtn) {
      popBtn.disabled = false;
      popBtn.textContent = "Optimize Memory";
    }
    if (setBtn) {
      setBtn.disabled = false;
      setBtn.textContent = "Optimize RAM / VRAM";
    }
    if (triggerBtn && triggerBtn !== popBtn && triggerBtn !== setBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = idleLabel;
    }
  }
}

async function executeMemoryOptimization({ stopAllEngines = true } = {}) {
  const res = await h.fetch(`${h.API_BASE}/api/system/optimize_memory`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ stop_all_engines: stopAllEngines }),
  });
  const data = await res.json();
  if (!res.ok || !data || !data.success) {
    throw new Error((data && data.error) || "Memory optimization failed");
  }
  if (h.hwFitCache) h.hwFitCache.memoryStatus = data;
  if (typeof h.renderMemoryOptimizerModalState === "function") h.renderMemoryOptimizerModalState(data);
  await refreshMemoryOptimizerPill(false);
  if (typeof h.refreshHardwareFitCache === "function") await h.refreshHardwareFitCache({ force: true });
  h.showToast(
    data.freed_mb > 0
      ? `Freed ${data.freed_mb} MB RAM (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`
      : `Engines cleared & working sets trimmed (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`,
    "success",
    "Memory Optimized"
  );
  return data;
}

function setupMemoryOptimizer() {
  const pill = h.document.getElementById("header-memory-pill");
  const btnModelsOpt = h.document.getElementById("btn-models-optimize-ram");
  const btnSettingsOpt = h.document.getElementById("btn-settings-optimize-mem");
  const btnClose = h.document.getElementById("btn-close-mem-opt");
  const btnCancel = h.document.getElementById("btn-cancel-mem-opt");
  const btnRun = h.document.getElementById("btn-run-mem-opt");
  const ejectBtn = h.document.getElementById("btn-header-eject-model");
  const popProfileSel = h.document.getElementById("popover-hw-profile");
  const popOptBtn = h.document.getElementById("btn-popover-optimize-mem");
  const btnEjectAll = h.document.getElementById("btn-eject-all-models");

  if (ejectBtn && !ejectBtn._boundEject) {
    ejectBtn._boundEject = true;
    ejectBtn.addEventListener("click", async () => {
      await ejectResidentModel({ ejectAll: true, triggerBtn: ejectBtn });
    });
  }

  if (pill && !pill._boundMemOpt) {
    pill._boundMemOpt = true;
    pill.addEventListener("click", () => {
      if (typeof h.openMemoryOptimizerModal === "function") h.openMemoryOptimizerModal();
    });
  }
  if (btnModelsOpt && !btnModelsOpt._boundMemOpt) {
    btnModelsOpt._boundMemOpt = true;
    btnModelsOpt.addEventListener("click", () => {
      if (typeof h.openMemoryOptimizerModal === "function") h.openMemoryOptimizerModal();
    });
  }
  if (btnSettingsOpt && !btnSettingsOpt._boundMemOpt) {
    btnSettingsOpt._boundMemOpt = true;
    btnSettingsOpt.addEventListener("click", () => {
      if (typeof h.openMemoryOptimizerModal === "function") h.openMemoryOptimizerModal();
    });
  }
  if (btnClose && !btnClose._boundMemOpt) {
    btnClose._boundMemOpt = true;
    btnClose.addEventListener("click", () => {
      if (typeof h.closeMemoryOptimizerModal === "function") h.closeMemoryOptimizerModal();
    });
  }
  if (btnCancel && !btnCancel._boundMemOpt) {
    btnCancel._boundMemOpt = true;
    btnCancel.addEventListener("click", () => {
      if (typeof h.closeMemoryOptimizerModal === "function") h.closeMemoryOptimizerModal();
    });
  }
  if (btnRun && !btnRun._boundMemOpt) {
    btnRun._boundMemOpt = true;
    btnRun.addEventListener("click", async () => {
      btnRun.disabled = true;
      const origText = btnRun.textContent;
      btnRun.textContent = "Optimizing RAM & VRAM...";
      try {
        await executeMemoryOptimization({ stopAllEngines: true });
      } catch (err) {
        h.showToast(`Memory optimization error: ${err.message}`, "error");
      } finally {
        btnRun.disabled = false;
        btnRun.textContent = origText;
      }
    });
  }

  if (popProfileSel && !popProfileSel._boundHwProf) {
    popProfileSel._boundHwProf = true;
    popProfileSel.addEventListener("change", async (e) => {
      e.stopPropagation();
      await applyHardwareResourceProfile(popProfileSel.value, "popover");
    });
  }

  const btnVramToggle = h.document.getElementById("btn-vram-inspector-toggle");
  const btnVramGauge = h.document.getElementById("rt-vram-gauge-btn");
  const btnVramClose = h.document.getElementById("btn-vram-inspector-close");
  const btnRtEject = h.document.getElementById("btn-rt-eject");
  const btnEvictAll = h.document.getElementById("btn-vram-evict-all");
  const drawer = h.document.getElementById("vram-inspector-drawer");

  if (typeof h.DisclosureOverlayController !== "undefined") {
    h.DisclosureOverlayController.register("vram-inspector-drawer", {
      panel: "#vram-inspector-drawer",
      triggers: ["#btn-vram-inspector-toggle", "#rt-vram-gauge-btn"],
      hiddenClass: "hidden",
      initialFocus: "#btn-vram-inspector-close",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: () => {
        try {
          localStorage.setItem("hugur_vram_drawer_open", "0");
        } catch (_) {}
      },
    });
  }

  const toggleDrawer = (e) => {
    if (!drawer || typeof h.setVramInspectorDrawerOpen !== "function") return;
    h.setVramInspectorDrawerOpen(drawer.classList.contains("hidden"), {
      trigger: e && e.currentTarget ? e.currentTarget : undefined,
    });
  };

  if (btnVramToggle) btnVramToggle.addEventListener("click", toggleDrawer);
  if (btnVramGauge) btnVramGauge.addEventListener("click", toggleDrawer);
  if (btnVramClose) {
    btnVramClose.addEventListener("click", () => {
      if (typeof h.setVramInspectorDrawerOpen === "function") {
        h.setVramInspectorDrawerOpen(false, { restoreFocus: true });
      }
    });
  }

  if (btnRtEject) {
    btnRtEject.addEventListener("click", () => {
      const snap = h._lastRuntimeSnapshot || {};
      const eng = snap.active_engine || "all";
      const model = eng === "ollama" ? (snap.active_model || "") : "";
      if (typeof h.ejectLocalEngine === "function") {
        h.ejectLocalEngine(eng, model, btnRtEject);
      }
    });
  }

  if (btnEvictAll) {
    btnEvictAll.addEventListener("click", () => {
      if (typeof h.ejectLocalEngine === "function") {
        h.ejectLocalEngine("all", "", btnEvictAll);
      }
    });
  }

  try {
    if (
      typeof localStorage !== "undefined"
      && localStorage.getItem("hugur_vram_drawer_open") === "1"
      && typeof h.setVramInspectorDrawerOpen === "function"
    ) {
      h.setVramInspectorDrawerOpen(true, { focus: false });
    }
  } catch (_) {}

  if (typeof h.window !== "undefined" && typeof h.window.addEventListener === "function") {
    h.window.addEventListener("beforeunload", () => {
      if (typeof h.disconnectRuntimeTelemetryStream === "function") {
        h.disconnectRuntimeTelemetryStream({ paused: true });
      } else {
        if (h._runtimeSseController) {
          try { h._runtimeSseController.abort(); } catch (_) {}
        }
        if (typeof h.stopRuntimePollingFallback === "function") {
          h.stopRuntimePollingFallback();
        }
      }
    });
  }

  if (typeof h.bindRuntimeTelemetryVisibility === "function") {
    h.bindRuntimeTelemetryVisibility();
  }

  if (
    typeof h.connectRuntimeTelemetryStream === "function"
    && !(typeof h._isRuntimeWindowHidden === "function" && h._isRuntimeWindowHidden())
  ) {
    h.connectRuntimeTelemetryStream();
  }

  if (btnEjectAll && !btnEjectAll._boundEjectAll) {
    btnEjectAll._boundEjectAll = true;
    btnEjectAll.addEventListener("click", (ev) => {
      ev.stopPropagation();
      ejectResidentModel({ ejectAll: true });
    });
  }
  if (popOptBtn && !popOptBtn._boundOpt) {
    popOptBtn._boundOpt = true;
    popOptBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await runSharedMemoryOptimization({
        triggerBtn: popOptBtn,
        idleLabel: "Optimize Memory",
        busyLabel: "Optimizing RAM & VRAM...",
        refreshSettings: false,
      });
    });
  }

  // Initial memory status is fetched once during DOMContentLoaded startupTasks and polled via _memoryFallbackPoller
  refreshModelFitMatrix();
}


    return {
      getNavigableCustomModelItems,
      setupCustomModelDropdown,
      setupMemoryOptimizer,
      populateModelSelectors,
      openCustomModelMenu,
      closeCustomModelMenu,
      updateTriggerLabel,
      applyMemoryStatusPayload,
      pollHeaderMemoryStatus,
      refreshMemoryOptimizerPill,
      refreshModelFitMatrix,
      applyHardwareResourceProfile,
      runSharedMemoryOptimization,
      modelNamesMatch,
      isLocalModelName,
      getActiveModel: () => h.activeModel,
      setActiveModel: (m) => { h.activeModel = m; },
      setAvailableModels: (m) => { h.availableModels = m; },
    };
  }

  let _defaultInstance = createHeaderModelPopover(root);

  function bindHost(host) {
    _defaultInstance = createHeaderModelPopover(host);
    return _defaultInstance;
  }

  return {
    createHeaderModelPopover,
    bindHost,
    get instance() {
      return _defaultInstance;
    },
  };
});
