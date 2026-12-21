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
    document.documentElement && document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";

  const _OPENUI_FENCE_START = /^```(?:openui-lang|openui)\s*$/i;
  const _FENCE_CLOSE = /^```\s*$/;
  const _SCRIPTS_MARKER_RE = /^\]\]>openui:scripts\b[\s\S]*$/m;

  /**
   * Strip any `]]>openui:scripts` blocks (HUGUR blocks dynamic script payloads).
   */
  function stripScriptsMarker(dsl) {
    if (global.HugurMarkdownCore && typeof global.HugurMarkdownCore.stripScriptsMarker === "function") {
      return global.HugurMarkdownCore.stripScriptsMarker(dsl);
    }
    if (!dsl) return "";
    return String(dsl).replace(_SCRIPTS_MARKER_RE, "").trim();
  }

  /**
   * Split assistant text into ordered `{ type: "markdown" | "openui", content, complete }` segments.
   * Supports both fenced ```openui-lang blocks (including unclosed blocks while streaming)
   * and bare top-level `root = Card(...)` programs if the model omits fences.
   * When an optional `scanState` object is supplied during streaming, completed prefix segments
   * are reused without re-splitting from line 0.
   */
  function parseHybridSegments(rawText, isStreaming, scanState) {
    if (!scanState && global.HugurMarkdownCore && typeof global.HugurMarkdownCore.parseHybridSegments === "function") {
      return global.HugurMarkdownCore.parseHybridSegments(rawText, isStreaming);
    }
    const text = String(rawText || "");
    if (!text.trim()) {
      if (scanState && typeof scanState === "object") {
        scanState.committedOffset = 0;
        scanState.committedPrefix = "";
        scanState.committedSegments = [];
      }
      return [];
    }

    // Fast path: bare openui-lang program without fences
    if (!text.includes("```") && /^\s*root\s*=\s*(?:Card|Stack)\s*\(/m.test(text)) {
      if (scanState && typeof scanState === "object") {
        scanState.committedOffset = 0;
        scanState.committedPrefix = "";
        scanState.committedSegments = [];
      }
      const m = text.match(/^\s*root\s*=\s*(?:Card|Stack)\s*\(/m);
      const idx = m ? m.index : 0;
      const prefix = text.slice(0, idx).trim();
      const dsl = stripScriptsMarker(text.slice(idx));
      const segs = [];
      if (prefix) segs.push({ type: "markdown", content: prefix, complete: true });
      if (dsl) segs.push({ type: "openui", content: dsl, complete: !isStreaming });
      return segs;
    }

    let startOffset = 0;
    let segments = [];
    if (
      scanState &&
      typeof scanState === "object" &&
      scanState.committedOffset > 0 &&
      typeof scanState.committedPrefix === "string" &&
      scanState.committedPrefix.length === scanState.committedOffset &&
      Array.isArray(scanState.committedSegments) &&
      text.startsWith(scanState.committedPrefix)
    ) {
      startOffset = scanState.committedOffset;
      segments = scanState.committedSegments.slice();
    } else if (scanState && typeof scanState === "object") {
      scanState.committedOffset = 0;
      scanState.committedPrefix = "";
      scanState.committedSegments = [];
    }

    let mdBuf = [];
    let uiBuf = [];
    let inOpenUI = false;
    let inOtherFence = false;
    let nextCommittedOffset = startOffset;
    let nextCommittedSegments = null;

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

    let pos = startOffset;
    const len = text.length;
    while (pos < len) {
      const nlIdx = text.indexOf("\n", pos);
      const hasNewline = nlIdx !== -1;
      const lineEnd = hasNewline ? nlIdx + 1 : len;
      const rawEnd = hasNewline && nlIdx > pos && text.charCodeAt(nlIdx - 1) === 13
        ? nlIdx - 1
        : (hasNewline ? nlIdx : len);
      const line = text.slice(pos, rawEnd);
      const trimmed = line.trim();

      if (inOpenUI) {
        if (_FENCE_CLOSE.test(trimmed)) {
          inOpenUI = false;
          flushUi(true);
          if (scanState && typeof scanState === "object" && (hasNewline || !isStreaming)) {
            nextCommittedOffset = lineEnd;
            nextCommittedSegments = segments.slice();
          }
        } else {
          uiBuf.push(line);
        }
        pos = lineEnd;
        continue;
      }

      if (inOtherFence) {
        mdBuf.push(line);
        if (_FENCE_CLOSE.test(trimmed)) {
          inOtherFence = false;
        }
        pos = lineEnd;
        continue;
      }

      if (_OPENUI_FENCE_START.test(trimmed)) {
        flushMd();
        if (scanState && typeof scanState === "object" && hasNewline) {
          nextCommittedOffset = pos;
          nextCommittedSegments = segments.slice();
        }
        inOpenUI = true;
        pos = lineEnd;
        continue;
      }

      if (trimmed.startsWith("```")) {
        inOtherFence = true;
        mdBuf.push(line);
        pos = lineEnd;
        continue;
      }

      mdBuf.push(line);
      pos = lineEnd;
    }

    if (inOpenUI) {
      flushUi(!isStreaming);
    } else {
      flushMd();
    }

    if (scanState && typeof scanState === "object" && nextCommittedSegments && nextCommittedOffset > startOffset) {
      scanState.committedOffset = nextCommittedOffset;
      scanState.committedPrefix = text.slice(0, nextCommittedOffset);
      scanState.committedSegments = nextCommittedSegments;
    }

    return segments;
  }

  function hasOpenUISegments(rawText) {
    if (global.HugurMarkdownCore && typeof global.HugurMarkdownCore.hasOpenUISegments === "function") {
      return global.HugurMarkdownCore.hasOpenUISegments(rawText);
    }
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

  function _buildToolProvider(getOnConfirmMutation) {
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
        const onConfirmMutation =
          typeof getOnConfirmMutation === "function" ? getOnConfirmMutation() : null;
        if (typeof onConfirmMutation === "function") {
          const prevActive =
            typeof document !== "undefined" &&
            typeof HTMLElement !== "undefined" &&
            document.activeElement instanceof HTMLElement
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

  function _buildHandleAction(getOnContinueChat) {
    return (ev) => {
      if (!ev || typeof ev !== "object") return;
      const OUI = global.__HugurOpenUI;
      const t = String(ev.type || "").toLowerCase();
      if (t === "open_url") {
        const rawUrl = ev.params?.url || ev.url || "";
        const safe =
          typeof global.sanitizeUrl === "function"
            ? global.sanitizeUrl(rawUrl)
            : OUI && typeof OUI.sanitizeHref === "function"
              ? OUI.sanitizeHref(rawUrl)
              : "#";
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
        const onContinueChat = typeof getOnContinueChat === "function" ? getOnContinueChat() : null;
        if (msg && typeof onContinueChat === "function") {
          onContinueChat(msg, ev);
        }
      }
    };
  }

  function _createOpenUIElement(opts, record, normalizedResponse, themeMode) {
    const OUI = global.__HugurOpenUI;
    if (!OUI) return null;
    const { React, Renderer, ErrorBoundary, ThemeProvider, hugurFullLibrary } = OUI;
    const safeOpts = opts || {};
    const {
      response,
      isStreaming,
      initialState,
      onStateUpdate: optOnStateUpdate,
      onContinueChat: optOnContinueChat,
      onError: optOnError,
      onConfirmMutation: optOnConfirmMutation,
    } = safeOpts;

    const handleAction = record && record.handleAction
      ? record.handleAction
      : _buildHandleAction(() => optOnContinueChat);

    const toolProvider = record && record.toolProvider
      ? record.toolProvider
      : _buildToolProvider(() => optOnConfirmMutation);

    const onStateUpdate = record && record.onStateUpdate
      ? record.onStateUpdate
      : optOnStateUpdate;

    const onError = record && record.onError
      ? record.onError
      : optOnError;

    const cleanResponse = typeof normalizedResponse === "string"
      ? normalizedResponse
      : stripScriptsMarker(response);
    const streamingFlag = !!isStreaming;
    const mode = themeMode || _currentThemeMode();

    const rendererEl = React.createElement(Renderer, {
      response: cleanResponse,
      library: hugurFullLibrary,
      isStreaming: streamingFlag,
      initialState: initialState || undefined,
      onStateUpdate: onStateUpdate || undefined,
      onAction: handleAction,
      toolProvider,
      onError: onError || undefined,
    });

    const contentEl = ErrorBoundary
      ? React.createElement(
          ErrorBoundary,
          { resetKey: cleanResponse, onError: onError || undefined },
          rendererEl
        )
      : rendererEl;

    return React.createElement(
      ThemeProvider,
      { mode },
      React.createElement(
        "div",
        {
          className: "hugur-openui-root",
          "aria-live": "polite",
          "aria-busy": !!isStreaming,
        },
        contentEl
      )
    );
  }

  const _OPENUI_STYLE_HREF = "assets/openui/openui-styles.css?v=20261210";
  const _OPENUI_BUNDLE_SRC = "assets/openui/openui-bundle.min.js?v=20261210";

  let _loadPromise = null;
  let _stylesLoaded = false;
  let _pendingFlushAttached = false;
  const _pendingMounts = new Map();

  function _notifySlotStateChange(containerEl, state) {
    if (!containerEl || typeof containerEl.dispatchEvent !== "function") return;
    try {
      let ev;
      if (typeof global.CustomEvent === "function") {
        ev = new global.CustomEvent("hugur-openui-state-change", {
          bubbles: true,
          detail: { state, slot: containerEl },
        });
      } else if (typeof document !== "undefined" && typeof document.createEvent === "function") {
        ev = document.createEvent("CustomEvent");
        ev.initCustomEvent("hugur-openui-state-change", true, false, { state, slot: containerEl });
      }
      if (ev) containerEl.dispatchEvent(ev);
    } catch (_) {}
  }

  function _setSlotState(containerEl, state) {
    if (!containerEl) return;
    const prev = typeof containerEl.getAttribute === "function"
      ? containerEl.getAttribute("data-openui-state")
      : null;
    if (typeof containerEl.setAttribute === "function") {
      containerEl.setAttribute("data-openui-state", state);
      containerEl.setAttribute("aria-busy", state === "loading" ? "true" : "false");
    }
    if (prev !== state) {
      _notifySlotStateChange(containerEl, state);
    }
  }

  function _renderLoadingSkeleton(containerEl) {
    if (!containerEl) return;
    _setSlotState(containerEl, "loading");
    if (containerEl.querySelector && containerEl.querySelector(".hugur-openui-skeleton")) {
      return;
    }
    delete containerEl._hugurFallbackResponse;
    const skel = document.createElement("div");
    skel.className = "hugur-openui-skeleton";
    skel.setAttribute("role", "status");
    skel.setAttribute("aria-live", "polite");
    skel.setAttribute("aria-label", "Loading interactive view");

    const hdr = document.createElement("div");
    hdr.className = "hugur-openui-skeleton-hdr";
    const titleBar = document.createElement("div");
    titleBar.className = "hugur-openui-skeleton-bar hugur-openui-skeleton-title";
    const label = document.createElement("span");
    label.className = "hugur-openui-skeleton-label";
    label.textContent = "Loading interactive view...";
    hdr.appendChild(titleBar);
    hdr.appendChild(label);

    const body = document.createElement("div");
    body.className = "hugur-openui-skeleton-body";
    const line1 = document.createElement("div");
    line1.className = "hugur-openui-skeleton-bar hugur-openui-skeleton-line-lg";
    const line2 = document.createElement("div");
    line2.className = "hugur-openui-skeleton-bar hugur-openui-skeleton-line-md";
    const block = document.createElement("div");
    block.className = "hugur-openui-skeleton-block";
    body.appendChild(line1);
    body.appendChild(line2);
    body.appendChild(block);

    skel.appendChild(hdr);
    skel.appendChild(body);
    containerEl.replaceChildren(skel);
  }

  function _formatErrorCode(err) {
    const msg = String((err && err.message) || err || "").toLowerCase();
    if (msg.includes("stylesheet") || msg.includes("css")) return "ERR_STYLESHEET_LOAD";
    if (msg.includes("timeout")) return "ERR_BUNDLE_TIMEOUT";
    if (msg.includes("bundle")) return "ERR_BUNDLE_LOAD";
    return "ERR_OPENUI_LOAD";
  }

  function _renderFallback(containerEl, opts, err) {
    if (!containerEl) return;
    const safeOpts = opts || {};
    const normalizedResponse = stripScriptsMarker(safeOpts.response || "");
    const errorCode = _formatErrorCode(err);
    _setSlotState(containerEl, "error");

    if (
      containerEl._hugurFallbackResponse === normalizedResponse &&
      containerEl.querySelector &&
      containerEl.querySelector(".hugur-openui-error-fallback")
    ) {
      return;
    }

    const card = document.createElement("section");
    card.className = "hugur-openui-error-fallback";
    card.setAttribute("role", "region");
    card.setAttribute("aria-label", "OpenUI Interactive View Error");

    const top = document.createElement("div");
    top.className = "hugur-openui-error-top";

    const headLeft = document.createElement("div");
    headLeft.className = "hugur-openui-error-head";

    const icon = document.createElement("span");
    icon.className = "hugur-openui-error-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "!";

    const textWrap = document.createElement("div");
    textWrap.className = "hugur-openui-error-copy";

    const title = document.createElement("strong");
    title.className = "hugur-openui-error-title";
    title.textContent = "Interactive view could not load";

    const desc = document.createElement("p");
    desc.className = "hugur-openui-error-desc";
    desc.textContent = "The OpenUI bundle could not be loaded right now.";

    textWrap.appendChild(title);
    textWrap.appendChild(desc);
    headLeft.appendChild(icon);
    headLeft.appendChild(textWrap);

    const codeBadge = document.createElement("span");
    codeBadge.className = "hugur-openui-error-code";
    codeBadge.textContent = errorCode;

    top.appendChild(headLeft);
    top.appendChild(codeBadge);

    const actions = document.createElement("div");
    actions.className = "hugur-openui-error-actions";

    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.className = "btn btn-primary btn-sm hugur-openui-retry-btn";
    retryBtn.textContent = "Retry Load";
    retryBtn.addEventListener("click", () => {
      if (retryBtn.getAttribute("aria-busy") === "true") return;
      retryBtn.setAttribute("aria-busy", "true");
      retryBtn.setAttribute("aria-disabled", "true");
      _renderLoadingSkeleton(containerEl);
      Host.ensureLoaded().then(
        () => {
          if (!containerEl || containerEl.isConnected === false) return;
          Host.mountOrUpdate(containerEl, safeOpts);
        },
        (retryErr) => {
          if (!containerEl || containerEl.isConnected === false) return;
          _renderFallback(containerEl, safeOpts, retryErr);
        }
      );
    });
    actions.appendChild(retryBtn);

    const details = document.createElement("details");
    details.className = "hugur-openui-source-details";
    const summary = document.createElement("summary");
    summary.textContent = "View OpenUI Source";
    const pre = document.createElement("pre");
    pre.className = "hugur-openui-source-pre a11y-scroll-region";
    pre.setAttribute("tabindex", "0");
    pre.setAttribute("role", "region");
    pre.setAttribute("aria-label", "OpenUI fallback source");
    pre.textContent = normalizedResponse;
    details.appendChild(summary);
    details.appendChild(pre);

    card.appendChild(top);
    card.appendChild(actions);
    card.appendChild(details);
    containerEl.replaceChildren(card);
    containerEl._hugurFallbackResponse = normalizedResponse;

    if (global.HugurA11y && typeof global.HugurA11y.announceAlert === "function") {
      global.HugurA11y.announceAlert(
        "OpenUI interactive renderer failed to load. You can retry loading or view the collapsed OpenUI source."
      );
    }
  }

  function _loadOpenUIStylesheet() {
    if (_stylesLoaded) return Promise.resolve(true);
    if (typeof document === "undefined" || !document.head) {
      return Promise.reject(new Error("Document head unavailable for OpenUI styles"));
    }

    const existing = document.head.querySelector('link[rel="stylesheet"][data-hugur-openui-styles="1"], link[rel="stylesheet"][href*="openui-styles.css"]');
    if (existing) {
      if (existing.sheet) {
        _stylesLoaded = true;
        return Promise.resolve(true);
      }
      return new Promise((resolve, reject) => {
        existing.addEventListener("load", () => {
          _stylesLoaded = true;
          resolve(true);
        }, { once: true });
        existing.addEventListener("error", () => {
          try { existing.remove(); } catch (_) {}
          reject(new Error(`Failed to load OpenUI stylesheet: ${_OPENUI_STYLE_HREF}`));
        }, { once: true });
      });
    }

    return new Promise((resolve, reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = _OPENUI_STYLE_HREF;
      link.setAttribute("data-hugur-openui-styles", "1");
      link.addEventListener("load", () => {
        _stylesLoaded = true;
        resolve(true);
      }, { once: true });
      link.addEventListener("error", () => {
        try { link.remove(); } catch (_) {}
        reject(new Error(`Failed to load OpenUI stylesheet: ${_OPENUI_STYLE_HREF}`));
      }, { once: true });

      const styleCssLink = document.head.querySelector('link[rel="stylesheet"][href*="style.css"]');
      if (styleCssLink && styleCssLink.parentNode === document.head) {
        document.head.insertBefore(link, styleCssLink);
      } else if (document.head.firstChild) {
        document.head.insertBefore(link, document.head.firstChild);
      } else {
        document.head.appendChild(link);
      }
    });
  }

  function _loadOpenUIBundleScript() {
    if (Host.isAvailable()) return Promise.resolve(true);
    if (typeof document === "undefined" || !document.head) {
      return Promise.reject(new Error("Document head unavailable for OpenUI bundle"));
    }

    return new Promise((resolve, reject) => {
      const existing = document.querySelector('script[data-hugur-openui-bundle="1"]');
      if (existing) {
        try { existing.remove(); } catch (_) {}
      }
      const script = document.createElement("script");
      script.src = _OPENUI_BUNDLE_SRC;
      script.async = true;
      script.setAttribute("data-hugur-openui-bundle", "1");
      script.addEventListener("load", () => {
        if (Host.isAvailable()) {
          resolve(true);
        } else {
          try { script.remove(); } catch (_) {}
          reject(new Error("OpenUI bundle loaded without initializing window.__HugurOpenUI"));
        }
      }, { once: true });
      script.addEventListener("error", () => {
        try { script.remove(); } catch (_) {}
        reject(new Error(`Failed to load OpenUI bundle: ${_OPENUI_BUNDLE_SRC}`));
      }, { once: true });
      document.head.appendChild(script);
    });
  }

  function _flushPendingMounts() {
    const entries = Array.from(_pendingMounts.entries());
    _pendingMounts.clear();
    for (const [containerEl, latestOpts] of entries) {
      if (!containerEl || containerEl.isConnected === false) continue;
      Host.mountOrUpdate(containerEl, latestOpts);
    }
  }

  function _renderPendingFallbacks(err) {
    const entries = Array.from(_pendingMounts.entries());
    _pendingMounts.clear();
    for (const [containerEl, latestOpts] of entries) {
      if (!containerEl || containerEl.isConnected === false) continue;
      _renderFallback(containerEl, latestOpts, err);
    }
  }

  const Host = {
    isAvailable() {
      return !!(global.__HugurOpenUI && global.__HugurOpenUI.Renderer && global.__HugurOpenUI.createRoot);
    },

    getSlotState(containerEl) {
      if (!containerEl || typeof containerEl.getAttribute !== "function") return null;
      return containerEl.getAttribute("data-openui-state");
    },

    ensureLoaded() {
      if (this.isAvailable() && _stylesLoaded) {
        return Promise.resolve(true);
      }
      if (_loadPromise) {
        return _loadPromise;
      }
      _loadPromise = Promise.all([_loadOpenUIStylesheet(), _loadOpenUIBundleScript()]).then(
        () => true,
        (err) => {
          _loadPromise = null;
          throw err;
        }
      );
      return _loadPromise;
    },

    parseHybridSegments,
    hasOpenUISegments,

    mountOrUpdate(containerEl, opts) {
      if (!containerEl) return false;
      const safeOpts = opts || {};
      if (!this.isAvailable() || (_loadPromise && !_stylesLoaded)) {
        containerEl.classList.add("hugur-openui-slot");
        _renderLoadingSkeleton(containerEl);
        _pendingMounts.set(containerEl, safeOpts);
        if (!_pendingFlushAttached) {
          _pendingFlushAttached = true;
          this.ensureLoaded().then(
            () => {
              _pendingFlushAttached = false;
              _flushPendingMounts();
            },
            (err) => {
              _pendingFlushAttached = false;
              _renderPendingFallbacks(err);
            }
          );
        }
        return false;
      }

      _pendingMounts.delete(containerEl);
      const OUI = global.__HugurOpenUI;
      const normalizedResponse = stripScriptsMarker(safeOpts.response || "");
      const streamingFlag = !!safeOpts.isStreaming;
      const themeMode = _currentThemeMode();
      const initialState = safeOpts.initialState || undefined;
      let record = _mountedRoots.get(containerEl);
      if (!record) {
        containerEl.classList.add("hugur-openui-slot");
        delete containerEl._hugurFallbackResponse;
        if (typeof containerEl.replaceChildren === "function") {
          containerEl.replaceChildren();
        }
        const reactRoot = OUI.createRoot(containerEl);
        const callbacksRef = {
          onContinueChat: safeOpts.onContinueChat,
          onConfirmMutation: safeOpts.onConfirmMutation,
          onStateUpdate: safeOpts.onStateUpdate,
          onError: safeOpts.onError,
        };
        record = {
          reactRoot,
          callbacksRef,
          handleAction: _buildHandleAction(() => callbacksRef.onContinueChat),
          toolProvider: _buildToolProvider(() => callbacksRef.onConfirmMutation),
          onStateUpdate: (nextState) => {
            if (typeof callbacksRef.onStateUpdate === "function") {
              return callbacksRef.onStateUpdate(nextState);
            }
          },
          onError: (err) => {
            if (typeof callbacksRef.onError === "function") {
              return callbacksRef.onError(err);
            }
          },
          lastOpts: safeOpts,
          lastResponse: null,
          lastIsStreaming: null,
          lastThemeMode: null,
          lastInitialState: undefined,
          hasRendered: false,
        };
        _mountedRoots.set(containerEl, record);
      } else {
        record.lastOpts = safeOpts;
        record.callbacksRef.onContinueChat = safeOpts.onContinueChat;
        record.callbacksRef.onConfirmMutation = safeOpts.onConfirmMutation;
        record.callbacksRef.onStateUpdate = safeOpts.onStateUpdate;
        record.callbacksRef.onError = safeOpts.onError;
      }
      containerEl._hugurOpenUIOwner = true;
      _setSlotState(containerEl, "ready");

      // Memoize renders: skip redundant React render when DSL, streaming flag, theme, and initialState are unchanged
      if (
        record.hasRendered &&
        record.lastResponse === normalizedResponse &&
        record.lastIsStreaming === streamingFlag &&
        record.lastThemeMode === themeMode &&
        record.lastInitialState === initialState
      ) {
        return true;
      }

      const el = _createOpenUIElement(safeOpts, record, normalizedResponse, themeMode);
      if (el) {
        record.reactRoot.render(el);
        record.hasRendered = true;
        record.lastResponse = normalizedResponse;
        record.lastIsStreaming = streamingFlag;
        record.lastThemeMode = themeMode;
        record.lastInitialState = initialState;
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
        _pendingMounts.delete(node);
        const record = _mountedRoots.get(node);
        if (record && record.reactRoot) {
          try {
            record.reactRoot.unmount();
          } catch (_) {}
          _mountedRoots.delete(node);
        }
        if (node && "_hugurFallbackResponse" in node) {
          delete node._hugurFallbackResponse;
        }
        if (node && typeof node.removeAttribute === "function") {
          node.removeAttribute("data-openui-state");
          node.removeAttribute("aria-busy");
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
      const themeMode = _currentThemeMode();
      document.querySelectorAll(".hugur-openui-slot").forEach((slot) => {
        const record = _mountedRoots.get(slot);
        if (record && record.reactRoot && record.hasRendered && record.lastThemeMode !== themeMode) {
          const el = _createOpenUIElement(
            {
              response: record.lastResponse,
              isStreaming: record.lastIsStreaming,
              initialState: record.lastInitialState,
            },
            record,
            record.lastResponse,
            themeMode
          );
          if (el) {
            record.reactRoot.render(el);
            record.lastThemeMode = themeMode;
          }
        }
      });
    },
  };

  // Observe documentElement data-theme changes so OpenUI charts/tables/forms sync Dark <-> Light live
  if (typeof MutationObserver !== "undefined" && document.documentElement) {
    const obs = new MutationObserver(() => Host.refreshAllThemes());
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  global.HugurOpenUIHost = Host;
})(window);
