// HUGUR Studio ES Module: office/skills_library.js
import { bindDebouncedSearchInput, cancelDebouncedSearchInput } from "../ui/input_debounce.js";
import {
  agencyCatalog,
  agencyDivisions,
  getFilteredAgencyAgents,
  getFilteredAgencyAgentsWithTotal,
  isSkillsViewActive,
} from "../chat/followups.js";
import { activeProjectPath } from "../chat/renderer.js";
import {
  BridgeConnectionStore,
  chatInput,
  fetchBridgeJson,
  formatPanelErrorMessage,
  mcpJsonEditor,
  pluginCatInput,
  pluginDescInput,
  pluginNameInput,
  renderPanelErrorState,
  skillsCatalogGrid,
} from "../client/bridge.js";
import { refreshSkillSlashCommands, showToast, switchTab } from "../client/lifecycle.js";
import { DisclosureOverlayController } from "../models/model_hub.js";
import { _focusAdjacentOfficeControl, fetchOfficeControlPlane } from "./control_plane.js";
import {
  buildCatalogHirePayload,
  isCatalogAgentStaffed,
  syncOfficeRosterSelectors,
} from "./hire_catalog.js";
import {
  MCP_PRESETS,
  lintMcpJsonEditor,
  parseMcpEditorConfigForMerge,
} from "./mcp_registry.js";
import { setupMcpForm } from "./mcp_studio.js";
import { PLUGIN_PRESETS, renderSkillsList, setupPluginForm } from "./skill_distillation.js";
import { _activeOfficeRunId, fetchOfficeStatusOnce, loadTeamRoster } from "./virtual_office.js";
import { cloneAgencyRoleIntoPresetDrawer } from "../presets/presets_controller.js";
import { API_BASE, escapeHtml } from "../state/store.js";
import { showPaiAlert } from "../ui/modals.js";

export let _scanExternalWorkspaceSkills = false;

let _mcpPromptsSyncInFlight = null;

