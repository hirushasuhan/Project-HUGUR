/**
 * HUGUR Studio SEP-1865 MCP Apps Host Bridge (`ui://` Aux Pane Renderer)
 * - Built-in `ui://hugur/*` workstation panes render via safe monochrome Studio DOM builders
 *   matching Light/Dark themes automatically and avoiding Tauri 2 inline srcdoc CSP blocks.
 * - Custom external `ui://` resources continue using `<iframe sandbox="allow-scripts">`
 *   without `allow-same-origin`, forwarding JSON-RPC `tools/call` via `X-PAI-Token`.
 */
(function (global) {
  "use strict";

  function _el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function _row(label, value) {
    const r = _el("div", "hw-panel-row");
    r.appendChild(_el("span", "hw-panel-label", label));
    r.appendChild(_el("span", "hw-panel-val", value));
    return r;
  }

  const Host = {
    _panelEl: null,
    _nativeEl: null,
    _iframeEl: null,
    _activeUri: null,
    _latestPayload: null,

    _getToken() {
      return global.PAI_BRIDGE_TOKEN || global.__HUGUR_BRIDGE_TOKEN__ || "";
    },

    _getApiBase() {
      if (global.__HUGUR_API_BASE__) return String(global.__HUGUR_API_BASE__).replace(/\/+$/, "");
      if (typeof global.API_BASE === "string" && global.API_BASE) return global.API_BASE.replace(/\/+$/, "");
      if (global.location && String(global.location.protocol || "").startsWith("http")) return "";
      return "http://127.0.0.1:8765";
    },

    _headers(extra) {
      const h = Object.assign({}, extra || {});
      const tok = this._getToken();
      if (tok) h["X-PAI-Token"] = tok;
      return h;
    },

    async _callTool(name, args, confirm) {
      const resp = await fetch(this._getApiBase() + "/api/mcp_apps/call", {
        method: "POST",
        headers: this._headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          name: name,
          arguments: args || {},
          confirm: !!confirm,
        }),
      });
      return resp.json();
    },

    _ensureDrawer() {
      if (this._panelEl) return this._panelEl;
      const drawer = _el("aside", "hugur-aux-drawer");
      drawer.id = "hugur-mcp-app-drawer";

      const hdr = _el("div", "hugur-aux-drawer-hdr");
      const titleSpan = _el("strong", "hugur-aux-drawer-title", "Workstation Aux Pane");
      titleSpan.id = "hugur-mcp-app-title";
      const closeBtn = _el("button", "btn btn-secondary btn-sm", "Close");
      closeBtn.type = "button";
      closeBtn.onclick = () => this.closePane();
      hdr.appendChild(titleSpan);
      hdr.appendChild(closeBtn);

      const nativeBody = _el("div", "hugur-aux-drawer-body");
      nativeBody.id = "hugur-mcp-aux-native";

      const frame = document.createElement("iframe");
      frame.className = "hugur-aux-iframe hidden";
      frame.setAttribute("sandbox", "allow-scripts");

      drawer.appendChild(hdr);
      drawer.appendChild(nativeBody);
      drawer.appendChild(frame);
      document.body.appendChild(drawer);

      this._panelEl = drawer;
      this._nativeEl = nativeBody;
      this._iframeEl = frame;

      global.addEventListener("message", async (ev) => {
        if (!this._iframeEl || ev.source !== this._iframeEl.contentWindow) return;
        const msg = ev.data || {};
        if (msg.method === "tools/call" && msg.params) {
          try {
            const data = await this._callTool(msg.params.name, msg.params.arguments || {}, !!msg.params.confirm);
            this._iframeEl.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: data }, "*");
          } catch (err) {
            this._iframeEl.contentWindow.postMessage(
              { jsonrpc: "2.0", id: msg.id, error: { message: String(err) } },
              "*"
            );
          }
        }
      });

      return drawer;
    },

    _renderHardwareInspector(container, d) {
      container.replaceChildren();
      const data = d && typeof d === "object" ? d : {};
      const cpu = data.cpu || {};
      const mem = data.memory || {};
      const gpus = (data.gpu && data.gpu.gpus) || [];
      const g0 = gpus[0] || {};
      const budget = data.budget || {};
      const prof = data.profile || "auto_balanced";

      // Header Status Card
      const statusCard = _el("div", "hw-panel-card");
      const topRow = _el("div", "hw-panel-row");
      topRow.appendChild(_el("span", "hw-panel-label", "Compute & Memory Tier"));
      const tierBadge = _el(
        "span",
        "badge " + (budget.compute_tier === "COMPRESSED" ? "badge-unverified" : "badge-info"),
        (budget.compute_tier || "BALANCED") + (data.wddm_spillover_risk ? " | WDDM SPILL RISK" : "")
      );
      topRow.appendChild(tierBadge);
      statusCard.appendChild(topRow);

      const isaOn = Object.keys(cpu.isa || {}).filter((k) => cpu.isa[k]);
      statusCard.appendChild(
        _row(
          "CPU / SIMD ISA",
          `${cpu.physical_cores || "?"}C/${cpu.logical_cores || "?"}T · Load ${cpu.load_pct != null ? cpu.load_pct + "%" : "n/a"}${isaOn.length ? " [" + isaOn.join(",").toUpperCase() + "]" : ""}`
        )
      );

      const availMb = mem.avail_phys_mb != null ? Number(mem.avail_phys_mb) : null;
      const totMb = mem.total_phys_mb != null ? Number(mem.total_phys_mb) : null;
      const ramPct = Math.min(100, Math.max(0, Number(mem.memory_load_pct || 0)));
      statusCard.appendChild(
        _row(
          "Physical RAM & Commit",
          `${availMb != null ? Math.round(availMb) : "?"} / ${totMb != null ? Math.round(totMb) : "?"} MB Free · Commit ${mem.commit_pct != null ? mem.commit_pct + "%" : "n/a"}`
        )
      );
      const ramTrack = _el("div", "hw-meter-track");
      const ramFill = _el("div", "hw-meter-fill" + (ramPct >= 88 ? " danger" : ramPct >= 75 ? " warn" : ""));
      ramFill.style.width = ramPct.toFixed(1) + "%";
      ramTrack.appendChild(ramFill);
      statusCard.appendChild(ramTrack);

      const gpuStr = g0.name
        ? `${g0.name} (${g0.vram_free_mb ?? "?"} / ${g0.vram_total_mb ?? "?"} MB Free${g0.temp_c != null ? ", " + g0.temp_c + "°C" : ""})`
        : "Integrated / Shared Graphics";
      statusCard.appendChild(_row("Primary GPU / VRAM", gpuStr));
      const vPct =
        g0.vram_total_mb && g0.vram_used_mb != null
          ? Math.min(100, Math.max(0, (Number(g0.vram_used_mb) * 100) / Number(g0.vram_total_mb)))
          : 0;
      const vramTrack = _el("div", "hw-meter-track");
      const vramFill = _el("div", "hw-meter-fill" + (vPct >= 90 ? " danger" : vPct >= 75 ? " warn" : ""));
      vramFill.style.width = vPct.toFixed(1) + "%";
      vramTrack.appendChild(vramFill);
      statusCard.appendChild(vramTrack);

      if (Array.isArray(g0.compute_processes) && g0.compute_processes.length > 0) {
        const procNames = g0.compute_processes.map((p) => `${p.name || "pid-" + p.pid} (${p.vram_mb ?? "?"} MB)`).join(", ");
        statusCard.appendChild(_row("Active GPU Processes", procNames));
      }
      container.appendChild(statusCard);

      // Tuning Profile & Actions Card
      const ctrlCard = _el("div", "hw-panel-card");
      const profRow = _el("div", "hw-panel-row");
      profRow.appendChild(_el("label", "hw-panel-label", "KV & Context Profile"));
      const profSel = _el("select", "select-field");
      profSel.style.cssText = "font-size:12px;padding:4px 8px;min-width:190px;";
      [
        ["auto_balanced", "Auto Balanced"],
        ["max_context", "Max Context (q8_0 KV)"],
        ["max_speed", "Max Decode Speed"],
        ["qlora_training_guard", "QLoRA Training Guard"],
      ].forEach(([val, lbl]) => {
        const opt = document.createElement("option");
        opt.value = val;
        opt.textContent = lbl;
        if (val === prof) opt.selected = true;
        profSel.appendChild(opt);
      });
      profRow.appendChild(profSel);
      ctrlCard.appendChild(profRow);

      const btnRow = _el("div", "flex-center-gap");
      const btnRefresh = _el("button", "btn btn-primary btn-sm", "Refresh Live Probes");
      btnRefresh.type = "button";
      const btnReclaim = _el("button", "btn btn-secondary btn-sm", "Reclaim Idle VRAM / RAM");
      btnReclaim.type = "button";
      btnRow.appendChild(btnRefresh);
      btnRow.appendChild(btnReclaim);
      ctrlCard.appendChild(btnRow);

      const statusMsg = _el("div", "hw-advisory-banner" + (data.advisories && data.advisories.length ? " warn" : ""));
      statusMsg.textContent =
        (data.advisories && data.advisories.length ? data.advisories.join(" | ") : "Hardware headroom nominal. KV cache auto-tuning active.");
      ctrlCard.appendChild(statusMsg);

      const reloadAll = async (selectedProf) => {
        btnRefresh.disabled = true;
        btnRefresh.textContent = "Probing...";
        try {
          const p = selectedProf || profSel.value || "auto_balanced";
          const [deepRes, fitRes] = await Promise.all([
            fetch(this._getApiBase() + "/api/hardware/deep_status", { headers: this._headers() }),
            fetch(this._getApiBase() + "/api/hardware/model_fit_matrix?profile=" + encodeURIComponent(p), { headers: this._headers() }),
          ]);
          const deepJson = await deepRes.json();
          const fitJson = await fitRes.json();
          const nextPayload = Object.assign({}, deepJson.deep_hardware || {}, {
            profile: p,
            sidecar_slots: (deepJson.sidecar_telemetry && deepJson.sidecar_telemetry.slots) || [],
            fit_matrix: fitJson.matrix || [],
          });
          this._latestPayload = nextPayload;
          this._renderHardwareInspector(container, nextPayload);
          if (typeof global.loadDoctorTelemetry === "function") {
            global.loadDoctorTelemetry();
          }
        } catch (err) {
          statusMsg.classList.add("warn");
          statusMsg.textContent = "Probe error: " + (err && err.message ? err.message : String(err));
        } finally {
          btnRefresh.disabled = false;
          btnRefresh.textContent = "Refresh Live Probes";
        }
      };

      profSel.addEventListener("change", async () => {
        const nextProf = profSel.value;
        try {
          const res = await fetch(this._getApiBase() + "/api/hardware/tune_profile", {
            method: "POST",
            headers: this._headers({ "Content-Type": "application/json" }),
            body: JSON.stringify({ profile: nextProf }),
          });
          const jr = await res.json();
          if (!res.ok || !jr.success) throw new Error(jr.error || "Profile update failed");
          await reloadAll(nextProf);
          if (typeof global.showToast === "function") {
            global.showToast(`Hardware tuning profile set to ${nextProf}`, "success");
          }
        } catch (err) {
          statusMsg.classList.add("warn");
          statusMsg.textContent = "Profile update failed: " + (err && err.message ? err.message : String(err));
        }
      });

      btnRefresh.addEventListener("click", () => reloadAll(profSel.value));

      btnReclaim.addEventListener("click", async () => {
        btnReclaim.disabled = true;
        btnReclaim.textContent = "Reclaiming...";
        try {
          const res = await this._callTool("reclaim_idle_memory", {}, true);
          const sc = (res && res.structuredContent) || res || {};
          const freed = sc.evicted_models ? `Evicted ${sc.evicted_models.length} idle model(s). ` : "";
          statusMsg.textContent = `${freed}Memory reclaim completed cleanly.`;
          await reloadAll(profSel.value);
        } catch (err) {
          statusMsg.classList.add("warn");
          statusMsg.textContent = "Reclaim error: " + (err && err.message ? err.message : String(err));
        } finally {
          btnReclaim.disabled = false;
          btnReclaim.textContent = "Reclaim Idle VRAM / RAM";
        }
      });

      container.appendChild(ctrlCard);

      // Local Model KV-Cache & Fit Matrix Card
      const matCard = _el("div", "hw-panel-card");
      matCard.appendChild(_el("strong", "hw-panel-label", "Local Model KV-Cache & Context Fit Matrix"));
      const matrix = Array.isArray(data.fit_matrix) ? data.fit_matrix : [];
      if (matrix.length === 0) {
        matCard.appendChild(_el("div", "hw-fit-meta", "No local GGUF/Ollama models detected yet. Click Refresh Live Probes after pulling a model."));
      } else {
        matrix.slice(0, 10).forEach((m) => {
          const item = _el("div", "hw-fit-row");
          const top = _el("div", "hw-fit-row-top");
          top.appendChild(_el("strong", "", m.model_id || m.name || "model"));
          const fitBadge = _el(
            "span",
            "badge " + (m.fit_mode === "GPU_FULL" ? "badge-verified" : m.fit_mode === "LOW_HEADROOM_WARN" ? "badge-contradicted" : "badge-unverified"),
            m.fit_mode || "UNKNOWN"
          );
          top.appendChild(fitBadge);
          item.appendChild(top);
          item.appendChild(
            _el(
              "div",
              "hw-fit-meta",
              `ctx=${m.recommended_ctx_size ?? "?"} · kv=${m.kv_dtype || "q8_0"} (${m.kv_cache_gb ?? "?"} GB) · layers=${m.n_gpu_layers ?? "?"} · cache_ram=${m.cache_ram_mb ?? 0} MB`
            )
          );
          if (m.advisory) {
            item.appendChild(_el("div", "hw-fit-meta", m.advisory));
          }
          matCard.appendChild(item);
        });
      }

      const slots = Array.isArray(data.sidecar_slots) ? data.sidecar_slots : [];
      if (slots.length > 0) {
        matCard.appendChild(_el("strong", "hw-panel-label", "Active Model Runtime Slots"));
        slots.forEach((slot, idx) => {
          const slotId = slot && slot.id != null ? slot.id : idx;
          const stateStr = slot && typeof slot.is_processing === "boolean"
            ? (slot.is_processing ? "Processing" : "Idle")
            : (slot && slot.state ? String(slot.state) : "Ready");
          const ctxPart = slot && slot.n_ctx ? ` · Context ${slot.n_ctx}` : "";
          const modelPart = slot && slot.model ? ` · ${slot.model}` : "";
          matCard.appendChild(_row(`Slot ${slotId}`, `${stateStr}${ctxPart}${modelPart}`));
        });
        matCard.appendChild(this._buildRawJsonDisclosure(slots, "View raw JSON"));
      }
      container.appendChild(matCard);
    },

    _humanizeUriTitle(uri) {
      const known = {
        "ui://hugur/desktop-autonomy-live": "Desktop Automation Status",
        "ui://hugur/hardware-resource-inspector": "Hardware Resource Inspector",
        "ui://hugur/tool-firewall": "Tool Safety Log",
        "ui://hugur/mcp-status": "Connected Tool Server Status",
      };
      const raw = String(uri || "").trim();
      if (known[raw]) return known[raw];
      const slug = raw.replace(/^ui:\/\/hugur\//i, "").replace(/^ui:\/\//i, "");
      if (!slug) return "Workstation Diagnostics";
      return slug
        .split(/[\/_-]+/)
        .filter(Boolean)
        .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
        .join(" ");
    },

    _humanizeKey(key) {
      return String(key || "")
        .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
        .replace(/[_-]+/g, " ")
        .trim()
        .replace(/\b\w/g, (c) => c.toUpperCase());
    },

    _formatSummaryValue(val) {
      if (val === null || val === undefined || val === "") return "None";
      if (typeof val === "boolean") return val ? "Yes" : "No";
      if (typeof val === "number" || typeof val === "string") return String(val);
      if (Array.isArray(val)) {
        if (val.length === 0) return "None";
        if (val.every((v) => v === null || ["string", "number", "boolean"].includes(typeof v))) {
          return val.slice(0, 5).join(", ") + (val.length > 5 ? ` (+${val.length - 5} more)` : "");
        }
        return `${val.length} item${val.length === 1 ? "" : "s"}`;
      }
      if (typeof val === "object") {
        const keys = Object.keys(val);
        if (keys.length === 0) return "Empty";
        if (keys.length <= 3 && keys.every((k) => val[k] === null || ["string", "number", "boolean"].includes(typeof val[k]))) {
          return keys.map((k) => `${this._humanizeKey(k)}: ${val[k]}`).join(" · ");
        }
        return `${keys.length} field${keys.length === 1 ? "" : "s"}`;
      }
      return String(val);
    },

    _buildRawJsonDisclosure(data, summaryLabel) {
      const details = _el("details", "aux-raw-json-details");
      details.appendChild(_el("summary", "", summaryLabel || "View raw JSON"));
      const pre = _el("pre", "hw-fit-meta", JSON.stringify(data, null, 2));
      details.appendChild(pre);
      return details;
    },

    _renderBuiltinJsonPane(container, uri, payload) {
      container.replaceChildren();
      const card = _el("div", "hw-panel-card");
      card.appendChild(_el("strong", "hw-panel-label", this._humanizeUriTitle(uri)));
      if (uri === "ui://hugur/desktop-autonomy-live") {
        const stopBtn = _el("button", "btn btn-secondary btn-sm", "Emergency Abort Loop");
        stopBtn.type = "button";
        stopBtn.addEventListener("click", async () => {
          await this._callTool("desktop_abort", {}, true);
          stopBtn.textContent = "Abort Signal Dispatched";
        });
        card.appendChild(stopBtn);
      }

      const data = payload && typeof payload === "object" ? payload : {};
      const entries = Object.entries(data);
      if (entries.length === 0) {
        card.appendChild(_el("div", "hw-fit-meta", "No active diagnostic data yet."));
      } else {
        entries.slice(0, 12).forEach(([k, v]) => {
          card.appendChild(_row(this._humanizeKey(k), this._formatSummaryValue(v)));
        });
        if (entries.length > 12) {
          card.appendChild(_el("div", "hw-fit-meta", `+${entries.length - 12} additional fields available in raw JSON below.`));
        }
      }

      card.appendChild(
        this._buildRawJsonDisclosure(
          { resource: uri, data: data },
          "View raw JSON"
        )
      );
      container.appendChild(card);
    },

    async open(uri, initialPayload) {
      return this.openPane(uri, initialPayload);
    },

    async openPane(uri, initialPayload) {
      const drawer = this._ensureDrawer();
      const resp = await fetch(this._getApiBase() + "/api/mcp_apps/resource?uri=" + encodeURIComponent(uri), {
        headers: this._headers(),
      });
      if (!resp.ok) throw new Error("Failed to load MCP App resource: " + uri);
      const data = await resp.json();
      if (!data.success || !data.resource) throw new Error(data.error || "Invalid MCP App resource");
      const res = data.resource;
      document.getElementById("hugur-mcp-app-title").textContent = res.title || uri;
      this._activeUri = uri;
      this._latestPayload = initialPayload || null;
      drawer.style.display = "flex";

      if (String(uri).startsWith("ui://hugur/")) {
        this._iframeEl.classList.add("hidden");
        this._nativeEl.classList.remove("hidden");
        if (uri === "ui://hugur/hardware-resource-inspector") {
          this._renderHardwareInspector(this._nativeEl, initialPayload || {});
        } else {
          this._renderBuiltinJsonPane(this._nativeEl, uri, initialPayload || {});
        }
      } else {
        this._nativeEl.classList.add("hidden");
        this._iframeEl.classList.remove("hidden");
        this._iframeEl.onload = () => {
          if (initialPayload) {
            this.pushToolResult(initialPayload);
          }
        };
        this._iframeEl.srcdoc = res.html;
      }
    },

    pushToolResult(structuredContent) {
      this._latestPayload = structuredContent || {};
      if (this._activeUri && String(this._activeUri).startsWith("ui://hugur/") && this._nativeEl && !this._nativeEl.classList.contains("hidden")) {
        if (this._activeUri === "ui://hugur/hardware-resource-inspector") {
          this._renderHardwareInspector(this._nativeEl, this._latestPayload);
        } else {
          this._renderBuiltinJsonPane(this._nativeEl, this._activeUri, this._latestPayload);
        }
        return;
      }
      if (!this._iframeEl || !this._iframeEl.contentWindow) return;
      this._iframeEl.contentWindow.postMessage(
        {
          jsonrpc: "2.0",
          method: "ui/notifications/tool-result",
          params: { structuredContent: structuredContent || {} },
        },
        "*"
      );
    },

    closePane() {
      if (this._panelEl) {
        this._panelEl.style.display = "none";
      }
      this._activeUri = null;
    },
  };

  global.HugurMcpAppHost = Host;
})(window);
