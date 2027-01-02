#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral & negative-control tests for:
 * - desktop/ui/markdown_core.js (_buildMermaidBlockHtml initial state)
 * - desktop/ui/rich_render.js (state guards, unavailable library notice, syntax error handling,
 *   layout-aware SVG zoom 70%-150%, and click guards)
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const MARKDOWN_CORE_PATH = path.join(REPO_ROOT, "desktop", "ui", "markdown_core.js");
const RICH_RENDER_PATH = path.join(REPO_ROOT, "desktop", "ui", "rich_render.js");

const MARKDOWN_CORE_SRC = fs.readFileSync(MARKDOWN_CORE_PATH, "utf8");
const RICH_RENDER_SRC = fs.readFileSync(RICH_RENDER_PATH, "utf8");

function makeEl(tag, opts = {}) {
  const attrs = Object.assign({}, opts.attrs || {});
  const classes = new Set(String(opts.className || "").split(/\s+/).filter(Boolean));
  const children = [];
  const style = {};
  let _innerHTML = "";
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    parentNode: null,
    children,
    style,
    disabled: Boolean(opts.disabled),
    textContent: opts.textContent || "",
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const shouldHave = force === undefined ? !classes.has(c) : Boolean(force);
        if (shouldHave) classes.add(c);
        else classes.delete(c);
        return shouldHave;
      },
    },
    get className() {
      return Array.from(classes).join(" ");
    },
    set className(val) {
      classes.clear();
      String(val || "").split(/\s+/).filter(Boolean).forEach((c) => classes.add(c));
    },
    setAttribute(k, v) {
      attrs[String(k)] = String(v);
    },
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null;
    },
    removeAttribute(k) {
      delete attrs[String(k)];
    },
    appendChild(child) {
      child.parentNode = el;
      children.push(child);
      return child;
    },
    get firstChild() {
      return children[0] || null;
    },
    insertBefore(child, refNode) {
      child.parentNode = el;
      const idx = refNode ? children.indexOf(refNode) : -1;
      if (idx === -1) {
        children.push(child);
      } else {
        children.splice(idx, 0, child);
      }
      return child;
    },
    matches(sel) {
      if (sel.startsWith(".")) return classes.has(sel.slice(1));
      const attrMatch = sel.match(/^\[([^=\]]+)=['"]([^'"]+)['"]\]$/);
      if (attrMatch) return el.getAttribute(attrMatch[1]) === attrMatch[2];
      return el.tagName.toLowerCase() === sel.toLowerCase();
    },
    closest(sel) {
      let cur = el;
      while (cur) {
        if (cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) {
      const parts = sel.trim().split(/\s+/);
      if (parts.length === 2) {
        const first = el.querySelector(parts[0]);
        return first ? first.querySelector(parts[1]) : null;
      }
      for (const ch of children) {
        if (ch.matches(sel)) return ch;
        const nested = ch.querySelector(sel);
        if (nested) return nested;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (node) => {
        for (const ch of node.children) {
          if (ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(el);
      return out;
    },
    get innerHTML() {
      return _innerHTML;
    },
    set innerHTML(val) {
      _innerHTML = String(val || "");
      children.length = 0;
      const svgMatch = _innerHTML.match(/<svg([^>]*)>/i);
      if (svgMatch) {
        const svgAttrs = {};
        const attrRe = /([a-zA-Z0-9_-]+)="([^"]*)"/g;
        let m;
        while ((m = attrRe.exec(svgMatch[1])) !== null) {
          svgAttrs[m[1]] = m[2];
        }
        el.appendChild(makeEl("svg", { attrs: svgAttrs }));
      }
    },
  };
  return el;
}

function buildMermaidCardDom(sourceCode) {
  const wrapper = makeEl("div", {
    className: "code-block-wrapper mermaid-block-wrapper",
    attrs: {
      "data-mermaid-rendered": "false",
      "data-mermaid-view": "source",
      "data-mermaid-zoom": "1",
    },
  });
  const header = makeEl("div", { className: "code-block-header mermaid-block-header" });
  const btnDiagram = makeEl("button", {
    className: "mermaid-toggle-btn",
    attrs: { "data-action": "mermaid-view-diagram", "aria-pressed": "false" },
    textContent: "Diagram",
  });
  const btnSource = makeEl("button", {
    className: "mermaid-toggle-btn active",
    attrs: { "data-action": "mermaid-view-source", "aria-pressed": "true" },
    textContent: "Source",
  });
  const zoomGroup = makeEl("div", { className: "mermaid-zoom-group hidden" });
  const zoomOut = makeEl("button", {
    className: "mermaid-zoom-btn",
    attrs: { "data-action": "mermaid-zoom-out" },
    textContent: "-",
  });
  const zoomReset = makeEl("button", {
    className: "mermaid-zoom-btn mermaid-zoom-reset",
    attrs: { "data-action": "mermaid-zoom-reset" },
    textContent: "100%",
  });
  const zoomIn = makeEl("button", {
    className: "mermaid-zoom-btn",
    attrs: { "data-action": "mermaid-zoom-in" },
    textContent: "+",
  });
  zoomGroup.appendChild(zoomOut);
  zoomGroup.appendChild(zoomReset);
  zoomGroup.appendChild(zoomIn);
  const divider = makeEl("span", { className: "mermaid-header-divider hidden" });

  header.appendChild(btnDiagram);
  header.appendChild(btnSource);
  header.appendChild(zoomGroup);
  header.appendChild(divider);

  const diagramView = makeEl("div", { className: "mermaid-diagram-view a11y-scroll-region hidden" });
  const renderTarget = makeEl("div", { className: "mermaid-render-target" });
  diagramView.appendChild(renderTarget);

  const errorBanner = makeEl("div", { className: "mermaid-error-banner hidden", attrs: { role: "alert" } });
  const sourceView = makeEl("pre", { className: "mermaid-source-view" });
  const sourceCodeEl = makeEl("code", { className: "mermaid-source-code", textContent: sourceCode });
  sourceView.appendChild(sourceCodeEl);

  wrapper.appendChild(header);
  wrapper.appendChild(diagramView);
  wrapper.appendChild(errorBanner);
  wrapper.appendChild(sourceView);

  return {
    wrapper,
    btnDiagram,
    btnSource,
    zoomGroup,
    divider,
    zoomIn,
    zoomOut,
    zoomReset,
    diagramView,
    renderTarget,
    errorBanner,
    sourceView,
  };
}

function loadSandbox(mermaidMock) {
  const docEl = makeEl("html", { attrs: { "data-theme": "dark" } });
  const sandbox = {
    console,
    WeakSet,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Math,
    RegExp,
    Error,
    Promise,
    parseFloat,
    document: {
      documentElement: docEl,
      body: makeEl("body"),
      createElement: (tag) => makeEl(tag),
      createElementNS: (_ns, tag) => makeEl(tag),
      getElementById: () => null,
      querySelectorAll: () => [],
    },
    mermaid: mermaidMock,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(MARKDOWN_CORE_SRC, sandbox, { filename: MARKDOWN_CORE_PATH });
  vm.runInNewContext(RICH_RENDER_SRC, sandbox, { filename: RICH_RENDER_PATH });
  return {
    core: sandbox.HugurMarkdownCore,
    rich: sandbox.HugurRichRender,
    sandbox,
  };
}

(async () => {
  let passed = 0;

  // Test 1: Initial Mermaid HTML starts with Source active, Diagram inactive, and zoom controls hidden
  {
    const { core } = loadSandbox(null);
    const html = core._buildMermaidBlockHtml("graph LR\n  A --> B", true);
    assert.ok(html.includes('data-mermaid-view="source"'), "Initial data-mermaid-view must be 'source'");
    assert.ok(
      html.includes('class="mermaid-toggle-btn" data-action="mermaid-view-diagram" aria-pressed="false"'),
      "Diagram button must start inactive with aria-pressed='false'"
    );
    assert.ok(
      html.includes('class="mermaid-toggle-btn active" data-action="mermaid-view-source" aria-pressed="true"'),
      "Source button must start active with aria-pressed='true'"
    );
    assert.ok(html.includes('class="mermaid-zoom-group hidden"'), "Zoom controls must start hidden");
    assert.ok(html.includes('class="mermaid-header-divider hidden"'), "Zoom divider must start hidden");
    assert.ok(html.includes('class="mermaid-diagram-view a11y-scroll-region hidden"'), "Diagram view must start hidden");
    passed += 1;
    console.log("ok - Initial Mermaid markup starts on Source with inactive Diagram and hidden zoom controls");
  }

  // Test 2: Missing window.mermaid shows plain-language notice, disables Diagram, hides zoom, and blocks Diagram clicks
  {
    const { rich } = loadSandbox(null);
    const card = buildMermaidCardDom("graph TD\n  A --> B");
    rich.hydrateContainer(card.wrapper);
    await new Promise((r) => setImmediate(r));

    assert.equal(card.wrapper.getAttribute("data-mermaid-rendered"), "unavailable");
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.equal(card.btnDiagram.disabled, true, "Diagram button must be disabled when mermaid is unavailable");
    assert.equal(card.btnDiagram.getAttribute("aria-disabled"), "true");
    assert.equal(card.btnSource.getAttribute("aria-pressed"), "true");
    assert.ok(card.zoomGroup.classList.contains("hidden"), "Zoom controls must stay hidden");
    assert.ok(card.diagramView.classList.contains("hidden"), "Diagram view must stay hidden");
    assert.equal(card.errorBanner.classList.contains("hidden"), false, "Error banner must be visible");
    assert.ok(
      card.errorBanner.textContent.includes("Diagram preview unavailable"),
      "Error banner must explain unavailability in plain language"
    );

    // Negative control: clicking Diagram or Zoom must not open blank canvas or mutate zoom label
    rich.handleActionClick(card.btnDiagram);
    rich.handleActionClick(card.zoomIn);
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.ok(card.diagramView.classList.contains("hidden"));
    assert.equal(card.zoomReset.textContent, "100%", "Zoom label must not change when diagram is unavailable");
    passed += 1;
    console.log("ok - Missing window.mermaid shows plain-language notice, disables Diagram, and blocks blank canvas");
  }

  // Test 3: Syntax error disables Diagram, hides zoom, shows plain-language banner, and blocks switching back to empty canvas
  {
    const { rich } = loadSandbox({
      initialize: () => {},
      render: async () => {
        throw new Error("syntax error on line 3\nstack details");
      },
    });
    const card = buildMermaidCardDom("sequenceDiagram\n  C-->>>Gateway: bad");
    rich.hydrateContainer(card.wrapper);
    await new Promise((r) => setImmediate(r));

    assert.equal(card.wrapper.getAttribute("data-mermaid-rendered"), "error");
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.equal(card.btnDiagram.disabled, true, "Diagram button must be disabled on syntax error");
    assert.equal(card.btnDiagram.getAttribute("aria-disabled"), "true");
    assert.ok(card.zoomGroup.classList.contains("hidden"), "Zoom controls must be hidden on syntax error");
    assert.equal(card.errorBanner.classList.contains("hidden"), false);
    assert.equal(
      card.errorBanner.textContent,
      "Diagram preview unavailable: syntax error on line 3. Showing raw source."
    );

    // Negative control: clicking Diagram even if disabled prop cleared externally still refuses blank canvas
    card.btnDiagram.disabled = false;
    card.btnDiagram.removeAttribute("aria-disabled");
    rich.handleActionClick(card.btnDiagram);
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.equal(card.btnDiagram.disabled, true);
    assert.ok(card.diagramView.classList.contains("hidden"));
    passed += 1;
    console.log("ok - Syntax error disables Diagram, hides zoom, and blocks switching to blank canvas");
  }

  // Test 4: Successful hydration switches to Diagram, shows zoom controls, scales SVG layout dimensions (70%-150%), and ignores zoom in Source view
  {
    const { rich } = loadSandbox({
      initialize: () => {},
      render: async () => ({
        svg: '<svg viewBox="0 0 800 200" width="100%" style="max-width: 800px;"></svg>',
      }),
    });
    const card = buildMermaidCardDom("graph LR\n  A --> B --> C");
    rich.hydrateContainer(card.wrapper);
    await new Promise((r) => setImmediate(r));

    assert.equal(card.wrapper.getAttribute("data-mermaid-rendered"), "true");
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "diagram");
    assert.equal(card.btnDiagram.disabled, false);
    assert.equal(card.btnDiagram.getAttribute("aria-pressed"), "true");
    assert.equal(card.btnSource.getAttribute("aria-pressed"), "false");
    assert.equal(card.diagramView.classList.contains("hidden"), false);
    assert.equal(card.zoomGroup.classList.contains("hidden"), false, "Zoom controls must be visible when diagram renders");
    assert.equal(card.divider.classList.contains("hidden"), false);

    const svg = card.renderTarget.querySelector("svg");
    assert.ok(svg, "Rendered SVG must be present");
    assert.equal(svg.style.width, "800px");
    assert.equal(svg.style.height, "200px");
    assert.equal(svg.style.transform, "", "Zoom must not rely on CSS transform scaling");

    // Zoom in to 150% (5 steps of +0.1) and verify clamping at 150%
    for (let i = 0; i < 7; i++) {
      rich.handleActionClick(card.zoomIn);
    }
    assert.equal(card.wrapper.getAttribute("data-mermaid-zoom"), "1.5");
    assert.equal(card.zoomReset.textContent, "150%");
    assert.equal(svg.style.width, "1200px", "SVG layout width must scale to 150% (1200px)");
    assert.equal(svg.style.height, "300px", "SVG layout height must scale to 150% (300px)");
    assert.equal(svg.style.maxWidth, "none");
    assert.equal(svg.style.transform, "");

    // Zoom out to 70% and verify clamping
    for (let i = 0; i < 10; i++) {
      rich.handleActionClick(card.zoomOut);
    }
    assert.equal(card.wrapper.getAttribute("data-mermaid-zoom"), "0.7");
    assert.equal(card.zoomReset.textContent, "70%");
    assert.equal(svg.style.width, "560px");
    assert.equal(svg.style.height, "140px");

    // Switch to Source view -> zoom controls hidden and zoom clicks ignored
    rich.handleActionClick(card.btnSource);
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.ok(card.zoomGroup.classList.contains("hidden"), "Zoom controls must hide in Source view");
    rich.handleActionClick(card.zoomReset);
    assert.equal(card.wrapper.getAttribute("data-mermaid-zoom"), "0.7", "Zoom clicks must be ignored in Source view");

    // Switch back to Diagram -> zoom controls reappear and reset works
    rich.handleActionClick(card.btnDiagram);
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "diagram");
    assert.equal(card.zoomGroup.classList.contains("hidden"), false);
    rich.handleActionClick(card.zoomReset);
    assert.equal(card.wrapper.getAttribute("data-mermaid-zoom"), "1");
    assert.equal(card.zoomReset.textContent, "100%");
    assert.equal(svg.style.width, "800px");
    assert.equal(svg.style.height, "200px");

    passed += 1;
    console.log("ok - Valid Mermaid hydrates to Diagram, scales SVG layout box 70%-150%, and guards zoom in Source view");
  }

  // Test 5: Idempotent hydrateContainer({ once: true }) and resetHydrationState guard
  {
    let renderCalls = 0;
    const { rich } = loadSandbox({
      initialize: () => {},
      render: async () => {
        renderCalls += 1;
        return { svg: '<svg viewBox="0 0 400 100" width="100%"></svg>' };
      },
    });
    const body = makeEl("div", { className: "msg-body" });
    const card = buildMermaidCardDom("graph LR\n  X --> Y");
    body.appendChild(card.wrapper);

    const first = rich.hydrateContainer(body, { once: true });
    await new Promise((r) => setImmediate(r));
    assert.equal(first, true, "First hydrateContainer({ once: true }) must run");
    assert.equal(body.getAttribute("data-rich-hydrated"), "true");
    assert.equal(renderCalls, 1);

    const second = rich.hydrateContainer(body, { once: true });
    assert.equal(second, false, "Second hydrateContainer({ once: true }) must be an idempotent no-op");
    assert.equal(renderCalls, 1, "Idempotent guard must prevent redundant hydration");

    rich.resetHydrationState(body);
    assert.equal(body.getAttribute("data-rich-hydrated"), null, "resetHydrationState must clear marker");
    const afterReset = rich.hydrateContainer(body, { once: true });
    assert.equal(afterReset, true, "Hydration must run again after resetHydrationState");
    passed += 1;
    console.log("ok - hydrateContainer({ once: true }) is idempotent and resetHydrationState re-enables hydration");
  }

  // Test 6: createViewportHydrator defers off-screen nodes, hydrates once on intersection, and disconnects cleanly
  {
    let renderCalls = 0;
    const { rich } = loadSandbox({
      initialize: () => {},
      render: async () => {
        renderCalls += 1;
        return { svg: '<svg viewBox="0 0 300 100" width="100%"></svg>' };
      },
    });
    const observed = new Set();
    let observerCallback = null;
    let observerOpts = null;
    let disconnectCalls = 0;

    class MockIntersectionObserver {
      constructor(cb, opts) {
        observerCallback = cb;
        observerOpts = opts;
      }
      observe(el) {
        observed.add(el);
      }
      unobserve(el) {
        observed.delete(el);
      }
      disconnect() {
        disconnectCalls += 1;
        observed.clear();
      }
    }

    const scrollRoot = makeEl("div", { className: "messages-list" });
    const hydratedTargets = [];
    const hydrator = rich.createViewportHydrator(scrollRoot, {
      rootMargin: "400px 0px 400px 0px",
      IntersectionObserver: MockIntersectionObserver,
      onHydrate: (el) => hydratedTargets.push(el),
    });
    assert.equal(hydrator.isUsingObserver(), true);
    assert.equal(observerOpts.root, scrollRoot);
    assert.equal(observerOpts.rootMargin, "400px 0px 400px 0px");

    const offscreenBody = makeEl("div", { className: "msg-body" });
    offscreenBody.appendChild(buildMermaidCardDom("graph TD\n  A --> B").wrapper);
    const visibleBody = makeEl("div", { className: "msg-body" });
    visibleBody.appendChild(buildMermaidCardDom("graph TD\n  C --> D").wrapper);

    hydrator.observe(offscreenBody);
    hydrator.observe(visibleBody);
    assert.equal(renderCalls, 0, "Zero off-screen or unobserved messages may hydrate before viewport entry");
    assert.equal(hydratedTargets.length, 0);

    // Only visibleBody enters the viewport buffer
    observerCallback([
      { target: offscreenBody, isIntersecting: false },
      { target: visibleBody, isIntersecting: true },
    ]);
    await new Promise((r) => setImmediate(r));
    assert.equal(renderCalls, 1, "Only the intersecting message must hydrate");
    assert.equal(hydratedTargets.length, 1);
    assert.equal(hydratedTargets[0], visibleBody);
    assert.equal(observed.has(visibleBody), false, "Hydrated target must be unobserved");
    assert.equal(observed.has(offscreenBody), true, "Off-screen target remains observed until scrolled into view");

    // Disconnect on session switch must drop late intersection callbacks
    hydrator.disconnect();
    assert.equal(disconnectCalls, 1);
    assert.equal(hydrator.isUsingObserver(), false);
    observerCallback([{ target: offscreenBody, isIntersecting: true }]);
    await new Promise((r) => setImmediate(r));
    assert.equal(renderCalls, 1, "Disconnected hydrator must ignore late intersection entries");

    passed += 1;
    console.log("ok - createViewportHydrator defers off-screen hydration, unobserves on hydrate, and disconnects cleanly");
  }

  console.log(`\nSUCCESS: ${passed} JavaScript Rich Render tests passed.`);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
