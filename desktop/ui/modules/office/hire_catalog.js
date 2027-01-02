// HUGUR Studio ES Module: office/hire_catalog.js
import { bindDebouncedSearchInput, cancelDebouncedSearchInput } from "../ui/input_debounce.js";
import { fetchMemoryManagerEntries, setMemoryManagerScope } from "../chat/archiving.js";
import {
  __set__agencyDirectoryRendered,
  agencyCatalog,
  agencyCatalogLoaded,
  agencyDivisions,
  getFilteredAgencyAgentsWithTotal,
  isSkillsViewActive,
  loadAgencyCatalog,
} from "../chat/followups.js";
import { AriaTabController, runBridgeAction } from "../client/bridge.js";
import { showToast } from "../client/lifecycle.js";
import { DisclosureOverlayController } from "../models/model_hub.js";
import { fetchOfficeControlPlane, renderOfficeControlPanes } from "./control_plane.js";
import {
  OFFICE_ROLE_UI,
  __set__selectedOfficeRole,
  _activeOfficeRunId,
  _lastOfficeControlSnapshot,
  _lastOfficeState,
  _selectedOfficeRole,
  fetchOfficeStatusOnce,
  loadTeamRoster,
  renderAgencyDirectory,
  renderVirtualOfficeStage,
} from "./virtual_office.js";
import { API_BASE, escapeHtml } from "../state/store.js";
import { hasOpenModalForDrawerEscape } from "../ui/drawers.js";

export let _pendingRemoveOfficeRole = null;

let _liveOfficeOrgChart = {};
let _selectedHireCatalogAgent = null;
let _lastOfficeRosterKeySig = "";

export const OFFICE_VALID_SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,47}$/;
export const OFFICE_ASSIGNEE_BASE_ORDER = [
  "senior_developer",
  "specialist_developer",
  "planner",
  "explorer",
  "qa_engineer",
  "debugger",
  "project_manager",
];
export const OFFICE_REPORTS_TO_BASE_ORDER = [
  "project_manager",
  "planner",
  "senior_developer",
  "specialist_developer",
  "explorer",
  "qa_engineer",
  "debugger",
];

export function normalizeOfficeRoleSlug(rawSlug, fallbackTitle = "") {
  const candidates = [rawSlug, fallbackTitle];
  for (const cand of candidates) {
    let s = String(cand || "")
      .trim()
      .toLowerCase()
      .replace(/^@+/, "")
      .replace(/[^a-z0-9_-]+/g, "_")
      .replace(/^[^a-z0-9]+/, "")
      .replace(/[_-]+$/, "")
      .slice(0, 48)
      .replace(/[_-]+$/, "");
    if (!s || s === "all" || s === "coordinator") {
      if (s === "all" || s === "coordinator") {
        s = `specialist_${s}`.slice(0, 48);
      } else {
        continue;
      }
    }
    if (s.length < 2) {
      s = `${s}_agent`;
    }
    if (OFFICE_VALID_SLUG_RE.test(s) && s !== "all" && s !== "coordinator") {
      return s;
    }
  }
  return "specialist";
}

export function normalizeOfficeDesiredSkills(skillsInput) {
  const rawList = Array.isArray(skillsInput)
    ? skillsInput
    : String(skillsInput || "").split(",");
  const seen = new Set();
  const out = [];
  for (const item of rawList) {
    const cleaned = String(item || "").trim().replace(/[^a-zA-Z0-9_\-/:.]/g, "");
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
    if (out.length >= 12) break;
  }
  return out;
}

export function buildCatalogHirePayload(ag, reportsTo = "project_manager") {
  const slug = normalizeOfficeRoleSlug(ag?.short_alias || ag?.id || "", ag?.name || "");
  const title = String(ag?.name || ag?.short_alias || ag?.id || slug).trim().slice(0, 80);
  const charter = String(ag?.description || ag?.vibe || `Specialist agent owning ${title}.`).trim().slice(0, 600);
  const desired_skills = normalizeOfficeDesiredSkills(ag?.tags || []);
  return {
    action: "hire",
    role: slug,
    title,
    charter,
    reports_to: reportsTo || "project_manager",
    desired_skills,
  };
}

export function isCatalogAgentStaffed(ag) {
  if (!ag || !_liveOfficeOrgChart) return false;
  const slug = normalizeOfficeRoleSlug(ag.short_alias || ag.id || "", ag.name || "");
  if (Object.prototype.hasOwnProperty.call(_liveOfficeOrgChart, slug)) return true;
  const altUnderscore = slug.replace(/-/g, "_");
  if (Object.prototype.hasOwnProperty.call(_liveOfficeOrgChart, altUnderscore)) return true;
  const rawId = String(ag.id || "").trim().toLowerCase();
  if (rawId && Object.prototype.hasOwnProperty.call(_liveOfficeOrgChart, rawId)) return true;
  return false;
}

