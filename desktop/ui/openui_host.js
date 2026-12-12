/**
 * HUGUR Studio OpenUI Host Bridge
 * - Splits hybrid assistant output (Markdown + ```openui-lang blocks) incrementally during streaming
 * - Mounts React OpenUI Renderer into message slots with ThemeProvider synced to HUGUR Dark/Light mode
 * - Routes OpenUI interactive actions (@ToAssistant, Form submit, @OpenUrl) & tool calls cleanly
 */
(function (global) {
  "use strict";

  const _mountedRoots = new WeakMap();
  let _currentThemeMode = () =>
    document.body && document.body.classList.contains("light-theme") ? "light" : "dark";

  const _OPENUI_FENCE_START = /^```(?:openui-lang|openui)\s*$/i;
  const _FENCE_CLOSE = /^```\s*$/;
  const _SCRIPTS_MARKER_RE = /^\]\]>openui:scripts\b[\s\S]*$/m;

  /**
   * Strip any `]]>openui:scripts` blocks (HUGUR blocks dynamic script payloads).
   */
  function stripScriptsMarker(dsl) {
    if (!dsl) return "";
    return String(dsl).replace(_SCRIPTS_MARKER_RE, "").trim();
  }

  /**
   * Split assistant text into ordered `{ type: "markdown" | "openui", content, complete }` segments.
   * Supports both fenced ```openui-lang blocks (including unclosed blocks while streaming)
   * and bare top-level `root = Card(...)` programs if the model omits fences.
   */
  function parseHybridSegments(rawText, isStreaming) {
    const text = String(rawText || "");
    if (!text.trim()) return [];

    // Fast path: bare openui-lang program without fences
    if (!text.includes("```") && /^\s*root\s*=\s*(?:Card|Stack)\s*\(/m.test(text)) {
      const m = text.match(/^\s*root\s*=\s*(?:Card|Stack)\s*\(/m);
      const idx = m ? m.index : 0;
      const prefix = text.slice(0, idx).trim();
      const dsl = stripScriptsMarker(text.slice(idx));
      const segs = [];
      if (prefix) segs.push({ type: "markdown", content: prefix, complete: true });
      if (dsl) segs.push({ type: "openui", content: dsl, complete: !isStreaming });
      return segs;
    }

    const lines = text.split(/\r?\n/);
    const segments = [];
    let mdBuf = [];
    let uiBuf = [];
    let inOpenUI = false;
    let inOtherFence = false;

    const flushMd = () => {
      const joined = mdBuf.join("\n").trim();
      mdBuf = [];
      if (joined) segments.push({ type: "markdown", content: joined, complete: true });
    };

    const flushUi = (complete) => {
      const cleaned = stripScriptsMarker(uiBuf.join("\n"));
      uiBuf = [];
      if (cleaned) segments.push({ type: "openui", content: cleaned, complete: !!complete });
    };

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const trimmed = line.trim();

      if (inOpenUI) {
        if (_FENCE_CLOSE.test(trimmed)) {
          inOpenUI = false;
          flushUi(true);
        } else {
          uiBuf.push(line);
        }
        continue;
      }

      if (inOtherFence) {
        mdBuf.push(line);
        if (_FENCE_CLOSE.test(trimmed)) {
          inOtherFence = false;
        }
        continue;
      }

      if (_OPENUI_FENCE_START.test(trimmed)) {
        flushMd();
        inOpenUI = true;
        continue;
      }

      if (trimmed.startsWith("```")) {
        inOtherFence = true;
        mdBuf.push(line);
        continue;
      }

      mdBuf.push(line);
    }

    if (inOpenUI) {
      flushUi(!isStreaming);
    } else {
      flushMd();
    }
    return segments;
  }

  function hasOpenUISegments(rawText) {
    if (!rawText) return false;
    if (/```(?:openui-lang|openui)\b/i.test(rawText)) return true;
    if (!rawText.includes("```") && /^\s*root\s*=\s*(?:Card|Stack)\s*\(/m.test(rawText)) return true;
    return false;
  }

  function _formatFormSubmissionMessage(event) {
    const baseMsg = String(event.humanFriendlyMessage || event.params?.prompt || "Submit form").trim();
    const state = event.formState;
    if (!state || typeof state !== "object" || Object.keys(state).length === 0) {
      return baseMsg;
    }
    const lines = [];
    for (const [k, v] of Object.entries(state)) {
      if (v && typeof v === "object" && "value" in v) {
        lines.push(`- ${k}: ${JSON.stringify(v.value)}`);
      } else if (v && typeof v === "object" && !Array.isArray(v)) {
        // Unwrap nested OpenUI formState (`{ formName: { fieldName: { value } } }`)
        const entries = Object.entries(v);
        if (entries.length > 0 && entries.every(([, fv]) => fv && typeof fv === "object" && "value" in fv)) {
          for (const [fk, fv] of entries) {
            lines.push(`- ${fk}: ${JSON.stringify(fv.value)}`);
          }
        } else {
          lines.push(`- ${k}: ${JSON.stringify(v)}`);
        }
      } else {
        lines.push(`- ${k}: ${JSON.stringify(v)}`);
      }
    }
    if (!lines.length) return baseMsg;
    return `${baseMsg}\n\nSubmitted values:\n${lines.join("\n")}`;
  }

  function _buildToolProvider(onConfirmMutation) {
    const callTool = async (toolName, args, confirm) => {
      const apiBase =
        typeof global.__HUGUR_API_BASE__ === "string" && global.__HUGUR_API_BASE__
          ? global.__HUGUR_API_BASE__
          : "http://127.0.0.1:8765";
      const resp = await fetch(`${apiBase}/api/openui/tool_call`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: String(toolName || ""),
          arguments: args && typeof args === "object" ? args : {},
          confirm: !!confirm,
        }),
      });
      const data = await resp.json();
      if (resp.status === 403 && data && data.hitl_required) {
        if (typeof onConfirmMutation === "function") {
          const prevActive =
            typeof document !== "undefined" && document.activeElement instanceof HTMLElement
              ? document.activeElement
              : null;
          let ok = false;
          try {
            ok = await onConfirmMutation(toolName, args, data);
          } finally {
            if (prevActive && prevActive.isConnected && typeof prevActive.focus === "function") {
              try {
                prevActive.focus();
              } catch (_) {}
            }
          }
          if (ok) {
            return callTool(toolName, args, true);
          }
        }
        throw new Error(data.error || "Mutation declined or requires confirmation");
      }
      if (!resp.ok || !data.success) {
        throw new Error((data && data.error) || `Tool '${toolName}' failed (HTTP ${resp.status})`);
      }
      return data.result;
    };

    return new Proxy(
      {},
      {
        get(_target, prop) {
          if (typeof prop !== "string" || prop === "then" || prop === "callTool") return undefined;
          return (args) => callTool(prop, args, false);
        },
        has() {
          return true;
        },
      }
    );
  }

  function _createOpenUIElement(opts) {
    const OUI = global.__HugurOpenUI;
    if (!OUI) return null;
    const { React, Renderer, ErrorBoundary, ThemeProvider, hugurFullLibrary } = OUI;
    const {
      response,
      isStreaming,
      initialState,
      onStateUpdate,
      onContinueChat,
      onError,
      onConfirmMutation,
    } = opts;

    const handleAction = (ev) => {
      if (!ev || typeof ev !== "object") return;
      const t = String(ev.type || "").toLowerCase();
      if (t === "open_url") {
        const rawUrl = ev.params?.url || ev.url || "";
        const safe = typeof global.sanitizeUrl === "function" ? global.sanitizeUrl(rawUrl) : OUI.sanitizeHref(rawUrl);
        if (safe && safe !== "#") {
          try {
            if (typeof global.hugurOpenExternalUrl === "function" && /^https?:\/\//i.test(safe)) {
              global.hugurOpenExternalUrl(safe);
            } else {
              global.open(safe, "_blank", "noopener,noreferrer");
            }
          } catch (_) {}
        } else if (typeof global.showToast === "function") {
          global.showToast("Blocked unsafe URL scheme in OpenUI action", "warning");
        }
        return;
      }

      if (
        t === "continue_conversation" ||
        t === "to_assistant" ||
        t === "submit_form" ||
        t === "custom"
      ) {
        const msg = _formatFormSubmissionMessage(ev);
        if (msg && typeof onContinueChat === "function") {
          onContinueChat(msg, ev);
        }
      }
    };

    const toolProvider = _buildToolProvider(onConfirmMutation);

    const cleanedResponse = stripScriptsMarker(response);
    const rendererEl = React.createElement(Renderer, {
      response: cleanedResponse,
      library: hugurFullLibrary,
      isStreaming: !!isStreaming,
      initialState: initialState || undefined,
      onStateUpdate: onStateUpdate || undefined,
      onAction: handleAction,
      toolProvider,
      onError: onError || undefined,
    });

    const contentEl = ErrorBoundary
      ? React.createElement(
          ErrorBoundary,
          { resetKey: cleanedResponse, onError: onError || undefined },
          rendererEl
        )
      : rendererEl;

    return React.createElement(
      ThemeProvider,
      { mode: _currentThemeMode() },
      React.createElement("div", { className: "hugur-openui-root" }, contentEl)
    );
  }

  const Host = {
    isAvailable() {
      return !!(global.__HugurOpenUI && global.__HugurOpenUI.Renderer && global.__HugurOpenUI.createRoot);
    },

    parseHybridSegments,
    hasOpenUISegments,

    mountOrUpdate(containerEl, opts) {
      if (!containerEl) return false;
      const OUI = global.__HugurOpenUI;
      if (!this.isAvailable()) {
        // Fallback when bundle failed to load: render preformatted openui-lang source cleanly
        containerEl.innerHTML = `<pre class="hugur-openui-source-pre"></pre>`;
        const pre = containerEl.querySelector("pre");
        if (pre) pre.textContent = stripScriptsMarker(opts.response || "");
        return false;
      }

      let record = _mountedRoots.get(containerEl);
      if (!record) {
        containerEl.classList.add("hugur-openui-slot");
        const reactRoot = OUI.createRoot(containerEl);
        record = { reactRoot, lastOpts: opts };
        _mountedRoots.set(containerEl, record);
      } else {
        record.lastOpts = opts;
      }
      containerEl._hugurOpenUIOwner = true;

      const el = _createOpenUIElement(opts);
      if (el) {
        record.reactRoot.render(el);
      }
      return true;
    },

    unmountContainer(containerEl) {
      if (!containerEl) return;
      const activeEl = typeof document !== "undefined" ? document.activeElement : null;
      const hadFocus = !!(
        activeEl &&
        activeEl !== document.body &&
        typeof containerEl.contains === "function" &&
        containerEl.contains(activeEl)
      );

      let fallbackTarget = null;
      if (hadFocus) {
        if (containerEl.parentElement && typeof containerEl.parentElement.closest === "function") {
          const ancestorMsg = containerEl.parentElement.closest(
            ".msg, .message, [role='article'], [data-msg-id]"
          );
          if (ancestorMsg && ancestorMsg.isConnected && ancestorMsg !== containerEl) {
            fallbackTarget = ancestorMsg;
          }
        }
        if (!fallbackTarget && typeof document !== "undefined") {
          const chatInput = document.getElementById("chat-input");
          if (
            chatInput &&
            chatInput.isConnected &&
            (typeof containerEl.contains !== "function" || !containerEl.contains(chatInput))
          ) {
            fallbackTarget = chatInput;
          }
        }
      }

      const slots = containerEl.querySelectorAll
        ? [containerEl, ...containerEl.querySelectorAll(".hugur-openui-slot")]
        : [containerEl];
      for (const node of slots) {
        const record = _mountedRoots.get(node);
        if (record && record.reactRoot) {
          try {
            record.reactRoot.unmount();
          } catch (_) {}
          _mountedRoots.delete(node);
        }
      }

      if (hadFocus && fallbackTarget && fallbackTarget.isConnected && typeof fallbackTarget.focus === "function") {
        if (
          fallbackTarget.tabIndex < 0 &&
          !/^(INPUT|TEXTAREA|SELECT|BUTTON|A)$/.test(fallbackTarget.tagName)
        ) {
          fallbackTarget.setAttribute("tabindex", "-1");
        }
        try {
          fallbackTarget.focus();
        } catch (_) {}
      }
    },

    refreshAllThemes() {
      document.querySelectorAll(".hugur-openui-slot").forEach((slot) => {
        const record = _mountedRoots.get(slot);
        if (record && record.reactRoot && record.lastOpts) {
          const el = _createOpenUIElement(record.lastOpts);
          if (el) record.reactRoot.render(el);
        }
      });
    },
  };

  // Observe body theme class changes so OpenUI charts/tables/forms sync Dark <-> Light live
  if (typeof MutationObserver !== "undefined" && document.body) {
    const obs = new MutationObserver(() => Host.refreshAllThemes());
    obs.observe(document.body, { attributes: true, attributeFilter: ["class"] });
  }

  global.HugurOpenUIHost = Host;
})(window);
