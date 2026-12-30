// HUGUR Studio ES Module: office/virtual_office.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// ============================================================================
// Virtual Software Development Office Controller (Live Desks, Batons & Thoughts)
// ============================================================================
let _activeOfficeRunId = "";
let _lastOfficeState = null;
let _selectedOfficeRole = "project_manager";
let _pendingRemoveOfficeRole = null;
let _officeAutoFollow = true;
let _lastOfficeRunId = "";
let _lastOfficeSeq = 0;
let _lastOfficeRevisions = { tickets: 0, budget: 0, office_control: 0, deliverables: 0 };
let _officeRenderDirty = false;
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
      _pendingRemoveOfficeRole = null;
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
          title: String(orgMeta.title || rid.replace(/[_\-]+/g, " ")),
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

  if (runId) _lastOfficeRunId = runId;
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
  let hasNewMessages = false;

  if (snap.delta === true) {
    const res = mergeOfficeDeltaIntoState(snap);
    if (res.ignored) return;
    merged = res.state;
    hasNewMessages = res.hasNewMessages;
  } else {
    merged = snap;
    if (snap.run_id) _lastOfficeRunId = snap.run_id;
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

export function renderTeamRoster(roster, availableModels) {
  window.__lastTeamRosterState = { roster, availableModels };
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

export const PLUGIN_PRESETS = {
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
    grid.innerHTML = `<div class="text-muted p-3">No matching ECC skills found.</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  shown.forEach((sk) => {
    const sid = String(sk.id || sk.slug || "");
    const isEnabled = sk.enabled !== false;
    const isSelected = Boolean(_activeEccDrawerSkillId && sid === _activeEccDrawerSkillId);
    const card = document.createElement("article");
    card.className = `skill-card ecc-skill-card ${isEnabled ? "active" : "disabled-skill"}${isSelected ? " selected" : ""}`;
    card.setAttribute("data-ecc-skill-id", sid);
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
        <button type="button" class="btn-ecc-view-details">View Details</button>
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
      searchEl.addEventListener("input", () => {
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
      if (typeof _catalogPagination !== "undefined" && _catalogPagination && _catalogPagination.agency) {
        _catalogPagination.agency.reset();
      }
      renderAgencyDirectory();
    });
  }
  const searchEl = document.getElementById("agency-search-input");
  if (searchEl && !searchEl._wired) {
    searchEl._wired = true;
    searchEl.addEventListener("input", () => {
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

let mcpVerifiedCatalog = [];
let mcpInstalledNamesSet = new Set();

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

let _mcpStudioServers = [];
let _mcpStudioLiveTools = [];
let _mcpStudioProbeCache = {};
let _mcpServerErrors = {};
let _mcpLastValidJsonSnapshot = "";
let _mcpSelectedServerName = "";
let _mcpExpandedToolKeys = new Set();
let _mcpDetectedSecrets = [];
let _mcpVaultRefsSet = new Set();
let _mcpVaultStorageMeta = {
  storage_mode: "local_file_permissions",
  storage_summary: "Stored locally with owner-only file permissions. Never written into mcp.json.",
};
let _mcpSecretModalState = {
  mode: "vault",
  registryItem: null,
  hasExistingRef: false,
  selectionStart: 0,
  selectionEnd: 0,
  placement: "cursor",
  canInsert: true,
  previousFocus: null,
};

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

function _resetMcpSecretModalToVaultDefaults() {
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

function closeMcpSecretModal(options = {}) {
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
      typeof _modalA11yController !== "undefined" &&
      _modalA11yController &&
      typeof _modalA11yController.closeModalSync === "function"
    ) {
      // closeMcpSecretModal handles focus restoration itself (including after registry re-renders).
      _modalA11yController.closeModalSync(modal, { skipRestoreFocus: true });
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
        try { targetFocus.focus(); } catch {}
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
  let parsed = null;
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
  let parsed = null;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    _mcpDetectedSecrets = [];
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "INVALID JSON";
      mcpJsonStatusBadge.className = "mcp-status-badge invalid";
    }
    renderMcpJsonErrorBar(`JSON syntax error: ${err.message}`, { showRestore: true });
    if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
    return { valid: false, parsed: null, secrets: [] };
  }

  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || !parsed.mcpServers || typeof parsed.mcpServers !== "object" || Array.isArray(parsed.mcpServers)) {
    _mcpDetectedSecrets = [];
    if (mcpJsonStatusBadge) {
      mcpJsonStatusBadge.textContent = "INVALID SCHEMA";
      mcpJsonStatusBadge.className = "mcp-status-badge invalid";
    }
    renderMcpJsonErrorBar('Root must be a JSON object containing an "mcpServers" object.', { showRestore: true });
    if (mcpSecretWarningBanner) mcpSecretWarningBanner.classList.add("hidden");
    return { valid: false, parsed: null, secrets: [] };
  }

  const secrets = detectPlaintextSecretsInMcpJson(parsed);
  _mcpDetectedSecrets = secrets;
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

export function getInspectorServerList() {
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

export function wireMcpPolicyToggles(containerEl, selectedSrv) {
  if (!containerEl || !selectedSrv) return;
  const switches = containerEl.querySelectorAll('button[role="switch"][data-flag]');
  switches.forEach((switchBtn) => {
    switchBtn.addEventListener("click", () => {
      const flag = switchBtn.getAttribute("data-flag");
      if (!flag) return;
      const currentVal = switchBtn.getAttribute("aria-checked") === "true";
      if (typeof TrustStateStore !== "undefined" && typeof TrustStateStore.toggleMcpPolicy === "function") {
        TrustStateStore.toggleMcpPolicy(selectedSrv.name, { [flag]: !currentVal });
      }
    });
  });
}

export function renderMcpInspector() {
  if (!mcpInspectorServerStrip || !mcpInspectorToolsList) return;

  // Capture focus inside wiped containers before DOM updates (WCAG 2.2 SC 2.4.3)
  const prevActiveEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadStripFocus = Boolean(
    prevActiveEl &&
    typeof mcpInspectorServerStrip.contains === "function" &&
    mcpInspectorServerStrip.contains(prevActiveEl)
  );
  const hadToolsFocus = Boolean(
    !hadStripFocus &&
    prevActiveEl &&
    typeof mcpInspectorToolsList.contains === "function" &&
    mcpInspectorToolsList.contains(prevActiveEl)
  );
  const focusedServerName = hadStripFocus && prevActiveEl && prevActiveEl.dataset
    ? (prevActiveEl.dataset.server || "")
    : "";
  const focusedToolKey = hadToolsFocus && prevActiveEl && prevActiveEl.dataset
    ? (prevActiveEl.dataset.toolKey || "")
    : "";
  const focusedToolSwitch = Boolean(
    hadToolsFocus &&
    prevActiveEl &&
    ((prevActiveEl.classList &&
      typeof prevActiveEl.classList.contains === "function" &&
      prevActiveEl.classList.contains("mcp-tool-switch")) ||
      (typeof prevActiveEl.matches === "function" &&
        prevActiveEl.matches(".mcp-tool-switch")))
  );

  const servers = getInspectorServerList();
  const serverErrors = (typeof _mcpServerErrors !== "undefined" && _mcpServerErrors) ? _mcpServerErrors : {};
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

  // Render server selector pills and toggle tablist/tabpanel ARIA roles
  mcpInspectorServerStrip.innerHTML = "";
  let activeTabId = "";
  if (servers.length === 0) {
    if (typeof mcpInspectorServerStrip.removeAttribute === "function") {
      mcpInspectorServerStrip.removeAttribute("role");
      mcpInspectorServerStrip.removeAttribute("aria-label");
    }
    if (typeof mcpInspectorToolsList.removeAttribute === "function") {
      mcpInspectorToolsList.removeAttribute("role");
      mcpInspectorToolsList.removeAttribute("aria-labelledby");
    }
    mcpInspectorServerStrip.innerHTML = `<div class="mcp-inspector-empty-inline">No MCP servers configured. Pick a preset or edit mcp.json.</div>`;
  } else {
    mcpInspectorServerStrip.setAttribute("role", "tablist");
    mcpInspectorServerStrip.setAttribute("aria-label", "Configured MCP Servers");
    servers.forEach((srv, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isSelected = srv.name === _mcpSelectedServerName;
      const tabId = `mcp-server-tab-${idx}`;
      if (isSelected) {
        activeTabId = tabId;
      }
      btn.id = tabId;
      btn.className = `mcp-server-pill ${isSelected ? "selected" : ""}`;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", isSelected ? "true" : "false");
      btn.setAttribute("aria-controls", "mcp-inspector-tools-list");
      btn.setAttribute("tabindex", isSelected ? "0" : "-1");
      btn.dataset.server = srv.name;

      const probe = _mcpStudioProbeCache[srv.name];
      const srvErr = serverErrors[srv.name];
      let badgeCls = "mcp-server-pill-badge";
      let badgeTxt = srv.enabled === false ? "DISABLED" : "OFFLINE";
      if (srv.live_connected) {
        badgeCls += " live";
        badgeTxt = `LIVE · ${Number(srv.tools_count || 0)} tools`;
      } else if (srvErr && srvErr.message) {
        badgeCls += " error";
        badgeTxt = srvErr.source === "probe" ? "PROBE ERR" : "ERROR";
      } else if (probe && probe.ok) {
        badgeCls += " probed";
        badgeTxt = `PROBED · ${Number(probe.tools_count || 0)} tools`;
      } else if (probe && !probe.ok) {
        badgeCls += " error";
        badgeTxt = "PROBE ERR";
      }

      btn.innerHTML = `<span>${escapeHtml(srv.name)}</span><span class="${badgeCls}">${escapeHtml(badgeTxt)}</span>`;
      btn.addEventListener("click", () => {
        _mcpSelectedServerName = srv.name;
        if (
          typeof document !== "undefined" &&
          document.activeElement &&
          typeof mcpInspectorServerStrip.contains === "function" &&
          mcpInspectorServerStrip.contains(document.activeElement) &&
          typeof btn.focus === "function"
        ) {
          btn.focus();
        }
        renderMcpInspector();
      });
      mcpInspectorServerStrip.appendChild(btn);
    });

    if (
      typeof window !== "undefined" &&
      window.HugurKeyboardMenu &&
      typeof window.HugurKeyboardMenu.createRovingTablistController === "function"
    ) {
      if (!mcpInspectorServerStrip._rovingTablistController) {
        mcpInspectorServerStrip._rovingTablistController =
          window.HugurKeyboardMenu.createRovingTablistController({
            tablist: mcpInspectorServerStrip,
            tabSelector: '.mcp-server-pill[role="tab"]',
            onSelectTab: (tabEl) => {
              const nextServer = tabEl && tabEl.dataset ? tabEl.dataset.server : "";
              if (nextServer) {
                _mcpSelectedServerName = nextServer;
                renderMcpInspector();
              }
            },
          });
      } else {
        mcpInspectorServerStrip._rovingTablistController.sync();
      }
    }

    mcpInspectorToolsList.setAttribute("role", "tabpanel");
    if (activeTabId) {
      mcpInspectorToolsList.setAttribute("aria-labelledby", activeTabId);
    } else if (typeof mcpInspectorToolsList.removeAttribute === "function") {
      mcpInspectorToolsList.removeAttribute("aria-labelledby");
    }
  }

  // Resolve discovered tools for selected server before applying search filter
  const selectedSrv = servers.find((s) => s.name === _mcpSelectedServerName) || null;
  let allServerTools = [];
  if (_mcpSelectedServerName) {
    const liveToolsForSrv = (_mcpStudioLiveTools || []).filter((t) => t.server === _mcpSelectedServerName);
    if (liveToolsForSrv.length > 0) {
      allServerTools = liveToolsForSrv;
    } else if (_mcpStudioProbeCache[_mcpSelectedServerName] && Array.isArray(_mcpStudioProbeCache[_mcpSelectedServerName].tools)) {
      allServerTools = _mcpStudioProbeCache[_mcpSelectedServerName].tools;
    }
  }
  const srvExcludedSet = new Set(
    Array.isArray(selectedSrv?.excluded_tools) ? selectedSrv.excluded_tools.map((x) => String(x).trim()) : []
  );
  const srvAllowedSet = new Set(
    Array.isArray(selectedSrv?.allowed_tools) ? selectedSrv.allowed_tools.map((x) => String(x).trim()).filter(Boolean) : []
  );
  const isToolEnabledForSrv = (toolItem) => {
    if (typeof toolItem.enabled === "boolean") return toolItem.enabled;
    const tName = String(toolItem.tool || "");
    if (srvExcludedSet.has(tName)) return false;
    if (srvAllowedSet.size > 0 && !srvAllowedSet.has(tName)) return false;
    const riskRaw = String(toolItem.risk || "READ").toUpperCase();
    if (selectedSrv && selectedSrv.read_only && riskRaw !== "READ" && riskRaw !== "READ_ONLY") {
      return false;
    }
    return true;
  };
  const totalDiscoveredTools = allServerTools.length;
  const enabledToolsCount = allServerTools.filter(isToolEnabledForSrv).length;

  // Render selected server bar
  if (mcpInspectorServerBar && mcpInspectorServerBadges) {
    if (!selectedSrv) {
      mcpInspectorServerBar.classList.add("hidden");
    } else {
      mcpInspectorServerBar.classList.remove("hidden");
      const isSaved = _mcpStudioServers.some((s) => s.name === selectedSrv.name);
      const transLabel = (selectedSrv.transport === "sse" || selectedSrv.transport === "http" || selectedSrv.transport === "streamable_http") ? "HTTP/SSE" : "STDIO";
      const isEnabled = selectedSrv.enabled !== false;
      const isReadOnly = !!selectedSrv.read_only;
      const isLockdown = !!selectedSrv.lockdown_mode;
      const policyControlsHtml = isSaved
        ? `
          <div class="mcp-policy-toggle-label enable-toggle${isEnabled ? " is-active" : ""}" title="Enable or disable this MCP server">
            <span>Enabled</span>
            <button type="button" role="switch" aria-checked="${String(isEnabled)}" aria-label="Enable ${escapeHtml(selectedSrv.name)}" class="sd-switch mcp-policy-toggle-input mcp-toggle-input" data-name="${escapeHtml(selectedSrv.name)}" data-server="${escapeHtml(selectedSrv.name)}" data-flag="enabled"><span class="sd-switch-knob"></span></button>
          </div>
          <div class="mcp-policy-toggle-label readonly-toggle${isReadOnly ? " is-active" : ""}" title="Restrict this MCP server to read-only operations">
            <span>Read-Only</span>
            <button type="button" role="switch" aria-checked="${String(isReadOnly)}" aria-label="Read-Only ${escapeHtml(selectedSrv.name)}" class="sd-switch mcp-policy-toggle-input mcp-readonly-toggle" data-name="${escapeHtml(selectedSrv.name)}" data-server="${escapeHtml(selectedSrv.name)}" data-flag="read_only"><span class="sd-switch-knob"></span></button>
          </div>
          <div class="mcp-policy-toggle-label lockdown-toggle${isLockdown ? " is-active" : ""}" title="Enable strict lockdown mode for this MCP server">
            <span>Lockdown</span>
            <button type="button" role="switch" aria-checked="${String(isLockdown)}" aria-label="Lockdown ${escapeHtml(selectedSrv.name)}" class="sd-switch mcp-policy-toggle-input mcp-lockdown-toggle" data-name="${escapeHtml(selectedSrv.name)}" data-server="${escapeHtml(selectedSrv.name)}" data-flag="lockdown_mode"><span class="sd-switch-knob"></span></button>
          </div>
        `
        : [
            selectedSrv.read_only ? `<span class="mcp-policy-pill readonly">READ-ONLY</span>` : "",
            selectedSrv.lockdown_mode ? `<span class="mcp-policy-pill lockdown">LOCKDOWN</span>` : "",
          ].filter(Boolean).join(" ");
      const toolsCounterHtml = totalDiscoveredTools > 0
        ? `<span class="mcp-tools-enabled-counter" id="mcp-inspector-tools-counter" role="status" aria-live="polite" aria-atomic="true">${enabledToolsCount} of ${totalDiscoveredTools} tools enabled</span>`
        : "";
      const badges = [
        `<span class="transport-badge">${escapeHtml(transLabel)}</span>`,
        policyControlsHtml,
        toolsCounterHtml,
        selectedSrv.has_vault_secret ? `<span class="mcp-policy-pill vault" title="${escapeHtml(_mcpVaultStorageMeta.storage_summary)}">LOCAL VAULT</span>` : "",
      ].filter(Boolean).join(" ");
      mcpInspectorServerBadges.innerHTML = badges;

      if (isSaved) {
        wireMcpPolicyToggles(mcpInspectorServerBadges, selectedSrv);
      }

      if (btnMcpInspectorConnect) {
        btnMcpInspectorConnect.disabled = !isSaved;
        btnMcpInspectorConnect.textContent = selectedSrv.live_connected ? "Refresh" : "Connect";
      }
    }
  }

  // Render tools list for selected server
  const filterQ = (mcpToolFilterInput?.value || "").trim().toLowerCase();
  let tools = allServerTools;
  if (filterQ) {
    tools = tools.filter((t) => {
      const hay = `${t.tool || ""} ${t.description || ""} ${t.toolset || ""} ${t.risk || ""}`.toLowerCase();
      return hay.includes(filterQ);
    });
  }

  mcpInspectorToolsList.innerHTML = "";
  const selectedIsSaved = Boolean(selectedSrv && _mcpStudioServers.some((s) => s.name === selectedSrv.name));
  const selectedProbe = _mcpSelectedServerName ? _mcpStudioProbeCache[_mcpSelectedServerName] : null;
  const selectedRecordedErr = _mcpSelectedServerName ? serverErrors[_mcpSelectedServerName] : null;
  const activeServerError = (selectedRecordedErr && selectedRecordedErr.message)
    ? selectedRecordedErr
    : (selectedProbe && !selectedProbe.ok && selectedProbe.error
      ? { message: selectedProbe.error, source: "probe" }
      : null);

  if (activeServerError && !filterQ && (!selectedSrv || !selectedSrv.live_connected)) {
    const errBanner = document.createElement("div");
    errBanner.className = "mcp-server-error-banner";
    errBanner.setAttribute("role", "alert");
    const errPrefix = activeServerError.source === "probe"
      ? "Probe failed for"
      : "Could not connect to";
    const retryLabel = selectedIsSaved ? "Retry Connection" : "Retry Probe";
    errBanner.innerHTML = `
      <div class="mcp-server-error-main">
        <div class="mcp-server-error-copy">
          <svg class="mcp-server-error-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path>
            <line x1="12" y1="9" x2="12" y2="13"></line>
            <line x1="12" y1="17" x2="12.01" y2="17"></line>
          </svg>
          <span class="mcp-server-error-text">${escapeHtml(errPrefix)} <strong>${escapeHtml(_mcpSelectedServerName)}</strong>: <span class="mcp-server-error-reason">${escapeHtml(activeServerError.message)}</span></span>
        </div>
        <button type="button" class="mcp-toolbar-btn mcp-retry-connect-btn">${escapeHtml(retryLabel)}</button>
      </div>
    `;
    const retryBtn = errBanner.querySelector(".mcp-retry-connect-btn");
    if (retryBtn) {
      const targetServer = _mcpSelectedServerName;
      retryBtn.addEventListener("click", () => {
        if (selectedIsSaved) {
          if (typeof connectMcpServer === "function") {
            connectMcpServer(targetServer, retryBtn);
          }
        } else if (typeof btnMcpProbeChanges !== "undefined" && btnMcpProbeChanges) {
          btnMcpProbeChanges.click();
        }
      });
    }
    mcpInspectorToolsList.appendChild(errBanner);
  }

  if (!_mcpSelectedServerName) {
    mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">Add an MCP server in <code>mcp.json</code> to inspect its tools and JSON input schemas.</div>`;
  } else if (tools.length === 0) {
    if (filterQ) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">No tools matched "<code>${escapeHtml(filterQ)}</code>" on <strong>${escapeHtml(_mcpSelectedServerName)}</strong>.</div>`;
    } else if (activeServerError && (!selectedSrv || !selectedSrv.live_connected)) {
      // Inline error banner already rendered above with direct retry action.
    } else if (selectedSrv && !selectedSrv.live_connected) {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty"><strong>${escapeHtml(_mcpSelectedServerName)}</strong> is not connected yet. Click <strong>Connect</strong>, <strong>Probe Changes</strong>, or <strong>Validate &amp; Apply</strong> to discover tools and schemas.</div>`;
    } else {
      mcpInspectorToolsList.innerHTML = `<div class="mcp-inspector-empty">No tools exposed by <strong>${escapeHtml(_mcpSelectedServerName)}</strong> under the current toolset/policy filters.</div>`;
    }
  } else {
    // Default expand first tool if none expanded for this server yet
    const serverPrefix = `${_mcpSelectedServerName}::`;
    const hasAnyExpanded = Array.from(_mcpExpandedToolKeys).some((k) => k.startsWith(serverPrefix));
    if (!hasAnyExpanded && tools[0]) {
      _mcpExpandedToolKeys.add(`${serverPrefix}${tools[0].tool}`);
    }

    tools.forEach((t, idx) => {
      const key = `${serverPrefix}${t.tool}`;
      const isExpanded = _mcpExpandedToolKeys.has(key);
      const bodyId = `mcp-tool-card-body-${idx}`;
      const riskRaw = String(t.risk || "READ").toUpperCase();
      const riskLabel = riskRaw === "READ" ? "READ_ONLY" : riskRaw;
      const riskCls = riskRaw === "DESTRUCTIVE" ? "destructive" : (riskRaw === "WRITE" ? "write" : "read");
      const isToolEnabled = isToolEnabledForSrv(t);
      const blockedByReadOnly = Boolean(
        t.blocked_by_read_only || (selectedSrv && selectedSrv.read_only && riskRaw !== "READ" && riskRaw !== "READ_ONLY")
      );
      const schemaObj = (t.input_schema && typeof t.input_schema === "object")
        ? t.input_schema
        : ((t.inputSchema && typeof t.inputSchema === "object") ? t.inputSchema : { type: "object", properties: {} });
      const schemaStr = JSON.stringify(schemaObj, null, 2);
      const toolSwitchHtml = selectedIsSaved
        ? `<button type="button" role="switch" aria-checked="${String(isToolEnabled)}" aria-label="Toggle tool ${escapeHtml(t.tool || "")}" class="sd-switch mcp-tool-switch" data-server="${escapeHtml(selectedSrv.name)}" data-tool="${escapeHtml(t.tool || "")}" ${blockedByReadOnly ? 'disabled title="Blocked by server Read-Only policy"' : `title="${isToolEnabled ? "Disable" : "Enable"} ${escapeHtml(t.tool || "")}"`}><span class="sd-switch-knob"></span></button>`
        : "";

      const card = document.createElement("div");
      card.className = `mcp-tool-card ${isExpanded ? "expanded" : ""}${isToolEnabled ? "" : " is-disabled"}`;
      if (card.dataset) {
        card.dataset.toolName = String(t.tool || "");
      }
      card.innerHTML = `
        <div class="mcp-tool-card-row">
          <button type="button" class="mcp-tool-card-header" aria-expanded="${isExpanded ? "true" : "false"}" aria-controls="${bodyId}">
            <div class="mcp-tool-name-group">
              <svg class="mcp-tool-chevron" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"></polyline></svg>
              <span class="mcp-tool-name">${escapeHtml(t.tool || "")}</span>
            </div>
            <span class="mcp-risk-badge ${riskCls}">${escapeHtml(riskLabel)}</span>
          </button>
          ${toolSwitchHtml}
        </div>
        <div id="${bodyId}" class="mcp-tool-card-body ${isExpanded ? "" : "hidden"}">
          <p class="mcp-tool-desc">${escapeHtml(t.description || "No description provided by server.")}</p>
          <div>
            <div class="mcp-schema-label">Input Schema</div>
            <pre class="mcp-schema-pre"><code>${escapeHtml(schemaStr)}</code></pre>
          </div>
        </div>
      `;
      const headerBtn = card.querySelector(".mcp-tool-card-header");
      const bodyEl = card.querySelector(".mcp-tool-card-body");
      const toolSwitchBtn = card.querySelector(".mcp-tool-switch");
      if (headerBtn) {
        if (headerBtn.dataset) {
          headerBtn.dataset.toolKey = key;
        }
        headerBtn.addEventListener("click", () => {
          const nextExpanded = !_mcpExpandedToolKeys.has(key);
          if (nextExpanded) {
            _mcpExpandedToolKeys.add(key);
          } else {
            _mcpExpandedToolKeys.delete(key);
          }
          card.classList.toggle("expanded", nextExpanded);
          headerBtn.setAttribute("aria-expanded", nextExpanded ? "true" : "false");
          if (bodyEl) {
            bodyEl.classList.toggle("hidden", !nextExpanded);
          }
        });
      }
      if (toolSwitchBtn && toolSwitchBtn.dataset) {
        toolSwitchBtn.dataset.toolKey = key;
      }
      if (toolSwitchBtn && !blockedByReadOnly && selectedSrv) {
        toolSwitchBtn.addEventListener("click", async () => {
          if (
            toolSwitchBtn.getAttribute("aria-disabled") === "true" ||
            toolSwitchBtn.getAttribute("aria-busy") === "true"
          ) {
            return;
          }
          const currentlyOn = toolSwitchBtn.getAttribute("aria-checked") === "true";
          const nextState = !currentlyOn;
          const revertSwitch = (errorMsg = "") => {
            toolSwitchBtn.setAttribute("aria-checked", String(currentlyOn));
            card.classList.toggle("is-disabled", !currentlyOn);
            if (errorMsg) {
              showToast(`Failed to update tool policy: ${errorMsg}`, "error");
            }
          };
          toolSwitchBtn.setAttribute("aria-disabled", "true");
          toolSwitchBtn.setAttribute("aria-busy", "true");
          toolSwitchBtn.setAttribute("aria-checked", String(nextState));
          card.classList.toggle("is-disabled", !nextState);
          if (typeof TrustStateStore === "undefined" || typeof TrustStateStore.toggleMcpTool !== "function") {
            revertSwitch("Trust state store is unavailable.");
            toolSwitchBtn.removeAttribute("aria-disabled");
            toolSwitchBtn.removeAttribute("aria-busy");
            return;
          }
          try {
            const updated = await TrustStateStore.toggleMcpTool(selectedSrv.name, t.tool, nextState);
            if (!updated) {
              revertSwitch();
            } else if (typeof window !== "undefined" && window.HugurA11y && typeof window.HugurA11y.announceStatus === "function") {
              const counterEl = typeof document !== "undefined" ? document.getElementById("mcp-inspector-tools-counter") : null;
              const counterText = counterEl && counterEl.textContent ? counterEl.textContent.trim() : "";
              const statusLabel = nextState ? "enabled" : "disabled";
              const toolLabel = String(t.tool || "Tool");
              const announcement = counterText
                ? `${toolLabel} ${statusLabel}. ${counterText}.`
                : `${toolLabel} ${statusLabel}.`;
              window.HugurA11y.announceStatus(announcement, { force: true });
            }
          } catch (err) {
            revertSwitch((err && err.message) || "Unexpected error.");
          } finally {
            toolSwitchBtn.removeAttribute("aria-disabled");
            toolSwitchBtn.removeAttribute("aria-busy");
          }
        });
      }
      mcpInspectorToolsList.appendChild(card);
    });
  }

  // Restore focus only if focus was inside one of the wiped containers (WCAG 2.2 SC 2.4.3)
  if (hadStripFocus && typeof mcpInspectorServerStrip.querySelectorAll === "function") {
    const pills = Array.from(mcpInspectorServerStrip.querySelectorAll('.mcp-server-pill[role="tab"]'));
    const targetPill =
      pills.find((el) => el.dataset && el.dataset.server === focusedServerName) ||
      pills.find((el) => el.getAttribute("aria-selected") === "true") ||
      pills[0] ||
      null;
    if (targetPill && typeof targetPill.focus === "function") {
      targetPill.focus();
    }
  } else if (hadToolsFocus && typeof mcpInspectorToolsList.querySelectorAll === "function") {
    let targetEl = null;
    if (focusedToolSwitch && focusedToolKey) {
      const switchBtns = Array.from(mcpInspectorToolsList.querySelectorAll(".mcp-tool-switch"));
      targetEl =
        switchBtns.find((el) => el.dataset && el.dataset.toolKey === focusedToolKey && !el.disabled) ||
        null;
    }
    if (!targetEl && focusedToolKey) {
      const toolBtns = Array.from(mcpInspectorToolsList.querySelectorAll(".mcp-tool-card-header"));
      targetEl =
        toolBtns.find((el) => el.dataset && el.dataset.toolKey === focusedToolKey) || null;
    }
    if (targetEl && typeof targetEl.focus === "function") {
      targetEl.focus();
    } else if (typeof mcpInspectorServerStrip.querySelectorAll === "function") {
      const pills = Array.from(mcpInspectorServerStrip.querySelectorAll('.mcp-server-pill[role="tab"]'));
      const activePill =
        pills.find((el) => el.getAttribute("aria-selected") === "true") || pills[0] || null;
      if (activePill && typeof activePill.focus === "function") {
        activePill.focus();
      }
    }
  }
}