export async function syncDynamicMcpPromptsToSlashCommands() {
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

export function setupSkills() {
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
      const guard = parseMcpEditorConfigForMerge("inserting a preset");
      if (!guard.ok || !guard.doc) return;
      const doc = guard.doc;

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
let _activeEccDrawerSkillId = "";
let _eccDrawerTriggerEl = null;
let _eccDrawerInitialized = false;

export const ECC_SKILLS_PAGE_SIZE = 18;
export const AGENCY_DIRECTORY_PAGE_SIZE = 24;

export function createCatalogPaginationController(pageSize) {
  const step = Math.max(1, Number(pageSize) || 18);
  let visibleLimit = step;
  let lastFilterSig = null;
  return {
    pageSize: step,
    getLimit() {
      return visibleLimit;
    },
    syncFilter(filterSig, opts = {}) {
      const sig = String(filterSig ?? "");
      if (opts.reset || lastFilterSig === null || sig !== lastFilterSig) {
        lastFilterSig = sig;
        visibleLimit = step;
      }
      return visibleLimit;
    },
    loadMore(total) {
      const numericTotal = Number(total);
      visibleLimit += step;
      if (Number.isFinite(numericTotal) && numericTotal > 0) {
        visibleLimit = Math.min(visibleLimit, numericTotal);
      }
      return visibleLimit;
    },
    reset() {
      visibleLimit = step;
      lastFilterSig = null;
    },
  };
}

const _catalogPagination = {
  ecc: createCatalogPaginationController(ECC_SKILLS_PAGE_SIZE),
  agency: createCatalogPaginationController(AGENCY_DIRECTORY_PAGE_SIZE),
};

export function renderCatalogPaginationControls({
  shownCount,
  totalCount,
  pageSize,
  singularLabel,
  pluralLabel,
  headerCountEl,
  footerEl,
  footerMetaEl,
  loadMoreBtn,
}) {
  const shown = Math.max(0, Number(shownCount) || 0);
  const total = Math.max(0, Number(totalCount) || 0);
  const noun = total === 1 ? singularLabel : pluralLabel;
  const summary = `Showing ${shown} of ${total} ${noun}`;
  if (headerCountEl) {
    headerCountEl.textContent = summary;
  }
  if (footerMetaEl) {
    footerMetaEl.textContent = summary;
  }
  const remaining = Math.max(0, total - shown);
  if (footerEl && loadMoreBtn) {
    if (remaining > 0) {
      const nextBatch = Math.min(Math.max(1, Number(pageSize) || 18), remaining);
      loadMoreBtn.textContent = `Load ${nextBatch} more (${remaining} remaining)`;
      footerEl.classList.remove("hidden");
    } else {
      footerEl.classList.add("hidden");
    }
  }
}

function _syncEccSelectedCards() {
  const grid = document.getElementById("ecc-skills-grid");
  if (!grid) return;
  Array.from(grid.querySelectorAll(".ecc-skill-card[data-ecc-skill-id]")).forEach((card) => {
    const sid = card.getAttribute("data-ecc-skill-id") || "";
    card.classList.toggle("selected", Boolean(_activeEccDrawerSkillId && sid === _activeEccDrawerSkillId));
  });
}

function _updateEccCountBadge() {
  const badge = document.getElementById("ecc-skills-count-badge");
  if (!badge) return;
  const activeCount = eccSkillsCatalog.filter((s) => s && s.enabled !== false).length;
  badge.textContent = `${activeCount} ECC Skills Active`;
}

export function initEccSkillDetailDrawer() {
  if (_eccDrawerInitialized) return;
  const drawer = document.getElementById("ecc-skill-detail-drawer");
  if (!drawer) return;
  _eccDrawerInitialized = true;

  const closeBtn = document.getElementById("btn-close-ecc-drawer");
  const jitToggleBtn = document.getElementById("ecc-drawer-jit-toggle");

  if (typeof DisclosureOverlayController !== "undefined" && typeof DisclosureOverlayController.register === "function") {
    DisclosureOverlayController.register("ecc-skill-detail-drawer", {
      panel: "#ecc-skill-detail-drawer",
      triggers: [],
      hiddenClass: "collapsed",
      initialFocus: "#btn-close-ecc-drawer",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: (_panel, opts) => {
        const prevSkillId = _activeEccDrawerSkillId;
        const prevTrigger = _eccDrawerTriggerEl;
        _activeEccDrawerSkillId = "";
        _eccDrawerTriggerEl = null;
        _syncEccSelectedCards();
        if (!opts || opts.restoreFocus !== false) {
          _restoreEccDrawerFocus(prevTrigger, prevSkillId);
        }
      },
    });
  } else {
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && _activeEccDrawerSkillId) {
        e.preventDefault();
        closeEccSkillDetailDrawer({ restoreFocus: true });
      }
    });
  }

  if (closeBtn && !closeBtn._wired) {
    closeBtn._wired = true;
    closeBtn.addEventListener("click", () => closeEccSkillDetailDrawer({ restoreFocus: true }));
  }

  if (jitToggleBtn && !jitToggleBtn._wired) {
    jitToggleBtn._wired = true;
    jitToggleBtn.addEventListener("click", async () => {
      if (!_activeEccDrawerSkillId || jitToggleBtn.disabled) return;
      const skill = eccSkillsCatalog.find((s) => String(s.id || s.slug || "") === _activeEccDrawerSkillId);
      if (!skill) return;
      const currentVal = skill.enabled !== false;
      const nextVal = !currentVal;
      jitToggleBtn.disabled = true;
      jitToggleBtn.setAttribute("aria-checked", String(nextVal));
      try {
        const res = await fetch(`${API_BASE}/api/skills/toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ skill: skill.id, enabled: nextVal }),
        });
        const d = await res.json().catch(() => ({}));
        if (res.ok && d.success) {
          skill.enabled = nextVal;
          _updateEccCountBadge();
          const card = document.querySelector(`.ecc-skill-card[data-ecc-skill-id="${CSS.escape(String(skill.id))}"]`);
          if (card) {
            card.classList.toggle("active", nextVal);
            card.classList.toggle("disabled-skill", !nextVal);
            const usageBadge = card.querySelector(".skill-usage-badge");
            if (usageBadge) usageBadge.textContent = nextVal ? "JIT" : "JIT Off";
          }
          if (typeof showToast === "function") {
            showToast(
              `Skill "${skill.name || skill.id}" JIT ${nextVal ? "enabled" : "disabled"}`,
              "info",
              "ECC Skill Updated"
            );
          }
          window.HugurA11y?.announceStatus?.(
            `${skill.name || skill.id} auto-activate JIT ${nextVal ? "enabled" : "disabled"}`
          );
        } else {
          jitToggleBtn.setAttribute("aria-checked", String(currentVal));
          if (typeof showToast === "function") {
            showToast(d.error || `Failed to toggle "${skill.name || skill.id}"`, "warning", "Skill Toggle Blocked");
          }
        }
      } catch (err) {
        jitToggleBtn.setAttribute("aria-checked", String(currentVal));
        if (typeof showToast === "function") {
          showToast(`Failed to toggle skill: ${err.message}`, "error");
        }
      } finally {
        jitToggleBtn.disabled = false;
      }
    });
  }
}

function _restoreEccDrawerFocus(triggerEl, skillId) {
  if (triggerEl && triggerEl.isConnected && typeof triggerEl.focus === "function") {
    triggerEl.focus();
    return;
  }
  if (skillId) {
    const grid = document.getElementById("ecc-skills-grid");
    if (grid) {
      const card = Array.from(grid.querySelectorAll(".ecc-skill-card[data-ecc-skill-id]")).find(
        (el) => el.getAttribute("data-ecc-skill-id") === skillId
      );
      const btn = card ? card.querySelector(".btn-ecc-view-details") : null;
      if (btn && typeof btn.focus === "function") {
        btn.focus();
      }
    }
  }
}

export function closeEccSkillDetailDrawer({ restoreFocus = true } = {}) {
  const drawer = document.getElementById("ecc-skill-detail-drawer");
  if (!drawer) return;
  const prevSkillId = _activeEccDrawerSkillId;
  const prevTrigger = _eccDrawerTriggerEl;
  if (
    typeof DisclosureOverlayController !== "undefined" &&
    typeof DisclosureOverlayController.has === "function" &&
    DisclosureOverlayController.has("ecc-skill-detail-drawer")
  ) {
    DisclosureOverlayController.close("ecc-skill-detail-drawer", { restoreFocus });
    return;
  }
  _activeEccDrawerSkillId = "";
  _eccDrawerTriggerEl = null;
  drawer.classList.add("collapsed");
  drawer.setAttribute("aria-hidden", "true");
  drawer.inert = true;
  _syncEccSelectedCards();
  if (restoreFocus) {
    _restoreEccDrawerFocus(prevTrigger, prevSkillId);
  }
}

export function openEccSkillDetailDrawer(skillId, triggerEl = null) {
  initEccSkillDetailDrawer();
  const drawer = document.getElementById("ecc-skill-detail-drawer");
  if (!drawer) return;
  const sid = String(skillId || "");
  const skill = eccSkillsCatalog.find((s) => String(s.id || s.slug || "") === sid);
  if (!skill) return;

  _activeEccDrawerSkillId = sid;
  _eccDrawerTriggerEl = triggerEl || (typeof document !== "undefined" ? document.activeElement : null);

  const titleEl = document.getElementById("ecc-drawer-title");
  const catEl = document.getElementById("ecc-drawer-category");
  const trustEl = document.getElementById("ecc-drawer-trust-badge");
  const jitToggleBtn = document.getElementById("ecc-drawer-jit-toggle");
  const tagsEl = document.getElementById("ecc-drawer-tags");
  const descEl = document.getElementById("ecc-drawer-description");
  const promptEl = document.getElementById("ecc-drawer-prompt");

  if (titleEl) titleEl.textContent = String(skill.name || skill.id || "ECC Skill");
  if (catEl) catEl.textContent = String(skill.category || "ECC Skill");
  if (trustEl) {
    trustEl.textContent = `${String(skill.trust_badge || "VERIFIED")} (${Number(skill.trust_score || 95)})`;
  }
  if (jitToggleBtn) {
    jitToggleBtn.setAttribute("aria-checked", String(skill.enabled !== false));
    jitToggleBtn.disabled = false;
  }
  if (tagsEl) {
    tagsEl.innerHTML = "";
    const seenTags = new Set();
    const rawTags = Array.isArray(skill.tags) ? skill.tags : [];
    rawTags.forEach((rawTag) => {
      const t = String(rawTag || "").trim();
      const key = t.toLowerCase();
      if (!t || seenTags.has(key)) return;
      seenTags.add(key);
      const chip = document.createElement("span");
      chip.className = "ecc-drawer-tag-chip";
      chip.textContent = t;
      tagsEl.appendChild(chip);
    });
  }
  if (descEl) {
    descEl.textContent = String(skill.description || "No description provided.");
  }
  if (promptEl) {
    const promptText = String(skill.skill_prompt || "").trim();
    promptEl.textContent = promptText || "No SKILL.md instructions provided for this skill.";
  }

  _syncEccSelectedCards();

  if (
    typeof DisclosureOverlayController !== "undefined" &&
    typeof DisclosureOverlayController.has === "function" &&
    DisclosureOverlayController.has("ecc-skill-detail-drawer")
  ) {
    DisclosureOverlayController.open("ecc-skill-detail-drawer", {
      trigger: _eccDrawerTriggerEl,
    });
  } else {
    drawer.classList.remove("collapsed");
    drawer.setAttribute("aria-hidden", "false");
    drawer.inert = false;
    const closeBtn = document.getElementById("btn-close-ecc-drawer");
    if (closeBtn && typeof closeBtn.focus === "function") {
      closeBtn.focus();
    }
  }
}

export function renderEccSkillCategoryOptions() {
  const catSelect = document.getElementById("ecc-skills-category-filter");
  if (!catSelect) return;
  const currentVal = catSelect.value || "all";
  const counts = new Map();
  eccSkillsCatalog.forEach((sk) => {
    const cat = String(sk.category || "ECC Skill").trim() || "ECC Skill";
    counts.set(cat, (counts.get(cat) || 0) + 1);
  });
  const sortedCats = Array.from(counts.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  catSelect.innerHTML = `<option value="all">All Categories (${eccSkillsCatalog.length})</option>`;
  sortedCats.forEach(([cat, count]) => {
    const opt = document.createElement("option");
    opt.value = cat;
    opt.textContent = `${cat} (${count})`;
    catSelect.appendChild(opt);
  });
  catSelect.value = counts.has(currentVal) ? currentVal : "all";
  if (!catSelect._wired) {
    catSelect._wired = true;
    catSelect.addEventListener("change", () => {
      _catalogPagination.ecc.reset();
      const searchInput = document.getElementById("ecc-skills-search-input");
      renderEccSkillsLibrary(searchInput ? searchInput.value : "");
    });
  }
}

export function renderEccSkillsLibrary(query = "") {
  const grid = document.getElementById("ecc-skills-grid");
  _updateEccCountBadge();
  if (!grid) return;

  const searchEl = document.getElementById("ecc-skills-search-input");
  const catEl = document.getElementById("ecc-skills-category-filter");
  const rawQuery = query !== "" ? query : (searchEl ? searchEl.value : "");
  const q = String(rawQuery || "").trim().toLowerCase();
  const cat = catEl ? String(catEl.value || "all") : "all";

  const matched = eccSkillsCatalog.filter((s) => {
    const sCat = String(s.category || "ECC Skill").trim() || "ECC Skill";
    if (cat !== "all" && sCat !== cat) return false;
    if (!q) return true;
    return `${s.name || ""} ${s.slug || ""} ${sCat} ${s.description || ""} ${(s.tags || []).join(" ")}`
      .toLowerCase()
      .includes(q);
  });

  const limit = _catalogPagination.ecc.syncFilter(`${cat}\0${q}`);
  const shown = matched.slice(0, limit);

  const loadMoreBtn = document.getElementById("btn-ecc-skills-load-more");
  if (loadMoreBtn && !loadMoreBtn._wired) {
    loadMoreBtn._wired = true;
    loadMoreBtn.addEventListener("click", () => {
      _catalogPagination.ecc.loadMore();
      const curSearch = document.getElementById("ecc-skills-search-input");
      renderEccSkillsLibrary(curSearch ? curSearch.value : "");
    });
  }

  renderCatalogPaginationControls({
    shownCount: shown.length,
    totalCount: matched.length,
    pageSize: ECC_SKILLS_PAGE_SIZE,
    singularLabel: "skill",
    pluralLabel: "skills",
    headerCountEl: document.getElementById("ecc-skills-shown-count"),
    footerEl: document.getElementById("ecc-skills-pagination"),
    footerMetaEl: document.getElementById("ecc-skills-pagination-meta"),
    loadMoreBtn,
  });

  grid.innerHTML = "";
  if (shown.length === 0) {
    const emptyEl = document.createElement("div");
    emptyEl.className = "text-muted p-3";
    emptyEl.textContent = "No matching ECC skills found.";
    if (emptyEl.dataset) emptyEl.dataset.a11yEnhanced = "true";
    grid.appendChild(emptyEl);
    return;
  }
  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  const target = frag || grid;
  shown.forEach((sk) => {
    const sid = String(sk.id || sk.slug || "");
    const isEnabled = sk.enabled !== false;
    const isSelected = Boolean(_activeEccDrawerSkillId && sid === _activeEccDrawerSkillId);
    const card = document.createElement("article");
    card.className = `skill-card ecc-skill-card ${isEnabled ? "active" : "disabled-skill"}${isSelected ? " selected" : ""}`;
    card.setAttribute("data-ecc-skill-id", sid);
    if (card.dataset) card.dataset.a11yEnhanced = "true";
    card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-title-group">
            <span class="skill-name">${escapeHtml(sk.name || sk.id)}</span>
            <span class="skill-cat">${escapeHtml(sk.category || "ECC Skill")}</span>
          </div>
        </div>
        <span class="skill-usage-badge agency">${isEnabled ? "JIT" : "JIT Off"}</span>
      </div>
      <div class="skill-desc">${escapeHtml(sk.description || "")}</div>
      <div class="skill-footer">
        <span class="mcp-policy-pill live">${escapeHtml(sk.trust_badge || "VERIFIED")} (${Number(sk.trust_score || 95)})</span>
        <button type="button" class="btn-ecc-view-details" aria-label="View details for ${escapeHtml(sk.name || sk.id)}">View Details</button>
      </div>
    `;
    const viewBtn = card.querySelector(".btn-ecc-view-details");
    if (viewBtn) {
      viewBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openEccSkillDetailDrawer(sid, viewBtn);
      });
    }
    card.addEventListener("click", () => {
      openEccSkillDetailDrawer(sid, viewBtn || card);
    });
    target.appendChild(card);
  });
  if (frag) grid.appendChild(frag);
}

