/**
 * HUGUR Studio Main-Thread Rich Markdown Hydration Module
 *
 * Hydrates Mermaid diagram placeholders and Deep Thought Graph accordions into
 * inline interactive SVGs using Mermaid with `securityLevel: "strict"` and
 * `startOnLoad: false`, handles post-stream code fence syntax highlighting,
 * theme re-hydration, zoom/view toggles, and click-to-copy LaTeX actions.
 *
 * Runs exclusively on the main UI thread (never imported inside Web Workers).
 */
(function (global) {
  "use strict";

  const _VENDOR_VERSION = "20261221";
  const _HLJS_SRC = `assets/vendor/hljs.min.js?v=${_VENDOR_VERSION}`;
  const _KATEX_CSS_HREF = `assets/vendor/katex.min.css?v=${_VENDOR_VERSION}`;
  const _KATEX_JS_SRC = `assets/vendor/katex.min.js?v=${_VENDOR_VERSION}`;
  const _MERMAID_SRC = `assets/vendor/mermaid.min.js?v=${_VENDOR_VERSION}`;

  let _mermaidSeq = 0;
  let _lastMermaidTheme = null;
  const _inFlightNodes = new WeakSet();
  const _inFlightCodeNodes = new WeakSet();
  const _inFlightMathNodes = new WeakSet();
  const _hydratedContainers = new WeakSet();

  let _hljsPromise = null;
  let _katexCssLoaded = false;
  let _katexCssPromise = null;
  let _katexJsPromise = null;
  let _mermaidPromise = null;

  function _getActiveTheme() {
    if (typeof document === "undefined" || !document.documentElement) return "dark";
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function _getHljs() {
    const h = global && global.hljs;
    return h && typeof h.highlight === "function" && typeof h.getLanguage === "function" ? h : null;
  }

  function _getKatex() {
    const k = global && global.katex;
    return k && typeof k.renderToString === "function" ? k : null;
  }

  function _getMermaid() {
    const m = global && global.mermaid;
    return m && typeof m.initialize === "function" && typeof m.render === "function" ? m : null;
  }

  function _loadScriptOnce(src, vendorKey, isReadyFn, label) {
    if (isReadyFn()) return Promise.resolve(true);
    if (typeof document === "undefined" || !document.head) {
      return Promise.reject(new Error(`Document head unavailable for ${label}`));
    }

    return new Promise((resolve, reject) => {
      const existing = document.querySelector(`script[data-hugur-vendor="${vendorKey}"]`);
      if (existing) {
        try {
          existing.remove();
        } catch { /* ignore */ }
      }
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.setAttribute("data-hugur-vendor", vendorKey);
      script.addEventListener(
        "load",
        () => {
          if (isReadyFn()) {
            resolve(true);
          } else {
            try {
              script.remove();
            } catch { /* ignore */ }
            reject(new Error(`${label} loaded without initializing global API`));
          }
        },
        { once: true }
      );
      script.addEventListener(
        "error",
        () => {
          try {
            script.remove();
          } catch { /* ignore */ }
          reject(new Error(`Failed to load ${label}: ${src}`));
        },
        { once: true }
      );
      document.head.appendChild(script);
    });
  }

  function _ensureHljsLoaded() {
    if (_getHljs()) return Promise.resolve(true);
    if (_hljsPromise) return _hljsPromise;
    _hljsPromise = _loadScriptOnce(_HLJS_SRC, "hljs", () => !!_getHljs(), "Highlight.js").catch((err) => {
      _hljsPromise = null;
      throw err;
    });
    return _hljsPromise;
  }

  function _ensureKatexCssLoaded() {
    if (_katexCssLoaded) return Promise.resolve(true);
    if (_katexCssPromise) return _katexCssPromise;
    if (typeof document === "undefined" || !document.head) {
      return Promise.reject(new Error("Document head unavailable for KaTeX stylesheet"));
    }

    const existing = document.head.querySelector(
      'link[rel="stylesheet"][data-hugur-vendor="katex-css"], link[rel="stylesheet"][href*="katex.min.css"]'
    );
    if (existing) {
      if (existing.sheet) {
        _katexCssLoaded = true;
        return Promise.resolve(true);
      }
      _katexCssPromise = new Promise((resolve, reject) => {
        existing.addEventListener(
          "load",
          () => {
            _katexCssLoaded = true;
            resolve(true);
          },
          { once: true }
        );
        existing.addEventListener(
          "error",
          () => {
            try {
              existing.remove();
            } catch { /* ignore */ }
            reject(new Error(`Failed to load KaTeX stylesheet: ${_KATEX_CSS_HREF}`));
          },
          { once: true }
        );
      }).catch((err) => {
        _katexCssPromise = null;
        throw err;
      });
      return _katexCssPromise;
    }

    _katexCssPromise = new Promise((resolve, reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = _KATEX_CSS_HREF;
      link.setAttribute("data-hugur-vendor", "katex-css");
      link.addEventListener(
        "load",
        () => {
          _katexCssLoaded = true;
          resolve(true);
        },
        { once: true }
      );
      link.addEventListener(
        "error",
        () => {
          try {
            link.remove();
          } catch { /* ignore */ }
          reject(new Error(`Failed to load KaTeX stylesheet: ${_KATEX_CSS_HREF}`));
        },
        { once: true }
      );

      const viewsCssLink = document.head.querySelector('link[rel="stylesheet"][href*="styles/views.css"]');
      if (viewsCssLink && viewsCssLink.parentNode === document.head) {
        document.head.insertBefore(link, viewsCssLink);
      } else {
        document.head.appendChild(link);
      }
    }).catch((err) => {
      _katexCssPromise = null;
      throw err;
    });
    return _katexCssPromise;
  }

  function _ensureKatexJsLoaded() {
    if (_getKatex()) return Promise.resolve(true);
    if (_katexJsPromise) return _katexJsPromise;
    _katexJsPromise = _loadScriptOnce(_KATEX_JS_SRC, "katex-js", () => !!_getKatex(), "KaTeX").catch((err) => {
      _katexJsPromise = null;
      throw err;
    });
    return _katexJsPromise;
  }

  function _ensureMermaidLoaded() {
    if (_getMermaid()) return Promise.resolve(true);
    if (_mermaidPromise) return _mermaidPromise;
    _mermaidPromise = _loadScriptOnce(_MERMAID_SRC, "mermaid", () => !!_getMermaid(), "Mermaid").catch((err) => {
      _mermaidPromise = null;
      throw err;
    });
    return _mermaidPromise;
  }

  function _ensureMermaidInitialized(theme) {
    const mermaid = _getMermaid();
    if (!mermaid) return null;
    if (_lastMermaidTheme === theme) return mermaid;
    const isLight = theme === "light";
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: "base",
      fontFamily: "JetBrains Mono, Consolas, Monaco, monospace",
      flowchart: {
        htmlLabels: false,
        useMaxWidth: true,
        curve: "basis",
      },
      themeVariables: isLight
        ? {
            background: "#fafafa",
            primaryColor: "#ffffff",
            primaryTextColor: "#000000",
            primaryBorderColor: "#404040",
            lineColor: "#525252",
            secondaryColor: "#f3f3f3",
            secondaryTextColor: "#000000",
            secondaryBorderColor: "#737373",
            tertiaryColor: "#f5f5f5",
            tertiaryTextColor: "#000000",
            tertiaryBorderColor: "#737373",
            clusterBkg: "#f5f5f5",
            clusterBorder: "#d4d4d4",
            edgeLabelBackground: "#ffffff",
            nodeTextColor: "#000000",
            fontSize: "12px",
          }
        : {
            background: "#060606",
            primaryColor: "#141414",
            primaryTextColor: "#e5e5e5",
            primaryBorderColor: "#8e9192",
            lineColor: "#525252",
            secondaryColor: "#1f1f1f",
            secondaryTextColor: "#ffffff",
            secondaryBorderColor: "#d4d4d4",
            tertiaryColor: "#0f0f0f",
            tertiaryTextColor: "#e5e5e5",
            tertiaryBorderColor: "#525252",
            clusterBkg: "#0f0f0f",
            clusterBorder: "#2e2e2e",
            edgeLabelBackground: "#0a0a0a",
            nodeTextColor: "#e5e5e5",
            fontSize: "12px",
          },
    });
    _lastMermaidTheme = theme;
    return mermaid;
  }

  function _getRenderedMermaidSvg(wrapperEl) {
    if (!wrapperEl) return null;
    if (wrapperEl.getAttribute("data-mermaid-rendered") !== "true") return null;
    const target = wrapperEl.querySelector(".mermaid-render-target");
    return target ? target.querySelector("svg") : null;
  }

  function _isMermaidDiagramVisible(wrapperEl) {
    if (!wrapperEl) return false;
    if (wrapperEl.getAttribute("data-mermaid-view") !== "diagram") return false;
    const diagramView = wrapperEl.querySelector(".mermaid-diagram-view");
    if (diagramView && diagramView.classList && diagramView.classList.contains("hidden")) {
      return false;
    }
    return !!_getRenderedMermaidSvg(wrapperEl);
  }

  function _syncMermaidControls(wrapperEl) {
    if (!wrapperEl) return;
    const renderState = wrapperEl.getAttribute("data-mermaid-rendered");
    const isFailed = renderState === "error" || renderState === "unavailable";
    const isDiagramVisible = _isMermaidDiagramVisible(wrapperEl);

    const btnDiagram = wrapperEl.querySelector("[data-action='mermaid-view-diagram']");
    if (btnDiagram) {
      btnDiagram.disabled = isFailed;
      if (isFailed) {
        btnDiagram.setAttribute("aria-disabled", "true");
      } else if (typeof btnDiagram.removeAttribute === "function") {
        btnDiagram.removeAttribute("aria-disabled");
      }
    }

    const zoomGroup = wrapperEl.querySelector(".mermaid-zoom-group");
    if (zoomGroup && zoomGroup.classList) {
      zoomGroup.classList.toggle("hidden", !isDiagramVisible);
    }
    const divider = wrapperEl.querySelector(".mermaid-header-divider");
    if (divider && divider.classList) {
      divider.classList.toggle("hidden", !isDiagramVisible);
    }
  }

  function _setMermaidView(wrapperEl, mode) {
    if (!wrapperEl) return;
    const canShowDiagram = !!_getRenderedMermaidSvg(wrapperEl);
    const targetMode = mode === "diagram" && canShowDiagram ? "diagram" : "source";
    wrapperEl.setAttribute("data-mermaid-view", targetMode);

    const diagramView = wrapperEl.querySelector(".mermaid-diagram-view");
    const sourceView = wrapperEl.querySelector(".mermaid-source-view");
    const btnDiagram = wrapperEl.querySelector("[data-action='mermaid-view-diagram']");
    const btnSource = wrapperEl.querySelector("[data-action='mermaid-view-source']");

    if (diagramView) {
      diagramView.classList.toggle("hidden", targetMode !== "diagram");
    }
    if (sourceView) {
      sourceView.classList.toggle("hidden", targetMode !== "source");
    }
    if (btnDiagram) {
      btnDiagram.classList.toggle("active", targetMode === "diagram");
      btnDiagram.setAttribute("aria-pressed", targetMode === "diagram" ? "true" : "false");
    }
    if (btnSource) {
      btnSource.classList.toggle("active", targetMode === "source");
      btnSource.setAttribute("aria-pressed", targetMode === "source" ? "true" : "false");
    }
    _syncMermaidControls(wrapperEl);
  }

  function _getMermaidSvgBaseSize(svg) {
    if (!svg) return null;
    const storedW = parseFloat(svg.getAttribute("data-mermaid-base-width") || "");
    const storedH = parseFloat(svg.getAttribute("data-mermaid-base-height") || "");
    if (Number.isFinite(storedW) && storedW > 0 && Number.isFinite(storedH) && storedH > 0) {
      return { width: storedW, height: storedH };
    }

    let baseW = 0;
    let baseH = 0;

    const vb = svg.getAttribute("viewBox");
    if (vb) {
      const parts = String(vb).trim().split(/[\s,]+/).map(Number);
      if (parts.length === 4 && Number.isFinite(parts[2]) && parts[2] > 0 && Number.isFinite(parts[3]) && parts[3] > 0) {
        baseW = parts[2];
        baseH = parts[3];
      }
    }

    if (!(baseW > 0 && baseH > 0)) {
      const attrW = svg.getAttribute("width") || "";
      const attrH = svg.getAttribute("height") || "";
      const parsedW = !String(attrW).includes("%") ? parseFloat(attrW) : NaN;
      const parsedH = !String(attrH).includes("%") ? parseFloat(attrH) : NaN;
      if (Number.isFinite(parsedW) && parsedW > 0 && Number.isFinite(parsedH) && parsedH > 0) {
        baseW = parsedW;
        baseH = parsedH;
      }
    }

    if (!(baseW > 0 && baseH > 0) && typeof svg.getBoundingClientRect === "function") {
      const rect = svg.getBoundingClientRect();
      if (rect && rect.width > 0 && rect.height > 0) {
        baseW = rect.width;
        baseH = rect.height;
      }
    }

    if (baseW > 0 && baseH > 0) {
      svg.setAttribute("data-mermaid-base-width", String(baseW));
      svg.setAttribute("data-mermaid-base-height", String(baseH));
      return { width: baseW, height: baseH };
    }
    return null;
  }

  function _applyMermaidZoom(wrapperEl, nextZoom) {
    if (!wrapperEl) return false;
    const svg = _getRenderedMermaidSvg(wrapperEl);
    if (!svg) return false;

    const clamped = Math.max(0.7, Math.min(1.5, Math.round(Number(nextZoom || 1) * 10) / 10));
    wrapperEl.setAttribute("data-mermaid-zoom", String(clamped));

    svg.style.transform = "";
    svg.style.transformOrigin = "";

    const baseSize = _getMermaidSvgBaseSize(svg);
    if (baseSize) {
      const scaledW = Math.round(baseSize.width * clamped * 100) / 100;
      const scaledH = Math.round(baseSize.height * clamped * 100) / 100;
      svg.style.width = `${scaledW}px`;
      svg.style.height = `${scaledH}px`;
      svg.style.minWidth = `${scaledW}px`;
      svg.style.maxWidth = "none";
    }

    const resetBtn = wrapperEl.querySelector("[data-action='mermaid-zoom-reset']");
    if (resetBtn) {
      const labelEl = resetBtn.querySelector(".mermaid-zoom-label");
      if (labelEl) {
        labelEl.textContent = `${Math.round(clamped * 100)}%`;
      } else {
        resetBtn.textContent = `${Math.round(clamped * 100)}%`;
      }
    }
    return true;
  }

  function _cleanupStrayMermaidErrorNode(renderId) {
    if (typeof document === "undefined") return;
    const stray = document.getElementById(`d${renderId}`) || document.getElementById(renderId);
    if (stray && stray.parentNode === document.body) {
      stray.parentNode.removeChild(stray);
    }
  }

  const _MERMAID_DIAGRAM_LABELS = Object.freeze({
    flowchart: "Mermaid flowchart diagram",
    "flowchart-v2": "Mermaid flowchart diagram",
    "flowchart-elk": "Mermaid flowchart diagram",
    graph: "Mermaid flowchart diagram",
    sequence: "Mermaid sequence diagram",
    sequencediagram: "Mermaid sequence diagram",
    class: "Mermaid class diagram",
    classdiagram: "Mermaid class diagram",
    "classdiagram-v2": "Mermaid class diagram",
    state: "Mermaid state diagram",
    statediagram: "Mermaid state diagram",
    "statediagram-v2": "Mermaid state diagram",
    er: "Mermaid entity-relationship diagram",
    erdiagram: "Mermaid entity-relationship diagram",
    gantt: "Mermaid Gantt diagram",
    pie: "Mermaid pie chart diagram",
    journey: "Mermaid user journey diagram",
    gitgraph: "Mermaid git graph diagram",
    mindmap: "Mermaid mindmap diagram",
    timeline: "Mermaid timeline diagram",
    quadrantchart: "Mermaid quadrant chart diagram",
    xychart: "Mermaid XY chart diagram",
    "xychart-beta": "Mermaid XY chart diagram",
    sankey: "Mermaid Sankey diagram",
    "sankey-beta": "Mermaid Sankey diagram",
    block: "Mermaid block diagram",
    "block-beta": "Mermaid block diagram",
    c4context: "Mermaid C4 diagram",
    c4container: "Mermaid C4 diagram",
    c4component: "Mermaid C4 diagram",
    c4dynamic: "Mermaid C4 diagram",
    c4deployment: "Mermaid C4 diagram",
  });

  function _normalizeMermaidLabel(raw) {
    const cleaned = String(raw || "").replace(/\s+/g, " ").trim();
    if (!cleaned) return "";
    return cleaned.length > 160 ? `${cleaned.slice(0, 157)}...` : cleaned;
  }

  function _labelFromDiagramTypeToken(token) {
    const normalized = String(token || "").trim().toLowerCase();
    if (!normalized) return "";
    if (_MERMAID_DIAGRAM_LABELS[normalized]) {
      return _MERMAID_DIAGRAM_LABELS[normalized];
    }
    const simplified = normalized.replace(/[-_]+/g, " ").trim();
    if (!simplified) return "";
    if (simplified.includes("diagram")) {
      return _normalizeMermaidLabel(`Mermaid ${simplified}`);
    }
    return _normalizeMermaidLabel(`Mermaid ${simplified} diagram`);
  }

  function _extractMermaidAccTitle(source) {
    const lines = String(source || "").split(/\r?\n/);
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("%%")) continue;
      const match = trimmed.match(/^accTitle\s*:\s*(.+)$/i);
      if (match && match[1]) {
        const title = _normalizeMermaidLabel(match[1]);
        if (title) return title;
      }
    }
    return "";
  }

  function _extractMermaidKeyword(source) {
    const withoutDirectives = String(source || "").replace(/%%\{[\s\S]*?\}%%/g, "");
    const lines = withoutDirectives.split(/\r?\n/);
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("%%")) continue;
      if (/^acc(Title|Descr)\b/i.test(trimmed)) continue;
      const match = trimmed.match(/^([A-Za-z][A-Za-z0-9_-]*)/);
      if (match && match[1]) {
        return match[1];
      }
    }
    return "";
  }

  function _ensureMermaidSvgAccessibleName(targetEl, source) {
    if (!targetEl || typeof targetEl.querySelector !== "function") return;
    const svgEl = targetEl.querySelector("svg");
    if (!svgEl) return;

    const existingAriaLabel = _normalizeMermaidLabel(svgEl.getAttribute("aria-label"));
    const existingTitleEl = svgEl.querySelector("title");
    const existingTitleText = existingTitleEl
      ? _normalizeMermaidLabel(existingTitleEl.textContent)
      : "";

    let derivedLabel = existingAriaLabel || existingTitleText;
    if (!derivedLabel) {
      const accTitle = _extractMermaidAccTitle(source);
      const roleDesc = _normalizeMermaidLabel(svgEl.getAttribute("aria-roledescription"));
      const keyword = _extractMermaidKeyword(source);
      derivedLabel =
        accTitle ||
        _labelFromDiagramTypeToken(roleDesc) ||
        _labelFromDiagramTypeToken(keyword) ||
        "Mermaid diagram";
    }

    if (!existingTitleEl) {
      if (
        (typeof document.createElementNS === "function" || typeof document.createElement === "function") &&
        typeof svgEl.insertBefore === "function"
      ) {
        const titleEl =
          typeof document.createElementNS === "function"
            ? document.createElementNS("http://www.w3.org/2000/svg", "title")
            : document.createElement("title");
        titleEl.textContent = derivedLabel;
        svgEl.insertBefore(titleEl, svgEl.firstChild || null);
      }
    } else if (!existingTitleText) {
      existingTitleEl.textContent = derivedLabel;
    }

    if (!existingAriaLabel) {
      svgEl.setAttribute("aria-label", existingTitleText || derivedLabel);
    }
    if (!svgEl.getAttribute("role")) {
      svgEl.setAttribute("role", "img");
    }
  }

  async function _hydrateMermaidWrapper(wrapperEl, forceTheme) {
    if (!wrapperEl || typeof document === "undefined") return false;
    if (wrapperEl.getAttribute("data-mermaid-streaming") === "true") return false;
    if (_inFlightNodes.has(wrapperEl)) return false;

    const theme = forceTheme || _getActiveTheme();
    const prevState = wrapperEl.getAttribute("data-mermaid-rendered");
    const prevTheme = wrapperEl.getAttribute("data-mermaid-theme");
    if (prevState === "true" && prevTheme === theme) {
      _syncMermaidControls(wrapperEl);
      return true;
    }
    if (prevState === "error" && !forceTheme) {
      _syncMermaidControls(wrapperEl);
      return false;
    }

    const codeEl = wrapperEl.querySelector(".mermaid-source-code") || wrapperEl.querySelector("code");
    const source = codeEl ? (codeEl.textContent || "").trim() : "";
    const targetEl = wrapperEl.querySelector(".mermaid-render-target");
    const errEl = wrapperEl.querySelector(".mermaid-error-banner");
    if (!source || !targetEl) return false;

    if (!_getMermaid() && (typeof document === "undefined" || !document.head)) {
      if (targetEl) {
        targetEl.innerHTML = "";
      }
      if (errEl) {
        errEl.textContent = "Diagram preview unavailable: Mermaid renderer unavailable. Showing raw source.";
        errEl.classList.remove("hidden");
      }
      wrapperEl.setAttribute("data-mermaid-rendered", "unavailable");
      wrapperEl.setAttribute("data-mermaid-theme", theme);
      _setMermaidView(wrapperEl, "source");
      return false;
    }

    _inFlightNodes.add(wrapperEl);
    const renderId = `hugur_mermaid_${++_mermaidSeq}`;
    let activeTheme = theme;
    try {
      await _ensureMermaidLoaded();
      if (wrapperEl.isConnected === false) return false;
      activeTheme = forceTheme || _getActiveTheme();
      const mermaid = _ensureMermaidInitialized(activeTheme);
      if (!mermaid) {
        throw new Error("Mermaid renderer unavailable");
      }
      const rendered = await mermaid.render(renderId, source);
      const svgMarkup = typeof rendered === "string" ? rendered : rendered && rendered.svg ? rendered.svg : "";
      if (!svgMarkup) {
        throw new Error("Empty Mermaid SVG output");
      }
      targetEl.innerHTML = svgMarkup;
      _ensureMermaidSvgAccessibleName(targetEl, source);
      if (rendered && typeof rendered.bindFunctions === "function") {
        try {
          rendered.bindFunctions(targetEl);
        } catch { /* ignore */ }
      }
      if (errEl) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }
      wrapperEl.setAttribute("data-mermaid-rendered", "true");
      wrapperEl.setAttribute("data-mermaid-theme", activeTheme);
      const desiredView = prevState === "true"
        ? (wrapperEl.getAttribute("data-mermaid-view") || "diagram")
        : "diagram";
      _setMermaidView(wrapperEl, desiredView);
      const currentZoom = Number(wrapperEl.getAttribute("data-mermaid-zoom") || "1");
      _applyMermaidZoom(wrapperEl, currentZoom);
      return true;
    } catch (err) {
      _cleanupStrayMermaidErrorNode(renderId);
      if (targetEl) {
        targetEl.innerHTML = "";
      }
      if (errEl) {
        const rawMsg = err && err.message ? String(err.message).split("\n")[0].trim() : "syntax error";
        const detail = rawMsg.replace(/[:.\s]+$/, "") || "syntax error";
        errEl.textContent = `Diagram preview unavailable: ${detail}. Showing raw source.`;
        errEl.classList.remove("hidden");
      }
      wrapperEl.setAttribute("data-mermaid-rendered", "error");
      wrapperEl.setAttribute("data-mermaid-theme", activeTheme);
      _setMermaidView(wrapperEl, "source");
      return false;
    } finally {
      _inFlightNodes.delete(wrapperEl);
    }
  }

  function _upgradeDeepTreeAccordions(rootEl) {
    if (!rootEl || typeof rootEl.querySelectorAll !== "function") return;
    const core = global && global.HugurMarkdownCore;
    if (!core || typeof core._buildMermaidBlockHtml !== "function") return;

    const accordions = rootEl.matches && rootEl.matches(".deep-tree-accordion")
      ? [rootEl]
      : Array.from(rootEl.querySelectorAll(".deep-tree-accordion"));

    for (const acc of accordions) {
      const body = acc.querySelector(".thinking-body");
      if (!body) continue;
      if (!body.querySelector(".mermaid-block-wrapper")) {
        const rawPre = body.querySelector("pre");
        if (rawPre && rawPre.textContent && rawPre.textContent.trim()) {
          const src = rawPre.textContent.trim();
          body.innerHTML = core._buildMermaidBlockHtml(src, true);
        }
      }
      if (!acc._hugurMermaidToggleWired) {
        acc._hugurMermaidToggleWired = true;
        acc.addEventListener("toggle", () => {
          if (acc.open) {
            hydrateContainer(acc);
          }
        });
      }
    }
  }

  function _extractCodeLanguage(codeEl) {
    if (!codeEl) return "";
    const cls = typeof codeEl.className === "string" ? codeEl.className : "";
    const m = cls.match(/\blanguage-([a-zA-Z0-9_-]+)\b/);
    if (!m || !m[1]) return "";
    const lang = m[1].trim();
    const lower = lang.toLowerCase();
    if (!lang || lower === "mermaid" || lower === "code") return "";
    return lang;
  }

  function _applyHighlightToCodeEl(codeEl, rawLang) {
    if (!codeEl || codeEl.isConnected === false) return false;
    if (codeEl.classList && codeEl.classList.contains("hljs")) return true;
    const core = global && global.HugurMarkdownCore;
    if (!core || typeof core.highlightCode !== "function") return false;
    const lang = String(rawLang || _extractCodeLanguage(codeEl) || "").trim();
    if (!lang || lang.toLowerCase() === "mermaid" || lang.toLowerCase() === "code") return false;
    const res = core.highlightCode(codeEl.textContent || "", lang);
    if (res && res.highlighted) {
      codeEl.innerHTML = res.html;
      if (codeEl.classList) {
        codeEl.classList.add("hljs");
      }
      if (typeof codeEl.removeAttribute === "function") {
        codeEl.removeAttribute("data-hljs-checked");
      }
      return true;
    }
    if (_getHljs() && typeof codeEl.setAttribute === "function") {
      codeEl.setAttribute("data-hljs-checked", "true");
    }
    return false;
  }

  function _hydrateCodeBlocks(rootEl) {
    if (!rootEl || typeof document === "undefined") return;
    const candidates = [];
    if (rootEl.matches && rootEl.matches('code[class*="language-"]:not(.hljs)')) {
      candidates.push(rootEl);
    }
    if (typeof rootEl.querySelectorAll === "function") {
      const found = rootEl.querySelectorAll('code[class*="language-"]:not(.hljs)');
      for (let i = 0; i < found.length; i++) {
        candidates.push(found[i]);
      }
    }

    const targets = [];
    for (let i = 0; i < candidates.length; i++) {
      const codeEl = candidates[i];
      if (!codeEl || _inFlightCodeNodes.has(codeEl)) continue;
      if (codeEl.closest && codeEl.closest(".mermaid-block-wrapper")) continue;
      if (typeof codeEl.getAttribute === "function" && codeEl.getAttribute("data-hljs-checked") === "true") continue;
      const lang = _extractCodeLanguage(codeEl);
      if (!lang) continue;
      targets.push({ codeEl, lang });
    }
    if (!targets.length) return;

    if (_getHljs()) {
      for (let i = 0; i < targets.length; i++) {
        _applyHighlightToCodeEl(targets[i].codeEl, targets[i].lang);
      }
      return;
    }

    for (let i = 0; i < targets.length; i++) {
      _inFlightCodeNodes.add(targets[i].codeEl);
    }
    _ensureHljsLoaded()
      .then(() => {
        for (let i = 0; i < targets.length; i++) {
          _applyHighlightToCodeEl(targets[i].codeEl, targets[i].lang);
        }
      })
      .catch(() => {
        // Leave escaped monospace code readable on offline / load failure
      })
      .finally(() => {
        for (let i = 0; i < targets.length; i++) {
          _inFlightCodeNodes.delete(targets[i].codeEl);
        }
      });
  }

  function _renderMathPlaceholderEl(node) {
    if (!node || node.isConnected === false) return false;
    const katex = _getKatex();
    if (!katex) return false;
    const latex = typeof node.getAttribute === "function" ? (node.getAttribute("data-latex") || "").trim() : "";
    if (!latex) return false;
    const displayMode =
      typeof node.getAttribute === "function" && node.getAttribute("data-math-display") === "true";
    try {
      const rendered = katex.renderToString(latex, {
        displayMode,
        throwOnError: false,
        strict: false,
        trust: false,
      });
      node.innerHTML = rendered;
      if (node.classList) {
        node.classList.remove("hugur-math-pending");
      }
      if (typeof node.removeAttribute === "function") {
        node.removeAttribute("data-math-pending");
      }
      return true;
    } catch {
      return false;
    }
  }

  function _hydrateMathNodes(rootEl) {
    if (!rootEl || typeof document === "undefined") return;
    const pending = [];
    let hasAnyMath = false;

    if (rootEl.matches && rootEl.matches(".hugur-math")) {
      hasAnyMath = true;
      if (
        (typeof rootEl.getAttribute === "function" && rootEl.getAttribute("data-math-pending") === "true") ||
        (rootEl.classList && rootEl.classList.contains("hugur-math-pending"))
      ) {
        pending.push(rootEl);
      }
    }
    if (typeof rootEl.querySelectorAll === "function") {
      const allMath = rootEl.querySelectorAll(".hugur-math");
      if (allMath.length > 0) {
        hasAnyMath = true;
      }
      const foundPending = rootEl.querySelectorAll('[data-math-pending="true"], .hugur-math-pending');
      for (let i = 0; i < foundPending.length; i++) {
        hasAnyMath = true;
        if (!pending.includes(foundPending[i])) {
          pending.push(foundPending[i]);
        }
      }
    }

    if (!hasAnyMath) return;

    const cssPromise = _ensureKatexCssLoaded().catch(() => {});

    const targets = [];
    for (let i = 0; i < pending.length; i++) {
      const node = pending[i];
      if (!node || _inFlightMathNodes.has(node)) continue;
      targets.push(node);
    }
    if (!targets.length) return;

    if (_getKatex()) {
      for (let i = 0; i < targets.length; i++) {
        _renderMathPlaceholderEl(targets[i]);
      }
      return;
    }

    for (let i = 0; i < targets.length; i++) {
      _inFlightMathNodes.add(targets[i]);
    }
    Promise.all([cssPromise, _ensureKatexJsLoaded()])
      .then(() => {
        for (let i = 0; i < targets.length; i++) {
          _renderMathPlaceholderEl(targets[i]);
        }
      })
      .catch(() => {
        // Preserve raw LaTeX placeholder and click-to-copy on offline / load failure
      })
      .finally(() => {
        for (let i = 0; i < targets.length; i++) {
          _inFlightMathNodes.delete(targets[i]);
        }
      });
  }

  function _isContainerHydrated(rootEl) {
    if (!rootEl) return false;
    if (_hydratedContainers.has(rootEl)) return true;
    if (typeof rootEl.getAttribute === "function" && rootEl.getAttribute("data-rich-hydrated") === "true") {
      return true;
    }
    return false;
  }

  function resetHydrationState(rootEl) {
    if (!rootEl) return;
    _hydratedContainers.delete(rootEl);
    if (typeof rootEl.removeAttribute === "function") {
      rootEl.removeAttribute("data-rich-hydrated");
    }
  }

  function hydrateContainer(rootEl, opts) {
    if (!rootEl || typeof document === "undefined") return false;
    const options = opts && typeof opts === "object" ? opts : null;
    const once = Boolean(options && options.once);
    const force = Boolean(options && options.force);
    if (!force && _isContainerHydrated(rootEl)) {
      return false;
    }

    _upgradeDeepTreeAccordions(rootEl);

    const wrappers = [];
    if (rootEl.matches && rootEl.matches(".mermaid-block-wrapper")) {
      wrappers.push(rootEl);
    }
    if (typeof rootEl.querySelectorAll === "function") {
      const found = rootEl.querySelectorAll(".mermaid-block-wrapper");
      for (let i = 0; i < found.length; i++) {
        wrappers.push(found[i]);
      }
    }
    for (let i = 0; i < wrappers.length; i++) {
      const w = wrappers[i];
      if (w.getAttribute("data-mermaid-streaming") === "true") continue;
      _hydrateMermaidWrapper(w, null);
    }

    _hydrateCodeBlocks(rootEl);
    _hydrateMathNodes(rootEl);

    if (once) {
      _hydratedContainers.add(rootEl);
      if (typeof rootEl.setAttribute === "function") {
        rootEl.setAttribute("data-rich-hydrated", "true");
      }
    }
    return true;
  }

  function createViewportHydrator(scrollRoot, opts) {
    const options = opts && typeof opts === "object" ? opts : {};
    const rootMargin = typeof options.rootMargin === "string" ? options.rootMargin : "400px 0px 400px 0px";
    const threshold = typeof options.threshold === "number" ? options.threshold : 0;
    const onHydrate = typeof options.onHydrate === "function" ? options.onHydrate : null;
    const ObserverCtor =
      typeof options.IntersectionObserver === "function"
        ? options.IntersectionObserver
        : (typeof global !== "undefined" && typeof global.IntersectionObserver === "function"
          ? global.IntersectionObserver
          : (typeof IntersectionObserver === "function" ? IntersectionObserver : null));

    let disconnected = false;
    let observer = null;
    const observedNodes = new Set();

    function _hydrateTarget(target) {
      if (disconnected || !target) return false;
      const didHydrate = hydrateContainer(target, { once: true });
      if (didHydrate && onHydrate) {
        onHydrate(target);
      }
      return didHydrate;
    }

    if (ObserverCtor) {
      try {
        observer = new ObserverCtor(
          (entries) => {
            if (disconnected || !Array.isArray(entries)) return;
            for (let i = 0; i < entries.length; i++) {
              const entry = entries[i];
              if (!entry || !entry.isIntersecting || !entry.target) continue;
              const target = entry.target;
              observedNodes.delete(target);
              if (observer && typeof observer.unobserve === "function") {
                try {
                  observer.unobserve(target);
                } catch { /* ignore */ }
              }
              _hydrateTarget(target);
            }
          },
          {
            root: scrollRoot || null,
            rootMargin,
            threshold,
          }
        );
      } catch {
        observer = null;
      }
    }

    return {
      isUsingObserver() {
        return !disconnected && !!observer;
      },
      observe(el) {
        if (disconnected || !el) return;
        if (_isContainerHydrated(el)) return;
        if (observer && typeof observer.observe === "function") {
          if (observedNodes.has(el)) return;
          observedNodes.add(el);
          observer.observe(el);
        } else {
          _hydrateTarget(el);
        }
      },
      unobserve(el) {
        if (!el) return;
        observedNodes.delete(el);
        if (observer && typeof observer.unobserve === "function") {
          try {
            observer.unobserve(el);
          } catch { /* ignore */ }
        }
      },
      disconnect() {
        if (disconnected) return;
        disconnected = true;
        observedNodes.clear();
        if (observer && typeof observer.disconnect === "function") {
          try {
            observer.disconnect();
          } catch { /* ignore */ }
        }
        observer = null;
      },
    };
  }

  function rehydrateForTheme(rootEl) {
    const scope = rootEl || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return;
    const theme = _getActiveTheme();
    const wrappers = scope.querySelectorAll(".mermaid-block-wrapper");
    for (let i = 0; i < wrappers.length; i++) {
      const w = wrappers[i];
      if (w.getAttribute("data-mermaid-streaming") === "true") continue;
      _hydrateMermaidWrapper(w, theme);
    }
  }

  function onStreamingCodeBlockClosed(wrapperEl, codeEl, rawLang) {
    if (!wrapperEl || !codeEl) return;
    const lang = String(rawLang || "").trim();
    const core = global && global.HugurMarkdownCore;
    const rawCode = codeEl.textContent || "";

    if (lang.toLowerCase() === "mermaid") {
      if (core && typeof core._buildMermaidBlockHtml === "function" && wrapperEl.parentNode) {
        const tmp = document.createElement("div");
        tmp.innerHTML = core._buildMermaidBlockHtml(rawCode, true);
        const mermaidCard = tmp.firstElementChild;
        if (mermaidCard) {
          wrapperEl.parentNode.replaceChild(mermaidCard, wrapperEl);
          _hydrateMermaidWrapper(mermaidCard, null);
          return mermaidCard;
        }
      }
      return wrapperEl;
    }

    if (
      core &&
      typeof core._isRunnablePythonCodeBlock === "function" &&
      core._isRunnablePythonCodeBlock(lang) &&
      typeof core._buildCodeBlockHeaderInnerHtml === "function"
    ) {
      wrapperEl.setAttribute("data-runnable", "true");
      wrapperEl.setAttribute("data-run-lang", "python");
      const headerEl = wrapperEl.querySelector(".code-block-header");
      if (headerEl && !headerEl.querySelector(".btn-run-code")) {
        const safeLang = typeof core.escapeHtml === "function" ? core.escapeHtml(lang || "python") : "python";
        headerEl.innerHTML = core._buildCodeBlockHeaderInnerHtml(safeLang, "", true);
      }
    }

    if (lang && lang.toLowerCase() !== "code" && core && typeof core.highlightCode === "function") {
      if (_getHljs()) {
        _applyHighlightToCodeEl(codeEl, lang);
      } else if (!_inFlightCodeNodes.has(codeEl)) {
        _inFlightCodeNodes.add(codeEl);
        _ensureHljsLoaded()
          .then(() => {
            _applyHighlightToCodeEl(codeEl, lang);
          })
          .catch(() => {
            // Leave escaped monospace code readable on offline / load failure
          })
          .finally(() => {
            _inFlightCodeNodes.delete(codeEl);
          });
      }
    }
    return wrapperEl;
  }

  function handleActionClick(targetEl, copyFn) {
    if (!targetEl || typeof targetEl.closest !== "function") return false;

    const diagramBtn = targetEl.closest("[data-action='mermaid-view-diagram']");
    if (diagramBtn) {
      if (diagramBtn.disabled || diagramBtn.getAttribute("aria-disabled") === "true") {
        return true;
      }
      const wrapper = diagramBtn.closest(".mermaid-block-wrapper");
      if (wrapper) {
        const state = wrapper.getAttribute("data-mermaid-rendered");
        if (state === "error" || state === "unavailable") {
          _syncMermaidControls(wrapper);
          return true;
        }
        if (state === "false") {
          _hydrateMermaidWrapper(wrapper, null);
          return true;
        }
        if (_getRenderedMermaidSvg(wrapper)) {
          _setMermaidView(wrapper, "diagram");
        }
      }
      return true;
    }

    const sourceBtn = targetEl.closest("[data-action='mermaid-view-source']");
    if (sourceBtn) {
      const wrapper = sourceBtn.closest(".mermaid-block-wrapper");
      if (wrapper) {
        _setMermaidView(wrapper, "source");
      }
      return true;
    }

    const zoomInBtn = targetEl.closest("[data-action='mermaid-zoom-in']");
    if (zoomInBtn) {
      const wrapper = zoomInBtn.closest(".mermaid-block-wrapper");
      if (wrapper && _isMermaidDiagramVisible(wrapper)) {
        const cur = Number(wrapper.getAttribute("data-mermaid-zoom") || "1");
        _applyMermaidZoom(wrapper, cur + 0.1);
      }
      return true;
    }

    const zoomOutBtn = targetEl.closest("[data-action='mermaid-zoom-out']");
    if (zoomOutBtn) {
      const wrapper = zoomOutBtn.closest(".mermaid-block-wrapper");
      if (wrapper && _isMermaidDiagramVisible(wrapper)) {
        const cur = Number(wrapper.getAttribute("data-mermaid-zoom") || "1");
        _applyMermaidZoom(wrapper, cur - 0.1);
      }
      return true;
    }

    const zoomResetBtn = targetEl.closest("[data-action='mermaid-zoom-reset']");
    if (zoomResetBtn) {
      const wrapper = zoomResetBtn.closest(".mermaid-block-wrapper");
      if (wrapper && _isMermaidDiagramVisible(wrapper)) {
        _applyMermaidZoom(wrapper, 1);
      }
      return true;
    }

    const mathEl = targetEl.closest("[data-action='copy-latex']");
    if (mathEl) {
      const latex = mathEl.getAttribute("data-latex") || "";
      if (latex && typeof copyFn === "function") {
        copyFn(latex, null);
      }
      return true;
    }

    return false;
  }

  const RichRender = {
    hydrateContainer,
    resetHydrationState,
    createViewportHydrator,
    rehydrateForTheme,
    onStreamingCodeBlockClosed,
    handleActionClick,
    _ensureHljsLoaded,
    _ensureKatexCssLoaded,
    _ensureKatexJsLoaded,
    _ensureMermaidLoaded,
  };

  global.HugurRichRender = RichRender;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = RichRender;
  }
})(typeof window !== "undefined" ? window : globalThis);
