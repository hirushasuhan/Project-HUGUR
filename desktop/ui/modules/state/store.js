// HUGUR Studio ES Module: state/store.js
import {
  installTauriWindowOpenInterceptor,
  installWindowFetchInterceptor,
  syncLegacyApiBaseGlobal,
} from "../compat/globals.js";

export let _visibilityListeners = new Set();

export function escapeHtml(text) {
  if (typeof window !== "undefined" && window.HugurMarkdownCore?.escapeHtml) {
    return window.HugurMarkdownCore.escapeHtml(text);
  }
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// Shared runtime state (replaces legacy window.__* / globalThis.* cross-module globals)
export let hugurCapabilities = null;
export let currentOpenFile = null;
export let cloudProviders = [];
export let cloudHealth = null;
export let configuredCloudModels = [];
export let trustedLoopbackPorts = [];
export let allowedLoopbackPorts = [];
export let modelsHydratedOnce = false;
export let lastTeamRosterState = null;

export function setHugurCapabilities(next) {
  hugurCapabilities = next ?? null;
  return hugurCapabilities;
}
export function setCurrentOpenFile(next) {
  currentOpenFile = next ?? null;
  return currentOpenFile;
}
export function setCloudProviders(next) {
  cloudProviders = Array.isArray(next) ? next : [];
  return cloudProviders;
}
export function setCloudHealth(next) {
  cloudHealth = next ?? null;
  return cloudHealth;
}
export function setConfiguredCloudModels(next) {
  configuredCloudModels = Array.isArray(next) ? next : [];
  return configuredCloudModels;
}
export function setTrustedLoopbackPorts(next) {
  trustedLoopbackPorts = Array.isArray(next) ? next : [];
  return trustedLoopbackPorts;
}
export function setAllowedLoopbackPorts(next) {
  allowedLoopbackPorts = Array.isArray(next) ? next : [];
  return allowedLoopbackPorts;
}
export function setModelsHydratedOnce(next) {
  modelsHydratedOnce = Boolean(next);
  return modelsHydratedOnce;
}
export function setLastTeamRosterState(next) {
  lastTeamRosterState = next ?? null;
  return lastTeamRosterState;
}

// Lightweight cross-module action registry (replaces ad-hoc window.<fn> globals)
export const uiActionHandlers = Object.create(null);

export function registerUiActionHandlers(handlers) {
  if (!handlers || typeof handlers !== "object") return;
  for (const [key, fn] of Object.entries(handlers)) {
    if (fn !== undefined) {
      uiActionHandlers[key] = fn;
    }
  }
}

export function invokeTauri(cmd, args = {}) {
  try {
    if (typeof window === "undefined") return Promise.resolve(null);
    if (window.__TAURI__?.core?.invoke) {
      return window.__TAURI__.core.invoke(cmd, args);
    }
    if (window.__TAURI__?.invoke) {
      return window.__TAURI__.invoke(cmd, args);
    }
    if (window.__TAURI_INTERNALS__?.invoke) {
      return window.__TAURI_INTERNALS__.invoke(cmd, args);
    }
  } catch (err) {
    console.warn("Tauri invoke error:", cmd, err);
  }
  return Promise.resolve(null);
}


/**
 * PAI Studio Desktop UI Client Application.
 * Communicates with local loopback bridge server on dynamic loopback port with token auth.
 */


export let API_BASE = "http://127.0.0.1:8765";
export function resolveLoopbackApiBase(port = 8765) {
  const parsedPort = String(port || "8765").trim();
  let host = "127.0.0.1";
  try {
    const locHost =
      typeof window !== "undefined" &&
      window.location &&
      window.location.hostname
        ? window.location.hostname.toLowerCase()
        : "";
    if (locHost === "localhost") {
      host = "localhost";
    }
  } catch { /* ignore */ }
  return `http://${host}:${parsedPort}`;
}

if (typeof window !== "undefined") {
  try {
    const loc = window.location;
    if (loc && (loc.hostname === "localhost" || loc.hostname === "127.0.0.1") && loc.port) {
      API_BASE = `http://${loc.hostname}:${loc.port}`;
    } else {
      API_BASE = resolveLoopbackApiBase(8765);
    }
  } catch { /* ignore */ }
}

// Keep loopback bridge token in private IIFE closure scope (never exposed on window)
// and wrap window.fetch to inject X-PAI-Token only for API_BASE origin and rewrite default bridge port if bound port changes.
export const _bridgeAuth = (() => {
  let _token = "";
  let _fetchInstalled = false;
  const DEFAULT_BRIDGE_ORIGINS = new Set([
    "http://127.0.0.1:8765",
    "http://localhost:8765",
  ]);

  function _getBridgeOrigin() {
    try {
      const parsed = new URL(API_BASE);
      return parsed.origin && parsed.origin !== "null" ? parsed.origin : null;
    } catch {
      return null;
    }
  }

  function _resolveTargetUrl(target) {
    let raw;
    if (typeof target === "string") {
      raw = target;
    } else if (typeof URL !== "undefined" && target instanceof URL) {
      raw = target.href;
    } else if (typeof Request !== "undefined" && target instanceof Request) {
      raw = target.url;
    } else {
      return null;
    }
    try {
      const base =
        typeof window !== "undefined" &&
        window.location &&
        typeof window.location.href === "string" &&
        window.location.href
          ? window.location.href
          : undefined;
      return base ? new URL(raw, base) : new URL(raw);
    } catch {
      return null;
    }
  }

  function _rewriteDefaultBridgeUrl(rawUrl) {
    const bridgeOrigin = _getBridgeOrigin();
    if (!bridgeOrigin) {
      return rawUrl;
    }
    try {
      const parsed = new URL(rawUrl);
      if (DEFAULT_BRIDGE_ORIGINS.has(parsed.origin) && parsed.origin !== bridgeOrigin) {
        return `${bridgeOrigin}${parsed.pathname}${parsed.search}${parsed.hash}`;
      }
    } catch {
      return rawUrl;
    }
    return rawUrl;
  }

  function _isBridgeTarget(target) {
    const bridgeOrigin = _getBridgeOrigin();
    if (!bridgeOrigin) {
      return false;
    }
    const resolved = _resolveTargetUrl(target);
    if (!resolved || !resolved.origin || resolved.origin === "null") {
      return false;
    }
    return resolved.origin === bridgeOrigin;
  }

  function installFetchHook() {
    if (_fetchInstalled) return true;
    _fetchInstalled = installWindowFetchInterceptor((_originalFetch) => {
      return async function (resource, init) {
        let url = resource;
        if (typeof resource === "string") {
          url = _rewriteDefaultBridgeUrl(resource);
        } else if (typeof URL !== "undefined" && resource instanceof URL) {
          const rewritten = _rewriteDefaultBridgeUrl(resource.href);
          if (rewritten !== resource.href) {
            url = new URL(rewritten);
          }
        } else if (typeof Request !== "undefined" && resource instanceof Request) {
          const reqUrl = _rewriteDefaultBridgeUrl(resource.url);
          if (reqUrl !== resource.url) {
            url = new Request(reqUrl, resource);
          }
        }

        if (_token && _isBridgeTarget(url)) {
          const nextInit = init ? { ...init } : {};
          const existingHeaders = nextInit.headers;
          if (existingHeaders instanceof Headers) {
            const headers = new Headers(existingHeaders);
            if (!headers.has("X-PAI-Token")) {
              headers.set("X-PAI-Token", _token);
            }
            nextInit.headers = headers;
          } else if (Array.isArray(existingHeaders)) {
            const headers = existingHeaders.slice();
            if (!headers.some(([k]) => String(k).toLowerCase() === "x-pai-token")) {
              headers.push(["X-PAI-Token", _token]);
            }
            nextInit.headers = headers;
          } else if (existingHeaders && typeof existingHeaders === "object") {
            const headers = { ...existingHeaders };
            if (!Object.keys(headers).some((k) => k.toLowerCase() === "x-pai-token")) {
              headers["X-PAI-Token"] = _token;
            }
            nextInit.headers = headers;
          } else if (typeof Request !== "undefined" && url instanceof Request) {
            const headers = new Headers(url.headers);
            if (!headers.has("X-PAI-Token")) {
              headers.set("X-PAI-Token", _token);
            }
            nextInit.headers = headers;
          } else {
            nextInit.headers = { "X-PAI-Token": _token };
          }
          return _originalFetch.call(this, url, nextInit);
        }

        return init === undefined
          ? _originalFetch.call(this, url)
          : _originalFetch.call(this, url, init);
      };
    });
    return _fetchInstalled;
  }

  return Object.freeze({
    setToken(nextToken) {
      if (typeof nextToken === "string" && nextToken) {
        _token = nextToken;
      }
    },
    hasToken() {
      return Boolean(_token);
    },
    installFetchHook,
  });
})();

// Sanitizes external URLs before inserting into anchor href attributes (FINDING-09)
export function sanitizeUrl(rawUrl) {
  if (typeof window !== "undefined" && window.HugurMarkdownCore?.sanitizeUrl) {
    return window.HugurMarkdownCore.sanitizeUrl(rawUrl);
  }
  const s = String(rawUrl || "").trim();
  if (/^https?:\/\//i.test(s)) return s;
  return "#";
}

// Strict validator for generated image data URLs and local image paths
export function sanitizeImageDataUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== "string") return "";
  const trimmed = rawUrl.trim();
  if (/^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/i.test(trimmed)) {
    return trimmed;
  }
  if (/^\/(?:generated_images|assets)\/[A-Za-z0-9._-]+$/i.test(trimmed) && !trimmed.includes("..")) {
    return trimmed;
  }
  return "";
}

