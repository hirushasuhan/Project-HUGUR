/**
 * Hugur Virtual Office & Agency Directory UI UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurVirtualOfficeUi (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurVirtualOfficeUi = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  function createVirtualOfficeUi(host) {
    const h = host || root || {};
    if (!h.window) h.window = h;
    if (!h.Date) h.Date = Date;
    if (!h.setTimeout) h.setTimeout = setTimeout;
    if (!h.clearTimeout) h.clearTimeout = clearTimeout;
    if (!h.console) h.console = console;

function _focusAdjacentOfficeControl(container, preferredIdx, selector, fallbackIds) {
  if (container && typeof container.querySelectorAll === "function") {
    const controls = Array.from(container.querySelectorAll(selector)).filter((el) => !el.disabled);
    if (controls.length > 0) {
      const idx = Math.max(0, Math.min(Number(preferredIdx) || 0, controls.length - 1));
      if (typeof controls[idx].focus === "function") {
        controls[idx].focus();
        return controls[idx];
      }
    }
  }
  if (Array.isArray(fallbackIds)) {
    for (let i = 0; i < fallbackIds.length; i += 1) {
      const fb = h.document.getElementById(fallbackIds[i]);
      if (fb && !fb.disabled && typeof fb.focus === "function") {
        fb.focus();
        return fb;
      }
    }
  }
  return null;
}

function buildOfficeTicketRowHtml(tk) {
  const st = String(tk.status || "todo");
  const blockers = Array.isArray(tk.blocked_by) && tk.blocked_by.length > 0
    ? `<span class="office-skill-chip" data-ticket-field="blockers">blocked by: ${h.escapeHtml(tk.blocked_by.join(", "))}</span>`
    : "";
  const ownerName = tk.checked_out_by || tk.checkout_owner || "";
  const ownerTag = ownerName
    ? `<span class="office-skill-chip" data-ticket-field="owner">lock: ${h.escapeHtml(ownerName)}</span>`
    : `<span class="text-xs text-muted" data-ticket-field="owner">${h.escapeHtml(tk.assignee_role || "")}</span>`;
  const runBtn = st !== "done"
    ? `<button type="button" class="btn btn-secondary btn-xs" data-run-ticket="${h.escapeHtml(tk.ticket_id)}" data-ticket-title="${h.escapeHtml(tk.title || "")}">Run</button>`
    : "";
  return `
    <div class="office-ticket-row" data-ticket-id="${h.escapeHtml(tk.ticket_id)}">
      <div class="office-ticket-main">
        <span class="office-ticket-id">${h.escapeHtml(tk.ticket_id)}</span>
        <span class="office-ticket-status ${h.escapeHtml(st)}">${h.escapeHtml(st)}</span>
        <span class="truncate" data-ticket-field="title" title="${h.escapeHtml(tk.title || "")}">${h.escapeHtml(tk.title || "")}</span>
        ${ownerTag}
        ${blockers}
      </div>
      <div class="flex-center-gap" data-ticket-field="actions">${runBtn}</div>
    </div>
  `;
}

function patchOfficeTicketRow(rowEl, tk) {
  const tid = String(tk.ticket_id || "");
  const st = String(tk.status || "todo");
  const title = String(tk.title || "");
  const ownerName = tk.checked_out_by || tk.checkout_owner || "";
  const blockersList = Array.isArray(tk.blocked_by) && tk.blocked_by.length > 0 ? tk.blocked_by : [];
  let removedFocusedRunBtn = false;

  if (rowEl.getAttribute("data-ticket-id") !== tid) {
    rowEl.setAttribute("data-ticket-id", tid);
  }
  const mainEl = rowEl.querySelector(".office-ticket-main");
  if (mainEl) {
    const idEl = mainEl.querySelector(".office-ticket-id");
    if (idEl && idEl.textContent !== tid) idEl.textContent = tid;

    const statusEl = mainEl.querySelector(".office-ticket-status");
    if (statusEl) {
      const nextStatusCls = `office-ticket-status ${st}`;
      if (statusEl.className !== nextStatusCls) statusEl.className = nextStatusCls;
      if (statusEl.textContent !== st) statusEl.textContent = st;
    }

    const titleEl = mainEl.querySelector('[data-ticket-field="title"]') || mainEl.querySelector(".truncate");
    if (titleEl) {
      if (titleEl.textContent !== title) titleEl.textContent = title;
      if (titleEl.title !== title) titleEl.title = title;
    }

    let ownerEl = mainEl.querySelector('[data-ticket-field="owner"]');
    if (!ownerEl) {
      ownerEl = h.document.createElement("span");
      ownerEl.setAttribute("data-ticket-field", "owner");
      mainEl.appendChild(ownerEl);
    }
    const nextOwnerCls = ownerName ? "office-skill-chip" : "text-xs text-muted";
    const nextOwnerTxt = ownerName ? `lock: ${ownerName}` : String(tk.assignee_role || "");
    if (ownerEl.className !== nextOwnerCls) ownerEl.className = nextOwnerCls;
    if (ownerEl.textContent !== nextOwnerTxt) ownerEl.textContent = nextOwnerTxt;

    let blockersEl = mainEl.querySelector('[data-ticket-field="blockers"]');
    if (blockersList.length > 0) {
      const nextBlockersTxt = `blocked by: ${blockersList.join(", ")}`;
      if (!blockersEl) {
        blockersEl = h.document.createElement("span");
        blockersEl.className = "office-skill-chip";
        blockersEl.setAttribute("data-ticket-field", "blockers");
        mainEl.appendChild(blockersEl);
      }
      if (blockersEl.textContent !== nextBlockersTxt) blockersEl.textContent = nextBlockersTxt;
    } else if (blockersEl) {
      blockersEl.remove();
    }
  }

  const actionsEl = rowEl.querySelector('[data-ticket-field="actions"]') || rowEl.querySelector(".flex-center-gap");
  if (actionsEl) {
    let runBtn = actionsEl.querySelector("[data-run-ticket]");
    if (st !== "done") {
      if (!runBtn) {
        runBtn = h.document.createElement("button");
        runBtn.type = "button";
        runBtn.className = "btn btn-secondary btn-xs";
        runBtn.textContent = "Run";
        actionsEl.appendChild(runBtn);
      }
      if (runBtn.getAttribute("data-run-ticket") !== tid) runBtn.setAttribute("data-run-ticket", tid);
      if (runBtn.getAttribute("data-ticket-title") !== title) runBtn.setAttribute("data-ticket-title", title);
    } else if (runBtn) {
      if (typeof h.document !== "undefined" && h.document.activeElement === runBtn) {
        removedFocusedRunBtn = true;
      }
      runBtn.remove();
    }
  }

  return { removedFocusedRunBtn };
}

function buildOfficeRoutineRowHtml(rt) {
  const rid = String(rt.id || "");
  const st = String(rt.status || "active");
  const gateTag = (rt.activity_gated || rt.require_workspace_activity)
    ? `<span class="office-skill-chip" data-routine-field="gate">activity-gated</span>`
    : "";
  return `
    <div class="office-ticket-row" data-routine-id="${h.escapeHtml(rid)}">
      <div class="office-ticket-main">
        <span class="office-ticket-id">${h.escapeHtml(rid)}</span>
        <span class="office-ticket-status ${st === "active" ? "done" : "blocked"}">${h.escapeHtml(st)}</span>
        <span data-routine-field="title">${h.escapeHtml(rt.title || "")}</span>
        <span class="text-xs text-muted" data-routine-field="meta">${h.escapeHtml(rt.assignee_role || "")} · ${h.escapeHtml(rt.cadence || "daily")}</span>
        ${gateTag}
      </div>
      <div class="flex-center-gap">
        <button type="button" class="btn btn-secondary btn-xs" data-check-routine="${h.escapeHtml(rid)}">Check</button>
        <button type="button" class="btn btn-secondary btn-xs" data-toggle-routine="${h.escapeHtml(rid)}">${st === "active" ? "Pause" : "Activate"}</button>
      </div>
    </div>
  `;
}

function patchOfficeRoutineRow(rowEl, rt) {
  const rid = String(rt.id || "");
  const st = String(rt.status || "active");
  const title = String(rt.title || "");
  const metaText = `${rt.assignee_role || ""} · ${rt.cadence || "daily"}`;
  const isGated = Boolean(rt.activity_gated || rt.require_workspace_activity);

  if (rowEl.getAttribute("data-routine-id") !== rid) {
    rowEl.setAttribute("data-routine-id", rid);
  }
  const mainEl = rowEl.querySelector(".office-ticket-main");
  if (mainEl) {
    const idEl = mainEl.querySelector(".office-ticket-id");
    if (idEl && idEl.textContent !== rid) idEl.textContent = rid;

    const statusEl = mainEl.querySelector(".office-ticket-status");
    if (statusEl) {
      const nextStatusCls = `office-ticket-status ${st === "active" ? "done" : "blocked"}`;
      if (statusEl.className !== nextStatusCls) statusEl.className = nextStatusCls;
      if (statusEl.textContent !== st) statusEl.textContent = st;
    }

    const titleEl = mainEl.querySelector('[data-routine-field="title"]');
    if (titleEl && titleEl.textContent !== title) titleEl.textContent = title;

    const metaEl = mainEl.querySelector('[data-routine-field="meta"]');
    if (metaEl && metaEl.textContent !== metaText) metaEl.textContent = metaText;

    let gateEl = mainEl.querySelector('[data-routine-field="gate"]');
    if (isGated) {
      if (!gateEl) {
        gateEl = h.document.createElement("span");
        gateEl.className = "office-skill-chip";
        gateEl.setAttribute("data-routine-field", "gate");
        gateEl.textContent = "activity-gated";
        mainEl.appendChild(gateEl);
      }
    } else if (gateEl) {
      gateEl.remove();
    }
  }

  const checkBtn = rowEl.querySelector("[data-check-routine]");
  if (checkBtn && checkBtn.getAttribute("data-check-routine") !== rid) {
    checkBtn.setAttribute("data-check-routine", rid);
  }
  const toggleBtn = rowEl.querySelector("[data-toggle-routine]");
  if (toggleBtn) {
    if (toggleBtn.getAttribute("data-toggle-routine") !== rid) {
      toggleBtn.setAttribute("data-toggle-routine", rid);
    }
    const nextToggleLabel = st === "active" ? "Pause" : "Activate";
    if (toggleBtn.textContent !== nextToggleLabel) {
      toggleBtn.textContent = nextToggleLabel;
    }
  }
}

function renderOfficeControlPanes(data) {
  h.ensureOfficeControlPaneListeners();
  const ctrl = data || h._lastOfficeControlSnapshot || {};
  const ticketsSnap = (ctrl.tickets && Array.isArray(ctrl.tickets.tickets)) ? ctrl.tickets : ((h._lastOfficeState && h._lastOfficeState.tickets) || {});
  const tickets = Array.isArray(ticketsSnap.tickets) ? ticketsSnap.tickets : [];
  const countEl = h.document.getElementById("office-ticket-count");
  if (countEl && countEl.textContent !== String(tickets.length)) {
    countEl.textContent = String(tickets.length);
  }

  const boardEl = h.document.getElementById("office-ticket-board");
  if (boardEl) {
    const ticketsSig = tickets.map((tk) => [
      tk.ticket_id || "",
      tk.status || "todo",
      tk.title || "",
      tk.checked_out_by || tk.checkout_owner || "",
      tk.assignee_role || "",
      Array.isArray(tk.blocked_by) ? tk.blocked_by.join(",") : "",
    ].join("|")).join("\n");
    if (ticketsSig !== h._lastRenderedTicketsSig || boardEl.childElementCount === 0) {
      h._lastRenderedTicketsSig = ticketsSig;
      const focusedTicketCtrl = (typeof h.document !== "undefined" && h.document.activeElement && boardEl.contains(h.document.activeElement))
        ? h.document.activeElement
        : null;
      const focusedTicketRow = focusedTicketCtrl && focusedTicketCtrl.closest ? focusedTicketCtrl.closest("[data-ticket-id]") : null;
      const focusedTicketIdx = focusedTicketRow ? Array.from(boardEl.children).indexOf(focusedTicketRow) : 0;

      if (tickets.length === 0) {
        boardEl.innerHTML = `<div class="text-xs text-muted">Start a sprint or add a ticket above to track ownership and blockers.</div>`;
        if (focusedTicketCtrl) {
          _focusAdjacentOfficeControl(boardEl, 0, "[data-run-ticket]", ["btn-add-ticket", "office-ctrl-tab-tickets"]);
        }
      } else {
        const existingById = new Map();
        Array.from(boardEl.children).forEach((child) => {
          const tid = child.getAttribute && child.getAttribute("data-ticket-id");
          if (tid) existingById.set(tid, child);
          else child.remove();
        });
        const seenIds = new Set();
        let lostFocusedRunBtn = false;
        tickets.forEach((tk, idx) => {
          const tid = String(tk.ticket_id || idx);
          seenIds.add(tid);
          const rowSig = [
            tid,
            tk.status || "todo",
            tk.title || "",
            tk.checked_out_by || tk.checkout_owner || "",
            tk.assignee_role || "",
            Array.isArray(tk.blocked_by) ? tk.blocked_by.join(",") : "",
          ].join("|");
          let rowEl = existingById.get(tid);
          if (!rowEl) {
            const tmp = h.document.createElement("div");
            tmp.innerHTML = buildOfficeTicketRowHtml(tk).trim();
            rowEl = tmp.firstElementChild;
            if (rowEl) {
              rowEl.dataset.ticketSig = rowSig;
              boardEl.appendChild(rowEl);
            }
          } else if (rowEl.dataset.ticketSig !== rowSig) {
            const patchRes = patchOfficeTicketRow(rowEl, tk);
            if (patchRes.removedFocusedRunBtn) lostFocusedRunBtn = true;
            rowEl.dataset.ticketSig = rowSig;
          }
          if (rowEl && boardEl.children[idx] !== rowEl) {
            boardEl.insertBefore(rowEl, boardEl.children[idx] || null);
          }
        });
        existingById.forEach((el, tid) => {
          if (!seenIds.has(tid)) el.remove();
        });
        if (focusedTicketCtrl) {
          if (lostFocusedRunBtn || !focusedTicketCtrl.isConnected || focusedTicketCtrl.disabled) {
            _focusAdjacentOfficeControl(boardEl, focusedTicketIdx, "[data-run-ticket]", ["btn-add-ticket", "office-ctrl-tab-tickets"]);
          } else if (h.document.activeElement !== focusedTicketCtrl && typeof focusedTicketCtrl.focus === "function") {
            focusedTicketCtrl.focus();
          }
        }
      }
    }
  }

  const routinesEl = h.document.getElementById("office-routines-list");
  const routines = Array.isArray(ctrl.routines) ? ctrl.routines : (h._lastOfficeControlSnapshot && h._lastOfficeControlSnapshot.routines) || [];
  if (routinesEl && Array.isArray(routines)) {
    const routinesSig = routines.map((rt) => [
      rt.id || "",
      rt.status || "active",
      rt.title || "",
      rt.assignee_role || "",
      rt.cadence || "daily",
      (rt.activity_gated || rt.require_workspace_activity) ? "1" : "0",
    ].join("|")).join("\n");
    if (routinesSig !== h._lastRenderedRoutinesSig || routinesEl.childElementCount === 0) {
      h._lastRenderedRoutinesSig = routinesSig;
      const focusedRoutineCtrl = (typeof h.document !== "undefined" && h.document.activeElement && routinesEl.contains(h.document.activeElement))
        ? h.document.activeElement
        : null;
      const focusedRoutineRow = focusedRoutineCtrl && focusedRoutineCtrl.closest ? focusedRoutineCtrl.closest("[data-routine-id]") : null;
      const focusedRoutineIdx = focusedRoutineRow ? Array.from(routinesEl.children).indexOf(focusedRoutineRow) : 0;

      if (routines.length === 0) {
        routinesEl.innerHTML = `<div class="text-xs text-muted">No scheduled routines yet. Routines gate automatically on workspace activity.</div>`;
        if (focusedRoutineCtrl) {
          _focusAdjacentOfficeControl(routinesEl, 0, "[data-toggle-routine], [data-check-routine]", ["btn-add-routine", "office-ctrl-tab-routines"]);
        }
      } else {
        const existingById = new Map();
        Array.from(routinesEl.children).forEach((child) => {
          const rid = child.getAttribute && child.getAttribute("data-routine-id");
          if (rid) existingById.set(rid, child);
          else child.remove();
        });
        const seenIds = new Set();
        routines.forEach((rt, idx) => {
          const rid = String(rt.id || idx);
          seenIds.add(rid);
          const rowSig = [
            rid,
            rt.status || "active",
            rt.title || "",
            rt.assignee_role || "",
            rt.cadence || "daily",
            (rt.activity_gated || rt.require_workspace_activity) ? "1" : "0",
          ].join("|");
          let rowEl = existingById.get(rid);
          if (!rowEl) {
            const tmp = h.document.createElement("div");
            tmp.innerHTML = buildOfficeRoutineRowHtml(rt).trim();
            rowEl = tmp.firstElementChild;
            if (rowEl) {
              rowEl.dataset.routineSig = rowSig;
              routinesEl.appendChild(rowEl);
            }
          } else if (rowEl.dataset.routineSig !== rowSig) {
            patchOfficeRoutineRow(rowEl, rt);
            rowEl.dataset.routineSig = rowSig;
          }
          if (rowEl && routinesEl.children[idx] !== rowEl) {
            routinesEl.insertBefore(rowEl, routinesEl.children[idx] || null);
          }
        });
        existingById.forEach((el, rid) => {
          if (!seenIds.has(rid)) el.remove();
        });
        if (focusedRoutineCtrl) {
          if (!focusedRoutineCtrl.isConnected || focusedRoutineCtrl.disabled) {
            _focusAdjacentOfficeControl(routinesEl, focusedRoutineIdx, "[data-toggle-routine], [data-check-routine]", ["btn-add-routine", "office-ctrl-tab-routines"]);
          } else if (h.document.activeElement !== focusedRoutineCtrl && typeof focusedRoutineCtrl.focus === "function") {
            focusedRoutineCtrl.focus();
          }
        }
      }
    }
  }

  
}


function _syncOfficeProgressBar(trackEl, opts) {
  if (!trackEl || typeof trackEl.setAttribute !== "function") return;
  const a11y = typeof h.window !== "undefined" ? h.window.HugurA11y : null;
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

function _syncOfficeStatusBanner(el, opts) {
  if (!el || typeof el.setAttribute !== "function") return;
  const a11y = typeof h.window !== "undefined" ? h.window.HugurA11y : null;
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

function buildOfficeDeskCardHtml(roleId, roleData, isSelected, isActiveBaton) {
  const meta = h.OFFICE_ROLE_UI[roleId] || {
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
    ? `<span class="office-desk-ticket" title="Checked-out ticket">${h.escapeHtml(roleData.active_ticket)}</span>`
    : "";

  return `
    <button type="button" class="office-desk-card ${stateCls} ${isSelected ? "selected" : ""}" data-office-role="${h.escapeHtml(roleId)}">
      <div class="office-desk-top">
        <div class="office-desk-identity">
          <div class="office-desk-avatar">${h.getOfficeRoleIconSvg(roleId)}</div>
          <div class="office-desk-name">${h.escapeHtml(displayName)}</div>
        </div>
        <div class="flex-center-gap">${activeTicket}<span class="office-desk-led" title="${h.escapeHtml(statusText)}"></span></div>
      </div>
      <div class="office-desk-task">${h.escapeHtml(taskLine)}</div>
      <div class="office-desk-meter">
        <div class="office-desk-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}" aria-label="${h.escapeHtml(displayName)} progress" aria-valuetext="${pct}% — ${h.escapeHtml(statusText)}"><div class="office-desk-bar-fill" style="width: ${pct}%;"></div></div>
        <span class="office-desk-pct">${pct}%</span>
      </div>
      <div class="office-desk-footer">
        <span class="office-desk-model" title="${h.escapeHtml(usedModel)}">${h.escapeHtml(usedModel)}</span>
        <span>${h.escapeHtml(statusText)}${workingDots}${batonMark}</span>
      </div>
    </button>
  `;
}

function renderOfficeWires(handoff, opts = {}) {
  const svg = h.document.getElementById("office-wires-svg");
  const layer = h.document.getElementById("office-wires-layer");
  const pmRow = h.document.getElementById("office-pm-row");
  const floorGrid = h.document.getElementById("office-floor-grid");
  const chipEl = h.document.getElementById("office-handoff-chip");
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
  if (!opts.force && wireSig === h._lastOfficeWireSig) return;
  h._lastOfficeWireSig = wireSig;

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
      const fShort = (h.OFFICE_ROLE_UI[fromRole] || {}).badge || fromRole.toUpperCase();
      const tShort = toRole === "user" ? "YOU" : ((h.OFFICE_ROLE_UI[toRole] || {}).badge || toRole.toUpperCase());
      const actionLabel = typeof h.formatPerformativeLabel === "function" ? h.formatPerformativeLabel(perf) : perf;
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

function renderOfficeRoleInspector(state) {
  const roles = (state && state.roles) || {};
  const roleId = h._selectedOfficeRole && roles[h._selectedOfficeRole] ? h._selectedOfficeRole : "project_manager";
  const r = roles[roleId] || {};
  const meta = h.OFFICE_ROLE_UI[roleId] || { badge: roleId.toUpperCase(), fullTitle: roleId };

  const badgeEl = h.document.getElementById("office-insp-role-badge");
  const titleEl = h.document.getElementById("office-insp-title");
  const metaEl = h.document.getElementById("office-insp-meta");
  const statusEl = h.document.getElementById("office-insp-status");
  const pctEl = h.document.getElementById("office-insp-pct");
  const actionEl = h.document.getElementById("office-insp-action");
  const charterEl = h.document.getElementById("office-insp-charter");
  const skillsEl = h.document.getElementById("office-insp-skills");
  const pauseBtn = h.document.getElementById("btn-office-toggle-pause");
  const artsEl = h.document.getElementById("office-insp-artifacts");
  const thoughtsEl = h.document.getElementById("office-insp-thoughts");

  const nextBadge = r.badge || meta.badge;
  if (badgeEl && badgeEl.textContent !== nextBadge) badgeEl.textContent = nextBadge;
  const nextTitle = r.title || meta.fullTitle;
  if (titleEl && titleEl.textContent !== nextTitle) titleEl.textContent = nextTitle;
  const modelText = r.actual_model_used && r.actual_model_used !== r.assigned_model
    ? `${r.actual_model_used} (fallback from ${r.assigned_model || "local"})`
    : (r.actual_model_used || r.assigned_model || "auto");
  const repLine = r.reports_to ? ` · Reports to: ${r.reports_to}` : " · Root Lead";
  const tktLine = r.active_ticket ? ` · Ticket: ${r.active_ticket}` : "";
  const nextMeta = `Model: ${modelText}${repLine}${tktLine}`;
  if (metaEl && metaEl.textContent !== nextMeta) metaEl.textContent = nextMeta;
  const isPaused = r.lifecycle_state === "paused" || String(r.status || "").toUpperCase() === "PAUSED";
  const nextPauseTxt = isPaused ? "Resume Desk" : "Pause Desk";
  if (pauseBtn && pauseBtn.textContent !== nextPauseTxt) pauseBtn.textContent = nextPauseTxt;
  const nextCharter = r.charter ? `Charter: ${r.charter}` : "";
  if (charterEl && charterEl.textContent !== nextCharter) charterEl.textContent = nextCharter;
  if (skillsEl) {
    const sk = Array.isArray(r.desired_skills) ? r.desired_skills : [];
    const skSig = sk.join("|");
    if (skillsEl.dataset.officeSig !== skSig) {
      skillsEl.dataset.officeSig = skSig;
      skillsEl.innerHTML = `<span class="office-inspector-sublabel" style="margin:0;">Skills:</span>` + (
        sk.length > 0
          ? sk.map((s) => `<span class="office-skill-chip">${h.escapeHtml(s)}</span>`).join("")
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
        ? arts.map((a) => `<span class="office-artifact-chip">${h.escapeHtml(a)}</span>`).join("")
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
        const frag = h.document.createDocumentFragment();
        for (let i = prevCount; i < thoughts.length; i += 1) {
          const div = h.document.createElement("div");
          div.className = "office-thought-item";
          div.textContent = String(thoughts[i] || "");
          frag.appendChild(div);
        }
        thoughtsEl.appendChild(frag);
      } else {
        thoughtsEl.innerHTML = thoughts.length > 0
          ? thoughts.map((th) => `<div class="office-thought-item">${h.escapeHtml(th)}</div>`).join("")
          : `<div class="text-xs text-muted">Waiting for task steps or thoughts from ${h.escapeHtml(meta.shortTitle || roleId)}...</div>`;
      }
      thoughtsEl.dataset.officeSig = thoughtsSig;
      thoughtsEl.dataset.officeRole = roleId;
      thoughtsEl.dataset.thoughtCount = String(thoughts.length);
      thoughtsEl.dataset.firstThought = thoughts.length > 0 ? String(thoughts[0] || "") : "";
      thoughtsEl.scrollTop = thoughtsEl.scrollHeight;
    }
  }
}

function ensureOfficeDeskListeners(pmRow, floorGrid) {
  if (h._officeDeskListenersBound) return;
  h._officeDeskListenersBound = true;
  const onDeskClick = (ev) => {
    const card = ev.target && ev.target.closest ? ev.target.closest(".office-desk-card[data-office-role]") : null;
    if (!card) return;
    const rid = card.getAttribute("data-office-role");
    if (!rid) return;
    h._selectedOfficeRole = rid;
    h._officeAutoFollow = false;
    const af = h.document.getElementById("office-auto-follow");
    if (af) af.checked = false;
    if (h._lastOfficeState) {
      renderVirtualOfficeStage(h._lastOfficeState);
    }
  };
  if (pmRow) pmRow.addEventListener("click", onDeskClick);
  if (floorGrid) floorGrid.addEventListener("click", onDeskClick);
}

function patchOfficeDeskCardInContainer(container, roleId, roleData, isSelected, isActiveBaton, targetIdx) {
  const meta = h.OFFICE_ROLE_UI[roleId] || {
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
    const tmp = h.document.createElement("div");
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
          tktEl = h.document.createElement("span");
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
      footerEl.lastElementChild.innerHTML = `${h.escapeHtml(statusText)}${workingDots}${batonMark}`;
    }
  }

  if (card && typeof targetIdx === "number" && container.children[targetIdx] !== card) {
    container.insertBefore(card, container.children[targetIdx] || null);
  }
  return card;
}

function renderVirtualOfficeStage(state, opts = {}) {
  const pmRow = h.document.getElementById("office-pm-row");
  const floorGrid = h.document.getElementById("office-floor-grid");
  if (!pmRow || !floorGrid || !state) return;

  h._lastOfficeState = state;
  ensureOfficeDeskListeners(pmRow, floorGrid);

  const statusUpper = String(state.status || "IDLE").toUpperCase();
  const isRunning = statusUpper === "RUNNING";
  const activeRole = state.active_role || "project_manager";

  if (h._officeAutoFollow && isRunning && activeRole) {
    h._selectedOfficeRole = activeRole;
  }

  const isSprintError = statusUpper === "FAILED" || statusUpper === "CANCELLED";
  const badgeEl = h.document.getElementById("office-overall-status");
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
  const pctEl = h.document.getElementById("office-overall-pct");
  const barEl = h.document.getElementById("office-overall-bar-fill");
  const overallTrackEl = h.document.getElementById("office-overall-progress-track") || (barEl && barEl.parentElement);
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

  const cancelBtn = h.document.getElementById("btn-office-cancel-run");
  if (cancelBtn) {
    cancelBtn.classList.toggle("hidden", !isRunning || !h._activeOfficeRunId);
  }

  const policyEl = h.document.getElementById("office-policy-pill");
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

  const batonEl = h.document.getElementById("office-baton-label");
  if (batonEl) {
    const activeMeta = (h.OFFICE_ROLE_UI[activeRole] || {}).shortTitle || activeRole;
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
      const a11y = typeof h.window !== "undefined" ? h.window.HugurA11y : null;
      if (!isSprintError && (isRunning || statusUpper === "COMPLETED") && a11y && typeof a11y.announceStatus === "function") {
        a11y.announceStatus(nextBaton);
      }
    }
  }

  const orgChartSnap = (state.office_control && state.office_control.org_chart) || state.org_chart ||
    (h._lastOfficeControlSnapshot && h._lastOfficeControlSnapshot.org_chart) || null;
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
  h.syncOfficeRosterSelectors(orgChartSnap || roles);

  patchOfficeDeskCardInContainer(
    pmRow,
    "project_manager",
    roles.project_manager || {},
    h._selectedOfficeRole === "project_manager",
    activeRole === "project_manager" && isRunning,
    0
  );
  Array.from(pmRow.children).forEach((ch) => {
    if (ch.getAttribute && ch.getAttribute("data-office-role") !== "project_manager") {
      ch.remove();
    }
  });

  const extraRoles = Object.keys(roles).filter((rid) => rid !== "project_manager" && !h.OFFICE_DESK_ORDER.includes(rid));
  const floorOrder = h.OFFICE_DESK_ORDER.concat(extraRoles);
  const floorOrderSet = new Set(floorOrder);
  floorOrder.forEach((rid, idx) => {
    patchOfficeDeskCardInContainer(
      floorGrid,
      rid,
      roles[rid] || {},
      h._selectedOfficeRole === rid,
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

  const bud = state.budget || (h._lastOfficeControlSnapshot && h._lastOfficeControlSnapshot.budget) || {};
  const bTextEl = h.document.getElementById("office-budget-text");
  const bFillEl = h.document.getElementById("office-budget-fill");
  const bPillEl = h.document.getElementById("office-budget-status");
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
    const budgetTrackEl = h.document.getElementById("office-budget-progress-track") || (bFillEl && bFillEl.parentElement);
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
    tickets: state.tickets || (h._lastOfficeControlSnapshot && h._lastOfficeControlSnapshot.tickets) || {},
    routines: (state.office_control || {}).routines || (h._lastOfficeControlSnapshot && h._lastOfficeControlSnapshot.routines),
    para_memory: (state.office_control || {}).para || (state.office_control || {}).para_memory || (h._lastOfficeControlSnapshot && h._lastOfficeControlSnapshot.para_memory),
  });

  renderOfficeRoleInspector(state);

  const handoff = state.current_handoff || null;
  const handoffKey = handoff
    ? `${handoff.from_role || ""}|${handoff.to_role || ""}|${handoff.performative || ""}|${String(handoff.label || "").slice(0, 64)}`
    : "";
  const layoutKey = floorOrder.join(",");
  if (opts.forceWires || handoffKey !== h._lastOfficeWireHandoffKey || layoutKey !== h._lastOfficeWireLayoutKey) {
    h._lastOfficeWireHandoffKey = handoffKey;
    h._lastOfficeWireLayoutKey = layoutKey;
    h.renderOfficeWires(handoff, { force: Boolean(opts.forceWires) });
  }
}



function patchAgencyDirectoryCard(card, ag) {
  const agId = String(ag.id || ag.short_alias || "");
  const handle = ag.short_alias || ag.id;
  const staffed = h.isCatalogAgentStaffed(ag);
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
        staffedEl = h.document.createElement("span");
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
    const hireFocused = typeof h.document !== "undefined" && h.document.activeElement === hireBtn;
    const nextLabel = staffed ? "Staffed in Office" : "Hire to Office";
    if (hireBtn.textContent !== nextLabel) hireBtn.textContent = nextLabel;
    if (Boolean(hireBtn.disabled) !== staffed) hireBtn.disabled = staffed;
    if (staffed && hireFocused) {
      const chatBtn = card.querySelector(".btn-use-agency-chat");
      if (chatBtn && typeof chatBtn.focus === "function") chatBtn.focus();
    }
  }
}

function createAgencyDirectoryCard(ag) {
  const agId = String(ag.id || ag.short_alias || "");
  const handle = ag.short_alias || ag.id;
  const staffed = h.isCatalogAgentStaffed(ag);
  const card = h.document.createElement("div");
  card.className = "skill-card agency-role-card";
  card.setAttribute("data-agency-id", agId);
  card._agencyData = ag;
  card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-title-group">
            <span class="skill-name">${h.escapeHtml(ag.name)}</span>
            <span class="skill-cat font-mono-target">@${h.escapeHtml(handle)} &bull; ${h.escapeHtml(ag.division || "")}</span>
          </div>
        </div>
        <div class="flex-center-gap">
          ${staffed ? `<span class="office-staffed-badge">Staffed</span>` : ""}
          <span class="skill-usage-badge agency">${h.escapeHtml(ag.nexus_role || "specialist")}</span>
        </div>
      </div>
      <div class="skill-desc">${h.escapeHtml(ag.description || "")}</div>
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
    h.switchTab("chat");
    if (h.chatInput) {
      const existing = h.chatInput.value.trim();
      h.chatInput.value = existing ? `${existing} @${curHandle} ` : `@${curHandle} `;
      h.chatInput.focus();
      h.chatInput.setSelectionRange(h.chatInput.value.length, h.chatInput.value.length);
    }
    h.showToast(`Inserted @${curHandle} into Chat. Add your prompt or mention additional agents.`, "info");
  });
  card.querySelector(".btn-clone-agency-preset").addEventListener("click", () => {
    const cur = card._agencyData || ag;
    if (typeof h.cloneAgencyRoleIntoPresetDrawer === "function") {
      h.cloneAgencyRoleIntoPresetDrawer(cur.id);
    }
  });
  card.querySelector(".btn-activate-agency-skill").addEventListener("click", async (e) => {
    const cur = card._agencyData || ag;
    const curHandle = cur.short_alias || cur.id;
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await h.fetch(`${h.API_BASE}/api/agents/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: cur.id, enabled: true }),
      });
      const d = await res.json();
      if (d.success) {
        h.showToast(d.message || `Activated @${curHandle}`, "success", "Agency Skill Saved");
        btn.textContent = "Activated";
        h.invalidateSkillsCache();
      } else {
        h.showToast(d.error || "Failed to activate agent", "error");
        btn.disabled = false;
      }
    } catch (err) {
      h.showToast(`Failed to activate: ${err.message}`, "error");
      btn.disabled = false;
    }
  });
  card.querySelector(".btn-hire-agency-office").addEventListener("click", async (e) => {
    const cur = card._agencyData || ag;
    const btn = e.currentTarget;
    if (btn.disabled) return;
    const hadFocus = typeof h.document !== "undefined" && h.document.activeElement === btn;
    btn.disabled = true;
    btn.textContent = "Hiring...";
    const payload = h.buildCatalogHirePayload(cur, "project_manager");
    try {
      const res = await h.fetch(`${h.API_BASE}/api/team/hire`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const d = await res.json().catch(() => ({}));
      if (d.success) {
        if (d.org_chart) h.syncOfficeRosterSelectors(d.org_chart);
        h.showToast(`Added ${payload.title} to the Virtual Software Office.`, "success", "Specialist Hired");
        btn.textContent = "Staffed in Office";
        btn.disabled = true;
        renderAgencyDirectory();
        if (
          hadFocus ||
          (typeof h.document !== "undefined" && (h.document.activeElement === btn || h.document.activeElement === h.document.body))
        ) {
          const chatBtn = card.querySelector(".btn-use-agency-chat");
          if (chatBtn && chatBtn.isConnected && typeof chatBtn.focus === "function") {
            chatBtn.focus();
          }
        }
        await Promise.all([h.fetchOfficeStatusOnce(h._activeOfficeRunId, ""), h.fetchOfficeControlPlane(), h.loadTeamRoster()]);
      } else {
        h.showToast(d.error || "Failed to hire specialist into office.", "error");
        btn.disabled = false;
        btn.textContent = "Hire to Office";
        if (hadFocus && typeof btn.focus === "function") btn.focus();
      }
    } catch (err) {
      h.showToast(`Failed to hire specialist: ${err.message}`, "error");
      btn.disabled = false;
      btn.textContent = "Hire to Office";
      if (hadFocus && typeof btn.focus === "function") btn.focus();
    }
  });
  return card;
}

function renderAgencyDirectory() {
  const grid = h.document.getElementById("agency-catalog-grid");
  if (!grid) return;
  const searchEl = h.document.getElementById("agency-search-input");
  const divEl = h.document.getElementById("agency-division-filter");
  const q = searchEl ? searchEl.value : "";
  const div = divEl ? divEl.value : "all";
  const matches = h.getFilteredAgencyAgents(q, div, 90);

  const focusedEl = (typeof h.document !== "undefined" && h.document.activeElement && grid.contains(h.document.activeElement))
    ? h.document.activeElement
    : null;
  const focusedCard = focusedEl && focusedEl.closest ? focusedEl.closest(".agency-role-card[data-agency-id]") : null;
  const focusedCardIdx = focusedCard ? Array.from(grid.children).indexOf(focusedCard) : 0;

  if (matches.length === 0) {
    let emptyEl = grid.querySelector('[data-agency-empty="1"]');
    Array.from(grid.children).forEach((child) => {
      if (child !== emptyEl) child.remove();
    });
    if (!emptyEl) {
      emptyEl = h.document.createElement("div");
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
  const frag = h.document.createDocumentFragment();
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
    } else if (h.document.activeElement !== focusedEl && typeof focusedEl.focus === "function") {
      focusedEl.focus();
    }
  }
}



    return {
      _focusAdjacentOfficeControl,
      buildOfficeTicketRowHtml,
      patchOfficeTicketRow,
      patchOfficeRoutineRow,
      renderOfficeControlPanes,
      _syncOfficeProgressBar,
      renderVirtualOfficeStage,
      patchAgencyDirectoryCard,
      renderAgencyDirectory,
    };
  }

  let _defaultInstance = null;
  function bindHost(host) {
    _defaultInstance = createVirtualOfficeUi(host);
    return _defaultInstance;
  }

  return {
    createVirtualOfficeUi,
    bindHost,
    get instance() {
      if (!_defaultInstance) _defaultInstance = createVirtualOfficeUi(root);
      return _defaultInstance;
    },
  };
});
