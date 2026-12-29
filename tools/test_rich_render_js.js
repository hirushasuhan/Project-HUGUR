#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral & negative-control tests for:
 * - desktop/ui/markdown_core.js (_buildMermaidBlockHtml initial state)
 * - desktop/ui/rich_render.js (state guards, unavailable library notice, syntax error handling,
 *   layout-aware SVG zoom 70%-150%, and click guards)
 */

const assert = require("node:assert/strict");
const { describe, test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createMockDocument, createMockElement } = require("./dom_mock_helper");

const REPO_ROOT = path.resolve(__dirname, "..");
const MARKDOWN_CORE_PATH = path.join(REPO_ROOT, "desktop", "ui", "markdown_core.js");
const RICH_RENDER_PATH = path.join(REPO_ROOT, "desktop", "ui", "rich_render.js");

const MARKDOWN_CORE_SRC = fs.readFileSync(MARKDOWN_CORE_PATH, "utf8");
const RICH_RENDER_SRC = fs.readFileSync(RICH_RENDER_PATH, "utf8");

function makeEl(tag, opts = {}, doc = null) {
  const el = createMockElement(tag || "div", doc);
  if (opts.className) el.className = opts.className;
  if (opts.disabled) el.disabled = true;
  if (opts.textContent) el.textContent = opts.textContent;
  if (opts.attrs) {
    for (const [k, v] of Object.entries(opts.attrs)) {
      el.setAttribute(k, v);
    }
  }
  return el;
}

function attachSvgInnerHtmlParser(el, doc) {
  const protoDesc = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "innerHTML");
  Object.defineProperty(el, "innerHTML", {
    configurable: true,
    get() {
      return protoDesc.get.call(this);
    },
    set(val) {
      protoDesc.set.call(this, val);
      for (const ch of this.childNodes.slice()) {
        this.removeChild(ch);
      }
      const svgMatch = String(val || "").match(/<svg([^>]*)>/i);
      if (svgMatch) {
        const svgAttrs = {};
        const attrRe = /([a-zA-Z0-9_-]+)="([^"]*)"/g;
        let m;
        while ((m = attrRe.exec(svgMatch[1])) !== null) {
          svgAttrs[m[1]] = m[2];
        }
        const svgEl = makeEl("svg", { attrs: svgAttrs }, doc);
        svgEl.style.width = "";
        svgEl.style.height = "";
        svgEl.style.transform = "";
        this.appendChild(svgEl);
      }
    },
  });
}

function buildMermaidCardDom(sourceCode, doc) {
  const wrapper = makeEl(
    "div",
    {
      className: "code-block-wrapper mermaid-block-wrapper",
      attrs: {
        "data-mermaid-rendered": "false",
        "data-mermaid-view": "source",
        "data-mermaid-zoom": "1",
      },
    },
    doc
  );
  const header = makeEl("div", { className: "code-block-header mermaid-block-header" }, doc);
  const btnDiagram = makeEl(
    "button",
    {
      className: "mermaid-toggle-btn",
      attrs: { "data-action": "mermaid-view-diagram", "aria-pressed": "false" },
      textContent: "Diagram",
    },
    doc
  );
  const btnSource = makeEl(
    "button",
    {
      className: "mermaid-toggle-btn active",
      attrs: { "data-action": "mermaid-view-source", "aria-pressed": "true" },
      textContent: "Source",
    },
    doc
  );
  const zoomGroup = makeEl("div", { className: "mermaid-zoom-group hidden" }, doc);
  const zoomOut = makeEl(
    "button",
    {
      className: "mermaid-zoom-btn",
      attrs: { "data-action": "mermaid-zoom-out" },
      textContent: "-",
    },
    doc
  );
  const zoomReset = makeEl(
    "button",
    {
      className: "mermaid-zoom-btn mermaid-zoom-reset",
      attrs: { "data-action": "mermaid-zoom-reset" },
      textContent: "100%",
    },
    doc
  );
  const zoomIn = makeEl(
    "button",
    {
      className: "mermaid-zoom-btn",
      attrs: { "data-action": "mermaid-zoom-in" },
      textContent: "+",
    },
    doc
  );
  zoomGroup.appendChild(zoomOut);
  zoomGroup.appendChild(zoomReset);
  zoomGroup.appendChild(zoomIn);
  const divider = makeEl("span", { className: "mermaid-header-divider hidden" }, doc);

  header.appendChild(btnDiagram);
  header.appendChild(btnSource);
  header.appendChild(zoomGroup);
  header.appendChild(divider);

  const diagramView = makeEl("div", { className: "mermaid-diagram-view a11y-scroll-region hidden" }, doc);
  const renderTarget = makeEl("div", { className: "mermaid-render-target" }, doc);
  attachSvgInnerHtmlParser(renderTarget, doc);
  diagramView.appendChild(renderTarget);

  const errorBanner = makeEl("div", { className: "mermaid-error-banner hidden", attrs: { role: "alert" } }, doc);
  const sourceView = makeEl("pre", { className: "mermaid-source-view" }, doc);
  const sourceCodeEl = makeEl("code", { className: "mermaid-source-code", textContent: sourceCode }, doc);
  sourceView.appendChild(sourceCodeEl);

  wrapper.appendChild(header);
  wrapper.appendChild(diagramView);
  wrapper.appendChild(errorBanner);
  wrapper.appendChild(sourceView);
  if (doc) doc.body.appendChild(wrapper);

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
  const doc = createMockDocument();
  doc.documentElement.setAttribute("data-theme", "dark");
  if (!mermaidMock) {
    doc.head = null;
  }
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
    document: doc,
    mermaid: mermaidMock,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(MARKDOWN_CORE_SRC, sandbox, { filename: MARKDOWN_CORE_PATH });
  vm.runInNewContext(RICH_RENDER_SRC, sandbox, { filename: RICH_RENDER_PATH });
  return {
    core: sandbox.HugurMarkdownCore,
    rich: sandbox.HugurRichRender,
    doc,
    sandbox,
  };
}

