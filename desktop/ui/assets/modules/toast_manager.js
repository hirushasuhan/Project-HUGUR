/**
 * Hugur Toast Notification Manager UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurToastManager (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurToastManager = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  const MAX_VISIBLE_TOASTS = 3;
  const DEFAULT_TOAST_DURATION_MS = 4000;
  const MIN_RESUME_MS = 1000;

  function _markSvgDecorativeHtml(svgHtml) {
    return String(svgHtml || "").replace(/<svg\b(?![^>]*\baria-hidden=)/gi, '<svg aria-hidden="true"');
  }

  function _assertSafeA11yAttrName(name) {
    if (
      !/^(?:aria-[a-z][a-z0-9-]*|data-[a-z][a-z0-9-]*|id|role|name|value|tabindex|disabled|required|placeholder|autocomplete)$/i.test(
        name
      )
    ) {
      throw new Error("Unsupported accessible DOM attribute");
    }
  }

  function _defaultEscapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderAccessibleIconButtonHtml(opts, escapeHtmlFn) {
    const escapeHtml = typeof escapeHtmlFn === "function" ? escapeHtmlFn : _defaultEscapeHtml;
    const cfg = opts || {};
    const label = String(cfg.label || "").trim();
    if (!label) {
      throw new Error("renderAccessibleIconButtonHtml requires a non-empty accessible label");
    }
    const type = escapeHtml(cfg.type || "button");
    const classAttr = cfg.className ? ` class="${escapeHtml(cfg.className)}"` : "";
    const titleAttr = ` title="${escapeHtml(cfg.title || label)}"`;
    const ariaAttr = ` aria-label="${escapeHtml(label)}"`;
    let extraAttrs = "";
    if (cfg.attrs && typeof cfg.attrs === "object") {
      for (const [k, v] of Object.entries(cfg.attrs)) {
        if (v !== undefined && v !== null) {
          _assertSafeA11yAttrName(k);
          extraAttrs += ` ${k}="${escapeHtml(String(v))}"`;
        }
      }
    }
    let inner = "";
    if (cfg.iconHtml) {
      inner = _markSvgDecorativeHtml(cfg.iconHtml);
    } else if (cfg.iconText) {
      inner = `<span aria-hidden="true">${cfg.iconText}</span>`;
    }
    return `<button type="${type}"${classAttr}${extraAttrs}${titleAttr}${ariaAttr}>${inner}</button>`;
  }

  function createToastManager(host) {
    const h = host || root || {};
    const activeToasts = new Map();

    const getNow = () => (h.Date && typeof h.Date.now === "function" ? h.Date.now() : Date.now());
    const setTimer = (fn, ms) => (typeof h.setTimeout === "function" ? h.setTimeout(fn, ms) : setTimeout(fn, ms));
    const clearTimer = (id) => (typeof h.clearTimeout === "function" ? h.clearTimeout(id) : clearTimeout(id));
    const getDocument = () => h.document || (root && root.document);
    const getContainer = () => (typeof h.getToastContainer === "function" ? h.getToastContainer() : h.toastContainer);
    const getLocalStorage = () => ("localStorage" in h ? h.localStorage : root && root.localStorage);
    const getSvgIcons = () => h.SVG_ICONS || (root && root.SVG_ICONS) || { check: "", alert: "", info: "" };
    const getEscapeHtml = () => (typeof h.escapeHtml === "function" ? h.escapeHtml : _defaultEscapeHtml);
    const getA11y = () => h.HugurA11y || (root && root.HugurA11y);
    const getConsole = () => h.console || console;

    function evictToastEntry(entry) {
      if (!entry) return;
      entry.dismissed = true;
      if (entry.dismissTimer) {
        clearTimer(entry.dismissTimer);
        entry.dismissTimer = null;
      }
      if (entry.removeTimer) {
        clearTimer(entry.removeTimer);
        entry.removeTimer = null;
      }
      if (activeToasts.get(entry.key) === entry) {
        activeToasts.delete(entry.key);
      }
      entry.toast.remove();
    }

    function showToast(message, type = "info", title = "", duration = null, options = null) {
      const isAlert = type === "error" || type === "warning";
      const toastOpts = options && typeof options === "object" ? options : null;
      const actionLabel =
        toastOpts && typeof toastOpts.actionLabel === "string" ? toastOpts.actionLabel.trim() : "";
      const onAction =
        toastOpts && typeof toastOpts.onAction === "function" ? toastOpts.onAction : null;
      const defaultTitle =
        type === "success"
          ? "Success"
          : type === "error"
            ? "Error"
            : type === "warning"
              ? "Notice"
              : "Information";
      const resolvedTitle = title || defaultTitle;
      const resolvedMessage = String(message ?? "");
      const announceText =
        resolvedTitle &&
        resolvedMessage &&
        !resolvedMessage.toLowerCase().startsWith(String(resolvedTitle).toLowerCase())
          ? `${resolvedTitle}: ${resolvedMessage}`
          : resolvedMessage || resolvedTitle;

      const a11y = getA11y();
      if (a11y) {
        if (isAlert && typeof a11y.announceAlert === "function") {
          a11y.announceAlert(announceText);
        } else if (!isAlert && typeof a11y.announceStatus === "function") {
          a11y.announceStatus(announceText);
        }
      }

      const toastContainer = getContainer();
      if (!toastContainer) return;

      let autoDismissDisabled = false;
      try {
        const ls = getLocalStorage();
        autoDismissDisabled =
          typeof ls !== "undefined" &&
          ls !== null &&
          typeof ls.getItem === "function" &&
          ls.getItem("pai_toast_auto_dismiss") === "false";
      } catch (_) {
        autoDismissDisabled = false;
      }

      let effectiveDuration = null;
      if (!autoDismissDisabled) {
        if (duration !== null && duration !== undefined) {
          const numericDuration = Number(duration);
          effectiveDuration = Number.isFinite(numericDuration) && numericDuration > 0 ? numericDuration : null;
        } else if (type !== "error") {
          effectiveDuration = DEFAULT_TOAST_DURATION_MS;
        }
      }

      const icons = getSvgIcons();
      const iconSvg =
        type === "success"
          ? icons.check
          : type === "error"
            ? icons.alert
            : type === "warning"
              ? icons.alert
              : icons.info;

      const key =
        actionLabel && onAction
          ? `${type}|${resolvedTitle}|${resolvedMessage}|${actionLabel}|${getNow()}`
          : `${type}|${resolvedTitle}|${resolvedMessage}`;

      const existing = activeToasts.get(key);
      if (existing && !existing.dismissed && existing.toast.isConnected) {
        existing.effectiveDuration = effectiveDuration;
        existing.remainingMs = effectiveDuration;
        if (existing.dismissTimer !== null) {
          clearTimer(existing.dismissTimer);
          existing.dismissTimer = null;
        }
        if (effectiveDuration !== null && !existing.isHovered && !existing.isFocused) {
          existing.startTimer(effectiveDuration);
        }
        return;
      }

      while (activeToasts.size >= MAX_VISIBLE_TOASTS) {
        let victim = null;
        for (const candidate of activeToasts.values()) {
          if (candidate.type !== "error") {
            victim = candidate;
            break;
          }
        }
        if (!victim) {
          victim = activeToasts.values().next().value;
        }
        evictToastEntry(victim);
      }

      const doc = getDocument();
      const escapeHtml = getEscapeHtml();
      const toast = doc.createElement("div");
      toast.className = `toast toast-${type}`;
      if (typeof toast.setAttribute === "function") {
        toast.setAttribute("role", isAlert ? "alert" : "status");
        toast.setAttribute("aria-atomic", "true");
      }

      const actionHtml =
        actionLabel && onAction
          ? `<button type="button" class="toast-action-btn">${escapeHtml(actionLabel)}</button>`
          : "";

      toast.innerHTML = `
    <div class="toast-icon" aria-hidden="true">${iconSvg}</div>
    <div class="toast-body">
      <div class="toast-title">${escapeHtml(resolvedTitle)}</div>
      <div class="toast-msg">${escapeHtml(resolvedMessage)}</div>
    </div>
    ${actionHtml}
    ${renderAccessibleIconButtonHtml(
      {
        label: "Dismiss notification",
        title: "Dismiss",
        className: "toast-close",
        iconText: "&times;",
      },
      escapeHtml
    )}
  `;

      const entry = {
        key,
        type,
        toast,
        dismissTimer: null,
        removeTimer: null,
        dismissed: false,
        startedAt: 0,
        effectiveDuration,
        remainingMs: effectiveDuration,
        isHovered: false,
        isFocused: false,
        dismiss: null,
        startTimer: null,
      };

      entry.dismiss = () => {
        if (entry.dismissed) return;
        entry.dismissed = true;
        if (entry.dismissTimer !== null) {
          clearTimer(entry.dismissTimer);
          entry.dismissTimer = null;
        }
        if (activeToasts.get(key) === entry) {
          activeToasts.delete(key);
        }
        toast.classList.add("toast-hiding");
        entry.removeTimer = setTimer(() => {
          entry.removeTimer = null;
          toast.remove();
        }, 250);
      };

      entry.startTimer = (delay) => {
        if (entry.dismissed || delay === null) return;
        entry.startedAt = getNow();
        entry.dismissTimer = setTimer(entry.dismiss, delay);
      };

      const pauseTimer = () => {
        if (entry.dismissTimer !== null) {
          clearTimer(entry.dismissTimer);
          entry.dismissTimer = null;
          const elapsed = Math.max(0, getNow() - entry.startedAt);
          entry.remainingMs = Math.max(0, entry.remainingMs - elapsed);
        }
      };

      const resumeTimer = () => {
        if (
          entry.dismissed ||
          entry.isHovered ||
          entry.isFocused ||
          entry.remainingMs === null ||
          entry.dismissTimer !== null
        ) {
          return;
        }
        const minResume = Math.min(MIN_RESUME_MS, entry.effectiveDuration);
        const delay = Math.max(entry.remainingMs, minResume);
        entry.remainingMs = delay;
        entry.startTimer(delay);
      };

      const actionBtn = toast.querySelector(".toast-action-btn");
      if (actionBtn && onAction) {
        actionBtn.addEventListener("click", () => {
          entry.dismiss();
          try {
            onAction();
          } catch (err) {
            const c = getConsole();
            if (c && typeof c.warn === "function") c.warn("Toast action callback failed:", err);
          }
        });
      }

      const closeBtn = toast.querySelector(".toast-close");
      if (closeBtn) {
        closeBtn.addEventListener("click", entry.dismiss);
      }

      if (typeof toast.addEventListener === "function") {
        toast.addEventListener("mouseenter", () => {
          entry.isHovered = true;
          pauseTimer();
        });

        toast.addEventListener("mouseleave", () => {
          entry.isHovered = false;
          resumeTimer();
        });

        toast.addEventListener("focusin", () => {
          entry.isFocused = true;
          pauseTimer();
        });

        toast.addEventListener("focusout", (event) => {
          if (event && event.relatedTarget && toast.contains(event.relatedTarget)) {
            return;
          }
          entry.isFocused = false;
          resumeTimer();
        });

        toast.addEventListener("keydown", (event) => {
          if (event && event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            entry.dismiss();
          }
        });
      }

      activeToasts.set(key, entry);
      toastContainer.appendChild(toast);
      if (effectiveDuration !== null) {
        entry.startTimer(effectiveDuration);
      }
    }

    return {
      MAX_VISIBLE_TOASTS,
      activeToasts,
      evictToastEntry,
      showToast,
    };
  }

  let _defaultInstance = createToastManager(root);

  function bindHost(host) {
    _defaultInstance = createToastManager(host);
    return _defaultInstance;
  }

  return {
    MAX_VISIBLE_TOASTS,
    _markSvgDecorativeHtml,
    _assertSafeA11yAttrName,
    renderAccessibleIconButtonHtml,
    createToastManager,
    bindHost,
    evictToastEntry: (...args) => _defaultInstance.evictToastEntry(...args),
    showToast: (...args) => _defaultInstance.showToast(...args),
  };
});
