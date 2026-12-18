/**
 * PAI Studio Desktop UI Client Application.
 * Communicates with local loopback bridge server on dynamic loopback port with token auth.
 */

let API_BASE = "http://127.0.0.1:8765";

// Keep loopback bridge token in private IIFE closure scope (never exposed on window)
// and wrap window.fetch to inject X-PAI-Token only for API_BASE origin and rewrite default bridge port if bound port changes.
const _bridgeAuth = (() => {
  let _token = "";
  const _originalFetch = window.fetch;
  const DEFAULT_BRIDGE_ORIGIN = "http://127.0.0.1:8765";

  function _getBridgeOrigin() {
    try {
      const parsed = new URL(API_BASE);
      return parsed.origin && parsed.origin !== "null" ? parsed.origin : null;
    } catch (_) {
      return null;
    }
  }

  function _resolveTargetUrl(target) {
    let raw = "";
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
    } catch (_) {
      return null;
    }
  }

  function _rewriteDefaultBridgeUrl(rawUrl) {
    const bridgeOrigin = _getBridgeOrigin();
    if (!bridgeOrigin || bridgeOrigin === DEFAULT_BRIDGE_ORIGIN) {
      return rawUrl;
    }
    try {
      const parsed = new URL(rawUrl);
      if (parsed.origin === DEFAULT_BRIDGE_ORIGIN) {
        return `${bridgeOrigin}${parsed.pathname}${parsed.search}${parsed.hash}`;
      }
    } catch (_) {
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
function sanitizeUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== "string") return "#";
  const trimmed = rawUrl.trim();
  const lower = trimmed.toLowerCase();
  if (lower.startsWith("javascript:") || lower.startsWith("vbscript:") || lower.startsWith("data:")) {
    return "#";
  }
  if (/^(https?:|mailto:|file:|\/|\.\/|#)/i.test(trimmed)) {
    return trimmed;
  }
  return "#";
}

// Strict validator for generated image data URLs and local image paths
function sanitizeImageDataUrl(rawUrl) {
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

const _originalWindowOpen = window.open ? window.open.bind(window) : null;

async function hugurOpenExternalUrl(rawUrl) {
  const safe = sanitizeUrl(rawUrl);
  if (!safe || safe === "#" || !/^https?:\/\//i.test(safe)) {
    if (typeof showToast === "function") {
      showToast("Blocked unsupported or unsafe URL.", "warning");
    }
    return false;
  }
  const isTauri = Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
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
      if (data && data.error && typeof showToast === "function") {
        showToast(data.error, "warning");
        return false;
      }
    } catch (_) {}
  }
  if (_originalWindowOpen) {
    try {
      _originalWindowOpen(safe, "_blank", "noopener,noreferrer");
      return true;
    } catch (_) {}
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

async function initBridgeConfig() {
  // 1. Try URL hash (used by browser app mode: #token=...&port=...)
  try {
    const hash = window.location.hash;
    if (hash && hash.length > 1) {
      const params = new URLSearchParams(hash.replace(/^#/, ""));
      const hashToken = params.get("token");
      const hashPort = params.get("port");
      if (hashToken) _bridgeAuth.setToken(hashToken);
      if (hashPort) API_BASE = `http://127.0.0.1:${hashPort}`;
    }
  } catch (_) {}

  // 2. Try Tauri IPC command get_bridge_config
  try {
    const cfg = await invokeTauri("get_bridge_config");
    if (cfg && typeof cfg === "object") {
      if (cfg.port) API_BASE = `http://127.0.0.1:${cfg.port}`;
      if (cfg.token) _bridgeAuth.setToken(cfg.token);
    }
  } catch (_) {}

  window.__HUGUR_API_BASE__ = API_BASE;
}

// State
let currentTab = "chat";
let activeModel = "llama3.2:3b";
let activeProjectPath = "";
let activeProjectName = "";
let currentOpenFile = "";
let chatHistory = [];
let availableModels = [];
let lastSentPrompt = "";
let projectsData = { active_project: "", projects: [] };
let teamRosterData = [];
let currentDeliverables = { plan: "", specialist: "", code: {}, qa: "" };

// SVG Icon Library
const SVG_ICONS = {
  check: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg>`,
  alert: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`,
  info: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg>`,
  trash: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
  folder: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>`,
  file: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"></path><polyline points="13 2 13 9 20 9"></polyline></svg>`,
  pm: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path><circle cx="8.5" cy="7" r="4"></circle><line x1="20" y1="8" x2="20" y2="14"></line><line x1="23" y1="11" x2="17" y2="11"></line></svg>`,
  dev: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="16 18 22 12 16 6"></polyline><polyline points="8 6 2 12 8 18"></polyline></svg>`,
  specialist: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"></path></svg>`,
  qa: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path><polyline points="9 12 11 14 15 10"></polyline></svg>`,
  shield: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path></svg>`,
  globe: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="2" y1="12" x2="22" y2="12"></line><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path></svg>`,
  users: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path><circle cx="9" cy="7" r="4"></circle><path d="M23 21v-2a4 4 0 0 0-3-3.87"></path><path d="M16 3.13a4 4 0 0 1 0 7.75"></path></svg>`,
  image: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>`,
  layers: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 2 7 12 12 22 7 12 2"></polygon><polyline points="2 17 12 22 22 17"></polyline><polyline points="2 12 12 17 22 12"></polyline></svg>`,
  cpu: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="2" ry="2"></rect><rect x="9" y="9" width="6" height="6"></rect><line x1="9" y1="1" x2="9" y2="4"></line><line x1="15" y1="1" x2="15" y2="4"></line><line x1="9" y1="20" x2="9" y2="23"></line><line x1="15" y1="20" x2="15" y2="23"></line><line x1="20" y1="9" x2="23" y2="9"></line><line x1="20" y1="14" x2="23" y2="14"></line><line x1="1" y1="9" x2="4" y2="9"></line><line x1="1" y1="14" x2="4" y2="14"></line></svg>`,
  retry: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>`,
};

// DOM Elements
const navItems = document.querySelectorAll(".nav-item");
const tabViews = document.querySelectorAll(".tab-view");
const serverStatusDot = document.getElementById("server-status-dot");
const serverStatusText = document.getElementById("server-status-text");
const headerModelSelect = document.getElementById("header-model-select");
const headerProjectSelect = document.getElementById("header-project-select");
const btnHeaderBrowseFolder = document.getElementById("btn-header-browse-folder");
const toggleInternet = document.getElementById("toggle-internet");
const toggleFactcheck = document.getElementById("toggle-factcheck");
const btnOpenSettings = document.getElementById("btn-open-settings");

// Chat DOM
const messagesList = document.getElementById("messages-list");
const chatForm = document.getElementById("chat-form");
const chatInput = document.getElementById("chat-input");
const btnSend = document.getElementById("btn-send");
const chatProjectBanner = document.getElementById("chat-project-banner");
const chatProjectName = document.getElementById("chat-project-name");
const chatProjectPath = document.getElementById("chat-project-path");
const btnClearChatProj = document.getElementById("btn-clear-chat-proj");
const btnAttachFile = document.getElementById("btn-attach-file");
const chatFileInput = document.getElementById("chat-file-input");
const chatAttachmentsTray = document.getElementById("chat-attachments-tray");
const chatDropOverlay = document.getElementById("chat-drop-overlay");

// Chat History & Saved Sessions DOM
const chatHistorySidebar = document.getElementById("chat-history-sidebar");
const btnNewChat = document.getElementById("btn-new-chat");
const chatHistoryList = document.getElementById("chat-history-list");
const btnClearAllHistory = document.getElementById("btn-clear-all-history");
const btnToggleChatHistory = document.getElementById("btn-toggle-chat-history");
const currentChatTitle = document.getElementById("current-chat-title");

let currentChatAttachments = [];
let chatSessions = [];
let activeSessionId = null;

// Projects DOM
const createProjectForm = document.getElementById("create-project-form");
const projNameInput = document.getElementById("proj-name-input");
const projPathInput = document.getElementById("proj-path-input");
const btnBrowseProjFolder = document.getElementById("btn-browse-proj-folder");
const btnEmptyBrowseFolder = document.getElementById("btn-empty-browse-folder");
const projectsListContainer = document.getElementById("projects-list-container");
const savedProjectsCount = document.getElementById("saved-projects-count");
const currentOpenFilename = document.getElementById("current-open-filename");
const btnRefreshFiles = document.getElementById("btn-refresh-files");
const btnNewFile = document.getElementById("btn-new-file");
const btnSaveFile = document.getElementById("btn-save-file");
const fileTreeContainer = document.getElementById("file-tree-container");
const codeEditorTextarea = document.getElementById("code-editor-textarea");

// Team DOM
const teamRosterCards = document.getElementById("team-roster-cards");
const teamSprintForm = document.getElementById("team-sprint-form");
const teamTaskInput = document.getElementById("team-task-input");
const btnRunTeam = document.getElementById("btn-run-team");
const teamTargetProjNote = document.getElementById("team-target-proj-note");
const teamActivityFeed = document.getElementById("team-activity-feed");
const teamDeliverableView = document.getElementById("team-deliverable-view");
const delivTabBtns = document.querySelectorAll(".deliv-tab-btn");
const btnCopyDeliverable = document.getElementById("btn-copy-deliverable");

// Skills DOM
const skillsCatalogGrid = document.getElementById("skills-catalog-grid");

// Models DOM
const installedModelsList = document.getElementById("installed-models-list");
const recommendedModelsGrid = document.getElementById("recommended-models-grid");
const btnRefreshModels = document.getElementById("btn-refresh-models");
const pullModelNameInput = document.getElementById("pull-model-name");
const btnPullModel = document.getElementById("btn-pull-model");
const pullProgressContainer = document.getElementById("pull-progress-container");
const pullProgressBar = document.getElementById("pull-progress-bar");
const pullStatusText = document.getElementById("pull-status-text");
const pullPercentText = document.getElementById("pull-percent-text");

// Cloud DOM
const cloudForm = document.getElementById("cloud-model-form");
const cfgModelName = document.getElementById("cfg-model-name");
const cfgProviderUrl = document.getElementById("cfg-provider-url");
const cfgApiKey = document.getElementById("cfg-api-key");
const btnToggleKeyVis = document.getElementById("btn-toggle-key-visibility");
const saveStatusNotice = document.getElementById("save-model-status");
const configuredModelsList = document.getElementById("configured-models-list");
const configuredCountSpan = document.getElementById("configured-count");

// Antigravity Supervisor Log & Toggle (inside Unified Run Composer)
const antigravityLog = document.getElementById("antigravity-log");
const toggleAgTeamMode = document.getElementById("toggle-ag-team-mode");

// Toast Container & Modals
const toastContainer = document.getElementById("toast-container");
const settingsModal = document.getElementById("settings-modal");
const btnCloseSettings = document.getElementById("btn-close-settings");
const btnSaveSettings = document.getElementById("btn-save-settings");
const btnResetSettings = document.getElementById("btn-reset-settings");
const settingFontFamily = document.getElementById("setting-font-family");
const settingFontSize = document.getElementById("setting-font-size");

// Slash Commands & @Agent Mentions DOM
const slashCommandsPopup = document.getElementById("slash-commands-popup");
const slashCommandsList = document.getElementById("slash-commands-list");
const mentionAgentsPopup = document.getElementById("mention-agents-popup");
const mentionAgentsList = document.getElementById("mention-agents-list");
const mentionDivisionPills = document.getElementById("mention-division-pills");
const mentionPopupTitle = document.getElementById("mention-popup-title");
const chatAutocompleteStatus = document.getElementById("chat-autocomplete-status");

// MCP & Plugins DOM
const mcpStudioSplit = document.getElementById("mcp-studio-split");
const mcpJsonEditor = document.getElementById("mcp-json-editor");
const mcpJsonStatusBadge = document.getElementById("mcp-json-status-badge");
const mcpJsonErrorBar = document.getElementById("mcp-json-error-bar");
const mcpSecretWarningBanner = document.getElementById("mcp-secret-warning-banner");
const mcpSecretWarningText = document.getElementById("mcp-secret-warning-text");
const btnMcpMoveToVault = document.getElementById("btn-mcp-move-to-vault");
const btnMcpImportFile = document.getElementById("btn-mcp-import-file");
const mcpJsonFileInput = document.getElementById("mcp-json-file-input");
const btnMcpFormatJson = document.getElementById("btn-mcp-format-json");
const btnMcpVaultSecret = document.getElementById("btn-mcp-vault-secret");
const btnMcpProbeChanges = document.getElementById("btn-mcp-probe-changes");
const btnMcpValidateApply = document.getElementById("btn-mcp-validate-apply");
const mcpInspectorSummary = document.getElementById("mcp-inspector-summary");
const mcpInspectorServerStrip = document.getElementById("mcp-inspector-server-strip");
const mcpInspectorServerBar = document.getElementById("mcp-inspector-server-bar");
const mcpInspectorServerBadges = document.getElementById("mcp-inspector-server-badges");
const btnMcpInspectorConnect = document.getElementById("btn-mcp-inspector-connect");
const mcpProbeStatusBanner = document.getElementById("mcp-probe-status-banner");
const mcpProbeStatusContent = document.getElementById("mcp-probe-status-content");
const btnMcpDismissProbe = document.getElementById("btn-mcp-dismiss-probe");
const mcpToolFilterInput = document.getElementById("mcp-tool-filter-input");
const mcpInspectorToolsList = document.getElementById("mcp-inspector-tools-list");
const mcpServersCount = document.getElementById("mcp-servers-count");

const formAddPlugin = document.getElementById("form-add-plugin");
const pluginNameInput = document.getElementById("plugin-name-input");
const pluginCatInput = document.getElementById("plugin-cat-input");
const pluginDescInput = document.getElementById("plugin-desc-input");

const preflightModal = document.getElementById("preflight-modal");
const btnClosePreflight = document.getElementById("btn-close-preflight");
const btnDismissPreflight = document.getElementById("btn-dismiss-preflight");
const preflightStatusItems = document.getElementById("preflight-status-items");
const preflightActionBox = document.getElementById("preflight-action-box");
const preflightActionText = document.getElementById("preflight-action-text");
const preflightActionButtons = document.getElementById("preflight-action-buttons");

async function reportStartupProgress(stage, percent) {
  try {
    const stageEl = document.getElementById("startup-overlay-stage");
    if (stageEl && stage) stageEl.textContent = stage;
    await invokeTauri("set_startup_progress", { stage: String(stage || ""), percent: Math.round(Number(percent) || 0) });
  } catch (_) {}
}

async function waitForBridgeReady(maxAttempts = 12, delayMs = 250) {
  for (let i = 0; i < maxAttempts; i++) {
    try {
      const controller = new AbortController();
      const tId = setTimeout(() => controller.abort(), 1200);
      const res = await fetch(`${API_BASE}/api/status`, { signal: controller.signal });
      clearTimeout(tId);
      if (res && res.ok) return true;
    } catch (_) {}
    await new Promise((r) => setTimeout(r, delayMs));
  }
  return false;
}

// Runtime Accessibility Enhancer (WCAG 2.2 AA: H44, ARIA6, ARIA14, G131)
const CONTROL_ACCESSIBLE_LABELS = Object.freeze({
  "cid-custom-input": "Custom clarification answer",
  "chat-file-input": "Attach file",
  "chat-input": "Chat message",
  "code-editor-textarea": "Code editor",
  "mcp-registry-search": "Filter MCP registry",
  "ecc-skills-search-input": "Search ECC skills",
  "agency-search-input": "Search Agency and ECC roles",
  "agency-division-filter": "Filter by division",
  "github-token-input": "GitHub Personal Access Token",
  "humanizer-voice-sample": "Writing voice sample",
  "humanizer-file-input": "Upload document for humanizer",
  "humanizer-input-text": "Input text to analyze or humanize",
  "humanizer-output-text": "Humanized output text",
  "hire-role-title": "Specialist role title",
  "hire-reports-to": "Reports to role",
  "hire-charter": "Specialist mission charter",
  "hire-skills": "Specialist skills",
  "ticket-new-title": "New ticket title",
  "ticket-new-assignee": "New ticket assignee",
  "routine-new-title": "Recurring routine title",
  "routine-new-role": "Recurring routine role",
  "para-new-cat": "PARA memory category",
  "para-new-name": "PARA memory topic",
  "para-new-content": "PARA memory content",
  "pai-dialog-input": "Dialog input",
  "rag-new-collection-name": "New collection name",
  "rag-file-input": "Upload document to local RAG collection",
});

let _a11yGeneratedIdCounter = 0;
let _a11yObserver = null;

function _escapeCssIdent(value) {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(value);
  }
  return String(value).replace(/([^\w-])/g, "\\$1");
}

function _hasProgrammaticLabel(control) {
  if (!control || control.nodeType !== 1) return true;
  if ((control.getAttribute("aria-label") || "").trim()) return true;
  if ((control.getAttribute("aria-labelledby") || "").trim()) return true;
  if (control.closest("label")) return true;
  if (control.id) {
    const escapedId = _escapeCssIdent(control.id);
    if (document.querySelector(`label[for="${escapedId}"]`)) return true;
  }
  return false;
}

function _isLabelableFormControl(el) {
  if (!el || el.nodeType !== 1) return false;
  const tag = el.tagName;
  if (tag === "SELECT" || tag === "TEXTAREA") return true;
  if (tag === "INPUT") {
    const type = (el.getAttribute("type") || "text").toLowerCase();
    return type !== "hidden" && type !== "submit" && type !== "button" && type !== "reset";
  }
  return false;
}

function _collectMatchingElements(root, selector) {
  const results = [];
  if (!root) return results;
  if (root.nodeType === 1 && typeof root.matches === "function" && root.matches(selector)) {
    results.push(root);
  }
  if (typeof root.querySelectorAll === "function") {
    root.querySelectorAll(selector).forEach((el) => results.push(el));
  }
  return results;
}

function enhanceControlAccessibility(root = document) {
  if (!root) return;

  // 1. Pair .form-group <label class="form-label"> missing `for` with its sibling control (H44)
  const formGroups = _collectMatchingElements(root, ".form-group");
  formGroups.forEach((group) => {
    const labels = group.querySelectorAll("label.form-label:not([for])");
    labels.forEach((label) => {
      if (label.closest(".form-group") !== group) return;
      if (label.querySelector("input, select, textarea")) return;

      const candidates = group.querySelectorAll("input, select, textarea");
      let target = null;
      for (const candidate of candidates) {
        if (candidate.closest(".form-group") !== group) continue;
        if (!_isLabelableFormControl(candidate)) continue;
        if (_hasProgrammaticLabel(candidate)) continue;
        target = candidate;
        break;
      }

      if (target) {
        if (!target.id) {
          _a11yGeneratedIdCounter += 1;
          target.id = `hugur-a11y-field-${_a11yGeneratedIdCounter}`;
        }
        label.htmlFor = target.id;
      }
    });
  });

  // 2. Apply concise labels from central ID map (G131) or fallback for unlabeled controls
  const controls = _collectMatchingElements(root, "input, select, textarea");
  controls.forEach((control) => {
    if (!_isLabelableFormControl(control)) return;
    if (_hasProgrammaticLabel(control)) return;

    const mappedLabel = control.id ? CONTROL_ACCESSIBLE_LABELS[control.id] : "";
    if (mappedLabel) {
      control.setAttribute("aria-label", mappedLabel);
      return;
    }

    const fallback = (control.getAttribute("title") || control.getAttribute("placeholder") || "").trim();
    if (fallback) {
      control.setAttribute("aria-label", fallback);
    }
  });

  // 3. Promote `title` to `aria-label` (ARIA6/ARIA14) and hide inner SVGs on icon-only buttons
  const buttons = _collectMatchingElements(root, "button");
  buttons.forEach((btn) => {
    const visibleText = (btn.textContent || "").trim();
    const hasReadableText = /[A-Za-z0-9]/.test(visibleText);
    if (hasReadableText) return;

    if (!(btn.getAttribute("aria-label") || "").trim() && !(btn.getAttribute("aria-labelledby") || "").trim()) {
      const title = (btn.getAttribute("title") || "").trim();
      if (title) {
        btn.setAttribute("aria-label", title);
      }
    }

    btn.querySelectorAll("svg").forEach((svg) => {
      if (!svg.hasAttribute("aria-hidden")) {
        svg.setAttribute("aria-hidden", "true");
      }
    });
  });
}

function initAccessibilityEnhancer() {
  enhanceControlAccessibility(document);

  if (_a11yObserver) {
    _a11yObserver.disconnect();
  }

  const excludedContainers = ["messages-list", "chat-messages"]
    .map((id) => document.getElementById(id))
    .filter(Boolean);
  const isExcludedNode = (node) =>
    excludedContainers.some((excluded) => node === excluded || excluded.contains(node));

  _a11yObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      if (mutation.type !== "childList" || !mutation.addedNodes.length) continue;
      for (const node of mutation.addedNodes) {
        if (node.nodeType !== 1) continue;
        if (isExcludedNode(node)) continue;
        enhanceControlAccessibility(node);
      }
    }
  });

  const observedContainers = new Set();
  const containerIds = [
    "toast-container",
    "chat-attachments-tray",
    "chat-history-list",
    "cloud-providers-hub",
    "mcp-studio-split",
    "mcp-verified-registry-grid",
    "skills-catalog-grid",
    "ecc-skills-grid",
    "agency-catalog-grid",
    "team-roster-cards",
  ];
  containerIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el && !isExcludedNode(el)) observedContainers.add(el);
  });
  document.querySelectorAll(".modal-backdrop").forEach((modal) => {
    if (!isExcludedNode(modal)) observedContainers.add(modal);
  });

  observedContainers.forEach((container) => {
    _a11yObserver.observe(container, { childList: true, subtree: true });
  });
}

window.enhanceControlAccessibility = enhanceControlAccessibility;

// Initial Setup: Gate main window visibility until core resources finish loading
document.addEventListener("DOMContentLoaded", async () => {
  initAccessibilityEnhancer();
  const isTauri = Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  const browserOverlay = document.getElementById("startup-resource-overlay");
  if (!isTauri && browserOverlay) {
    browserOverlay.style.display = "flex";
  }

  await reportStartupProgress("Connecting local HUGUR bridge server...", 24);
  await initBridgeConfig();
  await waitForBridgeReady(12, 220);

  setupDesktopTitlebar();
  applyStoredSettings();
  setupSettings();
  setupDeveloperLogsAndHealth();
  setupNavigation();
  setupCustomModelDropdown();
  setupChat();
  setupVirtualModelsBar();
  setupProjects();
  setupTeam();
  setupSkills();
  setupModels();
  setupFineTuneLab();
  setupCloudKeys();
  setupHumanizerTool();
  setupUpdateSystem();
  setupMemoryOptimizer();
  setupModalAccessibilityController();
  setupDeveloperLocalServer();
  setupDesktopContextMenu();

  await reportStartupProgress("Loading AI models, hardware profile, projects & agents...", 55);
  let deferredPreflight = null;
  let startupWindowRevealed = false;
  const maybeShowPreflightModal = (pf) => {
    if (pf && pf.success && pf.models) {
      if (!preflightDismissed && (!pf.ready || (pf.ollama && !pf.ollama.running))) {
        showPreflightModal(pf);
      }
    }
  };
  const startupTasks = Promise.allSettled([
    checkStartupPreflight(true).then((pf) => {
      deferredPreflight = pf;
      if (startupWindowRevealed) {
        maybeShowPreflightModal(pf);
      }
    }),
    loadCloudModels(),
    loadModelStoragePath(),
    refreshMemoryOptimizerPill(false),
    loadProjects(),
    loadMcpServers().then(() => syncDynamicMcpPromptsToSlashCommands()),
    TrustStateStore.syncFromServer(),
  ]);
  await Promise.race([startupTasks, new Promise((r) => setTimeout(r, 3000))]);

  initSecurityDrawer();
  await reportStartupProgress("Workstation ready.", 100);

  // Allow browser/WebView one paint frame so lists/models render cleanly before window reveal
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  if (browserOverlay) {
    browserOverlay.style.display = "none";
  }
  await invokeTauri("app_window_ready");

  startupWindowRevealed = true;
  maybeShowPreflightModal(deferredPreflight);

  setupWindowLifecycleCoordinator();
});

// ============================================================================
// Tauri Window Lifecycle Coordinator & Multiplexed SSE Status Stream
// ============================================================================
let _tauriWindowHidden = false;
let _sseConnected = false;
let _sseMode = "disconnected"; // "foreground" | "background" | "disconnected"
let _sseController = null;
let _sseConnectSeq = 0;
let _sseReconnectTimer = null;
let _sseBackoffMs = 1000;
let _lastStatusSnapshotAt = 0;
let _lifecycleInitialized = false;
const _visibilityListeners = new Set();
const _trackedSoloCoworkTasks = new Map();
let _activeOfficeSubscription = null;
let _isSoftwareUpdateActive = false;

function isAppWindowHidden() {
  return Boolean(_tauriWindowHidden || document.hidden);
}

function hasPendingBackgroundTasks() {
  const hasSoloCowork = _trackedSoloCoworkTasks.size > 0;
  const hasChatJobs = typeof activeChatJobs !== "undefined" && activeChatJobs && activeChatJobs.size > 0;
  return hasSoloCowork || hasChatJobs;
}

function registerVisibilityListener(fn) {
  if (typeof fn === "function") {
    _visibilityListeners.add(fn);
  }
  return () => _visibilityListeners.delete(fn);
}

function createVisibilityDomTimer(fn, intervalMs) {
  let timerId = null;
  let active = true;

  const scheduleNext = () => {
    if (!active || isAppWindowHidden()) return;
    if (timerId !== null) clearTimeout(timerId);
    timerId = setTimeout(() => {
      timerId = null;
      if (!active || isAppWindowHidden()) return;
      try {
        fn();
      } catch (_) {}
      scheduleNext();
    }, intervalMs);
  };

  const unsubscribe = registerVisibilityListener((hidden) => {
    if (!active) return;
    if (hidden) {
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
    } else {
      try {
        fn();
      } catch (_) {}
      scheduleNext();
    }
  });

  if (!isAppWindowHidden()) {
    scheduleNext();
  }

  return {
    stop() {
      active = false;
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      unsubscribe();
    },
  };
}

function createSingleFlightPoller(fn, intervalMs, opts = {}) {
  const allowWhileHidden = Boolean(opts.allowWhileHidden);
  let timerId = null;
  let running = false;
  let inFlight = false;
  let generation = 0;

  const scheduleNext = (gen) => {
    if (!running || gen !== generation) return;
    if (!allowWhileHidden && isAppWindowHidden()) return;
    if (timerId !== null) clearTimeout(timerId);
    timerId = setTimeout(() => {
      timerId = null;
      runTick(gen);
    }, intervalMs);
  };

  const runTick = async (gen) => {
    if (!running || gen !== generation) return;
    if (!allowWhileHidden && isAppWindowHidden()) return;
    if (inFlight) return;
    inFlight = true;
    try {
      await fn();
    } catch (_) {
    } finally {
      inFlight = false;
      if (running && gen === generation) {
        scheduleNext(gen);
      }
    }
  };

  return {
    start(immediate = false) {
      if (running) return;
      if (!allowWhileHidden && isAppWindowHidden()) return;
      running = true;
      generation += 1;
      const gen = generation;
      if (immediate) {
        runTick(gen);
      } else {
        scheduleNext(gen);
      }
    },
    stop() {
      running = false;
      generation += 1;
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
    },
    isRunning() {
      return running;
    },
    isInFlight() {
      return inFlight;
    },
  };
}

const _healthFallbackPoller = createSingleFlightPoller(() => checkServerHealth(), 5000);
const _memoryFallbackPoller = createSingleFlightPoller(() => pollHeaderMemoryStatus(), 20000);
const _officeFallbackPoller = createSingleFlightPoller(async () => {
  if (!_activeOfficeSubscription) {
    _officeFallbackPoller.stop();
    return;
  }
  const { runId, taskId } = _activeOfficeSubscription;
  const snap = await fetchOfficeStatusOnce(runId, taskId, true);
  if (snap) {
    applyOfficeStatusSnapshot(snap);
  }
}, 850);
const _updateFallbackPoller = createSingleFlightPoller(async () => {
  if (!_isSoftwareUpdateActive) {
    _updateFallbackPoller.stop();
    return;
  }
  await pollSoftwareUpdateProgress();
}, 1000);
const _coworkFallbackPoller = createSingleFlightPoller(async () => {
  if (_trackedSoloCoworkTasks.size === 0) {
    _coworkFallbackPoller.stop();
    return;
  }
  try {
    const tr = await fetch(`${API_BASE}/api/cowork/tasks`);
    if (!tr.ok) return;
    const td = await tr.json();
    if (td && td.success && Array.isArray(td.tasks)) {
      for (const task of td.tasks) {
        if (task && _trackedSoloCoworkTasks.has(task.task_id)) {
          applyCoworkTaskEvent({
            task_id: task.task_id,
            status: task.status,
            title: task.title,
            task,
          });
        }
      }
    }
  } catch (_) {}
}, 2000, { allowWhileHidden: true });

function stopForegroundFallbackPollers() {
  _healthFallbackPoller.stop();
  _memoryFallbackPoller.stop();
  _officeFallbackPoller.stop();
  _updateFallbackPoller.stop();
}

function stopAllFallbackPollers() {
  stopForegroundFallbackPollers();
  _coworkFallbackPoller.stop();
}

function syncFallbackPollers() {
  if (_sseConnected) {
    stopAllFallbackPollers();
    return;
  }
  if (isAppWindowHidden()) {
    stopForegroundFallbackPollers();
    if (_trackedSoloCoworkTasks.size > 0) {
      _coworkFallbackPoller.start(false);
    } else {
      _coworkFallbackPoller.stop();
    }
    return;
  }
  // Visible and SSE unavailable -> run single-flight fallback pollers
  _healthFallbackPoller.start(false);
  _memoryFallbackPoller.start(false);
  if (_activeOfficeSubscription) {
    _officeFallbackPoller.start(false);
  } else {
    _officeFallbackPoller.stop();
  }
  if (_isSoftwareUpdateActive) {
    _updateFallbackPoller.start(false);
  } else {
    _updateFallbackPoller.stop();
  }
  if (_trackedSoloCoworkTasks.size > 0) {
    _coworkFallbackPoller.start(false);
  } else {
    _coworkFallbackPoller.stop();
  }
}

function handleMultiplexedSseEvent(evName, rawData) {
  if (!rawData) return;
  let payload = null;
  try {
    payload = JSON.parse(rawData);
  } catch (_) {
    return;
  }
  if (!payload || typeof payload !== "object") return;

  if (evName === "snapshot") {
    _lastStatusSnapshotAt = Date.now();
    if (payload.health) applyHealthStatusPayload(payload.health);
    if (payload.memory) applyMemoryStatusPayload(payload.memory);
    if (payload.office) applyOfficeStatusSnapshot(payload.office);
    if (payload.update && payload.update.download_state) {
      const ds = payload.update.download_state;
      if (_isSoftwareUpdateActive || (ds.status && ds.status !== "idle")) {
        applySoftwareUpdateState(ds);
      }
    }
    if (payload.cowork && Array.isArray(payload.cowork.tasks)) {
      for (const t of payload.cowork.tasks) {
        if (t && _trackedSoloCoworkTasks.has(t.task_id)) {
          applyCoworkTaskEvent({ task_id: t.task_id, status: t.status, title: t.title, task: t });
        }
      }
    }
    return;
  }

  if (evName === "health") {
    applyHealthStatusPayload(payload);
  } else if (evName === "memory") {
    applyMemoryStatusPayload(payload);
  } else if (evName === "office") {
    applyOfficeStatusSnapshot(payload);
  } else if (evName === "update") {
    const ds = payload.download_state || payload;
    if (ds && typeof ds === "object") {
      applySoftwareUpdateState(ds);
    }
  } else if (evName === "cowork") {
    applyCoworkTaskEvent(payload);
  } else if (evName === "chat_job") {
    applyChatJobLifecycleEvent(payload);
  }
}

function scheduleStatusStreamReconnect(targetMode) {
  if (_sseReconnectTimer !== null) {
    clearTimeout(_sseReconnectTimer);
    _sseReconnectTimer = null;
  }
  if (targetMode === "disconnected") return;
  if (isAppWindowHidden() && !hasPendingBackgroundTasks()) return;

  const delay = _sseBackoffMs;
  _sseBackoffMs = Math.min(15000, Math.round(_sseBackoffMs * 2));
  _sseReconnectTimer = setTimeout(() => {
    _sseReconnectTimer = null;
    const desired = isAppWindowHidden()
      ? (hasPendingBackgroundTasks() ? "background" : "disconnected")
      : "foreground";
    if (desired !== "disconnected") {
      connectStatusStream(desired, { forceReconnect: true });
    }
  }, delay);
}

async function connectStatusStream(targetMode = "foreground", opts = {}) {
  const forceReconnect = Boolean(opts.forceReconnect);

  if (_sseReconnectTimer !== null) {
    clearTimeout(_sseReconnectTimer);
    _sseReconnectTimer = null;
  }

  if (targetMode === "disconnected") {
    _sseConnectSeq += 1;
    if (_sseController) {
      try { _sseController.abort(); } catch (_) {}
      _sseController = null;
    }
    _sseConnected = false;
    _sseMode = "disconnected";
    stopForegroundFallbackPollers();
    if (_trackedSoloCoworkTasks.size === 0) {
      _coworkFallbackPoller.stop();
    }
    return;
  }

  // Single-flight deduplication: avoid redundant connections in the same mode
  if (!forceReconnect && _sseController && _sseMode === targetMode) {
    return;
  }

  const seq = ++_sseConnectSeq;
  if (_sseController) {
    try { _sseController.abort(); } catch (_) {}
    _sseController = null;
  }

  const controller = new AbortController();
  _sseController = controller;
  _sseMode = targetMode;

  try {
    const res = await fetch(`${API_BASE}/api/events/stream?mode=${encodeURIComponent(targetMode)}`, {
      signal: controller.signal,
      headers: { Accept: "text/event-stream" },
    });

    if (seq !== _sseConnectSeq) return;

    if (!res.ok || !res.body) {
      _sseConnected = false;
      _sseController = null;
      syncFallbackPollers();
      scheduleStatusStreamReconnect(targetMode);
      return;
    }

    _sseConnected = true;
    _sseBackoffMs = 1000;
    stopAllFallbackPollers();

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let sseBuf = "";

    while (seq === _sseConnectSeq) {
      const { done, value } = await reader.read();
      if (done) break;
      sseBuf += decoder.decode(value, { stream: true });
      const blocks = sseBuf.split(/\r?\n\r?\n/);
      sseBuf = blocks.pop() || "";
      for (const blk of blocks) {
        if (!blk.trim() || blk.startsWith(":")) continue;
        let evName = "message";
        const dataLines = [];
        for (const ln of blk.split(/\r?\n/)) {
          if (ln.startsWith("event:")) evName = ln.slice(6).trim();
          else if (ln.startsWith("data:")) dataLines.push(ln.slice(5).trim());
        }
        if (dataLines.length) {
          handleMultiplexedSseEvent(evName, dataLines.join("\n"));
        }
      }
    }

    if (seq === _sseConnectSeq && !controller.signal.aborted) {
      _sseConnected = false;
      _sseController = null;
      syncFallbackPollers();
      scheduleStatusStreamReconnect(targetMode);
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    if (seq === _sseConnectSeq) {
      _sseConnected = false;
      _sseController = null;
      syncFallbackPollers();
      scheduleStatusStreamReconnect(targetMode);
    }
  }
}

function onAppWindowHidden(source = "unknown") {
  if (source === "tauri") {
    _tauriWindowHidden = true;
  }
  for (const fn of _visibilityListeners) {
    try { fn(true, source); } catch (_) {}
  }
  stopForegroundFallbackPollers();

  if (hasPendingBackgroundTasks()) {
    connectStatusStream("background");
  } else {
    connectStatusStream("disconnected");
  }
}

function onAppWindowShown(source = "unknown") {
  if (source === "tauri") {
    _tauriWindowHidden = false;
  }
  if (isAppWindowHidden()) return;

  for (const fn of _visibilityListeners) {
    try { fn(false, source); } catch (_) {}
  }
  _sseBackoffMs = 1000;
  connectStatusStream("foreground", { forceReconnect: true });
}

function setupWindowLifecycleCoordinator() {
  if (_lifecycleInitialized) return;
  _lifecycleInitialized = true;

  // Tauri native window hide/show events (authoritative in tray mode)
  try {
    const listenFn = window.__TAURI__?.event?.listen;
    if (typeof listenFn === "function") {
      const pHide = listenFn("hugur://window-hidden", () => onAppWindowHidden("tauri"));
      if (pHide && typeof pHide.catch === "function") pHide.catch(() => {});
      const pShow = listenFn("hugur://window-shown", () => onAppWindowShown("tauri"));
      if (pShow && typeof pShow.catch === "function") pShow.catch(() => {});
    }
  } catch (_) {}

  // Browser-mode / fallback visibilitychange coordination
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      onAppWindowHidden("visibilitychange");
    } else {
      onAppWindowShown("visibilitychange");
    }
  });

  // Read-only lifecycle telemetry & synthetic test dispatch (no secrets exposed)
  window.__HUGUR_LIFECYCLE__ = Object.freeze({
    getState() {
      return {
        hidden: isAppWindowHidden(),
        tauriHidden: _tauriWindowHidden,
        sseConnected: _sseConnected,
        sseMode: _sseMode,
        lastSnapshotAt: _lastStatusSnapshotAt,
        fallbackHealthActive: _healthFallbackPoller.isRunning(),
        fallbackMemoryActive: _memoryFallbackPoller.isRunning(),
        fallbackOfficeActive: _officeFallbackPoller.isRunning(),
        fallbackUpdateActive: _updateFallbackPoller.isRunning(),
        fallbackCoworkActive: _coworkFallbackPoller.isRunning(),
        trackedSoloCoworkCount: _trackedSoloCoworkTasks.size,
      };
    },
    emitHidden(source = "tauri") {
      onAppWindowHidden(source);
    },
    emitShown(source = "tauri") {
      onAppWindowShown(source);
    },
  });

  if (isAppWindowHidden()) {
    onAppWindowHidden("startup");
  } else {
    connectStatusStream("foreground");
  }
}

async function applyChatJobLifecycleEvent(payload) {
  if (!payload || !payload.task_id) return;
  const taskId = payload.task_id;
  const status = String(payload.status || "").toLowerCase();
  if (status !== "completed" && status !== "error" && status !== "aborted") {
    return;
  }

  const jobInfo = typeof activeChatJobs !== "undefined" ? activeChatJobs.get(taskId) : null;
  if (!jobInfo) {
    if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
      connectStatusStream("disconnected");
    }
    return;
  }

  if (status === "completed") {
    if (jobInfo._finalizing) return;
    jobInfo._finalizing = true;
    try {
      const res = await fetch(`${API_BASE}/api/chat/status?task_id=${encodeURIComponent(taskId)}`);
      if (res.ok) {
        const data = await res.json();
        if (data && data.success && data.task && activeChatJobs.has(taskId)) {
          finalizeCompletedChatJob(taskId, jobInfo, data.task.result || {});
        }
      }
    } catch (_) {
    } finally {
      jobInfo._finalizing = false;
    }
  } else if (status === "error") {
    activeChatJobs.delete(taskId);
    const errText = payload.error || "Execution error in background engine";
    const errorRecord = {
      role: "assistant",
      text: `Error: ${errText}`,
      userPrompt: jobInfo.promptToSend,
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };
    if (typeof saveTurnToSessionById === "function") {
      saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, errorRecord);
    }
    if (typeof activeSessionId !== "undefined" && activeSessionId === jobInfo.targetSessionId) {
      const botMsgEl = document.getElementById(jobInfo.botMsgId);
      if (!botMsgEl) {
        const curSes = typeof chatSessions !== "undefined" ? chatSessions.find((s) => s.id === activeSessionId) : null;
        if (curSes && typeof loadSessionMessages === "function") loadSessionMessages(curSes);
      } else if (typeof updateAssistantError === "function") {
        updateAssistantError(jobInfo.botMsgId, errText, jobInfo.promptToSend);
      }
      if (typeof syncSendButtonForActiveSession === "function") {
        syncSendButtonForActiveSession();
      } else if (typeof setSendButtonState === "function") {
        setSendButtonState("idle");
      }
    }
    if (typeof renderChatHistorySidebar === "function") renderChatHistorySidebar();
  } else if (status === "aborted") {
    if (typeof finalizeAbortedChatJob === "function") {
      finalizeAbortedChatJob(jobInfo, payload);
    } else {
      activeChatJobs.delete(taskId);
      if (typeof activeSessionId !== "undefined" && activeSessionId === jobInfo.targetSessionId) {
        if (typeof renderGenerationStopped === "function") {
          renderGenerationStopped(jobInfo.botMsgId, jobInfo.promptToSend);
        }
        if (typeof setSendButtonState === "function") setSendButtonState("idle");
      }
      if (typeof renderChatHistorySidebar === "function") renderChatHistorySidebar();
    }
  }

  if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
    connectStatusStream("disconnected");
  }
}

function applyCoworkTaskEvent(payload) {
  if (!payload) return;
  const taskId = payload.task_id || payload.task?.task_id;
  if (!taskId) return;
  const status = String(payload.status || payload.task?.status || "").toUpperCase();
  const tracked = _trackedSoloCoworkTasks.get(taskId);
  if (!tracked) return;

  if (status === "COMPLETED" || status === "FAILED" || status === "CANCELLED") {
    _trackedSoloCoworkTasks.delete(taskId);
    if (_trackedSoloCoworkTasks.size === 0) {
      _coworkFallbackPoller.stop();
    }
    if (typeof loadCoworkData === "function") {
      loadCoworkData();
    }
    if (status === "COMPLETED") {
      showToast(`Task #${taskId} completed!`, "success", "Cowork Complete");
      showSystemNotification(
        "HUGUR Cowork: Task Completed",
        `Task #${taskId}: "${tracked.title || payload.title || taskId}" finished successfully.`
      );
    }
    if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
      connectStatusStream("disconnected");
    }
  }
}

// Tauri Window Management & Titlebar Control
function invokeTauri(cmd, args = {}) {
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

function setupDesktopTitlebar() {
  const isTauri = Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
  const titlebar = document.getElementById("desktop-titlebar");
  const winCtrls = document.getElementById("titlebar-window-controls");
  const btnMin = document.getElementById("win-btn-minimize");
  const btnMax = document.getElementById("win-btn-maximize");
  const btnClose = document.getElementById("win-btn-close");

  if (!isTauri) {
    if (winCtrls) winCtrls.style.display = "none";
    return;
  }

  // Use native OS window frame in Tauri so Windows 11 Snap Layouts & Snap Groups work natively
  document.body.classList.add("tauri-native-titlebar");

  if (btnMin) {
    btnMin.addEventListener("click", () => invokeTauri("app_window_minimize"));
  }
  if (btnMax) {
    btnMax.addEventListener("click", () => invokeTauri("app_window_toggle_maximize"));
  }
  if (btnClose) {
    btnClose.addEventListener("click", () => {
      const closeBehavior = localStorage.getItem("pai_close_behavior") || "tray";
      if (closeBehavior === "exit") {
        invokeTauri("app_window_exit");
      } else {
        invokeTauri("app_window_close");
      }
    });
  }
  if (titlebar) {
    titlebar.addEventListener("dblclick", (e) => {
      if (!e.target.closest("#titlebar-window-controls")) {
        invokeTauri("app_window_toggle_maximize");
      }
    });
  }
}

// Shared Accessible DOM Builder Helpers
let _hugurA11yIdSeq = 0;

function _markSvgDecorativeHtml(svgHtml) {
  return String(svgHtml || "").replace(/<svg\b(?![^>]*\baria-hidden=)/gi, '<svg aria-hidden="true"');
}

function _assertSafeA11yAttrName(name) {
  if (!/^(?:aria-[a-z][a-z0-9-]*|data-[a-z][a-z0-9-]*|id|role|name|value|tabindex|disabled|required|placeholder|autocomplete)$/i.test(name)) {
    throw new Error("Unsupported accessible DOM attribute");
  }
}

function renderAccessibleIconButtonHtml(opts) {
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

function createAccessibleIconButton(opts) {
  const cfg = opts || {};
  const label = String(cfg.label || "").trim();
  if (!label) {
    throw new Error("createAccessibleIconButton requires a non-empty accessible label");
  }
  const btn = document.createElement("button");
  btn.type = cfg.type || "button";
  if (cfg.className) btn.className = cfg.className;
  btn.title = cfg.title || label;
  btn.setAttribute("aria-label", label);
  if (cfg.attrs && typeof cfg.attrs === "object") {
    for (const [k, v] of Object.entries(cfg.attrs)) {
      if (v !== undefined && v !== null) {
        _assertSafeA11yAttrName(k);
        btn.setAttribute(k, String(v));
      }
    }
  }
  if (cfg.iconHtml) {
    btn.innerHTML = _markSvgDecorativeHtml(cfg.iconHtml);
  } else if (cfg.iconText) {
    const sym = document.createElement("span");
    sym.setAttribute("aria-hidden", "true");
    sym.innerHTML = cfg.iconText;
    btn.appendChild(sym);
  }
  if (typeof cfg.onClick === "function") {
    btn.addEventListener("click", cfg.onClick);
  }
  return btn;
}

function createLabeledField(opts) {
  const cfg = opts || {};
  const labelText = String(cfg.label || "").trim();
  if (!labelText) {
    throw new Error("createLabeledField requires a non-empty accessible label");
  }
  _hugurA11yIdSeq += 1;
  const id = String(cfg.id || "").trim() || `${cfg.idPrefix || "hugur-field"}-${_hugurA11yIdSeq}`;
  const labelEl = document.createElement("label");
  labelEl.htmlFor = id;
  labelEl.className = cfg.labelClass || "form-label";
  labelEl.textContent = labelText;

  const tag = (cfg.controlTag || "input").toLowerCase();
  if (!["input", "select", "textarea"].includes(tag)) {
    throw new Error("Unsupported accessible form control");
  }
  const controlEl = document.createElement(tag);
  controlEl.id = id;
  if (cfg.controlClass) controlEl.className = cfg.controlClass;
  if (cfg.attrs && typeof cfg.attrs === "object") {
    for (const [k, v] of Object.entries(cfg.attrs)) {
      if (v !== undefined && v !== null) {
        _assertSafeA11yAttrName(k);
        controlEl.setAttribute(k, String(v));
      }
    }
  }
  if (tag === "select" && Array.isArray(cfg.options)) {
    cfg.options.forEach(([val, lbl]) => {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = lbl;
      if (val === cfg.selectedValue) opt.selected = true;
      controlEl.appendChild(opt);
    });
  }
  return { labelEl, controlEl };
}

window.HugurDomHelpers = {
  createAccessibleIconButton,
  renderAccessibleIconButtonHtml,
  createLabeledField,
};

// Toast Notification System
const MAX_VISIBLE_TOASTS = 3;
const activeToasts = new Map();

function evictToastEntry(entry) {
  if (!entry) return;
  entry.dismissed = true;
  if (entry.dismissTimer) {
    clearTimeout(entry.dismissTimer);
    entry.dismissTimer = null;
  }
  if (entry.removeTimer) {
    clearTimeout(entry.removeTimer);
    entry.removeTimer = null;
  }
  if (activeToasts.get(entry.key) === entry) {
    activeToasts.delete(entry.key);
  }
  entry.toast.remove();
}

function showToast(message, type = "info", title = "", duration = null) {
  if (!toastContainer) return;

  const DEFAULT_TOAST_DURATION_MS = 4000;
  const MIN_RESUME_MS = 1000;

  let autoDismissDisabled = false;
  try {
    autoDismissDisabled =
      typeof localStorage !== "undefined" &&
      localStorage !== null &&
      localStorage.getItem("pai_toast_auto_dismiss") === "false";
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

  const iconSvg = type === "success" ? SVG_ICONS.check :
                  type === "error" ? SVG_ICONS.alert :
                  type === "warning" ? SVG_ICONS.alert : SVG_ICONS.info;

  const defaultTitle = type === "success" ? "Success" :
                       type === "error" ? "Error" :
                       type === "warning" ? "Notice" : "Information";

  const resolvedTitle = title || defaultTitle;
  const resolvedMessage = String(message ?? "");
  const key = `${type}|${resolvedTitle}|${resolvedMessage}`;

  const existing = activeToasts.get(key);
  if (existing && !existing.dismissed && existing.toast.isConnected) {
    existing.effectiveDuration = effectiveDuration;
    existing.remainingMs = effectiveDuration;
    if (existing.dismissTimer !== null) {
      clearTimeout(existing.dismissTimer);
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

  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;

  toast.innerHTML = `
    <div class="toast-icon">${iconSvg}</div>
    <div class="toast-body">
      <div class="toast-title">${escapeHtml(resolvedTitle)}</div>
      <div class="toast-msg">${escapeHtml(resolvedMessage)}</div>
    </div>
    ${renderAccessibleIconButtonHtml({
      label: "Dismiss notification",
      title: "Dismiss",
      className: "toast-close",
      iconText: "&times;",
    })}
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
      clearTimeout(entry.dismissTimer);
      entry.dismissTimer = null;
    }
    if (activeToasts.get(key) === entry) {
      activeToasts.delete(key);
    }
    toast.classList.add("toast-hiding");
    entry.removeTimer = setTimeout(() => {
      entry.removeTimer = null;
      toast.remove();
    }, 250);
  };

  entry.startTimer = (delay) => {
    if (entry.dismissed || delay === null) return;
    entry.startedAt = Date.now();
    entry.dismissTimer = setTimeout(entry.dismiss, delay);
  };

  const pauseTimer = () => {
    if (entry.dismissTimer !== null) {
      clearTimeout(entry.dismissTimer);
      entry.dismissTimer = null;
      const elapsed = Math.max(0, Date.now() - entry.startedAt);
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

// 1. Navigation & Global Controls
function toggleSidebarCollapse(forceState = null) {
  const sidebar = document.getElementById("app-sidebar") || document.querySelector(".sidebar");
  if (!sidebar) return;
  const shouldCollapse = forceState !== null ? Boolean(forceState) : !sidebar.classList.contains("collapsed");
  sidebar.classList.toggle("collapsed", shouldCollapse);
  document.body.classList.toggle("sidebar-collapsed", shouldCollapse);
  const toggleBtn = document.getElementById("btn-toggle-sidebar");
  if (toggleBtn) {
    toggleBtn.title = shouldCollapse ? "Expand Sidebar (Ctrl+B)" : "Collapse Sidebar (Ctrl+B)";
    toggleBtn.setAttribute("aria-expanded", String(!shouldCollapse));
  }
  localStorage.setItem("pai_sidebar_collapsed", shouldCollapse ? "true" : "false");
}

function setupNavigation() {
  const savedCollapsed = localStorage.getItem("pai_sidebar_collapsed") === "true";
  if (savedCollapsed) {
    toggleSidebarCollapse(true);
  }
  const btnToggleSidebar = document.getElementById("btn-toggle-sidebar");
  if (btnToggleSidebar && !btnToggleSidebar._wired) {
    btnToggleSidebar._wired = true;
    btnToggleSidebar.addEventListener("click", () => toggleSidebarCollapse());
  }

  navItems.forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-tab");
      switchTab(tab);
    });
  });

  headerModelSelect.addEventListener("change", async (e) => {
    const selected = e.target.value;
    const shouldPreload = isLocalModelName(selected);
    try {
      if (shouldPreload) {
        _pendingPreloadModel = selected;
        updateModelTriggerStatusBadge();
      } else {
        _pendingPreloadModel = null;
      }
      const res = await fetch(`${API_BASE}/api/models/switch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: selected, preload: shouldPreload }),
      });
      const data = await res.json();
      if (data.success) {
        activeModel = selected;
        updateTriggerLabel(selected);
        updateChatPlaceholderForActiveModel();
        updateVirtualModelsBarActive(selected);
        document.querySelectorAll(".phub-model-pill").forEach((pill) => {
          const isMatch = pill.getAttribute("data-model") === selected;
          pill.classList.toggle("active", isMatch);
          pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
        });
        if (data.preloading) {
          _pendingPreloadModel = data.loading_model || selected;
          updateModelTriggerStatusBadge();
          triggerActiveMemoryPolling(true);
          showToast(`Loading ${selected} into GPU memory...`, "info", "Preloading Model");
        } else {
          _pendingPreloadModel = null;
          updateModelTriggerStatusBadge();
          showToast(`Switched active model to ${selected}`, "success", "Model Changed");
        }
      } else {
        _pendingPreloadModel = null;
        updateModelTriggerStatusBadge();
      }
    } catch (err) {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
      console.error("Failed to switch model:", err);
      showToast(`Failed to switch model: ${err.message}`, "error");
    }
  });

  headerProjectSelect.addEventListener("change", async (e) => {
    const selectedPath = e.target.value;
    if (selectedPath === "__NEW_PROJECT__") {
      for (let i = 0; i < headerProjectSelect.options.length; i++) {
        if (pathsMatch(headerProjectSelect.options[i].value, activeProjectPath)) {
          headerProjectSelect.selectedIndex = i;
          break;
        }
      }
      await browseAndActivateProjectFolder();
      return;
    }
    await activateProject(selectedPath);
  });

  btnHeaderBrowseFolder.addEventListener("click", async () => {
    btnHeaderBrowseFolder.disabled = true;
    try {
      await browseAndActivateProjectFolder();
    } finally {
      btnHeaderBrowseFolder.disabled = false;
    }
  });

  initOnlineConsentModal();

  const btnComposerPrivacyAction = document.getElementById("btn-composer-privacy-action");
  if (btnComposerPrivacyAction) {
    btnComposerPrivacyAction.addEventListener("click", async () => {
      const isOnline = isInternetOnline();
      if (!isOnline) {
        openOnlineConsentModal("internet");
      } else {
        await applyInternetState(false);
      }
    });
  }

  toggleInternet.addEventListener("change", async (e) => {
    const val = e.target.checked;
    if (!val) {
      // One-click immediate switch to Offline Air-Gap with no blocking modal
      await applyInternetState(false);
      return;
    }
    // Opting in to Online mode: require explicit outbound consent disclosure first
    e.preventDefault();
    toggleInternet.checked = false;
    openOnlineConsentModal("internet");
  });

  toggleFactcheck.addEventListener("change", async (e) => {
    const val = e.target.checked;
    if (val) {
      // Opting in to Fact-Check: require explicit outbound consent disclosure first
      e.preventDefault();
      toggleFactcheck.checked = false;
      if (!isInternetOnline()) {
        openOnlineConsentModal("factcheck_and_internet");
      } else {
        openOnlineConsentModal("factcheck");
      }
      return;
    }
    // Disabling Fact-Check executes immediately with no modal
    await applyFactcheckState(false);
  });

  // Start fail-closed in Local-Only state until /api/status syncs persisted backend state
  updateInternetUIState(false, null, false);
}

let pendingOnlineConsentMode = null; // "internet" | "factcheck" | "factcheck_and_internet"
let pendingOnlineConsentOptions = null; // { onConfirm?: () => void|Promise<void>, onCancel?: () => void }
let _onlineConsentModalBound = false;

function isInternetOnline() {
  return Boolean(toggleInternet && toggleInternet.checked);
}

function isCloudModelName(modelName) {
  if (!modelName) return false;
  const cloudProviders = window.__cloudProviders || [];
  for (const p of cloudProviders) {
    if (Array.isArray(p.models) && p.models.includes(modelName)) return true;
  }
  const configured = window.__configuredCloudModels || [];
  for (const cm of configured) {
    if (cm && cm.model_name === modelName) return true;
  }
  return false;
}

function closeOnlineConsentModal() {
  const onlineConsentModal = document.getElementById("online-consent-modal");
  if (onlineConsentModal) onlineConsentModal.classList.add("hidden");
  pendingOnlineConsentMode = null;
  pendingOnlineConsentOptions = null;
}

function openOnlineConsentModal(mode, options) {
  const onlineConsentModal = document.getElementById("online-consent-modal");
  const onlineConsentTitle = document.getElementById("online-consent-title");
  const onlineConsentLead = document.getElementById("online-consent-lead");
  const btnCancelOnlineConsent = document.getElementById("btn-cancel-online-consent-modal");
  const btnConfirmOnlineConsent = document.getElementById("btn-confirm-online-consent-modal");

  pendingOnlineConsentMode = mode || "internet";
  pendingOnlineConsentOptions = options && typeof options === "object" ? options : null;

  if (onlineConsentTitle && onlineConsentLead && btnConfirmOnlineConsent && btnCancelOnlineConsent) {
    if (pendingOnlineConsentMode === "factcheck") {
      onlineConsentTitle.textContent = "Enable Live Fact-Checking?";
      onlineConsentLead.textContent =
        "Enabling Fact-Check sends up to 3 factual sentences from every model reply to external web APIs (Wikipedia, DuckDuckGo, Wikidata, OpenAlex, and arXiv) for claim verification.";
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Fact-Check";
    } else if (pendingOnlineConsentMode === "factcheck_and_internet") {
      onlineConsentTitle.textContent = "Enable Online Mode & Fact-Checking?";
      onlineConsentLead.textContent =
        "Fact-Checking requires Online mode. Confirming sends chat prompts and up to 3 sentences from every model reply to external web APIs (Wikipedia, DuckDuckGo, Wikidata, OpenAlex, and arXiv).";
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Online & Fact-Check";
    } else {
      onlineConsentTitle.textContent = "Enable Online Web Grounding?";
      onlineConsentLead.textContent =
        "Enabling Online mode allows HUGUR Studio to send chat prompts (and model replies when Fact-Check is enabled) to external web APIs for live grounding and verification.";
      btnCancelOnlineConsent.textContent = "Stay Offline";
      btnConfirmOnlineConsent.textContent = "Enable Online Mode";
    }
  }
  if (onlineConsentModal) {
    onlineConsentModal.classList.remove("hidden");
  }
}

function handleOnlineConsentCancel() {
  const mode = pendingOnlineConsentMode;
  const opts = pendingOnlineConsentOptions;
  closeOnlineConsentModal();
  if (mode === "internet" || mode === "factcheck_and_internet") {
    if (toggleInternet) toggleInternet.checked = false;
  }
  if (mode === "factcheck" || mode === "factcheck_and_internet") {
    if (toggleFactcheck) toggleFactcheck.checked = false;
  }
  updateComposerPrivacyBar(
    Boolean(toggleInternet && toggleInternet.checked),
    Boolean(toggleFactcheck && toggleFactcheck.checked)
  );
  if (opts && typeof opts.onCancel === "function") {
    opts.onCancel();
  }
}

async function handleOnlineConsentConfirm() {
  const mode = pendingOnlineConsentMode;
  const opts = pendingOnlineConsentOptions;
  closeOnlineConsentModal();
  let confirmedOk = false;
  if (mode === "internet") {
    confirmedOk = await applyInternetState(true);
  } else if (mode === "factcheck") {
    confirmedOk = await applyFactcheckState(true);
  } else if (mode === "factcheck_and_internet") {
    const onlineOk = await applyInternetState(true);
    if (onlineOk) {
      confirmedOk = await applyFactcheckState(true);
    }
  }
  if (confirmedOk && opts && typeof opts.onConfirm === "function") {
    await opts.onConfirm();
  }
}

function initOnlineConsentModal() {
  if (_onlineConsentModalBound) return;
  _onlineConsentModalBound = true;
  const btnCancelOnlineConsent = document.getElementById("btn-cancel-online-consent-modal");
  const btnCloseOnlineConsent = document.getElementById("btn-close-online-consent-modal");
  const btnConfirmOnlineConsent = document.getElementById("btn-confirm-online-consent-modal");
  const btnCloudEnableOnline = document.getElementById("btn-cloud-enable-online");

  if (btnCancelOnlineConsent) {
    btnCancelOnlineConsent.addEventListener("click", handleOnlineConsentCancel);
  }
  if (btnCloseOnlineConsent) {
    btnCloseOnlineConsent.addEventListener("click", handleOnlineConsentCancel);
  }
  if (btnConfirmOnlineConsent) {
    btnConfirmOnlineConsent.addEventListener("click", handleOnlineConsentConfirm);
  }
  if (btnCloudEnableOnline) {
    btnCloudEnableOnline.addEventListener("click", () => openOnlineConsentModal("internet"));
  }
}

async function applyFactcheckState(val) {
  try {
    const res = await fetch(`${API_BASE}/api/settings/toggle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature: "factcheck", value: Boolean(val) }),
    });
    const data = await res.json();
    const isFactcheckNow = data.factcheck_enabled !== undefined ? Boolean(data.factcheck_enabled) : Boolean(val && data.success);
    if (toggleFactcheck) toggleFactcheck.checked = isFactcheckNow;
    const isOnlineNow = Boolean(toggleInternet && toggleInternet.checked);
    updateComposerPrivacyBar(isOnlineNow, isFactcheckNow);
    if (data.success) {
      showToast(`Live Fact-Checking engine ${isFactcheckNow ? "enabled" : "disabled"}`, "info");
      if (typeof invalidateSkillsCache === "function") invalidateSkillsCache();
    } else if (data.error) {
      showToast(data.error, "warning", "Offline Mode");
    }
    return Boolean(data.success);
  } catch (err) {
    console.error("Factcheck toggle error:", err);
    showToast(`Failed to update fact-check settings: ${err.message}`, "error");
    return false;
  }
}

async function applyInternetState(val) {
  try {
    const res = await fetch(`${API_BASE}/api/settings/toggle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature: "internet", value: val }),
    });
    const data = await res.json();
    const isNowOnline = data.internet_enabled !== undefined ? Boolean(data.internet_enabled) : Boolean(val);
    const isFactcheckNow = data.factcheck_enabled !== undefined ? Boolean(data.factcheck_enabled) : false;
    if (toggleInternet) toggleInternet.checked = isNowOnline;

    updateInternetUIState(isNowOnline, data.active_model, isFactcheckNow);

    if (isNowOnline) {
      showToast("Real-Time Internet grounding and cloud models enabled.", "info", "Internet Online");
    } else {
      showToast("Complete Offline Air-Gap active. Cloud APIs and web services disabled.", "warning", "Air-Gap Offline");
      if (data.switched_to_local && data.active_model) {
        showToast(`Switched active model to local "${data.active_model}" for offline operation.`, "info", "Local Model Active");
      }
    }
    if (typeof invalidateSkillsCache === "function") invalidateSkillsCache();
    return isNowOnline;
  } catch (err) {
    console.error("Internet toggle error:", err);
    showToast(`Failed to update internet settings: ${err.message}`, "error");
    return false;
  }
}

function updateComposerPrivacyBar(isOnline, isFactcheck) {
  const bar = document.getElementById("composer-privacy-bar");
  const textEl = document.getElementById("composer-privacy-text");
  const actionBtn = document.getElementById("btn-composer-privacy-action");
  const iconLocal = document.getElementById("composer-privacy-icon-local");
  const iconOnline = document.getElementById("composer-privacy-icon-online");
  const online = Boolean(isOnline);
  const factcheck = Boolean(online && isFactcheck);

  if (bar) {
    bar.classList.toggle("is-local-only", !online);
    bar.classList.toggle("is-online", online);
  }
  if (iconLocal) iconLocal.classList.toggle("hidden", online);
  if (iconOnline) iconOnline.classList.toggle("hidden", !online);
  if (textEl) {
    if (!online) {
      textEl.textContent = "Local-Only · Prompts stay on device";
    } else if (factcheck) {
      textEl.textContent = "Online + Fact-Check · Prompts and replies sent to web APIs";
    } else {
      textEl.textContent = "Online · Prompts sent to web APIs";
    }
  }
  if (actionBtn) {
    actionBtn.textContent = online ? "Go Offline" : "Enable Online...";
    actionBtn.title = online
      ? "Switch immediately to Local-Only Air-Gap mode"
      : "Review outbound web disclosure and enable Online mode";
  }
}

function updateInternetUIState(isOnline, switchedModel, isFactcheck) {
  const effectiveFactcheck = isFactcheck !== undefined
    ? Boolean(isOnline && isFactcheck)
    : Boolean(isOnline && toggleFactcheck && toggleFactcheck.checked);

  // 1. Factcheck toggle (keep clickable while offline so clicking opens combined consent modal)
  if (toggleFactcheck) {
    toggleFactcheck.disabled = false;
    const lbl = toggleFactcheck.closest("label");
    if (!isOnline) {
      toggleFactcheck.checked = false;
      if (lbl) {
        lbl.classList.add("is-offline-dependent");
        lbl.style.opacity = "";
        lbl.title = "Requires Online mode — click to review privacy disclosure and enable Online & Fact-Check";
      }
    } else {
      if (isFactcheck !== undefined) {
        toggleFactcheck.checked = effectiveFactcheck;
      }
      if (lbl) {
        lbl.classList.remove("is-offline-dependent");
        lbl.style.opacity = "";
        lbl.title = "Toggle real-time fact-checking & citation verification";
      }
    }
  }

  // 1b. Composer outbound privacy status strip
  updateComposerPrivacyBar(isOnline, effectiveFactcheck);

  // 1c. Cloud AI offline status banner
  const cloudOfflineBanner = document.getElementById("cloud-offline-banner");
  if (cloudOfflineBanner) {
    cloudOfflineBanner.classList.toggle("hidden", Boolean(isOnline));
  }

  // 2. Update Model dropdown and switch away from cloud models if offline
  if (switchedModel) {
    activeModel = switchedModel;
  } else if (!isOnline) {
    const cloudProviders = window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));

    if (allCloudModels.includes(activeModel)) {
      const local = (availableModels || []).find(m => m.name && !allCloudModels.includes(m.name));
      if (local) {
        activeModel = local.name;
      } else {
        activeModel = "auto";
      }
    }
  }

  if (typeof populateModelSelectors === "function" && Array.isArray(availableModels)) {
    populateModelSelectors(availableModels);
  }
  if (window.__lastTeamRosterState && typeof renderTeamRoster === "function") {
    renderTeamRoster(window.__lastTeamRosterState.roster, window.__lastTeamRosterState.availableModels);
  }
  if (Array.isArray(window.__cloudProviders) && window.__cloudProviders.length > 0 && typeof renderCloudProvidersHub === "function") {
    renderCloudProvidersHub(window.__cloudProviders, activeModel, window.__cloudHealth);
  }
}

function isLabEnabled(labKey) {
  return localStorage.getItem(`hugur_lab_${labKey}`) === "true";
}

function switchTab(tab) {
  let requestedSupervisorMode = false;
  if (tab === "search") {
    tab = "chat";
    showToast("Use /web <query> in Chat or enable the Internet toggle for live web grounding.", "info", "Web Grounding");
  } else if (tab === "humanizer" || tab === "tools") {
    if (!isLabEnabled("humanizer")) {
      tab = "settings";
      showToast("Enable Humanizer & AI Detector under Settings → Labs & Optional Modules.", "info", "Labs Module");
    } else {
      tab = "tools";
    }
  }
  if (tab === "antigravity" || tab === "supervisor") {
    tab = "cowork";
    requestedSupervisorMode = true;
  } else if (tab === "team") {
    tab = "cowork";
  }
  currentTab = tab;

  const tabNames = {
    chat: "Chat & Reasoning",
    cowork: "HUGUR Cowork & AI Team Workstation",
    projects: "Project Workspaces",
    skills: "Plugins & MCPs",
    models: "Models & Hardware",
    cloud: "Cloud Models",
    tools: "Labs › Humanizer & AI Detector",
    team: "HUGUR Cowork & AI Team Workstation",
    developer: "Developer",
    settings: "Settings & System"
  };
  const viewBreadcrumb = document.getElementById("current-view-name");
  if (viewBreadcrumb) {
    viewBreadcrumb.textContent = tabNames[tab] || tab;
  }

  navItems.forEach((btn) => {
    if (btn.getAttribute("data-tab") === tab || (tab === "cowork" && btn.getAttribute("data-tab") === "team")) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });

  tabViews.forEach((view) => {
    if (view.id === `view-${tab}`) {
      view.classList.add("active");
    } else {
      view.classList.remove("active");
    }
  });

  if (tab === "models") {
    loadInstalledModels();
    if (typeof loadHubSearch === "function") loadHubSearch();
    if (typeof loadHubWatchFolders === "function") loadHubWatchFolders();
    if (typeof loadHubQueue === "function") loadHubQueue();
  }
  if (tab === "cloud") loadCloudModels();
  if (tab === "projects") {
    loadProjects();
    if (!activeProjectPath && (!projectsData.projects || projectsData.projects.length === 0)) {
      showToast("Select a project folder to browse files and enable AI Team features.", "info", "Workspace Setup");
    }
  }
  if (tab === "team" || tab === "cowork") {
    loadCoworkData();
    loadTeamRoster();
    if (typeof populateCoworkRunComposerSelectors === "function") {
      populateCoworkRunComposerSelectors();
    }
    if (requestedSupervisorMode && typeof setCoworkRunMode === "function") {
      window.switchCoworkSubnav?.("sessions");
      setCoworkRunMode("supervisor");
    }
  }
  if (tab === "skills") {
    loadSkills(false);
    loadAgencyCatalog(false).then(() => {
      if (agencyCatalogLoaded && isSkillsViewActive() && !_agencyDirectoryRendered) {
        renderAgencyDivisionOptions();
        renderAgencyDirectory();
        _agencyDirectoryRendered = true;
      }
    });
    loadMcpServers();
  }
  if (tab === "tools") {
    if (typeof window._refreshHumanizerStatus === "function") {
      window._refreshHumanizerStatus();
    }
    setTimeout(() => document.getElementById("humanizer-input-text")?.focus(), 50);
  }
  if (tab === "settings") {
    loadSystemCapabilities();
    loadDoctorTelemetry();
  }
  if (tab === "developer") {
    if (typeof onEnterDeveloperTab === "function") onEnterDeveloperTab();
  } else {
    if (typeof onLeaveDeveloperTab === "function") onLeaveDeveloperTab();
  }
}

// 2. Chat System with Native AI Team & Slash Commands Integration
let serverVisionReady = false;
let serverContextWindow = 16384;
let attachmentInspectorCollapsed = false;
const attachmentThumbCache = new Map();

const _VISION_MODEL_REGEX = /(llava|moondream|vision|bakllava|gemma-?3(?!:1b\b)|qwen2\.?5-?vl|qwen2-?vl|qwen3-?vl|qwen-vl|minicpm-v|pixtral|mistral-small-?3\.1|internvl|phi-?3\.5-vision|granite3\.2-vision|llama-?3\.2-.*vision|llama-?4|smolvlm|paligemma|deepseek-vl|kimi-vl|gemini-|gpt-4o|gpt-4-turbo|gpt-4\.1|gpt-4\.5|gpt-5|claude-3|claude-4|claude-sonnet|claude-opus|claude-haiku|grok-2-vision)/i;

function isModelNameVisionCapable(modelName) {
  const name = String(modelName || "").trim();
  if (!name) return false;
  return _VISION_MODEL_REGEX.test(name);
}

function hasVisionModelInstalled() {
  if (serverVisionReady) return true;
  if (Array.isArray(availableModels) && availableModels.some((m) => {
    if (m && typeof m === "object" && typeof m.supports_vision === "boolean") {
      return m.supports_vision;
    }
    const name = typeof m === "string" ? m : (m?.name || "");
    return isModelNameVisionCapable(name);
  })) {
    return true;
  }
  if (typeof activeModel === "string" && isModelNameVisionCapable(activeModel)) {
    return true;
  }
  if (headerModelSelect && headerModelSelect.options) {
    const opts = Array.from(headerModelSelect.options);
    if (opts.some((o) => o.value && isModelNameVisionCapable(o.value))) {
      return true;
    }
  }
  return false;
}

function getActiveContextWindowTokens() {
  if (serverContextWindow && Number(serverContextWindow) >= 2048) {
    return Number(serverContextWindow);
  }
  return 16384;
}

function updateAttachmentCapabilities() {
  const hasVision = hasVisionModelInstalled();
  if (chatFileInput) {
    if (hasVision) {
      chatFileInput.accept = ".txt,.md,.pdf,.doc,.docx,.xls,.xlsx,.csv,.json,.py,.js,.ts,.html,.css,.xml,.yaml,.yml,.log,.png,.jpg,.jpeg,.webp,.gif,.bmp";
      if (btnAttachFile) {
        btnAttachFile.title = "Attach images, documents, spreadsheets, PDFs, or code files (or paste with Ctrl+V)";
      }
    } else {
      chatFileInput.accept = ".txt,.md,.pdf,.doc,.docx,.xls,.xlsx,.csv,.json,.py,.js,.ts,.html,.css,.xml,.yaml,.yml,.log";
      if (btnAttachFile) {
        btnAttachFile.title = "Attach documents & code (Install a vision model like gemma3:12b, qwen2.5vl, or configure a cloud vision key to enable image inspection)";
      }
    }
  }
  if (typeof renderChatAttachmentsTray === "function" && Array.isArray(currentChatAttachments) && currentChatAttachments.length > 0) {
    renderChatAttachmentsTray();
  }
}

function isImageModelName(modelName) {
  const m = String(modelName || "").toLowerCase();
  return /imagen|dall-e|flux|z-image|sdxl|sd-turbo|stable-diffusion|pollinations/.test(m);
}

function switchToBestChatModel() {
  if (!headerModelSelect) return;
  const opts = Array.from(headerModelSelect.options);
  const preferred = opts.find((o) => o.value && !isImageModelName(o.value) && !o.value.startsWith("auto") && o.value !== "fusion")
    || opts.find((o) => o.value === "auto" || o.value === "auto:smart")
    || opts.find((o) => o.value && !isImageModelName(o.value));
  if (preferred) {
    headerModelSelect.value = preferred.value;
    headerModelSelect.dispatchEvent(new Event("change"));
  }
}

function updateChatPlaceholderForActiveModel() {
  if (!chatInput) return;
  const m = (activeModel || "").toLowerCase();
  const imgBanner = document.getElementById("image-mode-banner");
  const imgBannerTxt = document.getElementById("image-mode-banner-text");
  const btnSwitchChat = document.getElementById("btn-switch-chat-model");
  if (isImageModelName(m)) {
    chatInput.placeholder = `Image Mode (${activeModel}): Describe the image you want to create (e.g. 'sunset beach 8k'), or switch Model for text Q&A...`;
    if (imgBanner && imgBannerTxt) {
      imgBannerTxt.textContent = `Image Model Active (${activeModel}) — Only generates images. For text/code Q&A, switch to a Chat model.`;
      imgBanner.classList.remove("hidden");
    }
    if (btnSwitchChat && !btnSwitchChat._wired) {
      btnSwitchChat._wired = true;
      btnSwitchChat.addEventListener("click", switchToBestChatModel);
    }
  } else {
    if (imgBanner) imgBanner.classList.add("hidden");
    if (isModelNameVisionCapable(activeModel) || hasVisionModelInstalled()) {
      chatInput.placeholder = "Ask anything, paste images (Ctrl+V), or drop large files to auto-chunk...";
    } else {
      chatInput.placeholder = "Ask anything, drop large files to auto-chunk, or type @ / for agents and commands...";
    }
  }
}

const SLASH_COMMANDS = [
  { cmd: "/auto", desc: "Automate PC tasks (web, apps, folders, clipboard)", cat: "Automation" },
  { cmd: "/telegram", desc: "Open Telegram & stage message to @username or contact (with Approve & Send)", cat: "Automation" },
  { cmd: "/tg", desc: "Short alias for /telegram messaging", cat: "Automation" },
  { cmd: "/desktop", desc: "Control Windows mouse, keyboard, and UI elements safely", cat: "PC Control" },
  { cmd: "/mouse", desc: "Execute mouse/click/scroll actions on screen", cat: "PC Control" },
  { cmd: "/mail", desc: "Draft email & open Gmail/Outlook compose with Subject and Body", cat: "Automation" },
  { cmd: "/whatsapp", desc: "Open WhatsApp & prepare message to contact or phone", cat: "Automation" },
  { cmd: "/wa", desc: "Short alias for /whatsapp to message contacts quickly", cat: "Automation" },
  { cmd: "/youtube", desc: "Search or play video and music on YouTube in browser", cat: "Media" },
  { cmd: "/open", desc: "Launch safe desktop app (Chrome, Telegram, VS Code, Calc, Notepad, etc.)", cat: "Automation" },
  { cmd: "/internet on", desc: "Enable live real-time internet web access & RAG", cat: "Grounding" },
  { cmd: "/internet off", desc: "Disable internet access (strictly offline mode)", cat: "Grounding" },
  { cmd: "/factcheck on", desc: "Enable real-time fact-checking & audit engine", cat: "Auditing" },
  { cmd: "/factcheck off", desc: "Disable automated fact-checking", cat: "Auditing" },
  { cmd: "/deep", desc: "Run Tree-of-Thoughts + ThinkTools 5-stage deep reasoning with expanded context", cat: "Reasoning" },
  { cmd: "/tot", desc: "Explore BFS/DFS Tree-of-Thoughts branches (e.g. /tot dfs <goal>)", cat: "Reasoning" },
  { cmd: "/swarm", desc: "Dispatch autonomous multi-agent engineering swarm with deep verification", cat: "Agents" },
  { cmd: "/council", desc: "Convene multi-model deliberation council across independent local models", cat: "Reasoning" },
  { cmd: "/team", desc: "Open AI Team Cowork Run Composer", cat: "Agents" },
  { cmd: "/supervisor", desc: "Open Continuous Supervisor mode in AI Team Cowork", cat: "Agents" },
  { cmd: "/antigravity", desc: "Open Continuous Supervisor mode in AI Team Cowork", cat: "Agents" },
  { cmd: "/image", desc: "Generate image with Local FLUX (sd.cpp) or Free Cloud FLUX / Imagen / DALL-E", cat: "Creative" },
  { cmd: "/weather", desc: "Fetch live real-time weather telemetry", cat: "Tools" },
  { cmd: "/web", desc: "Search live web knowledge and display citations", cat: "Tools" },
  { cmd: "/mcp", desc: "Manage Model Context Protocol (MCP) servers & tools", cat: "System" },
  { cmd: "/models", desc: "Open Model Manager to pull or switch local models", cat: "System" },
  { cmd: "/projects", desc: "Open Project Workspace context & in-app file editor", cat: "System" },
  { cmd: "/settings", desc: "Open developer font typography, color mode, integrations & Labs", cat: "System" },
  { cmd: "/clear", desc: "Clear current conversation history", cat: "Chat" },
  { cmd: "/wifi", desc: "Scan & report currently connected Wi-Fi and all nearby networks", cat: "PC Diagnostics" },
  { cmd: "/doctor", desc: "Full workstation diagnostics (CPU, GPU, RAM, Disk, Battery, Wi-Fi, Ollama)", cat: "PC Diagnostics" },
  { cmd: "/disk", desc: "Show disk & storage free/used report across all mounted drives", cat: "PC Diagnostics" },
  { cmd: "/network", desc: "Show network adapters, IPv4, gateway, DNS & link speed", cat: "PC Diagnostics" },
  { cmd: "/battery", desc: "Show battery charge level, AC status & active Windows power plan", cat: "PC Diagnostics" },
  { cmd: "/processes", desc: "Show top running processes by RAM & CPU usage", cat: "PC Diagnostics" },
  { cmd: "/ps", desc: "Run PowerShell command on host/project (read-only instant, mutating HITL approved)", cat: "Terminal" },
  { cmd: "/cmd", desc: "Run CMD terminal command (read-only instant, general commands HITL approved)", cat: "Terminal" },
  { cmd: "/github status", desc: "Inspect Git branch, modified files, ahead/behind & recent commits", cat: "GitHub" },
  { cmd: "/github create repo", desc: "Create a new GitHub repository and connect origin remote (HITL confirmed)", cat: "GitHub" },
  { cmd: "/branch", desc: "Create and checkout a new Git branch (e.g. /branch feat/auth)", cat: "GitHub" },
  { cmd: "/push", desc: "Push current branch commits to GitHub origin (HITL confirmed)", cat: "GitHub" },
  { cmd: "/pull", desc: "Pull latest commits from GitHub origin (HITL confirmed)", cat: "GitHub" },
  { cmd: "/ci", desc: "Check GitHub Actions CI/CD workflow runs & local workflow files", cat: "GitHub" },
  { cmd: "/pr", desc: "List or inspect GitHub Pull Requests for current repository", cat: "GitHub" },
  { cmd: "/deps", desc: "Run offline Dependency Doctor audit (requirements.txt, package.json)", cat: "Developer" },
  { cmd: "/release-radar", desc: "Inspect manifest issues & GitHub release updates (air-gap gated)", cat: "Developer" },
  { cmd: "/scope", desc: "Detect git diff scope creep vs stated task intent (Keep / Split / Justify)", cat: "GitHub" },
  { cmd: "/archaeology", desc: "Reconstruct git commit origin & co-edited files for a file path", cat: "GitHub" },
  { cmd: "/time", desc: "Show local computer date, time, and timezone", cat: "PC Diagnostics" },
  { cmd: "/help", desc: "Display all available commands and keyboard shortcuts", cat: "Help" },
];
let activeSlashIndex = 0;
let _scanExternalWorkspaceSkills = false;

function refreshSkillSlashCommands(pluginCommands = [], mcpPrompts = []) {
  // Remove previous dynamic entries and rebuild cleanly for the current workspace
  for (let i = SLASH_COMMANDS.length - 1; i >= 0; i--) {
    if (SLASH_COMMANDS[i]._dynamic) SLASH_COMMANDS.splice(i, 1);
  }
  const existingSet = new Set(SLASH_COMMANDS.map((c) => c.cmd));
  (pluginCommands || []).forEach((pc) => {
    if (pc && pc.cmd && !existingSet.has(pc.cmd)) {
      SLASH_COMMANDS.push({
        cmd: pc.cmd,
        desc: pc.desc || "Workflow Skill",
        cat: pc.cat || "Workflow Skill",
        _dynamic: true,
      });
      existingSet.add(pc.cmd);
    }
  });
  (mcpPrompts || []).forEach((p) => {
    const cmdStr = `/mcp:${p.server_name}:${p.name}`;
    if (!existingSet.has(cmdStr)) {
      SLASH_COMMANDS.push({
        cmd: cmdStr,
        desc: p.description || "MCP Server Prompt",
        cat: "MCP Prompt",
        _dynamic: true,
      });
      existingSet.add(cmdStr);
    }
  });
}

function setupPcControlBar() {
  const chkCitations = document.getElementById("chk-show-citations");
  if (chkCitations) {
    const savedShow = localStorage.getItem("hugur_show_citations");
    const showCit = savedShow !== "0";
    chkCitations.checked = showCit;
    document.body.classList.toggle("hide-web-citations", !showCit);
    chkCitations.addEventListener("change", () => {
      const enabled = !!chkCitations.checked;
      localStorage.setItem("hugur_show_citations", enabled ? "1" : "0");
      document.body.classList.toggle("hide-web-citations", !enabled);
      showToast(enabled ? "Web Citations drawer enabled (collapsed until clicked)" : "Web Citations hidden in chat", "info");
    });
  }

  const selOpenUI = document.getElementById("select-openui-mode");
  if (selOpenUI) {
    const savedMode = localStorage.getItem("hugur_openui_mode") || "auto";
    if (["auto", "interactive", "markdown"].includes(savedMode)) {
      selOpenUI.value = savedMode;
    }
    selOpenUI.addEventListener("change", () => {
      const nextMode = selOpenUI.value || "auto";
      localStorage.setItem("hugur_openui_mode", nextMode);
      const labelMap = {
        auto: "UI Output: Auto (Charts, Forms & Tables when helpful)",
        interactive: "UI Output: Interactive OpenUI Mode",
        markdown: "UI Output: Plain Markdown / Text Only",
      };
      showToast(labelMap[nextMode] || `UI Output: ${nextMode}`, "info");
    });
  }

  const chkPc = document.getElementById("chk-pc-control-mode");
  const btnAbort = document.getElementById("btn-pc-abort");
  if (!chkPc) return;

  // Sync initial status from bridge
  fetch(`${API_BASE}/api/desktop/capabilities`)
    .then((r) => r.json())
    .then((d) => {
      if (d && d.success) {
        chkPc.checked = !!d.control_enabled;
        if (btnAbort) btnAbort.classList.toggle("hidden", !d.control_enabled);
      }
    })
    .catch(() => {});

  chkPc.addEventListener("change", async () => {
    const wantOn = chkPc.checked;
    if (wantOn) {
      const ok = await showPaiConfirm({
        title: "Enable PC Control Mode",
        badge: "Desktop Control",
        badgeTone: "warn",
        message:
          "HUGUR AI will be allowed to inspect Windows UI elements and control mouse/keyboard on your desktop.",
        safety:
          "Safety: Outbound Send actions always pause for Approve & Send, and moving your mouse to the top-left corner (0,0) triggers an immediate emergency stop.",
        confirmText: "Enable PC Control",
        cancelText: "Cancel",
      });
      if (!ok) {
        chkPc.checked = false;
        return;
      }
    }
    try {
      const res = await fetch(`${API_BASE}/api/desktop/control_toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: wantOn, confirm: wantOn }),
      });
      const data = await res.json();
      if (data.success) {
        chkPc.checked = !!data.control_enabled;
        if (btnAbort) btnAbort.classList.toggle("hidden", !data.control_enabled);
        showToast(
          data.control_enabled ? "PC Control Mode enabled (0,0 corner = Emergency Stop)" : "PC Control Mode disabled",
          data.control_enabled ? "info" : "success"
        );
      } else {
        chkPc.checked = !wantOn;
        showToast(data.error || "Failed to toggle PC Control Mode", "error");
      }
    } catch (err) {
      chkPc.checked = !wantOn;
      showToast(`PC Control error: ${err.message}`, "error");
    }
  });

  if (btnAbort) {
    btnAbort.addEventListener("click", async () => {
      try {
        await fetch(`${API_BASE}/api/desktop/abort`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        showToast("Emergency Stop signal sent to PC Automation.", "warning");
      } catch (_) {}
    });
  }
}

class ChatAutocompleteController {
  constructor(inputEl, statusEl) {
    this.inputEl = inputEl;
    this.statusEl = statusEl;
    this.popups = new Map();
    this.activeKey = null;
    this._announceTimer = null;
    this._outsideClickBound = false;
  }

  register(key, { popupEl, listEl, optionIdPrefix, onClose } = {}) {
    if (!popupEl || !listEl) return;
    this.popups.set(key, {
      popupEl,
      listEl,
      optionIdPrefix: optionIdPrefix || `${key}-option`,
      activeIndex: 0,
      onClose: typeof onClose === "function" ? onClose : null,
    });
    if (!this._outsideClickBound) {
      this._outsideClickBound = true;
      document.addEventListener("click", (e) => {
        if (!this.activeKey) return;
        const activePopup = this.popups.get(this.activeKey);
        if (!activePopup) return;
        const path = typeof e.composedPath === "function" ? e.composedPath() : [];
        const insidePopup = activePopup.popupEl.contains(e.target) || path.includes(activePopup.popupEl);
        const onInput = e.target === this.inputEl || path.includes(this.inputEl);
        if (!insidePopup && !onInput) {
          this.close(this.activeKey);
        }
      });
    }
  }

  isOpen(key) {
    const entry = this.popups.get(key);
    return Boolean(entry && !entry.popupEl.classList.contains("hidden"));
  }

  isAnyOpen() {
    return this.activeKey !== null && this.isOpen(this.activeKey);
  }

  getActiveIndex(key) {
    const entry = this.popups.get(key);
    return entry ? entry.activeIndex : 0;
  }

  setActiveIndex(key, index, { sync = true, scroll = true } = {}) {
    const entry = this.popups.get(key);
    if (!entry) return;
    entry.activeIndex = Math.max(0, index);
    if (sync) {
      this.syncActiveItem(key, { scroll });
    }
  }

  getOptionId(key, index) {
    const entry = this.popups.get(key);
    const prefix = entry ? entry.optionIdPrefix : `${key}-option`;
    return `${prefix}-${index}`;
  }

  getOptions(key) {
    const entry = this.popups.get(key);
    if (!entry) return [];
    return Array.from(entry.listEl.querySelectorAll('[role="option"]'));
  }

  getActiveOption(key) {
    const options = this.getOptions(key);
    const entry = this.popups.get(key);
    if (!entry || !options.length) return null;
    const idx = Math.max(0, Math.min(entry.activeIndex, options.length - 1));
    return options[idx] || null;
  }

  open(key) {
    const entry = this.popups.get(key);
    if (!entry) return;
    if (this.activeKey && this.activeKey !== key) {
      this.close(this.activeKey);
    }
    this.activeKey = key;
    entry.popupEl.classList.remove("hidden");
    if (this.inputEl) {
      this.inputEl.setAttribute("aria-expanded", "true");
      if (entry.listEl.id) {
        this.inputEl.setAttribute("aria-controls", entry.listEl.id);
      }
    }
    this.syncActiveItem(key, { scroll: false });
  }

  close(key, { restoreFocus = false } = {}) {
    const entry = this.popups.get(key);
    if (!entry) return;
    const wasOpen = !entry.popupEl.classList.contains("hidden");
    entry.popupEl.classList.add("hidden");
    if (this.activeKey === key) {
      this.activeKey = null;
      if (this.inputEl) {
        this.inputEl.setAttribute("aria-expanded", "false");
        this.inputEl.removeAttribute("aria-controls");
        this.inputEl.removeAttribute("aria-activedescendant");
      }
      this.clearAnnouncement();
    }
    if (wasOpen && entry.onClose) {
      entry.onClose();
    }
    if (restoreFocus && this.inputEl) {
      this.inputEl.focus();
    }
  }

  closeAll({ restoreFocus = false } = {}) {
    for (const key of this.popups.keys()) {
      this.close(key, { restoreFocus: false });
    }
    if (restoreFocus && this.inputEl) {
      this.inputEl.focus();
    }
  }

  syncActiveItem(key, { scroll = true } = {}) {
    const entry = this.popups.get(key);
    if (!entry) return null;
    const options = this.getOptions(key);
    if (!options.length) {
      entry.activeIndex = 0;
      if (this.activeKey === key && this.inputEl) {
        this.inputEl.removeAttribute("aria-activedescendant");
      }
      return null;
    }
    entry.activeIndex = Math.max(0, Math.min(entry.activeIndex, options.length - 1));
    let activeEl = null;
    options.forEach((item, idx) => {
      if (!item.id) {
        item.id = this.getOptionId(key, idx);
      }
      const isActive = idx === entry.activeIndex;
      item.classList.toggle("active", isActive);
      item.setAttribute("aria-selected", isActive ? "true" : "false");
      if (isActive) {
        activeEl = item;
        if (scroll && typeof item.scrollIntoView === "function") {
          item.scrollIntoView({ block: "nearest" });
        }
      }
    });
    if (this.activeKey === key && this.inputEl) {
      if (activeEl && activeEl.id) {
        this.inputEl.setAttribute("aria-activedescendant", activeEl.id);
      } else {
        this.inputEl.removeAttribute("aria-activedescendant");
      }
    }
    return activeEl;
  }

  moveActive(key, delta) {
    const entry = this.popups.get(key);
    if (!entry) return null;
    const options = this.getOptions(key);
    if (!options.length) return null;
    entry.activeIndex = (entry.activeIndex + delta + options.length) % options.length;
    return this.syncActiveItem(key, { scroll: true });
  }

  announce(message, { delayMs = 150 } = {}) {
    if (!this.statusEl) return;
    if (this._announceTimer) {
      clearTimeout(this._announceTimer);
      this._announceTimer = null;
    }
    const text = String(message || "").trim();
    if (!text) {
      this.statusEl.textContent = "";
      return;
    }
    const applyText = () => {
      this._announceTimer = null;
      if (!this.statusEl) return;
      if (this.statusEl.textContent === text) {
        this.statusEl.textContent = "";
        requestAnimationFrame(() => {
          if (this.statusEl) this.statusEl.textContent = text;
        });
      } else {
        this.statusEl.textContent = text;
      }
    };
    if (delayMs <= 0) {
      applyText();
    } else {
      this._announceTimer = setTimeout(applyText, delayMs);
    }
  }

  clearAnnouncement() {
    if (this._announceTimer) {
      clearTimeout(this._announceTimer);
      this._announceTimer = null;
    }
    if (this.statusEl) {
      this.statusEl.textContent = "";
    }
  }
}

const chatAutocompleteController = new ChatAutocompleteController(chatInput, chatAutocompleteStatus);

function setupSlashCommands() {
  if (!slashCommandsPopup || !slashCommandsList || !chatInput) return;

  chatAutocompleteController.register("slash", {
    popupEl: slashCommandsPopup,
    listEl: slashCommandsList,
    optionIdPrefix: "slash-option",
  });

  const ZERO_ARG_SLASH_COMMANDS = new Set([
    "/clear", "/team", "/supervisor", "/antigravity",
    "/internet on", "/internet off", "/factcheck on", "/factcheck off",
    "/mcp", "/plugins", "/skills", "/models", "/settings",
    "/search", "/web", "/tools", "/humanize", "/humanizer", "/detector",
    "/projects", "/help", "/wifi", "/doctor", "/disk", "/network",
    "/battery", "/processes", "/time", "/github status", "/ci", "/pr",
    "/deps", "/release-radar", "/scope"
  ]);

  function renderSlashList(filterText = "") {
    const raw = String(filterText || "");
    const q = raw.trim().toLowerCase();
    const hasWhitespace = /\s/.test(raw);
    const filtered = SLASH_COMMANDS.filter((item) => {
      const cmdLow = item.cmd.toLowerCase();
      const descLow = (item.desc || "").toLowerCase();
      if (!q) return true;
      if (hasWhitespace) {
        // After typing whitespace (e.g. "/youtube open music"), only show multi-word commands that match
        return cmdLow.startsWith(q) || (cmdLow.includes(" ") && cmdLow.includes(q));
      }
      return cmdLow.includes(q) || descLow.includes(q);
    });

    slashCommandsList.innerHTML = "";
    if (filtered.length === 0) {
      slashCommandsList.innerHTML = `<div class="slash-item empty">No matching slash commands</div>`;
      chatAutocompleteController.setActiveIndex("slash", 0, { sync: true, scroll: false });
      activeSlashIndex = 0;
      return { hasMatches: false, count: 0 };
    }

    const shown = filtered.slice(0, 40);
    let nextIdx = Math.min(chatAutocompleteController.getActiveIndex("slash"), shown.length - 1);
    if (nextIdx < 0) nextIdx = 0;
    chatAutocompleteController.setActiveIndex("slash", nextIdx, { sync: false });
    activeSlashIndex = nextIdx;

    shown.forEach((item, idx) => {
      const el = document.createElement("div");
      const isSelected = idx === nextIdx;
      el.id = chatAutocompleteController.getOptionId("slash", idx);
      el.setAttribute("role", "option");
      el.setAttribute("aria-selected", isSelected ? "true" : "false");
      el.className = `slash-item ${isSelected ? "active" : ""}`;
      el.innerHTML = `
        <div class="slash-item-left">
          <span class="slash-cmd-pill font-mono-target">${escapeHtml(item.cmd)}</span>
          <span class="slash-cmd-desc">${escapeHtml(item.desc)}</span>
        </div>
        <span class="slash-cmd-cat">${escapeHtml(item.cat)}</span>
      `;
      el.addEventListener("click", () => {
        applySlashCommand(item.cmd);
      });
      el.addEventListener("mouseenter", () => {
        chatAutocompleteController.setActiveIndex("slash", idx, { scroll: false });
        activeSlashIndex = idx;
      });
      slashCommandsList.appendChild(el);
    });
    chatAutocompleteController.syncActiveItem("slash", { scroll: false });
    return { hasMatches: true, count: filtered.length };
  }

  function applySlashCommand(cmd) {
    const isZeroArg = ZERO_ARG_SLASH_COMMANDS.has(String(cmd || "").toLowerCase());
    chatInput.value = isZeroArg ? cmd : (cmd + (cmd.includes(" ") ? "" : " "));
    chatAutocompleteController.close("slash", { restoreFocus: true });
    chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
  }

  chatInput.addEventListener("input", () => {
    chatInput.style.height = "auto";
    const nextH = Math.min(chatInput.scrollHeight, 150);
    chatInput.style.height = `${Math.max(nextH, 42)}px`;
    chatInput.style.overflowY = chatInput.scrollHeight > 150 ? "auto" : "hidden";

    const val = chatInput.value;
    if (val.startsWith("/")) {
      chatAutocompleteController.setActiveIndex("slash", 0, { sync: false });
      activeSlashIndex = 0;
      const { hasMatches, count } = renderSlashList(val);
      // Hide popup automatically once arguments begin (e.g. "/youtube open music") so Enter submits normally
      if (/\s/.test(val) && !hasMatches) {
        chatAutocompleteController.close("slash");
      } else {
        chatAutocompleteController.open("slash");
        chatAutocompleteController.announce(
          hasMatches
            ? `${count} matching slash ${count === 1 ? "command" : "commands"} available.`
            : "No matching slash commands."
        );
      }
    } else {
      chatAutocompleteController.close("slash");
    }
  });

  chatInput.addEventListener("keydown", (e) => {
    if (!chatAutocompleteController.isOpen("slash")) return;

    const items = chatAutocompleteController.getOptions("slash");
    if (!items.length) {
      if (e.key === "Escape") {
        e.preventDefault();
        chatAutocompleteController.close("slash", { restoreFocus: true });
      } else if (e.key === "Enter" && !e.shiftKey) {
        chatAutocompleteController.close("slash");
      }
      return;
    }

    if (e.key === "ArrowDown") {
      e.preventDefault();
      chatAutocompleteController.moveActive("slash", 1);
      activeSlashIndex = chatAutocompleteController.getActiveIndex("slash");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      chatAutocompleteController.moveActive("slash", -1);
      activeSlashIndex = chatAutocompleteController.getActiveIndex("slash");
    } else if (e.key === "Tab") {
      const activeOption = chatAutocompleteController.getActiveOption("slash");
      const activeEl = activeOption ? activeOption.querySelector(".slash-cmd-pill") : null;
      if (activeEl) {
        e.preventDefault();
        applySlashCommand(activeEl.textContent.trim());
      }
    } else if (e.key === "Enter" && !e.shiftKey) {
      const activeOption = chatAutocompleteController.getActiveOption("slash");
      const activeEl = activeOption ? activeOption.querySelector(".slash-cmd-pill") : null;
      if (activeEl) {
        const selectedCmd = activeEl.textContent.trim();
        const currentTrimmed = chatInput.value.trim().toLowerCase();
        // If user already typed an exact standalone command or full command + args, hide popup and let form submit
        if (
          (currentTrimmed === selectedCmd.toLowerCase() && ZERO_ARG_SLASH_COMMANDS.has(selectedCmd.toLowerCase())) ||
          /\s/.test(chatInput.value) && currentTrimmed !== "/internet" && currentTrimmed !== "/factcheck" && currentTrimmed !== "/github"
        ) {
          chatAutocompleteController.close("slash");
          return;
        }
        e.preventDefault();
        applySlashCommand(selectedCmd);
      }
    } else if (e.key === "Escape") {
      e.preventDefault();
      chatAutocompleteController.close("slash", { restoreFocus: true });
    }
  });
}

// 2b. @Agent Mentions Autocomplete & Agency Directory (283 Specialist Roles)
let agencyCatalog = [];
let agencyDivisions = [];
let agencyCatalogLoaded = false;
let agencyCatalogInFlight = null;
let _agencyDirectoryRendered = false;
let activeMentionIndex = 0;
let activeMentionDivision = "all";
let currentMentionRange = null; // { start, end, query }

function isSkillsViewActive() {
  const view = document.getElementById("view-skills");
  if (view) return view.classList.contains("active");
  return currentTab === "skills";
}

async function loadAgencyCatalog(forceRefresh = false) {
  if (agencyCatalogLoaded && !forceRefresh && agencyCatalog.length > 0) return agencyCatalog;
  if (agencyCatalogInFlight && !forceRefresh) return agencyCatalogInFlight;
  const requestPromise = (async () => {
    try {
      const res = await fetch(`${API_BASE}/api/agents/catalog?limit=600`);
      const data = await res.json();
      if (data && data.success && Array.isArray(data.agents)) {
        agencyCatalog = data.agents;
        agencyDivisions = Array.isArray(data.divisions) ? data.divisions : [];
        agencyCatalogLoaded = true;
        if (typeof isSkillsViewActive === "function" ? isSkillsViewActive() : true) {
          renderAgencyDivisionOptions();
          renderAgencyDirectory();
          _agencyDirectoryRendered = true;
        } else {
          _agencyDirectoryRendered = false;
        }
      }
    } catch (err) {
      console.warn("Agency catalog load skipped/failed:", err);
    }
    return agencyCatalog;
  })();
  agencyCatalogInFlight = requestPromise;
  try {
    return await requestPromise;
  } finally {
    if (agencyCatalogInFlight === requestPromise) {
      agencyCatalogInFlight = null;
    }
  }
}

function getFilteredAgencyAgents(query = "", division = "all", limit = 45) {
  const q = String(query || "").trim().replace(/^@/, "").toLowerCase();
  const divFilter = String(division || "all").toLowerCase();
  const scored = [];
  for (const ag of agencyCatalog) {
    const agDiv = String(ag.division || "").toLowerCase();
    if (divFilter !== "all" && agDiv !== divFilter) continue;
    const aid = String(ag.id || "").toLowerCase();
    const shortA = String(ag.short_alias || aid).toLowerCase();
    const eccAliases = Array.isArray(ag.ecc_aliases) ? ag.ecc_aliases.map((x) => String(x).toLowerCase()) : [];
    const name = String(ag.name || "").toLowerCase();
    const desc = String(ag.description || "").toLowerCase();
    const tags = Array.isArray(ag.tags) ? ag.tags.join(" ").toLowerCase() : "";
    if (!q) {
      scored.push([agDiv === "engineering" ? 1 : agDiv === "design" ? 2 : agDiv === "security" ? 3 : agDiv === "testing" ? 4 : 10, shortA, ag]);
      continue;
    }
    let score = 0;
    if (shortA === q || aid === q || eccAliases.includes(q)) score = 100;
    else if (shortA.startsWith(q) || aid.startsWith(q) || eccAliases.some((a) => a.startsWith(q))) score = 85;
    else if (shortA.includes(q) || aid.includes(q) || eccAliases.some((a) => a.includes(q))) score = 65;
    else if (name.includes(q)) score = 55;
    else if (tags.includes(q) || agDiv.includes(q)) score = 35;
    else if (desc.includes(q)) score = 20;
    if (score > 0) scored.push([-score, shortA, ag]);
  }
  scored.sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : a[1].localeCompare(b[1])));
  return scored.slice(0, limit).map((item) => item[2]);
}

function setupMentionAutocomplete() {
  if (!mentionAgentsPopup || !mentionAgentsList || !chatInput) return;

  chatAutocompleteController.register("mention", {
    popupEl: mentionAgentsPopup,
    listEl: mentionAgentsList,
    optionIdPrefix: "mention-option",
    onClose: () => {
      currentMentionRange = null;
    },
  });

  function getDivisionDefinitions() {
    return [
      { id: "all", label: `All (${agencyCatalog.length})`, announceLabel: "All divisions" },
      { id: "engineering", label: "Engineering", announceLabel: "Engineering" },
      { id: "design", label: "Design & UI", announceLabel: "Design and UI" },
      { id: "security", label: "Security", announceLabel: "Security" },
      { id: "testing", label: "Testing & QA", announceLabel: "Testing and QA" },
      { id: "product", label: "Product", announceLabel: "Product" },
      { id: "project-management", label: "PM", announceLabel: "Project Management" },
      { id: "specialized", label: "Specialized", announceLabel: "Specialized" },
    ];
  }

  function detectMentionAtCursor() {
    const pos = typeof chatInput.selectionStart === "number" ? chatInput.selectionStart : chatInput.value.length;
    const before = chatInput.value.slice(0, pos);
    const m = before.match(/(?:^|[\s(\["'])@([a-zA-Z0-9_-]*)$/);
    if (!m) return null;
    const atPos = pos - m[1].length - 1;
    return { start: atPos, end: pos, query: m[1] || "" };
  }

  function renderDivisionChips({ preserveFocusDivision = null } = {}) {
    if (!mentionDivisionPills) return;
    const topDivs = getDivisionDefinitions();
    const existingChips = Array.from(mentionDivisionPills.querySelectorAll(".mention-div-chip"));
    const canUpdateInPlace =
      existingChips.length === topDivs.length &&
      existingChips.every((el, idx) => el.dataset.division === topDivs[idx].id);

    if (canUpdateInPlace) {
      topDivs.forEach((d, idx) => {
        const btn = existingChips[idx];
        const isPressed = activeMentionDivision === d.id;
        btn.classList.toggle("active", isPressed);
        btn.setAttribute("aria-pressed", isPressed ? "true" : "false");
        btn.textContent = d.label;
      });
      return;
    }

    const focusedDivision =
      preserveFocusDivision ||
      (document.activeElement && mentionDivisionPills.contains(document.activeElement)
        ? document.activeElement.dataset.division
        : null);

    mentionDivisionPills.innerHTML = "";
    topDivs.forEach((d) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isPressed = activeMentionDivision === d.id;
      btn.className = `mention-div-chip ${isPressed ? "active" : ""}`;
      btn.dataset.division = d.id;
      btn.setAttribute("aria-pressed", isPressed ? "true" : "false");
      btn.textContent = d.label;
      btn.addEventListener("click", () => {
        activeMentionDivision = d.id;
        chatAutocompleteController.setActiveIndex("mention", 0, { sync: false });
        activeMentionIndex = 0;
        renderDivisionChips({ preserveFocusDivision: d.id });
        renderMentionList(currentMentionRange ? currentMentionRange.query : "", { announceImmediate: true });
      });
      mentionDivisionPills.appendChild(btn);
    });

    if (focusedDivision) {
      const targetBtn = mentionDivisionPills.querySelector(
        `.mention-div-chip[data-division="${CSS.escape(focusedDivision)}"]`
      );
      if (targetBtn) {
        targetBtn.focus();
      }
    }
  }

  if (mentionDivisionPills) {
    mentionDivisionPills.addEventListener("keydown", (e) => {
      if (!chatAutocompleteController.isOpen("mention")) return;
      const chips = Array.from(mentionDivisionPills.querySelectorAll(".mention-div-chip"));
      const currentIdx = chips.indexOf(document.activeElement);

      if (e.key === "Escape") {
        e.preventDefault();
        e.stopImmediatePropagation();
        chatAutocompleteController.close("mention", { restoreFocus: true });
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopImmediatePropagation();
        const options = chatAutocompleteController.getOptions("mention");
        if (options.length > 1) {
          chatAutocompleteController.moveActive("mention", e.key === "ArrowDown" ? 1 : -1);
          activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
        } else {
          chatAutocompleteController.syncActiveItem("mention");
          activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
        }
        chatInput.focus();
      } else if (e.key === "Tab") {
        if (!e.shiftKey && currentIdx === chips.length - 1) {
          e.preventDefault();
          chatInput.focus();
        } else if (e.shiftKey && currentIdx === 0) {
          e.preventDefault();
          chatInput.focus();
        }
      }
    });
  }

  function insertMentionHandle(handle) {
    const val = chatInput.value;
    const range = currentMentionRange || { start: val.length, end: val.length };
    const before = val.slice(0, range.start);
    const after = val.slice(range.end);
    const inserted = `@${handle} `;
    chatInput.value = before + inserted + after;
    const nextCursor = (before + inserted).length;
    chatAutocompleteController.close("mention", { restoreFocus: true });
    currentMentionRange = null;
    chatInput.setSelectionRange(nextCursor, nextCursor);
    chatInput.style.height = "auto";
    chatInput.style.height = `${Math.max(Math.min(chatInput.scrollHeight, 150), 42)}px`;
  }

  function renderMentionList(queryText = "", { announceImmediate = false } = {}) {
    if (!agencyCatalogLoaded) {
      mentionAgentsList.innerHTML = `<div class="slash-item empty">Loading Agency Specialist catalog...</div>`;
      chatAutocompleteController.syncActiveItem("mention", { scroll: false });
      loadAgencyCatalog().then(() => {
        if (chatAutocompleteController.isOpen("mention")) {
          renderDivisionChips();
          renderMentionList(queryText);
        }
      });
      return;
    }

    const filtered = getFilteredAgencyAgents(queryText, activeMentionDivision, 40);
    if (mentionPopupTitle) {
      mentionPopupTitle.textContent = `Specialist Agency Agents (${filtered.length} matching / ${agencyCatalog.length} total)`;
    }

    const divDef = getDivisionDefinitions().find((d) => d.id === activeMentionDivision);
    const divSuffix = activeMentionDivision !== "all" && divDef ? ` in ${divDef.announceLabel}` : "";

    mentionAgentsList.innerHTML = "";
    if (filtered.length === 0) {
      mentionAgentsList.innerHTML = `<div class="slash-item empty">No matching @agent found</div>`;
      chatAutocompleteController.setActiveIndex("mention", 0, { sync: true, scroll: false });
      activeMentionIndex = 0;
      chatAutocompleteController.announce(
        `No matching specialist agents found${divSuffix}.`,
        { delayMs: announceImmediate ? 0 : 150 }
      );
      return;
    }

    let nextIdx = Math.min(chatAutocompleteController.getActiveIndex("mention"), filtered.length - 1);
    if (nextIdx < 0) nextIdx = 0;
    chatAutocompleteController.setActiveIndex("mention", nextIdx, { sync: false });
    activeMentionIndex = nextIdx;

    filtered.forEach((ag, idx) => {
      const handle = ag.short_alias || ag.id;
      const el = document.createElement("div");
      const isSelected = idx === nextIdx;
      el.id = chatAutocompleteController.getOptionId("mention", idx);
      el.setAttribute("role", "option");
      el.setAttribute("aria-selected", isSelected ? "true" : "false");
      el.className = `slash-item ${isSelected ? "active" : ""}`;
      el.dataset.handle = handle;
      el.innerHTML = `
        <div class="slash-item-left" style="min-width: 0; flex: 1;">
          <span class="slash-cmd-pill font-mono-target">@${escapeHtml(handle)}</span>
          <span class="slash-cmd-desc" style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
            <strong>${escapeHtml(ag.name)}</strong> &mdash; ${escapeHtml(ag.description || "")}
          </span>
        </div>
        <div class="mention-agent-badges">
          <span class="mention-role-slot">${escapeHtml(ag.nexus_role || "specialist")}</span>
          <span class="slash-cmd-cat">${escapeHtml(ag.division || "general")}</span>
        </div>
      `;
      el.addEventListener("mousedown", (e) => {
        e.preventDefault();
        insertMentionHandle(handle);
      });
      el.addEventListener("mouseenter", () => {
        chatAutocompleteController.setActiveIndex("mention", idx, { scroll: false });
        activeMentionIndex = idx;
      });
      mentionAgentsList.appendChild(el);
    });

    chatAutocompleteController.syncActiveItem("mention", { scroll: false });
    chatAutocompleteController.announce(
      `${filtered.length} matching specialist ${filtered.length === 1 ? "agent" : "agents"}${divSuffix}.`,
      { delayMs: announceImmediate ? 0 : 150 }
    );
  }

  function refreshMentionPopup() {
    const det = detectMentionAtCursor();
    if (det) {
      currentMentionRange = det;
      chatAutocompleteController.setActiveIndex("mention", 0, { sync: false });
      activeMentionIndex = 0;
      chatAutocompleteController.open("mention");
      renderDivisionChips();
      renderMentionList(det.query);
    } else {
      currentMentionRange = null;
      chatAutocompleteController.close("mention");
    }
  }

  chatInput.addEventListener("input", refreshMentionPopup);
  chatInput.addEventListener("click", refreshMentionPopup);
  chatInput.addEventListener("keydown", (e) => {
    if (!chatAutocompleteController.isOpen("mention")) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.close("mention", { restoreFocus: true });
      return;
    }

    if (e.key === "Tab" && !e.shiftKey) {
      const targetChip =
        mentionDivisionPills &&
        (mentionDivisionPills.querySelector('.mention-div-chip[aria-pressed="true"]') ||
          mentionDivisionPills.querySelector(".mention-div-chip"));
      if (targetChip) {
        e.preventDefault();
        e.stopImmediatePropagation();
        targetChip.focus();
        return;
      }
    }

    const items = chatAutocompleteController.getOptions("mention");
    if (!items.length) return;

    if (e.key === "ArrowDown") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.moveActive("mention", 1);
      activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      e.stopImmediatePropagation();
      chatAutocompleteController.moveActive("mention", -1);
      activeMentionIndex = chatAutocompleteController.getActiveIndex("mention");
    } else if (e.key === "Enter" && !e.shiftKey) {
      const activeEl = chatAutocompleteController.getActiveOption("mention");
      const h = activeEl ? activeEl.dataset.handle : "";
      if (h) {
        e.preventDefault();
        e.stopImmediatePropagation();
        insertMentionHandle(h);
      }
    }
  });
}

function formatBytes(bytes) {
  if (!bytes || bytes === 0) return "0 B";
  const k = 1024;
  const sizes = ["B", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
}

const PINNED_ATTACHMENTS_STORAGE_KEY = "hugur_pinned_chat_attachments";
const ACTIVE_RAG_COLLECTIONS_STORAGE_KEY = "hugur_active_rag_collections";

let ragCollections = [];
let activeRagCollectionIds = [];
let ragEmbeddingStatus = {
  available: false,
  model: "",
  mode: "fts5_bm25",
  recommended_model: "nomic-embed-text",
};
let ragTargetUploadCollectionId = "";

function loadPersistedRagState() {
  try {
    const rawCols = localStorage.getItem(ACTIVE_RAG_COLLECTIONS_STORAGE_KEY);
    if (rawCols) {
      const parsedCols = JSON.parse(rawCols);
      if (Array.isArray(parsedCols)) {
        activeRagCollectionIds = parsedCols.filter(id => typeof id === "string" && id.trim());
      }
    }
  } catch (_) {
    activeRagCollectionIds = [];
  }
  try {
    const rawAtts = localStorage.getItem(PINNED_ATTACHMENTS_STORAGE_KEY);
    if (rawAtts) {
      const parsedAtts = JSON.parse(rawAtts);
      if (Array.isArray(parsedAtts)) {
        currentChatAttachments = parsedAtts.filter(a => a && typeof a === "object" && a.name);
      }
    }
  } catch (_) {
    currentChatAttachments = [];
  }
}

function savePinnedChatAttachments() {
  try {
    const toPersist = (currentChatAttachments || [])
      .filter(att => att && !att.image_base64 && att.type !== "image")
      .map(att => ({
        ...stripAttachmentForStorage(att),
        content: att.auto_rag && att.rag_doc_id ? "" : String(att.content || "").slice(0, 15000),
      }));
    localStorage.setItem(PINNED_ATTACHMENTS_STORAGE_KEY, JSON.stringify(toPersist));
  } catch (_) {}
}

function saveActiveRagCollections() {
  try {
    localStorage.setItem(ACTIVE_RAG_COLLECTIONS_STORAGE_KEY, JSON.stringify(activeRagCollectionIds || []));
  } catch (_) {}
}

function updateDocumentsActiveBadge() {
  const badge = document.getElementById("documents-active-count-badge");
  if (!badge) return;
  const attCount = Array.isArray(currentChatAttachments) ? currentChatAttachments.length : 0;
  const colCount = Array.isArray(activeRagCollectionIds) ? activeRagCollectionIds.length : 0;
  badge.textContent = String(attCount + colCount);
}

function formatTokensCompact(tokens) {
  const n = Number(tokens) || 0;
  if (n >= 1000) {
    const k = n / 1000;
    return (k >= 10 ? k.toFixed(0) : k.toFixed(1)) + "k";
  }
  return String(n);
}

function stripAttachmentForStorage(att) {
  if (!att || typeof att !== "object") return att;
  return {
    attachment_id: att.attachment_id || "",
    session_id: att.session_id || activeSessionId || "default_session",
    name: att.name || att.filename || "document",
    type: att.type || "file",
    mime_type: att.mime_type || "",
    size: att.size || 0,
    size_str: att.size_str || formatBytes(att.size || 0),
    char_count: att.char_count || 0,
    token_estimate: att.token_estimate || 0,
    page_count: att.page_count || 0,
    sheet_count: att.sheet_count || 0,
    chunk_count: att.chunk_count || 0,
    rag_doc_id: att.rag_doc_id || "",
    auto_rag: Boolean(att.auto_rag),
    retrieval_mode: att.retrieval_mode || "",
    fit_mode: att.fit_mode || att.recommended_fit_mode || "inline",
    recommended_fit_mode: att.recommended_fit_mode || att.fit_mode || "inline",
    exceeds_window: Boolean(att.exceeds_window),
    context_window: att.context_window || getActiveContextWindowTokens(),
    thumbnail_url: att.thumbnail_url || "",
    preview_url: att.preview_url || "",
    preview: att.preview || "",
    source: att.source || "picker",
    vault_saved: Boolean(att.vault_saved || att.attachment_id),
  };
}

async function loadAttachmentThumbnailIntoElement(att, imgEl) {
  if (!att || !imgEl || !att.thumbnail_url) return;
  const cacheKey = att.attachment_id || att.thumbnail_url;
  if (attachmentThumbCache.has(cacheKey)) {
    imgEl.src = attachmentThumbCache.get(cacheKey);
    return;
  }
  try {
    const url = att.thumbnail_url.startsWith("http") ? att.thumbnail_url : `${API_BASE}${att.thumbnail_url}`;
    const res = await fetch(url);
    if (!res.ok) return;
    const blob = await res.blob();
    const dataUrl = await new Promise((resolve) => {
      const fr = new FileReader();
      fr.onload = () => resolve(typeof fr.result === "string" ? fr.result : "");
      fr.onerror = () => resolve("");
      fr.readAsDataURL(blob);
    });
    if (dataUrl) {
      attachmentThumbCache.set(cacheKey, dataUrl);
      imgEl.src = dataUrl;
    }
  } catch (_) {}
}

function hydrateAttachmentThumbnailsInContainer(container, attachments) {
  if (!container || !Array.isArray(attachments) || attachments.length === 0) return;
  const byId = new Map();
  attachments.forEach((a) => {
    if (a && a.attachment_id && a.thumbnail_url) byId.set(a.attachment_id, a);
  });
  container.querySelectorAll("img[data-att-thumb-id]").forEach((imgEl) => {
    const aid = imgEl.getAttribute("data-att-thumb-id");
    const att = byId.get(aid);
    if (att) loadAttachmentThumbnailIntoElement(att, imgEl);
  });
}

function renderChatAttachmentsTray() {
  updateDocumentsActiveBadge();
  if (!chatAttachmentsTray) return;
  const atts = Array.isArray(currentChatAttachments) ? currentChatAttachments : [];
  const activeCols = (Array.isArray(activeRagCollectionIds) ? activeRagCollectionIds : [])
    .map(cid => {
      const found = (Array.isArray(ragCollections) ? ragCollections : []).find(c => c.id === cid);
      return found ? { id: found.id, name: found.name, file_count: found.file_count || 0 } : null;
    })
    .filter(Boolean);

  if (atts.length === 0 && activeCols.length === 0) {
    chatAttachmentsTray.innerHTML = "";
    chatAttachmentsTray.classList.add("hidden");
    return;
  }
  chatAttachmentsTray.classList.remove("hidden");
  const colHtml = activeCols.map((col) => `
    <div class="chat-attachment-chip is-collection-chip" title="Active Local RAG Collection: ${escapeHtml(col.name)} (${col.file_count} files)">
      <span class="rag-status-dot" aria-hidden="true"></span>
      <span class="att-name">Collection: ${escapeHtml(col.name)} · Active</span>
      ${renderAccessibleIconButtonHtml({
        label: `Deactivate collection ${col.name || ""}`.trim(),
        title: "Deactivate collection",
        className: "att-remove",
        attrs: { "data-action": "deactivate-rag-collection", "data-col-id": String(col.id) },
        iconText: "&times;",
      })}
    </div>
  `).join("");

  let dockHtml = "";
  if (atts.length > 0) {
    const ctxWin = getActiveContextWindowTokens();
    const visionReady = hasVisionModelInstalled();
    let effectiveContextTokens = 0;
    atts.forEach((att) => {
      const tok = Number(att.token_estimate) || 0;
      if (att.type !== "image" && ((att.fit_mode || "inline") === "auto_chunk" || att.auto_rag)) {
        // Auto-chunk / Auto-RAG injects top-k excerpts (~1.6k tokens) instead of the entire file
        effectiveContextTokens += Math.min(tok, Math.max(1200, Math.round(ctxWin * 0.12)));
      } else {
        effectiveContextTokens += tok;
      }
    });
    const pct = Math.min(100, Math.round((effectiveContextTokens / Math.max(1, ctxWin)) * 100));
    const overCtx = effectiveContextTokens > ctxWin;
    const hasImages = atts.some((a) => a.type === "image");

    const rowsHtml = atts.map((att, idx) => {
      const isImg = att.type === "image";
      const isRag = !isImg && !!(att.auto_rag && att.chunk_count > 0);
      const tok = Number(att.token_estimate) || 0;
      const tokStr = tok >= 1000 ? `${(tok / 1000).toFixed(1)}k tok` : `${tok} tok`;
      const isPasted = att.source === "pasted";
      const fitMode = att.fit_mode || att.recommended_fit_mode || "inline";
      const isAutoChunk = fitMode === "auto_chunk";
      const showModeToggle = !isImg && (att.exceeds_window || tok > Math.round(ctxWin * 0.4) || isAutoChunk);

      let subMetaHtml = "";
      if (isImg) {
        subMetaHtml = `${escapeHtml(att.size_str || formatBytes(att.size))} &middot; Full-res cached &middot; ${tokStr}`;
      } else {
        const parts = [];
        if (att.page_count > 0) parts.push(`${att.page_count} page${att.page_count === 1 ? "" : "s"}`);
        else if (att.sheet_count > 0) parts.push(`${att.sheet_count} sheet${att.sheet_count === 1 ? "" : "s"}`);
        else parts.push(escapeHtml(att.size_str || formatBytes(att.size)));
        if (isRag) {
          parts.push(`Auto-RAG &middot; ${att.chunk_count} chunks`);
        }
        parts.push(tokStr);
        if (att.exceeds_window || tok > ctxWin) {
          parts.push(`<span class="aid-exceeds">Exceeds window</span>`);
        }
        subMetaHtml = parts.join(" &middot; ");
      }

      const thumbHtml = isImg
        ? `<div class="aid-thumb-box"><img alt="${escapeHtml(att.name)}" data-att-thumb-id="${escapeHtml(att.attachment_id || "")}" src="" /></div>`
        : `<div class="aid-thumb-box"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg></div>`;

      const modeToggleHtml = showModeToggle ? `
        <div class="aid-mode-toggle" role="group" aria-label="Context fit mode for ${escapeHtml(att.name)}">
          <button type="button" class="aid-mode-btn ${isAutoChunk ? "active" : ""}" data-action="set-chat-attachment-fit-mode" data-att-idx="${idx}" data-fit-mode="auto_chunk">Auto-Chunk</button>
          <button type="button" class="aid-mode-btn ${!isAutoChunk ? "active" : ""}" data-action="set-chat-attachment-fit-mode" data-att-idx="${idx}" data-fit-mode="inline">Inline</button>
        </div>
      ` : "";

      return `
        <div class="aid-row" data-attachment-id="${escapeHtml(att.attachment_id || "")}">
          <div class="aid-row-main">
            ${thumbHtml}
            <div class="aid-meta">
              <div class="aid-name-row">
                <span class="aid-filename" title="${escapeHtml(att.name)}">${escapeHtml(att.name)}</span>
                ${isPasted ? `<span class="aid-source-badge">Pasted</span>` : ""}
              </div>
              <div class="aid-submeta">${subMetaHtml}</div>
            </div>
          </div>
          <div class="aid-row-actions">
            ${modeToggleHtml}
            ${renderAccessibleIconButtonHtml({
              label: `Remove ${att.name || "attachment"}`.trim(),
              title: "Remove attachment",
              className: "aid-remove-btn",
              attrs: { "data-action": "remove-chat-attachment", "data-att-idx": String(idx) },
              iconHtml: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12"></path></svg>`,
            })}
          </div>
        </div>
      `;
    }).join("");

    const visionLabel = visionReady
      ? `<span class="aid-vision-pill"><span class="aid-status-dot"></span><span>Vision Ready</span></span>`
      : (hasImages
        ? `<span class="aid-vision-pill"><span class="aid-status-dot warn"></span><span>No Vision Model</span></span>`
        : `<span class="aid-vision-pill"><span class="aid-status-dot warn"></span><span>Text Only</span></span>`);

    dockHtml = `
      <section class="attachment-inspector-dock ${attachmentInspectorCollapsed ? "collapsed" : ""}" id="attachment-inspector-dock">
        <div class="aid-header">
          <div class="aid-header-left">
            <span class="aid-title">Attachments (${atts.length}) &middot; Saved to Local Vault</span>
            ${visionLabel}
          </div>
          <div class="aid-header-right">
            <div class="aid-ctx-meter" title="Estimated prompt attachment tokens vs active model context window">
              <span>Context ${formatTokensCompact(effectiveContextTokens)} / ${formatTokensCompact(ctxWin)}</span>
              <div class="aid-ctx-bar"><div class="aid-ctx-fill ${overCtx ? "over" : ""}" style="width: ${pct}%;"></div></div>
            </div>
            ${renderAccessibleIconButtonHtml({
              label: "Toggle Attachment Inspector",
              title: "Collapse or expand attachment inspector",
              className: "aid-collapse-btn",
              attrs: { "data-action": "toggle-attachment-inspector-dock" },
              iconHtml: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M18 15l-6-6-6 6"></path></svg>`,
            })}
          </div>
        </div>
        <div class="aid-rows" id="aid-rows">${rowsHtml}</div>
      </section>
    `;
  }

  chatAttachmentsTray.innerHTML = dockHtml + colHtml;

  if (atts.length > 0) {
    hydrateAttachmentThumbnailsInContainer(chatAttachmentsTray, atts);
  }
}

function toggleAttachmentInspectorDock() {
  attachmentInspectorCollapsed = !attachmentInspectorCollapsed;
  renderChatAttachmentsTray();
}

function setChatAttachmentFitMode(idx, mode) {
  if (idx >= 0 && idx < currentChatAttachments.length && (mode === "auto_chunk" || mode === "inline")) {
    currentChatAttachments[idx].fit_mode = mode;
    savePinnedChatAttachments();
    renderChatAttachmentsTray();
  }
}

function deactivateRagCollection(colId) {
  if (!colId) return;
  activeRagCollectionIds = activeRagCollectionIds.filter(id => id !== colId);
  saveActiveRagCollections();
  renderRagCollectionsList();
  renderChatAttachmentsTray();
}

function removeChatAttachment(idx) {
  if (idx >= 0 && idx < currentChatAttachments.length) {
    const removed = currentChatAttachments.splice(idx, 1)[0];
    savePinnedChatAttachments();
    renderChatAttachmentsTray();
    if (removed && removed.attachment_id) {
      fetch(`${API_BASE}/api/chat/attachments/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: removed.session_id || activeSessionId || "default_session",
          attachment_id: removed.attachment_id,
        }),
      }).catch(() => {});
    }
  }
}

async function parseAndAddAttachment(file, source = "picker") {
  if (!file) return;
  const rawName = file.name || (file.type && file.type.startsWith("image/") ? `pasted-image-${Date.now()}.${(file.type.split("/")[1] || "png").replace("jpeg", "jpg")}` : `attachment-${Date.now()}.txt`);
  const ext = rawName.split(".").pop().toLowerCase();
  const isImageFile = ["png", "jpg", "jpeg", "webp", "gif", "bmp"].includes(ext) || (file.type && file.type.startsWith("image/"));
  if (isImageFile && !hasVisionModelInstalled()) {
    showToast(
      "Image attachment disabled: Install a local vision model (e.g. gemma3:12b, qwen2.5vl, llama3.2-vision, llava) or configure a cloud vision API key to attach images.",
      "warning",
      "Vision Model Required"
    );
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showToast(`File ${rawName} is too large (> 50MB)`, "warning");
    return;
  }
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const resultStr = reader.result;
        const commaIdx = resultStr.indexOf(",");
        const base64Data = commaIdx >= 0 ? resultStr.substring(commaIdx + 1) : resultStr;
        const res = await fetch(`${API_BASE}/api/chat/parse_file`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: rawName,
            size: file.size,
            mime_type: file.type || "",
            session_id: activeSessionId || "default_session",
            model: activeModel || "",
            source: source,
            base64: base64Data
          })
        });
        const data = await res.json();
        if (data.success) {
          if (data.context_window) {
            serverContextWindow = Number(data.context_window) || serverContextWindow;
          }
          const isAutoRag = !!(data.auto_rag && data.rag_doc_id);
          const attObj = stripAttachmentForStorage({
            attachment_id: data.attachment_id || "",
            session_id: data.session_id || activeSessionId || "default_session",
            name: data.filename || rawName,
            type: data.type || "file",
            mime_type: data.mime_type || file.type || "",
            size: data.size || file.size,
            size_str: formatBytes(data.size || file.size),
            char_count: data.char_count || 0,
            token_estimate: data.token_estimate || 0,
            page_count: data.page_count || 0,
            sheet_count: data.sheet_count || 0,
            chunk_count: data.chunk_count || 0,
            rag_doc_id: data.rag_doc_id || "",
            auto_rag: isAutoRag,
            retrieval_mode: data.retrieval_mode || "",
            fit_mode: data.fit_mode || data.recommended_fit_mode || "inline",
            recommended_fit_mode: data.recommended_fit_mode || data.fit_mode || "inline",
            exceeds_window: Boolean(data.exceeds_window),
            context_window: data.context_window || getActiveContextWindowTokens(),
            thumbnail_url: data.thumbnail_url || "",
            preview_url: data.preview_url || "",
            preview: data.preview || "",
            source: data.source || source,
            vault_saved: Boolean(data.vault_saved || data.attachment_id),
          });
          currentChatAttachments.push(attObj);
          savePinnedChatAttachments();
          attachmentInspectorCollapsed = false;
          renderChatAttachmentsTray();
          const modeNote = isAutoRag
            ? ` · Auto-RAG (${data.chunk_count} chunks)`
            : (attObj.fit_mode === "auto_chunk" ? " · Auto-Chunk" : "");
          showToast(`Saved to vault: ${attObj.name} (${attObj.size_str}${modeNote})`, "success");
        } else {
          showToast(`Failed to attach ${rawName}: ${data.error || "Unknown error"}`, "error");
        }
      } catch (err) {
        showToast(`Error attaching ${rawName}: ${err.message}`, "error");
      }
      resolve();
    };
    reader.onerror = () => {
      showToast(`Could not read ${rawName}`, "error");
      resolve();
    };
    reader.readAsDataURL(file);
  });
}

// ==========================================================================
// Local SQLite RAG: Documents & Collections Drawer Controller
// ==========================================================================
function setDocumentsDrawerOpen(isOpen, options = {}) {
  const drawer = document.getElementById("documents-drawer");
  const btn = document.getElementById("btn-toggle-documents-drawer");
  if (!drawer) return;
  const open = !!isOpen;
  if (open) {
    if (typeof toggleBranchesDrawer === "function") {
      toggleBranchesDrawer(false);
    }
    drawer.classList.remove("collapsed");
    drawer.removeAttribute("inert");
    drawer.setAttribute("aria-hidden", "false");
    if (btn) btn.setAttribute("aria-expanded", "true");
    fetchRagCollections();
  } else {
    const hadFocusInside = drawer.contains(document.activeElement);
    drawer.classList.add("collapsed");
    drawer.setAttribute("inert", "");
    drawer.setAttribute("aria-hidden", "true");
    if (btn) btn.setAttribute("aria-expanded", "false");
    if ((options.restoreFocus || hadFocusInside) && btn) {
      btn.focus();
    }
  }
}

async function fetchRagCollections() {
  try {
    const res = await fetch(`${API_BASE}/api/rag/collections`);
    if (!res.ok) return;
    const data = await res.json();
    if (!data.success) return;
    ragCollections = Array.isArray(data.collections) ? data.collections : [];
    if (data.embedding_status && typeof data.embedding_status === "object") {
      ragEmbeddingStatus = data.embedding_status;
    }
    const validIds = new Set(ragCollections.map(c => c.id));
    const pruned = activeRagCollectionIds.filter(id => validIds.has(id));
    if (pruned.length !== activeRagCollectionIds.length) {
      activeRagCollectionIds = pruned;
      saveActiveRagCollections();
    }
    renderRagEmbeddingNotice();
    renderRagCollectionsList();
    renderChatAttachmentsTray();
  } catch (_) {}
}

function renderRagEmbeddingNotice() {
  const noticeEl = document.getElementById("rag-embedding-notice");
  const textEl = document.getElementById("rag-embedding-notice-text");
  const footerEl = document.getElementById("rag-footer-status");
  if (!noticeEl) return;
  if (ragEmbeddingStatus && ragEmbeddingStatus.available && ragEmbeddingStatus.model) {
    noticeEl.classList.add("hidden");
    if (footerEl) {
      footerEl.textContent = `Local SQLite RAG · ${ragEmbeddingStatus.model}`;
    }
  } else {
    noticeEl.classList.remove("hidden");
    if (textEl) {
      const rec = (ragEmbeddingStatus && ragEmbeddingStatus.recommended_model) || "nomic-embed-text";
      textEl.textContent = `No local embedding model installed — using offline SQLite FTS5 BM25 search. Install ${rec} for semantic vector search.`;
    }
    if (footerEl) {
      footerEl.textContent = "Local SQLite RAG · Offline (FTS5)";
    }
  }
}

function renderRagCollectionsList() {
  const listEl = document.getElementById("rag-collections-list");
  const targetHint = document.getElementById("rag-dropzone-target");
  if (!listEl) return;

  if (targetHint) {
    const activeFirst = ragCollections.find(c => activeRagCollectionIds.includes(c.id));
    targetHint.textContent = activeFirst
      ? `Uploads into active collection: ${activeFirst.name}`
      : "Indexes into pinned chat (or select a collection)";
  }

  if (!Array.isArray(ragCollections) || ragCollections.length === 0) {
    listEl.innerHTML = `<div class="rag-collections-empty">No saved collections yet. Create a collection or drop files below to index locally.</div>`;
    return;
  }

  listEl.innerHTML = ragCollections.map((col) => {
    const isActive = activeRagCollectionIds.includes(col.id);
    const docs = Array.isArray(col.documents) ? col.documents : [];
    const fileLabel = `${col.file_count || 0} ${(col.file_count || 0) === 1 ? "file" : "files"} · Indexed`;
    const docsHtml = docs.length > 0
      ? `<div class="rag-collection-files">
          ${docs.map((d) => `
            <div class="rag-file-item" title="${escapeHtml(d.filename)} (${d.chunk_count || 0} chunks)">
              <span class="rag-file-name">${escapeHtml(d.filename)}</span>
              <button type="button" class="rag-file-delete" data-action="delete-rag-doc" data-doc-id="${escapeHtml(d.id)}" title="Delete ${escapeHtml(d.filename)}" aria-label="Delete ${escapeHtml(d.filename)}">&times;</button>
            </div>
          `).join("")}
        </div>`
      : "";
    return `
      <div class="rag-collection-card ${isActive ? "is-active" : ""}" data-col-id="${escapeHtml(col.id)}">
        <label class="rag-collection-row">
          <input type="checkbox" class="rag-collection-checkbox" data-action="toggle-rag-collection" data-col-id="${escapeHtml(col.id)}" ${isActive ? "checked" : ""} aria-label="Activate collection ${escapeHtml(col.name)}" />
          <div class="rag-collection-info">
            <div class="rag-collection-head">
              <span class="rag-collection-name">${escapeHtml(col.name)}</span>
              ${isActive ? `<span class="rag-status-dot" title="Active in chat"></span>` : ""}
            </div>
            <span class="rag-collection-meta">${escapeHtml(fileLabel)}</span>
          </div>
        </label>
        ${docsHtml}
        <div class="rag-collection-actions">
          <button type="button" class="rag-col-action-btn" data-action="upload-to-rag-collection" data-col-id="${escapeHtml(col.id)}">+ Add File</button>
          <button type="button" class="rag-col-action-btn danger" data-action="delete-rag-collection" data-col-id="${escapeHtml(col.id)}" data-col-name="${escapeHtml(col.name)}">Delete</button>
        </div>
      </div>
    `;
  }).join("");
}

async function uploadFileToRagCollection(file, collectionId) {
  if (!file) return;
  if (!collectionId) {
    await parseAndAddAttachment(file);
    return;
  }
  const ext = (file.name || "").split(".").pop().toLowerCase();
  if (["png", "jpg", "jpeg", "webp", "gif", "bmp"].includes(ext)) {
    showToast("Images use multimodal chat attachments and are not indexed in document collections.", "warning");
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showToast(`File ${file.name} is too large (> 50MB)`, "warning");
    return;
  }
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const resultStr = reader.result;
        const commaIdx = resultStr.indexOf(",");
        const base64Data = commaIdx >= 0 ? resultStr.substring(commaIdx + 1) : resultStr;
        const res = await fetch(`${API_BASE}/api/rag/collections/upload`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            collection_id: collectionId,
            name: file.name,
            base64: base64Data,
          }),
        });
        const data = await res.json();
        if (data.success) {
          const chunks = data.document ? data.document.chunk_count : 0;
          showToast(`Indexed ${file.name} (${chunks} chunks)`, "success");
          await fetchRagCollections();
        } else {
          showToast(`Failed to index ${file.name}: ${data.error || "Unknown error"}`, "error");
        }
      } catch (err) {
        showToast(`Error indexing ${file.name}: ${err.message}`, "error");
      }
      resolve();
    };
    reader.onerror = () => {
      showToast(`Could not read ${file.name}`, "error");
      resolve();
    };
    reader.readAsDataURL(file);
  });
}

function initDocumentsDrawer() {
  loadPersistedRagState();
  renderChatAttachmentsTray();

  const btnToggle = document.getElementById("btn-toggle-documents-drawer");
  const btnClose = document.getElementById("btn-close-documents-drawer");
  const btnNew = document.getElementById("btn-new-rag-collection");
  const formNew = document.getElementById("rag-new-collection-form");
  const inputNew = document.getElementById("rag-new-collection-name");
  const btnCancelNew = document.getElementById("btn-cancel-rag-collection");
  const btnInstallEmbed = document.getElementById("btn-rag-install-embed");
  const listEl = document.getElementById("rag-collections-list");
  const dropzone = document.getElementById("rag-dropzone");
  const fileInput = document.getElementById("rag-file-input");

  if (btnToggle) {
    btnToggle.addEventListener("click", () => {
      const drawer = document.getElementById("documents-drawer");
      const currentlyCollapsed = !drawer || drawer.classList.contains("collapsed");
      setDocumentsDrawerOpen(currentlyCollapsed);
    });
  }
  if (btnClose) {
    btnClose.addEventListener("click", () => setDocumentsDrawerOpen(false, { restoreFocus: true }));
  }
  if (!document.documentElement.dataset.documentsDrawerEscBound) {
    document.documentElement.dataset.documentsDrawerEscBound = "1";
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      const drawer = document.getElementById("documents-drawer");
      if (!drawer || drawer.classList.contains("collapsed")) return;
      setDocumentsDrawerOpen(false, { restoreFocus: true });
    });
  }

  if (btnNew && formNew && inputNew) {
    btnNew.addEventListener("click", () => {
      formNew.classList.remove("hidden");
      inputNew.value = "";
      inputNew.focus();
    });
  }
  if (btnCancelNew && formNew) {
    btnCancelNew.addEventListener("click", () => {
      formNew.classList.add("hidden");
    });
  }
  if (formNew && inputNew) {
    formNew.addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = (inputNew.value || "").trim();
      if (!name) return;
      try {
        const res = await fetch(`${API_BASE}/api/rag/collections`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        const data = await res.json();
        if (data.success && data.collection) {
          formNew.classList.add("hidden");
          inputNew.value = "";
          if (!activeRagCollectionIds.includes(data.collection.id)) {
            activeRagCollectionIds.push(data.collection.id);
            saveActiveRagCollections();
          }
          showToast(`Created collection: ${data.collection.name}`, "success");
          await fetchRagCollections();
        } else {
          showToast(data.error || "Could not create collection", "warning");
        }
      } catch (err) {
        showToast(`Error creating collection: ${err.message}`, "error");
      }
    });
  }

  if (btnInstallEmbed) {
    btnInstallEmbed.addEventListener("click", () => {
      if (typeof switchTab === "function") {
        switchTab("models");
      }
    });
  }

  if (listEl) {
    listEl.addEventListener("change", (e) => {
      const cb = e.target.closest("[data-action='toggle-rag-collection']");
      if (!cb) return;
      const cid = cb.dataset.colId || "";
      if (!cid) return;
      if (cb.checked) {
        if (!activeRagCollectionIds.includes(cid)) {
          activeRagCollectionIds.push(cid);
        }
      } else {
        activeRagCollectionIds = activeRagCollectionIds.filter(id => id !== cid);
      }
      saveActiveRagCollections();
      renderRagCollectionsList();
      renderChatAttachmentsTray();
    });

    listEl.addEventListener("click", async (e) => {
      const uploadBtn = e.target.closest("[data-action='upload-to-rag-collection']");
      if (uploadBtn && fileInput) {
        ragTargetUploadCollectionId = uploadBtn.dataset.colId || "";
        fileInput.value = "";
        fileInput.click();
        return;
      }

      const delColBtn = e.target.closest("[data-action='delete-rag-collection']");
      if (delColBtn) {
        const cid = delColBtn.dataset.colId || "";
        const cname = delColBtn.dataset.colName || "this collection";
        const confirmed = typeof showPaiConfirm === "function"
          ? await showPaiConfirm({
              title: "Delete Collection",
              message: `Delete "${cname}" and all its indexed local chunks?`,
              confirmText: "Delete",
              danger: true,
              safety: "Original files on your disk are not deleted; only the local SQLite index entries are removed.",
            })
          : true;
        if (!confirmed) return;
        try {
          const res = await fetch(`${API_BASE}/api/rag/collections/delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ collection_id: cid }),
          });
          const data = await res.json();
          if (data.success) {
            activeRagCollectionIds = activeRagCollectionIds.filter(id => id !== cid);
            saveActiveRagCollections();
            showToast(`Deleted collection: ${cname}`, "info");
            await fetchRagCollections();
          } else {
            showToast(data.error || "Failed to delete collection", "error");
          }
        } catch (err) {
          showToast(`Error deleting collection: ${err.message}`, "error");
        }
        return;
      }

      const delDocBtn = e.target.closest("[data-action='delete-rag-doc']");
      if (delDocBtn) {
        const docId = delDocBtn.dataset.docId || "";
        if (!docId) return;
        try {
          const res = await fetch(`${API_BASE}/api/rag/documents/delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ doc_id: docId }),
          });
          const data = await res.json();
          if (data.success) {
            showToast("Removed document from collection", "info");
            await fetchRagCollections();
          } else {
            showToast(data.error || "Failed to delete document", "error");
          }
        } catch (err) {
          showToast(`Error deleting document: ${err.message}`, "error");
        }
      }
    });
  }

  if (dropzone && fileInput) {
    const triggerDropzonePicker = () => {
      const firstActive = activeRagCollectionIds[0] || "";
      ragTargetUploadCollectionId = firstActive;
      fileInput.value = "";
      fileInput.click();
    };
    dropzone.addEventListener("click", (e) => {
      if (e.target === fileInput) return;
      triggerDropzonePicker();
    });
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        triggerDropzonePicker();
      }
    });
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("is-dragover");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("is-dragover");
    });
    dropzone.addEventListener("drop", async (e) => {
      e.preventDefault();
      dropzone.classList.remove("is-dragover");
      const files = Array.from(e.dataTransfer?.files || []);
      const targetCol = activeRagCollectionIds[0] || "";
      for (const f of files) {
        await uploadFileToRagCollection(f, targetCol);
      }
    });
    fileInput.addEventListener("change", async () => {
      const files = Array.from(fileInput.files || []);
      const targetCol = ragTargetUploadCollectionId || activeRagCollectionIds[0] || "";
      ragTargetUploadCollectionId = "";
      for (const f of files) {
        await uploadFileToRagCollection(f, targetCol);
      }
    });
  }

  // Hydrate saved collections asynchronously on startup so active chips render immediately
  fetchRagCollections();
}

// ==========================================================================
// Chat History & Saved Conversation Sessions Engine
// ==========================================================================

function initChatHistory() {
  try {
    const raw = localStorage.getItem("pai_chat_sessions");
    if (raw) {
      chatSessions = JSON.parse(raw);
    }
  } catch (e) {
    console.warn("Could not read stored chat sessions:", e);
    chatSessions = [];
  }

  const savedActiveId = localStorage.getItem("pai_active_chat_session_id");
  if (!chatSessions || chatSessions.length === 0) {
    createNewChatSession(false);
  } else {
    const found = chatSessions.find(s => s.id === savedActiveId);
    if (found) {
      activeSessionId = found.id;
      loadSessionMessages(found);
    } else {
      activeSessionId = chatSessions[0].id;
      loadSessionMessages(chatSessions[0]);
    }
  }

  function setChatHistoryCollapsed(collapsed, options = {}) {
    if (!chatHistorySidebar) return;
    const { persist = false, restoreFocus = true } = options;
    const shouldCollapse = Boolean(collapsed);
    const focusWasInsideSidebar =
      shouldCollapse && chatHistorySidebar.contains(document.activeElement);

    chatHistorySidebar.classList.toggle("collapsed", shouldCollapse);
    chatHistorySidebar.inert = shouldCollapse;
    chatHistorySidebar.setAttribute("aria-hidden", shouldCollapse ? "true" : "false");

    if (btnToggleChatHistory) {
      btnToggleChatHistory.setAttribute("aria-expanded", shouldCollapse ? "false" : "true");
    }

    if (persist) {
      localStorage.setItem("pai_history_collapsed", String(shouldCollapse));
    }

    if (
      focusWasInsideSidebar &&
      restoreFocus &&
      btnToggleChatHistory &&
      typeof btnToggleChatHistory.focus === "function"
    ) {
      btnToggleChatHistory.focus();
    }
  }

  const shouldAutoCollapseNarrow = window.innerWidth <= 900;
  const initialCollapsed =
    localStorage.getItem("pai_history_collapsed") === "true" || shouldAutoCollapseNarrow;
  setChatHistoryCollapsed(initialCollapsed, { restoreFocus: false });

  renderChatHistorySidebar();
  reconcileBackendChatJobs();

  const btnCloseHistoryDrawer = document.getElementById("btn-close-history-drawer");
  btnCloseHistoryDrawer?.addEventListener("click", () => {
    setChatHistoryCollapsed(true, { persist: window.innerWidth > 900 });
  });

  // Auto-collapse overlay drawer when snapping into compact viewport or clicking outside / Escape
  let lastNarrowMode = window.innerWidth <= 900;
  window.addEventListener("resize", () => {
    const isNarrow = window.innerWidth <= 900;
    if (isNarrow && !lastNarrowMode && chatHistorySidebar) {
      setChatHistoryCollapsed(true);
    }
    lastNarrowMode = isNarrow;
  });

  document.addEventListener("click", (e) => {
    if (window.innerWidth <= 900 && chatHistorySidebar && !chatHistorySidebar.classList.contains("collapsed")) {
      if (!chatHistorySidebar.contains(e.target) && !btnToggleChatHistory?.contains(e.target)) {
        setChatHistoryCollapsed(true);
      }
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (window.innerWidth > 900 || !chatHistorySidebar || chatHistorySidebar.classList.contains("collapsed")) return;
    const hasOpenModal = Boolean(
      document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)')
    );
    if (hasOpenModal) return;
    e.preventDefault();
    setChatHistoryCollapsed(true);
    if (btnToggleChatHistory && document.activeElement !== btnToggleChatHistory && typeof btnToggleChatHistory.focus === "function") {
      btnToggleChatHistory.focus();
    }
  });

  btnNewChat?.addEventListener("click", () => {
    createNewChatSession();
    if (window.innerWidth <= 900) {
      setChatHistoryCollapsed(true);
    }
  });

  btnClearAllHistory?.addEventListener("click", async () => {
    const ok = await showPaiConfirm({
      title: "Clear Conversation History",
      badge: "Destructive",
      badgeTone: "danger",
      message: "Are you sure you want to clear all saved conversation history?",
      confirmText: "Clear History",
      cancelText: "Keep",
      danger: true,
    });
    if (ok) {
      clearAllChatSessions();
    }
  });

  btnToggleChatHistory?.addEventListener("click", () => {
    if (chatHistorySidebar) {
      setChatHistoryCollapsed(!chatHistorySidebar.classList.contains("collapsed"), { persist: true });
    }
  });

  initBranchesDrawer();
  initDocumentsDrawer();
}

// ==========================================================================
// ConversationDAG: Branch Drawer, Version Switcher & Non-Destructive Actions
// ==========================================================================

let activeDagState = {
  sessionId: null,
  activeTopicId: null,
  branches: [],
  activePath: [],
};

function resetActiveDagState(sessionId = null) {
  activeDagState = {
    sessionId,
    activeTopicId: null,
    branches: [],
    activePath: [],
  };
  renderBranchesDrawer();
}

function toggleBranchesDrawer(forceOpen) {
  const drawer = document.getElementById("branches-drawer");
  const btn = document.getElementById("btn-toggle-branches-drawer");
  if (!drawer) return;
  const shouldOpen = typeof forceOpen === "boolean"
    ? forceOpen
    : drawer.classList.contains("collapsed");
  const focusWasInsideDrawer = !shouldOpen && drawer.contains(document.activeElement);

  drawer.classList.toggle("collapsed", !shouldOpen);
  drawer.inert = !shouldOpen;
  drawer.setAttribute("aria-hidden", shouldOpen ? "false" : "true");

  if (btn) {
    btn.classList.toggle("active", shouldOpen);
    btn.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
  }

  if (shouldOpen) {
    if (typeof setDocumentsDrawerOpen === "function") {
      setDocumentsDrawerOpen(false);
    }
    // Ensure visibility: hidden removal is applied before focusing a descendant.
    void drawer.offsetWidth;
    const focusTarget =
      drawer.querySelector(".branch-card.active") ||
      drawer.querySelector(".branch-card") ||
      document.getElementById("btn-close-branches-drawer");
    if (focusTarget && typeof focusTarget.focus === "function") {
      focusTarget.focus();
    }
  } else if (focusWasInsideDrawer && btn && typeof btn.focus === "function") {
    btn.focus();
  }
}

function initBranchesDrawer() {
  const btnToggle = document.getElementById("btn-toggle-branches-drawer");
  const btnClose = document.getElementById("btn-close-branches-drawer");
  if (btnToggle && !btnToggle.dataset.bound) {
    btnToggle.dataset.bound = "1";
    btnToggle.addEventListener("click", () => {
      toggleBranchesDrawer();
      if (activeSessionId && !document.getElementById("branches-drawer")?.classList.contains("collapsed")) {
        fetchAndHydrateSessionDag(activeSessionId, { updateBranchesOnly: true });
      }
    });
  }
  if (btnClose && !btnClose.dataset.bound) {
    btnClose.dataset.bound = "1";
    btnClose.addEventListener("click", () => toggleBranchesDrawer(false));
  }
  if (!document.documentElement.dataset.branchesDrawerEscBound) {
    document.documentElement.dataset.branchesDrawerEscBound = "1";
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const drawer = document.getElementById("branches-drawer");
      if (!drawer || drawer.classList.contains("collapsed")) return;
      const hasOpenModal = Boolean(
        document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)')
      );
      if (hasOpenModal) return;
      e.preventDefault();
      toggleBranchesDrawer(false);
      const toggleBtn = document.getElementById("btn-toggle-branches-drawer");
      if (toggleBtn && document.activeElement !== toggleBtn && typeof toggleBtn.focus === "function") {
        toggleBtn.focus();
      }
    });
  }
  renderBranchesDrawer();
}

function renderBranchesDrawer() {
  const badge = document.getElementById("branches-count-badge");
  const subtitle = document.getElementById("branches-drawer-subtitle");
  const listEl = document.getElementById("branches-drawer-list");
  const drawer = document.getElementById("branches-drawer");
  const branches = Array.isArray(activeDagState.branches) ? activeDagState.branches : [];
  const count = branches.length;

  if (badge) badge.textContent = String(count);
  if (subtitle) {
    subtitle.textContent = `ConversationDAG · ${count} ${count === 1 ? "branch" : "branches"}`;
  }
  if (!listEl) return;

  const drawerIsOpen = drawer && !drawer.classList.contains("collapsed") && !drawer.inert;
  const activeEl = document.activeElement;
  const focusWasOnCard = drawerIsOpen && activeEl && activeEl !== listEl && listEl.contains(activeEl);
  const focusedTopicId = focusWasOnCard ? activeEl.getAttribute("data-topic-id") : null;

  if (count === 0) {
    listEl.innerHTML = `<div class="branches-drawer-empty">No conversation branches yet. Send a message or fork any turn to create a branch.</div>`;
    if (focusWasOnCard) {
      document.getElementById("btn-close-branches-drawer")?.focus();
    }
    return;
  }

  listEl.innerHTML = "";
  branches.forEach((b) => {
    const isActive = b.topic_id === activeDagState.activeTopicId || b.status === "active";
    const turnCount = Number(b.turn_count || 0);
    const card = document.createElement("button");
    card.type = "button";
    card.className = `branch-card${isActive ? " active" : ""}`;
    card.setAttribute("data-topic-id", b.topic_id || "");
    card.setAttribute("aria-current", isActive ? "true" : "false");

    const head = document.createElement("div");
    head.className = "branch-card-head";

    const labelSpan = document.createElement("span");
    labelSpan.className = "branch-card-label";
    labelSpan.textContent = b.label || "Untitled Branch";
    head.appendChild(labelSpan);

    if (isActive) {
      const dot = document.createElement("span");
      dot.className = "branch-status-dot";
      dot.title = "Active branch";
      head.appendChild(dot);
    }

    const meta = document.createElement("div");
    meta.className = "branch-card-meta";
    meta.textContent = `${isActive ? "Active" : "Dormant"} · ${turnCount} ${turnCount === 1 ? "turn" : "turns"}`;

    const summary = document.createElement("p");
    summary.className = "branch-card-summary";
    summary.textContent = b.summary || "No summary recorded yet.";

    card.appendChild(head);
    card.appendChild(meta);
    card.appendChild(summary);

    card.addEventListener("click", () => {
      if (!b.topic_id) return;
      switchDagBranch({ topic_id: b.topic_id });
    });

    listEl.appendChild(card);
  });

  if (focusWasOnCard) {
    const restored =
      (focusedTopicId
        ? Array.from(listEl.querySelectorAll(".branch-card")).find(
            (el) => el.getAttribute("data-topic-id") === focusedTopicId
          )
        : null) ||
      listEl.querySelector(".branch-card.active") ||
      listEl.querySelector(".branch-card") ||
      document.getElementById("btn-close-branches-drawer");
    if (restored && typeof restored.focus === "function") {
      restored.focus();
    }
  }
}

function renderVersionSwitcherHtml(turnMeta) {
  if (!turnMeta || Number(turnMeta.sibling_count || 1) <= 1) return "";
  const idx = Number(turnMeta.sibling_index || 0);
  const count = Number(turnMeta.sibling_count || 1);
  return `
    <span class="msg-version-switcher" data-turn-id="${escapeHtml(turnMeta.turn_id || "")}" title="Switch between sibling versions">
      <button type="button" class="btn-version-nav btn-version-prev" ${idx <= 0 ? "disabled" : ""} title="Previous version" aria-label="Previous version">&lt;</button>
      <span class="msg-version-label">${idx + 1} / ${count}</span>
      <button type="button" class="btn-version-nav btn-version-next" ${idx >= count - 1 ? "disabled" : ""} title="Next version" aria-label="Next version">&gt;</button>
    </span>
  `;
}

function bindVersionSwitcher(rootEl, turnMeta) {
  if (!rootEl || !turnMeta || Number(turnMeta.sibling_count || 1) <= 1) return;
  const switcher = rootEl.querySelector(".msg-version-switcher");
  if (!switcher) return;
  const idx = Number(turnMeta.sibling_index || 0);
  const siblingIds = Array.isArray(turnMeta.sibling_ids) ? turnMeta.sibling_ids : [];
  const btnPrev = switcher.querySelector(".btn-version-prev");
  const btnNext = switcher.querySelector(".btn-version-next");
  if (btnPrev && idx > 0 && siblingIds[idx - 1]) {
    btnPrev.addEventListener("click", (e) => {
      e.stopPropagation();
      switchDagBranch({ turn_id: siblingIds[idx - 1] });
    });
  }
  if (btnNext && idx < siblingIds.length - 1 && siblingIds[idx + 1]) {
    btnNext.addEventListener("click", (e) => {
      e.stopPropagation();
      switchDagBranch({ turn_id: siblingIds[idx + 1] });
    });
  }
}

function buildTurnSiblingSig(turnMeta) {
  if (!turnMeta) return "";
  const idx = Number(turnMeta.sibling_index || 0);
  const count = Number(turnMeta.sibling_count || 1);
  const ids = Array.isArray(turnMeta.sibling_ids)
    ? turnMeta.sibling_ids
    : (turnMeta.turn_id ? [turnMeta.turn_id] : []);
  return `${idx}:${count}:${ids.join(",")}`;
}

function applyTurnMetaAttributes(msgEl, turnMeta) {
  if (!msgEl || !turnMeta) return;
  if (turnMeta.turn_id) {
    msgEl.setAttribute("data-turn-id", turnMeta.turn_id);
  }
  msgEl.setAttribute("data-parent-turn-id", turnMeta.parent_turn_id || "");
  msgEl.setAttribute("data-edited", turnMeta.edited ? "true" : "false");
  msgEl.setAttribute("data-sibling-sig", buildTurnSiblingSig(turnMeta));
}

function patchMessageNodeTurnMeta(msgEl, turnMeta) {
  if (!msgEl || !turnMeta) return;
  const prevSig = msgEl.getAttribute("data-sibling-sig") || "";
  const nextSig = buildTurnSiblingSig(turnMeta);
  applyTurnMetaAttributes(msgEl, turnMeta);

  const existingSwitcher = msgEl.querySelector(".msg-version-switcher");
  const needsSwitcher = Number(turnMeta.sibling_count || 1) > 1;
  if (prevSig === nextSig && Boolean(existingSwitcher) === needsSwitcher) {
    return;
  }

  if (existingSwitcher) {
    existingSwitcher.remove();
  }
  if (!needsSwitcher) return;

  const switcherHtml = renderVersionSwitcherHtml(turnMeta).trim();
  if (!switcherHtml) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = switcherHtml;
  const newSwitcher = tmp.firstElementChild;
  if (!newSwitcher) return;

  if (msgEl.classList.contains("user")) {
    const header = msgEl.querySelector(".msg-header");
    const actions = header?.querySelector(".msg-actions");
    if (header) {
      if (actions) {
        header.insertBefore(newSwitcher, actions);
      } else {
        header.appendChild(newSwitcher);
      }
      bindVersionSwitcher(msgEl, turnMeta);
    }
  } else {
    const footer = msgEl.querySelector(".msg-footer-actions");
    if (footer) {
      footer.insertBefore(newSwitcher, footer.firstChild);
      bindVersionSwitcher(footer, turnMeta);
    }
  }
}

function extractTurnMetaFromDagPath(dagPath, turnId, fallbackRole = "assistant", fallbackParentId = null) {
  if (Array.isArray(dagPath) && dagPath.length > 0) {
    let matched = null;
    if (turnId) {
      matched = dagPath.find((n) => n && n.turn_id === turnId) || null;
    }
    if (!matched && fallbackRole) {
      for (let i = dagPath.length - 1; i >= 0; i--) {
        if (dagPath[i] && dagPath[i].role === fallbackRole) {
          matched = dagPath[i];
          break;
        }
      }
    }
    if (matched) {
      return {
        turn_id: matched.turn_id,
        parent_turn_id: matched.parent_turn_id || null,
        topic_id: matched.topic_id || "",
        sibling_index: Number(matched.sibling_index || 0),
        sibling_count: Number(matched.sibling_count || 1),
        sibling_ids: Array.isArray(matched.sibling_ids) ? matched.sibling_ids : [matched.turn_id],
        edited: !!matched.edited,
      };
    }
  }
  if (turnId) {
    return {
      turn_id: turnId,
      parent_turn_id: fallbackParentId || null,
      topic_id: activeDagState.activeTopicId || "",
      sibling_index: 0,
      sibling_count: 1,
      sibling_ids: [turnId],
      edited: false,
    };
  }
  return null;
}

function syncLocalSessionFromDagPath(sessionId, activePath, options = {}) {
  const session = chatSessions.find((s) => s.id === sessionId);
  if (!session || !Array.isArray(activePath)) return false;
  const oldMessages = Array.isArray(session.messages) ? session.messages : [];
  const oldByTurnId = new Map();
  const oldByRoleText = new Map();
  oldMessages.forEach((m) => {
    if (m && m.turn_id) oldByTurnId.set(m.turn_id, m);
    if (m && m.role && m.text) oldByRoleText.set(`${m.role}::${m.text}`, m);
  });

  let lastUserPrompt = "";
  let changed = oldMessages.length !== activePath.length;
  const nextMessages = activePath.map((node, idx) => {
    const prev = oldByTurnId.get(node.turn_id) || oldByRoleText.get(`${node.role}::${node.content}`) || {};
    if (node.role === "user") {
      lastUserPrompt = node.content || "";
    }
    const siblingIds = Array.isArray(node.sibling_ids) ? node.sibling_ids : [node.turn_id];
    const nextRec = {
      ...prev,
      role: node.role,
      text: node.content || "",
      turn_id: node.turn_id,
      parent_turn_id: node.parent_turn_id || null,
      topic_id: node.topic_id || "",
      edited: !!node.edited,
      sibling_index: node.sibling_index || 0,
      sibling_count: node.sibling_count || 1,
      sibling_ids: siblingIds,
      userPrompt: node.role === "assistant" ? (lastUserPrompt || prev.userPrompt || "") : undefined,
      timestamp: prev.timestamp || new Date((node.created_at || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };
    if (!changed) {
      const cur = oldMessages[idx];
      const curSibs = Array.isArray(cur?.sibling_ids) ? cur.sibling_ids : [];
      if (
        !cur ||
        cur.role !== nextRec.role ||
        cur.text !== nextRec.text ||
        cur.turn_id !== nextRec.turn_id ||
        (cur.parent_turn_id || null) !== nextRec.parent_turn_id ||
        (cur.topic_id || "") !== nextRec.topic_id ||
        !!cur.edited !== nextRec.edited ||
        Number(cur.sibling_index || 0) !== Number(nextRec.sibling_index || 0) ||
        Number(cur.sibling_count || 1) !== Number(nextRec.sibling_count || 1) ||
        curSibs.length !== siblingIds.length ||
        curSibs.some((id, sIdx) => id !== siblingIds[sIdx])
      ) {
        changed = true;
      }
    }
    return nextRec;
  });
  session.messages = nextMessages;
  if (changed || options.forceSave) {
    saveChatSessions();
    return true;
  }
  return false;
}

function applyDagTreeToUi(sessionId, dagData, options = {}) {
  if (!dagData || activeSessionId !== sessionId) return;
  activeDagState = {
    sessionId,
    activeTopicId: dagData.active_topic_id || null,
    branches: Array.isArray(dagData.branches) ? dagData.branches : [],
    activePath: Array.isArray(dagData.active_path) ? dagData.active_path : [],
  };
  renderBranchesDrawer();

  if (options.updateBranchesOnly) return;

  const ongoingJob = Array.from(activeChatJobs.values()).find((j) => j.targetSessionId === sessionId);
  if (ongoingJob) return;

  const hasBackendTurns = activeDagState.activePath.length > 0 || Object.keys(dagData.turns || {}).length > 0;
  const session = chatSessions.find((s) => s.id === sessionId);
  if (!hasBackendTurns && session && Array.isArray(session.messages) && session.messages.length > 0 && !options.forceEmpty) {
    // Keep localStorage fallback if backend has no persisted turns yet
    return;
  }

  syncLocalSessionFromDagPath(sessionId, activeDagState.activePath, { forceSave: !!options.forceSave });

  const renderedSessionId = messagesList.getAttribute("data-session-id") || "";
  const isCrossSessionDom = Boolean(renderedSessionId && renderedSessionId !== sessionId);
  messagesList.setAttribute("data-session-id", sessionId || "");

  if (activeDagState.activePath.length === 0) {
    const existingNonWelcome = messagesList.querySelectorAll(".message:not(.welcome)");
    const hasWelcome = !!messagesList.querySelector(".message.welcome");
    if (isCrossSessionDom || existingNonWelcome.length > 0 || !hasWelcome) {
      if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
        window.HugurOpenUIHost.unmountContainer(messagesList);
      }
      messagesList.innerHTML = `
        <div class="message assistant welcome">
          <div class="msg-header">
            <span class="avatar-badge">HUGUR</span>
            <span class="msg-author">HUGUR AI Assistant</span>
            <span class="msg-time">Just now</span>
          </div>
          <div class="msg-body">
            <p>Hello! I am your native <strong>HUGUR AI</strong> companion.</p>
            <p>I can solve complex coding problems, manage project files, orchestrate an autonomous 7-role AI engineering team, verify claims against real-time web knowledge, and synthesize images.</p>
          </div>
        </div>
      `;
    }
    chatHistory = [];
    setSendButtonState("idle");
    updateComposerContextBar(null);
    return;
  }

  // Remove welcome placeholder if transitioning from empty state to active turns
  messagesList.querySelectorAll(".message.welcome").forEach((el) => el.remove());

  const hydratedSession = chatSessions.find((s) => s.id === sessionId);
  const metaByTurnId = new Map();
  (hydratedSession?.messages || []).forEach((m) => {
    if (m && m.turn_id) metaByTurnId.set(m.turn_id, m);
  });

  const existingNodes = Array.from(messagesList.children).filter(
    (el) => el.classList && el.classList.contains("message") && !el.classList.contains("welcome")
  );
  const activePath = activeDagState.activePath;

  const buildNodeTurnMeta = (node) => ({
    turn_id: node.turn_id,
    parent_turn_id: node.parent_turn_id || null,
    topic_id: node.topic_id || "",
    sibling_index: Number(node.sibling_index || 0),
    sibling_count: Number(node.sibling_count || 1),
    sibling_ids: Array.isArray(node.sibling_ids) ? node.sibling_ids : [node.turn_id],
    edited: !!node.edited,
  });

  // Match shared prefix in place to preserve DOM nodes and mounted OpenUI hosts.
  // Never reuse existing DOM nodes if messagesList was rendered for a different session.
  let prefixLen = 0;
  while (!isCrossSessionDom && prefixLen < existingNodes.length && prefixLen < activePath.length) {
    const el = existingNodes[prefixLen];
    const node = activePath[prefixLen];
    const elRole = el.classList.contains("user") ? "user" : (el.classList.contains("assistant") ? "assistant" : "");
    if (elRole !== node.role) break;
    if (el.getAttribute("data-needs-rebind") === "true") break;
    if (el.querySelector(".user-msg-edit-container, .assistant-msg-edit-container")) break;

    const elTurnId = el.getAttribute("data-turn-id") || "";
    if (elTurnId && node.turn_id && elTurnId !== node.turn_id) break;

    const nodeContent = String(node.content || "");
    const elContent = elRole === "user"
      ? (el.getAttribute("data-raw-prompt") ?? "")
      : (el.getAttribute("data-raw-content") ?? "");
    const isCompletedBotMatch = !!(options.completedBotMsgId && el.id === options.completedBotMsgId);
    if (!isCompletedBotMatch && elContent !== nodeContent) break;

    const turnMeta = buildNodeTurnMeta(node);
    const needsMetaPatch =
      elTurnId !== String(turnMeta.turn_id || "") ||
      (el.getAttribute("data-parent-turn-id") || "") !== String(turnMeta.parent_turn_id || "") ||
      (el.getAttribute("data-edited") === "true") !== !!turnMeta.edited ||
      (el.getAttribute("data-sibling-sig") || "") !== buildTurnSiblingSig(turnMeta);

    if (needsMetaPatch) {
      patchMessageNodeTurnMeta(el, turnMeta);
    }
    prefixLen++;
  }

  let didMutateDom = false;

  // Unmount OpenUI and remove divergent suffix nodes
  if (prefixLen < existingNodes.length) {
    didMutateDom = true;
    const canUnmount = !!(window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function");
    for (let i = prefixLen; i < existingNodes.length; i++) {
      const removedEl = existingNodes[i];
      if (canUnmount) {
        window.HugurOpenUIHost.unmountContainer(removedEl);
      }
      removedEl.remove();
    }
  }

  // Batch-render any new suffix nodes into a single DocumentFragment commit
  if (prefixLen < activePath.length) {
    didMutateDom = true;
    let lastUserPrompt = "";
    for (let i = 0; i < prefixLen; i++) {
      if (activePath[i].role === "user") {
        lastUserPrompt = activePath[i].content || "";
      }
    }

    const frag = document.createDocumentFragment();
    for (let i = prefixLen; i < activePath.length; i++) {
      const node = activePath[i];
      const localMeta = metaByTurnId.get(node.turn_id) || {};
      const turnMeta = buildNodeTurnMeta(node);

      if (node.role === "user") {
        lastUserPrompt = node.content || "";
        appendUserMessage(node.content || "", localMeta.attachments || [], turnMeta, {
          container: frag,
          skipScroll: true,
        });
      } else if (node.role === "assistant") {
        const botId = "dag-msg-" + (node.turn_id || Math.random().toString(36).substring(2, 8));
        const botEl = appendAssistantPlaceholder(botId, !!localMeta.is_team, {
          container: frag,
          skipScroll: true,
        });
        if (localMeta.is_image) {
          updateAssistantMessageImage(botId, localMeta.image_url, node.content || localMeta.text, localMeta.model, localMeta.filename, {
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
            rawContent: node.content || localMeta.text || "",
          });
        } else if (localMeta.is_team && localMeta.teamData) {
          updateAssistantTeamMessage(botId, localMeta.teamData, lastUserPrompt || localMeta.userPrompt || "", {
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
            rawContent: node.content || localMeta.text || "",
          });
        } else {
          updateAssistantMessage(
            botId,
            node.content || "",
            localMeta.factcheck || null,
            localMeta.grounding || [],
            lastUserPrompt || localMeta.userPrompt || "",
            localMeta.thinking || "",
            {
              visual_data: localMeta.visual_data || null,
              pending_confirmation: localMeta.pending_confirmation || null,
              workflow_worthy: localMeta.workflow_worthy,
              applied_skills: localMeta.applied_skills,
              summoned_agents: localMeta.summoned_agents,
              learned_skill: localMeta.learned_skill,
              document_citations: localMeta.document_citations || [],
              rag_meta: localMeta.rag_meta || null,
              openui_state: localMeta.openui_state || null,
              inference_telemetry: localMeta.inference_telemetry || null,
              context_telemetry: localMeta.context_telemetry || null,
              sessionMsgRef: localMeta,
              turnMeta,
              msgEl: botEl,
              skipScroll: true,
            }
          );
        }
      }
    }
    messagesList.appendChild(frag);
  }

  chatHistory = [];
  for (let i = 0; i < activePath.length; i++) {
    const node = activePath[i];
    if (node.role === "user" || node.role === "assistant") {
      chatHistory.push({ role: node.role, content: node.content || "" });
    }
  }

  syncComposerContextBarFromMessages(hydratedSession?.messages || []);
  setSendButtonState("idle");
  if (didMutateDom && messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
}

async function fetchAndHydrateSessionDag(sessionId, options = {}) {
  if (!sessionId) return null;
  try {
    const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(sessionId)}/dag`);
    if (!res.ok) return null;
    const data = await res.json();
    if (data && data.success) {
      applyDagTreeToUi(sessionId, data, options);
      return data;
    }
  } catch (err) {
    console.debug("Session DAG hydration skipped (using localStorage fallback):", err);
  }
  return null;
}

async function switchDagBranch({ topic_id = "", turn_id = "" } = {}) {
  if (!activeSessionId) return;
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before switching branches", "info");
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/branches/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...(topic_id ? { topic_id } : {}),
        ...(turn_id ? { turn_id } : {}),
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to switch branch", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
  } catch (err) {
    showToast(`Branch switch error: ${err.message}`, "error");
  }
}

async function forkFromTurnId(turnId, previewText = "") {
  if (!activeSessionId || !turnId) {
    showToast("Save or reload this turn before forking a branch", "info");
    return;
  }
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before forking", "info");
    return;
  }
  const cleanPreview = String(previewText || "").replace(/\s+/g, " ").trim().slice(0, 36);
  const defaultLabel = cleanPreview ? `Fork: ${cleanPreview}` : "Forked Branch";
  const label = await showPaiPrompt({
    title: "Fork Conversation Branch",
    badge: "ConversationDAG",
    message: "Create a new branch rooted at this turn without modifying the original thread.",
    placeholder: "Branch label (e.g., Index Optimization)",
    defaultValue: defaultLabel,
    confirmText: "Create Fork",
    cancelText: "Cancel",
  });
  if (label === null) return;

  try {
    const res = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/branches/fork`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ turn_id: turnId, label: String(label || "").trim() || defaultLabel }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to fork branch", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
    toggleBranchesDrawer(true);
    showToast(`Forked branch "${data.branch?.label || label}"`, "success");
  } catch (err) {
    showToast(`Fork failed: ${err.message}`, "error");
  }
}

async function deleteTurnId(turnId, msgEl = null) {
  if (!activeSessionId) return;
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before deleting", "info");
    return;
  }
  const ok = await showPaiConfirm({
    title: "Delete Message",
    badge: "Single Turn",
    badgeTone: "danger",
    message: "Delete only this message? Subsequent turns in the conversation will be preserved and re-linked.",
    confirmText: "Delete",
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;

  if (!turnId) {
    // Offline/localStorage-only fallback if turn was never persisted to backend DAG
    if (msgEl) {
      const idx = Array.from(messagesList.querySelectorAll(".message:not(.welcome)")).indexOf(msgEl);
      msgEl.remove();
      const ses = chatSessions.find((s) => s.id === activeSessionId);
      if (ses && Array.isArray(ses.messages) && idx >= 0 && idx < ses.messages.length) {
        ses.messages.splice(idx, 1);
        saveChatSessions();
      }
      if (idx >= 0 && idx < chatHistory.length) {
        chatHistory.splice(idx, 1);
      }
    }
    return;
  }

  try {
    const res = await fetch(
      `${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/turns/${encodeURIComponent(turnId)}`,
      { method: "DELETE" }
    );
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(data.error || "Failed to delete message", "error");
      return;
    }
    applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
    showToast("Message deleted", "info");
  } catch (err) {
    showToast(`Delete failed: ${err.message}`, "error");
  }
}

function enterAssistantMessageEditMode(msgEl, currentText, extra = {}) {
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before editing", "info");
    return;
  }
  const bodyEl = msgEl?.querySelector(".msg-body");
  if (!bodyEl || bodyEl.querySelector(".assistant-msg-edit-container")) return;

  const turnId = msgEl.getAttribute("data-turn-id") || (extra?.turnMeta?.turn_id) || "";
  const originalHtml = bodyEl.innerHTML;
  const rawText = msgEl.getAttribute("data-raw-content") || currentText || "";

  bodyEl.innerHTML = `
    <div class="assistant-msg-edit-container">
      <textarea class="edit-msg-textarea" rows="5" placeholder="Edit assistant response...">${escapeHtml(rawText)}</textarea>
      <div class="edit-msg-footer">
        <span class="edit-shortcut-hint">Esc to cancel • Ctrl+Enter to save</span>
        <div class="edit-btn-group">
          <button type="button" class="btn-edit-cancel">Cancel</button>
          <button type="button" class="btn-edit-submit">Save</button>
        </div>
      </div>
    </div>
  `;

  const textarea = bodyEl.querySelector(".edit-msg-textarea");
  const btnCancel = bodyEl.querySelector(".btn-edit-cancel");
  const btnSubmit = bodyEl.querySelector(".btn-edit-submit");

  if (textarea) {
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    textarea.style.height = "auto";
    textarea.style.height = Math.max(96, textarea.scrollHeight) + "px";
    textarea.addEventListener("input", () => {
      textarea.style.height = "auto";
      textarea.style.height = Math.max(96, textarea.scrollHeight) + "px";
    });
  }

  function cancelEdit() {
    bodyEl.innerHTML = originalHtml;
    msgEl.setAttribute("data-needs-rebind", "true");
    const curSes = chatSessions.find((s) => s.id === activeSessionId);
    if (activeDagState.sessionId === activeSessionId && activeDagState.activePath.length > 0) {
      applyDagTreeToUi(activeSessionId, {
        active_topic_id: activeDagState.activeTopicId,
        branches: activeDagState.branches,
        active_path: activeDagState.activePath,
      });
    } else if (curSes) {
      loadSessionMessages(curSes);
    }
  }

  async function saveEdit() {
    const newText = (textarea?.value || "").trim();
    if (!newText) {
      showToast("Assistant response cannot be empty", "warning");
      return;
    }
    if (btnSubmit) btnSubmit.disabled = true;

    if (turnId && activeSessionId) {
      try {
        const res = await fetch(
          `${API_BASE}/api/sessions/${encodeURIComponent(activeSessionId)}/turns/${encodeURIComponent(turnId)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ content: newText }),
          }
        );
        const data = await res.json();
        if (!res.ok || !data.success) {
          if (btnSubmit) btnSubmit.disabled = false;
          showToast(data.error || "Failed to save edited reply", "error");
          return;
        }
        applyDagTreeToUi(activeSessionId, data, { forceEmpty: true });
        showToast("Assistant reply updated", "success");
        return;
      } catch (err) {
        if (btnSubmit) btnSubmit.disabled = false;
        showToast(`Edit failed: ${err.message}`, "error");
        return;
      }
    }

    // Fallback when turn is only in localStorage
    if (extra && extra.sessionMsgRef) {
      extra.sessionMsgRef.text = newText;
      saveChatSessions();
    }
    const idx = Array.from(messagesList.querySelectorAll(".message:not(.welcome)")).indexOf(msgEl);
    if (idx >= 0 && idx < chatHistory.length) {
      chatHistory[idx] = { role: "assistant", content: newText };
    }
    const curSes = chatSessions.find((s) => s.id === activeSessionId);
    if (curSes) loadSessionMessages(curSes);
  }

  btnCancel?.addEventListener("click", cancelEdit);
  btnSubmit?.addEventListener("click", saveEdit);
  textarea?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      cancelEdit();
    } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      saveEdit();
    }
  });
}

function regenerateAssistantMessage(msgEl, promptForRetry) {
  if (isSessionGenerating(activeSessionId)) {
    stopCurrentChatGeneration();
  }
  const parentUserTurnId = msgEl?.getAttribute("data-parent-turn-id") || "";
  if (!parentUserTurnId) {
    regeneratePrompt(promptForRetry);
    return;
  }

  // Compute ancestor history before this user turn from activeDagState
  let historyBeforeUser = [];
  if (Array.isArray(activeDagState.activePath) && activeDagState.activePath.length > 0) {
    const userIdx = activeDagState.activePath.findIndex((t) => t.turn_id === parentUserTurnId);
    if (userIdx > 0) {
      historyBeforeUser = activeDagState.activePath
        .slice(0, userIdx)
        .map((t) => ({ role: t.role, content: t.content || "" }));
    }
  }

  // Visually clear this assistant message and any downstream messages for the new sibling reply
  const canUnmount = !!(window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function");
  let cur = msgEl;
  while (cur) {
    const next = cur.nextElementSibling;
    if (canUnmount) {
      window.HugurOpenUIHost.unmountContainer(cur);
    }
    cur.remove();
    cur = next;
  }

  const isTeam = false;
  const botMsgId = "msg-" + Date.now();
  appendAssistantPlaceholder(botMsgId, isTeam);

  const userMsgRecord = {
    role: "user",
    text: promptForRetry,
    turn_id: parentUserTurnId,
    timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };

  lastSentPrompt = promptForRetry;
  dispatchChatRequest(promptForRetry, botMsgId, [], userMsgRecord, isTeam, {
    parentTurnId: parentUserTurnId,
    hasExplicitParent: true,
    topicId: activeDagState.activeTopicId || "",
    regenerate: true,
    historyOverride: historyBeforeUser,
  });
}

function createNewChatSession(render = true) {
  const newId = "session_" + Date.now() + "_" + Math.random().toString(36).substring(2, 6);
  const newSession = {
    id: newId,
    title: "New Conversation",
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    messages: []
  };
  chatSessions.unshift(newSession);
  activeSessionId = newId;
  saveChatSessions();

  chatHistory = [];
  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(messagesList);
  }
  messagesList.setAttribute("data-session-id", newId);
  messagesList.innerHTML = `
    <div class="message assistant welcome">
      <div class="msg-header">
        <span class="avatar-badge">HUGUR</span>
        <span class="msg-author">HUGUR AI Assistant</span>
        <span class="msg-time">Just now</span>
      </div>
      <div class="msg-body">
        <p>Hello! I am your native <strong>HUGUR AI</strong> companion.</p>
        <p>I can solve complex coding problems, manage project files, orchestrate an autonomous 7-role AI engineering team, verify claims against real-time web knowledge, and synthesize images.</p>
      </div>
    </div>
  `;

  if (currentChatTitle) {
    currentChatTitle.textContent = "New Conversation";
  }
  resetActiveDagState(newId);

  if (render) {
    renderChatHistorySidebar();
  }
  syncSendButtonForActiveSession();
  chatInput?.focus();
}

function loadSessionMessages(session) {
  if (!session) return;
  if (currentChatTitle) {
    currentChatTitle.textContent = session.title || "New Conversation";
  }

  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(messagesList);
  }
  messagesList.setAttribute("data-session-id", session.id || "");
  messagesList.innerHTML = "";
  chatHistory = [];

  if (activeDagState.sessionId !== session.id) {
    resetActiveDagState(session.id);
  }

  const ongoingJob = Array.from(activeChatJobs.values()).find(j => j.targetSessionId === session.id);

  if ((!session.messages || session.messages.length === 0) && !ongoingJob) {
    messagesList.innerHTML = `
      <div class="message assistant welcome">
        <div class="msg-header">
          <span class="avatar-badge">HUGUR</span>
          <span class="msg-author">HUGUR AI Assistant</span>
          <span class="msg-time">Just now</span>
        </div>
        <div class="msg-body">
          <p>Hello! I am your native <strong>HUGUR AI</strong> companion.</p>
          <p>I can solve complex coding problems, manage project files, orchestrate an autonomous 7-role AI engineering team, verify claims against real-time web knowledge, and synthesize images.</p>
        </div>
      </div>
    `;
    setSendButtonState("idle");
    updateComposerContextBar(null);
    fetchAndHydrateSessionDag(session.id);
    return;
  }

  if (session.messages && session.messages.length > 0) {
    const frag = document.createDocumentFragment();
    session.messages.forEach(item => {
      const turnMeta = item.turn_id ? {
        turn_id: item.turn_id,
        parent_turn_id: item.parent_turn_id || null,
        topic_id: item.topic_id || "",
        sibling_index: Number(item.sibling_index || 0),
        sibling_count: Number(item.sibling_count || 1),
        sibling_ids: Array.isArray(item.sibling_ids) ? item.sibling_ids : [item.turn_id],
        edited: !!item.edited,
      } : null;
      if (item.role === "user") {
        appendUserMessage(item.text, item.attachments || [], turnMeta, {
          container: frag,
          skipScroll: true,
        });
        chatHistory.push({ role: "user", content: item.text });
      } else if (item.role === "assistant") {
        const botId = "hist-msg-" + Math.random().toString(36).substring(2, 8);
        const botEl = appendAssistantPlaceholder(botId, item.is_team, {
          container: frag,
          skipScroll: true,
        });
        if (item.is_image) {
          updateAssistantMessageImage(botId, item.image_url, item.text, item.model, item.filename, {
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
            rawContent: item.text || "",
          });
        } else if (item.is_team && item.teamData) {
          updateAssistantTeamMessage(botId, item.teamData, item.userPrompt || "", {
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
            rawContent: item.text || "",
          });
        } else if (item.stopped || item.aborted) {
          renderGenerationStopped(botId, item.userPrompt || "", {
            partialText: item.text || "",
            partialThinking: item.thinking || "",
            msgEl: botEl,
            skipScroll: true,
            turnMeta,
          });
        } else {
          updateAssistantMessage(botId, item.text, item.factcheck, item.grounding, item.userPrompt || "", item.thinking || "", {
            visual_data: item.visual_data || null,
            pending_confirmation: item.pending_confirmation || null,
            workflow_worthy: item.workflow_worthy,
            applied_skills: item.applied_skills,
            summoned_agents: item.summoned_agents,
            learned_skill: item.learned_skill,
            document_citations: item.document_citations || [],
            rag_meta: item.rag_meta || null,
            openui_state: item.openui_state || null,
            inference_telemetry: item.inference_telemetry || null,
            context_telemetry: item.context_telemetry || null,
            sessionMsgRef: item,
            turnMeta,
            fromHistoryReload: true,
            msgEl: botEl,
            skipScroll: true,
          });
        }
        chatHistory.push({ role: "assistant", content: item.text });
      }
    });
    messagesList.appendChild(frag);
  }
  syncComposerContextBarFromMessages(session.messages || []);

  if (ongoingJob) {
    appendAssistantPlaceholder(ongoingJob.botMsgId, ongoingJob.isTeam, { skipScroll: true });
    const botMsgEl = document.getElementById(ongoingJob.botMsgId);
    if (botMsgEl && ongoingJob.lastPhase) {
      const thText = botMsgEl.querySelector(".thinking-stage-text");
      if (thText) thText.textContent = ongoingJob.lastPhase;
    }
    if (ongoingJob.streamText || ongoingJob.streamThink) {
      renderStreamingJobPreview(ongoingJob);
    }
    setSendButtonState("generating");
    fetchAndHydrateSessionDag(session.id, { updateBranchesOnly: true });
  } else {
    setSendButtonState("idle");
    fetchAndHydrateSessionDag(session.id);
  }

  if (messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
}

function switchChatSession(id) {
  if (id === activeSessionId) return;
  const session = chatSessions.find(s => s.id === id);
  if (!session) return;
  activeSessionId = id;
  localStorage.setItem("pai_active_chat_session_id", id);
  loadSessionMessages(session);
  renderChatHistorySidebar();
}

function deleteChatSession(id, e) {
  e?.stopPropagation();
  chatSessions = chatSessions.filter(s => s.id !== id);
  saveChatSessions();
  if (id) {
    fetch(`${API_BASE}/api/chat/attachments/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: id, confirm: true }),
    }).catch(() => {});
  }
  if (activeSessionId === id) {
    if (chatSessions.length > 0) {
      activeSessionId = chatSessions[0].id;
      localStorage.setItem("pai_active_chat_session_id", activeSessionId);
      loadSessionMessages(chatSessions[0]);
    } else {
      createNewChatSession(false);
    }
  }
  renderChatHistorySidebar();
  showToast("Conversation deleted", "info");
}

function clearAllChatSessions() {
  chatSessions = [];
  saveChatSessions();
  fetch(`${API_BASE}/api/chat/attachments/delete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clear_all: true, confirm: true }),
  }).catch(() => {});
  createNewChatSession();
  showToast("All chat history cleared", "info");
}

function saveChatSessions() {
  try {
    // Persist only lightweight attachment_id references and metadata (never raw content or image_base64)
    const sanitizedSessions = (chatSessions || []).map((ses) => {
      if (!ses || !Array.isArray(ses.messages)) return ses;
      return {
        ...ses,
        messages: ses.messages.map((m) => {
          if (!m || !Array.isArray(m.attachments) || m.attachments.length === 0) return m;
          return {
            ...m,
            attachments: m.attachments.map((att) => stripAttachmentForStorage(att)),
          };
        }),
      };
    });
    localStorage.setItem("pai_chat_sessions", JSON.stringify(sanitizedSessions));
    if (activeSessionId) {
      localStorage.setItem("pai_active_chat_session_id", activeSessionId);
    }
  } catch (e) {
    console.warn("Could not save chat sessions:", e);
  }
}

function showSystemNotification(title, body) {
  try {
    const notifyEnabled = localStorage.getItem("pai_notify_complete") !== "false";
    if (!notifyEnabled) return;
    if (!("Notification" in window)) return;

    if (Notification.permission === "granted") {
      const n = new Notification(title, {
        body: body,
        icon: "icons/icon.png"
      });
      n.onclick = () => {
        window.focus();
        if (typeof invokeTauri === "function") {
          invokeTauri("app_window_unminimize");
        }
      };
    } else if (Notification.permission !== "denied") {
      Notification.requestPermission().then(perm => {
        if (perm === "granted") {
          const n = new Notification(title, {
            body: body,
            icon: "icons/icon.png"
          });
          n.onclick = () => {
            window.focus();
            if (typeof invokeTauri === "function") {
              invokeTauri("app_window_unminimize");
            }
          };
        }
      });
    }
  } catch (_) {}
}

function saveTurnToSessionById(sessionId, userRecord, assistantRecord, options = {}) {
  let session = chatSessions.find(s => s.id === sessionId);
  if (!session) {
    session = {
      id: sessionId || ("session_" + Date.now()),
      title: "New Conversation",
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      messages: []
    };
    chatSessions.unshift(session);
  }

  const msgs = session.messages;
  const alreadyHasUser = msgs && msgs.length > 0 && msgs.some(m => m.role === "user" && m.text === userRecord.text);
  if (!alreadyHasUser) {
    session.messages.push(userRecord);
  }
  session.messages.push(assistantRecord);
  session.updatedAt = new Date().toISOString();

  if (session.title === "New Conversation" || session.messages.filter(m => m.role === 'user').length <= 1) {
    let clean = (userRecord.text || "").replace(/^[\/\#\*\-\s]+/, "").trim();
    if (clean.length > 28) {
      clean = clean.substring(0, 28) + "...";
    }
    session.title = clean || "Conversation";
    if (currentChatTitle && session.id === activeSessionId) {
      currentChatTitle.textContent = session.title;
    }
  }

  if (!options.skipSave) {
    saveChatSessions();
  }
  renderChatHistorySidebar();
}

function getActiveJobForSession(sessionId) {
  if (!sessionId) return undefined;
  return Array.from(activeChatJobs.values()).find(j => j.targetSessionId === sessionId);
}

function isSessionGenerating(sessionId) {
  return Boolean(getActiveJobForSession(sessionId));
}

function syncSendButtonForActiveSession() {
  setSendButtonState(isSessionGenerating(activeSessionId) ? "generating" : "idle");
}

function _sessionHasTurnForJob(session, taskId, userText, assistantText) {
  if (!session || !Array.isArray(session.messages)) return false;
  if (taskId && session.messages.some(m => m && m.role === "assistant" && m.task_id === taskId)) {
    return true;
  }
  if (!assistantText) return false;
  return session.messages.some(
    m => m && m.role === "assistant" && m.text === assistantText && (!userText || !m.userPrompt || m.userPrompt === userText)
  );
}

async function reconcileBackendChatJobs() {
  try {
    const res = await fetch(`${API_BASE}/api/chat/jobs`);
    if (!res.ok) return;
    const data = await res.json().catch(() => null);
    if (!data || !data.success || !Array.isArray(data.jobs) || data.jobs.length === 0) return;

    let sessionsChanged = false;
    const jobsOldestFirst = [...data.jobs].reverse();
    const reattachedTaskIds = [];

    for (const job of jobsOldestFirst) {
      if (!job || !job.task_id || !job.session_id) continue;
      const taskId = job.task_id;
      const sessionId = job.session_id;
      const promptText = String(job.prompt || (job.user_record && job.user_record.text) || "").trim();
      const userRecord = job.user_record || {
        role: "user",
        text: promptText,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
      };

      let session = chatSessions.find(s => s.id === sessionId);
      if (!session) {
        let cleanTitle = promptText.replace(/^[\/\#\*\-\s]+/, "").trim();
        if (cleanTitle.length > 28) cleanTitle = cleanTitle.substring(0, 28) + "...";
        session = {
          id: sessionId,
          title: cleanTitle || "Conversation",
          createdAt: job.created_at ? new Date(job.created_at * 1000).toISOString() : new Date().toISOString(),
          updatedAt: job.updated_at ? new Date(job.updated_at * 1000).toISOString() : new Date().toISOString(),
          messages: [],
        };
        chatSessions.unshift(session);
        sessionsChanged = true;
      }

      if (job.status === "running") {
        if (activeChatJobs.has(taskId)) continue;
        const msgs = session.messages || [];
        const lastMsg = msgs[msgs.length - 1];
        if (promptText && (!lastMsg || lastMsg.role !== "user" || lastMsg.text !== promptText)) {
          session.messages.push(userRecord);
          session.updatedAt = new Date().toISOString();
          sessionsChanged = true;
        }
        const botMsgId = "msg-reattached-" + taskId;
        const hasEventCount = typeof job.event_count === "number" && job.event_count > 0;
        const jobInfo = {
          taskId,
          targetSessionId: sessionId,
          botMsgId,
          promptToSend: promptText,
          userMsgRecord: userRecord,
          isTeam: false,
          abortController: new AbortController(),
          lastPhase: job.phase || "Reasoning and generating in background...",
          streamText: hasEventCount ? String(job.partial_text || "") : "",
          streamThink: hasEventCount ? String(job.partial_thinking || "") : "",
          streamOffset: hasEventCount ? job.event_count : 0,
          startTime: job.created_at ? job.created_at * 1000 : Date.now(),
        };
        activeChatJobs.set(taskId, jobInfo);
        reattachedTaskIds.push(taskId);
      } else if (job.status === "completed" && job.result) {
        const resObj = job.result || {};
        const assistantText = resObj.response || (resObj.is_image ? `[Generated Image: ${resObj.prompt}]` : `[Action Completed]`);
        if (!_sessionHasTurnForJob(session, taskId, promptText, assistantText)) {
          const assistantMsgRecord = {
            role: "assistant",
            text: assistantText,
            factcheck: resObj.factcheck,
            grounding: resObj.grounding,
            is_image: !!resObj.is_image,
            image_url: resObj.image_url,
            model: resObj.model || job.model || activeModel,
            filename: resObj.filename,
            is_team: !!resObj.is_team,
            teamData: resObj.is_team ? resObj : null,
            userPrompt: promptText,
            thinking: resObj.thinking || "",
            visual_data: resObj.visual_data || null,
            applied_skills: resObj.applied_skills || [],
            summoned_agents: resObj.summoned_agents || [],
            learned_skill: resObj.learned_skill || null,
            workflow_worthy: !!resObj.workflow_worthy,
            openui_profile: resObj.openui_profile || "off",
            openui_state: null,
            task_id: taskId,
            timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          };
          saveTurnToSessionById(sessionId, userRecord, assistantMsgRecord);
          sessionsChanged = true;
        }
      } else if (job.status === "aborted") {
        const partialText = String(job.partial_text || "");
        const partialThink = String(job.partial_thinking || "");
        if ((partialText.trim() || partialThink.trim()) && !_sessionHasTurnForJob(session, taskId, promptText, partialText)) {
          const partialRecord = {
            role: "assistant",
            text: partialText,
            thinking: partialThink,
            stopped: true,
            aborted: true,
            task_id: taskId,
            userPrompt: promptText,
            model: job.model || activeModel,
            timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          };
          saveTurnToSessionById(sessionId, userRecord, partialRecord);
          sessionsChanged = true;
        }
      }
    }

    if (sessionsChanged) {
      saveChatSessions();
    }

    if (sessionsChanged || reattachedTaskIds.length > 0) {
      const curSession = chatSessions.find(s => s.id === activeSessionId);
      if (curSession) {
        loadSessionMessages(curSession);
      }
      renderChatHistorySidebar();
    }

    for (const tid of reattachedTaskIds) {
      streamChatJobUntilComplete(tid);
    }
  } catch (e) {
    console.debug("Could not reconcile backend chat jobs:", e);
  }
}

function renderChatHistorySidebar() {
  if (!chatHistoryList) return;
  chatHistoryList.innerHTML = "";

  if (!chatSessions || chatSessions.length === 0) {
    chatHistoryList.innerHTML = `<div class="chat-history-empty" style="padding: 16px 10px; font-size: 11.5px; color: var(--text-dim); text-align: center;">No saved conversations</div>`;
    return;
  }

  chatSessions.forEach(session => {
    const isRunning = isSessionGenerating(session.id);
    const isActive = session.id === activeSessionId;
    const sessionTitle = session.title || "New Conversation";
    const item = document.createElement("div");
    item.className = `chat-history-item ${isActive ? "active" : ""}`;

    item.innerHTML = `
      <button type="button" class="chat-history-item-content chat-history-select-btn" title="${escapeHtml(sessionTitle)}" ${isActive ? 'aria-current="page"' : ""}>
        <svg class="chat-history-item-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path>
        </svg>
        <span class="chat-history-item-title">${escapeHtml(sessionTitle)}</span>
      </button>
      <div class="chat-history-item-actions">
        ${isRunning ? `<span class="chat-generating-spinner" title="AI thinking & generating in background..." aria-label="Generating response"></span>` : ""}
        ${renderAccessibleIconButtonHtml({
          label: `Delete conversation: ${sessionTitle}`,
          title: "Delete conversation",
          className: "btn-delete-session",
          iconHtml: `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
        })}
      </div>
    `;

    const btnSelect = item.querySelector(".chat-history-select-btn");
    btnSelect?.addEventListener("click", () => switchChatSession(session.id));
    const btnDel = item.querySelector(".btn-delete-session");
    btnDel?.addEventListener("click", (e) => deleteChatSession(session.id, e));

    chatHistoryList.appendChild(item);
  });
}

function setupChat() {
  initChatHistory();
  setupSlashCommands();
  setupMentionAutocomplete();
  setupPcControlBar();
  initSkillDistillModal();
  updateChatPlaceholderForActiveModel();
  updateAttachmentCapabilities();

  const btnDistillSession = document.getElementById("btn-distill-chat-session");
  if (btnDistillSession) {
    btnDistillSession.addEventListener("click", () => {
      if (!Array.isArray(chatHistory) || chatHistory.length < 2) {
        showToast("Have at least one completed workflow turn in this chat before distilling a session skill.", "info", "Nothing to Distill");
        return;
      }
      openSkillDistillModal({
        history: chatHistory,
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
      });
    });
  }

  // Attach File Button & File Input
  if (btnAttachFile && chatFileInput) {
    btnAttachFile.addEventListener("click", () => {
      updateAttachmentCapabilities();
      chatFileInput.click();
    });
    chatFileInput.addEventListener("change", async (e) => {
      if (e.target.files && e.target.files.length > 0) {
        for (const file of e.target.files) {
          await parseAndAddAttachment(file);
        }
        chatFileInput.value = "";
      }
    });
  }

  // Drag and Drop Overlay on Chat Container
  const chatContainer = document.querySelector(".chat-container");
  if (chatContainer && chatDropOverlay) {
    let dragCounter = 0;
    chatContainer.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragCounter++;
      chatDropOverlay.classList.remove("hidden");
    });
    chatContainer.addEventListener("dragover", (e) => {
      e.preventDefault();
    });
    chatContainer.addEventListener("dragleave", (e) => {
      e.preventDefault();
      dragCounter--;
      if (dragCounter <= 0) {
        dragCounter = 0;
        chatDropOverlay.classList.add("hidden");
      }
    });
    chatContainer.addEventListener("drop", async (e) => {
      e.preventDefault();
      dragCounter = 0;
      chatDropOverlay.classList.add("hidden");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        for (const file of e.dataTransfer.files) {
          await parseAndAddAttachment(file, "dropped");
        }
      }
    });

    // Clipboard Paste Support for Screenshots & Files (Ctrl+V)
    chatContainer.addEventListener("paste", async (e) => {
      const cd = e.clipboardData;
      if (!cd) return;
      const pastedFiles = [];
      if (cd.items && cd.items.length > 0) {
        for (const item of Array.from(cd.items)) {
          if (item.kind === "file") {
            const f = item.getAsFile();
            if (f) pastedFiles.push(f);
          }
        }
      } else if (cd.files && cd.files.length > 0) {
        for (const f of Array.from(cd.files)) {
          pastedFiles.push(f);
        }
      }
      if (pastedFiles.length > 0) {
        e.preventDefault();
        for (const f of pastedFiles) {
          await parseAndAddAttachment(f, "pasted");
        }
      }
    });
  }

  // Direct click interceptor on Send/Stop button for instant per-session cancellation
  btnSend.addEventListener("click", (e) => {
    if (isSessionGenerating(activeSessionId)) {
      e.preventDefault();
      e.stopPropagation();
      stopCurrentChatGeneration();
    }
  });

  chatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (isSessionGenerating(activeSessionId)) {
      stopCurrentChatGeneration();
      return;
    }
    if (chatAutocompleteController.isAnyOpen()) {
      chatAutocompleteController.closeAll();
    }
    const prompt = chatInput.value.trim();
    if (!prompt && currentChatAttachments.length === 0 && activeRagCollectionIds.length === 0) return;

    // Intercept client-side interactive slash commands
    const lowerPrompt = prompt.toLowerCase();
    if (lowerPrompt === "/clear") {
      chatHistory = [];
      const actSession = chatSessions.find(s => s.id === activeSessionId);
      if (actSession) {
        actSession.messages = [];
        actSession.updatedAt = new Date().toISOString();
        saveChatSessions();
      }
      if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
        window.HugurOpenUIHost.unmountContainer(messagesList);
      }
      messagesList.innerHTML = `
        <div class="message assistant welcome">
          <div class="msg-header">
            <span class="avatar-badge">HUGUR</span>
            <span class="msg-author">HUGUR AI Assistant</span>
            <span class="msg-time">Just now</span>
          </div>
          <div class="msg-body">
            <p>Conversation cleared. Ready for your next instruction!</p>
          </div>
        </div>
      `;
      chatInput.value = "";
      showToast("Conversation cleared", "info");
      return;
    }
    if (lowerPrompt === "/team") {
      chatInput.value = "";
      switchTab("cowork");
      window.switchCoworkSubnav?.("sessions");
      if (typeof setCoworkRunMode === "function") setCoworkRunMode("team");
      setTimeout(() => teamTaskInput?.focus(), 60);
      return;
    }
    if (lowerPrompt === "/antigravity" || lowerPrompt === "/supervisor") {
      chatInput.value = "";
      switchTab("antigravity");
      setTimeout(() => teamTaskInput?.focus(), 60);
      return;
    }
    if (lowerPrompt === "/internet on" || lowerPrompt === "/internet off") {
      const val = lowerPrompt.endsWith("on");
      toggleInternet.checked = val;
      toggleInternet.dispatchEvent(new Event("change"));
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/factcheck on" || lowerPrompt === "/factcheck off") {
      const val = lowerPrompt.endsWith("on");
      toggleFactcheck.checked = val;
      toggleFactcheck.dispatchEvent(new Event("change"));
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/mcp" || lowerPrompt === "/plugins" || lowerPrompt === "/skills") {
      switchTab("skills");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/models") {
      switchTab("models");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/settings") {
      switchTab("settings");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/search" || lowerPrompt === "/web") {
      chatInput.value = "/web ";
      chatInput.focus();
      showToast("Type a query after /web (e.g. /web Python 3.14 features) and press Enter.", "info", "Web Grounding");
      return;
    }
    if (lowerPrompt === "/tools") {
      switchTab("settings");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/humanize" || lowerPrompt === "/humanizer" || lowerPrompt === "/detector") {
      switchTab("humanizer");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/projects") {
      switchTab("projects");
      chatInput.value = "";
      return;
    }
    if (lowerPrompt === "/image" || lowerPrompt === "/img") {
      chatInput.value = "";
      appendUserMessage(prompt);
      const botId = "msg-" + Date.now();
      appendAssistantPlaceholder(botId, false);
      const isVision = (activeModel || "").toLowerCase().includes("llava") || (activeModel || "").toLowerCase().includes("moondream");
      const modelNote = isVision
        ? `Currently active model **\`${activeModel}\`** is a **Vision Understanding model** (it inspects and analyzes uploaded images, but cannot synthesize new images).\n\n`
        : `Currently active model **\`${activeModel}\`** is a **Local Language model**.\n\n`;
      const imgHelpText = `### How to Generate AI Images with \`/image\`\n\n` +
        modelNote +
        `To generate photorealistic images:\n` +
        `1. Provide a descriptive prompt with the command:\n` +
        `   \`\`\`text\n` +
        `   /image a majestic tree in a misty forest at dawn, cinematic lighting\n` +
        `   \`\`\`\n` +
        `2. Enable an Image Generator:\n` +
        `   - **Local Models:** Install **\`sd-turbo\`** or **\`stable-diffusion-v1-5\`** from the Local AI Models tab.\n` +
        `   - **Cloud AI:** Connect **Google Imagen 3** (via Gemini key) or **OpenAI DALL-E 3** in Settings & 3rd-Party Cloud AI.\n\n` +
        `*Tip:* To inspect or ask questions about an existing image using **${activeModel}**, attach the image file using the attach button and type your question!`;
      updateAssistantMessage(botId, imgHelpText, null, []);
      return;
    }
    if (lowerPrompt === "/help") {
      chatInput.value = "";
      appendUserMessage("/help");
      const botId = "msg-" + Date.now();
      appendAssistantPlaceholder(botId, false);
      const helpText = `### Available Slash Commands\n\n` +
        `- \`/mail <to/topic>\` : Draft email & open Gmail/Outlook compose with Subject and Body\n` +
        `- \`/youtube <query>\` or \`/yt\` : Search or play video/music on YouTube in browser\n` +
        `- \`/open <app/site/folder>\` : Safely launch apps, shortcuts, or folders\n` +
        `- \`/whatsapp\` / \`/telegram\` : Draft and stage messages safely with approval\n` +
        `- \`/internet [on|off]\` : Toggle real-time web grounding and RAG\n` +
        `- \`/factcheck [on|off]\` : Toggle automated claim verification and audit engine\n` +
        `- \`/team\` / \`/swarm <goal>\` : Open AI Team Cowork Run Composer or dispatch autonomous swarm\n` +
        `- \`/deep <prompt>\` / \`/tot <goal>\` : Run deep reasoning or Tree-of-Thoughts exploration\n` +
        `- \`/ps <cmd>\` / \`/cmd <cmd>\` : Run PowerShell or CMD terminal commands safely\n` +
        `- \`/wifi\` / \`/doctor\` / \`/disk\` / \`/time\` : Live PC telemetry & hardware diagnostics\n` +
        `- \`/image <prompt>\` : Synthesize image with Local FLUX/SD or Cloud Imagen/DALL-E\n` +
        `- \`/weather [city]\` : Fetch live real-time Open-Meteo weather forecast\n` +
        `- \`/web <query>\` : Search Wikipedia & DuckDuckGo with live web citations\n` +
        `- \`/mcp\`, \`/models\`, \`/projects\`, \`/clear\` : Navigate tools or clear chat\n\n` +
        `*Tip:* Type \`/\` to pick a command with \`Tab\`/\`Enter\`, then type arguments and press \`Enter\` to run!`;
      updateAssistantMessage(botId, helpText, null, []);
      return;
    }

    const isTeam = false;

    if (isSessionGenerating(activeSessionId)) {
      stopCurrentChatGeneration();
      return;
    }

    const promptToSend = prompt || "Please analyze and summarize the attached document(s).";
    const sentAttachments = [...currentChatAttachments];
    // Keep pinned document attachments active across turns; clear one-shot images only
    currentChatAttachments = currentChatAttachments.filter(att => att && !att.image_base64);
    savePinnedChatAttachments();
    renderChatAttachmentsTray();

    lastSentPrompt = promptToSend;
    chatInput.value = "";
    appendUserMessage(promptToSend, sentAttachments);

    const userMsgRecord = {
      role: "user",
      text: promptToSend,
      attachments: sentAttachments,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    };

    // Save user message immediately to session so switching chats retains it
    let currentSession = chatSessions.find(s => s.id === activeSessionId);
    if (!currentSession) {
      currentSession = {
        id: activeSessionId || ("session_" + Date.now()),
        title: promptToSend.substring(0, 28) || "New Conversation",
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        messages: []
      };
      chatSessions.unshift(currentSession);
    }
    currentSession.messages.push(userMsgRecord);
    currentSession.updatedAt = new Date().toISOString();
    if (currentSession.title === "New Conversation" || currentSession.messages.filter(m => m.role === 'user').length <= 1) {
      let clean = promptToSend.replace(/^[\/\#\*\-\s]+/, "").trim();
      if (clean.length > 28) clean = clean.substring(0, 28) + "...";
      currentSession.title = clean || "Conversation";
      if (currentChatTitle) currentChatTitle.textContent = currentSession.title;
    }
    saveChatSessions();
    renderChatHistorySidebar();

    const botMsgId = "msg-" + Date.now();
    appendAssistantPlaceholder(botMsgId, isTeam);

    await dispatchChatRequest(promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam);
  });

  chatInput.addEventListener("keydown", (e) => {
    const slashOpen = slashCommandsPopup && !slashCommandsPopup.classList.contains("hidden");
    const mentionOpen = mentionAgentsPopup && !mentionAgentsPopup.classList.contains("hidden");
    if (slashOpen || mentionOpen) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      chatForm.dispatchEvent(new Event("submit"));
    } else if (e.key === "ArrowUp" && chatInput.value === "") {
      const userMsgs = messagesList.querySelectorAll(".message.user");
      if (userMsgs.length > 0) {
        const lastUserMsg = userMsgs[userMsgs.length - 1];
        e.preventDefault();
        enterUserMessageEditMode(lastUserMsg);
      }
    }
  });

  btnClearChatProj.addEventListener("click", () => {
    activateProject("");
  });
}

// -----------------------------------------------------------------------------
// Chat Generation State & Controller Management (Per-Session Stop / Abort)
// -----------------------------------------------------------------------------

function setSendButtonState(state) {
  if (!btnSend) return;
  if (state === "generating") {
    btnSend.classList.add("btn-stop-mode");
    btnSend.setAttribute("type", "button");
    btnSend.setAttribute("title", "Stop generation (Cancel thinking & grounding)");
    btnSend.innerHTML = `
      <svg class="stop-icon" viewBox="0 0 24 24" width="16" height="16" fill="currentColor">
        <rect x="6" y="6" width="12" height="12" rx="2"></rect>
      </svg>
    `;
    btnSend.disabled = false;
  } else {
    btnSend.classList.remove("btn-stop-mode");
    btnSend.setAttribute("type", "submit");
    btnSend.setAttribute("title", "Send message");
    btnSend.innerHTML = `
      <svg class="send-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
        <line x1="12" y1="19" x2="12" y2="5"></line>
        <polyline points="5 12 12 5 19 12"></polyline>
      </svg>
    `;
    btnSend.disabled = false;
  }
}

function finalizeAbortedChatJob(jobInfo, payload = {}) {
  if (!jobInfo || jobInfo._finalized) return;
  jobInfo._finalized = true;

  if (jobInfo.taskId) {
    activeChatJobs.delete(jobInfo.taskId);
  }
  if (jobInfo.pendingKey) {
    activeChatJobs.delete(jobInfo.pendingKey);
  }

  const payloadText = typeof payload.partial_text === "string" ? payload.partial_text : "";
  const payloadThink = typeof payload.partial_thinking === "string" ? payload.partial_thinking : "";
  const partialText = payloadText.length > (jobInfo.streamText || "").length ? payloadText : (jobInfo.streamText || "");
  const partialThink = payloadThink.length > (jobInfo.streamThink || "").length ? payloadThink : (jobInfo.streamThink || "");

  if (partialText.trim() || partialThink.trim()) {
    const partialRecord = {
      role: "assistant",
      text: partialText,
      thinking: partialThink,
      stopped: true,
      aborted: true,
      task_id: jobInfo.isPendingSubmit || jobInfo.isSyncFallback ? undefined : jobInfo.taskId,
      userPrompt: jobInfo.promptToSend || "",
      model: activeModel,
      timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    };
    saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, partialRecord);

    if (activeSessionId === jobInfo.targetSessionId) {
      if (jobInfo.promptToSend) {
        chatHistory.push({ role: "user", content: jobInfo.promptToSend });
      }
      chatHistory.push({ role: "assistant", content: partialText });
    }
  }

  if (activeSessionId === jobInfo.targetSessionId) {
    renderGenerationStopped(jobInfo.botMsgId, jobInfo.promptToSend, {
      partialText,
      partialThinking: partialThink,
    });
  }

  syncSendButtonForActiveSession();
  renderChatHistorySidebar();
}

function stopCurrentChatGeneration() {
  const activeJob = getActiveJobForSession(activeSessionId);
  if (!activeJob) {
    syncSendButtonForActiveSession();
    return;
  }

  try {
    activeJob.abortController?.abort();
  } catch (_) {}

  if (!activeJob.isPendingSubmit) {
    try {
      if (activeJob.isSyncFallback) {
        fetch(`${API_BASE}/api/chat/abort`, { method: "POST" }).catch(() => {});
      } else if (activeJob.taskId) {
        fetch(`${API_BASE}/api/chat/stop`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_id: activeJob.taskId }),
        }).catch(() => {});
      }
    } catch (_) {}
  }

  finalizeAbortedChatJob(activeJob);
  showToast("Generation stopped for this conversation", "info");
}

function continueFromPartialResponse(partialText, originalPrompt = "") {
  if (isSessionGenerating(activeSessionId)) {
    showToast("A response is already generating in this conversation", "info");
    return;
  }
  const snippet = String(partialText || "").trim().slice(-180);
  const continuationPrompt = snippet
    ? `Continue your previous response seamlessly from where it stopped without repeating what was already written.`
    : (originalPrompt || "Continue your previous response.");
  if (chatInput) {
    chatInput.value = continuationPrompt;
    chatForm?.dispatchEvent(new Event("submit"));
  }
}

function renderGenerationStopped(id, userPrompt = "", opts = {}) {
  const msg = opts.msgEl || document.getElementById(id);
  if (!msg) return;
  if (opts.turnMeta && typeof applyTurnMetaAttributes === "function") {
    applyTurnMetaAttributes(msg, opts.turnMeta);
  }
  const body = msg.querySelector(".msg-body");
  if (!body) return;

  const existingLiveEl = body.querySelector(".stream-live-content");
  const existingThinkEl = body.querySelector(".stream-think-preview pre");
  const partialText = typeof opts.partialText === "string"
    ? opts.partialText
    : (existingLiveEl ? existingLiveEl.innerText : "");
  const partialThinking = typeof opts.partialThinking === "string"
    ? opts.partialThinking
    : (existingThinkEl ? existingThinkEl.textContent : "");

  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(body);
  }
  body.classList.remove("loading-indicator");

  const promptForRetry = userPrompt || lastSentPrompt;
  const hasPartialText = Boolean(partialText && partialText.trim());
  const hasPartialThink = Boolean(partialThinking && partialThinking.trim());
  const hasAnyPartial = hasPartialText || hasPartialThink;

  body.innerHTML = "";

  if (hasPartialThink) {
    const thinkBox = document.createElement("details");
    thinkBox.className = "thinking-accordion mb-2";
    thinkBox.innerHTML = `<summary class="thinking-summary"><span>Thinking Process (Partial)</span></summary><div class="thinking-body"><pre></pre></div>`;
    const pre = thinkBox.querySelector("pre");
    if (pre) pre.textContent = partialThinking;
    body.appendChild(thinkBox);
  }

  if (hasPartialText) {
    const contentDiv = document.createElement("div");
    contentDiv.className = "stopped-partial-content";
    renderHybridContentIntoContainer(contentDiv, partialText, { isStreaming: false });
    body.appendChild(contentDiv);
  }

  const noticeBar = document.createElement("div");
  noticeBar.className = "stopped-notice-bar";
  const statusLabel = hasAnyPartial
    ? "Stopped by user · Partial response saved"
    : "Stopped by user";

  noticeBar.innerHTML = `
    <div class="stopped-notice-status">
      <span class="stopped-notice-dot"></span>
      <span>${escapeHtml(statusLabel)}</span>
    </div>
    <div class="stopped-notice-actions">
      ${hasPartialText ? `<button type="button" class="btn-stopped-action btn-continue-msg" title="Continue generating from partial response">Continue</button>` : ""}
      ${promptForRetry ? `<button type="button" class="btn-stopped-action btn-regenerate-msg" title="Retry generation from scratch">Retry</button>` : ""}
    </div>
  `;
  body.appendChild(noticeBar);

  const btnContinue = noticeBar.querySelector(".btn-continue-msg");
  if (btnContinue) {
    btnContinue.addEventListener("click", () => continueFromPartialResponse(partialText, promptForRetry));
  }

  const btnRegen = noticeBar.querySelector(".btn-regenerate-msg");
  if (btnRegen && promptForRetry) {
    btnRegen.addEventListener("click", () => regeneratePrompt(promptForRetry));
  }
}

// -----------------------------------------------------------------------------
// Unified Chat Request Dispatcher (With Background Daemon & Poller)
// -----------------------------------------------------------------------------
const activeChatJobs = new Map();

async function dispatchChatRequest(promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam, dagOptions = {}) {
  const targetSessionId = activeSessionId;
  const jobAbortController = new AbortController();
  const pendingKey = `pending_${botMsgId}`;

  const pendingJobInfo = {
    taskId: pendingKey,
    pendingKey,
    isPendingSubmit: true,
    targetSessionId,
    botMsgId,
    promptToSend,
    userMsgRecord,
    isTeam,
    abortController: jobAbortController,
    lastPhase: "Submitting request...",
    streamText: "",
    streamThink: "",
    streamOffset: 0,
    startTime: Date.now(),
  };
  activeChatJobs.set(pendingKey, pendingJobInfo);
  syncSendButtonForActiveSession();
  renderChatHistorySidebar();

  const chkDeepThinkMode = document.getElementById("chk-deep-think-mode");
  const chkCouncilMode = document.getElementById("chk-chat-council-mode");
  const chkPcControlMode = document.getElementById("chk-pc-control-mode");
  const trimmedLower = promptToSend.trim().toLowerCase();
  const isDeepThink = (chkDeepThinkMode && chkDeepThinkMode.checked) || trimmedLower.startsWith("/deep") || trimmedLower.startsWith("/tot") || trimmedLower.startsWith("/swarm");
  const isCouncil = (chkCouncilMode && chkCouncilMode.checked) || trimmedLower.startsWith("/council");
  const isPcControl = !!(chkPcControlMode && chkPcControlMode.checked);

  // Build reliable history directly from active session (or explicit DAG ancestor history)
  let effectiveHistory = Array.isArray(dagOptions.historyOverride)
    ? [...dagOptions.historyOverride]
    : (Array.isArray(chatHistory) ? [...chatHistory] : []);
  if (!Array.isArray(dagOptions.historyOverride)) {
    try {
      const activeSesObj = chatSessions.find(s => s.id === targetSessionId);
      if (activeSesObj && Array.isArray(activeSesObj.messages) && activeSesObj.messages.length > 0) {
        const priorMsgs = activeSesObj.messages.filter(m => m !== userMsgRecord);
        if (priorMsgs.length > effectiveHistory.length) {
          effectiveHistory = priorMsgs
            .filter(m => m && (m.role === "user" || m.role === "assistant") && (m.text || m.content))
            .map(m => ({ role: m.role, content: m.text || m.content }));
        }
      }
    } catch (_) {}
  }

  try {
    const uiModeSelect = document.getElementById("select-openui-mode");
    const uiModeVal = (uiModeSelect && uiModeSelect.value) || localStorage.getItem("hugur_openui_mode") || "auto";
    const payload = {
      prompt: promptToSend,
      model: activeModel,
      history: effectiveHistory,
      session_id: targetSessionId,
      project_path: activeProjectPath,
      is_team_mode: isTeam || trimmedLower.startsWith("/swarm"),
      is_deep_think: isDeepThink,
      is_council_mode: isCouncil,
      pc_control_mode: isPcControl,
      ui_mode: uiModeVal,
      client_surface: "desktop_studio",
      attachments: sentAttachments,
      collection_ids: [...activeRagCollectionIds],
    };
    if (dagOptions.hasExplicitParent) {
      payload.parent_turn_id = dagOptions.parentTurnId ?? null;
    }
    if (dagOptions.topicId) {
      payload.topic_id = dagOptions.topicId;
    }
    if (dagOptions.regenerate) {
      payload.regenerate = true;
    }

    let isAsync = false;
    let taskId = null;
    try {
      const submitRes = await fetch(`${API_BASE}/api/chat/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: jobAbortController.signal,
        body: JSON.stringify(payload)
      });
      if (submitRes.ok) {
        const submitData = await submitRes.json();
        if (submitData.success && submitData.task_id) {
          isAsync = true;
          taskId = submitData.task_id;
        }
      }
    } catch (e) {
      if (e && e.name === "AbortError") {
        finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      console.warn("Async submit failed, falling back to synchronous chat:", e);
    }

    if (isAsync && taskId) {
      if (jobAbortController.signal.aborted || pendingJobInfo._finalized) {
        fetch(`${API_BASE}/api/chat/stop`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_id: taskId }),
        }).catch(() => {});
        finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      activeChatJobs.delete(pendingKey);
      pendingJobInfo.taskId = taskId;
      pendingJobInfo.isPendingSubmit = false;
      pendingJobInfo.lastPhase = "Reasoning and generating in background...";
      activeChatJobs.set(taskId, pendingJobInfo);
      renderChatHistorySidebar();
      await streamChatJobUntilComplete(taskId);
      return;
    }

    // Fallback: Synchronous fetch (isolated in activeChatJobs under pendingKey)
    pendingJobInfo.isPendingSubmit = false;
    pendingJobInfo.isSyncFallback = true;
    const res = await fetch(`${API_BASE}/api/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: jobAbortController.signal,
      body: JSON.stringify(payload),
    });

    const data = await res.json();
    if (data.success) {
      const assistantTurnMeta = extractTurnMetaFromDagPath(
        data.dag_active_path,
        data.assistant_turn_id,
        "assistant",
        data.user_turn_id || null
      );
      const assistantMsgRecord = {
        role: "assistant",
        text: data.response || (data.is_image ? `[Generated Image: ${data.prompt}]` : `[Action Completed]`),
        factcheck: data.factcheck,
        grounding: data.grounding,
        document_citations: data.document_citations || [],
        rag_meta: data.rag_meta || null,
        is_image: !!data.is_image,
        image_url: data.image_url,
        model: data.model,
        filename: data.filename,
        is_team: !!data.is_team,
        teamData: data.is_team ? data : null,
        visual_data: data.visual_data || null,
        pending_confirmation: data.pending_confirmation || null,
        applied_skills: data.applied_skills || [],
        summoned_agents: data.summoned_agents || [],
        learned_skill: data.learned_skill || null,
        workflow_worthy: !!data.workflow_worthy,
        inference_telemetry: data.inference_telemetry || null,
        context_telemetry: data.context_telemetry || null,
        userPrompt: promptToSend,
        turn_id: data.assistant_turn_id || undefined,
        parent_turn_id: data.user_turn_id || undefined,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      };
      if (data.user_turn_id && userMsgRecord) {
        userMsgRecord.turn_id = data.user_turn_id;
      }
      if (data.is_image) {
        updateAssistantMessageImage(botMsgId, data.image_url, data.prompt, data.model, data.filename, {
          turnMeta: assistantTurnMeta,
          rawContent: data.response || `[Generated Image: ${data.prompt}]`,
        });
      } else if (data.is_team) {
        updateAssistantTeamMessage(botMsgId, data, promptToSend, {
          turnMeta: assistantTurnMeta,
          rawContent: data.response || "",
        });
        if (activeProjectPath) {
          loadProjectFiles(activeProjectPath);
        }
      } else {
        updateAssistantMessage(botMsgId, data.response, data.factcheck, data.grounding, promptToSend, data.thinking, {
          auto_saved_memory: data.auto_saved_memory,
          applied_skills: data.applied_skills,
          summoned_agents: data.summoned_agents,
          learned_skill: data.learned_skill,
          workflow_worthy: data.workflow_worthy,
          council_result: data.council_result,
          pending_confirmation: assistantMsgRecord.pending_confirmation,
          pending_mcp_confirmation: data.pending_mcp_confirmation,
          pending_question: data.pending_question,
          desktop_steps: data.desktop_steps,
          tool_trace: data.tool_trace,
          requires_pc_control: data.requires_pc_control,
          deep_think_used: data.deep_think_used,
          thought_graph_mermaid: data.thought_graph_mermaid,
          context_budget: data.context_budget,
          context_telemetry: data.context_telemetry,
          document_citations: data.document_citations || [],
          rag_meta: data.rag_meta || null,
          inference_telemetry: data.inference_telemetry || null,
          visual_data: data.visual_data || null,
          turnMeta: assistantTurnMeta,
          sessionMsgRef: assistantMsgRecord,
        });
      }
      chatHistory.push({ role: "user", content: promptToSend });
      chatHistory.push({ role: "assistant", content: data.response || `[Action Completed]` });
      const willSyncDag = Array.isArray(data.dag_active_path) && data.dag_active_path.length > 0 && activeSessionId === targetSessionId && !isSessionGenerating(targetSessionId);
      saveTurnToSessionById(targetSessionId, userMsgRecord, assistantMsgRecord, { skipSave: willSyncDag });
      if (Array.isArray(data.dag_active_path) && data.dag_active_path.length > 0) {
        applyDagTreeToUi(targetSessionId, {
          active_topic_id: data.topic_routing?.topic_id || activeDagState.activeTopicId,
          branches: data.topic_routing?.branches || activeDagState.branches,
          active_path: data.dag_active_path,
        }, { forceSave: willSyncDag, completedBotMsgId: botMsgId });
      } else {
        if (data.user_turn_id) {
          const botEl = document.getElementById(botMsgId);
          const prevUserEl = botEl?.previousElementSibling;
          if (prevUserEl && prevUserEl.classList.contains("user") && !prevUserEl.getAttribute("data-turn-id")) {
            patchMessageNodeTurnMeta(prevUserEl, {
              turn_id: data.user_turn_id,
              parent_turn_id: userMsgRecord?.parent_turn_id || null,
              sibling_index: 0,
              sibling_count: 1,
              sibling_ids: [data.user_turn_id],
              edited: false,
            });
          }
        }
        if (data.topic_routing?.branches) {
          activeDagState.branches = data.topic_routing.branches;
          activeDagState.activeTopicId = data.topic_routing.topic_id || activeDagState.activeTopicId;
          renderBranchesDrawer();
        }
      }
    } else {
      if (data.aborted) {
        finalizeAbortedChatJob(pendingJobInfo);
        return;
      }
      activeChatJobs.delete(pendingKey);
      if (activeSessionId === targetSessionId) {
        updateAssistantError(botMsgId, data.error || "Execution error", promptToSend);
      }
      const errorRecord = {
        role: "assistant",
        text: `Error: ${data.error || "Execution error"}`,
        userPrompt: promptToSend,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      };
      saveTurnToSessionById(targetSessionId, userMsgRecord, errorRecord);
    }
  } catch (err) {
    if ((err && err.name === "AbortError") || jobAbortController.signal.aborted) {
      finalizeAbortedChatJob(pendingJobInfo);
      return;
    }
    activeChatJobs.delete(pendingKey);
    if (activeSessionId === targetSessionId) {
      updateAssistantError(botMsgId, `Server connection error: ${err.message}`, promptToSend);
    }
    const connErrRecord = {
      role: "assistant",
      text: `Server connection error: ${err.message}`,
      userPrompt: promptToSend,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    };
    saveTurnToSessionById(targetSessionId, userMsgRecord, connErrRecord);
  } finally {
    if (pendingJobInfo.isPendingSubmit || pendingJobInfo.isSyncFallback) {
      activeChatJobs.delete(pendingKey);
    }
    syncSendButtonForActiveSession();
    renderChatHistorySidebar();
    if (activeSessionId === targetSessionId) {
      chatInput?.focus();
    }
    refreshMemoryOptimizerPill(false);
  }
}

const _streamContainerStates = new WeakMap();
const _hybridSlotStates = new WeakMap();

function resetStreamingContainerState(containerEl) {
  if (!containerEl) return;
  _streamContainerStates.delete(containerEl);
  _hybridSlotStates.delete(containerEl);
  delete containerEl._hugurLastMode;
  delete containerEl._hugurLastMdRaw;
  if (containerEl.children && containerEl.children.length) {
    for (let i = 0; i < containerEl.children.length; i++) {
      const child = containerEl.children[i];
      _streamContainerStates.delete(child);
      _hybridSlotStates.delete(child);
      delete child._hugurLastMode;
      delete child._hugurLastMdRaw;
    }
  }
}

function _advanceMarkdownStreamBoundary(text, state) {
  const len = text.length;
  let pos = state.scanPos;

  while (pos < len) {
    const nlIdx = text.indexOf("\n", pos);
    if (nlIdx === -1) {
      break;
    }
    const rawEnd = nlIdx > pos && text.charCodeAt(nlIdx - 1) === 13 ? nlIdx - 1 : nlIdx;
    const line = text.slice(pos, rawEnd);
    const lineEnd = nlIdx + 1;

    if (state.inFence) {
      const closeIdx = line.indexOf("```");
      if (closeIdx !== -1) {
        state.inFence = false;
        const afterClose = line.slice(closeIdx + 3);
        if (/```[a-zA-Z0-9_\-]*$/.test(afterClose)) {
          state.inFence = true;
        } else if (!afterClose.trim()) {
          state.committedEnd = lineEnd;
        }
      }
    } else if (/```[a-zA-Z0-9_\-]*$/.test(line)) {
      state.inFence = true;
    } else if (!line.trim()) {
      state.committedEnd = lineEnd;
    }

    pos = lineEnd;
  }

  state.scanPos = pos;
  state.lastText = text;
  return state.committedEnd;
}

function _appendHtmlBefore(containerEl, html, beforeNode) {
  if (!html) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = html;
  if (typeof document.createDocumentFragment === "function") {
    const frag = document.createDocumentFragment();
    while (tmp.firstChild) {
      frag.appendChild(tmp.firstChild);
    }
    containerEl.insertBefore(frag, beforeNode);
  } else {
    while (tmp.firstChild) {
      containerEl.insertBefore(tmp.firstChild, beforeNode);
    }
  }
}

function _renderIncrementalMarkdown(containerEl, raw) {
  let state = _streamContainerStates.get(containerEl);
  const needsReset =
    !state ||
    state.mode !== "markdown" ||
    !state.tailEl ||
    state.tailEl.parentNode !== containerEl ||
    !raw.startsWith(state.lastText);

  if (needsReset) {
    containerEl.innerHTML = "";
    const tailEl = document.createElement("div");
    tailEl.className = "stream-md-tail";
    containerEl.appendChild(tailEl);
    state = {
      mode: "markdown",
      committedEnd: 0,
      scanPos: 0,
      inFence: false,
      lastText: "",
      lastTailText: "",
      tailEl,
    };
    _streamContainerStates.set(containerEl, state);
  }

  if (raw === state.lastText) {
    return;
  }

  const prevCommittedEnd = state.committedEnd;
  const nextCommittedEnd = _advanceMarkdownStreamBoundary(raw, state);
  if (nextCommittedEnd > prevCommittedEnd) {
    const newlyCommitted = raw.slice(prevCommittedEnd, nextCommittedEnd);
    if (newlyCommitted.trim()) {
      _appendHtmlBefore(containerEl, formatMarkdown(newlyCommitted), state.tailEl);
    }
  }

  const tailText = raw.slice(nextCommittedEnd);
  if (tailText !== state.lastTailText) {
    state.tailEl.innerHTML = tailText ? formatMarkdown(tailText) : "";
    state.lastTailText = tailText;
  }
}

function renderHybridContentIntoContainer(containerEl, text, opts = {}) {
  if (!containerEl) return false;
  const raw = String(text || "");
  const host = window.HugurOpenUIHost;
  const isStreaming = !!opts.isStreaming;
  let containerState = _streamContainerStates.get(containerEl);

  if (!host || !host.hasOpenUISegments(raw)) {
    if (containerState && containerState.mode === "hybrid") {
      if (host) host.unmountContainer(containerEl);
      resetStreamingContainerState(containerEl);
    }
    if (isStreaming) {
      _renderIncrementalMarkdown(containerEl, raw);
      return false;
    }
    if (host) host.unmountContainer(containerEl);
    const hasPlainDom =
      (containerEl.childNodes && containerEl.childNodes.length > 0) ||
      (containerEl.children && containerEl.children.length > 0);
    const unchangedPlain =
      !containerState &&
      containerEl._hugurLastMode === "plain" &&
      containerEl._hugurLastMdRaw === raw &&
      (raw === "" || hasPlainDom);
    if (!unchangedPlain) {
      resetStreamingContainerState(containerEl);
      containerEl.innerHTML = formatMarkdown(raw);
      containerEl._hugurLastMode = "plain";
      containerEl._hugurLastMdRaw = raw;
    }
    return false;
  }

  if (!containerState || containerState.mode !== "hybrid") {
    if (containerState) {
      resetStreamingContainerState(containerEl);
      containerEl.innerHTML = "";
    }
    containerState = {
      mode: "hybrid",
      parseState: { committedOffset: 0, committedPrefix: "", committedSegments: [] },
    };
    _streamContainerStates.set(containerEl, containerState);
  }

  const segments = host.parseHybridSegments(raw, isStreaming, containerState.parseState);
  if (!segments.length) {
    const hasPlainDom =
      (containerEl.childNodes && containerEl.childNodes.length > 0) ||
      (containerEl.children && containerEl.children.length > 0);
    const unchangedPlain =
      containerEl._hugurLastMode === "plain" &&
      containerEl._hugurLastMdRaw === raw &&
      (raw === "" || hasPlainDom);
    if (!unchangedPlain) {
      resetStreamingContainerState(containerEl);
      containerEl.innerHTML = formatMarkdown(raw);
      containerEl._hugurLastMode = "plain";
      containerEl._hugurLastMdRaw = raw;
    }
    return false;
  }

  if (containerEl._hugurLastMode === "plain") {
    containerEl.innerHTML = "";
    delete containerEl._hugurLastMdRaw;
  }
  containerEl._hugurLastMode = "hybrid";

  // Remove excess trailing nodes if segment count shrank
  while (containerEl.children.length > segments.length) {
    const last = containerEl.lastElementChild;
    if (last) {
      host.unmountContainer(last);
      resetStreamingContainerState(last);
      containerEl.removeChild(last);
    }
  }

  let hasOpenUI = false;
  const onContinueChat = (msgText) => {
    if (!msgText || isSessionGenerating(activeSessionId)) return;
    if (chatInput) {
      chatInput.value = msgText;
      chatForm?.requestSubmit();
    }
  };
  const onConfirmMutation = async (toolName, args, hitlInfo) => {
    return showPaiConfirm({
      title: "Approve OpenUI Action",
      badge: "ToolBroker",
      badgeTone: "warn",
      message: `Execute "${toolName}" from interactive card?`,
      safety: (hitlInfo && hitlInfo.reason) || "Mutating action requires explicit confirmation.",
      code: JSON.stringify(args || {}, null, 2),
      confirmText: "Approve & Execute",
      cancelText: "Decline",
    });
  };

  segments.forEach((seg, idx) => {
    let slot = containerEl.children[idx];
    if (slot && slot.getAttribute("data-seg-type") !== seg.type) {
      host.unmountContainer(slot);
      resetStreamingContainerState(slot);
      const replacement = document.createElement("div");
      containerEl.replaceChild(replacement, slot);
      slot = replacement;
    }
    if (!slot) {
      slot = document.createElement("div");
      containerEl.appendChild(slot);
    }
    slot.setAttribute("data-seg-idx", String(idx));
    slot.setAttribute("data-seg-type", seg.type);

    const prevSlot = _hybridSlotStates.get(slot);
    if (seg.type === "openui") {
      hasOpenUI = true;
      slot.className = "hugur-openui-slot";
      const segStreaming = isStreaming && !seg.complete;
      const segInitial =
        opts.initialState && typeof opts.initialState === "object" && Object.prototype.hasOwnProperty.call(opts.initialState, String(idx))
          ? opts.initialState[String(idx)]
          : (idx === 0 ? opts.initialState : undefined);
      slot._hugurLastContent = seg.content;
      slot._hugurLastStreaming = segStreaming;
      host.mountOrUpdate(slot, {
        response: seg.content,
        isStreaming: segStreaming,
        initialState: segInitial || undefined,
        onStateUpdate: typeof opts.onStateUpdate === "function"
          ? (nextState) => opts.onStateUpdate(idx, nextState)
          : undefined,
        onContinueChat,
        onConfirmMutation,
      });
      _hybridSlotStates.set(slot, {
        type: "openui",
        content: seg.content,
        isStreaming: segStreaming,
      });
    } else {
      slot.className = "hugur-md-seg";
      const isTrailingStreamingMd = isStreaming && idx === segments.length - 1;
      if (prevSlot && prevSlot.type === "markdown" && prevSlot.content === seg.content) {
        if (prevSlot.isStreaming !== isTrailingStreamingMd) {
          _hybridSlotStates.set(slot, {
            type: "markdown",
            content: seg.content,
            isStreaming: isTrailingStreamingMd,
          });
        }
        return;
      }
      if (isTrailingStreamingMd) {
        _renderIncrementalMarkdown(slot, seg.content);
      } else {
        resetStreamingContainerState(slot);
        slot.innerHTML = formatMarkdown(seg.content);
      }
      _hybridSlotStates.set(slot, {
        type: "markdown",
        content: seg.content,
        isStreaming: isTrailingStreamingMd,
      });
    }
  });

  if (!isStreaming) {
    containerState.parseState = { committedOffset: 0, committedPrefix: "", committedSegments: [] };
  }

  return hasOpenUI;
}

function getAdaptiveStreamRenderIntervalMs(textLength) {
  const len = Number(textLength || 0);
  if (len >= 4096) return 100;
  if (len >= 2048) return 75;
  return 50;
}

function renderStreamingJobPreview(jobInfo) {
  if (!jobInfo || activeSessionId !== jobInfo.targetSessionId) return;
  const botMsgEl = document.getElementById(jobInfo.botMsgId);
  if (!botMsgEl) return;
  const body = botMsgEl.querySelector(".msg-body");
  if (!body) return;

  // Read scroll proximity strictly before any DOM writes to avoid forced synchronous layout
  const shouldAutoScroll =
    !!(jobInfo.streamText && messagesList) &&
    (messagesList.scrollHeight - messagesList.scrollTop - messagesList.clientHeight) < 220;

  let statusLine = body.querySelector(".loading-status-line");
  if (statusLine && jobInfo.lastPhase) {
    const noteEl = statusLine.querySelector(".status-note-text");
    if (noteEl && noteEl.textContent !== jobInfo.lastPhase) {
      noteEl.textContent = jobInfo.lastPhase;
    }
  }

  if (jobInfo.streamThink) {
    let thinkBox = body.querySelector(".stream-think-preview");
    if (!thinkBox) {
      thinkBox = document.createElement("details");
      thinkBox.className = "thinking-accordion mb-2 stream-think-preview";
      thinkBox.innerHTML = `<summary class="thinking-summary"><span>Thinking Process (Streaming...)</span></summary><div class="thinking-body"><pre></pre></div>`;
      body.insertBefore(thinkBox, body.firstChild);
    }
    const pre = thinkBox.querySelector("pre");
    if (pre && pre.textContent !== jobInfo.streamThink) {
      pre.textContent = jobInfo.streamThink;
    }
  }

  if (jobInfo.streamText) {
    let liveBox = body.querySelector(".stream-live-content");
    if (!liveBox) {
      liveBox = document.createElement("div");
      liveBox.className = "stream-live-content";
      if (statusLine) {
        body.insertBefore(liveBox, statusLine);
      } else {
        body.appendChild(liveBox);
      }
    }
    renderHybridContentIntoContainer(liveBox, jobInfo.streamText, { isStreaming: true });
    if (shouldAutoScroll && messagesList) {
      messagesList.scrollTop = 1e9;
    }
  }
}

function finalizeCompletedChatJob(taskId, jobInfo, result) {
  activeChatJobs.delete(taskId);
  const res = result || {};
  const assistantMsgRecord = {
    role: "assistant",
    text: res.response || (res.is_image ? `[Generated Image: ${res.prompt}]` : `[Action Completed]`),
    factcheck: res.factcheck,
    grounding: res.grounding,
    is_image: !!res.is_image,
    image_url: res.image_url,
    model: res.model || activeModel,
    filename: res.filename,
    is_team: !!res.is_team,
    teamData: res.is_team ? res : null,
    userPrompt: jobInfo.promptToSend,
    thinking: res.thinking,
    visual_data: res.visual_data || null,
    pending_confirmation: res.pending_confirmation || null,
    applied_skills: res.applied_skills || [],
    summoned_agents: res.summoned_agents || [],
    learned_skill: res.learned_skill || null,
    document_citations: res.document_citations || [],
    rag_meta: res.rag_meta || null,
    workflow_worthy: !!res.workflow_worthy,
    openui_profile: res.openui_profile || "off",
    openui_state: null,
    task_id: taskId,
    inference_telemetry: res.inference_telemetry || null,
    context_telemetry: res.context_telemetry || null,
    turn_id: res.assistant_turn_id || undefined,
    parent_turn_id: res.user_turn_id || undefined,
    timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  };
  if (res.user_turn_id && jobInfo.userMsgRecord) {
    jobInfo.userMsgRecord.turn_id = res.user_turn_id;
  }

  const willSyncDag =
    activeSessionId === jobInfo.targetSessionId &&
    Array.isArray(res.dag_active_path) &&
    res.dag_active_path.length > 0 &&
    !isSessionGenerating(jobInfo.targetSessionId);

  saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, assistantMsgRecord, { skipSave: willSyncDag });

  if (activeSessionId === jobInfo.targetSessionId) {
    chatHistory.push({ role: "user", content: jobInfo.promptToSend });
    chatHistory.push({
      role: "assistant",
      content: res.response || (res.is_image ? `[Generated Image: ${res.prompt}]` : `[Action Completed]`),
    });
    const assistantTurnMeta = extractTurnMetaFromDagPath(
      res.dag_active_path,
      res.assistant_turn_id,
      "assistant",
      res.user_turn_id || null
    );
    const botMsgEl = document.getElementById(jobInfo.botMsgId);
    if (!botMsgEl) {
      const curSes = chatSessions.find((s) => s.id === activeSessionId);
      if (curSes) loadSessionMessages(curSes);
    } else {
      if (res.is_image) {
        updateAssistantMessageImage(jobInfo.botMsgId, res.image_url, res.prompt, res.model, res.filename, {
          turnMeta: assistantTurnMeta,
          rawContent: res.response || `[Generated Image: ${res.prompt}]`,
        });
      } else if (res.is_team) {
        updateAssistantTeamMessage(jobInfo.botMsgId, res, jobInfo.promptToSend, {
          turnMeta: assistantTurnMeta,
          rawContent: res.response || "",
        });
        if (activeProjectPath) {
          loadProjectFiles(activeProjectPath);
        }
      } else {
        updateAssistantMessage(
          jobInfo.botMsgId,
          res.response,
          res.factcheck,
          res.grounding,
          jobInfo.promptToSend,
          res.thinking,
          {
            auto_saved_memory: res.auto_saved_memory,
            applied_skills: res.applied_skills,
            summoned_agents: res.summoned_agents,
            learned_skill: res.learned_skill,
            workflow_worthy: res.workflow_worthy,
            council_result: res.council_result,
            pending_confirmation: res.pending_confirmation,
            pending_mcp_confirmation: res.pending_mcp_confirmation,
            pending_question: res.pending_question,
            desktop_steps: res.desktop_steps,
            tool_trace: res.tool_trace,
            requires_pc_control: res.requires_pc_control,
            deep_think_used: res.deep_think_used,
            thought_graph_mermaid: res.thought_graph_mermaid,
            context_budget: res.context_budget,
            context_telemetry: res.context_telemetry,
            document_citations: res.document_citations || [],
            rag_meta: res.rag_meta || null,
            inference_telemetry: res.inference_telemetry || null,
            visual_data: res.visual_data || null,
            openui_state: assistantMsgRecord.openui_state,
            sessionMsgRef: assistantMsgRecord,
            turnMeta: assistantTurnMeta,
          }
        );
      }
    }
    syncSendButtonForActiveSession();
    if (Array.isArray(res.dag_active_path) && res.dag_active_path.length > 0) {
      applyDagTreeToUi(jobInfo.targetSessionId, {
        active_topic_id: res.topic_routing?.topic_id || activeDagState.activeTopicId,
        branches: res.topic_routing?.branches || activeDagState.branches,
        active_path: res.dag_active_path,
      }, { forceSave: willSyncDag, completedBotMsgId: jobInfo.botMsgId });
    } else {
      if (res.user_turn_id && botMsgEl) {
        const prevUserEl = botMsgEl.previousElementSibling;
        if (prevUserEl && prevUserEl.classList.contains("user") && !prevUserEl.getAttribute("data-turn-id")) {
          patchMessageNodeTurnMeta(prevUserEl, {
            turn_id: res.user_turn_id,
            parent_turn_id: jobInfo.userMsgRecord?.parent_turn_id || null,
            sibling_index: 0,
            sibling_count: 1,
            sibling_ids: [res.user_turn_id],
            edited: false,
          });
        }
      }
      if (res.topic_routing?.branches) {
        activeDagState.branches = res.topic_routing.branches;
        activeDagState.activeTopicId = res.topic_routing.topic_id || activeDagState.activeTopicId;
        renderBranchesDrawer();
      }
    }
  }

  if (isAppWindowHidden() || activeSessionId !== jobInfo.targetSessionId) {
    const shortQ = jobInfo.promptToSend.length > 40 ? jobInfo.promptToSend.substring(0, 40) + "..." : jobInfo.promptToSend;
    showSystemNotification("HUGUR Studio: Answer Ready", `Completed response for: "${shortQ}"`);
  }
  if (isAppWindowHidden() && !hasPendingBackgroundTasks()) {
    connectStatusStream("disconnected");
  }
  refreshMemoryOptimizerPill(false);
}

async function streamChatJobUntilComplete(taskId) {
  const jobInfo = activeChatJobs.get(taskId);
  if (!jobInfo) return;

  const nowMs = () =>
    typeof performance !== "undefined" && typeof performance.now === "function"
      ? performance.now()
      : Date.now();

  let rafId = null;
  let timerId = null;
  let lastRenderAt = 0;
  let dirty = false;
  let finished = false;

  const cancelScheduledRender = () => {
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    dirty = false;
  };

  const commitRender = () => {
    rafId = null;
    if (!dirty || finished) return;
    dirty = false;
    lastRenderAt = nowMs();
    renderStreamingJobPreview(jobInfo);
  };

  const scheduleRafCommit = () => {
    if (rafId !== null || finished) return;
    rafId = requestAnimationFrame(commitRender);
  };

  const scheduleRender = () => {
    if (finished) return;
    dirty = true;
    if (rafId !== null || timerId !== null) return;
    const now = nowMs();
    const intervalMs = getAdaptiveStreamRenderIntervalMs((jobInfo.streamText || "").length);
    const elapsed = lastRenderAt > 0 ? now - lastRenderAt : intervalMs;
    if (elapsed >= intervalMs) {
      scheduleRafCommit();
    } else {
      const delay = Math.max(0, intervalMs - elapsed);
      timerId = setTimeout(() => {
        timerId = null;
        scheduleRafCommit();
      }, delay);
    }
  };

  const flushRenderNow = () => {
    const hadPending = dirty || timerId !== null || rafId !== null;
    cancelScheduledRender();
    if (hadPending) {
      lastRenderAt = nowMs();
      renderStreamingJobPreview(jobInfo);
    }
  };

  try {
    const offset = Number(jobInfo.streamOffset || 0);
    const sig = jobInfo.abortController ? jobInfo.abortController.signal : undefined;
    const res = await fetch(`${API_BASE}/api/chat/stream?task_id=${encodeURIComponent(taskId)}&offset=${offset}`, {
      signal: sig,
    });
    if (!res.ok || !res.body) {
      await pollChatJobUntilComplete(taskId);
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let sseBuf = "";

    const handleEvent = (evName, rawData) => {
      if (!rawData) return;
      let payload = {};
      try {
        payload = JSON.parse(rawData);
      } catch (_) {
        return;
      }
      jobInfo.streamOffset = (jobInfo.streamOffset || 0) + 1;

      if (evName === "phase" && payload.phase) {
        jobInfo.lastPhase = payload.phase;
        scheduleRender();
      } else if (evName === "reset") {
        cancelScheduledRender();
        jobInfo.streamText = "";
        jobInfo.streamThink = "";
        const botMsgEl = document.getElementById(jobInfo.botMsgId);
        const liveBox = botMsgEl?.querySelector(".stream-live-content");
        if (liveBox) {
          window.HugurOpenUIHost?.unmountContainer(liveBox);
          resetStreamingContainerState(liveBox);
          liveBox.innerHTML = "";
          delete liveBox._hugurLastMdRaw;
          delete liveBox._hugurLastMode;
        }
        const thinkPre = botMsgEl?.querySelector(".stream-think-preview pre");
        if (thinkPre) thinkPre.textContent = "";
        lastRenderAt = nowMs();
        renderStreamingJobPreview(jobInfo);
      } else if (evName === "think" && payload.delta) {
        jobInfo.streamThink = (jobInfo.streamThink || "") + payload.delta;
        scheduleRender();
      } else if (evName === "token" && payload.delta) {
        jobInfo.streamText = (jobInfo.streamText || "") + payload.delta;
        scheduleRender();
      } else if (evName === "done") {
        finished = true;
        cancelScheduledRender();
        if (!activeChatJobs.has(taskId)) return;
        finalizeCompletedChatJob(taskId, jobInfo, payload.result || {});
      } else if (evName === "aborted") {
        finished = true;
        cancelScheduledRender();
        if (!activeChatJobs.has(taskId)) return;
        finalizeAbortedChatJob(jobInfo, payload);
      } else if (evName === "error") {
        finished = true;
        cancelScheduledRender();
        if (!activeChatJobs.has(taskId)) return;
        activeChatJobs.delete(taskId);
        const errText = payload.error || "Execution error in background engine";
        const errorRecord = {
          role: "assistant",
          text: `Error: ${errText}`,
          userPrompt: jobInfo.promptToSend,
          timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        };
        saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, errorRecord);
        if (activeSessionId === jobInfo.targetSessionId) {
          updateAssistantError(jobInfo.botMsgId, errText, jobInfo.promptToSend);
        }
        syncSendButtonForActiveSession();
        renderChatHistorySidebar();
      }
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      sseBuf += decoder.decode(value, { stream: true });
      const blocks = sseBuf.split(/\r?\n\r?\n/);
      sseBuf = blocks.pop() || "";
      for (const blk of blocks) {
        if (!blk.trim() || blk.startsWith(":")) continue;
        let evName = "message";
        const dataLines = [];
        for (const ln of blk.split(/\r?\n/)) {
          if (ln.startsWith("event:")) evName = ln.slice(6).trim();
          else if (ln.startsWith("data:")) dataLines.push(ln.slice(5).trim());
        }
        if (dataLines.length) {
          handleEvent(evName, dataLines.join("\n"));
          if (finished) return;
        }
      }
    }

    if (!finished && dirty) {
      flushRenderNow();
    }

    if (!finished && activeChatJobs.has(taskId)) {
      await pollChatJobUntilComplete(taskId);
    }
  } catch (err) {
    cancelScheduledRender();
    if ((err && err.name === "AbortError") || jobInfo.abortController?.signal?.aborted) {
      finalizeAbortedChatJob(jobInfo);
      return;
    }
    if (activeChatJobs.has(taskId)) {
      await pollChatJobUntilComplete(taskId);
    }
  } finally {
    cancelScheduledRender();
  }
}

function pollChatJobUntilComplete(taskId) {
  return new Promise((resolve) => {
    const jobInfo = activeChatJobs.get(taskId);
    if (!jobInfo) {
      resolve();
      return;
    }

    let stopped = false;
    let timerId = null;

    const finish = () => {
      stopped = true;
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      resolve();
    };

    const scheduleNext = () => {
      if (stopped) return;
      timerId = setTimeout(tick, 1200);
    };

    const tick = async () => {
      if (stopped) return;
      if (!activeChatJobs.has(taskId)) {
        finish();
        return;
      }
      try {
        const res = await fetch(`${API_BASE}/api/chat/status?task_id=${encodeURIComponent(taskId)}`);
        if (!res.ok) {
          scheduleNext();
          return;
        }

        const data = await res.json();
        if (!data.success || !data.task) {
          scheduleNext();
          return;
        }

        const task = data.task;
        const status = task.status;

        if (jobInfo.abortController?.signal?.aborted || jobInfo._finalized) {
          finalizeAbortedChatJob(jobInfo, {
            partial_text: task.partial_text,
            partial_thinking: task.partial_thinking,
          });
          finish();
          return;
        }

        if (status === "aborted") {
          finalizeAbortedChatJob(jobInfo, {
            partial_text: task.partial_text,
            partial_thinking: task.partial_thinking,
          });
          finish();
          return;
        }

        if (status === "running") {
          jobInfo.lastPhase = task.phase || "Reasoning and generating in background...";
          if (task.partial_text && task.partial_text.length > (jobInfo.streamText || "").length) {
            jobInfo.streamText = task.partial_text;
          }
          if (task.partial_thinking && task.partial_thinking.length > (jobInfo.streamThink || "").length) {
            jobInfo.streamThink = task.partial_thinking;
          }
          if (!isAppWindowHidden()) {
            renderStreamingJobPreview(jobInfo);
          }
          scheduleNext();
        } else if (status === "completed") {
          finalizeCompletedChatJob(taskId, jobInfo, task.result || {});
          finish();
        } else if (status === "error") {
          activeChatJobs.delete(taskId);

          const errText = task.error || "Execution error in background engine";
          const errorRecord = {
            role: "assistant",
            text: `Error: ${errText}`,
            userPrompt: jobInfo.promptToSend,
            timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
          };
          saveTurnToSessionById(jobInfo.targetSessionId, jobInfo.userMsgRecord, errorRecord);

          if (activeSessionId === jobInfo.targetSessionId) {
            const botMsgEl = document.getElementById(jobInfo.botMsgId);
            if (!botMsgEl) {
              const curSes = chatSessions.find(s => s.id === activeSessionId);
              if (curSes) loadSessionMessages(curSes);
            } else {
              updateAssistantError(jobInfo.botMsgId, errText, jobInfo.promptToSend);
            }
          }

          syncSendButtonForActiveSession();
          renderChatHistorySidebar();
          finish();
        } else {
          scheduleNext();
        }
      } catch (e) {
        console.warn("Poll status tick error:", e);
        scheduleNext();
      }
    };

    scheduleNext();
  });
}

// -----------------------------------------------------------------------------
// Message Rendering, Editing & Regeneration
// -----------------------------------------------------------------------------
function renderAttachmentsHtml(attachments = []) {
  if (!attachments || attachments.length === 0) return "";
  return `
    <div class="msg-attachments-row">
      ${attachments.map((att) => {
        const isImg = att.type === "image";
        const modeTag = (!isImg && att.fit_mode === "auto_chunk") ? `<span class="msg-att-mode-tag">&middot; Auto-Chunk</span>` : "";
        const iconOrThumb = (isImg && att.thumbnail_url && att.attachment_id)
          ? `<img class="msg-att-thumb" alt="${escapeHtml(att.name)}" data-att-thumb-id="${escapeHtml(att.attachment_id)}" src="" />`
          : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line><polyline points="10 9 9 9 8 9"></polyline></svg>`;
        return `
          <span class="msg-att-badge" title="${escapeHtml(att.name)} (${att.size_str || formatBytes(att.size)})">
            ${iconOrThumb}
            <span>${escapeHtml(att.name)}</span>
            ${modeTag}
          </span>
        `;
      }).join("")}
    </div>
  `;
}

function bindUserMessageActions(msg, text, attachments = [], turnMeta = null) {
  const btnCopy = msg.querySelector(".btn-copy-msg");
  if (btnCopy) {
    btnCopy.addEventListener("click", () => copyToClipboard(text, btnCopy));
  }
  const btnEdit = msg.querySelector(".btn-edit-msg");
  if (btnEdit) {
    btnEdit.addEventListener("click", () => enterUserMessageEditMode(msg, attachments));
  }
  const btnFork = msg.querySelector(".btn-fork-msg");
  if (btnFork) {
    btnFork.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      forkFromTurnId(tid, text);
    });
  }
  const btnDelete = msg.querySelector(".btn-delete-msg");
  if (btnDelete) {
    btnDelete.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      deleteTurnId(tid, msg);
    });
  }
  bindVersionSwitcher(msg, turnMeta);
}

function appendUserMessage(text, attachments = [], turnMeta = null, options = {}) {
  const msg = document.createElement("div");
  msg.className = "message user";
  msg.setAttribute("data-raw-prompt", text);
  if (turnMeta) {
    applyTurnMetaAttributes(msg, turnMeta);
  } else {
    msg.setAttribute("data-parent-turn-id", "");
    msg.setAttribute("data-edited", "false");
    msg.setAttribute("data-sibling-sig", "");
  }

  let attachmentsHtml = renderAttachmentsHtml(attachments);
  const versionSwitcherHtml = renderVersionSwitcherHtml(turnMeta);

  msg.innerHTML = `
    <div class="msg-header">
      <span class="avatar-badge">YOU</span>
      <span class="msg-author">User</span>
      <span class="msg-time">${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
      ${versionSwitcherHtml}
      <div class="msg-actions">
        <button type="button" class="btn-msg-action btn-edit-msg" title="Edit this instruction and create a new version">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg>
          <span>Edit</span>
        </button>
        <button type="button" class="btn-msg-action btn-copy-msg" title="Copy instruction to clipboard">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
          <span>Copy</span>
        </button>
        <button type="button" class="btn-msg-action btn-fork-msg" title="Fork a new branch from this turn">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="6" y1="3" x2="6" y2="15"></line><circle cx="18" cy="6" r="3"></circle><circle cx="6" cy="18" r="3"></circle><path d="M18 9a9 9 0 0 1-9 9"></path></svg>
          <span>Fork</span>
        </button>
        <button type="button" class="btn-msg-action btn-delete-msg" title="Delete only this turn">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          <span>Delete</span>
        </button>
      </div>
    </div>
    <div class="msg-body">
      ${attachmentsHtml}
      <div class="user-msg-content">
        <p class="user-msg-text">${escapeHtml(text)}</p>
      </div>
    </div>
  `;
  bindUserMessageActions(msg, text, attachments, turnMeta);
  hydrateAttachmentThumbnailsInContainer(msg, attachments);
  const targetContainer = (options && options.container) || messagesList;
  targetContainer.appendChild(msg);
  if (!(options && options.skipScroll) && messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
  return msg;
}

function enterUserMessageEditMode(msg, attachments = []) {
  if (isSessionGenerating(activeSessionId)) {
    showToast("Please wait or stop current generation before editing", "info");
    return;
  }
  const bodyEl = msg.querySelector(".msg-body");
  if (!bodyEl || bodyEl.querySelector(".user-msg-edit-container")) return;

  const currentPrompt = msg.getAttribute("data-raw-prompt") || msg.querySelector(".user-msg-text")?.innerText || "";
  const attachmentsHtml = renderAttachmentsHtml(attachments);

  bodyEl.innerHTML = `
    ${attachmentsHtml}
    <div class="user-msg-edit-container">
      <textarea class="edit-msg-textarea" rows="2" placeholder="Edit instruction...">${escapeHtml(currentPrompt)}</textarea>
      <div class="edit-msg-footer">
        <span class="edit-shortcut-hint">Esc to cancel • Ctrl+Enter to save & regenerate</span>
        <div class="edit-btn-group">
          <button type="button" class="btn-edit-cancel">Cancel</button>
          <button type="button" class="btn-edit-submit">Update & Regenerate</button>
        </div>
      </div>
    </div>
  `;

  const textarea = bodyEl.querySelector(".edit-msg-textarea");
  const btnCancel = bodyEl.querySelector(".btn-edit-cancel");
  const btnSubmit = bodyEl.querySelector(".btn-edit-submit");

  if (textarea) {
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    textarea.style.height = "auto";
    textarea.style.height = Math.max(65, textarea.scrollHeight) + "px";
    textarea.addEventListener("input", () => {
      textarea.style.height = "auto";
      textarea.style.height = Math.max(65, textarea.scrollHeight) + "px";
    });
  }

  function cancelEdit() {
    bodyEl.innerHTML = `
      ${attachmentsHtml}
      <div class="user-msg-content">
        <p class="user-msg-text">${escapeHtml(currentPrompt)}</p>
      </div>
    `;
    bindUserMessageActions(msg, currentPrompt, attachments);
  }

  function submitEdit() {
    const newText = (textarea?.value || "").trim();
    if (!newText) {
      showToast("Please enter an instruction", "warning");
      return;
    }
    executeEditAndRegenerate(msg, newText, attachments);
  }

  btnCancel?.addEventListener("click", cancelEdit);
  btnSubmit?.addEventListener("click", submitEdit);

  textarea?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      cancelEdit();
    } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submitEdit();
    }
  });
}

function executeEditAndRegenerate(userMsgEl, newPrompt, attachments = []) {
  if (isSessionGenerating(activeSessionId)) {
    stopCurrentChatGeneration();
  }

  const editedTurnId = userMsgEl.getAttribute("data-turn-id") || "";
  const rawParentTurnId = userMsgEl.getAttribute("data-parent-turn-id");
  const parentTurnId = rawParentTurnId ? rawParentTurnId : null;

  // Compute non-destructive ancestor history strictly prior to this user turn
  let ancestorHistory = [];
  if (editedTurnId && Array.isArray(activeDagState.activePath) && activeDagState.activePath.length > 0) {
    const idx = activeDagState.activePath.findIndex((t) => t.turn_id === editedTurnId);
    if (idx > 0) {
      ancestorHistory = activeDagState.activePath
        .slice(0, idx)
        .map((t) => ({ role: t.role, content: t.content || "" }));
    }
  } else {
    const priorEls = [];
    let prev = userMsgEl.previousElementSibling;
    while (prev) {
      if (prev.classList.contains("message") && !prev.classList.contains("welcome")) {
        priorEls.unshift(prev);
      }
      prev = prev.previousElementSibling;
    }
    ancestorHistory = priorEls
      .map((el) => {
        if (el.classList.contains("user")) {
          return { role: "user", content: el.getAttribute("data-raw-prompt") || el.querySelector(".user-msg-text")?.innerText || "" };
        }
        return { role: "assistant", content: el.getAttribute("data-raw-content") || el.querySelector(".msg-body")?.innerText || "" };
      })
      .filter((m) => m.content);
  }

  // 1. Update this user message preview in DOM (prior sibling remains preserved in backend ConversationDAG)
  userMsgEl.setAttribute("data-raw-prompt", newPrompt);
  userMsgEl.removeAttribute("data-turn-id");
  userMsgEl.setAttribute("data-sibling-sig", "");
  const attachmentsHtml = renderAttachmentsHtml(attachments);
  userMsgEl.querySelector(".msg-body").innerHTML = `
    ${attachmentsHtml}
    <div class="user-msg-content">
      <p class="user-msg-text">${escapeHtml(newPrompt)}</p>
    </div>
  `;
  bindUserMessageActions(userMsgEl, newPrompt, attachments);
  hydrateAttachmentThumbnailsInContainer(userMsgEl, attachments);

  // 2. Visually hide/clear downstream nodes for the new branch view while generating
  const canUnmount = !!(window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function");
  let nextEl = userMsgEl.nextElementSibling;
  while (nextEl) {
    const toRemove = nextEl;
    nextEl = nextEl.nextElementSibling;
    if (canUnmount) {
      window.HugurOpenUIHost.unmountContainer(toRemove);
    }
    toRemove.remove();
  }

  chatHistory = [...ancestorHistory];

  // 3. Create new Assistant placeholder
  const isTeam = false;
  const botMsgId = "msg-" + Date.now();
  appendAssistantPlaceholder(botMsgId, isTeam);

  // 4. Build user record & dispatch non-destructively with explicit parent_turn_id
  const userMsgRecord = {
    role: "user",
    text: newPrompt,
    attachments: attachments,
    parent_turn_id: parentTurnId,
    timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  };

  lastSentPrompt = newPrompt;
  dispatchChatRequest(newPrompt, botMsgId, attachments, userMsgRecord, isTeam, {
    parentTurnId,
    hasExplicitParent: true,
    topicId: activeDagState.activeTopicId || "",
    historyOverride: ancestorHistory,
  });
}

function appendAssistantPlaceholder(id, isTeam = false, options = {}) {
  const msg = document.createElement("div");
  msg.className = "message assistant";
  msg.id = id;
  const title = isTeam ? "Autonomous AI Team (4 Roles)" : "HUGUR Assistant";
  const badge = isTeam ? "TEAM" : "HUGUR";
  const statusNote = isTeam ? "Reviewing codebase, planning WBS & synthesizing code..." : "Thinking & grounding...";

  msg.innerHTML = `
    <div class="msg-header">
      <span class="avatar-badge">${badge}</span>
      <span class="msg-author">${title}</span>
      <span class="msg-time">${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
    </div>
    <div class="msg-body loading-indicator">
      <div class="loading-status-line">
        <span class="dot-flashing"></span>
        <span class="status-note-text">${statusNote}</span>
      </div>
      <button type="button" class="btn-cancel-generating" id="btn-cancel-${id}" title="Stop generation (Cancel)">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1.5"></rect></svg>
        <span>Stop</span>
      </button>
    </div>
  `;
  const btnCancel = msg.querySelector(".btn-cancel-generating");
  if (btnCancel) {
    btnCancel.addEventListener("click", () => stopCurrentChatGeneration());
  }
  const targetContainer = (options && options.container) || messagesList;
  targetContainer.appendChild(msg);
  if (!(options && options.skipScroll) && messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
  return msg;
}

let _interactiveDockSubmitFn = null;

function hideChatInteractiveDock() {
  const dock = document.getElementById("chat-interactive-dock");
  if (dock) dock.classList.add("hidden");
  _interactiveDockSubmitFn = null;
}

function initChatInteractiveDock() {
  const dock = document.getElementById("chat-interactive-dock");
  const dismissBtn = document.getElementById("cid-dismiss-btn");
  const form = document.getElementById("cid-custom-form");
  const input = document.getElementById("cid-custom-input");
  if (!dock || dock._wired) return;
  dock._wired = true;

  dismissBtn?.addEventListener("click", hideChatInteractiveDock);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !dock.classList.contains("hidden")) {
      hideChatInteractiveDock();
    }
  });
  form?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = (input?.value || "").trim();
    if (!val || typeof _interactiveDockSubmitFn !== "function") return;
    await _interactiveDockSubmitFn(val);
  });
}

function showChatQuestionDock(questionObj) {
  if (!questionObj || !questionObj.question) return;
  initChatInteractiveDock();
  const dock = document.getElementById("chat-interactive-dock");
  const badge = document.getElementById("cid-badge");
  const title = document.getElementById("cid-title");
  const sub = document.getElementById("cid-subtitle");
  const safetyBanner = document.getElementById("cid-safety");
  const cmdPre = document.getElementById("cid-command-preview");
  const optList = document.getElementById("cid-options-list");
  const input = document.getElementById("cid-custom-input");
  const submitBtn = document.getElementById("cid-custom-submit");
  if (!dock || !optList) return;

  dock.classList.remove("permission-mode");
  if (badge) badge.textContent = "Question";
  if (title) title.textContent = questionObj.question;
  if (sub) {
    sub.textContent = "Select one of the suggested answers below or type a custom response.";
    sub.classList.remove("hidden");
  }
  if (safetyBanner) {
    safetyBanner.textContent = "";
    safetyBanner.classList.add("hidden");
  }
  cmdPre?.classList.add("hidden");
  if (input) {
    input.value = "";
    input.placeholder = "Or enter your own custom answer...";
  }
  if (submitBtn) submitBtn.textContent = "Send Answer";

  const sendReplyText = (replyVal) => {
    hideChatInteractiveDock();
    if (chatInput) {
      chatInput.value = replyVal;
      chatForm?.requestSubmit();
    }
  };
  _interactiveDockSubmitFn = async (customText) => sendReplyText(customText);

  optList.innerHTML = "";
  const opts = Array.isArray(questionObj.options) ? questionObj.options : [];
  opts.forEach((optText, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cid-option-btn";
    btn.innerHTML = `<span class="cid-option-num">${idx + 1}.</span><span>${escapeHtml(optText)}</span>`;
    btn.addEventListener("click", () => sendReplyText(optText));
    optList.appendChild(btn);
  });

  dock.classList.remove("hidden");
  input?.focus();
}

function wireDevServerStopButtons(containerEl) {
  if (!containerEl) return;
  containerEl.querySelectorAll(".btn-stop-dev-server").forEach((btn) => {
    if (btn._wired) return;
    btn._wired = true;
    btn.addEventListener("click", async () => {
      const sid = btn.getAttribute("data-server-id") || "";
      if (!sid) return;
      btn.disabled = true;
      btn.textContent = "Stopping...";
      try {
        const res = await fetch(`${API_BASE}/api/desktop/stop_dev_server`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ server_id: sid }),
        });
        const d = await res.json();
        showToast(d.summary || d.error || "Dev server stopped", d.success ? "success" : "warning");
        btn.textContent = d.success ? "Stopped" : "Stop Failed";
      } catch (err) {
        showToast(`Failed to stop server: ${err.message}`, "error");
        btn.disabled = false;
        btn.textContent = "Stop Server";
      }
    });
  });

  containerEl.querySelectorAll(".btn-open-dev-preview").forEach((btn) => {
    if (btn._wired) return;
    btn._wired = true;
    btn.addEventListener("click", async () => {
      const targetUrl = btn.getAttribute("data-url") || "";
      const projDir = btn.getAttribute("data-cwd") || activeProjectPath || "";
      btn.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/desktop/open_preview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: targetUrl, project_dir: targetUrl ? "" : projDir, open_browser: true, inspect: true }),
        });
        const d = await res.json();
        if (d.success && d.url) {
          showToast(`Opened preview at ${d.url}`, "success", "Web Preview");
        } else {
          showToast(d.error || "Could not open web preview", "warning");
        }
      } catch (err) {
        showToast(`Preview failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });
  });

  containerEl.querySelectorAll(".btn-refresh-dev-preview").forEach((btn) => {
    if (btn._wired) return;
    btn._wired = true;
    btn.addEventListener("click", async () => {
      const sid = btn.getAttribute("data-server-id") || "";
      if (!sid) return;
      btn.disabled = true;
      btn.textContent = "Checking...";
      try {
        const res = await fetch(`${API_BASE}/api/desktop/dev_server_status?server_id=${encodeURIComponent(sid)}`);
        const d = await res.json();
        const card = btn.closest(".hugur-visual-card");
        if (d.success && d.url && card) {
          const linkRow = card.querySelector(".dev-server-url-slot");
          if (linkRow) {
            const safeU = sanitizeUrl(d.url);
            linkRow.innerHTML = `<button type="button" class="btn btn-primary btn-xs btn-open-dev-preview" data-url="${escapeHtml(safeU)}">Open ${escapeHtml(d.url)}</button>`;
            wireDevServerStopButtons(card);
          }
          showToast(`Server listening at ${d.url}`, "success", "Link Found");
        } else {
          showToast(d.running ? "Server still initializing port..." : "Server is not running.", "info");
        }
      } catch (err) {
        showToast(`Check failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Check Link";
      }
    });
  });
}

function showChatPermissionDock(pending, onSubmitDecision) {
  if (!pending || !pending.action_id) return;
  initChatInteractiveDock();
  const dock = document.getElementById("chat-interactive-dock");
  const badge = document.getElementById("cid-badge");
  const title = document.getElementById("cid-title");
  const sub = document.getElementById("cid-subtitle");
  const safetyBanner = document.getElementById("cid-safety");
  const cmdPre = document.getElementById("cid-command-preview");
  const optList = document.getElementById("cid-options-list");
  const input = document.getElementById("cid-custom-input");
  const submitBtn = document.getElementById("cid-custom-submit");
  if (!dock || !optList) return;

  const spec = pending.spec || {};
  const cmd = spec.command || pending.step_description || "";
  const cwd = spec.cwd || activeProjectPath || "Current Workspace";
  const prefix = typeof spec.prefix === "string" ? spec.prefix.trim() : "";
  const safetyWarning =
    pending.safety ||
    pending.safetyNote ||
    spec.safety ||
    spec.safety_warning ||
    (spec.is_dev_server
      ? "Safety Warning: Starting a local dev server executes workspace scripts with your user privileges."
      : "Safety Warning: Executing a terminal command runs with your OS user privileges and can modify workspace files.");

  dock.classList.add("permission-mode");
  if (badge) badge.textContent = spec.is_dev_server ? "Dev Server Permission" : "Terminal Permission";
  if (title) title.textContent = `Run ${spec.shell ? spec.shell.toUpperCase() : "PowerShell"} command in ${cwd}?`;
  if (sub) {
    sub.textContent = spec.is_dev_server
      ? "Starts dev server in background and captures its local URL without blocking chat."
      : (prefix
          ? "Review the command below, allow once or for this project session, or enter a custom command."
          : "Review the command below, allow once, or enter a custom command to re-stage for review.");
    sub.classList.remove("hidden");
  }
  if (safetyBanner) {
    safetyBanner.textContent = safetyWarning;
    safetyBanner.classList.remove("hidden");
  }
  if (cmdPre) {
    cmdPre.textContent = cmd;
    cmdPre.classList.remove("hidden");
  }
  if (input) {
    input.value = "";
    input.placeholder = "Custom command to stage instead (e.g. npm run dev -- --port 4000)...";
  }
  if (submitBtn) submitBtn.textContent = "Stage Custom";

  _interactiveDockSubmitFn = async (customCmd) => {
    hideChatInteractiveDock();
    await onSubmitDecision(true, { custom_command: customCmd });
  };

  optList.innerHTML = "";
  const actions = [
    { label: "Allow Once (Run)", tone: "tone-allow", handler: async () => { hideChatInteractiveDock(); await onSubmitDecision(true, {}); } },
  ];
  if (prefix) {
    actions.push({
      label: `Allow "${prefix}" for Project`,
      tone: "tone-session",
      handler: async () => { hideChatInteractiveDock(); await onSubmitDecision(true, { session_allow: true }); },
    });
  }
  actions.push({ label: "Decline", tone: "tone-decline", handler: async () => { hideChatInteractiveDock(); await onSubmitDecision(false, {}); } });
  actions.forEach((act, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `cid-option-btn ${act.tone}`;
    btn.innerHTML = `<span class="cid-option-num">${idx + 1}.</span><span>${escapeHtml(act.label)}</span>`;
    btn.addEventListener("click", act.handler);
    optList.appendChild(btn);
  });

  dock.classList.remove("hidden");
}

function isResponseWorkflowWorthy(text, userPrompt = "", extra = {}) {
  if (extra && typeof extra.workflow_worthy === "boolean") {
    return extra.workflow_worthy;
  }
  const uTxt = String(userPrompt || "").trim();
  const aTxt = String(text || "").trim();
  if (!uTxt || !aTxt) return false;
  if (/^\s*(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|ayubowan|kohomada|thanks?|thank\s+you|ok|okay)\W*$/i.test(uTxt)) {
    return false;
  }
  const hasCodeFence = aTxt.includes("```") && aTxt.length >= 60;
  const hasToolTrace = Array.isArray(extra?.tool_trace) && extra.tool_trace.length > 0;
  const stepLines = aTxt.match(/^\s*(?:\d+[.)]|[-*]\s+\*\*Step)/gm) || [];
  const hasSteps = stepLines.length >= 2;
  const hasBuildOrFix = /\b(?:build|create|implement|design|refactor|fix|debug|deploy|configure|migrate|test|audit|workflow|script|api|schema|hadanna|hadamu|liyamu)\b/i.test(uTxt);
  const hasCli = /\b(?:python|pytest|unittest|cargo|npm|npx|git|docker|pip|uvicorn|fastapi|curl|powershell|SELECT\s+.+\s+FROM)\b/i.test(aTxt);
  if (/You are interacting with HUGUR AI Workstation/i.test(aTxt) && !hasCodeFence && !hasSteps) {
    return false;
  }
  return hasToolTrace || hasCodeFence || hasSteps || (hasCli && (hasBuildOrFix || aTxt.length >= 180));
}

let composerContextBarEventsBound = false;

function formatInferenceTelemetry(telemetry) {
  if (!telemetry || typeof telemetry !== "object") return null;
  const parts = [];
  const tps = Number(telemetry.tokens_per_sec);
  if (Number.isFinite(tps) && tps > 0) {
    parts.push(`${tps.toFixed(1)} tok/s`);
  }
  const ttftMs = Number(telemetry.ttft_ms);
  if (Number.isFinite(ttftMs) && ttftMs > 0) {
    parts.push(`${(ttftMs / 1000).toFixed(2)}s TTFT`);
  }
  const compTok = Number(telemetry.completion_tokens);
  if (Number.isFinite(compTok) && compTok > 0) {
    parts.push(`${Math.round(compTok).toLocaleString()} tok`);
  }
  const totalMs = Number(telemetry.total_duration_ms);
  if (parts.length === 0 && Number.isFinite(totalMs) && totalMs > 0) {
    parts.push(`${(totalMs / 1000).toFixed(2)}s`);
  }
  if (parts.length === 0) return null;

  const tipParts = [];
  const promptTok = Number(telemetry.prompt_tokens);
  if (Number.isFinite(promptTok) && promptTok >= 0 && telemetry.prompt_tokens !== null && telemetry.prompt_tokens !== undefined) {
    tipParts.push(`Prompt: ${Math.round(promptTok).toLocaleString()} tok`);
  }
  const loadMs = Number(telemetry.load_duration_ms);
  if (Number.isFinite(loadMs) && loadMs > 0) {
    tipParts.push(`Load: ${(loadMs / 1000).toFixed(2)}s`);
  }
  if (Number.isFinite(totalMs) && totalMs > 0) {
    tipParts.push(`Total: ${(totalMs / 1000).toFixed(2)}s`);
  }
  if (telemetry.engine && telemetry.engine !== "unknown") {
    tipParts.push(`Engine: ${telemetry.engine}`);
  }
  if (telemetry.model) {
    tipParts.push(`Model: ${telemetry.model}`);
  }
  return {
    text: parts.join(" · "),
    tooltip: tipParts.length > 0 ? tipParts.join(" · ") : parts.join(" · "),
  };
}

function formatContextSectionLabel(rawKey) {
  const cleaned = String(rawKey || "section")
    .replace(/[_-]+/g, " ")
    .trim();
  if (!cleaned) return "Section";
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

function setComposerContextPopoverOpen(open) {
  const bar = document.getElementById("composer-context-bar");
  const popover = document.getElementById("composer-context-popover");
  const btnSummary = document.getElementById("btn-composer-context-summary");
  const btnToggle = document.getElementById("btn-composer-context-breakdown");
  if (!bar || !popover) return;
  const shouldOpen = !!open;
  popover.classList.toggle("hidden", !shouldOpen);
  bar.classList.toggle("popover-open", shouldOpen);
  if (btnSummary) btnSummary.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
  if (btnToggle) btnToggle.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
}

function initComposerContextBarEvents() {
  if (composerContextBarEventsBound) return;
  const bar = document.getElementById("composer-context-bar");
  const btnSummary = document.getElementById("btn-composer-context-summary");
  const btnToggle = document.getElementById("btn-composer-context-breakdown");
  if (!bar) return;
  composerContextBarEventsBound = true;

  const toggleHandler = (e) => {
    e.stopPropagation();
    const popover = document.getElementById("composer-context-popover");
    if (!popover) return;
    setComposerContextPopoverOpen(popover.classList.contains("hidden"));
  };
  if (btnSummary) btnSummary.addEventListener("click", toggleHandler);
  if (btnToggle) btnToggle.addEventListener("click", toggleHandler);

  document.addEventListener("click", (e) => {
    const popover = document.getElementById("composer-context-popover");
    if (!popover || popover.classList.contains("hidden")) return;
    if (!bar.contains(e.target)) {
      setComposerContextPopoverOpen(false);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      setComposerContextPopoverOpen(false);
    }
  });
}

function updateComposerContextBar(ctxTelemetry) {
  initComposerContextBarEvents();
  const bar = document.getElementById("composer-context-bar");
  if (!bar) return;

  if (!ctxTelemetry || typeof ctxTelemetry !== "object") {
    bar.classList.add("hidden");
    setComposerContextPopoverOpen(false);
    return;
  }

  const numCtx = Number(ctxTelemetry.num_ctx);
  if (!Number.isFinite(numCtx) || numCtx <= 0) {
    bar.classList.add("hidden");
    setComposerContextPopoverOpen(false);
    return;
  }

  const usedRaw = Number(ctxTelemetry.total_tokens_est);
  const used = Number.isFinite(usedRaw) && usedRaw >= 0 ? Math.round(usedRaw) : 0;
  const utilRaw = Number(ctxTelemetry.utilization_pct);
  const pct = Number.isFinite(utilRaw) && utilRaw >= 0
    ? Math.min(100, utilRaw)
    : Math.min(100, (used / numCtx) * 100);
  const pctRounded = Math.round(pct);
  const level = pct >= 90 ? "critical" : (pct >= 75 ? "warning" : "normal");

  bar.setAttribute("data-level", level);
  bar.classList.remove("hidden");

  const modeRaw = String(ctxTelemetry.context_mode || "").trim();
  const modeLabel = modeRaw ? `${modeRaw.charAt(0).toUpperCase()}${modeRaw.slice(1)} mode` : "";
  const summaryParts = [
    `Context ${used.toLocaleString()} / ${Math.round(numCtx).toLocaleString()} tok`,
    `${pctRounded}%`,
  ];
  if (modeLabel) summaryParts.push(modeLabel);

  const summaryEl = document.getElementById("composer-context-summary");
  if (summaryEl) summaryEl.textContent = summaryParts.join(" · ");

  const fillEl = document.getElementById("composer-context-fill");
  if (fillEl) fillEl.style.width = `${pct.toFixed(1)}%`;

  const trackEl = document.getElementById("composer-context-track");
  if (trackEl) trackEl.setAttribute("aria-valuenow", String(pctRounded));

  const metaEl = document.getElementById("composer-context-popover-meta");
  if (metaEl) {
    const metaBits = [`${used.toLocaleString()} / ${Math.round(numCtx).toLocaleString()} tok`];
    if (ctxTelemetry.tier) metaBits.push(String(ctxTelemetry.tier));
    metaEl.textContent = metaBits.join(" · ");
  }

  const sectionsEl = document.getElementById("composer-context-sections");
  if (sectionsEl) {
    sectionsEl.innerHTML = "";
    const sections = (ctxTelemetry.sections && typeof ctxTelemetry.sections === "object")
      ? Object.entries(ctxTelemetry.sections)
        .filter(([, v]) => Number.isFinite(Number(v)) && Number(v) > 0)
        .sort((a, b) => Number(b[1]) - Number(a[1]))
      : [];
    if (sections.length === 0) {
      const emptyRow = document.createElement("div");
      emptyRow.className = "composer-context-section-row";
      const emptyName = document.createElement("span");
      emptyName.className = "composer-context-section-name";
      emptyName.textContent = "No section breakdown recorded";
      emptyRow.appendChild(emptyName);
      sectionsEl.appendChild(emptyRow);
    } else {
      sections.forEach(([key, val]) => {
        const tokCount = Math.round(Number(val));
        const sharePct = numCtx > 0 ? Math.round((tokCount / numCtx) * 100) : 0;
        const row = document.createElement("div");
        row.className = "composer-context-section-row";
        const nameEl = document.createElement("span");
        nameEl.className = "composer-context-section-name";
        nameEl.textContent = formatContextSectionLabel(key);
        const valEl = document.createElement("span");
        valEl.className = "composer-context-section-val";
        valEl.textContent = `${tokCount.toLocaleString()} tok (${sharePct}%)`;
        row.appendChild(nameEl);
        row.appendChild(valEl);
        sectionsEl.appendChild(row);
      });
    }
  }

  const footerEl = document.getElementById("composer-context-footer");
  if (footerEl) {
    footerEl.innerHTML = "";
    const compacted = Number(ctxTelemetry.compacted_turns);
    const compactedCount = Number.isFinite(compacted) && compacted >= 0 ? Math.round(compacted) : 0;
    const leftSpan = document.createElement("span");
    leftSpan.textContent = `Compacted turns: ${compactedCount}`;
    footerEl.appendChild(leftSpan);

    const saved = Number(ctxTelemetry.saved_tokens_est);
    if (Number.isFinite(saved) && saved > 0) {
      const rightSpan = document.createElement("span");
      rightSpan.textContent = `Saved: ${Math.round(saved).toLocaleString()} tok`;
      footerEl.appendChild(rightSpan);
    }
  }
}

function syncComposerContextBarFromMessages(messages) {
  if (!Array.isArray(messages) || messages.length === 0) {
    updateComposerContextBar(null);
    return;
  }
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m && m.role === "assistant" && m.context_telemetry && typeof m.context_telemetry === "object") {
      updateComposerContextBar(m.context_telemetry);
      return;
    }
  }
  updateComposerContextBar(null);
}

function updateAssistantMessage(id, text, factcheck, grounding, userPrompt = "", thinking = "", extra = {}) {
  const msg = (extra && extra.msgEl) || document.getElementById(id);
  if (!msg) return;
  const body = msg.querySelector(".msg-body");
  if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.unmountContainer === "function") {
    window.HugurOpenUIHost.unmountContainer(body);
  }
  const existingLiveBox = body.querySelector(".stream-live-content");
  if (existingLiveBox) {
    resetStreamingContainerState(existingLiveBox);
  }
  body.classList.remove("loading-indicator");

  let html = "";
  const visualData = extra && extra.visual_data;
  const usesHybridOpenUI = !visualData && !!(window.HugurOpenUIHost && window.HugurOpenUIHost.hasOpenUISegments(text));
  if (visualData && typeof visualData === "object") {
    html = renderRichVisualCard(visualData);
    // Keep concise Markdown details collapsible below graphical dashboard so answers stay clean
    if (visualData.kind && text) {
      html += `
        <details class="thinking-accordion mt-2">
          <summary class="thinking-summary">
            <span>View Full Text Report &amp; Copyable Details</span>
          </summary>
          <div class="thinking-body visual-raw-md">${formatMarkdown(text)}</div>
        </details>
      `;
    }
  } else if (usesHybridOpenUI) {
    html = `<div class="msg-hybrid-content"></div>`;
  } else {
    html = formatMarkdown(text);
  }

  if (extra && extra.tool_trace && Array.isArray(extra.tool_trace) && extra.tool_trace.length > 0) {
    const traceLines = extra.tool_trace.map((t) => {
      const st = t.ok ? "OK" : (t.hitl_required ? "HITL_REQUIRED" : "ERR");
      return `#${t.turn || "?"} [${st}] ${t.tool || ""} (${t.ms || 0} ms) args=${JSON.stringify(t.args || {})}`;
    }).join("\n");
    const ctxNote = extra.context_telemetry
      ? ` · ctx ${extra.context_telemetry.total_tokens_est}/${extra.context_telemetry.num_ctx} (${extra.context_telemetry.utilization_pct}%)`
      : "";
    html = `
      <details class="thinking-accordion mb-2">
        <summary class="thinking-summary">
          <svg class="thinking-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polyline points="16 18 22 12 16 6"></polyline><polyline points="8 6 2 12 8 18"></polyline></svg>
          <span>MCP Tool Execution Timeline (${extra.tool_trace.length} calls${escapeHtml(ctxNote)})</span>
        </summary>
        <div class="thinking-body">
          <pre>${escapeHtml(traceLines)}</pre>
        </div>
      </details>
    ` + html;
  }

  if (extra && extra.pending_mcp_confirmation) {
    const pm = extra.pending_mcp_confirmation;
    html += `
      <div class="hitl-action-card mt-2">
        <div class="hitl-header">MCP Tool Approval Required: <code>${escapeHtml(pm.server)}:${escapeHtml(pm.tool)}</code></div>
        <div class="hitl-detail">${escapeHtml(pm.reason || "Side-effect or tainted tool execution")}</div>
        <div class="hitl-actions mt-2">
          <button type="button" class="btn btn-primary btn-xs btn-approve-mcp-tool">Approve & Execute</button>
        </div>
      </div>
    `;
  }

  if (extra && extra.thought_graph_mermaid && extra.thought_graph_mermaid.trim()) {
    const budgetInfo = extra.context_budget
      ? ` · ctx ${extra.context_budget.num_ctx} (${extra.context_budget.tier || "BALANCED"})`
      : "";
    html = `
      <details class="thinking-accordion deep-tree-accordion mb-2">
        <summary class="thinking-summary">
          <svg class="thinking-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="5" r="2.5"></circle><circle cx="6" cy="18" r="2.5"></circle><circle cx="18" cy="18" r="2.5"></circle><line x1="11" y1="7.3" x2="7" y2="15.7"></line><line x1="13" y1="7.3" x2="17" y2="15.7"></line></svg>
          <span>Deep Thought Graph${escapeHtml(budgetInfo)}</span>
        </summary>
        <div class="thinking-body">
          <pre>${escapeHtml(extra.thought_graph_mermaid.trim())}</pre>
        </div>
      </details>
    ` + html;
  }

  if (thinking && thinking.trim()) {
    html = `
      <details class="thinking-accordion mb-2">
        <summary class="thinking-summary">
          <svg class="thinking-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><path d="M12 16v-4"></path><path d="M12 8h.01"></path></svg>
          <span>Thought Process & Reasoning Trace</span>
        </summary>
        <div class="thinking-body">
          <pre>${escapeHtml(thinking.trim())}</pre>
        </div>
      </details>
    ` + html;
  }

  if (extra && extra.auto_saved_memory) {
    html = `
      <div class="auto-memory-pill mb-2">
        <span>Memory saved: <strong>${escapeHtml(extra.auto_saved_memory.key)}</strong> (${escapeHtml(extra.auto_saved_memory.content)})</span>
      </div>
    ` + html;
  }

  if (extra && extra.learned_skill) {
    const ls = extra.learned_skill;
    const verb = ls.evolved ? "Skill Evolved" : "Skill Learned";
    html = `
      <div class="learned-skill-pill mb-2">
        <span>${verb}: <strong>${escapeHtml(ls.name || ls.skill_id)}</strong> (Use #${Number(ls.usage_count || 1)})</span>
      </div>
    ` + html;
  }

  if (extra && Array.isArray(extra.summoned_agents) && extra.summoned_agents.length > 0) {
    const agentPills = extra.summoned_agents.map(a => `@${escapeHtml(a.short_alias || a.id)} (${escapeHtml(a.name)})`).join(" + ");
    html = `
      <div class="learned-skill-pill mb-2">
        <span>Active Agency Role(s): <strong>${agentPills}</strong></span>
      </div>
    ` + html;
  }

  if (extra && Array.isArray(extra.applied_skills) && extra.applied_skills.length > 0) {
    const names = extra.applied_skills.slice(0, 4).map(s => escapeHtml(s.name || s.id)).join(", ");
    html = `
      <div class="applied-skills-bar mb-2">
        <span>Applied Skills: <strong>${names}</strong></span>
      </div>
    ` + html;
  }

  if (extra && extra.council_result) {
    const cr = extra.council_result;
    const modelsStr = (cr.models || []).join(" + ");
    html = `
      <div class="council-badge-box mb-2">
        <span class="council-status-tag">Model Council Deliberation (${escapeHtml(modelsStr)})</span>
      </div>
    ` + html;

    if (cr.agreements && cr.agreements.length > 0) {
      html += `
        <details class="council-collapsible mt-3">
          <summary class="council-summary">
            <span>View Multi-Model Agreement & Divergence Matrix</span>
            <span class="fc-toggle-hint">Details ▾</span>
          </summary>
          <div class="council-details-content p-3 text-xs">
            <div class="mb-2"><strong>Cross-Model Convergence:</strong></div>
            <ul class="mb-3" style="padding-left:18px;">
              ${cr.agreements.map(a => `<li><strong>${escapeHtml(a.finding)}</strong> <span class="text-muted">(${escapeHtml(a.evidence || '')})</span></li>`).join("")}
            </ul>
            ${cr.disagreements && cr.disagreements.length > 0 ? `
              <div class="mb-2"><strong>Divergence Points:</strong></div>
              <ul class="mb-3" style="padding-left:18px;">
                ${cr.disagreements.map(d => `<li><strong>${escapeHtml(d.topic)}:</strong> <span class="text-muted">${escapeHtml(d.why_differ || '')}</span></li>`).join("")}
              </ul>
            ` : ""}
            ${cr.unique_discoveries && cr.unique_discoveries.length > 0 ? `
              <div class="mb-2"><strong>Unique Specialized Discoveries:</strong></div>
              <ul style="padding-left:18px;">
                ${cr.unique_discoveries.map(u => `<li><strong>${escapeHtml(u.model)}:</strong> ${escapeHtml(u.finding)}</li>`).join("")}
              </ul>
            ` : ""}
          </div>
        </details>
      `;
    }
  }

  if (extra && Array.isArray(extra.document_citations) && extra.document_citations.length > 0) {
    const docCites = extra.document_citations;
    html += `
      <details class="doc-citations-collapsible" open>
        <summary class="doc-citations-summary">
          <span class="doc-citations-summary-left">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>
            <span>Document Citations (${docCites.length})</span>
          </span>
          <span class="fc-toggle-hint">Passages &#9662;</span>
        </summary>
        <div class="doc-citations-list">
          ${docCites.map(c => {
            const chunkLabel = `Chunk ${Number(c.chunk_index || 1)}`;
            const headingPart = c.heading ? ` · ${c.heading}` : "";
            const scoreNum = typeof c.score === "number" && c.score > 0 ? ` · ${Math.round(c.score * 100)}%` : "";
            return `
              <div class="doc-citation-card">
                <div class="doc-citation-header">
                  <span class="doc-citation-filename">${escapeHtml(c.filename || "document")}</span>
                  <span class="doc-citation-meta">${escapeHtml(chunkLabel + headingPart + scoreNum)}</span>
                </div>
                <p class="doc-citation-excerpt">${escapeHtml(c.excerpt || "")}</p>
              </div>
            `;
          }).join("")}
        </div>
      </details>
    `;
  }

  if (grounding && grounding.length > 0) {
    const _decodeCitTitle = (rawTitle) => {
      const s = String(rawTitle || "");
      if (!s.includes("&")) return s;
      const tmp = document.createElement("textarea");
      tmp.innerHTML = s;
      return tmp.value;
    };
    html += `
      <details class="grounding-collapsible">
        <summary class="grounding-summary">
          <span class="grounding-summary-left">${SVG_ICONS.globe} <span>Web Citations (${grounding.length})</span></span>
          <span class="fc-toggle-hint">Show Sources &#9662;</span>
        </summary>
        <div class="grounding-badge-list">
          ${grounding.map(g => {
            const cleanTitle = _decodeCitTitle(g.title || g.url);
            const host = (() => { try { return new URL(sanitizeUrl(g.url)).hostname.replace(/^www\./, ""); } catch (_) { return ""; } })();
            return `<a href="${escapeHtml(sanitizeUrl(g.url))}" target="_blank" rel="noopener noreferrer" class="grounding-pill" title="${escapeHtml(g.url || "")}">${escapeHtml(cleanTitle)}${host ? `<span class="grounding-host">${escapeHtml(host)}</span>` : ""}</a>`;
          }).join("")}
        </div>
      </details>
    `;
  }

  if (factcheck && (factcheck.report || (factcheck.claims && factcheck.claims.length > 0))) {
    const trustPct = (typeof factcheck.score === "number")
      ? Math.round(factcheck.score * 100)
      : (factcheck.fidelity !== undefined ? factcheck.fidelity : 0);
    const trustClass = trustPct >= 70 ? "trust-high" : (trustPct >= 35 ? "trust-med" : "trust-low");

    const meterHtml = `
      <div class="fc-meter-bar-container">
        <div class="fc-meter-header">
          <span class="fc-meter-label">Information Trust & Calibration</span>
          <span class="fc-meter-value ${trustClass}">${trustPct}% Confidence</span>
        </div>
        <div class="fc-meter-track">
          <div class="fc-meter-fill ${trustClass}" style="width: ${trustPct}%;"></div>
        </div>
      </div>
    `;

    let detailsContent = "";
    if (factcheck.claims && factcheck.claims.length > 0) {
      detailsContent = `
        ${meterHtml}
        <div class="factcheck-claims-list">
          ${factcheck.claims.map((c) => {
            const isV = c.verdict === "VERIFIED";
            const isC = c.verdict === "CONTRADICTED";
            const badgeClass = isV ? "badge-verified" : (isC ? "badge-contradicted" : "badge-unverified");
            const badgeLabel = isV ? "Verified" : (isC ? "Potential Hallucination" : "Unverified");
            const badgeIcon = isV
              ? `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" style="display:inline-block;vertical-align:middle;margin-right:2px;"><polyline points="20 6 9 17 4 12"></polyline></svg>`
              : (isC
                ? `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" style="display:inline-block;vertical-align:middle;margin-right:2px;"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>`
                : `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" style="display:inline-block;vertical-align:middle;margin-right:2px;"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`);
            const confPct = Math.round((c.confidence || 0) * 100);
            const citeLinks = (c.citations || []).map(cite => 
              `<a href="${escapeHtml(sanitizeUrl(cite.url))}" target="_blank" rel="noopener noreferrer" class="cite-link" title="${escapeHtml(cite.url)}">${escapeHtml(cite.title || cite.url)}</a>`
            ).join(" ");
            return `
              <div class="claim-item">
                <div class="claim-header">
                  <span class="claim-verdict ${badgeClass}">${badgeIcon} ${badgeLabel}</span>
                  <span class="claim-conf">Confidence: ${confPct}%</span>
                </div>
                <div class="claim-statement">${escapeHtml(c.statement)}</div>
                ${c.notes ? `<div class="claim-note"><span class="text-muted">Note:</span> ${escapeHtml(c.notes)}</div>` : ""}
                ${citeLinks ? `<div class="claim-sources"><span class="text-muted">Sources:</span> ${citeLinks}</div>` : ""}
              </div>
            `;
          }).join("")}
        </div>
      `;
    } else if (factcheck.report) {
      const cleanReport = factcheck.report
        .replace(/^─+/gm, "")
        .replace(/(?:[\uD83D\uDEE1\uFE0F]\s*)?FACT-CHECK & WEB GROUNDING ENGINE \(Live Verification\):?/i, "")
        .trim();
      detailsContent = `
        ${meterHtml}
        <div class="factcheck-body font-mono-target">${escapeHtml(cleanReport)}</div>
      `;
    }

    html += `
      <details class="factcheck-collapsible ${trustClass}">
        <summary class="factcheck-summary">
          <div class="fc-summary-left">
            <span class="fc-icon">${SVG_ICONS.shield}</span>
            <span class="fc-title">Live Verification Audit</span>
            <span class="fc-score-badge ${trustClass}">Trust: ${trustPct}%</span>
          </div>
          <span class="fc-toggle-hint">View Verification ▾</span>
        </summary>
        <div class="factcheck-content">
          ${detailsContent}
        </div>
      </details>
    `;
  }

  const promptForRetry = userPrompt || lastSentPrompt;
  const pending = extra && extra.pending_confirmation;
  if (pending && pending.action_id) {
    const isResolved = TrustStateStore.getResolved(pending.action_id);
    const isActivePending = !isResolved && !pending.resolved && (
      !extra.fromHistoryReload || TrustStateStore.isPending(pending.action_id)
    );
    const stripStateClass = isResolved
      ? (isResolved.status === "cancelled" ? "cancelled" : (isResolved.status === "failed" ? "failed" : "resolved"))
      : (isActivePending ? "pending" : "resolved");
    const stripLabel = isResolved
      ? `${isResolved.status === "cancelled" ? "Action declined" : (isResolved.status === "failed" ? "Action failed" : "Approved & executed")}: ${isResolved.summary || pending.step_description || "Resolved"}`
      : (isActivePending
        ? (pending.kind === "terminal_command"
          ? "Terminal command awaiting approval in Security Drawer"
          : `${pending.app || "Action"} awaiting approval in Security Drawer`)
        : "Action already resolved in previous session");
    html += `
      <div class="security-status-strip ${stripStateClass}" data-action-id="${escapeHtml(pending.action_id)}" data-purpose="security-status-strip">
        <div class="security-status-strip-left">
          <span class="sd-indicator-dot ${stripStateClass === "pending" ? "amber" : ""}"></span>
          <span class="security-status-strip-text">${escapeHtml(stripLabel)}</span>
        </div>
        <button type="button" class="security-status-strip-link btn-inspect-security-action" data-action-id="${escapeHtml(pending.action_id)}">${stripStateClass === "pending" ? "Inspect" : "View Log"}</button>
      </div>
      <div class="security-status-result hitl-status-note" data-action-result-id="${escapeHtml(pending.action_id)}"></div>
    `;
  } else if (extra && extra.requires_pc_control && promptForRetry) {
    html += `
      <div class="hitl-confirm-card">
        <div class="hitl-confirm-desc">Enable PC Control Mode to allow UI inspection and mouse/keyboard execution for this request.</div>
        <div class="hitl-confirm-actions">
          <button type="button" class="btn-hitl-approve btn-enable-pc-control">Enable PC Control &amp; Retry</button>
        </div>
      </div>
    `;
  }

  const turnMeta = (extra && extra.turnMeta) || null;
  msg.setAttribute("data-raw-content", String(text || ""));
  if (turnMeta) {
    applyTurnMetaAttributes(msg, turnMeta);
  } else {
    msg.setAttribute("data-edited", "false");
    msg.setAttribute("data-sibling-sig", "");
  }
  const versionSwitcherHtml = renderVersionSwitcherHtml(turnMeta);
  const showSaveSkillBtn = !!(promptForRetry && isResponseWorkflowWorthy(text, promptForRetry, extra));
  const telemetryView = formatInferenceTelemetry(extra && extra.inference_telemetry);
  const telemetryHtml = telemetryView
    ? `<span class="msg-footer-telemetry" title="${escapeHtml(telemetryView.tooltip)}">${escapeHtml(telemetryView.text)}</span>`
    : "";
  html += `
    <div class="msg-footer-actions">
      ${versionSwitcherHtml}
      <div class="msg-footer-btn-group">
        <button type="button" class="btn-msg-action btn-copy-msg" title="Copy response to clipboard">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
          <span>Copy</span>
        </button>
        <button type="button" class="btn-msg-action btn-edit-assistant-msg" title="Edit assistant reply in place">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg>
          <span>Edit</span>
        </button>
        ${promptForRetry ? `
          <button type="button" class="btn-msg-action btn-regenerate-msg" title="Generate a new sibling reply under the same prompt">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
            <span>Regenerate</span>
          </button>
        ` : ""}
        <button type="button" class="btn-msg-action btn-fork-msg" title="Fork a new branch from this reply">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="6" y1="3" x2="6" y2="15"></line><circle cx="18" cy="6" r="3"></circle><circle cx="6" cy="18" r="3"></circle><path d="M18 9a9 9 0 0 1-9 9"></path></svg>
          <span>Fork</span>
        </button>
        <button type="button" class="btn-msg-action btn-delete-msg" title="Delete only this reply">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          <span>Delete</span>
        </button>
        ${showSaveSkillBtn ? `
          <button type="button" class="btn-msg-action btn-save-chat-skill" title="Distill this reusable workflow into a SKILL.md bundle">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>
            <span>Save Skill</span>
          </button>
        ` : ""}
      </div>
      ${telemetryHtml}
    </div>
  `;

  body.innerHTML = html;

  if (extra && extra.context_telemetry && typeof extra.context_telemetry === "object") {
    updateComposerContextBar(extra.context_telemetry);
  }

  if (usesHybridOpenUI) {
    const hybridHost = body.querySelector(".msg-hybrid-content");
    if (hybridHost) {
      const hasRenderedUI = renderHybridContentIntoContainer(hybridHost, text, {
        isStreaming: false,
        initialState: (extra && extra.openui_state) || undefined,
        onStateUpdate: (segIdx, nextState) => {
          if (extra && extra.sessionMsgRef) {
            const cur = (extra.sessionMsgRef.openui_state && typeof extra.sessionMsgRef.openui_state === "object")
              ? extra.sessionMsgRef.openui_state
              : {};
            cur[String(segIdx)] = nextState;
            extra.sessionMsgRef.openui_state = cur;
            saveChatSessions();
          }
        },
      });
      if (hasRenderedUI) {
        const srcDetails = document.createElement("details");
        srcDetails.className = "hugur-openui-source-details";
        const sum = document.createElement("summary");
        sum.textContent = "View OpenUI Source";
        const pre = document.createElement("pre");
        pre.className = "hugur-openui-source-pre";
        pre.textContent = String(text || "");
        srcDetails.appendChild(sum);
        srcDetails.appendChild(pre);
        hybridHost.appendChild(srcDetails);
      }
    }
  }

  const btnMcpApprove = body.querySelector(".btn-approve-mcp-tool");
  if (btnMcpApprove && extra && extra.pending_mcp_confirmation) {
    const pm = extra.pending_mcp_confirmation;
    btnMcpApprove.addEventListener("click", async () => {
      const ok = await showPaiConfirm({
        title: "Approve MCP Tool Execution",
        badge: "ToolFirewall",
        badgeTone: "warn",
        message: `Execute "${pm.server}:${pm.tool}"?`,
        safety: pm.reason || "Side-effect or tainted tool requires explicit confirmation.",
        code: JSON.stringify(pm.arguments || {}, null, 2),
        confirmText: "Approve & Execute",
        cancelText: "Decline",
      });
      if (!ok) return;
      btnMcpApprove.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/mcp/call_tool`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            server: pm.server,
            tool: pm.tool,
            arguments: pm.arguments || {},
            tainted: !!pm.tainted,
            confirm: true,
          }),
        });
        const d = await res.json();
        showToast(d.success ? `Executed ${pm.server}:${pm.tool}` : (d.error || "Tool failed"), d.success ? "success" : "error");
        const noteEl = btnMcpApprove.closest(".hitl-action-card")?.querySelector(".hitl-detail");
        if (noteEl) noteEl.textContent = d.success ? String(d.result || "Completed.") : `Denied/Error: ${d.error}`;
      } catch (err) {
        showToast(`MCP execution failed: ${err.message}`, "error");
      }
    });
  }

  const statusStrip = body.querySelector(".security-status-strip[data-action-id]");
  if (statusStrip && pending && pending.action_id) {
    const actionId = pending.action_id;
    const inspectBtn = statusStrip.querySelector(".btn-inspect-security-action");
    if (inspectBtn) {
      inspectBtn.addEventListener("click", () => {
        TrustStateStore.openDrawer({ highlightActionId: actionId });
      });
    }
    if (extra && extra.fromHistoryReload) {
      // Reconcile reloaded history against server truth instead of resurrecting stale approval buttons
      TrustStateStore.syncFromServer();
    } else if (!pending.resolved) {
      TrustStateStore.upsertPendingAction(pending, { autoOpen: true });
    }
  }

  if (extra && extra.pending_question && !pending) {
    showChatQuestionDock(extra.pending_question);
  }
  wireDevServerStopButtons(body);

  const btnEnablePc = body.querySelector(".btn-enable-pc-control");
  if (btnEnablePc && promptForRetry) {
    btnEnablePc.addEventListener("click", async () => {
      btnEnablePc.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/desktop/control_toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: true, confirm: true }),
        });
        const data = await res.json();
        if (data.success) {
          const chkPc = document.getElementById("chk-pc-control-mode");
          const btnAbort = document.getElementById("btn-pc-abort");
          if (chkPc) chkPc.checked = true;
          if (btnAbort) btnAbort.classList.remove("hidden");
          regeneratePrompt(promptForRetry);
        } else {
          btnEnablePc.disabled = false;
        }
      } catch (_) {
        btnEnablePc.disabled = false;
      }
    });
  }

  const btnCopy = body.querySelector(".btn-copy-msg");
  if (btnCopy) {
    btnCopy.addEventListener("click", () => copyToClipboard(text, btnCopy));
  }

  const btnEditAssistant = body.querySelector(".btn-edit-assistant-msg");
  if (btnEditAssistant) {
    btnEditAssistant.addEventListener("click", () => enterAssistantMessageEditMode(msg, text, extra));
  }

  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regenerateAssistantMessage(msg, promptForRetry));
  }

  const btnFork = body.querySelector(".btn-fork-msg");
  if (btnFork) {
    btnFork.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      forkFromTurnId(tid, promptForRetry || text);
    });
  }

  const btnDelete = body.querySelector(".btn-delete-msg");
  if (btnDelete) {
    btnDelete.addEventListener("click", () => {
      const tid = msg.getAttribute("data-turn-id") || turnMeta?.turn_id || "";
      deleteTurnId(tid, msg);
    });
  }

  bindVersionSwitcher(body, turnMeta);

  const btnSaveSkill = body.querySelector(".btn-save-chat-skill");
  if (btnSaveSkill && promptForRetry) {
    btnSaveSkill.addEventListener("click", () => {
      openSkillDistillModal({
        prompt: promptForRetry,
        response: text,
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
        sourceBtn: btnSaveSkill,
      });
    });
  }

  if (!(extra && extra.skipScroll) && messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
}

function updateAssistantTeamMessage(id, data, userPrompt = "", options = {}) {
  const msg = (options && options.msgEl) || document.getElementById(id);
  if (!msg) return;
  const body = msg.querySelector(".msg-body");
  body.classList.remove("loading-indicator");
  const turnMeta = (options && options.turnMeta) || null;
  msg.setAttribute("data-raw-content", String((options && options.rawContent !== undefined) ? options.rawContent : (data?.response || "")));
  if (turnMeta) {
    applyTurnMetaAttributes(msg, turnMeta);
  }

  let filesHtml = "";
  if (data.saved_files && data.saved_files.length > 0) {
    filesHtml = `
      <div class="chat-team-files-list">
        ${data.saved_files.map(f => `<button type="button" class="team-file-pill" data-project-path="${escapeHtml(activeProjectPath || "")}" data-file-path="${escapeHtml(f)}" aria-label="Open project file ${escapeHtml(f)}">${SVG_ICONS.file} ${escapeHtml(f)}</button>`).join("")}
      </div>
    `;
  }

  const promptForRetry = userPrompt || lastSentPrompt;
  const showTeamSaveSkill = !!(promptForRetry && (data.workflow_worthy !== false));
  const versionSwitcherHtml = renderVersionSwitcherHtml(turnMeta);
  body.innerHTML = `
    <div class="chat-team-summary">
      <div class="chat-team-header">
        <span class="chat-team-title">${SVG_ICONS.users} Multi-Agent Team Sprint Completed</span>
        <span class="active-badge">4 Roles Synchronized</span>
      </div>
      <div>${formatMarkdown(data.response)}</div>
      ${filesHtml ? `<div class="mt-2"><strong>Saved Code Files (Click to inspect):</strong>${filesHtml}</div>` : ""}
      <div class="msg-footer-actions">
        ${versionSwitcherHtml}
        <button type="button" class="btn-msg-action btn-copy-msg" title="Copy team summary">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
          <span>Copy</span>
        </button>
        ${promptForRetry ? `
          <button type="button" class="btn-msg-action btn-regenerate-msg" title="Re-run collaborative team workflow">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
            <span>Regenerate</span>
          </button>
        ` : ""}
        ${showTeamSaveSkill ? `
          <button type="button" class="btn-msg-action btn-save-chat-skill" title="Distill team workflow into a reusable Skill">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>
            <span>Save Skill</span>
          </button>
        ` : ""}
      </div>
    </div>
  `;

  body.querySelectorAll(".team-file-pill").forEach((pillBtn) => {
    pillBtn.addEventListener("click", () => {
      const projPath = pillBtn.getAttribute("data-project-path") || activeProjectPath;
      const filePath = pillBtn.getAttribute("data-file-path");
      switchTab("projects");
      if (filePath) {
        openProjectFile(projPath, filePath);
      }
    });
  });

  const btnCopy = body.querySelector(".btn-copy-msg");
  if (btnCopy) {
    btnCopy.addEventListener("click", () => copyToClipboard(data.response, btnCopy));
  }
  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regeneratePrompt(promptForRetry));
  }
  bindVersionSwitcher(body, turnMeta);

  const btnSaveSkill = body.querySelector(".btn-save-chat-skill");
  if (btnSaveSkill && promptForRetry) {
    btnSaveSkill.addEventListener("click", () => {
      openSkillDistillModal({
        prompt: promptForRetry,
        response: data.response || "",
        session_id: activeSessionId || "",
        project_path: activeProjectPath || "",
        sourceBtn: btnSaveSkill,
      });
    });
  }

  if (!(options && options.skipScroll) && messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
}

async function saveGeneratedImageAs(dataUrl, filename, btnEl) {
  const safeName = filename || `pai-image-${Date.now()}.png`;
  const origHtml = btnEl ? btnEl.innerHTML : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "Choose Folder...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/image/save_as`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data_url: dataUrl, filename: safeName }),
    });
    const out = await res.json().catch(() => ({}));
    if (res.ok && out.success) {
      if (typeof showToast === "function") {
        showToast(`Image saved to: ${out.saved_path}`, "success", "Saved");
      }
      if (btnEl) {
        btnEl.textContent = "Saved ✓";
        setTimeout(() => {
          btnEl.innerHTML = origHtml;
          btnEl.disabled = false;
        }, 2000);
        return;
      }
    } else if (!out.cancelled) {
      if (typeof showToast === "function") {
        showToast(out.error || "Could not save image to selected folder.", "error", "Save Failed");
      }
    }
  } catch (err) {
    if (typeof showToast === "function") {
      showToast(`Save failed: ${err.message || err}`, "error", "Save Failed");
    }
  }
  if (btnEl) {
    btnEl.innerHTML = origHtml;
    btnEl.disabled = false;
  }
}

function updateAssistantMessageImage(id, dataUrl, prompt, model, filename, options = {}) {
  const msg = (options && options.msgEl) || document.getElementById(id);
  if (!msg) return;
  const body = msg.querySelector(".msg-body");
  body.classList.remove("loading-indicator");
  const safeDataUrl = sanitizeImageDataUrl(dataUrl);
  const turnMeta = (options && options.turnMeta) || null;
  if (typeof msg.setAttribute === "function") {
    msg.setAttribute("data-raw-content", String((options && options.rawContent !== undefined) ? options.rawContent : (prompt || "")));
  }
  if (turnMeta && typeof applyTurnMetaAttributes === "function") {
    applyTurnMetaAttributes(msg, turnMeta);
  }
  const versionSwitcherHtml = typeof renderVersionSwitcherHtml === "function" ? renderVersionSwitcherHtml(turnMeta) : "";

  body.innerHTML = `
    <div class="chat-image-card">
      <div class="image-preview-wrap">
        <button type="button" class="generated-chat-image-btn" aria-label="Open full-size image: ${escapeHtml(prompt || "Generated image")}" title="Open full-size image">
          <img class="generated-chat-image" />
        </button>
      </div>
      <div class="image-actions">
        <div class="image-info">
          <span class="image-prompt-badge">"${escapeHtml(prompt)}"</span>
          <span class="image-model-badge">${SVG_ICONS.image} ${escapeHtml(model)}</span>
        </div>
        <button type="button" class="btn btn-sm btn-download-image" title="Choose Desktop or any folder to save image">
          <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"></path><polyline points="17 21 17 13 7 13 7 21"></polyline><polyline points="7 3 7 8 15 8"></polyline></svg>
          Save to Desktop / Folder...
        </button>
      </div>
      <div class="msg-footer-actions">
        ${versionSwitcherHtml}
        <button type="button" class="btn-msg-action btn-regenerate-msg" title="Re-generate image">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
          <span>Regenerate</span>
        </button>
      </div>
    </div>
  `;

  const imgEl = body.querySelector(".generated-chat-image");
  if (imgEl) {
    imgEl.alt = String(prompt || "");
    if (safeDataUrl) {
      imgEl.src = safeDataUrl;
    }
  }
  const btnOpenImg = body.querySelector(".generated-chat-image-btn");
  if (btnOpenImg) {
    if (safeDataUrl) {
      btnOpenImg.addEventListener("click", () => {
        window.open(safeDataUrl, "_blank");
      });
    } else {
      btnOpenImg.disabled = true;
    }
  }
  const btnSaveImg = body.querySelector(".btn-download-image");
  if (btnSaveImg) {
    if (safeDataUrl) {
      btnSaveImg.addEventListener("click", () => saveGeneratedImageAs(safeDataUrl, filename, btnSaveImg));
    } else {
      btnSaveImg.disabled = true;
    }
  }
  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regeneratePrompt(`/image ${prompt}`));
  }
  if (typeof bindVersionSwitcher === "function") {
    bindVersionSwitcher(body, turnMeta);
  }

  if (!(options && options.skipScroll) && messagesList) {
    messagesList.scrollTop = messagesList.scrollHeight;
  }
}

function formatFriendlyChatError(rawErr) {
  let msg = String(rawErr || "An unexpected error occurred.").trim();
  msg = msg.replace(/^(?:Error:\s*)+/i, "").replace(/^Image generation failed:\s*/i, "").trim();
  const low = msg.toLowerCase();
  if (low.includes("ggml_cuda_init") || low.includes("load_backend:") || low.includes("ram graph capacity")) {
    return "Not enough free RAM/VRAM right now to run this heavy image model locally. Try clicking the RAM button (top-right) -> 'Optimize & Free Memory Now', switch to lighter 'sd-turbo', or enable Internet for Free Cloud FLUX.";
  }
  if (low.includes("timed out") || low.includes("timeout")) {
    return "The AI model took too long to respond on this request. If running a large 27B/FLUX model, try clicking RAM -> 'Optimize & Free Memory Now' first or click Retry below.";
  }
  if (low.includes("402") || low.includes("rate-limit") || low.includes("cooldown") || low.includes("temporarily busy")) {
    return msg;
  }
  if (low.includes("offline mode") || low.includes("internet access is disabled")) {
    return "Internet is currently turned OFF (Offline Mode). Enable the Internet toggle at the top bar or switch to an installed local model.";
  }
  msg = msg.replace(/[A-Za-z]:\\Users\\[^\\\s]+/gi, "<user>");
  if (msg.length > 280) {
    msg = msg.slice(0, 277) + "...";
  }
  return msg;
}

function updateAssistantError(id, errText, promptForRetry = "") {
  const msg = document.getElementById(id);
  if (!msg) return;
  const body = msg.querySelector(".msg-body");
  body.classList.remove("loading-indicator");
  const p = promptForRetry || lastSentPrompt;
  const friendly = formatFriendlyChatError(errText);
  body.innerHTML = `
    <div class="friendly-error-card">
      <p class="error-text">${escapeHtml(friendly)}</p>
    </div>
    ${p ? `
      <div class="msg-footer-actions">
        <button type="button" class="btn-msg-action btn-regenerate-msg" title="Retry this request">
          <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><polyline points="1 20 1 14 7 14"></polyline><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg>
          <span>Retry / Regenerate</span>
        </button>
      </div>
    ` : ""}
  `;
  const btnRegen = body.querySelector(".btn-regenerate-msg");
  if (btnRegen) {
    btnRegen.addEventListener("click", () => regeneratePrompt(p));
  }
  messagesList.scrollTop = messagesList.scrollHeight;
}

// 3. Project Workspace System with Native Windows Folder Picker
function setupProjects() {
  createProjectForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = projNameInput.value.trim();
    const folderPath = projPathInput.value.trim();
    if (!name || !folderPath) return;

    try {
      const res = await fetch(`${API_BASE}/api/projects/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, path: folderPath }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Saved project "${name}"`, "success", "Workspace Added");
        projNameInput.value = "";
        projPathInput.value = "";
        await loadProjects();
        await activateProject(folderPath);
      } else {
        showToast(data.error || "Failed to save project", "error");
      }
    } catch (err) {
      showToast(`Error saving project: ${err.message}`, "error");
    }
  });

  btnBrowseProjFolder.addEventListener("click", async () => {
    const origHtml = btnBrowseProjFolder.innerHTML;
    btnBrowseProjFolder.disabled = true;
    btnBrowseProjFolder.textContent = "Browsing...";
    try {
      const initPath = projPathInput ? projPathInput.value.trim() : "";
      const picked = await openNativeFolderDialog("Select Project Workspace Folder", initPath, projPathInput);
      if (picked && picked.path) {
        const folderPath = picked.path;
        const folderName = picked.name || folderPath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace";
        projPathInput.value = folderPath;
        projNameInput.value = folderName;
        // Automatically save and activate the picked project folder immediately
        await fetch(`${API_BASE}/api/projects/save`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: folderName, path: folderPath }),
        });
        await loadProjects();
        await activateProject(folderPath);
        showToast(`Workspace activated: ${folderName}`, "success", "Active Project");
      }
    } catch (err) {
      console.error("Browse error:", err);
    } finally {
      btnBrowseProjFolder.disabled = false;
      btnBrowseProjFolder.innerHTML = origHtml;
    }
  });

  btnEmptyBrowseFolder.addEventListener("click", async () => {
    await browseAndActivateProjectFolder();
  });

  btnRefreshFiles.addEventListener("click", () => {
    if (activeProjectPath) {
      loadProjectFiles(activeProjectPath);
      showToast("Refreshed project file tree", "info");
    }
  });

  btnNewFile.addEventListener("click", async () => {
    if (!activeProjectPath) {
      showToast("Please activate a project first", "warning");
      return;
    }
    const fname = await showPaiPrompt({
      title: "Create New File",
      badge: "Workspace",
      message: "Enter a new filename inside the active workspace.",
      placeholder: "e.g. index.html or utils.js",
      confirmText: "Create File",
      cancelText: "Cancel",
    });
    if (fname && fname.trim()) {
      currentOpenFile = fname.trim();
      currentOpenFilename.textContent = currentOpenFile;
      codeEditorTextarea.value = "";
      codeEditorTextarea.removeAttribute("readonly");
      btnSaveFile.removeAttribute("disabled");
      codeEditorTextarea.focus();
    }
  });

  btnSaveFile.addEventListener("click", async () => {
    if (!activeProjectPath || !currentOpenFile) return;
    const content = codeEditorTextarea.value;
    try {
      const res = await fetch(`${API_BASE}/api/projects/file/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          path: activeProjectPath,
          file: currentOpenFile,
          content: content,
        }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Saved file "${currentOpenFile}" successfully!`, "success", "File Saved");
        loadProjectFiles(activeProjectPath);
      } else {
        showToast(data.error || "Failed to save file", "error");
      }
    } catch (err) {
      showToast(`Save error: ${err.message}`, "error");
    }
  });
}

async function openNativeFolderDialog(dialogTitle = "Select Project Workspace Folder", initialPath = "", manualInputEl = null) {
  try {
    const res = await fetch(`${API_BASE}/api/utils/select_folder`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: dialogTitle, initial_path: initialPath }),
    });
    const data = await res.json();
    if (data.success && data.path) {
      return data;
    }
    if (data && data.error_code === "dialog_unavailable") {
      showToast(
        data.error || "Native folder picker is unavailable on this host. Please enter the folder path manually.",
        "warning",
        "Manual Path Entry"
      );
      if (manualInputEl && typeof manualInputEl.focus === "function") {
        manualInputEl.focus();
        if (typeof manualInputEl.select === "function") manualInputEl.select();
      }
      return null;
    }
  } catch (err) {
    console.error("Folder dialog error:", err);
  }
  return null;
}

async function openNativeFileDialog(dialogTitle = "Select Local GGUF Model", initialPath = "") {
  try {
    const res = await fetch(`${API_BASE}/api/utils/select_file`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: dialogTitle, initial_path: initialPath }),
    });
    const data = await res.json();
    if (data.success && data.path) {
      return data;
    }
  } catch (err) {
    console.error("File dialog error:", err);
  }
  return null;
}

function normalizePath(p) {
  if (!p || typeof p !== "string") return "";
  let norm = p.trim().replace(/\\/g, "/").replace(/\/+$/, "");
  if (/^[a-zA-Z]:/.test(norm)) {
    norm = norm[0].toUpperCase() + norm.slice(1);
  }
  return norm;
}

function pathsMatch(p1, p2) {
  if (!p1 && !p2) return true;
  if (!p1 || !p2) return false;
  return normalizePath(p1).toLowerCase() === normalizePath(p2).toLowerCase();
}

async function browseAndActivateProjectFolder() {
  try {
    const picked = await openNativeFolderDialog("Select Project Workspace Folder", activeProjectPath || "");
    if (picked && picked.path) {
      const folderPath = picked.path;
      const folderName = picked.name || folderPath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace";
      const saveRes = await fetch(`${API_BASE}/api/projects/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: folderName, path: folderPath }),
      });
      const saveData = await saveRes.json();
      const targetPath = (saveData && saveData.project && saveData.project.path) ? saveData.project.path : folderPath;
      await activateProject(targetPath);
      return true;
    }
  } catch (e) {
    console.error("Browse & activate error:", e);
  }
  return false;
}

async function loadProjects() {
  try {
    const res = await fetch(`${API_BASE}/api/projects`);
    const data = await res.json();
    if (data && (data.success || Array.isArray(data.projects))) {
      projectsData = data;
      activeProjectPath = data.active_project || "";
      const activeObj = (data.projects || []).find(p => pathsMatch(p.path, activeProjectPath));
      activeProjectName = activeObj ? activeObj.name : (activeProjectPath ? activeProjectPath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace" : "");

      renderProjectsList(data.projects || [], activeProjectPath);
      populateHeaderProjectDropdown(data.projects || [], activeProjectPath);
      updateActiveProjectUI();

      if (activeProjectPath) {
        loadProjectFiles(activeProjectPath);
      }
    }
  } catch (err) {
    console.error("Failed to load projects:", err);
  }
}

function populateHeaderProjectDropdown(projects, activePath) {
  headerProjectSelect.innerHTML = `<option value="">No Active Project (Global)</option>`;
  let matchedIndex = -1;

  const projList = Array.isArray(projects) ? projects : [];

  projList.forEach((p, idx) => {
    const opt = document.createElement("option");
    opt.value = p.path;
    // Show folder name clearly
    opt.textContent = p.name;
    opt.title = `${p.name} (${p.path})`;
    if (activePath && pathsMatch(p.path, activePath)) {
      opt.selected = true;
      matchedIndex = idx + 1; // 1-based index (0 is No Active Project)
    }
    headerProjectSelect.appendChild(opt);
  });

  // If activePath is set, but not in projList, add it dynamically!
  if (activePath && matchedIndex < 0) {
    const opt = document.createElement("option");
    opt.value = activePath;
    const folderName = activePath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace";
    opt.textContent = folderName;
    opt.title = `${folderName} (${activePath})`;
    opt.selected = true;
    headerProjectSelect.appendChild(opt);
    matchedIndex = headerProjectSelect.options.length - 1;
  }

  const addOpt = document.createElement("option");
  addOpt.value = "__NEW_PROJECT__";
  addOpt.textContent = "+ Add / Open Project Folder...";
  headerProjectSelect.appendChild(addOpt);

  if (activePath && matchedIndex > 0) {
    headerProjectSelect.selectedIndex = matchedIndex;
    const activeObj = projList.find(p => pathsMatch(p.path, activePath));
    const displayName = activeObj ? activeObj.name : activePath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace";
    headerProjectSelect.title = `Active Project: ${displayName} (${activePath})`;
  } else {
    headerProjectSelect.selectedIndex = 0;
    headerProjectSelect.title = "No Active Project (Global)";
  }
}

function renderProjectsList(projects, activePath) {
  savedProjectsCount.textContent = (projects || []).length;
  if (!projects || projects.length === 0) {
    projectsListContainer.innerHTML = `<div class="text-muted text-sm" style="padding: 10px;">No projects saved yet. Create one above or click Browse.</div>`;
    return;
  }

  projectsListContainer.innerHTML = "";
  projects.forEach((p) => {
    const isActive = pathsMatch(p.path, activePath);
    const card = document.createElement("div");
    card.className = `project-card ${isActive ? "active" : ""}`;
    card.innerHTML = `
      <div class="project-card-header">
        <span class="project-card-name">${escapeHtml(p.name)}</span>
        ${isActive ? `<span class="project-card-badge">ACTIVE</span>` : ""}
      </div>
      <div class="project-card-path" title="${escapeHtml(p.path)}">${escapeHtml(p.path)}</div>
      <div class="project-card-actions">
        ${!isActive ? `<button type="button" class="btn btn-secondary btn-sm btn-activate-proj" data-path="${escapeHtml(p.path)}">Set Active</button>` : ""}
        ${renderAccessibleIconButtonHtml({
          label: `Delete project ${p.name || p.path || ""}`.trim(),
          title: "Delete project",
          className: "btn btn-secondary btn-sm btn-del-proj",
          attrs: { "data-path": p.path },
          iconText: "&times;",
        })}
      </div>
    `;

    const actBtn = card.querySelector(".btn-activate-proj");
    if (actBtn) {
      actBtn.addEventListener("click", () => activateProject(p.path));
    }
    const delBtn = card.querySelector(".btn-del-proj");
    if (delBtn) {
      delBtn.addEventListener("click", () => deleteProject(p.path));
    }

    projectsListContainer.appendChild(card);
  });
}

async function activateProject(folderPath) {
  try {
    const res = await fetch(`${API_BASE}/api/projects/set_active`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: folderPath }),
    });
    const data = await res.json();
    if (data && (data.success || data.active_project !== undefined)) {
      activeProjectPath = data.active_project !== undefined ? data.active_project : folderPath;
      
      // Refresh projects list to keep all components completely synchronized
      try {
        const listRes = await fetch(`${API_BASE}/api/projects`);
        const listData = await listRes.json();
        if (listData && (listData.success || Array.isArray(listData.projects))) {
          projectsData = listData;
        }
      } catch (_) {}
      
      const projObj = (projectsData.projects || []).find(p => pathsMatch(p.path, activeProjectPath));
      activeProjectName = projObj ? projObj.name : (activeProjectPath ? activeProjectPath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace" : "");

      updateActiveProjectUI();
      renderProjectsList(projectsData.projects || [], activeProjectPath);
      populateHeaderProjectDropdown(projectsData.projects || [], activeProjectPath);

      if (activeProjectPath) {
        showToast(`Workspace set to: ${activeProjectName}`, "success", "Active Project");
        loadProjectFiles(activeProjectPath);
      }
      invalidateSkillsCache();
      if (!activeProjectPath) {
        showToast("Switched to Global mode (no active project)", "info");
        fileTreeContainer.innerHTML = `
          <div class="file-tree-empty">
            <p class="text-muted mb-3">No active project workspace selected.</p>
            <button type="button" class="btn btn-primary btn-sm" id="btn-empty-browse-folder-2">
              ${SVG_ICONS.folder} <span>Select Project Folder</span>
            </button>
          </div>
        `;
        document.getElementById("btn-empty-browse-folder-2")?.addEventListener("click", browseAndActivateProjectFolder);
        codeEditorTextarea.value = "";
        codeEditorTextarea.setAttribute("readonly", "true");
        btnSaveFile.setAttribute("disabled", "true");
        currentOpenFilename.textContent = "Select a file to view or edit";
      }
    }
  } catch (err) {
    showToast(`Failed to activate project: ${err.message}`, "error");
  }
}

// =============================================================================
// Centralized TrustStateStore & Security & Verification Drawer Controller
// =============================================================================
const TrustStateStore = {
  pendingActions: new Map(),
  resolvedActions: new Map(),
  recentResolved: [],
  mcpServers: [],
  updateVerification: null,
  inFlightActions: new Set(),
  drawerOpen: false,
  highlightedActionId: null,
  highlightedMcpServer: null,
  _initialized: false,

  isPending(actionId) {
    return this.pendingActions.has(String(actionId || ""));
  },

  getResolved(actionId) {
    return this.resolvedActions.get(String(actionId || "")) || null;
  },

  setDrawerOpen(open, opts = {}) {
    this.drawerOpen = !!open;
    if (opts.highlightActionId) this.highlightedActionId = opts.highlightActionId;
    if (opts.highlightMcpServer) this.highlightedMcpServer = opts.highlightMcpServer;
    const drawer = document.getElementById("security-verification-drawer");
    const toggleBtn = document.getElementById("security-drawer-toggle");
    if (drawer) {
      drawer.classList.toggle("collapsed", !this.drawerOpen);
    }
    if (toggleBtn) {
      toggleBtn.classList.toggle("active", this.drawerOpen);
      toggleBtn.setAttribute("aria-expanded", String(this.drawerOpen));
    }
    this.renderDrawer();
    if (this.drawerOpen && opts.highlightMcpServer) {
      const mcpSec = document.getElementById("sd-mcp-section");
      if (mcpSec) mcpSec.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else if (this.drawerOpen && opts.highlightActionId) {
      const pendSec = document.getElementById("sd-pending-section");
      if (pendSec) pendSec.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  },

  openDrawer(opts = {}) {
    this.setDrawerOpen(true, opts);
  },

  toggleDrawer() {
    this.setDrawerOpen(!this.drawerOpen);
  },

  upsertPendingAction(action, opts = {}) {
    if (!action || !action.action_id) return;
    const id = String(action.action_id);
    if (this.resolvedActions.has(id)) {
      this.syncInlineStatusStrips();
      return;
    }
    const enriched = {
      ...action,
      safety_note: action.safety_note || action.safetyNote || (
        action.kind === "terminal_command"
          ? "Mutating command can overwrite local artifacts and run package scripts."
          : action.kind === "github_action"
            ? "GitHub mutation modifies remote repository state using your vaulted PAT."
            : "Mutating workstation action requires explicit user approval."
      ),
    };
    this.pendingActions.set(id, enriched);
    if (opts.autoOpen) {
      this.setDrawerOpen(true, { highlightActionId: id });
    } else {
      this.renderDrawer();
    }
    this.syncInlineStatusStrips();
  },

  async syncFromServer() {
    try {
      const res = await fetch(`${API_BASE}/api/security/status`);
      if (!res.ok) return null;
      const data = await res.json();
      if (!data || !data.success) return null;

      this.pendingActions.clear();
      (Array.isArray(data.pending_actions) ? data.pending_actions : []).forEach((item) => {
        if (item && item.action_id) {
          this.pendingActions.set(String(item.action_id), item);
        }
      });

      this.resolvedActions.clear();
      const resMap = data.resolved_actions && typeof data.resolved_actions === "object" ? data.resolved_actions : {};
      Object.entries(resMap).forEach(([k, v]) => {
        if (k && v) this.resolvedActions.set(String(k), v);
      });
      this.recentResolved = Array.isArray(data.recent_resolved) ? data.recent_resolved : [];
      if (Array.isArray(data.mcp_servers)) {
        this.mcpServers = data.mcp_servers;
      }
      if (data.update_verification) {
        this.updateVerification = data.update_verification;
      }

      this.renderDrawer();
      this.syncInlineStatusStrips();
      renderUpdateVerificationUI(this.updateVerification);
      return data;
    } catch (err) {
      console.warn("TrustStateStore syncFromServer failed:", err);
      return null;
    }
  },

  async submitHitlDecision(actionId, approved, decisionOpts = {}) {
    const id = String(actionId || "");
    if (!id || this.inFlightActions.has(id)) return null;
    this.inFlightActions.add(id);
    this.renderDrawer();

    try {
      const res = await fetch(`${API_BASE}/api/desktop/confirm_action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action_id: id,
          approved: !!approved,
          confirm: !!approved,
          session_allow: !!decisionOpts.session_allow,
          custom_command: decisionOpts.custom_command || "",
        }),
      });
      const resp = await res.json();
      if (resp.status === "restaged" && resp.pending_confirmation && resp.pending_confirmation.action_id) {
        const restaged = resp.pending_confirmation;
        this.pendingActions.delete(id);
        this.upsertPendingAction(restaged, { autoOpen: true });
        showToast(resp.summary || "Re-staged custom command for review.", "info", "Review Required");
        return resp;
      }
      if (resp.session_allowed_prefix) {
        showToast(`Allowed "${resp.session_allowed_prefix}" for this project session.`, "success", "Session Permission");
      }

      const prev = this.pendingActions.get(id) || {};
      this.pendingActions.delete(id);
      const resolution = resp.resolution || {
        action_id: id,
        kind: prev.kind || "desktop_action",
        app: prev.app || "Desktop Action",
        command: (prev.spec && prev.spec.command) || "",
        step_description: prev.step_description || "",
        approved: !!approved,
        status: resp.status || (approved ? (resp.success ? "completed" : "failed") : "cancelled"),
        summary: resp.summary || resp.error || (approved ? "Completed." : "Action cancelled by user."),
        resolved_at: Date.now() / 1000,
      };
      this.resolvedActions.set(id, resolution);
      this.recentResolved = [resolution, ...this.recentResolved.filter((r) => String(r.action_id) !== id)].slice(0, 25);

      this.renderActionResultInChat(id, resp);
      this.syncInlineStatusStrips();
      this.renderDrawer();
      return resp;
    } catch (err) {
      showToast(`Security action failed: ${err.message}`, "error");
      return { success: false, error: err.message };
    } finally {
      this.inFlightActions.delete(id);
      this.renderDrawer();
    }
  },

  renderActionResultInChat(actionId, resp) {
    const safeId = CSS && CSS.escape ? CSS.escape(actionId) : actionId.replace(/"/g, '\\"');
    const resultSlots = document.querySelectorAll(`.security-status-result[data-action-result-id="${safeId}"]`);
    resultSlots.forEach((slot) => {
      if (resp.visual_data) {
        slot.innerHTML = renderRichVisualCard(resp.visual_data);
        wireDevServerStopButtons(slot);
        const vd = resp.visual_data;
        if (vd.kind === "terminal_dev_server") {
          if (vd.url) {
            const safeLink = sanitizeUrl(vd.url);
            const prevInfo = vd.preview && vd.preview.ok ? ` (HTTP ${vd.preview.status_code} · ${escapeHtml(vd.preview.title || "Ready")})` : "";
            const noteDiv = document.createElement("div");
            noteDiv.className = "text-xs mt-2";
            noteDiv.innerHTML = `<strong>Running Link:</strong> <a href="${escapeHtml(safeLink)}" target="_blank" rel="noopener noreferrer">${escapeHtml(vd.url)}</a>${prevInfo}`;
            slot.appendChild(noteDiv);
          } else if (vd.server_id) {
            setTimeout(() => {
              const chkBtn = slot.querySelector(".btn-refresh-dev-preview");
              if (chkBtn) chkBtn.click();
            }, 1600);
          }
        }
      } else if (resp.markdown) {
        slot.innerHTML = formatMarkdown(resp.markdown);
      } else if (resp.summary || resp.error) {
        slot.textContent = resp.summary || resp.error;
      }
    });
  },

  syncInlineStatusStrips() {
    document.querySelectorAll(".security-status-strip[data-action-id]").forEach((strip) => {
      const id = strip.getAttribute("data-action-id") || "";
      const textEl = strip.querySelector(".security-status-strip-text");
      const dotEl = strip.querySelector(".sd-indicator-dot");
      const linkEl = strip.querySelector(".security-status-strip-link");
      const resolved = this.resolvedActions.get(id);
      const pending = this.pendingActions.get(id);

      strip.classList.remove("pending", "resolved", "cancelled", "failed");
      if (dotEl) dotEl.classList.remove("amber");

      if (resolved) {
        const cls = resolved.status === "cancelled" ? "cancelled" : (resolved.status === "failed" ? "failed" : "resolved");
        strip.classList.add(cls);
        if (textEl) {
          const prefix = resolved.status === "cancelled" ? "Declined" : (resolved.status === "failed" ? "Failed" : "Approved & executed");
          textEl.textContent = `${prefix}: ${resolved.summary || resolved.command || resolved.step_description || "Resolved"}`;
        }
        if (linkEl) linkEl.textContent = "View Log";
      } else if (pending) {
        strip.classList.add("pending");
        if (dotEl) dotEl.classList.add("amber");
        if (textEl) {
          textEl.textContent = pending.kind === "terminal_command"
            ? "Terminal command awaiting approval in Security Drawer"
            : `${pending.app || "Action"} awaiting approval in Security Drawer`;
        }
        if (linkEl) linkEl.textContent = "Inspect";
      } else {
        strip.classList.add("resolved");
        if (textEl) textEl.textContent = "Action resolved (read-only history)";
        if (linkEl) linkEl.textContent = "View Log";
      }
    });
  },

  async toggleMcpPolicy(serverName, patch) {
    const srv = this.mcpServers.find((s) => s.name === serverName);
    if (!srv) return;
    const nextEnabled = "enabled" in patch ? !!patch.enabled : !!srv.enabled;
    const nextReadOnly = "read_only" in patch ? !!patch.read_only : !!srv.read_only;
    const nextLockdown = "lockdown_mode" in patch ? !!patch.lockdown_mode : !!srv.lockdown_mode;

    const changes = [];
    if ("enabled" in patch) changes.push(`Enabled -> ${nextEnabled ? "ON" : "OFF"}`);
    if ("read_only" in patch) changes.push(`Read-Only -> ${nextReadOnly ? "ON" : "OFF"}`);
    if ("lockdown_mode" in patch) changes.push(`Lockdown -> ${nextLockdown ? "ON" : "OFF"}`);

    const safetyWarnings = [];
    if (!nextReadOnly && nextEnabled) {
      safetyWarnings.push("Disabling Read-Only permits mutating MCP tool calls subject to ToolFirewall checks.");
    }
    if (!nextLockdown && nextEnabled) {
      safetyWarnings.push("Disabling Lockdown relaxes strict MCP containment restrictions for this server.");
    }
    if (safetyWarnings.length === 0) {
      safetyWarnings.push("Policy changes persist to mcp_servers.json and enforce confirm: true server-side.");
    }

    const ok = await showPaiConfirm({
      title: `Update MCP Policy: ${serverName}`,
      badge: "MCP Policy",
      badgeTone: (!nextReadOnly || !nextLockdown) ? "warn" : "info",
      message: `Apply policy change (${changes.join(", ")}) for MCP server "${serverName}"?`,
      safety: safetyWarnings.join(" "),
      confirmText: "Save Policy Change",
      cancelText: "Cancel",
      securityScoped: true,
    });
    if (!ok) {
      this.renderMcpPolicyMatrix();
      return;
    }

    try {
      const res = await fetch(`${API_BASE}/api/mcp/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: serverName,
          enabled: nextEnabled,
          read_only: nextReadOnly,
          lockdown_mode: nextLockdown,
          confirm: true,
        }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Updated MCP policy for "${serverName}" (${changes.join(", ")})`, "success", "MCP Policy Saved");
        await loadMcpServers();
        await this.syncFromServer();
      } else {
        showToast(`Failed to update MCP policy: ${data.error || "Forbidden"}`, "error");
        this.renderMcpPolicyMatrix();
      }
    } catch (err) {
      showToast(`Failed to update MCP policy: ${err.message}`, "error");
      this.renderMcpPolicyMatrix();
    }
  },

  renderDrawer() {
    const pendingArr = Array.from(this.pendingActions.values());
    const pendingCount = pendingArr.length;

    const toggleBtn = document.getElementById("security-drawer-toggle");
    const countBadge = document.getElementById("security-drawer-count");
    const sdPendingCount = document.getElementById("sd-pending-count");
    const sdPendingDot = document.getElementById("sd-pending-dot");
    const sdPendingList = document.getElementById("sd-pending-list");
    const sdResolvedWrap = document.getElementById("sd-resolved-wrap");
    const sdResolvedList = document.getElementById("sd-resolved-list");

    if (toggleBtn) toggleBtn.classList.toggle("has-pending", pendingCount > 0);
    if (countBadge) {
      countBadge.textContent = String(pendingCount);
      countBadge.classList.toggle("hidden", pendingCount === 0);
    }
    if (sdPendingCount) sdPendingCount.textContent = String(pendingCount);
    if (sdPendingDot) sdPendingDot.classList.toggle("hidden", pendingCount === 0);

    if (sdPendingList) {
      sdPendingList.innerHTML = "";
      if (pendingCount === 0) {
        const empty = document.createElement("div");
        empty.className = "sd-empty-state";
        empty.textContent = "No pending approvals. Mutating terminal commands, desktop actions, and MCP tool executions appear here.";
        sdPendingList.appendChild(empty);
      } else {
        pendingArr.forEach((item) => {
          const id = String(item.action_id);
          const spec = item.spec || {};
          const cmdText = spec.command || item.step_description || "Review action payload";
          const safetyText = item.safety_note || item.safetyNote || "Mutating action requires explicit confirmation.";
          const busy = this.inFlightActions.has(id);
          const isTerminal = item.kind === "terminal_command";
          const prefix = spec.prefix || String(cmdText).trim().split(/\s+/)[0] || "command";

          const card = document.createElement("div");
          card.className = `sd-approval-card${this.highlightedActionId === id ? " highlighted" : ""}`;
          card.setAttribute("data-action-id", id);

          const meta = document.createElement("div");
          meta.className = "sd-approval-meta";
          const appSpan = document.createElement("span");
          appSpan.textContent = item.app || (isTerminal ? "Terminal Command" : "Desktop Action");
          const kindSpan = document.createElement("span");
          kindSpan.textContent = isTerminal ? (spec.shell || "shell").toUpperCase() : String(item.kind || "HITL").toUpperCase();
          meta.appendChild(appSpan);
          meta.appendChild(kindSpan);

          const cmdBox = document.createElement("div");
          cmdBox.className = "sd-approval-cmd";
          cmdBox.textContent = cmdText;

          const warnBox = document.createElement("div");
          warnBox.className = "sd-safety-warning";
          const warnStrong = document.createElement("strong");
          warnStrong.textContent = "Safety Warning: ";
          warnBox.appendChild(warnStrong);
          warnBox.appendChild(document.createTextNode(safetyText));

          const actionsRow = document.createElement("div");
          actionsRow.className = "sd-approval-actions";

          const btnApprove = document.createElement("button");
          btnApprove.type = "button";
          btnApprove.className = "sd-btn-approve";
          btnApprove.disabled = busy;
          btnApprove.textContent = busy ? "Executing..." : "Approve & Execute";
          btnApprove.addEventListener("click", () => this.submitHitlDecision(id, true, {}));

          const btnDecline = document.createElement("button");
          btnDecline.type = "button";
          btnDecline.className = "sd-btn-decline";
          btnDecline.disabled = busy;
          btnDecline.textContent = "Decline";
          btnDecline.addEventListener("click", () => this.submitHitlDecision(id, false, {}));

          actionsRow.appendChild(btnApprove);
          actionsRow.appendChild(btnDecline);

          card.appendChild(meta);
          card.appendChild(cmdBox);
          card.appendChild(warnBox);
          card.appendChild(actionsRow);

          if (isTerminal) {
            const btnSession = document.createElement("button");
            btnSession.type = "button";
            btnSession.className = "sd-btn-session";
            btnSession.disabled = busy;
            btnSession.textContent = `Allow "${prefix}" for Project Session`;
            btnSession.addEventListener("click", () => this.submitHitlDecision(id, true, { session_allow: true }));
            card.appendChild(btnSession);
          }

          sdPendingList.appendChild(card);
        });
      }
    }

    if (sdResolvedWrap && sdResolvedList) {
      const recent = this.recentResolved.slice(0, 6);
      sdResolvedWrap.classList.toggle("hidden", recent.length === 0);
      sdResolvedList.innerHTML = "";
      recent.forEach((rec) => {
        const row = document.createElement("div");
        row.className = "sd-resolved-item";
        const cmdEl = document.createElement("span");
        cmdEl.className = "sd-resolved-cmd";
        cmdEl.textContent = rec.command || rec.step_description || rec.action_id;
        cmdEl.title = rec.summary || cmdEl.textContent;
        const badgeEl = document.createElement("span");
        const st = rec.status === "cancelled" ? "cancelled" : (rec.status === "failed" ? "failed" : "completed");
        badgeEl.className = `sd-resolved-badge ${st}`;
        badgeEl.textContent = st === "cancelled" ? "Declined" : (st === "failed" ? "Failed" : "Approved");
        row.appendChild(cmdEl);
        row.appendChild(badgeEl);
        sdResolvedList.appendChild(row);
      });
    }

    this.renderMcpPolicyMatrix();
  },

  renderMcpPolicyMatrix() {
    const tbody = document.getElementById("sd-mcp-matrix-body");
    if (!tbody) return;
    tbody.innerHTML = "";
    const servers = Array.isArray(this.mcpServers) ? this.mcpServers : [];
    if (servers.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "sd-mcp-empty";
      td.textContent = "No MCP servers configured.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    servers.forEach((srv) => {
      const tr = document.createElement("tr");
      tr.setAttribute("data-mcp-server", srv.name || "");
      if (this.highlightedMcpServer && this.highlightedMcpServer === srv.name) {
        tr.classList.add("sd-mcp-row-highlight");
      }

      const nameTd = document.createElement("td");
      nameTd.className = "sd-mcp-server-name";
      nameTd.textContent = srv.name || "unnamed";
      nameTd.title = srv.name || "";
      tr.appendChild(nameTd);

      const cols = [
        { key: "enabled", checked: !!srv.enabled, label: `Enable ${srv.name}` },
        { key: "read_only", checked: !!srv.read_only, label: `Read-Only ${srv.name}` },
        { key: "lockdown_mode", checked: !!srv.lockdown_mode, label: `Lockdown ${srv.name}` },
      ];
      cols.forEach((col) => {
        const td = document.createElement("td");
        td.className = "sd-col-center";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "sd-switch";
        btn.setAttribute("role", "switch");
        btn.setAttribute("aria-checked", String(col.checked));
        btn.setAttribute("aria-label", col.label);
        btn.setAttribute("data-server", srv.name || "");
        btn.setAttribute("data-flag", col.key);
        const knob = document.createElement("span");
        knob.className = "sd-switch-knob";
        btn.appendChild(knob);
        btn.addEventListener("click", () => {
          this.toggleMcpPolicy(srv.name, { [col.key]: !col.checked });
        });
        td.appendChild(btn);
        tr.appendChild(td);
      });

      tbody.appendChild(tr);
    });
  },
};

function renderUpdateVerificationUI(updateData) {
  if (!updateData) return;
  const verif = updateData.verification || updateData;
  const sig = verif.signature || { status: "pending", label: "Not Checked" };
  const dig = verif.digest || { status: "pending", label: "Not Checked" };
  const root = verif.trust_root || { status: "ready", label: "Local Key Ready" };
  const targetVer = updateData.target_version || updateData.latest_version || updateData.current_version || window.__pai_active_version || "";

  const applyTone = (el, status, label) => {
    if (!el) return;
    el.textContent = label || "Not Checked";
    el.classList.remove("ok", "warn", "err", "muted");
    if (status === "verified") el.classList.add("ok");
    else if (status === "not_present" || status === "simulated") el.classList.add("warn");
    else if (status === "failed" || status === "missing") el.classList.add("err");
    else el.classList.add("muted");
  };

  const verLabelEl = document.getElementById("sd-update-version-label");
  if (verLabelEl && targetVer) {
    verLabelEl.textContent = String(targetVer).startsWith("v") ? String(targetVer) : `v${targetVer}`;
  }

  applyTone(document.getElementById("sd-verif-signature"), sig.status, sig.label);
  applyTone(document.getElementById("sd-verif-digest"), dig.status, dig.label);
  applyTone(document.getElementById("sd-verif-trust-root"), root.status, root.label);

  applyTone(document.getElementById("modal-verif-signature"), sig.status, sig.label);
  applyTone(document.getElementById("modal-verif-digest"), dig.status, dig.label);
  applyTone(document.getElementById("modal-verif-trust-root"), root.status, root.label);

  const modalBadge = document.getElementById("modal-security-badge") || document.getElementById("modal-update-security-badge");
  if (modalBadge) {
    modalBadge.classList.remove("badge-success", "badge-warn", "badge-danger", "badge-info");
    if (sig.status === "verified") {
      modalBadge.textContent = "Ed25519 Signed & Verified";
      modalBadge.classList.add("badge-success");
    } else if (sig.status === "simulated") {
      modalBadge.textContent = "Simulated Build (Dev Test)";
      modalBadge.classList.add("badge-warn");
    } else if (sig.status === "not_present" && dig.status === "verified") {
      modalBadge.textContent = "SHA-256 Verified (Unsigned)";
      modalBadge.classList.add("badge-warn");
    } else if (sig.status === "failed" || dig.status === "failed") {
      modalBadge.textContent = "Verification Failed";
      modalBadge.classList.add("badge-danger");
    } else {
      modalBadge.textContent = "Pending Download Verification";
      modalBadge.classList.add("badge-info");
    }
  }

  const readySub = document.getElementById("update-ready-desc") || document.getElementById("update-ready-sub");
  if (readySub && updateData.status === "ready") {
    if (sig.status === "verified") {
      readySub.textContent = "Ed25519 signature and SHA-256 digest verified against trust.json. Restart HUGUR Studio to apply.";
    } else if (sig.status === "simulated") {
      readySub.textContent = "Simulated developer update staged (no cryptographic signature checked). Restart to test flow.";
    } else {
      readySub.textContent = "SHA-256 digest verified (unsigned GitHub release archive — no manifest.sig). Restart HUGUR Studio to apply.";
    }
  }
}

function initSecurityDrawer() {
  if (TrustStateStore._initialized) return;
  TrustStateStore._initialized = true;

  const toggleBtn = document.getElementById("security-drawer-toggle");
  const closeBtn = document.getElementById("btn-close-security-drawer");
  const modePill = document.getElementById("sd-mode-pill");

  const updateResponsiveMode = () => {
    const isNarrow = window.innerWidth <= 1320;
    if (modePill) modePill.textContent = isNarrow ? "OVERLAY" : "DOCKED";
  };
  updateResponsiveMode();
  window.addEventListener("resize", updateResponsiveMode);

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      TrustStateStore.toggleDrawer();
      if (TrustStateStore.drawerOpen) {
        TrustStateStore.syncFromServer();
      }
    });
  }
  if (closeBtn) {
    closeBtn.addEventListener("click", () => TrustStateStore.setDrawerOpen(false));
  }

  // Collapse cleanly on <= 1280px viewports by default; open on wide screens if pending actions exist
  TrustStateStore.setDrawerOpen(false);
}

let _paiModalActiveClose = null;

function showPaiModal(options = {}) {
  const modal = document.getElementById("pai-dialog-modal");
  if (!modal) {
    return Promise.resolve(options.mode === "prompt" ? null : false);
  }

  if (typeof _paiModalActiveClose === "function") {
    _paiModalActiveClose(options.mode === "prompt" ? null : false);
  }

  const titleEl = document.getElementById("pai-dialog-title");
  const badgeEl = document.getElementById("pai-dialog-badge");
  const msgEl = document.getElementById("pai-dialog-message");
  const safetyEl = document.getElementById("pai-dialog-safety");
  const codeEl = document.getElementById("pai-dialog-code");
  const inputWrapEl = document.getElementById("pai-dialog-input-wrap");
  const inputEl = document.getElementById("pai-dialog-input");
  const copyBtn = document.getElementById("pai-dialog-copy");
  const cancelBtn = document.getElementById("pai-dialog-cancel");
  const confirmBtn = document.getElementById("pai-dialog-confirm");
  const closeBtn = document.getElementById("pai-dialog-close");

  const mode = options.mode || "confirm";
  const previousFocus = document.activeElement;

  if (titleEl) titleEl.textContent = options.title || "HUGUR Studio";

  if (badgeEl) {
    badgeEl.classList.remove("hidden", "badge-danger", "badge-warn");
    if (options.badge) {
      badgeEl.textContent = options.badge;
      if (options.badgeTone === "danger") badgeEl.classList.add("badge-danger");
      else if (options.badgeTone === "warn") badgeEl.classList.add("badge-warn");
    } else {
      badgeEl.textContent = "";
      badgeEl.classList.add("hidden");
    }
  }

  if (msgEl) {
    if (options.message) {
      msgEl.textContent = options.message;
      msgEl.classList.remove("hidden");
      modal.setAttribute("aria-describedby", "pai-dialog-message");
    } else {
      msgEl.textContent = "";
      msgEl.classList.add("hidden");
      modal.removeAttribute("aria-describedby");
    }
  }

  if (safetyEl) {
    const resolvedSafetyText = String(options.safety || options.safetyNote || "").trim();
    const secBadges = new Set(["toolbroker", "toolfirewall", "mcp", "mcp policy", "security", "hitl", "terminal"]);
    const isSecurityPrompt = !!(
      options.securityScoped ||
      options.badgeTone === "warn" ||
      options.badgeTone === "danger" ||
      (options.badge && secBadges.has(String(options.badge).toLowerCase()))
    );
    const finalSafetyText = resolvedSafetyText || (
      isSecurityPrompt ? "Security-scoped action requires explicit confirmation before execution." : ""
    );
    if (finalSafetyText) {
      safetyEl.textContent = finalSafetyText;
      safetyEl.classList.remove("hidden");
    } else {
      safetyEl.textContent = "";
      safetyEl.classList.add("hidden");
    }
  }

  if (codeEl) {
    if (options.code) {
      codeEl.textContent = options.code;
      codeEl.classList.remove("hidden");
    } else {
      codeEl.textContent = "";
      codeEl.classList.add("hidden");
    }
  }

  if (copyBtn) {
    if (options.code) {
      copyBtn.textContent = "Copy";
      copyBtn.classList.remove("hidden");
    } else {
      copyBtn.classList.add("hidden");
    }
  }

  if (inputWrapEl && inputEl) {
    if (mode === "prompt") {
      inputEl.value = options.defaultValue || "";
      inputEl.placeholder = options.placeholder || "";
      inputWrapEl.classList.remove("hidden");
    } else {
      inputEl.value = "";
      inputWrapEl.classList.add("hidden");
    }
  }

  if (cancelBtn) {
    cancelBtn.textContent = options.cancelText || "Cancel";
    if (mode === "alert") {
      cancelBtn.classList.add("hidden");
    } else {
      cancelBtn.classList.remove("hidden");
    }
  }

  if (confirmBtn) {
    confirmBtn.textContent = options.confirmText || (mode === "alert" ? "OK" : "Confirm");
    confirmBtn.classList.remove("btn-danger-solid");
    if (options.danger) {
      confirmBtn.classList.add("btn-danger-solid");
    }
  }

  const isAlertDialog = Boolean(options.danger || options.badgeTone === "danger" || options.badgeTone === "warn");
  modal.setAttribute("role", isAlertDialog ? "alertdialog" : "dialog");
  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;

    const cleanup = (result) => {
      if (settled) return;
      settled = true;
      _paiModalActiveClose = null;
      modal.classList.add("hidden");
      modal.setAttribute("role", "dialog");
      modal.removeEventListener("click", onBackdropClick);
      confirmBtn?.removeEventListener("click", onConfirm);
      cancelBtn?.removeEventListener("click", onCancel);
      closeBtn?.removeEventListener("click", onCancel);
      copyBtn?.removeEventListener("click", onCopy);
      inputEl?.removeEventListener("keydown", onInputKeyDown);
      if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
        try { previousFocus.focus(); } catch (_) {}
      } else if (document.body && typeof document.body.focus === "function") {
        try { document.body.focus(); } catch (_) {}
      }
      resolve(result);
    };

    _paiModalActiveClose = cleanup;

    const onConfirm = () => {
      if (mode === "prompt") {
        cleanup(inputEl ? inputEl.value : "");
      } else {
        cleanup(true);
      }
    };

    const onCancel = () => {
      cleanup(mode === "prompt" ? null : false);
    };

    const onCopy = async () => {
      if (!options.code || !copyBtn) return;
      try {
        await navigator.clipboard.writeText(options.code);
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
          if (!settled) copyBtn.textContent = "Copy";
        }, 1600);
      } catch (_) {
        copyBtn.textContent = "Copy failed";
      }
    };

    const onBackdropClick = (e) => {
      if (e.target === modal) {
        onCancel();
      }
    };

    const onInputKeyDown = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        onConfirm();
      }
    };

    modal.addEventListener("click", onBackdropClick);
    confirmBtn?.addEventListener("click", onConfirm);
    cancelBtn?.addEventListener("click", onCancel);
    closeBtn?.addEventListener("click", onCancel);
    copyBtn?.addEventListener("click", onCopy);
    inputEl?.addEventListener("keydown", onInputKeyDown);

    setTimeout(() => {
      if (settled) return;
      if (mode === "prompt" && inputEl) {
        inputEl.focus();
        inputEl.select();
      } else if (options.danger) {
        if (cancelBtn && !cancelBtn.classList.contains("hidden") && !cancelBtn.disabled) {
          cancelBtn.focus();
        } else if (closeBtn && !closeBtn.disabled) {
          closeBtn.focus();
        } else if (typeof modal.focus === "function") {
          if (!modal.hasAttribute("tabindex")) modal.setAttribute("tabindex", "-1");
          modal.focus();
        }
      } else if (confirmBtn && !confirmBtn.disabled) {
        confirmBtn.focus();
      }
    }, 10);
  });
}

function showPaiConfirm(options) {
  return showPaiModal({ ...options, mode: "confirm" });
}

function showPaiPrompt(options) {
  return showPaiModal({ ...options, mode: "prompt" });
}

function showPaiAlert(options) {
  return showPaiModal({ ...options, mode: "alert" });
}

async function deleteProject(folderPath) {
  const ok = await showPaiConfirm({
    title: "Remove Project Workspace",
    badge: "Workspace",
    message: "Are you sure you want to remove this project workspace?",
    safety: "Your files on disk will NOT be deleted.",
    confirmText: "Remove",
    cancelText: "Cancel",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetch(`${API_BASE}/api/projects/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: folderPath }),
    });
    const data = await res.json();
    if (data.success) {
      showToast("Project workspace removed", "info");
      await loadProjects();
    }
  } catch (err) {
    showToast(`Delete error: ${err.message}`, "error");
  }
}

function updateActiveProjectUI() {
  if (activeProjectPath && activeProjectName) {
    chatProjectBanner.classList.remove("hidden");
    chatProjectName.textContent = activeProjectName;
    chatProjectPath.textContent = activeProjectPath;
    if (teamTargetProjNote) {
      teamTargetProjNote.textContent = `Target: ${activeProjectName} (${activeProjectPath})`;
    }
  } else {
    chatProjectBanner.classList.add("hidden");
    if (teamTargetProjNote) {
      teamTargetProjNote.textContent = "Target: Active project directory";
    }
  }
  if (typeof populateCoworkRunComposerSelectors === "function") {
    populateCoworkRunComposerSelectors();
  }
}

async function loadProjectFiles(folderPath) {
  if (!folderPath) return;
  fileTreeContainer.innerHTML = `<div class="file-tree-empty text-muted">Loading project files...</div>`;
  try {
    const res = await fetch(`${API_BASE}/api/projects/files?path=${encodeURIComponent(folderPath)}`);
    const data = await res.json();
    if (data.success) {
      renderFileTree(data.files, folderPath);
    } else {
      fileTreeContainer.innerHTML = `<div class="file-tree-empty error-text">${escapeHtml(data.error)}</div>`;
    }
  } catch (err) {
    fileTreeContainer.innerHTML = `<div class="file-tree-empty error-text">${escapeHtml(err.message)}</div>`;
  }
}

function renderFileTree(files, basePath) {
  if (!files || files.length === 0) {
    fileTreeContainer.innerHTML = `
      <div class="file-tree-empty text-muted">
        <p class="mb-2">No code or text files found in project.</p>
        <button type="button" class="btn btn-secondary btn-sm" data-action="create-first-file">Create First File</button>
      </div>
    `;
    return;
  }

  fileTreeContainer.innerHTML = "";
  const fragment = document.createDocumentFragment();

  files.forEach((f) => {
    const relPath = typeof f === "string" ? f : (f.relative_path || f.name);
    const displayName = typeof f === "string" ? f : (f.relative_path || f.name);
    const isActiveFile = relPath === currentOpenFile;
    const item = document.createElement("button");
    item.type = "button";
    item.className = `file-item ${isActiveFile ? "active" : ""}`;
    item.title = relPath;
    if (isActiveFile) {
      item.setAttribute("aria-current", "true");
    }
    item.innerHTML = `${SVG_ICONS.file} <span class="font-mono-target">${escapeHtml(displayName)}</span>`;
    item.addEventListener("click", () => openProjectFile(basePath, relPath, item));
    fragment.appendChild(item);
  });

  fileTreeContainer.appendChild(fragment);
}

async function openProjectFile(basePath, filename, itemElem) {
  if (!basePath || !filename) return;
  const relFile = typeof filename === "string" ? filename : (filename.relative_path || filename.name);

  let activeEl = itemElem || null;
  document.querySelectorAll(".file-item").forEach(el => {
    el.classList.remove("active");
    el.removeAttribute("aria-current");
    if (!activeEl && el.title === relFile) {
      activeEl = el;
    }
  });
  if (activeEl) {
    activeEl.classList.add("active");
    activeEl.setAttribute("aria-current", "true");
  }

  currentOpenFile = relFile;
  currentOpenFilename.textContent = relFile;
  codeEditorTextarea.value = "Loading file content...";
  codeEditorTextarea.setAttribute("readonly", "true");
  btnSaveFile.setAttribute("disabled", "true");

  try {
    const res = await fetch(`${API_BASE}/api/projects/file/content?path=${encodeURIComponent(basePath)}&file=${encodeURIComponent(relFile)}`);
    const data = await res.json();
    if (data.success) {
      codeEditorTextarea.value = data.content !== undefined ? data.content : "";
      codeEditorTextarea.removeAttribute("readonly");
      btnSaveFile.removeAttribute("disabled");
    } else {
      codeEditorTextarea.value = `// Notice: ${data.error || "Unable to display file content"}`;
      showToast(data.error || "Could not open file", "warning", "File Notice");
    }
  } catch (err) {
    codeEditorTextarea.value = `// Connection error: ${err.message}`;
    showToast(`Failed to load file: ${err.message}`, "error");
  }
}

// 4. AI Team System (FIPA-ACL Multi-Agent SDLC)
function setupTeam() {
  delivTabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      delivTabBtns.forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.getAttribute("data-tab");
      renderDeliverableTab(tab);
    });
  });

  btnCopyDeliverable.addEventListener("click", () => {
    const activeTab = document.querySelector(".deliv-tab-btn.active")?.getAttribute("data-tab") || "code";
    let text = "";
    if (activeTab === "plan") text = currentDeliverables.plan;
    else if (activeTab === "specialist") text = currentDeliverables.specialist;
    else if (activeTab === "qa") text = currentDeliverables.qa;
    else if (activeTab === "explore") text = (currentDeliverables.explorer_findings || "") + "\n\n" + (currentDeliverables.citations || []).join("\n");
    else if (activeTab === "debug") text = JSON.stringify(currentDeliverables.debug_report || {}, null, 2);
    else if (activeTab === "code") {
      text = Object.entries(currentDeliverables.code || {})
        .map(([fname, c]) => `=== File: ${fname} ===\n${c}\n`)
        .join("\n\n");
    }
    if (text) {
      navigator.clipboard.writeText(text);
      showToast("Copied deliverables to clipboard!", "success");
    }
  });

  const btnQuickScout = document.getElementById("btn-team-quick-scout");
  if (btnQuickScout) {
    btnQuickScout.addEventListener("click", async () => {
      const q = teamTaskInput.value.trim() || "project codebase structure";
      await startAsyncOfficeAction(`${API_BASE}/api/team/explore`, {
        query: q,
        project_dir: activeProjectPath || "",
        async_mode: true,
      }, {
        triggerBtn: btnQuickScout,
        startLabel: `Scouting codebase symbols for "${q}"...`,
        doneTitle: "Codebase Scout Complete",
        deliverableTab: "explore",
      });
    });
  }

  const btnQuickDebug = document.getElementById("btn-team-quick-debug");
  if (btnQuickDebug) {
    btnQuickDebug.addEventListener("click", async () => {
      const bug = teamTaskInput.value.trim() || "Diagnose runtime defect or gameplay/UI bug in codebase";
      await startAsyncOfficeAction(`${API_BASE}/api/team/debug`, {
        bug: bug,
        project_dir: activeProjectPath || "",
        async_mode: true,
      }, {
        triggerBtn: btnQuickDebug,
        startLabel: `Triaging defect in Virtual Software Office: "${bug}"...`,
        doneTitle: "Defect Triage & Repair Done",
        deliverableTab: "debug",
      });
    });
  }

  const openWebPreviewFromUi = async (btnEl) => {
    const srvUrl = (_lastOfficeState && _lastOfficeState.preview_url) || "";
    if (!srvUrl && !activeProjectPath) {
      const picked = await browseAndActivateProjectFolder();
      if (!picked || !activeProjectPath) {
        showToast("Select or activate a web project folder first to preview in browser.", "info", "Web Preview");
        return;
      }
    }
    if (btnEl) btnEl.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/desktop/open_preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: srvUrl, project_dir: activeProjectPath || "", open_browser: true, inspect: true }),
      });
      const d = await res.json();
      if (d.success && d.url) {
        let browserOpened = Boolean(d.opened);
        if (!browserOpened) {
          try {
            const win = window.open(d.url, "_blank", "noopener,noreferrer");
            if (win) browserOpened = true;
          } catch (_) {}
        }
        const entryNote = d.entry_file && d.entry_file !== "index.html" ? ` [${d.entry_file}]` : "";
        const titleNote = d.preview && d.preview.ok ? ` (${d.preview.title || "HTTP " + d.preview.status_code})` : "";
        const msg = browserOpened
          ? `Preview opened at ${d.url}${entryNote}${titleNote}`
          : `Preview server ready at ${d.url}${entryNote}${titleNote} (open URL in browser if it did not auto-focus)`;
        showToast(msg, browserOpened ? "success" : "info", "Browser Preview");
      } else {
        showToast(d.error || "Could not launch web preview.", "warning", "Browser Preview");
      }
    } catch (err) {
      showToast(`Preview failed: ${err.message}`, "error");
    } finally {
      if (btnEl) btnEl.disabled = false;
    }
  };
  document.getElementById("btn-office-preview-web")?.addEventListener("click", (e) => openWebPreviewFromUi(e.currentTarget));
  document.getElementById("btn-deliv-preview-web")?.addEventListener("click", (e) => openWebPreviewFromUi(e.currentTarget));

  // Unified Run Composer mode & collapsible Advanced Options
  let coworkRunMode = "team";
  const modeButtons = document.querySelectorAll("#cowork-run-mode-group [data-run-mode]");
  const advancedToggle = document.getElementById("cowork-advanced-toggle");
  const advancedPanel = document.getElementById("cowork-advanced-panel");
  const supervisorTeamOpt = document.getElementById("cowork-supervisor-team-opt");
  const btnRunTeamLabel = document.getElementById("btn-run-team-label");

  window.setCoworkRunMode = function setCoworkRunMode(mode) {
    const valid = ["team", "solo", "supervisor"].includes(mode) ? mode : "team";
    coworkRunMode = valid;
    modeButtons.forEach((btn) => {
      const isActive = btn.getAttribute("data-run-mode") === valid;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-pressed", String(isActive));
    });
    if (supervisorTeamOpt) {
      supervisorTeamOpt.classList.toggle("hidden", valid !== "supervisor");
    }
    if (btnRunTeamLabel) {
      btnRunTeamLabel.textContent = "Start Run";
    }
  };

  modeButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      window.setCoworkRunMode(btn.getAttribute("data-run-mode"));
    });
  });

  if (advancedToggle && advancedPanel) {
    advancedToggle.addEventListener("click", () => {
      const willOpen = advancedPanel.classList.contains("hidden");
      advancedPanel.classList.toggle("hidden", !willOpen);
      advancedToggle.setAttribute("aria-expanded", String(willOpen));
      if (willOpen && typeof populateCoworkRunComposerSelectors === "function") {
        populateCoworkRunComposerSelectors();
      }
    });
  }

  teamSprintForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const task = teamTaskInput?.value?.trim() || "";
    if (!task) return;

    const rbSelect = document.getElementById("team-runbook-select");
    const runbook = rbSelect ? rbSelect.value : "auto";
    const modelSel = document.getElementById("cowork-run-model");
    const taskModel = modelSel ? modelSel.value : "";
    const folderSel = document.getElementById("cowork-run-folder");
    const targetFolder = (folderSel && folderSel.value) || activeProjectPath || "";
    const checklistRaw = document.getElementById("cowork-run-checklist")?.value || "";
    const checklist = checklistRaw.split("\n").map((s) => s.trim()).filter(Boolean);

    if (coworkRunMode === "team") {
      await startAsyncTeamSprint({
        task,
        project_dir: targetFolder,
        runbook,
        model: taskModel,
        cowork_task_id: "",
      });
      return;
    }

    if (coworkRunMode === "solo") {
      const title = task.length > 72 ? `${task.slice(0, 69)}...` : task;
      if (btnRunTeam) btnRunTeam.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/cowork/tasks/create`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title,
            goal: task,
            folder: targetFolder,
            mode: "solo",
            runbook,
            model: taskModel,
            auto_run: true,
            checklist,
          }),
        });
        const data = await res.json();
        if (data.success) {
          const taskId = data.task?.task_id || "1";
          showToast(`Dispatched solo task #${taskId}: '${title}'`, "success", "Solo Task Dispatched");
          loadCoworkData();
          _trackedSoloCoworkTasks.set(taskId, { title });
          fetch(`${API_BASE}/api/cowork/tasks/run_auto`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: taskId, mode: "solo" }),
          }).then(() => {
            ensureOfficePolling("", taskId);
            if (!_sseConnected) {
              _coworkFallbackPoller.start(false);
            }
          }).catch(() => {});
        } else {
          showToast(`Failed to dispatch solo task: ${data.error || "Unknown error"}`, "error", "Dispatch Error");
        }
      } catch (err) {
        showToast(`Failed to dispatch solo task: ${err.message || err}`, "error", "Dispatch Error");
      } finally {
        if (btnRunTeam) btnRunTeam.disabled = false;
      }
      return;
    }

    if (coworkRunMode === "supervisor") {
      await runContinuousSupervisor({
        task,
        project_path: targetFolder,
        use_team: toggleAgTeamMode ? toggleAgTeamMode.checked : true,
      });
    }
  });

  const btnCancelOffice = document.getElementById("btn-office-cancel-run");
  if (btnCancelOffice) {
    btnCancelOffice.addEventListener("click", async () => {
      const targetRunId = _activeOfficeRunId;
      btnCancelOffice.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/team/cancel`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ run_id: targetRunId }),
        });
        const data = await res.json().catch(() => ({}));
        _activeOfficeSubscription = null;
        _officeFallbackPoller.stop();
        _activeOfficeRunId = "";
        if (btnRunTeam) btnRunTeam.disabled = false;
        if (data && data.roles) {
          renderVirtualOfficeStage(data);
        } else if (_lastOfficeState) {
          _lastOfficeState.status = "CANCELLED";
          _lastOfficeState.error = "Sprint stopped by user.";
          renderVirtualOfficeStage(_lastOfficeState);
        }
        showToast("Team sprint stopped cleanly.", "info", "Sprint Cancelled");
      } catch (err) {
        showToast(`Failed to stop sprint: ${err.message}`, "error");
      } finally {
        btnCancelOffice.disabled = false;
      }
    });
  }

  const autoFollowEl = document.getElementById("office-auto-follow");
  if (autoFollowEl) {
    autoFollowEl.addEventListener("change", () => {
      _officeAutoFollow = Boolean(autoFollowEl.checked);
      if (_lastOfficeState) {
        if (_officeAutoFollow && _lastOfficeState.active_role) {
          _selectedOfficeRole = _lastOfficeState.active_role;
        }
        renderVirtualOfficeStage(_lastOfficeState);
      }
    });
  }

  window.addEventListener("resize", () => {
    if (_lastOfficeState) {
      requestAnimationFrame(() => renderOfficeWires(_lastOfficeState.current_handoff || null));
    }
  });

  bindOfficeControlPlaneEvents();
}

let _lastOfficeControlSnapshot = null;

async function fetchOfficeControlPlane() {
  try {
    const q = activeProjectPath ? `?project_dir=${encodeURIComponent(activeProjectPath)}` : "";
    const res = await fetch(`${API_BASE}/api/team/office_control${q}`);
    if (!res.ok) return null;
    const data = await res.json();
    if (data && data.success) {
      _lastOfficeControlSnapshot = data;
      renderOfficeControlPanes(data);
      return data;
    }
  } catch (err) {
    console.warn("Office control plane fetch error:", err);
  }
  return null;
}

function renderOfficeControlPanes(data) {
  const ctrl = data || _lastOfficeControlSnapshot || {};
  const ticketsSnap = (ctrl.tickets && Array.isArray(ctrl.tickets.tickets)) ? ctrl.tickets : ((_lastOfficeState && _lastOfficeState.tickets) || {});
  const tickets = Array.isArray(ticketsSnap.tickets) ? ticketsSnap.tickets : [];
  const countEl = document.getElementById("office-ticket-count");
  if (countEl) countEl.textContent = String(tickets.length);

  const boardEl = document.getElementById("office-ticket-board");
  if (boardEl) {
    if (tickets.length === 0) {
      boardEl.innerHTML = `<div class="text-xs text-muted">Start a sprint or add a ticket above to track HUG-* ownership and blockers.</div>`;
    } else {
      boardEl.innerHTML = tickets.map((tk) => {
        const st = String(tk.status || "todo");
        const blockers = Array.isArray(tk.blocked_by) && tk.blocked_by.length > 0
          ? `<span class="office-skill-chip">blocked by: ${escapeHtml(tk.blocked_by.join(", "))}</span>`
          : "";
        const ownerName = tk.checked_out_by || tk.checkout_owner || "";
        const ownerTag = ownerName
          ? `<span class="office-skill-chip">lock: ${escapeHtml(ownerName)}</span>`
          : `<span class="text-xs text-muted">${escapeHtml(tk.assignee_role || "")}</span>`;
        const runBtn = st !== "done"
          ? `<button type="button" class="btn btn-secondary btn-xs" data-run-ticket="${escapeHtml(tk.ticket_id)}">Run</button>`
          : "";
        return `
          <div class="office-ticket-row">
            <div class="office-ticket-main">
              <span class="office-ticket-id">${escapeHtml(tk.ticket_id)}</span>
              <span class="office-ticket-status ${escapeHtml(st)}">${escapeHtml(st)}</span>
              <span class="truncate" title="${escapeHtml(tk.title || "")}">${escapeHtml(tk.title || "")}</span>
              ${ownerTag}
              ${blockers}
            </div>
            <div class="flex-center-gap">${runBtn}</div>
          </div>
        `;
      }).join("");
      boardEl.querySelectorAll("[data-run-ticket]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const tid = btn.getAttribute("data-run-ticket") || "";
          const match = tickets.find((x) => x.ticket_id === tid);
          if (!match) return;
          if (teamTaskInput) teamTaskInput.value = match.title || "";
          await startAsyncTeamSprint({
            task: match.title || tid,
            project_dir: activeProjectPath || "",
            runbook: "auto",
            model: "",
            cowork_task_id: "",
          });
        });
      });
    }
  }

  const routinesEl = document.getElementById("office-routines-list");
  const routines = Array.isArray(ctrl.routines) ? ctrl.routines : (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.routines) || [];
  if (routinesEl && Array.isArray(routines)) {
    if (routines.length === 0) {
      routinesEl.innerHTML = `<div class="text-xs text-muted">No scheduled routines yet. Routines gate automatically on workspace activity.</div>`;
    } else {
      routinesEl.innerHTML = routines.map((rt) => {
        const st = String(rt.status || "active");
        const gateTag = (rt.activity_gated || rt.require_workspace_activity) ? `<span class="office-skill-chip">activity-gated</span>` : "";
        return `
          <div class="office-ticket-row">
            <div class="office-ticket-main">
              <span class="office-ticket-id">${escapeHtml(rt.id)}</span>
              <span class="office-ticket-status ${st === "active" ? "done" : "blocked"}">${escapeHtml(st)}</span>
              <span>${escapeHtml(rt.title || "")}</span>
              <span class="text-xs text-muted">${escapeHtml(rt.assignee_role || "")} · ${escapeHtml(rt.cadence || "daily")}</span>
              ${gateTag}
            </div>
            <div class="flex-center-gap">
              <button type="button" class="btn btn-secondary btn-xs" data-check-routine="${escapeHtml(rt.id)}">Check</button>
              <button type="button" class="btn btn-secondary btn-xs" data-toggle-routine="${escapeHtml(rt.id)}">${st === "active" ? "Pause" : "Activate"}</button>
            </div>
          </div>
        `;
      }).join("");
      routinesEl.querySelectorAll("[data-toggle-routine]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const rid = btn.getAttribute("data-toggle-routine");
          await fetch(`${API_BASE}/api/team/routine`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "toggle", routine_id: rid }),
          });
          fetchOfficeControlPlane();
        });
      });
      routinesEl.querySelectorAll("[data-check-routine]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const rid = btn.getAttribute("data-check-routine");
          const res = await fetch(`${API_BASE}/api/team/routine`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "trigger_check", routine_id: rid, project_dir: activeProjectPath || "" }),
          });
          const rdata = await res.json().catch(() => ({}));
          showToast(rdata.reason || (rdata.allowed ? "Routine due — ready to execute." : "Routine skipped (idle workspace)."), "info", "Routine Gate");
          fetchOfficeControlPlane();
        });
      });
    }
  }

  const paraEl = document.getElementById("office-para-list");
  const para = ctrl.para_memory || ctrl.para || (_lastOfficeControlSnapshot && (_lastOfficeControlSnapshot.para_memory || _lastOfficeControlSnapshot.para)) || null;
  if (paraEl && para) {
    const rows = [];
    if (para.layers) {
      ["projects", "areas", "resources", "daily"].forEach((layer) => {
        (para.layers[layer] || []).forEach((it) => {
          rows.push(`
            <div class="office-ticket-row">
              <div class="office-ticket-main">
                <span class="office-ticket-status">${escapeHtml(layer)}</span>
                <span class="office-ticket-id">${escapeHtml(it.name || "")}</span>
                <span class="truncate text-xs text-muted">${escapeHtml((it.preview || "").replace(/\s+/g, " "))}</span>
              </div>
            </div>
          `);
        });
      });
    } else {
      ["projects", "areas", "resources", "archives"].forEach((layer) => {
        (para[layer] || []).forEach((it) => {
          rows.push(`
            <div class="office-ticket-row">
              <div class="office-ticket-main">
                <span class="office-ticket-status">${escapeHtml(layer)}</span>
                <span class="office-ticket-id">${escapeHtml(it.slug || "")}</span>
                <span class="truncate text-xs text-muted">${escapeHtml((it.summary || "").replace(/\s+/g, " "))}</span>
              </div>
            </div>
          `);
        });
      });
      (para.daily || []).forEach((it) => {
        rows.push(`
          <div class="office-ticket-row">
            <div class="office-ticket-main">
              <span class="office-ticket-status">daily</span>
              <span class="office-ticket-id">${escapeHtml(it.date || "")}</span>
              <span class="truncate text-xs text-muted">${escapeHtml((it.excerpt || "").replace(/\s+/g, " "))}</span>
            </div>
          </div>
        `);
      });
    }
    paraEl.innerHTML = rows.length > 0 ? rows.join("") : `<div class="text-xs text-muted">PARA memory stores durable project facts across sessions (~/.pai/virtual_office).</div>`;
  }
}

function bindOfficeControlPlaneEvents() {
  document.querySelectorAll("#office-ctrl-tabs [data-ctrl-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-ctrl-tab");
      document.querySelectorAll("#office-ctrl-tabs [data-ctrl-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      ["tickets", "routines", "para"].forEach((p) => {
        document.getElementById(`office-ctrl-pane-${p}`)?.classList.toggle("hidden", p !== target);
      });
      if (target === "routines" || target === "para") fetchOfficeControlPlane();
    });
  });
  document.getElementById("btn-refresh-office-ctrl")?.addEventListener("click", () => fetchOfficeControlPlane());

  const hireDrawer = document.getElementById("office-hire-drawer");
  document.getElementById("btn-office-hire-agent")?.addEventListener("click", () => {
    hireDrawer?.classList.toggle("hidden");
  });
  document.getElementById("btn-cancel-hire-agent")?.addEventListener("click", () => {
    hireDrawer?.classList.add("hidden");
  });
  document.getElementById("btn-confirm-hire-agent")?.addEventListener("click", async () => {
    const title = (document.getElementById("hire-role-title")?.value || "").trim();
    const reports_to = document.getElementById("hire-reports-to")?.value || "project_manager";
    const charter = (document.getElementById("hire-charter")?.value || "").trim();
    const skillsRaw = (document.getElementById("hire-skills")?.value || "").trim();
    if (!title) {
      showToast("Enter a title for the new specialist role.", "warning");
      return;
    }
    const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 32) || "specialist";
    const desired_skills = skillsRaw ? skillsRaw.split(",").map((s) => s.trim()).filter(Boolean) : [];
    const res = await fetch(`${API_BASE}/api/team/hire`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "hire", role: slug, title, charter, reports_to, desired_skills }),
    });
    const d = await res.json().catch(() => ({}));
    if (d.success) {
      hireDrawer?.classList.add("hidden");
      if (document.getElementById("hire-role-title")) document.getElementById("hire-role-title").value = "";
      if (document.getElementById("hire-charter")) document.getElementById("hire-charter").value = "";
      if (document.getElementById("hire-skills")) document.getElementById("hire-skills").value = "";
      showToast(`Added ${title} to the Office Org Chart.`, "success", "Specialist Hired");
      await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
    } else {
      showToast(d.error || "Failed to hire specialist.", "error");
    }
  });

  document.getElementById("btn-office-toggle-pause")?.addEventListener("click", async () => {
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const cur = roles[_selectedOfficeRole] || {};
    const isPaused = cur.lifecycle_state === "paused" || String(cur.status || "").toUpperCase() === "PAUSED";
    const action = isPaused ? "resume" : "pause";
    const res = await fetch(`${API_BASE}/api/team/hire`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, role: _selectedOfficeRole }),
    });
    const d = await res.json().catch(() => ({}));
    if (d.success) {
      showToast(`${_selectedOfficeRole} ${action}d.`, "info", "Org Lifecycle");
      await fetchOfficeStatusOnce(_activeOfficeRunId, "");
    } else {
      showToast(d.error || "Could not update desk lifecycle.", "error");
    }
  });

  document.getElementById("btn-office-raise-budget")?.addEventListener("click", async () => {
    const cur = (_lastOfficeState && _lastOfficeState.budget) || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.budget) || {};
    const nextCalls = Math.min(200, Math.max(12, Number(cur.calls_limit || 28) + 12));
    const nextTokens = Math.min(2000000, Math.max(40000, Number(cur.token_budget || 120000) + 60000));
    const res = await fetch(`${API_BASE}/api/team/budget`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ calls_limit: nextCalls, token_budget: nextTokens }),
    });
    const d = await res.json().catch(() => ({}));
    if (d.success) {
      showToast(`Raised sprint cap to ${nextCalls} calls / ${Math.round(nextTokens / 1000)}k tokens.`, "success", "Budget Guardrail");
      await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane()]);
    }
  });

  document.getElementById("btn-add-ticket")?.addEventListener("click", async () => {
    const titleEl = document.getElementById("ticket-new-title");
    const roleEl = document.getElementById("ticket-new-assignee");
    const title = (titleEl?.value || "").trim();
    if (!title) return;
    const res = await fetch(`${API_BASE}/api/team/ticket`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "create", title, assignee_role: roleEl?.value || "senior_developer" }),
    });
    const d = await res.json().catch(() => ({}));
    if (d.success) {
      if (titleEl) titleEl.value = "";
      renderOfficeControlPanes(d);
    }
  });

  document.getElementById("btn-add-routine")?.addEventListener("click", async () => {
    const titleEl = document.getElementById("routine-new-title");
    const roleEl = document.getElementById("routine-new-role");
    const title = (titleEl?.value || "").trim();
    if (!title) return;
    const res = await fetch(`${API_BASE}/api/team/routine`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "create", title, assignee_role: roleEl?.value || "qa_engineer", require_workspace_activity: true }),
    });
    const d = await res.json().catch(() => ({}));
    if (d.success) {
      if (titleEl) titleEl.value = "";
      fetchOfficeControlPlane();
    }
  });

  document.getElementById("btn-add-para")?.addEventListener("click", async () => {
    const cat = document.getElementById("para-new-cat")?.value || "daily";
    const nameEl = document.getElementById("para-new-name");
    const bodyEl = document.getElementById("para-new-content");
    const content = (bodyEl?.value || "").trim();
    if (!content) return;
    const res = await fetch(`${API_BASE}/api/team/para_memory`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "save", category: cat, name: (nameEl?.value || "note").trim() || "note", content }),
    });
    const d = await res.json().catch(() => ({}));
    if (d.success) {
      if (bodyEl) bodyEl.value = "";
      showToast("Saved sanitized note to PARA org memory.", "success", "PARA Memory");
      fetchOfficeControlPlane();
    } else {
      showToast(d.error || "Could not save PARA memory (secret guard active).", "error");
    }
  });
}

// ============================================================================
// Virtual Software Development Office Controller (Live Desks, Batons & Thoughts)
// ============================================================================
let _activeOfficeRunId = "";
let _officePollTimer = null;
let _lastOfficeState = null;
let _selectedOfficeRole = "project_manager";
let _officeAutoFollow = true;

const OFFICE_DESK_ORDER = [
  "explorer",
  "planner",
  "specialist_developer",
  "senior_developer",
  "qa_engineer",
  "debugger",
];

const OFFICE_ROLE_UI = {
  project_manager: { badge: "PM", shortTitle: "Project Manager", fullTitle: "Product & Project Manager" },
  explorer: { badge: "SCOUT", shortTitle: "Codebase Scout", fullTitle: "Codebase Scout & Grep Explorer" },
  planner: { badge: "ARCH", shortTitle: "Architect", fullTitle: "Software Architect & Planner" },
  specialist_developer: { badge: "SPEC", shortTitle: "Specialist Dev", fullTitle: "UX, Security & Domain Specialist" },
  senior_developer: { badge: "DEV", shortTitle: "Senior Dev", fullTitle: "Principal Software Engineer" },
  qa_engineer: { badge: "QA", shortTitle: "QA Auditor", fullTitle: "Lead QA & Reality Checker" },
  debugger: { badge: "DBG", shortTitle: "Debugger", fullTitle: "Runtime Debug Specialist" },
};

function getOfficeRoleIconSvg(roleId) {
  if (roleId === "project_manager") return SVG_ICONS.pm || "";
  if (roleId === "senior_developer") return SVG_ICONS.dev || "";
  if (roleId === "specialist_developer") return SVG_ICONS.specialist || "";
  if (roleId === "explorer") {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>`;
  }
  if (roleId === "planner") {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>`;
  }
  if (roleId === "debugger") {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect width="8" height="14" x="8" y="5" rx="4"></rect><path d="m19 7-3 2"></path><path d="m5 7 3 2"></path><path d="m19 19-3-2"></path><path d="m5 19 3-2"></path><path d="M20 13h-4"></path><path d="M4 13h4"></path></svg>`;
  }
  return SVG_ICONS.qa || "";
}

function buildOfficeDeskCardHtml(roleId, roleData, isSelected, isActiveBaton) {
  const meta = OFFICE_ROLE_UI[roleId] || {
    badge: (roleData && roleData.badge) || "SPEC",
    shortTitle: (roleData && roleData.title) || roleId.replace(/_/g, " "),
    fullTitle: (roleData && roleData.title) || roleId,
  };
  const rawStatus = String((roleData && roleData.status) || "WAITING").toUpperCase();
  const isPaused = rawStatus === "PAUSED" || (roleData && roleData.lifecycle_state === "paused");
  let stateCls = "";
  let statusText = "Waiting";
  if (isPaused) {
    stateCls = "paused";
    statusText = "Paused";
  } else if (rawStatus === "WORKING") {
    stateCls = "working";
    statusText = "Working";
  } else if (rawStatus === "FALLBACK_CLOUD" || (roleData && roleData.cloud_fallback_used && rawStatus !== "ERROR")) {
    stateCls = rawStatus === "DONE" ? "done fallback" : "fallback";
    statusText = rawStatus === "DONE" ? "Done (Cloud)" : "Cloud Fallback";
  } else if (rawStatus === "DONE") {
    stateCls = "done";
    statusText = "Done";
  } else if (rawStatus === "ERROR") {
    stateCls = "error";
    statusText = "Issue";
  } else if (rawStatus === "SKIPPED") {
    stateCls = "skipped";
    statusText = "Skipped";
  }
  const pct = Math.max(0, Math.min(100, Number((roleData && roleData.progress_pct) || 0)));
  const taskLine = (roleData && roleData.current_task) || "Ready at desk";
  const usedModel = (roleData && (roleData.actual_model_used || roleData.assigned_model)) || "auto";
  const workingDots = rawStatus === "WORKING" ? `<span class="office-working-dots"></span>` : "";
  const batonMark = isActiveBaton ? " &bull; Baton" : "";
  const activeTicket = roleData && roleData.active_ticket
    ? `<span class="office-desk-ticket" title="Checked-out ticket">${escapeHtml(roleData.active_ticket)}</span>`
    : "";

  return `
    <button type="button" class="office-desk-card ${stateCls} ${isSelected ? "selected" : ""}" data-office-role="${escapeHtml(roleId)}">
      <div class="office-desk-top">
        <div class="office-desk-identity">
          <div class="office-desk-avatar">${getOfficeRoleIconSvg(roleId)}</div>
          <div class="office-desk-name">${escapeHtml(roleData && roleData.title && roleData.custom ? roleData.title : meta.shortTitle)}</div>
        </div>
        <div class="flex-center-gap">${activeTicket}<span class="office-desk-led" title="${escapeHtml(statusText)}"></span></div>
      </div>
      <div class="office-desk-task">${escapeHtml(taskLine)}</div>
      <div class="office-desk-meter">
        <div class="office-desk-bar"><div class="office-desk-bar-fill" style="width: ${pct}%;"></div></div>
        <span class="office-desk-pct">${pct}%</span>
      </div>
      <div class="office-desk-footer">
        <span class="office-desk-model" title="${escapeHtml(usedModel)}">${escapeHtml(usedModel)}</span>
        <span>${escapeHtml(statusText)}${workingDots}${batonMark}</span>
      </div>
    </button>
  `;
}

function renderOfficeWires(handoff) {
  const svg = document.getElementById("office-wires-svg");
  const layer = document.getElementById("office-wires-layer");
  const pmRow = document.getElementById("office-pm-row");
  const floorGrid = document.getElementById("office-floor-grid");
  const chipEl = document.getElementById("office-handoff-chip");
  if (!svg || !layer || !pmRow || !floorGrid) return;

  const layerRect = layer.getBoundingClientRect();
  if (layerRect.width <= 10 || layerRect.height <= 4) return;

  const pmCard = pmRow.querySelector("[data-office-role='project_manager']");
  const deskCards = Array.from(floorGrid.querySelectorAll("[data-office-role]"));
  if (!pmCard || deskCards.length === 0) return;

  const pmRect = pmCard.getBoundingClientRect();
  const pmX = pmRect.left + pmRect.width / 2 - layerRect.left;
  const busY = Math.round(layerRect.height * 0.52);

  const fromRole = handoff ? String(handoff.from_role || "") : "";
  const toRole = handoff ? String(handoff.to_role || "") : "";
  const paths = [];
  const deskXMap = {};

  deskCards.forEach((card) => {
    const rid = card.getAttribute("data-office-role") || "";
    const cr = card.getBoundingClientRect();
    const dx = cr.left + cr.width / 2 - layerRect.left;
    deskXMap[rid] = dx;
    const isPmActive =
      (fromRole === "project_manager" && toRole === rid) ||
      (toRole === "project_manager" && fromRole === rid);
    const cls = isPmActive ? "office-wire-active" : "office-wire-line";
    paths.push(
      `<path class="${cls}" d="M ${pmX.toFixed(1)} 0 L ${pmX.toFixed(1)} ${busY} L ${dx.toFixed(1)} ${busY} L ${dx.toFixed(1)} ${layerRect.height.toFixed(1)}" />`
    );
  });

  // Peer-to-peer curved SVG arc between any two engineering floor desks
  if (
    fromRole &&
    toRole &&
    fromRole !== toRole &&
    deskXMap[fromRole] !== undefined &&
    deskXMap[toRole] !== undefined
  ) {
    const sx = deskXMap[fromRole];
    const tx = deskXMap[toRole];
    const midX = (sx + tx) / 2;
    const h = layerRect.height;
    paths.push(
      `<path class="office-wire-active" d="M ${sx.toFixed(1)} ${h.toFixed(1)} Q ${midX.toFixed(1)} 4 ${tx.toFixed(1)} ${h.toFixed(1)}" />`
    );
  }

  svg.setAttribute("viewBox", `0 0 ${layerRect.width.toFixed(1)} ${layerRect.height.toFixed(1)}`);
  svg.innerHTML = paths.join("");

  if (chipEl) {
    if (handoff && fromRole && toRole) {
      const fShort = (OFFICE_ROLE_UI[fromRole] || {}).badge || fromRole.toUpperCase();
      const tShort = toRole === "user" ? "YOU" : ((OFFICE_ROLE_UI[toRole] || {}).badge || toRole.toUpperCase());
      const perf = String(handoff.performative || "HANDOFF").toUpperCase();
      chipEl.textContent = `${fShort} --${perf}--> ${tShort}: ${String(handoff.label || "").slice(0, 64)}`;
      chipEl.classList.remove("hidden");
    } else {
      chipEl.classList.add("hidden");
    }
  }
}

function renderOfficeRoleInspector(state) {
  const roles = (state && state.roles) || {};
  const roleId = _selectedOfficeRole && roles[_selectedOfficeRole] ? _selectedOfficeRole : "project_manager";
  const r = roles[roleId] || {};
  const meta = OFFICE_ROLE_UI[roleId] || { badge: roleId.toUpperCase(), fullTitle: roleId };

  const badgeEl = document.getElementById("office-insp-role-badge");
  const titleEl = document.getElementById("office-insp-title");
  const metaEl = document.getElementById("office-insp-meta");
  const statusEl = document.getElementById("office-insp-status");
  const pctEl = document.getElementById("office-insp-pct");
  const actionEl = document.getElementById("office-insp-action");
  const charterEl = document.getElementById("office-insp-charter");
  const skillsEl = document.getElementById("office-insp-skills");
  const pauseBtn = document.getElementById("btn-office-toggle-pause");
  const artsEl = document.getElementById("office-insp-artifacts");
  const thoughtsEl = document.getElementById("office-insp-thoughts");

  if (badgeEl) badgeEl.textContent = r.badge || meta.badge;
  if (titleEl) titleEl.textContent = r.title || meta.fullTitle;
  const modelText = r.actual_model_used && r.actual_model_used !== r.assigned_model
    ? `${r.actual_model_used} (fallback from ${r.assigned_model || "local"})`
    : (r.actual_model_used || r.assigned_model || "auto");
  const repLine = r.reports_to ? ` · Reports to: ${r.reports_to}` : " · Root Lead";
  const tktLine = r.active_ticket ? ` · Ticket: ${r.active_ticket}` : "";
  if (metaEl) metaEl.textContent = `Model: ${modelText}${repLine}${tktLine}`;
  const isPaused = r.lifecycle_state === "paused" || String(r.status || "").toUpperCase() === "PAUSED";
  if (pauseBtn) pauseBtn.textContent = isPaused ? "Resume Desk" : "Pause Desk";
  if (charterEl) charterEl.textContent = r.charter ? `Charter: ${r.charter}` : "";
  if (skillsEl) {
    const sk = Array.isArray(r.desired_skills) ? r.desired_skills : [];
    skillsEl.innerHTML = `<span class="office-inspector-sublabel" style="margin:0;">Skills:</span>` + (
      sk.length > 0
        ? sk.map((s) => `<span class="office-skill-chip">${escapeHtml(s)}</span>`).join("")
        : `<span class="text-xs text-muted">None pinned</span>`
    );
  }
  if (statusEl) statusEl.textContent = String(r.status || "WAITING").toUpperCase();
  if (pctEl) pctEl.textContent = `${Number(r.progress_pct || 0)}%`;
  if (actionEl) actionEl.textContent = r.current_task || "Ready at workstation.";

  if (artsEl) {
    const arts = Array.isArray(r.artifacts) ? r.artifacts : [];
    artsEl.innerHTML = arts.length > 0
      ? arts.map((a) => `<span class="office-artifact-chip">${escapeHtml(a)}</span>`).join("")
      : `<span class="text-xs text-muted">No files touched yet.</span>`;
  }

  if (thoughtsEl) {
    const thoughts = Array.isArray(r.thoughts) ? r.thoughts : [];
    thoughtsEl.innerHTML = thoughts.length > 0
      ? thoughts.map((th) => `<div class="office-thought-item">${escapeHtml(th)}</div>`).join("")
      : `<div class="text-xs text-muted">Waiting for task steps or thoughts from ${escapeHtml(meta.shortTitle || roleId)}...</div>`;
    thoughtsEl.scrollTop = thoughtsEl.scrollHeight;
  }
}

function renderVirtualOfficeStage(state) {
  const pmRow = document.getElementById("office-pm-row");
  const floorGrid = document.getElementById("office-floor-grid");
  if (!pmRow || !floorGrid || !state) return;

  _lastOfficeState = state;
  const statusUpper = String(state.status || "IDLE").toUpperCase();
  const isRunning = statusUpper === "RUNNING";
  const activeRole = state.active_role || "project_manager";

  if (_officeAutoFollow && isRunning && activeRole) {
    _selectedOfficeRole = activeRole;
  }

  const badgeEl = document.getElementById("office-overall-status");
  if (badgeEl) {
    badgeEl.textContent = statusUpper;
    badgeEl.className = "office-live-badge";
    if (statusUpper === "RUNNING") badgeEl.classList.add("running");
    else if (statusUpper === "COMPLETED") badgeEl.classList.add("completed");
    else if (statusUpper === "FAILED" || statusUpper === "CANCELLED") badgeEl.classList.add("failed");
  }

  const pct = Math.max(0, Math.min(100, Number(state.overall_progress_pct || 0)));
  const pctEl = document.getElementById("office-overall-pct");
  const barEl = document.getElementById("office-overall-bar-fill");
  if (pctEl) pctEl.textContent = `${pct}%`;
  if (barEl) {
    barEl.style.width = `${pct}%`;
    barEl.classList.toggle("running", isRunning);
  }

  const cancelBtn = document.getElementById("btn-office-cancel-run");
  if (cancelBtn) {
    cancelBtn.classList.toggle("hidden", !isRunning || !_activeOfficeRunId);
  }

  const policyEl = document.getElementById("office-policy-pill");
  if (policyEl && state.execution_policy) {
    const pol = state.execution_policy;
    const availGb = pol.avail_ram_mb > 0 ? ` · ${(pol.avail_ram_mb / 1024).toFixed(1)} GB Free` : "";
    const cloudTxt = pol.cloud_fallback_available ? " · Cloud Overflow On" : " · Local Only";
    policyEl.textContent = `${pol.mode === "parallel_local" ? "Parallel Ready" : "Sequential RAM-Safe"}${availGb}${cloudTxt}`;
    policyEl.title = pol.reason || "";
    policyEl.classList.toggle("cloud-ready", Boolean(pol.cloud_fallback_available));
  }

  const batonEl = document.getElementById("office-baton-label");
  if (batonEl) {
    const activeMeta = (OFFICE_ROLE_UI[activeRole] || {}).shortTitle || activeRole;
    if (isRunning) {
      const rTask = ((state.roles || {})[activeRole] || {}).current_task || "Working...";
      batonEl.textContent = `Currently with ${activeMeta}: ${rTask}`;
    } else if (statusUpper === "COMPLETED") {
      batonEl.textContent = "All assigned engineering steps finished & synced.";
    } else if (statusUpper === "FAILED" || statusUpper === "CANCELLED") {
      batonEl.textContent = state.error ? `Stopped: ${state.error}` : `Sprint ${statusUpper.toLowerCase()}.`;
    } else {
      batonEl.textContent = "Ready — assign a project goal above or click any desk to inspect";
    }
  }

  const roles = state.roles || {};
  pmRow.innerHTML = buildOfficeDeskCardHtml(
    "project_manager",
    roles.project_manager || {},
    _selectedOfficeRole === "project_manager",
    activeRole === "project_manager" && isRunning
  );

  const extraRoles = Object.keys(roles).filter((rid) => rid !== "project_manager" && !OFFICE_DESK_ORDER.includes(rid));
  const floorOrder = OFFICE_DESK_ORDER.concat(extraRoles);
  floorGrid.innerHTML = floorOrder.map((rid) =>
    buildOfficeDeskCardHtml(
      rid,
      roles[rid] || {},
      _selectedOfficeRole === rid,
      activeRole === rid && isRunning
    )
  ).join("");

  const bud = state.budget || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.budget) || {};
  const bTextEl = document.getElementById("office-budget-text");
  const bFillEl = document.getElementById("office-budget-fill");
  const bPillEl = document.getElementById("office-budget-status");
  if (bTextEl && bud && (bud.calls_limit || bud.token_budget)) {
    const cUsed = Number(bud.calls_used || 0);
    const cLim = Number(bud.calls_limit || 28);
    const tUsed = Number(bud.est_tokens_used || 0);
    const tBud = Number(bud.token_budget || 120000);
    const util = Math.max(0, Math.min(100, Number(bud.utilization_pct || 0)));
    const bStat = String(bud.status || "healthy").toLowerCase();
    const isWarn = bStat.startsWith("warning");
    const isHold = Boolean(bud.paused_hold) || bStat.startsWith("paused");
    bTextEl.textContent = `${cUsed} / ${cLim} calls · ${Math.round(tUsed / 1000)}k / ${Math.round(tBud / 1000)}k est. tok (${util}%)`;
    if (bFillEl) {
      bFillEl.style.width = `${util}%`;
      bFillEl.className = `office-budget-fill ${isHold ? "exceeded" : (isWarn ? "warning" : "")}`;
    }
    if (bPillEl) {
      bPillEl.textContent = isHold ? "HOLD (100%)" : (isWarn ? "WARN (80%+)" : "OK");
      bPillEl.className = `office-budget-pill ${isHold ? "exceeded" : (isWarn ? "warning" : "")}`;
    }
  }
  renderOfficeControlPanes({ tickets: state.tickets || {}, routines: (state.office_control || {}).routines, para_memory: (state.office_control || {}).para || (state.office_control || {}).para_memory });

  document.querySelectorAll(".office-desk-card[data-office-role]").forEach((card) => {
    card.addEventListener("click", () => {
      const rid = card.getAttribute("data-office-role");
      if (!rid) return;
      _selectedOfficeRole = rid;
      _officeAutoFollow = false;
      const af = document.getElementById("office-auto-follow");
      if (af) af.checked = false;
      if (_lastOfficeState) {
        renderVirtualOfficeStage(_lastOfficeState);
      }
    });
  });

  renderOfficeRoleInspector(state);
  requestAnimationFrame(() => renderOfficeWires(state.current_handoff || null));
}

async function fetchOfficeStatusOnce(runId = "", taskId = "", fromPoll = false) {
  try {
    let url = `${API_BASE}/api/team/status`;
    if (runId) url += `?run_id=${encodeURIComponent(runId)}`;
    else if (taskId) url += `?task_id=${encodeURIComponent(taskId)}`;
    const res = await fetch(url);
    if (!res.ok) return null;
    const data = await res.json();
    if (data && data.success) {
      renderVirtualOfficeStage(data);
      if (data.office_control) {
        _lastOfficeControlSnapshot = { ...(data.office_control || {}), budget: data.budget || (data.office_control || {}).budget };
        renderOfficeControlPanes({ ...data.office_control, tickets: data.tickets });
      }
      if (!fromPoll && data.run_id && data.status === "RUNNING") {
        _activeOfficeRunId = data.run_id;
        ensureOfficePolling(data.run_id, "");
      }
      return data;
    }
  } catch (err) {
    console.error("Office status poll error:", err);
  }
  return null;
}

function applyOfficeStatusSnapshot(snap) {
  if (!snap || typeof snap !== "object") return;
  renderVirtualOfficeStage(snap);
  if (snap.office_control) {
    _lastOfficeControlSnapshot = { ...(snap.office_control || {}), budget: snap.budget || (snap.office_control || {}).budget };
    renderOfficeControlPanes({ ...snap.office_control, tickets: snap.tickets });
  }
  if (Array.isArray(snap.messages) && snap.messages.length > 0 && teamActivityFeed) {
    renderTeamMessages(snap.messages);
  }
  if (snap.plan || snap.explorer_findings || snap.specialist_assets || snap.qa_verdict || (snap.code_updates && Object.keys(snap.code_updates).length > 0)) {
    currentDeliverables = {
      plan: snap.plan || currentDeliverables.plan || "",
      specialist: snap.specialist_assets || currentDeliverables.specialist || "",
      code: (snap.code_updates && Object.keys(snap.code_updates).length > 0) ? snap.code_updates : (currentDeliverables.code || {}),
      qa: snap.qa_verdict || currentDeliverables.qa || "",
      explorer_findings: snap.explorer_findings || currentDeliverables.explorer_findings || "",
      citations: snap.citations || currentDeliverables.citations || [],
      critical_files: snap.critical_files || currentDeliverables.critical_files || [],
      debug_report: snap.debug_report || currentDeliverables.debug_report || {},
    };
  }
  const st = String(snap.status || "").toUpperCase();
  if (st === "RUNNING" && snap.run_id && !_activeOfficeSubscription) {
    _activeOfficeRunId = snap.run_id;
    ensureOfficePolling(snap.run_id, "");
  } else if (st === "COMPLETED" || st === "FAILED" || st === "CANCELLED") {
    const sub = _activeOfficeSubscription;
    const expectedRunId = sub ? (sub.runId || (sub.taskId ? `cowork_${sub.taskId}` : "")) : "";
    if (!expectedRunId || !snap.run_id || snap.run_id === expectedRunId) {
      _activeOfficeSubscription = null;
      _officeFallbackPoller.stop();
      _activeOfficeRunId = "";
      if (btnRunTeam) btnRunTeam.disabled = false;
      if (st === "COMPLETED") {
        if (typeof renderDeliverableTab === "function") renderDeliverableTab("plan");
        if (activeProjectPath && typeof loadProjectFiles === "function") loadProjectFiles(activeProjectPath);
      }
      if (typeof loadCoworkData === "function") loadCoworkData();
      if (sub && typeof sub.onComplete === "function") {
        sub.onComplete(snap);
      }
    }
  }
}

function ensureOfficePolling(runId = "", taskId = "", onComplete = null) {
  _activeOfficeSubscription = { runId, taskId, onComplete };
  if (!_sseConnected && !isAppWindowHidden()) {
    _officeFallbackPoller.start(false);
  } else {
    _officeFallbackPoller.stop();
  }
}

async function startAsyncOfficeAction(endpoint, payload, opts = {}) {
  const triggerBtn = opts.triggerBtn || btnRunTeam;
  if (triggerBtn) triggerBtn.disabled = true;
  if (btnRunTeam) btnRunTeam.disabled = true;
  _officeAutoFollow = true;
  const af = document.getElementById("office-auto-follow");
  if (af) af.checked = true;
  showToast(opts.startLabel || "Starting Virtual Software Office flow...", "info");

  if (teamActivityFeed) {
    teamActivityFeed.innerHTML = `
      <div class="fipa-msg-card inform">
        <div class="fipa-header">
          <span class="fipa-badge">COORDINATOR</span>
          <span class="fipa-agents">HUGUR MultiAgentTeam &rarr; Virtual Office</span>
        </div>
        <div class="fipa-body">${escapeHtml(opts.startLabel || "Dispatching across engineering desks...")}</div>
      </div>
    `;
  }

  try {
    const res = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, async_mode: true }),
    });
    const data = await res.json();
    if (!data.success) {
      if (triggerBtn) triggerBtn.disabled = false;
      if (btnRunTeam) btnRunTeam.disabled = false;
      showToast(data.error || "Workflow failed to start", "error");
      return;
    }
    _activeOfficeRunId = data.run_id || "";
    renderVirtualOfficeStage(data);
    ensureOfficePolling(_activeOfficeRunId, "", (finalSnap) => {
      if (triggerBtn) triggerBtn.disabled = false;
      if (btnRunTeam) btnRunTeam.disabled = false;
      if (finalSnap.status === "COMPLETED") {
        if (opts.deliverableTab && typeof renderDeliverableTab === "function") {
          renderDeliverableTab(opts.deliverableTab);
          delivTabBtns.forEach(b => b.classList.toggle("active", b.dataset.tab === opts.deliverableTab));
        }
        showToast(opts.doneTitle || "Workflow completed!", "success", opts.doneTitle || "Done");
        showSystemNotification("HUGUR Software Office", `${opts.doneTitle || "Task finished"} cleanly.`);
      } else {
        showToast(finalSnap.error || `Workflow ${String(finalSnap.status || "stopped").toLowerCase()}`, "error");
      }
    });
  } catch (err) {
    if (triggerBtn) triggerBtn.disabled = false;
    if (btnRunTeam) btnRunTeam.disabled = false;
    showToast(`Connection error: ${err.message}`, "error");
  }
}

async function startAsyncTeamSprint({ task, project_dir = "", runbook = "auto", model = "", cowork_task_id = "" }) {
  if (!task) return;
  await startAsyncOfficeAction(`${API_BASE}/api/team/run`, {
    task,
    project_dir,
    runbook,
    model,
    cowork_task_id,
  }, {
    triggerBtn: btnRunTeam,
    startLabel: `Starting Virtual Software Office sprint for: "${task}"...`,
    doneTitle: "Sprint Complete",
    deliverableTab: "plan",
  });
}

async function loadTeamRoster() {
  try {
    const res = await fetch(`${API_BASE}/api/team/roster`);
    const data = await res.json();
    if (data.success) {
      teamRosterData = data.roster;
      renderTeamRoster(data.roster, data.available_models);
    }
  } catch (err) {
    console.error("Failed to load team roster:", err);
  }
}

function buildGroupedModelOptionsHtml(selectedValue = "", includeWorkstationDefault = false, localList = null) {
  const isOffline = Boolean(toggleInternet && !toggleInternet.checked);
  const localRaw = Array.isArray(localList) ? localList : (Array.isArray(availableModels) ? availableModels : []);
  const localNames = localRaw
    .map((m) => (typeof m === "string" ? m : (m?.name || "")))
    .filter(Boolean);

  let html = "";
  if (includeWorkstationDefault) {
    const activeLbl = activeModel ? `Use Active Workstation Model (${escapeHtml(activeModel)})` : "Use Active Workstation Model";
    html += `<option value="" ${!selectedValue ? "selected" : ""}>${activeLbl}</option>`;
  }

  if (localNames.length > 0) {
    html += `<optgroup label="Local Installed Models (Ollama)">`;
    localNames.forEach((m) => {
      html += `<option value="${escapeHtml(m)}" ${m === selectedValue ? "selected" : ""}>${escapeHtml(m)}</option>`;
    });
    html += `</optgroup>`;
  }

  (window.__cloudProviders || []).forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const isUsable = (prov.key_count && prov.key_count > 0) || isZeroKey || Boolean(prov.has_key);
    const modelsList = prov.models || [];
    if (isUsable && modelsList.length > 0) {
      const provName = prov.name || (prov.id || "CLOUD").toUpperCase();
      const tag = isZeroKey && !(prov.key_count > 0) ? "Zero-Key Free" : "Cloud";
      html += `<optgroup label="${escapeHtml(provName)} (${tag}${isOffline ? " - Offline" : ""})">`;
      modelsList.forEach((cm) => {
        const disabledAttr = isOffline ? "disabled" : "";
        html += `<option value="${escapeHtml(cm)}" ${disabledAttr} ${cm === selectedValue ? "selected" : ""}>${escapeHtml(cm)} (${escapeHtml(provName)})</option>`;
      });
      html += `</optgroup>`;
    }
  });

  const customList = window.__configuredCloudModels || [];
  if (customList.length > 0) {
    html += `<optgroup label="Custom Cloud Endpoints${isOffline ? " (Offline)" : ""}">`;
    customList.forEach((cm) => {
      const disabledAttr = isOffline ? "disabled" : "";
      html += `<option value="${escapeHtml(cm.model_name)}" ${disabledAttr} ${cm.model_name === selectedValue ? "selected" : ""}>${escapeHtml(cm.model_name)} (Custom Cloud)</option>`;
    });
    html += `</optgroup>`;
  }

  return html;
}

function renderTeamRoster(roster, availableModels) {
  window.__lastTeamRosterState = { roster, availableModels };
  teamRosterCards.innerHTML = "";
  roster.forEach((member) => {
    const card = document.createElement("div");
    card.className = "team-role-card";
    
    const iconSvg = member.role === "project_manager" ? SVG_ICONS.pm :
                    member.role === "senior_developer" ? SVG_ICONS.dev :
                    member.role === "specialist_developer" ? SVG_ICONS.specialist :
                    member.role === "explorer" ? `<svg class="role-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>` :
                    member.role === "planner" ? `<svg class="role-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line><polyline points="10 9 9 9 8 9"></polyline></svg>` :
                    member.role === "debugger" ? `<svg class="role-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect width="8" height="14" x="8" y="5" rx="4"></rect><path d="m19 7-3 2"></path><path d="m5 7 3 2"></path><path d="m19 19-3-2"></path><path d="m5 19 3-2"></path><path d="M20 13h-4"></path><path d="M4 13h4"></path><path d="m10 4 1 2"></path><path d="m14 4-1 2"></path></svg>` :
                    SVG_ICONS.qa;

    const modelOptions = buildGroupedModelOptionsHtml(member.current_model, false, availableModels);

    card.innerHTML = `
      <div class="role-card-header">
        <div class="role-icon-box">${iconSvg}</div>
        <div class="role-title-box">
          <span class="role-title">${escapeHtml(member.title)}</span>
          <span class="role-tag">${escapeHtml(member.role)}</span>
        </div>
      </div>
      <div class="role-desc">${escapeHtml(member.description)}</div>
      <div class="role-assignment">
        <label>Assigned Model:</label>
        <select class="role-model-select font-mono-target" data-role="${member.role}">
          ${modelOptions}
        </select>
      </div>
    `;

    const select = card.querySelector(".role-model-select");
    select.addEventListener("change", async (e) => {
      const newModel = e.target.value;
      try {
        const res = await fetch(`${API_BASE}/api/team/assign`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role: member.role, model: newModel }),
        });
        const d = await res.json();
        if (d.success) {
          showToast(`Assigned ${newModel} to ${member.title}`, "success");
          fetchOfficeStatusOnce(_activeOfficeRunId, "");
        }
      } catch (err) {
        showToast(`Assignment failed: ${err.message}`, "error");
      }
    });

    teamRosterCards.appendChild(card);
  });
}

function renderTeamMessages(messages) {
  teamActivityFeed.innerHTML = "";
  if (!messages || messages.length === 0) {
    teamActivityFeed.innerHTML = `<div class="text-muted feed-placeholder">Sprint completed without FIPA-ACL log.</div>`;
    return;
  }

  messages.forEach((msg) => {
    const card = document.createElement("div");
    const perf = (msg.performative || "inform").toLowerCase();
    card.className = `fipa-msg-card ${perf}`;
    card.innerHTML = `
      <div class="fipa-header">
        <span class="fipa-badge">[${escapeHtml(msg.performative || "INFORM")}]</span>
        <span class="fipa-agents"><strong>${escapeHtml(msg.sender)}</strong> &rarr; <strong>${escapeHtml(msg.recipient)}</strong></span>
      </div>
      <div class="fipa-body">${escapeHtml(msg.content)}</div>
    `;
    teamActivityFeed.appendChild(card);
  });
  teamActivityFeed.scrollTop = teamActivityFeed.scrollHeight;
}

function renderDeliverableTab(tab) {
  if (tab === "plan") {
    let html = renderScrollableCodeRegion(
      escapeHtml(currentDeliverables.plan || "No WBS plan generated yet."),
      { label: "WBS plan deliverable" }
    );
    const crit = currentDeliverables.critical_files || [];
    if (crit.length > 0) {
      html = `<div class="mb-3"><h4>Critical Files for Implementation (${crit.length}):</h4><ul>` +
             crit.map(f => `<li><code>${escapeHtml(f)}</code></li>`).join("") +
             `</ul></div>` + html;
    }
    teamDeliverableView.innerHTML = html;
  } else if (tab === "explore") {
    const cites = currentDeliverables.citations || [];
    let html = `<div class="mb-3"><strong>Scout Findings:</strong>${renderScrollableCodeRegion(
      escapeHtml(currentDeliverables.explorer_findings || "No codebase citations scouted."),
      { label: "Scout findings deliverable" }
    )}</div>`;
    if (cites.length > 0) {
      html += `<h4>Matching Code Citations (${cites.length}):</h4><ul class="citation-list">`;
      cites.forEach(c => {
        html += `<li><code>${escapeHtml(c)}</code></li>`;
      });
      html += `</ul>`;
    }
    teamDeliverableView.innerHTML = html;
  } else if (tab === "specialist") {
    teamDeliverableView.innerHTML = renderScrollableCodeRegion(
      escapeHtml(currentDeliverables.specialist || "No specialist assets generated."),
      { label: "Specialist assets deliverable" }
    );
  } else if (tab === "code") {
    const files = currentDeliverables.code || {};
    const keys = Object.keys(files);
    if (keys.length === 0) {
      teamDeliverableView.innerHTML = `<div class="text-muted">No synthesized code files.</div>`;
      return;
    }
    let html = "";
    keys.forEach((f) => {
      html += `<h4>File: <code>${escapeHtml(f)}</code></h4>`;
      html += renderScrollableCodeRegion(escapeHtml(files[f]), {
        label: `Synthesized code (${f})`,
        wrapInCode: true,
      });
    });
    teamDeliverableView.innerHTML = html;
  } else if (tab === "qa") {
    teamDeliverableView.innerHTML = renderScrollableCodeRegion(
      escapeHtml(currentDeliverables.qa || "No QA verdict available."),
      { label: "QA verdict deliverable" }
    );
  } else if (tab === "debug") {
    const dReport = currentDeliverables.debug_report || {};
    const hyps = dReport.hypotheses || [];
    if (!dReport.bug && hyps.length === 0) {
      teamDeliverableView.innerHTML = `<div class="text-muted">No active runtime debugging report. Debug engine triggers automatically on QA revision or via manual debug.</div>`;
      return;
    }
    let html = `<div class="mb-2"><strong>Target Defect:</strong> <code>${escapeHtml(dReport.bug || "Unknown")}</code></div>`;
    if (dReport.confirmed_root_cause) {
      html += `<div class="mb-3" style="color:var(--accent-color);"><strong>Confirmed Root Cause:</strong> ${escapeHtml(dReport.confirmed_root_cause)}</div>`;
    }
    if (hyps.length > 0) {
      const hypHeadingId = "deliverable-hypothesis-heading";
      html += `<h4 id="${hypHeadingId}">Hypothesis Evaluation Table:</h4>`;
      const hypRows = hyps.map((h) => {
        const badgeClass = h.status === "CONFIRMED" ? "text-success" : "text-danger";
        return `<tr><td><strong>${escapeHtml(h.id)}</strong></td><td>${escapeHtml(h.hypothesis)}</td><td class="${badgeClass}"><strong>${escapeHtml(h.status)}</strong></td></tr>`;
      });
      html += renderAccessibleTable(
        ["ID", "Falsifiable Hypothesis", "Status"],
        hypRows,
        {
          wrapperClass: "md-table-wrap mb-3",
          tableClass: "data-table",
          caption: "Hypothesis Evaluation Table",
          ariaLabelledBy: hypHeadingId,
        }
      );
    }
    if (dReport.fix) {
      html += `<h4>Verified Fix (Instrumentations Cleaned):</h4>${renderScrollableCodeRegion(
        escapeHtml(dReport.fix),
        { label: "Verified fix code", wrapInCode: true }
      )}`;
    }
    teamDeliverableView.innerHTML = html;
  }
}

// 5. Plugins & MCPs Hub System
const MCP_PRESETS = {
  github: {
    name: "github-mcp",
    transport: "stdio",
    cmd: "github-mcp-server stdio",
    toolsets: "context,repos,issues,pull_requests",
    read_only: true,
    lockdown_mode: true,
    desc: "Official GitHub MCP Server with modular toolsets, Read-Only & Lockdown guardrails"
  },
  filesystem: {
    name: "filesystem-tools",
    transport: "stdio",
    cmd: "npx @modelcontextprotocol/server-filesystem@2025.3.28 ./",
    toolsets: "files",
    read_only: true,
    lockdown_mode: true,
    desc: "Local workspace sandboxed file inspection and editing"
  },
  git: {
    name: "git-tools",
    transport: "stdio",
    cmd: "uvx mcp-server-git",
    toolsets: "git",
    read_only: true,
    lockdown_mode: true,
    desc: "Local git status, diff, log, and branch inspection"
  },
  fetch: {
    name: "web-fetch",
    transport: "stdio",
    cmd: "uvx mcp-server-fetch",
    toolsets: "web",
    read_only: true,
    lockdown_mode: true,
    desc: "Direct web page content extraction and Markdown scraping"
  },
  memory: {
    name: "memory-graph",
    transport: "stdio",
    cmd: "npx @modelcontextprotocol/server-memory@2025.3.28",
    toolsets: "knowledge_graph",
    read_only: false,
    lockdown_mode: true,
    desc: "Knowledge graph persistence across multi-turn sessions"
  },
  sqlite: {
    name: "sqlite-db",
    transport: "stdio",
    cmd: "npx @modelcontextprotocol/server-sqlite@2025.3.28 --db ./workspace.db",
    toolsets: "sql",
    read_only: true,
    lockdown_mode: true,
    desc: "Relational database schema inspection and SQL queries"
  },
  sse: {
    name: "remote-mcp-stream",
    transport: "sse",
    cmd: "http://127.0.0.1:8000/sse",
    toolsets: "",
    read_only: true,
    lockdown_mode: true,
    desc: "Remote Streamable HTTP / SSE MCP capability provider"
  },
  context7: {
    name: "context7-docs",
    transport: "stdio",
    cmd: "npx -y @upstash/context7-mcp",
    toolsets: "docs,libraries",
    read_only: true,
    lockdown_mode: true,
    desc: "Upstash Context7: live version-specific documentation MCP server"
  },
  playwright: {
    name: "playwright-browser",
    transport: "stdio",
    cmd: "npx -y @playwright/mcp@latest",
    toolsets: "browser,accessibility_tree,e2e",
    read_only: false,
    lockdown_mode: true,
    desc: "Microsoft Playwright MCP: fast browser automation via accessibility tree"
  },
  devtools: {
    name: "chrome-devtools",
    transport: "stdio",
    cmd: "npx -y chrome-devtools-mcp@latest",
    toolsets: "devtools,network,dom,performance",
    read_only: true,
    lockdown_mode: true,
    desc: "Official Chrome DevTools MCP: DOM, network, console & performance diagnostics"
  },
  markitdown: {
    name: "markitdown-docs",
    transport: "stdio",
    cmd: "uvx markitdown-mcp",
    toolsets: "documents,pdf,office",
    read_only: true,
    lockdown_mode: false,
    desc: "Microsoft MarkItDown MCP: convert PDF, Word, Excel, PPT & HTML to Markdown"
  }
};

const PLUGIN_PRESETS = {
  nextjs: {
    name: "NextJS Architect",
    category: "Web Development",
    desc: "Generates production Next.js 15 App Router components, Tailwind CSS styling, and SSR routes.",
    skill_prompt: "Prefer React Server Components by default, type props strictly, and include Tailwind responsive classes."
  },
  fastapi: {
    name: "FastAPI Backend",
    category: "API & Backend",
    desc: "Scaffolds asynchronous Python FastAPI endpoints, Pydantic schemas, and SQLAlchemy models.",
    skill_prompt: "Use Pydantic v2 BaseModel validation, explicit HTTP status codes, and parameterized SQL queries."
  },
  qa: {
    name: "QA Test Suite",
    category: "Testing & Quality",
    desc: "Generates automated unit, integration, and end-to-end test cases with pytest and Jest.",
    skill_prompt: "Always include negative-control failure tests alongside happy-path assertions."
  },
  security: {
    name: "Security Auditor",
    category: "Security & Guardrails",
    desc: "Scans code for OWASP Top 10 vulnerabilities, leaked API secrets, and unsafe injection patterns.",
    skill_prompt: "Check trust boundaries, input sanitization, SSRF guards, and least-privilege grants first."
  },
  frontend_dev: {
    name: "Agency: Frontend Developer",
    category: "Agency Engineering",
    desc: "Accessibility-first WCAG AA UI, responsive CSS Grid/Flexbox, and zero dead UI controls.",
    skill_prompt: "Build responsive semantic HTML/CSS/JS with WCAG AA contrast, keyboard navigation, clean error states, and zero placeholder controls."
  },
  ux_architect: {
    name: "Agency: UX Architect",
    category: "Agency Design",
    desc: "CSS design tokens, spacing scales, typography hierarchy, and light/dark theme parity.",
    skill_prompt: "Define CSS custom property tokens, responsive breakpoints, and light/dark parity before feature implementation."
  },
  reality_checker: {
    name: "Agency: Reality Checker & Evidence QA",
    category: "Agency QA",
    desc: "Evidence-obsessed quality gatekeeper rejecting stubbed code and requiring concrete verification proof.",
    skill_prompt: "Default to NEEDS WORK until syntax, edge cases, interactive event wiring, and requirements are verified end-to-end."
  }
};

let _mcpPromptsSyncInFlight = null;

async function syncDynamicMcpPromptsToSlashCommands() {
  if (_mcpPromptsSyncInFlight) {
    return _mcpPromptsSyncInFlight;
  }
  const run = (async () => {
    try {
      const pq = encodeURIComponent(activeProjectPath || "");
      const res = await fetch(`${API_BASE}/api/mcp/prompts?project_path=${pq}`);
      const data = await res.json();
      if (!data || !data.success) return;
      refreshSkillSlashCommands(data.plugin_commands || [], data.prompts || []);
    } catch (_) {
      // Non-fatal slash-command sync failure; next trigger will retry.
    } finally {
      if (_mcpPromptsSyncInFlight === run) {
        _mcpPromptsSyncInFlight = null;
      }
    }
  })();
  _mcpPromptsSyncInFlight = run;
  return run;
}

function setupSkills() {
  setupMcpForm();
  setupPluginForm();

  const btnScanExt = document.getElementById("btn-scan-external-skills");
  if (btnScanExt) {
    btnScanExt.addEventListener("click", () => {
      if (!activeProjectPath) {
        showToast("Select or attach an Active Project folder in the top bar first to scan .claude/.cursor skills.", "warning", "Workspace Needed");
        return;
      }
      _scanExternalWorkspaceSkills = !_scanExternalWorkspaceSkills;
      btnScanExt.textContent = _scanExternalWorkspaceSkills ? "Hide .claude / .cursor Scans" : "Scan .claude / .cursor Skills";
      invalidateSkillsCache();
    });
  }

  const btnFirewall = document.getElementById("btn-mcp-firewall-log");
  if (btnFirewall) {
    btnFirewall.addEventListener("click", async () => {
      try {
        const res = await fetch(`${API_BASE}/api/mcp/firewall`);
        const data = await res.json();
        const events = (data && data.events) || [];
        const body = events.length
          ? events.map((ev) => `#${ev.seq} [${ev.allowed ? "ALLOW" : "DENY"}] ${ev.server}:${ev.tool} (${ev.risk}, tainted=${ev.tainted}) -> ${ev.reason} (${ev.duration_ms}ms)`).join("\n")
          : "No MCP tool calls recorded in ToolFirewall yet during this session.";
        await showPaiAlert({
          title: "MCP Tool Firewall & Audit Log",
          badge: "Audit",
          badgeTone: "info",
          message: "Recent MCP tool decisions governed by Capability Broker & Lockdown policy:",
          code: body,
          copyable: true,
        });
      } catch (err) {
        showToast(`Failed to read firewall log: ${err.message}`, "error");
      }
    });
  }

  // MCP 1-Click Preset Buttons — insert canonical mcp.json server block into editor
  document.querySelectorAll(".btn-mcp-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const presetKey = btn.dataset.preset;
      const p = MCP_PRESETS[presetKey];
      if (!p || !mcpJsonEditor) return;
      let doc = { mcpServers: {} };
      try {
        const parsed = JSON.parse(mcpJsonEditor.value || "{}");
        if (parsed && typeof parsed === "object" && parsed.mcpServers && typeof parsed.mcpServers === "object") {
          doc = parsed;
        }
      } catch (_) {
        doc = { mcpServers: {} };
      }

      const entry = {};
      if (p.transport === "sse" || p.transport === "http" || p.transport === "streamable_http") {
        entry.url = p.cmd;
      } else {
        const parts = String(p.cmd || "").trim().split(/\s+/).filter(Boolean);
        entry.command = parts[0] || "";
        if (parts.length > 1) {
          entry.args = parts.slice(1);
        }
        if (presetKey === "github") {
          entry.env = { GITHUB_PERSONAL_ACCESS_TOKEN: "${VAULT:github_token}" };
        }
      }
      if (p.toolsets) {
        const tsList = String(p.toolsets).split(",").map((s) => s.trim()).filter(Boolean);
        if (tsList.length) entry.toolsets = tsList;
      }
      if (p.read_only) entry.readOnly = true;
      if (p.lockdown_mode !== false) entry.lockdownGuard = true;
      if (p.desc) entry.description = p.desc;

      doc.mcpServers[p.name] = entry;
      mcpJsonEditor.value = JSON.stringify(doc, null, 2);
      lintMcpJsonEditor();
      showToast(`Inserted "${p.name}" preset into mcp.json — click Probe Changes or Validate & Apply.`, "info", "MCP Preset Inserted");
      mcpJsonEditor.focus();
    });
  });

  // Plugin 1-Click Preset Buttons
  document.querySelectorAll(".btn-plugin-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const presetKey = btn.dataset.preset;
      const p = PLUGIN_PRESETS[presetKey];
      if (!p) return;
      pluginNameInput.value = p.name;
      pluginCatInput.value = p.category;
      pluginDescInput.value = p.desc;
      const skEl = document.getElementById("plugin-skill-input");
      if (skEl) skEl.value = p.skill_prompt || "";
      showToast(`Applied preset: ${p.name}`, "info", "Plugin Preset Loaded");
      pluginDescInput.focus();
    });
  });
}

let eccSkillsCatalog = [];

function renderEccSkillsLibrary(query = "") {
  const grid = document.getElementById("ecc-skills-grid");
  const badge = document.getElementById("ecc-skills-count-badge");
  if (badge) {
    badge.textContent = `${eccSkillsCatalog.length} ECC Skills Active`;
  }
  if (!grid) return;
  const q = String(query || "").trim().toLowerCase();
  const matched = q
    ? eccSkillsCatalog.filter((s) =>
        `${s.name || ""} ${s.slug || ""} ${s.category || ""} ${s.description || ""} ${(s.tags || []).join(" ")}`.toLowerCase().includes(q)
      )
    : eccSkillsCatalog;
  const shown = matched.slice(0, 18);
  grid.innerHTML = "";
  if (shown.length === 0) {
    grid.innerHTML = `<div class="text-muted p-3">No matching ECC skills found.</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  shown.forEach((sk) => {
    const card = document.createElement("div");
    card.className = "skill-card active";
    card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-title-group">
            <span class="skill-name">${escapeHtml(sk.name || sk.id)}</span>
            <span class="skill-cat">${escapeHtml(sk.category || "ECC Skill")}</span>
          </div>
        </div>
        <span class="skill-usage-badge agency">JIT</span>
      </div>
      <div class="skill-desc">${escapeHtml(sk.description || "")}</div>
      <div class="skill-footer">
        <span class="mcp-policy-pill live">${escapeHtml(sk.trust_badge || "VERIFIED")} (${Number(sk.trust_score || 95)})</span>
      </div>
    `;
    frag.appendChild(card);
  });
  grid.appendChild(frag);
}

let _skillsCacheData = null;
let _skillsCacheKey = null;
let _skillsCacheDirty = true;
let _skillsRenderedKey = null;
let _skillsCacheVersion = 0;
let skillsInFlight = null;
let _skillsInFlightKey = null;

function _getSkillsCacheKey() {
  return `${activeProjectPath || ""}::${_scanExternalWorkspaceSkills ? "1" : "0"}`;
}

function _renderSkillsPayload(data, cacheKey) {
  renderSkillsList(Array.isArray(data.skills) ? data.skills : []);
  if (Array.isArray(data.ecc_skills)) {
    eccSkillsCatalog = data.ecc_skills;
    const searchEl = document.getElementById("ecc-skills-search-input");
    if (searchEl && !searchEl._wired) {
      searchEl._wired = true;
      searchEl.addEventListener("input", () => renderEccSkillsLibrary(searchEl.value));
    }
    renderEccSkillsLibrary(searchEl ? searchEl.value : "");
  }
  _skillsRenderedKey = cacheKey;
}

function invalidateSkillsCache({ refreshIfActive = true } = {}) {
  _skillsCacheVersion += 1;
  _skillsCacheDirty = true;
  _skillsCacheData = null;
  _skillsCacheKey = null;
  _skillsRenderedKey = null;
  if (refreshIfActive && isSkillsViewActive()) {
    return loadSkills(true);
  }
  return null;
}

async function loadSkills(forceRefresh = false) {
  const cacheKey = _getSkillsCacheKey();
  if (!forceRefresh && !_skillsCacheDirty && _skillsCacheData && _skillsCacheKey === cacheKey) {
    if (isSkillsViewActive() && _skillsRenderedKey !== cacheKey) {
      _renderSkillsPayload(_skillsCacheData, cacheKey);
    }
    return _skillsCacheData;
  }
  if (skillsInFlight && !forceRefresh && _skillsInFlightKey === cacheKey) {
    return skillsInFlight;
  }

  const reqVersion = _skillsCacheVersion;
  const requestPromise = (async () => {
    try {
      const pq = encodeURIComponent(activeProjectPath || "");
      const extQ = _scanExternalWorkspaceSkills ? "1" : "0";
      const res = await fetch(`${API_BASE}/api/skills?project_path=${pq}&scan_external=${extQ}`);
      const data = await res.json();
      if (data && data.success) {
        if (reqVersion === _skillsCacheVersion && cacheKey === _getSkillsCacheKey()) {
          _skillsCacheData = data;
          _skillsCacheKey = cacheKey;
          _skillsCacheDirty = false;
          if (isSkillsViewActive()) {
            _renderSkillsPayload(data, cacheKey);
          } else {
            _skillsRenderedKey = null;
          }
        }
        syncDynamicMcpPromptsToSlashCommands();
        return data;
      }
    } catch (err) {
      console.error("Failed to load skills:", err);
    }
    return _skillsCacheData;
  })();

  skillsInFlight = requestPromise;
  _skillsInFlightKey = cacheKey;
  try {
    return await requestPromise;
  } finally {
    if (skillsInFlight === requestPromise) {
      skillsInFlight = null;
      _skillsInFlightKey = null;
    }
  }
}

function renderAgencyDivisionOptions() {
  const divSelect = document.getElementById("agency-division-filter");
  const countBadge = document.getElementById("agency-count-badge");
  if (countBadge) {
    countBadge.textContent = `${agencyCatalog.length} Specialist Roles`;
  }
  if (!divSelect) return;
  const currentVal = divSelect.value || "all";
  divSelect.innerHTML = `<option value="all">All Divisions (${agencyCatalog.length})</option>`;
  agencyDivisions.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.division;
    opt.textContent = `${d.division.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())} (${d.count})`;
    divSelect.appendChild(opt);
  });
  divSelect.value = currentVal;
  if (!divSelect._wired) {
    divSelect._wired = true;
    divSelect.addEventListener("change", () => renderAgencyDirectory());
  }
  const searchEl = document.getElementById("agency-search-input");
  if (searchEl && !searchEl._wired) {
    searchEl._wired = true;
    searchEl.addEventListener("input", () => renderAgencyDirectory());
  }
}

function renderAgencyDirectory() {
  const grid = document.getElementById("agency-catalog-grid");
  if (!grid) return;
  const searchEl = document.getElementById("agency-search-input");
  const divEl = document.getElementById("agency-division-filter");
  const q = searchEl ? searchEl.value : "";
  const div = divEl ? divEl.value : "all";
  const matches = getFilteredAgencyAgents(q, div, 90);
  grid.innerHTML = "";
  if (matches.length === 0) {
    grid.innerHTML = `<div class="text-muted p-3">No matching specialist agents found.</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  matches.forEach((ag) => {
    const handle = ag.short_alias || ag.id;
    const card = document.createElement("div");
    card.className = "skill-card agency-role-card";
    card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-title-group">
            <span class="skill-name">${escapeHtml(ag.name)}</span>
            <span class="skill-cat font-mono-target">@${escapeHtml(handle)} &bull; ${escapeHtml(ag.division || "")}</span>
          </div>
        </div>
        <span class="skill-usage-badge agency">${escapeHtml(ag.nexus_role || "specialist")}</span>
      </div>
      <div class="skill-desc">${escapeHtml(ag.description || "")}</div>
      <div class="agency-role-actions">
        <button type="button" class="btn btn-primary btn-sm btn-use-agency-chat">@ Use in Chat</button>
        <button type="button" class="btn btn-secondary btn-sm btn-activate-agency-skill">Activate as Skill</button>
      </div>
    `;
    card.querySelector(".btn-use-agency-chat").addEventListener("click", () => {
      switchTab("chat");
      if (chatInput) {
        const existing = chatInput.value.trim();
        chatInput.value = existing ? `${existing} @${handle} ` : `@${handle} `;
        chatInput.focus();
        chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
      }
      showToast(`Inserted @${handle} into Chat. Add your prompt or mention additional agents.`, "info");
    });
    card.querySelector(".btn-activate-agency-skill").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/agents/activate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: ag.id, enabled: true }),
        });
        const d = await res.json();
        if (d.success) {
          showToast(d.message || `Activated @${handle}`, "success", "Agency Skill Saved");
          btn.textContent = "Activated";
          invalidateSkillsCache();
        } else {
          showToast(d.error || "Failed to activate agent", "error");
          btn.disabled = false;
        }
      } catch (err) {
        showToast(`Failed to activate: ${err.message}`, "error");
        btn.disabled = false;
      }
    });
    frag.appendChild(card);
  });
  grid.appendChild(frag);
}

let mcpVerifiedCatalog = [];
let mcpInstalledNamesSet = new Set();

function _formatStarCount(n) {
  const num = Number(n || 0);
  if (num >= 1000) return `${(num / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(num);
}

function renderMcpVerifiedRegistry() {
  const grid = document.getElementById("mcp-verified-registry-grid");
  if (!grid) return;
  const q = (document.getElementById("mcp-registry-search")?.value || "").trim().toLowerCase();
  const filtered = q
    ? mcpVerifiedCatalog.filter((it) =>
        `${it.name || ""} ${it.title || ""} ${it.source || ""} ${it.description || ""} ${(it.toolsets || []).join(" ")}`.toLowerCase().includes(q)
      )
    : mcpVerifiedCatalog;
  grid.innerHTML = "";
  if (filtered.length === 0) {
    grid.innerHTML = `<div class="text-muted p-2">No matching GitHub verified MCP servers found.</div>`;
    return;
  }
  filtered.forEach((item) => {
    const isAdded = mcpInstalledNamesSet.has(String(item.name || "").toLowerCase());
    const stars = Number(item.github_stars || 0);
    const card = document.createElement("div");
    card.className = "mcp-registry-card";
    card.innerHTML = `
      <div class="mcp-reg-head">
        <div class="mcp-reg-title-row">
          <strong>${escapeHtml(item.title || item.name)}</strong>
          <span class="mcp-tier-badge ${(item.trust_tier || "verified").toLowerCase()}">${escapeHtml(item.trust_tier || "Verified")}</span>
          ${stars > 0 ? `<span class="mcp-star-badge" title="GitHub Repository Stars">&#9733; ${_formatStarCount(stars)}</span>` : ""}
        </div>
        <button type="button" class="btn ${isAdded ? "btn-secondary" : "btn-primary"} btn-xs btn-install-mcp-reg" ${isAdded ? "disabled" : ""}>
          ${isAdded ? "Added ✓" : "+ Add MCP"}
        </button>
      </div>
      <div class="mcp-desc">${escapeHtml(item.description || "")}</div>
      <div class="mcp-reg-meta">
        ${item.github_url ? `<a href="${escapeHtml(sanitizeUrl(item.github_url))}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(item.source || "GitHub")}</a>` : `<span class="text-muted">${escapeHtml(item.source || "")}</span>`}
        <code class="mcp-reg-cmd font-mono-target">${escapeHtml(item.command || item.remote_url || "")}</code>
      </div>
    `;
    const btnAdd = card.querySelector(".btn-install-mcp-reg");
    if (btnAdd && !isAdded) {
      btnAdd.addEventListener("click", async () => {
        if (item.requires_secret_ref) {
          // Pre-fill form so user can enter encrypted DPAPI secret cleanly
          if (mcpNameInput) mcpNameInput.value = item.name || "";
          if (mcpTransportSelect) mcpTransportSelect.value = item.transport || "stdio";
          if (mcpCmdInput) mcpCmdInput.value = item.command || "";
          if (mcpDescInput) mcpDescInput.value = item.description || "";
          const tsEl = document.getElementById("mcp-toolsets-input");
          const roEl = document.getElementById("mcp-readonly-check");
          const ldEl = document.getElementById("mcp-lockdown-check");
          const secEl = document.getElementById("mcp-secret-input");
          if (tsEl) tsEl.value = Array.isArray(item.toolsets) ? item.toolsets.join(",") : "";
          if (roEl) roEl.checked = !!item.supports_read_only;
          if (ldEl) ldEl.checked = item.supports_lockdown !== false;
          secEl?.focus();
          showToast(`Loaded "${item.title}". Enter ${item.secret_env_var || "API token"} above (encrypted via DPAPI) and click Save & Connect.`, "info");
          return;
        }
        const ok = await showPaiConfirm({
          title: "Install Verified GitHub MCP Server",
          badge: item.trust_tier || "Verified",
          badgeTone: "info",
          message: `Register "${item.title}" (${item.source}) into HUGUR's capability firewall?`,
          safety: `Command: ${item.command}${item.supports_lockdown ? " [Lockdown Guard Active]" : ""}`,
          confirmText: "Approve & Add",
          cancelText: "Cancel",
        });
        if (!ok) return;
        btnAdd.disabled = true;
        try {
          const res = await fetch(`${API_BASE}/api/mcp/save`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: item.name,
              transport: item.transport || "stdio",
              command: item.command,
              description: item.description,
              toolsets: item.toolsets || [],
              read_only: !!item.supports_read_only,
              lockdown_mode: item.supports_lockdown !== false,
              confirm: true,
            }),
          });
          const d = await res.json();
          if (d.success) {
            showToast(`Added verified MCP server "${item.name}"! Click Connect whenever ready.`, "success");
            loadMcpServers();
          } else {
            showToast(d.error || "Failed to add MCP server", "error");
            btnAdd.disabled = false;
          }
        } catch (err) {
          showToast(`Error adding MCP server: ${err.message}`, "error");
          btnAdd.disabled = false;
        }
      });
    }
    grid.appendChild(card);
  });
}

async function loadMcpVerifiedRegistry(refreshLive = false) {
  const searchEl = document.getElementById("mcp-registry-search");
  const syncBtn = document.getElementById("btn-sync-github-mcp");
  if (searchEl && !searchEl._wired) {
    searchEl._wired = true;
    searchEl.addEventListener("input", () => renderMcpVerifiedRegistry());
  }
  if (syncBtn && !syncBtn._wired) {
    syncBtn._wired = true;
    syncBtn.addEventListener("click", () => loadMcpVerifiedRegistry(true));
  }
  if (refreshLive && syncBtn) {
    syncBtn.disabled = true;
    syncBtn.textContent = "Syncing...";
  }
  try {
    const q = encodeURIComponent((searchEl?.value || "").trim());
    const res = await fetch(`${API_BASE}/api/mcp/registry?q=${q}&refresh=${refreshLive ? "1" : "0"}`);
    const data = await res.json();
    if (data.success && Array.isArray(data.catalog)) {
      mcpVerifiedCatalog = data.catalog;
      renderMcpVerifiedRegistry();
      if (refreshLive && data.message) {
        showToast(data.message, data.synced_live ? "success" : "warning");
      }
    }
  } catch (err) {
    console.error("Failed to load MCP registry:", err);
  } finally {
    if (refreshLive && syncBtn) {
      syncBtn.disabled = false;
      syncBtn.textContent = "Sync GitHub Stars";
    }
  }
}

let _mcpStudioServers = [];
let _mcpStudioLiveTools = [];
let _mcpStudioProbeCache = {};
let _mcpSelectedServerName = "";
let _mcpExpandedToolKeys = new Set();
let _mcpDetectedSecrets = [];

const MCP_VAULT_PLACEHOLDER_RE = /\$\{VAULT:([a-zA-Z0-9_\-:.]+)\}/g;
const MCP_SECRET_KEY_RE = /(api[_-]?key|token|secret|password|passwd|credential|auth|bearer|private[_-]?key|cookie)/i;
const MCP_SECRET_VALUE_RE = /(?:^gh[pousr]_[A-Za-z0-9_]{12,}|^github_pat_[A-Za-z0-9_]{12,}|^sk-[A-Za-z0-9_-]{12,}|^fc-[A-Za-z0-9_-]{10,}|^tvly-[A-Za-z0-9_-]{10,}|^xox[baprs]-[A-Za-z0-9-]{10,}|^AIza[0-9A-Za-z_-]{20,}|^AKIA[0-9A-Z]{16})/;

function detectPlaintextSecretsInMcpJson(configObj) {
  const findings = [];
  if (!configObj || typeof configObj !== "object" || !configObj.mcpServers || typeof configObj.mcpServers !== "object") {
    return findings;
  }
  Object.entries(configObj.mcpServers).forEach(([srvName, srvCfg]) => {
    if (!srvCfg || typeof srvCfg !== "object") return;
    const scanMap = (mapObj, location) => {
      if (!mapObj || typeof mapObj !== "object") return;
      Object.entries(mapObj).forEach(([k, v]) => {
        if (typeof k !== "string" || typeof v !== "string") return;
        const trimmed = v.trim();
        if (!trimmed) return;
        const hasVault = MCP_VAULT_PLACEHOLDER_RE.test(trimmed);
        MCP_VAULT_PLACEHOLDER_RE.lastIndex = 0;
        const residual = trimmed.replace(MCP_VAULT_PLACEHOLDER_RE, "").trim();
        const residualNoScheme = residual.replace(/^(?:bearer|token|basic|apikey)\s*/i, "").trim();
        if (hasVault && !residualNoScheme) return;

        const isKeySecret = MCP_SECRET_KEY_RE.test(k);
        const isValSecret = MCP_SECRET_VALUE_RE.test(residualNoScheme || trimmed);
        if (isKeySecret || isValSecret) {
          const cleanRef = `${srvName}_${k}`.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
          const bearerMatch = location === "headers" ? trimmed.match(/^(Bearer|Token)\s+(.+)$/i) : null;
          findings.push({
            server: srvName,
            location,
            key: k,
            rawValue: trimmed,
            secretValue: bearerMatch ? bearerMatch[2].trim() : trimmed,
            prefix: bearerMatch ? `${bearerMatch[1]} ` : "",
            suggestedRef: cleanRef || "mcp_secret",
          });
        }
      });
    };
    scanMap(srvCfg.env, "env");
    scanMap(srvCfg.headers, "headers");
  });
  return findings;
}

function lintMcpJsonEditor() {
  if (!mcpJsonEditor) return { valid: false, parsed: null, secrets: [] };
  const raw = mcpJsonEditor.value || "";
  let parsed = null;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    _mcpDetectedSecrets = [];
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "INVALID JSON";
      mcpJsonStatusBadge.className = "mcp-status-badge invalid";
    }
    if (mcpJsonErrorBar) {
      mcpJsonErrorBar.textContent = `JSON syntax error: ${err.message}`;
      mcpJsonErrorBar.classList.remove("hidden");
    }
    if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
    return { valid: false, parsed: null, secrets: [] };
  }

  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || !parsed.mcpServers || typeof parsed.mcpServers !== "object" || Array.isArray(parsed.mcpServers)) {
    _mcpDetectedSecrets = [];
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "INVALID SCHEMA";
      mcpJsonStatusBadge.className = "mcp-status-badge invalid";
    }
    if (mcpJsonErrorBar) {
      mcpJsonErrorBar.textContent = 'Root must be a JSON object containing an "mcpServers" object.';
      mcpJsonErrorBar.classList.remove("hidden");
    }
    if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
    return { valid: false, parsed: null, secrets: [] };
  }

  const secrets = detectPlaintextSecretsInMcpJson(parsed);
  _mcpDetectedSecrets = secrets;
  if (mcpJsonErrorBar) {
    mcpJsonErrorBar.textContent = "";
    mcpJsonErrorBar.classList.add("hidden");
  }

  if (secrets.length > 0) {
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "SECRET DETECTED";
      mcpJsonStatusBadge.className = "mcp-status-badge secret";
    }
    if (mcpSecretWarningBanner && mcpSecretWarningText) {
      const labels = secrets.slice(0, 3).map((s) => `${s.server}.${s.location}.${s.key}`).join(", ");
      const extra = secrets.length > 3 ? ` (+${secrets.length - 3} more)` : "";
      mcpSecretWarningText.textContent = `Plaintext secret detected in ${labels}${extra}. Encrypt with DPAPI Vault before applying.`;
      mcpSecretWarningBanner.classList.remove("hidden");
    }
    return { valid: false, parsed, secrets };
  }

  if (mcpJsonStatusBadge) {
    mcpJsonStatusBadge.textContent = "VALID";
    mcpJsonStatusBadge.className = "mcp-status-badge valid";
  }
  if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
  return { valid: true, parsed, secrets: [] };
}

function getInspectorServerList() {
  const byName = new Map();
  (_mcpStudioServers || []).forEach((s) => {
    byName.set(s.name, { ...s });
  });
  Object.entries(_mcpStudioProbeCache || {}).forEach(([name, probe]) => {
    if (!byName.has(name)) {
      byName.set(name, {
        name,
        transport: "stdio",
        enabled: true,
        live_connected: false,
        tools_count: probe.tools_count || 0,
        probed: true,
      });
    }
  });
  return Array.from(byName.values());
}

function wireMcpPolicyToggles(containerEl, selectedSrv) {
  if (!containerEl || !selectedSrv) return;
  const toggle = containerEl.querySelector(".mcp-toggle-input");
  if (toggle) {
    const submitMcpPolicyToggle = async (inputEl, prevVal, nextFlags, modalOpts, successMsg) => {
      const ok = await showPaiConfirm(modalOpts);
      if (!ok) {
        inputEl.checked = prevVal;
        return;
      }
      try {
        const res = await fetch(`${API_BASE}/api/mcp/toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: selectedSrv.name,
            enabled: nextFlags.enabled,
            read_only: nextFlags.read_only,
            lockdown_mode: nextFlags.lockdown_mode,
            confirm: true,
          }),
        });
        const d = await res.json();
        if (d.success) {
          showToast(successMsg, "info");
          loadMcpServers(false);
          if (typeof TrustStateStore !== "undefined") {
            TrustStateStore.syncFromServer();
          }
        } else {
          inputEl.checked = prevVal;
          showToast(`Failed to update MCP policy: ${d.error || "Forbidden"}`, "error");
        }
      } catch (err) {
        inputEl.checked = prevVal;
        showToast(`Failed to update MCP policy: ${err.message}`, "error");
      }
    };

    toggle.addEventListener("change", async (e) => {
      const val = e.target.checked;
      await submitMcpPolicyToggle(
        toggle,
        !val,
        { enabled: val, read_only: !!selectedSrv.read_only, lockdown_mode: !!selectedSrv.lockdown_mode },
        {
          title: val ? "Enable MCP Server" : "Disable MCP Server",
          badge: "MCP Server",
          badgeTone: val ? "info" : "warn",
          message: `${val ? "Enable" : "Disable"} MCP Server "${selectedSrv.name}"?`,
          safety: val
            ? "Enabling this server allows HUGUR to connect and discover its tools."
            : "Disabling this server disconnects it from the active MCP hub.",
          confirmText: val ? "Enable Server" : "Disable Server",
          cancelText: "Cancel",
        },
        `MCP Server "${selectedSrv.name}" ${val ? "enabled" : "disabled"}`
      );
    });

    const readOnlyToggle = containerEl.querySelector(".mcp-readonly-toggle");
    if (readOnlyToggle) {
      readOnlyToggle.addEventListener("change", async (e) => {
        const val = e.target.checked;
        await submitMcpPolicyToggle(
          readOnlyToggle,
          !val,
          { enabled: selectedSrv.enabled !== false, read_only: val, lockdown_mode: !!selectedSrv.lockdown_mode },
          {
            title: val ? "Enable MCP Read-Only Mode" : "Disable MCP Read-Only Mode",
            badge: "MCP Policy",
            badgeTone: val ? "info" : "warn",
            message: `${val ? "Enable" : "Disable"} read-only policy for "${selectedSrv.name}"?`,
            safety: val
              ? "Read-only mode blocks mutating tool calls on this MCP server."
              : "Disabling read-only mode permits mutating tool calls from this MCP server (subject to ToolFirewall confirmation).",
            confirmText: val ? "Enable Read-Only" : "Allow Mutations",
            cancelText: "Cancel",
          },
          `MCP Server "${selectedSrv.name}" read-only mode ${val ? "enabled" : "disabled"}`
        );
      });
    }

    const lockdownToggle = containerEl.querySelector(".mcp-lockdown-toggle");
    if (lockdownToggle) {
      lockdownToggle.addEventListener("change", async (e) => {
        const val = e.target.checked;
        await submitMcpPolicyToggle(
          lockdownToggle,
          !val,
          { enabled: selectedSrv.enabled !== false, read_only: !!selectedSrv.read_only, lockdown_mode: val },
          {
            title: val ? "Enable MCP Lockdown Mode" : "Disable MCP Lockdown Mode",
            badge: "MCP Policy",
            badgeTone: "warn",
            message: `${val ? "Enable" : "Disable"} lockdown mode for "${selectedSrv.name}"?`,
            safety: val
              ? "Lockdown mode restricts this MCP server to tightly audited, low-privilege operations."
              : "Disabling lockdown mode relaxes strict containment guards for this MCP server.",
            confirmText: val ? "Enable Lockdown" : "Disable Lockdown",
            cancelText: "Cancel",
          },
          `MCP Server "${selectedSrv.name}" lockdown mode ${val ? "enabled" : "disabled"}`
        );
      });
    }
  }
}

function renderMcpInspector() {
  if (!mcpInspectorServerStrip || !mcpInspectorToolsList) return;
  const servers = getInspectorServerList();
  const enabledCount = _mcpStudioServers.filter((s) => s.enabled !== false).length;
  const liveCount = _mcpStudioServers.filter((s) => s.live_connected).length;

  if (mcpServersCount) {
    mcpServersCount.textContent = `${liveCount} Connected`;
  }
  const ribbonMcp = document.getElementById("ribbon-mcp-count");
  if (ribbonMcp) {
    ribbonMcp.textContent = `${liveCount} Connected`;
  }

  // Ensure a valid selected server
  if (!_mcpSelectedServerName || !servers.some((s) => s.name === _mcpSelectedServerName)) {
    const firstLive = servers.find((s) => s.live_connected);
    const firstProbed = servers.find((s) => _mcpStudioProbeCache[s.name] && _mcpStudioProbeCache[s.name].ok);
    _mcpSelectedServerName = (firstLive || firstProbed || servers[0] || {}).name || "";
  }

  // Compute inspector summary
  const totalTools = servers.reduce((acc, s) => {
    if (s.live_connected) return acc + Number(s.tools_count || 0);
    const pr = _mcpStudioProbeCache[s.name];
    if (pr && pr.ok) return acc + Number(pr.tools_count || 0);
    return acc;
  }, 0);
  const transports = Array.from(new Set(servers.map((s) => (s.transport === "sse" || s.transport === "http" || s.transport === "streamable_http") ? "HTTP/SSE" : "STDIO")));
  if (mcpInspectorSummary) {
    const tLabel = transports.length ? transports.join(" & ") : "STDIO";
    mcpInspectorSummary.textContent = `${tLabel} · ${totalTools} tools total`;
  }

  // Render server selector pills
  mcpInspectorServerStrip.innerHTML = "";
  if (servers.length === 0) {
    mcpInspectorServerStrip.innerHTML = `<div class="mcp-inspector-empty-inline">No MCP servers configured. Pick a preset or edit mcp.json.</div>`;
  } else {
    servers.forEach((srv) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isSelected = srv.name === _mcpSelectedServerName;
      btn.className = `mcp-server-pill ${isSelected ? "selected" : ""}`;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", isSelected ? "true" : "false");
      btn.dataset.server = srv.name;

      const probe = _mcpStudioProbeCache[srv.name];
      let badgeCls = "mcp-server-pill-badge";
      let badgeTxt = srv.enabled === false ? "DISABLED" : "OFFLINE";
      if (srv.live_connected) {
        badgeCls += " live";
        badgeTxt = `LIVE · ${Number(srv.tools_count || 0)} tools`;
      } else if (probe && probe.ok) {
        badgeCls += " probed";
        badgeTxt = `PROBED · ${Number(probe.tools_count || 0)} tools`;
      } else if (probe && !probe.ok) {
        badgeTxt = "PROBE ERR";
      }

      btn.innerHTML = `<span>${escapeHtml(srv.name)}</span><span class="${badgeCls}">${escapeHtml(badgeTxt)}</span>`;
      btn.addEventListener("click", () => {
        _mcpSelectedServerName = srv.name;
        renderMcpInspector();
      });
      mcpInspectorServerStrip.appendChild(btn);
    });
  }

  // Render selected server bar
  const selectedSrv = servers.find((s) => s.name === _mcpSelectedServerName) || null;
  if (mcpInspectorServerBar && mcpInspectorServerBadges) {
    if (!selectedSrv) {
      mcpInspectorServerBar.classList.add("hidden");
    } else {
      mcpInspectorServerBar.classList.remove("hidden");
      const isSaved = _mcpStudioServers.some((s) => s.name === selectedSrv.name);
      const transLabel = (selectedSrv.transport === "sse" || selectedSrv.transport === "http" || selectedSrv.transport === "streamable_http") ? "HTTP/SSE" : "STDIO";
      const policyControlsHtml = isSaved
        ? `
          <label class="mcp-policy-toggle-label enable-toggle${selectedSrv.enabled !== false ? " is-active" : ""}" title="Enable or disable this MCP server">
            <input type="checkbox" class="mcp-policy-toggle-input mcp-toggle-input" data-name="${escapeHtml(selectedSrv.name)}" ${selectedSrv.enabled !== false ? "checked" : ""} />
            <span>ENABLED</span>
          </label>
          <label class="mcp-policy-toggle-label readonly-toggle${selectedSrv.read_only ? " is-active" : ""}" title="Restrict this MCP server to read-only operations">
            <input type="checkbox" class="mcp-policy-toggle-input mcp-readonly-toggle" data-name="${escapeHtml(selectedSrv.name)}" ${selectedSrv.read_only ? "checked" : ""} />
            <span>READ-ONLY</span>
          </label>
          <label class="mcp-policy-toggle-label lockdown-toggle${selectedSrv.lockdown_mode ? " is-active" : ""}" title="Enable strict lockdown mode for this MCP server">
            <input type="checkbox" class="mcp-policy-toggle-input mcp-lockdown-toggle" data-name="${escapeHtml(selectedSrv.name)}" ${selectedSrv.lockdown_mode ? "checked" : ""} />
            <span>LOCKDOWN</span>
          </label>
        `
        : [
            selectedSrv.read_only ? `<span class="mcp-policy-pill readonly">READ-ONLY</span>` : "",
            selectedSrv.lockdown_mode ? `<span class="mcp-policy-pill lockdown">LOCKDOWN</span>` : "",
          ].filter(Boolean).join(" ");
      const badges = [
        `<span class="transport-badge">${escapeHtml(transLabel)}</span>`,
        policyControlsHtml,
        isSaved ? `<button type="button" class="btn btn-secondary btn-xs btn-mcp-open-policy" data-name="${escapeHtml(selectedSrv.name)}" title="Edit Enabled, Read-Only, and Lockdown flags in Security Drawer">Policy Matrix</button>` : "",
        selectedSrv.has_vault_secret ? `<span class="mcp-policy-pill vault">DPAPI VAULT</span>` : "",
      ].filter(Boolean).join(" ");
      mcpInspectorServerBadges.innerHTML = badges;

      if (isSaved) {
        wireMcpPolicyToggles(mcpInspectorServerBadges, selectedSrv);
        const btnPolicy = mcpInspectorServerBadges.querySelector(".btn-mcp-open-policy");
        if (btnPolicy && typeof TrustStateStore !== "undefined") {
          btnPolicy.addEventListener("click", () => {
            TrustStateStore.openDrawer({ highlightMcpServer: selectedSrv.name });
          });
        }
      }

      if (btnMcpInspectorConnect) {
        btnMcpInspectorConnect.disabled = !isSaved;
        btnMcpInspectorConnect.textContent = selectedSrv.live_connected ? "Refresh" : "Connect";
      }
    }
  }

  // Render tools list for selected server
  const filterQ = (mcpToolFilterInput?.value || "").trim().toLowerCase();
  let tools = [];
  if (_mcpSelectedServerName) {
    const liveToolsForSrv = (_mcpStudioLiveTools || []).filter((t) => t.server === _mcpSelectedServerName);
    if (liveToolsForSrv.length > 0) {
      tools = liveToolsForSrv;
    } else if (_mcpStudioProbeCache[_mcpSelectedServerName] && Array.isArray(_mcpStudioProbeCache[_mcpSelectedServerName].tools)) {
      tools = _mcpStudioProbeCache[_mcpSelectedServerName].tools;
    }
  }
  if (filterQ) {
    tools = tools.filter((t) => {
      const hay = `${t.tool || ""} ${t.description || ""} ${t.toolset || ""} ${t.risk || ""}`.toLowerCase();
      return hay.includes(filterQ);
    });
  }

  mcpInspectorToolsList.innerHTML = "";
  if (!_mcpSelectedServerName) {
    mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">Add an MCP server in <code>mcp.json</code> to inspect its tools and JSON input schemas.</div>`;
    return;
  }
  if (tools.length === 0) {
    const probe = _mcpStudioProbeCache[_mcpSelectedServerName];
    if (filterQ) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">No tools matched "<code>${escapeHtml(filterQ)}</code>" on <strong>${escapeHtml(_mcpSelectedServerName)}</strong>.</div>`;
    } else if (probe && !probe.ok && probe.error) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">Probe failed for <strong>${escapeHtml(_mcpSelectedServerName)}</strong>:<br/><code>${escapeHtml(probe.error)}</code></div>`;
    } else if (selectedSrv && !selectedSrv.live_connected) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty"><strong>${escapeHtml(_mcpSelectedServerName)}</strong> is not connected yet. Click <strong>Connect</strong>, <strong>Probe Changes</strong>, or <strong>Validate &amp; Apply</strong> to discover tools and schemas.</div>`;
    } else {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">No tools exposed by <strong>${escapeHtml(_mcpSelectedServerName)}</strong> under the current toolset/policy filters.</div>`;
    }
    return;
  }

  // Default expand first tool if none expanded for this server yet
  const serverPrefix = `${_mcpSelectedServerName}::`;
  const hasAnyExpanded = Array.from(_mcpExpandedToolKeys).some((k) => k.startsWith(serverPrefix));
  if (!hasAnyExpanded && tools[0]) {
    _mcpExpandedToolKeys.add(`${serverPrefix}${tools[0].tool}`);
  }

  tools.forEach((t) => {
    const key = `${serverPrefix}${t.tool}`;
    const isExpanded = _mcpExpandedToolKeys.has(key);
    const riskRaw = String(t.risk || "READ").toUpperCase();
    const riskLabel = riskRaw === "READ" ? "READ_ONLY" : riskRaw;
    const riskCls = riskRaw === "DESTRUCTIVE" ? "destructive" : (riskRaw === "WRITE" ? "write" : "read");
    const schemaObj = (t.input_schema && typeof t.input_schema === "object")
      ? t.input_schema
      : ((t.inputSchema && typeof t.inputSchema === "object") ? t.inputSchema : { type: "object", properties: {} });
    const schemaStr = JSON.stringify(schemaObj, null, 2);

    const card = document.createElement("div");
    card.className = `mcp-tool-card ${isExpanded ? "expanded" : ""}`;
    card.innerHTML = `
      <button type="button" class="mcp-tool-card-header" aria-expanded="${isExpanded ? "true" : "false"}">
        <div class="mcp-tool-name-group">
          <svg class="mcp-tool-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"></polyline></svg>
          <span class="mcp-tool-name">${escapeHtml(t.tool || "")}</span>
        </div>
        <span class="mcp-risk-badge ${riskCls}">${escapeHtml(riskLabel)}</span>
      </button>
      <div class="mcp-tool-card-body ${isExpanded ? "" : "hidden"}">
        <p class="mcp-tool-desc">${escapeHtml(t.description || "No description provided by server.")}</p>
        <div>
          <div class="mcp-schema-label">Input Schema</div>
          <pre class="mcp-schema-pre"><code>${escapeHtml(schemaStr)}</code></pre>
        </div>
      </div>
    `;
    const headerBtn = card.querySelector(".mcp-tool-card-header");
    if (headerBtn) {
      headerBtn.addEventListener("click", () => {
        if (_mcpExpandedToolKeys.has(key)) {
          _mcpExpandedToolKeys.delete(key);
        } else {
          _mcpExpandedToolKeys.add(key);
        }
        renderMcpInspector();
      });
    }
    mcpInspectorToolsList.appendChild(card);
  });
}

async function loadMcpServers(preserveEditorText = false) {
  if (!mcpStudioSplit && !mcpJsonEditor) return;
  try {
    const [cfgRes, toolsRes] = await Promise.all([
      fetch(`${API_BASE}/api/mcp/config_json`),
      fetch(`${API_BASE}/api/mcp/tools?limit=100`),
    ]);
    const cfgData = await cfgRes.json();
    const toolsData = await toolsRes.json();
    if (cfgData && cfgData.success) {
      const srvList = cfgData.servers || [];
      _mcpStudioServers = srvList;
      if (typeof TrustStateStore !== "undefined") {
        TrustStateStore.mcpServers = Array.isArray(srvList) ? srvList : [];
        TrustStateStore.renderMcpPolicyMatrix();
      }
      mcpInstalledNamesSet = new Set(srvList.map((s) => String(s.name || "").toLowerCase()));
      if (mcpJsonEditor && (!preserveEditorText || !mcpJsonEditor.value.trim())) {
        mcpJsonEditor.value = JSON.stringify(cfgData.config || { mcpServers: {} }, null, 2);
        lintMcpJsonEditor();
      }
    }
    if (toolsData && toolsData.success && Array.isArray(toolsData.tools)) {
      _mcpStudioLiveTools = toolsData.tools;
    }
    renderMcpInspector();
    loadMcpVerifiedRegistry(false);
  } catch (err) {
    console.error("Failed to load MCP studio config:", err);
  }
}

function setupMcpForm() {
  if (!mcpJsonEditor) return;

  mcpJsonEditor.addEventListener("input", () => lintMcpJsonEditor());
  mcpJsonEditor.addEventListener("paste", () => {
    setTimeout(() => {
      const res = lintMcpJsonEditor();
      if (res.secrets && res.secrets.length > 0) {
        showToast(
          `Detected ${res.secrets.length} plaintext secret(s) in pasted mcp.json — click "Move to DPAPI Vault" to encrypt.`,
          "warning",
          "DPAPI Vault Protection"
        );
      }
    }, 0);
  });

  if (btnMcpImportFile && mcpJsonFileInput) {
    btnMcpImportFile.addEventListener("click", () => mcpJsonFileInput.click());
    mcpJsonFileInput.addEventListener("change", (ev) => {
      const file = ev.target?.files?.[0];
      if (!file) return;
      if (file.size > 512 * 1024) {
        showToast("mcp.json file exceeds 512 KB limit.", "error");
        ev.target.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const imported = JSON.parse(String(reader.result || ""));
          if (!imported || typeof imported !== "object" || !imported.mcpServers || typeof imported.mcpServers !== "object" || Array.isArray(imported.mcpServers)) {
            showToast('Imported file must contain a top-level "mcpServers" object.', "error");
            return;
          }
          let current = { mcpServers: {} };
          try {
            const existing = JSON.parse(mcpJsonEditor.value || "{}");
            if (existing && typeof existing === "object" && existing.mcpServers && typeof existing.mcpServers === "object" && !Array.isArray(existing.mcpServers)) {
              current = existing;
            }
          } catch (_) {
            // Fall back to fresh object if current editor text is empty or invalid
          }
          const importedNames = Object.keys(imported.mcpServers);
          if (importedNames.length === 0) {
            showToast("Imported mcp.json contains no server entries.", "warning");
            return;
          }
          for (const srvName of importedNames) {
            current.mcpServers[srvName] = imported.mcpServers[srvName];
          }
          mcpJsonEditor.value = JSON.stringify(current, null, 2);
          const lint = lintMcpJsonEditor();
          if (lint.secrets && lint.secrets.length > 0) {
            showToast(
              `Imported ${importedNames.length} server(s) from "${file.name}". Detected ${lint.secrets.length} plaintext secret(s) — click "Move to DPAPI Vault" before applying.`,
              "warning",
              "External mcp.json Imported"
            );
          } else {
            showToast(
              `Merged ${importedNames.length} server(s) from "${file.name}" into canonical mcp.json. Review and click Probe Changes or Validate & Apply.`,
              "info",
              "External mcp.json Imported"
            );
          }
        } catch (err) {
          showToast(`Invalid JSON in "${file.name}": ${err.message}`, "error");
        }
      };
      reader.onerror = () => showToast(`Failed to read "${file.name}"`, "error");
      reader.readAsText(file);
      ev.target.value = "";
    });
  }

  if (btnMcpFormatJson) {
    btnMcpFormatJson.addEventListener("click", () => {
      try {
        const parsed = JSON.parse(mcpJsonEditor.value || "{}");
        mcpJsonEditor.value = JSON.stringify(parsed, null, 2);
        lintMcpJsonEditor();
        showToast("Formatted mcp.json", "info");
      } catch (err) {
        lintMcpJsonEditor();
        showToast(`Cannot format invalid JSON: ${err.message}`, "error");
      }
    });
  }

  if (btnMcpVaultSecret) {
    btnMcpVaultSecret.addEventListener("click", async () => {
      const refName = await showPaiPrompt({
        title: "Store Secret in DPAPI Vault",
        badge: "Vault",
        badgeTone: "info",
        message: "Enter a vault reference key name (e.g. firecrawl_api_key, github_token):",
        placeholder: "firecrawl_api_key",
        confirmText: "Next",
        cancelText: "Cancel",
      });
      if (!refName || !refName.trim()) return;
      const secretVal = await showPaiPrompt({
        title: `Vault Value for "${refName.trim()}"`,
        badge: "DPAPI",
        badgeTone: "warn",
        message: "Paste the secret token. It will be encrypted at rest in ~/.pai/mcp_vault.json and never stored in mcp.json.",
        placeholder: "Paste API key or token...",
        confirmText: "Encrypt & Insert Placeholder",
        cancelText: "Cancel",
      });
      if (!secretVal || !secretVal.trim()) return;
      try {
        const res = await fetch(`${API_BASE}/api/mcp/vault_secret`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ref: refName.trim(), value: secretVal.trim() }),
        });
        const d = await res.json();
        if (!d.success) {
          showToast(d.error || "Failed to store secret in vault", "error");
          return;
        }
        const placeholder = d.placeholder || `\${VAULT:${d.ref}}`;
        const start = mcpJsonEditor.selectionStart ?? mcpJsonEditor.value.length;
        const end = mcpJsonEditor.selectionEnd ?? start;
        const cur = mcpJsonEditor.value;
        mcpJsonEditor.value = cur.slice(0, start) + placeholder + cur.slice(end);
        mcpJsonEditor.selectionStart = mcpJsonEditor.selectionEnd = start + placeholder.length;
        lintMcpJsonEditor();
        showToast(`Stored encrypted secret and inserted ${placeholder}`, "success", "DPAPI Vault");
      } catch (err) {
        showToast(`Vault error: ${err.message}`, "error");
      }
    });
  }

  if (btnMcpMoveToVault) {
    btnMcpMoveToVault.addEventListener("click", async () => {
      const lint = lintMcpJsonEditor();
      if (!lint.parsed || !lint.secrets || lint.secrets.length === 0) return;
      btnMcpMoveToVault.disabled = true;
      let moved = 0;
      try {
        for (const item of lint.secrets) {
          const res = await fetch(`${API_BASE}/api/mcp/vault_secret`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ref: item.suggestedRef, value: item.secretValue }),
          });
          const d = await res.json();
          if (!d.success) {
            showToast(d.error || `Failed to vault ${item.key}`, "error");
            continue;
          }
          const srvObj = lint.parsed.mcpServers[item.server];
          if (srvObj && srvObj[item.location]) {
            srvObj[item.location][item.key] = `${item.prefix}${d.placeholder}`;
            moved += 1;
          }
        }
        mcpJsonEditor.value = JSON.stringify(lint.parsed, null, 2);
        lintMcpJsonEditor();
        if (moved > 0) {
          showToast(`Encrypted ${moved} secret(s) in DPAPI Vault and replaced with \${VAULT:<ref>} placeholders.`, "success", "Secrets Vaulted");
        }
      } catch (err) {
        showToast(`Vault migration error: ${err.message}`, "error");
      } finally {
        btnMcpMoveToVault.disabled = false;
      }
    });
  }

  if (btnMcpProbeChanges) {
    btnMcpProbeChanges.addEventListener("click", async () => {
      const lint = lintMcpJsonEditor();
      if (!lint.valid || !lint.parsed) {
        showToast(
          lint.secrets && lint.secrets.length > 0
            ? "Encrypt detected plaintext secrets with DPAPI Vault before probing."
            : "Fix JSON errors in mcp.json before probing.",
          "warning"
        );
        return;
      }
      const ok = await showPaiConfirm({
        title: "Probe MCP Changes (Read-Only)",
        badge: "Probe",
        badgeTone: "info",
        message: "Run a read-only initialize + tools/list probe against changed or enabled servers in mcp.json?",
        safety: "Probes never execute tools, scrub host environment variables, and close transient transports immediately after discovery.",
        confirmText: "Run Read-Only Probe",
        cancelText: "Cancel",
      });
      if (!ok) return;

      btnMcpProbeChanges.disabled = true;
      btnMcpProbeChanges.textContent = "Probing...";
      try {
        const res = await fetch(`${API_BASE}/api/mcp/probe`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, confirm: true }),
        });
        const d = await res.json();
        if (!d.success) {
          if (mcpJsonErrorBar) {
            mcpJsonErrorBar.textContent = d.error || "Probe validation failed";
            mcpJsonErrorBar.classList.remove("hidden");
          }
          showToast(d.error || "Probe failed", "error");
          return;
        }
        const results = Array.isArray(d.results) ? d.results : [];
        results.forEach((r) => {
          if (r && r.name) _mcpStudioProbeCache[r.name] = r;
        });
        if (results.length > 0 && results[0].name) {
          _mcpSelectedServerName = results[0].name;
        }
        if (mcpProbeStatusBanner && mcpProbeStatusContent) {
          if (results.length === 0) {
            mcpProbeStatusContent.innerHTML = `<div class="mcp-probe-row">Probe Before Apply: No enabled servers found to probe.</div>`;
          } else {
            mcpProbeStatusContent.innerHTML = results.map((r) => (
              r.ok
                ? `<div class="mcp-probe-row ok">✓ ${escapeHtml(r.name)}: ${Number(r.tools_count || 0)} tools discovered (read-only probe OK)</div>`
                : `<div class="mcp-probe-row err">✗ ${escapeHtml(r.name)}: ${escapeHtml(r.error || "Probe failed")}</div>`
            )).join("");
          }
          mcpProbeStatusBanner.classList.remove("hidden");
        }
        renderMcpInspector();
        const okCount = results.filter((r) => r.ok).length;
        showToast(`Probed ${results.length} server(s): ${okCount} succeeded.`, okCount === results.length ? "success" : "warning", "Probe Complete");
      } catch (err) {
        showToast(`Probe error: ${err.message}`, "error");
      } finally {
        btnMcpProbeChanges.disabled = false;
        btnMcpProbeChanges.textContent = "Probe Changes";
      }
    });
  }

  if (btnMcpDismissProbe && mcpProbeStatusBanner) {
    btnMcpDismissProbe.addEventListener("click", () => {
      mcpProbeStatusBanner.classList.add("hidden");
    });
  }

  if (btnMcpValidateApply) {
    btnMcpValidateApply.addEventListener("click", async () => {
      const lint = lintMcpJsonEditor();
      if (!lint.valid || !lint.parsed) {
        showToast(
          lint.secrets && lint.secrets.length > 0
            ? "Encrypt detected plaintext secrets with DPAPI Vault before applying."
            : "Fix JSON errors in mcp.json before applying.",
          "warning"
        );
        return;
      }

      btnMcpValidateApply.disabled = true;
      try {
        // 1. Dry-run validate & compute server diff
        const dryRes = await fetch(`${API_BASE}/api/mcp/config_json`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, dry_run: true }),
        });
        const dryData = await dryRes.json();
        if (!dryData.success) {
          if (mcpJsonErrorBar) {
            mcpJsonErrorBar.textContent = dryData.error || "Validation failed";
            mcpJsonErrorBar.classList.remove("hidden");
          }
          showToast(dryData.error || "mcp.json validation failed", "error");
          return;
        }

        const diff = dryData.diff || { added: [], modified: [], removed: [], unchanged: [] };
        const diffLines = [];
        if (diff.added.length) diffLines.push(`+ Added (${diff.added.length}): ${diff.added.join(", ")}`);
        if (diff.modified.length) diffLines.push(`~ Modified (${diff.modified.length}): ${diff.modified.join(", ")}`);
        if (diff.removed.length) diffLines.push(`- Removed (${diff.removed.length}): ${diff.removed.join(", ")}`);
        if (!diffLines.length) diffLines.push("No server changes detected (config is already up to date).");

        const ok = await showPaiConfirm({
          title: "Apply mcp.json Configuration",
          badge: "MCP Sync",
          badgeTone: "warn",
          message: "Apply validated mcp.json changes and automatically reconnect added or modified servers?",
          safety: diffLines.join(" | "),
          confirmText: "Approve & Apply",
          cancelText: "Cancel",
        });
        if (!ok) return;

        // 2. Apply & reconnect changed servers
        const applyRes = await fetch(`${API_BASE}/api/mcp/config_json`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, confirm: true, connect_changed: true }),
        });
        const applyData = await applyRes.json();
        if (!applyData.success) {
          showToast(applyData.error || "Failed to apply mcp.json", "error");
          return;
        }

        const recon = applyData.reconnect_results || {};
        const reconNames = Object.keys(recon);
        const reconOk = reconNames.filter((n) => recon[n] && recon[n].connected);
        const reconErr = reconNames.filter((n) => !recon[n] || !recon[n].connected);
        if (reconOk.length > 0) {
          _mcpSelectedServerName = reconOk[0];
        }
        reconNames.forEach((n) => {
          delete _mcpStudioProbeCache[n];
        });

        await loadMcpServers(false);
        syncDynamicMcpPromptsToSlashCommands();

        if (reconErr.length > 0) {
          showToast(
            `Saved mcp.json (${reconOk.length} connected, ${reconErr.length} failed: ${reconErr.join(", ")}).`,
            "warning",
            "MCP Config Applied"
          );
        } else if (reconOk.length > 0) {
          showToast(`Saved mcp.json and connected: ${reconOk.join(", ")}.`, "success", "MCP Synced");
        } else {
          showToast("Saved mcp.json configuration.", "success", "MCP Saved");
        }
      } catch (err) {
        showToast(`Apply error: ${err.message}`, "error");
      } finally {
        btnMcpValidateApply.disabled = false;
      }
    });
  }

  if (mcpToolFilterInput) {
    mcpToolFilterInput.addEventListener("input", () => renderMcpInspector());
  }

  if (btnMcpInspectorConnect) {
    btnMcpInspectorConnect.addEventListener("click", async () => {
      const srvName = _mcpSelectedServerName;
      if (!srvName) return;
      const ok = await showPaiConfirm({
        title: "Connect Live MCP Server",
        badge: "MCP",
        badgeTone: "info",
        message: `Connect and discover live tools/resources/prompts from "${srvName}"?`,
        safety: "Child environment variables are scrubbed to strict allowlists; any vaulted token stays encrypted in DPAPI.",
        confirmText: "Connect Live",
        cancelText: "Cancel",
      });
      if (!ok) return;
      btnMcpInspectorConnect.disabled = true;
      btnMcpInspectorConnect.textContent = "Connecting...";
      try {
        const res = await fetch(`${API_BASE}/api/mcp/connect`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: srvName, confirm: true }),
        });
        const d = await res.json();
        if (d.success) {
          delete _mcpStudioProbeCache[srvName];
          showToast(`"${srvName}" live (${d.live.tools_count} tools, ${d.live.resources_count} resources)`, "success");
          await loadMcpServers(true);
          syncDynamicMcpPromptsToSlashCommands();
        } else {
          showToast(`Failed to connect "${srvName}": ${d.error || "Error"}`, "error");
        }
      } catch (err) {
        showToast(`Connect error: ${err.message}`, "error");
      } finally {
        renderMcpInspector();
      }
    });
  }
}

function setupPluginForm() {
  if (!formAddPlugin) return;
  formAddPlugin.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = pluginNameInput.value.trim();
    const category = pluginCatInput.value.trim() || "Custom Extensions";
    const description = pluginDescInput.value.trim();
    const skillPrompt = (document.getElementById("plugin-skill-input")?.value || "").trim();

    if (!name || !description) {
      showToast("Plugin name and description are required", "warning");
      return;
    }

    try {
      const res = await fetch(`${API_BASE}/api/plugins/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, category, description, skill_prompt: skillPrompt }),
      });
      const data = await res.json();
      if (data.success) {
        const badge = data.scan ? ` (${data.scan.trust_badge} ${data.scan.trust_score}/100)` : "";
        showToast(`Plugin "${name}" installed${badge}!`, "success", "Plugin Installed");
        pluginNameInput.value = "";
        pluginCatInput.value = "";
        pluginDescInput.value = "";
        const skEl = document.getElementById("plugin-skill-input");
        if (skEl) skEl.value = "";
        invalidateSkillsCache();
      } else {
        const detail = data.scan && data.scan.findings ? `\n\nFindings:\n- ${data.scan.findings.join("\n- ")}` : "";
        await showPaiAlert({
          title: "Plugin Blocked by Trust Scanner",
          badge: "Security",
          badgeTone: "danger",
          message: (data.error || "Unsafe plugin blocked.") + detail,
        });
      }
    } catch (err) {
      showToast(`Failed to add plugin: ${err.message}`, "error");
    }
  });
}

let _skillModalState = {
  mode: "distill", // "distill" | "edit"
  skillId: "",
  projectPath: "",
  sourceBtn: null,
};

function initSkillDistillModal() {
  const modal = document.getElementById("skill-distill-modal");
  const form = document.getElementById("form-skill-distill");
  const closeBtn = document.getElementById("btn-close-skill-modal");
  const cancelBtn = document.getElementById("btn-cancel-skill-modal");
  const slugInput = document.getElementById("skill-draft-slug");
  const cmdPreview = document.getElementById("skill-draft-cmd-preview");
  const optBtn = document.getElementById("btn-optimize-skill-modal");
  if (!modal || !form || modal._wired) return;
  modal._wired = true;

  const closeModal = () => modal.classList.add("hidden");
  closeBtn?.addEventListener("click", closeModal);
  cancelBtn?.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  slugInput?.addEventListener("input", () => {
    const norm = slugInput.value.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "custom-workflow";
    if (cmdPreview) cmdPreview.textContent = `/${norm}`;
  });

  optBtn?.addEventListener("click", async () => {
    const sid = _skillModalState.skillId;
    if (!sid) return;
    optBtn.disabled = true;
    const origText = optBtn.textContent;
    optBtn.textContent = "Optimizing...";
    try {
      const res = await fetch(`${API_BASE}/api/skills/optimize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          skill_id: sid,
          project_path: _skillModalState.projectPath || activeProjectPath || "",
          max_rounds: 2,
        }),
      });
      const d = await res.json();
      if (d.success) {
        const msg = d.improved
          ? `Baseline ${Math.round((d.baseline_score || 0) * 100)}% -> Improved ${Math.round((d.final_score || 0) * 100)}%`
          : `Score stayed at ${Math.round((d.baseline_score || 0) * 100)}% (verified against PluginScanner).`;
        showToast(msg, d.improved ? "success" : "info", "AutoResearch Optimize");
        await openSkillDistillModal({ mode: "edit", skill_id: sid, project_path: _skillModalState.projectPath });
        invalidateSkillsCache();
      } else {
        showToast(d.error || "Optimization failed", "error");
      }
    } catch (err) {
      showToast(`Optimize error: ${err.message}`, "error");
    } finally {
      optBtn.disabled = false;
      optBtn.textContent = origText;
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = document.getElementById("btn-confirm-save-skill");
    const name = document.getElementById("skill-draft-name")?.value.trim() || "";
    const slug = document.getElementById("skill-draft-slug")?.value.trim() || "";
    const scope = document.getElementById("skill-draft-scope")?.value || "global";
    const category = document.getElementById("skill-draft-category")?.value.trim() || "Workflow Skill";
    const description = document.getElementById("skill-draft-description")?.value.trim() || "";
    const tagsRaw = document.getElementById("skill-draft-tags")?.value || "";
    const tags = tagsRaw.split(",").map((s) => s.trim()).filter(Boolean);
    const skillMd = document.getElementById("skill-draft-md")?.value.trim() || "";
    const projPath = _skillModalState.projectPath || activeProjectPath || "";

    if (scope === "project" && !projPath) {
      showToast("Select an Active Project folder before saving to Workspace (.hugur/skills/).", "warning", "Workspace Required");
      return;
    }
    if (saveBtn) saveBtn.disabled = true;
    try {
      const endpoint = _skillModalState.mode === "edit" ? "/api/skills/update" : "/api/skills/save_distilled";
      const res = await fetch(`${API_BASE}${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: _skillModalState.skillId || "",
          name,
          slug,
          scope,
          category,
          description,
          tags,
          skill_md: skillMd,
          project_path: projPath,
        }),
      });
      const d = await res.json();
      if (d.success) {
        const badge = d.scan ? ` (${d.scan.trust_badge} ${d.scan.trust_score}/100)` : "";
        showToast(`Saved /${d.skill?.slug || slug}${badge}`, "success", "Workflow Skill Saved");
        if (_skillModalState.sourceBtn) {
          const sp = _skillModalState.sourceBtn.querySelector("span");
          if (sp) sp.textContent = "Saved Skill";
          _skillModalState.sourceBtn.disabled = true;
        }
        closeModal();
        invalidateSkillsCache();
      } else {
        const detail = d.scan?.findings?.length ? `\n\nFindings:\n- ${d.scan.findings.join("\n- ")}` : "";
        await showPaiAlert({
          title: "Skill Blocked by Trust Scanner",
          badge: "Security",
          badgeTone: "danger",
          message: (d.error || "Skill could not be saved.") + detail,
        });
      }
    } catch (err) {
      showToast(`Save failed: ${err.message}`, "error");
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  });
}

async function openSkillDistillModal(opts = {}) {
  initSkillDistillModal();
  const modal = document.getElementById("skill-distill-modal");
  if (!modal) return;
  const titleEl = document.getElementById("skill-distill-modal-title");
  const loadingEl = document.getElementById("skill-draft-loading");
  const scanBadge = document.getElementById("skill-draft-scan-badge");
  const nameInp = document.getElementById("skill-draft-name");
  const slugInp = document.getElementById("skill-draft-slug");
  const cmdPreview = document.getElementById("skill-draft-cmd-preview");
  const scopeSel = document.getElementById("skill-draft-scope");
  const catInp = document.getElementById("skill-draft-category");
  const descInp = document.getElementById("skill-draft-description");
  const tagsInp = document.getElementById("skill-draft-tags");
  const mdArea = document.getElementById("skill-draft-md");
  const l3Wrap = document.getElementById("skill-draft-l3-wrap");
  const l3List = document.getElementById("skill-draft-l3-list");
  const optBtn = document.getElementById("btn-optimize-skill-modal");

  const projPath = opts.project_path || activeProjectPath || "";
  const isEdit = opts.mode === "edit" && opts.skill_id;
  _skillModalState = {
    mode: isEdit ? "edit" : "distill",
    skillId: opts.skill_id || "",
    projectPath: projPath,
    sourceBtn: opts.sourceBtn || null,
  };

  if (scopeSel) {
    const projOpt = scopeSel.querySelector('option[value="project"]');
    if (projOpt) {
      projOpt.disabled = !projPath;
      projOpt.textContent = projPath ? "Workspace Repo (.hugur/skills/)" : "Workspace Repo (Select Project First)";
    }
    scopeSel.value = projPath && opts.scope === "project" ? "project" : "global";
  }

  if (titleEl) titleEl.textContent = isEdit ? "Inspect & Edit Workflow Skill (SKILL.md)" : "Save Workflow Skill (Draft Review)";
  if (optBtn) optBtn.classList.toggle("hidden", !isEdit);
  if (l3Wrap) l3Wrap.classList.add("hidden");
  if (scanBadge) {
    scanBadge.className = "mcp-policy-pill readonly";
    scanBadge.textContent = isEdit ? "LOADING..." : "DISTILLING...";
  }
  if (loadingEl) loadingEl.classList.remove("hidden");
  modal.classList.remove("hidden");

  try {
    let payloadSkill = null;
    let scanInfo = null;
    if (isEdit) {
      const res = await fetch(`${API_BASE}/api/skills/read?id=${encodeURIComponent(opts.skill_id)}&project_path=${encodeURIComponent(projPath)}`);
      const d = await res.json();
      if (!d.success || !d.skill) {
        showToast(d.error || "Could not load SKILL.md", "error");
        modal.classList.add("hidden");
        return;
      }
      payloadSkill = d.skill;
      scanInfo = { trust_badge: d.skill.trust_badge || "REVIEW", trust_score: d.skill.trust_score || 0 };
      if (Array.isArray(d.skill.level3_files) && d.skill.level3_files.length > 0 && l3Wrap && l3List) {
        l3List.textContent = d.skill.level3_files.join(", ");
        l3Wrap.classList.remove("hidden");
      }
    } else {
      const res = await fetch(`${API_BASE}/api/skills/preview_distill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt: opts.prompt || "",
          response: opts.response || "",
          history: opts.history || null,
          session_id: opts.session_id || "",
          task_id: opts.task_id || "",
          project_path: projPath,
          scope: projPath ? "project" : "global",
        }),
      });
      const d = await res.json();
      if (!d.success || !d.draft) {
        showToast(d.error || "Could not distill workflow skill.", "warning");
        modal.classList.add("hidden");
        return;
      }
      payloadSkill = d.draft;
      scanInfo = d.scan;
      _skillModalState.skillId = d.draft.id || "";
    }

    if (nameInp) nameInp.value = payloadSkill.name || "";
    const slugVal = payloadSkill.slug || "custom-workflow";
    if (slugInp) slugInp.value = slugVal;
    if (cmdPreview) cmdPreview.textContent = `/${slugVal}`;
    if (scopeSel && payloadSkill.scope) {
      scopeSel.value = (payloadSkill.scope === "project" && projPath) ? "project" : "global";
    }
    if (catInp) catInp.value = payloadSkill.category || "Workflow Skill";
    if (descInp) descInp.value = payloadSkill.description || "";
    if (tagsInp) tagsInp.value = Array.isArray(payloadSkill.tags) ? payloadSkill.tags.join(", ") : "";
    if (mdArea) mdArea.value = payloadSkill.skill_md || "";
    if (scanBadge && scanInfo) {
      const cls = scanInfo.trust_badge === "BLOCKED" ? "lockdown" : (scanInfo.trust_badge === "REVIEW" ? "vault" : "live");
      scanBadge.className = `mcp-policy-pill ${cls}`;
      scanBadge.textContent = `${scanInfo.trust_badge || "VERIFIED"} ${Number(scanInfo.trust_score || 95)}/100`;
    }
  } catch (err) {
    showToast(`Skill preview failed: ${err.message}`, "error");
    modal.classList.add("hidden");
  } finally {
    if (loadingEl) loadingEl.classList.add("hidden");
  }
}

function renderSkillsList(skills) {
  skillsCatalogGrid.innerHTML = "";
  const ribbonSkills = document.getElementById("ribbon-skills-count");
  if (ribbonSkills) {
    const activeCount = skills.filter((s) => s.enabled).length;
    ribbonSkills.textContent = `${activeCount} Active`;
  }
  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  skills.forEach((skill) => {
    const card = document.createElement("div");
    card.className = `skill-card ${skill.enabled ? "active" : ""}`;

    const iconSvg = (typeof skill.icon === "string" && Object.prototype.hasOwnProperty.call(SVG_ICONS, skill.icon))
      ? SVG_ICONS[skill.icon]
      : (SVG_ICONS.zap || SVG_ICONS.shield);
    const isCore = ["internet", "factcheck", "ai_team", "project_workspace", "image_gen", "antigravity", "router"].includes(skill.id);
    const isCustom = !isCore;
    const deleteBtnHtml = isCustom ? renderAccessibleIconButtonHtml({
      label: `Delete plugin ${skill.name || skill.id || ""}`.trim(),
      title: "Delete plugin",
      className: "btn btn-secondary btn-icon-only btn-sm btn-delete-plugin",
      attrs: { "data-id": skill.id },
      iconHtml: `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
    }) : '';

    const trustScore = Number.isFinite(skill.trust_score) ? skill.trust_score : 100;
    const trustBadge = skill.trust_badge || "CORE";
    const trustClass = trustBadge === "BLOCKED" ? "lockdown" : (trustBadge === "REVIEW" ? "vault" : "live");
    const isAutoLearned = !!(skill.auto_learned || String(skill.id || "").startsWith("learned_"));
    const usageCount = Number.isFinite(skill.usage_count) ? skill.usage_count : 0;
    const slashCmd = skill.slash_command || (skill.slug ? `/${skill.slug}` : "");
    const scopePill = skill.scope === "project"
      ? `<span class="skill-scope-pill project">${escapeHtml(skill.workspace_source || ".hugur/skills")}</span>`
      : (isCustom ? `<span class="skill-scope-pill">GLOBAL</span>` : "");
    const learnedTagHtml = isAutoLearned
      ? `<span class="skill-usage-badge">LEARNED${usageCount > 0 ? ` • ${usageCount}x` : ""}</span>`
      : (String(skill.id || "").startsWith("agency_") ? `<span class="skill-usage-badge agency">AGENCY</span>` : "");
    const customActionsHtml = isCustom ? `
      <div class="skill-card-actions">
        ${slashCmd ? `<button type="button" class="btn btn-primary btn-xs btn-use-skill-chat" data-cmd="${escapeHtml(slashCmd)}">Use ${escapeHtml(slashCmd)}</button>` : ""}
        <button type="button" class="btn btn-secondary btn-xs btn-edit-skill-md" data-id="${escapeHtml(skill.id)}">Inspect / Edit SKILL.md</button>
        <button type="button" class="btn btn-secondary btn-xs btn-optimize-skill-card" data-id="${escapeHtml(skill.id)}">Optimize</button>
      </div>
    ` : "";
    card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-icon-wrap">${iconSvg}</div>
          <div class="skill-title-group">
            <span class="skill-name">${escapeHtml(skill.name)}</span>
            <span class="skill-cat">${escapeHtml(skill.category)}</span>
          </div>
        </div>
        <div class="flex-center-gap">
          <label class="switch">
            <input type="checkbox" class="skill-toggle-input" data-id="${escapeHtml(skill.id)}" ${skill.enabled ? "checked" : ""} />
            <span class="slider"></span>
          </label>
          ${deleteBtnHtml}
        </div>
      </div>
      <div class="skill-desc">${escapeHtml(skill.description)}</div>
      ${customActionsHtml}
      <div class="skill-footer">
        <span class="skill-status-tag ${skill.enabled ? "enabled" : "disabled"}">${skill.enabled ? "ACTIVE" : "INACTIVE"}</span>
        ${scopePill}
        ${learnedTagHtml}
        <span class="mcp-policy-pill ${trustClass}">${escapeHtml(trustBadge)} ${trustScore}/100</span>
      </div>
    `;

    card.querySelector(".btn-use-skill-chat")?.addEventListener("click", (ev) => {
      const cmd = ev.currentTarget.getAttribute("data-cmd") || "";
      switchTab("chat");
      if (chatInput && cmd) {
        chatInput.value = `${cmd} `;
        chatInput.focus();
        chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
      }
      showToast(`Inserted ${cmd} in Chat. Describe your target task to run this skill.`, "info");
    });

    card.querySelector(".btn-edit-skill-md")?.addEventListener("click", () => {
      openSkillDistillModal({ mode: "edit", skill_id: skill.id, project_path: activeProjectPath || "" });
    });

    card.querySelector(".btn-optimize-skill-card")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      btn.textContent = "Optimizing...";
      try {
        const res = await fetch(`${API_BASE}/api/skills/optimize`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ skill_id: skill.id, project_path: activeProjectPath || "", max_rounds: 2 }),
        });
        const d = await res.json();
        if (d.success) {
          showToast(
            d.improved
              ? `Improved "${skill.name}": ${Math.round((d.baseline_score || 0) * 100)}% -> ${Math.round((d.final_score || 0) * 100)}%`
              : `"${skill.name}" verified at ${Math.round((d.baseline_score || 0) * 100)}%`,
            d.improved ? "success" : "info",
            "AutoResearch Complete"
          );
          invalidateSkillsCache();
        } else {
          showToast(d.error || "Optimization failed", "error");
        }
      } catch (err) {
        showToast(`Optimize failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Optimize";
      }
    });

    const toggle = card.querySelector(".skill-toggle-input");
    toggle.addEventListener("change", async (e) => {
      const val = e.target.checked;
      if (skill.id === "internet") {
        if (val) {
          e.target.checked = false;
          openOnlineConsentModal("internet");
          return;
        }
        await applyInternetState(false);
        if (isInternetOnline()) {
          e.target.checked = true;
        }
        return;
      }
      if (skill.id === "factcheck") {
        if (val) {
          e.target.checked = false;
          openOnlineConsentModal(isInternetOnline() ? "factcheck" : "factcheck_and_internet");
          return;
        }
        const ok = await applyFactcheckState(false);
        if (!ok) {
          e.target.checked = true;
        }
        return;
      }
      try {
        const res = await fetch(`${API_BASE}/api/skills/toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ skill: skill.id, enabled: val }),
        });
        const d = await res.json();
        if (res.ok && d.success) {
          showToast(`Skill "${skill.name}" ${val ? "activated" : "deactivated"}`, "info", "Skill Updated");
          if (skill.id === "internet") {
            if (toggleInternet) toggleInternet.checked = val;
            updateInternetUIState(val, null, val ? Boolean(toggleFactcheck && toggleFactcheck.checked) : false);
          }
          if (skill.id === "factcheck") {
            if (toggleFactcheck) toggleFactcheck.checked = val;
            updateComposerPrivacyBar(Boolean(toggleInternet && toggleInternet.checked), val);
          }
          invalidateSkillsCache();
        } else {
          e.target.checked = !val;
          showToast(d.error || `Failed to toggle skill "${skill.name}"`, "warning", "Skill Toggle Blocked");
        }
      } catch (err) {
        e.target.checked = !val;
        showToast(`Failed to toggle skill: ${err.message}`, "error");
      }
    });

    const delBtn = card.querySelector(".btn-delete-plugin");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await showPaiConfirm({
          title: "Delete Custom Plugin",
          badge: "Plugin",
          badgeTone: "danger",
          message: `Delete custom plugin "${skill.name}"?`,
          confirmText: "Delete",
          cancelText: "Cancel",
          danger: true,
        });
        if (!ok) return;
        try {
          const res = await fetch(`${API_BASE}/api/plugins/delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: skill.id, project_path: activeProjectPath || "" }),
          });
          const d = await res.json();
          if (d.success) {
            showToast(`Deleted plugin "${skill.name}"`, "success");
            invalidateSkillsCache();
          }
        } catch (err) {
          showToast(`Failed to delete plugin: ${err.message}`, "error");
        }
      });
    }

    if (frag) {
      frag.appendChild(card);
    } else {
      skillsCatalogGrid.appendChild(card);
    }
  });
  if (frag) skillsCatalogGrid.appendChild(frag);
}

// 5b. Local Fine-Tuning Studio (Unsloth 4-bit QLoRA + Secret-Scrubbed ShareGPT + Colab/Modelfile Export)
let lastFtDatasetPath = "";
let lastFtScriptPath = "";

function setupFineTuneLab() {
  const recipeSel = document.getElementById("ft-recipe-select");
  const outNameInp = document.getElementById("ft-output-name");
  const badgeEl = document.getElementById("ft-readiness-badge");
  const statusBox = document.getElementById("ft-status-box");
  const btnDataset = document.getElementById("btn-ft-build-dataset");
  const btnGen = document.getElementById("btn-ft-generate");
  const btnRun = document.getElementById("btn-ft-run-local");
  if (!recipeSel || !statusBox) return;

  async function refreshFtStatus() {
    try {
      const rId = encodeURIComponent(recipeSel.value || "gemma3-270m");
      const res = await fetch(`${API_BASE}/api/finetune/status?recipe=${rId}`);
      const d = await res.json();
      if (d && d.success) {
        if (badgeEl) {
          badgeEl.textContent = d.mode === "local_gpu_ready"
            ? `GPU Ready (${d.vram_gb} GB VRAM)`
            : (d.has_cuda_gpu ? `${d.gpu_name} (${d.vram_gb} GB)` : "Colab Export Ready (No CUDA)");
          badgeEl.className = `mcp-policy-pill ${d.mode === "local_gpu_ready" ? "live" : "readonly"}`;
        }
        if (btnRun) {
          btnRun.classList.toggle("hidden", !d.isolated_venv_ready);
        }
        statusBox.textContent = d.note || "Ready to export dataset or script.";
      }
    } catch (_) {}
  }

  recipeSel.addEventListener("change", refreshFtStatus);
  window._refreshFineTuneStatus = refreshFtStatus;
  if (isLabEnabled("finetune")) {
    refreshFtStatus();
  }

  btnDataset?.addEventListener("click", async () => {
    btnDataset.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/finetune/build_splits`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_examples: 400 }),
      });
      const d = await res.json();
      if (d && d.success) {
        lastFtDatasetPath = d.dataset_path || "";
        const cnts = d.counts || {};
        statusBox.innerHTML = `<strong>Group-Safe Splits Ready:</strong> Train=<strong>${Number(cnts.train || 0)}</strong>, Dev=<strong>${Number(cnts.dev || 0)}</strong>, Holdout=<strong>${Number(cnts.holdout || 0)}</strong> &bull; Zero group leakage: <code>${d.zero_group_overlap ? "yes" : "check"}</code> (Skipped: ${Number(d.skipped_count || 0)}).`;
        showToast(`Built group-safe splits (${d.kept_examples} examples)`, "success");
      } else {
        showToast(d.error || "Failed to build dataset", "error");
      }
    } catch (err) {
      showToast(`Dataset build failed: ${err.message}`, "error");
    } finally {
      btnDataset.disabled = false;
    }
  });

  btnGen?.addEventListener("click", async () => {
    btnGen.disabled = true;
    const grpoChk = document.getElementById("ft-enable-grpo");
    try {
      const res = await fetch(`${API_BASE}/api/finetune/generate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          recipe_id: recipeSel.value || "gemma3-270m",
          dataset_path: lastFtDatasetPath,
          output_name: (outNameInp?.value || "hugur-custom-lora").trim(),
          enable_grpo_stage: !!(grpoChk && grpoChk.checked),
        }),
      });
      const d = await res.json();
      if (d && d.success) {
        lastFtScriptPath = d.script_path || "";
        const famKey = (d.family_spec && d.family_spec.key) || "qwen3";
        const grpoLine = d.grpo_script_path ? `<div>&bull; Stage-2 GRPO Script: <code>${escapeHtml(d.grpo_script_path)}</code></div>` : "";
        statusBox.innerHTML = `
          <div><strong>Generated FamilySpec (${escapeHtml(famKey)}) Fine-Tune Artifacts:</strong></div>
          <div>&bull; QLoRA SFT Script: <code>${escapeHtml(d.script_path)}</code></div>
          ${grpoLine}
          <div>&bull; Colab Notebook: <code>${escapeHtml(d.notebook_path)}</code></div>
          <div>&bull; Ollama Command: <code>${escapeHtml(d.ollama_import_cmd)}</code></div>
        `;
        showToast(`Generated scripts, Colab .ipynb & Modelfile for ${d.output_name}`, "success");
      } else {
        showToast(d.error || "Failed to generate artifacts", "error");
      }
    } catch (err) {
      showToast(`Generate error: ${err.message}`, "error");
    } finally {
      btnGen.disabled = false;
    }
  });

  btnRun?.addEventListener("click", async () => {
    if (!lastFtScriptPath) {
      showToast("Generate QLoRA artifacts first (Step 2).", "warning");
      return;
    }
    const ok = await showPaiConfirm({
      title: "Launch Local 4-bit QLoRA Training",
      badge: "Fine-Tune Lab",
      badgeTone: "warn",
      message: "Start Unsloth QLoRA training inside isolated '~/.pai/finetune_venv'?",
      safety: "Executes only the curated, generated script in isolated venv with local GPU headroom.",
      confirmText: "Approve & Train",
      cancelText: "Cancel",
    });
    if (!ok) return;
    try {
      const res = await fetch(`${API_BASE}/api/finetune/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ script_path: lastFtScriptPath, confirm: true }),
      });
      const d = await res.json();
      if (d && d.success) {
        showToast(d.message || "Local training started!", "success");
      } else {
        showToast(d.error || "Could not launch local training", "error");
      }
    } catch (err) {
      showToast(`Launch error: ${err.message}`, "error");
    }
  });
}

// 6. Models Management & Recommended Models
function setupModels() {
  if (btnRefreshModels) {
    btnRefreshModels.addEventListener("click", () => {
      loadInstalledModels();
      if (typeof loadHubWatchFolders === "function") loadHubWatchFolders();
    });
  }
  if (typeof initModelHub === "function") {
    initModelHub();
  }

  const btnRefreshRec = document.getElementById("btn-refresh-recommended");
  const recSyncStatus = document.getElementById("recommended-sync-status");
  if (btnRefreshRec) {
    btnRefreshRec.addEventListener("click", async () => {
      btnRefreshRec.disabled = true;
      if (recSyncStatus) recSyncStatus.textContent = "Checking remote catalog...";
      try {
        const res = await fetch(`${API_BASE}/api/models/recommended/refresh`, { method: "POST" });
        const data = await res.json();
        if (data.recommended) {
          renderRecommendedModels(data.recommended);
          const sync = data.sync || {};
          if (sync.synced) {
            if (recSyncStatus) {
              recSyncStatus.textContent = sync.added_count > 0
                ? `Synced just now (+${sync.added_count} new)`
                : "Synced just now";
            }
            showToast(sync.message || "Recommended models catalog synced from remote feed.", "success", "Catalog Synced");
          } else if (sync.source === "offline_cache") {
            if (recSyncStatus) recSyncStatus.textContent = "Offline · cached defaults";
            showToast(sync.message || "Offline Mode active; using cached default catalog.", "info", "Offline Catalog");
          } else {
            if (recSyncStatus) recSyncStatus.textContent = "Fallback · cached defaults";
            showToast(sync.message || "Remote feed unavailable; using cached defaults.", "warning", "Cached Defaults");
          }
        }
      } catch (err) {
        if (recSyncStatus) recSyncStatus.textContent = "Sync failed";
        showToast(`Failed to refresh catalog: ${err.message}`, "error");
      } finally {
        btnRefreshRec.disabled = false;
      }
    });
  }

  // Recommended Models inline search & category filter pills
  const recFilterInput = document.getElementById("recommended-filter-input");
  if (recFilterInput) {
    recFilterInput.addEventListener("input", () => {
      recommendedSearchQuery = recFilterInput.value.trim().toLowerCase();
      renderRecommendedModels(latestRecommendedModels);
    });
  }

  const recCategoryPills = document.getElementById("recommended-category-pills");
  if (recCategoryPills) {
    recCategoryPills.addEventListener("click", (e) => {
      const btn = e.target.closest(".rec-category-pill");
      if (!btn) return;
      const cat = (btn.getAttribute("data-category") || "all").toLowerCase();
      recommendedCategoryFilter = cat;
      recCategoryPills.querySelectorAll(".rec-category-pill").forEach((pill) => {
        const isActive = pill === btn;
        pill.classList.toggle("active", isActive);
        pill.setAttribute("aria-pressed", isActive ? "true" : "false");
      });
      renderRecommendedModels(latestRecommendedModels);
    });
  }

  // Two-tab segmented control inside Install Any Custom Model card
  const tabCustomPull = document.getElementById("tab-custom-pull");
  const tabCustomGguf = document.getElementById("tab-custom-gguf");
  const panelCustomPull = document.getElementById("panel-custom-pull");
  const panelCustomGguf = document.getElementById("panel-custom-gguf");

  function switchCustomModelTab(tabName) {
    const isGguf = tabName === "gguf";
    if (tabCustomPull) {
      tabCustomPull.classList.toggle("active", !isGguf);
      tabCustomPull.setAttribute("aria-selected", !isGguf ? "true" : "false");
    }
    if (tabCustomGguf) {
      tabCustomGguf.classList.toggle("active", isGguf);
      tabCustomGguf.setAttribute("aria-selected", isGguf ? "true" : "false");
    }
    if (panelCustomPull) panelCustomPull.classList.toggle("hidden", isGguf);
    if (panelCustomGguf) panelCustomGguf.classList.toggle("hidden", !isGguf);
  }

  if (tabCustomPull) tabCustomPull.addEventListener("click", () => switchCustomModelTab("pull"));
  if (tabCustomGguf) tabCustomGguf.addEventListener("click", () => switchCustomModelTab("gguf"));

  // Local GGUF Import panel wiring
  const ggufPathInput = document.getElementById("gguf-import-path");
  const btnBrowseGguf = document.getElementById("btn-browse-gguf");
  const btnBrowseGgufFolder = document.getElementById("btn-browse-gguf-folder");
  const ggufPreviewBox = document.getElementById("gguf-inspect-preview");
  const ggufErrorBox = document.getElementById("gguf-import-error");
  const btnRegisterGguf = document.getElementById("btn-register-gguf");
  let ggufInspectTimer = null;

  function showGgufError(msg) {
    if (ggufPreviewBox) {
      ggufPreviewBox.classList.add("hidden");
      ggufPreviewBox.innerHTML = "";
    }
    if (ggufErrorBox) {
      ggufErrorBox.textContent = msg || "Invalid GGUF file or path.";
      ggufErrorBox.classList.remove("hidden");
    }
  }

  function clearGgufError() {
    if (ggufErrorBox) {
      ggufErrorBox.textContent = "";
      ggufErrorBox.classList.add("hidden");
    }
  }

  function formatFitBadgeClass(fitMode) {
    const m = String(fitMode || "").toUpperCase();
    if (m === "GPU_FULL") return "fit-full";
    if (m.includes("HYBRID") || m.includes("OFFLOAD")) return "fit-hybrid";
    if (m.includes("WARN") || m.includes("CPU")) return "fit-warn";
    return "";
  }

  function renderGgufInspectPreview(data) {
    if (!ggufPreviewBox) return;
    const models = data.models || [];
    if (!models.length) {
      ggufPreviewBox.classList.add("hidden");
      ggufPreviewBox.innerHTML = "";
      return;
    }
    clearGgufError();
    const lines = models.slice(0, 5).map((m) => {
      const fitMode = (m.vram_fit && m.vram_fit.fit_mode) || m.fit_mode || "";
      const fitHtml = fitMode
        ? `<span class="gguf-preview-sep">&middot;</span><span class="rec-fit-badge ${formatFitBadgeClass(fitMode)}">${escapeHtml(fitMode)}</span>`
        : "";
      const sizeStr = typeof m.file_size_gb === "number" ? `${m.file_size_gb.toFixed(2)} GB` : "-- GB";
      return `
        <div class="gguf-preview-line">
          <span class="gguf-preview-filename">${escapeHtml(m.filename || m.name)}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>Arch: ${escapeHtml(m.arch || "unknown")}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>${escapeHtml(String(m.num_layers || 0))} layers</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>Context: ${escapeHtml(String(m.native_ctx || 0))}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>${escapeHtml(sizeStr)}</span>
          ${fitHtml}
        </div>
      `;
    });
    if (models.length > 5) {
      lines.push(`<div class="text-muted text-xs">+ ${models.length - 5} more valid GGUF file(s) in folder</div>`);
    }
    if (data.rejected && data.rejected.length > 0) {
      lines.push(`<div class="text-muted text-xs">Skipped ${data.rejected.length} invalid/symlinked file(s).</div>`);
    }
    ggufPreviewBox.innerHTML = lines.join("");
    ggufPreviewBox.classList.remove("hidden");
  }

  async function inspectGgufPath(rawPath) {
    const trimmed = (rawPath || "").trim();
    if (!trimmed) {
      clearGgufError();
      if (ggufPreviewBox) {
        ggufPreviewBox.classList.add("hidden");
        ggufPreviewBox.innerHTML = "";
      }
      return null;
    }
    try {
      const res = await fetch(`${API_BASE}/api/models/import_gguf`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: trimmed, action: "inspect" }),
      });
      const data = await res.json();
      if (data.success) {
        renderGgufInspectPreview(data);
        return data;
      } else {
        showGgufError(data.error || "Failed to inspect GGUF file.");
        return null;
      }
    } catch (err) {
      showGgufError(`Inspection error: ${err.message}`);
      return null;
    }
  }

  if (btnBrowseGguf) {
    btnBrowseGguf.addEventListener("click", async () => {
      const origText = btnBrowseGguf.textContent;
      btnBrowseGguf.disabled = true;
      btnBrowseGguf.textContent = "Browsing...";
      try {
        const initPath = ggufPathInput ? ggufPathInput.value.trim() : "";
        const picked = await openNativeFileDialog("Select Local GGUF Model (.gguf)", initPath);
        if (picked && picked.path && ggufPathInput) {
          ggufPathInput.value = picked.path;
          await inspectGgufPath(picked.path);
        }
      } catch (err) {
        console.error("GGUF file browse error:", err);
      } finally {
        btnBrowseGguf.disabled = false;
        btnBrowseGguf.textContent = origText;
      }
    });
  }

  if (btnBrowseGgufFolder) {
    btnBrowseGgufFolder.addEventListener("click", async () => {
      const origText = btnBrowseGgufFolder.textContent;
      btnBrowseGgufFolder.disabled = true;
      btnBrowseGgufFolder.textContent = "Browsing...";
      try {
        const initPath = ggufPathInput ? ggufPathInput.value.trim() : "";
        const picked = await openNativeFolderDialog("Select Folder Containing Local GGUF Models", initPath);
        if (picked && picked.path && ggufPathInput) {
          ggufPathInput.value = picked.path;
          await inspectGgufPath(picked.path);
        }
      } catch (err) {
        console.error("GGUF folder browse error:", err);
      } finally {
        btnBrowseGgufFolder.disabled = false;
        btnBrowseGgufFolder.textContent = origText;
      }
    });
  }

  if (ggufPathInput) {
    ggufPathInput.addEventListener("input", () => {
      clearTimeout(ggufInspectTimer);
      ggufInspectTimer = setTimeout(() => {
        inspectGgufPath(ggufPathInput.value);
      }, 450);
    });
    ggufPathInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        clearTimeout(ggufInspectTimer);
        inspectGgufPath(ggufPathInput.value);
      }
    });
  }

  if (btnRegisterGguf) {
    btnRegisterGguf.addEventListener("click", async () => {
      const targetPath = ggufPathInput ? ggufPathInput.value.trim() : "";
      if (!targetPath) {
        showGgufError("Please select or enter a path to a .gguf file or folder.");
        return;
      }
      const selectedRuntime = document.querySelector('input[name="gguf-runtime"]:checked')?.value || "ollama";
      const origText = btnRegisterGguf.textContent;
      btnRegisterGguf.disabled = true;
      btnRegisterGguf.textContent = "Registering...";
      clearGgufError();
      try {
        const res = await fetch(`${API_BASE}/api/models/import_gguf`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: targetPath,
            action: "register",
            runtime: selectedRuntime,
          }),
        });
        const data = await res.json();
        if (data.success) {
          showToast(data.message || "Local GGUF model registered successfully.", "success", "Model Registered");
          await loadExternalGgufRoots();
          await loadInstalledModels();
          await loadRecommendedModels();
        } else {
          showGgufError(data.error || "Failed to register local GGUF model.");
          showToast(data.error || "Failed to register local GGUF model.", "error", "Import Failed");
        }
      } catch (err) {
        showGgufError(`Registration failed: ${err.message}`);
        showToast(`Registration failed: ${err.message}`, "error", "Import Failed");
      } finally {
        btnRegisterGguf.disabled = false;
        btnRegisterGguf.textContent = origText;
      }
    });
  }

  // Hugging Face GGUF Search & Discover
  const hfSearchInput = document.getElementById("hf-search-input");
  const btnHfSearch = document.getElementById("btn-hf-search");
  const btnDiscoverRefresh = document.getElementById("btn-discover-refresh");
  if (btnHfSearch) {
    btnHfSearch.addEventListener("click", () => {
      runHuggingFaceModelSearch(hfSearchInput ? hfSearchInput.value.trim() : "");
    });
  }
  if (hfSearchInput) {
    hfSearchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runHuggingFaceModelSearch(hfSearchInput.value.trim());
      }
    });
  }
  if (btnDiscoverRefresh) {
    btnDiscoverRefresh.addEventListener("click", async () => {
      btnDiscoverRefresh.disabled = true;
      try {
        const res = await fetch(`${API_BASE}/api/models/recommended/refresh`, { method: "POST" });
        const data = await res.json();
        if (data.recommended) {
          renderRecommendedModels(data.recommended);
        }
        if (data.sync && typeof updateRecommendedSyncStatus === "function") {
          updateRecommendedSyncStatus(data.sync);
        }
        const q = hfSearchInput ? hfSearchInput.value.trim() : "";
        if (q) {
          await runHuggingFaceModelSearch(q);
        } else {
          showToast("Catalog refreshed.", "success", "Catalog Synced");
        }
      } catch (err) {
        showToast(`Refresh failed: ${err.message}`, "error");
      } finally {
        btnDiscoverRefresh.disabled = false;
      }
    });
  }

  // Import Local GGUF Folder / File (zero-copy)
  const btnImportLocalGguf = document.getElementById("btn-import-local-gguf");
  if (btnImportLocalGguf) {
    btnImportLocalGguf.addEventListener("click", async () => {
      const origHtml = btnImportLocalGguf.innerHTML;
      btnImportLocalGguf.disabled = true;
      btnImportLocalGguf.textContent = "Selecting...";
      try {
        const picked = await openNativeFolderDialog("Select Local GGUF Folder", "");
        if (picked && picked.path) {
          await importExternalGgufFolder(picked.path);
        }
      } catch (err) {
        showToast(`Import error: ${err.message}`, "error");
      } finally {
        btnImportLocalGguf.disabled = false;
        btnImportLocalGguf.innerHTML = origHtml;
      }
    });
  }

  loadExternalGgufRoots();
  const btnChangePath = document.getElementById("btn-change-model-path");
  if (btnChangePath) {
    btnChangePath.addEventListener("click", async () => {
      const origHtml = btnChangePath.innerHTML;
      btnChangePath.disabled = true;
      btnChangePath.textContent = "Browsing...";
      try {
        const initPath = currentInstallTargetPath || (modelStoragePathValue ? modelStoragePathValue.textContent.trim() : "");
        const picked = await openNativeFolderDialog("Select Custom Model Storage Directory", initPath);
        if (picked && picked.path) {
          try {
            const res = await fetch(`${API_BASE}/api/models/storage`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: picked.path }),
            });
            const data = await res.json();
            if (data.success) {
              if (data.remediation && data.remediation.requires_manual_remediation) {
                showToast(
                  `${data.remediation.summary} Drop-in: ${data.remediation.dropin_path || "systemd override"}`,
                  "warning",
                  "Systemd Service Remediation Required"
                );
              } else {
                showToast(`Model storage path updated to: ${data.path}`, "success", "Storage Configured");
              }
              loadModelStoragePath();
              loadInstalledModels();
            } else {
              showToast(data.error || "Failed to update storage path", "error");
            }
          } catch (err) {
            showToast(`Error updating path: ${err.message}`, "error");
          }
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnChangePath.disabled = false;
        btnChangePath.innerHTML = origHtml;
      }
    });
  }

  const btnBrowsePull = document.getElementById("btn-browse-pull-path");
  if (btnBrowsePull) {
    btnBrowsePull.addEventListener("click", async () => {
      const origHtml = btnBrowsePull.innerHTML;
      btnBrowsePull.disabled = true;
      btnBrowsePull.textContent = "Browsing...";
      try {
        const targetInput = document.getElementById("pull-model-target-path");
        const initPath = targetInput ? targetInput.value.trim() : "";
        const picked = await openNativeFolderDialog("Select Custom Model Destination Folder", initPath, targetInput);
        if (picked && picked.path) {
          if (targetInput) targetInput.value = picked.path;
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnBrowsePull.disabled = false;
        btnBrowsePull.innerHTML = origHtml;
      }
    });
  }

  // Model Install Confirmation & Path Modal setup
  const modelInstallModal = document.getElementById("model-install-modal");
  const btnCloseInstallModal = document.getElementById("btn-close-install-modal");
  const btnCancelInstallModal = document.getElementById("btn-cancel-install-modal");
  const btnConfirmInstallModel = document.getElementById("btn-confirm-install-model");
  const btnBrowseInstallPath = document.getElementById("btn-browse-install-path");
  const btnResetInstallPath = document.getElementById("btn-reset-install-path");
  const installModalPathInput = document.getElementById("install-modal-path-input");
  const btnPauseInstallDownload = document.getElementById("btn-pause-install-download");
  const btnRunBgModal = document.getElementById("btn-run-bg-modal");
  const btnPagePauseDownload = document.getElementById("btn-page-pause-download");
  const btnExpandDownloadModal = document.getElementById("btn-expand-download-modal");
  const headerDownloadingPill = document.getElementById("header-downloading-pill");
  const floatingDownloadWidget = document.getElementById("floating-download-widget");
  const btnFloatingOpen = document.getElementById("btn-floating-open");
  const btnFloatingPause = document.getElementById("btn-floating-pause");
  const btnModelsStripPause = document.getElementById("btn-models-strip-pause");
  const btnModelsStripExpand = document.getElementById("btn-models-strip-expand");

  // Model Delete Confirmation In-App Modal setup
  const btnCloseDeleteModal = document.getElementById("btn-close-delete-modal");
  const btnCancelDeleteModal = document.getElementById("btn-cancel-delete-modal");
  const btnConfirmDeleteModel = document.getElementById("btn-confirm-delete-model");

  if (btnCloseDeleteModal) btnCloseDeleteModal.addEventListener("click", closeDeleteModelModal);
  if (btnCancelDeleteModal) btnCancelDeleteModal.addEventListener("click", closeDeleteModelModal);

  if (btnConfirmDeleteModel) {
    btnConfirmDeleteModel.addEventListener("click", async () => {
      if (!pendingDeleteModel) return;
      const m = pendingDeleteModel;
      const delBtn = pendingDeleteBtn;
      const confirmLabel = document.getElementById("btn-confirm-delete-label");

      btnConfirmDeleteModel.disabled = true;
      if (confirmLabel) confirmLabel.textContent = "Uninstalling & Freeing Space...";
      if (delBtn) {
        delBtn.disabled = true;
        delBtn.textContent = "Removing...";
      }

      try {
        const res = await fetch(`${API_BASE}/api/models/delete`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: m.name }),
        });
        const data = await res.json();
        closeDeleteModelModal();
        if (data.success) {
          showToast(data.message || `Model '${m.name}' uninstalled successfully.`, "success", "Model Removed");
          await loadInstalledModels();
          await loadRecommendedModels();
          await loadModelStoragePath();
        } else {
          showToast(`Failed to uninstall: ${data.error || data.message || "Unknown error"}`, "error");
          if (delBtn) {
            delBtn.disabled = false;
            delBtn.textContent = "Uninstall";
          }
        }
      } catch (err) {
        closeDeleteModelModal();
        showToast(`Error uninstalling model: ${err.message}`, "error");
        if (delBtn) {
          delBtn.disabled = false;
          delBtn.textContent = "Uninstall";
        }
      }
    });
  }

  function closeInstallModal() {
    if (modelInstallModal) {
      modelInstallModal.classList.add("hidden");
      modelInstallModal.style.display = "none";
    }
  }

  function reopenDownloadingModal() {
    if (currentInstallTargetModel) {
      openModelInstallModal(currentInstallTargetModel);
    } else if (activeDownloadingModelTag) {
      openModelInstallModal({ tag: activeDownloadingModelTag, name: activeDownloadingModelTag });
    }
  }

  if (btnCloseInstallModal) btnCloseInstallModal.addEventListener("click", closeInstallModal);
  if (btnCancelInstallModal) {
    btnCancelInstallModal.addEventListener("click", () => {
      if (isModelDownloading || isDownloadPaused) {
        cancelActiveDownload();
      }
      closeInstallModal();
    });
  }

  const btnCancelDownloadActive = document.getElementById("btn-cancel-download-active");
  if (btnCancelDownloadActive) {
    btnCancelDownloadActive.addEventListener("click", () => {
      cancelActiveDownload();
    });
  }
  if (btnRunBgModal) {
    btnRunBgModal.addEventListener("click", () => {
      closeInstallModal();
      showToast("Download running in background. Click the bottom widget or top badge to reopen.", "info", "Background Download");
    });
  }

  if (btnPauseInstallDownload) {
    btnPauseInstallDownload.addEventListener("click", () => {
      pauseActiveDownload();
    });
  }

  if (btnPagePauseDownload) {
    btnPagePauseDownload.addEventListener("click", () => {
      pauseActiveDownload();
    });
  }

  if (headerDownloadingPill) {
    headerDownloadingPill.addEventListener("click", reopenDownloadingModal);
  }

  if (btnExpandDownloadModal) {
    btnExpandDownloadModal.addEventListener("click", reopenDownloadingModal);
  }

  if (btnFloatingOpen) {
    btnFloatingOpen.addEventListener("click", (e) => {
      e.stopPropagation();
      reopenDownloadingModal();
    });
  }

  if (btnFloatingPause) {
    btnFloatingPause.addEventListener("click", (e) => {
      e.stopPropagation();
      pauseActiveDownload();
    });
  }

  if (btnModelsStripExpand) {
    btnModelsStripExpand.addEventListener("click", reopenDownloadingModal);
  }

  if (btnModelsStripPause) {
    btnModelsStripPause.addEventListener("click", () => {
      pauseActiveDownload();
    });
  }

  const btnChangeStorage = document.getElementById("btn-change-model-storage");
  if (btnChangeStorage) {
    btnChangeStorage.addEventListener("click", async () => {
      const origHtml = btnChangeStorage.innerHTML;
      btnChangeStorage.disabled = true;
      btnChangeStorage.textContent = "Browsing...";
      try {
        const initPath = currentInstallTargetPath || "";
        const picked = await openNativeFolderDialog("Select Global Model Storage Directory", initPath);
        if (picked && picked.path) {
          currentInstallTargetPath = picked.path;
          try {
            const res = await fetch(`${API_BASE}/api/models/storage`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: picked.path }),
            });
            const data = await res.json();
            if (data.success) {
              if (data.remediation && data.remediation.requires_manual_remediation) {
                showToast(
                  `${data.remediation.summary} Drop-in: ${data.remediation.dropin_path || "systemd override"}`,
                  "warning",
                  "Systemd Service Remediation Required"
                );
              } else {
                showToast(`Model storage path updated to: ${data.path}`, "success", "Storage Updated");
              }
              loadModelStoragePath();
              loadInstalledModels();
            } else {
              showToast(`Failed to update storage: ${data.error || "Unknown error"}`, "error");
            }
          } catch (e) {
            showToast(`Error updating storage: ${e.message}`, "error");
          }
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnChangeStorage.disabled = false;
        btnChangeStorage.innerHTML = origHtml;
      }
    });
  }

  if (btnBrowseInstallPath) {
    btnBrowseInstallPath.addEventListener("click", async () => {
      const origHtml = btnBrowseInstallPath.innerHTML;
      btnBrowseInstallPath.disabled = true;
      btnBrowseInstallPath.textContent = "Browsing...";
      try {
        const initPath = (installModalPathInput ? installModalPathInput.value.trim() : "") || currentInstallTargetPath || "";
        const picked = await openNativeFolderDialog("Select Custom Model Storage Directory", initPath, installModalPathInput);
        if (picked && picked.path) {
          if (installModalPathInput) {
            installModalPathInput.value = picked.path;
            checkInstallPathStorage(picked.path);
          }
          currentInstallTargetPath = picked.path;
        }
      } catch (err) {
        console.error("Browse error:", err);
      } finally {
        btnBrowseInstallPath.disabled = false;
        btnBrowseInstallPath.innerHTML = origHtml;
      }
    });
  }

  if (installModalPathInput) {
    installModalPathInput.addEventListener("input", () => {
      checkInstallPathStorage(installModalPathInput.value.trim());
    });
  }

  if (btnResetInstallPath) {
    btnResetInstallPath.addEventListener("click", async () => {
      try {
        const res = await fetch(`${API_BASE}/api/models/storage`);
        const data = await res.json();
        if (data.success && data.path && installModalPathInput) {
          installModalPathInput.value = data.path;
          checkInstallPathStorage(data.path);
        }
      } catch (e) {
        const fallbackPath = window.__HUGUR_CAPABILITIES__?.default_model_storage_path || "";
        if (installModalPathInput && fallbackPath) {
          installModalPathInput.value = fallbackPath;
          checkInstallPathStorage(fallbackPath);
        } else {
          showToast("Could not fetch default model storage path. Enter the path manually.", "error", "Storage Path");
          if (installModalPathInput) installModalPathInput.focus();
        }
      }
    });
  }

  if (btnConfirmInstallModel) {
    btnConfirmInstallModel.addEventListener("click", () => {
      const confirmLabel = document.getElementById("btn-confirm-install-label");
      const labelText = confirmLabel ? (confirmLabel.textContent || "") : "";
      if (labelText.includes("Done") || labelText.includes("Close")) {
        closeInstallModal();
        return;
      }
      if (labelText.includes("Run in Background")) {
        closeInstallModal();
        showToast("Download running in background. Click floating widget to reopen popup.", "info", "Background Download");
        return;
      }
      if (isDownloadPaused) {
        const mTag = currentInstallTargetModel?.tag || currentInstallTargetModel?.name;
        if (isSameModelTag(mTag, activeDownloadingModelTag)) {
          resumeActiveDownload();
          return;
        } else {
          cancelActiveDownload();
        }
      }
      if (isModelDownloading) {
        return;
      }
      if (!currentInstallTargetModel) return;
      const targetPath = installModalPathInput ? installModalPathInput.value.trim() : "";
      startModelDownload(currentInstallTargetModel, targetPath);
    });
  }

  const pullValidationMsg = document.getElementById("pull-model-validation-msg");

  function validateCustomModelTag(rawTag) {
    const tag = (rawTag || "").trim();
    if (!tag) {
      return { valid: false, error: "Please enter a model tag (e.g. deepseek-r1:1.5b or hf.co/user/repo:Q4_K_M)." };
    }
    if (/\s/.test(tag)) {
      return { valid: false, error: "Model tag cannot contain spaces." };
    }
    if (tag.toLowerCase().startsWith("hf.co/")) {
      const hfOk = /^hf\.co\/[a-zA-Z0-9._-]+\/[a-zA-Z0-9._-]+(:[a-zA-Z0-9._-]+)?$/i.test(tag);
      if (!hfOk) {
        return {
          valid: false,
          error: "Invalid Hugging Face GGUF tag. Expected format: hf.co/<user>/<repo>:<quant> (e.g. hf.co/bartowski/Llama-3.2-3B-Instruct-GGUF:Q4_K_M).",
        };
      }
      return { valid: true, isHf: true };
    }
    if (!/^[a-zA-Z0-9._/-]+(:[a-zA-Z0-9._-]+)?$/.test(tag)) {
      return {
        valid: false,
        error: "Invalid model tag format. Use letters, numbers, '.', '_', '-', '/', and optional ':tag'.",
      };
    }
    return { valid: true, isHf: false };
  }

  if (pullModelNameInput) {
    pullModelNameInput.addEventListener("input", () => {
      if (pullValidationMsg) {
        pullValidationMsg.textContent = "";
        pullValidationMsg.classList.add("hidden");
      }
    });
  }

  if (btnPullModel) {
    btnPullModel.addEventListener("click", () => {
      const name = pullModelNameInput ? pullModelNameInput.value.trim() : "";
      const check = validateCustomModelTag(name);
      if (!check.valid) {
        if (pullValidationMsg) {
          pullValidationMsg.textContent = check.error;
          pullValidationMsg.classList.remove("hidden");
        }
        showToast(check.error, "warning");
        return;
      }
      if (pullValidationMsg) {
        pullValidationMsg.textContent = "";
        pullValidationMsg.classList.add("hidden");
      }
      const targetPath = document.getElementById("pull-model-target-path")?.value.trim() || "";
      openModelInstallModal({
        tag: name,
        name: name,
        size: "Variable (Depends on model weights)",
        desc: check.isHf
          ? "Hugging Face GGUF model pulled directly via Ollama hf.co registry."
          : "Custom open-weight model pulled from Ollama library or Hugging Face.",
        targetPath: targetPath,
      }, true);
    });
  }
}

async function loadModelStoragePath() {
  try {
    const res = await fetch(`${API_BASE}/api/models/storage`);
    const data = await res.json();
    if (data.success) {
      const display = document.getElementById("model-storage-path-display");
      if (display) display.textContent = data.path;
      const freeDisplay = document.getElementById("storage-free-display");
      if (freeDisplay && data.storage) {
        freeDisplay.textContent = `${data.storage.free_gb} GB Free (${data.storage.drive})`;
      }
      const targetInput = document.getElementById("pull-model-target-path");
      if (targetInput && !targetInput.value) {
        targetInput.placeholder = data.path;
      }
    }
  } catch (e) {
    console.error("Error loading model storage path:", e);
  }
}

async function loadInstalledModels() {
  try {
    const data = await fetchSystemPreflight();
    if (data.models) {
      availableModels = data.models.installed || [];
      serverVisionReady = Boolean(data.models.vision_ready);
      if (data.models.active_context_window) {
        serverContextWindow = Number(data.models.active_context_window) || serverContextWindow;
      }
      renderInstalledModels(availableModels);
      populateModelSelectors(availableModels);
      renderRecommendedModels(data.models.recommended || []);
      updateAttachmentCapabilities();
      if (data.models.storage) {
        const freeDisplay = document.getElementById("storage-free-display");
        if (freeDisplay) {
          freeDisplay.textContent = `${data.models.storage.free_gb} GB Free (${data.models.storage.drive})`;
        }
      }
    }
  } catch (err) {
    console.error("Models fetch error:", err);
  }
}

function formatHfDownloads(count) {
  const n = Number(count) || 0;
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M downloads`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k downloads`;
  return `${n} downloads`;
}

function getFitBadgeClass(badge) {
  const b = (badge || "").toUpperCase();
  if (b === "GPU_FULL") return "fit-badge-gpu-full";
  if (b === "LOW_HEADROOM_WARN") return "fit-badge-warn";
  return "fit-badge-hybrid";
}

async function loadExternalGgufRoots() {
  const bar = document.getElementById("linked-gguf-roots-bar");
  if (!bar) return;
  try {
    const res = await fetch(`${API_BASE}/api/models/gguf_roots`);
    const data = await res.json();
    renderExternalGgufRoots(data.roots || []);
  } catch (err) {
    console.warn("Failed to load external GGUF roots:", err);
  }
}

function renderExternalGgufRoots(roots) {
  const bar = document.getElementById("linked-gguf-roots-bar");
  if (!bar) return;
  bar.innerHTML = "";
  (roots || []).forEach((r) => {
    const chip = document.createElement("span");
    chip.className = "gguf-root-chip";
    const count = Number(r.gguf_count) || 0;
    const label = document.createElement("span");
    label.textContent = `${r.path} · ${count} GGUF${count === 1 ? "" : "s"}`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gguf-root-chip-unlink";
    btn.title = "Unlink folder (keeps original files on disk)";
    btn.setAttribute("aria-label", `Unlink ${r.path}`);
    btn.textContent = "×";
    btn.addEventListener("click", () => unlinkExternalGgufFolder(r.path));
    chip.appendChild(label);
    chip.appendChild(btn);
    bar.appendChild(chip);
  });
}

async function importExternalGgufFolder(targetPath) {
  const res = await fetch(`${API_BASE}/api/models/import_gguf`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: targetPath, action: "link_root", runtime: "llamacpp" }),
  });
  const data = await res.json();
  if (!res.ok || !data.success) {
    showToast(data.error || "Failed to import local GGUF folder.", "error", "Import Rejected");
    return;
  }
  const importedCount = (data.imported || []).length;
  const rejectedCount = (data.rejected || []).length;
  let msg = `Linked ${importedCount} GGUF model${importedCount === 1 ? "" : "s"} from ${data.root} (zero-copy).`;
  if (rejectedCount > 0) {
    const reasons = data.rejected.slice(0, 2).map((r) => `${r.filename}: ${r.error}`).join("; ");
    msg += ` Skipped ${rejectedCount} invalid file(s): ${reasons}`;
  }
  showToast(msg, rejectedCount > 0 ? "warning" : "success", "Local GGUF Linked");
  renderExternalGgufRoots(data.roots || []);
  await loadInstalledModels();
}

async function unlinkExternalGgufFolder(rootPath) {
  try {
    const res = await fetch(`${API_BASE}/api/models/gguf_roots?path=${encodeURIComponent(rootPath)}`, {
      method: "DELETE",
    });
    const data = await res.json();
    if (res.ok && data.success) {
      showToast(`Unlinked '${rootPath}'. Original files were not modified.`, "info", "Folder Unlinked");
      renderExternalGgufRoots(data.roots || []);
      await loadInstalledModels();
    } else {
      showToast(data.error || "Failed to unlink folder.", "error");
    }
  } catch (err) {
    showToast(`Error unlinking folder: ${err.message}`, "error");
  }
}

async function runHuggingFaceModelSearch(query) {
  const resultsEl = document.getElementById("hf-search-results");
  const offlineNotice = document.getElementById("hf-offline-notice");
  const offlineText = document.getElementById("hf-offline-notice-text");
  const btnSearch = document.getElementById("btn-hf-search");
  if (!resultsEl) return;

  if (btnSearch) btnSearch.disabled = true;
  if (offlineNotice) offlineNotice.classList.add("hidden");
  resultsEl.innerHTML = `<div class="loading-spinner">Searching Hugging Face GGUF models...</div>`;

  try {
    const res = await fetch(`${API_BASE}/api/models/search?q=${encodeURIComponent(query || "")}`);
    const data = await res.json();
    if (data.offline) {
      if (offlineNotice) offlineNotice.classList.remove("hidden");
      if (offlineText) offlineText.textContent = data.error || "Offline Mode is active. Enable Internet to search Hugging Face.";
      resultsEl.innerHTML = "";
      return;
    }
    if (!res.ok || !data.success) {
      resultsEl.innerHTML = `<div class="text-muted text-xs font-mono">${escapeHtml(data.error || "Search failed.")}</div>`;
      return;
    }
    renderHuggingFaceSearchResults(data.results || []);
  } catch (err) {
    resultsEl.innerHTML = `<div class="text-muted text-xs font-mono">Search error: ${escapeHtml(err.message)}</div>`;
  } finally {
    if (btnSearch) btnSearch.disabled = false;
  }
}

function renderHuggingFaceSearchResults(repos) {
  const resultsEl = document.getElementById("hf-search-results");
  if (!resultsEl) return;
  resultsEl.innerHTML = "";
  if (!repos || repos.length === 0) {
    resultsEl.innerHTML = `<div class="text-muted text-xs font-mono">No matching Hugging Face GGUF repositories found.</div>`;
    return;
  }

  repos.forEach((repo) => {
    const item = document.createElement("div");
    item.className = "hf-repo-item";
    item.dataset.repoId = repo.repo_id;

    const paramHtml = repo.param_badge
      ? `<span class="hf-param-pill">${escapeHtml(repo.param_badge)}</span>`
      : "";

    const headerBtn = document.createElement("button");
    headerBtn.type = "button";
    headerBtn.className = "hf-repo-header";
    headerBtn.innerHTML = `
      <span class="hf-repo-left">
        <svg class="hf-repo-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18l6-6-6-6"></path></svg>
        <span class="hf-repo-id">${escapeHtml(repo.repo_id)}</span>
        ${paramHtml}
      </span>
      <span class="hf-repo-meta">
        <span>${escapeHtml(formatHfDownloads(repo.downloads))}</span>
        <span>GGUF</span>
      </span>
    `;

    const filesContainer = document.createElement("div");
    filesContainer.className = "hf-quant-table hidden";

    let loaded = false;
    headerBtn.addEventListener("click", async () => {
      const willExpand = !item.classList.contains("expanded");
      item.classList.toggle("expanded", willExpand);
      filesContainer.classList.toggle("hidden", !willExpand);
      if (willExpand && !loaded) {
        loaded = true;
        filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">Loading GGUF quantizations &amp; VRAM fit...</span></div>`;
        try {
          const res = await fetch(`${API_BASE}/api/models/hf_files?repo_id=${encodeURIComponent(repo.repo_id)}`);
          const data = await res.json();
          if (data.offline) {
            const offlineNotice = document.getElementById("hf-offline-notice");
            if (offlineNotice) offlineNotice.classList.remove("hidden");
            filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">${escapeHtml(data.error || "Offline Mode active.")}</span></div>`;
            loaded = false;
            return;
          }
          if (!res.ok || !data.success) {
            filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">${escapeHtml(data.error || "Failed to load files.")}</span></div>`;
            loaded = false;
            return;
          }
          renderHuggingFaceQuantRows(filesContainer, repo.repo_id, data.files || []);
        } catch (err) {
          filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">Error: ${escapeHtml(err.message)}</span></div>`;
          loaded = false;
        }
      }
    });

    item.appendChild(headerBtn);
    item.appendChild(filesContainer);
    resultsEl.appendChild(item);
  });
}

function renderHuggingFaceQuantRows(container, repoId, files) {
  container.innerHTML = "";
  if (!files || files.length === 0) {
    container.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">No single-file .gguf weights found in this repository.</span></div>`;
    return;
  }

  files.forEach((f, idx) => {
    const row = document.createElement("div");
    row.className = "hf-quant-row";
    const badge = f.fit_badge || "HYBRID";
    const badgeCls = getFitBadgeClass(badge);
    const btnCls = idx === 0 && badge === "GPU_FULL" ? "btn btn-primary btn-xs" : "btn btn-secondary btn-xs";
    const sizeText = f.size_gb ? `${Number(f.size_gb).toFixed(2)} GB` : "-- GB";

    row.innerHTML = `
      <div class="hf-quant-info">
        <span class="hf-quant-label" title="${escapeHtml(f.filename)}">${escapeHtml(f.quantization || "GGUF")}</span>
        <span class="hf-quant-size">${escapeHtml(sizeText)}</span>
        <span class="fit-badge ${badgeCls}" title="${escapeHtml(f.advisory || f.fit_mode || badge)}">${escapeHtml(badge)}</span>
      </div>
      <button type="button" class="${btnCls} btn-hf-install-quant">Install</button>
    `;

    const installBtn = row.querySelector(".btn-hf-install-quant");
    if (installBtn) {
      installBtn.addEventListener("click", () => {
        const slug = (f.filename || "").replace(/\.gguf$/i, "").toLowerCase();
        startModelDownload(
          {
            tag: slug,
            name: f.filename,
            hf_url: f.download_url,
            repo_id: repoId,
            filename: f.filename,
            size_bytes: f.size_bytes || 0,
            size: sizeText,
          },
          currentInstallTargetPath || ""
        );
      });
    }
    container.appendChild(row);
  });
}

function renderInstalledModels(models) {
  if (!installedModelsList) return;
  installedModelsList.innerHTML = "";
  const managedModels = (models || []).filter((m) => !m.external);
  const badgeEl = document.getElementById("hub-local-count-badge");
  if (badgeEl) {
    badgeEl.textContent = String((models || []).length);
  }
  if (managedModels.length === 0) {
    installedModelsList.innerHTML = `<div class="hub-empty-state">No Ollama or managed models installed yet. Browse Discover or pull a tag in Download Queue.</div>`;
    return;
  }

  managedModels.forEach((m) => {
    const residentInfo = getResidentModelEntry(m.name, _latestMemoryStatus);
    const isResident = Boolean(residentInfo);
    const vramLabel = (residentInfo && Number(residentInfo.vram_mb || 0) > 0)
      ? `${(Number(residentInfo.vram_mb) / 1024).toFixed(1)} GB VRAM`
      : "";

    const card = document.createElement("div");
    card.className = `model-card ${m.is_active ? "active" : ""}`;
    const isExternal = !!m.is_external;
    const isGguf = (m.runtime || "").toLowerCase().includes("llama.cpp");
    const sizeVal = m.file_size_gb || m.size_gb || 0;
    const metaParts = [`${sizeVal} GB`];
    if (isGguf) metaParts.push("llama.cpp");
    else if (m.model_type !== "image") metaParts.push("Ollama Engine");
    if (m.arch) metaParts.push(m.arch);
    if (isExternal) metaParts.push("Imported");
    if (m.native_ctx) metaParts.push(`Context ${m.native_ctx}`);

    if (vramLabel) metaParts.push(vramLabel);

    const statusBadge = m.is_active
      ? `<span class="active-badge">Active</span>`
      : (isExternal ? `<span class="imported-badge">Imported</span>` : "");

    const removeBtnHtml = isExternal
      ? `<button class="btn btn-sm btn-unlink-model" data-root="${escapeHtml(m.source_root || "")}" title="Unlink external folder without deleting files on disk">Unlink Folder</button>`
      : `<button class="btn btn-sm btn-delete-model" data-name="${escapeHtml(m.name)}" title="Uninstall and remove model to free disk space">
          <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          Uninstall
        </button>`;

    card.innerHTML = `
      <div class="model-card-header">
        <span class="model-name font-mono-target">${escapeHtml(m.name)}</span>
        <div class="model-card-badges">
          ${isResident ? `<span class="resident-badge" title="${escapeHtml(vramLabel || "Loaded in GPU/RAM memory")}">Resident</span>` : ""}
          ${statusBadge}
        </div>
      </div>
      <div class="model-meta font-mono-target">
        <span>${escapeHtml(metaParts.join(" · "))}</span>
      </div>
      <div class="model-actions">
        ${!m.is_active ? `<button class="btn btn-primary btn-sm btn-activate-model" data-name="${escapeHtml(m.name)}">Activate</button>` : ""}
        ${isResident ? `<button class="btn btn-secondary btn-sm btn-unload-model" data-name="${escapeHtml(m.name)}" title="Unload this model from VRAM without uninstalling from disk">
          <svg class="btn-icon-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 5 5 14 19 14 12 5"></polygon><line x1="5" x2="19" y1="19" y2="19"></line></svg>
          <span>Unload</span>
        </button>` : ""}
        ${removeBtnHtml}
      </div>
    `;

    const actBtn = card.querySelector(".btn-activate-model");
    if (actBtn) {
      actBtn.addEventListener("click", async () => {
        await switchModel(m.name);
      });
    }

    const unloadBtn = card.querySelector(".btn-unload-model");
    if (unloadBtn) {
      unloadBtn.addEventListener("click", async () => {
        await ejectResidentModel({
          model: m.name,
          engine: (residentInfo && residentInfo.engine) || "ollama",
          ejectAll: false,
          triggerBtn: unloadBtn,
        });
      });
    }

    const unlinkBtn = card.querySelector(".btn-unlink-model");
    if (unlinkBtn) {
      unlinkBtn.addEventListener("click", async () => {
        const root = unlinkBtn.getAttribute("data-root");
        if (root) await unlinkExternalGgufFolder(root);
      });
    }

    const delBtn = card.querySelector(".btn-delete-model");
    if (delBtn) {
      delBtn.addEventListener("click", () => {
        openDeleteModelModal(m, delBtn);
      });
    }

    installedModelsList.appendChild(card);
  });
}

let pendingDeleteModel = null;
let pendingDeleteBtn = null;

function openDeleteModelModal(modelObj, btnElement) {
  pendingDeleteModel = modelObj;
  pendingDeleteBtn = btnElement;

  const modal = document.getElementById("model-delete-confirm-modal");
  const nameEl = document.getElementById("delete-modal-model-name");
  const sizeEl = document.getElementById("delete-modal-model-size");
  const confirmBtn = document.getElementById("btn-confirm-delete-model");
  const confirmLabel = document.getElementById("btn-confirm-delete-label");

  if (!modal) return;

  if (nameEl) nameEl.textContent = modelObj.name;
  if (sizeEl) sizeEl.textContent = modelObj.size_gb ? `~${modelObj.size_gb} GB` : "Variable";
  if (confirmBtn) confirmBtn.disabled = false;
  if (confirmLabel) confirmLabel.textContent = "Uninstall & Free Space";

  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

function closeDeleteModelModal() {
  const modal = document.getElementById("model-delete-confirm-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  pendingDeleteModel = null;
  pendingDeleteBtn = null;
}

let latestRecommendedModels = [];
let recommendedSearchQuery = "";
let recommendedCategoryFilter = "all";
let currentInstallTargetModel = null;
let currentInstallTargetPath = "";
let isModelDownloading = false;
let isDownloadPaused = false;
let activeDownloadingModelTag = null;
let activeDownloadPct = 0;
let activeDownloadBytes = "0 MB / 0 MB";
let activeDownloadStatus = "";
let activeDownloadAbortController = null;

function isSameModelTag(tagA, tagB) {
  if (!tagA || !tagB) return false;
  const a = tagA.trim().toLowerCase();
  const b = tagB.trim().toLowerCase();
  if (a === b) return true;
  const cleanA = a.endsWith(":latest") ? a.slice(0, -7) : a;
  const cleanB = b.endsWith(":latest") ? b.slice(0, -7) : b;
  return cleanA === cleanB;
}

function matchesRecommendedCategory(rec, categoryFilter) {
  if (!categoryFilter || categoryFilter === "all") return true;
  const hay = `${rec.category || ""} ${rec.name || ""} ${rec.tag || ""} ${rec.desc || ""}`.toLowerCase();
  if (categoryFilter === "coding") {
    return /(coding|coder|software engineering|starcoder|codestral|devstral|code)/.test(hay);
  }
  if (categoryFilter === "reasoning") {
    return /(reasoning|deepseek-r1|\br1\b|qwq|think|math|distill|agent|logic)/.test(hay);
  }
  if (categoryFilter === "vision") {
    return /(vision|llava|moondream|multimodal|image|flux|sdxl|\bvl\b|pixtral)/.test(hay);
  }
  return hay.includes(categoryFilter);
}

function renderRecommendedModels(recs) {
  if (!recommendedModelsGrid) return;
  latestRecommendedModels = recs || [];
  recommendedModelsGrid.innerHTML = "";

  const q = (recommendedSearchQuery || "").trim().toLowerCase();
  const filtered = latestRecommendedModels.filter((rec) => {
    if (!matchesRecommendedCategory(rec, recommendedCategoryFilter)) return false;
    if (!q) return true;
    const hay = `${rec.name || ""} ${rec.tag || ""} ${rec.category || ""} ${rec.desc || ""}`.toLowerCase();
    return hay.includes(q);
  });

  if (filtered.length === 0) {
    recommendedModelsGrid.innerHTML = `<div class="text-muted text-xs" style="grid-column: 1 / -1; padding: 12px 2px;">No recommended models match your current filter.</div>`;
    return;
  }

  const normActive = (activeDownloadingModelTag || "").trim().toLowerCase();

  filtered.forEach((rec) => {
    const card = document.createElement("div");
    card.className = "recommended-model-card";

    const normTag = (rec.tag || "").trim().toLowerCase();
    const normName = (rec.name || "").trim().toLowerCase();

    const isDownloadingThis = (isModelDownloading || isDownloadPaused) && normActive && (
      isSameModelTag(normActive, normTag) ||
      isSameModelTag(normActive, normName)
    );

    let footerBtnHtml = "";
    if (rec.is_installed) {
      footerBtnHtml = `<span class="active-badge">${SVG_ICONS.check} Installed</span>`;
    } else if (isDownloadingThis) {
      if (isDownloadPaused) {
        footerBtnHtml = `<button type="button" class="btn btn-warning btn-sm btn-download-rec downloading-paused" data-tag="${escapeHtml(rec.tag)}" title="Click to view download popup or resume"><svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Paused (${activeDownloadPct || 0}%)</span></button>`;
      } else {
        footerBtnHtml = `<button type="button" class="btn btn-primary btn-sm btn-download-rec downloading-active" data-tag="${escapeHtml(rec.tag)}" title="Click to view live download progress in popup"><span class="spinner-inline"></span> <span>Downloading (${activeDownloadPct || 0}%)...</span></button>`;
      }
    } else if (isModelDownloading || isDownloadPaused) {
      footerBtnHtml = `<button type="button" class="btn btn-secondary btn-sm btn-download-rec" data-tag="${escapeHtml(rec.tag)}" title="Download in progress (${activeDownloadingModelTag || 'another model'}). Click to view details or switch.">Install Model</button>`;
    } else {
      footerBtnHtml = `<button type="button" class="btn btn-primary btn-sm btn-download-rec" data-tag="${escapeHtml(rec.tag)}">Install Model</button>`;
    }

    const fitMode = rec.vram_fit && rec.vram_fit.fit_mode ? String(rec.vram_fit.fit_mode) : "";
    const fitClass = fitMode === "GPU_FULL"
      ? "fit-full"
      : (fitMode.includes("HYBRID") || fitMode.includes("OFFLOAD"))
        ? "fit-hybrid"
        : (fitMode.includes("WARN") || fitMode.includes("CPU"))
          ? "fit-warn"
          : "";
    const fitBadge = fitMode
      ? `<span class="rec-fit-badge ${fitClass}" title="${escapeHtml(rec.vram_fit.advisory || "")}">${escapeHtml(fitMode)}</span>`
      : `<span></span>`;
    card.innerHTML = `
      <div class="rec-model-header">
        <span class="rec-model-name">${escapeHtml(rec.name)}</span>
        <span class="rec-model-size">${escapeHtml(rec.size)}</span>
      </div>
      <div class="rec-model-desc">${escapeHtml(rec.desc)}</div>
      <div class="rec-model-footer">
        ${fitBadge}
        ${footerBtnHtml}
      </div>
    `;

    const dlBtn = card.querySelector(".btn-download-rec");
    if (dlBtn) {
      dlBtn.addEventListener("click", () => {
        openModelInstallModal(rec, false);
      });
    }

    recommendedModelsGrid.appendChild(card);
  });
}

function syncDownloadUI(pct, statusText, bytesText, isPaused = false) {
  if (pct !== undefined && pct !== null) activeDownloadPct = pct;
  if (statusText) activeDownloadStatus = statusText;
  if (bytesText) activeDownloadBytes = bytesText;

  const tag = activeDownloadingModelTag || "Model";

  // 1. Modal Elements
  const statusEl = document.getElementById("install-modal-status-text");
  const pctEl = document.getElementById("install-modal-pct-text");
  const barEl = document.getElementById("install-modal-progress-bar");
  const bytesEl = document.getElementById("install-modal-bytes-text");
  const pauseBtn = document.getElementById("btn-pause-install-download");

  if (statusEl && activeDownloadStatus) statusEl.textContent = activeDownloadStatus;
  if (pctEl) pctEl.textContent = `${activeDownloadPct}%`;
  if (barEl) barEl.style.width = `${activeDownloadPct}%`;
  if (bytesEl && activeDownloadBytes) bytesEl.textContent = activeDownloadBytes;

  const playSvg = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>`;
  const pauseSvg = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="4" width="4" height="16"></rect><rect x="14" y="4" width="4" height="16"></rect></svg>`;

  if (pauseBtn) {
    if (isPaused) {
      pauseBtn.classList.remove("text-danger");
      pauseBtn.classList.add("btn-primary", "paused");
      pauseBtn.innerHTML = `${playSvg}<span id="btn-pause-download-label">Resume Download</span>`;
    } else {
      pauseBtn.classList.remove("btn-primary", "paused");
      pauseBtn.classList.add("text-danger");
      pauseBtn.innerHTML = `${pauseSvg}<span id="btn-pause-download-label">Pause Download</span>`;
    }
  }

  // 2. Global Floating Widget
  const floatingWidget = document.getElementById("floating-download-widget");
  const floatingName = document.getElementById("floating-dl-name");
  const floatingPct = document.getElementById("floating-dl-pct");
  const floatingBar = document.getElementById("floating-mini-bar-fill");
  const floatingBytes = document.getElementById("floating-dl-bytes");
  const floatingPauseBtn = document.getElementById("btn-floating-pause");

  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    if (floatingName) floatingName.textContent = isPaused ? `⏸ Paused: ${tag}` : `Downloading ${tag}`;
    if (floatingPct) floatingPct.textContent = `${activeDownloadPct}%`;
    if (floatingBar) floatingBar.style.width = `${activeDownloadPct}%`;
    if (floatingBytes) floatingBytes.textContent = activeDownloadBytes;
    if (floatingPauseBtn) {
      floatingPauseBtn.classList.toggle("paused", !!isPaused);
      floatingPauseBtn.innerHTML = isPaused
        ? `${playSvg}<span id="btn-floating-pause-text">Resume</span>`
        : `${pauseSvg}<span id="btn-floating-pause-text">Pause</span>`;
    }
  }

  // 3. Header Pill
  const headerPill = document.getElementById("header-downloading-pill");
  const headerText = document.getElementById("header-download-text");
  if (headerPill) {
    headerPill.classList.remove("hidden");
    if (headerText) {
      headerText.textContent = isPaused ? `⏸ ${tag} ${activeDownloadPct}%` : `⬇ ${tag} ${activeDownloadPct}%`;
    }
  }

  // 4. Models Strip Banner on Models Page
  const strip = document.getElementById("models-active-download-strip");
  const stripTitle = document.getElementById("models-strip-title");
  const stripStatus = document.getElementById("models-strip-status");
  const stripBar = document.getElementById("models-strip-bar");
  const stripPct = document.getElementById("models-strip-pct-val");
  const stripBytes = document.getElementById("models-strip-bytes");
  const stripPauseBtn = document.getElementById("btn-models-strip-pause");

  if (strip) {
    strip.classList.remove("hidden");
    if (stripTitle) stripTitle.textContent = isPaused ? `⏸ Paused: ${tag}` : `Downloading ${tag}`;
    if (stripStatus) stripStatus.textContent = activeDownloadStatus || "In progress...";
    if (stripBar) stripBar.style.width = `${activeDownloadPct}%`;
    if (stripPct) stripPct.textContent = `${activeDownloadPct}%`;
    if (stripBytes) stripBytes.textContent = activeDownloadBytes;
    if (stripPauseBtn) {
      stripPauseBtn.classList.toggle("paused", !!isPaused);
      stripPauseBtn.classList.toggle("text-danger", !isPaused);
      stripPauseBtn.innerHTML = isPaused
        ? `${playSvg}<span id="btn-models-strip-pause-label">Resume</span>`
        : `${pauseSvg}<span id="btn-models-strip-pause-label">Pause</span>`;
    }
  }

  // 5. Card buttons live update
  const activeCardBtn = Array.from(document.querySelectorAll(".btn-download-rec")).find((el) => el.getAttribute("data-tag") === tag) ||
                        document.querySelector(`.btn-download-rec.downloading-active`) ||
                        document.querySelector(`.btn-download-rec.downloading-paused`);
  if (activeCardBtn) {
    if (isPaused) {
      activeCardBtn.className = "btn btn-warning btn-sm btn-download-rec downloading-paused";
      activeCardBtn.innerHTML = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Paused (${activeDownloadPct}%)</span>`;
    } else {
      activeCardBtn.className = "btn btn-primary btn-sm btn-download-rec downloading-active";
      activeCardBtn.innerHTML = `<span class="spinner-inline"></span> <span>Downloading (${activeDownloadPct}%)...</span>`;
    }
  }

  // 6. Pull input progress on main page
  if (pullProgressContainer) pullProgressContainer.classList.remove("hidden");
  if (pullProgressBar) pullProgressBar.style.width = `${activeDownloadPct}%`;
  if (pullPercentText) pullPercentText.textContent = `${activeDownloadPct}%`;
  if (pullStatusText && activeDownloadStatus) pullStatusText.textContent = activeDownloadStatus;
}

function hideDownloadWidgets() {
  document.getElementById("floating-download-widget")?.classList.add("hidden");
  document.getElementById("header-downloading-pill")?.classList.add("hidden");
  document.getElementById("models-active-download-strip")?.classList.add("hidden");
  if (pullProgressContainer) pullProgressContainer.classList.add("hidden");
}

async function loadRecommendedModels() {
  try {
    const res = await fetch(`${API_BASE}/api/models/recommended`);
    const data = await res.json();
    if (data.success && data.recommended) {
      renderRecommendedModels(data.recommended);
    }
  } catch (e) {
    console.warn("Failed to load recommended models:", e);
  }
}

function pauseActiveDownload() {
  if (isModelDownloading) {
    if (activeDownloadAbortController) {
      activeDownloadAbortController.abort();
      activeDownloadAbortController = null;
    }
    isModelDownloading = false;
    isDownloadPaused = true;

    syncDownloadUI(activeDownloadPct, `Download paused at ${activeDownloadPct}%. Progress saved.`, activeDownloadBytes, true);

    const confirmLabel = document.getElementById("btn-confirm-install-label");
    if (confirmLabel) confirmLabel.textContent = "Confirm & Resume Download";
    const cancelBtn = document.getElementById("btn-cancel-install-modal");
    if (cancelBtn) cancelBtn.style.display = "";

    showToast(`Model download paused for ${activeDownloadingModelTag || "model"} (${activeDownloadPct}%).`, "warning", "Download Paused");

    if (latestRecommendedModels.length > 0) {
      renderRecommendedModels(latestRecommendedModels);
    }
  } else if (isDownloadPaused) {
    resumeActiveDownload();
  }
}

function cancelActiveDownload() {
  if (activeDownloadAbortController) {
    activeDownloadAbortController.abort();
    activeDownloadAbortController = null;
  }
  const cancelledModel = activeDownloadingModelTag || "model";
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadPct = 0;
  activeDownloadBytes = "0 MB / 0 MB";
  activeDownloadStatus = "";

  hideDownloadWidgets();

  const progressSec = document.getElementById("install-modal-progress-section");
  if (progressSec) progressSec.classList.add("hidden");

  const confirmBtn = document.getElementById("btn-confirm-install-model");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (confirmBtn) {
    confirmBtn.disabled = false;
    confirmBtn.classList.remove("btn-secondary");
    confirmBtn.classList.add("btn-primary");
  }
  if (confirmLabel) confirmLabel.textContent = "Confirm & Download Model";
  if (cancelBtn) cancelBtn.style.display = "";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  showToast(`Cancelled download for ${cancelledModel}.`, "info", "Download Cancelled");

  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }
}

function resumeActiveDownload() {
  isDownloadPaused = false;
  if (!currentInstallTargetModel && activeDownloadingModelTag) {
    currentInstallTargetModel = { tag: activeDownloadingModelTag, name: activeDownloadingModelTag };
  }
  if (currentInstallTargetModel) {
    showToast(`Resuming download for ${activeDownloadingModelTag || currentInstallTargetModel.name}...`, "info", "Download Resumed");
    startModelDownload(currentInstallTargetModel, currentInstallTargetPath);
  }
}

function getNavigableCustomModelItems() {
  const modelsCol = document.getElementById("cmd-models-col") || document.getElementById("custom-model-menu");
  if (!modelsCol) return [];
  const items = [];
  modelsCol.querySelectorAll(".cmd-option, .cmd-provider-row").forEach((el) => {
    const sub = el.closest(".cmd-submenu");
    if (sub) {
      const provItem = sub.closest(".cmd-provider-item");
      if (!provItem || !provItem.classList.contains("is-open")) return;
    }
    items.push(el);
  });
  return items;
}

function focusCustomModelItem(targetEl) {
  if (!targetEl || typeof targetEl.focus !== "function") return;
  const modelsCol = document.getElementById("cmd-models-col") || document.getElementById("custom-model-menu");
  if (modelsCol) {
    modelsCol.querySelectorAll(".cmd-option.is-kb-focused, .cmd-provider-row.is-kb-focused").forEach((el) => {
      el.classList.remove("is-kb-focused");
    });
  }
  targetEl.classList.add("is-kb-focused");
  targetEl.focus();
}

function focusInitialCustomModelItem(preferLast = false) {
  const items = getNavigableCustomModelItems();
  if (items.length === 0) return;
  if (preferLast) {
    focusCustomModelItem(items[items.length - 1]);
    return;
  }
  const activeOpt = items.find((el) => el.classList.contains("cmd-option") && el.classList.contains("is-active"));
  focusCustomModelItem(activeOpt || items[0]);
}

let customModelMenuController = null;

function setProviderSubmenuExpanded(provItem, expanded) {
  if (!provItem) return;
  const row = provItem.querySelector(".cmd-provider-row");
  if (row) {
    row.setAttribute("aria-expanded", expanded ? "true" : "false");
  }
}

function activateCustomModelOption(optEl) {
  if (!optEl) return;
  if (optEl.classList.contains("is-offline-disabled") || optEl.getAttribute("aria-disabled") === "true") {
    showToast("Cloud model is disabled in complete Offline Air-Gap mode. Enable Internet to use this model.", "warning", "Offline Mode");
    return;
  }
  const val = optEl.getAttribute("data-value");
  if (val) {
    selectCustomModel(val, { restoreFocus: true });
  }
}

function setupCustomModelDropdown() {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!trigger || !menu) return;
  if (trigger._boundCustomModelDropdown) return;
  trigger._boundCustomModelDropdown = true;

  const modelsCol = document.getElementById("cmd-models-col") || menu;
  const isMenuClosed = () =>
    menu.classList.contains("hidden") ||
    menu.hasAttribute("hidden") ||
    (typeof getComputedStyle === "function" && getComputedStyle(menu).display === "none");

  if (window.HugurKeyboardMenu && typeof window.HugurKeyboardMenu.createCompositeMenuController === "function") {
    customModelMenuController = window.HugurKeyboardMenu.createCompositeMenuController({
      trigger,
      menu: modelsCol,
      itemSelector: '.cmd-option, .cmd-provider-row',
      submenuTriggerSelector: '.cmd-provider-row[aria-haspopup="menu"]',
      submenuContainerSelector: '.cmd-provider-item',
      submenuSelector: '.cmd-submenu[role="menu"]',
      isOpen: () => !isMenuClosed(),
      closeOnTab: modelsCol === menu,
      onOpenMenu: ({ focusMode } = {}) => {
        openCustomModelMenu({ focusMode: focusMode || "initial" });
      },
      onCloseMenu: ({ restoreFocus = false } = {}) => {
        closeCustomModelMenu({ restoreFocus });
      },
      onOpenSubmenu: (pRow) => {
        const provItem = pRow?.closest(".cmd-provider-item");
        if (!provItem) return;
        modelsCol.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((other) => {
          if (other !== provItem) {
            other.classList.remove("is-open", "is-hovered");
            setProviderSubmenuExpanded(other, false);
          }
        });
        provItem.classList.add("is-open");
        setProviderSubmenuExpanded(provItem, true);
        positionProviderSubmenu(provItem);
      },
      onCloseSubmenu: (pRow) => {
        const provItem = pRow?.closest(".cmd-provider-item");
        if (!provItem) return;
        provItem.classList.remove("is-open", "is-hovered");
        setProviderSubmenuExpanded(provItem, false);
      },
      onActivateItem: (optEl) => {
        activateCustomModelOption(optEl);
      },
    });
  }

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (isMenuClosed()) {
      openCustomModelMenu({ focusMode: "initial" });
    } else {
      closeCustomModelMenu({ restoreFocus: true });
    }
  });

  if (!customModelMenuController) {
    trigger.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        if (isMenuClosed()) {
          openCustomModelMenu();
        }
        focusInitialCustomModelItem(e.key === "ArrowUp");
      } else if (e.key === "Enter" || e.key === " ") {
        if (isMenuClosed()) {
          e.preventDefault();
          e.stopPropagation();
          openCustomModelMenu();
          focusInitialCustomModelItem(false);
        }
      } else if (e.key === "Escape" && !isMenuClosed()) {
        e.preventDefault();
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
      }
    });

    menu.addEventListener("keydown", (e) => {
      if (isMenuClosed()) return;
      const tag = e.target && e.target.tagName ? String(e.target.tagName).toUpperCase() : "";
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
        return;
      }
      // Let native select/button in the memory column handle its own keys
      if (tag === "SELECT" || tag === "BUTTON" || tag === "INPUT") {
        return;
      }
      const items = getNavigableCustomModelItems();
      if (items.length === 0) return;
      const currentIdx = items.indexOf(document.activeElement);

      if (e.key === "ArrowDown") {
        e.preventDefault();
        const nextIdx = currentIdx < 0 ? 0 : (currentIdx + 1) % items.length;
        focusCustomModelItem(items[nextIdx]);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        const prevIdx = currentIdx <= 0 ? items.length - 1 : currentIdx - 1;
        focusCustomModelItem(items[prevIdx]);
      } else if (e.key === "Home") {
        e.preventDefault();
        focusCustomModelItem(items[0]);
      } else if (e.key === "End") {
        e.preventDefault();
        focusCustomModelItem(items[items.length - 1]);
      } else if (e.key === "Enter" || e.key === " ") {
        const focused = document.activeElement;
        if (focused && focused.classList && focused.classList.contains("cmd-option")) {
          e.preventDefault();
          e.stopPropagation();
          activateCustomModelOption(focused);
        } else if (focused && focused.classList && focused.classList.contains("cmd-provider-row")) {
          e.preventDefault();
          e.stopPropagation();
          focused.click();
          const provItem = focused.closest(".cmd-provider-item");
          if (provItem && provItem.classList.contains("is-open")) {
            const firstSubOpt = provItem.querySelector(".cmd-submenu .cmd-option");
            if (firstSubOpt) focusCustomModelItem(firstSubOpt);
          }
        }
      }
    });
  }

  menu.addEventListener("focusout", (e) => {
    if (isMenuClosed()) return;
    const nextFocus = e.relatedTarget;
    if (nextFocus && (menu.contains(nextFocus) || trigger.contains(nextFocus))) {
      return;
    }
    if (nextFocus) {
      closeCustomModelMenu({ restoreFocus: false });
    }
  });

  document.addEventListener("click", (e) => {
    if (!isMenuClosed() && !menu.contains(e.target) && !trigger.contains(e.target)) {
      closeCustomModelMenu({ restoreFocus: false });
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !isMenuClosed()) {
      e.preventDefault();
      closeCustomModelMenu({ restoreFocus: true });
    }
  });
}

function positionProviderSubmenu(provItem) {
  const sub = provItem?.querySelector(".cmd-submenu");
  if (!sub) return;
  const rect = provItem.getBoundingClientRect();
  const subW = Math.min(300, Math.max(220, window.innerWidth - 260));
  const leftPos = Math.max(12, Math.min(rect.right - 2, window.innerWidth - subW - 12));
  const maxSubH = Math.max(160, Math.min(340, window.innerHeight - 24));
  sub.style.width = `${subW}px`;
  sub.style.left = `${leftPos}px`;
  sub.style.maxHeight = `${maxSubH}px`;
  const estH = Math.min(maxSubH, Math.max(120, sub.scrollHeight || 220));
  const topPos = Math.max(8, Math.min(rect.top - 4, window.innerHeight - estH - 12));
  sub.style.top = `${topPos}px`;
}

function positionUnifiedPopover() {
  const dropdown = document.getElementById("custom-model-dropdown");
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!dropdown || !trigger || !menu) return;

  const sidebar = document.querySelector(".sidebar, .app-sidebar");
  const sidebarRight = sidebar ? Math.ceil(sidebar.getBoundingClientRect().right) : 0;
  const minLeft = sidebarRight > 0 ? sidebarRight + 8 : 12;
  const maxAllowedW = Math.max(300, window.innerWidth - minLeft - 12);
  const popW = Math.min(620, maxAllowedW);

  const dropRect = dropdown.getBoundingClientRect();
  const desiredViewportLeft = Math.max(minLeft, Math.min(dropRect.left, window.innerWidth - popW - 12));
  const relLeft = Math.round(desiredViewportLeft - dropRect.left);

  const trigRect = trigger.getBoundingClientRect();
  const availH = Math.max(260, Math.floor(window.innerHeight - trigRect.bottom - 18));

  menu.style.width = `${popW}px`;
  menu.style.left = `${relLeft}px`;
  menu.style.maxHeight = `${availH}px`;
}

function openCustomModelMenu(options = {}) {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  positionUnifiedPopover();
  menu.classList.remove("hidden");
  menu.removeAttribute("hidden");
  trigger.classList.add("is-open");
  trigger.setAttribute("aria-expanded", "true");
  if (customModelMenuController) {
    customModelMenuController.syncRovingTabindex();
    const focusMode = options.focusMode || "initial";
    if (focusMode === "first") {
      customModelMenuController.focusFirstItem();
    } else if (focusMode === "last") {
      customModelMenuController.focusLastItem();
    } else if (focusMode !== "none") {
      customModelMenuController.focusInitialItem();
    }
  }

  // Refresh live memory status (with top external apps) and model fit matrix on open
  refreshMemoryOptimizerPill(true);
  refreshModelFitMatrix();
}

function closeCustomModelMenu(options = {}) {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  const wasOpen = !menu.classList.contains("hidden") && !menu.hasAttribute("hidden");
  menu.classList.add("hidden");
  menu.setAttribute("hidden", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  menu.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((item) => {
    item.classList.remove("is-open");
    item.classList.remove("is-hovered");
    setProviderSubmenuExpanded(item, false);
  });
  if (options && options.restoreFocus && wasOpen && typeof trigger.focus === "function") {
    trigger.focus();
  }
}

const MODEL_TIER_KEYWORDS = {
  reasoning: [
    "bonsai",
    "ternary",
    "r1",
    "reasoner",
    "deepseek-r1",
    "o1",
    "o3",
    "qwq",
    "thinking",
  ],
  code: ["coder", "starcoder"],
  pro: [
    "deepseek",
    "hydrogen",
    "carbon",
    "pro",
    "ultra",
    "opus",
    "sonnet",
    "70b",
    "405b",
    "large",
  ],
  fast: [
    "flash-lite",
    "instant",
    "tiny",
    "lite",
    "nano",
    "haiku",
    "1b",
    "1.5b",
    "2b",
    "e2b",
  ],
  balanced: [
    "flash",
    "versatile",
    "balanced",
    "turbo",
    "3b",
    "4b",
    "7b",
    "8b",
    "9b",
    "12b",
    "14b",
    "27b",
    "32b",
  ],
};

const MODEL_TIER_BADGES = {
  reasoning: { label: "Reasoning", cssClass: "reasoning" },
  code: { label: "Code", cssClass: "code" },
  pro: { label: "Pro", cssClass: "pro" },
  fast: { label: "Fast", cssClass: "fast" },
  balanced: { label: "Balanced", cssClass: "balanced" },
  general: { label: "General", cssClass: "general" },
};

const MODEL_TIER_STRATEGY = {
  reasoning: "auto:smart",
  code: "auto:smart",
  pro: "auto:smart",
  fast: "auto:fast",
  balanced: "auto",
  general: "auto",
};

function classifyModelTier(modelName) {
  const m = String(modelName || "").toLowerCase();

  // 1. Deep Reasoning & Math models
  if (MODEL_TIER_KEYWORDS.reasoning.some((kw) => m.includes(kw))) {
    return "reasoning";
  }

  // 2. Code specialized models
  if (
    MODEL_TIER_KEYWORDS.code.some((kw) => m.includes(kw)) ||
    (m.includes("code") && !m.includes("decode"))
  ) {
    return "code";
  }

  // 3. Pro / Flagship / Frontier / High-parameter models
  if (MODEL_TIER_KEYWORDS.pro.some((kw) => m.includes(kw))) {
    return "pro";
  }

  // 4. Ultra-Fast / lightweight models (must check BEFORE regular flash!)
  if (
    MODEL_TIER_KEYWORDS.fast.some((kw) => m.includes(kw)) ||
    (m.includes("mini") && !m.includes("gemini"))
  ) {
    return "fast";
  }

  // 5. Balanced / Versatile / Medium Workhorse models
  if (MODEL_TIER_KEYWORDS.balanced.some((kw) => m.includes(kw))) {
    return "balanced";
  }

  return "general";
}

function getModelCategoryBadge(modelName) {
  const tier = classifyModelTier(modelName);
  return { ...(MODEL_TIER_BADGES[tier] || MODEL_TIER_BADGES.general) };
}

function updateTriggerLabel(labelText) {
  _activeTriggerLabel = labelText || "Auto (Balanced Routing)";
  updateUnifiedHeaderTrigger();
}

function selectCustomModel(modelValue, options = {}) {
  if (!headerModelSelect) return;
  const isOffline = (toggleInternet && !toggleInternet.checked);
  if (isOffline) {
    const cloudProviders = window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(modelValue)) {
      showToast("Cloud models are disabled while Offline Air-Gap Mode is active.", "warning", "Offline Mode");
      return;
    }
  }
  headerModelSelect.value = modelValue;
  activeModel = modelValue;
  headerModelSelect.dispatchEvent(new Event("change"));
  closeCustomModelMenu({ restoreFocus: options.restoreFocus !== false });
  populateModelSelectors(availableModels);
}

function populateModelSelectors(models) {
  const isOffline = (toggleInternet && !toggleInternet.checked);
  let currentVal = activeModel || (headerModelSelect ? headerModelSelect.value : "auto");
  if (isOffline) {
    const cloudProviders = window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(currentVal)) {
      const local = (models || []).find(m => m.name && !allCloudModels.includes(m.name));
      currentVal = local ? local.name : "auto";
      activeModel = currentVal;
    }
  }

  if (!headerModelSelect) return;
  headerModelSelect.innerHTML = "";
  let hasSelected = false;
  let activeDisplayLabel = "";

  const menuEl = document.getElementById("custom-model-menu");
  const modelsColEl = document.getElementById("cmd-models-col") || menuEl;
  const menuWasOpen = Boolean(menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden"));
  let focusedOptionValue = null;
  let focusedProviderId = null;
  if (menuWasOpen && modelsColEl && document.activeElement && modelsColEl.contains(document.activeElement)) {
    if (document.activeElement.classList && document.activeElement.classList.contains("cmd-option")) {
      focusedOptionValue = document.activeElement.getAttribute("data-value");
    } else if (document.activeElement.classList && document.activeElement.classList.contains("cmd-provider-row")) {
      const prov = document.activeElement.closest(".cmd-provider-item");
      focusedProviderId = prov ? prov.getAttribute("data-provider-id") : null;
    }
  }
  if (modelsColEl) modelsColEl.innerHTML = "";

  // 1. Intelligent Strategy Presets (Auto / Fast / Smart / Fusion)
  const grpStrategies = document.createElement("optgroup");
  grpStrategies.label = "Strategy Presets";
  const virtualModels = [
    { value: "auto", label: "Auto (Balanced Routing)" },
    { value: "auto:fast", label: "Fast (Speed Optimized)" },
    { value: "auto:smart", label: "Smart (Deep Reasoning / R1)" },
    { value: "fusion", label: "Fusion (Multi-Model Synthesis)" },
  ];

  let stratHtml = `<div class="cmd-group" role="group" aria-label="Strategy Presets"><div class="cmd-group-title" aria-hidden="true">Strategy Presets</div>`;
  virtualModels.forEach((vm) => {
    const opt = document.createElement("option");
    opt.value = vm.value;
    opt.textContent = vm.label;
    const isAct = (vm.value === currentVal && !hasSelected);
    if (isAct) {
      opt.selected = true;
      activeModel = vm.value;
      hasSelected = true;
      activeDisplayLabel = vm.label;
    }
    grpStrategies.appendChild(opt);

    stratHtml += `
      <div class="cmd-option ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" tabindex="-1" data-value="${escapeHtml(vm.value)}">
        <div class="cmd-opt-main">
          <span class="cmd-opt-name">${escapeHtml(vm.label)}</span>
        </div>
        ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
      </div>
    `;
  });
  stratHtml += `</div>`;
  headerModelSelect.appendChild(grpStrategies);

  // 2. Active Cloud Models (Cascading Hover Submenus by Provider Company!)
  const cloudProviders = window.__cloudProviders || [];
  let cloudHtml = "";

  cloudProviders.forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const hasKeys = (prov.key_count && prov.key_count > 0) || isZeroKey || Boolean(prov.has_key);
    const modelsList = prov.models || [];
    if (hasKeys && modelsList.length > 0) {
      const grpProv = document.createElement("optgroup");
      const provTitle = prov.name || prov.id.toUpperCase();
      const submenuId = `cmd-submenu-${String(prov.id || "provider").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
      grpProv.label = `${provTitle} (${isZeroKey && !prov.key_count ? 'Zero-Key Cloud' : 'Cloud'}${isOffline ? ' - Offline' : ''})`;

      let subItemsHtml = "";
      modelsList.forEach((mName) => {
        const opt = document.createElement("option");
        opt.value = mName;
        const badge = getModelCategoryBadge(mName);
        if (isOffline) {
          opt.disabled = true;
          opt.textContent = `${mName} (${badge.label} Cloud - Offline)`;
        } else {
          opt.textContent = `${mName} (${badge.label} Cloud)`;
        }
        const isAct = (mName === currentVal && !hasSelected && !isOffline);
        if (isAct) {
          opt.selected = true;
          activeModel = mName;
          hasSelected = true;
          activeDisplayLabel = `${mName} (${provTitle})`;
        }
        grpProv.appendChild(opt);

        const optTitle = isOffline ? "Offline Mode: Cloud model disabled" : mName;
        subItemsHtml += `
          <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${escapeHtml(mName)}" title="${escapeHtml(optTitle)}">
            <div class="cmd-opt-main">
              <span class="cmd-opt-name">${escapeHtml(mName)}</span>
              <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
            </div>
            ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
          </div>
        `;
      });
      headerModelSelect.appendChild(grpProv);

      const provHasActiveModel = modelsList.includes(currentVal);
      const statusDotText = isOffline
        ? "● Offline (Disabled)"
        : isZeroKey && !(prov.key_count > 0)
          ? "● Zero-Key Free"
          : "● Connected";
      cloudHtml += `
        <div class="cmd-provider-item ${provHasActiveModel ? 'has-active-child' : ''}" data-provider-id="${escapeHtml(prov.id)}" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
          <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="${escapeHtml(submenuId)}" tabindex="-1">
            <div class="cmd-provider-left">
              <span class="cmd-provider-bullet" aria-hidden="true"></span>
              <span class="cmd-provider-title">${escapeHtml(provTitle)}</span>
              <span class="cmd-count-badge">${modelsList.length}</span>
            </div>
            <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
          </div>
          <!-- Flyout Submenu on Hover, Click, or ArrowRight -->
          <div class="cmd-submenu" id="${escapeHtml(submenuId)}" role="menu" aria-label="${escapeHtml(provTitle)} Models">
            <div class="cmd-submenu-header" aria-hidden="true">
              <span>${escapeHtml(provTitle)} Models</span>
              <span class="cmd-active-key-dot" title="${isOffline ? 'Offline - Disconnected' : statusDotText}">${statusDotText}</span>
            </div>
            <div class="cmd-submenu-list">
              ${subItemsHtml}
            </div>
          </div>
        </div>
      `;
    }
  });

  // 3. Configured Custom Cloud Endpoints
  const cloudList = window.__configuredCloudModels || [];
  if (cloudList.length > 0) {
    const grpCloud = document.createElement("optgroup");
    grpCloud.label = `Custom Cloud Endpoints${isOffline ? ' (Offline)' : ''}`;
    let customSubHtml = "";
    cloudList.forEach((cm) => {
      const opt = document.createElement("option");
      opt.value = cm.model_name;
      const badge = cm.model_type === "image" ? { label: "Image", cssClass: "pro" } : getModelCategoryBadge(cm.model_name);
      if (isOffline) {
        opt.disabled = true;
        opt.textContent = `${cm.model_name} (${badge.label} - Offline)`;
      } else {
        opt.textContent = `${cm.model_name} (${badge.label})`;
      }
      const isAct = (cm.model_name === currentVal && !hasSelected && !isOffline);
      if (isAct) {
        opt.selected = true;
        activeModel = cm.model_name;
        hasSelected = true;
        activeDisplayLabel = `${cm.model_name} (Custom)`;
      }
      grpCloud.appendChild(opt);

      const customOptTitle = isOffline ? "Offline Mode: Custom endpoint disabled" : cm.model_name;
      customSubHtml += `
        <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${escapeHtml(cm.model_name)}" title="${escapeHtml(customOptTitle)}">
          <div class="cmd-opt-main">
            <span class="cmd-opt-name">${escapeHtml(cm.model_name)}</span>
            <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
          </div>
          ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
        </div>
      `;
    });
    headerModelSelect.appendChild(grpCloud);

    cloudHtml += `
      <div class="cmd-provider-item" data-provider-id="custom" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
        <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="cmd-submenu-custom" tabindex="-1">
          <div class="cmd-provider-left">
            <span class="cmd-provider-bullet custom" aria-hidden="true"></span>
            <span class="cmd-provider-title">Custom Endpoints</span>
            <span class="cmd-count-badge">${cloudList.length}</span>
          </div>
          <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
        </div>
        <div class="cmd-submenu" id="cmd-submenu-custom" role="menu" aria-label="Custom Cloud Endpoints">
          <div class="cmd-submenu-header" aria-hidden="true">
            <span>Custom Cloud Endpoints</span>
            <span class="cmd-active-key-dot" title="${isOffline ? 'Offline - Disconnected' : 'Connected'}">${isOffline ? '● Offline (Disabled)' : '● Connected'}</span>
          </div>
          <div class="cmd-submenu-list">
            ${customSubHtml}
          </div>
        </div>
      </div>
    `;
  }

  // 4. Local Installed Models (Ollama) — enriched with live VRAM fit & context size
  let localHtml = "";
  if (models && models.length > 0) {
    const grpLocal = document.createElement("optgroup");
    grpLocal.label = "Local Installed Models (Ollama)";
    localHtml += `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div>`;

    models.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.name;
      const badge = getModelCategoryBadge(m.name);
      const fitInfo = _latestFitMatrixByModel[m.name] || null;
      const fitFmt = fitInfo ? formatFitModeInfo(fitInfo.fit_mode) : null;
      opt.textContent = fitFmt ? `${m.name} (${fitFmt.label})` : `${m.name} (${badge.label} Tier)`;
      const isAct = ((m.name === currentVal || m.is_active) && !hasSelected);
      if (isAct) {
        opt.selected = true;
        activeModel = m.name;
        hasSelected = true;
        activeDisplayLabel = m.name;
      }
      grpLocal.appendChild(opt);

      const subMeta = fitInfo
        ? `${formatCtxTokens(fitInfo.recommended_ctx_size)} ctx · KV ${Number(fitInfo.kv_cache_gb || 0).toFixed(1)} GB`
        : `${badge.label} Tier`;
      const rightBadgeHtml = fitFmt
        ? `<span class="cmd-fit-badge ${fitFmt.cssClass}" title="${escapeHtml(fitInfo.advisory || fitFmt.label)}">${escapeHtml(fitFmt.label)}</span>`
        : `<span class="cmd-fit-badge">${escapeHtml(badge.label)}</span>`;

      localHtml += `
        <div class="cmd-option is-local-model ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" tabindex="-1" data-value="${escapeHtml(m.name)}">
          <div class="cmd-local-left">
            <span class="cmd-local-check-slot">
              ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
            </span>
            <div class="cmd-local-meta">
              <span class="cmd-opt-name">${escapeHtml(m.name)}</span>
              <span class="cmd-opt-sub">${escapeHtml(subMeta)}</span>
            </div>
          </div>
          ${rightBadgeHtml}
        </div>
      `;
    });
    localHtml += `</div>`;
    headerModelSelect.appendChild(grpLocal);
  } else {
    localHtml = `<div class="cmd-group"><div class="cmd-group-title">Local Installed Models (Ollama)</div><div class="cmd-empty-local-hint" id="cmd-no-local-models-hint">No local models installed — using Auto routing fallback.</div></div>`;
  }

  // Assemble left column of unified popover (Local Models first, then Routing Strategies & Cloud Providers)
  if (modelsColEl) {
    let fullMenuHtml = "";
    if (localHtml) {
      fullMenuHtml += `${localHtml}<div class="cmd-divider" role="separator"></div>`;
    }
    fullMenuHtml += stratHtml;
    if (cloudHtml) {
      fullMenuHtml += `<div class="cmd-divider" role="separator"></div><div class="cmd-group" role="group" aria-label="Cloud AI Providers"><div class="cmd-group-title" aria-hidden="true">Cloud AI Providers (Hover / Click)</div>${cloudHtml}</div>`;
    }
    modelsColEl.innerHTML = fullMenuHtml;

    // Provider flyout interaction: click-to-pin & hover grace period
    modelsColEl.querySelectorAll(".cmd-provider-item").forEach((provItem) => {
      let leaveTimer = null;
      provItem.addEventListener("mouseenter", () => {
        if (leaveTimer) {
          clearTimeout(leaveTimer);
          leaveTimer = null;
        }
        provItem.classList.add("is-hovered");
        setProviderSubmenuExpanded(provItem, true);
        positionProviderSubmenu(provItem);
      });
      provItem.addEventListener("mouseleave", () => {
        leaveTimer = setTimeout(() => {
          provItem.classList.remove("is-hovered");
          if (!provItem.classList.contains("is-open")) {
            setProviderSubmenuExpanded(provItem, false);
          }
        }, 220); // 220ms grace buffer so diagonal mouse movement never loses flyout
      });
    });

    if (!modelsColEl.dataset.scrollBound) {
      modelsColEl.dataset.scrollBound = "1";
      modelsColEl.addEventListener("scroll", () => {
        const activeSub = modelsColEl.querySelector(".cmd-provider-item.is-hovered, .cmd-provider-item.is-open");
        if (activeSub) positionProviderSubmenu(activeSub);
      }, { passive: true });
      window.addEventListener("resize", () => {
        if (menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden")) {
          positionUnifiedPopover();
          const activeSub = modelsColEl.querySelector(".cmd-provider-item.is-hovered, .cmd-provider-item.is-open");
          if (activeSub) positionProviderSubmenu(activeSub);
        }
      });
    }

    // Click on provider row toggles/pins submenu open
    modelsColEl.querySelectorAll(".cmd-provider-row").forEach((pRow) => {
      pRow.addEventListener("click", (e) => {
        e.stopPropagation();
        const item = pRow.closest(".cmd-provider-item");
        if (!item) return;
        const isOpen = item.classList.contains("is-open");
        modelsColEl.querySelectorAll(".cmd-provider-item.is-open").forEach((other) => {
          if (other !== item) {
            other.classList.remove("is-open");
            setProviderSubmenuExpanded(other, false);
          }
        });
        if (isOpen) {
          item.classList.remove("is-open");
          setProviderSubmenuExpanded(item, false);
        } else {
          item.classList.add("is-open");
          setProviderSubmenuExpanded(item, true);
          positionProviderSubmenu(item);
        }
      });
    });

    // Attach click events on all .cmd-option items
    modelsColEl.querySelectorAll(".cmd-option").forEach((optEl) => {
      optEl.addEventListener("click", (e) => {
        e.stopPropagation();
        activateCustomModelOption(optEl);
      });
    });

    if (customModelMenuController) {
      customModelMenuController.syncRovingTabindex();
    }

    if (menuWasOpen && (focusedOptionValue || focusedProviderId)) {
      let restoreEl = null;
      if (focusedOptionValue) {
        modelsColEl.querySelectorAll(".cmd-option").forEach((el) => {
          if (!restoreEl && el.getAttribute("data-value") === focusedOptionValue) {
            restoreEl = el;
          }
        });
      } else if (focusedProviderId) {
        modelsColEl.querySelectorAll(".cmd-provider-item").forEach((item) => {
          if (!restoreEl && item.getAttribute("data-provider-id") === focusedProviderId) {
            restoreEl = item.querySelector(".cmd-provider-row");
          }
        });
      }
      if (restoreEl && typeof restoreEl.focus === "function") {
        restoreEl.focus();
      }
    }
  }

  // If nothing selected, choose first available model option
  if (!hasSelected && headerModelSelect.options.length > 0) {
    headerModelSelect.options[0].selected = true;
    activeModel = headerModelSelect.options[0].value;
    activeDisplayLabel = headerModelSelect.options[0].textContent;
  }

  updateTriggerLabel(activeDisplayLabel || currentVal || "Auto (Balanced Routing)");
  updateChatPlaceholderForActiveModel();
  updateVirtualModelsBarActive(activeModel);
}

async function switchModel(modelName) {
  if (!isInternetOnline() && isCloudModelName(modelName)) {
    openOnlineConsentModal("internet", {
      onConfirm: () => switchModel(modelName),
    });
    return;
  }
  const shouldPreload = isLocalModelName(modelName);
  try {
    if (shouldPreload) {
      _pendingPreloadModel = modelName;
      updateModelTriggerStatusBadge();
    } else {
      _pendingPreloadModel = null;
    }
    const res = await fetch(`${API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: modelName, preload: shouldPreload }),
    });
    const data = await res.json();
    if (data.success) {
      activeModel = modelName;
      headerModelSelect.value = modelName;
      updateTriggerLabel(modelName);
      updateChatPlaceholderForActiveModel();
      updateVirtualModelsBarActive(modelName);
      document.querySelectorAll(".phub-model-pill").forEach((pill) => {
        const isMatch = pill.getAttribute("data-model") === modelName;
        pill.classList.toggle("active", isMatch);
        pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
      });
      if (data.preloading) {
        _pendingPreloadModel = data.loading_model || modelName;
        updateModelTriggerStatusBadge();
        triggerActiveMemoryPolling(true);
        showToast(`Loading ${modelName} into GPU memory...`, "info", "Preloading Model");
      } else {
        _pendingPreloadModel = null;
        updateModelTriggerStatusBadge();
        showToast(`Model switched to ${modelName}`, "success");
      }
      loadInstalledModels();
    } else {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
    }
  } catch (err) {
    _pendingPreloadModel = null;
    updateModelTriggerStatusBadge();
    showToast(`Failed to switch model: ${err.message}`, "error");
  }
}

async function checkInstallPathStorage(pathVal) {
  const infoEl = document.getElementById("install-modal-storage-info");
  const confirmBtn = document.getElementById("btn-confirm-install-model");
  if (!infoEl) return;
  infoEl.textContent = "Checking disk space, GPU/VRAM & RAM readiness...";
  infoEl.className = "storage-hint-ok";
  try {
    const modelTag = (currentInstallTargetModel && (currentInstallTargetModel.tag || currentInstallTargetModel.name)) || "";
    if (modelTag) {
      const pq = `?model=${encodeURIComponent(modelTag)}${pathVal ? `&path=${encodeURIComponent(pathVal)}` : ""}`;
      const pRes = await fetch(`${API_BASE}/api/models/preflight_fit${pq}`);
      const fit = await pRes.json();
      if (fit && fit.success) {
        const diskLabel = `${fit.disk_free_gb} GB free (need ~${fit.required_disk_gb} GB)`;
        if (!fit.disk_ok) {
          infoEl.textContent = `Insufficient Disk: ${diskLabel} · ${fit.advisory || ""}`;
          infoEl.className = "storage-hint-warn";
          if (confirmBtn && !isModelDownloading) confirmBtn.disabled = true;
          return;
        }
        if (confirmBtn && !isModelDownloading) confirmBtn.disabled = false;
        infoEl.textContent = `Ready [${fit.fit_mode || "OK"}] · ${diskLabel} · ${fit.gpu_label || fit.gpu_backend || "CPU"}`;
        infoEl.className = fit.run_ready ? "storage-hint-ok" : "storage-hint-warn";
        return;
      }
    }
    const q = pathVal ? `?path=${encodeURIComponent(pathVal)}` : "";
    const res = await fetch(`${API_BASE}/api/models/storage${q}`);
    const data = await res.json();
    if (data.success && data.storage) {
      const free = data.storage.free_gb;
      const drive = data.storage.drive || "C:";
      if (free < 2.0) {
        infoEl.textContent = `Low Disk Space: Only ${free} GB Free on ${drive}`;
        infoEl.className = "storage-hint-warn";
      } else {
        infoEl.textContent = `Storage Available: ${free} GB Free on ${drive}`;
        infoEl.className = "storage-hint-ok";
      }
    } else {
      infoEl.textContent = "Custom folder destination verified.";
    }
  } catch (e) {
    infoEl.textContent = "Storage destination verified.";
  }
}

async function openModelInstallModal(modelInfo, autoStart = false) {
  currentInstallTargetModel = modelInfo;

  const modal = document.getElementById("model-install-modal");
  const titleEl = document.getElementById("install-modal-title");
  const tagEl = document.getElementById("install-modal-model-tag");
  const sizeEl = document.getElementById("install-modal-model-size");
  const descEl = document.getElementById("install-modal-model-desc");
  const pathInput = document.getElementById("install-modal-path-input");
  const progressSec = document.getElementById("install-modal-progress-section");
  const confirmBtn = document.getElementById("btn-confirm-install-model");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (!modal) return;

  // Unhide modal immediately for instant click response and ensure display is flex
  modal.classList.remove("hidden");
  modal.style.display = "flex";

  const mTag = modelInfo.tag || modelInfo.name;
  if (titleEl) titleEl.textContent = `Install AI Model: ${modelInfo.name || modelInfo.tag}`;
  if (tagEl) tagEl.textContent = mTag;
  if (sizeEl) sizeEl.textContent = modelInfo.size ? `~${modelInfo.size}` : "Variable";
  if (descEl) descEl.textContent = modelInfo.desc || "High-performance open weights calibrated for coding, fast chat and deep reasoning.";

  // Populate install destination path cleanly from current storage or live API
  const defaultPath = currentInstallTargetPath || (pathInput && pathInput.value ? pathInput.value : "") || "";
  if (modelInfo.targetPath && pathInput) {
    pathInput.value = modelInfo.targetPath;
    checkInstallPathStorage(modelInfo.targetPath);
  } else if (pathInput) {
    if (!pathInput.value) pathInput.value = defaultPath;
    checkInstallPathStorage(pathInput.value);
  }

  // Non-blocking background fetch for live storage directory info
  fetch(`${API_BASE}/api/models/storage`)
    .then((res) => res.json())
    .then((data) => {
      if (data && data.success && data.path && pathInput && !modelInfo.targetPath && !currentInstallTargetPath) {
        pathInput.value = data.path;
        checkInstallPathStorage(data.path);
      }
    })
    .catch(() => {});

  // Check if this model is actively downloading or paused
  const normActive = (activeDownloadingModelTag || "").trim().toLowerCase();
  const normTag = (mTag || "").trim().toLowerCase();
  const normName = (modelInfo.name || "").trim().toLowerCase();
  const isThisActive = (isModelDownloading || isDownloadPaused) && normActive && (
    isSameModelTag(normActive, normTag) ||
    isSameModelTag(normActive, normName)
  );

  if (isModelDownloading && !isThisActive) {
    showToast(`Download already in progress: '${activeDownloadingModelTag}' (${Math.round(activeDownloadPct)}%).`, "warning", "Download in Progress");
    const activeObj = latestRecommendedModels.find(r => isSameModelTag(r.tag, activeDownloadingModelTag) || isSameModelTag(r.name, activeDownloadingModelTag)) || {
      tag: activeDownloadingModelTag,
      name: activeDownloadingModelTag,
      size: "Variable",
      desc: "Currently downloading model weights...",
    };
    return openModelInstallModal(activeObj, false);
  }

  if (isThisActive && progressSec) {
    progressSec.classList.remove("hidden");
    syncDownloadUI(activeDownloadPct, activeDownloadStatus, activeDownloadBytes, isDownloadPaused);
    if (confirmLabel) confirmLabel.textContent = isDownloadPaused ? "Resume Download" : "Run in Background & Close";
    if (cancelBtn) cancelBtn.style.display = "";
  } else {
    // Modal always opens in review/configure mode: user can freely check/browse path before confirming
    if (progressSec) progressSec.classList.add("hidden");
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.classList.remove("btn-secondary");
      confirmBtn.classList.add("btn-primary");
    }
    if (confirmLabel) confirmLabel.textContent = "Confirm & Download Model";
    if (cancelBtn) cancelBtn.style.display = "";
  }
}

function handleDownloadSuccess(modelName) {
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadAbortController = null;
  activeDownloadPct = 100;

  syncDownloadUI(100, `Successfully installed ${modelName}!`, activeDownloadBytes, false);

  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");
  if (confirmLabel) confirmLabel.textContent = "Done / Close";
  if (cancelBtn) cancelBtn.style.display = "none";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  hideDownloadWidgets();
  showToast(`Successfully downloaded and installed ${modelName}!`, "success", "Download Complete");
  loadInstalledModels();
  loadRecommendedModels();
  loadModelStoragePath();
}

function formatDownloadError(rawError) {
  if (!rawError) return "An unexpected error occurred during download.";
  if (typeof rawError !== "string") {
    try {
      rawError = JSON.stringify(rawError);
    } catch (_) {
      rawError = String(rawError);
    }
  }

  const lower = rawError.toLowerCase();

  // Check for Cloudflare 522 or connection timeout (do not match unrelated Cloudflare provider messages)
  if (rawError.includes("522") || lower.includes("cloudflare 522") || lower.includes("registry.ollama.ai") || lower.includes("connection timed out") || lower.includes("timed out")) {
    return "Ollama Registry Connection Timeout (Cloudflare 522). The official model registry (registry.ollama.ai) is temporarily overloaded or unreachable. Please wait 1-2 minutes and click Retry.";
  }
  // Check for 502 / 503 / 504 server errors
  if (rawError.includes("502") || rawError.includes("503") || lower.includes("bad gateway") || lower.includes("service unavailable")) {
    return "Ollama Registry Gateway Error (502/503). Registry service is temporarily unavailable. Please retry shortly.";
  }
  if (rawError.includes("504") || lower.includes("gateway timeout") || lower.includes("request timed out")) {
    return "Network Gateway Timeout (504). Connection timed out while downloading model layers. Please check your internet connection.";
  }
  // Check for disk full
  if (lower.includes("no space left on device") || rawError.includes("DISK_FULL") || lower.includes("disk full") || lower.includes("not enough disk space")) {
    return "Insufficient disk storage. Please free up space on your drive or configure an external model storage path.";
  }
  // Check for model not found
  if (lower.includes("file does not exist") || lower.includes("manifest: file does not exist") || lower.includes("not found") || rawError.includes("404")) {
    return "Model manifest not found on Ollama registry. Please check if the model name or tag is correct.";
  }
  // If JSON is embedded in the error string, parse detail or title
  const jsonMatch = rawError.match(/\{[\s\S]*\}/);
  if (jsonMatch) {
    try {
      const parsed = JSON.parse(jsonMatch[0]);
      if (parsed.detail) return parsed.detail;
      if (parsed.title) return parsed.title;
      if (parsed.message) return parsed.message;
    } catch (_) {}
  }
  // Clean up prefix
  return rawError.replace(/^pull model manifest:\s*/i, "").replace(/^error:\s*/i, "").trim();
}

function handleDownloadFailure(errorMsg) {
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadAbortController = null;

  const friendlyError = formatDownloadError(errorMsg);

  syncDownloadUI(0, `Download failed: ${friendlyError}`, "0 MB / 0 MB", false);
  hideDownloadWidgets();

  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");
  if (confirmLabel) confirmLabel.textContent = "Close";
  if (cancelBtn) cancelBtn.style.display = "";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  showToast(`Model download failed: ${friendlyError}`, "error");
  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }
}

function startModelDownload(modelInfo, targetPath = "") {
  currentInstallTargetModel = modelInfo;
  currentInstallTargetPath = targetPath;
  const modelName = modelInfo.tag || modelInfo.name;
  isModelDownloading = true;
  isDownloadPaused = false;
  activeDownloadingModelTag = modelName;
  activeDownloadAbortController = new AbortController();
  activeDownloadPct = 0;
  activeDownloadBytes = "0 MB / 0 MB";

  const progressSec = document.getElementById("install-modal-progress-section");
  const targetEl = document.getElementById("install-modal-save-target");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (progressSec) progressSec.classList.remove("hidden");
  if (targetEl) targetEl.textContent = targetPath ? `Target: ${targetPath.split(/[\/\\]/).filter(Boolean).pop() || targetPath}` : "Target: Default models folder";
  if (confirmLabel) confirmLabel.textContent = "Run in Background & Close";
  if (cancelBtn) cancelBtn.style.display = "";

  syncDownloadUI(activeDownloadPct || 0, `Connecting & initializing download for ${modelName}...`, activeDownloadBytes || "0 MB / 0 MB", false);

  if (btnPullModel) {
    btnPullModel.disabled = true;
    btnPullModel.innerHTML = `<span class="spinner-inline"></span> <span>Downloading ${escapeHtml(modelName)}...</span>`;
  }

  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }

  const payload = { model: modelName };
  if (targetPath) payload.path = targetPath;
  if (modelInfo.hf_url) payload.hf_url = modelInfo.hf_url;
  if (modelInfo.repo_id) payload.repo_id = modelInfo.repo_id;
  if (modelInfo.filename) payload.filename = modelInfo.filename;
  if (modelInfo.size_bytes) payload.size_bytes = modelInfo.size_bytes;

  fetch(`${API_BASE}/api/models/pull`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: activeDownloadAbortController.signal,
  }).then(async (response) => {
    if (!response.ok) {
      let errDetail = `Server responded with status ${response.status}`;
      try {
        const errJson = await response.json();
        if (errJson.error) errDetail = errJson.error;
      } catch (_) {}
      throw new Error(errDetail);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let sseBuffer = "";
    let hasCompletedSuccess = false;

    function read() {
      reader.read().then(({ done, value }) => {
        if (done) {
          const tail = (sseBuffer || "").trim();
          if (tail.startsWith("data: ")) {
            try {
              const dt = JSON.parse(tail.substring(6));
              if (dt.status === "success") hasCompletedSuccess = true;
              if (dt.error) {
                handleDownloadFailure(dt.error);
                return;
              }
            } catch (_) {}
          }
          if (hasCompletedSuccess) {
            handleDownloadSuccess(modelName);
          } else {
            handleDownloadFailure("Download was interrupted before completion. Model weights were not fully saved.");
          }
          return;
        }

        sseBuffer += decoder.decode(value, { stream: true });
        const lines = sseBuffer.split("\n");
        sseBuffer = lines.pop() || "";

        for (const line of lines) {
          const trimmed = line.trim();
          if (trimmed.startsWith("data: ")) {
            try {
              const d = JSON.parse(trimmed.substring(6));
              if (d.error) {
                handleDownloadFailure(d.error);
                try { reader.cancel(); } catch (_) {}
                return;
              }
              if (d.status === "error") {
                handleDownloadFailure(d.error || "Model download error encountered.");
                try { reader.cancel(); } catch (_) {}
                return;
              }
              if (d.status === "success" || (typeof d.status === "string" && d.status.toLowerCase().includes("installed successfully"))) {
                hasCompletedSuccess = true;
              }

              let statusMsg = d.status || "";
              let bytesStr = activeDownloadBytes;
              let pct = activeDownloadPct || 0;

              const isRuntimePhase = d.phase === "runtime" || /runtime|cudart|extracting|\.zip|llama\.cpp|stable-diffusion\.cpp/i.test(statusMsg);
              if (typeof d.total === "number" && d.total > 0 && typeof d.completed === "number") {
                if (isRuntimePhase) {
                  pct = Math.max(pct, Math.max(1, Math.min(12, Math.round((d.completed / d.total) * 12))));
                  const completedMB = (d.completed / (1024 * 1024)).toFixed(1);
                  const totalMB = (d.total / (1024 * 1024)).toFixed(1);
                  bytesStr = `Runtime ${completedMB} MB / ${totalMB} MB`;
                } else if (d.total >= 5 * 1024 * 1024) {
                  const baseOffset = pct <= 12 && statusMsg.includes("[1/") ? 12 : 0;
                  const rawPct = Math.round((d.completed / d.total) * 100);
                  pct = Math.min(99, Math.max(baseOffset > 0 ? 12 : 2, rawPct));
                  if (d.completed === 0) pct = Math.max(pct, 1);
                  const completedMB = (d.completed / (1024 * 1024)).toFixed(1);
                  const totalMB = (d.total / (1024 * 1024)).toFixed(1);
                  bytesStr = `${completedMB} MB / ${totalMB} MB`;
                } else {
                  pct = Math.max(pct, 1);
                  const completedKB = (d.completed / 1024).toFixed(0);
                  const totalKB = (d.total / 1024).toFixed(0);
                  bytesStr = statusMsg.includes("Connecting") ? statusMsg : `${completedKB} KB / ${totalKB} KB (Preparing)`;
                }
              } else if (statusMsg) {
                pct = Math.max(pct, 1);
              }

              if (hasCompletedSuccess) {
                pct = 100;
                statusMsg = `Successfully installed ${modelName}!`;
              }

              syncDownloadUI(pct, statusMsg, bytesStr, false);

              if (hasCompletedSuccess) {
                handleDownloadSuccess(modelName);
                try { reader.cancel(); } catch (_) {}
                return;
              }
            } catch (e) {}
          }
        }
        read();
      }).catch(err => {
        if (err.name === "AbortError" || isDownloadPaused) {
          return;
        }
        handleDownloadFailure(err.message);
      });
    }
    read();
  }).catch(err => {
    if (err.name === "AbortError" || isDownloadPaused) {
      return;
    }
    handleDownloadFailure(err.message);
  });
}

function pullModel(modelName, targetPath = "") {
  openModelInstallModal({
    tag: modelName,
    name: modelName,
    size: "Variable",
    desc: "Local open-weight intelligence model.",
    targetPath: targetPath,
  });
}

// 7. Cloud Keys & Config
function setupCloudKeys() {
  // Wire GitHub PAT save/clear + initial status load
  const ghInput = document.getElementById("github-token-input");
  const ghSaveBtn = document.getElementById("btn-save-github-token");
  const ghClearBtn = document.getElementById("btn-clear-github-token");
  const ghBadge = document.getElementById("github-token-status");
  const refreshGhStatus = async () => {
    try {
      const r = await fetch(`${API_BASE}/api/github/config`);
      const d = await r.json();
      if (ghBadge && d && d.success) {
        ghBadge.textContent = d.configured ? `Configured (${d.source}: ${d.masked})` : "Using Git Credential Manager / None";
      }
    } catch (_) {}
  };
  refreshGhStatus();
  if (ghSaveBtn && ghInput) {
    ghSaveBtn.addEventListener("click", async () => {
      const tok = ghInput.value.trim();
      if (!tok) { showToast("Enter a GitHub token first.", "warn"); return; }
      const r = await fetch(`${API_BASE}/api/github/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: tok }),
      });
      const d = await r.json();
      if (d.success) {
        ghInput.value = "";
        showToast(d.message || "GitHub token saved.", "success");
        refreshGhStatus();
      } else {
        showToast(d.error || "Invalid token", "error");
      }
    });
  }
  if (ghClearBtn) {
    ghClearBtn.addEventListener("click", async () => {
      await fetch(`${API_BASE}/api/github/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: "" }),
      });
      showToast("GitHub token cleared.", "info");
      refreshGhStatus();
    });
  }
  const btnTestCloudModel = document.getElementById("btn-test-cloud-model");
  const cloudConnDot = document.getElementById("cloud-conn-dot");
  const cloudConnStatus = document.getElementById("cloud-conn-status");
  const btnTestCloudLabel = document.getElementById("btn-test-cloud-label");
  let selectedPresetProv = "custom";
  let selectedPresetZero = false;

  const setCloudConnIndicator = (state, text = "") => {
    if (cloudConnDot) {
      cloudConnDot.className = state ? `conn-dot ${state}` : "conn-dot";
    }
    if (cloudConnStatus) {
      cloudConnStatus.className = state ? `conn-status-text ${state}` : "conn-status-text";
      cloudConnStatus.textContent = text;
    }
  };

  const resetCloudConnIndicator = () => {
    setCloudConnIndicator("", "");
    if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Test Connection";
  };

  [cfgModelName, cfgProviderUrl, cfgApiKey].forEach((inp) => {
    inp?.addEventListener("input", resetCloudConnIndicator);
  });
  document.querySelectorAll('input[name="model-type"]').forEach((r) => {
    r.addEventListener("change", resetCloudConnIndicator);
  });

  document.querySelectorAll(".preset-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      cfgModelName.value = btn.getAttribute("data-name") || "";
      cfgProviderUrl.value = btn.getAttribute("data-url") || "";
      selectedPresetProv = btn.getAttribute("data-prov") || "custom";
      selectedPresetZero = btn.getAttribute("data-zero") === "true";
      cfgApiKey.dataset.zeroKey = selectedPresetZero ? "true" : "false";
      const mtype = btn.getAttribute("data-type") || "chat";
      const radio = document.querySelector(`input[name="model-type"][value="${mtype}"]`);
      if (radio) radio.checked = true;
      resetCloudConnIndicator();
      if (selectedPresetZero) {
        cfgApiKey.value = "zero-key-open";
      } else {
        cfgApiKey.value = "";
        cfgApiKey.focus();
      }
    });
  });

  btnTestCloudModel?.addEventListener("click", async () => {
    const modelName = cfgModelName.value.trim();
    const providerUrl = cfgProviderUrl.value.trim();
    let apiKey = cfgApiKey.value.trim();
    const modelType = document.querySelector('input[name="model-type"]:checked')?.value || "chat";
    const isLoopbackGw = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\]):(3001|11434)(\/|$)/i.test(providerUrl);
    if (!apiKey && (selectedPresetZero || isLoopbackGw)) {
      apiKey = "zero-key-open";
    }

    if (!providerUrl) {
      setCloudConnIndicator("fail", "Missing URL");
      showToast("Please enter a Provider / Base URL first.", "warning");
      return;
    }

    if (!isInternetOnline() && !isLoopbackGw) {
      openOnlineConsentModal("internet");
      return;
    }

    btnTestCloudModel.disabled = true;
    if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Pinging...";
    setCloudConnIndicator("testing", "Pinging endpoint...");

    try {
      const res = await fetch(`${API_BASE}/api/cloud/test_connection`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: selectedPresetProv || "custom",
          model_name: modelName,
          provider_url: providerUrl,
          api_key: apiKey,
          model_type: modelType,
        }),
      });
      const data = await res.json();
      if (data.success) {
        const ms = Math.round((data.latency_sec || 0) * 1000);
        setCloudConnIndicator("ok", `Connected · ${ms}ms`);
        if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Test Connection";
        showToast(data.message || `Connection verified in ${ms}ms`, "success", "Connection OK");
      } else {
        const errMsg = data.message || data.error || "Connection failed";
        const shortErr = errMsg.length > 48 ? `${errMsg.slice(0, 45)}...` : errMsg;
        setCloudConnIndicator("fail", `Failed · ${shortErr}`);
        if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Retry Test";
        showToast(errMsg, "error", "Connection Failed");
      }
    } catch (err) {
      setCloudConnIndicator("fail", `Error · ${err.message}`);
      if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Retry Test";
      showToast(`Connection test error: ${err.message}`, "error");
    } finally {
      btnTestCloudModel.disabled = false;
    }
  });

  btnToggleKeyVis?.addEventListener("click", () => {
    if (!cfgApiKey) return;
    const willShow = cfgApiKey.type === "password";
    cfgApiKey.type = willShow ? "text" : "password";
    btnToggleKeyVis.setAttribute("aria-pressed", String(willShow));
    btnToggleKeyVis.setAttribute("aria-label", willShow ? "Hide API key" : "Show API key");
  });

  cloudForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const modelName = cfgModelName.value.trim();
    const providerUrl = cfgProviderUrl.value.trim();
    let apiKey = cfgApiKey.value.trim();
    const modelType = document.querySelector('input[name="model-type"]:checked')?.value || "chat";
    const isLoopbackGw = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\]):(3001|11434)(\/|$)/i.test(providerUrl);
    if (!apiKey && (selectedPresetZero || isLoopbackGw)) {
      apiKey = "zero-key-open";
    }

    if (!modelName || !providerUrl || !apiKey) {
      showToast("Please fill in model name, provider URL, and API key", "warning");
      return;
    }

    try {
      const res = await fetch(`${API_BASE}/api/cloud/save_model`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model_name: modelName,
          provider_url: providerUrl,
          api_key: apiKey,
          model_type: modelType,
          provider: selectedPresetProv || "custom",
        }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Cloud model "${modelName}" configured & activated!`, "success", "Model Connected");
        cfgApiKey.value = "";
        loadCloudModels();
      } else {
        showToast(data.error || "Failed to save cloud model", "error");
      }
    } catch (err) {
      showToast(`Save error: ${err.message}`, "error");
    }
  });

  initApiKeyModals();
}

const PROVIDER_KEY_LINKS = {
  groq: { name: "Groq Cloud Console", url: "https://console.groq.com/keys" },
  cerebras: { name: "Cerebras Cloud Dashboard", url: "https://cloud.cerebras.ai/" },
  gemini: { name: "Google AI Studio", url: "https://aistudio.google.com/app/apikey" },
  nvidia: { name: "NVIDIA NIM Build Portal", url: "https://build.nvidia.com/settings/api-keys" },
  huggingface: { name: "HuggingFace Tokens", url: "https://huggingface.co/settings/tokens" },
  deepseek: { name: "DeepSeek Open Platform", url: "https://platform.deepseek.com/api_keys" },
  openrouter: { name: "OpenRouter Key Management", url: "https://openrouter.ai/keys" },
  mistral: { name: "Mistral La Plateforme", url: "https://console.mistral.ai/api-keys/" },
  cohere: { name: "Cohere Dashboard", url: "https://dashboard.cohere.com/api-keys" },
  zhipu: { name: "Z.ai / Zhipu API Console", url: "https://z.ai/manage-apikey/apikey-list" },
  siliconflow: { name: "SiliconFlow Console", url: "https://siliconflow.com" },
  ollama_cloud: { name: "Ollama Cloud Keys", url: "https://ollama.com/settings/keys" },
  cloudflare: { name: "Cloudflare Workers AI", url: "https://dash.cloudflare.com" },
  kilo: { name: "Kilo AI Gateway (Optional Key)", url: "https://app.kilo.ai" },
  ovh: { name: "OVH AI Endpoints", url: "https://endpoints.ai.cloud.ovh.net" },
  llm7: { name: "LLM7.io Free Token", url: "https://llm7.io" },
  aihorde: { name: "AI Horde Priority Key", url: "https://aihorde.net/register" },
  pollinations: { name: "Pollinations.ai", url: "https://enter.pollinations.ai/" },
  together: { name: "Together AI Settings", url: "https://api.together.xyz/settings/api-keys" },
};

let pendingRemoveProviderId = null;
let pendingRemoveProviderName = null;

function openApiKeyModal(pId, pData) {
  const modal = document.getElementById("api-key-modal");
  const provIdInp = document.getElementById("key-modal-provider-id");
  const titleEl = document.getElementById("api-key-modal-title");
  const subtitleEl = document.getElementById("api-key-modal-subtitle");
  const keyInp = document.getElementById("key-modal-input");
  const helpEl = document.getElementById("key-modal-help");

  if (!modal || !provIdInp || !keyInp) return;

  const provName = pData?.name || pId.toUpperCase();
  provIdInp.value = pId;
  if (titleEl) titleEl.textContent = `Add API Key - ${provName}`;
  if (subtitleEl) subtitleEl.textContent = `Add an API key to the ${provName} provider pool.`;

  keyInp.value = "";
  keyInp.type = "password";
  const btnModalToggleVis = document.getElementById("btn-toggle-modal-key-visibility");
  if (btnModalToggleVis) {
    btnModalToggleVis.setAttribute("aria-pressed", "false");
    btnModalToggleVis.setAttribute("aria-label", "Show API key");
  }
  const iconEye = document.getElementById("icon-eye-key");
  if (iconEye) {
    iconEye.innerHTML = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
  }

  if (helpEl) {
    const linkInfo = PROVIDER_KEY_LINKS[pId.toLowerCase()] || (pData?.signup_url ? { name: pData?.name || pId, url: pData.signup_url } : null);
    if (linkInfo && linkInfo.url) {
      helpEl.innerHTML = `Need a key? Get one for free at <a href="${escapeHtml(linkInfo.url)}" target="_blank" rel="noopener noreferrer" style="color: var(--accent-blue); text-decoration: underline;">${escapeHtml(linkInfo.name)}</a>.`;
    } else {
      helpEl.textContent = "Your API key is encrypted and stored in your local HUGUR configuration.";
    }
  }

  modal.classList.remove("hidden");
  modal.style.display = "flex";
  setTimeout(() => keyInp.focus(), 60);
}

function closeApiKeyModal() {
  const modal = document.getElementById("api-key-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
}

function openRemoveKeyModal(pId, pData) {
  const modal = document.getElementById("api-key-remove-modal");
  const descEl = document.getElementById("remove-key-modal-desc");
  if (!modal) return;
  pendingRemoveProviderId = pId;
  pendingRemoveProviderName = pData?.name || pId.toUpperCase();
  if (descEl) {
    descEl.textContent = `Are you sure you want to remove the most recently added API key from the ${pendingRemoveProviderName} pool?`;
  }
  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

function closeRemoveKeyModal() {
  const modal = document.getElementById("api-key-remove-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  pendingRemoveProviderId = null;
  pendingRemoveProviderName = null;
}

function initApiKeyModals() {
  const keyModal = document.getElementById("api-key-modal");
  const keyForm = document.getElementById("api-key-modal-form");
  const btnCloseKey = document.getElementById("btn-close-key-modal");
  const btnCancelKey = document.getElementById("btn-cancel-key-modal");
  const btnToggleVis = document.getElementById("btn-toggle-modal-key-visibility");
  const keyInp = document.getElementById("key-modal-input");

  btnCloseKey?.addEventListener("click", closeApiKeyModal);
  btnCancelKey?.addEventListener("click", closeApiKeyModal);
  keyModal?.addEventListener("click", (e) => {
    if (e.target === keyModal) closeApiKeyModal();
  });

  btnToggleVis?.addEventListener("click", () => {
    if (!keyInp) return;
    const isPass = keyInp.type === "password";
    keyInp.type = isPass ? "text" : "password";
    btnToggleVis.setAttribute("aria-pressed", String(isPass));
    btnToggleVis.setAttribute("aria-label", isPass ? "Hide API key" : "Show API key");
    const iconEye = document.getElementById("icon-eye-key");
    if (iconEye) {
      iconEye.innerHTML = isPass
        ? '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>'
        : '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
    }
  });

  keyForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const provId = document.getElementById("key-modal-provider-id")?.value;
    const keyVal = keyInp?.value?.trim();
    if (!provId || !keyVal) return;

    const submitBtn = document.getElementById("btn-save-key-modal");
    if (submitBtn) submitBtn.disabled = true;

    try {
      const res = await fetch(`${API_BASE}/api/cloud/add_key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provId, key: keyVal, api_key: keyVal }),
      });
      const resData = await res.json();
      if (resData.success) {
        closeApiKeyModal();
        showToast(resData.message || `API Key added to ${provId.toUpperCase()} pool (${resData.key_count || 1} keys active)`, "success", "Pool Expanded");
        loadCloudModels();
      } else {
        showToast(`Failed to add key: ${resData.error || resData.message || "Unknown error"}`, "error");
      }
    } catch (err) {
      showToast(`Error adding key: ${err.message}`, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  // Remove Key Modal
  const remModal = document.getElementById("api-key-remove-modal");
  const btnCloseRem = document.getElementById("btn-close-remove-key-modal");
  const btnCancelRem = document.getElementById("btn-cancel-remove-key-modal");
  const btnConfirmRem = document.getElementById("btn-confirm-remove-key-modal");

  btnCloseRem?.addEventListener("click", closeRemoveKeyModal);
  btnCancelRem?.addEventListener("click", closeRemoveKeyModal);
  remModal?.addEventListener("click", (e) => {
    if (e.target === remModal) closeRemoveKeyModal();
  });

  btnConfirmRem?.addEventListener("click", async () => {
    if (!pendingRemoveProviderId) return;
    const pId = pendingRemoveProviderId;
    const pName = pendingRemoveProviderName;
    btnConfirmRem.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/cloud/remove_key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: pId, key_index: -1 }),
      });
      const resData = await res.json();
      if (resData.success) {
        closeRemoveKeyModal();
        showToast(`Key removed from ${pName} (${resData.remaining_keys || 0} remaining)`, "info");
        loadCloudModels();
      } else {
        showToast(`Failed to remove key: ${resData.error || resData.message || "Unknown error"}`, "error");
      }
    } catch (err) {
      showToast(`Error removing key: ${err.message}`, "error");
    } finally {
      btnConfirmRem.disabled = false;
    }
  });
}

function classifyModelStrategy(modelName) {
  if (!modelName) return "auto";
  const m = String(modelName).toLowerCase();
  if (m === "auto" || m === "pai-auto") return "auto";
  if (m === "auto:fast" || m === "fast") return "auto:fast";
  if (m === "auto:smart" || m === "smart") return "auto:smart";
  if (m === "fusion" || m === "auto:fusion") return "fusion";

  const tier = classifyModelTier(modelName);
  return MODEL_TIER_STRATEGY[tier] || "auto";
}

function setupVirtualModelsBar() {
  const bar = document.getElementById("virtual-models-bar");
  if (!bar) return;
  bar.querySelectorAll(".btn-vmodel").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetModel = btn.getAttribute("data-model");
      if (targetModel) {
        switchModel(targetModel);
      }
    });
  });
}

function updateVirtualModelsBarActive(modelName) {
  const current = modelName || activeModel || "auto";
  const strategyTier = classifyModelStrategy(current);

  // Synchronize active highlight on the strategy presets
  document.querySelectorAll(".btn-vmodel").forEach((btn) => {
    const targetModel = btn.getAttribute("data-model");
    if (targetModel === strategyTier) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });

  // Synchronize header dropdown to match active model if present
  if (headerModelSelect && headerModelSelect.value !== current) {
    const matchingOpt = Array.from(headerModelSelect.options).find(opt => opt.value === current);
    if (matchingOpt) {
      headerModelSelect.value = current;
    }
  }

  // Update real-time chat header engine badge
  const badgeDot = document.querySelector(".engine-badge-dot");
  const badgeText = document.getElementById("chat-engine-badge-text");
  if (badgeText) {
    const isVirtual = ["auto", "auto:fast", "auto:smart", "fusion"].includes(current.toLowerCase());
    if (isVirtual) {
      const labels = {
        "auto": "Auto (Balanced)",
        "auto:fast": "Fast (Low-Latency)",
        "auto:smart": "Smart (Reasoning R1)",
        "fusion": "Dual Fusion (Draft + Review)"
      };
      badgeText.textContent = `Strategy: ${labels[current.toLowerCase()] || current}`;
      if (badgeDot) {
        badgeDot.className = current === "fusion" ? "engine-badge-dot fusion" : "engine-badge-dot cloud";
      }
    } else {
      const badge = typeof getModelCategoryBadge === "function" ? getModelCategoryBadge(current) : { label: "Auto", cssClass: "auto" };
      badgeText.textContent = `Engine: ${current} [${badge.label}]`;
      if (badgeDot) {
        const isCloud = (window.__cloudProviders || []).some(p => (p.models || []).includes(current)) ||
                        (window.__configuredCloudModels || []).some(cm => cm.model_name === current);
        badgeDot.className = isCloud ? "engine-badge-dot cloud" : "engine-badge-dot";
      }
    }
  }
}

async function loadCloudModels() {
  try {
    const res = await fetch(`${API_BASE}/api/cloud/config`);
    const data = await res.json();
    let providersArr = [];
    if (data.providers) {
      providersArr = Array.isArray(data.providers)
        ? data.providers
        : Object.entries(data.providers).map(([k, v]) => ({ id: k, ...v }));
      window.__cloudProviders = providersArr;
      window.__cloudHealth = data.health;
      renderCloudProvidersHub(data.providers, data.active_model, data.health);
    }
    const customList = data.configured_models || [];
    window.__configuredCloudModels = customList;
    renderConfiguredCloudModels(customList, data.active_model, providersArr);

    populateModelSelectors(availableModels);
    if (window.__lastTeamRosterState) {
      renderTeamRoster(window.__lastTeamRosterState.roster, window.__lastTeamRosterState.availableModels);
    }
    updateVirtualModelsBarActive(data.active_model || activeModel);
  } catch (err) {
    console.error("Cloud config error:", err);
  }
}

function renderCloudProvidersHub(providers, activeModel, healthData) {
  const container = document.getElementById("cloud-providers-hub");
  if (!container) return;
  container.innerHTML = "";

  const providerList = Array.isArray(providers)
    ? providers
    : Object.entries(providers || {}).map(([k, v]) => ({ id: k, ...v }));

  const totalKeys = providerList.reduce((acc, p) => acc + (p.key_count || 0), 0);
  const hubTotalKeysEl = document.getElementById("hub-total-keys");
  if (hubTotalKeysEl) {
    hubTotalKeysEl.textContent = `${totalKeys} Key${totalKeys === 1 ? '' : 's'} Pooled`;
  }

  if (providerList.length === 0) {
    container.innerHTML = `<div class="text-muted">No free cloud providers registered.</div>`;
    return;
  }

  const online = isInternetOnline();

  providerList.forEach((pData) => {
    const pId = pData.id || pData.provider || "custom";
    const card = document.createElement("div");

    let statusClass = "status-ready";
    let statusText = "Ready";
    const health = pData.health || {};
    if (!online) {
      statusClass = "status-offline";
      statusText = "Offline (Air-Gap)";
    } else if (health.rate_limited) {
      statusClass = "status-cooldown";
      statusText = `Cooldown (${Math.round(health.cooldown_remaining_sec || 0)}s)`;
    } else if (pData.zero_key && pData.key_count === 0) {
      statusClass = "status-ready";
      statusText = "Zero-Key Ready";
    } else if (pData.key_count === 0) {
      statusClass = "status-nokey";
      statusText = "No Keys";
    }

    const hasActiveModel = online && (pData.models || []).includes(activeModel);
    card.className = `provider-hub-card ${hasActiveModel ? 'active-prov' : ''} ${!online ? 'is-offline-card' : ''}`.trim();
    card.setAttribute("data-provider", pId);

    const modelsHtml = (pData.models || []).map((m) => {
      const isMActive = online && m === activeModel;
      const pillTitle = online
        ? `Click to activate ${escapeHtml(m)}`
        : `Offline Air-Gap active — click to review Online consent and activate ${escapeHtml(m)}`;
      return `<button type="button" class="phub-model-pill ${isMActive ? 'active' : ''}" data-model="${escapeHtml(m)}" aria-pressed="${isMActive ? 'true' : 'false'}" title="${pillTitle}">${escapeHtml(m)}</button>`;
    }).join("");

    const maskedKeys = pData.masked_keys || [];
    let keysSectionHtml = "";
    if (maskedKeys.length > 0) {
      keysSectionHtml = `
        <div class="phub-keys-section">
          <div class="phub-keys-header">
            <span>Configured Keys (${maskedKeys.length})</span>
          </div>
          <div class="phub-keys-list">
            ${maskedKeys.map((k) => `
              <div class="phub-key-chip" title="Active API Key">
                <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" style="flex-shrink:0;">
                  <path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"></path>
                </svg>
                <span class="phub-key-text">${escapeHtml(k.masked)}</span>
                <span class="phub-key-badge-active">ACTIVE</span>
                ${renderAccessibleIconButtonHtml({
                  label: `Remove API key ${k.masked || ""}`.trim(),
                  title: "Remove this key",
                  className: "btn-del-key-chip",
                  attrs: { "data-provider": pId, "data-key-index": k.index },
                  iconText: "&times;",
                })}
              </div>
            `).join("")}
          </div>
        </div>
      `;
    } else if (pData.zero_key && pData.key_count === 0) {
      keysSectionHtml = `
        <div class="phub-keys-section phub-zero-key-section">
          <div class="phub-no-keys-note zero-key">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" style="flex-shrink:0; vertical-align:middle; margin-right:4px;">
              <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path>
            </svg>
            <span>Public Zero-Key Provider &middot; No API key required</span>
          </div>
        </div>
      `;
    } else {
      keysSectionHtml = `
        <div class="phub-keys-section">
          <div class="phub-no-keys-note">No API key saved yet. Click &ldquo;+ Add Key&rdquo; below.</div>
        </div>
      `;
    }

    card.innerHTML = `
      <div class="phub-header">
        <div class="phub-title-row">
          <span class="phub-name">${escapeHtml(pData.name || pId)}</span>
          ${pData.is_free ? `<span class="phub-badge-free">FREE TIER</span>` : ''}
          ${pData.speed_tier === 'fast' ? `<span class="phub-badge-fast">FAST</span>` : ''}
        </div>
        <span class="phub-status-badge ${statusClass}">${statusText}</span>
      </div>
      <div class="phub-meta-row">
        <span>Keys: <strong>${pData.key_count}</strong> active</span>
        <span>RPM: ${pData.rpm_cap || pData.rpm_limit || 15} · Speed: ${pData.speed_rank || 80}/100</span>
      </div>
      ${keysSectionHtml}
      <div class="phub-models-list">
        ${modelsHtml}
      </div>
      <div class="phub-actions">
        <div class="flex-center-gap">
          <button type="button" class="btn-phub-action btn-add-key" data-provider="${pId}">+ Add Key</button>
          ${pData.key_count > 0 ? renderAccessibleIconButtonHtml({
            label: `Remove last API key for ${pData.name || pId}`,
            title: "Remove Last Key",
            className: "btn-phub-action btn-remove-key",
            attrs: { "data-provider": pId },
            iconHtml: `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" style="vertical-align:middle" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
          }) : ''}
        </div>
        <div class="flex-center-gap">
          <span class="latency-display" id="latency-${pId}" style="display:none; font-size:11px; font-weight:600; color:var(--text-main);"></span>
          <button type="button" class="btn-phub-action btn-test btn-ping-prov" data-provider="${pId}"><span class="conn-dot" id="dot-${pId}" style="width:7px;height:7px;" aria-hidden="true"></span>Ping</button>
        </div>
      </div>
    `;

    card.querySelectorAll(".phub-model-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        const targetModel = pill.getAttribute("data-model");
        if (!targetModel) return;
        if (!isInternetOnline()) {
          openOnlineConsentModal("internet", {
            onConfirm: () => switchModel(targetModel),
          });
          return;
        }
        switchModel(targetModel);
      });
    });

    card.querySelectorAll(".btn-del-key-chip").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const keyIdx = btn.getAttribute("data-key-index");
        btn.disabled = true;
        try {
          const res = await fetch(`${API_BASE}/api/cloud/remove_key`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: pId, key_index: parseInt(keyIdx, 10) }),
          });
          const resData = await res.json();
          if (resData.success) {
            showToast(`Key removed from ${pData.name || pId.toUpperCase()}`, "info", "Key Removed");
            loadCloudModels();
          } else {
            showToast(`Failed to remove key: ${resData.error || "Unknown error"}`, "error");
          }
        } catch (err) {
          showToast(`Error removing key: ${err.message}`, "error");
        } finally {
          btn.disabled = false;
        }
      });
    });

    const addKeyBtn = card.querySelector(".btn-add-key");
    if (addKeyBtn) {
      addKeyBtn.addEventListener("click", () => {
        openApiKeyModal(pId, pData);
      });
    }

    const removeKeyBtn = card.querySelector(".btn-remove-key");
    if (removeKeyBtn) {
      removeKeyBtn.addEventListener("click", () => {
        openRemoveKeyModal(pId, pData);
      });
    }

    const pingBtn = card.querySelector(".btn-ping-prov");
    if (pingBtn) {
      pingBtn.addEventListener("click", async () => {
        if (!isInternetOnline()) {
          openOnlineConsentModal("internet", {
            onConfirm: () => {
              const refreshedBtn = document.querySelector(`#cloud-providers-hub .btn-ping-prov[data-provider="${pId}"]`);
              if (refreshedBtn) refreshedBtn.click();
            },
          });
          return;
        }
        const latSpan = card.querySelector(`#latency-${pId}`);
        const dotEl = card.querySelector(`#dot-${pId}`);
        pingBtn.disabled = true;
        if (dotEl) dotEl.className = "conn-dot testing";
        if (latSpan) {
          latSpan.textContent = "...";
          latSpan.style.display = "inline";
          latSpan.style.color = "var(--text-muted)";
        }
        try {
          const res = await fetch(`${API_BASE}/api/cloud/test_connection`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: pId }),
          });
          const testRes = await res.json();
          if (testRes.success) {
            const ms = Math.round((testRes.latency_sec || 0) * 1000);
            if (dotEl) dotEl.className = "conn-dot ok";
            if (latSpan) {
              latSpan.textContent = `${ms}ms`;
              latSpan.style.color = "var(--accent-green)";
            }
            showToast(`${pData.name} responded in ${ms}ms`, "success", "Connection Verified");
          } else {
            if (dotEl) dotEl.className = "conn-dot fail";
            if (latSpan) {
              latSpan.textContent = "Fail";
              latSpan.style.color = "var(--accent-red)";
            }
            const errMsg = testRes.message || testRes.error || "Unknown error";
            showToast(`${pData.name} ping failed: ${errMsg}`, "warning", "Ping Failed");
          }
        } catch (err) {
          if (dotEl) dotEl.className = "conn-dot fail";
          if (latSpan) {
            latSpan.textContent = "Err";
            latSpan.style.color = "var(--accent-red)";
          }
          showToast(`Ping failed: ${err.message}`, "error");
        } finally {
          pingBtn.disabled = false;
        }
      });
    }

    container.appendChild(card);
  });
}

function renderConfiguredCloudModels(customModels, activeModel, cloudProviders) {
  const container = document.getElementById("configured-models-list");
  const countSpan = document.getElementById("configured-count");
  if (!container || !countSpan) return;

  container.innerHTML = "";

  const allActiveModels = [];
  const providersList = Array.isArray(cloudProviders) ? cloudProviders : (window.__cloudProviders || []);

  // 1. Models from connected Cloud Providers (with valid key count or zero_key/has_key)
  providersList.forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const hasKeys = (prov.key_count && prov.key_count > 0) || isZeroKey || prov.has_key;
    if (hasKeys && Array.isArray(prov.models) && prov.models.length > 0) {
      prov.models.forEach((mName) => {
        allActiveModels.push({
          model_name: mName,
          provider_name: prov.name || prov.id.toUpperCase(),
          provider_id: prov.id,
          provider_url: isZeroKey && !(prov.key_count > 0) ? "Keyless Free API" : "Connected Cloud API",
          model_type: prov.type || "chat",
          is_provider: true,
          is_zero_key: isZeroKey && !(prov.key_count > 0),
          key_count: prov.key_count || 0,
        });
      });
    }
  });

  // 2. Custom Configured Endpoints
  (customModels || []).forEach((cm) => {
    allActiveModels.push({
      model_name: cm.model_name,
      provider_name: cm.provider || "Custom Endpoint",
      provider_id: "custom",
      provider_url: cm.provider_url || "Custom Base URL",
      model_type: cm.model_type || "chat",
      is_provider: false,
    });
  });

  countSpan.textContent = `${allActiveModels.length} model${allActiveModels.length === 1 ? '' : 's'}`;

  if (allActiveModels.length === 0) {
    container.innerHTML = `<div class="text-muted">No external models configured yet. Connect a cloud provider above or use the form to add a custom endpoint!</div>`;
    return;
  }

  allActiveModels.forEach((m) => {
    const card = document.createElement("div");
    const isActive = m.model_name === activeModel;
    const badge = typeof getModelCategoryBadge === "function" ? getModelCategoryBadge(m.model_name) : { label: "General", cssClass: "general" };
    card.className = `model-card configured-model-card ${isActive ? 'active' : ''}`;
    
    card.innerHTML = `
      <div class="model-card-header">
        <div class="model-title-wrap">
          <span class="model-name font-mono-target">${escapeHtml(m.model_name)}</span>
          <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}</span>
        </div>
        <span class="type-badge ${m.model_type}">${m.model_type.toUpperCase()}</span>
      </div>
      <div class="model-meta">
        <span class="model-provider-tag">${escapeHtml(m.provider_name)}</span>
        <span class="model-endpoint-hint">${escapeHtml(m.provider_url)}</span>
      </div>
      <div class="model-actions">
        ${!isActive 
          ? `<button class="btn btn-secondary btn-sm btn-activate-cloud-model" data-name="${escapeHtml(m.model_name)}">Activate</button>` 
          : `<span class="active-badge">Active</span>`}
        ${!m.is_provider 
          ? renderAccessibleIconButtonHtml({
              label: `Delete cloud model ${m.model_name || ""}`.trim(),
              title: "Delete Model",
              className: "btn btn-secondary btn-sm btn-delete-cloud-model",
              attrs: { "data-name": m.model_name },
              iconText: "&times;",
            })
          : m.is_zero_key
            ? `<span class="provider-key-status" title="Public zero-key access via ${escapeHtml(m.provider_name)}">● Zero-Key Free</span>`
            : `<span class="provider-key-status" title="Managed by ${escapeHtml(m.provider_name)}">● Connected (${m.key_count} Key${m.key_count === 1 ? '' : 's'})</span>`}
      </div>
    `;

    const actBtn = card.querySelector(".btn-activate-cloud-model");
    if (actBtn) {
      actBtn.addEventListener("click", () => switchModel(m.model_name));
    }

    const delBtn = card.querySelector(".btn-delete-cloud-model");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await showPaiConfirm({
          title: "Delete Model Configuration",
          badge: "Models",
          badgeTone: "danger",
          message: `Delete configuration for model "${m.model_name}"?`,
          confirmText: "Delete",
          cancelText: "Cancel",
          danger: true,
        });
        if (!ok) return;
        try {
          const res = await fetch(`${API_BASE}/api/cloud/delete_model`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ model_name: m.model_name }),
          });
          const d = await res.json();
          if (d.success) {
            showToast(`Model ${m.model_name} removed`, "info");
            loadCloudModels();
          }
        } catch (err) {
          showToast(`Delete failed: ${err.message}`, "error");
        }
      });
    }

    container.appendChild(card);
  });
}

// 8. Continuous Supervisor (Antigravity) invoked from Unified Run Composer
async function runContinuousSupervisor({ task, project_path = "", use_team = true }) {
  if (!task) return;
  const targetPath = project_path || activeProjectPath || "";
  const ok = await showPaiConfirm({
    title: "Start Autonomous Antigravity Supervisor",
    badge: "Antigravity",
    message: `Start autonomous execution for "${task}"?`,
    safety: targetPath
      ? `Scoped to registered workspace: ${targetPath}`
      : "Runs autonomous agent steps in the background.",
    confirmText: "Start Supervisor",
    cancelText: "Cancel",
  });
  if (!ok) return;

  if (antigravityLog) antigravityLog.classList.remove("hidden");
  appendLog(`[START] Running continuous supervisor: "${task}"`);
  if (use_team) {
    appendLog(`[AI TEAM] Delegating execution steps to PM, Architect, Specialist & QA...`);
  }
  if (btnRunTeam) btnRunTeam.disabled = true;
  try {
    const res = await fetch(`${API_BASE}/api/antigravity/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        task,
        project_path: project_path || activeProjectPath || "",
        use_team,
        confirm: true,
      }),
    });
    const data = await res.json();
    if (data.success) {
      appendLog(`[STEERING] ${data.message || data.summary || "Continuous supervisor loop started."}`);
      appendLog(`[STATUS] Continuous supervisor loop iterating across SDLC milestones...`);
      showToast(data.message || "Continuous supervisor started.", "success", "Supervisor Active");
    } else {
      appendLog(`[ERROR] ${data.error}`);
      showToast(data.error || "Continuous supervisor failed", "error");
    }
  } catch (err) {
    appendLog(`[CONNECTION ERROR] ${err.message}`);
    showToast(`Supervisor connection error: ${err.message}`, "error");
  } finally {
    if (btnRunTeam) btnRunTeam.disabled = false;
  }
}

function appendLog(line) {
  if (!antigravityLog) return;
  antigravityLog.classList.remove("hidden");
  const div = document.createElement("div");
  div.className = "log-line info";
  div.textContent = `[${new Date().toLocaleTimeString()}] ${line}`;
  antigravityLog.appendChild(div);
  antigravityLog.scrollTop = antigravityLog.scrollHeight;
}

// 9. Opt-in Labs: Humanizer & AI Detector Tool
function setupHumanizerTool() {
  document.getElementById("btn-tools-back-humanizer")?.addEventListener("click", () => {
    switchTab("settings");
  });
  const inputEl = document.getElementById("humanizer-input-text");
  const outputEl = document.getElementById("humanizer-output-text");
  const countsEl = document.getElementById("humanizer-input-counts");
  const statusEl = document.getElementById("humanizer-status-tag");
  const noteBar = document.getElementById("humanizer-note-bar");
  const heatmapBox = document.getElementById("humanizer-heatmap-box");
  const patternsBox = document.getElementById("humanizer-patterns-box");
  const grammarBox = document.getElementById("humanizer-grammar-box");
  const plagiarismBox = document.getElementById("humanizer-plagiarism-box");
  const sourceCardEl = document.getElementById("hm-source-card");
  const fileInputEl = document.getElementById("humanizer-file-input");
  const loadedFilePill = document.getElementById("hm-loaded-file-pill");
  if (!inputEl || !outputEl) return;

  const statusPillEl = document.getElementById("hm-engine-status-pill");
  const refreshHumanizerStatus = async () => {
    if (!statusPillEl) return;
    try {
      const res = await fetch(`${API_BASE}/api/tools/status`);
      const st = await res.json();
      statusPillEl.classList.remove("ready", "offline");
      if (st.recommended_mode === "hybrid") {
        statusPillEl.classList.add("ready");
        const lpTag = st.logprob_model ? ` + Logprobs (${st.logprob_model})` : "";
        statusPillEl.textContent = `Hybrid Ready: ${st.humanizer_model || "Active AI"}${lpTag}`;
      } else {
        statusPillEl.classList.add("offline");
        statusPillEl.textContent = "Offline Deterministic Mode";
      }
    } catch (_e) {
      statusPillEl.classList.remove("ready");
      statusPillEl.classList.add("offline");
      statusPillEl.textContent = "Offline Deterministic Mode";
    }
  };
  window._refreshHumanizerStatus = refreshHumanizerStatus;
  refreshHumanizerStatus();

  const updateInputCounts = () => {
    const val = inputEl.value || "";
    const trimmed = val.trim();
    const words = trimmed ? trimmed.split(/\s+/).length : 0;
    const sents = trimmed ? trimmed.split(/[.!?。！？]+(?:\s+|$)/).filter(Boolean).length : 0;
    if (countsEl) countsEl.textContent = `${words} words · ${sents} sentences`;
  };
  inputEl.addEventListener("input", updateInputCounts);

  document.querySelectorAll(".humanizer-subtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-hm-tab");
      document.querySelectorAll(".humanizer-subtab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("hm-pane-output")?.classList.toggle("hidden", target !== "output");
      document.getElementById("hm-pane-heatmap")?.classList.toggle("hidden", target !== "heatmap");
      document.getElementById("hm-pane-patterns")?.classList.toggle("hidden", target !== "patterns");
      document.getElementById("hm-pane-grammar")?.classList.toggle("hidden", target !== "grammar");
      document.getElementById("hm-pane-plagiarism")?.classList.toggle("hidden", target !== "plagiarism");
    });
  });

  const getRiskClass = (prob) => {
    const p = Number(prob || 0);
    if (p >= 60) return "risk-ai";
    if (p >= 35) return "risk-mixed";
    return "risk-human";
  };

  const applyRiskClasses = (el, cls) => {
    if (!el) return;
    el.classList.remove("risk-ai", "risk-mixed", "risk-human");
    if (cls) el.classList.add(cls);
  };

  const renderDetectorReport = (report, beforeScore = null, semanticCheck = null) => {
    const bannerEl = document.getElementById("hm-verdict-banner");
    const bannerDot = document.getElementById("hm-banner-dot");
    const bannerTitle = document.getElementById("hm-banner-title");
    const bannerSub = document.getElementById("hm-banner-sub");
    const bannerPct = document.getElementById("hm-banner-pct");
    const bannerFill = document.getElementById("hm-banner-bar-fill");
    const bannerCompare = document.getElementById("hm-banner-compare");
    const aiCardEl = document.getElementById("hm-stat-ai-card");
    const fidCardEl = document.getElementById("hm-stat-fidelity-card");
    const srcCardEl = document.getElementById("hm-source-card");
    const outCardEl = document.getElementById("hm-output-card");
    const srcPillEl = document.getElementById("hm-source-risk-pill");
    const outPillEl = document.getElementById("hm-output-risk-pill");

    const aiScoreEl = document.getElementById("hm-stat-ai-score");
    const deltaEl = document.getElementById("hm-stat-ai-delta");
    const verdictEl = document.getElementById("hm-stat-verdict");
    const fidelityEl = document.getElementById("hm-stat-fidelity");
    const anchorsEl = document.getElementById("hm-stat-anchors");
    const ecodEl = document.getElementById("hm-stat-ecod");
    const knnEl = document.getElementById("hm-stat-knn");
    const burstEl = document.getElementById("hm-stat-burstiness");
    const zippyEl = document.getElementById("hm-stat-zippy");

    const m = report?.metrics || {};
    const aiProb = typeof report?.ai_probability === "number" ? report.ai_probability : 0;
    const riskCls = getRiskClass(aiProb);

    // Update top color-coded verdict banner
    if (bannerEl) {
      bannerEl.classList.remove("hidden");
      applyRiskClasses(bannerEl, riskCls);
      applyRiskClasses(bannerDot, riskCls);
      if (bannerPct) bannerPct.textContent = `${aiProb.toFixed(1)}%`;
      if (bannerFill) {
        bannerFill.style.width = `${Math.max(3, Math.min(100, aiProb))}%`;
        applyRiskClasses(bannerFill, riskCls);
      }
      if (bannerTitle) {
        if (riskCls === "risk-ai") bannerTitle.textContent = "HIGH AI PROBABILITY — LIKELY AI-GENERATED";
        else if (riskCls === "risk-mixed") bannerTitle.textContent = "MODERATE / MIXED AI SIGNALS";
        else bannerTitle.textContent = "HUMAN-LIKE — LOW AI DETECTION RISK";
      }
      if (bannerSub) {
        bannerSub.textContent =
          `Verdict: ${report?.verdict || "--"} (${report?.confidence || "Low"} confidence) · ` +
          `Avg sentence: ${m.avg_sentence_length ?? "--"} words · Burstiness CV: ${m.burstiness_cv ?? "--"} · ` +
          `Tells: ${m.ai_tell_count ?? 0}`;
      }
      if (bannerCompare) {
        if (typeof beforeScore === "number") {
          const bCls = getRiskClass(beforeScore);
          bannerCompare.classList.remove("hidden");
          bannerCompare.innerHTML =
            `<span class="hm-risk-pill ${bCls}">Before: ${beforeScore.toFixed(1)}% AI</span>` +
            `<span>&rarr;</span>` +
            `<span class="hm-risk-pill ${riskCls}">After: ${aiProb.toFixed(1)}% AI</span>`;
        } else {
          bannerCompare.classList.add("hidden");
          bannerCompare.innerHTML = "";
        }
      }
    }

    // Update source / output card pills & accent borders
    if (typeof beforeScore === "number") {
      const bCls = getRiskClass(beforeScore);
      applyRiskClasses(srcCardEl, bCls);
      if (srcPillEl) {
        srcPillEl.classList.remove("hidden");
        applyRiskClasses(srcPillEl, bCls);
        srcPillEl.textContent = `${beforeScore.toFixed(1)}% AI`;
      }
      applyRiskClasses(outCardEl, riskCls);
      if (outPillEl) {
        outPillEl.classList.remove("hidden");
        applyRiskClasses(outPillEl, riskCls);
        outPillEl.textContent = `${aiProb.toFixed(1)}% AI`;
      }
    } else {
      applyRiskClasses(srcCardEl, riskCls);
      if (srcPillEl) {
        srcPillEl.classList.remove("hidden");
        applyRiskClasses(srcPillEl, riskCls);
        srcPillEl.textContent = `${aiProb.toFixed(1)}% AI`;
      }
      applyRiskClasses(outCardEl, null);
      if (outPillEl) outPillEl.classList.add("hidden");
    }

    applyRiskClasses(aiCardEl, riskCls);
    if (aiScoreEl) aiScoreEl.textContent = `${aiProb.toFixed(1)}%`;
    if (verdictEl) verdictEl.textContent = `${report?.verdict || "--"} (${report?.confidence || "Low"} conf.)`;

    if (deltaEl) {
      if (typeof beforeScore === "number") {
        const diff = beforeScore - aiProb;
        deltaEl.classList.remove("hidden", "good", "warn");
        deltaEl.classList.add(diff > 0 ? "good" : "warn");
        deltaEl.textContent = diff >= 0 ? `-${diff.toFixed(1)}% AI` : `+${Math.abs(diff).toFixed(1)}%`;
      } else {
        deltaEl.classList.add("hidden");
      }
    }

    if (fidelityEl && anchorsEl) {
      if (semanticCheck) {
        const fid = Number(semanticCheck.fidelity_score || 0);
        fidelityEl.textContent = `${fid.toFixed(1)}%`;
        applyRiskClasses(fidCardEl, fid >= 80 ? "risk-human" : (fid >= 60 ? "risk-mixed" : "risk-ai"));
        const missCount = Array.isArray(semanticCheck.missing_anchors) ? semanticCheck.missing_anchors.length : 0;
        const polWarn = Array.isArray(semanticCheck.polarity_warnings) ? semanticCheck.polarity_warnings.length : 0;
        anchorsEl.textContent = (missCount === 0 && polWarn === 0)
          ? `Anchors ${semanticCheck.anchor_retention}% · Meaning preserved`
          : `${missCount} missing anchor(s), ${polWarn} polarity warning(s)`;
      } else {
        fidelityEl.textContent = "--%";
        applyRiskClasses(fidCardEl, null);
        anchorsEl.textContent = `Watermarks found: ${m.watermarks_found ?? 0}`;
      }
    }

    if (ecodEl) ecodEl.textContent = `${m.ecod_score ?? "--"} / ${m.copod_score ?? "--"}`;
    if (knnEl) knnEl.textContent = m.logprob_model
      ? `Logprob Top-5: ${Math.round((m.logprob_top5_rate || 0) * 100)}% (${m.logprob_model})`
      : `KNN Margin: ${m.knn_ai_margin ?? "--"}`;
    if (burstEl) burstEl.textContent = `CV ${m.burstiness_cv ?? "--"}`;
    if (zippyEl) zippyEl.textContent = `ZipPy: ${m.zippy_entropy ?? "--"} | Tells: ${m.ai_tell_count ?? 0}`;

    const sents = Array.isArray(report?.sentence_analysis) ? report.sentence_analysis : [];
    if (heatmapBox) {
      if (sents.length === 0) {
        heatmapBox.innerHTML = `<div class="text-muted text-sm">No sentences analyzed.</div>`;
      } else {
        const legendHtml = `
          <div class="hm-heatmap-legend">
            <span class="hm-legend-item"><span class="hm-legend-dot ai"></span>Red: Likely AI (&ge;60%)</span>
            <span class="hm-legend-item"><span class="hm-legend-dot mixed"></span>Amber: Mixed (35–59%)</span>
            <span class="hm-legend-item"><span class="hm-legend-dot human"></span>Green: Human-Like (&lt;35%)</span>
          </div>
        `;
        const rowsHtml = sents.map((s) => {
          const cls = s.label === "ai" ? "ai" : (s.label === "mixed" ? "mixed" : "human");
          const badgeLabel = s.label === "ai" ? "AI" : (s.label === "mixed" ? "MIXED" : "HUMAN");
          const flagsHtml = (s.flags || []).map((f) => `<span class="hm-flag-pill">${escapeHtml(f)}</span>`).join("");
          return `
            <div class="hm-sentence-item ${cls}">
              <div class="hm-sent-meta">
                <span>Sentence ${Number(s.index) + 1} (${Number(s.word_count)} words)</span>
                <span class="hm-sent-score-badge ${cls}">${Number(s.ai_score).toFixed(1)}% ${badgeLabel}</span>
              </div>
              <div>${escapeHtml(s.text || "")}</div>
              ${flagsHtml ? `<div class="hm-flag-row">${flagsHtml}</div>` : ""}
            </div>
          `;
        }).join("");
        heatmapBox.innerHTML = legendHtml + rowsHtml;
      }
    }
  };

  const renderPatternsAndChanges = (report, changes = []) => {
    if (!patternsBox) return;
    const patterns = Array.isArray(report?.detected_patterns) ? report.detected_patterns : [];
    const chunks = [];
    if (patterns.length > 0) {
      chunks.push(`<div class="text-xs font-semibold text-muted mb-1">DETECTED AI PATTERNS (${patterns.length})</div>`);
      patterns.forEach((p) => {
        chunks.push(`
          <div class="hm-pattern-card">
            <div class="flex-between">
              <strong>${escapeHtml(p.category || "Pattern")}</strong>
              <span class="tool-tag">x${Number(p.count || 1)}</span>
            </div>
            <div class="text-muted text-xs mt-1">${escapeHtml(p.pattern || "")}${p.sample ? ` — "${escapeHtml(p.sample)}"` : ""}</div>
          </div>
        `);
      });
    } else {
      chunks.push(`<div class="hm-pattern-card text-muted">No stock AI patterns flagged in analyzed text.</div>`);
    }

    if (Array.isArray(changes) && changes.length > 0) {
      chunks.push(`<div class="text-xs font-semibold text-muted mt-2 mb-1">SENTENCE EDITS (${changes.length})</div>`);
      changes.forEach((c) => {
        chunks.push(`
          <div class="hm-pattern-card">
            <div class="text-xs hm-diff-before"><strong>Before:</strong> ${escapeHtml(c.original || "")}</div>
            <div class="text-xs hm-diff-after mt-1"><strong>After:</strong> ${escapeHtml(c.rewritten || "")}</div>
          </div>
        `);
      });
    }
    patternsBox.innerHTML = chunks.join("");
  };

  const btnDetect = document.getElementById("btn-run-ai-detect");
  const btnGrammar = document.getElementById("btn-run-grammar-check");
  const btnPlagiarism = document.getElementById("btn-run-plagiarism-check");
  const btnHumanize = document.getElementById("btn-run-humanize");
  const btnRedetect = document.getElementById("btn-humanizer-redetect");
  const btnUpload = document.getElementById("btn-humanizer-upload");
  const btnExportTxt = document.getElementById("btn-humanizer-export-txt");
  const origOutputPlaceholder = outputEl.getAttribute("placeholder") || "";
  let hmBusy = false;
  let lastGrammarTarget = "input";
  let lastGrammarFixed = "";

  const parseToolJson = async (res) => {
    const raw = await res.text();
    let parsed = null;
    try {
      parsed = raw ? JSON.parse(raw) : null;
    } catch (_e) {
      parsed = null;
    }
    if (!res.ok) {
      const msg = (parsed && (parsed.error || parsed.message)) || `HTTP ${res.status}${raw ? `: ${raw.slice(0, 140)}` : ""}`;
      throw new Error(msg);
    }
    if (!parsed || typeof parsed !== "object") {
      throw new Error("Invalid response received from local bridge server.");
    }
    return parsed;
  };

  const setHumanizerBusy = (busy, kind = "humanize") => {
    hmBusy = busy;
    [btnDetect, btnGrammar, btnPlagiarism, btnHumanize, btnRedetect, btnUpload].forEach((b) => {
      if (!b) return;
      b.disabled = busy;
      b.classList.toggle("is-busy", busy);
    });
    if (btnHumanize) {
      if (!btnHumanize.dataset.origLabel) btnHumanize.dataset.origLabel = btnHumanize.textContent || "Humanize Text";
      btnHumanize.textContent = busy && kind === "humanize" ? "Humanizing..." : btnHumanize.dataset.origLabel;
    }
    if (btnDetect) {
      if (!btnDetect.dataset.origLabel) btnDetect.dataset.origLabel = btnDetect.textContent || "Detect AI";
      btnDetect.textContent = busy && kind === "detect" ? "Analyzing..." : btnDetect.dataset.origLabel;
    }
    if (btnGrammar) {
      if (!btnGrammar.dataset.origLabel) btnGrammar.dataset.origLabel = btnGrammar.textContent || "Grammar";
      btnGrammar.textContent = busy && kind === "grammar" ? "Checking..." : btnGrammar.dataset.origLabel;
    }
    if (btnPlagiarism) {
      if (!btnPlagiarism.dataset.origLabel) btnPlagiarism.dataset.origLabel = btnPlagiarism.textContent || "Plagiarism";
      btnPlagiarism.textContent = busy && kind === "plagiarism" ? "Scanning..." : btnPlagiarism.dataset.origLabel;
    }
  };

  const renderGrammarReport = (data, targetKind = "input") => {
    if (!grammarBox) return;
    lastGrammarTarget = targetKind;
    lastGrammarFixed = String(data?.corrected_text || "");
    const score = Number(data?.grammar_score ?? 100);
    const risk = data?.risk_level || (score >= 88 ? "human" : score >= 68 ? "mixed" : "ai");
    const issues = Array.isArray(data?.issues) ? data.issues : [];
    const headerHtml = `
      <div class="hm-summary-strip risk-${escapeHtml(risk)}">
        <div>
          <strong>Grammar Score: ${score.toFixed(1)}%</strong>
          <span class="text-xs text-muted"> · ${escapeHtml(data?.verdict || "")} (${issues.length} issue(s))</span>
        </div>
        ${lastGrammarFixed ? `<button type="button" id="btn-apply-grammar-fixes" class="btn btn-secondary btn-xs">Apply Safe Auto-Fixes (${targetKind === "output" ? "Output" : "Source"})</button>` : ""}
      </div>
    `;
    const listHtml = issues.length === 0
      ? `<div class="hm-pattern-card text-muted">No grammar, agreement, or mechanics issues detected.</div>`
      : issues.map((it) => `
          <div class="hm-pattern-card">
            <div class="flex-between">
              <strong>${escapeHtml(it.rule || "Grammar")}</strong>
              <span class="hm-sev-badge ${escapeHtml(it.severity || "warning")}">${escapeHtml(it.severity || "warning")}</span>
            </div>
            <div class="text-xs hm-diff-before mt-1"><strong>Found:</strong> "${escapeHtml(it.original || "")}"</div>
            ${it.suggestion ? `<div class="text-xs hm-diff-after mt-1"><strong>Suggestion:</strong> "${escapeHtml(it.suggestion)}"</div>` : ""}
            <div class="text-xs text-muted mt-1">${escapeHtml(it.message || "")}</div>
          </div>
        `).join("");
    grammarBox.innerHTML = headerHtml + listHtml;
    document.getElementById("btn-apply-grammar-fixes")?.addEventListener("click", () => {
      if (!lastGrammarFixed) return;
      if (lastGrammarTarget === "output" && outputEl.value.trim()) {
        outputEl.value = lastGrammarFixed;
      } else {
        inputEl.value = lastGrammarFixed;
        updateInputCounts();
      }
      showToast("Applied grammar auto-fixes cleanly.", "success", "Grammar Check");
    });
  };

  const renderPlagiarismReport = (data) => {
    if (!plagiarismBox) return;
    const origScore = Number(data?.originality_score ?? 100);
    const simPct = Number(data?.similarity_percent ?? 0);
    const risk = data?.risk_level || (simPct >= 35 ? "ai" : simPct >= 15 ? "mixed" : "human");
    const sources = Array.isArray(data?.matched_sources) ? data.matched_sources : [];
    const flagged = Array.isArray(data?.flagged_passages) ? data.flagged_passages : [];

    const headerHtml = `
      <div class="hm-summary-strip risk-${escapeHtml(risk)}">
        <div>
          <strong>Originality: ${origScore.toFixed(1)}%</strong>
          <span class="text-xs text-muted"> · Similarity Overlap: ${simPct.toFixed(1)}% · ${escapeHtml(data?.verdict || "")}</span>
        </div>
        <span class="tool-tag">${data?.web_checked ? "Live Web + Shingling" : "Local Shingling"}</span>
      </div>
      <div class="text-xs text-muted mb-2">${escapeHtml(data?.status_note || "")} (Longest matching run: ${Number(data?.longest_shared_words || 0)} words)</div>
    `;

    const srcHtml = sources.length === 0
      ? `<div class="hm-pattern-card text-muted">No significant verbatim or paraphrase matches found.</div>`
      : sources.map((s) => {
          const safeUrl = s.url ? sanitizeUrl(s.url) : "";
          const phrases = Array.isArray(s.matched_phrases) && s.matched_phrases.length
            ? `<div class="text-xs text-muted mt-1">Matched phrases: ${s.matched_phrases.map((p) => `"${escapeHtml(p)}"`).join(", ")}</div>`
            : "";
          return `
            <div class="hm-pattern-card">
              <div class="flex-between">
                <strong>${escapeHtml(s.title || "Source")}</strong>
                <span class="tool-tag">${Number(s.similarity_pct || 0).toFixed(1)}% match</span>
              </div>
              ${safeUrl && safeUrl !== "#" ? `<div class="text-xs mt-1"><a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(s.url)}</a></div>` : ""}
              ${s.snippet ? `<div class="text-xs text-muted mt-1">${escapeHtml(s.snippet)}</div>` : ""}
              ${phrases}
            </div>
          `;
        }).join("");

    const flagHtml = flagged.length
      ? `<div class="text-xs font-semibold text-muted mt-2 mb-1">FLAGGED OVERLAPPING SENTENCES (${flagged.length})</div>` +
        flagged.map((f) => `
          <div class="hm-pattern-card">
            <div class="flex-between">
              <span class="text-xs font-semibold">Sentence ${Number(f.index) + 1}</span>
              <span class="hm-sev-badge warning">${Number(f.overlap_pct || 0).toFixed(1)}%</span>
            </div>
            <div class="text-xs mt-1">${escapeHtml(f.text || "")}</div>
          </div>
        `).join("")
      : "";

    plagiarismBox.innerHTML = headerHtml + srcHtml + flagHtml;
  };

  const handleUploadedToolFile = async (file) => {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) {
      showToast("File exceeds 10 MiB upload limit.", "error", "File Upload");
      return;
    }
    setHumanizerBusy(true, "detect");
    if (statusEl) statusEl.textContent = `Extracting ${file.name}...`;
    try {
      const base64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Failed to read selected file."));
        reader.readAsDataURL(file);
      });
      const res = await fetch(`${API_BASE}/api/tools/extract_file`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: file.name, base64 }),
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "File extraction failed.");
      inputEl.value = data.content || "";
      updateInputCounts();
      if (loadedFilePill) {
        loadedFilePill.classList.remove("hidden");
        loadedFilePill.innerHTML = `<span>Loaded: <strong>${escapeHtml(data.filename || file.name)}</strong> (${Number(data.word_count || 0)} words · ${escapeHtml((data.type || "txt").toUpperCase())})</span><button type="button" class="btn btn-secondary btn-xs" id="btn-clear-loaded-file">Dismiss</button>`;
        document.getElementById("btn-clear-loaded-file")?.addEventListener("click", () => {
          loadedFilePill.classList.add("hidden");
          loadedFilePill.innerHTML = "";
        });
      }
      if (statusEl) statusEl.textContent = `Loaded ${file.name}`;
      if (noteBar) noteBar.textContent = `Extracted ${Number(data.char_count || 0)} characters from ${file.name}. Click Detect AI, Grammar, Plagiarism, or Humanize Text.`;
      showToast(`Extracted text from ${file.name}`, "success", "Document Loaded");
    } catch (err) {
      if (statusEl) statusEl.textContent = "Error";
      showToast(`Could not extract file: ${err.message}`, "error", "File Upload");
    } finally {
      if (fileInputEl) fileInputEl.value = "";
      setHumanizerBusy(false);
    }
  };

  btnUpload?.addEventListener("click", () => fileInputEl?.click());
  fileInputEl?.addEventListener("change", (e) => {
    const f = e.target?.files?.[0];
    if (f) handleUploadedToolFile(f);
  });
  if (sourceCardEl) {
    ["dragenter", "dragover"].forEach((ev) => {
      sourceCardEl.addEventListener(ev, (e) => {
        e.preventDefault();
        sourceCardEl.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach((ev) => {
      sourceCardEl.addEventListener(ev, (e) => {
        e.preventDefault();
        sourceCardEl.classList.remove("drag-over");
      });
    });
    sourceCardEl.addEventListener("drop", (e) => {
      const f = e.dataTransfer?.files?.[0];
      if (f) handleUploadedToolFile(f);
    });
  }

  const runGrammarCheck = async () => {
    if (hmBusy) return;
    const outTxt = outputEl.value.trim();
    const inTxt = inputEl.value.trim();
    const targetKind = outTxt ? "output" : "input";
    const txt = outTxt || inTxt;
    if (!txt) {
      showToast("Paste text or load a document before checking grammar.", "warning", "Grammar Check");
      inputEl.focus();
      return;
    }
    const tone = document.getElementById("humanizer-tone-select")?.value || "standard";
    setHumanizerBusy(true, "grammar");
    if (statusEl) statusEl.textContent = "Checking grammar...";
    try {
      const res = await fetch(`${API_BASE}/api/tools/grammar`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: txt, tone, use_llm: true }),
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Grammar check failed.");
      renderGrammarReport(data, targetKind);
      document.querySelector('.humanizer-subtab[data-hm-tab="grammar"]')?.click();
      if (statusEl) statusEl.textContent = `Grammar ${data.grammar_score}% (${data.issue_count} issue(s))`;
      if (noteBar) noteBar.textContent = `Checked ${targetKind} grammar: ${data.verdict} (${data.grammar_score}%).`;
    } catch (err) {
      if (statusEl) statusEl.textContent = "Error";
      showToast(`Grammar check failed: ${err.message}`, "error");
    } finally {
      setHumanizerBusy(false);
    }
  };

  const runPlagiarismCheck = async () => {
    if (hmBusy) return;
    const outTxt = outputEl.value.trim();
    const inTxt = inputEl.value.trim();
    const txt = outTxt || inTxt;
    if (!txt) {
      showToast("Paste text or load a document before checking plagiarism.", "warning", "Plagiarism Check");
      inputEl.focus();
      return;
    }
    setHumanizerBusy(true, "plagiarism");
    if (statusEl) statusEl.textContent = "Scanning originality & web matches...";
    try {
      const res = await fetch(`${API_BASE}/api/tools/plagiarism`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: txt,
          reference_text: outTxt && inTxt ? inTxt : "",
          allow_web: true,
        }),
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Plagiarism check failed.");
      renderPlagiarismReport(data);
      document.querySelector('.humanizer-subtab[data-hm-tab="plagiarism"]')?.click();
      if (statusEl) statusEl.textContent = `Originality ${data.originality_score}% (${data.similarity_percent}% overlap)`;
      if (noteBar) noteBar.textContent = data.status_note || `Originality: ${data.originality_score}%`;
    } catch (err) {
      if (statusEl) statusEl.textContent = "Error";
      showToast(`Plagiarism check failed: ${err.message}`, "error");
    } finally {
      setHumanizerBusy(false);
    }
  };

  const runDetect = async (targetText) => {
    if (hmBusy) return;
    const txt = (targetText !== undefined ? targetText : inputEl.value).trim();
    if (!txt) {
      if (statusEl) statusEl.textContent = "Enter text first";
      if (noteBar) noteBar.textContent = "Paste or type text in the left box before running Detect AI.";
      inputEl.focus();
      showToast("Please paste or enter text to analyze.", "warning", "AI Detector");
      return;
    }
    setHumanizerBusy(true, "detect");
    if (statusEl) statusEl.textContent = "Analyzing...";
    if (noteBar) noteBar.textContent = "Running PyOD stylometry, ZipPy entropy & Ollama log-probability detector...";
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 90000);
    try {
      const res = await fetch(`${API_BASE}/api/tools/detect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: txt }),
        signal: controller.signal,
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Detection failed.");
      renderDetectorReport(data, null, null);
      renderPatternsAndChanges(data, []);
      if (statusEl) statusEl.textContent = `Detected (${data.ai_probability}% AI)`;
      if (noteBar) {
        const wm = data.watermark_stats?.total_removed || 0;
        noteBar.textContent = wm > 0
          ? `Warning: ${wm} hidden zero-width/tracking character(s) found in source text.`
          : "Analyzed with PyOD ECOD/COPOD stylometry + ZipPy compression + Ollama logprobs.";
      }
      document.querySelector('.humanizer-subtab[data-hm-tab="heatmap"]')?.click();
    } catch (err) {
      const msg = err?.name === "AbortError" ? "Detection timed out after 90s." : (err?.message || "Unknown error");
      if (statusEl) statusEl.textContent = "Error";
      if (noteBar) noteBar.textContent = `Error: ${msg}`;
      showToast(`AI Detection failed: ${msg}`, "error");
    } finally {
      clearTimeout(timer);
      setHumanizerBusy(false);
    }
  };

  const runHumanize = async () => {
    if (hmBusy) return;
    const txt = inputEl.value.trim();
    if (!txt) {
      if (statusEl) statusEl.textContent = "Enter text first";
      if (noteBar) noteBar.textContent = "Paste or type text in the left box before clicking Humanize Text.";
      inputEl.focus();
      showToast("Please enter text to humanize.", "warning", "Humanizer");
      return;
    }
    const mode = document.getElementById("humanizer-mode-select")?.value || "hybrid";
    const tone = document.getElementById("humanizer-tone-select")?.value || "standard";
    const strength = document.getElementById("humanizer-strength-select")?.value || "balanced";
    const protectedTerms = document.getElementById("humanizer-protected-input")?.value || "";
    const voiceSample = document.getElementById("humanizer-voice-sample")?.value || "";

    setHumanizerBusy(true, "humanize");
    document.querySelector('.humanizer-subtab[data-hm-tab="output"]')?.click();
    outputEl.value = "";
    outputEl.setAttribute(
      "placeholder",
      mode === "hybrid"
        ? "Running Hybrid Adversarial v2 tournament across paragraphs... Please wait."
        : "Humanizing text locally..."
    );
    const startMs = Date.now();
    const tickTimer = createVisibilityDomTimer(() => {
      const sec = Math.max(1, Math.floor((Date.now() - startMs) / 1000));
      if (btnHumanize) btnHumanize.textContent = `Humanizing... ${sec}s`;
      if (statusEl) {
        statusEl.textContent = mode === "hybrid"
          ? `Running Adversarial Tournament (${sec}s)...`
          : `Humanizing (${sec}s)...`;
      }
    }, 1000);
    if (statusEl) statusEl.textContent = mode === "hybrid" ? "Running Adversarial Tournament..." : "Humanizing...";
    if (noteBar) {
      noteBar.textContent = mode === "hybrid"
        ? "Generating adversarial candidates + SemanticGuard verification via active model..."
        : "Applying deterministic meaning-locked rewrite...";
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 180000);
    try {
      const res = await fetch(`${API_BASE}/api/tools/humanize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: txt,
          mode,
          tone,
          strength,
          protected_terms: protectedTerms,
          voice_sample: voiceSample,
        }),
        signal: controller.signal,
      });
      const data = await parseToolJson(res);
      if (!data.success) throw new Error(data.error || "Humanization failed.");

      outputEl.value = data.humanized_text || "";
      const beforeProb = data.before?.ai_probability;
      renderDetectorReport(data.after, beforeProb, data.semantic_check);
      renderPatternsAndChanges(data.before, data.changes || []);
      if (data.grammar_summary && grammarBox) {
        renderGrammarReport({
          grammar_score: data.grammar_summary.grammar_score,
          issue_count: data.grammar_summary.issue_count,
          verdict: data.grammar_summary.issue_count === 0 ? "Clean Grammar" : "Reviewed",
          issues: [],
          corrected_text: data.humanized_text || "",
        }, "output");
      }
      if (data.paraphrase_originality && plagiarismBox) {
        renderPlagiarismReport({
          originality_score: data.paraphrase_originality.originality_score,
          similarity_percent: data.paraphrase_originality.source_overlap_pct,
          longest_shared_words: data.paraphrase_originality.longest_shared_words,
          verdict: data.paraphrase_originality.source_overlap_pct < 15 ? "High Originality" : "Moderate Overlap",
          web_checked: false,
          matched_sources: [],
          flagged_passages: [],
          status_note: "Source-vs-Output paraphrase overlap checked automatically. Click 'Plagiarism' for live web source scan.",
        });
      }
      document.querySelector('.humanizer-subtab[data-hm-tab="output"]')?.click();

      const wm = data.watermark_stats?.total_removed || 0;
      const hist = Array.isArray(data.pass_history)
        ? data.pass_history.map((h) => `${h.stage}: ${h.ai_score}%`).join(" → ")
        : "";
      const notes = [`Engine: ${data.engine_used}`];
      if (hist) notes.push(hist);
      if (data.grammar_summary) notes.push(`Grammar: ${data.grammar_summary.grammar_score}%`);
      if (data.paraphrase_originality) notes.push(`Originality vs Source: ${data.paraphrase_originality.originality_score}%`);
      if (wm > 0) notes.push(`Scrubbed ${wm} hidden watermark(s)`);
      if (data.fallback_note) notes.push(data.fallback_note);
      if (noteBar) noteBar.textContent = notes.join(" · ");
      if (statusEl) statusEl.textContent = `Complete (${beforeProb}% → ${data.after?.ai_probability}% AI)`;
    } catch (err) {
      const msg = err?.name === "AbortError"
        ? "Request timed out after 180s. Try shorter paragraphs or Deterministic mode."
        : (err?.message || "Unknown error");
      if (statusEl) statusEl.textContent = "Error";
      if (noteBar) noteBar.textContent = `Error: ${msg}`;
      showToast(`Humanization failed: ${msg}`, "error");
    } finally {
      tickTimer.stop();
      clearTimeout(timeoutId);
      outputEl.setAttribute("placeholder", origOutputPlaceholder);
      setHumanizerBusy(false);
    }
  };

  btnDetect?.addEventListener("click", () => runDetect());
  btnGrammar?.addEventListener("click", () => runGrammarCheck());
  btnPlagiarism?.addEventListener("click", () => runPlagiarismCheck());
  btnHumanize?.addEventListener("click", () => runHumanize());
  btnExportTxt?.addEventListener("click", () => {
    const out = outputEl.value || inputEl.value;
    if (!out.trim()) {
      showToast("No text to export yet.", "info");
      return;
    }
    const blob = new Blob([out], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "hugur_humanized_output.txt";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  });
  btnRedetect?.addEventListener("click", () => {
    const out = outputEl.value.trim();
    if (!out) {
      showToast("Humanize text first before re-detecting.", "info");
      return;
    }
    runDetect(out);
  });
  document.getElementById("btn-humanizer-copy")?.addEventListener("click", async () => {
    const out = outputEl.value;
    if (!out) return;
    try {
      await navigator.clipboard.writeText(out);
      showToast("Humanized text copied to clipboard.", "success", "Copied");
    } catch (_e) {
      outputEl.select();
      document.execCommand("copy");
      showToast("Copied to clipboard.", "success", "Copied");
    }
  });
  document.getElementById("btn-humanizer-clear")?.addEventListener("click", () => {
    inputEl.value = "";
    outputEl.value = "";
    updateInputCounts();
    if (noteBar) noteBar.textContent = "";
    if (statusEl) statusEl.textContent = "Ready";
    if (loadedFilePill) {
      loadedFilePill.classList.add("hidden");
      loadedFilePill.innerHTML = "";
    }
    if (grammarBox) grammarBox.innerHTML = `<div class="text-muted text-sm">Run <strong>Grammar</strong> or <strong>Humanize Text</strong> to inspect subject-verb concord, articles, mechanics, and 1-click auto-fixes.</div>`;
    if (plagiarismBox) plagiarismBox.innerHTML = `<div class="text-muted text-sm">Run <strong>Plagiarism</strong> or <strong>Humanize Text</strong> to check n-gram originality, paraphrase distance against source, and live web matches.</div>`;
    document.getElementById("hm-verdict-banner")?.classList.add("hidden");
    document.getElementById("hm-source-risk-pill")?.classList.add("hidden");
    document.getElementById("hm-output-risk-pill")?.classList.add("hidden");
    document.getElementById("hm-stat-ai-delta")?.classList.add("hidden");
    applyRiskClasses(document.getElementById("hm-stat-ai-card"), null);
    applyRiskClasses(document.getElementById("hm-stat-fidelity-card"), null);
    applyRiskClasses(document.getElementById("hm-source-card"), null);
    applyRiskClasses(document.getElementById("hm-output-card"), null);
    const aiScoreEl = document.getElementById("hm-stat-ai-score");
    if (aiScoreEl) aiScoreEl.textContent = "--%";
    const fidelityEl = document.getElementById("hm-stat-fidelity");
    if (fidelityEl) fidelityEl.textContent = "--%";
    const verdictEl = document.getElementById("hm-stat-verdict");
    if (verdictEl) verdictEl.textContent = "Run Detect or Humanize";
  });
  document.getElementById("btn-humanizer-load-sample")?.addEventListener("click", () => {
    inputEl.value =
      "It is worth noting that modern neural architectures are not just statistical predictors, but a pivotal cornerstone in today's ever-evolving technological landscape. Moreover, these robust and seamless systems leverage multifaceted embeddings to bolster accuracy by 34.5% across 12 benchmarks (Smith et al., 2025) — underscoring a groundbreaking paradigm shift. Furthermore, researchers must delve into intricate trade-offs in order to foster transparent, reliable, and scalable deployments. Ultimately, this serves as a testament to how thoughtful engineering shapes the future.";
    updateInputCounts();
  });
}

let _detectedPlatformOs = "unknown";

function applyPlatformOsCopy(platformOs) {
  const norm = String(platformOs || "").trim().toLowerCase();
  if (norm) _detectedPlatformOs = norm;
  const isWin = _detectedPlatformOs === "windows";
  const vramLabel = document.getElementById("doc-vram-label");
  if (vramLabel) {
    vramLabel.textContent = isWin ? "GPU VRAM & WDDM Headroom:" : "GPU VRAM Headroom:";
  }
}

async function loadSystemCapabilities() {
  try {
    const res = await fetch(`${API_BASE}/api/system/capabilities`);
    if (!res.ok) return null;
    const caps = await res.json();
    window.__HUGUR_CAPABILITIES__ = caps;
    applySystemCapabilitiesToUI(caps);
    return caps;
  } catch (err) {
    console.warn("Could not load system capabilities:", err);
    return null;
  }
}

function applySystemCapabilitiesToUI(caps) {
  if (!caps || typeof caps !== "object") return;
  const isWin = caps.os_family === "windows";
  const de = caps.desktop_environment || (isWin ? "Windows" : "Linux");
  const traySupported = caps.tray_supported !== false;
  const notifSupported = caps.notifications_available !== false;

  const titleEl = document.getElementById("lifecycle-card-title");
  if (titleEl) {
    titleEl.textContent = isWin
      ? "Application Lifecycle & Background Task Tray"
      : "Application Lifecycle & System Tray";
  }

  const descEl = document.getElementById("lifecycle-card-desc");
  if (descEl) {
    descEl.textContent = isWin
      ? "Configure whether closing the window keeps HUGUR Studio running in the background (Windows Task Tray) or terminates the app completely."
      : `Configure whether closing the window keeps HUGUR Studio running in the background (${de} System Tray) or terminates the app completely.`;
  }

  const trayHintEl = document.getElementById("lifecycle-tray-hint");
  if (trayHintEl) {
    trayHintEl.textContent = isWin
      ? "When set to Run in Background, clicking [X] minimizes HUGUR Studio to the Windows Taskbar Notification Area (System Tray). Cowork multi-agent teams, thinking, and background chat tasks continue running uninterrupted without consuming high CPU."
      : `When set to Run in Background, clicking [X] minimizes HUGUR Studio to the ${de} StatusNotifier tray. Cowork multi-agent teams, thinking, and background chat tasks continue running uninterrupted without consuming high CPU.`;
  }

  const trayRadio = document.querySelector('input[name="setting-close-behavior"][value="tray"]');
  const exitRadio = document.querySelector('input[name="setting-close-behavior"][value="exit"]');
  const trayPill = document.getElementById("pill-close-tray");
  const trayDisabledReason = document.getElementById("lifecycle-tray-disabled-reason");

  if (trayRadio) {
    trayRadio.disabled = !traySupported;
    if (!traySupported) {
      if (trayRadio.checked && exitRadio) {
        exitRadio.checked = true;
        localStorage.setItem("pai_close_behavior", "exit");
        invokeTauri("set_close_behavior", { toTray: false });
      }
      if (trayPill) {
        trayPill.style.opacity = "0.55";
        trayPill.style.cursor = "not-allowed";
      }
      if (trayDisabledReason) {
        trayDisabledReason.textContent =
          caps.tray_reason ||
          `System tray is not available in ${de}. Closing the window will quit HUGUR Studio cleanly.`;
        trayDisabledReason.classList.remove("hidden");
      }
    } else {
      if (trayPill) {
        trayPill.style.opacity = "";
        trayPill.style.cursor = "";
      }
      if (trayDisabledReason) {
        trayDisabledReason.textContent = "";
        trayDisabledReason.classList.add("hidden");
      }
    }
  }

  const notifyLabel = document.getElementById("lifecycle-notify-label");
  const notifyCheckbox = document.getElementById("setting-notify-complete");
  const notifyReason = document.getElementById("lifecycle-notify-disabled-reason");
  if (notifyLabel) {
    notifyLabel.textContent = isWin
      ? "Show Windows Desktop Notification when a background task or Cowork sprint completes"
      : `Show ${de} Desktop Notification when a background task or Cowork sprint completes`;
  }
  if (notifyCheckbox) {
    notifyCheckbox.disabled = !notifSupported;
    if (!notifSupported) {
      notifyCheckbox.checked = false;
      if (notifyReason) {
        notifyReason.textContent = "Desktop notification daemon is not available in this session.";
        notifyReason.classList.remove("hidden");
      }
    } else if (notifyReason) {
      notifyReason.textContent = "";
      notifyReason.classList.add("hidden");
    }
  }

  const metaEl = document.getElementById("lifecycle-desktop-env-meta");
  if (metaEl && !isWin) {
    const ownMode = caps.ollama_service_ownership?.mode || "stopped";
    const portalLabel = caps.portal_available ? "XDG Portal active" : `Picker: ${caps.folder_picker_backend || "fallback"}`;
    metaEl.textContent = `Desktop: ${de} (${caps.session_type || "unknown"}) · ${portalLabel} · Ollama service: ${ownMode}`;
    metaEl.classList.remove("hidden");
  }
}

function renderInlineFitMatrix(matrixRows, deepSnap, isWinPlatform) {
  const snap = deepSnap || {};
  const tierBadge = document.getElementById("hw-compute-tier-badge");
  const tier = (snap.budget && snap.budget.compute_tier) || "BALANCED";
  if (tierBadge) {
    const spillRisk = snap.vram_spillover_risk != null ? snap.vram_spillover_risk : snap.wddm_spillover_risk;
    const spillTag = spillRisk ? (isWinPlatform ? " | WDDM SPILL" : " | VRAM SPILL") : "";
    tierBadge.textContent = `TIER: ${tier}${spillTag}`;
    tierBadge.className = "badge " + (tier === "COMPRESSED" ? "badge-unverified" : "badge-info");
  }
  const advEl = document.getElementById("hw-inline-advisory");
  if (advEl) {
    const advs = Array.isArray(snap.advisories) ? snap.advisories : [];
    if (advs.length > 0) {
      advEl.textContent = advs.join(" | ");
      advEl.classList.remove("hidden");
      advEl.classList.add("warn");
    } else {
      advEl.classList.add("hidden");
    }
  }
  const listEl = document.getElementById("hw-fit-matrix-list");
  if (!listEl) return;
  listEl.replaceChildren();
  const rows = Array.isArray(matrixRows) ? matrixRows : [];
  if (rows.length === 0) {
    const emptyMsg = document.createElement("div");
    emptyMsg.className = "hw-fit-meta";
    emptyMsg.textContent = "No local GGUF/Ollama models found for KV-cache sizing.";
    listEl.appendChild(emptyMsg);
    return;
  }
  rows.slice(0, 6).forEach((m) => {
    const row = document.createElement("div");
    row.className = "hw-fit-row";
    const top = document.createElement("div");
    top.className = "hw-fit-row-top";
    const titleEl = document.createElement("strong");
    titleEl.textContent = m.model || m.model_id || m.name || "model";
    const badgeEl = document.createElement("span");
    badgeEl.className = "badge " + (m.fit_mode === "GPU_FULL" ? "badge-verified" : m.fit_mode === "LOW_HEADROOM_WARN" ? "badge-contradicted" : "badge-unverified");
    badgeEl.textContent = m.fit_mode || "UNKNOWN";
    top.appendChild(titleEl);
    top.appendChild(badgeEl);
    const metaEl = document.createElement("div");
    metaEl.className = "hw-fit-meta";
    metaEl.textContent = `ctx=${m.recommended_ctx_size ?? "?"} · kv=${m.kv_dtype || "q8_0"} (${m.kv_cache_gb ?? "?"} GB) · layers=${m.n_gpu_layers ?? "?"} · cache_ram=${m.cache_ram_mb ?? 0} MB`;
    row.appendChild(top);
    row.appendChild(metaEl);
    listEl.appendChild(row);
  });
}

function applyDoctorHardwareTelemetry(data, options) {
  if (!data || typeof data !== "object") return;
  const opts = options || {};
  const hw = data.hardware || {};
  const deep = data.deep_hardware || {};
  const deepCpu = deep.cpu || {};
  const deepMem = deep.memory || {};
  if (data.platform_os && typeof applyPlatformOsCopy === "function") {
    applyPlatformOsCopy(data.platform_os);
  }
  const detectedOs = typeof _detectedPlatformOs !== "undefined" ? _detectedPlatformOs : "";
  const isWinPlatform =
    detectedOs === "windows" ||
    String(data.platform_os || "").toLowerCase() === "windows" ||
    String(deep.os_backend || "").toLowerCase() === "win32";

  const elPlatform = document.getElementById("doc-platform");
  const platformText = hw.os || data.platform || deep.os || (typeof window !== "undefined" && window.__HUGUR_CAPABILITIES__?.os_family);
  if (elPlatform && (platformText || data.hardware)) {
    elPlatform.textContent = platformText || "Unknown OS";
  }

  const elCpu = document.getElementById("doc-cpu");
  if (elCpu) {
    const cpuName = hw.cpu || deepCpu.name;
    const isaOn = Object.keys(deepCpu.isa || {}).filter((k) => deepCpu.isa[k]).join(",");
    elCpu.textContent = cpuName
      ? `${cpuName} (${deepCpu.physical_cores || hw.cores || "?"}C/${deepCpu.logical_cores || hw.threads || "?"}T${isaOn ? ", " + isaOn.toUpperCase() : ""})`
      : "Multi-Core CPU";
  }

  const elGpu = document.getElementById("doc-gpu");
  if (elGpu) {
    if (Array.isArray(hw.gpus) && hw.gpus.length > 0) {
      elGpu.textContent = hw.gpus.join(", ");
    } else if (deep.gpu && Array.isArray(deep.gpu.gpus) && deep.gpu.gpus.length > 0) {
      elGpu.textContent = deep.gpu.gpus
        .map((g) => (g.vram_total_mb ? `${g.name || "Graphics Adapter"} (${(g.vram_total_mb / 1024).toFixed(1)} GB VRAM)` : g.name || "Graphics Adapter"))
        .join(", ");
    } else if (data.hardware) {
      elGpu.textContent = "Graphics Controller";
    }
  }

  const elRam = document.getElementById("doc-ram");
  const ramObj = data.ram || (deepMem.total_phys_mb != null
    ? {
        total_gb: Math.round((deepMem.total_phys_mb / 1024) * 100) / 100,
        available_gb: deepMem.avail_phys_mb != null ? Math.round((deepMem.avail_phys_mb / 1024) * 100) / 100 : null,
        commit_pct: deepMem.commit_pct,
      }
    : {});
  if (elRam) {
    const avGb = ramObj.available_gb != null ? `${ramObj.available_gb} GB Free` : "";
    const comPct = ramObj.commit_pct != null ? ` | Commit ${ramObj.commit_pct}%` : "";
    const totalGb = hw.ram_total_gb || ramObj.total_gb;
    if (totalGb) {
      elRam.textContent = `${totalGb} GB Total (${avGb}${comPct})`;
    } else if (data.ram || data.hardware) {
      elRam.textContent = "16 GB";
    }
  }

  const elVram = document.getElementById("doc-vram");
  if (elVram && deep.gpu) {
    const gpus = (deep.gpu && deep.gpu.gpus) || [];
    const g0 = gpus[0] || {};
    if (g0.vram_free_mb != null && g0.vram_total_mb != null) {
      const tempStr = g0.temp_c != null ? `, ${g0.temp_c}°C` : "";
      const spillRisk = deep.vram_spillover_risk != null ? deep.vram_spillover_risk : deep.wddm_spillover_risk;
      const spill = spillRisk ? (isWinPlatform ? " [WDDM Spill Risk]" : " [VRAM Spill Risk]") : "";
      elVram.textContent = `${g0.vram_free_mb} / ${g0.vram_total_mb} MB Free${tempStr}${spill}`;
    } else {
      elVram.textContent = g0.name ? `${g0.name} (Shared/Vulkan)` : "Shared Graphics";
    }
  }

  const inlineProfSel = document.getElementById("setting-hw-profile");
  if (inlineProfSel && !opts.keepProfile && data.profile) {
    inlineProfSel.value = data.profile;
    if (typeof _activeHwProfile !== "undefined") {
      _activeHwProfile = data.profile;
      _hwProfileInitialized = true;
    }
    if (typeof syncHardwareProfileSelects === "function") {
      syncHardwareProfileSelects(data.profile);
    }
  }

  if (Array.isArray(data.fit_matrix)) {
    if (typeof applyFitMatrixRows === "function") {
      applyFitMatrixRows(data.fit_matrix);
    }
    renderInlineFitMatrix(data.fit_matrix, deep, isWinPlatform);
  }

  const elStorage = document.getElementById("doc-storage");
  const storageObj = hw.storage || deep.storage;
  if (elStorage) {
    if (storageObj && storageObj.free_gb != null && storageObj.total_gb != null) {
      elStorage.textContent = `${storageObj.free_gb} GB Free / ${storageObj.total_gb} GB Total (${storageObj.drive})`;
    } else if (data.hardware) {
      elStorage.textContent = "Disk Storage Ready";
    }
  }

  const elModel = document.getElementById("doc-model");
  if (elModel && (data.active_model || data.hardware)) {
    elModel.textContent = data.active_model || (typeof activeModel !== "undefined" ? activeModel : "");
  }

  const elPython = document.getElementById("doc-python");
  if (elPython && (data.python_version || data.hardware)) {
    elPython.textContent = data.python_version || "3.14";
  }
}

if (typeof window !== "undefined") {
  window.applyDoctorHardwareTelemetry = applyDoctorHardwareTelemetry;
}

async function loadDoctorTelemetry(opts) {
  try {
    const freshParam = opts && opts.fresh ? "&fresh=1" : "";
    const res = await fetch(`${API_BASE}/api/doctor?include_fit_matrix=1${freshParam}`);
    const data = await res.json();
    const deep = data.deep_hardware || {};
    applyDoctorHardwareTelemetry(data);

    refreshRuntimeDiagnosticsSummary();

    const btnOpenHw = document.getElementById("btn-open-hw-inspector");
    if (btnOpenHw && !btnOpenHw._boundHw) {
      btnOpenHw._boundHw = true;
      btnOpenHw.addEventListener("click", async () => {
        window.__HUGUR_API_BASE__ = API_BASE;
        if (window.HugurMcpAppHost && typeof window.HugurMcpAppHost.openPane === "function") {
          try {
            const profSelEl = document.getElementById("setting-hw-profile");
            const activeProf = (profSelEl && profSelEl.value) || "auto_balanced";
            const deepRes = await fetch(
              `${API_BASE}/api/hardware/deep_status?include_fit_matrix=1&profile=${encodeURIComponent(activeProf)}`
            );
            const deepData = await deepRes.json();
            applyDoctorHardwareTelemetry(deepData);
            const payload = {
              ...(deepData.deep_hardware || deep || {}),
              profile: deepData.profile || activeProf,
              sidecar_slots: (deepData.sidecar_telemetry && deepData.sidecar_telemetry.slots) || [],
              fit_matrix: deepData.fit_matrix || [],
            };
            await window.HugurMcpAppHost.openPane("ui://hugur/hardware-resource-inspector", payload);
          } catch (err) {
            showToast(`Hardware Inspector error: ${err.message}`, "error");
          }
        }
      });
    }

    const inlineProfSel = document.getElementById("setting-hw-profile");
    const refreshInlineMatrix = async (profOverride) => {
      try {
        const prof =
          profOverride ||
          (inlineProfSel && inlineProfSel.value) ||
          (typeof _activeHwProfile !== "undefined" ? _activeHwProfile : "") ||
          "auto_balanced";
        const dRes = await fetch(
          `${API_BASE}/api/hardware/deep_status?include_fit_matrix=1&profile=${encodeURIComponent(prof)}`
        );
        const dJson = await dRes.json();
        const resolvedProf = profOverride || dJson.profile || prof;
        if (typeof _activeHwProfile !== "undefined") {
          _activeHwProfile = resolvedProf;
          _hwProfileInitialized = true;
        }
        if (typeof syncHardwareProfileSelects === "function") {
          syncHardwareProfileSelects(resolvedProf);
        }
        applyDoctorHardwareTelemetry(dJson, { keepProfile: Boolean(profOverride) });
      } catch (_) {}
    };
    window.__refreshSettingsInlineMatrix = refreshInlineMatrix;

    if (inlineProfSel && !inlineProfSel._boundHwProf) {
      inlineProfSel._boundHwProf = true;
      inlineProfSel.addEventListener("change", async () => {
        await applyHardwareResourceProfile(inlineProfSel.value, "settings");
      });
    }

    const btnReclaimInline = document.getElementById("btn-reclaim-hw-mem");
    if (btnReclaimInline && !btnReclaimInline._boundReclaim) {
      btnReclaimInline._boundReclaim = true;
      btnReclaimInline.addEventListener("click", async () => {
        await runSharedMemoryOptimization({
          triggerBtn: btnReclaimInline,
          idleLabel: "Reclaim Idle VRAM / RAM",
          busyLabel: "Reclaiming...",
          refreshSettings: true,
        });
      });
    }
  } catch (err) {
    console.error("Telemetry error:", err);
  }
}

const WEATHER_SVGS = {
  clear_day: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="12" cy="12" r="5" fill="#F59E0B"/>
    <path d="M12 2v2.5M12 19.5V22M4.93 4.93l1.77 1.77M17.3 17.3l1.77 1.77M2 12h2.5M19.5 12H22M6.7 17.3l-1.77 1.77M19.07 4.93l-1.77 1.77" stroke="#FBBF24" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  clear_night: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" fill="#FBBF24" stroke="#F59E0B" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="19" cy="4" r="1" fill="#38BDF8"/>
    <circle cx="16" cy="7" r="0.75" fill="#38BDF8"/>
  </svg>`,
  partly_cloudy_day: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="8.5" cy="8.5" r="4" fill="#F59E0B"/>
    <path d="M8.5 2.5v1.5M4.6 4.6l1.1 1.1M2.5 8.5H4M12.4 4.6l-1.1 1.1" stroke="#FBBF24" stroke-width="1.5" stroke-linecap="round"/>
    <path d="M6 17.5A4.5 4.5 0 0 1 10.5 13H11a4.8 4.8 0 0 1 9.4 1.2 3.2 3.2 0 0 1-1.4 6.3H6a4.5 4.5 0 0 1 0-9z" fill="#38BDF8" fill-opacity="0.9" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
  </svg>`,
  partly_cloudy_night: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M12 3a5 5 0 0 0 5 5 5 5 0 0 0 1.2-.15A6 6 0 0 1 11 11a6 6 0 0 1 1-8z" fill="#FBBF24" stroke="#F59E0B" stroke-width="0.8"/>
    <path d="M6 17.5A4.5 4.5 0 0 1 10.5 13H11a4.8 4.8 0 0 1 9.4 1.2 3.2 3.2 0 0 1-1.4 6.3H6a4.5 4.5 0 0 1 0-9z" fill="#38BDF8" fill-opacity="0.85" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
  </svg>`,
  clear: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="12" cy="12" r="5" fill="#F59E0B"/>
    <path d="M12 2v2.5M12 19.5V22M4.93 4.93l1.77 1.77M17.3 17.3l1.77 1.77M2 12h2.5M19.5 12H22M6.7 17.3l-1.77 1.77M19.07 4.93l-1.77 1.77" stroke="#FBBF24" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  partly_cloudy: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <circle cx="8.5" cy="8.5" r="4" fill="#F59E0B"/>
    <path d="M8.5 2.5v1.5M4.6 4.6l1.1 1.1M2.5 8.5H4M12.4 4.6l-1.1 1.1" stroke="#FBBF24" stroke-width="1.5" stroke-linecap="round"/>
    <path d="M6 17.5A4.5 4.5 0 0 1 10.5 13H11a4.8 4.8 0 0 1 9.4 1.2 3.2 3.2 0 0 1-1.4 6.3H6a4.5 4.5 0 0 1 0-9z" fill="#38BDF8" fill-opacity="0.9" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
  </svg>`,
  cloudy: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 17a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 9.5a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#94A3B8" stroke="#64748B" stroke-width="1.5" stroke-linejoin="round"/>
  </svg>`,
  rain: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 13.5a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 6a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#64748B" stroke="#475569" stroke-width="1.2" stroke-linejoin="round"/>
    <path d="M8 16.5l-1.2 3.5M12 16.5l-1.2 3.5M16 16.5l-1.2 3.5" stroke="#0284C7" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  showers: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 13.5a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 6a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#38BDF8" fill-opacity="0.8" stroke="#0284C7" stroke-width="1.2" stroke-linejoin="round"/>
    <path d="M7.5 16.5l-1 3M11.5 16.5l-1 3M15.5 16.5l-1 3" stroke="#38BDF8" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
  thunderstorm: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M5.5 12.5a3.5 3.5 0 0 1-.3-7A5 5 0 0 1 15 5a4 4 0 0 1 3.5 4.5 3.5 3.5 0 0 1-3 3z" fill="#475569" stroke="#334155" stroke-width="1.2" stroke-linejoin="round"/>
    <path d="M11.5 11l-2 4h3l-1.5 5 4.5-6h-3l1.5-3z" fill="#F59E0B" stroke="#FBBF24" stroke-width="0.8" stroke-linejoin="round"/>
  </svg>`,
  fog: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" class="weather-svg" xmlns="http://www.w3.org/2000/svg">
    <path d="M4 8h16M3 12h18M5 16h14" stroke="#94A3B8" stroke-width="2" stroke-linecap="round"/>
  </svg>`,
};

// Weather telemetry is strictly on-demand via /weather [city] in Chat (no startup polling).

let preflightPollTimer = null;
let preflightDismissed = false;
let preflightPollInFlight = false;
let preflightRequestInFlight = null;

function fetchSystemPreflight() {
  if (!preflightRequestInFlight) {
    preflightRequestInFlight = fetch(`${API_BASE}/api/system/preflight`)
      .then((res) => res.json())
      .finally(() => {
        preflightRequestInFlight = null;
      });
  }
  return preflightRequestInFlight;
}

function stopPreflightPolling() {
  if (preflightPollTimer !== null) {
    clearTimeout(preflightPollTimer);
    preflightPollTimer = null;
  }
}

function dismissPreflightModal() {
  preflightDismissed = true;
  stopPreflightPolling();
  if (preflightModal) {
    preflightModal.classList.add("hidden");
  }
}

function startPreflightPolling() {
  if (preflightPollTimer !== null || preflightDismissed || isAppWindowHidden()) return;

  const tickPreflight = async () => {
    preflightPollTimer = null;
    if (preflightDismissed || isAppWindowHidden() || !preflightModal || preflightModal.classList.contains("hidden")) {
      stopPreflightPolling();
      return;
    }
    if (preflightPollInFlight) return;
    preflightPollInFlight = true;
    let shouldContinue = true;
    try {
      const data = await fetchSystemPreflight();
      if (preflightDismissed || !preflightModal || preflightModal.classList.contains("hidden")) {
        shouldContinue = false;
        return;
      }
      if (data && data.success) {
        showPreflightModal(data);
        if (data.ollama && data.ollama.running) {
          shouldContinue = false;
        }
      }
    } catch (_) {
    } finally {
      preflightPollInFlight = false;
      if (shouldContinue && !preflightDismissed && !isAppWindowHidden() && preflightModal && !preflightModal.classList.contains("hidden")) {
        preflightPollTimer = setTimeout(tickPreflight, 1500);
      }
    }
  };

  preflightPollTimer = setTimeout(tickPreflight, 1500);
}

registerVisibilityListener((hidden) => {
  if (hidden) {
    stopPreflightPolling();
  } else if (!preflightDismissed && preflightModal && !preflightModal.classList.contains("hidden")) {
    startPreflightPolling();
  }
});

// 10. Startup Preflight Check
async function checkStartupPreflight(deferModal = false) {
  try {
    const data = await fetchSystemPreflight();
    if (data.success && data.models) {
      if (!deferModal && !preflightDismissed && (!data.ready || (data.ollama && !data.ollama.running))) {
        showPreflightModal(data);
      }
      availableModels = data.models.installed || [];
      renderInstalledModels(availableModels);
      populateModelSelectors(availableModels);
      renderRecommendedModels(data.models.recommended || []);
      updateAttachmentCapabilities();
      if (data.models.storage) {
        const freeDisplay = document.getElementById("storage-free-display");
        if (freeDisplay) {
          freeDisplay.textContent = `${data.models.storage.free_gb} GB Free (${data.models.storage.drive})`;
        }
      }
    }
    return data;
  } catch (err) {
    console.warn("Preflight check warning:", err);
    return null;
  }
}

function showPreflightModal(data) {
  if (preflightDismissed) return;
  preflightStatusItems.innerHTML = "";

  const pyItem = document.createElement("div");
  pyItem.className = "preflight-item";
  pyItem.innerHTML = `
    <div class="preflight-item-info">
      <span class="preflight-item-title">Python Runtime</span>
      <span class="preflight-item-detail">v${data.python.version}</span>
    </div>
    <span class="preflight-badge healthy">Ready</span>
  `;
  preflightStatusItems.appendChild(pyItem);

  const olItem = document.createElement("div");
  olItem.className = "preflight-item";
  const olHealthy = data.ollama.running;
  olItem.innerHTML = `
    <div class="preflight-item-info">
      <span class="preflight-item-title">Ollama Local Engine</span>
      <span class="preflight-item-detail">${olHealthy ? "127.0.0.1:11434 Active" : (data.ollama.installed ? "Service Starting... (Checking localhost:11434)" : "Not Installed")}</span>
    </div>
    <span class="preflight-badge ${olHealthy ? 'healthy' : (data.ollama.installed ? 'warning' : 'error')}">
      ${olHealthy ? 'Online' : (data.ollama.installed ? 'Standby' : 'Missing')}
    </span>
  `;
  preflightStatusItems.appendChild(olItem);

  if (data.hardware) {
    const hwItem = document.createElement("div");
    hwItem.className = "preflight-item";
    const gpuName = data.hardware.gpus && data.hardware.gpus.length ? data.hardware.gpus[0] : "Graphics Adapter";
    hwItem.innerHTML = `
      <div class="preflight-item-info">
        <span class="preflight-item-title">System & Hardware</span>
        <span class="preflight-item-detail">${escapeHtml(data.hardware.cpu || 'CPU')} &bull; ${escapeHtml(gpuName)} &bull; ${data.hardware.ram_total_gb || 16} GB RAM</span>
      </div>
      <span class="preflight-badge healthy">Detected</span>
    `;
    preflightStatusItems.appendChild(hwItem);
  }

  const mdItem = document.createElement("div");
  mdItem.className = "preflight-item";
  const mdCount = data.models.count || 0;
  mdItem.innerHTML = `
    <div class="preflight-item-info">
      <span class="preflight-item-title">Local AI Models</span>
      <span class="preflight-item-detail">${mdCount} model${mdCount === 1 ? '' : 's'} installed</span>
    </div>
    <span class="preflight-badge ${mdCount > 0 ? 'healthy' : 'warning'}">
      ${mdCount > 0 ? `${mdCount} Available` : 'None Downloaded'}
    </span>
  `;
  preflightStatusItems.appendChild(mdItem);

  if (!data.ollama.installed) {
    preflightActionBox.classList.remove("hidden");
    preflightActionText.textContent = "Ollama is required to run local AI models privately on your device.";
    preflightActionButtons.innerHTML = `
      <a href="https://ollama.com/download/windows" target="_blank" class="btn btn-primary btn-sm">
        ${SVG_ICONS.globe} Download Ollama for Windows
      </a>
    `;
    stopPreflightPolling();
  } else if (!olHealthy) {
    // Ollama is installed but starting/standby: poll automatically and provide manual start trigger
    preflightActionBox.classList.remove("hidden");
    preflightActionText.textContent = "Connecting to Ollama local daemon on 127.0.0.1:11434...";
    preflightActionButtons.innerHTML = `
      <button type="button" class="btn btn-primary btn-sm" id="btn-preflight-boot-ollama">
        ${SVG_ICONS.cpu} Start Ollama Engine Now
      </button>
    `;
    document.getElementById("btn-preflight-boot-ollama")?.addEventListener("click", async () => {
      const btn = document.getElementById("btn-preflight-boot-ollama");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner-inline"></span> Starting Ollama...`;
      }
      try {
        const res = await fetch(`${API_BASE}/api/system/preflight`);
        const updated = await res.json();
        if (updated.success) showPreflightModal(updated);
      } catch (_) {}
    });
    startPreflightPolling();
  } else if (mdCount === 0) {
    preflightActionBox.classList.remove("hidden");
    preflightActionText.textContent = "No local models are currently installed. We recommend installing Meta Llama 3.2 3B (2.0 GB) for fast, lightweight local reasoning.";
    preflightActionButtons.innerHTML = `
      <button type="button" class="btn btn-primary btn-sm" id="btn-preflight-pull-llama">
        ${SVG_ICONS.cpu} Download llama3.2:3b (Recommended)
      </button>
    `;
    document.getElementById("btn-preflight-pull-llama")?.addEventListener("click", () => {
      dismissPreflightModal();
      switchTab("models");
      pullModel("llama3.2:3b");
    });
    stopPreflightPolling();
  } else {
    preflightActionBox.classList.add("hidden");
    stopPreflightPolling();
  }

  if (btnDismissPreflight) {
    if (olHealthy) {
      btnDismissPreflight.textContent = "Launch HUGUR Studio";
      btnDismissPreflight.className = "btn btn-primary";
    } else {
      btnDismissPreflight.textContent = "Launch Anyway";
      btnDismissPreflight.className = "btn btn-secondary";
    }
  }

  if (!preflightDismissed) {
    preflightModal.classList.remove("hidden");
  }
}

btnClosePreflight.addEventListener("click", dismissPreflightModal);
btnDismissPreflight.addEventListener("click", dismissPreflightModal);

let currentColorMode = "dark"; // "dark" | "light" | "auto"

function setColorMode(mode, save = true) {
  currentColorMode = mode;
  let effectiveMode = mode;
  if (mode === "auto") {
    effectiveMode = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }

  const themeMeta = document.querySelector('meta[name="theme-color"]');
  if (effectiveMode === "light") {
    document.documentElement.setAttribute("data-theme", "light");
    document.body.classList.remove("dark-theme");
    document.body.classList.add("light-theme");
    if (themeMeta) themeMeta.setAttribute("content", "#ffffff");
    const iconMoon = document.querySelector(".theme-icon.icon-moon");
    const iconSun = document.querySelector(".theme-icon.icon-sun");
    const text = document.getElementById("theme-mode-text");
    if (iconMoon) iconMoon.classList.add("hidden");
    if (iconSun) iconSun.classList.remove("hidden");
    if (text) text.textContent = "Light";
  } else {
    document.documentElement.setAttribute("data-theme", "dark");
    document.body.classList.remove("light-theme");
    document.body.classList.add("dark-theme");
    if (themeMeta) themeMeta.setAttribute("content", "#000000");
    const iconMoon = document.querySelector(".theme-icon.icon-moon");
    const iconSun = document.querySelector(".theme-icon.icon-sun");
    const text = document.getElementById("theme-mode-text");
    if (iconMoon) iconMoon.classList.remove("hidden");
    if (iconSun) iconSun.classList.add("hidden");
    if (text) text.textContent = "Dark";
  }

  const radio = document.querySelector(`input[name="setting-color-mode"][value="${mode}"]`);
  if (radio) radio.checked = true;

  invokeTauri("set_window_theme", { dark: effectiveMode !== "light" });

  if (save) {
    localStorage.setItem("pai_color_mode", mode);
  }
}

let currentMotionMode = "auto"; // "auto" | "reduce" | "full"

function setMotionMode(mode, save = true) {
  const normalized = (mode === "reduce" || mode === "full" || mode === "auto") ? mode : "auto";
  currentMotionMode = normalized;
  let reduced = false;
  if (normalized === "reduce") {
    reduced = true;
  } else if (normalized === "auto") {
    reduced = Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  document.documentElement.setAttribute("data-reduced-motion", reduced ? "true" : "false");

  const radio = document.querySelector(`input[name="setting-motion-mode"][value="${normalized}"]`);
  if (radio) radio.checked = true;

  if (save) {
    localStorage.setItem("pai_reduced_motion", normalized);
  }
}

// 11. Settings & Appearance View
function setupSettings() {
  const btnThemeModeToggle = document.getElementById("btn-theme-mode-toggle");
  if (btnThemeModeToggle && !btnThemeModeToggle._themeWired) {
    btnThemeModeToggle._themeWired = true;
    btnThemeModeToggle.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const isCurrentlyLight = document.documentElement.getAttribute("data-theme") === "light" || document.body.classList.contains("light-theme");
      const nextMode = isCurrentlyLight ? "dark" : "light";
      setColorMode(nextMode);
      showToast(`Switched to ${nextMode.toUpperCase()} mode workstation`, "info", "Color Mode Changed");
    });
  }

  document.querySelectorAll('input[name="setting-color-mode"]').forEach((r) => {
    r.addEventListener("change", (e) => {
      setColorMode(e.target.value);
      showToast(`Color mode set to ${e.target.value.toUpperCase()}`, "info");
    });
  });

  document.querySelectorAll('input[name="setting-motion-mode"]').forEach((r) => {
    r.addEventListener("change", (e) => {
      setMotionMode(e.target.value);
      const labels = { auto: "Follow System OS", reduce: "Reduced Motion", full: "Full Motion" };
      showToast(`Motion preference set to ${labels[e.target.value] || e.target.value}`, "info");
    });
  });

  try {
    window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", (e) => {
      if (currentColorMode === "auto") {
        setColorMode("auto", false);
      }
    });
  } catch (_) {}

  try {
    window.matchMedia("(prefers-reduced-motion: reduce)").addEventListener("change", () => {
      if (currentMotionMode === "auto") {
        setMotionMode("auto", false);
      }
    });
  } catch (_) {}

  btnResetSettings?.addEventListener("click", () => {
    if (settingFontFamily) settingFontFamily.value = "jetbrains";
    if (settingFontSize) settingFontSize.value = "13px";
    setColorMode("dark");
    setMotionMode("auto");
    applySettings({ font: "jetbrains", size: "13px" });
    localStorage.removeItem("pai_settings");
    localStorage.removeItem("pai_color_mode");
    localStorage.removeItem("pai_reduced_motion");
    showToast("Settings reset to defaults", "info");
  });

  btnSaveSettings?.addEventListener("click", () => {
    const font = settingFontFamily ? settingFontFamily.value : "jetbrains";
    const size = settingFontSize ? settingFontSize.value : "13px";
    const colorMode = document.querySelector('input[name="setting-color-mode"]:checked')?.value || currentColorMode;
    const motionMode = document.querySelector('input[name="setting-motion-mode"]:checked')?.value || currentMotionMode;
    const closeBehavior = document.querySelector('input[name="setting-close-behavior"]:checked')?.value || "tray";
    const notifyComplete = document.getElementById("setting-notify-complete") ? document.getElementById("setting-notify-complete").checked : true;

    setColorMode(colorMode);
    setMotionMode(motionMode);
    applySettings({ font, size });
    localStorage.setItem("pai_settings", JSON.stringify({ font, size }));
    localStorage.setItem("pai_close_behavior", closeBehavior);
    localStorage.setItem("pai_notify_complete", notifyComplete ? "true" : "false");
    invokeTauri("set_close_behavior", { toTray: closeBehavior === "tray" });
    showToast("Settings and background lifecycle options updated!", "success", "Settings Saved");
  });

  // Real-time listener on close behavior radio buttons
  document.querySelectorAll('input[name="setting-close-behavior"]').forEach(radio => {
    radio.addEventListener("change", (e) => {
      const val = e.target.value;
      localStorage.setItem("pai_close_behavior", val);
      invokeTauri("set_close_behavior", { toTray: val === "tray" });
      if (val === "tray") {
        showToast("Window will minimize to System Tray on close", "info", "Background Execution");
      } else {
        showToast("Window will quit HUGUR Studio completely on close", "info", "Exit Mode");
      }
    });
  });

  document.getElementById("btn-refresh-diagnostics")?.addEventListener("click", () => {
    loadDoctorTelemetry({ fresh: true });
    showToast("System diagnostics refreshed!", "info");
  });

  // Labs & Optional Modules opt-in toggles (off by default in localStorage)
  const applyLabsVisibility = () => {
    const hmOn = isLabEnabled("humanizer");
    const ftOn = isLabEnabled("finetune");

    const chkHm = document.getElementById("setting-lab-humanizer");
    const chkFt = document.getElementById("setting-lab-finetune");
    const btnHm = document.getElementById("btn-launch-lab-humanizer");
    const btnFt = document.getElementById("btn-launch-lab-finetune");
    const ftCard = document.getElementById("finetune-lab-card");

    if (chkHm) chkHm.checked = hmOn;
    if (chkFt) chkFt.checked = ftOn;
    if (btnHm) btnHm.classList.toggle("hidden", !hmOn);
    if (btnFt) btnFt.classList.toggle("hidden", !ftOn);
    if (ftCard) ftCard.classList.toggle("hidden", !ftOn);
  };

  applyLabsVisibility();

  document.getElementById("setting-lab-humanizer")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target.checked);
    localStorage.setItem("hugur_lab_humanizer", enabled ? "true" : "false");
    applyLabsVisibility();
    showToast(
      enabled ? "Humanizer & AI Detector enabled. Click 'Open Humanizer' to launch." : "Humanizer & AI Detector disabled.",
      "info",
      "Labs Module"
    );
  });

  document.getElementById("setting-lab-finetune")?.addEventListener("change", (e) => {
    const enabled = Boolean(e.target.checked);
    localStorage.setItem("hugur_lab_finetune", enabled ? "true" : "false");
    applyLabsVisibility();
    if (enabled && typeof window._refreshFineTuneStatus === "function") {
      window._refreshFineTuneStatus();
    }
    showToast(
      enabled ? "Local Fine-Tune Lab enabled in Model Manager." : "Local Fine-Tune Lab hidden from Model Manager.",
      "info",
      "Labs Module"
    );
  });

  document.getElementById("btn-launch-lab-humanizer")?.addEventListener("click", () => {
    switchTab("humanizer");
  });

  document.getElementById("btn-launch-lab-finetune")?.addEventListener("click", () => {
    switchTab("models");
    setTimeout(() => {
      document.getElementById("finetune-lab-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 80);
  });

  document.getElementById("btn-view-live-logs")?.addEventListener("click", () => {
    openDeveloperLogDrawer();
  });

  document.getElementById("btn-export-diagnostics")?.addEventListener("click", () => {
    exportDiagnosticsBundle();
  });

  document.getElementById("btn-copy-diagnostics-summary")?.addEventListener("click", () => {
    copyDiagnosticsSummary();
  });

  document.getElementById("btn-report-issue")?.addEventListener("click", () => {
    openReportIssuePage();
  });
}

function applySettings(cfg) {
  // Fonts
  document.body.classList.remove("font-jetbrains", "font-fira", "font-cascadia", "font-consolas", "font-inter");
  document.body.classList.add(`font-${cfg.font || 'jetbrains'}`);

  if (cfg.size) {
    document.documentElement.style.setProperty("--font-mono-size", cfg.size);
    if (codeEditorTextarea) codeEditorTextarea.style.fontSize = cfg.size;
  }

  // Strip any legacy multi-color themes; only pure monochrome Dark/Light mode applies
  document.body.classList.remove("theme-pai-cyber", "theme-electric-cyan", "theme-neon-purple", "theme-monokai-matrix");
}

function applyStoredSettings() {
  try {
    document.body.classList.remove("theme-pai-cyber", "theme-electric-cyan", "theme-neon-purple", "theme-monokai-matrix");
    const savedColorMode = localStorage.getItem("pai_color_mode") || "dark";
    setColorMode(savedColorMode, false);

    const savedMotionMode = localStorage.getItem("pai_reduced_motion") || "auto";
    setMotionMode(savedMotionMode, false);

    const stored = localStorage.getItem("pai_settings");
    if (stored) {
      const cfg = JSON.parse(stored);
      applySettings(cfg);
      if (settingFontFamily) settingFontFamily.value = cfg.font || "jetbrains";
      if (settingFontSize) settingFontSize.value = cfg.size || "13px";
    }

    const savedCloseBehavior = localStorage.getItem("pai_close_behavior") || "tray";
    const radioClose = document.querySelector(`input[name="setting-close-behavior"][value="${savedCloseBehavior}"]`);
    if (radioClose) radioClose.checked = true;
    invokeTauri("set_close_behavior", { toTray: savedCloseBehavior === "tray" });

    const savedNotify = localStorage.getItem("pai_notify_complete") !== "false";
    const chkNotify = document.getElementById("setting-notify-complete");
    if (chkNotify) chkNotify.checked = savedNotify;
  } catch (e) {
    console.warn("Could not read stored settings:", e);
  }
}

// Server Health Heartbeat
function applyHealthStatusPayload(data) {
  if (!data || typeof data !== "object") return;
  if (data.status === "ready" || data.status === "ok") {
    if (serverStatusDot) serverStatusDot.className = "status-dot online";
    if (serverStatusText) serverStatusText.textContent = "Engine Ready";
    updateEngineHealthPopoverState("online");
  } else {
    if (serverStatusDot) serverStatusDot.className = "status-dot degraded";
    if (serverStatusText) serverStatusText.textContent = "Degraded";
    updateEngineHealthPopoverState("degraded");
  }
  if (data.version) {
    updateActiveVersionDisplay(data.version);
  }
  if (data.internet_enabled !== undefined || data.factcheck_enabled !== undefined) {
    const isOnline = data.internet_enabled !== undefined
      ? Boolean(data.internet_enabled)
      : Boolean(toggleInternet && toggleInternet.checked);
    const isFactcheck = data.factcheck_enabled !== undefined
      ? Boolean(isOnline && data.factcheck_enabled)
      : Boolean(isOnline && toggleFactcheck && toggleFactcheck.checked);
    const internetChanged = Boolean(toggleInternet && toggleInternet.checked !== isOnline);
    const factcheckChanged = Boolean(toggleFactcheck && toggleFactcheck.checked !== isFactcheck);
    if (toggleInternet) toggleInternet.checked = isOnline;
    if (toggleFactcheck) toggleFactcheck.checked = isFactcheck;
    if (internetChanged || factcheckChanged) {
      updateInternetUIState(isOnline, data.active_model, isFactcheck);
    } else {
      updateComposerPrivacyBar(isOnline, isFactcheck);
    }
  }
}

async function checkServerHealth() {
  try {
    const res = await fetch(`${API_BASE}/api/status`);
    const data = await res.json();
    applyHealthStatusPayload(data);
  } catch (err) {
    if (serverStatusDot) serverStatusDot.className = "status-dot offline";
    if (serverStatusText) serverStatusText.textContent = "Offline";
    updateEngineHealthPopoverState("offline");
  }
}

// ==========================================================================
// Engine Health Popover, Developer Log Drawer (SSE) & Diagnostics Exporter
// ==========================================================================
const HUGUR_REPORT_ISSUE_URL = "https://github.com/hirushasuhan/Project-HUGUR/issues/new";
const DEV_LOG_MAX_BUFFER = 2000;

let devLogBuffer = [];
let devLogActiveLevel = "ALL";
let devLogSearchQuery = "";
let devLogPaused = false;
let devLogDrawerOpen = false;
let devLogLastId = 0;
let devLogStreamAbort = null;
let devLogReconnectTimer = null;

function openReportIssuePage() {
  hugurOpenExternalUrl(HUGUR_REPORT_ISSUE_URL);
}

function updateEngineHealthPopoverState(state) {
  const badge = document.getElementById("popover-health-badge");
  const label = document.getElementById("popover-health-label");
  const bridgeVal = document.getElementById("popover-bridge-status");
  const norm = state === "online" || state === "degraded" || state === "offline" ? state : "offline";
  if (badge) {
    badge.className = `engine-popover-badge ${norm}`;
  }
  if (label) {
    label.textContent = norm === "online" ? "Healthy" : norm === "degraded" ? "Degraded" : "Offline";
  }
  if (bridgeVal) {
    bridgeVal.className = `engine-popover-val ${norm}`;
    bridgeVal.textContent = norm === "online" ? "Connected" : norm === "degraded" ? "Degraded" : "Disconnected";
  }
}

function formatSidecarSummary(sidecarData) {
  if (!sidecarData || typeof sidecarData !== "object") return "Unavailable";
  const availableCount = (sidecarData.llama_cpp_available ? 1 : 0) + (sidecarData.sd_cpp_available ? 1 : 0);
  const runningCount = sidecarData.llama_cpp_running ? 1 : 0;
  const ggufCount = Array.isArray(sidecarData.installed_gguf) ? sidecarData.installed_gguf.length : 0;
  const imgCount = Array.isArray(sidecarData.installed_local_image) ? sidecarData.installed_local_image.length : 0;
  if (availableCount === 0) {
    return "0/2 Installed";
  }
  if (runningCount > 0) {
    return `${runningCount}/${availableCount} Running (${ggufCount} LLM, ${imgCount} Img)`;
  }
  return `${availableCount}/2 Ready (Idle · ${ggufCount} LLM)`;
}

async function refreshRuntimeDiagnosticsSummary() {
  const docSidecarsEl = document.getElementById("doc-sidecars");
  const docTracesEl = document.getElementById("doc-traces");
  const popSidecarsEl = document.getElementById("popover-sidecar-status");

  const [sidecarRes, traceRes] = await Promise.allSettled([
    fetch(`${API_BASE}/api/system/sidecars`).then((r) => (r.ok ? r.json() : null)),
    fetch(`${API_BASE}/api/traces/recent`).then((r) => (r.ok ? r.json() : null)),
  ]);

  if (sidecarRes.status === "fulfilled" && sidecarRes.value) {
    const summary = formatSidecarSummary(sidecarRes.value);
    if (docSidecarsEl) docSidecarsEl.textContent = summary;
    if (popSidecarsEl) popSidecarsEl.textContent = summary;
  } else {
    if (docSidecarsEl) docSidecarsEl.textContent = "Unavailable";
    if (popSidecarsEl) popSidecarsEl.textContent = "Unavailable";
  }

  if (docTracesEl) {
    if (traceRes.status === "fulfilled" && traceRes.value && Array.isArray(traceRes.value.spans)) {
      const spans = traceRes.value.spans;
      if (spans.length === 0) {
        docTracesEl.textContent = "0 recent spans";
      } else {
        const latest = spans[0];
        const cap = latest.capability_id || latest.name || "span";
        const errCount = spans.filter((s) => s.status === "error" || s.ok === false).length;
        docTracesEl.textContent = `${spans.length} spans (${errCount} err · last: ${cap})`;
      }
    } else {
      docTracesEl.textContent = "Unavailable";
    }
  }
}

async function exportDiagnosticsBundle() {
  const btn = document.getElementById("btn-export-diagnostics");
  const prevText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Exporting...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/diagnostics/bundle`, { method: "GET" });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const disp = res.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="?([^"]+)"?/i);
    const filename = (match && match[1]) || `hugur-diagnostics-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.zip`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast(`Diagnostics bundle downloaded (${filename})`, "success", "Diagnostics Exported");
  } catch (err) {
    showToast(`Failed to export diagnostics bundle: ${err.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText || "Export Diagnostics Bundle";
    }
  }
}

function buildDiagnosticsPlainTextSummary(exportData) {
  const doc = (exportData && exportData.doctor) || {};
  const hw = doc.hardware || {};
  const ram = doc.ram || {};
  const sidecars = (exportData && exportData.sidecars) || {};
  const traces = Array.isArray(exportData && exportData.traces) ? exportData.traces : [];
  const logs = Array.isArray(exportData && exportData.logs) ? exportData.logs : [];
  const errCount = logs.filter((l) => String(l.level || "").toUpperCase() === "ERROR").length;
  const warnCount = logs.filter((l) => String(l.level || "").toUpperCase() === "WARN").length;
  const recentErrors = logs
    .filter((l) => String(l.level || "").toUpperCase() === "ERROR")
    .slice(-3)
    .map((l) => `  - [${l.ts || l.ts_iso || ""}] (${l.source || "bridge-server"}) ${l.message || ""}`);

  const lines = [
    "HUGUR Studio Diagnostics Summary (Redacted)",
    `Generated: ${(exportData && exportData.generated_at) || new Date().toISOString()}`,
    `Version: ${(exportData && exportData.app_version) || "unknown"}`,
    `OS: ${hw.os || doc.platform || "unknown"} | Python: ${doc.python_version || "unknown"}`,
    `CPU: ${hw.cpu || "unknown"}`,
    `RAM: ${ram.total_gb ?? hw.ram_total_gb ?? "?"} GB Total (${ram.available_gb ?? "?"} GB Free)`,
    `Active Model: ${doc.active_model || "none"} | Internet: ${doc.internet_enabled ? "ON" : "OFF"}`,
    `Sidecars: llama-server=${sidecars.llama_cpp_running ? "running" : sidecars.llama_cpp_available ? "ready" : "missing"}, sd-cli=${sidecars.sd_cpp_available ? "ready" : "missing"}`,
    `Recent Traces: ${traces.length} | Buffered Logs: ${logs.length} (${errCount} ERROR, ${warnCount} WARN)`,
  ];
  if (recentErrors.length > 0) {
    lines.push("Recent Errors:");
    lines.push(...recentErrors);
  }
  return lines.join("\n");
}

async function copyTextToClipboardSafe(text) {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {}
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch (_) {}
  document.body.removeChild(ta);
  return ok;
}

async function copyDiagnosticsSummary() {
  const btn = document.getElementById("btn-copy-diagnostics-summary");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(`${API_BASE}/api/diagnostics/bundle?format=json`, { method: "GET" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const payload = await res.json();
    const summary = buildDiagnosticsPlainTextSummary(payload);
    const copied = await copyTextToClipboardSafe(summary);
    if (copied) {
      showToast("Redacted diagnostics summary copied to clipboard.", "success", "Summary Copied");
    } else {
      showToast("Clipboard access unavailable in this context.", "warning");
    }
  } catch (err) {
    showToast(`Failed to copy diagnostics summary: ${err.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function _entryMatchesDevLogFilters(entry) {
  if (!entry) return false;
  const lvl = String(entry.level || "INFO").toUpperCase();
  if (devLogActiveLevel !== "ALL" && lvl !== devLogActiveLevel) {
    return false;
  }
  if (devLogSearchQuery) {
    const hay = `${entry.ts || ""} ${lvl} ${entry.source || ""} ${entry.message || ""}`.toLowerCase();
    if (!hay.includes(devLogSearchQuery)) {
      return false;
    }
  }
  return true;
}

function _createDevLogRowElement(entry) {
  const lvl = String(entry.level || "INFO").toUpperCase();
  const row = document.createElement("div");
  row.className = `log-entry-row level-${lvl}`;
  row.dataset.level = lvl;
  if (entry.id != null) row.dataset.logId = String(entry.id);

  const tsSpan = document.createElement("span");
  tsSpan.className = "log-entry-ts";
  tsSpan.textContent = `[${entry.ts || "--:--:--"}]`;

  const lvlSpan = document.createElement("span");
  lvlSpan.className = `log-entry-level level-${lvl}`;
  lvlSpan.textContent = lvl;

  const srcSpan = document.createElement("span");
  srcSpan.className = "log-entry-source";
  srcSpan.textContent = `[${entry.source || "bridge-server"}]`;

  const msgSpan = document.createElement("span");
  msgSpan.className = "log-entry-msg";
  msgSpan.textContent = String(entry.message || "");

  row.appendChild(tsSpan);
  row.appendChild(lvlSpan);
  row.appendChild(srcSpan);
  row.appendChild(msgSpan);
  return row;
}

function renderDevLogDrawerBody(scrollToBottom = true) {
  const body = document.getElementById("log-stream-body");
  if (!body) return;
  body.textContent = "";

  const visible = devLogBuffer.filter(_entryMatchesDevLogFilters);
  if (visible.length === 0) {
    const empty = document.createElement("div");
    empty.className = "log-empty-state";
    empty.textContent = devLogBuffer.length === 0
      ? "No runtime log entries yet."
      : "No log entries match the active level or search filter.";
    body.appendChild(empty);
    return;
  }

  const frag = document.createDocumentFragment();
  for (const entry of visible) {
    frag.appendChild(_createDevLogRowElement(entry));
  }
  body.appendChild(frag);
  if (scrollToBottom && !devLogPaused) {
    body.scrollTop = body.scrollHeight;
  }
}

function appendDevLogEntry(entry) {
  if (!entry || typeof entry !== "object") return;
  const eid = Number(entry.id || 0);
  if (eid > 0 && devLogBuffer.some((e) => Number(e.id || 0) === eid)) {
    return;
  }
  if (eid > devLogLastId) {
    devLogLastId = eid;
  }
  devLogBuffer.push(entry);
  if (devLogBuffer.length > DEV_LOG_MAX_BUFFER) {
    devLogBuffer = devLogBuffer.slice(devLogBuffer.length - DEV_LOG_MAX_BUFFER);
  }
  if (!devLogDrawerOpen || devLogPaused) return;

  if (_entryMatchesDevLogFilters(entry)) {
    const body = document.getElementById("log-stream-body");
    if (!body) return;
    const empty = body.querySelector(".log-empty-state");
    if (empty) empty.remove();
    body.appendChild(_createDevLogRowElement(entry));
    while (body.childElementCount > DEV_LOG_MAX_BUFFER) {
      body.firstElementChild.remove();
    }
    body.scrollTop = body.scrollHeight;
  }
}

function _setDevLogLiveIndicator(state) {
  const dot = document.getElementById("log-drawer-live-dot");
  const title = document.getElementById("log-drawer-title");
  if (dot) {
    dot.className = `log-drawer-live-dot${state === "paused" ? " paused" : state === "offline" ? " offline" : ""}`;
  }
  if (title) {
    title.textContent = state === "paused"
      ? "Developer Logs · Paused"
      : state === "offline"
        ? "Developer Logs · Reconnecting..."
        : "Developer Logs · Live";
  }
}

function stopDeveloperLogStream() {
  if (devLogReconnectTimer) {
    clearTimeout(devLogReconnectTimer);
    devLogReconnectTimer = null;
  }
  if (devLogStreamAbort) {
    try {
      devLogStreamAbort.abort();
    } catch (_) {}
    devLogStreamAbort = null;
  }
}

async function startDeveloperLogStream() {
  stopDeveloperLogStream();
  if (!devLogDrawerOpen) return;

  // 1. Load buffered logs immediately so drawer is populated on open
  try {
    const initRes = await fetch(`${API_BASE}/api/logs?limit=300`);
    if (initRes.ok) {
      const initData = await initRes.json();
      if (Array.isArray(initData.entries)) {
        devLogBuffer = initData.entries.slice(-DEV_LOG_MAX_BUFFER);
        devLogLastId = devLogBuffer.reduce((m, e) => Math.max(m, Number(e.id || 0)), devLogLastId);
        renderDevLogDrawerBody(true);
      }
    }
  } catch (_) {}

  if (!devLogDrawerOpen) return;

  // 2. Connect authenticated SSE stream via fetch ReadableStream
  const controller = new AbortController();
  devLogStreamAbort = controller;
  _setDevLogLiveIndicator(devLogPaused ? "paused" : "live");

  try {
    const streamUrl = `${API_BASE}/api/logs/stream?tail=0&after_id=${encodeURIComponent(String(devLogLastId))}`;
    const resp = await fetch(streamUrl, {
      method: "GET",
      headers: { Accept: "text/event-stream" },
      signal: controller.signal,
    });
    if (!resp.ok || !resp.body) {
      throw new Error(`SSE stream HTTP ${resp.status}`);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let partial = "";

    while (devLogDrawerOpen && !controller.signal.aborted) {
      const { value, done } = await reader.read();
      if (done) break;
      partial += decoder.decode(value, { stream: true });
      const lines = partial.split(/\r?\n/);
      partial = lines.pop() || "";
      for (const line of lines) {
        if (!line.startsWith("data:")) continue;
        const rawJson = line.slice(5).trim();
        if (!rawJson) continue;
        try {
          const entry = JSON.parse(rawJson);
          appendDevLogEntry(entry);
        } catch (_) {}
      }
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      return;
    }
    _setDevLogLiveIndicator("offline");
  }

  if (devLogDrawerOpen && !controller.signal.aborted) {
    devLogReconnectTimer = setTimeout(() => {
      if (devLogDrawerOpen) startDeveloperLogStream();
    }, 2000);
  }
}

function openDeveloperLogDrawer() {
  const drawer = document.getElementById("developer-log-drawer");
  if (!drawer) return;
  devLogDrawerOpen = true;
  drawer.classList.remove("hidden");
  renderDevLogDrawerBody(true);
  startDeveloperLogStream();
}

function closeDeveloperLogDrawer() {
  const drawer = document.getElementById("developer-log-drawer");
  devLogDrawerOpen = false;
  stopDeveloperLogStream();
  if (drawer) {
    drawer.classList.add("hidden");
  }
}

function toggleDeveloperLogDrawer() {
  if (devLogDrawerOpen) {
    closeDeveloperLogDrawer();
  } else {
    openDeveloperLogDrawer();
  }
}

function setupDeveloperLogsAndHealth() {
  const engineBtn = document.getElementById("engine-ready-btn");
  const popover = document.getElementById("engine-health-popover");

  const closePopover = () => {
    if (popover) popover.classList.add("hidden");
    if (engineBtn) engineBtn.setAttribute("aria-expanded", "false");
  };

  if (engineBtn && popover) {
    engineBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = popover.classList.contains("hidden");
      popover.classList.toggle("hidden", !willOpen);
      engineBtn.setAttribute("aria-expanded", String(willOpen));
      if (willOpen) {
        refreshRuntimeDiagnosticsSummary();
      }
    });

    document.addEventListener("click", (e) => {
      if (!popover.classList.contains("hidden") && !popover.contains(e.target) && !engineBtn.contains(e.target)) {
        closePopover();
      }
    });
  }

  document.getElementById("popover-view-logs-btn")?.addEventListener("click", () => {
    closePopover();
    openDeveloperLogDrawer();
  });

  document.getElementById("popover-export-diagnostics-btn")?.addEventListener("click", () => {
    closePopover();
    exportDiagnosticsBundle();
  });

  document.getElementById("popover-report-issue-btn")?.addEventListener("click", () => {
    closePopover();
    openReportIssuePage();
  });

  // Developer Log Drawer controls
  const filterBtns = document.querySelectorAll(".log-filter-btn");
  filterBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      devLogActiveLevel = (btn.getAttribute("data-log-filter") || "ALL").toUpperCase();
      filterBtns.forEach((b) => b.classList.toggle("active", b === btn));
      renderDevLogDrawerBody(true);
    });
  });

  const searchInput = document.getElementById("log-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      devLogSearchQuery = searchInput.value.trim().toLowerCase();
      renderDevLogDrawerBody(true);
    });
  }

  const pauseBtn = document.getElementById("log-pause-btn");
  if (pauseBtn) {
    pauseBtn.addEventListener("click", () => {
      devLogPaused = !devLogPaused;
      pauseBtn.textContent = devLogPaused ? "Resume" : "Pause";
      pauseBtn.classList.toggle("active", devLogPaused);
      _setDevLogLiveIndicator(devLogPaused ? "paused" : "live");
      if (!devLogPaused) {
        renderDevLogDrawerBody(true);
      }
    });
  }

  const copyBtn = document.getElementById("log-copy-btn");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const visible = devLogBuffer.filter(_entryMatchesDevLogFilters);
      const text = visible.map((e) => `[${e.ts || ""}] [${e.level || "INFO"}] [${e.source || "bridge-server"}] ${e.message || ""}`).join("\n");
      if (!text) {
        showToast("No visible logs to copy.", "info");
        return;
      }
      try {
        await navigator.clipboard.writeText(text);
        showToast(`Copied ${visible.length} log line(s) to clipboard.`, "success");
      } catch (_) {
        showToast("Could not copy logs to clipboard.", "warning");
      }
    });
  }

  const clearBtn = document.getElementById("log-clear-btn");
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      devLogBuffer = [];
      const body = document.getElementById("log-stream-body");
      if (body) {
        body.textContent = "";
        const cleared = document.createElement("div");
        cleared.className = "log-empty-state";
        cleared.textContent = "Log display cleared.";
        body.appendChild(cleared);
      }
    });
  }

  document.getElementById("log-close-btn")?.addEventListener("click", () => {
    closeDeveloperLogDrawer();
  });

  // Global keyboard shortcut: Ctrl+Shift+L (Cmd+Shift+L on macOS) & Escape for popover
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && String(e.key || "").toLowerCase() === "l") {
      e.preventDefault();
      closePopover();
      toggleDeveloperLogDrawer();
    } else if (e.key === "Escape" && popover && !popover.classList.contains("hidden")) {
      closePopover();
    }
  });
}

function updateActiveVersionDisplay(version) {
  if (!version) return;
  const cleanV = String(version).trim().replace(/^v/, "");
  const badgeVer = document.getElementById("badge-current-version");
  const modalCurrVer = document.getElementById("modal-curr-ver");
  if (badgeVer) {
    badgeVer.textContent = `v${cleanV} (Installed)`;
  }
  if (modalCurrVer) {
    modalCurrVer.textContent = `v${cleanV}`;
  }
}

// ==========================================================================
// Software Update System Controller (ADR-005 & GitHub Releases)
// ==========================================================================
let currentCachedUpdate = null;
let updatePollingTimer = null;

function setupUpdateSystem() {
  const btnCheckUpdate = document.getElementById("btn-check-update");
  const btnDownloadUpdate = document.getElementById("btn-download-update");
  const btnOpenUpdateModal = document.getElementById("btn-open-update-modal");
  const btnCloseUpdateModal = document.getElementById("btn-close-update-modal");
  const btnCancelUpdateModal = document.getElementById("btn-cancel-update-modal");
  const btnModalDownload = document.getElementById("btn-modal-download");
  const btnRestartForUpdate = document.getElementById("btn-restart-for-update");
  const btnModalRestart = document.getElementById("btn-modal-restart");
  const btnSimulateUpdateDev = document.getElementById("btn-simulate-update-dev");
  const updateModal = document.getElementById("update-modal");
  const selectChannel = document.getElementById("setting-update-channel");
  const autoCheckToggle = document.getElementById("setting-auto-check-update");

  const floatingWidget = document.getElementById("floating-update-widget");
  const btnFloatingUpdateDetails = document.getElementById("btn-floating-update-details");
  const btnFloatingUpdateRestart = document.getElementById("btn-floating-update-restart");
  const btnFloatingUpdateClose = document.getElementById("btn-floating-update-close");
  const headerUpdatePill = document.getElementById("header-update-pill");

  // Restore saved preferences & sync channel visibility
  function syncTestFlowVisibility() {
    if (!btnSimulateUpdateDev) return;
    const currentChannel = selectChannel ? selectChannel.value : (localStorage.getItem("pai_update_channel") || "stable");
    if (currentChannel === "beta") {
      btnSimulateUpdateDev.classList.remove("hidden");
    } else {
      btnSimulateUpdateDev.classList.add("hidden");
    }
  }

  if (selectChannel) {
    const savedChannel = localStorage.getItem("pai_update_channel") || (/-(?:beta|alpha|rc|dev|preview)\b/i.test(window.__pai_active_version || "") ? "beta" : "stable");
    selectChannel.value = savedChannel;
    selectChannel.addEventListener("change", () => {
      localStorage.setItem("pai_update_channel", selectChannel.value);
      syncTestFlowVisibility();
      showToast(`Update channel set to ${selectChannel.value.toUpperCase()}`, "info");
    });
  }
  syncTestFlowVisibility();

  if (autoCheckToggle) {
    const savedAuto = localStorage.getItem("pai_auto_check_update") !== "false";
    autoCheckToggle.checked = savedAuto;
    autoCheckToggle.addEventListener("change", () => {
      localStorage.setItem("pai_auto_check_update", autoCheckToggle.checked ? "true" : "false");
    });
  }

  // Check update button click
  btnCheckUpdate?.addEventListener("click", () => {
    checkSoftwareUpdates(true);
  });

  // Modal controls & minimize
  btnOpenUpdateModal?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });
  btnCloseUpdateModal?.addEventListener("click", () => {
    updateModal?.classList.add("hidden");
  });
  btnCancelUpdateModal?.addEventListener("click", () => {
    updateModal?.classList.add("hidden");
  });

  const btnMinimizeUpdateModal = document.getElementById("btn-minimize-update-modal");
  btnMinimizeUpdateModal?.addEventListener("click", () => {
    minimizeSoftwareUpdateModal();
  });

  // Download actions (Single clear download action with background streaming)
  btnDownloadUpdate?.addEventListener("click", () => {
    startSoftwareUpdateDownload();
  });
  btnModalDownload?.addEventListener("click", () => {
    if (_isSoftwareUpdateActive) {
      minimizeSoftwareUpdateModal();
    } else {
      startSoftwareUpdateDownload();
    }
  });

  // Pause & Resume actions
  const btnModalPauseUpdate = document.getElementById("btn-modal-pause-update");
  const btnPanelPauseUpdate = document.getElementById("btn-panel-pause-update");
  const btnFloatingUpdatePause = document.getElementById("btn-floating-update-pause");

  btnModalPauseUpdate?.addEventListener("click", () => {
    toggleSoftwareUpdatePause();
  });
  btnPanelPauseUpdate?.addEventListener("click", () => {
    toggleSoftwareUpdatePause();
  });
  btnFloatingUpdatePause?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleSoftwareUpdatePause();
  });

  // Cancel actions
  const btnModalCancelUpdate = document.getElementById("btn-modal-cancel-update");
  const btnPanelCancelUpdate = document.getElementById("btn-panel-cancel-update");
  const btnFloatingUpdateCancel = document.getElementById("btn-floating-update-cancel");
  const btnPanelOpenModal = document.getElementById("btn-panel-open-modal");

  btnModalCancelUpdate?.addEventListener("click", () => {
    cancelSoftwareUpdateDownload();
  });
  btnPanelCancelUpdate?.addEventListener("click", () => {
    cancelSoftwareUpdateDownload();
  });
  btnFloatingUpdateCancel?.addEventListener("click", (e) => {
    e.stopPropagation();
    cancelSoftwareUpdateDownload();
  });
  btnPanelOpenModal?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });

  // Floating widget & header pill actions
  btnFloatingUpdateDetails?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });
  btnFloatingUpdateRestart?.addEventListener("click", () => {
    applySoftwareUpdateAndRestart();
  });
  btnFloatingUpdateClose?.addEventListener("click", () => {
    if (floatingWidget) {
      floatingWidget.classList.add("hidden");
      floatingWidget.dataset.dismissed = "true";
    }
  });
  headerUpdatePill?.addEventListener("click", () => {
    openSoftwareUpdateModal();
  });

  // Restart actions
  btnRestartForUpdate?.addEventListener("click", () => {
    applySoftwareUpdateAndRestart();
  });
  btnModalRestart?.addEventListener("click", () => {
    applySoftwareUpdateAndRestart();
  });

  btnSimulateUpdateDev?.addEventListener("click", () => {
    simulateSoftwareUpdateFlow();
  });

  // Startup auto-check after 3.5 seconds
  const autoCheckOn = localStorage.getItem("pai_auto_check_update") !== "false";
  if (autoCheckOn) {
    setTimeout(() => {
      checkSoftwareUpdates(false);
    }, 3500);
  }

  // Immediately query status to synchronize version badge & beta channel default on startup
  fetch(`${API_BASE}/api/status`)
    .then(r => r.json())
    .then(data => {
      if (data && data.version) {
        updateActiveVersionDisplay(data.version);
        if (selectChannel && !localStorage.getItem("pai_update_channel") && /-(?:beta|alpha|rc|dev|preview)\b/i.test(data.version)) {
          selectChannel.value = "beta";
          syncTestFlowVisibility();
        }
      }
    })
    .catch(() => {});
}

async function checkSoftwareUpdates(interactive = false) {
  const btnCheckUpdate = document.getElementById("btn-check-update");
  const textCheckUpdate = document.getElementById("text-check-update");
  const iconCheck = document.getElementById("icon-check-update");
  const statusTitle = document.getElementById("update-status-title");
  const lastCheckedLabel = document.getElementById("update-last-checked-time");
  const dotStatus = document.getElementById("dot-update-status");
  const callout = document.getElementById("update-available-callout");
  const selectChannel = document.getElementById("setting-update-channel");
  const isPreVer = /-(?:beta|alpha|rc|dev|preview)\b/i.test(window.__pai_active_version || "");
  if (selectChannel && !localStorage.getItem("pai_update_channel") && isPreVer && selectChannel.value === "stable") {
    selectChannel.value = "beta";
  }
  const channel = selectChannel ? selectChannel.value : (localStorage.getItem("pai_update_channel") || (isPreVer ? "beta" : "stable"));

  if (toggleInternet && !toggleInternet.checked) {
    if (textCheckUpdate) textCheckUpdate.textContent = "Check for Updates";
    if (iconCheck) iconCheck.classList.remove("spin");
    if (statusTitle) statusTitle.textContent = "Offline Air-Gap Active";
    if (dotStatus) dotStatus.className = "status-indicator-dot offline";
    if (interactive) {
      showToast("Cannot check for updates: Complete Offline Air-Gap Mode is active. Turn on Internet in top bar.", "warning", "Offline Mode");
    }
    return;
  }

  if (textCheckUpdate) textCheckUpdate.textContent = "Checking...";
  if (iconCheck) iconCheck.classList.add("spin");
  if (statusTitle) statusTitle.textContent = "Checking GitHub Releases...";

  try {
    const res = await fetch(`${API_BASE}/api/update/check?channel=${encodeURIComponent(channel)}`);
    const data = await res.json();

    if (lastCheckedLabel) {
      lastCheckedLabel.textContent = `Last checked: ${data.last_checked || new Date().toLocaleTimeString()}`;
    }

    const activeVer = data.current_version || (data.update_available ? data.current_version : data.latest_version) || "1.5.0-beta.4";
    updateActiveVersionDisplay(activeVer);

    if (data.success === false || data.rate_limited) {
      if (dotStatus) {
        dotStatus.className = "status-indicator-dot warning";
      }
      const errMsg = data.message || data.error || "Could not verify remote releases.";
      if (statusTitle) {
        statusTitle.textContent = data.rate_limited ? "Update Check Rate-Limited — Retry Later" : "Update Check Failed";
      }
      if (callout) {
        callout.classList.add("hidden");
      }
      if (interactive) {
        showToast(errMsg, "warning", "Update Check Unavailable");
      }
    } else if (data.update_available) {
      currentCachedUpdate = data;
      if (dotStatus) {
        dotStatus.className = "status-indicator-dot warning";
      }
      if (statusTitle) {
        statusTitle.textContent = `Update Available: v${data.latest_version}`;
      }
      if (callout) {
        callout.classList.remove("hidden");
        const tag = document.getElementById("callout-version-tag");
        const notes = document.getElementById("callout-release-notes");
        const dateSpan = document.getElementById("callout-release-date");
        if (tag) tag.textContent = `v${data.latest_version} Available (${data.release_name || "New Release"})`;
        if (notes) notes.textContent = data.release_notes || "A new verified update is available.";
        if (dateSpan) dateSpan.textContent = data.published_at ? new Date(data.published_at).toLocaleDateString() : "New";
      }

      if (interactive) {
        showToast(`New update v${data.latest_version} is available!`, "success", "Update Found");
        openSoftwareUpdateModal();
      } else {
        showToast(`HUGUR Studio update v${data.latest_version} is available in Settings`, "info", "Update Ready");
      }
    } else {
      if (dotStatus) {
        dotStatus.className = "status-indicator-dot online";
      }
      if (statusTitle) {
        statusTitle.textContent = `HUGUR Studio is Up to Date (v${activeVer})`;
      }
      if (callout) {
        callout.classList.add("hidden");
      }
      if (interactive) {
        showToast(`You are using the latest version of HUGUR Studio (v${activeVer})`, "info", "Up to Date");
      }
    }
  } catch (err) {
    console.error("Update check failed:", err);
    if (statusTitle) statusTitle.textContent = "Could not check for updates";
    if (interactive) {
      showToast(`Failed to connect to update server: ${err.message}`, "error", "Check Failed");
    }
  } finally {
    if (textCheckUpdate) textCheckUpdate.textContent = "Check for Updates";
    if (iconCheck) iconCheck.classList.remove("spin");
  }
}

function getUpdateVerificationMeta(mode) {
  switch (mode) {
    case "ed25519_verified":
      return {
        label: "ADR-005 Ed25519 Verified",
        detail: "Payload signature verified against trust.json (ADR-005). Restart HUGUR Studio to apply.",
        floatingReady: "ADR-005 Ed25519 Verified • Restart to finish",
        badgeClass: "badge-success",
        pillToneClass: "tone-verified",
        textToneClass: "text-success",
        accentColor: "var(--accent-green)",
      };
    case "sha256_only":
      return {
        label: "SHA-256 Verified (Unsigned)",
        detail: "Payload SHA-256 digest verified (no Ed25519 signature was checked). Restart HUGUR Studio to apply.",
        floatingReady: "SHA-256 Verified (Unsigned) • Restart to finish",
        badgeClass: "badge-warn",
        pillToneClass: "tone-warn",
        textToneClass: "text-warning",
        accentColor: "var(--accent-amber)",
      };
    case "simulated":
      return {
        label: "Simulated Test Update",
        detail: "Simulated developer test update (no real archive or signature verified). Restart to test flow.",
        floatingReady: "Simulated Test Update • Restart to finish",
        badgeClass: "badge-info",
        pillToneClass: "tone-simulated",
        textToneClass: "text-muted",
        accentColor: "var(--text-muted)",
      };
    default:
      return {
        label: "Unverified Release",
        detail: "Cryptographic signature has not been verified for this release.",
        floatingReady: "Unverified Release • Restart to finish",
        badgeClass: "badge-warn",
        pillToneClass: "tone-warn",
        textToneClass: "text-warning",
        accentColor: "var(--accent-amber)",
      };
  }
}

function applyUpdateVerificationUI(mode, targetVer = "", isReady = false) {
  const meta = getUpdateVerificationMeta(mode);
  const modalBadge = document.getElementById("modal-security-badge");
  if (modalBadge) {
    modalBadge.textContent = meta.label;
    modalBadge.classList.remove("badge-success", "badge-warn", "badge-info");
    modalBadge.classList.add(meta.badgeClass);
  }
  const readyDesc = document.getElementById("update-ready-desc");
  if (readyDesc) {
    readyDesc.textContent = meta.detail;
  }
  const headerPill = document.getElementById("header-update-pill");
  const headerText = document.getElementById("header-update-text");
  if (headerPill && isReady) {
    headerPill.classList.remove("hidden", "tone-verified", "tone-warn", "tone-simulated");
    headerPill.style.background = "";
    headerPill.style.borderColor = "";
    headerPill.classList.add(meta.pillToneClass);
    if (headerText) {
      const vPrefix = targetVer ? (String(targetVer).startsWith("v") ? targetVer : `v${targetVer}`) : "";
      headerText.textContent = vPrefix ? `Update ${vPrefix} · ${meta.label}` : meta.label;
    }
  }
  return meta;
}

function openSoftwareUpdateModal() {
  const modal = document.getElementById("update-modal");
  if (!modal) return;

  const data = currentCachedUpdate || {};
  const targetVer = data.latest_version || data.target_version || "1.4.3";
  const currVer = data.current_version || window.__pai_active_version || "1.5.0-beta.4";
  const relName = data.release_name || `HUGUR AI v${targetVer}`;
  const relNotes = data.release_notes || `### What's New in HUGUR AI v${targetVer}\n\n- Tauri 2.0 Native Auto-Updater & background atomic swap\n- Memory-safe stateless reasoning engine\n- Real-time hardware telemetry and background download progress strip`;
  const verifMode = data.verification_mode || (data.is_simulated ? "simulated" : "unverified");
  applyUpdateVerificationUI(verifMode, targetVer, false);

  const currEl = document.getElementById("modal-curr-ver");
  const targetEl = document.getElementById("modal-target-ver");
  const nameEl = document.getElementById("modal-rel-name");
  const dateEl = document.getElementById("modal-rel-date");
  const sizeEl = document.getElementById("modal-rel-size");
  const notesEl = document.getElementById("modal-release-notes-content");
  const titleTextEl = document.getElementById("update-modal-title-text");

  if (titleTextEl) {
    titleTextEl.textContent = data.is_simulated
      ? "HUGUR Studio Software Update (Simulation Mode)"
      : "HUGUR Studio Software Update";
  }

  if (currEl) currEl.textContent = currVer.startsWith("v") ? currVer : `v${currVer}`;
  if (targetEl) targetEl.textContent = targetVer.startsWith("v") ? targetVer : `v${targetVer}`;
  if (nameEl) nameEl.textContent = relName;
  if (dateEl) dateEl.textContent = data.published_at ? new Date(data.published_at).toLocaleDateString() : new Date().toLocaleDateString();
  if (sizeEl) {
    const mb = data.size_bytes ? (data.size_bytes / (1024 * 1024)).toFixed(1) + " MB" : "~2.3 MB";
    sizeEl.textContent = mb;
  }
  if (notesEl) {
    let htmlNotes = escapeHtml(relNotes)
      .replace(/### (.*)/g, '<h4 style="font-size: 13px; font-weight: 600; margin: 6px 0; color: var(--text-normal);">$1</h4>')
      .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
      .replace(/^- (.*)/gm, '<li style="margin-left: 18px; margin-bottom: 4px; color: var(--text-dim);">$1</li>');
    notesEl.innerHTML = htmlNotes;
  }

  // Sync structured update verification checklist from TrustStateStore
  if (typeof TrustStateStore !== "undefined" && TrustStateStore) {
    if (TrustStateStore.updateVerification && typeof renderUpdateVerificationUI === "function") {
      renderUpdateVerificationUI({
        ...TrustStateStore.updateVerification,
        target_version: targetVer,
      });
    } else if (typeof TrustStateStore.syncFromServer === "function") {
      TrustStateStore.syncFromServer();
    }
  }

  // Update primary action button state
  const btnModalDownload = document.getElementById("btn-modal-download");
  const btnModalRestart = document.getElementById("btn-modal-restart");
  const modalProgressBox = document.getElementById("modal-download-progress-box");
  if (btnModalRestart) btnModalRestart.classList.add("hidden");
  if (btnModalDownload) {
    btnModalDownload.classList.remove("hidden");
    btnModalDownload.disabled = false;
    if (_isSoftwareUpdateActive) {
      btnModalDownload.title = "Click to minimize to background and continue working";
      btnModalDownload.innerHTML = `
        <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span id="btn-modal-download-text">Download in Background</span>
      `;
      if (modalProgressBox) modalProgressBox.classList.remove("hidden");
    } else {
      btnModalDownload.title = "Start downloading this verified update";
      btnModalDownload.innerHTML = `
        <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span id="btn-modal-download-text">Download & Install Now</span>
      `;
    }
  }

  modal.classList.remove("hidden");
}

async function simulateSoftwareUpdateFlow() {
  showToast("Simulating update discovery...", "info");
  try {
    const res = await fetch(`${API_BASE}/api/update/simulate_test`, { method: "POST" });
    let data = null;
    try {
      data = await res.json();
    } catch (_parseErr) {
      data = null;
    }
    if (!res.ok || !data || data.success === false) {
      const msg = (data && data.error) || `Simulated updates are disabled (HTTP ${res.status})`;
      showToast(msg, "error");
      return;
    }
    currentCachedUpdate = data;

    const callout = document.getElementById("update-available-callout");
    const statusTitle = document.getElementById("update-status-title");
    const dotStatus = document.getElementById("dot-update-status");

    if (dotStatus) dotStatus.className = "status-indicator-dot warning";
    if (statusTitle) statusTitle.textContent = `New Update Available: v${data.latest_version || "1.4.3"}`;
    if (callout) {
      callout.classList.remove("hidden");
      const tag = document.getElementById("callout-version-tag");
      const notes = document.getElementById("callout-release-notes");
      if (tag) tag.textContent = `v${data.latest_version || "1.4.3"} Available (${data.release_name || "Preview Build"})`;
      if (notes) notes.textContent = data.release_notes || "A new verified release is available for HUGUR AI.";
    }

    openSoftwareUpdateModal();
    showToast(`Simulated update v${data.latest_version || "1.4.3"} is ready for review!`, "success");
  } catch (err) {
    showToast(`Simulation failed: ${err.message}`, "error");
  }
}

let isSoftwareUpdatePaused = false;

function minimizeSoftwareUpdateModal() {
  const updateModal = document.getElementById("update-modal");
  const floatingWidget = document.getElementById("floating-update-widget");
  const headerPill = document.getElementById("header-update-pill");

  if (updateModal) updateModal.classList.add("hidden");
  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    delete floatingWidget.dataset.dismissed;
  }
  if (headerPill) headerPill.classList.remove("hidden");
  showToast("HUGUR update is downloading in the background. You can continue working.", "info", "Background Update", 4000);

  if (!_isSoftwareUpdateActive) {
    startSoftwareUpdateDownload({ minimize: true });
  }
}

async function toggleSoftwareUpdatePause() {
  if (isSoftwareUpdatePaused) {
    await resumeSoftwareUpdateDownload();
  } else {
    await pauseSoftwareUpdateDownload();
  }
}

async function pauseSoftwareUpdateDownload() {
  try {
    const res = await fetch(`${API_BASE}/api/update/pause`, { method: "POST" });
    const data = await res.json();
    if (data.success) {
      isSoftwareUpdatePaused = true;
      updatePauseUI(true);
      showToast("HUGUR update download paused.", "info", "Download Paused");
    } else {
      showToast(data.error || "Could not pause download", "warning");
    }
  } catch (err) {
    showToast(`Failed to pause download: ${err.message}`, "error");
  }
}

async function resumeSoftwareUpdateDownload() {
  try {
    const res = await fetch(`${API_BASE}/api/update/resume`, { method: "POST" });
    const data = await res.json();
    if (data.success) {
      isSoftwareUpdatePaused = false;
      updatePauseUI(false);
      showToast("Resuming HUGUR update download...", "info", "Download Resumed");
    } else {
      showToast(data.error || "Could not resume download", "warning");
    }
  } catch (err) {
    showToast(`Failed to resume download: ${err.message}`, "error");
  }
}

function updatePauseUI(isPaused) {
  const modalPauseText = document.getElementById("btn-modal-pause-text");
  const modalPauseIcon = document.getElementById("btn-modal-pause-icon");
  const panelPauseText = document.getElementById("btn-panel-pause-text");
  const panelPauseIcon = document.getElementById("btn-panel-pause-icon");
  const floatingPauseText = document.getElementById("btn-floating-update-pause-text");
  const modalProgressLabel = document.getElementById("modal-progress-label");
  const updateProgressLabel = document.getElementById("update-progress-label");

  const text = isPaused ? "Resume" : "Pause";
  const icon = isPaused ? "▶" : "⏸";

  if (modalPauseText) modalPauseText.textContent = text;
  if (modalPauseIcon) modalPauseIcon.textContent = icon;
  if (panelPauseText) panelPauseText.textContent = text;
  if (panelPauseIcon) panelPauseIcon.textContent = icon;
  if (floatingPauseText) floatingPauseText.textContent = text;

  if (modalProgressLabel) {
    modalProgressLabel.textContent = isPaused ? "⏸ Download paused" : "Downloading update payload...";
  }
  if (updateProgressLabel) {
    updateProgressLabel.textContent = isPaused ? "⏸ Download paused" : "Downloading release payload...";
  }
}

async function cancelSoftwareUpdateDownload() {
  try {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
    await fetch(`${API_BASE}/api/update/cancel`, { method: "POST" });
    isSoftwareUpdatePaused = false;
    updatePauseUI(false);

    // Reset UI elements
    const downloadingPanel = document.getElementById("update-downloading-panel");
    const modalProgressBox = document.getElementById("modal-download-progress-box");
    const progressBar = document.getElementById("update-progress-bar");
    const modalProgressBar = document.getElementById("modal-progress-bar");
    const btnDownloadUpdate = document.getElementById("btn-download-update");
    const btnModalDownload = document.getElementById("btn-modal-download");
    const floatingWidget = document.getElementById("floating-update-widget");
    const headerPill = document.getElementById("header-update-pill");

    if (downloadingPanel) downloadingPanel.classList.add("hidden");
    if (modalProgressBox) modalProgressBox.classList.add("hidden");
    if (floatingWidget) floatingWidget.classList.add("hidden");
    if (headerPill) headerPill.classList.add("hidden");

    if (progressBar) progressBar.style.width = "0%";
    if (modalProgressBar) modalProgressBar.style.width = "0%";

    if (btnDownloadUpdate) {
      btnDownloadUpdate.disabled = false;
      btnDownloadUpdate.innerHTML = `
        <svg class="btn-icon-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span>Download & Install Update</span>
      `;
    }
    if (btnModalDownload) {
      btnModalDownload.disabled = false;
      btnModalDownload.innerHTML = `
        <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
        </svg>
        <span>Download & Install Now</span>
      `;
    }

    showToast("HUGUR update download cancelled.", "info", "Download Cancelled");
  } catch (err) {
    showToast(`Error cancelling download: ${err.message}`, "error");
  }
}

async function startSoftwareUpdateDownload(options = {}) {
  const shouldMinimize = options.minimize === true;
  const downloadingPanel = document.getElementById("update-downloading-panel");
  const modalProgressBox = document.getElementById("modal-download-progress-box");
  const btnDownloadUpdate = document.getElementById("btn-download-update");
  const btnModalDownload = document.getElementById("btn-modal-download");

  // Floating widget & header pill
  const floatingWidget = document.getElementById("floating-update-widget");
  const floatingBar = document.getElementById("floating-update-bar-fill");
  const floatingPct = document.getElementById("floating-update-pct");
  const floatingBytes = document.getElementById("floating-update-bytes");
  const floatingTitle = document.getElementById("floating-update-title");
  const floatingPulse = document.getElementById("floating-update-pulse");
  const headerPill = document.getElementById("header-update-pill");
  const progressBar = document.getElementById("update-progress-bar");
  const modalProgressBar = document.getElementById("modal-progress-bar");
  const metricsLabel = document.getElementById("update-progress-metrics");
  const modalMetrics = document.getElementById("modal-progress-metrics");

  const targetVer = currentCachedUpdate?.latest_version || "1.4.0-beta.1";

  if (btnDownloadUpdate) {
    btnDownloadUpdate.disabled = true;
    btnDownloadUpdate.innerHTML = `<span class="spinner-small"></span><span>Downloading...</span>`;
  }
  if (btnModalDownload) {
    btnModalDownload.disabled = false;
    btnModalDownload.title = "Click to minimize to background and continue working";
    btnModalDownload.innerHTML = `
      <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path>
      </svg>
      <span id="btn-modal-download-text">Download in Background</span>
    `;
  }

  if (downloadingPanel) downloadingPanel.classList.remove("hidden");
  if (modalProgressBox) modalProgressBox.classList.remove("hidden");
  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    delete floatingWidget.dataset.dismissed;
  }
  if (headerPill) headerPill.classList.remove("hidden");

  // Immediate responsive UI feedback so user never sees a stuck 0% state
  if (floatingTitle) floatingTitle.textContent = `Downloading HUGUR v${targetVer}...`;
  if (floatingPct) {
    floatingPct.textContent = "3%";
    floatingPct.classList.remove("text-accent", "text-success", "text-warning", "text-muted");
    floatingPct.style.color = "";
  }
  if (floatingBar) {
    floatingBar.style.width = "3%";
    floatingBar.style.background = "";
  }
  if (floatingPulse) {
    floatingPulse.style.background = "";
    floatingPulse.style.animation = "";
  }
  if (floatingBytes) floatingBytes.textContent = "Connecting... • ~2.3 MB";
  if (progressBar) progressBar.style.width = "3%";
  if (modalProgressBar) modalProgressBar.style.width = "3%";
  if (metricsLabel) metricsLabel.textContent = "Connecting to update server... (3%)";
  if (modalMetrics) modalMetrics.textContent = "Connecting to update server...";

  // Reset pause state
  isSoftwareUpdatePaused = false;
  updatePauseUI(false);

  if (shouldMinimize) {
    const updateModal = document.getElementById("update-modal");
    if (updateModal) updateModal.classList.add("hidden");
    showToast("HUGUR update is downloading in the background. You can continue working.", "info", "Background Update", 4000);
  } else {
    showToast("Downloading update payload. You can minimize to background and continue working.", "info", "Download Started", 4500);
  }

  // Track active update download via SSE push (single-flight fallback only if SSE is unavailable)
  _isSoftwareUpdateActive = true;
  if (!_sseConnected && !isAppWindowHidden()) {
    _updateFallbackPoller.start(false);
  } else {
    _updateFallbackPoller.stop();
  }

  try {
    const payload = currentCachedUpdate || { is_simulated: true, target_version: "1.4.0-beta.1" };
    fetch(`${API_BASE}/api/update/download`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(err => {
      console.warn("Background update download trigger error:", err);
    });
  } catch (err) {
    showToast(`Failed to initiate download: ${err.message}`, "error");
    if (btnDownloadUpdate) {
      btnDownloadUpdate.disabled = false;
      btnDownloadUpdate.innerHTML = `<span>Download & Install Update</span>`;
    }
    if (btnModalDownload) {
      btnModalDownload.disabled = false;
      btnModalDownload.innerHTML = `<span>Download & Install Now</span>`;
    }
  }
}

function applySoftwareUpdateState(state, currentVersion) {
  if (!state || typeof state !== "object") return;

  // Elements
  const progressBar = document.getElementById("update-progress-bar");
  const modalProgressBar = document.getElementById("modal-progress-bar");
  const metricsLabel = document.getElementById("update-progress-metrics");
  const modalMetrics = document.getElementById("modal-progress-metrics");
  const progressLabel = document.getElementById("update-progress-label");
  const modalProgressLabel = document.getElementById("modal-progress-label");

  // Floating widget elements
  const floatingWidget = document.getElementById("floating-update-widget");
  const floatingBar = document.getElementById("floating-update-bar-fill");
  const floatingPct = document.getElementById("floating-update-pct");
  const floatingBytes = document.getElementById("floating-update-bytes");
  const floatingTitle = document.getElementById("floating-update-title");
  const floatingRestartBtn = document.getElementById("btn-floating-update-restart");
  const floatingPulse = document.getElementById("floating-update-pulse");

  // Header pill
  const headerPill = document.getElementById("header-update-pill");
  const headerText = document.getElementById("header-update-text");

  const pct = state.percentage || 0;
  const mbDownloaded = (state.bytes_downloaded / (1024 * 1024)).toFixed(1);
  const mbTotal = (state.total_bytes / (1024 * 1024)).toFixed(1);
  const dispTotal = (mbTotal && mbTotal !== "0.0") ? mbTotal : "2.3";
  const speed = state.speed_mbps ? `${state.speed_mbps} MB/s` : "Normal";
  const targetVer = state.target_version || (currentCachedUpdate?.latest_version) || "1.4.0-beta.1";

  if (progressBar) progressBar.style.width = `${pct}%`;
  if (modalProgressBar) modalProgressBar.style.width = `${pct}%`;
  if (floatingBar) floatingBar.style.width = `${Math.max(pct, 2)}%`;

  const metricsText = `${mbDownloaded} MB / ${dispTotal} MB (${pct}%) • ${speed}`;
  if (metricsLabel) metricsLabel.textContent = metricsText;
  if (modalMetrics) modalMetrics.textContent = `${pct}% (${mbDownloaded} MB / ${dispTotal} MB)`;
  if (floatingPct) floatingPct.textContent = `${pct}%`;
  if (floatingBytes) floatingBytes.textContent = `${mbDownloaded} / ${dispTotal} MB • ${speed}`;

  if (state.status === "paused") {
    _isSoftwareUpdateActive = true;
    isSoftwareUpdatePaused = true;
    updatePauseUI(true);
    if (floatingTitle) floatingTitle.textContent = `⏸ Paused: HUGUR v${targetVer}`;
    if (headerText) headerText.textContent = `⏸ HUGUR Update: ${pct}%`;
    return;
  } else if (state.status === "downloading") {
    _isSoftwareUpdateActive = true;
    isSoftwareUpdatePaused = false;
    updatePauseUI(false);
    if (floatingTitle) floatingTitle.textContent = `Downloading HUGUR v${targetVer}...`;
    if (floatingPct) {
      floatingPct.classList.remove("text-accent", "text-success", "text-warning", "text-muted");
      floatingPct.style.color = "";
    }
    if (floatingBar) floatingBar.style.background = "";
    if (floatingPulse) {
      floatingPulse.style.background = "";
      floatingPulse.style.animation = "";
    }
    if (headerText) headerText.textContent = `HUGUR Update: ${pct}%`;
    if (headerPill) headerPill.classList.remove("hidden");
    if (floatingWidget && !floatingWidget.dataset.dismissed) floatingWidget.classList.remove("hidden");
  }

  if (state.status === "verifying") {
    _isSoftwareUpdateActive = true;
    if (progressLabel) progressLabel.textContent = "Verifying package signatures and SHA-256 digest...";
    if (modalProgressLabel) modalProgressLabel.textContent = "Verifying signatures and digest...";
    if (floatingTitle) floatingTitle.textContent = `Verifying HUGUR v${targetVer}...`;
    if (headerText) headerText.textContent = "Verifying...";
  }

  if (state.verification) {
    TrustStateStore.updateVerification = {
      status: state.status,
      current_version: currentVersion || TrustStateStore.updateVerification?.current_version,
      target_version: targetVer,
      is_simulated: !!state.is_simulated,
      verification: state.verification,
    };
    renderUpdateVerificationUI(TrustStateStore.updateVerification);
  }

  if (state.status === "ready") {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
    isSoftwareUpdatePaused = false;

    const verifMode = state.verification_mode || (state.is_simulated ? "simulated" : "unverified");
    if (currentCachedUpdate && typeof currentCachedUpdate === "object") {
      currentCachedUpdate.verification_mode = verifMode;
    }
    const verifMeta = applyUpdateVerificationUI(verifMode, targetVer, true);

    // Update UI to Ready state
    const downloadingPanel = document.getElementById("update-downloading-panel");
    const readyBanner = document.getElementById("update-ready-banner");
    const callout = document.getElementById("update-available-callout");
    const modalProgressBox = document.getElementById("modal-download-progress-box");
    const btnModalDownload = document.getElementById("btn-modal-download");
    const btnModalRestart = document.getElementById("btn-modal-restart");

    if (downloadingPanel) downloadingPanel.classList.add("hidden");
    if (callout) callout.classList.add("hidden");
    if (readyBanner) readyBanner.classList.remove("hidden");
    if (modalProgressBox) modalProgressBox.classList.add("hidden");
    if (btnModalDownload) btnModalDownload.classList.add("hidden");
    if (btnModalRestart) btnModalRestart.classList.remove("hidden");

    // Floating widget -> Ready
    if (floatingWidget) {
      floatingWidget.classList.remove("hidden");
      delete floatingWidget.dataset.dismissed;
    }
    if (floatingTitle) floatingTitle.textContent = `HUGUR v${targetVer} Ready to Install`;
    if (floatingBar) {
      floatingBar.style.width = "100%";
      floatingBar.style.background = verifMeta.accentColor;
    }
    if (floatingPct) {
      floatingPct.textContent = "100%";
      floatingPct.classList.remove("text-accent", "text-success", "text-warning", "text-muted");
      if (verifMeta.textToneClass) floatingPct.classList.add(verifMeta.textToneClass);
      floatingPct.style.color = "";
    }
    if (floatingBytes) floatingBytes.textContent = verifMeta.floatingReady;
    if (floatingRestartBtn) floatingRestartBtn.classList.remove("hidden");
    if (floatingPulse) {
      floatingPulse.style.background = verifMeta.accentColor;
      floatingPulse.style.animation = "none";
    }

    const sigStatus = state.verification?.signature?.status || "not_present";
    if (headerPill) {
      headerPill.classList.remove("hidden");
      headerPill.style.background = sigStatus === "verified" ? "rgba(16, 185, 129, 0.2)" : "rgba(245, 158, 11, 0.2)";
      headerPill.style.borderColor = verifMeta.accentColor;
    }
    if (headerText) headerText.textContent = `HUGUR v${targetVer} Ready (Restart)`;

    showToast(`HUGUR Studio update v${targetVer} ready (${verifMeta.label}). Restart to apply.`, "success", "Update Ready", 8000);
  } else if (state.status === "error") {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
    isSoftwareUpdatePaused = false;
    showToast(`Update download failed: ${state.error_message}`, "error", "Download Failed");
    const btnDownloadUpdate = document.getElementById("btn-download-update");
    const btnModalDownload = document.getElementById("btn-modal-download");
    if (btnDownloadUpdate) {
      btnDownloadUpdate.disabled = false;
      btnDownloadUpdate.innerHTML = `<span>Download & Install Update</span>`;
    }
    if (btnModalDownload) {
      btnModalDownload.disabled = false;
      btnModalDownload.innerHTML = `<span>Download & Install Now</span>`;
    }
    if (floatingWidget) floatingWidget.classList.add("hidden");
    if (headerPill) headerPill.classList.add("hidden");
  } else if (state.status === "idle") {
    _isSoftwareUpdateActive = false;
    _updateFallbackPoller.stop();
  }
}

async function pollSoftwareUpdateProgress() {
  try {
    const res = await fetch(`${API_BASE}/api/update/status`);
    const data = await res.json();
    if (data && data.download_state) {
      applySoftwareUpdateState(data.download_state, data.current_version);
    }
  } catch (err) {
    console.warn("Polling update status error:", err);
  }
}

async function applySoftwareUpdateAndRestart() {
  showToast("Staging update and restarting HUGUR Studio...", "info", "Restarting");
  try {
    await fetch(`${API_BASE}/api/update/apply`, { method: "POST" });
    setTimeout(() => {
      if (window.__TAURI__ && window.__TAURI__.core) {
        invokeTauri("app_window_exit");
      } else {
        window.location.reload();
      }
    }, 1200);
  } catch (err) {
    showToast(`Restart failed: ${err.message}`, "error");
  }
}

// Helpers
function escapeHtml(text) {
  if (!text) return "";
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function renderScrollableCodeRegion(contentHtml, options = {}) {
  const {
    label = "Scrollable code block",
    preClass = "",
    codeClass = "",
    wrapInCode = false,
  } = options || {};
  const normalizedLabel = String(label || "Scrollable code block").trim() || "Scrollable code block";
  const classes = ["a11y-scroll-region"];
  if (preClass) {
    for (const cls of String(preClass).trim().split(/\s+/)) {
      if (cls && !classes.includes(cls)) classes.push(cls);
    }
  }
  const inner = wrapInCode
    ? `<code${codeClass ? ` class="${escapeHtml(codeClass)}"` : ""}>${contentHtml}</code>`
    : contentHtml;
  return `<pre class="${escapeHtml(classes.join(" "))}" tabindex="0" role="region" aria-label="${escapeHtml(normalizedLabel)}">${inner}</pre>`;
}

function renderAccessibleTable(headersHtml, rowsHtml, options = {}) {
  const {
    wrapperClass = "md-table-wrap",
    tableClass = "md-table",
    caption = "Data table",
    ariaLabel = "",
    ariaLabelledBy = "",
  } = options || {};
  const safeCaption = String(caption || "Data table").trim() || "Data table";
  const wrapClasses = ["a11y-scroll-region"];
  if (wrapperClass) {
    for (const cls of String(wrapperClass).trim().split(/\s+/)) {
      if (cls && !wrapClasses.includes(cls)) wrapClasses.push(cls);
    }
  }
  const regionNameAttr = ariaLabelledBy
    ? `aria-labelledby="${escapeHtml(String(ariaLabelledBy).trim())}"`
    : `aria-label="${escapeHtml(String(ariaLabel || safeCaption).trim())}"`;
  const thead = `<thead><tr>${(Array.isArray(headersHtml) ? headersHtml : []).map((h) => `<th scope="col">${h}</th>`).join("")}</tr></thead>`;
  const tbody = `<tbody>${(Array.isArray(rowsHtml) ? rowsHtml : []).join("")}</tbody>`;
  const tableClassAttr = tableClass ? ` class="${escapeHtml(String(tableClass).trim())}"` : "";
  return `<div class="${escapeHtml(wrapClasses.join(" "))}" tabindex="0" role="region" ${regionNameAttr}><table${tableClassAttr}><caption class="sr-only">${escapeHtml(safeCaption)}</caption>${thead}${tbody}</table></div>`;
}

function _visPctClass(pct, invertHighGood = false) {
  const n = Number(pct) || 0;
  if (invertHighGood) return n >= 65 ? "good" : (n >= 35 ? "warn" : "crit");
  return n >= 88 ? "crit" : (n >= 70 ? "warn" : "good");
}

function renderRichVisualCard(v) {
  if (!v || typeof v !== "object") return "";
  const kind = String(v.kind || "").toLowerCase();

  if (kind === "wifi") {
    const ifaces = Array.isArray(v.interfaces) ? v.interfaces : [];
    const nets = Array.isArray(v.networks) ? v.networks : [];
    const conn = ifaces.find((i) => String(i.state || "").toLowerCase() === "connected");
    const heroSig = conn ? parseInt(String(conn.signal || "0").replace(/[^0-9]/g, ""), 10) || 0 : 0;

    let heroHtml = "";
    if (conn) {
      heroHtml = `
        <div class="hugur-visual-card">
          <div class="vis-card-head">
            <div>
              <div class="vis-card-title">${SVG_ICONS.globe} Connected Wi-Fi: <strong>${escapeHtml(conn.ssid || "Unknown")}</strong></div>
              <div class="vis-card-sub">${escapeHtml(conn.name || "Wi-Fi")} &bull; ${escapeHtml(conn.description || "Wireless Adapter")}</div>
            </div>
            <span class="vis-pill good">CONNECTED &bull; ${heroSig}%</span>
          </div>
          <div class="vis-meter-track mb-2">
            <div class="vis-meter-fill ${_visPctClass(heroSig, true)}" style="width: ${Math.min(100, Math.max(4, heroSig))}%;"></div>
          </div>
          <div class="vis-kpi-row">
            <div class="vis-kpi"><span class="vis-kpi-lbl">Band / Ch</span><span class="vis-kpi-val">${escapeHtml(conn.band || "-")} (Ch ${escapeHtml(conn.channel || "-")})</span></div>
            <div class="vis-kpi"><span class="vis-kpi-lbl">Radio</span><span class="vis-kpi-val">${escapeHtml(conn.radio_type || "-")}</span></div>
            <div class="vis-kpi"><span class="vis-kpi-lbl">Speed (Rx/Tx)</span><span class="vis-kpi-val">${escapeHtml(conn.rx_mbps || "-")} / ${escapeHtml(conn.tx_mbps || "-")} Mbps</span></div>
            <div class="vis-kpi"><span class="vis-kpi-lbl">Security</span><span class="vis-kpi-val">${escapeHtml(conn.authentication || "-")}</span></div>
            ${conn.rssi ? `<div class="vis-kpi"><span class="vis-kpi-lbl">RSSI</span><span class="vis-kpi-val">${escapeHtml(conn.rssi)} dBm</span></div>` : ""}
          </div>
        </div>
      `;
    } else {
      heroHtml = `
        <div class="hugur-visual-card">
          <div class="vis-card-head">
            <div class="vis-card-title">${SVG_ICONS.globe} Wi-Fi Adapter Status</div>
            <span class="vis-pill warn">NOT CONNECTED</span>
          </div>
        </div>
      `;
    }

    const netRows = nets.map((n) => {
      const pct = Number(n.max_signal_pct || 0);
      const isConn = conn && String(n.ssid || "").toLowerCase() === String(conn.ssid || "").toLowerCase();
      return `
        <div class="vis-net-row ${isConn ? "connected" : ""}">
          <div class="vis-net-main">
            <span class="vis-net-ssid">${escapeHtml(n.ssid || "(Hidden)")}</span>
            ${isConn ? `<span class="vis-pill good">Connected</span>` : `<span class="vis-pill muted">Available</span>`}
          </div>
          <div class="vis-net-meta">${escapeHtml(n.band || "-")} &bull; Ch ${escapeHtml(n.channel || "-")} &bull; ${escapeHtml(n.auth || "-")}</div>
          <div class="vis-net-sig">
            <div class="vis-meter-track compact"><div class="vis-meter-fill ${_visPctClass(pct, true)}" style="width: ${Math.min(100, Math.max(4, pct))}%;"></div></div>
            <span class="vis-sig-pct">${pct}%</span>
          </div>
        </div>
      `;
    }).join("");

    return `
      ${heroHtml}
      <div class="hugur-visual-card mt-2">
        <div class="vis-card-head">
          <div class="vis-card-title">Nearby Visible Wi-Fi Networks (${nets.length})</div>
        </div>
        <div class="vis-net-list">${netRows || `<div class="text-muted text-sm">No nearby Wi-Fi networks returned by adapter scan.</div>`}</div>
      </div>
    `;
  }

  if (kind === "disk" && Array.isArray(v.drives)) {
    const driveCards = v.drives.map((d) => `
      <div class="vis-kpi">
        <div class="flex-between mb-1">
          <strong>${escapeHtml(d.drive)}</strong>
          <span class="vis-pill ${_visPctClass(d.used_pct)}">${d.used_pct}% Used</span>
        </div>
        <div class="vis-meter-track compact mb-1">
          <div class="vis-meter-fill ${_visPctClass(d.used_pct)}" style="width: ${Math.min(100, Number(d.used_pct || 0))}%;"></div>
        </div>
        <div class="text-xs text-muted">${d.free_gb} GB free of ${d.total_gb} GB</div>
      </div>
    `).join("");
    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head"><div class="vis-card-title">${SVG_ICONS.layers} Local Disk &amp; Storage Volumes</div></div>
        <div class="vis-grid">${driveCards}</div>
      </div>
    `;
  }

  if (kind === "battery" && v.power) {
    const p = v.power;
    const pct = p.percent !== null && p.percent !== undefined ? Number(p.percent) : 100;
    const hasBatt = p.has_battery !== false;
    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head">
          <div class="vis-card-title">${SVG_ICONS.cpu} Power &amp; Battery Health</div>
          <span class="vis-pill ${p.ac_connected ? "good" : "warn"}">${p.ac_connected ? "AC Plugged In" : "On Battery"}</span>
        </div>
        ${hasBatt ? `
          <div class="vis-meter-track mb-2"><div class="vis-meter-fill ${_visPctClass(pct, true)}" style="width: ${pct}%;"></div></div>
          <div class="text-sm"><strong>${pct}%</strong> ${p.charging ? "(Charging)" : ""}</div>
        ` : `<div class="text-sm text-muted">Desktop AC Power Source (no internal battery).</div>`}
      </div>
    `;
  }

  if (kind === "github") {
    const runs = Array.isArray(v.ci_runs) ? v.ci_runs : [];
    const prs = Array.isArray(v.prs) ? v.prs : [];
    const branches = Array.isArray(v.branches) ? v.branches : [];
    const repoUrl = v.repo_url ? sanitizeUrl(v.repo_url) : "";
    const runHtml = runs.map((r) => {
      const concl = String(r.conclusion || r.status || "unknown").toLowerCase();
      const cls = concl === "success" ? "good" : (concl === "failure" || concl === "cancelled" ? "crit" : "warn");
      const href = r.html_url ? sanitizeUrl(r.html_url) : "#";
      return `
        <div class="vis-net-row">
          <div class="vis-net-main">
            <a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(r.name || "Workflow")}</a>
            <span class="vis-pill ${cls}">${escapeHtml((r.conclusion || r.status || "pending").toUpperCase())}</span>
          </div>
          <div class="vis-net-meta">Branch: <code>${escapeHtml(r.branch || "-")}</code> &bull; ${escapeHtml(r.event || "push")} &bull; #${escapeHtml(String(r.run_number || ""))}</div>
        </div>
      `;
    }).join("");
    const prHtml = prs.map((pr) => `
      <div class="vis-net-row">
        <div class="vis-net-main">
          <a href="${escapeHtml(sanitizeUrl(pr.html_url || "#"))}" target="_blank" rel="noopener noreferrer" class="vis-link">#${escapeHtml(String(pr.number || ""))} ${escapeHtml(pr.title || "")}</a>
          <span class="vis-pill ${pr.state === "open" ? "good" : "muted"}">${escapeHtml(String(pr.state || "open").toUpperCase())}</span>
        </div>
        <div class="vis-net-meta">${escapeHtml(pr.head || "")} &rarr; ${escapeHtml(pr.base || "")} (${escapeHtml(pr.user || "")})</div>
      </div>
    `).join("");

    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head">
          <div>
            <div class="vis-card-title">${SVG_ICONS.globe} GitHub / Git: <strong>${escapeHtml(v.repo || v.title || "Workspace")}</strong></div>
            ${repoUrl ? `<div class="vis-card-sub"><a href="${escapeHtml(repoUrl)}" target="_blank" rel="noopener noreferrer" class="vis-link">${escapeHtml(repoUrl)}</a></div>` : ""}
          </div>
          ${v.branch ? `<span class="vis-pill good">${escapeHtml(v.branch)}</span>` : ""}
        </div>
        ${v.dirty_count !== undefined ? `
          <div class="vis-kpi-row mb-2">
            <div class="vis-kpi"><span class="vis-kpi-lbl">Changed Files</span><span class="vis-kpi-val">${Number(v.dirty_count || 0)}</span></div>
            ${v.ahead !== undefined ? `<div class="vis-kpi"><span class="vis-kpi-lbl">Ahead / Behind</span><span class="vis-kpi-val">+${Number(v.ahead || 0)} / -${Number(v.behind || 0)}</span></div>` : ""}
            ${branches.length ? `<div class="vis-kpi"><span class="vis-kpi-lbl">Local Branches</span><span class="vis-kpi-val">${branches.length}</span></div>` : ""}
          </div>
        ` : ""}
        ${runHtml ? `<div class="vis-subhead mt-2">GitHub Actions CI Runs (${runs.length})</div><div class="vis-net-list">${runHtml}</div>` : ""}
        ${prHtml ? `<div class="vis-subhead mt-2">Pull Requests (${prs.length})</div><div class="vis-net-list">${prHtml}</div>` : ""}
      </div>
    `;
  }

  if (kind === "terminal") {
    const ok = Number(v.exit_code ?? (v.success ? 0 : 1)) === 0;
    const outText = String(v.stdout || v.output || "").trim();
    const errText = String(v.stderr || "").trim();
    const shellName = String(v.shell || "TERMINAL").toUpperCase();
    return `
      <div class="hugur-visual-card">
        <div class="vis-card-head">
          <div>
            <div class="vis-card-title">${SVG_ICONS.dev} ${escapeHtml(shellName)} Task</div>
            <div class="vis-card-sub font-mono-target">${escapeHtml(v.command || "")}</div>
          </div>
          <span class="vis-pill ${ok ? "good" : "crit"}">EXIT ${escapeHtml(String(v.exit_code ?? (ok ? 0 : 1)))} &bull; ${Number(v.duration_ms || 0)}ms</span>
        </div>
        ${v.cwd ? `<div class="text-xs text-muted mb-2">Directory: <code>${escapeHtml(v.cwd)}</code></div>` : ""}
        ${renderScrollableCodeRegion(escapeHtml(outText || errText || "(No terminal output)"), {
          preClass: "vis-terminal-out font-mono-target",
          label: `${shellName} task output`,
        })}
      </div>
    `;
  }

  if (kind === "terminal_dev_server") {
    const srvUrl = v.url ? sanitizeUrl(v.url) : "";
    const prevBadge = (v.preview && v.preview.ok)
      ? `<span class="badge badge-subtle">HTTP ${escapeHtml(String(v.preview.status_code || 200))} &bull; ${escapeHtml(v.preview.title || "Ready")}</span>`
      : "";
    return `
      <div class="hugur-visual-card">
        <div class="dev-server-bar">
          <div>
            <div class="vis-card-title">${SVG_ICONS.dev} Dev Server Running (PID ${escapeHtml(String(v.pid || ""))})</div>
            <div class="vis-card-sub font-mono-target">${escapeHtml(v.command || "")}</div>
          </div>
          <div class="flex-center-gap">
            <span class="dev-server-url-slot flex-center-gap">
              ${srvUrl ? `<button type="button" class="btn btn-primary btn-xs btn-open-dev-preview" data-url="${escapeHtml(srvUrl)}">Open ${escapeHtml(v.url)}</button>` : `<span class="vis-pill good">RUNNING</span>`}
            </span>
            ${prevBadge}
            ${v.server_id ? `<button type="button" class="btn btn-secondary btn-xs btn-refresh-dev-preview" data-server-id="${escapeHtml(v.server_id)}">Check Link</button>` : ""}
            ${v.server_id ? `<button type="button" class="btn btn-secondary btn-xs btn-stop-dev-server" data-server-id="${escapeHtml(v.server_id)}">Stop Server</button>` : ""}
          </div>
        </div>
        ${v.cwd ? `<div class="text-xs text-muted mb-2">Directory: <code>${escapeHtml(v.cwd)}</code></div>` : ""}
        ${renderScrollableCodeRegion(escapeHtml(String(v.stdout || "Dev server started in background.")), {
          preClass: "vis-terminal-out font-mono-target",
          label: "Dev server terminal output",
        })}
      </div>
    `;
  }

  return "";
}

function _renderColorProgressBar(pct, inverse = false, note = "") {
  const cleanPct = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  let cls = "meter-good";
  if (inverse) {
    cls = cleanPct >= 88 ? "meter-crit" : (cleanPct >= 68 ? "meter-warn" : "meter-good");
  } else {
    cls = cleanPct >= 70 ? "meter-good" : (cleanPct >= 40 ? "meter-warn" : "meter-crit");
  }
  const safeNote = note ? ` <span class="chat-meter-note">${escapeHtml(note)}</span>` : "";
  return `<span class="chat-meter-wrap" title="${cleanPct}%"><span class="chat-meter-track"><span class="chat-meter-fill ${cls}" style="width: ${Math.max(4, cleanPct)}%;"></span></span><span class="chat-meter-pct ${cls}">${cleanPct}%</span>${safeNote}</span>`;
}

function _applyInlineMd(rawEscaped) {
  let s = rawEscaped;
  // Convert legacy `[#####]` / `[###..]` or colored emoji percentage badges to crisp Red/Yellow/Green bars
  const barSpans = [];
  s = s.replace(
    /(?:<strong>)?(\d{1,3})%(?:<\/strong>)?\s*(?:`)?\[([#.]{3,10})\](?:`)?/gi,
    (_, pctStr) => {
      const idx = barSpans.length;
      barSpans.push(_renderColorProgressBar(parseInt(pctStr, 10), false));
      return `__COLOR_BAR_${idx}__`;
    }
  );
  s = s.replace(/`?\[(#+)(\.*)\]`?/g, (_, hashes, dots) => {
    const total = Math.max(1, hashes.length + dots.length);
    const pct = Math.round((hashes.length / total) * 100);
    const idx = barSpans.length;
    barSpans.push(_renderColorProgressBar(pct, false));
    return `__COLOR_BAR_${idx}__`;
  });
  s = s.replace(/(?:🟢|🟡|🔴)\s*(\d{1,3})%(?:\s*\((Strong|Fair|Weak)\))?/gi, (_, pctStr, lbl) => {
    const idx = barSpans.length;
    barSpans.push(_renderColorProgressBar(parseInt(pctStr, 10), false, lbl || ""));
    return `__COLOR_BAR_${idx}__`;
  });
  // Inline code first (protect inner chars cleanly)
  const codeSpans = [];
  s = s.replace(/`([^`]+)`/g, (_, inner) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code class="font-mono-target">${inner}</code>`);
    return `__INLINE_CODE_${idx}__`;
  });
  // Markdown links [text](url)
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, lbl, rawUrl) => {
    const clean = sanitizeUrl(rawUrl.replace(/&amp;/g, "&"));
    return `<a href="${escapeHtml(clean)}" target="_blank" rel="noopener noreferrer">${lbl}</a>`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  s = s.replace(/__INLINE_CODE_(\d+)__/g, (_, idx) => codeSpans[Number(idx)] || "");
  s = s.replace(/__COLOR_BAR_(\d+)__/g, (_, idx) => barSpans[Number(idx)] || "");
  return s;
}

function _isMdTableRow(line) {
  const t = line.trim();
  return t.startsWith("|") && t.endsWith("|") && t.split("|").length >= 3;
}

function _isMdTableSep(line) {
  const t = line.trim();
  if (!t.includes("|") || !t.includes("-")) return false;
  return /^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(t);
}

function _splitTableCells(line) {
  const inner = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return inner.split("|").map((c) => c.trim());
}

function formatMarkdown(text) {
  if (!text) return "";
  // Extract fenced code blocks before escaping/block parsing
  const codeBlocks = [];
  const withPlaceholders = String(text).replace(/```([a-zA-Z0-9_\-]*)\r?\n([\s\S]*?)```/g, (_, lang, code) => {
    const rawLang = (lang || "").trim();
    const language = escapeHtml(rawLang || "code");
    const codeRegion = renderScrollableCodeRegion(escapeHtml(code.trim()), {
      label: rawLang ? `Code block (${rawLang})` : "Code block",
      wrapInCode: true,
      codeClass: `language-${rawLang || "code"} font-mono-target`,
    });
    const idx = codeBlocks.length;
    codeBlocks.push(`
      <div class="code-block-wrapper">
        <div class="code-block-header">
          <span class="code-lang font-mono-target">${language}</span>
          <button type="button" class="btn-copy-code" data-action="copy-code-block" title="Copy code block">
            <svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            <span>Copy</span>
          </button>
        </div>
        ${codeRegion}
      </div>
    `);
    return `\n__CODE_BLOCK_${idx}__\n`;
  });

  const lines = escapeHtml(withPlaceholders).split(/\r?\n/);
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    const cbMatch = trimmed.match(/^__CODE_BLOCK_(\d+)__$/);
    if (cbMatch) {
      out.push(codeBlocks[Number(cbMatch[1])] || "");
      i++;
      continue;
    }

    // Markdown Table
    if (i + 1 < lines.length && _isMdTableRow(rawLine) && _isMdTableSep(lines[i + 1])) {
      const headers = _splitTableCells(rawLine);
      i += 2;
      const rows = [];
      while (i < lines.length && _isMdTableRow(lines[i])) {
        rows.push(_splitTableCells(lines[i]));
        i++;
      }
      const headerCells = headers.map((h) => _applyInlineMd(h));
      const bodyRows = rows.map((r) => `<tr>${r.map((c, cIdx) => {
        const hdr = String(headers[cIdx] || "").toLowerCase();
        const plainCell = String(c || "").replace(/<[^>]+>/g, "").trim();
        const pctOnly = plainCell.match(/^(\d{1,3}(?:\.\d+)?)%$/);
        if (pctOnly && /(signal|usage|used|battery|health|load|progress|confidence|score)/.test(hdr)) {
          const inv = /(usage|used|load)/.test(hdr);
          return `<td>${_renderColorProgressBar(parseFloat(pctOnly[1]), inv)}</td>`;
        }
        return `<td>${_applyInlineMd(c)}</td>`;
      }).join("")}</tr>`);
      out.push(renderAccessibleTable(headerCells, bodyRows, {
        wrapperClass: "md-table-wrap",
        tableClass: "md-table",
        caption: "Chat data table",
        ariaLabel: "Chat data table",
      }));
      continue;
    }

    // Horizontal Rule
    if (/^[-*_]{3,}$/.test(trimmed)) {
      out.push("<hr />");
      i++;
      continue;
    }

    // Headings
    if (trimmed.startsWith("#### ")) {
      out.push(`<h4>${_applyInlineMd(trimmed.slice(5))}</h4>`);
      i++;
      continue;
    }
    if (trimmed.startsWith("### ")) {
      out.push(`<h3>${_applyInlineMd(trimmed.slice(4))}</h3>`);
      i++;
      continue;
    }
    if (trimmed.startsWith("## ")) {
      out.push(`<h2>${_applyInlineMd(trimmed.slice(3))}</h2>`);
      i++;
      continue;
    }
    if (trimmed.startsWith("# ")) {
      out.push(`<h2>${_applyInlineMd(trimmed.slice(2))}</h2>`);
      i++;
      continue;
    }

    // Blockquote
    if (trimmed.startsWith("&gt; ")) {
      const bq = [];
      while (i < lines.length && lines[i].trim().startsWith("&gt; ")) {
        bq.push(_applyInlineMd(lines[i].trim().slice(5)));
        i++;
      }
      out.push(`<blockquote>${bq.join("<br />")}</blockquote>`);
      continue;
    }

    // Unordered list
    if (/^[-*]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        items.push(`<li>${_applyInlineMd(lines[i].trim().replace(/^[-*]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul class="md-list">${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(`<li>${_applyInlineMd(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol class="md-list">${items.join("")}</ol>`);
      continue;
    }

    // Paragraph block (accumulate consecutive plain lines until blank or block start)
    const para = [];
    while (i < lines.length) {
      const l = lines[i].trim();
      if (
        !l ||
        /^__CODE_BLOCK_\d+__$/.test(l) ||
        /^#{1,4}\s/.test(l) ||
        /^[-*_]{3,}$/.test(l) ||
        l.startsWith("&gt; ") ||
        /^[-*]\s+/.test(l) ||
        /^\d+\.\s+/.test(l) ||
        (i + 1 < lines.length && _isMdTableRow(lines[i]) && _isMdTableSep(lines[i + 1]))
      ) {
        break;
      }
      para.push(_applyInlineMd(l));
      i++;
    }
    if (para.length) {
      out.push(`<p>${para.join("<br />")}</p>`);
    }
  }

  return out.join("\n");
}

// Clipboard & Regenerate Utilities
function copyToClipboard(content, btnEl) {
  if (!content) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(content).then(() => {
      onCopySuccess(btnEl);
    }).catch(() => {
      fallbackCopy(content, btnEl);
    });
  } else {
    fallbackCopy(content, btnEl);
  }
}

function fallbackCopy(content, btnEl) {
  try {
    const ta = document.createElement("textarea");
    ta.value = content;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
    onCopySuccess(btnEl);
  } catch (e) {
    showToast("Could not copy to clipboard", "error");
  }
}

function onCopySuccess(btnEl) {
  showToast("Copied to clipboard!", "success");
  if (btnEl) {
    const originalText = btnEl.innerHTML;
    btnEl.innerHTML = `<svg class="btn-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg> <span>Copied!</span>`;
    btnEl.classList.add("copied");
    setTimeout(() => {
      btnEl.innerHTML = originalText;
      btnEl.classList.remove("copied");
    }, 2000);
  }
}

function copyCodeBlock(btn) {
  const wrapper = btn.closest(".code-block-wrapper");
  const codeEl = wrapper ? wrapper.querySelector("code") : null;
  const text = codeEl ? codeEl.innerText : "";
  if (!text) return;
  copyToClipboard(text, btn);
}

// Delegated click handler for dynamic UI controls under strict script-src 'self' CSP
document.addEventListener("click", (e) => {
  if (!e.target || typeof e.target.closest !== "function") return;

  const copyBtn = e.target.closest(".btn-copy-code, [data-action='copy-code-block']");
  if (copyBtn) {
    copyCodeBlock(copyBtn);
    return;
  }

  const removeAttBtn = e.target.closest("[data-action='remove-chat-attachment']");
  if (removeAttBtn) {
    const idx = Number(removeAttBtn.dataset.attIdx);
    if (!Number.isNaN(idx)) {
      removeChatAttachment(idx);
    }
    return;
  }

  const deactivateColBtn = e.target.closest("[data-action='deactivate-rag-collection']");
  if (deactivateColBtn) {
    deactivateRagCollection(deactivateColBtn.dataset.colId || "");
    return;
  }

  const fitModeBtn = e.target.closest("[data-action='set-chat-attachment-fit-mode']");
  if (fitModeBtn) {
    const idx = Number(fitModeBtn.dataset.attIdx);
    const mode = fitModeBtn.dataset.fitMode;
    if (!Number.isNaN(idx) && mode) {
      setChatAttachmentFitMode(idx, mode);
    }
    return;
  }

  const toggleDockBtn = e.target.closest("[data-action='toggle-attachment-inspector-dock']");
  if (toggleDockBtn) {
    toggleAttachmentInspectorDock();
    return;
  }

  const teamFilePill = e.target.closest("[data-action='open-team-file']");
  if (teamFilePill) {
    const projectPath = teamFilePill.dataset.projectPath || "";
    const filePath = teamFilePill.dataset.filePath || "";
    switchTab("projects");
    openProjectFile(projectPath, filePath);
    return;
  }

  const genImg = e.target.closest("[data-action='open-generated-image']");
  if (genImg) {
    const imgUrl = sanitizeImageDataUrl(genImg.dataset.imageUrl || genImg.getAttribute("src") || "");
    if (imgUrl) {
      window.open(imgUrl, "_blank");
    }
    return;
  }

  const createFirstFileBtn = e.target.closest("[data-action='create-first-file']");
  if (createFirstFileBtn) {
    if (btnNewFile) btnNewFile.click();
  }
});

function regeneratePrompt(promptToRetry) {
  const p = promptToRetry || lastSentPrompt;
  if (!p) {
    showToast("No previous instruction to regenerate", "info");
    return;
  }
  chatInput.value = p;
  chatForm.dispatchEvent(new Event("submit"));
}


// 12. Native Desktop Context Menu & Browser Action Interception
let executeWebSearch = null; // Bound by setupWebSearch

function setupDesktopContextMenu() {
  const ctxMenu = document.getElementById("desktop-context-menu");
  const ctxCopy = document.getElementById("ctx-copy");
  const ctxCut = document.getElementById("ctx-cut");
  const ctxPaste = document.getElementById("ctx-paste");
  const ctxWebSearch = document.getElementById("ctx-web-search");
  const ctxSearchDivider = document.getElementById("ctx-search-divider");
  const ctxSelectAll = document.getElementById("ctx-select-all");

  let activeTarget = null;
  let activeSelectedText = "";

  function getMenuItems() {
    return ctxMenu ? Array.from(ctxMenu.querySelectorAll(".ctx-item")) : [];
  }

  function getFocusableItems() {
    return getMenuItems().filter((btn) => btn.style.display !== "none" && !btn.disabled);
  }

  function setRovingFocus(targetBtn) {
    getMenuItems().forEach((btn) => {
      btn.setAttribute("tabindex", btn === targetBtn ? "0" : "-1");
    });
    if (targetBtn) targetBtn.focus();
  }

  function hideContextMenu(options = {}) {
    if (!ctxMenu || ctxMenu.classList.contains("hidden")) return;
    const { restoreFocus = false } = options || {};
    ctxMenu.classList.add("hidden");
    getMenuItems().forEach((btn) => btn.setAttribute("tabindex", "-1"));
    if (restoreFocus && activeTarget && activeTarget.isConnected && typeof activeTarget.focus === "function") {
      activeTarget.focus();
    }
  }

  // Intercept Right-Click Globally to Eliminate Browser Devtools/Save-As Menu
  window.addEventListener("contextmenu", (e) => {
    e.preventDefault(); // Eliminates default browser context menu (Inspect, Save as, etc.)

    activeTarget = e.target;
    activeSelectedText = window.getSelection() ? window.getSelection().toString().trim() : "";

    const isEditable = activeTarget && (
      activeTarget.tagName === "INPUT" ||
      activeTarget.tagName === "TEXTAREA" ||
      activeTarget.isContentEditable
    );

    // If neither editable nor has selected text, keep clean desktop window feel (no popup)
    if (!isEditable && !activeSelectedText) {
      hideContextMenu({ restoreFocus: false });
      return;
    }

    if (!ctxMenu) return;

    // Toggle menu actions
    if (ctxCut) ctxCut.style.display = isEditable ? "flex" : "none";
    if (ctxPaste) ctxPaste.style.display = isEditable ? "flex" : "none";
    if (ctxCopy) ctxCopy.disabled = !activeSelectedText && !isEditable;

    if (activeSelectedText) {
      if (ctxWebSearch) {
        ctxWebSearch.style.display = "flex";
        const shortQ = activeSelectedText.length > 20 ? activeSelectedText.slice(0, 18) + "..." : activeSelectedText;
        const textSpan = document.getElementById("ctx-web-search-text");
        if (textSpan) textSpan.textContent = `Search Web for "${shortQ}"`;
      }
      if (ctxSearchDivider) ctxSearchDivider.style.display = "block";
    } else {
      if (ctxWebSearch) ctxWebSearch.style.display = "none";
      if (ctxSearchDivider) ctxSearchDivider.style.display = "none";
    }

    // Position context menu
    ctxMenu.classList.remove("hidden");
    const menuWidth = ctxMenu.offsetWidth || 200;
    const menuHeight = ctxMenu.offsetHeight || 160;
    let posX = e.clientX;
    let posY = e.clientY;

    // Keyboard-triggered contextmenu (Shift+F10 / ContextMenu key) reports (0, 0)
    if (posX === 0 && posY === 0 && activeTarget && typeof activeTarget.getBoundingClientRect === "function") {
      const rect = activeTarget.getBoundingClientRect();
      posX = rect.left + Math.min(24, rect.width / 2);
      posY = rect.bottom + 4;
    }

    if (posX + menuWidth > window.innerWidth) posX = window.innerWidth - menuWidth - 8;
    if (posY + menuHeight > window.innerHeight) posY = window.innerHeight - menuHeight - 8;

    ctxMenu.style.left = `${Math.max(8, posX)}px`;
    ctxMenu.style.top = `${Math.max(8, posY)}px`;

    // Move roving focus to the first visible enabled item
    const focusable = getFocusableItems();
    if (focusable.length > 0) {
      setRovingFocus(focusable[0]);
    }
  });

  // Keyboard navigation within context menu (WAI-ARIA APG Menu pattern)
  ctxMenu?.addEventListener("keydown", (e) => {
    if (ctxMenu.classList.contains("hidden")) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      hideContextMenu({ restoreFocus: true });
      return;
    }

    if (e.key === "Tab") {
      e.preventDefault();
      hideContextMenu({ restoreFocus: true });
      return;
    }

    const focusable = getFocusableItems();
    if (focusable.length === 0) return;

    const currentIndex = focusable.indexOf(document.activeElement);

    if (e.key === "ArrowDown") {
      e.preventDefault();
      const nextIndex = currentIndex === -1 ? 0 : (currentIndex + 1) % focusable.length;
      setRovingFocus(focusable[nextIndex]);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const prevIndex = currentIndex === -1 ? focusable.length - 1 : (currentIndex - 1 + focusable.length) % focusable.length;
      setRovingFocus(focusable[prevIndex]);
    } else if (e.key === "Home") {
      e.preventDefault();
      setRovingFocus(focusable[0]);
    } else if (e.key === "End") {
      e.preventDefault();
      setRovingFocus(focusable[focusable.length - 1]);
    }
  });

  // Hide context menu on click, blur, or resize
  window.addEventListener("click", () => hideContextMenu({ restoreFocus: false }));
  window.addEventListener("blur", () => hideContextMenu({ restoreFocus: false }));
  window.addEventListener("resize", () => hideContextMenu({ restoreFocus: false }));

  // Context Actions
  ctxCopy?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeSelectedText) {
      copyToClipboard(activeSelectedText);
    } else if (activeTarget && typeof activeTarget.value === "string") {
      copyToClipboard(activeTarget.value);
    }
  });

  ctxCut?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.value === "string") {
      const start = activeTarget.selectionStart || 0;
      const end = activeTarget.selectionEnd || activeTarget.value.length;
      const sel = activeTarget.value.substring(start, end);
      if (sel) {
        copyToClipboard(sel);
        activeTarget.setRangeText("", start, end, "end");
        activeTarget.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
  });

  ctxPaste?.addEventListener("click", async () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.value === "string") {
      try {
        const text = await navigator.clipboard?.readText();
        if (text) {
          const start = activeTarget.selectionStart || activeTarget.value.length;
          const end = activeTarget.selectionEnd || start;
          activeTarget.setRangeText(text, start, end, "end");
          activeTarget.dispatchEvent(new Event("input", { bubbles: true }));
        }
      } catch (err) {
        showToast("Please press Ctrl+V to paste into field", "info");
      }
    }
  });

  ctxWebSearch?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: false });
    if (activeSelectedText) {
      switchTab("chat");
      if (chatInput) {
        chatInput.value = `/web ${activeSelectedText}`;
        chatInput.focus();
      }
    }
  });

  ctxSelectAll?.addEventListener("click", () => {
    hideContextMenu({ restoreFocus: true });
    if (activeTarget && typeof activeTarget.select === "function") {
      activeTarget.focus();
      activeTarget.select();
    } else {
      window.getSelection()?.selectAllChildren(document.body);
    }
  });

  // Desktop Global Shortcuts & Browser Interceptions
  window.addEventListener("keydown", (e) => {
    // 1. Toggle Light / Dark Mode: Ctrl + Shift + D (Ctrl + Shift + L is dedicated to Developer Logs)
    if (e.ctrlKey && e.shiftKey && (e.key === "D" || e.key === "d")) {
      e.preventDefault();
      const next = (currentColorMode === "light") ? "dark" : "light";
      setColorMode(next);
      showToast(`Switched to ${next.toUpperCase()} mode theme!`, "info", "Theme Changed");
      return;
    }

    // 1b. Toggle Sidebar Rail: Ctrl + B
    if (e.ctrlKey && !e.shiftKey && !e.altKey && (e.key === "b" || e.key === "B")) {
      e.preventDefault();
      toggleSidebarCollapse();
      return;
    }

    // 2. Focus Chat: Ctrl + K
    if (e.ctrlKey && (e.key === "k" || e.key === "K")) {
      e.preventDefault();
      switchTab("chat");
      chatInput?.focus();
      return;
    }

    // 3. Tab switching shortcuts: Ctrl + 1..8 (when not typing in an input)
    if (e.ctrlKey && !e.shiftKey && !e.altKey && e.key >= "1" && e.key <= "8") {
      const isInput = e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA");
      if (!isInput) {
        e.preventDefault();
        const tabs = ["chat", "cowork", "projects", "skills", "models", "cloud", "developer", "settings"];
        const idx = parseInt(e.key, 10) - 1;
        if (tabs[idx]) {
          switchTab(tabs[idx]);
        }
        return;
      }
    }

    // 4. Block Developer Tools and Save-As Browser Key Shortcuts
    if (
      e.key === "F12" ||
      (e.ctrlKey && e.shiftKey && ["I", "i", "J", "j", "C", "c"].includes(e.key)) ||
      (e.ctrlKey && ["u", "U", "s", "S", "p", "P"].includes(e.key))
    ) {
      // Allow Ctrl+S specifically inside code editor to save file
      if ((e.key === "s" || e.key === "S") && currentTab === "projects" && !btnSaveFile?.disabled) {
        e.preventDefault();
        btnSaveFile?.click();
        return;
      }
      e.preventDefault();
    }
  });

  // Cowork Subnav Switcher
  window.switchCoworkSubnav = function(subview) {
    document.querySelectorAll(".cowork-subnav-btn").forEach(btn => {
      if (btn.getAttribute("data-subview") === subview) {
        btn.classList.add("active");
      } else {
        btn.classList.remove("active");
      }
    });

    const subviews = ["sessions", "team", "deliverables", "memory"];
    subviews.forEach(s => {
      const el = document.getElementById(`cowork-subview-${s}`);
      if (el) {
        if (s === subview) {
          el.classList.remove("hidden");
        } else {
          el.classList.add("hidden");
        }
      }
    });

    if (subview === "team") {
      loadTeamRoster();
    } else if (subview === "sessions") {
      fetchOfficeStatusOnce(_activeOfficeRunId, "");
      if (_lastOfficeState) {
        requestAnimationFrame(() => renderOfficeWires(_lastOfficeState.current_handoff || null));
      }
    }
  };

  function initCoworkSubnav() {
    document.querySelectorAll(".cowork-subnav-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-subview");
        if (target) switchCoworkSubnav(target);
      });
    });
  }
  initCoworkSubnav();

  // Attach Cowork UI Handlers
  document.getElementById("btn-refresh-cowork")?.addEventListener("click", () => {
    loadCoworkData();
    loadTeamRoster();
  });

  document.getElementById("btn-cowork-mount-folder")?.addEventListener("click", async () => {
    try {
      const res = await fetch("http://127.0.0.1:8765/api/utils/select_folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "Select Local Folder to Mount in Cowork" })
      });
      const data = await res.json();
      if (data.success && data.path) {
        await fetch("http://127.0.0.1:8765/api/cowork/folders/connect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: data.path, name: data.name || "Workspace" })
        });
        showToast(`Mounted folder '${data.name || data.path}' into Cowork!`, "success", "Folder Connected");
        loadCoworkData();
      }
    } catch (err) {
      showToast(`Error mounting folder: ${err}`, "error", "Mount Failed");
    }
  });

  // Unified Run Composer Advanced Options: Folder & Model Selectors
  const coworkFolderSelect = document.getElementById("cowork-run-folder");
  const btnCoworkBrowseFolder = document.getElementById("btn-cowork-browse-folder");
  const coworkFolderHint = document.getElementById("cowork-run-folder-hint");

  window.populateCoworkRunComposerSelectors = function populateCoworkRunComposerSelectors() {
    if (coworkFolderSelect) {
      const prevVal = coworkFolderSelect.value;
      coworkFolderSelect.innerHTML = `<option value="">Use Active Project Directory</option>`;
      if (activeProjectPath) {
        const opt = document.createElement("option");
        opt.value = activeProjectPath;
        opt.textContent = `Active Project: ${activeProjectName || activeProjectPath}`;
        opt.selected = !prevVal || pathsMatch(prevVal, activeProjectPath);
        coworkFolderSelect.appendChild(opt);
        if (coworkFolderHint) {
          coworkFolderHint.textContent = `Active target: ${activeProjectPath}`;
        }
      } else if (coworkFolderHint) {
        coworkFolderHint.textContent = "Defaults to the active project directory in the top bar.";
      }
      fetch(`${API_BASE}/api/cowork/folders`)
        .then((r) => r.json())
        .then((d) => {
          if (d.success && Array.isArray(d.folders)) {
            d.folders.forEach((f) => {
              if (f.host_path && f.host_path !== activeProjectPath) {
                const opt = document.createElement("option");
                opt.value = f.host_path;
                opt.textContent = `Mounted: ${f.name} (${f.host_path})`;
                if (prevVal && pathsMatch(prevVal, f.host_path)) opt.selected = true;
                coworkFolderSelect.appendChild(opt);
              }
            });
          }
        })
        .catch(() => {});
    }

    const modelSel = document.getElementById("cowork-run-model");
    if (modelSel) {
      const prevModel = modelSel.value || "";
      modelSel.innerHTML = buildGroupedModelOptionsHtml(prevModel, true, availableModels);
    }
  };

  coworkFolderSelect?.addEventListener("change", () => {
    const val = coworkFolderSelect.value;
    if (coworkFolderHint) {
      coworkFolderHint.textContent = val
        ? `Target folder override: ${val}`
        : "Defaults to the active project directory in the top bar.";
    }
    if (teamTargetProjNote) {
      if (val) {
        teamTargetProjNote.textContent = `Target: ${val}`;
      } else if (activeProjectPath && activeProjectName) {
        teamTargetProjNote.textContent = `Target: ${activeProjectName} (${activeProjectPath})`;
      } else {
        teamTargetProjNote.textContent = "Target: Active project directory";
      }
    }
  });

  btnCoworkBrowseFolder?.addEventListener("click", async () => {
    try {
      const origHtml = btnCoworkBrowseFolder.innerHTML;
      btnCoworkBrowseFolder.disabled = true;
      btnCoworkBrowseFolder.innerHTML = "<span>Browsing...</span>";
      const picked = await openNativeFolderDialog("Select Cowork Workspace Folder", activeProjectPath || "");
      btnCoworkBrowseFolder.disabled = false;
      btnCoworkBrowseFolder.innerHTML = origHtml;

      if (picked && picked.path) {
        const folderPath = picked.path;
        const folderName = picked.name || folderPath.split(/[\/\\]/).filter(Boolean).pop() || "Workspace";

        let found = false;
        if (coworkFolderSelect) {
          for (let i = 0; i < coworkFolderSelect.options.length; i++) {
            if (pathsMatch(coworkFolderSelect.options[i].value, folderPath)) {
              coworkFolderSelect.selectedIndex = i;
              found = true;
              break;
            }
          }
          if (!found) {
            const opt = document.createElement("option");
            opt.value = folderPath;
            opt.textContent = `Selected: ${folderName} (${folderPath})`;
            opt.selected = true;
            coworkFolderSelect.appendChild(opt);
          }
        }
        if (coworkFolderHint) {
          coworkFolderHint.textContent = `Target folder override: ${folderPath}`;
        }
        if (teamTargetProjNote) {
          teamTargetProjNote.textContent = `Target: ${folderName} (${folderPath})`;
        }
        showToast(`Workspace folder selected: ${folderName}`, "success", "Folder Selected");

        fetch(`${API_BASE}/api/cowork/folders/connect`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: folderPath, name: folderName }),
        }).then(() => loadCoworkData()).catch(() => {});
      }
    } catch (err) {
      console.error("Browse folder error:", err);
      showToast(`Error browsing folder: ${err}`, "error", "Browse Failed");
    }
  });


  // Modal Handlers for Author Writing Style & Tone Calibration
  const styleModal = document.getElementById("writing-style-modal");
  const styleModalForm = document.getElementById("writing-style-modal-form");
  const btnCloseStyleModal = document.getElementById("btn-close-style-modal");
  const btnCancelStyleModal = document.getElementById("btn-cancel-style-modal");

  function openStyleModal() {
    if (!styleModal) return;
    const sampleInp = document.getElementById("style-modal-samples");
    if (sampleInp) sampleInp.value = "";
    styleModal.classList.remove("hidden");
    sampleInp?.focus();
  }

  function closeStyleModal() {
    if (styleModal) styleModal.classList.add("hidden");
  }

  document.getElementById("btn-cowork-voice-setup")?.addEventListener("click", openStyleModal);
  btnCloseStyleModal?.addEventListener("click", closeStyleModal);
  btnCancelStyleModal?.addEventListener("click", closeStyleModal);
  styleModal?.addEventListener("click", (e) => {
    if (e.target === styleModal) closeStyleModal();
  });

  styleModalForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const samples = document.getElementById("style-modal-samples")?.value?.trim();
    const tone = document.getElementById("style-modal-tone")?.value || "concise, direct, technical";

    if (!samples || samples.length < 20) {
      showToast("Please provide at least 20 characters of authentic writing.", "info", "Calibration");
      return;
    }

    try {
      const res = await fetch("http://127.0.0.1:8765/api/cowork/voice/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ samples: [samples], tone })
      });
      const data = await res.json();
      if (data.success) {
        showToast("Author writing style & tone persona successfully calibrated!", "success", "Style Calibrated");
        closeStyleModal();
        loadCoworkData();
      } else {
        showToast(`Calibration error: ${data.error || "Unknown error"}`, "error", "Style Error");
      }
    } catch (err) {
      showToast(`Error calibrating style: ${err}`, "error", "Style Error");
    }
  });
}

// ============================================================================
// PAI Cowork Workstation UI Controller
// ============================================================================

async function loadCoworkData() {
  const foldersList = document.getElementById("cowork-folders-list");
  const memoryList = document.getElementById("cowork-memory-list");
  const memoryCount = document.getElementById("cowork-memory-count");
  const tasksTable = document.getElementById("cowork-tasks-table");

  if (!foldersList && !memoryList && !tasksTable) return;

  // 1. Load Connected Folders
  try {
    const res = await fetch("http://127.0.0.1:8765/api/cowork/folders");
    const data = await res.json();
    if (data.success && data.folders && data.folders.length > 0) {
      foldersList.innerHTML = data.folders.map(f => `
        <div class="cowork-card-item">
          <div>
            <div class="font-semibold text-sm">${escapeHtml(f.name)}</div>
            <div class="font-mono text-xs text-muted">${escapeHtml(f.host_path)}</div>
            <div class="text-xs text-muted" style="margin-top:2px;">Citations: <code>computer://${escapeHtml(f.folder_id)}/</code></div>
          </div>
          <button type="button" class="btn btn-secondary btn-xs btn-disconnect-folder" data-id="${escapeHtml(f.folder_id)}">Disconnect</button>
        </div>
      `).join("");

      foldersList.querySelectorAll(".btn-disconnect-folder").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const fid = e.target.getAttribute("data-id");
          const ok = await showPaiConfirm({
            title: "Disconnect Mounted Folder",
            badge: "Cowork",
            badgeTone: "warn",
            message: `Disconnect folder '${fid}'?`,
            confirmText: "Disconnect",
            cancelText: "Cancel",
            danger: true,
          });
          if (ok) {
            await fetch("http://127.0.0.1:8765/api/cowork/folders/disconnect", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ folder_id: fid })
            });
            loadCoworkData();
          }
        });
      });
    } else {
      foldersList.innerHTML = `<div class="text-xs text-muted">No folders mounted. Click '+ Mount Folder' to connect your workspace.</div>`;
    }
  } catch (e) {
    console.error("Error loading cowork folders:", e);
  }

  // 2. Load Auto-Memory
  try {
    const res = await fetch("http://127.0.0.1:8765/api/cowork/memory");
    const data = await res.json();
    if (data.success && data.memory) {
      let allEntries = [];
      for (const [cat, items] of Object.entries(data.memory)) {
        if (Array.isArray(items)) {
          items.forEach(item => allEntries.push({ cat, ...item }));
        }
      }
      if (memoryCount) memoryCount.textContent = `${allEntries.length} entries`;

      if (allEntries.length > 0) {
        memoryList.innerHTML = allEntries.map(e => `
          <div class="cowork-card-item">
            <div>
              <span class="badge badge-subtle" style="text-transform:uppercase; font-size:10px;">${escapeHtml(e.cat)}</span>
              <strong style="margin-left:4px; font-size:12px;">${escapeHtml(e.key)}:</strong>
              <div class="text-xs" style="margin-top:2px;">${escapeHtml(e.content)}</div>
            </div>
            ${renderAccessibleIconButtonHtml({
              label: `Delete memory ${e.key || ""}`.trim(),
              title: "Delete memory",
              className: "btn-clear-proj btn-del-mem",
              attrs: { "data-cat": e.cat, "data-key": e.key },
              iconText: "&times;",
            })}
          </div>
        `).join("");

        memoryList.querySelectorAll(".btn-del-mem").forEach(btn => {
          btn.addEventListener("click", async (e) => {
            const cat = e.target.getAttribute("data-cat");
            const k = e.target.getAttribute("data-key");
            await fetch("http://127.0.0.1:8765/api/cowork/memory/delete", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ mem_type: cat, key: k })
            });
            loadCoworkData();
          });
        });
      } else {
        memoryList.innerHTML = `<div class="text-xs text-muted">No memory entries yet. Use chat to say "Remember that..." or "Don't use...".</div>`;
      }
    }
  } catch (e) {
    console.error("Error loading cowork memory:", e);
  }

  // 3. Load Author Writing Style & Tone Persona Profile
  const voiceBox = document.getElementById("cowork-voice-summary");
  if (voiceBox) {
    try {
      const res = await fetch("http://127.0.0.1:8765/api/cowork/voice");
      const data = await res.json();
      if (data.success && data.profile) {
        const p = data.profile;
        voiceBox.innerHTML = `
          <div class="flex-between mb-2">
            <strong class="text-xs">Author Persona Active (${p.sample_count} sample${p.sample_count !== 1 ? 's' : ''})</strong>
            <button type="button" class="btn btn-secondary btn-xs btn-reset-style" title="Reset calibrated persona">Reset</button>
          </div>
          <div class="text-xs mb-1">Vocabulary Richness: <strong>${p.metrics.type_token_ratio}</strong> &bull; Avg Sentence: <strong>${p.metrics.mean_sentence_length} words</strong></div>
          <div class="text-xs text-muted mb-2">Tone: <strong>${escapeHtml(p.metrics.preferred_tone || 'Standard')}</strong></div>
          <div class="text-xs text-muted"><strong>Guidelines:</strong></div>
          <ul class="text-xs" style="padding-left:16px; margin:4px 0;">
            ${(p.guidelines || []).map(g => `<li>${escapeHtml(g)}</li>`).join("")}
          </ul>
        `;

        voiceBox.querySelector(".btn-reset-style")?.addEventListener("click", async () => {
          const ok = await showPaiConfirm({
            title: "Reset Writing Style Persona",
            badge: "Style Persona",
            badgeTone: "warn",
            message: "Reset author writing style persona to default?",
            confirmText: "Reset",
            cancelText: "Cancel",
            danger: true,
          });
          if (ok) {
            await fetch("http://127.0.0.1:8765/api/cowork/voice/delete", { method: "POST" });
            showToast("Writing style persona reset.", "info");
            loadCoworkData();
          }
        });
      } else {
        voiceBox.innerHTML = `<div class="text-xs text-muted">No writing style calibrated yet. Click 'Calibrate Style' to train your authentic persona.</div>`;
      }
    } catch (e) {
      console.error("Error loading cowork writing style:", e);
    }
  }

  // 4. Load Cowork Tasks (if table present)
  if (tasksTable) try {
    const res = await fetch("http://127.0.0.1:8765/api/cowork/tasks");
    const data = await res.json();
    if (data.success && data.tasks && data.tasks.length > 0) {
      tasksTable.innerHTML = data.tasks.map(t => {
        const statusUpper = String(t.status || "PENDING").toUpperCase();
        const statusClass = statusUpper === "COMPLETED"
          ? "status-completed"
          : (statusUpper === "PAUSED" ? "status-paused" : (statusUpper === "STALLED_RECOVERING" || statusUpper === "FAILED" || statusUpper === "CANCELLED" ? "status-stalled" : "status-running"));
        const completedCount = (t.checklist || []).filter(i => i.completed).length;
        const totalCount = (t.checklist || []).length;
        const stallBadge = (t.stall_count && t.stall_count > 0)
          ? `<span class="badge badge-subtle" title="${escapeHtml(t.last_stall_reason || '')}">Stall recoveries: ${t.stall_count}</span>`
          : "";
        const qualBadge = (t.quality_score && t.quality_score > 0)
          ? `<span class="badge badge-subtle">Quality ${(t.quality_score * 100).toFixed(0)}%</span>`
          : "";
        const isActive = statusUpper === "RUNNING" || statusUpper === "STALLED_RECOVERING";
        const isPaused = statusUpper === "PAUSED";
        return `
          <div class="cowork-task-row">
            <div>
              <div class="flex-center-gap mb-1">
                <span class="cowork-task-status-badge ${statusClass}">${escapeHtml(t.status)}</span>
                <strong>${escapeHtml(t.title)}</strong>
                <span class="font-mono text-xs text-muted">#${escapeHtml(t.task_id)}</span>
                ${stallBadge}
                ${qualBadge}
              </div>
              <div class="text-xs text-muted">${escapeHtml(t.goal)}</div>
              <div class="text-xs font-mono" style="margin-top:4px;">Checklist: ${completedCount}/${totalCount} completed${t.last_stall_reason ? ` · Last stall: ${escapeHtml(t.last_stall_reason)}` : ""}</div>
            </div>
            <div class="flex-center-gap">
              <button type="button" class="btn btn-secondary btn-xs btn-graph-task" data-id="${escapeHtml(t.task_id)}" title="View Deep Thought Graph">Graph</button>
              <button type="button" class="btn btn-secondary btn-xs btn-handoff-task" data-id="${escapeHtml(t.task_id)}" title="Generate Cursor-style author handoff artifact">Handoff</button>
              ${isActive ? `
                <button type="button" class="btn btn-secondary btn-xs btn-pause-task" data-id="${escapeHtml(t.task_id)}">Pause</button>
                <button type="button" class="btn btn-secondary btn-xs btn-cancel-task" data-id="${escapeHtml(t.task_id)}">Cancel</button>
                <button type="button" class="btn btn-secondary btn-xs btn-complete-task" data-id="${escapeHtml(t.task_id)}">Mark Done</button>
              ` : (isPaused ? `
                <button type="button" class="btn btn-primary btn-xs btn-resume-task" data-id="${escapeHtml(t.task_id)}">Resume</button>
                <button type="button" class="btn btn-secondary btn-xs btn-cancel-task" data-id="${escapeHtml(t.task_id)}">Cancel</button>
              ` : (statusUpper === "COMPLETED" ? `
                <button type="button" class="btn btn-primary btn-xs btn-package-cowork-skill" data-id="${escapeHtml(t.task_id)}" data-ws="${escapeHtml(t.workspace_dir || '')}" title="Package this finished Cowork workflow into a reusable SKILL.md">Package Skill</button>
                <span class="text-xs text-muted">Finished</span>
              ` : `<span class="text-xs text-muted">${escapeHtml(t.status)}</span>`))}
            </div>
          </div>
        `;
      }).join("");

      tasksTable.querySelectorAll(".btn-package-cowork-skill").forEach(btn => {
        btn.addEventListener("click", (e) => {
          const tid = e.currentTarget.getAttribute("data-id");
          const ws = e.currentTarget.getAttribute("data-ws") || activeProjectPath || "";
          openSkillDistillModal({ task_id: tid, project_path: ws, scope: ws ? "project" : "global", sourceBtn: e.currentTarget });
        });
      });

      tasksTable.querySelectorAll(".btn-graph-task").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const tid = e.target.getAttribute("data-id");
          try {
            const res = await fetch(`http://127.0.0.1:8765/api/cowork/tasks/graph?task_id=${encodeURIComponent(tid)}`);
            const gdata = await res.json();
            if (gdata.success && gdata.mermaid) {
              await showPaiAlert({
                title: `Thought Graph (#${tid})`,
                badge: "Reasoning Tree",
                message: "Mermaid thought graph generated for this Cowork session.",
                code: gdata.mermaid,
                confirmText: "Close",
              });
            } else {
              showToast(`No Thought Graph recorded yet for task #${tid}.`, "info", "Thought Graph");
            }
          } catch (err) {
            showToast(`Error loading graph: ${err}`, "error", "Graph Error");
          }
        });
      });

      tasksTable.querySelectorAll(".btn-pause-task").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const tid = e.target.getAttribute("data-id");
          await fetch("http://127.0.0.1:8765/api/cowork/tasks/pause", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: tid })
          });
          loadCoworkData();
        });
      });

      tasksTable.querySelectorAll(".btn-resume-task").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const tid = e.target.getAttribute("data-id");
          await fetch("http://127.0.0.1:8765/api/cowork/tasks/resume", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: tid })
          });
          loadCoworkData();
        });
      });

      tasksTable.querySelectorAll(".btn-cancel-task").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const tid = e.target.getAttribute("data-id");
          await fetch("http://127.0.0.1:8765/api/cowork/tasks/cancel", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: tid })
          });
          loadCoworkData();
        });
      });

      tasksTable.querySelectorAll(".btn-handoff-task").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const tid = e.target.getAttribute("data-id");
          try {
            const res = await fetch("http://127.0.0.1:8765/api/cowork/tasks/handoff", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                task_id: tid,
                decisions: ["Implemented verified changes per task specification", "Maintained offline sandbox isolation"],
                risks: ["Check for environment variables or port contention"],
                verified: ["python -m unittest research/tests/test_thinking_and_cowork.py"]
              })
            });
            const data = await res.json();
            if (data.success) {
              showToast(`Author handoff generated for task #${tid}!`, "success", "Handoff Created");
              await showPaiAlert({
                title: `Author Handoff (#${tid})`,
                badge: "Code Tour & Handoff",
                message: "Structured architectural handoff and verification summary.",
                code: data.handoff || "",
                confirmText: "Close",
              });
            }
          } catch (err) {
            showToast(`Error creating handoff: ${err}`, "error", "Handoff Error");
          }
        });
      });

      tasksTable.querySelectorAll(".btn-complete-task").forEach(btn => {
        btn.addEventListener("click", async (e) => {
          const tid = e.target.getAttribute("data-id");
          await fetch("http://127.0.0.1:8765/api/cowork/tasks/complete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ task_id: tid, summary: "Completed by user in UI" })
          });
          loadCoworkData();
        });
      });
    } else {
      tasksTable.innerHTML = `
        <div class="empty-state-box">
          <svg class="empty-state-icon" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
            <rect x="2" y="7" width="20" height="14" rx="2" ry="2"></rect>
            <path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"></path>
          </svg>
          <div class="empty-state-title">No Active Task Sessions</div>
          <div class="empty-state-subtitle">Dispatch an autonomous agent workflow using &lsquo;New Task Session&rsquo; above.</div>
        </div>
      `;
    }
  } catch (e) {
    console.error("Error loading cowork tasks:", e);
  }

  // 5. Refresh live Virtual Software Office floor state
  fetchOfficeStatusOnce(_activeOfficeRunId, "");
}

// =========================================================================
// Unified Header Model, Live VRAM Meter, Preload Status, 1-Click Eject & Memory Popover
// =========================================================================
let _latestMemoryStatus = null;
let _latestFitMatrixList = [];
let _latestFitMatrixByModel = {};
let _activeHwProfile = "auto_balanced";
let _hwProfileInitialized = false;
let _activeTriggerLabel = "Auto (Balanced Routing)";
let _memEjectInFlight = false;

function _formatMemGb(mb, decimals = 1) {
  return (Number(mb || 0) / 1024).toFixed(decimals);
}

const MEM_POLL_ACTIVE_MS = 5000;
let _memOptTimer = null;
let _pendingPreloadModel = null;
let _memFastPollsRemaining = 0;

function modelNamesMatch(a, b) {
  const na = String(a || "").trim().toLowerCase();
  const nb = String(b || "").trim().toLowerCase();
  if (!na || !nb) return false;
  if (na === nb) return true;
  if (!na.includes(":") && `${na}:latest` === nb) return true;
  if (!nb.includes(":") && `${nb}:latest` === na) return true;
  return false;
}

function isLocalModelName(modelName) {
  const clean = String(modelName || "").trim();
  if (!clean) return false;
  const low = clean.toLowerCase();
  if (low === "auto" || low === "auto:fast" || low === "auto:smart" || low === "fusion") {
    return false;
  }
  const cloudProviders = window.__cloudProviders || [];
  for (const prov of cloudProviders) {
    if (Array.isArray(prov.models) && prov.models.some((m) => modelNamesMatch(m, clean))) {
      return false;
    }
  }
  const configuredCloud = window.__configuredCloudModels || [];
  if (configuredCloud.some((cm) => modelNamesMatch(cm.model_name, clean))) {
    return false;
  }
  return true;
}

function getNormalizedLoadedModels(memStatus) {
  if (!memStatus) return [];
  const src = Array.isArray(memStatus.ollama_models_detail) && memStatus.ollama_models_detail.length > 0
    ? memStatus.ollama_models_detail
    : (Array.isArray(memStatus.ollama_loaded_models) ? memStatus.ollama_loaded_models : []);
  return src
    .map((entry) => {
      if (typeof entry === "string") {
        return { name: entry, engine: "ollama", vram_mb: 0, size_mb: 0 };
      }
      if (entry && typeof entry === "object" && entry.name) {
        return {
          ...entry,
          engine: entry.engine || "ollama",
          vram_mb: Number(entry.vram_mb || 0),
        };
      }
      return null;
    })
    .filter(Boolean);
}

function getResidentModelEntry(modelName, memStatus) {
  if (!modelName || !memStatus) return null;
  const loaded = getNormalizedLoadedModels(memStatus);
  const hit = loaded.find((m) => modelNamesMatch(m.name, modelName));
  if (hit) return hit;
  if (memStatus.llama_running) {
    const low = String(modelName).toLowerCase();
    if (low.includes("ternary-bonsai") || low.endsWith(".gguf")) {
      return { name: modelName, engine: "llama.cpp", vram_mb: Number(memStatus.vram_used_mb || 0), size_mb: 0 };
    }
  }
  return null;
}

function hasAnyResidentLocalModel(memStatus) {
  if (!memStatus) return false;
  return getNormalizedLoadedModels(memStatus).length > 0 || Boolean(memStatus.llama_running);
}

function getResidencySignature(memStatus) {
  if (!memStatus) return "";
  const names = getNormalizedLoadedModels(memStatus)
    .map((m) => `${m.name}:${Number(m.vram_mb || 0).toFixed(0)}`)
    .sort()
    .join(",");
  return `${names}|llama:${memStatus.llama_running ? 1 : 0}|load:${memStatus.loading_model || ""}`;
}

function updateModelTriggerStatusBadge() {
  const badge = document.getElementById("cmd-model-status-badge");
  if (!badge) return;

  const current = activeModel || (headerModelSelect ? headerModelSelect.value : "");
  if (!isLocalModelName(current)) {
    badge.classList.add("hidden");
    badge.classList.remove("is-loaded", "is-loading", "is-standby");
    return;
  }

  const loadingName = (_latestMemoryStatus && _latestMemoryStatus.loading_model) || _pendingPreloadModel;
  const isLoading = Boolean(loadingName && modelNamesMatch(loadingName, current));
  const isLoaded = Boolean(getResidentModelEntry(current, _latestMemoryStatus));

  badge.classList.remove("hidden", "is-loaded", "is-loading", "is-standby");
  if (isLoading) {
    badge.textContent = "Loading";
    badge.classList.add("is-loading");
    badge.title = `Warming ${current} weights into memory...`;
  } else if (isLoaded) {
    badge.textContent = "Loaded";
    badge.classList.add("is-loaded");
    badge.title = `${current} is resident in GPU/RAM memory`;
  } else {
    badge.textContent = "Standby";
    badge.classList.add("is-standby");
    badge.title = `${current} is installed on disk (not loaded in VRAM)`;
  }
}

function formatFitModeInfo(fitMode) {
  const mode = String(fitMode || "").toUpperCase();
  if (mode === "GPU_FULL") return { label: "GPU Full", cssClass: "fit-gpu" };
  if (mode === "HYBRID_GPU_RAM_OFFLOAD") return { label: "Hybrid Split", cssClass: "fit-hybrid" };
  if (mode === "CPU_RAM_ONLY") return { label: "CPU Only", cssClass: "fit-hybrid" };
  if (mode === "LOW_HEADROOM_WARN") return { label: "Low Headroom", cssClass: "fit-warn" };
  return { label: fitMode || "Unknown", cssClass: "" };
}

function formatCtxTokens(ctxSize) {
  const n = Number(ctxSize || 0);
  if (!n || Number.isNaN(n)) return "?";
  if (n >= 1024) return `${Math.round(n / 1024)}k`;
  return String(n);
}

function syncHardwareProfileSelects(profileVal) {
  if (!profileVal) return;
  const popSel = document.getElementById("popover-hw-profile");
  if (popSel && popSel.value !== profileVal) popSel.value = profileVal;
  const setSel = document.getElementById("setting-hw-profile");
  if (setSel && setSel.value !== profileVal) setSel.value = profileVal;
}

function applyFitMatrixRows(rows) {
  _latestFitMatrixList = Array.isArray(rows) ? rows : [];
  const nextMap = {};
  _latestFitMatrixList.forEach((row) => {
    const key = row && (row.model || row.model_id || row.name);
    if (key) nextMap[key] = row;
  });
  _latestFitMatrixByModel = nextMap;
  updateUnifiedHeaderTrigger();
  if (Array.isArray(availableModels) && availableModels.length > 0) {
    populateModelSelectors(availableModels);
  }
  if (_latestMemoryStatus) {
    renderUnifiedMemoryPane(_latestMemoryStatus);
  }
}

function updateUnifiedHeaderTrigger() {
  const trigger = document.getElementById("custom-model-trigger");
  const lblEl = document.getElementById("cmd-trigger-text");
  const fitSep = document.getElementById("cmd-trigger-fit-sep");
  const fitEl = document.getElementById("cmd-trigger-fit");
  const memEl = document.getElementById("cmd-trigger-mem");
  const barFill = document.getElementById("header-vram-bar-fill");

  const displayName = _activeTriggerLabel || activeModel || "Auto (Balanced Routing)";
  if (lblEl) {
    lblEl.textContent = displayName;
    lblEl.setAttribute("title", displayName);
  }

  const activeFit = _latestFitMatrixByModel[activeModel] || null;
  if (fitEl && fitSep) {
    if (activeFit) {
      const fmt = formatFitModeInfo(activeFit.fit_mode);
      fitEl.textContent = fmt.label;
      fitEl.className = `cmd-trigger-fit ${fmt.cssClass}`;
      fitEl.classList.remove("hidden");
      fitSep.classList.remove("hidden");
    } else {
      fitEl.textContent = "";
      fitEl.classList.add("hidden");
      fitSep.classList.add("hidden");
    }
  }

  if (memEl && _latestMemoryStatus) {
    const availMb = Number(_latestMemoryStatus.avail_ram_mb || 0);
    const totalRamMb = Number(_latestMemoryStatus.total_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const vramTotalMb = _latestMemoryStatus.vram_total_mb != null
      ? Number(_latestMemoryStatus.vram_total_mb)
      : (_latestMemoryStatus.vram_mb != null ? Number(_latestMemoryStatus.vram_mb) : 0);
    const hasVram = Number.isFinite(vramTotalMb) && vramTotalMb > 0;
    const vramUsedMb = _latestMemoryStatus.vram_used_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_used_mb))
      ? Number(_latestMemoryStatus.vram_used_mb)
      : null;
    const vramFreeMb = _latestMemoryStatus.vram_free_mb != null && Number.isFinite(Number(_latestMemoryStatus.vram_free_mb))
      ? Number(_latestMemoryStatus.vram_free_mb)
      : (hasVram && vramUsedMb != null ? Math.max(0, vramTotalMb - vramUsedMb) : null);

    let vramStr = "CPU";
    let pct = 0;
    if (hasVram && vramUsedMb != null) {
      vramStr = `${_formatMemGb(vramUsedMb, 1)}/${_formatMemGb(vramTotalMb, 1)}G VRAM`;
      pct = Math.max(0, Math.min(100, (vramUsedMb / vramTotalMb) * 100));
    } else if (hasVram) {
      vramStr = `${_formatMemGb(vramTotalMb, 1)}G VRAM`;
      pct = 0;
    } else if (vramUsedMb != null && vramUsedMb > 0) {
      vramStr = `${_formatMemGb(vramUsedMb, 1)}G VRAM`;
      pct = totalRamMb > 0 ? Math.max(8, Math.min(100, (vramUsedMb / totalRamMb) * 100)) : 40;
    } else if (totalRamMb > 0) {
      const usedRamMb = Math.max(0, totalRamMb - availMb);
      pct = Math.max(0, Math.min(100, (usedRamMb / totalRamMb) * 100));
    }
    memEl.textContent = `${availGb}G RAM · ${vramStr}`;
    if (trigger) {
      const vramTight = hasVram && vramFreeMb != null && (vramFreeMb < 1024 || (vramFreeMb / vramTotalMb) < 0.15);
      trigger.classList.toggle("mem-low", Boolean(availMb < 1500 || vramTight));
    }
    if (barFill) {
      barFill.style.width = `${pct.toFixed(0)}%`;
      barFill.classList.toggle("vram-crit", pct >= 95);
      barFill.classList.toggle("vram-warn", pct >= 80 && pct < 95);
    }
  }

  updateModelTriggerStatusBadge();
}

function renderUnifiedMemoryPane(data) {
  if (!data) return;
  const ramValEl = document.getElementById("popover-mem-ram-val");
  const ramBadgeEl = document.getElementById("popover-mem-ram-badge");
  const vramValEl = document.getElementById("popover-mem-vram-val");
  const vramBadgeEl = document.getElementById("popover-mem-vram-badge");
  const enginesValEl = document.getElementById("popover-mem-engines-val");
  const appsWrapEl = document.getElementById("popover-mem-apps-wrap");
  const appsListEl = document.getElementById("popover-mem-apps-list");
  const advEl = document.getElementById("popover-mem-advisory");

  const availMb = Number(data.avail_ram_mb || 0);
  const totalGb = (Number(data.total_ram_mb || 0) / 1024).toFixed(1);
  const availGb = (availMb / 1024).toFixed(1);
  const ramState = availMb >= 2048 ? { text: "Healthy", cls: "healthy" } : (availMb >= 1024 ? { text: "Tight", cls: "warning" } : { text: "Critical", cls: "error" });

  if (ramValEl) ramValEl.textContent = `${availGb} GB free / ${totalGb} GB`;
  if (ramBadgeEl) {
    ramBadgeEl.textContent = ramState.text;
    ramBadgeEl.className = `cmd-mem-badge ${ramState.cls}`;
  }

  const totalVramMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : Number(data.vram_mb || 0);
  const hasVram = Number.isFinite(totalVramMb) && totalVramMb > 0;
  const vramUsedMb = data.vram_used_mb != null && Number.isFinite(Number(data.vram_used_mb)) ? Number(data.vram_used_mb) : null;
  const sampleFit = _latestFitMatrixList.length > 0 ? _latestFitMatrixList[0] : null;
  const freeVramMb = data.vram_free_mb != null && Number.isFinite(Number(data.vram_free_mb))
    ? Number(data.vram_free_mb)
    : (hasVram && vramUsedMb != null
      ? Math.max(0, totalVramMb - vramUsedMb)
      : (sampleFit && sampleFit.vram_free_mb != null ? Number(sampleFit.vram_free_mb) : null));
  if (vramValEl) {
    if (hasVram && vramUsedMb != null) {
      vramValEl.textContent = `${_formatMemGb(vramUsedMb, 1)} / ${_formatMemGb(totalVramMb, 1)} GB used (${_formatMemGb(freeVramMb, 1)} GB free)`;
    } else if (hasVram && freeVramMb != null && freeVramMb >= 0) {
      vramValEl.textContent = `${(freeVramMb / 1024).toFixed(1)} GB free / ${(totalVramMb / 1024).toFixed(1)} GB`;
    } else if (hasVram) {
      vramValEl.textContent = `${(totalVramMb / 1024).toFixed(1)} GB dedicated`;
    } else {
      vramValEl.textContent = "Shared / CPU (Vulkan)";
    }
  }
  if (vramBadgeEl) {
    const vramTight = hasVram && freeVramMb != null && (freeVramMb < 1024 || (freeVramMb / totalVramMb) < 0.15);
    vramBadgeEl.textContent = hasVram ? (vramTight ? "Tight" : "Ready") : "CPU";
    vramBadgeEl.className = `cmd-mem-badge ${vramTight ? "warning" : "healthy"}`;
  }

  if (enginesValEl) {
    const engines = Array.isArray(data.active_engines) ? data.active_engines : [];
    enginesValEl.textContent = engines.length > 0 ? engines.join(", ") : "Idle (none resident)";
  }

  renderResidentModelsList(data);

  const topApps = Array.isArray(data.top_external_apps) ? data.top_external_apps : [];
  if (appsWrapEl && appsListEl) {
    if (topApps.length > 0) {
      appsWrapEl.classList.remove("hidden");
      appsListEl.textContent = topApps
        .map((a) => `${String(a.name || "app")}: ${Number(a.ram_mb || 0).toFixed(0)} MB`)
        .join(" | ");
    } else {
      appsWrapEl.classList.add("hidden");
      appsListEl.textContent = "";
    }
  }

  syncHardwareProfileSelects(_activeHwProfile);

  if (advEl) {
    if (data.freed_mb && Number(data.freed_mb) > 0) {
      const actionsTxt = Array.isArray(data.actions) && data.actions.length ? ` · ${data.actions.join(" · ")}` : "";
      advEl.textContent = `Reclaimed ${data.freed_mb} MB RAM${actionsTxt}`;
      advEl.className = `cmd-mem-advisory${availMb < 1500 ? " warn" : ""}`;
    } else if (data.advisory) {
      advEl.textContent = data.advisory;
      advEl.className = "cmd-mem-advisory warn";
    } else if (availMb > 0 && availMb < 1500) {
      advEl.textContent = "Low free RAM detected. Click Optimize & Free Memory before loading large models.";
      advEl.className = "cmd-mem-advisory warn";
    } else {
      advEl.textContent = "";
      advEl.className = "cmd-mem-advisory hidden";
    }
  }
}

function applyMemoryStatusPayload(data) {
  if (!data || !data.success) return null;
  const prevSig = getResidencySignature(_latestMemoryStatus);
  _latestMemoryStatus = data;

  if (data.loading_model) {
    _pendingPreloadModel = data.loading_model;
  } else if (_pendingPreloadModel) {
    _pendingPreloadModel = null;
  }

  updateUnifiedHeaderTrigger();
  renderUnifiedMemoryPane(data);

  const ejectBtn = document.getElementById("btn-header-eject-model");
  const anyResident = hasAnyResidentLocalModel(data);
  if (ejectBtn) {
    ejectBtn.classList.toggle("hidden", !anyResident);
    if (anyResident) {
      const loadedNames = getNormalizedLoadedModels(data).map((m) => m.name);
      if (data.llama_running) loadedNames.push("llama.cpp");
      ejectBtn.title = `Unload resident model(s): ${loadedNames.join(", ")}`;
    }
  }

  const nextSig = getResidencySignature(data);
  if (
    prevSig !== nextSig &&
    typeof renderInstalledModels === "function" &&
    Array.isArray(availableModels) &&
    availableModels.length > 0
  ) {
    renderInstalledModels(availableModels);
  }

  // Coexistence hook: if a legacy or workbench #header-memory-pill is mounted, keep it in sync
  const legacyPill = document.getElementById("header-memory-pill");
  const legacyPillText = document.getElementById("header-memory-text");
  if (legacyPill || legacyPillText) {
    const availMb = Number(data.avail_ram_mb || 0);
    const availGb = _formatMemGb(availMb, 1);
    const vramTotalMb = data.vram_total_mb != null ? Number(data.vram_total_mb) : Number(data.vram_mb || 0);
    const vramUsedMb = data.vram_used_mb != null && Number.isFinite(Number(data.vram_used_mb)) ? Number(data.vram_used_mb) : null;
    const vramGb = vramTotalMb > 0
      ? (vramUsedMb != null ? `${_formatMemGb(vramUsedMb, 1)}/${_formatMemGb(vramTotalMb, 1)}G` : `${_formatMemGb(vramTotalMb, 1)}G`)
      : "CPU";
    if (legacyPillText) legacyPillText.textContent = `RAM ${availGb}G · ${vramGb}`;
    if (legacyPill) legacyPill.classList.toggle("mem-low", availMb < 1500);
  }
  if (typeof window.__hugurOnMemoryStatus === "function") {
    try {
      window.__hugurOnMemoryStatus(data);
    } catch (_) {}
  }
  return data;
}

function scheduleNextMemoryPoll() {
  if (_memOptTimer) {
    clearTimeout(_memOptTimer);
    _memOptTimer = null;
  }
  const isActiveTransition = Boolean(
    _memEjectInFlight ||
    _pendingPreloadModel ||
    (_latestMemoryStatus && _latestMemoryStatus.loading_model) ||
    _memFastPollsRemaining > 0
  );
  if (!isActiveTransition) return;
  _memOptTimer = setTimeout(async () => {
    if (_memFastPollsRemaining > 0) _memFastPollsRemaining -= 1;
    if (typeof isAppWindowHidden === "function" && isAppWindowHidden()) {
      scheduleNextMemoryPoll();
      return;
    }
    await refreshMemoryOptimizerPill(false);
    scheduleNextMemoryPoll();
  }, MEM_POLL_ACTIVE_MS);
}

function triggerActiveMemoryPolling(immediate = false) {
  _memFastPollsRemaining = Math.max(_memFastPollsRemaining, 2);
  if (immediate) {
    refreshMemoryOptimizerPill(false).finally(() => scheduleNextMemoryPoll());
  } else {
    scheduleNextMemoryPoll();
  }
}

function renderUnifiedMemoryUnavailable() {
  const ramValEl = document.getElementById("popover-mem-ram-val");
  const ramBadgeEl = document.getElementById("popover-mem-ram-badge");
  const vramValEl = document.getElementById("popover-mem-vram-val");
  const vramBadgeEl = document.getElementById("popover-mem-vram-badge");
  const memEl = document.getElementById("cmd-trigger-mem");
  if (ramValEl && ramValEl.textContent === "Checking RAM...") {
    ramValEl.textContent = "Unavailable (bridge offline)";
  }
  if (ramBadgeEl && ramBadgeEl.textContent === "--") {
    ramBadgeEl.textContent = "Offline";
    ramBadgeEl.className = "cmd-mem-badge warning";
  }
  if (vramValEl && vramValEl.textContent === "Checking VRAM...") {
    vramValEl.textContent = "Unavailable";
  }
  if (vramBadgeEl && vramBadgeEl.textContent === "--") {
    vramBadgeEl.textContent = "--";
    vramBadgeEl.className = "cmd-mem-badge";
  }
  if (memEl && !_latestMemoryStatus) {
    memEl.textContent = "RAM --";
  }
}

async function pollHeaderMemoryStatus() {
  return refreshMemoryOptimizerPill(false);
}

async function refreshModelFitMatrix(profileOverride = null) {
  try {
    let prof = profileOverride || _activeHwProfile || "auto_balanced";
    if (!profileOverride && !_hwProfileInitialized) {
      try {
        const dRes = await fetch(`${API_BASE}/api/hardware/deep_status`);
        const dJson = await dRes.json();
        if (dJson && dJson.profile) {
          prof = dJson.profile;
          _activeHwProfile = prof;
        }
      } catch (_) {}
      _hwProfileInitialized = true;
      syncHardwareProfileSelects(prof);
    }
    const res = await fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(prof)}`);
    const data = await res.json();
    if (!data || !data.success) return null;
    if (data.profile) {
      _activeHwProfile = data.profile;
      syncHardwareProfileSelects(data.profile);
    }
    applyFitMatrixRows(data.matrix || []);
    return data;
  } catch (_) {
    return null;
  }
}

async function refreshMemoryOptimizerPill(includeApps = false) {
  try {
    const res = await fetch(`${API_BASE}/api/system/memory_status${includeApps ? "?apps=1" : ""}`);
    const data = await res.json();
    const applied = applyMemoryStatusPayload(data);
    if (!applied && !_latestMemoryStatus) {
      renderUnifiedMemoryUnavailable();
    }
    return applied;
  } catch (_) {
    if (!_latestMemoryStatus) {
      renderUnifiedMemoryUnavailable();
    }
    return null;
  }
}

function renderResidentModelsList(data) {
  const listEl = document.getElementById("mem-pop-engines-list");
  const ejectAllBtn = document.getElementById("btn-eject-all-models");
  if (!data) return;

  let resident = Array.isArray(data.resident_models) ? data.resident_models : null;
  if (!resident) {
    resident = [];
    const olList = Array.isArray(data.ollama_loaded_models) ? data.ollama_loaded_models : [];
    for (const mName of olList) {
      resident.push({ name: String(mName), engine: "ollama", vram_mb: null, size_mb: null, status: "resident" });
    }
    if (data.llama_running) {
      resident.push({ name: "llama.cpp (Bonsai 2.5)", engine: "llama.cpp", vram_mb: null, size_mb: null, status: "running" });
    }
  }

  if (listEl) {
    listEl.textContent = "";
    for (const item of resident) {
      const eng = String(item.engine || "ollama").toLowerCase();
      const rawName = String(item.name || "").trim();
      if (!rawName) continue;

      const row = document.createElement("div");
      row.className = "mem-pop-engine-row";

      const info = document.createElement("div");
      info.className = "mem-pop-engine-info";

      const nameEl = document.createElement("div");
      nameEl.className = "mem-pop-engine-name";
      nameEl.textContent = eng === "ollama" ? `${rawName} (Ollama)` : rawName;
      nameEl.title = nameEl.textContent;

      const metaEl = document.createElement("div");
      metaEl.className = "mem-pop-engine-meta";
      if (eng === "ollama") {
        const mVram = Number(item.vram_mb || 0);
        const mSize = Number(item.size_mb || 0);
        if (mVram >= 1024) {
          metaEl.textContent = `${_formatMemGb(mVram, 1)} GB VRAM`;
        } else if (mVram > 0) {
          metaEl.textContent = `${Math.round(mVram)} MB VRAM`;
        } else if (mSize >= 1024) {
          metaEl.textContent = `${_formatMemGb(mSize, 1)} GB RAM`;
        } else if (mSize > 0) {
          metaEl.textContent = `${Math.round(mSize)} MB RAM`;
        } else {
          metaEl.textContent = "Resident";
        }
      } else {
        metaEl.textContent = item.status === "running" ? "Active sidecar" : "Idle";
      }

      info.appendChild(nameEl);
      info.appendChild(metaEl);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mem-pop-eject-btn";
      btn.textContent = eng === "llama.cpp" ? "Stop" : "Eject";
      btn.disabled = _memEjectInFlight;
      btn.setAttribute("data-eject-engine", eng);
      btn.setAttribute("data-eject-model", rawName);
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        ejectResidentModel({ model: rawName, engine: eng, ejectAll: false, triggerBtn: btn });
      });

      row.appendChild(info);
      row.appendChild(btn);
      listEl.appendChild(row);
    }
  }

  if (ejectAllBtn) {
    ejectAllBtn.disabled = _memEjectInFlight || resident.length === 0;
  }
}

async function ejectResidentModel({ model = "", engine = "ollama", ejectAll = false, triggerBtn = null } = {}) {
  if (_memEjectInFlight) return;
  _memEjectInFlight = true;
  const ejectAllBtn = document.getElementById("btn-eject-all-models");
  const triggerLabelEl = triggerBtn ? (triggerBtn.querySelector("span") || triggerBtn) : null;
  const prevLabel = triggerLabelEl ? triggerLabelEl.textContent : "";

  if (triggerBtn) {
    triggerBtn.disabled = true;
    if (triggerLabelEl) {
      triggerLabelEl.textContent = engine === "llama.cpp" ? "Stopping..." : "Ejecting...";
    }
  }
  if (ejectAllBtn) {
    ejectAllBtn.disabled = true;
    if (ejectAll) ejectAllBtn.textContent = "Ejecting...";
  }

  try {
    const res = await fetch(`${API_BASE}/api/models/eject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: ejectAll ? "" : model,
        engine: ejectAll ? "ollama" : engine,
        eject_all: Boolean(ejectAll),
      }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    if (data.status && typeof data.status === "object") {
      applyMemoryStatusPayload({ success: true, ...data.status });
    } else {
      await refreshMemoryOptimizerPill(false);
    }
    if (ejectAll) {
      showToast("Ejected all resident local models.", "success", "VRAM Cleared");
    } else if (engine === "llama.cpp") {
      showToast("Stopped llama.cpp sidecar.", "success", "Engine Stopped");
    } else {
      showToast(`Ejected ${model} from memory.`, "success", "Model Ejected");
    }
  } catch (err) {
    showToast(`Failed to eject model: ${err.message}`, "error");
    await refreshMemoryOptimizerPill(false);
  } finally {
    _memEjectInFlight = false;
    if (triggerBtn && document.body.contains(triggerBtn)) {
      triggerBtn.disabled = false;
      if (triggerLabelEl) triggerLabelEl.textContent = prevLabel;
    }
    if (ejectAllBtn) {
      ejectAllBtn.textContent = "Eject All";
    }
    if (_latestMemoryStatus) {
      renderResidentModelsList(_latestMemoryStatus);
    }
    triggerActiveMemoryPolling(false);
  }
}

async function applyHardwareResourceProfile(nextProf, source = "popover") {
  if (!nextProf) return;
  try {
    const r = await fetch(`${API_BASE}/api/hardware/tune_profile`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: nextProf }),
    });
    const j = await r.json();
    if (!r.ok || !j.success) throw new Error(j.error || "Profile update failed");
    _activeHwProfile = j.profile || nextProf;
    _hwProfileInitialized = true;
    syncHardwareProfileSelects(_activeHwProfile);
    await refreshModelFitMatrix(_activeHwProfile);
    if (typeof window.__refreshSettingsInlineMatrix === "function") {
      await window.__refreshSettingsInlineMatrix(_activeHwProfile);
    }
    showToast(`KV & Context Profile set to ${_activeHwProfile}`, "success");
  } catch (err) {
    syncHardwareProfileSelects(_activeHwProfile);
    showToast(`Could not save profile: ${err.message}`, "error");
  }
}

async function runSharedMemoryOptimization({
  triggerBtn = null,
  idleLabel = "Optimize & Free Memory",
  busyLabel = "Optimizing RAM & VRAM...",
  refreshSettings = false,
} = {}) {
  const popBtn = document.getElementById("btn-popover-optimize-mem");
  const setBtn = document.getElementById("btn-reclaim-hw-mem");
  if (popBtn) popBtn.disabled = true;
  if (setBtn) setBtn.disabled = true;
  if (triggerBtn) triggerBtn.textContent = busyLabel;

  try {
    const res = await fetch(`${API_BASE}/api/system/optimize_memory`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stop_all_engines: true }),
    });
    const data = await res.json();
    if (!res.ok || !data || !data.success) {
      throw new Error((data && data.error) || "Memory optimization failed");
    }
    _latestMemoryStatus = data;
    updateUnifiedHeaderTrigger();
    renderUnifiedMemoryPane(data);
    await Promise.allSettled([
      refreshMemoryOptimizerPill(true),
      refreshModelFitMatrix(_activeHwProfile),
    ]);
    if (refreshSettings && typeof loadDoctorTelemetry === "function") {
      await loadDoctorTelemetry({ fresh: true });
    } else if (typeof window.__refreshSettingsInlineMatrix === "function") {
      await window.__refreshSettingsInlineMatrix(_activeHwProfile);
    }
    showToast(
      Number(data.freed_mb || 0) > 0
        ? `Freed ${data.freed_mb} MB RAM (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`
        : `Engines cleared & working sets trimmed (${(Number(data.avail_ram_mb || 0) / 1024).toFixed(2)} GB available).`,
      "success",
      "Memory Optimized"
    );
    return data;
  } catch (err) {
    showToast(`Memory optimization error: ${err.message}`, "error");
    return null;
  } finally {
    if (popBtn) {
      popBtn.disabled = false;
      popBtn.textContent = "Optimize & Free Memory";
    }
    if (setBtn) {
      setBtn.disabled = false;
      setBtn.textContent = "Reclaim Idle VRAM / RAM";
    }
    if (triggerBtn && triggerBtn !== popBtn && triggerBtn !== setBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = idleLabel;
    }
  }
}

function setupMemoryOptimizer() {
  const ejectBtn = document.getElementById("btn-header-eject-model");
  const popProfileSel = document.getElementById("popover-hw-profile");
  const popOptBtn = document.getElementById("btn-popover-optimize-mem");
  const btnEjectAll = document.getElementById("btn-eject-all-models");

  if (ejectBtn && !ejectBtn._boundEject) {
    ejectBtn._boundEject = true;
    ejectBtn.addEventListener("click", async () => {
      await ejectResidentModel({ ejectAll: true, triggerBtn: ejectBtn });
    });
  }

  if (popProfileSel && !popProfileSel._boundHwProf) {
    popProfileSel._boundHwProf = true;
    popProfileSel.addEventListener("change", async (e) => {
      e.stopPropagation();
      await applyHardwareResourceProfile(popProfileSel.value, "popover");
    });
  }

  if (btnEjectAll && !btnEjectAll._boundEjectAll) {
    btnEjectAll._boundEjectAll = true;
    btnEjectAll.addEventListener("click", (ev) => {
      ev.stopPropagation();
      ejectResidentModel({ ejectAll: true });
    });
  }

  if (popOptBtn && !popOptBtn._boundOpt) {
    popOptBtn._boundOpt = true;
    popOptBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await runSharedMemoryOptimization({
        triggerBtn: popOptBtn,
        idleLabel: "Optimize & Free Memory",
        busyLabel: "Optimizing RAM & VRAM...",
        refreshSettings: false,
      });
    });
  }

  // Initial memory status is fetched once during DOMContentLoaded startupTasks and polled via _memoryFallbackPoller
  refreshModelFitMatrix();
}

// ============================================================================
// Unified Multi-Registry Model Hub Controller
// ============================================================================

const _hubState = {
  activeTab: "discover",
  query: "",
  registry: "all",
  capability: "all",
  fitsHardware: false,
  models: [],
  selectedModelId: null,
  selectedRegistry: null,
  selectedDetail: null,
  selectedQuantIdx: 0,
  includeMmproj: false,
  targetRuntime: "llama.cpp",
  watchFolders: [],
  detectedFolders: [],
  indexedModels: [],
  queueJobs: [],
  searchTimer: null,
  queuePoller: null,
};

function _formatDownloads(n) {
  const num = Number(n || 0);
  if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`;
  if (num >= 1000) return `${(num / 1000).toFixed(1)}k`;
  return String(num);
}

function _formatBytesShort(bytes) {
  const b = Number(bytes || 0);
  if (b >= 1024 ** 3) return `${(b / (1024 ** 3)).toFixed(2)} GB`;
  if (b >= 1024 ** 2) return `${(b / (1024 ** 2)).toFixed(1)} MB`;
  if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
  return `${b} B`;
}

function switchHubTab(tabName) {
  _hubState.activeTab = tabName;
  document.querySelectorAll(".hub-tab-btn").forEach((btn) => {
    const active = btn.dataset.hubTab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".hub-tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `hub-panel-${tabName}`);
  });
  if (tabName === "local") {
    loadHubWatchFolders();
    loadInstalledModels();
  } else if (tabName === "queue") {
    loadHubQueue();
  } else if (tabName === "discover" && _hubState.models.length === 0) {
    loadHubSearch();
  }
}

function initModelHub() {
  document.querySelectorAll(".hub-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchHubTab(btn.dataset.hubTab));
  });

  const searchInput = document.getElementById("hub-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      _hubState.query = searchInput.value.trim();
      if (_hubState.searchTimer) clearTimeout(_hubState.searchTimer);
      _hubState.searchTimer = setTimeout(() => loadHubSearch(), 260);
    });
  }

  document.querySelectorAll("#hub-registry-filter .hub-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#hub-registry-filter .hub-seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      _hubState.registry = btn.dataset.registry || "all";
      loadHubSearch();
    });
  });

  const capSelect = document.getElementById("hub-capability-filter");
  if (capSelect) {
    capSelect.addEventListener("change", () => {
      _hubState.capability = capSelect.value || "all";
      loadHubSearch();
    });
  }

  const hwToggle = document.getElementById("hub-fits-hardware-toggle");
  if (hwToggle) {
    hwToggle.addEventListener("click", () => {
      _hubState.fitsHardware = !_hubState.fitsHardware;
      hwToggle.setAttribute("aria-checked", String(_hubState.fitsHardware));
      loadHubSearch();
    });
  }

  const btnImport = document.getElementById("btn-hub-import-folder");
  const btnAddWatch = document.getElementById("btn-hub-add-watch-folder");
  [btnImport, btnAddWatch].forEach((btn) => {
    if (btn) {
      btn.addEventListener("click", () => promptAndAddWatchFolder());
    }
  });

  const btnReindex = document.getElementById("btn-hub-reindex");
  if (btnReindex) {
    btnReindex.addEventListener("click", async () => {
      btnReindex.disabled = true;
      btnReindex.textContent = "Indexing...";
      try {
        const res = await fetch(`${API_BASE}/api/hub/reindex`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force: false }),
        });
        const data = await res.json();
        if (data.success) {
          showToast(
            `Indexed ${data.total_models} GGUF models (${data.parsed} parsed, ${data.skipped_unchanged} cached).`,
            "success",
            "GGUF Index Updated"
          );
          await loadHubWatchFolders();
          await loadInstalledModels();
        }
      } catch (err) {
        showToast(`Re-index failed: ${err.message}`, "error");
      } finally {
        btnReindex.disabled = false;
        btnReindex.textContent = "Re-index";
      }
    });
  }

  const btnRefreshQueue = document.getElementById("btn-hub-refresh-queue");
  if (btnRefreshQueue) {
    btnRefreshQueue.addEventListener("click", () => loadHubQueue());
  }

  loadHubSearch();
  loadHubWatchFolders();
  loadHubQueue();
}

async function promptAndAddWatchFolder() {
  let pickedPath = "";
  try {
    if (typeof openNativeFolderDialog === "function") {
      const picked = await openNativeFolderDialog("Select GGUF Model Watch Folder", "");
      if (picked && picked.path) pickedPath = picked.path;
    }
  } catch (e) {
    // Fallback to prompt when running in browser preview
  }
  if (!pickedPath) {
    const manual = await showPaiPrompt({
      title: "Add GGUF Watch Folder",
      badge: "Local Library",
      message: "Enter the full path to a local folder containing GGUF model files (e.g. ~/.lmstudio/models):",
      placeholder: "~/.lmstudio/models",
      confirmText: "Add Folder",
    });
    if (!manual || !String(manual).trim()) return;
    pickedPath = String(manual).trim();
  }
  await addHubWatchFolder(pickedPath, "");
}

async function addHubWatchFolder(folderPath, label = "") {
  try {
    const res = await fetch(`${API_BASE}/api/hub/watch_folders`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "add", path: folderPath, label }),
    });
    const data = await res.json();
    if (data.success) {
      const cnt = data.scan ? data.scan.total_models : 0;
      showToast(`Connected watch folder (${cnt} GGUF models indexed).`, "success", "Folder Imported");
      switchHubTab("local");
      await loadHubWatchFolders();
      await loadInstalledModels();
    } else {
      showToast(data.error || "Could not add watch folder.", "error");
    }
  } catch (err) {
    showToast(`Failed to add watch folder: ${err.message}`, "error");
  }
}

async function loadHubSearch() {
  const listEl = document.getElementById("hub-model-list");
  const offlineBanner = document.getElementById("hub-offline-banner");
  if (!listEl) return;

  const qs = new URLSearchParams({
    q: _hubState.query,
    registry: _hubState.registry,
    capability: _hubState.capability,
    fits_hardware: _hubState.fitsHardware ? "1" : "0",
    limit: "30",
  });

  try {
    const res = await fetch(`${API_BASE}/api/hub/search?${qs.toString()}`);
    const data = await res.json();
    if (!data.success) {
      listEl.innerHTML = `<div class="hub-empty-state">${escapeHtml(data.error || "Search failed.")}</div>`;
      return;
    }
    if (offlineBanner) {
      offlineBanner.classList.toggle("hidden", !data.offline);
    }
    _hubState.models = data.models || [];
    renderHubModelList(_hubState.models);
    if (_hubState.models.length > 0) {
      const stillPresent = _hubState.models.find((m) => m.id === _hubState.selectedModelId && m.registry === _hubState.selectedRegistry);
      const target = stillPresent || _hubState.models[0];
      selectHubModel(target);
    } else {
      const insp = document.getElementById("hub-model-inspector");
      if (insp) {
        insp.innerHTML = `<div class="hub-inspector-empty">No models matched your current search &amp; hardware filters.</div>`;
      }
    }
  } catch (err) {
    listEl.innerHTML = `<div class="hub-empty-state">Error loading Model Hub: ${escapeHtml(err.message)}</div>`;
  }
}

function renderHubModelList(models) {
  const listEl = document.getElementById("hub-model-list");
  if (!listEl) return;
  listEl.innerHTML = "";
  if (!models || models.length === 0) {
    listEl.innerHTML = `<div class="hub-empty-state">No matching models found. Try broadening your query or disabling "Fits My Hardware".</div>`;
    return;
  }

  models.forEach((m) => {
    const card = document.createElement("article");
    const isSel = m.id === _hubState.selectedModelId && m.registry === _hubState.selectedRegistry;
    card.className = `hub-model-card${isSel ? " selected" : ""}`;
    card.dataset.modelId = m.id;

    const fit = m.fit || { fit_badge: "CPU OFFLOAD", fit_level: "muted" };
    const regLabel = m.registry === "huggingface" ? "Hugging Face" : "Ollama";
    const countWord = m.registry === "ollama" ? "pulls" : "downloads";

    card.innerHTML = `
      <div class="hub-model-card-top">
        <div style="min-width:0;">
          <h4 class="hub-model-title">${escapeHtml(m.name || m.id)}</h4>
          <div class="hub-model-meta">
            <span class="hub-pill">${escapeHtml(regLabel)}</span>
            <span class="hub-pill mono">${escapeHtml(m.params || "—")}</span>
            <span class="text-muted font-mono">${escapeHtml(_formatDownloads(m.downloads))} ${countWord}</span>
          </div>
        </div>
        <span class="hub-fit-badge ${escapeHtml(fit.fit_level || "muted")}">${escapeHtml(fit.fit_badge || "CPU OFFLOAD")}</span>
      </div>
    `;
    card.addEventListener("click", () => selectHubModel(m));
    listEl.appendChild(card);
  });
}

async function selectHubModel(modelSummary) {
  _hubState.selectedModelId = modelSummary.id;
  _hubState.selectedRegistry = modelSummary.registry;
  _hubState.selectedQuantIdx = 0;
  _hubState.includeMmproj = false;
  _hubState.targetRuntime = modelSummary.registry === "ollama" ? "ollama" : "llama.cpp";

  document.querySelectorAll(".hub-model-card").forEach((c) => {
    c.classList.toggle("selected", c.dataset.modelId === modelSummary.id);
  });

  const insp = document.getElementById("hub-model-inspector");
  if (!insp) return;
  insp.innerHTML = `<div class="hub-inspector-empty">Inspecting ${escapeHtml(modelSummary.name || modelSummary.id)}...</div>`;

  try {
    const qs = new URLSearchParams({ id: modelSummary.id, registry: modelSummary.registry });
    const res = await fetch(`${API_BASE}/api/hub/model_detail?${qs.toString()}`);
    const data = await res.json();
    if (data.success && data.model) {
      _hubState.selectedDetail = data.model;
      renderHubInspector(data.model);
    } else {
      _hubState.selectedDetail = modelSummary;
      renderHubInspector(modelSummary);
    }
  } catch (err) {
    _hubState.selectedDetail = modelSummary;
    renderHubInspector(modelSummary);
  }
}

function renderHubInspector(detail) {
  const insp = document.getElementById("hub-model-inspector");
  if (!insp) return;

  const quants = detail.quantizations || [];
  const activeQuant = quants[_hubState.selectedQuantIdx] || quants[0] || null;
  const fit = (activeQuant && activeQuant.fit) || detail.fit || {
    fit_badge: "CPU OFFLOAD",
    fit_level: "muted",
    gpu_layers: 0,
    total_layers: detail.num_layers || 32,
    estimated_vram_gb: 0,
  };
  const mmprojs = detail.mmproj_files || [];
  const ctxK = detail.native_ctx ? `${Math.round(Number(detail.native_ctx) / 1024)}K ctx` : "8K ctx";
  const archLine = `${detail.arch || "llama"} · ${detail.num_layers || fit.total_layers || 32} layers · ${ctxK}`;
  const fitSummary = `${fit.fit_badge || "CPU OFFLOAD"} · ${fit.gpu_layers || 0}/${fit.total_layers || 32} GPU layers · ${fit.estimated_vram_gb || 0} GB VRAM`;

  let quantHtml = "";
  if (quants.length > 0) {
    quantHtml = quants.map((q, idx) => {
      const checked = idx === _hubState.selectedQuantIdx;
      const shardNote = q.shard_count && q.shard_count > 1 ? ` (${q.shard_count} shards)` : "";
      const sizeStr = q.size_gb ? `${q.size_gb} GB` : (q.size_bytes ? _formatBytesShort(q.size_bytes) : "—");
      return `
        <label class="hub-quant-option${checked ? " active" : ""}">
          <span class="hub-quant-left">
            <input type="radio" name="hub-quant-radio" value="${idx}" ${checked ? "checked" : ""} />
            <span>${escapeHtml(q.quant || "GGUF")}${escapeHtml(shardNote)}</span>
          </span>
          <span class="text-muted">${escapeHtml(sizeStr)}</span>
        </label>
      `;
    }).join("");
  } else {
    quantHtml = `<div class="text-xs text-muted">No GGUF quantization files listed.</div>`;
  }

  const mmprojHtml = mmprojs.length > 0
    ? `<label class="hub-mmproj-check">
         <input type="checkbox" id="hub-mmproj-checkbox" ${_hubState.includeMmproj ? "checked" : ""} />
         <span>Include mmproj vision projector (${escapeHtml(mmprojs[0].filename)}${mmprojs[0].size_gb ? ` · ${mmprojs[0].size_gb} GB` : ""})</span>
       </label>`
    : `<label class="hub-mmproj-check" style="opacity:0.55;">
         <input type="checkbox" id="hub-mmproj-checkbox" disabled />
         <span>Include mmproj vision projector (none in repo)</span>
       </label>`;

  const ctaLabel = detail.registry === "ollama" ? "Pull with Ollama" : "Queue Download";

  insp.innerHTML = `
    <div>
      <h3 class="hub-inspector-title">${escapeHtml(detail.name || detail.id)}</h3>
      <div class="hub-inspector-arch">${escapeHtml(archLine)}</div>
    </div>

    <div class="hub-fit-readout ${escapeHtml(fit.fit_level || "muted")}" id="hub-inspector-fit-box">
      ${escapeHtml(fitSummary)}
    </div>

    <div>
      <span class="hub-field-label">Quantization Variant</span>
      <div class="hub-quant-list" role="radiogroup" aria-label="Quantization Variants">
        ${quantHtml}
      </div>
    </div>

    ${mmprojHtml}

    <div>
      <label class="hub-field-label" for="hub-runtime-select">Target Runtime</label>
      <select id="hub-runtime-select" class="hub-select" style="width:100%;">
        <option value="llama.cpp" ${_hubState.targetRuntime === "llama.cpp" ? "selected" : ""}>llama.cpp</option>
        <option value="ollama" ${_hubState.targetRuntime === "ollama" ? "selected" : ""}>Ollama</option>
      </select>
    </div>

    <div class="hub-inspector-footer">
      <button type="button" id="btn-hub-queue-download" class="hub-primary-cta">${escapeHtml(ctaLabel)}</button>
    </div>
  `;

  insp.querySelectorAll('input[name="hub-quant-radio"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      _hubState.selectedQuantIdx = Number(radio.value) || 0;
      renderHubInspector(detail);
    });
  });

  const mmChk = document.getElementById("hub-mmproj-checkbox");
  if (mmChk && !mmChk.disabled) {
    mmChk.addEventListener("change", () => {
      _hubState.includeMmproj = Boolean(mmChk.checked);
    });
  }

  const rtSel = document.getElementById("hub-runtime-select");
  if (rtSel) {
    rtSel.addEventListener("change", () => {
      _hubState.targetRuntime = rtSel.value || "llama.cpp";
    });
  }

  const btnQueue = document.getElementById("btn-hub-queue-download");
  if (btnQueue) {
    btnQueue.addEventListener("click", () => handleHubQueueAction(detail));
  }
}

async function handleHubQueueAction(detail) {
  const quants = detail.quantizations || [];
  const chosen = quants[_hubState.selectedQuantIdx] || quants[0] || null;

  if (detail.registry === "ollama") {
    const tag = (chosen && chosen.tag) || detail.id;
    openModelInstallModal({
      tag,
      name: tag,
      size: chosen && chosen.size_gb ? `${chosen.size_gb} GB` : `${detail.size_gb || 4.7} GB`,
      desc: detail.desc || "Ollama library model",
    }, true);
    return;
  }

  if (!chosen || !Array.isArray(chosen.shards) || chosen.shards.length === 0) {
    showToast("No downloadable GGUF shards found for this variant.", "warning");
    return;
  }

  const files = chosen.shards.map((s) => ({
    filename: s.filename,
    url: s.url,
    size_bytes: s.size_bytes || 0,
    sha256: s.sha256 || "",
    is_mmproj: false,
  }));

  if (_hubState.includeMmproj && Array.isArray(detail.mmproj_files) && detail.mmproj_files.length > 0) {
    const mp = detail.mmproj_files[0];
    files.push({
      filename: mp.filename,
      url: mp.url,
      size_bytes: mp.size_bytes || 0,
      sha256: mp.sha256 || "",
      is_mmproj: true,
    });
  }

  try {
    const res = await fetch(`${API_BASE}/api/hub/queue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "enqueue",
        model_id: detail.id,
        registry: detail.registry,
        quantization: chosen.quant || "GGUF",
        runtime: _hubState.targetRuntime,
        files,
      }),
    });
    const data = await res.json();
    if (data.success) {
      showToast(`Queued ${detail.id} (${chosen.quant || "GGUF"}) for download.`, "success", "Download Queued");
      switchHubTab("queue");
      await loadHubQueue();
    } else {
      showToast(data.error || "Could not queue download.", "error");
    }
  } catch (err) {
    showToast(`Download queue error: ${err.message}`, "error");
  }
}

async function loadHubWatchFolders() {
  try {
    const res = await fetch(`${API_BASE}/api/hub/watch_folders`);
    const data = await res.json();
    if (!data.success) return;
    _hubState.watchFolders = data.watch_folders || [];
    _hubState.detectedFolders = data.detected_folders || [];
    _hubState.indexedModels = data.models || [];
    renderHubWatchFolders();
    renderHubIndexedModels();
  } catch (err) {
    console.error("Error loading watch folders:", err);
  }
}

function renderHubWatchFolders() {
  const chipsEl = document.getElementById("hub-watch-folders-list");
  const detEl = document.getElementById("hub-detected-folders-bar");
  if (chipsEl) {
    chipsEl.innerHTML = "";
    if (_hubState.watchFolders.length === 0) {
      chipsEl.innerHTML = `<span class="text-xs text-muted">No watch folders connected yet. Click "+ Add Watch Folder" or import LM Studio models.</span>`;
    } else {
      _hubState.watchFolders.forEach((wf) => {
        const chip = document.createElement("div");
        chip.className = "hub-watch-chip";
        chip.innerHTML = `
          <span class="font-mono">${escapeHtml(wf.label || wf.path)}</span>
          <span class="hub-pill mono">${wf.model_count || 0}</span>
          <button type="button" class="btn btn-secondary btn-xs btn-unlink-wf" title="Unlink folder from index (never deletes disk files)">Unlink</button>
        `;
        chip.querySelector(".btn-unlink-wf").addEventListener("click", async () => {
          const res = await fetch(`${API_BASE}/api/hub/watch_folders`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "remove", path: wf.path }),
          });
          const data = await res.json();
          if (data.success) {
            showToast(`Unlinked watch folder (disk files untouched).`, "info", "Watch Folder Removed");
            await loadHubWatchFolders();
            await loadInstalledModels();
          }
        });
        chipsEl.appendChild(chip);
      });
    }
  }

  if (detEl) {
    const connectedSet = new Set(_hubState.watchFolders.map((w) => String(w.path || "").toLowerCase()));
    const unconnected = _hubState.detectedFolders.filter((d) => !connectedSet.has(String(d.path || "").toLowerCase()));
    if (unconnected.length === 0) {
      detEl.classList.add("hidden");
      detEl.innerHTML = "";
    } else {
      detEl.classList.remove("hidden");
      detEl.innerHTML = "";
      const first = unconnected[0];
      const msg = document.createElement("span");
      msg.textContent = `Detected existing ${first.label} library: ${first.path}`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-primary btn-xs";
      btn.textContent = `Import ${first.label} (1-Click)`;
      btn.addEventListener("click", () => addHubWatchFolder(first.path, first.label));
      detEl.appendChild(msg);
      detEl.appendChild(btn);
    }
  }
}

function renderHubIndexedModels() {
  const grid = document.getElementById("hub-indexed-gguf-list");
  const summary = document.getElementById("hub-indexed-summary");
  if (summary) summary.textContent = `${_hubState.indexedModels.length} indexed`;
  if (!grid) return;
  grid.innerHTML = "";

  if (_hubState.indexedModels.length === 0) {
    grid.innerHTML = `<div class="hub-empty-state">No external GGUF models indexed yet. Add a watch folder above to discover local .gguf files.</div>`;
    return;
  }

  _hubState.indexedModels.forEach((m) => {
    const fit = m.fit || { fit_badge: "CPU OFFLOAD", fit_level: "muted" };
    const ctxK = m.native_ctx ? `${Math.round(Number(m.native_ctx) / 1024)}K ctx` : "8K ctx";
    const card = document.createElement("div");
    card.className = "hub-local-card";
    card.innerHTML = `
      <div class="hub-model-card-top">
        <div style="min-width:0;">
          <h4 class="hub-model-title">${escapeHtml(m.name)}</h4>
          <div class="hub-model-meta">
            <span class="hub-pill mono">${escapeHtml(m.quantization || "GGUF")}</span>
            <span class="hub-pill mono">${escapeHtml(String(m.size_gb || 0))} GB</span>
            <span class="hub-pill mono">${escapeHtml(ctxK)}</span>
            ${m.mmproj_path ? `<span class="hub-pill mono">mmproj</span>` : ""}
            ${m.shard_count > 1 ? `<span class="hub-pill mono">${m.shard_count} shards</span>` : ""}
          </div>
        </div>
        <span class="hub-fit-badge ${escapeHtml(fit.fit_level || "muted")}">${escapeHtml(fit.fit_badge || "CPU OFFLOAD")}</span>
      </div>
      <div class="text-xs text-muted font-mono" style="word-break:break-all;">${escapeHtml(m.path || "")}</div>
      <div class="hub-local-card-actions">
        <select class="hub-select hub-local-runtime-sel" aria-label="Runtime for ${escapeHtml(m.name)}">
          <option value="llama.cpp" ${(m.preferred_runtime || "llama.cpp") === "llama.cpp" ? "selected" : ""}>llama.cpp</option>
          <option value="ollama" ${m.preferred_runtime === "ollama" ? "selected" : ""}>Ollama</option>
        </select>
        <button type="button" class="btn btn-primary btn-xs btn-use-indexed-model">Use in Chat</button>
      </div>
    `;

    card.querySelector(".hub-local-runtime-sel").addEventListener("change", async (e) => {
      const rt = e.target.value;
      const res = await fetch(`${API_BASE}/api/hub/watch_folders`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "set_runtime", model: m.name, runtime: rt }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Runtime for ${m.name} set to ${rt}.`, "success", "Runtime Updated");
      }
    });

    card.querySelector(".btn-use-indexed-model").addEventListener("click", async () => {
      await switchModel(m.name);
      showToast(`Activated ${m.name} for Chat.`, "success", "Model Switched");
    });

    grid.appendChild(card);
  });
}

async function loadHubQueue() {
  try {
    const res = await fetch(`${API_BASE}/api/hub/queue`);
    const data = await res.json();
    if (!data.success) return;
    _hubState.queueJobs = data.jobs || [];
    renderHubQueue(_hubState.queueJobs);

    const activeCount = _hubState.queueJobs.filter((j) => ["queued", "downloading", "verifying"].includes(j.status)).length;
    const badge = document.getElementById("hub-queue-count-badge");
    if (badge) badge.textContent = String(activeCount || _hubState.queueJobs.length);

    if (!_hubState.queuePoller) {
      _hubState.queuePoller = createSingleFlightPoller(() => loadHubQueue(), 1200);
    }
    if (activeCount > 0) {
      _hubState.queuePoller.start(false);
    } else {
      _hubState.queuePoller.stop();
    }
  } catch (err) {
    console.error("Error loading hub queue:", err);
  }
}

function renderHubQueue(jobs) {
  const listEl = document.getElementById("hub-queue-list");
  if (!listEl) return;
  listEl.innerHTML = "";

  if (!jobs || jobs.length === 0) {
    listEl.innerHTML = `<div class="hub-empty-state">No downloads in queue. Select a model in Discover to queue a download.</div>`;
    return;
  }

  jobs.forEach((job) => {
    const card = document.createElement("div");
    card.className = "hub-queue-card";
    const pct = Math.min(100, Math.max(0, Number(job.progress_pct || 0)));
    const statusBadgeClass = job.status === "completed" ? "good" : (job.status === "error" ? "bad" : (job.status === "paused" ? "warn" : "muted"));

    const filesHtml = (job.files || []).map((f) => {
      const shaTag = f.sha256_verified ? " · SHA-256 OK" : (f.status === "verifying" ? " · Verifying SHA-256..." : "");
      return `<div>${escapeHtml(f.filename)} — ${escapeHtml(_formatBytesShort(f.downloaded_bytes))} / ${escapeHtml(_formatBytesShort(f.size_bytes))}${escapeHtml(shaTag)}</div>`;
    }).join("");

    const actionButtons = [];
    if (job.status === "downloading" || job.status === "queued") {
      actionButtons.push(`<button type="button" class="btn btn-secondary btn-xs btn-q-action" data-action="pause">Pause</button>`);
    }
    if (job.status === "paused" || job.status === "error") {
      actionButtons.push(`<button type="button" class="btn btn-primary btn-xs btn-q-action" data-action="resume">Resume</button>`);
    }
    if (job.status !== "completed" && job.status !== "cancelled") {
      actionButtons.push(`<button type="button" class="btn btn-secondary btn-xs text-danger btn-q-action" data-action="cancel">Cancel</button>`);
    }
    if (["completed", "cancelled", "error"].includes(job.status)) {
      actionButtons.push(`<button type="button" class="btn btn-secondary btn-xs btn-q-action" data-action="remove">Dismiss</button>`);
    }

    card.innerHTML = `
      <div class="hub-queue-top">
        <div>
          <strong class="font-mono" style="font-size:13px;">${escapeHtml(job.model_id)}</strong>
          <span class="hub-pill mono" style="margin-left:6px;">${escapeHtml(job.quantization || "GGUF")}</span>
          <span class="hub-fit-badge ${statusBadgeClass}" style="margin-left:6px;">${escapeHtml(job.status)}</span>
        </div>
        <div class="flex-center-gap">
          <span class="font-mono text-xs">${pct.toFixed(1)}%</span>
          ${actionButtons.join("")}
        </div>
      </div>
      <div class="hub-queue-progress-track">
        <div class="hub-queue-progress-fill" style="width:${pct}%"></div>
      </div>
      <div class="hub-queue-files">${filesHtml}</div>
      ${job.error ? `<div class="text-xs text-danger">${escapeHtml(job.error)}</div>` : ""}
    `;

    card.querySelectorAll(".btn-q-action").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const action = btn.dataset.action;
        await fetch(`${API_BASE}/api/hub/queue`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, job_id: job.job_id }),
        });
        await loadHubQueue();
        if (action === "resume" || job.status === "completed") {
          loadHubWatchFolders();
          loadInstalledModels();
        }
      });
    });

    listEl.appendChild(card);
  });
}

let _modalA11yInitialized = false;

function setupModalAccessibilityController() {
  if (_modalA11yInitialized) return;
  _modalA11yInitialized = true;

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
    '[contenteditable]:not([contenteditable="false"])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(", ");

  const DESTRUCTIVE_SELECTOR = ".btn-danger, .btn-danger-solid";
  const DESTRUCTIVE_MODAL_IDS = new Set([
    "model-delete-confirm-modal",
    "api-key-remove-modal",
  ]);
  const SKIP_INERT_TAGS = new Set(["SCRIPT", "STYLE", "LINK", "META", "TEMPLATE", "NOSCRIPT"]);

  const openStack = []; // [{ modal, previousFocus }]
  const focusHistory = [];
  const inertedElements = new Set();

  function recordFocus(el) {
    if (!el || el === document || el === window) return;
    if (focusHistory[focusHistory.length - 1] !== el) {
      focusHistory.push(el);
      if (focusHistory.length > 20) focusHistory.shift();
    }
  }

  function clearInert(el) {
    if (!el) return;
    try { el.inert = false; } catch (_) {}
    el.removeAttribute("inert");
  }

  function applyInert(el) {
    if (!el) return;
    try { el.inert = true; } catch (_) {}
    el.setAttribute("inert", "");
  }

  function syncInertState() {
    const desiredInert = new Set();

    if (openStack.length > 0) {
      const topModal = openStack[openStack.length - 1].modal;
      if (topModal && isModalVisible(topModal)) {
        const toastContainer = document.getElementById("toast-container");
        const ancestors = new Set();

        let cur = topModal;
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

  function isDestructiveControl(el) {
    return Boolean(el && typeof el.matches === "function" && el.matches(DESTRUCTIVE_SELECTOR));
  }

  function isDestructiveModal(modal) {
    if (!modal) return false;
    if (DESTRUCTIVE_MODAL_IDS.has(modal.id)) return true;
    if (modal.getAttribute("role") === "alertdialog") return true;
    const focusables = getFocusableElements(modal);
    return focusables.some((el) => isDestructiveControl(el));
  }

  document.addEventListener("focusin", (e) => {
    const target = e.target;
    if (openStack.length > 0) {
      const topModal = openStack[openStack.length - 1].modal;
      if (topModal && isModalVisible(topModal) && target && !topModal.contains(target)) {
        const toastContainer = document.getElementById("toast-container");
        if (!toastContainer || !toastContainer.contains(target)) {
          focusIntoModal(topModal);
          return;
        }
      }
    }
    recordFocus(target);
  }, true);

  function isModalVisible(modal) {
    if (!modal || !modal.isConnected) return false;
    if (modal.classList.contains("hidden")) return false;
    if (modal.style && modal.style.display === "none") return false;
    return true;
  }

  function getFocusableElements(container) {
    if (!container) return [];
    const nodes = Array.from(container.querySelectorAll(FOCUSABLE_SELECTOR));
    return nodes.filter((el) => {
      if (!el || !el.isConnected) return false;
      if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
      if (el.closest(".hidden")) return false;
      if (el.closest("[inert]")) return false;
      if (el.getAttribute("aria-hidden") === "true") return false;
      if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
      if (typeof window.getComputedStyle === "function") {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
      }
      return true;
    });
  }

  function findPreviousFocusFor(modal) {
    const active = document.activeElement;
    if (active && active !== document.body && !modal.contains(active)) {
      return active;
    }
    for (let i = focusHistory.length - 1; i >= 0; i--) {
      const candidate = focusHistory[i];
      if (candidate && candidate.isConnected && !modal.contains(candidate)) {
        return candidate;
      }
    }
    return active && !modal.contains(active) ? active : null;
  }

  function focusIntoModal(modal) {
    if (!modal) return;
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    const focusables = getFocusableElements(modal);
    let target = null;
    if (isDestructiveModal(modal)) {
      target =
        focusables.find(
          (el) =>
            !isDestructiveControl(el) &&
            (/cancel/i.test(el.id || "") || el.classList.contains("btn-secondary"))
        ) ||
        focusables.find((el) => !isDestructiveControl(el)) ||
        modal;
    } else {
      target = focusables.length > 0 ? focusables[0] : modal;
    }
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch (_) {}
    }
  }

  function restoreFocus(previousFocus) {
    if (openStack.length > 0) {
      const top = openStack[openStack.length - 1].modal;
      if (top && isModalVisible(top)) {
        if (
          previousFocus &&
          top.contains(previousFocus) &&
          previousFocus.isConnected &&
          !previousFocus.disabled &&
          typeof previousFocus.focus === "function"
        ) {
          try {
            previousFocus.focus();
            if (document.activeElement === previousFocus) return;
          } catch (_) {}
        }
        if (!top.contains(document.activeElement)) {
          focusIntoModal(top);
        }
        return;
      }
    }
    if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
      try {
        previousFocus.focus();
        return;
      } catch (_) {}
    }
    if (document.body && typeof document.body.focus === "function") {
      try { document.body.focus(); } catch (_) {}
    }
  }

  function onModalOpened(modal) {
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    const existingIdx = openStack.findIndex((entry) => entry.modal === modal);
    if (existingIdx !== -1) {
      syncInertState();
      return;
    }

    const previousFocus = findPreviousFocusFor(modal);
    openStack.push({ modal, previousFocus });
    syncInertState();

    if (
      !modal.contains(document.activeElement) ||
      (isDestructiveModal(modal) && isDestructiveControl(document.activeElement))
    ) {
      focusIntoModal(modal);
    }
  }

  function onModalClosed(modal) {
    const idx = openStack.findIndex((entry) => entry.modal === modal);
    if (idx === -1) return;
    const [entry] = openStack.splice(idx, 1);
    syncInertState();
    restoreFocus(entry.previousFocus);
  }

  function syncOpenModals() {
    const allModals = Array.from(document.querySelectorAll(".modal-backdrop"));
    // Remove closed modals first
    let lastClosed = null;
    for (let i = openStack.length - 1; i >= 0; i--) {
      if (!isModalVisible(openStack[i].modal)) {
        const [entry] = openStack.splice(i, 1);
        lastClosed = entry;
      }
    }
    // Add newly visible modals
    for (const modal of allModals) {
      if (isModalVisible(modal) && !openStack.some((e) => e.modal === modal)) {
        onModalOpened(modal);
      }
    }
    syncInertState();
    if (lastClosed) {
      restoreFocus(lastClosed.previousFocus);
    }
  }

  const CONFIRMATION_MODAL_IDS = new Set([
    "online-consent-modal",
    "pai-dialog-modal",
    "model-delete-confirm-modal",
    "api-key-remove-modal",
  ]);

  function closeModalById(modal) {
    if (!modal) return;
    switch (modal.id) {
      case "preflight-modal":
        if (typeof dismissPreflightModal === "function") {
          dismissPreflightModal();
          return;
        }
        break;
      case "model-delete-confirm-modal":
        if (typeof closeDeleteModelModal === "function") {
          closeDeleteModelModal();
        }
        return;
      case "model-install-modal": {
        const btn = document.getElementById("btn-close-install-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "writing-style-modal": {
        const btn = document.getElementById("btn-close-style-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "api-key-modal":
        if (typeof closeApiKeyModal === "function") {
          closeApiKeyModal();
          return;
        }
        break;
      case "api-key-remove-modal":
        if (typeof closeRemoveKeyModal === "function") {
          closeRemoveKeyModal();
        }
        return;
      case "online-consent-modal": {
        const btn = document.getElementById("btn-close-online-consent-modal");
        if (btn && !btn.disabled) {
          btn.click();
          return;
        }
        const cancelBtn = document.getElementById("btn-cancel-online-consent-modal");
        if (cancelBtn && !cancelBtn.disabled) {
          cancelBtn.click();
          return;
        }
        return;
      }
      case "update-modal": {
        const btn = document.getElementById("btn-close-update-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      case "pai-dialog-modal": {
        const btn = document.getElementById("pai-dialog-close");
        if (btn && !btn.disabled) {
          btn.click();
          return;
        }
        const cancelBtn = document.getElementById("pai-dialog-cancel");
        if (cancelBtn && !cancelBtn.disabled) {
          cancelBtn.click();
          return;
        }
        return;
      }
      case "memory-optimizer-modal":
        if (typeof closeMemoryOptimizerModal === "function") {
          closeMemoryOptimizerModal();
          return;
        }
        break;
      case "skill-distill-modal": {
        const btn = document.getElementById("btn-close-skill-modal");
        if (btn) {
          btn.click();
          return;
        }
        break;
      }
      default:
        break;
    }

    if (CONFIRMATION_MODAL_IDS.has(modal.id)) {
      return;
    }

    const fallbackClose = modal.querySelector(".btn-close-modal");
    if (fallbackClose) {
      fallbackClose.click();
    }
    if (isModalVisible(modal)) {
      modal.classList.add("hidden");
      modal.style.display = "none";
    }
  }

  const modals = Array.from(document.querySelectorAll(".modal-backdrop"));
  const observer = new MutationObserver((mutations) => {
    const seen = new Set();
    for (const m of mutations) {
      if (m.target && !seen.has(m.target)) {
        seen.add(m.target);
        if (isModalVisible(m.target)) {
          onModalOpened(m.target);
        } else {
          onModalClosed(m.target);
        }
      }
    }
  });

  for (const modal of modals) {
    if (!modal.hasAttribute("tabindex")) {
      modal.setAttribute("tabindex", "-1");
    }
    observer.observe(modal, { attributes: true, attributeFilter: ["class", "style"] });
    if (isModalVisible(modal)) {
      onModalOpened(modal);
    }
  }

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" && e.key !== "Tab") return;

    syncOpenModals();
    if (openStack.length === 0) return;

    const topEntry = openStack[openStack.length - 1];
    const topModal = topEntry && topEntry.modal;
    if (!topModal || !isModalVisible(topModal)) return;

    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeModalById(topModal);
      syncOpenModals();
      if (
        isModalVisible(topModal) &&
        (!topModal.contains(document.activeElement) ||
          (document.activeElement && document.activeElement.disabled))
      ) {
        focusIntoModal(topModal);
      }
      return;
    }

    if (e.key === "Tab") {
      const focusables = getFocusableElements(topModal);
      if (focusables.length === 0) {
        e.preventDefault();
        focusIntoModal(topModal);
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;

      if (!topModal.contains(active)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
        return;
      }

      if (e.shiftKey) {
        if (active === first || active === topModal) {
          e.preventDefault();
          last.focus();
        }
      } else if (active === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }, true);
}

// ============================================================================
// Developer Tab · Local OpenAI-Compatible Loopback Server Controller
// ============================================================================

const _devServerState = {
  running: false,
  host: "127.0.0.1",
  port: 1234,
  baseUrl: "http://127.0.0.1:1234/v1",
  requireAuth: true,
  apiKey: "",
  apiKeyMasked: "sk-hugur-••••••••",
  corsEnabled: false,
  autoStart: false,
  suggestedPort: null,
  snippetTab: "cursor",
  logFilter: "all",
  logsPaused: false,
  pollTimer: null,
};

function _devDefaultModelName() {
  if (Array.isArray(availableModels) && availableModels.length > 0) {
    const first = availableModels.find((m) => m && m.name && m.model_type !== "image");
    if (first && first.name) return first.name;
  }
  return "qwen2.5-coder:7b";
}

function _devRenderQuickConnectSnippet() {
  const codeEl = document.getElementById("dev-quick-connect-code");
  if (!codeEl) return;
  const baseUrl = _devServerState.baseUrl || `http://127.0.0.1:${_devServerState.port}/v1`;
  const model = _devDefaultModelName();
  const keyDisplay = _devServerState.requireAuth
    ? (_devServerState.apiKeyMasked || "sk-hugur-••••••••")
    : "hugur-local";

  let text = "";
  if (_devServerState.snippetTab === "continue") {
    text = JSON.stringify(
      {
        models: [
          {
            title: "HUGUR Local",
            provider: "openai",
            model,
            apiBase: baseUrl,
            apiKey: keyDisplay,
          },
        ],
        embeddingsProvider: {
          provider: "openai",
          model: "nomic-embed-text",
          apiBase: baseUrl,
          apiKey: keyDisplay,
        },
      },
      null,
      2
    );
  } else if (_devServerState.snippetTab === "curl") {
    const authLine = _devServerState.requireAuth
      ? `  -H "Authorization: Bearer ${keyDisplay}" \\\n`
      : "";
    text =
      `# Chat completions\n` +
      `curl ${baseUrl}/chat/completions \\\n` +
      authLine +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"model":"${model}","stream":true,"messages":[{"role":"user","content":"Hello"}]}'\n\n` +
      `# Embeddings\n` +
      `curl ${baseUrl}/embeddings \\\n` +
      authLine +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"model":"nomic-embed-text","input":"Hello from HUGUR"}'`;
  } else {
    text = JSON.stringify(
      {
        "openai.apiBase": baseUrl,
        "openai.apiKey": keyDisplay,
        model,
      },
      null,
      2
    );
  }
  codeEl.textContent = text;
}

function _devRenderPortConflict(errorMsg, suggestedPort) {
  const banner = document.getElementById("dev-port-conflict-banner");
  const msgEl = document.getElementById("dev-port-conflict-msg");
  const altBtn = document.getElementById("dev-use-alt-port-btn");
  if (!banner) return;
  if (errorMsg) {
    banner.classList.remove("hidden");
    if (msgEl) msgEl.textContent = errorMsg;
    if (altBtn) {
      if (suggestedPort) {
        altBtn.classList.remove("hidden");
        altBtn.textContent = `Use Port ${suggestedPort}`;
        altBtn.dataset.altPort = String(suggestedPort);
      } else {
        altBtn.classList.add("hidden");
      }
    }
  } else {
    banner.classList.add("hidden");
  }
}

function _devApplyStatusToUI(data) {
  if (!data || typeof data !== "object") return;
  _devServerState.running = Boolean(data.running);
  if (data.host) _devServerState.host = data.host;
  if (data.port) _devServerState.port = Number(data.port);
  _devServerState.baseUrl = data.base_url || `http://${_devServerState.host}:${_devServerState.port}/v1`;
  if (typeof data.require_auth === "boolean") _devServerState.requireAuth = data.require_auth;
  if (typeof data.api_key === "string") _devServerState.apiKey = data.api_key;
  if (typeof data.api_key_masked === "string") _devServerState.apiKeyMasked = data.api_key_masked;
  if (typeof data.cors_enabled === "boolean") _devServerState.corsEnabled = data.cors_enabled;
  if (typeof data.auto_start === "boolean") _devServerState.autoStart = data.auto_start;
  _devServerState.suggestedPort = data.suggested_port || null;

  const toggleBtn = document.getElementById("dev-server-toggle-btn");
  const toggleLabel = document.getElementById("dev-server-toggle-label");
  const dot = document.getElementById("dev-endpoint-dot");
  const urlEl = document.getElementById("dev-endpoint-url");
  const portInput = document.getElementById("dev-port-input");
  const authToggle = document.getElementById("dev-auth-toggle");
  const keyInput = document.getElementById("dev-api-key-input");
  const corsToggle = document.getElementById("dev-cors-toggle");
  const autoStartCb = document.getElementById("dev-autostart-checkbox");

  if (toggleBtn) toggleBtn.setAttribute("aria-pressed", String(_devServerState.running));
  if (toggleLabel) toggleLabel.textContent = _devServerState.running ? "Server Running" : "Server Stopped";
  if (dot) dot.classList.toggle("running", _devServerState.running);
  if (urlEl) urlEl.textContent = _devServerState.baseUrl;
  if (portInput && document.activeElement !== portInput) {
    portInput.value = String(_devServerState.port);
  }
  if (authToggle) authToggle.setAttribute("aria-checked", String(_devServerState.requireAuth));
  if (keyInput) keyInput.value = _devServerState.apiKeyMasked || "sk-hugur-••••••••";
  if (corsToggle) corsToggle.setAttribute("aria-checked", String(_devServerState.corsEnabled));
  if (autoStartCb) autoStartCb.checked = _devServerState.autoStart;

  if (data.last_error) {
    _devRenderPortConflict(data.last_error, data.suggested_port);
  } else {
    _devRenderPortConflict("", null);
  }
  _devRenderQuickConnectSnippet();
}

function _devFormatLatency(ms) {
  const n = Number(ms || 0);
  if (n >= 1000) return `${(n / 1000).toFixed(2)}s`;
  return `${Math.round(n)}ms`;
}

function _devRenderLogs(payload) {
  const tbody = document.getElementById("dev-logs-tbody");
  const countBadge = document.getElementById("dev-logs-count");
  if (!tbody) return;
  const logs = Array.isArray(payload?.logs) ? payload.logs : [];
  const total = Number(payload?.total ?? logs.length);
  if (countBadge) {
    countBadge.textContent = `${total} ${total === 1 ? "event" : "events"}`;
  }
  tbody.textContent = "";
  if (logs.length === 0) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 6;
    td.className = "dev-logs-empty";
    td.textContent =
      _devServerState.logFilter === "all"
        ? "No API requests recorded yet. Start the Local Server and send a request to /v1/models or /v1/chat/completions."
        : "No matching server logs for this filter.";
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  for (const entry of logs) {
    const tr = document.createElement("tr");

    const tdTime = document.createElement("td");
    tdTime.className = "dev-log-time";
    tdTime.textContent = entry.time_display || "";
    tr.appendChild(tdTime);

    const tdMethod = document.createElement("td");
    const mPill = document.createElement("span");
    mPill.className = "dev-method-pill";
    mPill.textContent = entry.method || "GET";
    tdMethod.appendChild(mPill);
    tr.appendChild(tdMethod);

    const tdPath = document.createElement("td");
    tdPath.textContent = entry.path || "";
    if (entry.error) {
      const errSpan = document.createElement("span");
      errSpan.className = "dev-log-error-sub";
      errSpan.title = entry.error;
      errSpan.textContent = entry.error;
      tdPath.appendChild(errSpan);
    }
    tr.appendChild(tdPath);

    const tdModel = document.createElement("td");
    const modelSpan = document.createElement("span");
    modelSpan.textContent = entry.model || "-";
    tdModel.appendChild(modelSpan);
    if (entry.stream) {
      const streamBadge = document.createElement("span");
      streamBadge.className = "dev-stream-pill";
      streamBadge.textContent = "stream";
      tdModel.appendChild(streamBadge);
    }
    tr.appendChild(tdModel);

    const tdStatus = document.createElement("td");
    const st = Number(entry.status || 0);
    tdStatus.className = st >= 400 ? "dev-status-err" : "dev-status-ok";
    tdStatus.textContent = entry.status_text || String(st);
    tr.appendChild(tdStatus);

    const tdLatency = document.createElement("td");
    tdLatency.className = "dev-col-right";
    tdLatency.textContent = _devFormatLatency(entry.latency_ms);
    tr.appendChild(tdLatency);

    tbody.appendChild(tr);
  }
}

async function fetchDeveloperServerStatus() {
  try {
    const resp = await fetch(`${API_BASE}/api/local-server/status`);
    if (!resp.ok) return;
    const data = await resp.json();
    _devApplyStatusToUI(data);
  } catch (_) {}
}

async function fetchDeveloperServerLogs() {
  if (_devServerState.logsPaused) return;
  try {
    const q = encodeURIComponent(_devServerState.logFilter || "all");
    const resp = await fetch(`${API_BASE}/api/local-server/logs?status=${q}&limit=200`);
    if (!resp.ok) return;
    const data = await resp.json();
    _devRenderLogs(data);
  } catch (_) {}
}

async function updateDeveloperServerConfig(updates) {
  try {
    const resp = await fetch(`${API_BASE}/api/local-server/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updates),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.status === 409 && data.port_conflict) {
      _devApplyStatusToUI(data);
      const portInputEl = document.getElementById("dev-port-input");
      if (portInputEl && data.port) {
        portInputEl.value = String(_devServerState.port);
      }
      _devRenderPortConflict(data.error, data.suggested_port);
      showToast(data.error || "Port already in use.", "warning", "Port Conflict");
      return data;
    }
    if (!resp.ok || data.success === false) {
      showToast(data.error || "Failed to update local server configuration.", "error");
      return data;
    }
    _devApplyStatusToUI(data);
    return data;
  } catch (err) {
    showToast(`Config update failed: ${err.message}`, "error");
    return null;
  }
}

const _devServerLogsPoller = createSingleFlightPoller(async () => {
  if (currentTab !== "developer" || isAppWindowHidden()) {
    _devServerLogsPoller.stop();
    return;
  }
  await fetchDeveloperServerLogs();
}, 1000);

registerVisibilityListener((hidden) => {
  if (hidden) {
    _devServerLogsPoller.stop();
  } else if (currentTab === "developer") {
    fetchDeveloperServerStatus();
    _devServerLogsPoller.start(true);
  }
});

function onEnterDeveloperTab() {
  fetchDeveloperServerStatus();
  fetchDeveloperServerLogs();
  _devServerLogsPoller.start(false);
}

function onLeaveDeveloperTab() {
  _devServerLogsPoller.stop();
}

function setupDeveloperLocalServer() {
  const toggleBtn = document.getElementById("dev-server-toggle-btn");
  const copyUrlBtn = document.getElementById("dev-copy-url-btn");
  const portInput = document.getElementById("dev-port-input");
  const portApplyBtn = document.getElementById("dev-port-apply-btn");
  const altPortBtn = document.getElementById("dev-use-alt-port-btn");
  const authToggle = document.getElementById("dev-auth-toggle");
  const copyKeyBtn = document.getElementById("dev-copy-key-btn");
  const rotateKeyBtn = document.getElementById("dev-rotate-key-btn");
  const corsToggle = document.getElementById("dev-cors-toggle");
  const autoStartCb = document.getElementById("dev-autostart-checkbox");
  const copySnippetBtn = document.getElementById("dev-copy-snippet-btn");
  const pauseBtn = document.getElementById("dev-logs-pause-btn");
  const clearBtn = document.getElementById("dev-logs-clear-btn");

  if (toggleBtn) {
    toggleBtn.addEventListener("click", async () => {
      toggleBtn.disabled = true;
      try {
        if (_devServerState.running) {
          const resp = await fetch(`${API_BASE}/api/local-server/stop`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          const data = await resp.json().catch(() => ({}));
          _devApplyStatusToUI(data);
          showToast("Local OpenAI server stopped.", "info", "Developer Server");
        } else {
          const reqPort = portInput ? Number(portInput.value || _devServerState.port) : _devServerState.port;
          const resp = await fetch(`${API_BASE}/api/local-server/start`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ port: reqPort }),
          });
          const data = await resp.json().catch(() => ({}));
          if (resp.status === 409 && data.port_conflict) {
            _devApplyStatusToUI(data);
            _devRenderPortConflict(data.error, data.suggested_port);
            showToast(data.error || "Port already in use.", "warning", "Port Conflict");
          } else if (resp.ok && data.running) {
            _devApplyStatusToUI(data);
            showToast(`Listening on ${data.base_url}`, "success", "Local Server Running");
          } else {
            showToast(data.error || "Failed to start local OpenAI server.", "error");
          }
        }
      } catch (err) {
        showToast(`Local server error: ${err.message}`, "error");
      } finally {
        toggleBtn.disabled = false;
      }
    });
  }

  if (copyUrlBtn) {
    copyUrlBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(_devServerState.baseUrl);
        const orig = copyUrlBtn.textContent;
        copyUrlBtn.textContent = "Copied!";
        setTimeout(() => { copyUrlBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy URL to clipboard.", "warning");
      }
    });
  }

  const applyPort = async () => {
    if (!portInput) return;
    const p = Number(portInput.value);
    if (!Number.isInteger(p) || p < 1024 || p > 65535) {
      showToast("Port must be an integer between 1024 and 65535.", "warning");
      portInput.value = String(_devServerState.port);
      return;
    }
    const res = await updateDeveloperServerConfig({ port: p });
    if (res && res.success) {
      showToast(`Local server port set to ${res.port}.`, "success", "Developer Server");
    }
  };

  if (portApplyBtn) portApplyBtn.addEventListener("click", applyPort);
  if (portInput) {
    portInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        applyPort();
      }
    });
  }

  if (altPortBtn) {
    altPortBtn.addEventListener("click", async () => {
      const alt = Number(altPortBtn.dataset.altPort || 0);
      if (!alt) return;
      if (portInput) portInput.value = String(alt);
      const resp = await fetch(`${API_BASE}/api/local-server/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ port: alt }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.running) {
        _devApplyStatusToUI(data);
        showToast(`Switched to ${data.base_url}`, "success", "Local Server Running");
      } else {
        showToast(data.error || "Failed to bind alternate port.", "error");
      }
    });
  }

  if (authToggle) {
    authToggle.addEventListener("click", async () => {
      const nextVal = !_devServerState.requireAuth;
      const res = await updateDeveloperServerConfig({ require_auth: nextVal });
      if (res && res.success) {
        showToast(
          nextVal ? "Bearer API key authentication enabled." : "Bearer API key authentication disabled.",
          "info",
          "Developer Server"
        );
      }
    });
  }

  if (copyKeyBtn) {
    copyKeyBtn.addEventListener("click", async () => {
      if (!_devServerState.apiKey) return;
      try {
        await navigator.clipboard.writeText(_devServerState.apiKey);
        const orig = copyKeyBtn.textContent;
        copyKeyBtn.textContent = "Copied";
        setTimeout(() => { copyKeyBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy API key to clipboard.", "warning");
      }
    });
  }

  if (rotateKeyBtn) {
    rotateKeyBtn.addEventListener("click", async () => {
      const res = await updateDeveloperServerConfig({ rotate_key: true });
      if (res && res.success) {
        showToast("Generated a new local Bearer API key.", "success", "Key Rotated");
      }
    });
  }

  if (corsToggle) {
    corsToggle.addEventListener("click", async () => {
      const nextVal = !_devServerState.corsEnabled;
      const res = await updateDeveloperServerConfig({ cors_enabled: nextVal });
      if (res && res.success) {
        showToast(
          nextVal ? "CORS enabled for Local OpenAI Server." : "CORS disabled for Local OpenAI Server.",
          "info",
          "Developer Server"
        );
      }
    });
  }

  if (autoStartCb) {
    autoStartCb.addEventListener("change", async () => {
      await updateDeveloperServerConfig({ auto_start: Boolean(autoStartCb.checked) });
    });
  }

  const snippetTabs = Array.from(document.querySelectorAll("[data-dev-snippet]"));
  const snippetPanel = document.getElementById("dev-quick-connect-code");
  const activateSnippetTab = (targetBtn, moveFocus = false) => {
    if (!targetBtn) return;
    snippetTabs.forEach((b) => {
      const isSelected = b === targetBtn;
      b.classList.toggle("active", isSelected);
      b.setAttribute("aria-selected", isSelected ? "true" : "false");
      b.setAttribute("tabindex", isSelected ? "0" : "-1");
    });
    if (snippetPanel && targetBtn.id) {
      snippetPanel.setAttribute("aria-labelledby", targetBtn.id);
    }
    _devServerState.snippetTab = targetBtn.getAttribute("data-dev-snippet") || "cursor";
    _devRenderQuickConnectSnippet();
    if (moveFocus) {
      targetBtn.focus();
    }
  };

  snippetTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => {
      activateSnippetTab(btn, false);
    });
    btn.addEventListener("keydown", (ev) => {
      let nextIdx = -1;
      if (ev.key === "ArrowRight") {
        nextIdx = (idx + 1) % snippetTabs.length;
      } else if (ev.key === "ArrowLeft") {
        nextIdx = (idx - 1 + snippetTabs.length) % snippetTabs.length;
      } else if (ev.key === "Home") {
        nextIdx = 0;
      } else if (ev.key === "End") {
        nextIdx = snippetTabs.length - 1;
      }
      if (nextIdx !== -1) {
        ev.preventDefault();
        activateSnippetTab(snippetTabs[nextIdx], true);
      }
    });
  });

  if (copySnippetBtn) {
    copySnippetBtn.addEventListener("click", async () => {
      const codeEl = document.getElementById("dev-quick-connect-code");
      if (!codeEl) return;
      try {
        await navigator.clipboard.writeText(codeEl.textContent || "");
        const orig = copySnippetBtn.textContent;
        copySnippetBtn.textContent = "Copied!";
        setTimeout(() => { copySnippetBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy snippet.", "warning");
      }
    });
  }

  document.querySelectorAll("[data-dev-log-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-dev-log-filter]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      _devServerState.logFilter = btn.getAttribute("data-dev-log-filter") || "all";
      fetchDeveloperServerLogs();
    });
  });

  if (pauseBtn) {
    pauseBtn.addEventListener("click", () => {
      _devServerState.logsPaused = !_devServerState.logsPaused;
      pauseBtn.textContent = _devServerState.logsPaused ? "Resume" : "Pause";
      pauseBtn.classList.toggle("active", _devServerState.logsPaused);
      if (!_devServerState.logsPaused) fetchDeveloperServerLogs();
    });
  }

  if (clearBtn) {
    clearBtn.addEventListener("click", async () => {
      try {
        await fetch(`${API_BASE}/api/local-server/logs/clear`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        _devRenderLogs({ total: 0, logs: [] });
      } catch (_) {}
    });
  }

  _devRenderQuickConnectSnippet();
}
