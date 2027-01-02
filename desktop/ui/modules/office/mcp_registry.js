// HUGUR Studio ES Module: office/mcp_registry.js
import {
  BridgeConnectionStore,
  fetchBridgeJson,
  formatPanelErrorMessage,
  mcpJsonEditor,
  mcpJsonErrorBar,
  mcpJsonStatusBadge,
  mcpSecretWarningBanner,
  mcpSecretWarningText,
  mcpSyncBanner,
  mcpSyncBannerText,
  renderPanelErrorState,
} from "../client/bridge.js";
import { refreshSkillSlashCommands, showToast } from "../client/lifecycle.js";
import {
  _mcpLastValidJsonSnapshot,
  _mcpVaultRefsSet,
  loadMcpServers,
  mcpInstalledNamesSet,
} from "./mcp_studio.js";
import { API_BASE, sanitizeUrl, escapeHtml } from "../state/store.js";
import { showPaiConfirm } from "../ui/modals.js";
const _hooks = {};
export function registerMcpRegistryHooks(hooks = {}) {
  Object.assign(_hooks, hooks);
}
export function assertMcpRegistryHooksRegistered() {
  const missing = ["get__modalA11yController", "get_activeProjectPath"].filter((k) => typeof _hooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[office/mcp_registry] Missing required hooks: ${missing.join(", ")}`);
  }
}


// 5. Plugins & MCPs Hub System
export const MCP_PRESETS = {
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
    desc: "Remote tool server (HTTP/SSE)"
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
let _mcpPromptsSyncInFlight = null;

export async function syncDynamicMcpPromptsToSlashCommands() {
  if (_mcpPromptsSyncInFlight) {
    return _mcpPromptsSyncInFlight;
  }
  const run = (async () => {
    try {
      const pq = encodeURIComponent((typeof _hooks !== "undefined" && typeof _hooks.get_activeProjectPath === "function" ? _hooks.get_activeProjectPath() : globalThis.activeProjectPath) || "");
      const res = await fetch(`${API_BASE}/api/mcp/prompts?project_path=${pq}`);
      const data = await res.json();
      if (!data || !data.success) return;
      refreshSkillSlashCommands(data.plugin_commands || [], data.prompts || []);
    } catch {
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
let mcpVerifiedCatalog = [];


export function _formatStarCount(n) {
  const num = Number(n || 0);
  if (num >= 1000) return `${(num / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(num);
}

export function renderMcpVerifiedRegistry() {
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
    card.dataset.mcpRegName = String(item.name || "").trim().toLowerCase();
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
          openMcpRegistrySecretModal(item, btnAdd);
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
            loadMcpServers({ reason: `${item.name} added from registry` });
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

export async function loadMcpVerifiedRegistry(refreshLive = false) {
  const searchEl = document.getElementById("mcp-registry-search");
  const syncBtn = document.getElementById("btn-sync-github-mcp");
  const registryGrid = document.getElementById("mcp-verified-registry-grid");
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
    const res = await fetchBridgeJson(`/api/mcp/registry?q=${q}&refresh=${refreshLive ? "1" : "0"}`);
    if (res.ok && res.data && res.data.success && Array.isArray(res.data.catalog)) {
      mcpVerifiedCatalog = res.data.catalog;
      BridgeConnectionStore.clearFailedPanel("mcp-registry");
      renderMcpVerifiedRegistry();
      if (refreshLive && res.data.message) {
        showToast(res.data.message, res.data.synced_live ? "success" : "warning");
      }
    } else {
      console.error("Failed to load MCP registry:", res.message || res.status);
      if (registryGrid) {
        renderPanelErrorState(registryGrid, {
          message: formatPanelErrorMessage("the verified MCP registry", res),
          onRetry: () => loadMcpVerifiedRegistry(refreshLive),
          panelKey: "mcp-registry",
        });
      }
    }
  } finally {
    if (refreshLive && syncBtn) {
      syncBtn.disabled = false;
      syncBtn.textContent = "Sync GitHub Stars";
    }
  }
}







export let _mcpVaultStorageMeta = {
  storage_mode: "local_file_permissions",
  storage_summary: "Stored locally with owner-only file permissions. Never written into mcp.json.",
};
export let _mcpSecretModalState = {
  mode: "vault",
  registryItem: null,
  hasExistingRef: false,
  selectionStart: 0,
  selectionEnd: 0,
  placement: "cursor",
  canInsert: true,
  previousFocus: null,
};
export function __set__mcpSecretModalState(next) {
  _mcpSecretModalState = next;
  return _mcpSecretModalState;
}

export function getMcpVaultStoragePhrase() {
  if (_mcpVaultStorageMeta.storage_mode === "windows_dpapi") {
    return "protected with Windows Credential Protection";
  }
  return "stored locally with owner-only file permissions";
}

export function updateMcpVaultStorageCopy(meta) {
  if (meta && typeof meta === "object") {
    const mode = typeof meta.storage_mode === "string" && meta.storage_mode.trim()
      ? meta.storage_mode.trim()
      : _mcpVaultStorageMeta.storage_mode;
    const summary = typeof meta.storage_summary === "string" && meta.storage_summary.trim()
      ? meta.storage_summary.trim()
      : _mcpVaultStorageMeta.storage_summary;
    _mcpVaultStorageMeta = { storage_mode: mode, storage_summary: summary };
  }
  const footerEl = document.getElementById("mcp-vault-footer-note");
  if (footerEl) {
    footerEl.textContent = _mcpVaultStorageMeta.storage_mode === "windows_dpapi"
      ? "Local Secret Vault (Windows Credential Protection)"
      : "Local Secret Vault (owner-only file permissions)";
  }
  const noticeEl = document.getElementById("mcp-secret-storage-notice");
  if (noticeEl) {
    noticeEl.textContent = _mcpVaultStorageMeta.storage_summary;
  }
  const techEl = document.getElementById("mcp-tech-credential-storage");
  if (techEl) {
    techEl.textContent = _mcpVaultStorageMeta.storage_summary;
  }
}

export function sanitizeMcpVaultRef(rawRef) {
  return String(rawRef || "")
    .trim()
    .replace(/[^a-zA-Z0-9_\-:.]/g, "_")
    .replace(/^_+|_+$/g, "");
}

export function analyzeMcpJsonInsertionPoint(jsonText, selectionStart, selectionEnd) {
  const text = String(jsonText || "");
  const start = Math.max(0, Math.min(Number(selectionStart ?? text.length) || 0, text.length));
  const end = Math.max(start, Math.min(Number(selectionEnd ?? start) || start, text.length));

  let inString = false;
  let escaped = false;
  for (let i = 0; i < start; i += 1) {
    const ch = text[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inString = false;
      }
    } else if (ch === '"') {
      inString = true;
    }
  }

  const probePlaceholder = "${VAULT:ref_check}";

  if (inString) {
    // Reject selections that cross the closing quote of the current string
    let selEscaped = escaped;
    let crossesBoundary = false;
    for (let i = start; i < end; i += 1) {
      const ch = text[i];
      if (selEscaped) {
        selEscaped = false;
      } else if (ch === "\\") {
        selEscaped = true;
      } else if (ch === '"') {
        crossesBoundary = true;
        break;
      }
    }
    if (!crossesBoundary) {
      // Find the closing quote after end and check if this string is an object key
      let closeIdx = -1;
      let scanEscaped = selEscaped;
      for (let i = end; i < text.length; i += 1) {
        const ch = text[i];
        if (scanEscaped) {
          scanEscaped = false;
        } else if (ch === "\\") {
          scanEscaped = true;
        } else if (ch === '"') {
          closeIdx = i;
          break;
        }
      }
      if (closeIdx !== -1) {
        let nextIdx = closeIdx + 1;
        while (nextIdx < text.length && /\s/.test(text[nextIdx])) {
          nextIdx += 1;
        }
        const isPropertyKey = text[nextIdx] === ":";
        if (!isPropertyKey) {
          const candidate = text.slice(0, start) + probePlaceholder + text.slice(end);
          try {
            JSON.parse(candidate);
            return {
              mode: "inside_string",
              canInsert: true,
              label: "Insert at cursor (inside string)",
              reason: "",
            };
          } catch {
            // Fall through to copy-only fallback if surrounding JSON is invalid
          }
        }
      }
    }
  } else {
    const candidate = text.slice(0, start) + JSON.stringify(probePlaceholder) + text.slice(end);
    try {
      JSON.parse(candidate);
      return {
        mode: "quoted_string",
        canInsert: true,
        label: "Insert at cursor (quoted string)",
        reason: "",
      };
    } catch {
      // Fall through to copy-only fallback
    }
  }

  return {
    mode: "copy_only",
    canInsert: false,
    label: "Insert at cursor (unavailable)",
    reason: "Cursor is outside a JSON value position. Use Copy placeholder only to keep mcp.json valid.",
  };
}

export function insertMcpVaultPlaceholder(jsonText, selectionStart, selectionEnd, placeholder) {
  const text = String(jsonText || "");
  const start = Math.max(0, Math.min(Number(selectionStart ?? text.length) || 0, text.length));
  const end = Math.max(start, Math.min(Number(selectionEnd ?? start) || start, text.length));
  const analysis = analyzeMcpJsonInsertionPoint(text, start, end);
  if (analysis.mode === "inside_string") {
    const updated = text.slice(0, start) + placeholder + text.slice(end);
    return {
      inserted: true,
      mode: "inside_string",
      text: updated,
      cursorPos: start + placeholder.length,
    };
  }
  if (analysis.mode === "quoted_string") {
    const quoted = JSON.stringify(placeholder);
    const updated = text.slice(0, start) + quoted + text.slice(end);
    return {
      inserted: true,
      mode: "quoted_string",
      text: updated,
      cursorPos: start + quoted.length,
    };
  }
  return {
    inserted: false,
    mode: "copy_only",
    text,
    cursorPos: start,
  };
}

export function _resetMcpSecretModalToVaultDefaults() {
  const titleEl = document.getElementById("mcp-secret-modal-title");
  const tierEl = document.getElementById("mcp-secret-modal-tier");
  const summaryEl = document.getElementById("mcp-secret-registry-summary");
  const cmdEl = document.getElementById("mcp-secret-registry-cmd");
  const guardrailsEl = document.getElementById("mcp-secret-registry-guardrails");
  const refInput = document.getElementById("mcp-secret-ref-input");
  const valLabel = document.getElementById("mcp-secret-value-label");
  const valInput = document.getElementById("mcp-secret-value-input");
  const reuseRow = document.getElementById("mcp-secret-reuse-row");
  const reuseCheck = document.getElementById("mcp-secret-reuse-check");
  const placementField = document.getElementById("mcp-secret-placement-field");

  if (titleEl) titleEl.textContent = "Add Secret to Local Vault";
  if (tierEl) {
    tierEl.textContent = "";
    tierEl.className = "mcp-secret-tier-pill hidden";
  }
  if (summaryEl) summaryEl.classList.add("hidden");
  if (cmdEl) cmdEl.textContent = "";
  if (guardrailsEl) guardrailsEl.textContent = "";
  if (refInput) refInput.readOnly = false;
  if (valLabel) {
    valLabel.textContent = "Secret Value";
    valLabel.classList.remove("is-mono");
  }
  if (valInput) valInput.disabled = false;
  if (reuseCheck) reuseCheck.checked = false;
  if (reuseRow) reuseRow.classList.add("hidden");
  if (placementField) placementField.classList.remove("hidden");
}

export function closeMcpSecretModal(options = {}) {
  const restoreFocus = options.restoreFocus !== false;
  const modal = document.getElementById("mcp-secret-modal");
  const refInput = document.getElementById("mcp-secret-ref-input");
  const valInput = document.getElementById("mcp-secret-value-input");
  const toggleBtn = document.getElementById("btn-toggle-mcp-secret-visibility");
  const errEl = document.getElementById("mcp-secret-modal-error");
  const saveBtn = document.getElementById("btn-save-mcp-secret-modal");

  if (valInput) {
    valInput.value = "";
    valInput.type = "password";
    valInput.disabled = false;
  }
  if (refInput) {
    refInput.value = "";
    refInput.readOnly = false;
  }
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-pressed", "false");
    toggleBtn.setAttribute("aria-label", "Show secret value");
    toggleBtn.disabled = false;
  }
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  if (saveBtn) {
    saveBtn.disabled = false;
  }
  _resetMcpSecretModalToVaultDefaults();
  if (modal) {
    modal.classList.add("hidden");
    if (
      typeof (typeof _hooks !== "undefined" && typeof _hooks.get__modalA11yController === "function" ? _hooks.get__modalA11yController() : globalThis._modalA11yController) !== "undefined" &&
      (typeof _hooks !== "undefined" && typeof _hooks.get__modalA11yController === "function" ? _hooks.get__modalA11yController() : globalThis._modalA11yController) &&
      typeof (typeof _hooks !== "undefined" && typeof _hooks.get__modalA11yController === "function" ? _hooks.get__modalA11yController() : globalThis._modalA11yController).closeModalSync === "function"
    ) {
      // closeMcpSecretModal handles focus restoration itself (including after registry re-renders).
      (typeof _hooks !== "undefined" && typeof _hooks.get__modalA11yController === "function" ? _hooks.get__modalA11yController() : globalThis._modalA11yController).closeModalSync(modal, { skipRestoreFocus: true });
    }
  }
  const prev = _mcpSecretModalState.previousFocus;
  const registryItem = _mcpSecretModalState.registryItem;
  _mcpSecretModalState.mode = "vault";
  _mcpSecretModalState.registryItem = null;
  _mcpSecretModalState.hasExistingRef = false;
  _mcpSecretModalState.previousFocus = null;
  if (restoreFocus) {
    let targetFocus = prev && prev.isConnected && !prev.disabled ? prev : null;
    if (!targetFocus && registryItem) {
      const targetName = String(registryItem.name || "").trim().toLowerCase();
      const targetTitle = String(registryItem.title || "").trim().toLowerCase();
      const cards = Array.from(document.querySelectorAll("#mcp-verified-registry-grid .mcp-registry-card"));
      const matchCard = cards.find((c) => {
        if (targetName && c.dataset && c.dataset.mcpRegName === targetName) return true;
        if (targetTitle) {
          const strongText = (c.querySelector("strong")?.textContent || "").trim().toLowerCase();
          return strongText === targetTitle;
        }
        return false;
      });
      if (matchCard) {
        const candidate = matchCard.querySelector(".btn-install-mcp-reg");
        if (candidate && !candidate.disabled) targetFocus = candidate;
      }
    }
    const applyFocus = () => {
      if (!targetFocus || !targetFocus.isConnected || targetFocus.disabled) return;
      if (typeof targetFocus.focus === "function") {
        try { targetFocus.focus(); } catch { /* ignore */ }
      }
    };
    applyFocus();
    if (document.activeElement !== targetFocus) {
      Promise.resolve().then(applyFocus);
    }
  }
}

function openMcpRegistrySecretModal(item, triggerBtn = null) {
  const modal = document.getElementById("mcp-secret-modal");
  if (!modal || !item) return;

  const titleEl = document.getElementById("mcp-secret-modal-title");
  const tierEl = document.getElementById("mcp-secret-modal-tier");
  const summaryEl = document.getElementById("mcp-secret-registry-summary");
  const cmdEl = document.getElementById("mcp-secret-registry-cmd");
  const guardrailsEl = document.getElementById("mcp-secret-registry-guardrails");
  const refInput = document.getElementById("mcp-secret-ref-input");
  const placeholderCode = document.getElementById("mcp-secret-placeholder-code");
  const valLabel = document.getElementById("mcp-secret-value-label");
  const valInput = document.getElementById("mcp-secret-value-input");
  const toggleBtn = document.getElementById("btn-toggle-mcp-secret-visibility");
  const reuseRow = document.getElementById("mcp-secret-reuse-row");
  const reuseCheck = document.getElementById("mcp-secret-reuse-check");
  const reuseText = document.getElementById("mcp-secret-reuse-text");
  const placementField = document.getElementById("mcp-secret-placement-field");
  const errEl = document.getElementById("mcp-secret-modal-error");
  const saveBtn = document.getElementById("btn-save-mcp-secret-modal");

  const cleanRef = sanitizeMcpVaultRef(item.requires_secret_ref || "") || "mcp_secret";
  const hasExistingRef = _mcpVaultRefsSet.has(cleanRef.toLowerCase());
  const tierText = String(item.trust_tier || "Verified").trim();

  _mcpSecretModalState = {
    mode: "registry",
    registryItem: item,
    hasExistingRef,
    selectionStart: 0,
    selectionEnd: 0,
    placement: "copy",
    canInsert: false,
    previousFocus: triggerBtn || document.activeElement,
  };

  if (titleEl) {
    titleEl.textContent = `Connect ${item.title || item.name || "MCP Server"}`;
  }
  if (tierEl) {
    tierEl.textContent = tierText;
    tierEl.className = `mcp-secret-tier-pill ${tierText.toLowerCase() === "official" ? "official" : ""}`.trim();
  }
  if (cmdEl) {
    cmdEl.textContent = item.command || item.remote_url || "";
  }
  if (guardrailsEl) {
    guardrailsEl.textContent = "";
    const pills = [];
    if (item.supports_read_only) pills.push("Read-Only");
    if (item.supports_lockdown !== false) pills.push("Lockdown Guard");
    pills.forEach((label) => {
      const pill = document.createElement("span");
      pill.className = "mcp-secret-guardrail-pill";
      pill.textContent = label;
      guardrailsEl.appendChild(pill);
    });
  }
  if (summaryEl) {
    summaryEl.classList.remove("hidden");
  }
  if (refInput) {
    refInput.value = cleanRef;
    refInput.readOnly = true;
  }
  if (placeholderCode) {
    placeholderCode.textContent = `\${VAULT:${cleanRef}}`;
  }
  if (valLabel) {
    valLabel.textContent = item.secret_env_var || "Secret Value";
    valLabel.classList.toggle("is-mono", Boolean(item.secret_env_var));
  }
  if (valInput) {
    valInput.value = "";
    valInput.type = "password";
    valInput.disabled = false;
  }
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-pressed", "false");
    toggleBtn.setAttribute("aria-label", "Show secret value");
    toggleBtn.disabled = false;
  }
  if (reuseCheck) {
    reuseCheck.checked = false;
  }
  if (reuseRow) {
    if (hasExistingRef) {
      if (reuseText) {
        reuseText.textContent = `Keep existing vaulted secret (${cleanRef})`;
      }
      reuseRow.classList.remove("hidden");
    } else {
      reuseRow.classList.add("hidden");
    }
  }
  if (placementField) {
    placementField.classList.add("hidden");
  }
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  if (saveBtn) {
    saveBtn.disabled = false;
    saveBtn.textContent = "Vault & Add Server";
  }

  updateMcpVaultStorageCopy();
  modal.classList.remove("hidden");
  setTimeout(() => {
    if (valInput && !modal.classList.contains("hidden")) {
      valInput.focus();
    }
  }, 10);
}

