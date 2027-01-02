/**
 * HUGUR Studio Native Lazy Feature Loader.
 *
 * Deduplicates dynamic ES module `import()` calls, injects non-initial
 * `<link rel="stylesheet">` tags once per href, loads on-demand classic
 * preview host scripts once per src, and runs deferred `setup*()` / `init*()`
 * hooks idempotently on first use.
 *
 * Zero build step, strictly local assets, `script-src 'self'` CSP compliant.
 */

const _inFlightModules = new Map();
const _loadedModules = new Map();
const _inFlightStylesheets = new Map();
const _loadedStylesheets = new Set();
const _inFlightScripts = new Map();
const _loadedScripts = new Set();
const _inFlightFeatures = new Map();
const _initializedFeatures = new Set();
const _inFlightPreviewHosts = new Map();
const _beforeFeatureInitHooks = new Map();

export function registerBeforeFeatureInit(featureKey, fn) {
  if (typeof featureKey !== "string" || typeof fn !== "function") return;
  if (!_beforeFeatureInitHooks.has(featureKey)) {
    _beforeFeatureInitHooks.set(featureKey, []);
  }
  _beforeFeatureInitHooks.get(featureKey).push(fn);
}

function _normalizeAssetPath(rawPath) {
  return String(rawPath || "")
    .trim()
    .replace(/^\.\//, "")
    .replace(/^\//, "")
    .split("?")[0]
    .split("#")[0];
}

function _isSafeLocalAssetPath(rawPath, extRe) {
  const raw = String(rawPath || "").trim();
  if (!raw || raw.startsWith("//") || /^[a-z][a-z0-9+.-]*:/i.test(raw) || raw.includes("\\")) {
    return false;
  }
  const norm = _normalizeAssetPath(raw);
  if (!norm || norm.includes("..") || !extRe.test(norm)) {
    return false;
  }
  return /^[a-z0-9_./-]+$/i.test(norm);
}

function _hasRegistryEntry(featureKey) {
  return (
    typeof featureKey === "string" &&
    Object.prototype.hasOwnProperty.call(FEATURE_REGISTRY, featureKey)
  );
}

function _isBrowserDomAvailable() {
  return (
    typeof document !== "undefined" &&
    typeof document.createElement === "function" &&
    Boolean(document.head)
  );
}

function _forceLinkMediaAll(link) {
  if (!link) return;
  if ("media" in link) {
    link.media = "all";
  } else if (typeof link.setAttribute === "function") {
    link.setAttribute("media", "all");
  }
}

/**
 * Inject a `<link rel="stylesheet">` tag once per normalized href.
 * @param {string} href
 * @returns {Promise<void>}
 */
export function ensureStylesheet(href) {
  if (!_isSafeLocalAssetPath(href, /\.css$/i)) {
    return Promise.reject(new Error(`Invalid stylesheet path: ${String(href)}`));
  }
  const norm = _normalizeAssetPath(href);
  if (!norm) return Promise.resolve();
  if (_loadedStylesheets.has(norm)) return Promise.resolve();
  if (_inFlightStylesheets.has(norm)) return _inFlightStylesheets.get(norm);
  if (!_isBrowserDomAvailable()) {
    _loadedStylesheets.add(norm);
    return Promise.resolve();
  }

  const existingLinks = document.querySelectorAll
    ? document.querySelectorAll('link[rel="stylesheet"]')
    : [];
  for (const link of existingLinks) {
    const existingHref = link.getAttribute ? link.getAttribute("href") : "";
    if (_normalizeAssetPath(existingHref) === norm) {
      const currentMedia =
        typeof link.media === "string"
          ? link.media.trim().toLowerCase()
          : link.getAttribute
            ? String(link.getAttribute("media") || "").trim().toLowerCase()
            : "";
      if (currentMedia && currentMedia !== "all" && currentMedia !== "screen") {
        _forceLinkMediaAll(link);
      }
      if (!link.sheet && typeof link.addEventListener === "function") {
        const pendingPromise = new Promise((resolve) => {
          let settled = false;
          let timerId = null;
          const done = (ok) => {
            if (settled) return;
            settled = true;
            if (timerId !== null) clearTimeout(timerId);
            _inFlightStylesheets.delete(norm);
            if (ok) _loadedStylesheets.add(norm);
            resolve();
          };
          link.addEventListener("load", () => done(true), { once: true });
          link.addEventListener(
            "error",
            () => {
              console.warn(`[feature_loader] Failed to load stylesheet: ${href}`);
              _forceLinkMediaAll(link);
              done(false);
            },
            { once: true }
          );
          timerId = setTimeout(() => {
            if (link.sheet) {
              done(true);
            } else {
              console.warn(`[feature_loader] Stylesheet load timed out after 4000ms: ${href}`);
              _forceLinkMediaAll(link);
              done(false);
            }
          }, 4000);
        });
        _inFlightStylesheets.set(norm, pendingPromise);
        return pendingPromise;
      }
      _loadedStylesheets.add(norm);
      return Promise.resolve();
    }
  }

  const promise = new Promise((resolve) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.media = "all";
    link.href = href;
    link.dataset.hugurLazyCss = norm;
    let settled = false;
    let timerId = null;
    const done = (ok) => {
      if (settled) return;
      settled = true;
      if (timerId !== null) clearTimeout(timerId);
      _inFlightStylesheets.delete(norm);
      if (ok) _loadedStylesheets.add(norm);
      resolve();
    };
    link.addEventListener("load", () => done(true), { once: true });
    link.addEventListener(
      "error",
      () => {
        console.warn(`[feature_loader] Failed to load stylesheet: ${href}`);
        _forceLinkMediaAll(link);
        done(false);
      },
      { once: true }
    );
    // Safety timeout so broken/offline CSS never blocks feature rendering
    timerId = setTimeout(() => {
      if (link.sheet) {
        done(true);
      } else {
        console.warn(`[feature_loader] Stylesheet load timed out after 4000ms: ${href}`);
        _forceLinkMediaAll(link);
        done(false);
      }
    }, 4000);
    document.head.appendChild(link);
  });

  _inFlightStylesheets.set(norm, promise);
  return promise;
}

/**
 * Load multiple stylesheets in parallel.
 * @param {string[]} hrefs
 * @returns {Promise<void>}
 */
export function ensureStylesheets(hrefs) {
  if (!Array.isArray(hrefs) || hrefs.length === 0) return Promise.resolve();
  return Promise.all(hrefs.map((href) => ensureStylesheet(href))).then(() => undefined);
}

/**
 * Inject an allow-listed classic `<script src="...">` tag once per normalized src,
 * enforcing Subresource Integrity (SRI) from `PREVIEW_HOSTS`.
 * @param {string} src
 * @param {{ integrity?: string }} [options]
 * @returns {Promise<void>}
 */
export function ensureClassicScript(src, options = {}) {
  if (!_isSafeLocalAssetPath(src, /\.js$/i)) {
    return Promise.reject(new Error(`Invalid script path: ${String(src)}`));
  }
  const norm = _normalizeAssetPath(src);
  if (!norm) return Promise.resolve();
  const expectedIntegrity = _ALLOWED_CLASSIC_SCRIPT_INTEGRITY.get(norm);
  if (!expectedIntegrity) {
    return Promise.reject(new Error(`Unregistered classic script path: ${String(src)}`));
  }
  if (
    options &&
    typeof options.integrity === "string" &&
    options.integrity.trim() &&
    options.integrity.trim() !== expectedIntegrity
  ) {
    return Promise.reject(new Error(`Classic script integrity mismatch for: ${String(src)}`));
  }
  if (_loadedScripts.has(norm)) return Promise.resolve();
  if (_inFlightScripts.has(norm)) return _inFlightScripts.get(norm);
  if (!_isBrowserDomAvailable()) {
    _loadedScripts.add(norm);
    return Promise.resolve();
  }

  const existingScripts = document.querySelectorAll
    ? document.querySelectorAll("script[src]")
    : [];
  for (const script of existingScripts) {
    const existingSrc = script.getAttribute ? script.getAttribute("src") : "";
    if (_normalizeAssetPath(existingSrc) === norm) {
      _loadedScripts.add(norm);
      return Promise.resolve();
    }
  }

  const promise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.async = false;
    script.integrity = expectedIntegrity;
    script.dataset.hugurLazyScript = norm;
    script.addEventListener(
      "load",
      () => {
        _inFlightScripts.delete(norm);
        _loadedScripts.add(norm);
        resolve();
      },
      { once: true }
    );
    script.addEventListener(
      "error",
      () => {
        _inFlightScripts.delete(norm);
        script.remove();
        reject(new Error(`Failed to load script: ${src}`));
      },
      { once: true }
    );
    (document.body || document.head).appendChild(script);
  });

  _inFlightScripts.set(norm, promise);
  return promise;
}

