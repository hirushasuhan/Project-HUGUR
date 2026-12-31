/**
 * HUGUR Studio Sandboxed Artifact Preview Host
 *
 * Manages the collapsible right-side HTML/SVG live preview drawer in #view-chat:
 * - Renders HTML and SVG code blocks inside an isolated <iframe sandbox="allow-scripts">
 *   using srcdoc (never granting allow-same-origin or allow-top-navigation).
 * - Injects a strict local-only Content-Security-Policy meta tag into every srcdoc
 *   payload (delegating to the shared HugurCspSanitizer module in desktop/ui/csp_sanitizer.js)
 *   blocking outbound network requests (connect-src 'none', frame-src 'none') and
 *   permitting only inline scripts, inline styles, and data: images.
 * - Bundles sibling css and js/javascript fenced blocks from the same assistant message
 *   into a single self-contained HTML document before rendering.
 * - Tracks per-conversation preview versions (v1, v2, ...), Preview/Source tabs,
 *   SVG pan and zoom controls, fullscreen mode, reload, and .html/.svg file downloads.
 */
(function (global) {
  "use strict";

  const AUTO_OPEN_STORAGE_KEY = "hugur_artifact_preview_auto_open";
  const MAX_DIAGNOSTICS_PER_RENDER = 50;
  const SVG_PAN_STEP_PX = 24;
  const SVG_PAN_SHIFT_STEP_PX = 64;
  const FOCUSABLE_SELECTOR = [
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
  const SKIP_INERT_TAGS = new Set(["SCRIPT", "STYLE", "LINK", "META", "TEMPLATE", "NOSCRIPT"]);
  let _renderTokenSeq = 0;

  // Strict local-only CSP: blocks outbound network & nested frames, permits inline scripts/styles & data: images.
  const STRICT_PREVIEW_CSP =
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none';";

  function _createRenderToken() {
    _renderTokenSeq += 1;
    try {
      if (global.crypto && typeof global.crypto.getRandomValues === "function") {
        const buf = new Uint32Array(2);
        global.crypto.getRandomValues(buf);
        return `rt-${_renderTokenSeq}-${buf[0].toString(16)}${buf[1].toString(16)}`;
      }
    } catch { /* ignore */ }
    return `rt-${_renderTokenSeq}-${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 10)}`;
  }

  function _truncateDiagnosticText(val, maxLen) {
    const str = Array.from(String(val == null ? "" : val), (ch) => {
      const code = ch.charCodeAt(0);
      return code <= 0x08 || code === 0x0b || code === 0x0c || (code >= 0x0e && code <= 0x1f) || code === 0x7f
        ? " "
        : ch;
    }).join("").trim();
    if (!maxLen || str.length <= maxLen) return str;
    return str.slice(0, Math.max(0, maxLen - 1)) + "\u2026";
  }

  function _getHostTheme() {
    if (
      typeof document !== "undefined" &&
      document.documentElement &&
      document.documentElement.getAttribute("data-theme") === "light"
    ) {
      return "light";
    }
    return "dark";
  }

  function _buildPreviewBridgeScript(renderToken) {
    const tokenJson = JSON.stringify(String(renderToken || ""));
    // Single-line IIFE injected directly after host CSP meta tag to avoid shifting user line numbers.
    const body =
      `(function(){var T=${tokenJson},N=0,M=120;` +
      `function tr(s,n){s=String(s==null?"":s).trim();return s.length>n?s.slice(0,n-1)+"\\u2026":s;}` +
      `function post(p){if(N>=M)return;N+=1;p.type="hugur-preview-diagnostic";p.token=T;try{window.parent.postMessage(p,"*");}catch(_){}}` +
      `window.addEventListener("securitypolicyviolation",function(e){` +
      `var d=tr((e&&(e.effectiveDirective||e.violatedDirective))||"policy",80);` +
      `var u=tr((e&&e.blockedURI)||"inline",240);` +
      `post({kind:"csp",directive:d,blockedUri:u,lineNumber:e&&typeof e.lineNumber==="number"?e.lineNumber:0,columnNumber:e&&typeof e.columnNumber==="number"?e.columnNumber:0,message:tr("CSP "+d+" blocked "+u,320)});` +
      `},true);` +
      `window.addEventListener("error",function(e){` +
      `if(!e)return;` +
      `var err=e.error,raw=e.message||(err&&err.message)||"Script error";` +
      `if(err&&err.name&&String(raw).indexOf(err.name)===-1){raw=err.name+": "+raw;}` +
      `post({kind:"error",message:tr(raw,320),lineNumber:typeof e.lineno==="number"?e.lineno:0,columnNumber:typeof e.colno==="number"?e.colno:0});` +
      `},false);` +
      `window.addEventListener("unhandledrejection",function(e){` +
      `var r=e&&e.reason,msg="",ln=0;` +
      `if(r instanceof Error){msg=(r.name?r.name+": ":"")+(r.message||"Unhandled promise rejection");var st=String(r.stack||"").match(/:(\\d+):\\d+/);if(st)ln=parseInt(st[1],10)||0;}` +
      `else if(typeof r==="string"){msg=r;}` +
      `else{try{msg=JSON.stringify(r);}catch(_){msg=String(r);}}` +
      `post({kind:"unhandledrejection",message:tr(msg||"Unhandled promise rejection",320),lineNumber:ln,columnNumber:0});` +
      `},false);` +
      `window.__hugurEscapeBridgeInstalled=true;` +
      `window.addEventListener("keydown",function(e){` +
      `if(!e||e.key!=="Escape"||e.defaultPrevented||e.altKey||e.ctrlKey||e.metaKey||e.shiftKey)return;` +
      `try{window.parent.postMessage({type:"hugur-preview-escape",token:T},"*");}catch(_){}` +
      `});` +
      `window.addEventListener("message",function(ev){` +
      `if(ev.source!==window.parent)return;` +
      `var d=ev&&ev.data;if(!d||d.type!=="hugur-preview-theme")return;` +
      `if(T&&d.token&&d.token!==T)return;` +
      `var light=d.theme==="light",root=document.documentElement;` +
      `if(!root)return;` +
      `root.setAttribute("data-theme",light?"light":"dark");` +
      `root.style.colorScheme=light?"light":"dark";` +
      `root.style.setProperty("--hugur-preview-bg",light?"#ffffff":"#050505");` +
      `root.style.setProperty("--hugur-preview-fg",light?"#111111":"#e5e5e5");` +
      `root.style.setProperty("--hugur-svg-bg",light?"#f7f7f7":"#0a0a0a");` +
      `root.style.setProperty("--hugur-svg-grid",light?"rgba(0,0,0,0.06)":"rgba(255,255,255,0.05)");` +
      `root.style.setProperty("--hugur-svg-focus",light?"#000000":"#ffffff");` +
      `});` +
      `})();`;
    return `<script data-hugur-bridge="1">${body}</script>`;
  }

  function _injectPreviewBridge(htmlWithCsp, renderToken) {
    const htmlStr = String(htmlWithCsp || "");
    const bridgeTag = _buildPreviewBridgeScript(renderToken);
    const cspMetaRe = /<meta\b[^>]*http-equiv\s*=\s*(?:"Content-Security-Policy"|'Content-Security-Policy'|Content-Security-Policy)[^>]*>/i;
    const match = cspMetaRe.exec(htmlStr);
    if (match) {
      const insertAt = match.index + match[0].length;
      return htmlStr.slice(0, insertAt) + bridgeTag + htmlStr.slice(insertAt);
    }
    const headMatch = /<head\b[^>]*>/i.exec(htmlStr);
    if (headMatch) {
      const insertAt = headMatch.index + headMatch[0].length;
      return htmlStr.slice(0, insertAt) + bridgeTag + htmlStr.slice(insertAt);
    }
    return bridgeTag + htmlStr;
  }

  function _getCspSanitizer() {
    if (global.HugurCspSanitizer) {
      return global.HugurCspSanitizer;
    }
    if (typeof require === "function") {
      return require("../csp_sanitizer.js");
    }
    throw new Error("HugurCspSanitizer is not loaded");
  }

  function _normalizeCspHeader(cspHeader) {
    return _getCspSanitizer().normalizeCspHeader(cspHeader, STRICT_PREVIEW_CSP);
  }

  function _injectCspMetaTokenizer(htmlStr, policy) {
    return _getCspSanitizer().injectCspMetaTokenizer(htmlStr, policy);
  }

  function _injectCspMeta(rawHtml, cspHeader) {
    return _getCspSanitizer().injectCspMeta(rawHtml, cspHeader, STRICT_PREVIEW_CSP);
  }

  function _isPreviewableLang(lang, code) {
    const norm = String(lang || "").trim().toLowerCase();
    if (norm === "html" || norm === "htm" || norm === "svg") return true;
    if (norm === "xml" && /<svg(?:\s|>|\/)/i.test(String(code || ""))) return true;
    return false;
  }

  function _classifyPreviewKind(lang, code) {
    const norm = String(lang || "").trim().toLowerCase();
    if (norm === "svg") return "svg";
    if (norm === "xml" && /<svg(?:\s|>|\/)/i.test(String(code || ""))) return "svg";
    if (norm === "html" || norm === "htm") return "html";
    return null;
  }

  function _inferFilename(rawText, kind, fallbackIndex) {
    const ext = kind === "svg" ? "svg" : "html";
    const text = String(rawText || "");
    const re = kind === "svg"
      ? /[`"'(\s]([a-zA-Z0-9._-]+\.svg)\b/i
      : /[`"'(\s]([a-zA-Z0-9._-]+\.html?)\b/i;
    const match = text.match(re);
    if (match && match[1]) {
      return match[1].replace(/^[^a-zA-Z0-9._-]+/, "");
    }
    return `preview-v${Math.max(1, Number(fallbackIndex) || 1)}.${ext}`;
  }

  function _escapeStyleClosing(css) {
    return String(css || "").replace(/<\/style/gi, "<\\/style");
  }

  function _escapeScriptClosing(js) {
    return String(js || "").replace(/<\/script/gi, "<\\/script");
  }

  function bundleHtmlDocument(htmlCode, cssBlocks, jsBlocks) {
    const rawHtml = String(htmlCode || "").trim();
    const cssList = Array.isArray(cssBlocks) ? cssBlocks.filter((c) => c && String(c).trim()) : [];
    const jsList = Array.isArray(jsBlocks) ? jsBlocks.filter((j) => j && String(j).trim()) : [];

    const combinedCss = cssList.map(_escapeStyleClosing).join("\n\n");
    const combinedJs = jsList.map(_escapeScriptClosing).join("\n\n");
    const styleTag = combinedCss ? `<style>\n${combinedCss}\n</style>` : "";
    const scriptTag = combinedJs ? `<script>\n${combinedJs}\n</script>` : "";

    const hasDocShell = /<html[\s>]/i.test(rawHtml) || /<!doctype\s+html/i.test(rawHtml);

    if (!hasDocShell) {
      const isDark = _getHostTheme() !== "light";
      const baseReset = `<style>
:root {
  color-scheme: ${isDark ? "dark" : "light"};
  --hugur-preview-bg: ${isDark ? "#050505" : "#ffffff"};
  --hugur-preview-fg: ${isDark ? "#e5e5e5" : "#111111"};
}
*, *::before, *::after { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 16px;
  min-height: 100%;
  background: var(--hugur-preview-bg);
  color: var(--hugur-preview-fg);
  font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}
</style>`;
      return [
        "<!DOCTYPE html>",
        `<html lang="en" data-theme="${isDark ? "dark" : "light"}">`,
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        baseReset,
        styleTag,
        "</head>",
        "<body>",
        rawHtml,
        scriptTag,
        "</body>",
        "</html>",
      ]
        .filter(Boolean)
        .join("\n");
    }

    let doc = rawHtml;
    if (styleTag) {
      if (/<\/head>/i.test(doc)) {
        doc = doc.replace(/<\/head>/i, `${styleTag}\n</head>`);
      } else if (/<head[^>]*>/i.test(doc)) {
        doc = doc.replace(/<head[^>]*>/i, (m) => `${m}\n${styleTag}`);
      } else if (/<body[^>]*>/i.test(doc)) {
        doc = doc.replace(/<body[^>]*>/i, (m) => `<head>${styleTag}</head>\n${m}`);
      } else {
        doc = `${styleTag}\n${doc}`;
      }
    }
    if (scriptTag) {
      if (/<\/body>/i.test(doc)) {
        doc = doc.replace(/<\/body>/i, `${scriptTag}\n</body>`);
      } else if (/<\/html>/i.test(doc)) {
        doc = doc.replace(/<\/html>/i, `${scriptTag}\n</html>`);
      } else {
        doc = `${doc}\n${scriptTag}`;
      }
    }
    return doc;
  }

  function buildSvgPreviewDocument(svgCode) {
    const cleanSvg = String(svgCode || "").trim();
    const isDark = _getHostTheme() !== "light";
    const bg = isDark ? "#0a0a0a" : "#f7f7f7";
    const grid = isDark ? "rgba(255,255,255,0.05)" : "rgba(0,0,0,0.06)";
    const focusColor = isDark ? "#ffffff" : "#000000";
    return `<!DOCTYPE html>
<html lang="en" data-theme="${isDark ? "dark" : "light"}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {
    color-scheme: ${isDark ? "dark" : "light"};
    --hugur-svg-bg: ${bg};
    --hugur-svg-grid: ${grid};
    --hugur-svg-focus: ${focusColor};
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    overflow: hidden;
    background-color: var(--hugur-svg-bg);
    background-image:
      linear-gradient(to right, var(--hugur-svg-grid) 1px, transparent 1px),
      linear-gradient(to bottom, var(--hugur-svg-grid) 1px, transparent 1px);
    background-size: 20px 20px;
    user-select: none;
  }
  #svg-stage {
    width: 100%;
    height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: grab;
    overflow: hidden;
  }
  #svg-stage:focus-visible {
    outline: 2px solid var(--hugur-svg-focus);
    outline-offset: -2px;
  }
  #svg-stage.dragging { cursor: grabbing; }
  #svg-viewport {
    transform-origin: center center;
    transition: transform 0.08s ease-out;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 24px;
  }
  #svg-stage.dragging #svg-viewport { transition: none; }
  #svg-viewport > svg {
    max-width: 86vw;
    max-height: 86vh;
    display: block;
  }
</style>
</head>
<body>
<div id="svg-stage" tabindex="0" role="application" aria-label="Interactive SVG preview canvas">
  <div id="svg-viewport">${cleanSvg}</div>
</div>
<script>
(function () {
  var stage = document.getElementById("svg-stage");
  var vp = document.getElementById("svg-viewport");
  var scale = 1;
  var panX = 0;
  var panY = 0;
  var dragging = false;
  var startX = 0;
  var startY = 0;

  function clampScale(s) {
    return Math.max(0.25, Math.min(8, Math.round(s * 100) / 100));
  }

  function clampPanDelta(delta) {
    if (typeof delta !== "number" || !isFinite(delta)) return 0;
    return Math.max(-2000, Math.min(2000, delta));
  }

  function applyTransform() {
    vp.style.transform = "translate(" + panX + "px, " + panY + "px) scale(" + scale + ")";
    try {
      window.parent.postMessage({ type: "hugur-svg-zoom-state", scale: scale, panX: panX, panY: panY }, "*");
    } catch (_) {}
  }

  stage.addEventListener("pointerdown", function (e) {
    if (e.button !== 0) return;
    dragging = true;
    startX = e.clientX - panX;
    startY = e.clientY - panY;
    stage.classList.add("dragging");
    if (stage.setPointerCapture) {
      try { stage.setPointerCapture(e.pointerId); } catch (_) {}
    }
  });

  stage.addEventListener("pointermove", function (e) {
    if (!dragging) return;
    panX = e.clientX - startX;
    panY = e.clientY - startY;
    applyTransform();
  });

  function stopDrag() {
    if (!dragging) return;
    dragging = false;
    stage.classList.remove("dragging");
  }
  stage.addEventListener("pointerup", stopDrag);
  stage.addEventListener("pointercancel", stopDrag);

  stage.addEventListener("wheel", function (e) {
    e.preventDefault();
    var factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
    scale = clampScale(scale * factor);
    applyTransform();
  }, { passive: false });

  stage.addEventListener("keydown", function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var step = e.shiftKey ? 64 : 24;
    if (e.key === "ArrowUp") {
      e.preventDefault();
      panY += step;
      applyTransform();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      panY -= step;
      applyTransform();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      panX += step;
      applyTransform();
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      panX -= step;
      applyTransform();
    } else if (e.key === "+" || e.key === "=") {
      e.preventDefault();
      scale = clampScale(scale * 1.25);
      applyTransform();
    } else if (e.key === "-" || e.key === "_") {
      e.preventDefault();
      scale = clampScale(scale / 1.25);
      applyTransform();
    } else if (e.key === "0" || e.key === "Home") {
      e.preventDefault();
      scale = 1;
      panX = 0;
      panY = 0;
      applyTransform();
    }
  });

  window.addEventListener("keydown", function (e) {
    if (window.__hugurEscapeBridgeInstalled) return;
    if (!e || e.key !== "Escape" || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    try {
      window.parent.postMessage({ type: "hugur-preview-escape" }, "*");
    } catch (_) {}
  });

  window.addEventListener("message", function (ev) {
    var msg = ev && ev.data;
    if (!msg || msg.type !== "hugur-svg-zoom") return;
    if (msg.action === "in") {
      scale = clampScale(scale * 1.25);
    } else if (msg.action === "out") {
      scale = clampScale(scale / 1.25);
    } else if (msg.action === "reset") {
      scale = 1;
      panX = 0;
      panY = 0;
    } else if (msg.action === "set" && typeof msg.scale === "number") {
      scale = clampScale(msg.scale);
    } else if (msg.action === "pan") {
      panX += clampPanDelta(msg.dx);
      panY += clampPanDelta(msg.dy);
    } else {
      return;
    }
    applyTransform();
  });

  applyTransform();
})();
</script>
</body>
</html>`;
  }

  function buildPreviewSrcdoc(artifact, opts) {
    if (!artifact) return "";
    const options = opts || {};
    const renderToken = typeof options.renderToken === "string" ? options.renderToken : "";
    let withCsp;
    if (artifact.kind === "svg") {
      const wrapped = buildSvgPreviewDocument(artifact.sourceCode || "");
      withCsp = _injectCspMeta(wrapped, STRICT_PREVIEW_CSP);
    } else {
      const bundled = bundleHtmlDocument(
        artifact.sourceCode || "",
        artifact.cssBlocks || [],
        artifact.jsBlocks || []
      );
      withCsp = _injectCspMeta(bundled, STRICT_PREVIEW_CSP);
    }
    return _injectPreviewBridge(withCsp, renderToken);
  }

  /**
   * Parse all closed fenced code blocks from a markdown assistant reply and produce
   * previewable artifact descriptors (bundling sibling css and js blocks into html blocks).
   */
  function extractArtifactsFromMarkdown(rawMarkdown, opts) {
    const text = String(rawMarkdown || "");
    if (!text || !text.includes("```")) return [];

    const options = opts || {};
    const blocks = [];
    const fenceRe = /```([a-zA-Z0-9_-]*)\r?\n([\s\S]*?)```/g;
    let m;
    while ((m = fenceRe.exec(text)) !== null) {
      const lang = String(m[1] || "").trim().toLowerCase();
      const code = String(m[2] || "").trim();
      if (!code) continue;
      blocks.push({ lang, code });
    }
    if (!blocks.length) return [];

    const cssBlocks = blocks.filter((b) => b.lang === "css").map((b) => b.code);
    const jsBlocks = blocks
      .filter((b) => b.lang === "js" || b.lang === "javascript")
      .map((b) => b.code);

    const artifacts = [];
    blocks.forEach((blk, idx) => {
      const kind = _classifyPreviewKind(blk.lang, blk.code);
      if (!kind) return;
      const isHtml = kind === "html";
      const attachedCss = isHtml ? cssBlocks : [];
      const attachedJs = isHtml ? jsBlocks : [];
      const bundledSource = isHtml
        ? bundleHtmlDocument(blk.code, attachedCss, attachedJs)
        : blk.code;
      artifacts.push({
        kind,
        lang: blk.lang || kind,
        sourceCode: blk.code,
        cssBlocks: attachedCss,
        jsBlocks: attachedJs,
        downloadCode: bundledSource,
        filename: _inferFilename(text, kind, (options.baseVersion || 0) + artifacts.length + 1),
        messageId: String(options.messageId || ""),
        blockIndex: idx,
      });
    });

    return artifacts;
  }

  function _fingerprintArtifact(artifact) {
    if (!artifact) return "";
    return [
      artifact.kind || "",
      artifact.messageId || "",
      artifact.sourceCode || "",
      (artifact.cssBlocks || []).join("\n---\n"),
      (artifact.jsBlocks || []).join("\n---\n"),
    ].join("\x1f");
  }

  const HugurArtifactPreviewHost = {
    _DEFAULT_CSP_POLICY: STRICT_PREVIEW_CSP,
    _sessionArtifacts: new Map(),
    _activeSessionId: "__default__",
    _activeIndex: -1,
    _activeTab: "preview",
    _isOpen: false,
    _isFullscreen: false,
    _svgScale: 1,
    _initialized: false,
    _resizeObserver: null,
    _themeObserver: null,
    _lastTriggerEl: null,
    _renderToken: "",
    _renderedTheme: "dark",
    _diagnostics: [],
    _diagnosticsExpanded: false,
    _diagnosticsDismissed: false,
    _copyResetTimer: null,
    _modeTablistController: null,
    _fullscreenInertedElements: new Set(),

    _normalizeCspHeader,
    _injectCspMeta,
    _injectCspMetaTokenizer,
    _injectPreviewBridge,
    _isPreviewableLang,
    bundleHtmlDocument,
    buildSvgPreviewDocument,
    buildPreviewSrcdoc,
    extractArtifactsFromMarkdown,

    isAutoOpenEnabled() {
      try {
        const stored = global.localStorage && global.localStorage.getItem(AUTO_OPEN_STORAGE_KEY);
        if (stored === null || stored === undefined) return true;
        return stored === "1" || stored === "true";
      } catch {
        return true;
      }
    },

    setAutoOpenEnabled(enabled) {
      const val = !!enabled;
      try {
        if (global.localStorage) {
          global.localStorage.setItem(AUTO_OPEN_STORAGE_KEY, val ? "1" : "0");
        }
      } catch { /* ignore */ }
      const chk = document.getElementById("chk-auto-open-preview");
      if (chk && chk.checked !== val) {
        chk.checked = val;
      }
      return val;
    },

    _getSessionKey(sessionId) {
      return String(sessionId || this._activeSessionId || "__default__");
    },

    getVersions(sessionId) {
      const key = this._getSessionKey(sessionId);
      let list = this._sessionArtifacts.get(key);
      if (!list) {
        list = [];
        this._sessionArtifacts.set(key, list);
      }
      return list;
    },

    getActiveArtifact() {
      const versions = this.getVersions();
      if (!versions.length) return null;
      const idx = Math.max(0, Math.min(this._activeIndex, versions.length - 1));
      return versions[idx] || null;
    },

    init() {
      if (this._initialized || typeof document === "undefined") return;
      this._initialized = true;

      const btnToggle = document.getElementById("btn-toggle-preview-drawer");
      const btnClose = document.getElementById("btn-close-preview-drawer");
      const versionSelect = document.getElementById("preview-version-select");
      const tabPreview = document.getElementById("btn-preview-tab-live");
      const tabSource = document.getElementById("btn-preview-tab-source");
      const btnCopy = document.getElementById("btn-preview-copy");
      const btnReload = document.getElementById("btn-preview-reload");
      const btnFullscreen = document.getElementById("btn-preview-fullscreen");
      const btnDownload = document.getElementById("btn-preview-download");
      const btnPanLeft = document.getElementById("btn-preview-svg-pan-left");
      const btnPanUp = document.getElementById("btn-preview-svg-pan-up");
      const btnPanDown = document.getElementById("btn-preview-svg-pan-down");
      const btnPanRight = document.getElementById("btn-preview-svg-pan-right");
      const btnZoomIn = document.getElementById("btn-preview-svg-zoom-in");
      const btnZoomOut = document.getElementById("btn-preview-svg-zoom-out");
      const btnZoomReset = document.getElementById("btn-preview-svg-zoom-reset");
      const chkAutoOpen = document.getElementById("chk-auto-open-preview");
      const btnDiagToggle = document.getElementById("btn-preview-diagnostics-toggle");
      const btnDiagSource = document.getElementById("btn-preview-diagnostics-source");
      const btnDiagDismiss = document.getElementById("btn-preview-diagnostics-dismiss");
      const frame = document.getElementById("artifact-preview-iframe");
      const modeTablist = document.querySelector("#artifact-preview-drawer .preview-mode-tabs");

      if (btnToggle) {
        btnToggle.addEventListener("click", () => {
          if (typeof global.closeChatToolsMenu === "function") {
            global.closeChatToolsMenu({ restoreFocus: false });
          }
          this.toggleDrawer(undefined, btnToggle);
        });
      }
      if (btnClose) {
        btnClose.addEventListener("click", () => {
          this.closeDrawer({ restoreFocus: true });
        });
      }
      if (versionSelect) {
        versionSelect.addEventListener("change", () => {
          const nextIdx = Number(versionSelect.value);
          if (!Number.isNaN(nextIdx)) {
            this.selectVersion(nextIdx);
          }
        });
      }
      if (tabPreview) {
        tabPreview.addEventListener("click", () => this.setTab("preview"));
      }
      if (tabSource) {
        tabSource.addEventListener("click", () => this.setTab("source"));
      }
      if (
        modeTablist &&
        global.HugurKeyboardMenu &&
        typeof global.HugurKeyboardMenu.createRovingTablistController === "function"
      ) {
        this._modeTablistController = global.HugurKeyboardMenu.createRovingTablistController({
          tablist: modeTablist,
          tabSelector: '[role="tab"]',
          onSelectTab: (tabEl) => {
            if (!tabEl) return;
            this.setTab(tabEl.id === "btn-preview-tab-source" ? "source" : "preview");
          },
        });
      }
      if (btnCopy) {
        btnCopy.addEventListener("click", () => this.copyCurrent());
      }
      if (btnReload) {
        btnReload.addEventListener("click", () => this.reloadCurrent());
      }
      if (btnFullscreen) {
        btnFullscreen.addEventListener("click", () => this.toggleFullscreen());
      }
      if (btnDownload) {
        btnDownload.addEventListener("click", () => this.downloadCurrent());
      }
      if (btnDiagToggle) {
        btnDiagToggle.addEventListener("click", () => {
          this._diagnosticsExpanded = !this._diagnosticsExpanded;
          this._renderDiagnosticsBanner();
        });
      }
      if (btnDiagSource) {
        btnDiagSource.addEventListener("click", () => this.setTab("source"));
      }
      if (btnDiagDismiss) {
        btnDiagDismiss.addEventListener("click", () => {
          this._diagnosticsDismissed = true;
          this._renderDiagnosticsBanner();
        });
      }
      if (frame) {
        frame.addEventListener("load", () => {
          if (this._isOpen && this.getActiveArtifact() && _getHostTheme() !== this._renderedTheme) {
            this._syncPreviewTheme();
          }
        });
      }
      if (btnPanLeft) {
        btnPanLeft.addEventListener("click", (e) => {
          const step = e && e.shiftKey ? SVG_PAN_SHIFT_STEP_PX : SVG_PAN_STEP_PX;
          this._sendSvgPan(step, 0);
        });
      }
      if (btnPanUp) {
        btnPanUp.addEventListener("click", (e) => {
          const step = e && e.shiftKey ? SVG_PAN_SHIFT_STEP_PX : SVG_PAN_STEP_PX;
          this._sendSvgPan(0, step);
        });
      }
      if (btnPanDown) {
        btnPanDown.addEventListener("click", (e) => {
          const step = e && e.shiftKey ? SVG_PAN_SHIFT_STEP_PX : SVG_PAN_STEP_PX;
          this._sendSvgPan(0, -step);
        });
      }
      if (btnPanRight) {
        btnPanRight.addEventListener("click", (e) => {
          const step = e && e.shiftKey ? SVG_PAN_SHIFT_STEP_PX : SVG_PAN_STEP_PX;
          this._sendSvgPan(-step, 0);
        });
      }
      if (btnZoomIn) {
        btnZoomIn.addEventListener("click", () => this._sendSvgZoom("in"));
      }
      if (btnZoomOut) {
        btnZoomOut.addEventListener("click", () => this._sendSvgZoom("out"));
      }
      if (btnZoomReset) {
        btnZoomReset.addEventListener("click", () => this._sendSvgZoom("reset"));
      }
      if (chkAutoOpen) {
        chkAutoOpen.checked = this.isAutoOpenEnabled();
        chkAutoOpen.addEventListener("change", () => {
          const enabled = this.setAutoOpenEnabled(chkAutoOpen.checked);
          if (typeof global.showToast === "function") {
            global.showToast(
              enabled
                ? "Auto-open Preview enabled for completed HTML/SVG replies"
                : "Auto-open Preview disabled (click Preview on code blocks to open)",
              "info"
            );
          }
        });
      }

      document.addEventListener(
        "keydown",
        (e) => {
          if (!this._isOpen) return;
          if (e.key === "Tab" && this._isFullscreen) {
            const drawer = document.getElementById("artifact-preview-drawer");
            if (!drawer || this._hasOtherOpenModal(drawer)) return;
            const focusables = this._getDrawerFocusables(drawer);
            if (!focusables.length) {
              e.preventDefault();
              drawer.focus();
              return;
            }
            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = document.activeElement;
            if (!drawer.contains(active)) {
              e.preventDefault();
              (e.shiftKey ? last : first).focus();
              return;
            }
            if (e.shiftKey) {
              if (active === first || active === drawer) {
                e.preventDefault();
                last.focus();
              }
            } else if (active === last) {
              e.preventDefault();
              first.focus();
            }
            return;
          }
          if (e.key !== "Escape" || e.defaultPrevented) return;
          const drawer = document.getElementById("artifact-preview-drawer");
          if (this._hasOtherOpenModal(drawer)) return;
          if (
            global.DisclosureOverlayController &&
            typeof global.DisclosureOverlayController.hasOpenOverlay === "function" &&
            global.DisclosureOverlayController.hasOpenOverlay()
          ) {
            return;
          }
          e.preventDefault();
          if (this._isFullscreen) {
            this.setFullscreen(false);
          } else {
            this.closeDrawer({ restoreFocus: true });
          }
        },
        true
      );

      document.addEventListener(
        "focusin",
        (e) => {
          if (!this._isOpen || !this._isFullscreen) return;
          const drawer = document.getElementById("artifact-preview-drawer");
          if (!drawer || this._hasOtherOpenModal(drawer)) return;
          const target = e.target;
          if (!target || drawer.contains(target)) return;
          const toastContainer = document.getElementById("toast-container");
          if (toastContainer && toastContainer.contains(target)) return;
          const focusables = this._getDrawerFocusables(drawer);
          if (focusables.length) {
            focusables[0].focus();
          } else if (typeof drawer.focus === "function") {
            drawer.focus();
          }
        },
        true
      );

      global.addEventListener("message", (ev) => {
        const previewFrame = document.getElementById("artifact-preview-iframe");
        if (!previewFrame || !previewFrame.contentWindow || ev.source !== previewFrame.contentWindow) return;
        const msg = ev.data;
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "hugur-svg-zoom-state" && typeof msg.scale === "number") {
          const clamped = Math.max(0.25, Math.min(8, msg.scale));
          this._svgScale = clamped;
          const zoomLabel = document.getElementById("preview-svg-zoom-label");
          if (zoomLabel) {
            zoomLabel.textContent = `${Math.round(clamped * 100)}%`;
          }
          return;
        }
        if (msg.type === "hugur-preview-diagnostic") {
          this._handleDiagnosticMessage(msg);
          return;
        }
        if (msg.type === "hugur-preview-escape") {
          if (!this._isOpen) return;
          if (this._renderToken && msg.token !== this._renderToken) return;
          const drawer = document.getElementById("artifact-preview-drawer");
          if (this._hasOtherOpenModal(drawer)) return;
          if (
            global.DisclosureOverlayController &&
            typeof global.DisclosureOverlayController.hasOpenOverlay === "function" &&
            global.DisclosureOverlayController.hasOpenOverlay()
          ) {
            return;
          }
          if (this._isFullscreen) {
            this.setFullscreen(false);
          } else {
            this.closeDrawer({ restoreFocus: true });
          }
        }
      });

      if (typeof global.MutationObserver === "function" && document.documentElement) {
        this._themeObserver = new global.MutationObserver(() => {
          this._syncPreviewTheme();
        });
        this._themeObserver.observe(document.documentElement, {
          attributes: true,
          attributeFilter: ["data-theme"],
        });
      }

      const stage = document.getElementById("artifact-preview-stage");
      if (stage && typeof global.ResizeObserver === "function") {
        this._resizeObserver = new global.ResizeObserver(() => {
          this._updateViewportDimensions();
        });
        this._resizeObserver.observe(stage);
      }

      this._syncHeaderBadge();
      this._renderDrawerState();
    },

    _announceStatus(text) {
      const liveEl = document.getElementById("artifact-preview-status-live");
      if (!liveEl) return;
      liveEl.textContent = "";
      liveEl.textContent = String(text || "");
    },

    _syncPreviewTheme() {
      const theme = _getHostTheme();
      this._renderedTheme = theme;
      if (!this._isOpen || !this.getActiveArtifact()) return;
      const frame = document.getElementById("artifact-preview-iframe");
      if (!frame || !frame.contentWindow) return;
      try {
        frame.contentWindow.postMessage(
          { type: "hugur-preview-theme", theme, token: this._renderToken },
          "*"
        );
      } catch { /* ignore */ }
    },

    _resetDiagnostics() {
      this._diagnostics = [];
      this._diagnosticsExpanded = false;
      this._diagnosticsDismissed = false;
      this._renderDiagnosticsBanner();
    },

    _handleDiagnosticMessage(msg) {
      if (!this._renderToken || typeof msg.token !== "string" || msg.token !== this._renderToken) {
        return;
      }
      const kind = msg.kind;
      if (kind !== "csp" && kind !== "error" && kind !== "unhandledrejection") {
        return;
      }

      if (kind === "csp") {
        const directive = _truncateDiagnosticText(msg.directive || "policy", 80) || "policy";
        const blockedUri = _truncateDiagnosticText(msg.blockedUri || "resource", 240) || "resource";
        const existing = this._diagnostics.find(
          (entry) =>
            entry.kind === "csp" &&
            entry.directive === directive &&
            entry.blockedUri === blockedUri
        );
        if (existing) {
          existing.count += 1;
          this._renderDiagnosticsBanner();
          return;
        }
        if (this._diagnostics.length >= MAX_DIAGNOSTICS_PER_RENDER) {
          return;
        }
        this._diagnostics.push({
          kind: "csp",
          directive,
          blockedUri,
          message: `CSP ${directive} blocked ${blockedUri}`,
          lineNumber: Math.max(0, Number(msg.lineNumber) || 0),
          count: 1,
        });
        this._renderDiagnosticsBanner();
        return;
      }

      if (this._diagnostics.length >= MAX_DIAGNOSTICS_PER_RENDER) {
        return;
      }
      const rawMessage = _truncateDiagnosticText(
        msg.message || (kind === "unhandledrejection" ? "Unhandled promise rejection" : "Script error"),
        320
      );
      const lineNumber = Math.max(0, Number(msg.lineNumber) || 0);
      this._diagnostics.push({
        kind,
        directive: "",
        blockedUri: "",
        message: rawMessage,
        lineNumber,
        count: 1,
      });
      this._renderDiagnosticsBanner();
    },

    _formatDiagnosticSummary() {
      let cspCount = 0;
      let scriptErrorCount = 0;
      for (const entry of this._diagnostics) {
        if (entry.kind === "csp") {
          cspCount += 1;
        } else {
          scriptErrorCount += 1;
        }
      }
      const parts = [];
      if (cspCount > 0) {
        parts.push(
          `${cspCount} external ${cspCount === 1 ? "resource" : "resources"} blocked by local-only sandbox`
        );
      }
      if (scriptErrorCount > 0) {
        parts.push(`${scriptErrorCount} script ${scriptErrorCount === 1 ? "error" : "errors"}`);
      }
      return parts.join(" \u00b7 ");
    },

    _formatDiagnosticLine(entry) {
      if (entry.kind === "csp") {
        const suffix = entry.count > 1 ? ` (\u00d7${entry.count})` : "";
        return `CSP ${entry.directive} blocked ${entry.blockedUri}${suffix}`;
      }
      const prefix = entry.kind === "unhandledrejection" ? "Unhandled rejection: " : "Runtime ";
      const lineSuffix = entry.lineNumber > 0 ? ` (line ${entry.lineNumber})` : "";
      return `${prefix}${entry.message}${lineSuffix}`;
    },

    _renderDiagnosticsBanner() {
      const banner = document.getElementById("artifact-preview-diagnostics");
      const summaryEl = document.getElementById("artifact-preview-diagnostics-summary");
      const toggleBtn = document.getElementById("btn-preview-diagnostics-toggle");
      const listEl = document.getElementById("artifact-preview-diagnostics-list");
      if (!banner) return;

      const hasArtifact = !!this.getActiveArtifact();
      const shouldShow = hasArtifact && this._diagnostics.length > 0 && !this._diagnosticsDismissed;
      banner.classList.toggle("hidden", !shouldShow);

      if (!shouldShow) {
        if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "false");
        if (listEl) {
          listEl.classList.add("hidden");
          listEl.replaceChildren();
        }
        return;
      }

      if (summaryEl) {
        summaryEl.textContent = this._formatDiagnosticSummary();
      }
      if (toggleBtn) {
        toggleBtn.setAttribute("aria-expanded", this._diagnosticsExpanded ? "true" : "false");
      }
      if (listEl) {
        listEl.classList.toggle("hidden", !this._diagnosticsExpanded);
        listEl.replaceChildren();
        for (const entry of this._diagnostics) {
          const li = document.createElement("li");
          if (entry.kind !== "csp") {
            li.className = "is-runtime-error";
          }
          li.textContent = this._formatDiagnosticLine(entry);
          listEl.appendChild(li);
        }
      }
    },

    _updateViewportDimensions() {
      const dimEl = document.getElementById("preview-footer-dimensions");
      const stage = document.getElementById("artifact-preview-stage");
      if (!dimEl || !stage) return;
      const rect = stage.getBoundingClientRect();
      const w = Math.round(rect.width);
      const h = Math.round(rect.height);
      if (w > 0 && h > 0) {
        dimEl.textContent = `${w}\u00d7${h}`;
      }
    },

    _sendSvgZoom(action, scale) {
      const frame = document.getElementById("artifact-preview-iframe");
      if (!frame || !frame.contentWindow) return;
      try {
        frame.contentWindow.postMessage({ type: "hugur-svg-zoom", action, scale }, "*");
      } catch { /* ignore */ }
    },

    _sendSvgPan(dx, dy) {
      const frame = document.getElementById("artifact-preview-iframe");
      if (!frame || !frame.contentWindow) return;
      try {
        frame.contentWindow.postMessage({ type: "hugur-svg-zoom", action: "pan", dx, dy }, "*");
      } catch { /* ignore */ }
    },

    _hasOtherOpenModal(drawer) {
      if (typeof document === "undefined") return false;
      const candidates = document.querySelectorAll(
        '.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'
      );
      for (const el of candidates) {
        if (
          el !== drawer &&
          !el.classList.contains("collapsed") &&
          !el.hasAttribute("hidden") &&
          el.getAttribute("aria-hidden") !== "true" &&
          (!el.style || el.style.display !== "none")
        ) {
          return true;
        }
      }
      return false;
    },

    _isInertExempt(el) {
      if (!el) return false;
      const attr =
        (global.HugurA11y && typeof global.HugurA11y.INERT_EXEMPT_ATTR === "string"
          ? global.HugurA11y.INERT_EXEMPT_ATTR
          : "data-a11y-inert-exempt");
      const selector = `[${attr}="true"]`;
      if (typeof el.getAttribute === "function" && el.getAttribute(attr) === "true") {
        return true;
      }
      if (typeof el.matches === "function" && el.matches(selector)) {
        return true;
      }
      if (typeof el.querySelector === "function" && el.querySelector(selector)) {
        return true;
      }
      return false;
    },

    _syncFullscreenInert(active) {
      if (typeof document === "undefined") return;
      const drawer = document.getElementById("artifact-preview-drawer");
      const desiredInert = new Set();

      if (active && drawer && !drawer.classList.contains("collapsed")) {
        const toastContainer = document.getElementById("toast-container");
        const livePolite = document.getElementById("hugur-a11y-live-polite");
        const liveAssertive = document.getElementById("hugur-a11y-live-assertive");
        const ancestors = new Set();

        let cur = drawer;
        while (cur && cur !== document.body && cur !== document.documentElement) {
          ancestors.add(cur);
          cur = cur.parentElement;
        }

        for (const node of ancestors) {
          const parent = node.parentElement;
          if (!parent) continue;
          for (const sibling of parent.children) {
            if (ancestors.has(sibling)) continue;
            if (SKIP_INERT_TAGS.has(sibling.tagName)) continue;
            if (this._isInertExempt(sibling)) continue;
            if (toastContainer && (sibling === toastContainer || sibling.contains(toastContainer))) continue;
            if (livePolite && (sibling === livePolite || sibling.contains(livePolite))) continue;
            if (liveAssertive && (sibling === liveAssertive || sibling.contains(liveAssertive))) continue;
            desiredInert.add(sibling);
          }
        }
      }

      for (const el of Array.from(this._fullscreenInertedElements)) {
        if (!desiredInert.has(el)) {
          try {
            el.inert = false;
          } catch { /* ignore */ }
          el.removeAttribute("inert");
          this._fullscreenInertedElements.delete(el);
        }
      }

      for (const el of desiredInert) {
        if (!this._fullscreenInertedElements.has(el) && !el.inert && !el.hasAttribute("inert")) {
          try {
            el.inert = true;
          } catch { /* ignore */ }
          el.setAttribute("inert", "");
          this._fullscreenInertedElements.add(el);
        }
      }
    },

    _getDrawerFocusables(drawer) {
      if (!drawer) return [];
      const nodes = Array.from(drawer.querySelectorAll(FOCUSABLE_SELECTOR));
      return nodes.filter((el) => {
        if (!el || !el.isConnected) return false;
        if (el.getAttribute("tabindex") === "-1" || el.tabIndex < 0) return false;
        if (el.hasAttribute("hidden") || el.classList.contains("hidden")) return false;
        if (el.closest(".hidden") || el.closest("[hidden]")) return false;
        if (el.closest("[inert]")) return false;
        if (el.getAttribute("aria-hidden") === "true") return false;
        if (el.style && (el.style.display === "none" || el.style.visibility === "hidden")) return false;
        if (typeof global.getComputedStyle === "function") {
          const cs = global.getComputedStyle(el);
          if (cs && (cs.display === "none" || cs.visibility === "hidden")) return false;
          if (el.offsetParent === null && (!cs || cs.position !== "fixed")) return false;
        }
        return true;
      });
    },

    setActiveSession(sessionId, messages) {
      this._activeSessionId = String(sessionId || "__default__");
      const list = [];
      if (Array.isArray(messages)) {
        messages.forEach((msg, mIdx) => {
          if (!msg || msg.role !== "assistant") return;
          const activeText =
            Array.isArray(msg.versions) && msg.versions.length
              ? (msg.versions[msg.active_version || 0] && msg.versions[msg.active_version || 0].text) ||
                msg.text ||
                ""
              : msg.text || "";
          const extracted = extractArtifactsFromMarkdown(activeText, {
            messageId: msg.id || `msg-${mIdx}`,
            baseVersion: list.length,
          });
          extracted.forEach((art) => {
            art.version = list.length + 1;
            art.fingerprint = _fingerprintArtifact(art);
            list.push(art);
          });
        });
      }
      this._sessionArtifacts.set(this._activeSessionId, list);
      this._activeIndex = list.length ? list.length - 1 : -1;
      this._syncHeaderBadge();
      if (this._isOpen) {
        if (!list.length) {
          this.closeDrawer({ restoreFocus: false });
        } else {
          this._renderDrawerState();
        }
      }
    },

    registerAssistantMessage(rawMarkdown, opts) {
      const options = opts || {};
      const sessionKey = this._getSessionKey(options.sessionId);
      const extracted = extractArtifactsFromMarkdown(rawMarkdown, {
        messageId: options.messageId || "",
        baseVersion: this.getVersions(sessionKey).length,
      });
      if (!extracted.length) return [];

      const versions = this.getVersions(sessionKey);
      const added = [];
      for (const art of extracted) {
        const fp = _fingerprintArtifact(art);
        const existingIdx = versions.findIndex((v) => v.fingerprint === fp);
        if (existingIdx !== -1) {
          added.push({ artifact: versions[existingIdx], index: existingIdx, isNew: false });
          continue;
        }
        art.version = versions.length + 1;
        art.fingerprint = fp;
        if (!art.filename || /^preview-v\d+\./.test(art.filename)) {
          art.filename = `preview-v${art.version}.${art.kind === "svg" ? "svg" : "html"}`;
        }
        versions.push(art);
        added.push({ artifact: art, index: versions.length - 1, isNew: true });
      }

      if (sessionKey === this._activeSessionId) {
        this._syncHeaderBadge();
        const latest = added[added.length - 1];
        if (latest) {
          this._activeIndex = latest.index;
          if (options.autoOpen !== false && this.isAutoOpenEnabled()) {
            this.openDrawer();
          } else if (this._isOpen) {
            this._renderDrawerState();
          }
        }
      }
      return added;
    },

    openFromCodeBlockButton(btnEl) {
      if (!btnEl) return;
      this._lastTriggerEl = btnEl;
      const wrapper = btnEl.closest(".code-block-wrapper");
      if (!wrapper) return;
      const codeEl = wrapper.querySelector("code");
      const codeText = codeEl ? codeEl.textContent || "" : "";
      if (!codeText.trim()) return;

      const langBadge = wrapper.querySelector(".code-lang");
      const rawLang =
        btnEl.getAttribute("data-preview-lang") ||
        wrapper.getAttribute("data-preview-lang") ||
        (langBadge ? langBadge.textContent : "") ||
        "html";
      const kind = _classifyPreviewKind(rawLang, codeText) || "html";

      // Bundle sibling css and js code blocks from the same assistant message
      const msgEl = wrapper.closest(".message.assistant");
      const msgId = msgEl
        ? msgEl.getAttribute("data-session-msg-id") || msgEl.id || ""
        : "";
      const cssBlocks = [];
      const jsBlocks = [];
      if (kind === "html" && msgEl) {
        const allWrappers = Array.from(msgEl.querySelectorAll(".code-block-wrapper"));
        for (const w of allWrappers) {
          if (w === wrapper) continue;
          const lEl = w.querySelector(".code-lang");
          const cEl = w.querySelector("code");
          const lNorm = (lEl ? lEl.textContent : "").trim().toLowerCase();
          const cVal = cEl ? (cEl.textContent || "").trim() : "";
          if (!cVal) continue;
          if (lNorm === "css") cssBlocks.push(cVal);
          else if (lNorm === "js" || lNorm === "javascript") jsBlocks.push(cVal);
        }
      }

      const msgTextForFilename = msgEl ? msgEl.textContent || "" : "";
      const versions = this.getVersions();
      const candidate = {
        kind,
        lang: rawLang.toLowerCase(),
        sourceCode: codeText.trim(),
        cssBlocks,
        jsBlocks,
        downloadCode:
          kind === "html"
            ? bundleHtmlDocument(codeText.trim(), cssBlocks, jsBlocks)
            : codeText.trim(),
        filename: _inferFilename(msgTextForFilename, kind, versions.length + 1),
        messageId: msgId,
      };
      const fp = _fingerprintArtifact(candidate);
      let idx = versions.findIndex((v) => v.fingerprint === fp);
      if (idx === -1) {
        // Also match by identical sourceCode + bundled blocks regardless of messageId
        idx = versions.findIndex(
          (v) =>
            v.kind === candidate.kind &&
            v.sourceCode === candidate.sourceCode &&
            (v.cssBlocks || []).join("\n") === cssBlocks.join("\n") &&
            (v.jsBlocks || []).join("\n") === jsBlocks.join("\n")
        );
      }
      if (idx === -1) {
        candidate.version = versions.length + 1;
        candidate.fingerprint = fp;
        versions.push(candidate);
        idx = versions.length - 1;
      }

      this._activeIndex = idx;
      this._activeTab = "preview";
      this._syncHeaderBadge();
      this.openDrawer();
    },

    openDrawer() {
      const drawer = document.getElementById("artifact-preview-drawer");
      const btn = document.getElementById("btn-toggle-preview-drawer");
      if (!drawer) return;

      if (global.RightDrawerCoordinator && typeof global.RightDrawerCoordinator.beforeOpen === "function") {
        global.RightDrawerCoordinator.beforeOpen("artifact-preview");
      } else {
        if (typeof global.toggleBranchesDrawer === "function") global.toggleBranchesDrawer(false);
        if (typeof global.setDocumentsDrawerOpen === "function") global.setDocumentsDrawerOpen(false);
      }

      this._isOpen = true;
      drawer.classList.remove("collapsed");
      drawer.inert = false;
      drawer.removeAttribute("inert");
      drawer.setAttribute("aria-hidden", "false");

      if (btn) {
        btn.classList.add("active");
        btn.setAttribute("aria-expanded", "true");
      }

      this._renderDrawerState();
      this._updateViewportDimensions();
    },

    closeDrawer(opts) {
      const options = opts || {};
      const drawer = document.getElementById("artifact-preview-drawer");
      const btn = document.getElementById("btn-toggle-preview-drawer");
      if (!drawer) return;

      const wasOpen = Boolean(this._isOpen || !drawer.classList.contains("collapsed"));
      const hadFocus = drawer.contains(document.activeElement);
      this._isOpen = false;
      this._isFullscreen = false;
      this._syncFullscreenInert(false);
      drawer.classList.remove("fullscreen");
      drawer.removeAttribute("role");
      drawer.removeAttribute("aria-modal");
      drawer.removeAttribute("aria-labelledby");
      drawer.classList.add("collapsed");
      drawer.inert = true;
      drawer.setAttribute("inert", "");
      drawer.setAttribute("aria-hidden", "true");

      if (btn) {
        btn.classList.remove("active");
        btn.setAttribute("aria-expanded", "false");
      }

      const btnFs = document.getElementById("btn-preview-fullscreen");
      if (btnFs) {
        btnFs.setAttribute("aria-pressed", "false");
        btnFs.textContent = "Fullscreen";
      }

      if (
        wasOpen &&
        global.RightDrawerCoordinator &&
        typeof global.RightDrawerCoordinator.afterClose === "function"
      ) {
        global.RightDrawerCoordinator.afterClose("artifact-preview");
      }

      if (options.restoreFocus || hadFocus) {
        const toolsBtn = document.getElementById("btn-chat-tools");
        const candidates = [this._lastTriggerEl, btn, toolsBtn];
        const target = candidates.find(
          (el) =>
            el &&
            document.contains(el) &&
            typeof el.focus === "function" &&
            !el.closest(".hidden") &&
            !el.closest("[inert]")
        );
        if (target) {
          target.focus();
        }
      }
    },

    toggleDrawer(forceOpen, triggerEl) {
      if (triggerEl) this._lastTriggerEl = triggerEl;
      const shouldOpen = typeof forceOpen === "boolean" ? forceOpen : !this._isOpen;
      if (shouldOpen) {
        this.openDrawer();
      } else {
        this.closeDrawer({ restoreFocus: true });
      }
    },

    selectVersion(index) {
      const versions = this.getVersions();
      if (!versions.length) return;
      const clamped = Math.max(0, Math.min(Number(index) || 0, versions.length - 1));
      this._activeIndex = clamped;
      this._svgScale = 1;
      this._renderDrawerState();
    },

    setTab(tabName) {
      const next = tabName === "source" ? "source" : "preview";
      this._activeTab = next;
      this._renderTabVisibility();
      if (this._modeTablistController && typeof this._modeTablistController.sync === "function") {
        this._modeTablistController.sync();
      }
    },

    setFullscreen(enabled) {
      const drawer = document.getElementById("artifact-preview-drawer");
      const btnFs = document.getElementById("btn-preview-fullscreen");
      if (!drawer) return;
      const wasFullscreen = this._isFullscreen;
      this._isFullscreen = !!enabled;
      drawer.classList.toggle("fullscreen", this._isFullscreen);
      if (this._isFullscreen) {
        drawer.setAttribute("role", "dialog");
        drawer.setAttribute("aria-modal", "true");
        drawer.setAttribute("aria-labelledby", "artifact-preview-title");
        if (!drawer.hasAttribute("tabindex")) {
          drawer.setAttribute("tabindex", "-1");
        }
      } else {
        drawer.removeAttribute("role");
        drawer.removeAttribute("aria-modal");
        drawer.removeAttribute("aria-labelledby");
      }
      this._syncFullscreenInert(this._isFullscreen && this._isOpen);
      if (btnFs) {
        btnFs.setAttribute("aria-pressed", this._isFullscreen ? "true" : "false");
        btnFs.textContent = this._isFullscreen ? "Exit Fullscreen" : "Fullscreen";
      }
      if (this._isFullscreen && this._isOpen) {
        if (!drawer.contains(document.activeElement)) {
          if (btnFs && !btnFs.disabled && typeof btnFs.focus === "function") {
            btnFs.focus();
          } else {
            const focusables = this._getDrawerFocusables(drawer);
            if (focusables.length) {
              focusables[0].focus();
            } else if (typeof drawer.focus === "function") {
              drawer.focus();
            }
          }
        }
      } else if (wasFullscreen && !this._isFullscreen && this._isOpen) {
        if (
          btnFs &&
          document.contains(btnFs) &&
          typeof btnFs.focus === "function" &&
          !btnFs.closest(".hidden") &&
          !btnFs.closest("[inert]")
        ) {
          btnFs.focus();
        }
      }
      this._updateViewportDimensions();
    },

    toggleFullscreen() {
      this.setFullscreen(!this._isFullscreen);
    },

    reloadCurrent() {
      const artifact = this.getActiveArtifact();
      if (!artifact) return;
      const frame = document.getElementById("artifact-preview-iframe");
      if (!frame) return;
      this._svgScale = 1;
      this._renderToken = _createRenderToken();
      this._renderedTheme = _getHostTheme();
      this._resetDiagnostics();
      const srcdoc = buildPreviewSrcdoc(artifact, { renderToken: this._renderToken });
      // Force reload even when srcdoc string is identical
      frame.setAttribute("sandbox", "allow-scripts");
      frame.srcdoc = "";
      frame.srcdoc = srcdoc;
      const zoomLabel = document.getElementById("preview-svg-zoom-label");
      if (zoomLabel) zoomLabel.textContent = "100%";
    },

    _fallbackCopyText(text) {
      if (typeof document === "undefined" || !document.body) return false;
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      let ok;
      try {
        ta.focus();
        ta.select();
        ok = typeof document.execCommand === "function" && document.execCommand("copy");
      } catch {
        ok = false;
      } finally {
        try {
          document.body.removeChild(ta);
        } catch { /* ignore */ }
      }
      return ok;
    },

    _onCopySuccess() {
      const btnCopy = document.getElementById("btn-preview-copy");
      if (btnCopy) {
        if (this._copyResetTimer) {
          clearTimeout(this._copyResetTimer);
          this._copyResetTimer = null;
        }
        btnCopy.textContent = "Copied";
        btnCopy.classList.add("copied");
        this._copyResetTimer = setTimeout(() => {
          btnCopy.textContent = "Copy";
          btnCopy.classList.remove("copied");
          this._copyResetTimer = null;
        }, 1800);
      }
      this._announceStatus("Copied bundled source to clipboard");
      if (typeof global.showToast === "function") {
        global.showToast("Copied bundled source to clipboard", "success");
      }
    },

    copyCurrent() {
      const artifact = this.getActiveArtifact();
      if (!artifact) return Promise.resolve(false);
      const content = artifact.downloadCode || artifact.sourceCode || "";
      if (!content) return Promise.resolve(false);

      const nav = global.navigator;
      if (nav && nav.clipboard && typeof nav.clipboard.writeText === "function") {
        return Promise.resolve()
          .then(() => nav.clipboard.writeText(content))
          .then(() => {
            this._onCopySuccess();
            return true;
          })
          .catch(() => {
            if (this._fallbackCopyText(content)) {
              this._onCopySuccess();
              return true;
            }
            if (typeof global.showToast === "function") {
              global.showToast("Could not copy source to clipboard", "error");
            }
            return false;
          });
      }

      if (this._fallbackCopyText(content)) {
        this._onCopySuccess();
        return Promise.resolve(true);
      }
      if (typeof global.showToast === "function") {
        global.showToast("Could not copy source to clipboard", "error");
      }
      return Promise.resolve(false);
    },

    downloadCurrent() {
      const artifact = this.getActiveArtifact();
      if (!artifact || typeof document === "undefined") return;
      const isSvg = artifact.kind === "svg";
      const mime = isSvg ? "image/svg+xml;charset=utf-8" : "text/html;charset=utf-8";
      const content = artifact.downloadCode || artifact.sourceCode || "";
      const filename =
        artifact.filename || `preview-v${artifact.version || 1}.${isSvg ? "svg" : "html"}`;

      try {
        const blob = new Blob([content], { type: mime });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        a.style.display = "none";
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(() => {
          try {
            URL.revokeObjectURL(url);
          } catch { /* ignore */ }
        }, 1000);
        if (typeof global.showToast === "function") {
          global.showToast(`Downloaded ${filename}`, "success");
        }
      } catch {
        if (typeof global.showToast === "function") {
          global.showToast("Could not download preview file", "error");
        }
      }
    },

    _syncHeaderBadge() {
      const badge = document.getElementById("preview-count-badge");
      if (badge) {
        badge.textContent = String(this.getVersions().length);
      }
      if (typeof global.syncChatToolsBadge === "function") {
        global.syncChatToolsBadge();
      }
    },

    _renderTabVisibility() {
      const tabPreview = document.getElementById("btn-preview-tab-live");
      const tabSource = document.getElementById("btn-preview-tab-source");
      const stage = document.getElementById("artifact-preview-stage");
      const sourcePane = document.getElementById("artifact-preview-source");
      const emptyPane = document.getElementById("artifact-preview-empty");
      const svgControls = document.getElementById("preview-svg-controls");

      const artifact = this.getActiveArtifact();
      const hasArtifact = !!artifact;
      const isSource = this._activeTab === "source";

      if (tabPreview) {
        tabPreview.classList.toggle("active", !isSource);
        tabPreview.setAttribute("aria-selected", !isSource ? "true" : "false");
      }
      if (tabSource) {
        tabSource.classList.toggle("active", isSource);
        tabSource.setAttribute("aria-selected", isSource ? "true" : "false");
      }
      if (emptyPane) emptyPane.classList.toggle("hidden", hasArtifact);
      if (stage) stage.classList.toggle("hidden", !hasArtifact || isSource);
      if (sourcePane) sourcePane.classList.toggle("hidden", !hasArtifact || !isSource);
      if (svgControls) {
        svgControls.classList.toggle("hidden", !hasArtifact || artifact.kind !== "svg" || isSource);
      }
      if (this._modeTablistController && typeof this._modeTablistController.sync === "function") {
        this._modeTablistController.sync();
      }
    },

    _renderDrawerState() {
      const versions = this.getVersions();
      const artifact = this.getActiveArtifact();
      const titleEl = document.getElementById("artifact-preview-title");
      const versionSelect = document.getElementById("preview-version-select");
      const frame = document.getElementById("artifact-preview-iframe");
      const sourceCodeEl = document.getElementById("artifact-preview-source-code");
      const btnCopy = document.getElementById("btn-preview-copy");
      const btnReload = document.getElementById("btn-preview-reload");
      const btnDownload = document.getElementById("btn-preview-download");
      const zoomLabel = document.getElementById("preview-svg-zoom-label");

      if (versionSelect) {
        versionSelect.replaceChildren();
        if (!versions.length) {
          const opt = document.createElement("option");
          opt.value = "";
          opt.textContent = "No versions";
          versionSelect.appendChild(opt);
          versionSelect.disabled = true;
        } else {
          versions.forEach((v, idx) => {
            const opt = document.createElement("option");
            opt.value = String(idx);
            const totalLabel = versions.length > 1 ? ` (${versions.length} versions)` : "";
            opt.textContent = `v${v.version || idx + 1}${idx === this._activeIndex ? totalLabel : ""}`;
            versionSelect.appendChild(opt);
          });
          versionSelect.disabled = false;
          versionSelect.value = String(Math.max(0, Math.min(this._activeIndex, versions.length - 1)));
        }
      }

      if (titleEl) {
        titleEl.textContent = artifact ? `Preview \u00b7 ${artifact.filename}` : "Preview";
      }
      if (btnCopy) btnCopy.disabled = !artifact;
      if (btnReload) btnReload.disabled = !artifact;
      if (btnDownload) btnDownload.disabled = !artifact;
      if (zoomLabel) zoomLabel.textContent = "100%";

      this._resetDiagnostics();

      if (artifact) {
        this._renderToken = _createRenderToken();
        this._renderedTheme = _getHostTheme();
        if (sourceCodeEl) {
          sourceCodeEl.textContent = artifact.downloadCode || artifact.sourceCode || "";
        }
        if (frame) {
          // Enforce sandbox attribute strictly on every render (never allow-same-origin / allow-top-navigation)
          frame.setAttribute("sandbox", "allow-scripts");
          frame.srcdoc = buildPreviewSrcdoc(artifact, { renderToken: this._renderToken });
        }
      } else {
        this._renderToken = "";
        if (sourceCodeEl) sourceCodeEl.textContent = "";
        if (frame) {
          frame.setAttribute("sandbox", "allow-scripts");
          frame.srcdoc = "";
        }
      }

      this._renderTabVisibility();
      this._renderDiagnosticsBanner();
      this._updateViewportDimensions();
    },
  };

  global.HugurArtifactPreviewHost = HugurArtifactPreviewHost;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = HugurArtifactPreviewHost;
  }
})(typeof window !== "undefined" ? window : globalThis);