export const MCP_VAULT_PLACEHOLDER_RE = /\$\{VAULT:([a-zA-Z0-9_\-:.]+)\}/g;
export const MCP_SECRET_KEY_RE = /(api[_-]?key|token|secret|password|passwd|credential|auth|bearer|private[_-]?key|cookie)/i;
export const MCP_SECRET_VALUE_RE = /(?:^gh[pousr]_[A-Za-z0-9_]{12,}|^github_pat_[A-Za-z0-9_]{12,}|^sk-[A-Za-z0-9_-]{12,}|^fc-[A-Za-z0-9_-]{10,}|^tvly-[A-Za-z0-9_-]{10,}|^xox[baprs]-[A-Za-z0-9-]{10,}|^AIza[0-9A-Za-z_-]{20,}|^AKIA[0-9A-Z]{16})/;

export function detectPlaintextSecretsInMcpJson(configObj) {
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

export function renderMcpJsonErrorBar(message, { showRestore = false } = {}) {
  if (!mcpJsonErrorBar) return;
  mcpJsonErrorBar.innerHTML = "";
  const msg = String(message || "").trim();
  if (!msg) {
    mcpJsonErrorBar.classList.add("hidden");
    return;
  }
  const textEl = document.createElement("span");
  textEl.className = "mcp-json-error-text";
  textEl.textContent = msg;
  mcpJsonErrorBar.appendChild(textEl);

  const canRestore = Boolean(
    showRestore &&
    _mcpLastValidJsonSnapshot &&
    mcpJsonEditor &&
    mcpJsonEditor.value !== _mcpLastValidJsonSnapshot
  );
  if (canRestore) {
    const restoreBtn = document.createElement("button");
    restoreBtn.type = "button";
    restoreBtn.id = "btn-mcp-restore-last-saved";
    restoreBtn.className = "mcp-json-restore-btn";
    restoreBtn.textContent = "Restore Last Saved";
    restoreBtn.addEventListener("click", () => {
      if (!mcpJsonEditor || !_mcpLastValidJsonSnapshot) return;
      mcpJsonEditor.value = _mcpLastValidJsonSnapshot;
      hideMcpSyncBanner();
      lintMcpJsonEditor();
      if (typeof mcpJsonEditor.focus === "function") {
        mcpJsonEditor.focus();
      }
      showToast("Restored last saved mcp.json configuration.", "info", "MCP Config Restored");
    });
    mcpJsonErrorBar.appendChild(restoreBtn);
  }
  mcpJsonErrorBar.classList.remove("hidden");
}

export function parseMcpEditorConfigForMerge(actionLabel = "modifying mcp.json") {
  if (!mcpJsonEditor) return { ok: false, doc: null };
  const raw = String(mcpJsonEditor.value || "");
  if (!raw.trim()) {
    return { ok: true, doc: { mcpServers: {} } };
  }
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    lintMcpJsonEditor();
    renderMcpJsonErrorBar(
      `Fix JSON syntax before ${actionLabel} (${err.message}).`,
      { showRestore: true }
    );
    showToast(`Fix JSON syntax before ${actionLabel}. Existing edits were preserved.`, "warning", "Invalid mcp.json");
    if (typeof mcpJsonEditor.focus === "function") {
      mcpJsonEditor.focus();
    }
    return { ok: false, doc: null };
  }
  if (
    !parsed ||
    typeof parsed !== "object" ||
    Array.isArray(parsed) ||
    !parsed.mcpServers ||
    typeof parsed.mcpServers !== "object" ||
    Array.isArray(parsed.mcpServers)
  ) {
    lintMcpJsonEditor();
    renderMcpJsonErrorBar(
      `Fix mcp.json structure before ${actionLabel}: root must contain an "mcpServers" object.`,
      { showRestore: true }
    );
    showToast(`Fix mcp.json structure before ${actionLabel}. Existing edits were preserved.`, "warning", "Invalid mcp.json");
    if (typeof mcpJsonEditor.focus === "function") {
      mcpJsonEditor.focus();
    }
    return { ok: false, doc: null };
  }
  return { ok: true, doc: parsed };
}