function _isTestOrWebdriverRuntime() {
  if (globalThis.__HUGUR_ENABLE_TEST_GLOBALS__ === true) return true;
  const nodeEnv = globalThis.process?.env;
  if (nodeEnv && (nodeEnv.NODE_ENV === "test" || Boolean(nodeEnv.NODE_TEST_CONTEXT))) {
    return true;
  }
  const isTauriProd =
    typeof window !== "undefined" &&
    Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  if (isTauriProd) return false;
  if (typeof navigator !== "undefined" && navigator.webdriver === true) {
    const loc = globalThis.location;
    const host = loc ? String(loc.hostname || "") : "";
    const proto = loc ? String(loc.protocol || "") : "";
    return host === "127.0.0.1" || host === "localhost" || host === "::1" || proto === "file:";
  }
  return false;
}

function _exposeModuleForWebdriver(modNs) {
  if (!_isTestOrWebdriverRuntime()) return;
  if (!modNs || typeof modNs !== "object") return;
  for (const key of Object.keys(modNs)) {
    if (key.startsWith("__set_")) continue;
    const setter = modNs[`__set_${key}`];
    try {
      const desc = Object.getOwnPropertyDescriptor(globalThis, key);
      if (!desc || desc.configurable) {
        if (typeof setter === "function") {
          const hasPreseededValue = Boolean(
            desc && Object.prototype.hasOwnProperty.call(desc, "value") && desc.value !== undefined
          );
          if (hasPreseededValue) {
            setter(desc.value);
          }
          Object.defineProperty(globalThis, key, {
            get: () => modNs[key],
            set: (next) => {
              setter(next);
            },
            configurable: true,
            enumerable: true,
          });
        } else if (modNs[key] !== undefined) {
          Object.defineProperty(globalThis, key, {
            value: modNs[key],
            writable: true,
            configurable: true,
            enumerable: true,
          });
        }
      }
    } catch {
      // Ignore read-only host globals
    }
  }
}