let _skillsCacheData = null;
let _skillsCacheKey = null;
let _skillsCacheDirty = true;
let _skillsRenderedKey = null;
let _skillsCacheVersion = 0;
let skillsInFlight = null;
let _skillsInFlightKey = null;

export function _getSkillsCacheKey() {
  return `${activeProjectPath || ""}::${_scanExternalWorkspaceSkills ? "1" : "0"}`;
}

export function _renderSkillsPayload(data, cacheKey) {
  renderSkillsList(Array.isArray(data.skills) ? data.skills : []);
  if (Array.isArray(data.ecc_skills)) {
    eccSkillsCatalog = data.ecc_skills;
    if (typeof initEccSkillDetailDrawer === "function") {
      initEccSkillDetailDrawer();
    }
    if (typeof renderEccSkillCategoryOptions === "function") {
      renderEccSkillCategoryOptions();
    }
    const searchEl = document.getElementById("ecc-skills-search-input");
    if (searchEl && !searchEl._wired) {
      searchEl._wired = true;
      bindDebouncedSearchInput(searchEl, () => {
        if (typeof _catalogPagination !== "undefined" && _catalogPagination && _catalogPagination.ecc) {
          _catalogPagination.ecc.reset();
        }
        renderEccSkillsLibrary(searchEl.value);
      });
    }
    renderEccSkillsLibrary(searchEl ? searchEl.value : "");
  }
  _skillsRenderedKey = cacheKey;
}