export function isMcpEditorDirty() {
  if (!mcpJsonEditor || !_mcpLastValidJsonSnapshot) return false;
  return String(mcpJsonEditor.value || "") !== _mcpLastValidJsonSnapshot;
}

export function showMcpSyncBanner(reason = "") {
  if (!mcpSyncBanner) return;
  if (mcpSyncBannerText) {
    const cleanReason = String(reason || "").trim();
    mcpSyncBannerText.textContent = cleanReason
      ? `Server config updated externally (${cleanReason}). Your unsaved mcp.json draft was preserved.`
      : "Server config updated externally. Your unsaved mcp.json draft was preserved.";
  }
  mcpSyncBanner.classList.remove("hidden");
}

export function hideMcpSyncBanner() {
  if (!mcpSyncBanner) return;
  mcpSyncBanner.classList.add("hidden");
}

export function lintMcpJsonEditor() {
  if (!mcpJsonEditor) return { valid: false, parsed: null, secrets: [] };
  const raw = mcpJsonEditor.value || "";
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "INVALID JSON";
      mcpJsonStatusBadge.className = "mcp-status-badge invalid";
    }
    renderMcpJsonErrorBar(`JSON syntax error: ${err.message}`, { showRestore: true });
    if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
    return { valid: false, parsed: null, secrets: [] };
  }

  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || !parsed.mcpServers || typeof parsed.mcpServers !== "object" || Array.isArray(parsed.mcpServers)) {
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "INVALID SCHEMA";
      mcpJsonStatusBadge.className = "mcp-status-badge invalid";
    }
    renderMcpJsonErrorBar('Root must be a JSON object containing an "mcpServers" object.', { showRestore: true });
    if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
    return { valid: false, parsed: null, secrets: [] };
  }

  const secrets = detectPlaintextSecretsInMcpJson(parsed);
  renderMcpJsonErrorBar("");

  if (secrets.length > 0) {
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "SECRET DETECTED";
      mcpJsonStatusBadge.className = "mcp-status-badge secret";
    }
    if (mcpSecretWarningBanner && mcpSecretWarningText) {
      const labels = secrets.slice(0, 3).map((s) => `${s.server}.${s.location}.${s.key}`).join(", ");
      const extra = secrets.length > 3 ? ` (+${secrets.length - 3} more)` : "";
      mcpSecretWarningText.textContent = `Plaintext secret detected in ${labels}${extra}. Move to Local Secret Vault before applying.`;
      mcpSecretWarningBanner.classList.remove("hidden");
    }
    return { valid: false, parsed, secrets };
  }

  const dirty = isMcpEditorDirty();
  if (mcpJsonStatusBadge) {
    if (dirty) {
      mcpJsonStatusBadge.textContent = "UNSAVED DRAFT";
      mcpJsonStatusBadge.className = "mcp-status-badge draft";
    } else {
      mcpJsonStatusBadge.textContent = "VALID";
      mcpJsonStatusBadge.className = "mcp-status-badge valid";
    }
  }
  if (!dirty) {
    hideMcpSyncBanner();
  }
  if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
  return { valid: true, parsed, secrets: [] };
}
