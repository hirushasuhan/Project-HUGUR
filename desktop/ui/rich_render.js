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

  let _mermaidSeq = 0;
  let _lastMermaidTheme = null;
  const _inFlightNodes = new WeakSet();

  function _getActiveTheme() {
    if (typeof document === "undefined" || !document.documentElement) return "dark";
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function _getMermaid() {
    const m = global && global.mermaid;
    return m && typeof m.initialize === "function" && typeof m.render === "function" ? m : null;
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
      resetBtn.textContent = `${Math.round(clamped * 100)}%`;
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

    const mermaid = _ensureMermaidInitialized(theme);
    if (!mermaid) {
      targetEl.innerHTML = "";
      if (errEl) {
        errEl.textContent = "Diagram preview unavailable: Mermaid renderer could not be loaded. Showing raw source.";
        errEl.classList.remove("hidden");
      }
      wrapperEl.setAttribute("data-mermaid-rendered", "unavailable");
      wrapperEl.setAttribute("data-mermaid-theme", theme);
      _setMermaidView(wrapperEl, "source");
      return false;
    }

    _inFlightNodes.add(wrapperEl);
    const renderId = `hugur_mermaid_${++_mermaidSeq}`;
    try {
      const rendered = await mermaid.render(renderId, source);
      const svgMarkup = typeof rendered === "string" ? rendered : rendered && rendered.svg ? rendered.svg : "";
      if (!svgMarkup) {
        throw new Error("Empty Mermaid SVG output");
      }
      targetEl.innerHTML = svgMarkup;
      if (rendered && typeof rendered.bindFunctions === "function") {
        try {
          rendered.bindFunctions(targetEl);
        } catch (_) {}
      }
      if (errEl) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }
      wrapperEl.setAttribute("data-mermaid-rendered", "true");
      wrapperEl.setAttribute("data-mermaid-theme", theme);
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
      wrapperEl.setAttribute("data-mermaid-theme", theme);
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

  function hydrateContainer(rootEl) {
    if (!rootEl || typeof document === "undefined") return;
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

    if (core && typeof core.highlightCode === "function") {
      const res = core.highlightCode(rawCode, lang);
      if (res && res.highlighted) {
        codeEl.innerHTML = res.html;
        if (codeEl.classList) {
          codeEl.classList.add("hljs");
        }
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
    rehydrateForTheme,
    onStreamingCodeBlockClosed,
    handleActionClick,
  };

  global.HugurRichRender = RichRender;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = RichRender;
  }
})(typeof window !== "undefined" ? window : globalThis);