export async function loadMcpServers(options = {}) {
  if (!mcpStudioSplit && !mcpJsonEditor) return;
  const forceOverwriteEditor = Boolean(
    options && typeof options === "object" && options.forceOverwriteEditor === true
  );
  const externalReason =
    options && typeof options === "object" && typeof options.reason === "string"
      ? options.reason
      : "";
  const [cfgRes, toolsRes] = await Promise.all([
    fetchBridgeJson("/api/mcp/config_json"),
    fetchBridgeJson("/api/mcp/tools?limit=100&include_disabled=1"),
  ]);
  if (cfgRes.ok && cfgRes.data && cfgRes.data.success) {
    const cfgData = cfgRes.data;
    updateMcpVaultStorageCopy(cfgData);
    const srvList = cfgData.servers || [];
    _mcpStudioServers = srvList;
    srvList.forEach((s) => {
      if (s && s.name && s.live_connected) {
        delete _mcpServerErrors[s.name];
      }
    });
    if (typeof TrustStateStore !== "undefined") {
      TrustStateStore.mcpServers = Array.isArray(srvList) ? srvList : [];
      TrustStateStore.renderMcpPolicyMatrix();
    }
    mcpInstalledNamesSet = new Set(srvList.map((s) => String(s.name || "").toLowerCase()));
    _mcpVaultRefsSet = new Set(
      (Array.isArray(cfgData.vault_refs) ? cfgData.vault_refs : [])
        .map((r) => String(r || "").trim().toLowerCase())
        .filter(Boolean)
    );
    const prevSnapshot = _mcpLastValidJsonSnapshot;
    const formattedCfg = JSON.stringify(cfgData.config || { mcpServers: {} }, null, 2);
    const currentEditorVal = mcpJsonEditor ? String(mcpJsonEditor.value || "") : "";
    const hasEditorText = Boolean(currentEditorVal.trim());
    const isDirtyDraft = Boolean(
      mcpJsonEditor &&
      hasEditorText &&
      (prevSnapshot ? currentEditorVal !== prevSnapshot : currentEditorVal !== formattedCfg)
    );
    const backendChanged = Boolean(
      prevSnapshot &&
      formattedCfg !== prevSnapshot &&
      currentEditorVal !== formattedCfg
    );
    _mcpLastValidJsonSnapshot = formattedCfg;
    if (mcpJsonEditor) {
      if (forceOverwriteEditor || !isDirtyDraft) {
        mcpJsonEditor.value = formattedCfg;
        hideMcpSyncBanner();
        lintMcpJsonEditor();
      } else {
        lintMcpJsonEditor();
        if (backendChanged) {
          showMcpSyncBanner(externalReason);
        }
      }
    }
    if (toolsRes.ok && toolsRes.data && toolsRes.data.success && Array.isArray(toolsRes.data.tools)) {
      _mcpStudioLiveTools = toolsRes.data.tools;
    }
    BridgeConnectionStore.clearFailedPanel("mcp-servers");
    renderMcpInspector();
    loadMcpVerifiedRegistry(false);
    return;
  }
  console.error("Failed to load MCP studio config:", cfgRes.message || cfgRes.status);
  if (mcpInspectorServerStrip) {
    if (typeof mcpInspectorServerStrip.removeAttribute === "function") {
      mcpInspectorServerStrip.removeAttribute("role");
      mcpInspectorServerStrip.removeAttribute("aria-label");
    }
    mcpInspectorServerStrip.innerHTML = `<div class="mcp-inspector-empty-inline mcp-bridge-offline-note">Bridge offline — unable to load MCP servers.</div>`;
  }
  if (mcpInspectorServerBar) {
    mcpInspectorServerBar.classList.add("hidden");
  }
  if (mcpInspectorSummary) {
    mcpInspectorSummary.textContent = "Bridge offline";
  }
  if (mcpInspectorToolsList) {
    if (typeof mcpInspectorToolsList.removeAttribute === "function") {
      mcpInspectorToolsList.removeAttribute("role");
      mcpInspectorToolsList.removeAttribute("aria-labelledby");
    }
    renderPanelErrorState(mcpInspectorToolsList, {
      message: formatPanelErrorMessage("MCP servers", cfgRes),
      onRetry: () => loadMcpServers(options),
      panelKey: "mcp-servers",
    });
  } else {
    BridgeConnectionStore.registerFailedPanel("mcp-servers", () => loadMcpServers(options));
  }
  const registryGrid = document.getElementById("mcp-verified-registry-grid");
  if (registryGrid && (registryGrid.querySelector(".loading-spinner") || registryGrid.children.length === 0 || String(registryGrid.textContent || "").includes("Loading"))) {
    renderPanelErrorState(registryGrid, {
      message: formatPanelErrorMessage("the verified MCP registry", cfgRes),
      onRetry: () => loadMcpVerifiedRegistry(false),
      panelKey: "mcp-registry",
    });
  }
}