export function _formatOfficeRoleOptionLabel(roleId, entry) {
  if (OFFICE_ROLE_UI[roleId] && (!entry || !entry.custom)) {
    return OFFICE_ROLE_UI[roleId].shortTitle;
  }
  const title = entry && entry.title ? String(entry.title).trim() : "";
  return title || String(roleId || "").replace(/[_-]+/g, " ");
}

export function _syncSelectOptionsPreservingSelection(selectEl, options, fallbackVal) {
  if (!selectEl || !Array.isArray(options) || options.length === 0) return;
  const currentOpts = Array.from(selectEl.options);
  const sameOptions =
    currentOpts.length === options.length &&
    currentOpts.every((opt, idx) => opt.value === options[idx].value && opt.textContent === options[idx].label);
  if (sameOptions) return;

  const prevVal = selectEl.value;
  const validValues = new Set(options.map((o) => o.value));
  selectEl.innerHTML = "";
  options.forEach((o) => {
    const opt = document.createElement("option");
    opt.value = o.value;
    opt.textContent = o.label;
    selectEl.appendChild(opt);
  });
  if (prevVal && validValues.has(prevVal)) {
    selectEl.value = prevVal;
  } else if (fallbackVal && validValues.has(fallbackVal)) {
    selectEl.value = fallbackVal;
  } else if (options.length > 0) {
    selectEl.value = options[0].value;
  }
}

export function updateTeamRosterHeadingCount(count) {
  const headingEl = document.getElementById("team-roster-heading");
  const n = Number(count || 0);
  if (headingEl && n > 0) {
    headingEl.textContent = `Collaborative AI Engineering Roster (${n} ${n === 1 ? "Role" : "Roles"})`;
  }
}

export function syncOfficeRosterSelectors(rosterSource) {
  if (!rosterSource) return;
  const normalizedMap = {};
  if (Array.isArray(rosterSource)) {
    rosterSource.forEach((item) => {
      if (!item || !item.role) return;
      const rid = String(item.role).trim();
      if (!rid) return;
      normalizedMap[rid] = item;
    });
  } else if (typeof rosterSource === "object") {
    Object.entries(rosterSource).forEach(([rid, entry]) => {
      const key = String((entry && entry.role) || rid || "").trim();
      if (!key) return;
      normalizedMap[key] = entry && typeof entry === "object" ? { role: key, ...entry } : { role: key };
    });
  }
  const roleKeys = Object.keys(normalizedMap);
  if (roleKeys.length === 0) return;

  _liveOfficeOrgChart = normalizedMap;

  const buildOrderedOptions = (baseOrder, labelPrefix = "") => {
    const ordered = [];
    const seen = new Set();
    baseOrder.forEach((rid) => {
      if (Object.prototype.hasOwnProperty.call(normalizedMap, rid)) {
        seen.add(rid);
        ordered.push({
          value: rid,
          label: `${labelPrefix}${_formatOfficeRoleOptionLabel(rid, normalizedMap[rid])}`,
        });
      }
    });
    const extras = roleKeys
      .filter((rid) => !seen.has(rid))
      .sort((a, b) =>
        _formatOfficeRoleOptionLabel(a, normalizedMap[a]).localeCompare(
          _formatOfficeRoleOptionLabel(b, normalizedMap[b])
        )
      );
    extras.forEach((rid) => {
      ordered.push({
        value: rid,
        label: `${labelPrefix}${_formatOfficeRoleOptionLabel(rid, normalizedMap[rid])}`,
      });
    });
    return ordered;
  };

  const assigneeOptions = buildOrderedOptions(OFFICE_ASSIGNEE_BASE_ORDER);
  const reportsToOptions = buildOrderedOptions(OFFICE_REPORTS_TO_BASE_ORDER, "Reports to: ");

  _syncSelectOptionsPreservingSelection(
    document.getElementById("ticket-new-assignee"),
    assigneeOptions,
    "senior_developer"
  );
  _syncSelectOptionsPreservingSelection(
    document.getElementById("routine-new-role"),
    assigneeOptions,
    "qa_engineer"
  );
  _syncSelectOptionsPreservingSelection(
    document.getElementById("hire-reports-to"),
    reportsToOptions,
    "project_manager"
  );

  updateTeamRosterHeadingCount(roleKeys.length);

  const nextKeySig = roleKeys.slice().sort().join("|");
  if (nextKeySig !== _lastOfficeRosterKeySig) {
    _lastOfficeRosterKeySig = nextKeySig;
    renderHireCatalogResults();
    if (agencyCatalogLoaded && document.getElementById("agency-catalog-grid")) {
      const gridEl = document.getElementById("agency-catalog-grid");
      if (typeof isSkillsViewActive === "function" && !isSkillsViewActive() && (!gridEl || gridEl.children.length === 0)) {
        __set__agencyDirectoryRendered(false);
      } else {
        renderAgencyDirectory();
        __set__agencyDirectoryRendered(true);
      }
    }
  }
}