/**
 * Dynamically import a desktop UI ES module relative to `desktop/ui/modules/` once.
 * @param {string} relPath
 * @returns {Promise<Record<string, unknown>>}
 */
export function ensureModule(relPath) {
  if (!_isSafeLocalAssetPath(relPath, /\.js$/i)) {
    return Promise.reject(new Error(`Invalid module path: ${String(relPath)}`));
  }
  const norm = _normalizeAssetPath(relPath);
  if (!norm || !_ALLOWED_MODULE_PATHS.has(norm)) {
    return Promise.reject(new Error(`Unregistered lazy module path: ${String(relPath)}`));
  }
  if (_loadedModules.has(norm)) return Promise.resolve(_loadedModules.get(norm));
  if (_inFlightModules.has(norm)) return _inFlightModules.get(norm);

  const promise = import(`../${norm}`)
    .then((mod) => {
      _inFlightModules.delete(norm);
      _loadedModules.set(norm, mod);
      _exposeModuleForWebdriver(mod);
      return mod;
    })
    .catch((err) => {
      _inFlightModules.delete(norm);
      throw err;
    });

  _inFlightModules.set(norm, promise);
  return promise;
}

/**
 * Return the already-loaded ES module namespace for `relPath`, or `null`.
 * @param {string} relPath
 * @returns {Record<string, unknown> | null}
 */
export function getLoadedModule(relPath) {
  const norm = _normalizeAssetPath(relPath);
  return norm ? _loadedModules.get(norm) || null : null;
}

/**
 * Return the already-loaded ES module namespace for a registered `featureKey`, or `null`.
 * @param {string} featureKey
 * @returns {Record<string, unknown> | null}
 */
export function getLoadedFeatureModule(featureKey) {
  if (!_hasRegistryEntry(featureKey)) return null;
  const entry = FEATURE_REGISTRY[featureKey];
  return _loadedModules.get(entry.module) || null;
}

/**
 * Synchronously invoke an exported function on an already-loaded lazy feature module.
 * Returns `undefined` without loading if the feature is not yet loaded.
 * @param {string} featureKey
 * @param {string} fnName
 * @param {...unknown} args
 */
export function callIfLoaded(featureKey, fnName, ...args) {
  if (!_hasRegistryEntry(featureKey)) {
    console.warn(`[feature_loader] callIfLoaded called with unknown feature key "${featureKey}".`);
    return undefined;
  }
  const mod = getLoadedFeatureModule(featureKey);
  if (!mod) return undefined;
  if (typeof mod[fnName] === "function") {
    return mod[fnName](...args);
  }
  console.warn(`[feature_loader] Feature "${featureKey}" is loaded but does not export "${fnName}".`);
  return undefined;
}

/**
 * Load a lazy feature (if needed) and invoke one of its exported functions.
 * @param {string} featureKey
 * @param {string} fnName
 * @param {...unknown} args
 * @returns {Promise<unknown>}
 */
export async function invokeLazyFeature(featureKey, fnName, ...args) {
  const loadedMod = getLoadedFeatureModule(featureKey);
  const globalOverride =
    typeof globalThis !== "undefined" &&
    typeof globalThis[fnName] === "function" &&
    !globalThis[fnName].__hugurLazyStub &&
    (!loadedMod || globalThis[fnName] !== loadedMod[fnName])
      ? globalThis[fnName]
      : null;
  if (globalOverride) {
    return globalOverride(...args);
  }
  const mod = await ensureFeature(featureKey);
  if (mod && typeof mod[fnName] === "function") {
    return mod[fnName](...args);
  }
  console.warn(`[feature_loader] Feature "${featureKey}" does not export "${fnName}".`);
  return undefined;
}

function _callModIfFn(mod, name) {
  if (mod && typeof mod[name] === "function") {
    mod[name]();
  }
}

export const LAZY_FEATURE_MODULES = Object.freeze([
  "office/virtual_office.js",
  "models/hardware_fit.js",
  "security/trust_drawer.js",
  "projects/workspace_providers.js",
  "chat/compare.js",
  "settings/updater_controller.js",
  "models/model_hub.js",
  "presets/presets_controller.js",
  "settings/preflight_runtime.js",
  "settings/local_server.js",
  "chat/import_modal.js",
  "chat/python_runner.js",
  "models/load_settings_drawer.js",
  "diagnostics/health_logs.js",
  "rag/documents_drawer.js",
  "cowork/cowork_controller.js",
  "settings/web_search.js",
]);

