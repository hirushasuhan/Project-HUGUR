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

    _getApiBase() {
      if (global.__HUGUR_API_BASE__) return String(global.__HUGUR_API_BASE__).replace(/\/+$/, "");
      if (typeof global.API_BASE === "string" && global.API_BASE) return global.API_BASE.replace(/\/+$/, "");
      if (global.location && String(global.location.protocol || "").startsWith("http")) return "";
      return "http://127.0.0.1:8765";
    },

    _headers(extra) {
      // X-PAI-Token is injected automatically by app.js's private-scope window.fetch wrapper.
      return Object.assign({}, extra || {});
    },

    async _callToolWithStatus(name, args, confirm) {
      const resp = await fetch(this._getApiBase() + "/api/mcp_apps/call", {
        method: "POST",
        headers: this._headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          name: name,
          arguments: args || {},
          confirm: !!confirm,
        }),
      });
      let data = {};
      try {
        data = await resp.json();
      } catch (_) {
        data = { success: false, error: `HTTP ${resp.status}` };
      }
      return { status: resp.status, ok: resp.ok, data: data };
    },

    async _callTool(name, args, confirm) {
      const res = await this._callToolWithStatus(name, args, confirm);
      return res.data;
    },

    async _confirmIframeToolCall(toolName, toolArgs, respData) {
      if (typeof global.showPaiConfirm !== "function") {
        return false;
      }
      const activeUri = this._activeUri || "ui://unknown";
      let formattedArgs = "{}";
      try {
        formattedArgs = JSON.stringify(toolArgs || {}, null, 2).slice(0, 4000);
      } catch (_) {
        formattedArgs = String(toolArgs || "");
      }
      return Boolean(
        await global.showPaiConfirm({
          title: "Approve MCP App Action",
          badge: "MCP App",
          badgeTone: "warn",
          message: `Allow external MCP App "${activeUri}" to execute "${toolName}"?`,
          safety:
            (respData && respData.error) ||
            "Sandboxed MCP App requested a mutating host tool. Approve only if you initiated this action.",
          code: formattedArgs,
          confirmText: "Approve & Execute",
          cancelText: "Decline",
          danger: true,
        })
      );
    },

    _DEFAULT_CSP_POLICY:
      "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; frame-src 'none';",

    _normalizeCspHeader(cspHeader) {
      if (typeof cspHeader !== "string") return this._DEFAULT_CSP_POLICY;
      if (/[\x00-\x1f\x7f]/.test(cspHeader)) return this._DEFAULT_CSP_POLICY;
      const trimmed = cspHeader.trim();
      if (!trimmed) return this._DEFAULT_CSP_POLICY;
      return trimmed;
    },

    _decodeHtmlAttrEntities(value) {
      return String(value || "")
        .replace(/&#x([0-9a-f]+);?/gi, (_, hex) => {
          const code = parseInt(hex, 16);
          return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : "";
        })
        .replace(/&#([0-9]+);?/g, (_, dec) => {
          const code = parseInt(dec, 10);
          return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : "";
        })
        .replace(/&amp;/gi, "&")
        .replace(/&quot;/gi, '"')
        .replace(/&apos;|&#39;/gi, "'")
        .replace(/&lt;/gi, "<")
        .replace(/&gt;/gi, ">");
    },

    _isCspMetaTag(attrSegment) {
      const s = String(attrSegment || "");
      const len = s.length;
      let idx = 0;
      while (idx < len) {
        while (idx < len && /[\s/]/.test(s[idx])) idx += 1;
        if (idx >= len) break;
        const nameStart = idx;
        while (idx < len && !/[\s=/>]/.test(s[idx])) idx += 1;
        const attrName = s.slice(nameStart, idx).toLowerCase();
        while (idx < len && /\s/.test(s[idx])) idx += 1;
        let attrVal = "";
        if (idx < len && s[idx] === "=") {
          idx += 1;
          while (idx < len && /\s/.test(s[idx])) idx += 1;
          if (idx < len && (s[idx] === '"' || s[idx] === "'")) {
            const quote = s[idx];
            idx += 1;
            const valStart = idx;
            while (idx < len && s[idx] !== quote) idx += 1;
            attrVal = s.slice(valStart, idx);
            if (idx < len && s[idx] === quote) idx += 1;
          } else {
            const valStart = idx;
            while (idx < len && !/[\s>]/.test(s[idx])) idx += 1;
            attrVal = s.slice(valStart, idx);
          }
        }
        if (attrName === "http-equiv") {
          const decoded = this._decodeHtmlAttrEntities(attrVal).trim().toLowerCase();
          if (
            decoded === "content-security-policy" ||
            decoded === "content-security-policy-report-only" ||
            decoded.includes("content-security-policy")
          ) {
            return true;
          }
        }
      }
      return false;
    },

    _injectCspMetaTokenizer(htmlStr, policy) {
      const len = htmlStr.length;
      const rawTextTags = new Set([
        "script",
        "style",
        "title",
        "textarea",
        "noscript",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
      ]);
      const inertContainerTags = new Set(["template", "svg", "math"]);
      const removeSpans = [];
      let inertDepth = 0;
      let firstHeadEnd = null;
      let firstHtmlEnd = null;
      let firstDoctypeEnd = null;

      let i = 0;
      while (i < len) {
        const lt = htmlStr.indexOf("<", i);
        if (lt === -1) break;
        i = lt;

        // Skip HTML comments (including abrupt <!--> / <!---> and unclosed comments)
        if (htmlStr.startsWith("<!--", i)) {
          if (htmlStr.startsWith("<!-->", i)) {
            i += 5;
          } else if (htmlStr.startsWith("<!--->", i)) {
            i += 6;
          } else {
            const endComment = htmlStr.indexOf("-->", i + 4);
            i = endComment === -1 ? len : endComment + 3;
          }
          continue;
        }

        // Handle <!DOCTYPE ...> and other declarations / processing instructions
        if (htmlStr[i + 1] === "!" || htmlStr[i + 1] === "?") {
          const isDoctype = /^<!doctype(?:\s|>)/i.test(htmlStr.slice(i, i + 10));
          let j = i + 2;
          let quote = null;
          while (j < len) {
            const ch = htmlStr[j];
            if (quote) {
              if (ch === quote) quote = null;
            } else if (ch === '"' || ch === "'") {
              quote = ch;
            } else if (ch === ">") {
              j += 1;
              break;
            }
            j += 1;
          }
          if (isDoctype && firstDoctypeEnd === null && j <= len && htmlStr[j - 1] === ">") {
            firstDoctypeEnd = j;
          }
          i = j;
          continue;
        }

        // Handle closing tags (track inert/foreign container nesting)
        if (htmlStr[i + 1] === "/") {
          const closeMatch = /^<\/([A-Za-z][A-Za-z0-9:-]*)/.exec(htmlStr.slice(i, i + 64));
          if (closeMatch && inertContainerTags.has(closeMatch[1].toLowerCase()) && inertDepth > 0) {
            inertDepth -= 1;
          }
          const gt = htmlStr.indexOf(">", i + 2);
          i = gt === -1 ? len : gt + 1;
          continue;
        }

        // Match opening / self-closing tag name
        const nameMatch = /^<([A-Za-z][A-Za-z0-9:-]*)/.exec(htmlStr.slice(i, i + 64));
        if (!nameMatch) {
          i += 1;
          continue;
        }
        const rawTagName = nameMatch[1];
        const tagName = rawTagName.toLowerCase();
        const attrStart = i + 1 + rawTagName.length;
        if (attrStart < len && !/[\s/>]/.test(htmlStr[attrStart])) {
          i += 1;
          continue;
        }

        // Scan to closing '>' while respecting quoted attribute values
        let j = attrStart;
        let quote = null;
        let foundGt = false;
        while (j < len) {
          const ch = htmlStr[j];
          if (quote) {
            if (ch === quote) quote = null;
          } else if (ch === '"' || ch === "'") {
            quote = ch;
          } else if (ch === ">") {
            j += 1;
            foundGt = true;
            break;
          }
          j += 1;
        }
        if (!foundGt) break;

        const selfClosing = htmlStr.slice(attrStart, j - 1).trimEnd().endsWith("/");

        if (rawTextTags.has(tagName)) {
          i = j;
          if (!selfClosing) {
            const closeRe = new RegExp("</" + tagName + "(?:[\\s/>])", "i");
            const closeMatch = closeRe.exec(htmlStr.slice(i));
            if (!closeMatch) {
              i = len;
            } else {
              const closeGt = htmlStr.indexOf(">", i + closeMatch.index + 2 + tagName.length);
              i = closeGt === -1 ? len : closeGt + 1;
            }
          }
          continue;
        }

        if (inertContainerTags.has(tagName)) {
          if (!selfClosing) {
            inertDepth += 1;
          }
          i = j;
          continue;
        }

        if (inertDepth > 0) {
          i = j;
          continue;
        }

        if (tagName === "meta") {
          const attrSegment = htmlStr.slice(attrStart, j - 1);
          if (this._isCspMetaTag(attrSegment)) {
            removeSpans.push([i, j]);
          }
        } else if (tagName === "head" && firstHeadEnd === null) {
          firstHeadEnd = j;
        } else if (tagName === "html" && firstHtmlEnd === null) {
          firstHtmlEnd = j;
        }
        i = j;
      }

      const escaped = policy
        .replace(/&/g, "&amp;")
        .replace(/"/g, "&quot;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
      const metaTag = `<meta http-equiv="Content-Security-Policy" content="${escaped}">`;

      let insertPos = 0;
      let insertText = metaTag;
      if (firstHeadEnd !== null) {
        insertPos = firstHeadEnd;
        insertText = metaTag;
      } else if (firstHtmlEnd !== null) {
        insertPos = firstHtmlEnd;
        insertText = "<head>" + metaTag + "</head>";
      } else if (firstDoctypeEnd !== null) {
        insertPos = firstDoctypeEnd;
        insertText = "<head>" + metaTag + "</head>";
      }

      const parts = [];
      let cursor = 0;
      let inserted = false;
      for (const [start, end] of removeSpans) {
        if (start < cursor) continue;
        if (!inserted && insertPos <= start) {
          parts.push(htmlStr.slice(cursor, insertPos));
          parts.push(insertText);
          parts.push(htmlStr.slice(insertPos, start));
          inserted = true;
        } else {
          parts.push(htmlStr.slice(cursor, start));
        }
        cursor = end;
      }
      if (!inserted) {
        parts.push(htmlStr.slice(cursor, insertPos));
        parts.push(insertText);
        parts.push(htmlStr.slice(insertPos));
      } else {
        parts.push(htmlStr.slice(cursor));
      }
      return parts.join("");
    },

    _injectCspMeta(rawHtml, cspHeader) {
      const htmlStr = String(rawHtml || "");
      const policy = this._normalizeCspHeader(cspHeader);

      if (typeof global.DOMParser === "function") {
        const parser = new global.DOMParser();
        const doc = parser.parseFromString(htmlStr, "text/html");
        if (doc && doc.documentElement) {
          const metas = Array.from(doc.querySelectorAll("meta[http-equiv]"));
          for (const meta of metas) {
            const equiv = String(meta.getAttribute("http-equiv") || "").trim().toLowerCase();
            if (
              equiv === "content-security-policy" ||
              equiv === "content-security-policy-report-only" ||
              equiv.includes("content-security-policy")
            ) {
              meta.remove();
            }
          }
          let head = doc.head;
          if (!head) {
            head = doc.createElement("head");
            doc.documentElement.insertBefore(head, doc.documentElement.firstChild);
          }
          const hostMeta = doc.createElement("meta");
          hostMeta.setAttribute("http-equiv", "Content-Security-Policy");
          hostMeta.setAttribute("content", policy);
          head.insertBefore(hostMeta, head.firstChild);
          const doctypePrefix = doc.doctype && doc.doctype.name ? "<!DOCTYPE " + doc.doctype.name + ">\n" : "";
          return doctypePrefix + doc.documentElement.outerHTML;
        }
      }

      return this._injectCspMetaTokenizer(htmlStr, policy);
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
          const toolName = String(msg.params.name || "").trim();
          const toolArgs =
            msg.params.arguments && typeof msg.params.arguments === "object"
              ? msg.params.arguments
              : {};
          try {
            // T50: Ignore untrusted iframe confirm flag; always send confirm: false first.
            let { status, data } = await this._callToolWithStatus(toolName, toolArgs, false);
            if (status === 403 && data && data.needs_confirmation === true) {
              const approved = await this._confirmIframeToolCall(toolName, toolArgs, data);
              if (!approved) {
                if (this._iframeEl && this._iframeEl.contentWindow) {
                  this._iframeEl.contentWindow.postMessage(
                    {
                      jsonrpc: "2.0",
                      id: msg.id,
                      error: { code: 403, message: "Action declined by user." },
                    },
                    "*"
                  );
                }
                return;
              }
              ({ status, data } = await this._callToolWithStatus(toolName, toolArgs, true));
            }
            if (this._iframeEl && this._iframeEl.contentWindow) {
              this._iframeEl.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: data }, "*");
            }
          } catch (err) {
            if (this._iframeEl && this._iframeEl.contentWindow) {
              this._iframeEl.contentWindow.postMessage(
                { jsonrpc: "2.0", id: msg.id, error: { message: String(err) } },
                "*"
              );
            }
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
        matCard.appendChild(_el("strong", "hw-panel-label", "Live llama.cpp Runtime Slots (/slots)"));
        const pre = _el("pre", "hw-fit-meta", JSON.stringify(slots, null, 2));
        pre.style.whiteSpace = "pre-wrap";
        matCard.appendChild(pre);
      }
      container.appendChild(matCard);
    },

    _renderBuiltinJsonPane(container, uri, payload) {
      container.replaceChildren();
      const card = _el("div", "hw-panel-card");
      card.appendChild(_el("strong", "hw-panel-label", uri));
      if (uri === "ui://hugur/desktop-autonomy-live") {
        const stopBtn = _el("button", "btn btn-secondary btn-sm", "Emergency Abort Loop");
        stopBtn.type = "button";
        stopBtn.addEventListener("click", async () => {
          await this._callTool("desktop_abort", {}, true);
          stopBtn.textContent = "Abort Signal Dispatched";
        });
        card.appendChild(stopBtn);
      }
      const pre = _el("pre", "hw-fit-meta", JSON.stringify(payload || {}, null, 2));
      pre.style.whiteSpace = "pre-wrap";
      pre.style.wordBreak = "break-word";
      card.appendChild(pre);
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
        this._iframeEl.srcdoc = this._injectCspMeta(res.html, res.csp_header);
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
})(typeof window !== "undefined" ? window : globalThis);
