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

  let _a11yIdSeq = 0;
  function _nextAccessibleId(prefix) {
    _a11yIdSeq += 1;
    return `${prefix || "mcp-ctrl"}-${_a11yIdSeq}`;
  }

  function _createAccessibleIconButton(opts) {
    const cfg = opts || {};
    const label = String(cfg.label || "").trim();
    if (!label) {
      throw new Error("Accessible icon button requires a non-empty label");
    }
    const btn = _el("button", cfg.className || "");
    btn.type = cfg.type || "button";
    btn.setAttribute("aria-label", label);
    btn.title = cfg.title || label;
    if (cfg.iconText) {
      const sym = _el("span", "", cfg.iconText);
      sym.setAttribute("aria-hidden", "true");
      btn.appendChild(sym);
    }
    if (typeof cfg.onClick === "function") {
      btn.addEventListener("click", cfg.onClick);
    }
    return btn;
  }

  function _createLabeledSelect(opts) {
    const cfg = opts || {};
    const labelText = String(cfg.label || "").trim();
    if (!labelText) {
      throw new Error("Labeled select requires a non-empty label");
    }
    const id = String(cfg.id || "").trim() || _nextAccessibleId(cfg.idPrefix || "mcp-select");
    const labelEl = _el("label", cfg.labelClass || "hw-panel-label", labelText);
    labelEl.htmlFor = id;
    const selectEl = _el("select", cfg.selectClass || "select-field");
    selectEl.id = id;
    if (cfg.style) {
      selectEl.style.cssText = cfg.style;
    }
    (cfg.options || []).forEach(([val, lbl]) => {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = lbl;
      if (val === cfg.selectedValue) opt.selected = true;
      selectEl.appendChild(opt);
    });
    return { labelEl, selectEl };
  }

  function _row(label, value) {
    const r = _el("div", "hw-panel-row");
    const labelEl = _el("span", "hw-panel-label", label);
    const valEl = _el("span", "hw-panel-val", value);
    r.appendChild(labelEl);
    r.appendChild(valEl);
    return { row: r, labelEl, valEl };
  }

  function _meterState(pct, dangerThreshold) {
    if (pct >= dangerThreshold) return { status: "Critical", cls: "danger" };
    if (pct >= 75) return { status: "Warning", cls: "warn" };
    return { status: "Normal", cls: "" };
  }

  function _createMeter(ariaLabel) {
    const wrap = _el("div", "hw-meter-row");
    const track = _el("div", "hw-meter-track");
    track.setAttribute("role", "meter");
    track.setAttribute("aria-valuemin", "0");
    track.setAttribute("aria-valuemax", "100");
    track.setAttribute("aria-valuenow", "0");
    track.setAttribute("aria-label", ariaLabel);
    track.setAttribute("aria-valuetext", "0% (Normal)");
    const fill = _el("div", "hw-meter-fill");
    fill.style.width = "0.0%";
    track.appendChild(fill);
    const statusEl = _el("span", "hw-meter-status", "Normal");
    wrap.appendChild(track);
    wrap.appendChild(statusEl);
    return { wrap, track, fill, statusEl };
  }

  function _patchMeter(meter, pct, dangerThreshold) {
    const clamped = Math.min(100, Math.max(0, Number(pct || 0)));
    const rounded = Math.round(clamped);
    const state = _meterState(clamped, dangerThreshold);
    meter.track.setAttribute("aria-valuenow", String(rounded));
    meter.track.setAttribute("aria-valuetext", `${rounded}% (${state.status})`);
    meter.fill.className = "hw-meter-fill" + (state.cls ? " " + state.cls : "");
    meter.fill.style.width = clamped.toFixed(1) + "%";
    meter.statusEl.className = "hw-meter-status" + (state.cls ? " " + state.cls : "");
    meter.statusEl.textContent = state.status;
  }

  const DRAWER_FOCUSABLE_SELECTOR = [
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

  const Host = {
    _panelEl: null,
    _nativeEl: null,
    _iframeEl: null,
    _titleEl: null,
    _closeBtn: null,
    _openerEl: null,
    _activeUri: null,
    _latestPayload: null,
    _previousFocus: null,
    _keydownBound: false,
    _viewCache: null,

    _isOpen() {
      return !!(this._panelEl && this._panelEl.style.display && this._panelEl.style.display !== "none");
    },

    _hasOpenModalBackdrop() {
      const modals = document.querySelectorAll(".modal-backdrop");
      for (let i = 0; i < modals.length; i++) {
        const m = modals[i];
        if (!m.classList.contains("hidden") && m.style.display !== "none") {
          return true;
        }
      }
      return false;
    },

    _getFocusableElements() {
      if (!this._panelEl) return [];
      const nodes = Array.from(this._panelEl.querySelectorAll(DRAWER_FOCUSABLE_SELECTOR));
      return nodes.filter((el) => {
        if (!el || !el.isConnected) return false;
        if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
        if (el.closest(".hidden")) return false;
        if (el.getAttribute("aria-hidden") === "true") return false;
        if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
        if (typeof global.getComputedStyle === "function") {
          const cs = global.getComputedStyle(el);
          if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
        }
        return true;
      });
    },

    _focusDrawer() {
      if (!this._panelEl) return;
      const focusables = this._getFocusableElements();
      const target = focusables.length > 0 ? focusables[0] : this._panelEl;
      if (target && typeof target.focus === "function") {
        try { target.focus(); } catch (_) {}
      }
    },

    _handleKeyDown(ev) {
      if (!this._isOpen()) return;
      if (this._hasOpenModalBackdrop()) return;

      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        this.closePane();
        return;
      }

      if (ev.key === "Tab") {
        const focusables = this._getFocusableElements();
        if (focusables.length === 0) {
          ev.preventDefault();
          if (this._panelEl && typeof this._panelEl.focus === "function") {
            try { this._panelEl.focus(); } catch (_) {}
          }
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (!this._panelEl.contains(active)) {
          ev.preventDefault();
          (ev.shiftKey ? last : first).focus();
          return;
        }
        if (ev.shiftKey) {
          if (active === first || active === this._panelEl) {
            ev.preventDefault();
            last.focus();
          }
        } else if (active === last) {
          ev.preventDefault();
          first.focus();
        }
      }
    },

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

    _clearViewCache() {
      this._viewCache = null;
      if (this._nativeEl) {
        this._nativeEl.replaceChildren();
      }
    },

    _ensureDrawer() {
      if (this._panelEl) return this._panelEl;
      const drawer = _el("aside", "hugur-aux-drawer");
      drawer.id = "hugur-mcp-app-drawer";
      drawer.setAttribute("role", "dialog");
      drawer.setAttribute("aria-modal", "true");
      drawer.setAttribute("aria-labelledby", "hugur-mcp-app-title");
      drawer.setAttribute("tabindex", "-1");

      const hdr = _el("div", "hugur-aux-drawer-hdr");
      const titleEl = _el("h2", "hugur-aux-drawer-title", "Workstation Aux Pane");
      titleEl.id = "hugur-mcp-app-title";
      const closeBtn = _el("button", "btn btn-secondary btn-sm", "Close");
      closeBtn.type = "button";
      closeBtn.onclick = () => this.closePane();
      hdr.appendChild(titleEl);
      hdr.appendChild(closeBtn);

      const nativeBody = _el("div", "hugur-aux-drawer-body");
      nativeBody.id = "hugur-mcp-aux-native";

      const frame = document.createElement("iframe");
      frame.className = "hugur-aux-iframe hidden";
      frame.setAttribute("sandbox", "allow-scripts");
      frame.title = "MCP App Auxiliary Pane";

      drawer.appendChild(hdr);
      drawer.appendChild(nativeBody);
      drawer.appendChild(frame);
      document.body.appendChild(drawer);

      this._panelEl = drawer;
      this._nativeEl = nativeBody;
      this._iframeEl = frame;
      this._titleEl = titleEl;
      this._closeBtn = closeBtn;

      if (!this._keydownBound) {
        this._keydownBound = true;
        document.addEventListener("keydown", (ev) => this._handleKeyDown(ev));
      }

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

    _ensureHardwareInspectorView(container) {
      const hwUri = "ui://hugur/hardware-resource-inspector";
      if (this._viewCache && this._viewCache.uri === hwUri && this._viewCache.container === container) {
        return this._viewCache;
      }
      this._clearViewCache();

      // Header Status Card
      const statusCard = _el("div", "hw-panel-card");
      const topRow = _el("div", "hw-panel-row");
      topRow.appendChild(_el("span", "hw-panel-label", "Compute & Memory Tier"));
      const tierBadge = _el("span", "badge badge-info", "BALANCED");
      topRow.appendChild(tierBadge);
      statusCard.appendChild(topRow);

      const cpuRow = _row("CPU / SIMD ISA", "");
      statusCard.appendChild(cpuRow.row);

      const ramRow = _row("Physical RAM & Commit", "");
      statusCard.appendChild(ramRow.row);
      const ramMeter = _createMeter("Physical RAM usage");
      statusCard.appendChild(ramMeter.wrap);

      const gpuRow = _row("Primary GPU / VRAM", "");
      statusCard.appendChild(gpuRow.row);
      const vramMeter = _createMeter("Primary GPU VRAM usage");
      statusCard.appendChild(vramMeter.wrap);

      const gpuProcRow = _row("Active GPU Processes", "");
      gpuProcRow.row.classList.add("hidden");
      statusCard.appendChild(gpuProcRow.row);

      container.appendChild(statusCard);

      // Tuning Profile & Actions Card
      const ctrlCard = _el("div", "hw-panel-card");
      const profRow = _el("div", "hw-panel-row");
      const { labelEl: profLabel, selectEl: profSel } = _createLabeledSelect({
        id: "hugur-mcp-hw-profile-select",
        idPrefix: "mcp-hw-profile-select",
        label: "KV & Context Profile",
        labelClass: "hw-panel-label",
        selectClass: "select-field",
        style: "font-size:12px;padding:4px 8px;min-width:190px;",
        options: [
          ["auto_balanced", "Auto Balanced"],
          ["max_context", "Max Context (q8_0 KV)"],
          ["max_speed", "Max Decode Speed"],
          ["qlora_training_guard", "QLoRA Training Guard"],
        ],
      });
      profRow.appendChild(profLabel);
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

      const statusMsg = _el("div", "hw-advisory-banner", "Hardware headroom nominal. KV cache auto-tuning active.");
      statusMsg.setAttribute("role", "status");
      statusMsg.setAttribute("aria-live", "polite");
      statusMsg.setAttribute("aria-atomic", "true");
      ctrlCard.appendChild(statusMsg);

      const setStatusState = (message, isError = false, shouldAnnounce = false) => {
        statusMsg.classList.toggle("warn", Boolean(isError));
        if (global.HugurA11y && typeof global.HugurA11y.setStatusBanner === "function") {
          global.HugurA11y.setStatusBanner(statusMsg, {
            isError: Boolean(isError),
            announce: Boolean(shouldAnnounce),
            message,
          });
        } else {
          statusMsg.setAttribute("role", isError ? "alert" : "status");
          statusMsg.setAttribute("aria-live", isError ? "assertive" : "polite");
          statusMsg.setAttribute("aria-atomic", "true");
        }
        statusMsg.textContent = message;
      };

      let isProbing = false;
      let isReclaiming = false;

      const reloadAll = async (selectedProf, opts) => {
        if (isProbing) return;
        isProbing = true;
        ctrlCard.setAttribute("aria-busy", "true");
        btnRefresh.setAttribute("aria-disabled", "true");
        btnRefresh.setAttribute("aria-busy", "true");
        btnRefresh.textContent = "Probing...";
        try {
          const p = selectedProf || profSel.value || "auto_balanced";
          const freshParam = opts && opts.fresh ? "&fresh=1" : "";
          const deepRes = await fetch(
            this._getApiBase() +
              "/api/hardware/deep_status?include_fit_matrix=1&profile=" +
              encodeURIComponent(p) +
              freshParam,
            { headers: this._headers() }
          );
          const deepJson = await deepRes.json();
          const nextPayload = Object.assign({}, deepJson.deep_hardware || {}, {
            profile: deepJson.profile || p,
            sidecar_slots: (deepJson.sidecar_telemetry && deepJson.sidecar_telemetry.slots) || [],
            fit_matrix: deepJson.fit_matrix || [],
          });
          this._latestPayload = nextPayload;
          if (this._activeUri === hwUri && this._viewCache && this._viewCache.uri === hwUri) {
            this._renderHardwareInspector(container, nextPayload);
          }
          if (typeof global.applyDoctorHardwareTelemetry === "function") {
            global.applyDoctorHardwareTelemetry(deepJson);
          }
          if (global.HugurA11y && typeof global.HugurA11y.announceStatus === "function") {
            global.HugurA11y.announceStatus("Hardware probes refreshed.");
          }
        } catch (err) {
          const errMsg = "Probe error: " + (err && err.message ? err.message : String(err));
          setStatusState(errMsg, true, true);
        } finally {
          isProbing = false;
          ctrlCard.setAttribute("aria-busy", "false");
          btnRefresh.removeAttribute("aria-disabled");
          btnRefresh.removeAttribute("aria-busy");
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
          const errMsg = "Profile update failed: " + (err && err.message ? err.message : String(err));
          setStatusState(errMsg, true, true);
        }
      });

      btnRefresh.addEventListener("click", () => reloadAll(profSel.value, { fresh: true }));

      btnReclaim.addEventListener("click", async () => {
        if (isReclaiming) return;
        isReclaiming = true;
        ctrlCard.setAttribute("aria-busy", "true");
        btnReclaim.setAttribute("aria-disabled", "true");
        btnReclaim.setAttribute("aria-busy", "true");
        btnReclaim.textContent = "Reclaiming...";
        try {
          const res = await this._callTool("reclaim_idle_memory", {}, true);
          const sc = (res && res.structuredContent) || res || {};
          const freed = sc.evicted_models ? `Evicted ${sc.evicted_models.length} idle model(s). ` : "";
          setStatusState(`${freed}Memory reclaim completed cleanly.`, false, true);
          await reloadAll(profSel.value, { fresh: true });
        } catch (err) {
          const errMsg = "Reclaim error: " + (err && err.message ? err.message : String(err));
          setStatusState(errMsg, true, true);
        } finally {
          isReclaiming = false;
          ctrlCard.setAttribute("aria-busy", "false");
          btnReclaim.removeAttribute("aria-disabled");
          btnReclaim.removeAttribute("aria-busy");
          btnReclaim.textContent = "Reclaim Idle VRAM / RAM";
        }
      });

      container.appendChild(ctrlCard);

      // Local Model KV-Cache & Fit Matrix Card
      const matCard = _el("div", "hw-panel-card");
      matCard.appendChild(_el("strong", "hw-panel-label", "Local Model KV-Cache & Context Fit Matrix"));
      const fitEmptyEl = _el(
        "div",
        "hw-fit-meta",
        "No local GGUF/Ollama models detected yet. Click Refresh Live Probes after pulling a model."
      );
      matCard.appendChild(fitEmptyEl);
      const fitRowsWrap = _el("div", "hw-fit-rows-list");
      matCard.appendChild(fitRowsWrap);

      const slotsWrap = _el("div", "hw-slots-wrap hidden");
      slotsWrap.appendChild(_el("strong", "hw-panel-label", "Active Model Runtime Slots"));
      const slotsRowsWrap = _el("div", "hw-slots-rows-list");
      slotsWrap.appendChild(slotsRowsWrap);
      const slotsDetails = _el("details", "aux-raw-json-details");
      slotsDetails.appendChild(_el("summary", "", "View raw JSON"));
      const slotsPre = _el("pre", "hw-fit-meta", "");
      slotsPre.style.whiteSpace = "pre-wrap";
      slotsDetails.appendChild(slotsPre);
      slotsWrap.appendChild(slotsDetails);
      matCard.appendChild(slotsWrap);

      container.appendChild(matCard);

      this._viewCache = {
        uri: hwUri,
        container,
        tierBadge,
        cpuVal: cpuRow.valEl,
        ramVal: ramRow.valEl,
        ramMeter,
        gpuVal: gpuRow.valEl,
        vramMeter,
        gpuProcRow: gpuProcRow.row,
        gpuProcVal: gpuProcRow.valEl,
        profSel,
        statusMsg,
        fitEmptyEl,
        fitRowsWrap,
        fitRows: [],
        slotsWrap,
        slotsRowsWrap,
        slotsPre,
        initialized: false,
      };
      return this._viewCache;
    },

    _renderHardwareInspector(container, d) {
      const view = this._ensureHardwareInspectorView(container);
      const data = d && typeof d === "object" ? d : {};
      const cpu = data.cpu || {};
      const mem = data.memory || {};
      const gpus = (data.gpu && data.gpu.gpus) || [];
      const g0 = gpus[0] || {};
      const budget = data.budget || {};
      const prof = data.profile || "auto_balanced";

      const isWin = String(data.platform || data.os || "").toLowerCase().includes("win");
      const spillLabel = isWin ? " | WDDM SPILL RISK" : " | VRAM SPILL RISK";
      const spillRisk = data.vram_spillover_risk != null ? data.vram_spillover_risk : data.wddm_spillover_risk;
      view.tierBadge.className = "badge " + (budget.compute_tier === "COMPRESSED" ? "badge-unverified" : "badge-info");
      view.tierBadge.textContent =
        (budget.compute_tier || "BALANCED") + (spillRisk ? spillLabel : "");

      const isaOn = Object.keys(cpu.isa || {}).filter((k) => cpu.isa[k]);
      view.cpuVal.textContent = `${cpu.physical_cores || "?"}C/${cpu.logical_cores || "?"}T · Load ${cpu.load_pct != null ? cpu.load_pct + "%" : "n/a"}${isaOn.length ? " [" + isaOn.join(",").toUpperCase() + "]" : ""}`;

      const availMb = mem.avail_phys_mb != null ? Number(mem.avail_phys_mb) : null;
      const totMb = mem.total_phys_mb != null ? Number(mem.total_phys_mb) : null;
      const ramPct = Math.min(100, Math.max(0, Number(mem.memory_load_pct || 0)));
      view.ramVal.textContent = `${availMb != null ? Math.round(availMb) : "?"} / ${totMb != null ? Math.round(totMb) : "?"} MB Free · Commit ${mem.commit_pct != null ? mem.commit_pct + "%" : "n/a"}`;
      _patchMeter(view.ramMeter, ramPct, 88);

      const gpuStr = g0.name
        ? `${g0.name} (${g0.vram_free_mb ?? "?"} / ${g0.vram_total_mb ?? "?"} MB Free${g0.temp_c != null ? ", " + g0.temp_c + "°C" : ""})`
        : "Integrated / Shared Graphics";
      view.gpuVal.textContent = gpuStr;
      const vPct =
        g0.vram_total_mb && g0.vram_used_mb != null
          ? Math.min(100, Math.max(0, (Number(g0.vram_used_mb) * 100) / Number(g0.vram_total_mb)))
          : 0;
      _patchMeter(view.vramMeter, vPct, 90);

      if (Array.isArray(g0.compute_processes) && g0.compute_processes.length > 0) {
        view.gpuProcVal.textContent = g0.compute_processes
          .map((p) => `${p.name || "pid-" + p.pid} (${p.vram_mb ?? "?"} MB)`)
          .join(", ");
        view.gpuProcRow.classList.remove("hidden");
      } else {
        view.gpuProcVal.textContent = "";
        view.gpuProcRow.classList.add("hidden");
      }

      if (!view.initialized || document.activeElement !== view.profSel) {
        view.profSel.value = prof;
      }
      view.initialized = true;

      const hasAdvisories = Array.isArray(data.advisories) && data.advisories.length > 0;
      view.statusMsg.classList.toggle("warn", hasAdvisories);
      view.statusMsg.textContent = hasAdvisories
        ? data.advisories.join(" | ")
        : "Hardware headroom nominal. KV cache auto-tuning active.";

      // Patch fit-matrix rows in place
      const matrix = Array.isArray(data.fit_matrix) ? data.fit_matrix.slice(0, 10) : [];
      view.fitEmptyEl.classList.toggle("hidden", matrix.length > 0);

      while (view.fitRows.length > matrix.length) {
        const removed = view.fitRows.pop();
        if (removed && removed.item.parentNode === view.fitRowsWrap) {
          view.fitRowsWrap.removeChild(removed.item);
        }
      }
      matrix.forEach((m, idx) => {
        let rowRef = view.fitRows[idx];
        if (!rowRef) {
          const item = _el("div", "hw-fit-row");
          const top = _el("div", "hw-fit-row-top");
          const nameEl = _el("strong", "", "");
          const fitBadge = _el("span", "badge badge-unverified", "");
          top.appendChild(nameEl);
          top.appendChild(fitBadge);
          item.appendChild(top);
          const metaEl = _el("div", "hw-fit-meta", "");
          item.appendChild(metaEl);
          const advisoryEl = _el("div", "hw-fit-meta hidden", "");
          item.appendChild(advisoryEl);
          view.fitRowsWrap.appendChild(item);
          rowRef = { item, nameEl, fitBadge, metaEl, advisoryEl };
          view.fitRows.push(rowRef);
        }
        rowRef.nameEl.textContent = m.model_id || m.name || "model";
        rowRef.fitBadge.className =
          "badge " +
          (m.fit_mode === "GPU_FULL"
            ? "badge-verified"
            : m.fit_mode === "LOW_HEADROOM_WARN"
              ? "badge-contradicted"
              : "badge-unverified");
        rowRef.fitBadge.textContent = m.fit_mode || "UNKNOWN";
        rowRef.metaEl.textContent = `ctx=${m.recommended_ctx_size ?? "?"} · kv=${m.kv_dtype || "q8_0"} (${m.kv_cache_gb ?? "?"} GB) · layers=${m.n_gpu_layers ?? "?"} · cache_ram=${m.cache_ram_mb ?? 0} MB`;
        if (m.advisory) {
          rowRef.advisoryEl.textContent = m.advisory;
          rowRef.advisoryEl.classList.remove("hidden");
        } else {
          rowRef.advisoryEl.textContent = "";
          rowRef.advisoryEl.classList.add("hidden");
        }
      });

      const slots = Array.isArray(data.sidecar_slots) ? data.sidecar_slots : [];
      if (slots.length > 0) {
        view.slotsRowsWrap.replaceChildren();
        slots.forEach((slot, idx) => {
          const slotId = slot && slot.id != null ? slot.id : idx;
          const stateStr = slot && typeof slot.is_processing === "boolean"
            ? (slot.is_processing ? "Processing" : "Idle")
            : (slot && slot.state ? String(slot.state) : "Ready");
          const ctxPart = slot && slot.n_ctx ? ` · Context ${slot.n_ctx}` : "";
          const modelPart = slot && slot.model ? ` · ${slot.model}` : "";
          view.slotsRowsWrap.appendChild(_row(`Slot ${slotId}`, `${stateStr}${ctxPart}${modelPart}`).row);
        });
        view.slotsPre.textContent = JSON.stringify(slots, null, 2);
        view.slotsWrap.classList.remove("hidden");
      } else {
        view.slotsRowsWrap.replaceChildren();
        view.slotsPre.textContent = "";
        view.slotsWrap.classList.add("hidden");
      }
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
      let view = this._viewCache;
      if (!view || view.uri !== uri || view.container !== container) {
        this._clearViewCache();
        const card = _el("div", "hw-panel-card");
        card.appendChild(_el("strong", "hw-panel-label", this._humanizeUriTitle(uri)));
        let stopBtn = null;
        if (uri === "ui://hugur/desktop-autonomy-live") {
          stopBtn = _el("button", "btn btn-secondary btn-sm", "Emergency Abort Loop");
          stopBtn.type = "button";
          stopBtn.addEventListener("click", async () => {
            await this._callTool("desktop_abort", {}, true);
            stopBtn.textContent = "Abort Signal Dispatched";
          });
          card.appendChild(stopBtn);
        }
        const rowsWrap = _el("div", "hw-summary-rows");
        card.appendChild(rowsWrap);
        const moreNote = _el("div", "hw-fit-meta hidden", "");
        card.appendChild(moreNote);
        const rawDetails = _el("details", "aux-raw-json-details");
        rawDetails.appendChild(_el("summary", "", "View raw JSON"));
        const pre = _el("pre", "hw-fit-meta", "");
        pre.style.whiteSpace = "pre-wrap";
        pre.style.wordBreak = "break-word";
        rawDetails.appendChild(pre);
        card.appendChild(rawDetails);
        container.appendChild(card);
        view = { uri, container, card, stopBtn, rowsWrap, moreNote, rawDetails, pre };
        this._viewCache = view;
      }

      const data = payload && typeof payload === "object" ? payload : {};
      const entries = Object.entries(data);
      view.rowsWrap.replaceChildren();
      if (entries.length === 0) {
        view.rowsWrap.appendChild(_el("div", "hw-fit-meta", "No active diagnostic data yet."));
        view.moreNote.textContent = "";
        view.moreNote.classList.add("hidden");
      } else {
        entries.slice(0, 12).forEach(([k, v]) => {
          view.rowsWrap.appendChild(_row(this._humanizeKey(k), this._formatSummaryValue(v)).row);
        });
        if (entries.length > 12) {
          view.moreNote.textContent = `+${entries.length - 12} additional fields available in raw JSON below.`;
          view.moreNote.classList.remove("hidden");
        } else {
          view.moreNote.textContent = "";
          view.moreNote.classList.add("hidden");
        }
      }
      view.pre.textContent = JSON.stringify({ resource: uri, data: data }, null, 2);
    },

    async open(uri, initialPayload) {
      return this.openPane(uri, initialPayload);
    },

    async openPane(uri, initialPayload) {
      const wasOpen = this._isOpen();
      const openerCandidate =
        typeof document !== "undefined" &&
        typeof HTMLElement !== "undefined" &&
        document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
      const drawer = this._ensureDrawer();
      if (!wasOpen) {
        const prev = openerCandidate && !drawer.contains(openerCandidate) ? openerCandidate : null;
        this._openerEl = prev;
        this._previousFocus = prev;
      }

      const resp = await fetch(this._getApiBase() + "/api/mcp_apps/resource?uri=" + encodeURIComponent(uri), {
        headers: this._headers(),
      });
      if (!resp.ok) throw new Error("Failed to load MCP App resource: " + uri);
      const data = await resp.json();
      if (!data.success || !data.resource) throw new Error(data.error || "Invalid MCP App resource");
      const res = data.resource;
      const paneTitle = String(res.title || uri || "Workstation Aux Pane");
      if (this._titleEl) {
        this._titleEl.textContent = paneTitle;
      }
      this._activeUri = uri;
      this._latestPayload = initialPayload || null;
      if (
        global.RightDrawerCoordinator &&
        typeof global.RightDrawerCoordinator.beforeOpen === "function"
      ) {
        global.RightDrawerCoordinator.beforeOpen("mcp-app");
      }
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
        this._clearViewCache();
        this._nativeEl.classList.add("hidden");
        this._iframeEl.classList.remove("hidden");
        this._iframeEl.title = paneTitle;
        this._iframeEl.onload = () => {
          if (initialPayload) {
            this.pushToolResult(initialPayload);
          }
        };
        this._iframeEl.srcdoc = this._injectCspMeta(res.html, res.csp_header);
      }

      if (!wasOpen || !drawer.contains(document.activeElement)) {
        this._focusDrawer();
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

    closePane(opts = {}) {
      const wasOpen = this._isOpen();
      if (this._panelEl) {
        this._panelEl.style.display = "none";
      }
      this._activeUri = null;
      this._clearViewCache();
      const prev = this._previousFocus || this._openerEl;
      this._previousFocus = null;
      this._openerEl = null;
      if (wasOpen && opts.restoreFocus !== false) {
        if (prev && prev.isConnected && typeof prev.focus === "function") {
          try { prev.focus(); } catch (_) {}
        } else if (document.body && typeof document.body.focus === "function") {
          try { document.body.focus(); } catch (_) {}
        }
      }
    },
  };

  global.HugurMcpAppHost = Host;
})(typeof window !== "undefined" ? window : globalThis);
