/**
 * Compatibility global bridge and DOM-ready coordinator for HUGUR Studio ES modules.
 *
 * Exposes domain module exports onto `globalThis` so legacy non-module helper
 * scripts (`a11y_live.js`, `openui_host.js`, `mcp_app_host.js`, `rich_render.js`)
 * and cross-domain callbacks continue working seamlessly during incremental
 * migration, while allowing direct ES module imports in Node tests and browsers.
 */

export const moduleRegistry = new Map();

/**
 * Register a module's exported functions/constants onto `globalThis`.
 * @param {Record<string, unknown>} exportsMap
 * @param {string} [moduleId]
 */
export function registerCompatGlobals(exportsMap, moduleId = "") {
  if (!exportsMap || typeof exportsMap !== "object") return;
  if (moduleId) {
    moduleRegistry.set(moduleId, exportsMap);
  }
  for (const [key, value] of Object.entries(exportsMap)) {
    if (value === undefined) continue;
    try {
      const desc = Object.getOwnPropertyDescriptor(globalThis, key);
      if (!desc || desc.configurable) {
        Object.defineProperty(globalThis, key, {
          value,
          writable: true,
          configurable: true,
          enumerable: true,
        });
      }
    } catch {
      // Ignore read-only host globals (e.g. window/document)
    }
  }
}

/**
 * Bind a module-scoped mutable `let` variable to `globalThis` via getter/setter
 * so strict-mode ES modules in other domains can read and update shared state
 * without TDZ or read-only live-binding errors.
 * @param {string} name
 * @param {() => unknown} getter
 * @param {(value: unknown) => void} setter
 */
export function defineGlobalState(name, getter, setter) {
  try {
    const desc = Object.getOwnPropertyDescriptor(globalThis, name);
    if (!desc || desc.configurable) {
      Object.defineProperty(globalThis, name, {
        get: getter,
        set: setter,
        configurable: true,
        enumerable: true,
      });
    }
  } catch {
    // Ignore non-configurable host properties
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