export function invalidateSkillsCache({ refreshIfActive = true } = {}) {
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

export async function loadSkills(forceRefresh = false) {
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
    const pq = encodeURIComponent(activeProjectPath || "");
    const extQ = _scanExternalWorkspaceSkills ? "1" : "0";
    const endpoint = `/api/skills?project_path=${pq}&scan_external=${extQ}`;
    let res;
    if (typeof fetchBridgeJson === "function") {
      res = await fetchBridgeJson(endpoint);
    } else {
      try {
        const raw = await fetch(`${API_BASE}${endpoint}`);
        const data = await raw.json();
        res = { ok: true, data };
      } catch (err) {
        res = { ok: false, message: err && err.message ? err.message : String(err) };
      }
    }
    if (res.ok && res.data && res.data.success) {
      const data = res.data;
      if (
        typeof BridgeConnectionStore !== "undefined" &&
        BridgeConnectionStore &&
        typeof BridgeConnectionStore.clearFailedPanel === "function"
      ) {
        BridgeConnectionStore.clearFailedPanel("skills");
      }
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
    console.error("Failed to load skills:", res.message || res.status);
    if (typeof renderPanelErrorState === "function") {
      const skillsGridEl =
        typeof skillsCatalogGrid !== "undefined" && skillsCatalogGrid
          ? skillsCatalogGrid
          : document.getElementById("skills-catalog-grid");
      const retrySkills = () => loadSkills(true);
      if (skillsGridEl) {
        renderPanelErrorState(skillsGridEl, {
          message:
            typeof formatPanelErrorMessage === "function"
              ? formatPanelErrorMessage("installed skills", res)
              : "Unable to load installed skills.",
          onRetry: retrySkills,
          panelKey: "skills",
        });
      }
      const eccGrid = document.getElementById("ecc-skills-grid");
      if (eccGrid) {
        renderPanelErrorState(eccGrid, {
          message:
            typeof formatPanelErrorMessage === "function"
              ? formatPanelErrorMessage("the ECC skills library", res)
              : "Unable to load the ECC skills library.",
          onRetry: retrySkills,
          panelKey: "skills",
        });
      }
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

export function renderAgencyDivisionOptions() {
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
    divSelect.addEventListener("change", () => {
      cancelDebouncedSearchInput("agency-search-input");
      if (typeof _catalogPagination !== "undefined" && _catalogPagination && _catalogPagination.agency) {
        _catalogPagination.agency.reset();
      }
      renderAgencyDirectory();
    });
  }
  const searchEl = document.getElementById("agency-search-input");
  if (searchEl && !searchEl._wired) {
    searchEl._wired = true;
    bindDebouncedSearchInput(searchEl, () => {
      if (typeof _catalogPagination !== "undefined" && _catalogPagination && _catalogPagination.agency) {
        _catalogPagination.agency.reset();
      }
      renderAgencyDirectory();
    });
  }
}

export function patchAgencyDirectoryCard(card, ag) {
  const agId = String(ag.id || ag.short_alias || "");
  const handle = ag.short_alias || ag.id;
  const staffed = isCatalogAgentStaffed(ag);
  card._agencyData = ag;
  if (card.getAttribute("data-agency-id") !== agId) {
    card.setAttribute("data-agency-id", agId);
  }
  const nameEl = card.querySelector(".skill-name");
  const nextName = String(ag.name || "");
  if (nameEl && nameEl.textContent !== nextName) nameEl.textContent = nextName;

  const catEl = card.querySelector(".skill-cat");
  const nextCat = `@${handle} \u2022 ${ag.division || ""}`;
  if (catEl && catEl.textContent !== nextCat) catEl.textContent = nextCat;

  const usageEl = card.querySelector(".skill-usage-badge");
  const nextUsage = String(ag.nexus_role || "specialist");
  if (usageEl && usageEl.textContent !== nextUsage) usageEl.textContent = nextUsage;

  const badgeGroup = usageEl && usageEl.parentElement;
  if (badgeGroup) {
    let staffedEl = badgeGroup.querySelector(".office-staffed-badge");
    if (staffed) {
      if (!staffedEl) {
        staffedEl = document.createElement("span");
        staffedEl.className = "office-staffed-badge";
        staffedEl.textContent = "Staffed";
        badgeGroup.insertBefore(staffedEl, usageEl);
      }
    } else if (staffedEl) {
      staffedEl.remove();
    }
  }

  const descEl = card.querySelector(".skill-desc");
  const nextDesc = String(ag.description || "");
  if (descEl && descEl.textContent !== nextDesc) descEl.textContent = nextDesc;

  const hireBtn = card.querySelector(".btn-hire-agency-office");
  if (hireBtn) {
    const hireFocused = typeof document !== "undefined" && document.activeElement === hireBtn;
    const nextLabel = staffed ? "Staffed in Office" : "Hire to Office";
    if (hireBtn.textContent !== nextLabel) hireBtn.textContent = nextLabel;
    if (Boolean(hireBtn.disabled) !== staffed) hireBtn.disabled = staffed;
    if (staffed && hireFocused) {
      const chatBtn = card.querySelector(".btn-use-agency-chat");
      if (chatBtn && typeof chatBtn.focus === "function") chatBtn.focus();
    }
  }
}

export function createAgencyDirectoryCard(ag) {
  const agId = String(ag.id || ag.short_alias || "");
  const handle = ag.short_alias || ag.id;
  const staffed = isCatalogAgentStaffed(ag);
  const card = document.createElement("div");
  card.className = "skill-card agency-role-card";
  card.setAttribute("data-agency-id", agId);
  if (card.dataset) card.dataset.a11yEnhanced = "true";
  card._agencyData = ag;
  card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-title-group">
            <span class="skill-name">${escapeHtml(ag.name)}</span>
            <span class="skill-cat font-mono-target">@${escapeHtml(handle)} &bull; ${escapeHtml(ag.division || "")}</span>
          </div>
        </div>
        <div class="flex-center-gap">
          ${staffed ? `<span class="office-staffed-badge">Staffed</span>` : ""}
          <span class="skill-usage-badge agency">${escapeHtml(ag.nexus_role || "specialist")}</span>
        </div>
      </div>
      <div class="skill-desc">${escapeHtml(ag.description || "")}</div>
      <div class="agency-role-actions">
        <button type="button" class="btn btn-primary btn-sm btn-use-agency-chat">@ Use in Chat</button>
        <button type="button" class="btn btn-secondary btn-sm btn-clone-agency-preset">Clone as Preset</button>
        <button type="button" class="btn btn-secondary btn-sm btn-activate-agency-skill">Activate as Skill</button>
        <button type="button" class="btn btn-secondary btn-sm btn-hire-agency-office" ${staffed ? "disabled" : ""}>${staffed ? "Staffed in Office" : "Hire to Office"}</button>
      </div>
    `;
  card.querySelector(".btn-use-agency-chat").addEventListener("click", () => {
    const cur = card._agencyData || ag;
    const curHandle = cur.short_alias || cur.id;
    switchTab("chat");
    if (chatInput) {
      const existing = chatInput.value.trim();
      chatInput.value = existing ? `${existing} @${curHandle} ` : `@${curHandle} `;
      chatInput.focus();
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
    }
    showToast(`Inserted @${curHandle} into Chat. Add your prompt or mention additional agents.`, "info");
  });
  card.querySelector(".btn-clone-agency-preset").addEventListener("click", () => {
    const cur = card._agencyData || ag;
    if (typeof cloneAgencyRoleIntoPresetDrawer === "function") {
      cloneAgencyRoleIntoPresetDrawer(cur.id);
    }
  });
  card.querySelector(".btn-activate-agency-skill").addEventListener("click", async (e) => {
    const cur = card._agencyData || ag;
    const curHandle = cur.short_alias || cur.id;
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/agents/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: cur.id, enabled: true }),
      });
      const d = await res.json();
      if (d.success) {
        showToast(d.message || `Activated @${curHandle}`, "success", "Agency Skill Saved");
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
  card.querySelector(".btn-hire-agency-office").addEventListener("click", async (e) => {
    const cur = card._agencyData || ag;
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const hadFocus = typeof document !== "undefined" && document.activeElement === btn;
    btn.disabled = true;
    btn.textContent = "Hiring...";
    const payload = buildCatalogHirePayload(cur, "project_manager");
    try {
      const res = await fetch(`${API_BASE}/api/team/hire`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const d = await res.json().catch(() => ({}));
      if (d.success) {
        if (d.org_chart) syncOfficeRosterSelectors(d.org_chart);
        showToast(`Added ${payload.title} to the Virtual Software Office.`, "success", "Specialist Hired");
        btn.textContent = "Staffed in Office";
        btn.disabled = true;
        renderAgencyDirectory();
        if (
          hadFocus ||
          (typeof document !== "undefined" && (document.activeElement === btn || document.activeElement === document.body))
        ) {
          const chatBtn = card.querySelector(".btn-use-agency-chat");
          if (chatBtn && chatBtn.isConnected && typeof chatBtn.focus === "function") {
            chatBtn.focus();
          }
        }
        await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
      } else {
        showToast(d.error || "Failed to hire specialist into office.", "error");
        btn.disabled = false;
        btn.textContent = "Hire to Office";
        if (hadFocus && typeof btn.focus === "function") btn.focus();
      }
    } catch (err) {
      showToast(`Failed to hire specialist: ${err.message}`, "error");
      btn.disabled = false;
      btn.textContent = "Hire to Office";
      if (hadFocus && typeof btn.focus === "function") btn.focus();
    }
  });
  return card;
}

export function renderAgencyDirectory() {
  const grid = document.getElementById("agency-catalog-grid");
  if (!grid) return;
  const searchEl = document.getElementById("agency-search-input");
  const divEl = document.getElementById("agency-division-filter");
  const q = searchEl ? searchEl.value : "";
  const div = divEl ? divEl.value : "all";
  const pageSize = typeof AGENCY_DIRECTORY_PAGE_SIZE === "number" ? AGENCY_DIRECTORY_PAGE_SIZE : 24;
  const agencyPager = typeof _catalogPagination !== "undefined" && _catalogPagination ? _catalogPagination.agency : null;
  const limit = agencyPager ? agencyPager.syncFilter(`${div}\0${q}`) : pageSize;

  const filtered = typeof getFilteredAgencyAgentsWithTotal === "function"
    ? getFilteredAgencyAgentsWithTotal(q, div, limit)
    : (() => {
        const items = getFilteredAgencyAgents(q, div, limit);
        return { items, total: Array.isArray(items) ? items.length : 0 };
      })();
  const matches = Array.isArray(filtered && filtered.items) ? filtered.items : [];
  const total = Number.isFinite(Number(filtered && filtered.total)) ? Number(filtered.total) : matches.length;

  const loadMoreBtn = document.getElementById("btn-agency-load-more");
  if (loadMoreBtn && !loadMoreBtn._wired) {
    loadMoreBtn._wired = true;
    loadMoreBtn.addEventListener("click", () => {
      if (agencyPager) agencyPager.loadMore();
      renderAgencyDirectory();
    });
  }

  if (typeof renderCatalogPaginationControls === "function") {
    renderCatalogPaginationControls({
      shownCount: matches.length,
      totalCount: total,
      pageSize,
      singularLabel: "role",
      pluralLabel: "roles",
      headerCountEl: document.getElementById("agency-shown-count"),
      footerEl: document.getElementById("agency-pagination"),
      footerMetaEl: document.getElementById("agency-pagination-meta"),
      loadMoreBtn,
    });
  }

  const focusedEl = (typeof document !== "undefined" && document.activeElement && grid.contains(document.activeElement))
    ? document.activeElement
    : null;
  const focusedCard = focusedEl && focusedEl.closest ? focusedEl.closest(".agency-role-card[data-agency-id]") : null;
  const focusedCardIdx = focusedCard ? Array.from(grid.children).indexOf(focusedCard) : 0;

  if (matches.length === 0) {
    let emptyEl = grid.querySelector('[data-agency-empty="1"]');
    Array.from(grid.children).forEach((child) => {
      if (child !== emptyEl) child.remove();
    });
    if (!emptyEl) {
      emptyEl = document.createElement("div");
      emptyEl.className = "text-muted p-3";
      emptyEl.setAttribute("data-agency-empty", "1");
      emptyEl.textContent = "No matching specialist agents found.";
      if (emptyEl.dataset) emptyEl.dataset.a11yEnhanced = "true";
      grid.appendChild(emptyEl);
    }
    if (focusedEl) {
      _focusAdjacentOfficeControl(null, 0, "", ["agency-search-input", "agency-division-filter"]);
    }
    return;
  }

  const existingById = new Map();
  Array.from(grid.children).forEach((child) => {
    const aid = child.getAttribute && child.getAttribute("data-agency-id");
    if (aid) existingById.set(aid, child);
    else child.remove();
  });

  const seenIds = new Set();
  const frag = document.createDocumentFragment();
  const orderedCards = [];
  matches.forEach((ag, idx) => {
    const agId = String(ag.id || ag.short_alias || idx);
    seenIds.add(agId);
    let card = existingById.get(agId);
    if (!card) {
      card = createAgencyDirectoryCard(ag);
      frag.appendChild(card);
    } else {
      patchAgencyDirectoryCard(card, ag);
    }
    orderedCards.push(card);
  });

  existingById.forEach((el, aid) => {
    if (!seenIds.has(aid)) el.remove();
  });

  if (frag.children && frag.children.length > 0) {
    grid.appendChild(frag);
  }

  orderedCards.forEach((card, idx) => {
    if (grid.children[idx] !== card) {
      grid.insertBefore(card, grid.children[idx] || null);
    }
  });

  if (focusedEl) {
    if (!focusedEl.isConnected || focusedEl.disabled) {
      if (focusedCard && focusedCard.isConnected) {
        const sameCardChat = focusedCard.querySelector(".btn-use-agency-chat");
        if (sameCardChat && !sameCardChat.disabled && typeof sameCardChat.focus === "function") {
          sameCardChat.focus();
          return;
        }
      }
      _focusAdjacentOfficeControl(grid, focusedCardIdx, ".btn-use-agency-chat", ["agency-search-input", "agency-division-filter"]);
    } else if (document.activeElement !== focusedEl && typeof focusedEl.focus === "function") {
      focusedEl.focus();
    }
  }
}

// Cross-module state setters
export function __set__scanExternalWorkspaceSkills(next) {
  _scanExternalWorkspaceSkills = next;
  return _scanExternalWorkspaceSkills;
}