export async function connectMcpServer(srvName, triggerBtn = null) {
  if (!srvName) return;
  if (btnMcpInspectorConnect) {
    btnMcpInspectorConnect.disabled = true;
    btnMcpInspectorConnect.textContent = "Connecting...";
  }
  if (triggerBtn && triggerBtn !== btnMcpInspectorConnect) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "Connecting...";
  }
  try {
    const res = await fetch(`${API_BASE}/api/mcp/connect`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: srvName, confirm: true }),
    });
    const d = await res.json();
    if (d.success) {
      delete _mcpStudioProbeCache[srvName];
      delete _mcpServerErrors[srvName];
      showToast(`"${srvName}" live (${d.live.tools_count} tools, ${d.live.resources_count} resources)`, "success");
      await loadMcpServers(true);
      syncDynamicMcpPromptsToSlashCommands();
    } else {
      const errMsg = String(d.error || "Connection failed.");
      _mcpServerErrors[srvName] = { message: errMsg, source: "connect" };
      showToast(`Failed to connect "${srvName}": ${errMsg}`, "error");
    }
  } catch (err) {
    const errMsg = String((err && err.message) || "Connection request failed.");
    _mcpServerErrors[srvName] = { message: errMsg, source: "connect" };
    showToast(`Connect error: ${errMsg}`, "error");
  } finally {
    renderMcpInspector();
  }
}

