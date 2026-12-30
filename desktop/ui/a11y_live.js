/*
 * HUGUR Studio — Shared ARIA Live-Region Announcer & Progressbar Helper
 *
 * Dependency-free vanilla JS module loaded before openui_host.js,
 * mcp_app_host.js, and app.js.
 *
 * Satisfies WCAG 2.2 SC 4.1.3 (Status Messages) and SC 4.1.2 (Name, Role, Value):
 * - Persistent, visually hidden polite and assertive live regions mounted on load.
 * - Deduplication and trailing-edge throttling to prevent screen reader flooding.
 * - Standardized setProgressBar() helper for role="progressbar" attributes.
 * - Milestone-only announcement tracker for downloads and updates.
 * - Uses textContent-only DOM updates and never moves keyboard focus.
 */
(function (global) {
  "use strict";

  const POLITE_ID = "hugur-a11y-live-polite";
  const ASSERTIVE_ID = "hugur-a11y-live-assertive";
  const INERT_EXEMPT_ATTR = "data-a11y-inert-exempt";
  const DEFAULT_POLITE_THROTTLE_MS = 400;
  const DEFAULT_POLITE_DEDUPE_MS = 1500;
  const DEFAULT_ASSERTIVE_DEDUPE_MS = 1000;
  const CLEAR_DELAY_MS = 30;
  const MILESTONES = [25, 50, 75];

  const SR_ONLY_STYLE =
    "position:fixed;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;" +
    "clip:rect(0,0,0,0);clip-path:inset(50%);white-space:nowrap;border:0;pointer-events:none;";

  let politeEl = null;
  let assertiveEl = null;

  const state = {
    polite: {
      lastMessage: "",
      lastAt: 0,
      throttleTimer: null,
      pendingMessage: "",
      pendingOpts: null,
      writeTimer: null,
    },
    assertive: {
      lastMessage: "",
      lastAt: 0,
      writeTimer: null,
    },
    milestones: Object.create(null),
  };

  function normalizeText(value) {
    if (value === null || value === undefined) return "";
    return String(value).replace(/\s+/g, " ").trim();
  }

  function createHiddenRegion(id, role, liveMode) {
    if (typeof document === "undefined") return null;
    const existing = document.getElementById(id);
    if (existing) {
      existing.setAttribute(INERT_EXEMPT_ATTR, "true");
      return existing;
    }
    if (!document.body) return null;
    const el = document.createElement("div");
    el.id = id;
    el.className = "hugur-sr-only";
    el.setAttribute("role", role);
    el.setAttribute("aria-live", liveMode);
    el.setAttribute("aria-atomic", "true");
    el.setAttribute(INERT_EXEMPT_ATTR, "true");
    el.setAttribute("style", SR_ONLY_STYLE);
    document.body.appendChild(el);
    return el;
  }

  function ensureRegions() {
    if (typeof document === "undefined") return false;
    if (!document.body) return false;
    if (!politeEl || !politeEl.isConnected) {
      politeEl = createHiddenRegion(POLITE_ID, "status", "polite");
    } else {
      politeEl.setAttribute(INERT_EXEMPT_ATTR, "true");
    }
    if (!assertiveEl || !assertiveEl.isConnected) {
      assertiveEl = createHiddenRegion(ASSERTIVE_ID, "alert", "assertive");
    } else {
      assertiveEl.setAttribute(INERT_EXEMPT_ATTR, "true");
    }
    return Boolean(politeEl && assertiveEl);
  }

  function writeLiveText(el, channelState, text) {
    if (!el) return;
    if (channelState.writeTimer) {
      clearTimeout(channelState.writeTimer);
      channelState.writeTimer = null;
    }
    // Clear first so screen readers re-announce if the same string is forced later.
    el.textContent = "";
    channelState.writeTimer = setTimeout(() => {
      channelState.writeTimer = null;
      if (el && el.isConnected) {
        el.textContent = text;
      }
    }, CLEAR_DELAY_MS);
  }

  function commitPolite(text) {
    ensureRegions();
    if (!politeEl) return false;
    state.polite.lastMessage = text;
    state.polite.lastAt = Date.now();
    writeLiveText(politeEl, state.polite, text);
    return true;
  }

  /**
   * Announce a polite status update without moving keyboard focus.
   * Deduplicates repeated messages and throttles rapid bursts via trailing flush.
   */
  function announceStatus(message, opts) {
    const text = normalizeText(message);
    if (!text) return false;
    const options = opts && typeof opts === "object" ? opts : {};
    const dedupeMs =
      typeof options.dedupeMs === "number" && options.dedupeMs >= 0
        ? options.dedupeMs
        : DEFAULT_POLITE_DEDUPE_MS;
    const throttleMs =
      typeof options.throttleMs === "number" && options.throttleMs >= 0
        ? options.throttleMs
        : DEFAULT_POLITE_THROTTLE_MS;
    const force = Boolean(options.force);
    const now = Date.now();

    if (!force && text === state.polite.lastMessage && now - state.polite.lastAt < dedupeMs) {
      return false;
    }

    const elapsed = now - state.polite.lastAt;
    if (throttleMs > 0 && state.polite.lastAt > 0 && elapsed < throttleMs) {
      state.polite.pendingMessage = text;
      state.polite.pendingOpts = options;
      if (!state.polite.throttleTimer) {
        const wait = Math.max(10, throttleMs - elapsed);
        state.polite.throttleTimer = setTimeout(() => {
          state.polite.throttleTimer = null;
          const nextMsg = state.polite.pendingMessage;
          const nextOpts = state.polite.pendingOpts;
          state.polite.pendingMessage = "";
          state.polite.pendingOpts = null;
          if (!nextMsg) return;
          const flushNow = Date.now();
          const flushDedupe =
            nextOpts && typeof nextOpts.dedupeMs === "number"
              ? nextOpts.dedupeMs
              : DEFAULT_POLITE_DEDUPE_MS;
          if (
            !(nextOpts && nextOpts.force) &&
            nextMsg === state.polite.lastMessage &&
            flushNow - state.polite.lastAt < flushDedupe
          ) {
            return;
          }
          commitPolite(nextMsg);
        }, wait);
      }
      return true;
    }

    if (state.polite.throttleTimer) {
      clearTimeout(state.polite.throttleTimer);
      state.polite.throttleTimer = null;
      state.polite.pendingMessage = "";
      state.polite.pendingOpts = null;
    }
    return commitPolite(text);
  }

  /**
   * Announce an assertive alert immediately without moving keyboard focus.
   * Deduplicates identical back-to-back alerts within the dedupe window.
   */
  function announceAlert(message, opts) {
    const text = normalizeText(message);
    if (!text) return false;
    const options = opts && typeof opts === "object" ? opts : {};
    const dedupeMs =
      typeof options.dedupeMs === "number" && options.dedupeMs >= 0
        ? options.dedupeMs
        : DEFAULT_ASSERTIVE_DEDUPE_MS;
    const force = Boolean(options.force);
    const now = Date.now();

    if (!force && text === state.assertive.lastMessage && now - state.assertive.lastAt < dedupeMs) {
      return false;
    }

    ensureRegions();
    if (!assertiveEl) return false;
    state.assertive.lastMessage = text;
    state.assertive.lastAt = now;
    writeLiveText(assertiveEl, state.assertive, text);
    return true;
  }

  /**
   * Apply WCAG 2.2 SC 4.1.2 progressbar semantics onto a progress track element.
   *
   * @param {Element|null} el - Progress track element.
   * @param {object} opts
   * @param {number} [opts.value] - Current numeric progress value.
   * @param {number} [opts.min=0] - Minimum value (aria-valuemin).
   * @param {number} [opts.max=100] - Maximum value (aria-valuemax).
   * @param {string|null} [opts.valueText] - Human-readable aria-valuetext.
   * @param {string} [opts.label] - Accessible name via aria-label.
   * @param {string} [opts.labelledBy] - Accessible name via aria-labelledby.
   */
  function setProgressBar(el, opts) {
    if (!el || typeof el.setAttribute !== "function") return null;
    const options = opts && typeof opts === "object" ? opts : {};
    const min = typeof options.min === "number" && Number.isFinite(options.min) ? options.min : 0;
    const max = typeof options.max === "number" && Number.isFinite(options.max) ? options.max : 100;
    const rawVal = typeof options.value === "number" ? options.value : Number(options.value);
    const clamped = Number.isFinite(rawVal)
      ? Math.max(min, Math.min(max, Math.round(rawVal)))
      : min;

    el.setAttribute("role", "progressbar");
    el.setAttribute("aria-valuemin", String(min));
    el.setAttribute("aria-valuemax", String(max));
    el.setAttribute("aria-valuenow", String(clamped));

    if (options.valueText !== undefined) {
      const vt = normalizeText(options.valueText);
      if (vt) {
        el.setAttribute("aria-valuetext", vt);
      } else {
        el.removeAttribute("aria-valuetext");
      }
    }

    if (options.labelledBy) {
      el.setAttribute("aria-labelledby", String(options.labelledBy));
    } else if (options.label) {
      el.setAttribute("aria-label", normalizeText(options.label));
    }

    return clamped;
  }

  const DEFAULT_BANNER_FALLBACKS = Object.freeze(["#chat-input"]);
  const NATIVELY_FOCUSABLE_TAGS = Object.freeze({
    INPUT: true,
    TEXTAREA: true,
    SELECT: true,
    BUTTON: true,
    SUMMARY: true,
  });

  function isElementInside(container, target) {
    if (!container || !target) return false;
    if (container === target) return true;
    if (typeof container.contains === "function") {
      try {
        return Boolean(container.contains(target));
      } catch {
        // Fall through to parent walk
      }
    }
    let cur = target;
    while (cur) {
      if (cur === container) return true;
      cur = cur.parentElement || cur.parentNode || null;
    }
    return false;
  }

  function hasClass(el, className) {
    if (!el || !className) return false;
    if (el.classList && typeof el.classList.contains === "function") {
      return el.classList.contains(className);
    }
    if (typeof el.className === "string") {
      return el.className.split(/\s+/).includes(className);
    }
    return false;
  }

  function resolveFocusTarget(entry) {
    if (!entry) return null;
    if (typeof entry === "function") {
      try {
        return resolveFocusTarget(entry());
      } catch {
        return null;
      }
    }
    if (typeof entry === "string") {
      if (typeof document === "undefined") return null;
      const trimmed = entry.trim();
      if (!trimmed) return null;
      if (trimmed.startsWith("#") && !/[\s.[,>+~:]/.test(trimmed.slice(1))) {
        if (typeof document.getElementById === "function") {
          const byId = document.getElementById(trimmed.slice(1));
          if (byId) return byId;
        }
      }
      if (typeof document.querySelector === "function") {
        try {
          const found = document.querySelector(trimmed);
          if (found) return found;
        } catch {
          // Fall through to getElementById
        }
      }
      if (typeof document.getElementById === "function") {
        return document.getElementById(trimmed.replace(/^#/, ""));
      }
      return null;
    }
    if (typeof entry === "object" && typeof entry.focus === "function") {
      return entry;
    }
    return null;
  }

  function isElementVisibleAndEnabled(el, hiddenClass) {
    if (!el || typeof el.focus !== "function") return false;
    if (el.isConnected === false) return false;
    if (el.disabled || el.hidden || el.inert) return false;
    if (typeof el.getAttribute === "function") {
      if (
        el.getAttribute("aria-disabled") === "true" ||
        el.getAttribute("aria-hidden") === "true" ||
        el.hasAttribute?.("disabled")
      ) {
        return false;
      }
    }
    const hideCls = hiddenClass || "hidden";
    let cur = el;
    while (cur) {
      if (cur.hidden || cur.inert) return false;
      if (hasClass(cur, hideCls)) return false;
      if (cur.style && (cur.style.display === "none" || cur.style.visibility === "hidden")) {
        return false;
      }
      if (typeof cur.getAttribute === "function" && cur.getAttribute("aria-hidden") === "true") {
        return false;
      }
      cur = cur.parentElement || cur.parentNode || null;
      if (cur && cur.nodeType === 9) break;
    }
    if (
      typeof global !== "undefined" &&
      typeof global.getComputedStyle === "function" &&
      typeof Element !== "undefined" &&
      el instanceof Element
    ) {
      try {
        const cs = global.getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden")) {
          return false;
        }
      } catch {
        // Ignore in minimal test environments
      }
    }
    return true;
  }

  function ensureProgrammaticFocusable(el) {
    if (!el || typeof el.setAttribute !== "function") return;
    const tag = String(el.tagName || "").toUpperCase();
    if (NATIVELY_FOCUSABLE_TAGS[tag]) return;
    if ((tag === "A" || tag === "AREA") && typeof el.hasAttribute === "function" && el.hasAttribute("href")) {
      return;
    }
    if (typeof el.hasAttribute === "function" && el.hasAttribute("tabindex")) return;
    el.setAttribute("tabindex", "-1");
  }

  /**
   * Move keyboard focus out of a banner before hiding it or disabling a control
   * inside it (WCAG 2.2 SC 2.4.3 Focus Order).
   *
   * Defaults to focusing `#chat-input`, followed by any caller-supplied fallback
   * targets (such as `#btn-composer-context-summary` or `#messages-list`).
   * Never steals focus when `document.activeElement` is outside `bannerEl`
   * unless `opts.force` is true.
   */
  function recoverBannerFocus(bannerEl, opts) {
    if (!bannerEl || typeof document === "undefined") return null;
    const options = opts && typeof opts === "object" ? opts : {};
    const active = document.activeElement;
    if (!options.force && !isElementInside(bannerEl, active)) {
      return null;
    }

    const hiddenClass = typeof options.hiddenClass === "string" && options.hiddenClass ? options.hiddenClass : "hidden";
    const candidates = [];
    if (options.includeDefaultFallback !== false) {
      for (let i = 0; i < DEFAULT_BANNER_FALLBACKS.length; i++) {
        candidates.push(DEFAULT_BANNER_FALLBACKS[i]);
      }
    }
    if (Array.isArray(options.fallbacks)) {
      for (let i = 0; i < options.fallbacks.length; i++) {
        candidates.push(options.fallbacks[i]);
      }
    } else if (options.fallbacks) {
      candidates.push(options.fallbacks);
    }
    if (options.fallback) {
      candidates.push(options.fallback);
    }

    for (let i = 0; i < candidates.length; i++) {
      const target = resolveFocusTarget(candidates[i]);
      if (!target) continue;
      if (isElementInside(bannerEl, target)) continue;
      if (!isElementVisibleAndEnabled(target, hiddenClass)) continue;
      ensureProgrammaticFocusable(target);
      try {
        target.focus({ preventScroll: true });
      } catch {
        target.focus();
      }
      return target;
    }
    return null;
  }

  /**
   * Hide a chat/status banner safely: recover keyboard focus first, then hide
   * the banner, disable any specified child controls, and optionally emit a
   * single live-region announcement when the caller requests one.
   */
  function hideBanner(bannerEl, opts) {
    const options = opts && typeof opts === "object" ? opts : {};
    const hiddenClass = typeof options.hiddenClass === "string" && options.hiddenClass ? options.hiddenClass : "hidden";
    const focusedTarget = bannerEl ? recoverBannerFocus(bannerEl, options) : null;

    if (bannerEl) {
      if (bannerEl.classList && typeof bannerEl.classList.add === "function") {
        bannerEl.classList.add(hiddenClass);
      } else if (typeof bannerEl.className === "string" && !hasClass(bannerEl, hiddenClass)) {
        bannerEl.className = bannerEl.className ? `${bannerEl.className} ${hiddenClass}` : hiddenClass;
      }
    }

    const disableList = Array.isArray(options.disableControls)
      ? options.disableControls
      : options.disableControls
        ? [options.disableControls]
        : [];
    for (let i = 0; i < disableList.length; i++) {
      const ctrl = resolveFocusTarget(disableList[i]) || disableList[i];
      if (ctrl && typeof ctrl === "object") {
        ctrl.disabled = true;
      }
    }

    let announced = false;
    if (options.announcement) {
      const isAssertive = Boolean(options.isError) || options.severity === "danger";
      if (isAssertive) {
        announced = announceAlert(options.announcement, options.announceOptions);
      } else {
        announced = announceStatus(options.announcement, options.announceOptions);
      }
    }

    return { focusedTarget, announced };
  }

  /**
   * Synchronize an inline status banner between polite status and assertive alert.
   */
  function setStatusBanner(el, opts) {
    if (!el || typeof el.setAttribute !== "function") return;
    const options = opts && typeof opts === "object" ? opts : {};
    const isError = Boolean(options.isError);
    el.setAttribute("role", isError ? "alert" : "status");
    el.setAttribute("aria-live", isError ? "assertive" : "polite");
    el.setAttribute("aria-atomic", "true");
    if (options.announce && options.message) {
      if (isError) {
        announceAlert(options.message);
      } else {
        announceStatus(options.message);
      }
    }
  }

  function resetProgressMilestones(key) {
    if (!key) return;
    delete state.milestones[String(key)];
  }

  /**
   * Announce only major progress milestones (started, 25%, 50%, 75%, paused,
   * verifying, completed, failed) for a tracked background task.
   */
  function announceProgressMilestone(key, opts) {
    if (!key) return false;
    const k = String(key);
    const options = opts && typeof opts === "object" ? opts : {};
    const label = normalizeText(options.label || "Download");
    const status = String(options.status || "progress").toLowerCase();
    const pct = Number.isFinite(Number(options.pct))
      ? Math.max(0, Math.min(100, Math.round(Number(options.pct))))
      : 0;

    if (!state.milestones[k]) {
      state.milestones[k] = {
        started: false,
        paused: false,
        verifying: false,
        completed: false,
        failed: false,
        reached: Object.create(null),
      };
    }
    const rec = state.milestones[k];

    if (status === "started") {
      if (rec.started) return false;
      rec.started = true;
      rec.paused = false;
      return announceStatus(options.message || `${label} started.`);
    }

    if (status === "paused") {
      if (rec.paused) return false;
      rec.paused = true;
      return announceStatus(options.message || `${label} paused at ${pct}%.`, { force: true });
    }

    if (status === "verifying") {
      if (rec.verifying) return false;
      rec.verifying = true;
      return announceStatus(options.message || `${label} verifying.`, { force: true });
    }

    if (status === "completed") {
      if (rec.completed) return false;
      rec.completed = true;
      rec.paused = false;
      const announced = options.silent ? false : announceStatus(options.message || `${label} completed.`, { force: true });
      delete state.milestones[k];
      return announced;
    }

    if (status === "failed") {
      if (rec.failed) return false;
      rec.failed = true;
      rec.paused = false;
      const announced = options.silent ? false : announceAlert(options.message || `${label} failed.`, { force: true });
      delete state.milestones[k];
      return announced;
    }

    // Active progress tick: clear paused flag and check 25 / 50 / 75% thresholds.
    rec.paused = false;
    let highestNew = null;
    for (let i = 0; i < MILESTONES.length; i++) {
      const m = MILESTONES[i];
      if (pct >= m && !rec.reached[m]) {
        rec.reached[m] = true;
        highestNew = m;
      }
    }
    if (highestNew !== null) {
      return announceStatus(`${label}: ${highestNew}% complete.`);
    }
    return false;
  }

  // Mount persistent live regions eagerly so screen readers register them before first announcement.
  if (typeof document !== "undefined") {
    if (document.body) {
      ensureRegions();
    } else if (typeof document.addEventListener === "function") {
      document.addEventListener("DOMContentLoaded", ensureRegions, { once: true });
    }
  }

  const HugurA11y = {
    POLITE_ID,
    ASSERTIVE_ID,
    INERT_EXEMPT_ATTR,
    DEFAULT_BANNER_FALLBACKS,
    ensureRegions,
    announceStatus,
    announceAlert,
    setProgressBar,
    setStatusBanner,
    recoverBannerFocus,
    hideBanner,
    announceProgressMilestone,
    resetProgressMilestones,
  };

  global.HugurA11y = HugurA11y;
  global.announceStatus = announceStatus;
  global.announceAlert = announceAlert;
  global.setProgressBar = setProgressBar;
})(typeof window !== "undefined" ? window : globalThis);
