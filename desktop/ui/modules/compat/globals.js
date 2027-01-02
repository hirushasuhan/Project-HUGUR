/**
 * Minimal legacy-script compatibility bridge and DOM-ready coordinator for
 * HUGUR Studio ES modules.
 *
 * All 32 feature and state modules under `desktop/ui/modules/` communicate
 * exclusively through static ES `import` / `export` live bindings.
 * This bridge exposes ONLY the fixed, verified allowlist of symbols consumed
 * by classic non-module `<script>` helpers (`mcp_app_host.js`, `openui_host.js`,
 * `sse_stream.js`, `assets/artifact_preview_host.js`).
 */

export const LEGACY_SCRIPT_GLOBALS = Object.freeze([
  "API_BASE",
  "DisclosureOverlayController",
  "RightDrawerCoordinator",
  "applyDoctorHardwareTelemetry",
  "closeChatToolsMenu",
  "getAdaptiveStreamRenderIntervalMs",
  "hugurOpenExternalUrl",
  "sanitizeUrl",
  "setDocumentsDrawerOpen",
  "showPaiConfirm",
  "showToast",
  "syncChatToolsBadge",
  "toggleBranchesDrawer",
]);

const LEGACY_SCRIPT_GLOBAL_SET = new Set(LEGACY_SCRIPT_GLOBALS);

/**
 * Register ONLY allowlisted legacy-script symbols onto `globalThis`.
 * Supports either plain values or `{ get, set }` property descriptors.
 * @param {Record<string, unknown>} entries
 */
export function registerLegacyScriptGlobals(entries) {
  if (!entries || typeof entries !== "object") return;
  for (const [key, entry] of Object.entries(entries)) {
    if (!LEGACY_SCRIPT_GLOBAL_SET.has(key)) {
      throw new Error(`Refusing to register non-allowlisted global symbol: ${key}`);
    }
    if (entry === undefined) continue;
    try {
      const desc = Object.getOwnPropertyDescriptor(globalThis, key);
      if (desc && !desc.configurable) continue;
      if (
        entry &&
        typeof entry === "object" &&
        typeof entry.get === "function" &&
        Object.prototype.hasOwnProperty.call(entry, "__descriptor")
      ) {
        Object.defineProperty(globalThis, key, {
          get: entry.get,
          set: entry.set,
          configurable: true,
          enumerable: true,
        });
      } else {
        Object.defineProperty(globalThis, key, {
          value: entry,
          writable: true,
          configurable: true,
          enumerable: true,
        });
      }
    } catch {
      // Ignore read-only host globals
    }
  }
}

/**
 * Run a DOM initialization callback safely under `<script type="module">`, which
 * may execute either before or after `DOMContentLoaded`.
 * @param {() => void} fn
 */
export function onDomReady(fn) {
  if (typeof document === "undefined") return;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", fn);
  } else {
    queueMicrotask(fn);
  }
}

/**
 * Wrap `window.fetch` safely when running in a browser/WebView host.
 * No-ops cleanly in bare Node.js where `window` is undefined.
 * @param {(originalFetch: typeof fetch) => typeof fetch} createWrapper
 * @returns {boolean}
 */
export function installFetchInterceptor(createWrapper) {
  if (typeof window === "undefined" || typeof window.fetch !== "function" || typeof createWrapper !== "function") {
    return false;
  }
  if (window.fetch.__hugurFetchIntercepted) {
    return true;
  }
  const originalFetch = window.fetch;
  const wrapped = createWrapper(originalFetch);
  if (typeof wrapped !== "function") return false;
  try {
    Object.defineProperty(wrapped, "__hugurFetchIntercepted", {
      value: true,
      configurable: false,
      enumerable: false,
      writable: false,
    });
  } catch {
    // Ignore if wrapped function is frozen
  }
  window.fetch = wrapped;
  return true;
}

/**
 * Wrap `window.open` safely when running in a browser/WebView host.
 * Returns the bound original `window.open` function (or null in bare Node.js).
 * @param {(originalOpen: typeof window.open | null) => typeof window.open | null} createWrapper
 * @returns {typeof window.open | null}
 */
export function installWindowOpenInterceptor(createWrapper) {
  if (typeof window === "undefined") return null;
  const originalOpen = typeof window.open === "function" ? window.open.bind(window) : null;
  if (typeof createWrapper === "function") {
    const wrapped = createWrapper(originalOpen);
    if (typeof wrapped === "function") {
      window.open = wrapped;
    }
  }
  return originalOpen;
}