export function setupMcpForm() {
  if (!mcpJsonEditor) return;

  mcpJsonEditor.addEventListener("input", () => lintMcpJsonEditor());
  mcpJsonEditor.addEventListener("paste", () => {
    setTimeout(() => {
      const res = lintMcpJsonEditor();
      if (res.secrets && res.secrets.length > 0) {
        showToast(
          `Detected ${res.secrets.length} plaintext secret(s) in pasted mcp.json — click "Move to Local Secret Vault" to store safely.`,
          "warning",
          "Local Secret Vault"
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
      const preGuard = parseMcpEditorConfigForMerge("importing a file");
      if (!preGuard.ok || !preGuard.doc) {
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
          const guard = parseMcpEditorConfigForMerge("importing a file");
          if (!guard.ok || !guard.doc) return;
          const current = guard.doc;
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
              `Imported ${importedNames.length} server(s) from "${file.name}". Detected ${lint.secrets.length} plaintext secret(s) — click "Move to Local Secret Vault" before applying.`,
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

  const mcpSecretModal = document.getElementById("mcp-secret-modal");
  const mcpSecretForm = document.getElementById("mcp-secret-modal-form");
  const mcpSecretRefInput = document.getElementById("mcp-secret-ref-input");
  const mcpSecretValueInput = document.getElementById("mcp-secret-value-input");
  const mcpSecretPlaceholderCode = document.getElementById("mcp-secret-placeholder-code");
  const btnToggleMcpSecretVis = document.getElementById("btn-toggle-mcp-secret-visibility");
  const btnMcpPlaceCursor = document.getElementById("btn-mcp-secret-place-cursor");
  const btnMcpPlaceCopy = document.getElementById("btn-mcp-secret-place-copy");
  const mcpSecretPlacementHint = document.getElementById("mcp-secret-placement-hint");
  const mcpSecretModalError = document.getElementById("mcp-secret-modal-error");
  const btnCloseMcpSecretModal = document.getElementById("btn-close-mcp-secret-modal");
  const btnCancelMcpSecretModal = document.getElementById("btn-cancel-mcp-secret-modal");
  const btnSaveMcpSecretModal = document.getElementById("btn-save-mcp-secret-modal");

  const updateMcpSecretPlaceholderPreview = () => {
    if (!mcpSecretPlaceholderCode) return;
    const clean = sanitizeMcpVaultRef(mcpSecretRefInput?.value || "") || "github_token";
    mcpSecretPlaceholderCode.textContent = `\${VAULT:${clean}}`;
  };

  const mcpSecretPlacementGroup = document.getElementById("mcp-secret-placement-group");
  let mcpSecretPlacementRadioController = null;

  const setMcpSecretPlacement = (mode) => {
    const resolved = (mode === "cursor" && _mcpSecretModalState.canInsert) ? "cursor" : "copy";
    _mcpSecretModalState.placement = resolved;
    if (btnMcpPlaceCursor) {
      btnMcpPlaceCursor.classList.toggle("active", resolved === "cursor");
      btnMcpPlaceCursor.setAttribute("aria-checked", resolved === "cursor" ? "true" : "false");
    }
    if (btnMcpPlaceCopy) {
      btnMcpPlaceCopy.classList.toggle("active", resolved === "copy");
      btnMcpPlaceCopy.setAttribute("aria-checked", resolved === "copy" ? "true" : "false");
    }
    if (btnSaveMcpSecretModal) {
      btnSaveMcpSecretModal.textContent = resolved === "cursor" ? "Save & Insert" : "Save & Copy";
    }
    if (mcpSecretPlacementRadioController) {
      mcpSecretPlacementRadioController.sync();
    }
  };

  const showMcpSecretError = (msg) => {
    if (!mcpSecretModalError) return;
    if (msg) {
      mcpSecretModalError.textContent = msg;
      mcpSecretModalError.classList.remove("hidden");
    } else {
      mcpSecretModalError.textContent = "";
      mcpSecretModalError.classList.add("hidden");
    }
  };

  const mcpSecretReuseCheck = document.getElementById("mcp-secret-reuse-check");
  const openMcpSecretModal = () => {
    if (!mcpSecretModal) return;
    _resetMcpSecretModalToVaultDefaults();
    const selStart = mcpJsonEditor.selectionStart ?? mcpJsonEditor.value.length;
    const selEnd = mcpJsonEditor.selectionEnd ?? selStart;
    const analysis = analyzeMcpJsonInsertionPoint(mcpJsonEditor.value || "", selStart, selEnd);

    _mcpSecretModalState = {
      mode: "vault",
      registryItem: null,
      hasExistingRef: false,
      selectionStart: selStart,
      selectionEnd: selEnd,
      placement: analysis.canInsert ? "cursor" : "copy",
      canInsert: analysis.canInsert,
      previousFocus: document.activeElement,
    };

    if (mcpSecretRefInput) {
      mcpSecretRefInput.value = "";
      mcpSecretRefInput.readOnly = false;
    }
    if (mcpSecretValueInput) {
      mcpSecretValueInput.value = "";
      mcpSecretValueInput.type = "password";
      mcpSecretValueInput.disabled = false;
    }
    if (btnToggleMcpSecretVis) {
      btnToggleMcpSecretVis.setAttribute("aria-pressed", "false");
      btnToggleMcpSecretVis.setAttribute("aria-label", "Show secret value");
      btnToggleMcpSecretVis.disabled = false;
    }
    if (btnMcpPlaceCursor) {
      btnMcpPlaceCursor.textContent = analysis.label;
      btnMcpPlaceCursor.disabled = !analysis.canInsert;
    }
    if (mcpSecretPlacementHint) {
      if (analysis.reason) {
        mcpSecretPlacementHint.textContent = analysis.reason;
        mcpSecretPlacementHint.classList.remove("hidden");
      } else {
        mcpSecretPlacementHint.textContent = "";
        mcpSecretPlacementHint.classList.add("hidden");
      }
    }
    showMcpSecretError("");
    updateMcpSecretPlaceholderPreview();
    updateMcpVaultStorageCopy();
    setMcpSecretPlacement(analysis.canInsert ? "cursor" : "copy");

    mcpSecretModal.classList.remove("hidden");
    setTimeout(() => {
      if (mcpSecretRefInput && !mcpSecretModal.classList.contains("hidden")) {
        mcpSecretRefInput.focus();
      }
    }, 10);
  };

  if (mcpSecretReuseCheck) {
    mcpSecretReuseCheck.addEventListener("change", () => {
      if (_mcpSecretModalState.mode !== "registry") return;
      const reuse = !!mcpSecretReuseCheck.checked;
      showMcpSecretError("");
      if (mcpSecretValueInput) {
        mcpSecretValueInput.disabled = reuse;
        if (reuse) {
          mcpSecretValueInput.value = "";
          mcpSecretValueInput.type = "password";
        }
      }
      if (btnToggleMcpSecretVis) {
        btnToggleMcpSecretVis.disabled = reuse;
        if (reuse) {
          btnToggleMcpSecretVis.setAttribute("aria-pressed", "false");
          btnToggleMcpSecretVis.setAttribute("aria-label", "Show secret value");
        }
      }
      if (btnSaveMcpSecretModal) {
        btnSaveMcpSecretModal.textContent = reuse ? "Add Server" : "Vault & Add Server";
      }
    });
  }

  if (mcpSecretRefInput) {
    mcpSecretRefInput.addEventListener("input", () => {
      updateMcpSecretPlaceholderPreview();
      showMcpSecretError("");
    });
  }
  if (mcpSecretValueInput) {
    mcpSecretValueInput.addEventListener("input", () => showMcpSecretError(""));
  }
  if (btnToggleMcpSecretVis && mcpSecretValueInput) {
    btnToggleMcpSecretVis.addEventListener("click", () => {
      const reveal = mcpSecretValueInput.type === "password";
      mcpSecretValueInput.type = reveal ? "text" : "password";
      btnToggleMcpSecretVis.setAttribute("aria-pressed", reveal ? "true" : "false");
      btnToggleMcpSecretVis.setAttribute("aria-label", reveal ? "Hide secret value" : "Show secret value");
    });
  }
  if (btnMcpPlaceCursor) {
    btnMcpPlaceCursor.addEventListener("click", () => {
      if (_mcpSecretModalState.canInsert) setMcpSecretPlacement("cursor");
    });
  }
  if (btnMcpPlaceCopy) {
    btnMcpPlaceCopy.addEventListener("click", () => setMcpSecretPlacement("copy"));
  }
  if (
    mcpSecretPlacementGroup &&
    window.HugurKeyboardMenu &&
    typeof window.HugurKeyboardMenu.createRovingRadiogroupController === "function"
  ) {
    mcpSecretPlacementRadioController =
      window.HugurKeyboardMenu.createRovingRadiogroupController({
        group: mcpSecretPlacementGroup,
        radioSelector: ".mcp-secret-placement-btn",
        onSelect: (btn) => {
          const mode = btn.getAttribute("data-placement");
          if (mode === "cursor" && !_mcpSecretModalState.canInsert) return;
          if (mode) setMcpSecretPlacement(mode);
        },
      });
  }
  btnCloseMcpSecretModal?.addEventListener("click", () => closeMcpSecretModal());
  btnCancelMcpSecretModal?.addEventListener("click", () => closeMcpSecretModal());
  mcpSecretModal?.addEventListener("click", (ev) => {
    if (ev.target === mcpSecretModal) closeMcpSecretModal();
  });

  if (mcpSecretForm) {
    mcpSecretForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const cleanRef = sanitizeMcpVaultRef(mcpSecretRefInput?.value || "");
      const secretVal = (mcpSecretValueInput?.value || "").trim();

      if (_mcpSecretModalState.mode === "registry" && _mcpSecretModalState.registryItem) {
        const item = _mcpSecretModalState.registryItem;
        const reuseExisting = Boolean(_mcpSecretModalState.hasExistingRef && mcpSecretReuseCheck?.checked);
        const envVarLabel = item.secret_env_var || "API token";
        if (!cleanRef) {
          showMcpSecretError("Enter a valid reference name (letters, numbers, underscores, or hyphens).");
          mcpSecretRefInput?.focus();
          return;
        }
        if (!reuseExisting && !secretVal) {
          showMcpSecretError(`Paste your ${envVarLabel} to store in Local Secret Vault.`);
          mcpSecretValueInput?.focus();
          return;
        }
        if (btnSaveMcpSecretModal) {
          btnSaveMcpSecretModal.disabled = true;
          btnSaveMcpSecretModal.textContent = reuseExisting ? "Adding Server..." : "Vaulting & Adding...";
        }
        showMcpSecretError("");
        try {
          const res = await fetch(`${API_BASE}/api/mcp/save`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: item.name,
              transport: item.transport || "stdio",
              command: item.command || item.remote_url || "",
              description: item.description || "",
              credential_ref: cleanRef,
              secret_value: reuseExisting ? "" : secretVal,
              secret_env_var: item.secret_env_var || "",
              toolsets: Array.isArray(item.toolsets) ? item.toolsets : [],
              read_only: !!item.supports_read_only,
              lockdown_mode: item.supports_lockdown !== false,
              confirm: true,
            }),
          });
          let d = null;
          try {
            d = await res.json();
          } catch {
            d = null;
          }
          if (!res.ok || !d || !d.success) {
            const errMsg =
              (d && d.error) ||
              `Could not save "${item.title || item.name}" (HTTP ${res.status}). Check your input and try again.`;
            showMcpSecretError(errMsg);
            if (btnSaveMcpSecretModal) {
              btnSaveMcpSecretModal.disabled = false;
              btnSaveMcpSecretModal.textContent = reuseExisting ? "Add Server" : "Vault & Add Server";
            }
            return;
          }
          mcpInstalledNamesSet.add(String(item.name || "").toLowerCase());
          _mcpVaultRefsSet.add(cleanRef.toLowerCase());
          closeMcpSecretModal({ restoreFocus: false });
          showToast(
            reuseExisting
              ? `Added verified MCP server "${item.name}" using existing Local Secret Vault reference.`
              : `Added verified MCP server "${item.name}" and vaulted ${envVarLabel}.`,
            "success",
            "Local Secret Vault"
          );
          await loadMcpServers({ reason: `${item.name} added from registry` });
        } catch (err) {
          const detail = err && err.message ? err.message : "Unable to reach the local HUGUR bridge.";
          showMcpSecretError(`Bridge error: ${detail} Check that the local bridge is running and try again.`);
          if (btnSaveMcpSecretModal) {
            btnSaveMcpSecretModal.disabled = false;
            btnSaveMcpSecretModal.textContent = reuseExisting ? "Add Server" : "Vault & Add Server";
          }
        }
        return;
      }

      if (!cleanRef) {
        showMcpSecretError("Enter a valid reference name (letters, numbers, underscores, or hyphens).");
        mcpSecretRefInput?.focus();
        return;
      }
      if (!secretVal) {
        showMcpSecretError("Paste a secret value to store in Local Secret Vault.");
        mcpSecretValueInput?.focus();
        return;
      }
      if (btnSaveMcpSecretModal) btnSaveMcpSecretModal.disabled = true;
      showMcpSecretError("");
      try {
        const res = await fetch(`${API_BASE}/api/mcp/vault_secret`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ref: cleanRef, value: secretVal }),
        });
        const d = await res.json();
        if (!d.success) {
          showMcpSecretError(d.error || "Failed to store secret in Local Secret Vault.");
          if (btnSaveMcpSecretModal) btnSaveMcpSecretModal.disabled = false;
          return;
        }
        _mcpVaultRefsSet.add(String(d.ref || cleanRef).toLowerCase());
        updateMcpVaultStorageCopy(d);
        const placeholder = d.placeholder || `\${VAULT:${d.ref || cleanRef}}`;
        const shouldInsert = _mcpSecretModalState.placement === "cursor" && _mcpSecretModalState.canInsert;
        const savedStart = _mcpSecretModalState.selectionStart;
        const savedEnd = _mcpSecretModalState.selectionEnd;

        closeMcpSecretModal();

        if (shouldInsert) {
          const result = insertMcpVaultPlaceholder(
            mcpJsonEditor.value || "",
            savedStart,
            savedEnd,
            placeholder
          );
          if (result.inserted) {
            mcpJsonEditor.value = result.text;
            mcpJsonEditor.selectionStart = mcpJsonEditor.selectionEnd = result.cursorPos;
            lintMcpJsonEditor();
            showToast(
              `Saved secret to Local Secret Vault and inserted ${placeholder}`,
              "success",
              "Local Secret Vault"
            );
            return;
          }
        }

        let copied = false;
        try {
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            await navigator.clipboard.writeText(placeholder);
            copied = true;
          }
        } catch {
          copied = false;
        }
        showToast(
          copied
            ? `Saved secret to Local Secret Vault and copied ${placeholder}`
            : `Saved secret to Local Secret Vault. Reference: ${placeholder}`,
          "success",
          "Local Secret Vault"
        );
      } catch (err) {
        showMcpSecretError(`Vault error: ${err.message}`);
        if (btnSaveMcpSecretModal) btnSaveMcpSecretModal.disabled = false;
      }
    });
  }

  if (btnMcpVaultSecret) {
    btnMcpVaultSecret.addEventListener("click", () => {
      openMcpSecretModal();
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
          updateMcpVaultStorageCopy(d);
          const srvObj = lint.parsed.mcpServers[item.server];
          if (srvObj && srvObj[item.location]) {
            srvObj[item.location][item.key] = `${item.prefix}${d.placeholder}`;
            moved += 1;
          }
        }
        mcpJsonEditor.value = JSON.stringify(lint.parsed, null, 2);
        lintMcpJsonEditor();
        if (moved > 0) {
          showToast(`Moved ${moved} secret(s) to Local Secret Vault and replaced with \${VAULT:<ref>} placeholders.`, "success", "Local Secret Vault");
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
            ? "Move detected plaintext secrets to Local Secret Vault before probing."
            : "Fix JSON errors in mcp.json before probing.",
          "warning"
        );
        return;
      }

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
          renderMcpJsonErrorBar(d.error || "Probe validation failed");
          showToast(d.error || "Probe failed", "error");
          return;
        }
        const results = Array.isArray(d.results) ? d.results : [];
        results.forEach((r) => {
          if (r && r.name) {
            _mcpStudioProbeCache[r.name] = r;
            if (r.ok) {
              delete _mcpServerErrors[r.name];
            } else {
              _mcpServerErrors[r.name] = {
                message: String(r.error || "Probe failed."),
                source: "probe",
              };
            }
          }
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
            ? "Move detected plaintext secrets to Local Secret Vault before applying."
            : "Fix JSON errors in mcp.json before applying.",
          "warning"
        );
        return;
      }

      btnMcpValidateApply.disabled = true;
      btnMcpValidateApply.textContent = "Validating...";
      try {
        // 1. Dry-run validate & compute server diff
        const dryRes = await fetch(`${API_BASE}/api/mcp/config_json`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ config: lint.parsed, dry_run: true }),
        });
        const dryData = await dryRes.json();
        if (!dryData.success) {
          renderMcpJsonErrorBar(dryData.error || "Validation failed");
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
        btnMcpValidateApply.textContent = "Applying...";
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

        _mcpLastValidJsonSnapshot = JSON.stringify(lint.parsed, null, 2);

        if (Array.isArray(diff.removed)) {
          diff.removed.forEach((removedName) => {
            delete _mcpServerErrors[removedName];
            delete _mcpStudioProbeCache[removedName];
          });
        }

        const recon = applyData.reconnect_results || {};
        const reconNames = Object.keys(recon);
        const reconOk = reconNames.filter((n) => recon[n] && recon[n].connected);
        const reconErr = reconNames.filter((n) => !recon[n] || !recon[n].connected);
        reconOk.forEach((n) => {
          delete _mcpServerErrors[n];
        });
        reconErr.forEach((n) => {
          const detail = recon[n] && recon[n].error ? String(recon[n].error) : "Failed to connect server.";
          _mcpServerErrors[n] = { message: detail, source: "reconnect" };
        });
        if (reconErr.length > 0) {
          if (!_mcpSelectedServerName || !reconErr.includes(_mcpSelectedServerName)) {
            _mcpSelectedServerName = reconErr[0];
          }
        } else if (reconOk.length > 0) {
          _mcpSelectedServerName = reconOk[0];
        }
        reconNames.forEach((n) => {
          delete _mcpStudioProbeCache[n];
        });

        await loadMcpServers({ forceOverwriteEditor: true });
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
        btnMcpValidateApply.textContent = "Validate & Apply";
      }
    });
  }

  if (btnMcpReloadLatest) {
    btnMcpReloadLatest.addEventListener("click", () => {
      if (!mcpJsonEditor || !_mcpLastValidJsonSnapshot) return;
      mcpJsonEditor.value = _mcpLastValidJsonSnapshot;
      hideMcpSyncBanner();
      lintMcpJsonEditor();
      if (typeof mcpJsonEditor.focus === "function") {
        mcpJsonEditor.focus();
      }
      showToast("Reloaded latest canonical mcp.json configuration.", "info", "MCP Config Reloaded");
    });
  }

  if (btnMcpKeepDraft) {
    btnMcpKeepDraft.addEventListener("click", () => {
      hideMcpSyncBanner();
    });
  }

  if (mcpToolFilterInput) {
    mcpToolFilterInput.addEventListener("input", () => renderMcpInspector());
  }

  if (btnMcpInspectorConnect) {
    btnMcpInspectorConnect.addEventListener("click", async () => {
      const srvName = _mcpSelectedServerName;
      if (!srvName) return;
      await connectMcpServer(srvName, btnMcpInspectorConnect);
    });
  }
}

