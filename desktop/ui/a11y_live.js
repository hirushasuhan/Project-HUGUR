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

  /**
   * Create or update a visually hidden `.sr-only` description element and link
   * it to `el` via `aria-describedby` (WCAG 2.2 Technique ARIA1).
   *
   * @param {Element|null} el - Target control element.
   * @param {string} text - Description text (whitespace-normalized).
   * @param {object} [opts]
   * @param {string} [opts.id] - Explicit ID for the description node (defaults to `${el.id}-desc`).
   * @returns {Element|null} The description element, or null if unavailable.
   */
  function setAccessibleDescription(el, text, opts) {
    if (!el || typeof el.setAttribute !== "function" || typeof document === "undefined") {
      return null;
    }
    const options = opts && typeof opts === "object" ? opts : {};
    const descId = normalizeText(options.id || (el.id ? `${el.id}-desc` : ""));
    if (!descId) return null;

    const normalized = normalizeText(text);
    const existingTokens = String(el.getAttribute("aria-describedby") || "")
      .split(/\s+/)
      .filter(Boolean);

    if (!normalized) {
      const existing = document.getElementById(descId);
      if (existing) {
        existing.textContent = "";
      }
      const remaining = existingTokens.filter((tok) => tok !== descId);
      if (remaining.length > 0) {
        el.setAttribute("aria-describedby", remaining.join(" "));
      } else {
        el.removeAttribute("aria-describedby");
      }
      return existing || null;
    }

    let descEl = document.getElementById(descId);
    if (!descEl) {
      descEl = document.createElement("span");
      descEl.id = descId;
      descEl.className = "sr-only";
      if (el.parentNode && typeof el.parentNode.insertBefore === "function") {
        el.parentNode.insertBefore(descEl, el.nextSibling || null);
      } else if (el.parentNode && typeof el.parentNode.appendChild === "function") {
        el.parentNode.appendChild(descEl);
      } else if (document.body && typeof document.body.appendChild === "function") {
        document.body.appendChild(descEl);
      } else {
        return null;
      }
    } else if (descEl.classList && typeof descEl.classList.contains === "function") {
      if (!descEl.classList.contains("sr-only")) {
        descEl.classList.add("sr-only");
      }
    } else if (!String(descEl.className || "").split(/\s+/).includes("sr-only")) {
      descEl.className = `${descEl.className ? `${descEl.className} ` : ""}sr-only`;
    }

    descEl.textContent = normalized;

    if (!existingTokens.includes(descId)) {
      existingTokens.push(descId);
      el.setAttribute("aria-describedby", existingTokens.join(" "));
    }

    return descEl;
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
    ensureRegions,
    announceStatus,
    announceAlert,
    setProgressBar,
    setStatusBanner,
    setAccessibleDescription,
    announceProgressMilestone,
    resetProgressMilestones,
  };

  global.HugurA11y = HugurA11y;
  global.announceStatus = announceStatus;
  global.announceAlert = announceAlert;
  global.setProgressBar = setProgressBar;
  global.setAccessibleDescription = setAccessibleDescription;
})(typeof window !== "undefined" ? window : globalThis);
