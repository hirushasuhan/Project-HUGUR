// HUGUR Studio ES Module: ui/input_debounce.js
// Shared debounced search/filter input helper with immediate empty-query flush,
// Enter/search-clear commit, and timer cancellation on modal/drawer close.

export const DEFAULT_FILTER_DEBOUNCE_MS = 180;

/**
 * Create a debounced input handler with immediate empty-query flush and cancellation.
 *
 * @param {Function} callback
 * @param {Object} [options]
 * @param {number} [options.delayMs=DEFAULT_FILTER_DEBOUNCE_MS]
 * @param {boolean} [options.flushOnEmpty=true]
 * @param {Function|null} [options.getValue=null]
 * @param {Function|null} [options.onInput=null]
 * @param {Function} [options.setTimeoutFn=setTimeout]
 * @param {Function} [options.clearTimeoutFn=clearTimeout]
 * @returns {{ trigger: Function, flush: Function, cancel: Function, isPending: Function }}
 */
export function createDebouncedInputHandler(callback, options = {}) {
  if (typeof callback !== "function") {
    throw new TypeError("createDebouncedInputHandler requires a callback function");
  }
  const rawDelay = Number(options.delayMs);
  const delayMs = Number.isFinite(rawDelay) && rawDelay >= 0 ? rawDelay : DEFAULT_FILTER_DEBOUNCE_MS;
  const flushOnEmpty = options.flushOnEmpty !== false;
  const getValue = typeof options.getValue === "function" ? options.getValue : null;
  const onInput = typeof options.onInput === "function" ? options.onInput : null;
  const scheduleTimer = typeof options.setTimeoutFn === "function" ? options.setTimeoutFn : setTimeout;
  const cancelTimer = typeof options.clearTimeoutFn === "function" ? options.clearTimeoutFn : clearTimeout;

  let timerId = null;
  let lastArgs = null;

  const resolveInputValue = (args) => {
    if (getValue) {
      return getValue(...args);
    }
    const first = args[0];
    if (typeof first === "string") return first;
    if (first && typeof first === "object" && first.target && typeof first.target.value === "string") {
      return first.target.value;
    }
    return null;
  };

  const cancel = () => {
    if (timerId !== null) {
      cancelTimer(timerId);
      timerId = null;
    }
    lastArgs = null;
  };

  const flush = (flushOpts = {}) => {
    const force = Boolean(flushOpts && flushOpts.force);
    const pending = timerId !== null;
    const argsToUse = lastArgs || [];
    cancel();
    if (pending || force) {
      callback(...argsToUse);
      return true;
    }
    return false;
  };

  const trigger = (...args) => {
    if (onInput) {
      onInput(...args);
    }
    if (timerId !== null) {
      cancelTimer(timerId);
      timerId = null;
    }
    lastArgs = args;
    const val = resolveInputValue(args);
    if (delayMs <= 0 || (flushOnEmpty && typeof val === "string" && val.trim() === "")) {
      lastArgs = null;
      callback(...args);
      return;
    }
    timerId = scheduleTimer(() => {
      const pendingArgs = lastArgs || [];
      timerId = null;
      lastArgs = null;
      callback(...pendingArgs);
    }, delayMs);
  };

  const isPending = () => timerId !== null;

  return { trigger, flush, cancel, isPending };
}

/**
 * Bind a debounced search listener to an input element.
 * - Debounces `"input"` events with immediate flush when cleared to empty.
 * - Flushes immediately on `"keydown"` Enter or native `"search"` clear event.
 * - Exposes the controller on `inputEl._debouncedSearchController` for modal/drawer teardown.
 *
 * @param {HTMLInputElement|null} inputEl
 * @param {Function} callback
 * @param {Object} [options]
 * @returns {{ trigger: Function, flush: Function, cancel: Function, isPending: Function }|null}
 */
export function bindDebouncedSearchInput(inputEl, callback, options = {}) {
  if (!inputEl || typeof inputEl.addEventListener !== "function") {
    return null;
  }
  const controller = createDebouncedInputHandler(callback, {
    ...options,
    getValue:
      typeof options.getValue === "function"
        ? options.getValue
        : () => (typeof inputEl.value === "string" ? inputEl.value : ""),
  });
  inputEl._debouncedSearchController = controller;

  inputEl.addEventListener("input", (event) => {
    controller.trigger(event);
  });

  inputEl.addEventListener("keydown", (event) => {
    if (event && event.key === "Enter" && controller.isPending()) {
      controller.flush();
    }
  });

  inputEl.addEventListener("search", () => {
    if (options.onInput) {
      options.onInput();
    }
    if (controller.isPending() || String(inputEl.value || "").trim() === "") {
      controller.flush({ force: true });
    }
  });

  return controller;
}

/**
 * Cancel any pending debounced search render for an input element or element ID.
 *
 * @param {HTMLInputElement|string|null} inputElOrId
 */
export function cancelDebouncedSearchInput(inputElOrId) {
  let el = inputElOrId;
  if (typeof inputElOrId === "string" && typeof document !== "undefined") {
    el = document.getElementById(inputElOrId);
  }
  if (el && el._debouncedSearchController && typeof el._debouncedSearchController.cancel === "function") {
    el._debouncedSearchController.cancel();
  }
}
