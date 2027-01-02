// HUGUR Studio ES Module: office/virtual_office.js
import { showSystemNotification } from "../chat/bulk_select.js";
import { activeProjectPath } from "../chat/renderer.js";
import {
  BridgeConnectionStore,
  SVG_ICONS,
  btnRunTeam,
  delivTabBtns,
  fetchBridgeJson,
  formatPanelErrorMessage,
  formatPerformativeLabel,
  renderPanelErrorState,
  teamActivityFeed,
  teamDeliverableView,
  teamRosterCards,
  toggleInternet,
} from "../client/bridge.js";
import {
  _officeFallbackPoller,
  _sseConnected,
  currentTab,
  isAppWindowHidden,
  showToast,
} from "../client/lifecycle.js";
import { loadCoworkData } from "../cowork/cowork_controller.js";
import { activeModel, availableModels } from "../models/hardware_fit.js";
import { deliverablesTabController, renderOfficeControlPanes } from "./control_plane.js";
import {
  __set__pendingRemoveOfficeRole,
  _pendingRemoveOfficeRole,
  syncOfficeRosterSelectors,
  updateTeamRosterHeadingCount,
} from "./hire_catalog.js";
import { loadProjectFiles } from "../projects/project_editor.js";
import { renderAccessibleTable, renderScrollableCodeRegion } from "../settings/updater_controller.js";
import {
  API_BASE,
  cloudProviders as storeCloudProviders,
  configuredCloudModels as storeConfiguredCloudModels,
  setLastTeamRosterState,
  escapeHtml,
} from "../state/store.js";

export let _activeOfficeRunId = "";
export let _activeOfficeSubscription = null;
export let _lastOfficeControlSnapshot = null;
export let _lastOfficeState = null;
export let _officeAutoFollow = true;
export let _officeRenderDirty = false;
export let _selectedOfficeRole = "project_manager";
export let currentDeliverables = { plan: "", specialist: "", code: {}, qa: "" };
export let teamRosterData = [];

// ============================================================================
// Virtual Software Development Office Controller (Live Desks, Batons & Thoughts)
// ============================================================================


let _lastOfficeSeq = 0;
let _lastOfficeRevisions = { tickets: 0, budget: 0, office_control: 0, deliverables: 0 };

let _officePendingMessages = false;
let _officeRafId = null;
let _officeResyncInFlight = false;
let _lastOfficeWireSig = "";
let _lastOfficeWireHandoffKey = "";
let _lastOfficeWireLayoutKey = "";
let _officeDeskListenersBound = false;
let _renderedFipaRunId = "";
let _renderedFipaMsgIds = new Set();

export function isVirtualOfficeVisible() {
  if (isAppWindowHidden()) return false;
  if (typeof currentTab !== "undefined" && currentTab !== "cowork") return false;
  const sessionsEl = document.getElementById("cowork-subview-sessions");
  if (!sessionsEl) return false;
  return !sessionsEl.classList.contains("hidden");
}

export function flushVirtualOfficeRender(opts = {}) {
  if (!isVirtualOfficeVisible() || !_lastOfficeState) {
    _officeRenderDirty = true;
    return;
  }
  const hadPendingMessages = _officePendingMessages;
  _officeRenderDirty = false;
  _officePendingMessages = false;
  renderVirtualOfficeStage(_lastOfficeState, { forceWires: Boolean(opts.forceWires) });
  if (hadPendingMessages && Array.isArray(_lastOfficeState.messages) && _lastOfficeState.messages.length > 0 && teamActivityFeed) {
    renderTeamMessages(_lastOfficeState.messages);
  }
}

export function scheduleVirtualOfficeRender(opts = {}) {
  if (opts.messages) {
    _officePendingMessages = true;
  }
  if (!isVirtualOfficeVisible()) {
    _officeRenderDirty = true;
    return;
  }
  if (_officeRafId !== null) {
    _officeRenderDirty = true;
    return;
  }
  const forceWires = Boolean(opts.forceWires);
  _officeRafId = requestAnimationFrame(() => {
    _officeRafId = null;
    flushVirtualOfficeRender({ forceWires });
  });
}

export const OFFICE_DESK_ORDER = [
  "explorer",
  "planner",
  "specialist_developer",
  "senior_developer",
  "qa_engineer",
  "debugger",
];

export const OFFICE_ROLE_UI = {
  project_manager: { badge: "PM", shortTitle: "Project Manager", fullTitle: "Product & Project Manager" },
  explorer: { badge: "SCOUT", shortTitle: "Codebase Scout", fullTitle: "Codebase Scout & Grep Explorer" },
  planner: { badge: "ARCH", shortTitle: "Architect", fullTitle: "Software Architect & Planner" },
  specialist_developer: { badge: "SPEC", shortTitle: "Specialist Dev", fullTitle: "UX, Security & Domain Specialist" },
  senior_developer: { badge: "DEV", shortTitle: "Senior Dev", fullTitle: "Principal Software Engineer" },
  qa_engineer: { badge: "QA", shortTitle: "QA Auditor", fullTitle: "Lead QA & Reality Checker" },
  debugger: { badge: "DBG", shortTitle: "Debugger", fullTitle: "Runtime Debug Specialist" },
};