export function setupPluginForm() {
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
  initialSnapshot: null,
  isLoading: false,
};

function getSkillModalFormSnapshot() {
  return {
    name: document.getElementById("skill-draft-name")?.value ?? "",
    slug: document.getElementById("skill-draft-slug")?.value ?? "",
    scope: document.getElementById("skill-draft-scope")?.value ?? "global",
    category: document.getElementById("skill-draft-category")?.value ?? "",
    description: document.getElementById("skill-draft-description")?.value ?? "",
    tags: document.getElementById("skill-draft-tags")?.value ?? "",
    skill_md: document.getElementById("skill-draft-md")?.value ?? "",
  };
}

function isSkillModalDirty() {
  if (_skillModalState.isLoading || !_skillModalState.initialSnapshot) return false;
  const current = getSkillModalFormSnapshot();
  const initial = _skillModalState.initialSnapshot;
  return (
    current.name !== initial.name
    || current.slug !== initial.slug
    || current.scope !== initial.scope
    || current.category !== initial.category
    || current.description !== initial.description
    || current.tags !== initial.tags
    || current.skill_md !== initial.skill_md
  );
}

function syncSkillModalDirtyState() {
  const dirtyEl = document.getElementById("skill-draft-dirty-indicator");
  if (dirtyEl) {
    dirtyEl.classList.toggle("hidden", !isSkillModalDirty());
  }
}