export const HIRE_CATALOG_PAGE_SIZE = 60;
let _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
let _lastHireCatalogFilterSig = "";

export function updateHireCatalogSearchPlaceholder() {
  const searchEl = document.getElementById("hire-catalog-search");
  if (!searchEl || agencyCatalog.length <= 0) return;
  searchEl.placeholder = `Search ${agencyCatalog.length} catalog roles (e.g. security, frontend, @ai-generated-code-auditor)...`;
}

export function renderHireCatalogDivisionOptions() {
  updateHireCatalogSearchPlaceholder();
  const divSelect = document.getElementById("hire-catalog-division");
  if (!divSelect) return;
  const currentVal = divSelect.value || "all";
  divSelect.innerHTML = `<option value="all">All Divisions (${agencyCatalog.length})</option>`;
  agencyDivisions.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.division;
    opt.textContent = `${d.division.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())} (${d.count})`;
    divSelect.appendChild(opt);
  });
  const hasPrev = Array.from(divSelect.options).some((o) => o.value === currentVal);
  divSelect.value = hasPrev ? currentVal : "all";
}

export function getHireCatalogAgentKey(ag) {
  if (!ag) return "";
  return String(ag.id || ag.short_alias || "");
}

export function setOfficeHireDrawerOpen(open, options = {}) {
  const hireDrawer = document.getElementById("office-hire-drawer");
  const triggerBtn = document.getElementById("btn-office-hire-agent");
  if (!hireDrawer) return;
  const isOpen = Boolean(open);
  if (!isOpen) {
    cancelDebouncedSearchInput("hire-catalog-search");
  }
  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("office-hire-drawer");
  if (managedByDisclosure) {
    if (isOpen) {
      DisclosureOverlayController.open("office-hire-drawer", {
        trigger: options.trigger || triggerBtn,
        focus: options.focusSearch !== false,
      });
    } else {
      DisclosureOverlayController.close("office-hire-drawer", {
        restoreFocus: options.restoreFocus !== false,
      });
    }
    return;
  }
  hireDrawer.classList.toggle("hidden", !isOpen);
  hireDrawer.setAttribute("aria-hidden", isOpen ? "false" : "true");
  try { hireDrawer.inert = !isOpen; } catch { /* ignore */ }
  if (isOpen) {
    hireDrawer.removeAttribute("inert");
  } else {
    hireDrawer.setAttribute("inert", "");
  }
  if (triggerBtn) {
    triggerBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
  }
  if (isOpen) {
    _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
    loadAgencyCatalog().then(() => {
      renderHireCatalogDivisionOptions();
      renderHireCatalogResults();
    });
    renderHireCatalogDivisionOptions();
    renderHireCatalogResults();
    if (options.focusSearch !== false) {
      document.getElementById("hire-catalog-search")?.focus();
    }
  } else if (options.restoreFocus !== false && triggerBtn && triggerBtn.isConnected) {
    triggerBtn.focus();
  }
}

export function clearHireCatalogSelection(clearInputs = false) {
  const activeEl = document.activeElement;
  const clearBtn = document.getElementById("btn-clear-hire-catalog");
  const listEl = document.getElementById("hire-catalog-results");
  const shouldFocusSearch = Boolean(
    activeEl && (activeEl === clearBtn || (listEl && listEl.contains(activeEl)))
  );

  _selectedHireCatalogAgent = null;
  const metaEl = document.getElementById("hire-catalog-meta");
  if (metaEl) metaEl.textContent = "Pick a catalog role or enter a custom specialist below";
  if (clearBtn) clearBtn.classList.add("hidden");
  if (clearInputs) {
    const titleEl = document.getElementById("hire-role-title");
    const charterEl = document.getElementById("hire-charter");
    const skillsEl = document.getElementById("hire-skills");
    if (titleEl) titleEl.value = "";
    if (charterEl) charterEl.value = "";
    if (skillsEl) skillsEl.value = "";
  }
  renderHireCatalogResults();
  if (shouldFocusSearch) {
    const searchEl = document.getElementById("hire-catalog-search");
    if (searchEl && !searchEl.closest(".hidden")) {
      searchEl.focus();
    }
  }
}