export const FEATURE_REGISTRY = Object.freeze({
  virtual_office: {
    module: "office/virtual_office.js",
    styles: [
      "styles/views/office.css?v=20261212",
      "styles/views/tools.css?v=20261212",
      "styles/views/models.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "setupSkills");
      _callModIfFn(mod, "setupModels");
      _callModIfFn(mod, "setupFineTuneLab");
      _callModIfFn(mod, "initSkillDistillModal");
    },
  },
  hardware_fit: {
    module: "models/hardware_fit.js",
    styles: [
      "styles/views/models.css?v=20261212",
      "styles/views/providers.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "initHardwareFit");
      ensureFeature("web_search").catch(() => {});
    },
  },
  trust_drawer: {
    module: "security/trust_drawer.js",
    styles: [
      "styles/views/security_diagnostics.css?v=20261212",
      "styles/views/projects.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "initSecurityDrawer");
      _callModIfFn(mod, "setupTeam");
    },
  },
  workspace_providers: {
    module: "projects/workspace_providers.js",
    styles: [
      "styles/views/projects.css?v=20261212",
      "styles/views/providers.css?v=20261212",
      "styles/views/onboarding.css?v=20261212",
      "styles/views/tools.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "setupProjects");
      _callModIfFn(mod, "setupZeroKeySetupBanner");
      _callModIfFn(mod, "setupHumanizerTool");
    },
  },
  compare: {
    module: "chat/compare.js",
    styles: [
      "styles/views/prompts_presets.css?v=20261212",
      "styles/views/presets_drawer.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "setupPromptsDrawer");
    },
  },
  updater_controller: {
    module: "settings/updater_controller.js",
    styles: [],
    init: (mod) => {
      _callModIfFn(mod, "setupUpdateSystem");
      _callModIfFn(mod, "setupCoworkSubnavAndComposer");
    },
  },
  model_hub: {
    module: "models/model_hub.js",
    styles: [
      "styles/views/model_hub.css?v=20261212",
      "styles/views/models.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "initModelHub");
    },
  },
  presets: {
    module: "presets/presets_controller.js",
    styles: [
      "styles/views/prompts_presets.css?v=20261212",
      "styles/views/presets_drawer.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "initAssistantPresets");
    },
  },
  preflight_runtime: {
    module: "settings/preflight_runtime.js",
    styles: [
      "styles/views/diagnostics_shell.css?v=20261212",
      "styles/views/onboarding.css?v=20261212",
      "styles/views/security_diagnostics.css?v=20261212",
      "styles/views/settings_panel.css?v=20261212",
    ],
    init: (mod) => {
      _callModIfFn(mod, "setupSettings");
    },
  },
  local_server: {
    module: "settings/local_server.js",
    styles: ["styles/views/developer.css?v=20261212"],
    init: (mod) => {
      _callModIfFn(mod, "setupDeveloperLocalServer");
    },
  },
  import_modal: {
    module: "chat/import_modal.js",
    styles: [],
    init: (mod) => {
      _callModIfFn(mod, "initChatImportUi");
    },
  },
  load_settings_drawer: {
    module: "models/load_settings_drawer.js",
    styles: ["styles/views/models.css?v=20261212"],
    init: () => {},
  },
  health_logs: {
    module: "diagnostics/health_logs.js",
    styles: ["styles/views/diagnostics_shell.css?v=20261212"],
    init: (mod) => {
      _callModIfFn(mod, "setupDeveloperLogsAndHealth");
    },
  },
  documents_drawer: {
    module: "rag/documents_drawer.js",
    styles: [],
    init: (mod) => {
      _callModIfFn(mod, "initDocumentsDrawer");
    },
  },
  cowork: {
    module: "cowork/cowork_controller.js",
    styles: [
      "styles/views/cowork.css?v=20261212",
      "styles/views/cowork_composer.css?v=20261212",
    ],
    init: () => {},
  },
  python_runner: {
    module: "chat/python_runner.js",
    styles: [],
    init: () => {},
  },
  web_search: {
    module: "settings/web_search.js",
    styles: ["styles/views/settings_panel.css?v=20261212"],
    init: (mod) => {
      _callModIfFn(mod, "setupWebSearchSettings");
    },
  },
});

const _ALLOWED_MODULE_PATHS = new Set([
  ...LAZY_FEATURE_MODULES,
  ...Object.values(FEATURE_REGISTRY).map((entry) => entry.module),
]);

export const TAB_FEATURE_MAP = Object.freeze({
  chat: { features: [], styles: [] },
  projects: {
    features: ["workspace_providers", "trust_drawer"],
    styles: ["styles/views/projects.css?v=20261212"],
  },
  cowork: {
    features: ["cowork", "virtual_office", "trust_drawer", "workspace_providers", "updater_controller"],
    styles: [
      "styles/views/cowork.css?v=20261212",
      "styles/views/cowork_composer.css?v=20261212",
      "styles/views/office.css?v=20261212",
    ],
  },
  team: {
    features: ["cowork", "virtual_office", "trust_drawer", "workspace_providers", "updater_controller"],
    styles: [
      "styles/views/cowork.css?v=20261212",
      "styles/views/cowork_composer.css?v=20261212",
      "styles/views/office.css?v=20261212",
    ],
  },
  skills: {
    features: ["virtual_office", "presets"],
    styles: [
      "styles/views/tools.css?v=20261212",
      "styles/views/prompts_presets.css?v=20261212",
      "styles/views/presets_drawer.css?v=20261212",
    ],
  },
  models: {
    features: ["hardware_fit", "model_hub", "virtual_office", "load_settings_drawer"],
    styles: [
      "styles/views/models.css?v=20261212",
      "styles/views/model_hub.css?v=20261212",
    ],
  },
  cloud: {
    features: ["workspace_providers", "hardware_fit"],
    styles: [
      "styles/views/providers.css?v=20261212",
      "styles/views/onboarding.css?v=20261212",
    ],
  },
  tools: {
    features: ["workspace_providers"],
    styles: ["styles/views/tools.css?v=20261212"],
  },
  developer: {
    features: ["local_server", "health_logs"],
    styles: [
      "styles/views/developer.css?v=20261212",
      "styles/views/diagnostics_shell.css?v=20261212",
    ],
  },
  settings: {
    features: ["preflight_runtime", "web_search", "workspace_providers", "updater_controller", "health_logs", "trust_drawer"],
    styles: [
      "styles/views/providers.css?v=20261212",
      "styles/views/diagnostics_shell.css?v=20261212",
      "styles/views/security_diagnostics.css?v=20261212",
      "styles/views/onboarding.css?v=20261212",
      "styles/views/settings_panel.css?v=20261212",
    ],
  },
});