export let _originalWindowOpen = null;
let _storeBrowserHooksInitialized = false;

export async function hugurOpenExternalUrl(rawUrl) {
  const safe = sanitizeUrl(rawUrl);
  if (!safe || safe === "#" || !/^https?:\/\//i.test(safe)) {
    if (typeof globalThis.showToast === "function") {
      globalThis.showToast("Blocked unsupported or unsafe URL.", "warning");
    }
    return false;
  }
  const isTauri =
    typeof window !== "undefined" &&
    Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  if (isTauri && API_BASE && _bridgeAuth.hasToken()) {
    try {
      const resp = await fetch(`${API_BASE}/api/desktop/open_url`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: safe }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data && data.opened) {
        return true;
      }
      if (data && data.error && typeof globalThis.showToast === "function") {
        globalThis.showToast(data.error, "warning");
        return false;
      }
    } catch { /* ignore */ }
  }
  const openFn =
    _originalWindowOpen ||
    (typeof window !== "undefined" && typeof window.open === "function"
      ? window.open.bind(window)
      : null);
  if (openFn) {
    try {
      openFn(safe, "_blank", "noopener,noreferrer");
      return true;
    } catch { /* ignore */ }
  }
  return false;
}

/**
 * Lazily install browser-only hooks (`window.fetch` auth wrapper, Tauri `window.open`
 * router, and external anchor click delegate). Safe to skip when imported in bare Node.js.
 */