export function selectHireCatalogAgent(ag) {
  if (!ag) return;
  const listEl = document.getElementById("hire-catalog-results");
  const prevItems = listEl ? Array.from(listEl.querySelectorAll(".office-hire-catalog-item")) : [];
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadFocusInList = Boolean(listEl && activeEl && listEl.contains(activeEl));
  const prevIndex = hadFocusInList ? prevItems.indexOf(activeEl) : -1;

  _selectedHireCatalogAgent = ag;
  const payload = buildCatalogHirePayload(ag, document.getElementById("hire-reports-to")?.value || "project_manager");
  const titleEl = document.getElementById("hire-role-title");
  const charterEl = document.getElementById("hire-charter");
  const skillsEl = document.getElementById("hire-skills");
  if (titleEl) titleEl.value = payload.title;
  if (charterEl) charterEl.value = payload.charter;
  if (skillsEl) skillsEl.value = payload.desired_skills.join(", ");

  const handle = ag.short_alias || ag.id || payload.role;
  const metaEl = document.getElementById("hire-catalog-meta");
  const clearBtn = document.getElementById("btn-clear-hire-catalog");
  if (metaEl) metaEl.textContent = `Selected @${handle} (fields editable)`;
  if (clearBtn) clearBtn.classList.remove("hidden");
  renderHireCatalogResults();

  if (hadFocusInList && typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.recoverFocus({
      container: listEl,
      preferred: () => listEl?.querySelector(".office-hire-catalog-item.selected"),
      itemSelector: ".office-hire-catalog-item",
      previousIndex: prevIndex >= 0 ? prevIndex : 0,
      fallbacks: ["#hire-role-title", "#hire-catalog-search", "#btn-office-hire-agent"],
      force: true,
    });
  }
}

export function renderHireCatalogResults(options = {}) {
  const listEl = document.getElementById("hire-catalog-results");
  const emptyEl = document.getElementById("hire-catalog-empty");
  const footerEl = document.getElementById("hire-catalog-footer");
  const loadMoreBtn = document.getElementById("btn-hire-catalog-load-more");
  const metaEl = document.getElementById("hire-catalog-meta");
  if (!listEl) return;

  updateHireCatalogSearchPlaceholder();

  const activeEl = document.activeElement;
  const hadFocusInList = Boolean(activeEl && listEl.contains(activeEl));
  const focusedKey = hadFocusInList ? activeEl.getAttribute("data-agent-key") || "" : "";

  if (!agencyCatalogLoaded && agencyCatalog.length === 0) {
    listEl.innerHTML = "";
    listEl.classList.add("hidden");
    if (footerEl) footerEl.classList.add("hidden");
    if (emptyEl) {
      emptyEl.textContent = "Loading specialist catalog...";
      emptyEl.classList.remove("hidden");
    }
    return;
  }

  const searchEl = document.getElementById("hire-catalog-search");
  const divEl = document.getElementById("hire-catalog-division");
  const q = searchEl ? searchEl.value : "";
  const div = divEl ? divEl.value : "all";
  const filterSig = `${div}\0${q}`;
  if (options.resetPagination || filterSig !== _lastHireCatalogFilterSig) {
    _lastHireCatalogFilterSig = filterSig;
    _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
  }
  const { items: matches, total } = getFilteredAgencyAgentsWithTotal(q, div, _hireCatalogVisibleLimit);

  if (metaEl) {
    const countSummary = `Showing ${matches.length} of ${total} role${total === 1 ? "" : "s"}`;
    if (_selectedHireCatalogAgent) {
      const selHandle = _selectedHireCatalogAgent.short_alias || _selectedHireCatalogAgent.id || "";
      metaEl.textContent = `Selected @${selHandle} (fields editable) · ${countSummary}`;
    } else {
      metaEl.textContent = countSummary;
    }
  }

  if (matches.length === 0) {
    listEl.innerHTML = "";
    listEl.classList.add("hidden");
    if (footerEl) footerEl.classList.add("hidden");
    const emptyMsg = "No matching catalog roles. You can still enter a custom specialist below.";
    if (emptyEl) {
      emptyEl.textContent = emptyMsg;
      emptyEl.classList.remove("hidden");
    }
    if (options.announce) {
      window.HugurA11y?.announceStatus?.(`0 matching catalog roles. ${emptyMsg}`);
    }
    return;
  }

  if (emptyEl) emptyEl.classList.add("hidden");
  listEl.classList.remove("hidden");

  const selectedId = getHireCatalogAgentKey(_selectedHireCatalogAgent);
  const matchKeys = matches.map((ag) => getHireCatalogAgentKey(ag));
  let tabTargetKey = "";
  if (hadFocusInList && focusedKey && matchKeys.includes(focusedKey)) {
    tabTargetKey = focusedKey;
  } else if (selectedId && matchKeys.includes(selectedId)) {
    tabTargetKey = selectedId;
  } else if (matchKeys.length > 0) {
    tabTargetKey = matchKeys[0];
  }

  listEl.innerHTML = "";
  let focusRestoreBtn = null;
  let firstNewOptionBtn = null;
  const previousCount = Number.isInteger(options.previousCount) ? options.previousCount : -1;
  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  const target = frag || listEl;
  matches.forEach((ag, idx) => {
    const key = matchKeys[idx];
    const handle = ag.short_alias || ag.id;
    const isSelected = Boolean(selectedId && (ag.id === selectedId || ag.short_alias === selectedId));
    const isTabTarget = key ? key === tabTargetKey : idx === 0;
    const staffed = isCatalogAgentStaffed(ag);
    const item = document.createElement("button");
    item.type = "button";
    item.className = `office-hire-catalog-item${isSelected ? " selected" : ""}`;
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", isSelected ? "true" : "false");
    item.setAttribute("data-agent-key", key);
    item.tabIndex = isTabTarget ? 0 : -1;
    if (item.dataset) item.dataset.a11yEnhanced = "true";
    item.innerHTML = `
      <div class="office-hire-catalog-item-head">
        <span class="office-hire-catalog-item-name">${escapeHtml(ag.name || handle)}</span>
        ${staffed ? `<span class="office-staffed-badge">Staffed</span>` : ""}
      </div>
      <div class="office-hire-catalog-item-meta">@${escapeHtml(handle)} &bull; ${escapeHtml(ag.division || "")}</div>
      <div class="office-hire-catalog-item-desc">${escapeHtml(ag.description || ag.vibe || "")}</div>
    `;
    item.addEventListener("click", () => selectHireCatalogAgent(ag));
    target.appendChild(item);
    if (hadFocusInList && isTabTarget) {
      focusRestoreBtn = item;
    }
    if (options.fromLoadMore && previousCount >= 0 && idx === previousCount) {
      firstNewOptionBtn = item;
    }
  });
  if (frag) listEl.appendChild(frag);

  const remaining = Math.max(0, total - matches.length);
  if (footerEl && loadMoreBtn) {
    if (remaining > 0) {
      const nextBatch = Math.min(HIRE_CATALOG_PAGE_SIZE, remaining);
      loadMoreBtn.textContent = `Load ${nextBatch} more role${nextBatch === 1 ? "" : "s"} (${remaining} remaining)`;
      footerEl.classList.remove("hidden");
    } else {
      footerEl.classList.add("hidden");
    }
  }

  if (focusRestoreBtn && !listEl.closest(".hidden")) {
    focusRestoreBtn.focus({ preventScroll: true });
  } else if (options.fromLoadMore && remaining === 0 && firstNewOptionBtn && !listEl.closest(".hidden")) {
    Array.from(listEl.querySelectorAll('[role="option"]')).forEach((opt) => {
      opt.tabIndex = opt === firstNewOptionBtn ? 0 : -1;
    });
    firstNewOptionBtn.focus({ preventScroll: true });
  }

  if (options.announce) {
    const countLabel = `Showing ${matches.length} of ${total} catalog role${total === 1 ? "" : "s"}`;
    window.HugurA11y?.announceStatus?.(countLabel);
  }
}