function setSkillModalInlineError(message) {
  const banner = document.getElementById("skill-draft-error-banner");
  const textEl = document.getElementById("skill-draft-error-text");
  const msg = String(message || "").trim();
  if (textEl) textEl.textContent = msg;
  if (banner) banner.classList.toggle("hidden", !msg);
}

function isSkillSecurityRejection(d) {
  if (!d || typeof d !== "object") return false;
  if (d.scan) return true;
  const errMsg = String(d.error || "");
  return /secret or credential|pluginscanner|trust scanner|security policy/i.test(errMsg);
}

export function initSkillDistillModal() {
  const modal = document.getElementById("skill-distill-modal");
  const form = document.getElementById("form-skill-distill");
  const closeBtn = document.getElementById("btn-close-skill-modal");
  const cancelBtn = document.getElementById("btn-cancel-skill-modal");
  const slugInput = document.getElementById("skill-draft-slug");
  const cmdPreview = document.getElementById("skill-draft-cmd-preview");
  const optBtn = document.getElementById("btn-optimize-skill-modal");
  if (!modal || !form || modal._wired) return;
  modal._wired = true;

  const closeModal = () => {
    modal.classList.add("hidden");
    setSkillModalInlineError("");
  };
  closeBtn?.addEventListener("click", closeModal);
  cancelBtn?.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  form.addEventListener("input", syncSkillModalDirtyState);
  form.addEventListener("change", syncSkillModalDirtyState);

  slugInput?.addEventListener("input", () => {
    const norm = slugInput.value.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "custom-workflow";
    if (cmdPreview) cmdPreview.textContent = `/${norm}`;
  });

  const saveSkillDraft = async ({ closeOnSuccess = true } = {}) => {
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

    setSkillModalInlineError("");

    if (scope === "project" && !projPath) {
      setSkillModalInlineError("Workspace project required: select an Active Project folder before saving to Workspace (.hugur/skills/).");
      return false;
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
      if (res.ok && d.success) {
        if (d.skill?.id) {
          _skillModalState.skillId = d.skill.id;
        }
        _skillModalState.initialSnapshot = getSkillModalFormSnapshot();
        syncSkillModalDirtyState();
        const badge = d.scan ? ` (${d.scan.trust_badge} ${d.scan.trust_score}/100)` : "";
        showToast(`Saved /${d.skill?.slug || slug}${badge}`, "success", "Workflow Skill Saved");
        if (_skillModalState.sourceBtn) {
          const sp = _skillModalState.sourceBtn.querySelector("span");
          if (sp) sp.textContent = "Saved Skill";
          _skillModalState.sourceBtn.disabled = true;
        }
        if (closeOnSuccess) {
          closeModal();
        }
        invalidateSkillsCache();
        return true;
      }
      if (isSkillSecurityRejection(d)) {
        const detail = d.scan?.findings?.length ? `\n\nFindings:\n- ${d.scan.findings.join("\n- ")}` : "";
        await showPaiAlert({
          title: "Skill Blocked by Trust Scanner",
          badge: "Security",
          badgeTone: "danger",
          message: (d.error || "Skill could not be saved.") + detail,
        });
      } else {
        setSkillModalInlineError(d.error || "Skill could not be saved.");
      }
      return false;
    } catch (err) {
      setSkillModalInlineError(`Save failed: ${err.message}`);
      showToast(`Save failed: ${err.message}`, "error");
      return false;
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  };

  optBtn?.addEventListener("click", async () => {
    const sid = _skillModalState.skillId;
    if (!sid) return;
    if (isSkillModalDirty()) {
      const choice = await showPaiConfirm({
        title: "Unsaved Skill Changes",
        badge: "Unsaved Edits",
        badgeTone: "warn",
        message: "AutoResearch Optimize runs on the saved copy of this skill and reloads the editor. Save your changes first, or discard them to optimize the saved copy?",
        safety: "Cancel leaves all unsaved edits intact in the editor.",
        confirmText: "Save & Optimize",
        confirmResult: "save",
        secondaryText: "Discard & Optimize",
        secondaryResult: "discard",
        secondaryDanger: true,
        cancelText: "Cancel",
        cancelResult: false,
      });
      if (!choice || choice === "cancel") {
        return;
      }
      if (choice === "save" || choice === true) {
        const saved = await saveSkillDraft({ closeOnSuccess: false });
        if (!saved) return;
      }
    }
    const activeSid = _skillModalState.skillId || sid;
    optBtn.disabled = true;
    const origText = optBtn.textContent;
    optBtn.textContent = "Optimizing...";
    try {
      const res = await fetch(`${API_BASE}/api/skills/optimize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          skill_id: activeSid,
          project_path: _skillModalState.projectPath || activeProjectPath || "",
          max_rounds: 2,
        }),
      });
      const d = await res.json();
      if (res.ok && d.success) {
        const msg = d.improved
          ? `Baseline ${Math.round((d.baseline_score || 0) * 100)}% -> Improved ${Math.round((d.final_score || 0) * 100)}%`
          : `Score stayed at ${Math.round((d.baseline_score || 0) * 100)}% (verified against PluginScanner).`;
        showToast(msg, d.improved ? "success" : "info", "AutoResearch Optimize");
        await openSkillDistillModal({ mode: "edit", skill_id: activeSid, project_path: _skillModalState.projectPath });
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
    await saveSkillDraft({ closeOnSuccess: true });
  });
}

export async function openSkillDistillModal(opts = {}) {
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
  const optHint = document.getElementById("skill-optimize-hint");

  const projPath = opts.project_path || activeProjectPath || "";
  const isEdit = opts.mode === "edit" && opts.skill_id;
  _skillModalState = {
    mode: isEdit ? "edit" : "distill",
    skillId: opts.skill_id || "",
    projectPath: projPath,
    sourceBtn: opts.sourceBtn || null,
    initialSnapshot: null,
    isLoading: true,
  };
  setSkillModalInlineError("");
  syncSkillModalDirtyState();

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
  if (optHint) optHint.classList.toggle("hidden", !isEdit);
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
    _skillModalState.initialSnapshot = getSkillModalFormSnapshot();
  } catch (err) {
    showToast(`Skill preview failed: ${err.message}`, "error");
    modal.classList.add("hidden");
  } finally {
    _skillModalState.isLoading = false;
    syncSkillModalDirtyState();
    if (loadingEl) loadingEl.classList.add("hidden");
  }
}

export function renderSkillsList(skills) {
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
          syncChatOptionsUI();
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
          if (res.ok && d.success) {
            showToast(`Deleted plugin "${skill.name}"`, "success");
            invalidateSkillsCache();
          } else {
            showToast(d.error || `Failed to delete plugin "${skill.name}"`, "error", "Delete Failed");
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

export function setupFineTuneLab() {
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
    } catch {}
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
      message: "Start local fine-tuning inside the isolated local app data environment?",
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
export function setupModels() {
  if (btnRefreshModels) {
    btnRefreshModels.addEventListener("click", () => {
      loadInstalledModels({ forceFit: true });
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

  // Unified Import Local Model Slide-Over Drawer (Single GGUF File | Watch Folder)
  const hubImportDrawer = document.getElementById("hub-import-drawer");
  const hubImportDrawerBackdrop = document.getElementById("hub-import-drawer-backdrop");
  const btnCloseHubImportDrawer = document.getElementById("btn-close-hub-import-drawer");
  const tabImportSingleGguf = document.getElementById("tab-import-single-gguf");
  const tabImportWatchFolder = document.getElementById("tab-import-watch-folder");
  const panelImportSingleGguf = document.getElementById("panel-import-single-gguf");
  const panelImportWatchFolder = document.getElementById("panel-import-watch-folder");
  const ggufPathInput = document.getElementById("gguf-import-path");
  const btnBrowseGguf = document.getElementById("btn-browse-gguf");
  const ggufPreviewBox = document.getElementById("gguf-inspect-preview");
  const ggufErrorBox = document.getElementById("gguf-import-error");
  const btnRegisterGguf = document.getElementById("btn-register-gguf");
  const watchFolderPathInput = document.getElementById("hub-watch-folder-path");
  const btnBrowseWatchFolder = document.getElementById("btn-browse-watch-folder");
  const watchFolderErrorBox = document.getElementById("hub-watch-folder-error");
  const btnSubmitWatchFolder = document.getElementById("btn-submit-watch-folder");
  let ggufInspectTimer = null;
  const hubImportModeToggle = hubImportDrawer
    ? hubImportDrawer.querySelector(".hub-import-mode-toggle")
    : null;

  const updateHubImportFooterActions = (mode) => {
    const isFolder = mode === "folder";
    if (btnRegisterGguf) btnRegisterGguf.classList.toggle("hidden", isFolder);
    if (btnSubmitWatchFolder) btnSubmitWatchFolder.classList.toggle("hidden", !isFolder);
  };

  const hubImportTabController =
    hubImportModeToggle &&
    typeof AriaTabController !== "undefined" &&
    typeof AriaTabController.createTablist === "function"
      ? AriaTabController.createTablist({
          container: hubImportModeToggle,
          tabSelector: ".hub-import-mode-btn",
          idPrefix: "hub-import-mode",
          getKey: (tab) => (tab.id === "tab-import-watch-folder" ? "folder" : "single"),
          getPanel: (key) => (key === "folder" ? panelImportWatchFolder : panelImportSingleGguf),
          onSelect: (key) => updateHubImportFooterActions(key),
        })
      : null;

  function switchHubImportMode(mode) {
    const targetMode = mode === "folder" ? "folder" : "single";
    if (hubImportTabController) {
      hubImportTabController.activate(targetMode, { focus: false, notify: true });
      return;
    }
    const isFolder = targetMode === "folder";
    if (tabImportSingleGguf) {
      tabImportSingleGguf.classList.toggle("active", !isFolder);
      tabImportSingleGguf.setAttribute("aria-selected", !isFolder ? "true" : "false");
      tabImportSingleGguf.setAttribute("tabindex", !isFolder ? "0" : "-1");
    }
    if (tabImportWatchFolder) {
      tabImportWatchFolder.classList.toggle("active", isFolder);
      tabImportWatchFolder.setAttribute("aria-selected", isFolder ? "true" : "false");
      tabImportWatchFolder.setAttribute("tabindex", isFolder ? "0" : "-1");
    }
    if (panelImportSingleGguf) panelImportSingleGguf.classList.toggle("hidden", isFolder);
    if (panelImportWatchFolder) panelImportWatchFolder.classList.toggle("hidden", !isFolder);
    updateHubImportFooterActions(targetMode);
  }

  function openHubImportDrawer(mode = "single", triggerEl = null) {
    if (
      triggerEl &&
      triggerEl !== document.activeElement &&
      typeof triggerEl.focus === "function" &&
      document.contains(triggerEl)
    ) {
      try { triggerEl.focus(); } catch {}
    }
    switchHubImportMode(mode);
    if (hubImportDrawerBackdrop) hubImportDrawerBackdrop.classList.remove("hidden");
    if (hubImportDrawer) {
      hubImportDrawer.classList.remove("hidden");
      const firstFocus = mode === "folder" ? watchFolderPathInput : ggufPathInput;
      if (firstFocus) {
        firstFocus.focus();
      } else if (btnCloseHubImportDrawer) {
        btnCloseHubImportDrawer.focus();
      }
    }
  }

  function closeHubImportDrawer() {
    if (hubImportDrawerBackdrop) hubImportDrawerBackdrop.classList.add("hidden");
    if (hubImportDrawer) {
      if (_modalA11yController && typeof _modalA11yController.closeModal === "function") {
        _modalA11yController.closeModal(hubImportDrawer);
      } else {
        hubImportDrawer.classList.add("hidden");
      }
    }
  }

  window.openHubImportDrawer = openHubImportDrawer;
  window.closeHubImportDrawer = closeHubImportDrawer;

  if (btnCloseHubImportDrawer) btnCloseHubImportDrawer.addEventListener("click", () => closeHubImportDrawer());
  if (hubImportDrawerBackdrop) hubImportDrawerBackdrop.addEventListener("click", () => closeHubImportDrawer());

  document.querySelectorAll('input[name="gguf-runtime"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      document.querySelectorAll(".hub-import-runtime-card").forEach((card) => {
        const inp = card.querySelector('input[name="gguf-runtime"]');
        card.classList.toggle("selected", Boolean(inp && inp.checked));
      });
    });
  });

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

  function showWatchFolderError(msg) {
    if (watchFolderErrorBox) {
      watchFolderErrorBox.textContent = msg || "Invalid watch folder path.";
      watchFolderErrorBox.classList.remove("hidden");
    }
  }

  function clearWatchFolderError() {
    if (watchFolderErrorBox) {
      watchFolderErrorBox.textContent = "";
      watchFolderErrorBox.classList.add("hidden");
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
    const first = models[0];
    const firstFit = (first.vram_fit && first.vram_fit.fit_mode) || first.fit_badge || first.fit_mode || "";
    const headerFitHtml = firstFit
      ? `<span class="rec-fit-badge ${formatFitBadgeClass(firstFit)}">${escapeHtml(firstFit)}</span>`
      : "";
    const lines = [
      `<div class="gguf-preview-header"><span class="hub-import-label">Metadata Inspection</span>${headerFitHtml}</div>`,
    ];
    models.slice(0, 5).forEach((m) => {
      const sizeStr = typeof m.file_size_gb === "number" ? `${m.file_size_gb.toFixed(2)} GB` : "-- GB";
      lines.push(`
        <div class="gguf-preview-line">
          <span>Arch: ${escapeHtml(m.arch || "unknown")}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>${escapeHtml(String(m.num_layers || 0))} layers</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>Context: ${escapeHtml(String(m.native_ctx || 0))}</span>
          <span class="gguf-preview-sep">&middot;</span>
          <span>${escapeHtml(sizeStr)}</span>
        </div>
      `);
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

  if (btnBrowseWatchFolder) {
    btnBrowseWatchFolder.addEventListener("click", async () => {
      const origText = btnBrowseWatchFolder.textContent;
      btnBrowseWatchFolder.disabled = true;
      btnBrowseWatchFolder.textContent = "Browsing...";
      try {
        const initPath = watchFolderPathInput ? watchFolderPathInput.value.trim() : "";
        const picked = await openNativeFolderDialog("Select Folder Containing Local GGUF Models", initPath);
        if (picked && picked.path && watchFolderPathInput) {
          watchFolderPathInput.value = picked.path;
          clearWatchFolderError();
        }
      } catch (err) {
        console.error("Watch folder browse error:", err);
      } finally {
        btnBrowseWatchFolder.disabled = false;
        btnBrowseWatchFolder.textContent = origText;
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
        showGgufError("Please select or enter a path to a .gguf file.");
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
          await loadHubWatchFolders();
          await loadInstalledModels({ forceFit: true });
          closeHubImportDrawer();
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

  if (btnSubmitWatchFolder) {
    btnSubmitWatchFolder.addEventListener("click", async () => {
      const folderPath = watchFolderPathInput ? watchFolderPathInput.value.trim() : "";
      if (!folderPath) {
        showWatchFolderError("Please select or enter a local watch folder path.");
        return;
      }
      const origText = btnSubmitWatchFolder.textContent;
      btnSubmitWatchFolder.disabled = true;
      btnSubmitWatchFolder.textContent = "Indexing...";
      clearWatchFolderError();
      try {
        const res = await addHubWatchFolder(folderPath, "");
        if (res && res.success) {
          if (watchFolderPathInput) watchFolderPathInput.value = "";
          closeHubImportDrawer();
        } else {
          showWatchFolderError((res && res.error) || "Could not add watch folder.");
        }
      } finally {
        btnSubmitWatchFolder.disabled = false;
        btnSubmitWatchFolder.textContent = origText;
      }
    });
  }
  const btnChangePath = document.getElementById("btn-change-model-path");
  if (btnChangePath) {
    btnChangePath.addEventListener("click", async () => {
      const origHtml = btnChangePath.innerHTML;
      btnChangePath.disabled = true;
      btnChangePath.textContent = "Browsing...";
      try {
        const modelStoragePathEl = document.getElementById("model-storage-path-display");
        const initPath = currentInstallTargetPath || (modelStoragePathEl ? modelStoragePathEl.textContent.trim() : "");
        const picked = await openNativeFolderDialog("Select Custom Model Storage Directory", initPath);
        if (picked && picked.path) {
          try {
            const res = await fetch(`${API_BASE}/api/models/storage`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: picked.path, confirm: true }),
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
              loadInstalledModels({ forceFit: true });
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
          await loadInstalledModels({ forceFit: true });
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
              body: JSON.stringify({ path: picked.path, confirm: true }),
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
              loadInstalledModels({ forceFit: true });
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
      } catch {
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

export async function loadModelStoragePath() {
  const display = document.getElementById("model-storage-path-display");
  const freeDisplay = document.getElementById("storage-free-display");
  const res = await fetchBridgeJson("/api/models/storage");
  if (res.ok && res.data && res.data.success) {
    const data = res.data;
    BridgeConnectionStore.clearFailedPanel("model-storage");
    if (display) {
      display.classList.remove("is-error");
      display.textContent = data.path;
    }
    if (freeDisplay && data.storage) {
      freeDisplay.textContent = `${data.storage.free_gb} GB Free (${data.storage.drive})`;
    }
    const targetInput = document.getElementById("pull-model-target-path");
    if (targetInput && !targetInput.value) {
      targetInput.placeholder = data.path;
    }
    return;
  }
  console.error("Error loading model storage path:", res.message || res.status);
  BridgeConnectionStore.registerFailedPanel("model-storage", loadModelStoragePath);
  if (display) {
    display.classList.add("is-error");
    display.textContent = res.status === 403
      ? "Unable to read storage path (bridge access rejected)"
      : "Unable to read storage path (bridge offline)";
  }
  if (freeDisplay) {
    freeDisplay.textContent = "-- GB Free";
  }
}


registerCompatGlobals({ isVirtualOfficeVisible, flushVirtualOfficeRender, scheduleVirtualOfficeRender, getOfficeRoleIconSvg, _syncOfficeProgressBar, _syncOfficeStatusBanner, buildOfficeDeskCardHtml, renderOfficeWires, renderOfficeRoleInspector, ensureOfficeDeskListeners, patchOfficeDeskCardInContainer, renderVirtualOfficeStage, stopOfficePolling, triggerOfficeResync, handleOfficePollingError, fetchOfficeStatusOnce, mergeOfficeDeltaIntoState, updateCurrentDeliverablesFromSnap, applyOfficeStatusSnapshot, ensureOfficePolling, startAsyncOfficeAction, startAsyncTeamSprint, loadTeamRoster, buildGroupedModelOptionsHtml, renderTeamRoster, renderTeamMessages, renderDeliverableTab, syncDynamicMcpPromptsToSlashCommands, setupSkills, ECC_SKILLS_PAGE_SIZE, AGENCY_DIRECTORY_PAGE_SIZE, createCatalogPaginationController, renderCatalogPaginationControls, initEccSkillDetailDrawer, openEccSkillDetailDrawer, closeEccSkillDetailDrawer, renderEccSkillCategoryOptions, renderEccSkillsLibrary, _getSkillsCacheKey, _renderSkillsPayload, invalidateSkillsCache, loadSkills, renderAgencyDivisionOptions, patchAgencyDirectoryCard, createAgencyDirectoryCard, renderAgencyDirectory, _formatStarCount, renderMcpVerifiedRegistry, loadMcpVerifiedRegistry, getMcpVaultStoragePhrase, updateMcpVaultStorageCopy, sanitizeMcpVaultRef, analyzeMcpJsonInsertionPoint, insertMcpVaultPlaceholder, closeMcpSecretModal, detectPlaintextSecretsInMcpJson, renderMcpJsonErrorBar, parseMcpEditorConfigForMerge, lintMcpJsonEditor, getInspectorServerList, wireMcpPolicyToggles, renderMcpInspector, loadMcpServers, connectMcpServer, setupMcpForm, setupPluginForm, initSkillDistillModal, openSkillDistillModal, renderSkillsList, setupFineTuneLab, setupModels, loadModelStoragePath, OFFICE_DESK_ORDER, OFFICE_ROLE_UI, MCP_PRESETS, PLUGIN_PRESETS, MCP_VAULT_PLACEHOLDER_RE, MCP_SECRET_KEY_RE, MCP_SECRET_VALUE_RE, _resetMcpSecretModalToVaultDefaults, openMcpRegistrySecretModal, hideMcpSyncBanner, isMcpEditorDirty, showMcpSyncBanner }, "office/virtual_office.js");
defineGlobalState("_activeOfficeRunId", () => _activeOfficeRunId, (__v) => { _activeOfficeRunId = __v; });
defineGlobalState("_lastOfficeState", () => _lastOfficeState, (__v) => { _lastOfficeState = __v; });
defineGlobalState("_selectedOfficeRole", () => _selectedOfficeRole, (__v) => { _selectedOfficeRole = __v; });
defineGlobalState("_pendingRemoveOfficeRole", () => _pendingRemoveOfficeRole, (__v) => { _pendingRemoveOfficeRole = __v; });
defineGlobalState("_officeAutoFollow", () => _officeAutoFollow, (__v) => { _officeAutoFollow = __v; });
defineGlobalState("_lastOfficeRunId", () => _lastOfficeRunId, (__v) => { _lastOfficeRunId = __v; });
defineGlobalState("_lastOfficeSeq", () => _lastOfficeSeq, (__v) => { _lastOfficeSeq = __v; });
defineGlobalState("_lastOfficeRevisions", () => _lastOfficeRevisions, (__v) => { _lastOfficeRevisions = __v; });
defineGlobalState("_officeRenderDirty", () => _officeRenderDirty, (__v) => { _officeRenderDirty = __v; });
defineGlobalState("_officePendingMessages", () => _officePendingMessages, (__v) => { _officePendingMessages = __v; });
defineGlobalState("_officeRafId", () => _officeRafId, (__v) => { _officeRafId = __v; });
defineGlobalState("_officeResyncInFlight", () => _officeResyncInFlight, (__v) => { _officeResyncInFlight = __v; });
defineGlobalState("_lastOfficeWireSig", () => _lastOfficeWireSig, (__v) => { _lastOfficeWireSig = __v; });
defineGlobalState("_lastOfficeWireHandoffKey", () => _lastOfficeWireHandoffKey, (__v) => { _lastOfficeWireHandoffKey = __v; });
defineGlobalState("_lastOfficeWireLayoutKey", () => _lastOfficeWireLayoutKey, (__v) => { _lastOfficeWireLayoutKey = __v; });
defineGlobalState("_officeDeskListenersBound", () => _officeDeskListenersBound, (__v) => { _officeDeskListenersBound = __v; });
defineGlobalState("_renderedFipaRunId", () => _renderedFipaRunId, (__v) => { _renderedFipaRunId = __v; });
defineGlobalState("_renderedFipaMsgIds", () => _renderedFipaMsgIds, (__v) => { _renderedFipaMsgIds = __v; });
defineGlobalState("_mcpPromptsSyncInFlight", () => _mcpPromptsSyncInFlight, (__v) => { _mcpPromptsSyncInFlight = __v; });
defineGlobalState("eccSkillsCatalog", () => eccSkillsCatalog, (__v) => { eccSkillsCatalog = __v; });
defineGlobalState("_skillsCacheData", () => _skillsCacheData, (__v) => { _skillsCacheData = __v; });
defineGlobalState("_skillsCacheKey", () => _skillsCacheKey, (__v) => { _skillsCacheKey = __v; });
defineGlobalState("_skillsCacheDirty", () => _skillsCacheDirty, (__v) => { _skillsCacheDirty = __v; });
defineGlobalState("_skillsRenderedKey", () => _skillsRenderedKey, (__v) => { _skillsRenderedKey = __v; });
defineGlobalState("_skillsCacheVersion", () => _skillsCacheVersion, (__v) => { _skillsCacheVersion = __v; });
defineGlobalState("skillsInFlight", () => skillsInFlight, (__v) => { skillsInFlight = __v; });
defineGlobalState("_skillsInFlightKey", () => _skillsInFlightKey, (__v) => { _skillsInFlightKey = __v; });
defineGlobalState("mcpVerifiedCatalog", () => mcpVerifiedCatalog, (__v) => { mcpVerifiedCatalog = __v; });
defineGlobalState("mcpInstalledNamesSet", () => mcpInstalledNamesSet, (__v) => { mcpInstalledNamesSet = __v; });
defineGlobalState("_mcpStudioServers", () => _mcpStudioServers, (__v) => { _mcpStudioServers = __v; });
defineGlobalState("_mcpStudioLiveTools", () => _mcpStudioLiveTools, (__v) => { _mcpStudioLiveTools = __v; });
defineGlobalState("_mcpStudioProbeCache", () => _mcpStudioProbeCache, (__v) => { _mcpStudioProbeCache = __v; });
defineGlobalState("_mcpServerErrors", () => _mcpServerErrors, (__v) => { _mcpServerErrors = __v; });
defineGlobalState("_mcpLastValidJsonSnapshot", () => _mcpLastValidJsonSnapshot, (__v) => { _mcpLastValidJsonSnapshot = __v; });
defineGlobalState("_mcpSelectedServerName", () => _mcpSelectedServerName, (__v) => { _mcpSelectedServerName = __v; });
defineGlobalState("_mcpExpandedToolKeys", () => _mcpExpandedToolKeys, (__v) => { _mcpExpandedToolKeys = __v; });
defineGlobalState("_mcpDetectedSecrets", () => _mcpDetectedSecrets, (__v) => { _mcpDetectedSecrets = __v; });
defineGlobalState("_mcpVaultStorageMeta", () => _mcpVaultStorageMeta, (__v) => { _mcpVaultStorageMeta = __v; });
defineGlobalState("_mcpSecretModalState", () => _mcpSecretModalState, (__v) => { _mcpSecretModalState = __v; });
defineGlobalState("_skillModalState", () => _skillModalState, (__v) => { _skillModalState = __v; });
defineGlobalState("lastFtDatasetPath", () => lastFtDatasetPath, (__v) => { lastFtDatasetPath = __v; });
defineGlobalState("lastFtScriptPath", () => lastFtScriptPath, (__v) => { lastFtScriptPath = __v; });
defineGlobalState("_mcpVaultRefsSet", () => _mcpVaultRefsSet, (__v) => { _mcpVaultRefsSet = __v; });