export const PREVIEW_HOSTS = Object.freeze({
  openui: Object.freeze({
    globalName: "HugurOpenUIHost",
    script: "openui_host.js?v=20261210",
    integrity: "sha384-6m0v3o7jlJpm+MnTklB++2Bp7M421LGR5UE57l0E1lSRHoHf3tt9wopHZHyIi1RP",
    styles: Object.freeze(["openui_theme.css?v=20261212"]),
  }),
  mcp_app: Object.freeze({
    globalName: "HugurMcpAppHost",
    script: "mcp_app_host.js?v=20261209b",
    integrity: "sha384-6mJG5x/kPMGOuBLsM4lkWbomkhgCP0y+ODkqlyFYpq61q3m4mMFg+W8AdUV2m8GL",
    styles: Object.freeze([]),
  }),
  artifact_preview: Object.freeze({
    globalName: "HugurArtifactPreviewHost",
    script: "assets/artifact_preview_host.js?v=20261221",
    integrity: "sha384-cguvhrPd2lqrVk+6h/WomPVP6e/i5//6fZO6FiVykXETVSEdZehYuWid4XOnrE25",
    styles: Object.freeze([]),
    afterLoad: () => {
      if (
        typeof window !== "undefined" &&
        window.HugurArtifactPreviewHost &&
        typeof window.HugurArtifactPreviewHost.init === "function"
      ) {
        window.HugurArtifactPreviewHost.init();
      }
    },
  }),
});

const _ALLOWED_CLASSIC_SCRIPT_INTEGRITY = new Map(
  Object.values(PREVIEW_HOSTS).map((spec) => [_normalizeAssetPath(spec.script), spec.integrity])
);

/**
 * Load a registered lazy feature (CSS + ES module) and run its one-time initializer.
 * @param {string} featureKey
 * @returns {Promise<Record<string, unknown>>}
 */
export function ensureFeature(featureKey) {
  if (!_hasRegistryEntry(featureKey)) return Promise.resolve({});
  const entry = FEATURE_REGISTRY[featureKey];
  if (_initializedFeatures.has(featureKey)) {
    return ensureStylesheets(entry.styles).then(
      () => _loadedModules.get(entry.module) || {}
    );
  }
  if (_inFlightFeatures.has(featureKey)) {
    return _inFlightFeatures.get(featureKey);
  }

  const promise = Promise.all([
    ensureStylesheets(entry.styles),
    ensureModule(entry.module),
  ])
    .then(([, mod]) => {
      if (!_initializedFeatures.has(featureKey)) {
        _initializedFeatures.add(featureKey);
        const beforeHooks = _beforeFeatureInitHooks.get(featureKey);
        if (beforeHooks && beforeHooks.length > 0) {
          for (const hookFn of beforeHooks) {
            try {
              hookFn(mod);
            } catch (hookErr) {
              console.warn(`[feature_loader] beforeInit hook failed for ${featureKey}:`, hookErr);
            }
          }
        }
        if (typeof entry.init === "function") {
          try {
            entry.init(mod);
          } catch (err) {
            console.warn(`[feature_loader] init failed for ${featureKey}:`, err);
          }
        }
      }
      _inFlightFeatures.delete(featureKey);
      return mod;
    })
    .catch((err) => {
      _inFlightFeatures.delete(featureKey);
      throw err;
    });

  _inFlightFeatures.set(featureKey, promise);
  return promise;
}

/**
 * Load all stylesheets and lazy feature modules required for a given tab.
 * @param {string} tab
 * @returns {Promise<void>}
 */
export function areTabFeaturesLoaded(tab) {
  const spec = TAB_FEATURE_MAP[tab];
  if (!spec) return true;
  if (Array.isArray(spec.styles)) {
    for (const href of spec.styles) {
      const norm = _normalizeAssetPath(href);
      if (norm && !_loadedStylesheets.has(norm)) return false;
    }
  }
  if (Array.isArray(spec.features)) {
    for (const key of spec.features) {
      if (!_initializedFeatures.has(key)) return false;
    }
  }
  return true;
}

export function ensureTabFeatures(tab) {
  const spec = TAB_FEATURE_MAP[tab];
  if (!spec) return Promise.resolve();
  return Promise.all([
    ensureStylesheets(spec.styles),
    ...spec.features.map((key) => ensureFeature(key)),
  ]).then(() => undefined);
}

