/**
 * Shared Keyboard Navigation Helper for Composite Menus (WCAG 2.2 G202 / G90 / SCR39).
 * Implements roving tabindex, ArrowDown/ArrowUp/Home/End navigation,
 * ArrowRight/ArrowLeft flyout submenu traversal, Enter/Space activation,
 * Escape close with focus restoration, and non-trapping Tab exit.
 */
(function (global) {
  "use strict";

  function createCompositeMenuController(options) {
    const {
      trigger,
      menu,
      itemSelector = '[role="menuitem"], [role="menuitemradio"], [role="menuitemcheckbox"]',
      submenuTriggerSelector = '[aria-haspopup="menu"]',
      submenuContainerSelector = ".cmd-provider-item",
      submenuSelector = '[role="menu"]',
      isOpen,
      closeOnTab = true,
      onOpenMenu,
      onCloseMenu,
      onOpenSubmenu,
      onCloseSubmenu,
      onActivateItem,
    } = options || {};

    if (!trigger || !menu) {
      return {
        syncRovingTabindex: function () {},
        focusFirstItem: function () {},
        focusLastItem: function () {},
        focusInitialItem: function () {},
        destroy: function () {},
      };
    }

    function isMenuOpen() {
      if (typeof isOpen === "function") {
        return Boolean(isOpen());
      }
      return !menu.classList.contains("hidden") && !menu.hasAttribute("hidden");
    }

    function getTopLevelItems() {
      const all = Array.from(menu.querySelectorAll(itemSelector));
      return all.filter((el) => {
        const closestMenu = el.closest('[role="menu"]');
        return closestMenu === menu;
      });
    }

    function getSubmenuItems(submenuEl) {
      if (!submenuEl) return [];
      const all = Array.from(submenuEl.querySelectorAll(itemSelector));
      return all.filter((el) => el.closest('[role="menu"]') === submenuEl);
    }

    function _doc() {
      return (trigger && (trigger.ownerDocument || trigger._doc)) ||
        (menu && (menu.ownerDocument || menu._doc)) ||
        (typeof document !== "undefined" ? document : null);
    }

    function getSubmenuForTrigger(triggerEl) {
      if (!triggerEl) return null;
      const controlsId = triggerEl.getAttribute("aria-controls");
      if (controlsId) {
        const d = _doc();
        const controlled = d ? d.getElementById(controlsId) : null;
        if (controlled) return controlled;
      }
      const container = triggerEl.closest(submenuContainerSelector);
      return container ? container.querySelector(submenuSelector) : null;
    }

    function getParentTriggerForSubmenu(submenuEl) {
      if (!submenuEl) return null;
      if (submenuEl.id) {
        const byControls = menu.querySelector(
          `[aria-controls="${CSS.escape(submenuEl.id)}"]`
        );
        if (byControls) return byControls;
      }
      const container = submenuEl.closest(submenuContainerSelector);
      return container ? container.querySelector(submenuTriggerSelector) : null;
    }

    function setRovingFocus(items, targetEl, shouldFocus) {
      if (!items || items.length === 0) return null;
      const target = items.includes(targetEl) ? targetEl : items[0];
      items.forEach((el) => {
        el.setAttribute("tabindex", el === target ? "0" : "-1");
      });
      if (shouldFocus && target) {
        target.focus();
      }
      return target;
    }

    function findPreferredItem(items) {
      if (!items || items.length === 0) return null;
      const checked = items.find((el) => el.getAttribute("aria-checked") === "true");
      if (checked) return checked;
      const activeContainer = items.find((el) => {
        const container = el.closest(submenuContainerSelector);
        return container && container.classList.contains("has-active-child");
      });
      return activeContainer || items[0];
    }

    function syncRovingTabindex() {
      const topItems = getTopLevelItems();
      if (topItems.length > 0) {
        const preferred = findPreferredItem(topItems);
        setRovingFocus(topItems, preferred, false);
      }
      menu.querySelectorAll(submenuSelector).forEach((subEl) => {
        if (subEl === menu) return;
        const subItems = getSubmenuItems(subEl);
        if (subItems.length > 0) {
          const preferred = findPreferredItem(subItems);
          setRovingFocus(subItems, preferred, false);
        }
      });
    }

    function focusInitialItem() {
      const topItems = getTopLevelItems();
      const preferred = findPreferredItem(topItems);
      setRovingFocus(topItems, preferred, true);
    }

    function focusFirstItem() {
      const topItems = getTopLevelItems();
      if (topItems.length > 0) {
        setRovingFocus(topItems, topItems[0], true);
      }
    }

    function focusLastItem() {
      const topItems = getTopLevelItems();
      if (topItems.length > 0) {
        setRovingFocus(topItems, topItems[topItems.length - 1], true);
      }
    }

    function closeAllSubmenus() {
      menu.querySelectorAll(submenuTriggerSelector).forEach((subTrigger) => {
        if (typeof onCloseSubmenu === "function") {
          onCloseSubmenu(subTrigger);
        } else {
          subTrigger.setAttribute("aria-expanded", "false");
        }
      });
    }

    function openSubmenuAndFocus(subTrigger) {
      const submenuEl = getSubmenuForTrigger(subTrigger);
      if (!submenuEl) return false;
      if (typeof onOpenSubmenu === "function") {
        onOpenSubmenu(subTrigger);
      } else {
        subTrigger.setAttribute("aria-expanded", "true");
      }
      const subItems = getSubmenuItems(submenuEl);
      if (subItems.length > 0) {
        const preferred = findPreferredItem(subItems);
        setRovingFocus(subItems, preferred, true);
      }
      return true;
    }

    function handleTriggerKeydown(e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        if (!isMenuOpen()) {
          if (typeof onOpenMenu === "function") {
            onOpenMenu({ focusMode: e.key === "ArrowUp" ? "last" : "first" });
          }
        } else if (e.key === "ArrowUp") {
          focusLastItem();
        } else {
          focusFirstItem();
        }
      } else if (e.key === "Escape" && isMenuOpen()) {
        e.preventDefault();
        e.stopPropagation();
        if (typeof onCloseMenu === "function") {
          onCloseMenu({ restoreFocus: true });
        }
      }
    }

    function handleMenuKeydown(e) {
      if (!isMenuOpen()) return;

      const d = _doc();
      const activeEl = d ? d.activeElement : null;
      const currentMenu = activeEl?.closest('[role="menu"]') || menu;
      const isInSubmenu = currentMenu !== menu;
      const items = isInSubmenu ? getSubmenuItems(currentMenu) : getTopLevelItems();

      if (e.key === "Tab") {
        // Close standalone menu without trapping focus; in embedded popovers, close flyout submenus so Tab moves to sibling controls.
        if (closeOnTab) {
          if (typeof onCloseMenu === "function") {
            onCloseMenu({ restoreFocus: false });
          }
        } else {
          closeAllSubmenus();
        }
        return;
      }

      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        if (typeof onCloseMenu === "function") {
          onCloseMenu({ restoreFocus: true });
        }
        return;
      }

      if (items.length === 0) return;

      const currentIdx = items.indexOf(activeEl);

      switch (e.key) {
        case "ArrowDown": {
          e.preventDefault();
          e.stopPropagation();
          const nextIdx = currentIdx < 0 ? 0 : (currentIdx + 1) % items.length;
          if (!isInSubmenu) closeAllSubmenus();
          setRovingFocus(items, items[nextIdx], true);
          break;
        }
        case "ArrowUp": {
          e.preventDefault();
          e.stopPropagation();
          const prevIdx =
            currentIdx < 0
              ? items.length - 1
              : (currentIdx - 1 + items.length) % items.length;
          if (!isInSubmenu) closeAllSubmenus();
          setRovingFocus(items, items[prevIdx], true);
          break;
        }
        case "Home": {
          e.preventDefault();
          e.stopPropagation();
          if (!isInSubmenu) closeAllSubmenus();
          setRovingFocus(items, items[0], true);
          break;
        }
        case "End": {
          e.preventDefault();
          e.stopPropagation();
          if (!isInSubmenu) closeAllSubmenus();
          setRovingFocus(items, items[items.length - 1], true);
          break;
        }
        case "ArrowRight": {
          if (!isInSubmenu && activeEl && activeEl.matches(submenuTriggerSelector)) {
            e.preventDefault();
            e.stopPropagation();
            openSubmenuAndFocus(activeEl);
          }
          break;
        }
        case "ArrowLeft": {
          if (isInSubmenu) {
            e.preventDefault();
            e.stopPropagation();
            const parentTrigger = getParentTriggerForSubmenu(currentMenu);
            if (parentTrigger) {
              if (typeof onCloseSubmenu === "function") {
                onCloseSubmenu(parentTrigger);
              } else {
                parentTrigger.setAttribute("aria-expanded", "false");
              }
              const topItems = getTopLevelItems();
              setRovingFocus(topItems, parentTrigger, true);
            }
          }
          break;
        }
        case "Enter":
        case " ": {
          if (!activeEl || !items.includes(activeEl)) return;
          e.preventDefault();
          e.stopPropagation();
          if (activeEl.matches(submenuTriggerSelector)) {
            openSubmenuAndFocus(activeEl);
          } else if (typeof onActivateItem === "function") {
            onActivateItem(activeEl, e);
          } else {
            activeEl.click();
          }
          break;
        }
        default:
          break;
      }
    }

    function handleMenuFocusIn(e) {
      const target = e.target;
      if (!target || !target.matches(itemSelector)) return;
      const currentMenu = target.closest('[role="menu"]');
      if (!currentMenu) return;
      const items =
        currentMenu === menu ? getTopLevelItems() : getSubmenuItems(currentMenu);
      setRovingFocus(items, target, false);
    }

    trigger.addEventListener("keydown", handleTriggerKeydown);
    menu.addEventListener("keydown", handleMenuKeydown);
    menu.addEventListener("focusin", handleMenuFocusIn);

    return {
      syncRovingTabindex,
      focusFirstItem,
      focusLastItem,
      focusInitialItem,
      destroy: function () {
        trigger.removeEventListener("keydown", handleTriggerKeydown);
        menu.removeEventListener("keydown", handleMenuKeydown);
        menu.removeEventListener("focusin", handleMenuFocusIn);
      },
    };
  }

  function createRovingTablistController(options) {
    const {
      tablist,
      tabSelector = '[role="tab"]',
      onSelectTab = null,
    } = options || {};

    if (!tablist) return null;

    function getTabs() {
      return Array.from(tablist.querySelectorAll(tabSelector)).filter(
        (el) => !el.disabled && !el.classList.contains("hidden")
      );
    }

    function sync(preferredTab = null) {
      const tabs = getTabs();
      if (tabs.length === 0) return null;

      let activeTab =
        preferredTab && tabs.includes(preferredTab)
          ? preferredTab
          : tabs.find((t) => t.getAttribute("aria-selected") === "true") ||
            tabs[0];

      tabs.forEach((tab) => {
        tab.setAttribute("tabindex", tab === activeTab ? "0" : "-1");
      });
      return activeTab;
    }

    function handleKeydown(e) {
      if (tablist.getAttribute("role") !== "tablist") return;
      const tabs = getTabs();
      if (tabs.length === 0) return;

      const currentIndex = tabs.indexOf(document.activeElement);
      if (currentIndex === -1) return;

      let nextIndex = null;
      if (e.key === "ArrowRight") {
        nextIndex = (currentIndex + 1) % tabs.length;
      } else if (e.key === "ArrowLeft") {
        nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
      } else if (e.key === "Home") {
        nextIndex = 0;
      } else if (e.key === "End") {
        nextIndex = tabs.length - 1;
      }

      if (nextIndex === null) return;
      e.preventDefault();

      const nextTab = tabs[nextIndex];
      sync(nextTab);
      if (typeof nextTab.focus === "function") {
        nextTab.focus();
      }
      if (nextIndex !== currentIndex && typeof onSelectTab === "function") {
        onSelectTab(nextTab, nextIndex);
      }
    }

    tablist.addEventListener("keydown", handleKeydown);
    sync();

    return {
      sync,
      destroy: function () {
        tablist.removeEventListener("keydown", handleKeydown);
      },
    };
  }

  function createRovingRadiogroupController(options) {
    const {
      group,
      radiogroup,
      radioSelector = '[role="radio"]',
      onSelect = null,
    } = options || {};
    const container = group || radiogroup;

    if (!container) return null;

    function getAllRadios() {
      return Array.from(container.querySelectorAll(radioSelector));
    }

    function getEnabledRadios() {
      return getAllRadios().filter(
        (el) =>
          !el.disabled &&
          el.getAttribute("aria-disabled") !== "true" &&
          !el.classList.contains("hidden") &&
          !el.hasAttribute("hidden")
      );
    }

    function sync(preferredRadio = null) {
      const allRadios = getAllRadios();
      const enabledRadios = getEnabledRadios();
      if (enabledRadios.length === 0) {
        allRadios.forEach((radio) => radio.setAttribute("tabindex", "-1"));
        return null;
      }

      const activeRadio =
        preferredRadio && enabledRadios.includes(preferredRadio)
          ? preferredRadio
          : enabledRadios.find((r) => r.getAttribute("aria-checked") === "true") ||
            enabledRadios[0];

      allRadios.forEach((radio) => {
        radio.setAttribute("tabindex", radio === activeRadio ? "0" : "-1");
      });
      return activeRadio;
    }

    function handleKeydown(e) {
      if (container.getAttribute("role") !== "radiogroup") return;
      const radios = getEnabledRadios();
      if (radios.length === 0) return;

      const currentIndex = radios.indexOf(document.activeElement);
      if (currentIndex === -1) return;

      if (e.key === " ") {
        e.preventDefault();
        const currentRadio = radios[currentIndex];
        sync(currentRadio);
        if (typeof onSelect === "function") {
          onSelect(currentRadio, currentIndex);
        }
        return;
      }

      let nextIndex = null;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") {
        nextIndex = (currentIndex + 1) % radios.length;
      } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
        nextIndex = (currentIndex - 1 + radios.length) % radios.length;
      } else if (e.key === "Home") {
        nextIndex = 0;
      } else if (e.key === "End") {
        nextIndex = radios.length - 1;
      }

      if (nextIndex === null) return;
      e.preventDefault();

      const nextRadio = radios[nextIndex];
      sync(nextRadio);
      if (typeof nextRadio.focus === "function") {
        nextRadio.focus();
      }
      if (typeof onSelect === "function") {
        onSelect(nextRadio, nextIndex);
      }
    }

    function handleFocusIn(e) {
      const radios = getEnabledRadios();
      if (e.target && radios.includes(e.target)) {
        sync(e.target);
      }
    }

    container.addEventListener("keydown", handleKeydown);
    container.addEventListener("focusin", handleFocusIn);
    sync();

    return {
      sync,
      destroy: function () {
        container.removeEventListener("keydown", handleKeydown);
        container.removeEventListener("focusin", handleFocusIn);
      },
    };
  }

  function createRovingListboxController(options) {
    const {
      listbox,
      optionSelector = '[role="option"]',
      onSelect = null,
      onActivate = null,
    } = options || {};

    if (!listbox) return null;

    function getAllOptions() {
      return Array.from(listbox.querySelectorAll(optionSelector));
    }

    function getEnabledOptions() {
      return getAllOptions().filter(
        (el) =>
          !el.disabled &&
          el.getAttribute("aria-disabled") !== "true" &&
          !el.classList.contains("hidden") &&
          !el.hasAttribute("hidden")
      );
    }

    function sync(preferredOption = null) {
      const allOptions = getAllOptions();
      const enabledOptions = getEnabledOptions();
      if (enabledOptions.length === 0) {
        allOptions.forEach((opt) => opt.setAttribute("tabindex", "-1"));
        return null;
      }

      const activeOption =
        preferredOption && enabledOptions.includes(preferredOption)
          ? preferredOption
          : enabledOptions.find((o) => o.getAttribute("aria-selected") === "true") ||
            enabledOptions[0];

      allOptions.forEach((opt) => {
        opt.setAttribute("tabindex", opt === activeOption ? "0" : "-1");
      });
      return activeOption;
    }

    function handleKeydown(e) {
      if (listbox.getAttribute("role") !== "listbox") return;
      const opts = getEnabledOptions();
      if (opts.length === 0) return;

      const currentIndex = opts.indexOf(document.activeElement);
      if (currentIndex === -1) return;

      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        const activeOpt = opts[currentIndex];
        if (typeof onActivate === "function") {
          onActivate(activeOpt, currentIndex, e);
        } else if (typeof activeOpt.click === "function") {
          activeOpt.click();
        }
        return;
      }

      let nextIndex = null;
      if (e.key === "ArrowDown") {
        nextIndex = (currentIndex + 1) % opts.length;
      } else if (e.key === "ArrowUp") {
        nextIndex = (currentIndex - 1 + opts.length) % opts.length;
      } else if (e.key === "Home") {
        nextIndex = 0;
      } else if (e.key === "End") {
        nextIndex = opts.length - 1;
      }

      if (nextIndex === null) return;
      e.preventDefault();

      const nextOption = opts[nextIndex];
      sync(nextOption);
      if (typeof nextOption.focus === "function") {
        nextOption.focus();
      }
      if (typeof onSelect === "function") {
        onSelect(nextOption, nextIndex);
      }
    }

    function handleFocusIn(e) {
      const opts = getEnabledOptions();
      if (e.target && opts.includes(e.target)) {
        sync(e.target);
      }
    }

    listbox.addEventListener("keydown", handleKeydown);
    listbox.addEventListener("focusin", handleFocusIn);
    sync();

    return {
      sync,
      destroy: function () {
        listbox.removeEventListener("keydown", handleKeydown);
        listbox.removeEventListener("focusin", handleFocusIn);
      },
    };
  }

  const api = {
    createCompositeMenuController,
    createRovingTablistController,
    createRovingRadiogroupController,
    createRovingListboxController,
  };
  if (global) {
    global.HugurKeyboardMenu = api;
  }
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this);
