// HUGUR Studio ES Module: state/store.js

export function invokeTauri(cmd, args = {}) {
  try {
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

export const uiState = {
  _visibilityListeners: new Set(),
  API_BASE: "http://127.0.0.1:8765",
  _activeHwProfile: "auto_balanced",
  _activeOfficeRunId: "",
  _activeOfficeSubscription: null,
  _activeReadAloud: null,
  _activeTriggerLabel: "Auto (Balanced Routing)",
  _agencyDirectoryRendered: false,
  _detectedPlatformOs: "unknown",
  _historyRenderGen: 0,
  _hwProfileInitialized: false,
  _ignoreProgrammaticMessagesScroll: false,
  _isSoftwareUpdateActive: false,
  _lastOfficeControlSnapshot: null,
  _lastOfficeState: null,
  _lastRuntimeSnapshot: null,
  _latestFitMatrixByModel: {},
  _latestMemoryStatus: null,
  _mcpExpandedToolKeys: new Set(),
  _mcpSelectedServerName: "",
  _mcpStudioLiveTools: [],
  _mcpStudioProbeCache: {},
  _mcpStudioServers: [],
  _memOptTimer: null,
  _modalA11yController: null,
  _modalA11yInitialized: false,
  _officeAutoFollow: true,
  _officeRenderDirty: false,
  _paiModalActiveClose: null,
  _pendingDictationRecovery: null,
  _pendingPreloadModel: null,
  _pendingRemoveOfficeRole: null,
  _programmaticMessagesScrollToken: 0,
  _runtimeSseConnected: false,
  _runtimeSseController: null,
  _scanExternalWorkspaceSkills: false,
  _selectedOfficeRole: "project_manager",
  _sseConnected: false,
  activeDagState: {
  sessionId: null,
  activeTopicId: null,
  branches: [],
  activePath: [],
},
  activeDownloadBytes: "0 MB / 0 MB",
  activeDownloadPct: 0,
  activeDownloadSpeed: "",
  activeDownloadStatus: "",
  activeDownloadingModelTag: null,
  activeDragPayload: null,
  activeFolderMenu: null,
  activeFolderMenuAnchor: null,
  activeFolderMenuRow: null,
  activeFolderSettingsId: null,
  activeFollowupGhostText: "",
  activeModel: "llama3.2:3b",
  activePresetId: "",
  activeProjectFiles: [],
  activeProjectFilesPath: "",
  activeProjectName: "",
  activeProjectPath: "",
  activeRagCollectionIds: [],
  activeRowExportMenu: null,
  activeRowExportRow: null,
  activeSessionId: null,
  activeSlashIndex: 0,
  activeTagPopover: null,
  activeTagPopoverAnchor: null,
  activeTagPopoverRow: null,
  activeTagPopoverSessionId: null,
  agencyCatalog: [],
  agencyCatalogLoaded: false,
  agencyDivisions: [],
  assistantPresets: [],
  attachmentInspectorCollapsed: false,
  availableModels: [],
  chatDrafts: {},
  chatFolders: [],
  chatHistory: [],
  chatHistoryReadyPromise: null,
  chatHistorySearchQuery: "",
  chatSelectionMode: false,
  chatSessions: [],
  compareMode: false,
  compareModels: (() => {
  try {
    const raw = localStorage.getItem("hugur_compare_models");
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((m) => typeof m === "string" && m.trim()).slice(0, 4) : [];
  } catch {
    return [];
  }
})(),
  currentChatAttachments: [],
  currentColorMode: "dark",
  currentDeliverables: { plan: "", specialist: "", code: {}, qa: "" },
  currentInstallTargetModel: null,
  currentInstallTargetPath: "",
  currentTab: "chat",
  deliverablesTabController: null,
  editingFolderId: null,
  editingSessionId: null,
  editingSessionReturnSelector: null,
  isChatInputComposing: false,
  isDownloadPaused: false,
  isMessagesListSticky: true,
  isModelDownloading: false,
  lastAnnouncedEditorState: "",
  lastRenderedVisibleSessionIds: [],
  lastSentPrompt: "",
  lastSidebarClickAt: 0,
  lastSidebarClickId: null,
  latestPreflightData: null,
  latestRecommendedModels: [],
  openOnlineConsentModalFn: null,
  pendingAttachmentParses: [],
  pendingDeleteBtn: null,
  pendingDeleteModel: null,
  pendingOnlineConsentMode: null,
  pendingRemoveProviderId: null,
  pendingRemoveProviderName: null,
  pendingZeroKeyPreset: null,
  preflightDismissed: false,
  projectEditorLoadSeq: 0,
  projectsData: { active_project: "", projects: [] },
  ragCollections: [],
  ragCollectionsError: "",
  ragCollectionsLoadedOnce: false,
  ragCollectionsLoading: false,
  ragEmbeddingStatus: {
  available: false,
  model: "",
  mode: "fts5_bm25",
  recommended_model: "nomic-embed-text",
},
  ragPendingUploadSeq: 0,
  ragPendingUploads: [],
  ragTargetUploadCollectionId: "",
  recommendedCategoryFilter: "all",
  recommendedSearchQuery: "",
  selectionAnchorId: null,
  serverContextWindow: 16384,
  serverVisionReady: false,
  teamRosterData: [],
};


/**
 * PAI Studio Desktop UI Client Application.
 * Communicates with local loopback bridge server on dynamic loopback port with token auth.
 */


export function resolveLoopbackApiBase(port = 8765) {
  const parsedPort = String(port || "8765").trim();
  let host = "127.0.0.1";
  try {
    const locHost = window.location && window.location.hostname ? window.location.hostname.toLowerCase() : "";
    if (locHost === "localhost") {
      host = "localhost";
    }
  } catch { /* ignore */ }
  return `http://${host}:${parsedPort}`;
}

try {
  const loc = window.location;
  if (loc && (loc.hostname === "localhost" || loc.hostname === "127.0.0.1") && loc.port) {
    uiState.API_BASE = `http://${loc.hostname}:${loc.port}`;
  } else {
    uiState.API_BASE = resolveLoopbackApiBase(8765);
  }
} catch { /* ignore */ }

// Keep loopback bridge token in private IIFE closure scope (never exposed on window)
// and wrap window.fetch to inject X-PAI-Token only for API_BASE origin and rewrite default bridge port if bound port changes.
export const _bridgeAuth = (() => {
  let _token = "";
  const _originalFetch = window.fetch;
  const DEFAULT_BRIDGE_ORIGINS = new Set([
    "http://127.0.0.1:8765",
    "http://localhost:8765",
  ]);

  function _getBridgeOrigin() {
    try {
      const parsed = new URL(uiState.API_BASE);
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

  window.fetch = async function(resource, init) {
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

  return Object.freeze({
    setToken(nextToken) {
      if (typeof nextToken === "string" && nextToken) {
        _token = nextToken;
      }
    },
    hasToken() {
      return Boolean(_token);
    },
  });
})();

// Sanitizes external URLs before inserting into anchor href attributes (FINDING-09)
export function sanitizeUrl(rawUrl) {
  return window.HugurMarkdownCore.sanitizeUrl(rawUrl);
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

export const _originalWindowOpen = window.open ? window.open.bind(window) : null;

export async function hugurOpenExternalUrl(rawUrl) {
  const safe = sanitizeUrl(rawUrl);
  if (!safe || safe === "#" || !/^https?:\/\//i.test(safe)) {
    if (typeof globalThis.showToast === "function") {
      globalThis.showToast("Blocked unsupported or unsafe URL.", "warning");
    }
    return false;
  }
  const isTauri = Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  if (isTauri && uiState.API_BASE && _bridgeAuth.hasToken()) {
    try {
      const resp = await fetch(`${uiState.API_BASE}/api/desktop/open_url`, {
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
  if (_originalWindowOpen) {
    try {
      _originalWindowOpen(safe, "_blank", "noopener,noreferrer");
      return true;
    } catch { /* ignore */ }
  }
  return false;
}
window.hugurOpenExternalUrl = hugurOpenExternalUrl;

// Route window.open("https://...", "_blank") inside Tauri WebView2 to host default browser cleanly
if (window.__TAURI__ || window.__TAURI_INTERNALS__) {
  window.open = function (url, target, features) {
    if (typeof url === "string" && /^https?:\/\//i.test(url.trim())) {
      hugurOpenExternalUrl(url.trim());
      return null;
    }
    return _originalWindowOpen ? _originalWindowOpen(url, target, features) : null;
  };
}

document.addEventListener("click", (ev) => {
  const anchor = ev.target && ev.target.closest ? ev.target.closest('a[target="_blank"][href]') : null;
  if (!anchor) return;
  const href = anchor.getAttribute("href") || "";
  if (/^https?:\/\//i.test(href) && (window.__TAURI__ || window.__TAURI_INTERNALS__)) {
    ev.preventDefault();
    hugurOpenExternalUrl(href);
  }
});

export async function initBridgeConfig() {
  // 1. Try URL hash (used by browser app mode: #token=...&port=...)
  try {
    const hash = window.location.hash;
    if (hash && hash.length > 1) {
      const params = new URLSearchParams(hash.replace(/^#/, ""));
      const hashToken = params.get("token");
      const hashPort = params.get("port");
      if (hashToken) _bridgeAuth.setToken(hashToken);
      if (hashPort) uiState.API_BASE = resolveLoopbackApiBase(hashPort);
    }
  } catch { /* ignore */ }

  // 2. Try Tauri IPC command get_bridge_config
  try {
    const cfg = await invokeTauri("get_bridge_config");
    if (cfg && typeof cfg === "object") {
      if (cfg.port) uiState.API_BASE = resolveLoopbackApiBase(cfg.port);
      if (cfg.token) _bridgeAuth.setToken(cfg.token);
    }
  } catch { /* ignore */ }

  window.__HUGUR_API_BASE__ = uiState.API_BASE;
}