describe("desktop/ui/rich_render.js Mermaid hydration & zoom controls", () => {
  test("Initial Mermaid HTML starts with Source active, Diagram inactive, and zoom controls hidden", () => {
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
  });

  test("Missing window.mermaid sets unavailable state, disables Diagram, hides zoom, and blocks Diagram clicks", async () => {
    const { rich, doc } = loadSandbox(null);
    const card = buildMermaidCardDom("graph TD\n  A --> B", doc);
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
  });

  test("Syntax error disables Diagram, hides zoom, shows plain-language banner, and blocks switching back to empty canvas", async () => {
    const { rich, doc } = loadSandbox({
      initialize: () => {},
      render: async () => {
        throw new Error("Parse error on line 2: unexpected token");
      },
    });
    const card = buildMermaidCardDom("graph TD\n  A --> ???", doc);
    rich.hydrateContainer(card.wrapper);
    await new Promise((r) => setImmediate(r));

    assert.equal(card.wrapper.getAttribute("data-mermaid-rendered"), "error");
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.equal(card.btnDiagram.disabled, true);
    assert.equal(card.btnDiagram.getAttribute("aria-disabled"), "true");
    assert.ok(card.zoomGroup.classList.contains("hidden"));
    assert.ok(card.diagramView.classList.contains("hidden"));
    assert.equal(card.errorBanner.classList.contains("hidden"), false);
    assert.ok(card.errorBanner.textContent.includes("Parse error on line 2"));

    // Negative control: even if button were enabled programmatically, Diagram click must be rejected
    card.btnDiagram.disabled = false;
    card.btnDiagram.removeAttribute("aria-disabled");
    rich.handleActionClick(card.btnDiagram);
    assert.equal(card.wrapper.getAttribute("data-mermaid-view"), "source");
    assert.equal(card.btnDiagram.disabled, true);
    assert.ok(card.diagramView.classList.contains("hidden"));
  });

  test("Successful hydration switches to Diagram, shows zoom controls, scales SVG layout dimensions (70%-150%), and ignores zoom in Source view", async () => {
    const { rich, doc } = loadSandbox({
      initialize: () => {},
      render: async () => ({
        svg: '<svg viewBox="0 0 800 200" width="100%" style="max-width: 800px;"></svg>',
      }),
    });
    const card = buildMermaidCardDom("graph LR\n  A --> B --> C", doc);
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
  });

  test("hydrateContainer({ once: true }) is idempotent and resetHydrationState re-enables hydration", async () => {
    let renderCalls = 0;
    const { rich, doc } = loadSandbox({
      initialize: () => {},
      render: async () => {
        renderCalls += 1;
        return { svg: '<svg viewBox="0 0 400 100" width="100%"></svg>' };
      },
    });
    const body = makeEl("div", { className: "msg-body" }, doc);
    const card = buildMermaidCardDom("graph LR\n  X --> Y", doc);
    body.appendChild(card.wrapper);
    doc.body.appendChild(body);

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
  });

  test("createViewportHydrator defers off-screen hydration, unobserves on hydrate, and disconnects cleanly", async () => {
    let renderCalls = 0;
    const { rich, doc } = loadSandbox({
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

    const scrollRoot = makeEl("div", { className: "messages-list" }, doc);
    doc.body.appendChild(scrollRoot);
    const hydratedTargets = [];
    const hydrator = rich.createViewportHydrator(scrollRoot, {
      rootMargin: "400px 0px 400px 0px",
      IntersectionObserver: MockIntersectionObserver,
      onHydrate: (el) => hydratedTargets.push(el),
    });
    assert.equal(hydrator.isUsingObserver(), true);
    assert.equal(observerOpts.root, scrollRoot);
    assert.equal(observerOpts.rootMargin, "400px 0px 400px 0px");

    const offscreenBody = makeEl("div", { className: "msg-body" }, doc);
    offscreenBody.appendChild(buildMermaidCardDom("graph TD\n  A --> B", doc).wrapper);
    scrollRoot.appendChild(offscreenBody);
    const visibleBody = makeEl("div", { className: "msg-body" }, doc);
    visibleBody.appendChild(buildMermaidCardDom("graph TD\n  C --> D", doc).wrapper);
    scrollRoot.appendChild(visibleBody);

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
  });
});