export function initStoreBrowserHooks() {
  if (_storeBrowserHooksInitialized) return;
  _storeBrowserHooksInitialized = true;

  _bridgeAuth.installFetchHook();
  _originalWindowOpen = installTauriWindowOpenInterceptor((originalOpen) => {
    return function (url, target, features) {
      if (typeof url === "string" && /^https?:\/\//i.test(url.trim())) {
        hugurOpenExternalUrl(url.trim());
        return null;
      }
      return originalOpen ? originalOpen(url, target, features) : null;
    };
  });

  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("click", (ev) => {
      const anchor =
        ev.target && ev.target.closest
          ? ev.target.closest('a[target="_blank"][href]')
          : null;
      if (!anchor) return;
      const href = anchor.getAttribute("href") || "";
      if (
        /^https?:\/\//i.test(href) &&
        typeof window !== "undefined" &&
        (window.__TAURI__ || window.__TAURI_INTERNALS__)
      ) {
        ev.preventDefault();
        hugurOpenExternalUrl(href);
      }
    });
  }
}

export async function initBridgeConfig() {
  initStoreBrowserHooks();
  // 1. Try URL hash (used by browser app mode: #token=...&port=...)
  if (typeof window !== "undefined") {
    try {
      const hash = window.location?.hash;
      if (hash && hash.length > 1) {
        const params = new URLSearchParams(hash.replace(/^#/, ""));
        const hashToken = params.get("token");
        const hashPort = params.get("port");
        if (hashToken) _bridgeAuth.setToken(hashToken);
        if (hashPort) API_BASE = resolveLoopbackApiBase(hashPort);
      }
    } catch { /* ignore */ }
  }

  // 2. Try Tauri IPC command get_bridge_config
  try {
    const cfg = await invokeTauri("get_bridge_config");
    if (cfg && typeof cfg === "object") {
      if (cfg.port) API_BASE = resolveLoopbackApiBase(cfg.port);
      if (cfg.token) _bridgeAuth.setToken(cfg.token);
    }
  } catch { /* ignore */ }

  syncLegacyApiBaseGlobal(API_BASE);
}

// Cross-module state setters
let _fallbackActivePresetId = null;

export function getStoredActivePresetId() {
  if (_fallbackActivePresetId !== null) return _fallbackActivePresetId;
  try {
    const stored =
      typeof localStorage !== "undefined" ? localStorage.getItem("hugur_active_preset_id") : "";
    _fallbackActivePresetId = typeof stored === "string" ? stored.trim() : "";
  } catch {
    _fallbackActivePresetId = "";
  }
  return _fallbackActivePresetId;
}

export function setStoredActivePresetId(nextPresetId) {
  const normalized = typeof nextPresetId === "string" ? nextPresetId.trim() : "";
  _fallbackActivePresetId = normalized;
  try {
    if (typeof localStorage !== "undefined") {
      if (normalized) {
        localStorage.setItem("hugur_active_preset_id", normalized);
      } else {
        localStorage.removeItem("hugur_active_preset_id");
      }
    }
  } catch { /* ignore */ }
  return normalized;
}

export function __set__visibilityListeners(next) {
  _visibilityListeners = next;
  return _visibilityListeners;
}
export function __set_API_BASE(next) {
  API_BASE = next;
  return API_BASE;
}