export function getOfficeRoleIconSvg(roleId) {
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

export function _syncOfficeProgressBar(trackEl, opts) {
  if (!trackEl || typeof trackEl.setAttribute !== "function") return;
  const a11y = typeof window !== "undefined" ? window.HugurA11y : null;
  if (a11y && typeof a11y.setProgressBar === "function") {
    a11y.setProgressBar(trackEl, opts);
    return;
  }
  const options = opts && typeof opts === "object" ? opts : {};
  const min = typeof options.min === "number" && Number.isFinite(options.min) ? options.min : 0;
  const max = typeof options.max === "number" && Number.isFinite(options.max) ? options.max : 100;
  const rawVal = typeof options.value === "number" ? options.value : Number(options.value);
  const clamped = Number.isFinite(rawVal) ? Math.max(min, Math.min(max, Math.round(rawVal))) : min;
  trackEl.setAttribute("role", "progressbar");
  trackEl.setAttribute("aria-valuemin", String(min));
  trackEl.setAttribute("aria-valuemax", String(max));
  trackEl.setAttribute("aria-valuenow", String(clamped));
  if (options.valueText !== undefined) {
    const vt = String(options.valueText || "").replace(/\s+/g, " ").trim();
    if (vt) trackEl.setAttribute("aria-valuetext", vt);
    else if (typeof trackEl.removeAttribute === "function") trackEl.removeAttribute("aria-valuetext");
  }
  if (options.label) {
    trackEl.setAttribute("aria-label", String(options.label).replace(/\s+/g, " ").trim());
  }
}

export function _syncOfficeStatusBanner(el, opts) {
  if (!el || typeof el.setAttribute !== "function") return;
  const a11y = typeof window !== "undefined" ? window.HugurA11y : null;
  if (a11y && typeof a11y.setStatusBanner === "function") {
    a11y.setStatusBanner(el, opts);
    return;
  }
  const options = opts && typeof opts === "object" ? opts : {};
  const isError = Boolean(options.isError);
  el.setAttribute("role", isError ? "alert" : "status");
  el.setAttribute("aria-live", isError ? "assertive" : "polite");
  el.setAttribute("aria-atomic", "true");
}

export function buildOfficeDeskCardHtml(roleId, roleData, isSelected, isActiveBaton) {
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
  const displayName = (roleData && roleData.title && roleData.custom) ? roleData.title : meta.shortTitle;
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
          <div class="office-desk-name">${escapeHtml(displayName)}</div>
        </div>
        <div class="flex-center-gap">${activeTicket}<span class="office-desk-led" title="${escapeHtml(statusText)}"></span></div>
      </div>
      <div class="office-desk-task">${escapeHtml(taskLine)}</div>
      <div class="office-desk-meter">
        <div class="office-desk-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}" aria-label="${escapeHtml(displayName)} progress" aria-valuetext="${pct}% — ${escapeHtml(statusText)}"><div class="office-desk-bar-fill" style="width: ${pct}%;"></div></div>
        <span class="office-desk-pct">${pct}%</span>
      </div>
      <div class="office-desk-footer">
        <span class="office-desk-model" title="${escapeHtml(usedModel)}">${escapeHtml(usedModel)}</span>
        <span>${escapeHtml(statusText)}${workingDots}${batonMark}</span>
      </div>
    </button>
  `;
}

export function renderOfficeWires(handoff, opts = {}) {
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

  const fromRole = handoff ? String(handoff.from_role || "") : "";
  const toRole = handoff ? String(handoff.to_role || "") : "";
  const perf = handoff ? String(handoff.performative || "HANDOFF").toUpperCase() : "";
  const label = handoff ? String(handoff.label || "").slice(0, 64) : "";
  const rolesKey = deskCards.map((c) => c.getAttribute("data-office-role") || "").join(",");
  const wireSig = `${fromRole}|${toRole}|${perf}|${label}|${Math.round(layerRect.width)}x${Math.round(layerRect.height)}|${rolesKey}`;
  if (!opts.force && wireSig === _lastOfficeWireSig) return;
  _lastOfficeWireSig = wireSig;

  const pmRect = pmCard.getBoundingClientRect();
  const pmX = pmRect.left + pmRect.width / 2 - layerRect.left;
  const busY = Math.round(layerRect.height * 0.52);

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
      const actionLabel = formatPerformativeLabel(perf);
      chipEl.textContent = label
        ? `${fShort} -> ${tShort} · ${actionLabel}: ${label}`
        : `${fShort} -> ${tShort} · ${actionLabel}`;
      chipEl.setAttribute("data-performative", perf);
      chipEl.title = label ? `${fShort} -> ${tShort} (${perf}): ${label}` : `${fShort} -> ${tShort} (${perf})`;
      chipEl.classList.remove("hidden");
    } else {
      chipEl.removeAttribute("data-performative");
      chipEl.removeAttribute("title");
      chipEl.classList.add("hidden");
    }
  }
}

export function renderOfficeRoleInspector(state) {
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
  const removeBtn = document.getElementById("btn-office-remove-agent");
  const removeConfirmBar = document.getElementById("office-remove-confirm-bar");
  const artsEl = document.getElementById("office-insp-artifacts");
  const thoughtsEl = document.getElementById("office-insp-thoughts");

  const nextBadge = r.badge || meta.badge;
  if (badgeEl && badgeEl.textContent !== nextBadge) badgeEl.textContent = nextBadge;
  const nextTitle = r.title || meta.fullTitle;
  if (titleEl && titleEl.textContent !== nextTitle) titleEl.textContent = nextTitle;
  const modelText = r.actual_model_used && r.actual_model_used !== r.assigned_model
    ? `${r.actual_model_used} (fallback from ${r.assigned_model || "local"})`
    : (r.actual_model_used || r.assigned_model || "auto");
  const repLine = r.reports_to ? ` · Reports to: ${r.reports_to}` : " · Root Lead";
  const tktLine = r.active_ticket ? ` · Ticket: ${r.active_ticket}` : "";
  const isCustomRole = r.custom === true;
  const customLine = isCustomRole ? " · Custom Specialist" : "";
  const nextMeta = `Model: ${modelText}${repLine}${tktLine}${customLine}`;
  if (metaEl && metaEl.textContent !== nextMeta) metaEl.textContent = nextMeta;
  const isPaused = r.lifecycle_state === "paused" || String(r.status || "").toUpperCase() === "PAUSED";
  const nextPauseTxt = isPaused ? "Resume Desk" : "Pause Desk";
  if (pauseBtn && pauseBtn.textContent !== nextPauseTxt) pauseBtn.textContent = nextPauseTxt;
  if (removeBtn) {
    removeBtn.classList.toggle("hidden", !isCustomRole);
  }
  const pendingRemove = typeof _pendingRemoveOfficeRole !== "undefined" ? _pendingRemoveOfficeRole : null;
  if (!isCustomRole || pendingRemove !== roleId) {
    if (typeof _pendingRemoveOfficeRole !== "undefined" && _pendingRemoveOfficeRole !== null && _pendingRemoveOfficeRole !== roleId) {
      __set__pendingRemoveOfficeRole(null);
    }
    if (removeConfirmBar) {
      removeConfirmBar.classList.add("hidden");
    }
  }
  const nextCharter = r.charter ? `Charter: ${r.charter}` : "";
  if (charterEl && charterEl.textContent !== nextCharter) charterEl.textContent = nextCharter;
  if (skillsEl) {
    const sk = Array.isArray(r.desired_skills) ? r.desired_skills : [];
    const skSig = sk.join("|");
    if (skillsEl.dataset.officeSig !== skSig) {
      skillsEl.dataset.officeSig = skSig;
      skillsEl.innerHTML = `<span class="office-inspector-sublabel" style="margin:0;">Skills:</span>` + (
        sk.length > 0
          ? sk.map((s) => `<span class="office-skill-chip">${escapeHtml(s)}</span>`).join("")
          : `<span class="text-xs text-muted">None pinned</span>`
      );
    }
  }
  const nextStatus = String(r.status || "WAITING").toUpperCase();
  if (statusEl) {
    if (statusEl.textContent !== nextStatus) statusEl.textContent = nextStatus;
    _syncOfficeStatusBanner(statusEl, { isError: nextStatus === "ERROR" });
  }
  const nextPct = `${Number(r.progress_pct || 0)}%`;
  if (pctEl && pctEl.textContent !== nextPct) pctEl.textContent = nextPct;
  const nextAction = r.current_task || "Ready at workstation.";
  if (actionEl && actionEl.textContent !== nextAction) actionEl.textContent = nextAction;

  if (artsEl) {
    const arts = Array.isArray(r.artifacts) ? r.artifacts : [];
    const artsSig = arts.join("|");
    if (artsEl.dataset.officeSig !== artsSig) {
      artsEl.dataset.officeSig = artsSig;
      artsEl.innerHTML = arts.length > 0
        ? arts.map((a) => `<span class="office-artifact-chip">${escapeHtml(a)}</span>`).join("")
        : `<span class="text-xs text-muted">No files touched yet.</span>`;
    }
  }

  if (thoughtsEl) {
    const thoughts = Array.isArray(r.thoughts) ? r.thoughts : [];
    const thoughtsSig = `${roleId}::${thoughts.join("\n")}`;
    if (thoughtsEl.dataset.officeSig !== thoughtsSig) {
      const prevRole = thoughtsEl.dataset.officeRole || "";
      const prevCount = Number(thoughtsEl.dataset.thoughtCount || "0");
      const prevFirst = thoughtsEl.dataset.firstThought || "";
      const canAppend = (
        prevRole === roleId &&
        prevCount > 0 &&
        thoughts.length > prevCount &&
        thoughts[0] === prevFirst
      );
      if (canAppend) {
        const frag = document.createDocumentFragment();
        for (let i = prevCount; i < thoughts.length; i += 1) {
          const div = document.createElement("div");
          div.className = "office-thought-item";
          div.textContent = String(thoughts[i] || "");
          frag.appendChild(div);
        }
        thoughtsEl.appendChild(frag);
      } else {
        thoughtsEl.innerHTML = thoughts.length > 0
          ? thoughts.map((th) => `<div class="office-thought-item">${escapeHtml(th)}</div>`).join("")
          : `<div class="text-xs text-muted">Waiting for task steps or thoughts from ${escapeHtml(meta.shortTitle || roleId)}...</div>`;
      }
      thoughtsEl.dataset.officeSig = thoughtsSig;
      thoughtsEl.dataset.officeRole = roleId;
      thoughtsEl.dataset.thoughtCount = String(thoughts.length);
      thoughtsEl.dataset.firstThought = thoughts.length > 0 ? String(thoughts[0] || "") : "";
      thoughtsEl.scrollTop = thoughtsEl.scrollHeight;
    }
  }
}

export function ensureOfficeDeskListeners(pmRow, floorGrid) {
  if (_officeDeskListenersBound) return;
  _officeDeskListenersBound = true;
  const onDeskClick = (ev) => {
    const card = ev.target && ev.target.closest ? ev.target.closest(".office-desk-card[data-office-role]") : null;
    if (!card) return;
    const rid = card.getAttribute("data-office-role");
    if (!rid) return;
    _selectedOfficeRole = rid;
    _officeAutoFollow = false;
    const af = document.getElementById("office-auto-follow");
    if (af) af.checked = false;
    if (_lastOfficeState) {
      renderVirtualOfficeStage(_lastOfficeState);
    }
  };
  if (pmRow) pmRow.addEventListener("click", onDeskClick);
  if (floorGrid) floorGrid.addEventListener("click", onDeskClick);
}

export function patchOfficeDeskCardInContainer(container, roleId, roleData, isSelected, isActiveBaton, targetIdx) {
  const meta = OFFICE_ROLE_UI[roleId] || {
    badge: roleId.toUpperCase(),
    shortTitle: (roleData && roleData.title) || roleId,
  };
  const rawStatus = String((roleData && roleData.status) || "WAITING").toUpperCase();
  const isPaused = (roleData && roleData.lifecycle_state === "paused") || rawStatus === "PAUSED";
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
  const displayName = (roleData && roleData.title && roleData.custom) ? roleData.title : meta.shortTitle;
  const activeTicket = (roleData && roleData.active_ticket) ? String(roleData.active_ticket) : "";
  const sig = `${roleId}|${stateCls}|${statusText}|${pct}|${taskLine}|${usedModel}|${isSelected ? "1" : "0"}|${isActiveBaton ? "1" : "0"}|${activeTicket}|${displayName}`;

  let card = null;
  for (let i = 0; i < container.children.length; i += 1) {
    const ch = container.children[i];
    if (ch && ch.getAttribute && ch.getAttribute("data-office-role") === roleId) {
      card = ch;
      break;
    }
  }

  if (!card) {
    const tmp = document.createElement("div");
    tmp.innerHTML = buildOfficeDeskCardHtml(roleId, roleData, isSelected, isActiveBaton).trim();
    card = tmp.firstElementChild;
    if (card) {
      card.dataset.officeSig = sig;
      container.appendChild(card);
    }
  } else if (card.dataset.officeSig !== sig) {
    card.dataset.officeSig = sig;
    card.className = `office-desk-card ${stateCls} ${isSelected ? "selected" : ""}`;
    const nameEl = card.querySelector(".office-desk-name");
    if (nameEl && nameEl.textContent !== displayName) nameEl.textContent = displayName;
    const taskEl = card.querySelector(".office-desk-task");
    if (taskEl && taskEl.textContent !== taskLine) taskEl.textContent = taskLine;
    const fillEl = card.querySelector(".office-desk-bar-fill");
    if (fillEl) fillEl.style.width = `${pct}%`;
    const barTrackEl = card.querySelector(".office-desk-bar");
    _syncOfficeProgressBar(barTrackEl, {
      value: pct,
      min: 0,
      max: 100,
      label: `${displayName} progress`,
      valueText: `${pct}% — ${statusText}`,
    });
    const pctEl = card.querySelector(".office-desk-pct");
    if (pctEl) pctEl.textContent = `${pct}%`;
    const modelEl = card.querySelector(".office-desk-model");
    if (modelEl) {
      modelEl.textContent = usedModel;
      modelEl.title = usedModel;
    }
    const ledEl = card.querySelector(".office-desk-led");
    if (ledEl) ledEl.title = statusText;
    const topRight = ledEl && ledEl.parentElement;
    if (topRight) {
      let tktEl = topRight.querySelector(".office-desk-ticket");
      if (activeTicket) {
        if (!tktEl) {
          tktEl = document.createElement("span");
          tktEl.className = "office-desk-ticket";
          tktEl.title = "Checked-out ticket";
          topRight.insertBefore(tktEl, ledEl);
        }
        if (tktEl.textContent !== activeTicket) tktEl.textContent = activeTicket;
      } else if (tktEl) {
        tktEl.remove();
      }
    }
    const footerEl = card.querySelector(".office-desk-footer");
    if (footerEl && footerEl.lastElementChild) {
      const workingDots = rawStatus === "WORKING" ? `<span class="office-working-dots"></span>` : "";
      const batonMark = isActiveBaton ? " &bull; Baton" : "";
      footerEl.lastElementChild.innerHTML = `${escapeHtml(statusText)}${workingDots}${batonMark}`;
    }
  }

  if (card && typeof targetIdx === "number" && container.children[targetIdx] !== card) {
    container.insertBefore(card, container.children[targetIdx] || null);
  }
  return card;
}

export function renderVirtualOfficeStage(state, opts = {}) {
  const pmRow = document.getElementById("office-pm-row");
  const floorGrid = document.getElementById("office-floor-grid");
  if (!pmRow || !floorGrid || !state) return;

  _lastOfficeState = state;
  ensureOfficeDeskListeners(pmRow, floorGrid);

  const statusUpper = String(state.status || "IDLE").toUpperCase();
  const isRunning = statusUpper === "RUNNING";
  const activeRole = state.active_role || "project_manager";

  if (_officeAutoFollow && isRunning && activeRole) {
    _selectedOfficeRole = activeRole;
  }

  const isSprintError = statusUpper === "FAILED" || statusUpper === "CANCELLED";
  const badgeEl = document.getElementById("office-overall-status");
  if (badgeEl) {
    const prevStatus = badgeEl.textContent;
    const statusChanged = prevStatus !== statusUpper;
    if (statusChanged) badgeEl.textContent = statusUpper;
    const nextCls = `office-live-badge${statusUpper === "RUNNING" ? " running" : (statusUpper === "COMPLETED" ? " completed" : (isSprintError ? " failed" : ""))}`;
    if (badgeEl.className !== nextCls) badgeEl.className = nextCls;
    _syncOfficeStatusBanner(badgeEl, {
      isError: isSprintError,
      announce: isSprintError && statusChanged,
      message: state.error ? `Sprint ${statusUpper.toLowerCase()}: ${state.error}` : `Sprint ${statusUpper.toLowerCase()}.`,
    });
  }

  const pct = Math.max(0, Math.min(100, Number(state.overall_progress_pct || 0)));
  const pctEl = document.getElementById("office-overall-pct");
  const barEl = document.getElementById("office-overall-bar-fill");
  const overallTrackEl = document.getElementById("office-overall-progress-track") || (barEl && barEl.parentElement);
  if (pctEl && pctEl.textContent !== `${pct}%`) pctEl.textContent = `${pct}%`;
  if (barEl) {
    barEl.style.width = `${pct}%`;
    barEl.classList.toggle("running", isRunning);
  }
  _syncOfficeProgressBar(overallTrackEl, {
    value: pct,
    min: 0,
    max: 100,
    label: "Overall sprint completion",
    valueText: `${pct}% (${statusUpper})`,
  });

  const cancelBtn = document.getElementById("btn-office-cancel-run");
  if (cancelBtn) {
    cancelBtn.classList.toggle("hidden", !isRunning || !_activeOfficeRunId);
  }

  const policyEl = document.getElementById("office-policy-pill");
  if (policyEl && state.execution_policy) {
    const pol = state.execution_policy;
    const availGb = pol.avail_ram_mb > 0 ? ` · ${(pol.avail_ram_mb / 1024).toFixed(1)} GB Free` : "";
    const cloudTxt = pol.cloud_fallback_available ? " · Cloud Overflow On" : " · Local Only";
    const nextPolText = `${pol.mode === "parallel_local" ? "Parallel Ready" : "One-at-a-Time (Memory-Safe)"}${availGb}${cloudTxt}`;
    if (policyEl.textContent !== nextPolText) policyEl.textContent = nextPolText;
    const nextPolTitle = pol.reason || "Runs one local specialist at a time to protect host memory";
    if (policyEl.title !== nextPolTitle) policyEl.title = nextPolTitle;
    policyEl.classList.toggle("cloud-ready", Boolean(pol.cloud_fallback_available));
  }

  const batonEl = document.getElementById("office-baton-label");
  if (batonEl) {
    const activeMeta = (OFFICE_ROLE_UI[activeRole] || {}).shortTitle || activeRole;
    let nextBaton = "Ready — assign a project goal above or click any desk to inspect";
    if (isRunning) {
      const rTask = ((state.roles || {})[activeRole] || {}).current_task || "Working...";
      nextBaton = `Currently with ${activeMeta}: ${rTask}`;
    } else if (statusUpper === "COMPLETED") {
      nextBaton = "All assigned engineering steps finished & synced.";
    } else if (isSprintError) {
      nextBaton = state.error ? `Stopped: ${state.error}` : `Sprint ${statusUpper.toLowerCase()}.`;
    }
    if (batonEl.textContent !== nextBaton) {
      batonEl.textContent = nextBaton;
      const a11y = typeof window !== "undefined" ? window.HugurA11y : null;
      if (!isSprintError && (isRunning || statusUpper === "COMPLETED") && a11y && typeof a11y.announceStatus === "function") {
        a11y.announceStatus(nextBaton);
      }
    }
  }

  const orgChartSnap = (state.office_control && state.office_control.org_chart) || state.org_chart ||
    (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.org_chart) || null;
  const roles = { ...(state.roles || {}) };
  if (orgChartSnap && typeof orgChartSnap === "object") {
    Object.entries(orgChartSnap).forEach(([rid, orgMeta]) => {
      if (!roles[rid] && orgMeta && typeof orgMeta === "object") {
        const lifecycle = String(orgMeta.lifecycle_state || "ready");
        roles[rid] = {
          role: rid,
          title: String(orgMeta.title || rid.replace(/[_-]+/g, " ")),
          badge: String(orgMeta.badge || rid.slice(0, 2).toUpperCase()),
          status: lifecycle === "paused" ? "PAUSED" : "WAITING",
          progress_pct: 0,
          assigned_model: "auto",
          current_task: lifecycle === "paused" ? "Paused via Org Control Plane" : "Hired on roster (standby)",
          thoughts: [],
          artifacts: [],
          reports_to: orgMeta.reports_to || "project_manager",
          charter: String(orgMeta.charter || ""),
          desired_skills: Array.isArray(orgMeta.desired_skills) ? orgMeta.desired_skills : [],
          lifecycle_state: lifecycle,
          custom: Boolean(orgMeta.custom !== false),
        };
      }
    });
  }
  syncOfficeRosterSelectors(orgChartSnap || roles);

  patchOfficeDeskCardInContainer(
    pmRow,
    "project_manager",
    roles.project_manager || {},
    _selectedOfficeRole === "project_manager",
    activeRole === "project_manager" && isRunning,
    0
  );
  Array.from(pmRow.children).forEach((ch) => {
    if (ch.getAttribute && ch.getAttribute("data-office-role") !== "project_manager") {
      ch.remove();
    }
  });

  const extraRoles = Object.keys(roles).filter((rid) => rid !== "project_manager" && !OFFICE_DESK_ORDER.includes(rid));
  const floorOrder = OFFICE_DESK_ORDER.concat(extraRoles);
  const floorOrderSet = new Set(floorOrder);
  floorOrder.forEach((rid, idx) => {
    patchOfficeDeskCardInContainer(
      floorGrid,
      rid,
      roles[rid] || {},
      _selectedOfficeRole === rid,
      activeRole === rid && isRunning,
      idx
    );
  });
  Array.from(floorGrid.children).forEach((ch) => {
    const rid = ch.getAttribute && ch.getAttribute("data-office-role");
    if (!rid || !floorOrderSet.has(rid)) {
      ch.remove();
    }
  });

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
    const nextBudText = `${cUsed} / ${cLim} calls · ${Math.round(tUsed / 1000)}k / ${Math.round(tBud / 1000)}k est. tok (${util}%)`;
    if (bTextEl.textContent !== nextBudText) bTextEl.textContent = nextBudText;
    if (bFillEl) {
      bFillEl.style.width = `${util}%`;
      bFillEl.className = `office-budget-fill ${isHold ? "exceeded" : (isWarn ? "warning" : "")}`;
    }
    const budgetTrackEl = document.getElementById("office-budget-progress-track") || (bFillEl && bFillEl.parentElement);
    _syncOfficeProgressBar(budgetTrackEl, {
      value: util,
      min: 0,
      max: 100,
      label: "Sprint budget utilization",
      valueText: nextBudText,
    });
    if (bPillEl) {
      const prevPillText = bPillEl.textContent;
      const nextPillText = isHold ? "HOLD (100%)" : (isWarn ? "WARN (80%+)" : "OK");
      if (prevPillText !== nextPillText) bPillEl.textContent = nextPillText;
      const nextPillCls = `office-budget-pill ${isHold ? "exceeded" : (isWarn ? "warning" : "")}`;
      if (bPillEl.className !== nextPillCls) bPillEl.className = nextPillCls;
      _syncOfficeStatusBanner(bPillEl, {
        isError: isHold,
        announce: isHold && prevPillText !== nextPillText,
        message: `Sprint budget hold reached: ${nextBudText}`,
      });
    }
  }
  renderOfficeControlPanes({
    tickets: state.tickets || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.tickets) || {},
    routines: (state.office_control || {}).routines || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.routines),
    para_memory: (state.office_control || {}).para || (state.office_control || {}).para_memory || (_lastOfficeControlSnapshot && _lastOfficeControlSnapshot.para_memory),
  });

  renderOfficeRoleInspector(state);

  const handoff = state.current_handoff || null;
  const handoffKey = handoff
    ? `${handoff.from_role || ""}|${handoff.to_role || ""}|${handoff.performative || ""}|${String(handoff.label || "").slice(0, 64)}`
    : "";
  const layoutKey = floorOrder.join(",");
  if (opts.forceWires || handoffKey !== _lastOfficeWireHandoffKey || layoutKey !== _lastOfficeWireLayoutKey) {
    _lastOfficeWireHandoffKey = handoffKey;
    _lastOfficeWireLayoutKey = layoutKey;
    renderOfficeWires(handoff, { force: Boolean(opts.forceWires) });
  }
}

export function stopOfficePolling() {
  _activeOfficeSubscription = null;
  _officeFallbackPoller.stop();
}

export function triggerOfficeResync(runId = "") {
  if (_officeResyncInFlight) return;
  _officeResyncInFlight = true;
  fetchOfficeStatusOnce(runId || _activeOfficeRunId, "", false).finally(() => {
    _officeResyncInFlight = false;
  });
}

export function handleOfficePollingError(errInfo, runId = "", taskId = "") {
  const sub = _activeOfficeSubscription;
  _activeOfficeSubscription = null;
  _activeOfficeRunId = "";
  if (btnRunTeam) btnRunTeam.disabled = false;

  const errMsg = errInfo && errInfo.status === 404
    ? "Virtual Office sprint status was not found (the local bridge may have restarted)."
    : errInfo && errInfo.status === 403
      ? "Bridge rejected Virtual Office status polling (HTTP 403). Check your local session token or origin."
      : ((errInfo && errInfo.message) || "Lost connection to the local HUGUR bridge during the sprint.");

  if (teamActivityFeed) {
    renderPanelErrorState(teamActivityFeed, {
      message: errMsg,
      onRetry: () => fetchOfficeStatusOnce(runId, taskId, false),
      panelKey: "team-status",
    });
  }
  if (sub && typeof sub.onComplete === "function") {
    sub.onComplete({ status: "FAILED", error: errMsg });
  } else if (typeof showToast === "function") {
    showToast(errMsg, "error");
  }
}

export async function fetchOfficeStatusOnce(runId = "", taskId = "", fromPoll = false, opts = {}) {
  let url = "/api/team/status";
  if (runId) url += `?run_id=${encodeURIComponent(runId)}`;
  else if (taskId) url += `?task_id=${encodeURIComponent(taskId)}`;
  const res = await fetchBridgeJson(url, { timeoutMs: 6000 });
  if (!res.ok || !res.data || !res.data.success) {
    return null;
  }
  const data = res.data;
  if (data.office_control) {
    _lastOfficeControlSnapshot = { ...(data.office_control || {}), budget: data.budget || (data.office_control || {}).budget };
  }
  if (!fromPoll) {
    applyOfficeStatusSnapshot(data, { fromFullFetch: true, silentRender: Boolean(opts.silentRender) });
    if (data.run_id && data.status === "RUNNING") {
      _activeOfficeRunId = data.run_id;
      ensureOfficePolling(data.run_id, "");
    }
  }
  return data;
}

export function mergeOfficeDeltaIntoState(delta) {
  const runId = delta.run_id || "";
  const incomingSeq = Number(delta.seq || 0);
  const sameRun = Boolean(_lastOfficeState && (!runId || !_lastOfficeState.run_id || _lastOfficeState.run_id === runId));

  if (sameRun && incomingSeq > 0 && _lastOfficeSeq > 0) {
    if (incomingSeq <= _lastOfficeSeq) {
      return { ignored: true, state: _lastOfficeState, hasNewMessages: false };
    }
    if (incomingSeq > _lastOfficeSeq + 1) {
      triggerOfficeResync(runId);
    }
  } else if (!sameRun && runId && incomingSeq > 1) {
    triggerOfficeResync(runId);
  }

  const base = sameRun && _lastOfficeState
    ? _lastOfficeState
    : {
        run_id: runId,
        status: delta.status || "RUNNING",
        overall_progress_pct: Number(delta.overall_progress_pct || 0),
        active_role: delta.active_role || "project_manager",
        current_handoff: null,
        execution_policy: (_lastOfficeState && _lastOfficeState.execution_policy) || {},
        roles: {},
        tickets: (_lastOfficeState && _lastOfficeState.tickets) || {},
        budget: (_lastOfficeState && _lastOfficeState.budget) || {},
        office_control: (_lastOfficeState && _lastOfficeState.office_control) || _lastOfficeControlSnapshot || {},
        messages: [],
      };

  const merged = { ...base };
  const scalarKeys = [
    "run_id",
    "seq",
    "status",
    "overall_progress_pct",
    "active_role",
    "current_handoff",
    "execution_policy",
    "task",
    "cowork_task_id",
    "error",
    "updated_at",
    "tickets",
    "budget",
    "office_control",
    "plan",
    "specialist_assets",
    "code_updates",
    "qa_verdict",
    "explorer_findings",
    "citations",
    "critical_files",
    "debug_report",
  ];
  scalarKeys.forEach((k) => {
    if (Object.prototype.hasOwnProperty.call(delta, k)) {
      merged[k] = delta[k];
    }
  });

  const roleUpdates = (delta.roles_patch && typeof delta.roles_patch === "object")
    ? delta.roles_patch
    : ((delta.roles && typeof delta.roles === "object") ? delta.roles : null);
  if (roleUpdates) {
    merged.roles = { ...(base.roles || {}) };
    Object.keys(roleUpdates).forEach((rid) => {
      merged.roles[rid] = roleUpdates[rid];
    });
  }

  let hasNewMessages = false;
  if (Array.isArray(delta.messages_append) && delta.messages_append.length > 0) {
    const existingMsgs = Array.isArray(base.messages) ? base.messages.slice() : [];
    const seen = new Set(existingMsgs.map((m) => (m && m.id !== undefined ? `id:${m.id}` : JSON.stringify(m))));
    delta.messages_append.forEach((m) => {
      const key = m && m.id !== undefined ? `id:${m.id}` : JSON.stringify(m);
      if (!seen.has(key)) {
        seen.add(key);
        existingMsgs.push(m);
        hasNewMessages = true;
      }
    });
    merged.messages = existingMsgs.length > 200 ? existingMsgs.slice(-200) : existingMsgs;
  } else if (Array.isArray(delta.messages) && delta.messages.length > 0) {
    merged.messages = delta.messages;
    hasNewMessages = true;
  }

  if (delta.revisions && typeof delta.revisions === "object") {
    _lastOfficeRevisions = { ..._lastOfficeRevisions, ...delta.revisions };
    merged.revisions = { ..._lastOfficeRevisions };
  }

  if (runId) { /* runId tracked via uiState._activeOfficeRunId */ }
  if (incomingSeq > 0) _lastOfficeSeq = incomingSeq;
  return { ignored: false, state: merged, hasNewMessages };
}

export function updateCurrentDeliverablesFromSnap(snap) {
  if (!snap || typeof snap !== "object") return;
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
}

export function applyOfficeStatusSnapshot(snap, opts = {}) {
  if (!snap || typeof snap !== "object") return;
  let merged = snap;
  let hasNewMessages;

  if (snap.delta === true) {
    const res = mergeOfficeDeltaIntoState(snap);
    if (res.ignored) return;
    merged = res.state;
    hasNewMessages = res.hasNewMessages;
  } else {
    merged = snap;
    if (snap.run_id) { /* run_id tracked via uiState._activeOfficeRunId */ }
    if (typeof snap.seq === "number") _lastOfficeSeq = snap.seq;
    if (snap.revisions && typeof snap.revisions === "object") {
      _lastOfficeRevisions = { ..._lastOfficeRevisions, ...snap.revisions };
    }
    hasNewMessages = Array.isArray(snap.messages) && snap.messages.length > 0;
  }

  _lastOfficeState = merged;
  if (merged.office_control) {
    _lastOfficeControlSnapshot = { ...(merged.office_control || {}), budget: merged.budget || (merged.office_control || {}).budget };
  }

  updateCurrentDeliverablesFromSnap(merged);

  if (!opts.silentRender) {
    scheduleVirtualOfficeRender({ messages: hasNewMessages });
  }

  const st = String(merged.status || "").toUpperCase();
  if (st === "RUNNING" && merged.run_id && !_activeOfficeSubscription) {
    _activeOfficeRunId = merged.run_id;
    ensureOfficePolling(merged.run_id, "");
  } else if (st === "COMPLETED" || st === "FAILED" || st === "CANCELLED") {
    const sub = _activeOfficeSubscription;
    const expectedRunId = sub ? (sub.runId || (sub.taskId ? `cowork_${sub.taskId}` : "")) : "";
    if (!expectedRunId || !merged.run_id || merged.run_id === expectedRunId) {
      _activeOfficeSubscription = null;
      _officeFallbackPoller.stop();
      _activeOfficeRunId = "";
      if (btnRunTeam) btnRunTeam.disabled = false;

      const finishLifecycle = (finalSnap) => {
        updateCurrentDeliverablesFromSnap(finalSnap);
        if (st === "COMPLETED") {
          if (typeof renderDeliverableTab === "function") renderDeliverableTab("plan");
          if (activeProjectPath && typeof loadProjectFiles === "function") loadProjectFiles(activeProjectPath);
        }
        if (typeof loadCoworkData === "function") loadCoworkData();
        if (sub && typeof sub.onComplete === "function") {
          sub.onComplete(finalSnap);
        }
      };

      const needsFullDeliverables = (
        st === "COMPLETED" &&
        snap.delta === true &&
        !opts.fromFullFetch &&
        merged.run_id &&
        !merged.plan &&
        !merged.qa_verdict &&
        !(merged.code_updates && Object.keys(merged.code_updates).length > 0) &&
        typeof fetch === "function"
      );
      if (needsFullDeliverables) {
        fetchOfficeStatusOnce(merged.run_id, "", false, { silentRender: !isVirtualOfficeVisible() })
          .then((fullSnap) => finishLifecycle(fullSnap || merged))
          .catch(() => finishLifecycle(merged));
      } else {
        finishLifecycle(merged);
      }
    }
  }
}

export function ensureOfficePolling(runId = "", taskId = "", onComplete = null) {
  _officeFallbackPoller.stop();
  _activeOfficeSubscription = { runId, taskId, onComplete };
  if (!_sseConnected && !isAppWindowHidden()) {
    _officeFallbackPoller.start();
  }
}

export async function startAsyncOfficeAction(endpoint, payload, opts = {}) {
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
          if (deliverablesTabController) {
            deliverablesTabController.sync(opts.deliverableTab);
          } else {
            delivTabBtns.forEach(b => b.classList.toggle("active", b.dataset.tab === opts.deliverableTab));
          }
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

export async function startAsyncTeamSprint({ task, project_dir = "", runbook = "auto", model = "", cowork_task_id = "" }) {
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

export async function loadTeamRoster() {
  const res = await fetchBridgeJson("/api/team/roster");
  if (res.ok && res.data && res.data.success) {
    teamRosterData = res.data.roster;
    BridgeConnectionStore.clearFailedPanel("team-roster");
    if (typeof syncOfficeRosterSelectors === "function") {
      syncOfficeRosterSelectors(res.data.org_chart || res.data.roster);
    }
    renderTeamRoster(res.data.roster, res.data.available_models);
    return;
  }
  console.error("Failed to load team roster:", res.message || res.status);
  if (teamRosterCards) {
    renderPanelErrorState(teamRosterCards, {
      message: formatPanelErrorMessage("the team roster", res),
      onRetry: loadTeamRoster,
      panelKey: "team-roster",
    });
  }
}

export function buildGroupedModelOptionsHtml(selectedValue = "", includeWorkstationDefault = false, localList = null) {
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

  (storeCloudProviders || []).forEach((prov) => {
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

  const customList = storeConfiguredCloudModels || [];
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

export function renderTeamRoster(roster, rosterAvailableModels) {
  setLastTeamRosterState({ roster, availableModels: rosterAvailableModels });
  if (Array.isArray(roster)) {
    updateTeamRosterHeadingCount(roster.length);
  }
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

    const modelOptions = buildGroupedModelOptionsHtml(member.current_model, false, rosterAvailableModels);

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

export function renderTeamMessages(messages) {
  if (!teamActivityFeed) return;
  if (!messages || messages.length === 0) {
    _renderedFipaRunId = (_lastOfficeState && _lastOfficeState.run_id) || "";
    _renderedFipaMsgIds.clear();
    teamActivityFeed.innerHTML = `<div class="text-muted feed-placeholder">Sprint completed without agent activity log.</div>`;
    return;
  }

  const runId = (_lastOfficeState && _lastOfficeState.run_id) || "";
  const firstMsg = messages[0];
  const firstKey = firstMsg && firstMsg.id !== undefined ? `id:${firstMsg.id}` : `idx:0:${firstMsg && firstMsg.sender}:${firstMsg && firstMsg.timestamp}`;
  const firstDomCard = teamActivityFeed.querySelector(".fipa-msg-card[data-msg-id]");
  const needsReset = (
    (runId && _renderedFipaRunId && runId !== _renderedFipaRunId) ||
    (firstDomCard && firstDomCard.getAttribute("data-msg-id") !== firstKey)
  );
  if (needsReset) {
    teamActivityFeed.innerHTML = "";
    _renderedFipaMsgIds.clear();
  }
  _renderedFipaRunId = runId;

  const placeholder = teamActivityFeed.querySelector(".feed-placeholder");
  if (placeholder) placeholder.remove();

  const frag = document.createDocumentFragment();
  let appendedCount = 0;
  messages.forEach((msg, idx) => {
    const key = msg && msg.id !== undefined ? `id:${msg.id}` : `idx:${idx}:${msg && msg.sender}:${msg && msg.timestamp}`;
    if (_renderedFipaMsgIds.has(key)) return;
    _renderedFipaMsgIds.add(key);
    const card = document.createElement("div");
    const rawPerf = String(msg.performative || "INFORM").trim().toUpperCase() || "INFORM";
    const perf = rawPerf.toLowerCase();
    const perfLabel = formatPerformativeLabel(rawPerf);
    card.className = `fipa-msg-card ${perf}`;
    card.setAttribute("data-msg-id", key);
    card.innerHTML = `
      <div class="fipa-header">
        <span class="fipa-badge" data-performative="${escapeHtml(rawPerf)}" title="Protocol action: ${escapeHtml(rawPerf)}">${escapeHtml(perfLabel)}</span>
        <span class="fipa-agents"><strong>${escapeHtml(msg.sender)}</strong> &rarr; <strong>${escapeHtml(msg.recipient)}</strong></span>
      </div>
      <div class="fipa-body">${escapeHtml(msg.content)}</div>
    `;
    frag.appendChild(card);
    appendedCount += 1;
  });

  if (appendedCount > 0) {
    teamActivityFeed.appendChild(frag);
    teamActivityFeed.scrollTop = teamActivityFeed.scrollHeight;
  }
}

export function renderDeliverableTab(tab) {
  if (tab === "plan") {
    let html = renderScrollableCodeRegion(
      escapeHtml(currentDeliverables.plan || "No task plan generated yet."),
      { label: "Task plan deliverable" }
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

// Cross-module state setters
export function __set__activeOfficeRunId(next) {
  _activeOfficeRunId = next;
  return _activeOfficeRunId;
}
export function __set__activeOfficeSubscription(next) {
  _activeOfficeSubscription = next;
  return _activeOfficeSubscription;
}
export function __set__lastOfficeControlSnapshot(next) {
  _lastOfficeControlSnapshot = next;
  return _lastOfficeControlSnapshot;
}
export function __set__lastOfficeState(next) {
  _lastOfficeState = next;
  return _lastOfficeState;
}
export function __set__officeAutoFollow(next) {
  _officeAutoFollow = next;
  return _officeAutoFollow;
}
export function __set__officeRenderDirty(next) {
  _officeRenderDirty = next;
  return _officeRenderDirty;
}
export function __set__selectedOfficeRole(next) {
  _selectedOfficeRole = next;
  return _selectedOfficeRole;
}
export function __set_currentDeliverables(next) {
  currentDeliverables = next;
  return currentDeliverables;
}
export function __set_teamRosterData(next) {
  teamRosterData = next;
  return teamRosterData;
}
// Thin domain facade re-exports for backward compatibility
export { _scanExternalWorkspaceSkills, syncDynamicMcpPromptsToSlashCommands, setupSkills, ECC_SKILLS_PAGE_SIZE, AGENCY_DIRECTORY_PAGE_SIZE, createCatalogPaginationController, renderCatalogPaginationControls, initEccSkillDetailDrawer, closeEccSkillDetailDrawer, openEccSkillDetailDrawer, renderEccSkillCategoryOptions, renderEccSkillsLibrary, _getSkillsCacheKey, _renderSkillsPayload, invalidateSkillsCache, loadSkills, renderAgencyDivisionOptions, patchAgencyDirectoryCard, createAgencyDirectoryCard, renderAgencyDirectory, __set__scanExternalWorkspaceSkills } from "./skills_library.js";
export { registerMcpRegistryHooks, assertMcpRegistryHooksRegistered, MCP_PRESETS, _formatStarCount, renderMcpVerifiedRegistry, loadMcpVerifiedRegistry, _mcpVaultStorageMeta, _mcpSecretModalState, __set__mcpSecretModalState, getMcpVaultStoragePhrase, updateMcpVaultStorageCopy, sanitizeMcpVaultRef, analyzeMcpJsonInsertionPoint, insertMcpVaultPlaceholder, _resetMcpSecretModalToVaultDefaults, closeMcpSecretModal, MCP_VAULT_PLACEHOLDER_RE, MCP_SECRET_KEY_RE, MCP_SECRET_VALUE_RE, detectPlaintextSecretsInMcpJson, renderMcpJsonErrorBar, parseMcpEditorConfigForMerge, isMcpEditorDirty, showMcpSyncBanner, hideMcpSyncBanner, lintMcpJsonEditor } from "./mcp_registry.js";
export { registerMcpStudioHooks, assertMcpStudioHooksRegistered, _mcpExpandedToolKeys, _mcpSelectedServerName, _mcpStudioLiveTools, _mcpStudioProbeCache, _mcpStudioServers, mcpInstalledNamesSet, _mcpServerErrors, _mcpLastValidJsonSnapshot, _mcpVaultRefsSet, getInspectorServerList, wireMcpPolicyToggles, renderMcpInspector, loadMcpServers, connectMcpServer, setupMcpForm, __set__mcpExpandedToolKeys, __set__mcpSelectedServerName, __set__mcpStudioLiveTools, __set__mcpStudioProbeCache, __set__mcpStudioServers } from "./mcp_studio.js";
export { registerSkillDistillationHooks, assertSkillDistillationHooksRegistered, PLUGIN_PRESETS, setupPluginForm, initSkillDistillModal, openSkillDistillModal, renderSkillsList } from "./skill_distillation.js";
export { setupFineTuneLab } from "../models/fine_tune_lab.js";