export function bindOfficeControlPlaneEvents() {
  AriaTabController.createTablist({
    container: "#office-ctrl-tabs",
    tabSelector: "[data-ctrl-tab]",
    idPrefix: "office-ctrl-tab",
    label: "Office control plane views",
    getKey: (btn) => btn.getAttribute("data-ctrl-tab"),
    getPanel: (key) => document.getElementById(`office-ctrl-pane-${key}`),
    onSelect: (target) => {
      if (target === "routines" || target === "para") fetchOfficeControlPlane();
    },
  });
  document.getElementById("btn-refresh-office-ctrl")?.addEventListener("click", () => fetchOfficeControlPlane());

  const hireDrawer = document.getElementById("office-hire-drawer");
  const hireToggleBtn = document.getElementById("btn-office-hire-agent");
  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("office-hire-drawer", {
      panel: "#office-hire-drawer",
      triggers: ["#btn-office-hire-agent"],
      hiddenClass: "hidden",
      initialFocus: "#hire-catalog-search",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onOpen: () => {
        _hireCatalogVisibleLimit = HIRE_CATALOG_PAGE_SIZE;
        loadAgencyCatalog().then(() => {
          renderHireCatalogDivisionOptions();
          renderHireCatalogResults();
        });
        renderHireCatalogDivisionOptions();
        renderHireCatalogResults();
      },
      onClose: () => {
        cancelDebouncedSearchInput("hire-catalog-search");
      },
    });
  }
  hireToggleBtn?.addEventListener("click", () => {
    if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("office-hire-drawer")) {
      DisclosureOverlayController.toggle("office-hire-drawer", { trigger: hireToggleBtn });
      return;
    }
    const isOpening = hireDrawer ? hireDrawer.classList.contains("hidden") : false;
    setOfficeHireDrawerOpen(isOpening, { restoreFocus: !isOpening });
  });
  document.getElementById("btn-cancel-hire-agent")?.addEventListener("click", () => {
    setOfficeHireDrawerOpen(false, { restoreFocus: true });
  });
  hireDrawer?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) {
      const hasOpenModal = typeof hasOpenModalForDrawerEscape === "function"
        ? hasOpenModalForDrawerEscape()
        : Boolean(document.querySelector('.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'));
      if (hasOpenModal) return;
      e.preventDefault();
      e.stopPropagation();
      setOfficeHireDrawerOpen(false, { restoreFocus: true });
    }
  });
  document.getElementById("hire-catalog-results")?.addEventListener("keydown", (e) => {
    const navKeys = ["ArrowDown", "ArrowUp", "Home", "End"];
    if (!navKeys.includes(e.key)) return;
    const listEl = e.currentTarget;
    const options = Array.from(listEl.querySelectorAll('[role="option"]'));
    if (options.length === 0) return;
    const currentIdx = options.indexOf(document.activeElement);
    let nextIdx = currentIdx;
    if (e.key === "ArrowDown") {
      nextIdx = currentIdx < 0 ? 0 : (currentIdx + 1) % options.length;
    } else if (e.key === "ArrowUp") {
      nextIdx = currentIdx < 0 ? options.length - 1 : (currentIdx - 1 + options.length) % options.length;
    } else if (e.key === "Home") {
      nextIdx = 0;
    } else if (e.key === "End") {
      nextIdx = options.length - 1;
    }
    e.preventDefault();
    options.forEach((opt, idx) => {
      opt.tabIndex = idx === nextIdx ? 0 : -1;
    });
    options[nextIdx].focus();
  });
  bindDebouncedSearchInput(document.getElementById("hire-catalog-search"), () => {
    renderHireCatalogResults({ announce: true, resetPagination: true });
  });
  document.getElementById("hire-catalog-division")?.addEventListener("change", () => {
    cancelDebouncedSearchInput("hire-catalog-search");
    renderHireCatalogResults({ announce: true, resetPagination: true });
  });
  document.getElementById("btn-hire-catalog-load-more")?.addEventListener("click", () => {
    const listEl = document.getElementById("hire-catalog-results");
    const prevCount = listEl ? listEl.querySelectorAll('[role="option"]').length : 0;
    _hireCatalogVisibleLimit += HIRE_CATALOG_PAGE_SIZE;
    renderHireCatalogResults({ announce: true, fromLoadMore: true, previousCount: prevCount });
  });
  document.getElementById("btn-clear-hire-catalog")?.addEventListener("click", () => {
    clearHireCatalogSelection(true);
  });
  document.getElementById("hire-role-title")?.addEventListener("input", (e) => {
    if (_selectedHireCatalogAgent) {
      const expected = String(_selectedHireCatalogAgent.name || _selectedHireCatalogAgent.short_alias || "").trim();
      if (String(e.target.value || "").trim() !== expected) {
        clearHireCatalogSelection(false);
      }
    }
  });
  document.getElementById("btn-confirm-hire-agent")?.addEventListener("click", async (e) => {
    const confirmBtn = e.currentTarget;
    if (confirmBtn && confirmBtn.disabled) return;
    const title = (document.getElementById("hire-role-title")?.value || "").trim();
    const reports_to = document.getElementById("hire-reports-to")?.value || "project_manager";
    const charter = (document.getElementById("hire-charter")?.value || "").trim().slice(0, 600);
    const skillsRaw = (document.getElementById("hire-skills")?.value || "").trim();
    if (!title) {
      showToast("Enter a title for the new specialist role.", "warning");
      return;
    }
    const slug = _selectedHireCatalogAgent
      ? normalizeOfficeRoleSlug(_selectedHireCatalogAgent.short_alias || _selectedHireCatalogAgent.id || "", title)
      : normalizeOfficeRoleSlug(title, "specialist");
    const desired_skills = normalizeOfficeDesiredSkills(skillsRaw);

    if (confirmBtn) {
      confirmBtn.disabled = true;
      confirmBtn.textContent = "Adding...";
    }
    try {
      const res = await fetch(`${API_BASE}/api/team/hire`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "hire", role: slug, title, charter, reports_to, desired_skills }),
      });
      const d = await res.json().catch(() => ({}));
      if (d.success) {
        if (d.org_chart) syncOfficeRosterSelectors(d.org_chart);
        clearHireCatalogSelection(true);
        setOfficeHireDrawerOpen(false, { restoreFocus: true });
        showToast(`Added ${title} to the Office Org Chart.`, "success", "Specialist Hired");
        await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
      } else {
        showToast(d.error || "Failed to hire specialist.", "error");
      }
    } catch (err) {
      showToast(`Failed to hire specialist: ${err.message}`, "error");
    } finally {
      if (confirmBtn) {
        confirmBtn.disabled = false;
        confirmBtn.textContent = "Add to Org";
      }
    }
  });

  document.getElementById("btn-office-toggle-pause")?.addEventListener("click", async (ev) => {
    const pauseBtn = ev.currentTarget || document.getElementById("btn-office-toggle-pause");
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const cur = roles[_selectedOfficeRole] || {};
    const isPaused = cur.lifecycle_state === "paused" || String(cur.status || "").toUpperCase() === "PAUSED";
    const action = isPaused ? "resume" : "pause";
    const result = await runBridgeAction("/api/team/hire", {
      body: { action, role: _selectedOfficeRole },
      button: pauseBtn,
      busyLabel: isPaused ? "Resuming..." : "Pausing...",
      errorTitle: "Desk Lifecycle Failed",
      errorMessage: "Could not update desk lifecycle.",
    });
    if (result.ok) {
      showToast(`${_selectedOfficeRole} ${action}d.`, "info", "Org Lifecycle");
      await fetchOfficeStatusOnce(_activeOfficeRunId, "");
    }
  });

  const hideRemoveConfirmBar = ({ restoreFocus = false } = {}) => {
    _pendingRemoveOfficeRole = null;
    const barEl = document.getElementById("office-remove-confirm-bar");
    if (barEl) barEl.classList.add("hidden");
    if (restoreFocus) {
      const removeBtn = document.getElementById("btn-office-remove-agent");
      if (removeBtn && !removeBtn.classList.contains("hidden")) {
        removeBtn.focus();
      }
    }
  };

  document.getElementById("btn-office-remove-agent")?.addEventListener("click", () => {
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const roleId = _selectedOfficeRole && roles[_selectedOfficeRole] ? _selectedOfficeRole : "";
    const cur = roleId ? roles[roleId] : null;
    if (!cur || cur.custom !== true) return;
    _pendingRemoveOfficeRole = roleId;
    const barEl = document.getElementById("office-remove-confirm-bar");
    const textEl = document.getElementById("office-remove-confirm-text");
    const roleTitle = String(cur.title || roleId);
    if (textEl) {
      textEl.textContent = `Remove ${roleTitle} from the office floor? This specialist can be re-hired anytime.`;
    }
    if (barEl) {
      barEl.classList.remove("hidden");
      document.getElementById("btn-office-cancel-remove")?.focus();
    }
  });

  document.getElementById("btn-office-cancel-remove")?.addEventListener("click", () => {
    hideRemoveConfirmBar({ restoreFocus: true });
  });

  document.getElementById("office-remove-confirm-bar")?.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) {
      e.preventDefault();
      e.stopPropagation();
      hideRemoveConfirmBar({ restoreFocus: true });
    }
  });

  document.getElementById("btn-office-confirm-remove")?.addEventListener("click", async (ev) => {
    const confirmBtn = ev.currentTarget || document.getElementById("btn-office-confirm-remove");
    const roles = (_lastOfficeState && _lastOfficeState.roles) || {};
    const targetRole = _pendingRemoveOfficeRole || _selectedOfficeRole;
    const cur = (targetRole && roles[targetRole]) || (_liveOfficeOrgChart && _liveOfficeOrgChart[targetRole]) || null;
    if (!targetRole || !cur || cur.custom !== true) {
      hideRemoveConfirmBar();
      return;
    }
    const undoSnapshot = {
      role: targetRole,
      title: String(cur.title || targetRole),
      charter: String(cur.charter || ""),
      reports_to: String(cur.reports_to || "project_manager"),
      desired_skills: Array.isArray(cur.desired_skills) ? cur.desired_skills.slice() : [],
    };
    const result = await runBridgeAction("/api/team/hire", {
      body: { action: "remove", role: targetRole },
      button: confirmBtn,
      busyLabel: "Removing...",
      errorTitle: "Desk Removal Failed",
      errorMessage: "Could not remove specialist desk.",
    });
    if (!result.ok) return;

    hideRemoveConfirmBar();
    __set__selectedOfficeRole("project_manager");

    const nextOrgChart = result.data && result.data.org_chart ? result.data.org_chart : null;
    if (_lastOfficeState && _lastOfficeState.roles) {
      delete _lastOfficeState.roles[targetRole];
      Object.values(_lastOfficeState.roles).forEach((entry) => {
        if (entry && entry.reports_to === targetRole) {
          entry.reports_to = "project_manager";
        }
      });
      if (nextOrgChart) {
        _lastOfficeState.org_chart = nextOrgChart;
        if (_lastOfficeState.office_control) {
          _lastOfficeState.office_control.org_chart = nextOrgChart;
        }
      }
    }
    if (_lastOfficeControlSnapshot && nextOrgChart) {
      _lastOfficeControlSnapshot.org_chart = nextOrgChart;
    }
    if (nextOrgChart) {
      syncOfficeRosterSelectors(nextOrgChart);
    }
    if (_lastOfficeState) {
      renderVirtualOfficeStage(_lastOfficeState);
    }
    if (agencyCatalogLoaded && document.getElementById("agency-catalog-grid")) {
      renderAgencyDirectory();
    }

    let undoInFlight = false;
    showToast(
      `Removed ${undoSnapshot.title} from the office floor.`,
      "info",
      "Desk Removed",
      8000,
      {
        actionLabel: "Undo",
        onAction: async () => {
          if (undoInFlight) return;
          undoInFlight = true;
          try {
            const res = await fetch(`${API_BASE}/api/team/hire`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                action: "hire",
                role: undoSnapshot.role,
                title: undoSnapshot.title,
                charter: undoSnapshot.charter,
                reports_to: undoSnapshot.reports_to,
                desired_skills: undoSnapshot.desired_skills,
              }),
            });
            const d = await res.json().catch(() => ({}));
            if (res.ok && d.success) {
              __set__selectedOfficeRole(undoSnapshot.role);
              if (d.org_chart) {
                syncOfficeRosterSelectors(d.org_chart);
              }
              if (agencyCatalogLoaded && document.getElementById("agency-catalog-grid")) {
                renderAgencyDirectory();
              }
              showToast(`Restored ${undoSnapshot.title} to the office floor.`, "success", "Specialist Restored");
              await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
            } else {
              showToast(d.error || "Could not restore removed specialist.", "error", "Undo Failed");
            }
          } catch (err) {
            showToast(`Could not restore removed specialist: ${err.message}`, "error", "Undo Failed");
          } finally {
            undoInFlight = false;
          }
        },
      }
    );

    await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane(), loadTeamRoster()]);
  });

  document.getElementById("btn-office-raise-budget")?.addEventListener("click", async (ev) => {
    const budgetBtn = ev.currentTarget || document.getElementById("btn-office-raise-budget");
    const cur = (_lastOfficeState && _lastOfficeState.budget) || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.budget) || {};
    const nextCalls = Math.min(200, Math.max(12, Number(cur.calls_limit || 28) + 12));
    const nextTokens = Math.min(2000000, Math.max(40000, Number(cur.token_budget || 120000) + 60000));
    const result = await runBridgeAction("/api/team/budget", {
      body: { calls_limit: nextCalls, token_budget: nextTokens },
      button: budgetBtn,
      busyLabel: "Updating...",
      errorTitle: "Budget Update Failed",
      errorMessage: "Could not raise the sprint budget.",
    });
    if (result.ok) {
      showToast(`Raised sprint cap to ${nextCalls} calls / ${Math.round(nextTokens / 1000)}k tokens.`, "success", "Budget Guardrail");
      await Promise.all([fetchOfficeStatusOnce(_activeOfficeRunId, ""), fetchOfficeControlPlane()]);
    }
  });

  document.getElementById("btn-add-ticket")?.addEventListener("click", async (ev) => {
    const addTicketBtn = ev.currentTarget || document.getElementById("btn-add-ticket");
    const titleEl = document.getElementById("ticket-new-title");
    const roleEl = document.getElementById("ticket-new-assignee");
    const title = (titleEl?.value || "").trim();
    if (!title) return;
    const result = await runBridgeAction("/api/team/ticket", {
      body: { action: "create", title, assignee_role: roleEl?.value || "senior_developer" },
      button: addTicketBtn,
      busyLabel: "Adding...",
      errorTitle: "Ticket Creation Failed",
      errorMessage: "Could not create the ticket.",
    });
    if (result.ok) {
      if (titleEl) titleEl.value = "";
      renderOfficeControlPanes(result.data);
    }
  });

  document.getElementById("btn-add-routine")?.addEventListener("click", async (ev) => {
    const addRoutineBtn = ev.currentTarget || document.getElementById("btn-add-routine");
    const titleEl = document.getElementById("routine-new-title");
    const roleEl = document.getElementById("routine-new-role");
    const title = (titleEl?.value || "").trim();
    if (!title) return;
    const result = await runBridgeAction("/api/team/routine", {
      body: { action: "create", title, assignee_role: roleEl?.value || "qa_engineer", require_workspace_activity: true },
      button: addRoutineBtn,
      busyLabel: "Adding...",
      errorTitle: "Routine Creation Failed",
      errorMessage: "Could not create the scheduled routine.",
    });
    if (result.ok) {
      if (titleEl) titleEl.value = "";
      await fetchOfficeControlPlane();
    }
  });

  document.getElementById("btn-open-team-memory-hub")?.addEventListener("click", async () => {
    const memoryTab = document.getElementById("cowork-tab-memory");
    if (memoryTab) {
      memoryTab.click();
    }
    if (typeof setMemoryManagerScope === "function") {
      setMemoryManagerScope("team");
    }
    if (typeof fetchMemoryManagerEntries === "function") {
      await fetchMemoryManagerEntries({ surface: "cowork" });
    }
  });
}


// Cross-module state setters
export function __set__pendingRemoveOfficeRole(v) {
  _pendingRemoveOfficeRole = v;
}