/**
 * Load an on-demand preview host classic script (and any associated stylesheet).
 * @param {"openui" | "mcp_app" | "artifact_preview"} kind
 * @returns {Promise<unknown>}
 */
export function ensurePreviewHost(kind) {
  const spec = PREVIEW_HOSTS[kind];
  if (!spec) return Promise.resolve(null);
  if (typeof window !== "undefined" && window[spec.globalName]) {
    return Promise.resolve(window[spec.globalName]);
  }
  if (_inFlightPreviewHosts.has(kind)) {
    return _inFlightPreviewHosts.get(kind);
  }

  const promise = Promise.all([
    ensureStylesheets(spec.styles),
    ensureClassicScript(spec.script, { integrity: spec.integrity }),
  ])
    .then(() => {
      if (typeof spec.afterLoad === "function") {
        spec.afterLoad();
      }
      _inFlightPreviewHosts.delete(kind);
      return typeof window !== "undefined" ? window[spec.globalName] || null : null;
    })
    .catch((err) => {
      _inFlightPreviewHosts.delete(kind);
      throw err;
    });

  _inFlightPreviewHosts.set(kind, promise);
  return promise;
}

export function isFeatureLoaded(featureKey) {
  return _initializedFeatures.has(featureKey);
}

export function getLoadedFeatures() {
  return Array.from(_initializedFeatures);
}

export function loadAllLazyFeatures() {
  return Promise.all(Object.keys(FEATURE_REGISTRY).map((key) => ensureFeature(key)));
}

/**
 * Schedule low-priority idle prefetching of non-initial feature modules.
 * @param {string[]} [featureKeys]
 */
export function scheduleIdleFeaturePrefetch(featureKeys = Object.keys(FEATURE_REGISTRY)) {
  if (typeof window !== "undefined" && window.__HUGUR_DISABLE_IDLE_PREFETCH__) {
    return;
  }
  const rawKeys = Array.isArray(featureKeys) ? [...featureKeys] : [];
  if (rawKeys.length === 0) return;

  // Keep virtual_office last so tests waiting on window.openHubImportDrawer see all
  // deferred domain modules initialized once idle prefetch completes.
  const queue = [
    ...rawKeys.filter((k) => k !== "virtual_office"),
    ...rawKeys.filter((k) => k === "virtual_office"),
  ];

  const loadOne = (key) => {
    if (!_hasRegistryEntry(key) || _initializedFeatures.has(key)) return Promise.resolve();
    return ensureFeature(key).catch((err) => {
      console.warn(`[feature_loader] idle prefetch failed for ${key}:`, err);
    });
  };

  const runBatch = () => {
    const nonFinal = queue.filter((k) => k !== "virtual_office");
    const finalKeys = queue.filter((k) => k === "virtual_office");
    return Promise.all([
      ...nonFinal.map(loadOne),
      ensurePreviewHost("artifact_preview").catch(() => {}),
    ]).then(() => Promise.all(finalKeys.map(loadOne)));
  };

  return new Promise((resolve) => {
    setTimeout(() => {
      Promise.resolve(runBatch()).then(resolve, resolve);
    }, 0);
  });
}

const _DISALLOWED_GLOBAL_KEYS = new Set(["__proto__", "constructor", "prototype"]);

const _LAZY_ASYNC_STUBS = Object.freeze(
  [
    ["showPaiModal", "trust_drawer"],
    ["showPaiConfirm", "trust_drawer"],
    ["showPaiPrompt", "trust_drawer"],
    ["openModelLoadSettingsDrawer", "load_settings_drawer"],
    ["openSkillDistillModal", "virtual_office"],
    ["openChatImportModal", "import_modal"],
    ["exportChatFolder", "import_modal"],
    ["setDocumentsDrawerOpen", "documents_drawer"],
    ["fetchRagCollections", "documents_drawer"],
    ["setPromptsDrawerOpen", "compare"],
    ["invokePromptTemplate", "compare"],
    ["loadPromptTemplates", "compare"],
    ["dispatchCompareChatRequest", "compare"],
    ["openPresetEditorDrawer", "presets"],
    ["fetchAssistantPresets", "presets"],
    ["syncDynamicMcpPromptsToSlashCommands", "virtual_office"],
    ["openDeliverableProjectFile", "trust_drawer"],
    ["loadProjectFiles", "trust_drawer"],
    ["openProjectFile", "trust_drawer"],
    ["saveCurrentProjectFile", "trust_drawer"],
    ["deleteProject", "trust_drawer"],
    ["ensureActiveProjectFilesLoaded", "trust_drawer"],
    ["confirmProjectEditorTransition", "trust_drawer"],
    ["loadCoworkData", "cowork"],
    ["loadCoworkMemory", "cowork"],
    ["loadInstalledModels", "hardware_fit"],
    ["loadCloudModels", "workspace_providers"],
    ["loadSystemCapabilities", "workspace_providers"],
    ["loadDoctorTelemetry", "workspace_providers"],
    ["loadSkills", "virtual_office"],
    ["loadMcpServers", "virtual_office"],
    ["loadTeamRoster", "virtual_office"],
    ["loadModelStoragePath", "virtual_office"],
    ["checkStartupPreflight", "preflight_runtime"],
    ["regeneratePrompt", "updater_controller"],
    ["switchSettingsCategoryTab", "preflight_runtime"],
    ["navigateToSettingsDiagnostics", "preflight_runtime"],
    ["renderAgencyDirectory", "virtual_office"],
    ["openPromptVariablesModal", "compare"],
    ["closePromptVariablesModal", "compare"],
    ["cloneAgencyRoleIntoPresetDrawer", "presets"],
    ["loadProjects", "workspace_providers"],
    ["activateProject", "workspace_providers"],
    ["browseAndActivateProjectFolder", "workspace_providers"],
    ["openNativeFolderDialog", "workspace_providers"],
    ["openNativeFileDialog", "workspace_providers"],
    ["loadWebSearchConfig", "web_search"],
    ["setupWebSearchSettings", "web_search"],
    ["closeDeveloperLogDrawer", "health_logs"],
  ].map((entry) => Object.freeze(entry))
);

