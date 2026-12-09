/**
 * HUGUR Studio SEP-1865 MCP Apps Host Bridge (`ui://` Aux Pane Renderer)
 * Sandboxes interactive ui:// resources inside `<iframe sandbox="allow-scripts">`
 * without `allow-same-origin`, forwarding JSON-RPC `tools/call` to `/api/mcp_apps/call`
 * authenticated with Studio's `X-PAI-Token`.
 */
(function (global) {
  "use strict";

  const Host = {
    _panelEl: null,
    _iframeEl: null,
    _activeUri: null,

    _getToken() {
      return global.PAI_BRIDGE_TOKEN || global.__HUGUR_BRIDGE_TOKEN__ || "";
    },

    _getApiBase() {
      if (global.__HUGUR_API_BASE__) return String(global.__HUGUR_API_BASE__).replace(/\/+$/, "");
      if (typeof global.API_BASE === "string" && global.API_BASE) return global.API_BASE.replace(/\/+$/, "");
      if (global.location && String(global.location.protocol || "").startsWith("http")) return "";
      return "http://127.0.0.1:8765";
    },

    _ensureDrawer() {
      if (this._panelEl) return this._panelEl;
      const drawer = document.createElement("aside");
      drawer.id = "hugur-mcp-app-drawer";
      drawer.style.cssText =
        "position:fixed;top:38px;right:0;width:440px;max-width:46vw;bottom:0;z-index:9000;" +
        "background:#0f172a;border-left:1px solid #334155;display:none;flex-direction:column;box-shadow:-6px 0 24px rgba(0,0,0,0.4);";

      const hdr = document.createElement("div");
      hdr.style.cssText =
        "display:flex;justify-content:space-between;align-items:center;padding:8px 12px;border-bottom:1px solid #334155;color:#e2e8f0;font-size:12px;";
      const titleSpan = document.createElement("strong");
      titleSpan.id = "hugur-mcp-app-title";
      titleSpan.textContent = "Workstation Aux Pane";
      const closeBtn = document.createElement("button");
      closeBtn.type = "button";
      closeBtn.textContent = "Close";
      closeBtn.style.cssText =
        "background:transparent;color:#94a3b8;border:1px solid #475569;border-radius:4px;padding:2px 8px;cursor:pointer;";
      closeBtn.onclick = () => this.closePane();
      hdr.appendChild(titleSpan);
      hdr.appendChild(closeBtn);

      const frame = document.createElement("iframe");
      frame.setAttribute("sandbox", "allow-scripts");
      frame.style.cssText = "flex:1;width:100%;border:none;background:#0f172a;";

      drawer.appendChild(hdr);
      drawer.appendChild(frame);
      document.body.appendChild(drawer);

      this._panelEl = drawer;
      this._iframeEl = frame;

      global.addEventListener("message", async (ev) => {
        if (!this._iframeEl || ev.source !== this._iframeEl.contentWindow) return;
        const msg = ev.data || {};
        if (msg.method === "tools/call" && msg.params) {
          try {
            const resp = await fetch(this._getApiBase() + "/api/mcp_apps/call", {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-PAI-Token": this._getToken(),
              },
              body: JSON.stringify({
                name: msg.params.name,
                arguments: msg.params.arguments || {},
                confirm: !!msg.params.confirm,
              }),
            });
            const data = await resp.json();
            this._iframeEl.contentWindow.postMessage(
              { jsonrpc: "2.0", id: msg.id, result: data },
              "*"
            );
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

    async open(uri, initialPayload) {
      return this.openPane(uri, initialPayload);
    },

    async openPane(uri, initialPayload) {
      const drawer = this._ensureDrawer();
      const resp = await fetch(this._getApiBase() + "/api/mcp_apps/resource?uri=" + encodeURIComponent(uri), {
        headers: { "X-PAI-Token": this._getToken() },
      });
      if (!resp.ok) throw new Error("Failed to load MCP App resource: " + uri);
      const data = await resp.json();
      if (!data.success || !data.resource) throw new Error(data.error || "Invalid MCP App resource");
      const res = data.resource;
      document.getElementById("hugur-mcp-app-title").textContent = res.title || uri;
      this._activeUri = uri;
      drawer.style.display = "flex";
      this._iframeEl.onload = () => {
        if (initialPayload) {
          this.pushToolResult(initialPayload);
        }
      };
      this._iframeEl.srcdoc = res.html;
    },

    pushToolResult(structuredContent) {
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
