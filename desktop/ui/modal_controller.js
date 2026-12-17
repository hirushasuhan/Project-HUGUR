/**
 * Shared ARIA Modal Controller for HUGUR Studio Desktop UI.
 *
 * Manages a LIFO stack of open modal dialogs and interactive docks with:
 * - Ancestor-aware `inert` background isolation (preserving #toast-container)
 * - Keyboard focus trapping (Tab / Shift+Tab in DOM order)
 * - Escape dismissal routed to the topmost dialog's cancel callback
 * - Safe initial focus (never auto-focusing destructive confirm buttons)
 * - Focus restoration to opener, underlying modal, or visible fallback landmark
 */
(function initModalController(global) {
  "use strict";

  const FOCUSABLE_SELECTOR = [
    "a[href]",
    "area[href]",
    "button:not([disabled])",
    'input:not([disabled]):not([type="hidden"])',
    "select:not([disabled])",
    "textarea:not([disabled])",
    "iframe",
    "object",
    "embed",
    '[contenteditable="true"]',
    '[tabindex]:not([tabindex="-1"])',
  ].join(", ");

  const DESTRUCTIVE_SELECTOR = ".btn-danger, .btn-danger-solid";
  const SKIP_INERT_TAGS = new Set(["SCRIPT", "STYLE", "LINK", "META", "TEMPLATE", "NOSCRIPT"]);

  const stack = [];
  const inertedElements = new Set();
  let listenersAttached = false;

  function isElementVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.hidden || el.classList.contains("hidden")) return false;
    if (el.closest("[inert]")) return false;
    const style = global.getComputedStyle ? global.getComputedStyle(el) : null;
    if (style) {
      if (style.display === "none" || style.visibility === "hidden") return false;
    }
    return el.offsetParent !== null || (style && style.position === "fixed");
  }

  function isDestructiveControl(el) {
    return Boolean(el && typeof el.matches === "function" && el.matches(DESTRUCTIVE_SELECTOR));
  }

  function getFocusableElements(container) {
    if (!container) return [];
    const candidates = Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR));
    const checkedRadios = new Map();

    for (const el of candidates) {
      if (el.tagName === "INPUT" && el.type === "radio" && el.name && el.checked && isElementVisible(el)) {
        checkedRadios.set(el.name, el);
      }
    }

    return candidates.filter((el) => {
      if (!isElementVisible(el)) return false;
      if (el.tagName === "INPUT" && el.type === "radio" && el.name) {
        const checked = checkedRadios.get(el.name);
        if (checked && checked !== el) return false;
      }
      return true;
    });
  }

  function focusElementSafely(el) {
    if (!el || typeof el.focus !== "function") return false;
    try {
      el.focus();
      return document.activeElement === el;
    } catch (_) {
      return false;
    }
  }

  function focusDialogContainer(modalEl) {
    if (!modalEl) return false;
    if (!modalEl.hasAttribute("tabindex")) {
      modalEl.setAttribute("tabindex", "-1");
    }
    return focusElementSafely(modalEl);
  }

  function resolveFocusTarget(spec, container) {
    if (!spec) return null;
    if (typeof spec === "function") {
      try {
        return spec(container);
      } catch (_) {
        return null;
      }
    }
    if (typeof spec === "string") {
      return container ? container.querySelector(spec) || document.querySelector(spec) : document.querySelector(spec);
    }
    return spec;
  }

  function focusInitialElement(entry) {
    const { element, initialFocus, destructive } = entry;
    const isDestructiveDialog = Boolean(destructive || element.getAttribute("role") === "alertdialog");

    const preferred = resolveFocusTarget(initialFocus, element);
    if (preferred && element.contains(preferred) && isElementVisible(preferred) && !preferred.disabled) {
      if (!isDestructiveDialog || !isDestructiveControl(preferred)) {
        if (focusElementSafely(preferred)) return;
      }
    }

    const focusables = getFocusableElements(element);
    if (isDestructiveDialog) {
      const cancelCandidate = focusables.find(
        (el) => !isDestructiveControl(el) && (/cancel/i.test(el.id || "") || el.classList.contains("btn-secondary"))
      );
      if (cancelCandidate && focusElementSafely(cancelCandidate)) return;

      const safeCandidate = focusables.find((el) => !isDestructiveControl(el));
      if (safeCandidate && focusElementSafely(safeCandidate)) return;

      focusDialogContainer(element);
      return;
    }

    if (focusables.length > 0 && focusElementSafely(focusables[0])) return;
    focusDialogContainer(element);
  }

  function findFallbackLandmark(fallbackSpec) {
    const custom = resolveFocusTarget(fallbackSpec, document);
    if (custom && isElementVisible(custom) && !custom.disabled) {
      return custom;
    }

    const candidates = [
      document.querySelector('main, [role="main"]'),
      document.querySelector(".nav-item.active"),
      document.getElementById("chat-input"),
    ];
    for (const el of candidates) {
      if (el && isElementVisible(el)) {
        if (!el.matches(FOCUSABLE_SELECTOR) && !el.hasAttribute("tabindex")) {
          el.setAttribute("tabindex", "-1");
        }
        return el;
      }
    }
    return null;
  }

  function clearInert(el) {
    if (!el) return;
    try {
      el.inert = false;
    } catch (_) {}
    el.removeAttribute("inert");
  }

  function applyInert(el) {
    if (!el) return;
    try {
      el.inert = true;
    } catch (_) {}
    el.setAttribute("inert", "");
  }

  function syncInertState() {
    const desiredInert = new Set();

    if (stack.length > 0) {
      const topEl = stack[stack.length - 1].element;
      const toastContainer = document.getElementById("toast-container");
      const ancestors = new Set();

      let cur = topEl;
      while (cur && cur !== document.body && cur !== document.documentElement) {
        ancestors.add(cur);
        cur = cur.parentElement;
      }

      for (const node of ancestors) {
        const parent = node.parentElement;
        if (!parent) continue;
        for (const sibling of parent.children) {
          if (ancestors.has(sibling)) continue;
          if (SKIP_INERT_TAGS.has(sibling.tagName)) continue;
          if (toastContainer && (sibling === toastContainer || sibling.contains(toastContainer))) continue;
          desiredInert.add(sibling);
        }
      }
    }

    for (const el of Array.from(inertedElements)) {
      if (!desiredInert.has(el)) {
        clearInert(el);
        inertedElements.delete(el);
      }
    }

    for (const el of desiredInert) {
      if (!inertedElements.has(el) && !el.inert && !el.hasAttribute("inert")) {
        applyInert(el);
        inertedElements.add(el);
      }
    }
  }

  function handleKeyDown(e) {
    if (stack.length === 0) return;
    const top = stack[stack.length - 1];
    if (!top || !top.element || !top.element.isConnected) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (typeof top.onCancel === "function") {
        const cancelResult = top.onCancel();
        if (cancelResult === false) {
          if (
            !top.element.contains(document.activeElement) ||
            (document.activeElement && document.activeElement.disabled)
          ) {
            focusInitialElement(top);
          }
          return;
        }
        if (isOpen(top.element)) {
          close(top.element);
        }
      } else {
        close(top.element);
      }
      return;
    }

    if (e.key === "Tab") {
      const focusables = getFocusableElements(top.element);
      if (focusables.length === 0) {
        e.preventDefault();
        focusDialogContainer(top.element);
        return;
      }

      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;

      if (!top.element.contains(active)) {
        e.preventDefault();
        focusElementSafely(e.shiftKey ? last : first);
        return;
      }

      if (e.shiftKey) {
        if (active === first || active === top.element) {
          e.preventDefault();
          focusElementSafely(last);
        }
      } else if (active === last) {
        e.preventDefault();
        focusElementSafely(first);
      }
    }
  }

  function handleFocusIn(e) {
    if (stack.length === 0) return;
    const top = stack[stack.length - 1];
    if (!top || !top.element) return;
    const target = e.target;
    if (!target || top.element.contains(target)) return;
    const toastContainer = document.getElementById("toast-container");
    if (toastContainer && toastContainer.contains(target)) return;
    focusInitialElement(top);
  }

  function ensureListeners() {
    if (listenersAttached) return;
    listenersAttached = true;
    document.addEventListener("keydown", handleKeyDown, true);
    document.addEventListener("focusin", handleFocusIn, true);
  }

  function isOpen(element) {
    return stack.some((entry) => entry.element === element);
  }

  function open(element, options = {}) {
    if (!element) return;
    ensureListeners();

    element.classList.remove("hidden");
    element.style.removeProperty("display");

    const existingIdx = stack.findIndex((entry) => entry.element === element);
    if (existingIdx !== -1) {
      const existing = stack[existingIdx];
      if (options.onCancel !== undefined) existing.onCancel = options.onCancel;
      if (options.initialFocus !== undefined) existing.initialFocus = options.initialFocus;
      if (options.destructive !== undefined) existing.destructive = Boolean(options.destructive);
      if (options.fallbackFocus !== undefined) existing.fallbackFocus = options.fallbackFocus;

      const wasTop = existingIdx === stack.length - 1;
      if (!wasTop) {
        stack.splice(existingIdx, 1);
        stack.push(existing);
      }
      syncInertState();
      if (!wasTop || !element.contains(document.activeElement)) {
        focusInitialElement(existing);
      }
      return;
    }

    const activeEl = document.activeElement;
    const defaultOpener = activeEl && activeEl !== document.body && activeEl !== document.documentElement ? activeEl : null;
    const entry = {
      element,
      opener: options.opener !== undefined ? options.opener : defaultOpener,
      onCancel: typeof options.onCancel === "function" ? options.onCancel : null,
      initialFocus: options.initialFocus !== undefined ? options.initialFocus : null,
      destructive: Boolean(options.destructive),
      fallbackFocus: options.fallbackFocus !== undefined ? options.fallbackFocus : null,
    };

    stack.push(entry);
    syncInertState();
    focusInitialElement(entry);
  }

  function close(element, options = {}) {
    if (!element) return;

    element.classList.add("hidden");
    element.style.removeProperty("display");

    const idx = stack.findIndex((entry) => entry.element === element);
    if (idx === -1) return;

    const wasTop = idx === stack.length - 1;
    const [removed] = stack.splice(idx, 1);

    syncInertState();

    if (options.restoreFocus === false) return;
    if (!wasTop && document.activeElement && document.activeElement !== document.body) return;

    if (stack.length > 0) {
      const nextTop = stack[stack.length - 1];
      if (removed.opener && nextTop.element.contains(removed.opener) && isElementVisible(removed.opener) && !removed.opener.disabled) {
        if (focusElementSafely(removed.opener)) return;
      }
      focusInitialElement(nextTop);
      return;
    }

    if (removed.opener && removed.opener.isConnected && isElementVisible(removed.opener) && !removed.opener.disabled) {
      if (focusElementSafely(removed.opener)) return;
    }

    const fallback = findFallbackLandmark(options.fallbackFocus !== undefined ? options.fallbackFocus : removed.fallbackFocus);
    if (fallback) {
      focusElementSafely(fallback);
    }
  }

  function getTopModal() {
    return stack.length > 0 ? stack[stack.length - 1].element : null;
  }

  function getStackDepth() {
    return stack.length;
  }

  global.ModalController = Object.freeze({
    open,
    close,
    isOpen,
    getTopModal,
    getStackDepth,
    getFocusableElements,
  });
})(window);
