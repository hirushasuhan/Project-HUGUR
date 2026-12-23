/**
 * HUGUR Studio Sandboxed Artifact Preview Host
 *
 * Manages the collapsible right-side HTML/SVG live preview drawer in #view-chat:
 * - Renders HTML and SVG code blocks inside an isolated <iframe sandbox="allow-scripts">
 *   using srcdoc (never granting allow-same-origin or allow-top-navigation).
 * - Injects a strict local-only Content-Security-Policy meta tag into every srcdoc
 *   payload (reusing the DOMParser + tokenizer sanitization pattern from mcp_app_host.js)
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

  // Strict local-only CSP: blocks outbound network & nested frames, permits inline scripts/styles & data: images.
  const STRICT_PREVIEW_CSP =
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none';";

  function _normalizeCspHeader(cspHeader) {
    if (typeof cspHeader !== "string") return STRICT_PREVIEW_CSP;
    if (/[\x00-\x1f\x7f]/.test(cspHeader)) return STRICT_PREVIEW_CSP;
    const trimmed = cspHeader.trim();
    if (!trimmed) return STRICT_PREVIEW_CSP;
    return trimmed;
  }

  function _decodeHtmlAttrEntities(value) {
    return String(value || "")
      .replace(/&#x([0-9a-f]+);?/gi, (_, hex) => {
        const code = parseInt(hex, 16);
        return Number.isFinite(code) && code > 0 && code <= 0x10ffff
          ? String.fromCodePoint(code)
          : "";
      })
      .replace(/&#([0-9]+);?/g, (_, dec) => {
        const code = parseInt(dec, 10);
        return Number.isFinite(code) && code > 0 && code <= 0x10ffff
          ? String.fromCodePoint(code)
          : "";
      })
      .replace(/&amp;/gi, "&")
      .replace(/&quot;/gi, '"')
      .replace(/&apos;|&#39;/gi, "'")
      .replace(/&lt;/gi, "<")
      .replace(/&gt;/gi, ">");
  }

  function _isCspMetaTag(attrSegment) {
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
        const decoded = _decodeHtmlAttrEntities(attrVal).trim().toLowerCase();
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
  }

  function _injectCspMetaTokenizer(htmlStr, policy) {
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

      if (htmlStr[i + 1] === "/") {
        const closeMatch = /^<\/([A-Za-z][A-Za-z0-9:-]*)/.exec(htmlStr.slice(i, i + 64));
        if (closeMatch && inertContainerTags.has(closeMatch[1].toLowerCase()) && inertDepth > 0) {
          inertDepth -= 1;
        }
        const gt = htmlStr.indexOf(">", i + 2);
        i = gt === -1 ? len : gt + 1;
        continue;
      }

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
        if (!selfClosing) inertDepth += 1;
        i = j;
        continue;
      }

      if (inertDepth > 0) {
        i = j;
        continue;
      }

      if (tagName === "meta") {
        const attrSegment = htmlStr.slice(attrStart, j - 1);
        if (_isCspMetaTag(attrSegment)) {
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
  }

  function _injectCspMeta(rawHtml, cspHeader) {
    const htmlStr = String(rawHtml || "");
    const policy = _normalizeCspHeader(cspHeader);

    if (typeof global.DOMParser === "function") {
      try {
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
          const doctypePrefix =
            doc.doctype && doc.doctype.name ? "<!DOCTYPE " + doc.doctype.name + ">\n" : "";
          return doctypePrefix + doc.documentElement.outerHTML;
        }
      } catch (_) {
        // Fall through to tokenizer
      }
    }

    return _injectCspMetaTokenizer(htmlStr, policy);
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
      const isDark =
        typeof document !== "undefined" &&
        document.documentElement &&
        document.documentElement.getAttribute("data-theme") !== "light";
      const baseReset = `<style>
*, *::before, *::after { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 16px;
  min-height: 100%;
  background: ${isDark ? "#050505" : "#ffffff"};
  color: ${isDark ? "#e5e5e5" : "#111111"};
  font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}
</style>`;
      return [
        "<!DOCTYPE html>",
        '<html lang="en">',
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
    const isDark =
      typeof document !== "undefined" &&
      document.documentElement &&
      document.documentElement.getAttribute("data-theme") !== "light";
    const bg = isDark ? "#0a0a0a" : "#f7f7f7";
    const grid = isDark ? "rgba(255,255,255,0.05)" : "rgba(0,0,0,0.06)";
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    overflow: hidden;
    background-color: ${bg};
    background-image:
      linear-gradient(to right, ${grid} 1px, transparent 1px),
      linear-gradient(to bottom, ${grid} 1px, transparent 1px);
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
<div id="svg-stage" role="application" aria-label="Interactive SVG preview canvas">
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
    }
    applyTransform();
  });

  applyTransform();
})();
</script>
</body>
</html>`;
  }

  function buildPreviewSrcdoc(artifact) {
    if (!artifact) return "";
    if (artifact.kind === "svg") {
      const wrapped = buildSvgPreviewDocument(artifact.sourceCode || "");
      return _injectCspMeta(wrapped, STRICT_PREVIEW_CSP);
    }
    const bundled = bundleHtmlDocument(
      artifact.sourceCode || "",
      artifact.cssBlocks || [],
      artifact.jsBlocks || []
    );
    return _injectCspMeta(bundled, STRICT_PREVIEW_CSP);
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
    const fenceRe = /```([a-zA-Z0-9_\-]*)\r?\n([\s\S]*?)```/g;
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
    _lastTriggerEl: null,

    _normalizeCspHeader,
    _injectCspMeta,
    _injectCspMetaTokenizer,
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
      } catch (_) {
        return true;
      }
    },

    setAutoOpenEnabled(enabled) {
      const val = !!enabled;
      try {
        if (global.localStorage) {
          global.localStorage.setItem(AUTO_OPEN_STORAGE_KEY, val ? "1" : "0");
        }
      } catch (_) {}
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
      const btnReload = document.getElementById("btn-preview-reload");
      const btnFullscreen = document.getElementById("btn-preview-fullscreen");
      const btnDownload = document.getElementById("btn-preview-download");
      const btnZoomIn = document.getElementById("btn-preview-svg-zoom-in");
      const btnZoomOut = document.getElementById("btn-preview-svg-zoom-out");
      const btnZoomReset = document.getElementById("btn-preview-svg-zoom-reset");
      const chkAutoOpen = document.getElementById("chk-auto-open-preview");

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
      if (btnReload) {
        btnReload.addEventListener("click", () => this.reloadCurrent());
      }
      if (btnFullscreen) {
        btnFullscreen.addEventListener("click", () => this.toggleFullscreen());
      }
      if (btnDownload) {
        btnDownload.addEventListener("click", () => this.downloadCurrent());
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

      document.addEventListener("keydown", (e) => {
        if (e.key !== "Escape" || e.defaultPrevented || !this._isOpen) return;
        const hasOpenModal = Boolean(
          document.querySelector(
            '.modal-backdrop:not(.hidden), [role="dialog"][aria-modal="true"]:not(.hidden)'
          )
        );
        if (hasOpenModal) return;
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
      });

      global.addEventListener("message", (ev) => {
        const frame = document.getElementById("artifact-preview-iframe");
        if (!frame || !frame.contentWindow || ev.source !== frame.contentWindow) return;
        const msg = ev.data;
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "hugur-svg-zoom-state" && typeof msg.scale === "number") {
          const clamped = Math.max(0.25, Math.min(8, msg.scale));
          this._svgScale = clamped;
          const zoomLabel = document.getElementById("preview-svg-zoom-label");
          if (zoomLabel) {
            zoomLabel.textContent = `${Math.round(clamped * 100)}%`;
          }
        }
      });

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
      } catch (_) {}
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

      const hadFocus = drawer.contains(document.activeElement);
      this._isOpen = false;
      this._isFullscreen = false;
      drawer.classList.remove("fullscreen");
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
    },

    setFullscreen(enabled) {
      const drawer = document.getElementById("artifact-preview-drawer");
      const btnFs = document.getElementById("btn-preview-fullscreen");
      if (!drawer) return;
      this._isFullscreen = !!enabled;
      drawer.classList.toggle("fullscreen", this._isFullscreen);
      if (btnFs) {
        btnFs.setAttribute("aria-pressed", this._isFullscreen ? "true" : "false");
        btnFs.textContent = this._isFullscreen ? "Exit Fullscreen" : "Fullscreen";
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
      const srcdoc = buildPreviewSrcdoc(artifact);
      // Force reload even when srcdoc string is identical
      frame.setAttribute("sandbox", "allow-scripts");
      frame.srcdoc = "";
      frame.srcdoc = srcdoc;
      const zoomLabel = document.getElementById("preview-svg-zoom-label");
      if (zoomLabel) zoomLabel.textContent = "100%";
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
          } catch (_) {}
        }, 1000);
        if (typeof global.showToast === "function") {
          global.showToast(`Downloaded ${filename}`, "success");
        }
      } catch (_) {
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
    },

    _renderDrawerState() {
      const versions = this.getVersions();
      const artifact = this.getActiveArtifact();
      const titleEl = document.getElementById("artifact-preview-title");
      const versionSelect = document.getElementById("preview-version-select");
      const frame = document.getElementById("artifact-preview-iframe");
      const sourceCodeEl = document.getElementById("artifact-preview-source-code");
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
      if (btnReload) btnReload.disabled = !artifact;
      if (btnDownload) btnDownload.disabled = !artifact;
      if (zoomLabel) zoomLabel.textContent = "100%";

      if (artifact) {
        if (sourceCodeEl) {
          sourceCodeEl.textContent = artifact.downloadCode || artifact.sourceCode || "";
        }
        if (frame) {
          // Enforce sandbox attribute strictly on every render (never allow-same-origin / allow-top-navigation)
          frame.setAttribute("sandbox", "allow-scripts");
          frame.srcdoc = buildPreviewSrcdoc(artifact);
        }
      } else {
        if (sourceCodeEl) sourceCodeEl.textContent = "";
        if (frame) {
          frame.setAttribute("sandbox", "allow-scripts");
          frame.srcdoc = "";
        }
      }

      this._renderTabVisibility();
      this._updateViewportDimensions();
    },
  };

  global.HugurArtifactPreviewHost = HugurArtifactPreviewHost;

  if (typeof module !== "undefined" && module.exports) {
    module.exports = HugurArtifactPreviewHost;
  }
})(typeof window !== "undefined" ? window : globalThis);