const _ALLOWED_LAZY_STUBS = new Map(_LAZY_ASYNC_STUBS);

const _LAZY_STUB_NAMESPACE = Object.create(null);

function _ensureLazyStubNamespaceOnGlobal() {
  if (!Object.prototype.hasOwnProperty.call(globalThis, "__HUGUR_LAZY_STUBS__")) {
    try {
      Object.defineProperty(globalThis, "__HUGUR_LAZY_STUBS__", {
        value: _LAZY_STUB_NAMESPACE,
        writable: false,
        configurable: true,
        enumerable: false,
      });
    } catch {
      /* ignore read-only host globals */
    }
  }
}

/**
 * Register a frozen allow-listed async proxy on `globalThis` (non-enumerable) and
 * `globalThis.__HUGUR_LAZY_STUBS__` that loads a feature on first call and forwards
 * to the real implementation.
 * @param {string} fnName
 * @param {string} featureKey
 */
export function registerLazyAsyncStub(fnName, featureKey) {
  if (
    typeof fnName !== "string" ||
    typeof featureKey !== "string" ||
    _DISALLOWED_GLOBAL_KEYS.has(fnName) ||
    fnName in Object.prototype ||
    !_ALLOWED_LAZY_STUBS.has(fnName) ||
    _ALLOWED_LAZY_STUBS.get(fnName) !== featureKey ||
    !_hasRegistryEntry(featureKey)
  ) {
    throw new Error(`Unregistered lazy async stub: ${String(fnName)} -> ${String(featureKey)}`);
  }
  if (!_isTestOrWebdriverRuntime()) return;
  if (
    typeof globalThis[fnName] === "function" ||
    (Object.prototype.hasOwnProperty.call(globalThis, fnName) && globalThis[fnName] !== undefined)
  ) {
    return;
  }
  const stub = async function (...args) {
    const mod = await ensureFeature(featureKey);
    const realFn = (mod && typeof mod[fnName] === "function" ? mod[fnName] : null) || globalThis[fnName];
    if (typeof realFn === "function" && realFn !== stub) {
      return realFn.apply(this, args);
    }
    console.warn(`[feature_loader] Lazy stub "${fnName}" could not resolve implementation from feature "${featureKey}".`);
    return undefined;
  };
  stub.__hugurLazyStub = featureKey;
  Object.freeze(stub);
  _ensureLazyStubNamespaceOnGlobal();
  _LAZY_STUB_NAMESPACE[fnName] = stub;
  try {
    Object.defineProperty(globalThis, fnName, {
      value: stub,
      writable: true,
      configurable: true,
      enumerable: false,
    });
  } catch {
    // Ignore non-configurable properties
  }
}

let _lazyTriggersWired = false;

/**
 * Wire capture-phase DOM triggers and keyboard shortcuts so the first user
 * interaction with any deferred drawer, popover, or modal transparently loads
 * its feature bundle, runs its initializer, and replays the interaction.
 */
export function setupLazyFeatureTriggers() {
  if (_isTestOrWebdriverRuntime()) {
    for (const [fnName, featureKey] of _LAZY_ASYNC_STUBS) {
      registerLazyAsyncStub(fnName, featureKey);
    }
    if (!("assistantPresets" in globalThis)) {
      try {
        Object.defineProperty(globalThis, "assistantPresets", {
          value: [],
          writable: true,
          configurable: true,
          enumerable: false,
        });
      } catch {
        /* ignore read-only host globals */
      }
    }
    if (!("activePresetId" in globalThis)) {
      try {
        Object.defineProperty(globalThis, "activePresetId", {
          get() {
            const presetsMod = getLoadedFeatureModule("presets");
            if (presetsMod && typeof presetsMod.activePresetId === "string") {
              return presetsMod.activePresetId;
            }
            try {
              return (typeof localStorage !== "undefined" && localStorage.getItem("hugur_active_preset_id")) || "";
            } catch {
              return "";
            }
          },
          set(next) {
            const normalized = typeof next === "string" ? next.trim() : "";
            const presetsMod = getLoadedFeatureModule("presets");
            if (presetsMod && typeof presetsMod.__set_activePresetId === "function") {
              presetsMod.__set_activePresetId(normalized);
            }
            try {
              if (typeof localStorage !== "undefined") {
                if (normalized) {
                  localStorage.setItem("hugur_active_preset_id", normalized);
                } else {
                  localStorage.removeItem("hugur_active_preset_id");
                }
              }
            } catch {
              /* ignore */
            }
          },
          configurable: true,
          enumerable: false,
        });
      } catch {
        /* ignore read-only host globals */
      }
    }
    if (typeof globalThis.openDeveloperLogDrawer !== "function") {
      const devLogOpenStub = function (opts = {}) {
        const drawer = typeof document !== "undefined" ? document.getElementById("developer-log-drawer") : null;
        if (drawer) {
          const active = document.activeElement;
          const prevFocus =
            active && active instanceof HTMLElement && !drawer.contains(active)
              ? active
              : null;
          const disclosureCtrl = globalThis.DisclosureOverlayController;
          if (disclosureCtrl) {
            if (!disclosureCtrl.has("developer-log-drawer")) {
              disclosureCtrl.register("developer-log-drawer", {
                panel: "#developer-log-drawer",
                triggers: [],
                hiddenClass: "hidden",
                initialFocus: "#log-search-input",
                restoreFocusFallback: "#engine-ready-btn",
                closeOnOutsideClick: false,
                closeOnEscape: true,
                onClose: (_panel, closeOpts) => {
                  if (!closeOpts || !closeOpts._fromDevLogClose) {
                    callIfLoaded("health_logs", "stopDeveloperLogStream");
                  }
                },
              });
            }
            disclosureCtrl.open("developer-log-drawer", {
              ...opts,
              trigger: opts.trigger || prevFocus || undefined,
            });
          } else {
            drawer.classList.remove("hidden");
            drawer.removeAttribute("inert");
            try { drawer.inert = false; } catch { /* ignore */ }
            drawer.setAttribute("aria-hidden", "false");
            const focusTarget =
              document.getElementById("log-search-input") ||
              document.getElementById("log-close-btn");
            if (focusTarget && typeof focusTarget.focus === "function") {
              focusTarget.focus();
            }
          }
        }
        return ensureFeature("health_logs").then((mod) => {
          if (mod && typeof mod.renderDevLogDrawerBody === "function") {
            mod.renderDevLogDrawerBody(true);
          }
          if (mod && typeof mod.startDeveloperLogStream === "function") {
            mod.startDeveloperLogStream();
          }
        });
      };
      devLogOpenStub.__hugurLazyStub = "health_logs";
      Object.freeze(devLogOpenStub);
      _ensureLazyStubNamespaceOnGlobal();
      _LAZY_STUB_NAMESPACE.openDeveloperLogDrawer = devLogOpenStub;
      try {
        Object.defineProperty(globalThis, "openDeveloperLogDrawer", {
          value: devLogOpenStub,
          writable: true,
          configurable: true,
          enumerable: false,
        });
      } catch {
        /* ignore read-only host globals */
      }
    }
  }

  if (_lazyTriggersWired || typeof document === "undefined" || typeof document.addEventListener !== "function") {
    return;
  }
  _lazyTriggersWired = true;

  const CLICK_TRIGGERS = [
    { selector: "#engine-ready-btn", feature: "health_logs" },
    { selector: "#security-drawer-toggle", feature: "trust_drawer" },
    { selector: "#btn-toggle-documents-drawer", feature: "documents_drawer" },
    { selector: "#btn-import-chat-history", feature: "import_modal" },
    { selector: "#btn-toggle-prompts-drawer", feature: "compare" },
    { selector: "#custom-model-trigger", feature: "hardware_fit" },
    { selector: "#btn-chat-tools", feature: "hardware_fit" },
    { selector: "#btn-chat-options", feature: "hardware_fit" },
    { selector: "#btn-open-presets-drawer, #btn-manage-presets, [data-action='open-presets-drawer']", feature: "presets" },
    { selector: "#btn-compare-mode-toggle, #compare-mode-toggle", feature: "compare" },
    { selector: "#btn-zero-key-setup, [data-zero-key-preset]", feature: "workspace_providers" },
    { selector: "#btn-toggle-projects-workspaces-drawer", feature: "workspace_providers" },
    { selector: ".cowork-subnav-btn", feature: "updater_controller" },
  ];

  document.addEventListener(
    "click",
    (e) => {
      if (!e || !e.target || typeof e.target.closest !== "function") return;
      for (const trigger of CLICK_TRIGGERS) {
        if (isFeatureLoaded(trigger.feature)) continue;
        const el = e.target.closest(trigger.selector);
        if (!el) continue;
        e.preventDefault();
        e.stopImmediatePropagation();
        ensureFeature(trigger.feature)
          .then(() => {
            if (el.isConnected && typeof el.click === "function") {
              el.click();
            }
          })
          .catch((err) => {
            console.warn(`[feature_loader] failed to load ${trigger.feature}:`, err);
          });
        return;
      }
      const previewToggle = e.target.closest("#btn-toggle-preview-drawer");
      if (previewToggle && !globalThis.HugurArtifactPreviewHost) {
        e.preventDefault();
        e.stopImmediatePropagation();
        ensurePreviewHost("artifact_preview")
          .then(() => {
            if (previewToggle.isConnected && typeof previewToggle.click === "function") {
              previewToggle.click();
            }
          })
          .catch((err) => {
            console.warn("[feature_loader] failed to load artifact_preview host:", err);
          });
        return;
      }
    },
    true
  );
}
