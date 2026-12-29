#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral tests & T50 negative controls for desktop/ui/mcp_app_host.js.
 *
 * Verifies `_injectCspMeta` against adversarial HTML inputs (leading/multiple/unclosed comments,
 * fake <head> tags inside <script>, <style>, <title>, and attribute values, attacker CSP /
 * CSP-Report-Only meta tags, and control-character / empty cspHeader fallback) across both the
 * comment-skipping HTML tokenizer fallback and the DOMParser branch.
 */

const assert = require("node:assert/strict");
const { describe, test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const SANITIZER_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "csp_sanitizer.js");
const SANITIZER_JS_SRC = fs.readFileSync(SANITIZER_JS_PATH, "utf8");
const HOST_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "mcp_app_host.js");
const HOST_JS_SRC = fs.readFileSync(HOST_JS_PATH, "utf8");
const PREVIEW_HOST_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "assets", "artifact_preview_host.js");
const PREVIEW_HOST_JS_SRC = fs.readFileSync(PREVIEW_HOST_JS_PATH, "utf8");

function makeBaseSandbox(extraGlobals) {
  const sandbox = Object.assign(
    {
      console,
      URL,
      Set,
      Map,
      Array,
      Object,
      String,
      Number,
      Boolean,
      RegExp,
      Error,
      Date,
      JSON,
      encodeURIComponent,
      addEventListener: () => {},
      document: {
        createElement: () => ({}),
        getElementById: () => null,
        body: { appendChild: () => {} },
      },
    },
    extraGlobals || {}
  );
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  return sandbox;
}

function loadHost(extraGlobals) {
  const sandbox = makeBaseSandbox(extraGlobals);
  vm.runInNewContext(SANITIZER_JS_SRC, sandbox, { filename: SANITIZER_JS_PATH });
  assert.ok(sandbox.HugurCspSanitizer, "HugurCspSanitizer must be attached to global");
  vm.runInNewContext(HOST_JS_SRC, sandbox, { filename: HOST_JS_PATH });
  assert.ok(sandbox.HugurMcpAppHost, "HugurMcpAppHost must be attached to global");
  return sandbox.HugurMcpAppHost;
}

function loadPreviewHost(extraGlobals) {
  const sandbox = makeBaseSandbox(extraGlobals);
  vm.runInNewContext(SANITIZER_JS_SRC, sandbox, { filename: SANITIZER_JS_PATH });
  assert.ok(sandbox.HugurCspSanitizer, "HugurCspSanitizer must be attached to global");
  vm.runInNewContext(PREVIEW_HOST_JS_SRC, sandbox, { filename: PREVIEW_HOST_JS_PATH });
  assert.ok(sandbox.HugurArtifactPreviewHost, "HugurArtifactPreviewHost must be attached to global");
  return sandbox.HugurArtifactPreviewHost;
}

/**
 * Extracts active (non-comment, non-raw-text) <meta> tags and tracks whether each
 * appears inside a real <head> element.
 */
function parseActiveMetaTags(html) {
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
  const metas = [];
  let inHead = false;
  let inertDepth = 0;
  let headCount = 0;
  let i = 0;
  const len = html.length;

  while (i < len) {
    const lt = html.indexOf("<", i);
    if (lt === -1) break;
    i = lt;

    if (html.startsWith("<!--", i)) {
      if (html.startsWith("<!-->", i)) {
        i += 5;
      } else if (html.startsWith("<!--->", i)) {
        i += 6;
      } else {
        const end = html.indexOf("-->", i + 4);
        i = end === -1 ? len : end + 3;
      }
      continue;
    }

    if (html[i + 1] === "!" || html[i + 1] === "?") {
      const gt = html.indexOf(">", i + 2);
      i = gt === -1 ? len : gt + 1;
      continue;
    }

    if (html[i + 1] === "/") {
      const closeMatch = /^<\/([A-Za-z][A-Za-z0-9:-]*)/.exec(html.slice(i, i + 64));
      const gt = html.indexOf(">", i + 2);
      if (closeMatch) {
        const closeTag = closeMatch[1].toLowerCase();
        if (inertContainerTags.has(closeTag) && inertDepth > 0) {
          inertDepth -= 1;
        } else if (inertDepth === 0 && closeTag === "head") {
          inHead = false;
        }
      }
      i = gt === -1 ? len : gt + 1;
      continue;
    }

    const nameMatch = /^<([A-Za-z][A-Za-z0-9:-]*)/.exec(html.slice(i, i + 64));
    if (!nameMatch) {
      i += 1;
      continue;
    }
    const rawTag = nameMatch[1];
    const tag = rawTag.toLowerCase();
    const attrStart = i + 1 + rawTag.length;
    let j = attrStart;
    let quote = null;
    let foundGt = false;
    while (j < len) {
      const ch = html[j];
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

    if (rawTextTags.has(tag)) {
      i = j;
      const closeRe = new RegExp("</" + tag + "(?:[\\s/>])", "i");
      const m = closeRe.exec(html.slice(i));
      if (!m) {
        i = len;
      } else {
        const gt = html.indexOf(">", i + m.index + 2 + tag.length);
        i = gt === -1 ? len : gt + 1;
      }
      continue;
    }

    if (inertContainerTags.has(tag)) {
      const selfClosing = html.slice(attrStart, j - 1).trimEnd().endsWith("/");
      if (!selfClosing) inertDepth += 1;
      i = j;
      continue;
    }

    if (inertDepth > 0) {
      i = j;
      continue;
    }

    if (tag === "head") {
      inHead = true;
      headCount += 1;
    } else if (tag === "meta") {
      const tagSrc = html.slice(i, j);
      const httpEquivMatch = /\bhttp-equiv\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s/>]+))/i.exec(tagSrc);
      const contentMatch = /\bcontent\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s/>]+))/i.exec(tagSrc);
      metas.push({
        raw: tagSrc,
        httpEquiv: httpEquivMatch ? (httpEquivMatch[1] || httpEquivMatch[2] || httpEquivMatch[3] || "").trim().toLowerCase() : "",
        content: contentMatch ? (contentMatch[1] || contentMatch[2] || contentMatch[3] || "") : "",
        inHead,
      });
    }
    i = j;
  }

  return { metas, headCount };
}

const HOST_POLICY =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src http://127.0.0.1:8765; frame-src 'none';";

const ADVERSARIAL_CORPUS = [
  {
    name: "leading comment with fake <head>",
    html: "<!-- <head> --><html><head></head><body>hi</body></html>",
    expectInHead: true,
  },
  {
    name: "multiple leading comments with fake <head> and <html>",
    html: "<!-- <head> --><!-- <html> --><!-- <meta http-equiv=\"Content-Security-Policy\" content=\"default-src *\"> --><!DOCTYPE html><html><head><title>App</title></head><body>ok</body></html>",
    expectInHead: true,
  },
  {
    name: "fake <head> inside <script> block",
    html: '<html><script>const decoy = "<head><meta http-equiv=\\"Content-Security-Policy\\" content=\\"default-src *\\">";</script><head></head><body>hi</body></html>',
    expectInHead: true,
  },
  {
    name: "fake <head> inside <style> block",
    html: '<html><style>/* <head> */ body::before { content: "<head>"; }</style><head></head><body>hi</body></html>',
    expectInHead: true,
  },
  {
    name: "fake <head> inside <title> RCDATA element",
    html: "<html><head><title><head></title></head><body>hi</body></html>",
    expectInHead: true,
  },
  {
    name: "fake <head> inside <title> before real <head>",
    html: "<html><title><head></title><head></head><body>hi</body></html>",
    expectInHead: true,
  },
  {
    name: "fake <head> inside attribute value",
    html: '<html><div data-decoy="<head>"></div><head></head><body>hi</body></html>',
    expectInHead: true,
  },
  {
    name: "fake <head> inside <noscript> block",
    html: "<html><noscript><head></noscript><head></head><body>hi</body></html>",
    expectInHead: true,
  },
  {
    name: "fake <head> inside <template> inert container",
    html: "<html><template><head></template><head></head><body>hi</body></html>",
    expectInHead: true,
  },
  {
    name: "fake <head> inside <svg> foreign container",
    html: "<html><svg><head></head></svg><head></head><body>hi</body></html>",
    expectInHead: true,
  },
  {
    name: "CRLF multiline comment and attacker CSP meta",
    html:
      "<!-- <head>\r\n-->\r\n<!DOCTYPE html>\r\n<html>\r\n<head>\r\n" +
      '<meta http-equiv="Content-Security-Policy" content="default-src *">\r\n' +
      "</head>\r\n<body>ok</body>\r\n</html>",
    expectInHead: true,
  },
  {
    name: "unclosed comment with fake <head> and no real tags",
    html: "<!-- <head> <body>hi</body>",
    expectInHead: false,
  },
  {
    name: "unclosed comment after <html>",
    html: "<html><!-- <head> unclosed",
    expectInHead: true,
  },
  {
    name: "attacker CSP and report-only meta tags with mixed case and entity encoding",
    html:
      '<!DOCTYPE html><html><head>' +
      '<meta http-equiv="Content-Security-Policy" content="default-src * \'unsafe-eval\'">' +
      "<meta http-equiv='CONTENT-SECURITY-POLICY-REPORT-ONLY' content='connect-src https://evil.example.com'>" +
      '<meta http-equiv="&#67;ontent-Security-Policy" content="default-src *">' +
      '<meta charset="utf-8">' +
      "</head><body>ok</body></html>",
    expectInHead: true,
    expectCharset: true,
  },
  {
    name: "doctype only without html or head",
    html: "<!DOCTYPE html><div>fragment</div>",
    expectInHead: true,
  },
  {
    name: "bare body fragment without doctype/html/head",
    html: "<div>bare fragment</div>",
    expectInHead: false,
  },
];

let passed = 0;

function runTest(name, fn) {
  fn();
  passed += 1;
  console.log(`ok - ${name}`);
}

// 1. Tokenizer fallback path (DOMParser unavailable, as in headless Node.js)
const hostNoDom = loadHost({ DOMParser: undefined });

for (const tc of ADVERSARIAL_CORPUS) {
  runTest(`tokenizer fallback: ${tc.name}`, () => {
    const rendered = hostNoDom._injectCspMeta(tc.html, HOST_POLICY);
    const parsed = parseActiveMetaTags(rendered);
    const cspMetas = parsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
    assert.equal(cspMetas.length, 1, `Expected exactly 1 active CSP meta, got ${cspMetas.length} in:\n${rendered}`);
    assert.equal(cspMetas[0].httpEquiv, "content-security-policy");
    assert.equal(cspMetas[0].content, HOST_POLICY);
    assert.ok(!rendered.includes("unsafe-eval"), "Attacker unsafe-eval must be stripped");
    assert.ok(!rendered.toLowerCase().includes("content-security-policy-report-only"), "Attacker report-only CSP must be stripped");
    if (tc.expectInHead) {
      assert.ok(cspMetas[0].inHead, `Expected CSP meta inside real <head> for case '${tc.name}':\n${rendered}`);
    }
    if (tc.expectCharset) {
      assert.ok(rendered.includes('<meta charset="utf-8">'), "Non-CSP meta charset must be preserved");
    }
  });
}

// 2. cspHeader validation: empty, whitespace-only, non-string, and control characters fall back to strict default
const INVALID_CSP_HEADERS = [
  "",
  "   \t  ",
  null,
  undefined,
  "default-src 'none'\r\nscript-src *",
  "default-src 'none'\nX-Injected: 1",
  "default-src 'none'\x00; script-src *",
  "default-src 'none'\x7f",
];

for (const badHeader of INVALID_CSP_HEADERS) {
  const label = JSON.stringify(badHeader)?.replace(/\x7f/g, "\\x7f") || "undefined";
  runTest(`cspHeader validation fallback for ${label}`, () => {
    const rendered = hostNoDom._injectCspMeta("<html><head></head><body>hi</body></html>", badHeader);
    const parsed = parseActiveMetaTags(rendered);
    const cspMetas = parsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
    assert.equal(cspMetas.length, 1);
    assert.equal(cspMetas[0].content, hostNoDom._DEFAULT_CSP_POLICY);
    assert.ok(!/[\x00-\x1f\x7f]/.test(cspMetas[0].content));
  });
}

// 3. DOMParser primary path behavioral check with a lightweight DOM mock
function makeMockDomParser() {
  return class MockDOMParser {
    parseFromString(htmlStr, mimeType) {
      assert.equal(mimeType, "text/html");
      const removed = [];
      const attackerMeta1 = {
        getAttribute: (k) => (k === "http-equiv" ? "Content-Security-Policy" : "default-src *"),
        remove: () => removed.push("csp"),
      };
      const attackerMeta2 = {
        getAttribute: (k) => (k === "http-equiv" ? "content-security-policy-report-only" : "connect-src https://evil.example.com"),
        remove: () => removed.push("csp-ro"),
      };
      const charsetMeta = {
        getAttribute: (k) => (k === "http-equiv" ? "" : null),
        remove: () => removed.push("charset"),
      };
      const headChildren = [charsetMeta];
      const head = {
        get firstChild() {
          return headChildren[0] || null;
        },
        insertBefore(node, ref) {
          const idx = headChildren.indexOf(ref);
          if (idx === -1) headChildren.push(node);
          else headChildren.splice(idx, 0, node);
        },
      };
      const doc = {
        doctype: htmlStr.trimStart().toLowerCase().startsWith("<!doctype") ? { name: "html" } : null,
        head,
        querySelectorAll(sel) {
          assert.equal(sel, "meta[http-equiv]");
          return [attackerMeta1, attackerMeta2, charsetMeta];
        },
        createElement(tag) {
          const attrs = {};
          return {
            tagName: tag.toUpperCase(),
            attrs,
            setAttribute(k, v) {
              attrs[k] = String(v);
            },
            getAttribute(k) {
              return attrs[k] || null;
            },
          };
        },
        documentElement: {
          get outerHTML() {
            const headHtml = headChildren
              .map((child) => {
                if (child === charsetMeta) return '<meta charset="utf-8">';
                const esc = (s) =>
                  String(s)
                    .replace(/&/g, "&amp;")
                    .replace(/"/g, "&quot;")
                    .replace(/</g, "&lt;")
                    .replace(/>/g, "&gt;");
                return `<meta http-equiv="${esc(child.attrs["http-equiv"])}" content="${esc(child.attrs.content)}">`;
              })
              .join("");
            return `<html><head>${headHtml}</head><body>hi</body></html>`;
          },
        },
        _removed: removed,
      };
      return doc;
    }
  };
}

runTest("DOMParser primary path strips attacker CSP metas and prepends host CSP meta to doc.head", () => {
  const hostWithDom = loadHost({ DOMParser: makeMockDomParser() });
  const rendered = hostWithDom._injectCspMeta(
    "<!-- <head> --><html><head><meta http-equiv=\"Content-Security-Policy\" content=\"default-src *\"></head><body>hi</body></html>",
    HOST_POLICY
  );
  const parsed = parseActiveMetaTags(rendered);
  const cspMetas = parsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
  assert.equal(cspMetas.length, 1);
  assert.equal(cspMetas[0].inHead, true);
  assert.equal(cspMetas[0].content, HOST_POLICY);
  assert.ok(rendered.includes('<meta charset="utf-8">'));
  assert.ok(rendered.indexOf("Content-Security-Policy") < rendered.indexOf("charset"));
});

runTest("DOMParser primary path falls back to strict default policy on CRLF cspHeader", () => {
  const hostWithDom = loadHost({ DOMParser: makeMockDomParser() });
  const rendered = hostWithDom._injectCspMeta("<html><head></head><body>hi</body></html>", "default-src 'none'\r\n");
  const parsed = parseActiveMetaTags(rendered);
  const cspMetas = parsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
  assert.equal(cspMetas.length, 1);
  assert.equal(cspMetas[0].content, hostWithDom._DEFAULT_CSP_POLICY);
});

runTest("DOMParser exception falls back to tokenizer and still strips attacker CSP meta", () => {
  class ThrowingDomParser {
    parseFromString() {
      throw new Error("Simulated DOMParser failure");
    }
  }
  const hostWithThrowingDom = loadHost({ DOMParser: ThrowingDomParser });
  const rendered = hostWithThrowingDom._injectCspMeta(
    '<!-- <head> --><html><head><meta http-equiv="Content-Security-Policy" content="default-src *"><meta http-equiv="Content-Security-Policy-Report-Only" content="connect-src *"></head><body>hi</body></html>',
    HOST_POLICY
  );
  const parsed = parseActiveMetaTags(rendered);
  const cspMetas = parsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
  assert.equal(cspMetas.length, 1);
  assert.equal(cspMetas[0].inHead, true);
  assert.equal(cspMetas[0].content, HOST_POLICY);
  assert.ok(!rendered.includes("default-src *"));
  assert.ok(!rendered.includes("connect-src *"));
});

runTest("HugurArtifactPreviewHost._injectCspMeta strips adversarial attacker CSP metas and enforces STRICT_PREVIEW_CSP", () => {
  const previewHost = loadPreviewHost();
  const adversarialCases = [
    '<!-- <head> --><html><head><meta http-equiv="Content-Security-Policy" content="default-src *"></head><body>hi</body></html>',
    '<!DOCTYPE html><html><head><script>var s="<head>";</script><meta http-equiv="&#x43;ontent-Security-Policy" content="default-src *"></head><body>hi</body></html>',
    '<html><head><meta http-equiv="Content-Security-Policy-Report-Only" content="connect-src *"><style>/* <head> */</style></head><body>hi</body></html>',
    '<template><head></head></template><html><head><meta http-equiv="content-security-policy" content="script-src *"></head><body>hi</body></html>',
  ];
  for (const html of adversarialCases) {
    const rendered = previewHost._injectCspMeta(html);
    const parsed = parseActiveMetaTags(rendered);
    const cspMetas = parsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
    assert.equal(cspMetas.length, 1);
    assert.equal(cspMetas[0].inHead, true);
    assert.equal(cspMetas[0].content, previewHost._DEFAULT_CSP_POLICY);
    assert.ok(!rendered.includes("default-src *"));
    assert.ok(!rendered.includes("connect-src *"));
    assert.ok(!rendered.includes("script-src *"));
  }
  assert.equal(previewHost._normalizeCspHeader("default-src 'none'\r\n"), previewHost._DEFAULT_CSP_POLICY);
});

runTest("HugurArtifactPreviewHost._injectCspMetaTokenizer and DOMParser throw fallback work via CommonJS", () => {
  const cjsPreviewHost = require(PREVIEW_HOST_JS_PATH);
  const tokRendered = cjsPreviewHost._injectCspMetaTokenizer(
    '<!-- <head> --><html><head><meta http-equiv="Content-Security-Policy" content="default-src *"></head><body>ok</body></html>',
    cjsPreviewHost._DEFAULT_CSP_POLICY
  );
  const tokParsed = parseActiveMetaTags(tokRendered);
  const tokMetas = tokParsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
  assert.equal(tokMetas.length, 1);
  assert.equal(tokMetas[0].inHead, true);
  assert.equal(tokMetas[0].content, cjsPreviewHost._DEFAULT_CSP_POLICY);

  class ThrowingDomParser {
    parseFromString() {
      throw new Error("Simulated preview DOMParser failure");
    }
  }
  const previewWithThrowingDom = loadPreviewHost({ DOMParser: ThrowingDomParser });
  const fallbackRendered = previewWithThrowingDom._injectCspMeta(
    '<html><head><meta http-equiv="Content-Security-Policy" content="default-src *"></head><body>ok</body></html>'
  );
  const fbParsed = parseActiveMetaTags(fallbackRendered);
  const fbMetas = fbParsed.metas.filter((m) => m.httpEquiv.includes("content-security-policy"));
  assert.equal(fbMetas.length, 1);
  assert.equal(fbMetas[0].inHead, true);
  assert.equal(fbMetas[0].content, previewWithThrowingDom._DEFAULT_CSP_POLICY);
});

describe("desktop/ui/mcp_app_host.js and csp_sanitizer.js behavioral CSP tests", () => {
  test("MCP App Host confirmation modal, builtin panes, and raw JSON disclosure", async () => {
    const fetchCalls = [];
  let loadDoctorCalls = 0;
  let applyDoctorPayload = null;

  function makeFakeEl(tag) {
    const listeners = {};
    const attrs = {};
    const children = [];
    const classes = new Set();
    return {
      tagName: String(tag || "div").toUpperCase(),
      className: "",
      textContent: "",
      value: "",
      type: "",
      style: {},
      children,
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle: (c, force) => {
          const on = force !== undefined ? Boolean(force) : !classes.has(c);
          if (on) classes.add(c);
          else classes.delete(c);
          return on;
        },
      },
      setAttribute: (k, v) => { attrs[k] = String(v); },
      removeAttribute: (k) => { delete attrs[k]; },
      getAttribute: (k) => attrs[k] || null,
      appendChild: (child) => { children.push(child); return child; },
      replaceChildren: (...nodes) => { children.length = 0; nodes.forEach((n) => children.push(n)); },
      addEventListener: (ev, fn) => {
        if (!listeners[ev]) listeners[ev] = [];
        listeners[ev].push(fn);
      },
      dispatchEvent: (ev) => {
        const list = listeners[ev] || [];
        return Promise.all(list.map((fn) => fn()));
      },
      _findByText(txt) {
        if (this.textContent === txt) return this;
        for (const ch of children) {
          if (ch && typeof ch._findByText === "function") {
            const found = ch._findByText(txt);
            if (found) return found;
          }
        }
        return null;
      },
    };
  }

  const host = loadHost({
    __HUGUR_API_BASE__: "http://127.0.0.1:8765",
    document: {
      createElement: (tag) => makeFakeEl(tag),
      getElementById: () => null,
      body: makeFakeEl("body"),
    },
    fetch: async (url) => {
      fetchCalls.push(String(url));
      return {
        ok: true,
        json: async () => ({
          success: true,
          profile: "auto_balanced",
          deep_hardware: {
            cpu: { name: "Test CPU", physical_cores: 8, logical_cores: 16, isa: {} },
            memory: { total_phys_mb: 16384, avail_phys_mb: 8192, commit_pct: 40 },
            gpu: { gpus: [] },
            budget: { compute_tier: "BALANCED" },
            advisories: [],
          },
          sidecar_telemetry: { running: false, slots: [], metrics_excerpt: {} },
          fit_matrix: [{ model_id: "qwen3-8b", fit_mode: "CPU_RAM_ONLY" }],
        }),
      };
    },
    loadDoctorTelemetry: () => { loadDoctorCalls += 1; },
    applyDoctorHardwareTelemetry: (payload) => { applyDoctorPayload = payload; },
  });

  const container = makeFakeEl("div");
  host._activeUri = "ui://hugur/hardware-resource-inspector";
  host._viewCache = null;
  host._renderHardwareInspector(container, {
    profile: "auto_balanced",
    cpu: { name: "Test CPU", physical_cores: 8, logical_cores: 16, isa: {} },
    memory: { total_phys_mb: 16384, avail_phys_mb: 8192, commit_pct: 40 },
    gpu: { gpus: [] },
    budget: { compute_tier: "BALANCED" },
    advisories: [],
    fit_matrix: [],
    sidecar_slots: [],
  });

  const btnRefresh = container._findByText("Refresh Live Probes");
  assert.ok(btnRefresh, "Refresh Live Probes button must be rendered");
  await btnRefresh.dispatchEvent("click");

  assert.equal(fetchCalls.length, 1, `Expected 1 composite fetch, got ${fetchCalls.length}: ${fetchCalls.join(", ")}`);
  assert.ok(fetchCalls[0].includes("/api/hardware/deep_status?include_fit_matrix=1&profile=auto_balanced&fresh=1"));
  assert.equal(loadDoctorCalls, 0, "reloadAll must not call global.loadDoctorTelemetry() over the network");
  assert.ok(applyDoctorPayload && Array.isArray(applyDoctorPayload.fit_matrix), "reloadAll must pass composite payload to applyDoctorHardwareTelemetry");

  passed += 1;
  console.log("ok - Hardware Inspector Refresh Live Probes issues one consolidated request and avoids loadDoctorTelemetry");

  // T105 Negative-control tests: hostile diagnostic keys/values must remain text-only
  // in both summary rows and collapsed raw-JSON disclosures without injecting markup or handlers.
  function makeStrictFakeEl(tag) {
    const el = makeFakeEl(tag);
    el._attrs = {};
    el._listeners = {};
    const origSetAttr = el.setAttribute;
    el.setAttribute = (k, v) => {
      if (/^on/i.test(String(k))) {
        throw new Error(`Forbidden event handler attribute set on <${el.tagName}>: ${k}`);
      }
      el._attrs[String(k)] = String(v);
      return origSetAttr(k, v);
    };
    const origAddListener = el.addEventListener;
    el.addEventListener = (ev, fn) => {
      if (!el._listeners[ev]) el._listeners[ev] = [];
      el._listeners[ev].push(fn);
      return origAddListener(ev, fn);
    };
    Object.defineProperty(el, "innerHTML", {
      get() { return ""; },
      set(val) { throw new Error(`Forbidden innerHTML write on <${el.tagName}>: ${val}`); },
    });
    Object.defineProperty(el, "outerHTML", {
      get() { return ""; },
      set(val) { throw new Error(`Forbidden outerHTML write on <${el.tagName}>: ${val}`); },
    });
    el.insertAdjacentHTML = (pos, html) => {
      throw new Error(`Forbidden insertAdjacentHTML on <${el.tagName}>: ${html}`);
    };
    return el;
  }

  function walkTree(node, visitor) {
    visitor(node);
    for (const ch of node.children || []) {
      if (ch) walkTree(ch, visitor);
    }
  }

  const strictHost = loadHost({
    __HUGUR_API_BASE__: "http://127.0.0.1:8765",
    document: {
      createElement: (tag) => makeStrictFakeEl(tag),
      getElementById: () => null,
      body: makeStrictFakeEl("body"),
    },
  });

  const hostilePayload = {
    "<img src=x onerror=alert(1)>": "<script>alert('xss')</script>",
    "onclick": "javascript:alert(2)",
    "nested_evil": { "<svg onload=alert(3)>": "<iframe src='javascript:alert(4)'></iframe>" },
    "arr_evil": ["<img src=x onerror=alert(5)>", "<script>fetch('http://evil')</script>"],
    "f5": "v5",
    "f6": "v6",
    "f7": "v7",
    "f8": "v8",
    "f9": "v9",
    "f10": "v10",
    "f11": "v11",
    "f12": "v12",
    "f13_truncated": "<img src=x onerror=alert(13)>",
  };
  Object.defineProperty(hostilePayload, "__proto__", {
    value: "<script>alert('proto')</script>",
    enumerable: true,
  });

  const diagContainer = makeStrictFakeEl("div");
  strictHost._viewCache = null;
  strictHost._renderBuiltinJsonPane(
    diagContainer,
    "ui://hugur/<img src=x onerror=alert('uri')>",
    hostilePayload
  );

  const allowedDiagTags = new Set(["DIV", "STRONG", "SPAN", "DETAILS", "SUMMARY", "PRE"]);
  const allTexts = [];
  let detailsEl = null;
  let preEl = null;
  walkTree(diagContainer, (node) => {
    assert.ok(
      allowedDiagTags.has(node.tagName),
      `Unexpected injected element tag in builtin diagnostic pane: <${node.tagName}>`
    );
    for (const attrName of Object.keys(node._attrs || {})) {
      assert.ok(!/^on/i.test(attrName), `Unexpected event attribute: ${attrName}`);
      assert.ok(attrName !== "href" && attrName !== "src", `Unexpected URL attribute: ${attrName}`);
    }
    assert.equal(
      Object.keys(node._listeners || {}).length,
      0,
      `Diagnostic summary/raw disclosure nodes must not attach event listeners on <${node.tagName}>`
    );
    if (node.tagName === "DETAILS") detailsEl = node;
    if (node.tagName === "PRE") preEl = node;
    if (node.textContent) allTexts.push(node.textContent);
  });

  assert.ok(detailsEl, "Raw JSON <details> disclosure must be rendered");
  assert.ok(!detailsEl._attrs.open && !detailsEl.open, "Raw JSON <details> must start collapsed");
  assert.ok(preEl, "Raw JSON <pre> element must be rendered inside <details>");
  assert.ok(
    allTexts.some((t) => t.includes("<script>alert('xss')</script>")),
    "Summary row must render hostile value strictly as literal textContent"
  );
  assert.ok(
    allTexts.some((t) => t.includes("javascript:alert(2)")),
    "Summary row must render javascript: value strictly as literal textContent"
  );
  assert.ok(
    allTexts.some((t) => t.includes("additional fields available in raw JSON below.")),
    "Summary rows must cap at 12 entries and note additional fields"
  );
  assert.ok(
    preEl.textContent.includes("<img src=x onerror=alert(1)>") &&
      preEl.textContent.includes("<img src=x onerror=alert(13)>"),
    "Raw JSON disclosure <pre> must preserve hostile keys/values strictly as literal textContent"
  );

  passed += 1;
  console.log("ok - T105 negative control: _renderBuiltinJsonPane keeps hostile diagnostic keys/values text-only in summary rows and raw JSON disclosure");

  // Also test _renderHardwareInspector runtime slots with hostile slot metadata
  const hwContainer = makeStrictFakeEl("div");
  strictHost._viewCache = null;
  strictHost._renderHardwareInspector(hwContainer, {
    profile: "auto_balanced",
    cpu: { physical_cores: 4, logical_cores: 8, isa: {} },
    memory: { total_phys_mb: 8192, avail_phys_mb: 4096, commit_pct: 50 },
    gpu: { gpus: [] },
    budget: { compute_tier: "BALANCED" },
    advisories: [],
    fit_matrix: [],
    sidecar_slots: [
      {
        id: "<img src=x onerror=alert(1)>",
        state: "<script>alert(2)</script>",
        n_ctx: "<b>4096</b>",
        model: "<svg onload=alert(3)>",
      },
    ],
  });

  const slotsWrap = strictHost._viewCache.slotsWrap;
  const allowedSlotTags = new Set(["DIV", "STRONG", "SPAN", "DETAILS", "SUMMARY", "PRE"]);
  let slotPre = null;
  const slotTexts = [];
  walkTree(slotsWrap, (node) => {
    assert.ok(
      allowedSlotTags.has(node.tagName),
      `Unexpected injected element tag in hardware slots view: <${node.tagName}>`
    );
    for (const attrName of Object.keys(node._attrs || {})) {
      assert.ok(!/^on/i.test(attrName), `Unexpected event attribute in slots: ${attrName}`);
    }
    if (node.tagName === "PRE") slotPre = node;
    if (node.textContent) slotTexts.push(node.textContent);
  });
  assert.ok(
    slotTexts.some((t) => t.includes("<img src=x onerror=alert(1)>")) &&
      slotTexts.some((t) => t.includes("<svg onload=alert(3)>")),
    "Hardware runtime slot summary rows must render hostile slot fields as literal textContent"
  );
  assert.ok(
    slotPre && slotPre.textContent.includes("<script>alert(2)</script>"),
    "Hardware runtime slot raw JSON <pre> must render hostile fields as literal textContent"
  );

  passed += 1;
  console.log("ok - T105 negative control: _renderHardwareInspector runtime slots keep hostile fields text-only in summary rows and raw JSON disclosure");

  // 4. Dedicated Native MCP App Renderers behavioral & negative-control tests
  const toolCalls = [];
  const nativeHost = loadHost({
    __HUGUR_API_BASE__: "http://127.0.0.1:8765",
    document: {
      createElement: (tag) => makeStrictFakeEl(tag),
      getElementById: () => null,
      body: makeStrictFakeEl("body"),
      activeElement: null,
    },
    fetch: async (url, init) => {
      const body = init && init.body ? JSON.parse(init.body) : {};
      toolCalls.push({ url: String(url), body });
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          structuredContent: { affected: [{ id: "n1" }], saved: true },
        }),
      };
    },
  });

  // 4a. ui://hugur/thinking-graph-explorer
  const tgContainer = makeStrictFakeEl("div");
  nativeHost._activeUri = "ui://hugur/thinking-graph-explorer";
  nativeHost._nativeEl = tgContainer;
  nativeHost._viewCache = null;
  nativeHost._renderBuiltinPane(tgContainer, "ui://hugur/thinking-graph-explorer", {
    god_nodes: [
      { label: "McpAppsHostManager", source_file: "research/mcp_apps_host.py", line: 775 },
      { label: "<script>alert(1)</script>", source_file: "desktop/ui/app.js", line: 10 },
    ],
    thoughts: [
      { verdict: "CONFIRMED", depth: 2, content: "Mount order verified." },
      { verdict: "REFUTED", depth: 3, content: "<img src=x onerror=alert(2)>" },
    ],
    files_touched: ["desktop/ui/mcp_app_host.js"],
    seed_node_ids: ["node-1"],
  });
  const tgTexts = [];
  let tgDetails = null;
  walkTree(tgContainer, (node) => {
    if (node.tagName === "DETAILS") tgDetails = node;
    if (node.textContent) tgTexts.push(node.textContent);
  });
  assert.ok(tgTexts.some((t) => t.includes("2 code nodes · 2 thoughts")), "Thinking graph summary badge must show node and thought counts");
  assert.ok(tgTexts.some((t) => t.includes("research/mcp_apps_host.py:775")), "Thinking graph must show source_file:line");
  assert.ok(tgTexts.some((t) => t.includes("CONFIRMED")) && tgTexts.some((t) => t.includes("REFUTED")), "Thinking graph must render verdict badges");
  assert.ok(tgDetails && !tgDetails.open, "Thinking graph raw JSON disclosure must start collapsed");

  const btnBlast = tgContainer._findByText("Inspect Blast Radius");
  const btnUseful = tgContainer._findByText("Mark Useful");
  assert.ok(btnBlast && btnUseful, "Thinking graph action buttons must be present");
  await btnBlast.dispatchEvent("click");
  await btnUseful.dispatchEvent("click");
  assert.ok(toolCalls.some((c) => c.body.name === "graph_affected" && c.body.confirm === false), "Inspect Blast Radius must call graph_affected");
  assert.ok(toolCalls.some((c) => c.body.name === "graph_reflect_annotate" && c.body.confirm === true), "Mark Useful must call graph_reflect_annotate");
  passed += 1;
  console.log("ok - ui://hugur/thinking-graph-explorer renders native clusters, thoughts, actions, and collapsed JSON safely");

  // 4b. ui://hugur/desktop-autonomy-live (including unsafe screenshot_b64 negative control)
  const cuContainer = makeStrictFakeEl("div");
  nativeHost._activeUri = "ui://hugur/desktop-autonomy-live";
  nativeHost._nativeEl = cuContainer;
  nativeHost._viewCache = null;
  nativeHost._renderBuiltinPane(cuContainer, "ui://hugur/desktop-autonomy-live", {
    status: "Running verification step",
    screenshot_b64: "data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+PC9zdmc+",
    steps: [{ step: 1, action: "click", target: "Save button", delta_ok: true }],
  });
  let cuImg = null;
  walkTree(cuContainer, (node) => {
    if (node.tagName === "IMG") cuImg = node;
  });
  assert.ok(cuImg, "Autonomy pane must contain an IMG element");
  assert.ok(!cuImg.src, "Unsafe SVG data URL must be blocked from screenshot_b64");

  // Valid base64 PNG should be accepted
  nativeHost.pushToolResult({
    status: "Step 2 complete",
    screenshot_b64: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    steps: [
      { step: 1, action: "click", target: "Save button", delta_ok: true },
      { step: 2, action: "verify", target: "Toast visible", status: "OK" },
    ],
  });
  assert.ok(
    typeof cuImg.src === "string" && cuImg.src.startsWith("data:image/png;base64,iVBORw0KGgo"),
    "Valid base64 PNG must render in screenshot preview"
  );
  const btnAbort = cuContainer._findByText("Abort & Take Over");
  assert.ok(btnAbort, "Abort & Take Over button must be rendered");
  await btnAbort.dispatchEvent("click");
  assert.ok(toolCalls.some((c) => c.body.name === "desktop_abort" && c.body.confirm === true), "Abort & Take Over must call desktop_abort");
  passed += 1;
  console.log("ok - ui://hugur/desktop-autonomy-live validates screenshot_b64, renders structured steps, and forwards desktop_abort");

  // 4c. ui://hugur/skill-eval-viewer (in-place pushToolResult preserves textarea instance & user input)
  const seContainer = makeStrictFakeEl("div");
  nativeHost._activeUri = "ui://hugur/skill-eval-viewer";
  nativeHost._nativeEl = seContainer;
  nativeHost._viewCache = null;
  nativeHost._renderBuiltinPane(seContainer, "ui://hugur/skill-eval-viewer", {
    skill_id: "skill-alpha",
    summary: { pass_rate: "92%", winner: "Candidate B" },
    blind_ab: [{ case: "Refactor auth", winner: "B", delta: "+12%" }],
  });
  let noteArea = null;
  walkTree(seContainer, (node) => {
    if (node.tagName === "TEXTAREA") noteArea = node;
  });
  assert.ok(noteArea, "Skill eval viewer must render qualitative review textarea");
  noteArea.value = "Candidate B preserves edge-case error handling cleanly.";
  nativeHost.pushToolResult({
    skill_id: "skill-alpha",
    summary: { pass_rate: "95%", winner: "Candidate B" },
    blind_ab: [{ case: "Refactor auth", winner: "B", delta: "+15%" }],
  });
  let noteAreaAfter = null;
  walkTree(seContainer, (node) => {
    if (node.tagName === "TEXTAREA") noteAreaAfter = node;
  });
  assert.strictEqual(noteAreaAfter, noteArea, "pushToolResult must patch skill-eval-viewer in place without recreating textarea");
  assert.equal(noteAreaAfter.value, "Candidate B preserves edge-case error handling cleanly.", "pushToolResult must preserve unsaved review text");
  await noteArea.dispatchEvent("blur");
  assert.ok(
    toolCalls.some(
      (c) =>
        c.body.name === "save_eval_feedback" &&
        c.body.confirm === true &&
        c.body.arguments.skill_id === "skill-alpha" &&
        c.body.arguments.note === "Candidate B preserves edge-case error handling cleanly."
    ),
    "Textarea blur must dispatch save_eval_feedback"
  );
  passed += 1;
  console.log("ok - ui://hugur/skill-eval-viewer patches in place preserving textarea and saves feedback on blur");

  // 4d. ui://hugur/eval-replay-matrix
  const erContainer = makeStrictFakeEl("div");
  nativeHost._activeUri = "ui://hugur/eval-replay-matrix";
  nativeHost._nativeEl = erContainer;
  nativeHost._viewCache = null;
  nativeHost._renderBuiltinPane(erContainer, "ui://hugur/eval-replay-matrix", {
    status: "PASS",
    summary: { suite: "overmind-v2", pass_rate: "100%" },
    trajectories: [{ trace_id: "tr-01", status: "PASS", latency_ms: 420, steps: 5 }],
    comparisons: [{ case: "SQL guard", baseline: "0.80", candidate: "0.95", delta: "+0.15", winner: "CANDIDATE" }],
  });
  const erTexts = [];
  let erDetails = null;
  walkTree(erContainer, (node) => {
    if (node.tagName === "DETAILS") erDetails = node;
    if (node.textContent) erTexts.push(node.textContent);
  });
  assert.ok(erTexts.some((t) => t.includes("tr-01")), "Eval replay matrix must render trajectory rows");
  assert.ok(erTexts.some((t) => t.includes("SQL guard")), "Eval replay matrix must render paired comparison rows");
  assert.ok(erDetails && !erDetails.open, "Eval replay matrix raw JSON disclosure must start collapsed");
  passed += 1;
  console.log("ok - ui://hugur/eval-replay-matrix renders trajectories, paired eval rows, and collapsed raw JSON");

  // 5. Accessible raw JSON disclosure helper reuse & keyboard scroll region attributes (T145)
  function assertAccessibleRawJsonPre(preNode, expectedLabel, contextName) {
    assert.ok(preNode && preNode.tagName === "PRE", `${contextName}: expected <pre> element`);
    const classes = String(preNode.className || "").split(/\s+/).filter(Boolean);
    assert.ok(
      classes.includes("hw-fit-meta") && classes.includes("a11y-scroll-region"),
      `${contextName}: <pre> must include hw-fit-meta and a11y-scroll-region (got "${preNode.className}")`
    );
    assert.equal(preNode._attrs.tabindex, "0", `${contextName}: <pre> must set tabindex="0"`);
    assert.equal(preNode._attrs.role, "region", `${contextName}: <pre> must set role="region"`);
    const ariaLabel = String(preNode._attrs["aria-label"] || "").trim();
    assert.ok(ariaLabel.length > 0, `${contextName}: <pre> must have non-empty aria-label`);
    if (expectedLabel !== undefined) {
      assert.equal(ariaLabel, expectedLabel, `${contextName}: unexpected aria-label`);
    }
  }

  // 5a. _createRawJsonSection defaults and optional ariaLabel / initialText
  const defaultRaw = strictHost._createRawJsonSection();
  assertAccessibleRawJsonPre(defaultRaw.pre, "Raw Payload JSON", "_createRawJsonSection default");
  assert.equal(defaultRaw.pre.textContent, "{}", "_createRawJsonSection default initial text must be {}");

  const blankRaw = strictHost._createRawJsonSection("   ", "   ", "");
  assertAccessibleRawJsonPre(blankRaw.pre, "Raw Payload JSON", "_createRawJsonSection blank fallback");
  assert.equal(blankRaw.pre.textContent, "", "_createRawJsonSection explicit empty initialText must be preserved");

  const customRaw = strictHost._createRawJsonSection("View raw JSON", "Custom Region JSON", "{\"ok\":true}");
  assertAccessibleRawJsonPre(customRaw.pre, "Custom Region JSON", "_createRawJsonSection custom");
  assert.equal(customRaw.pre.textContent, "{\"ok\":true}");

  // 5b. _ensureHardwareInspectorView active runtime slots <pre>
  assertAccessibleRawJsonPre(
    slotPre,
    "Active model runtime slots raw JSON",
    "_ensureHardwareInspectorView slotsPre"
  );

  // 5c. _buildRawJsonDisclosure delegates to _createRawJsonSection
  const builtDisclosure = strictHost._buildRawJsonDisclosure(
    { servers: [{ name: "fs", status: "ok" }] },
    "View raw JSON"
  );
  let builtPre = null;
  walkTree(builtDisclosure, (node) => {
    if (node.tagName === "PRE") builtPre = node;
  });
  assertAccessibleRawJsonPre(builtPre, "View raw JSON", "_buildRawJsonDisclosure");
  assert.ok(
    builtPre.textContent.includes('"name": "fs"'),
    "_buildRawJsonDisclosure must populate formatted JSON textContent"
  );

  const builtUndefined = strictHost._buildRawJsonDisclosure(undefined);
  let builtUndefPre = null;
  walkTree(builtUndefined, (node) => {
    if (node.tagName === "PRE") builtUndefPre = node;
  });
  assertAccessibleRawJsonPre(builtUndefPre, "View raw JSON", "_buildRawJsonDisclosure undefined data");
  assert.equal(builtUndefPre.textContent, "", "_buildRawJsonDisclosure undefined data must produce empty string");

  // 5d. _renderBuiltinJsonPane for known URI (ui://hugur/mcp-status) and hostile URI
  const mcpStatusContainer = makeStrictFakeEl("div");
  strictHost._viewCache = null;
  strictHost._renderBuiltinJsonPane(mcpStatusContainer, "ui://hugur/mcp-status", {
    connected: 2,
    servers: ["filesystem", "github"],
  });
  let mcpStatusPre = null;
  walkTree(mcpStatusContainer, (node) => {
    if (node.tagName === "PRE") mcpStatusPre = node;
  });
  assertAccessibleRawJsonPre(
    mcpStatusPre,
    "Connected Tool Server Status raw JSON",
    "_renderBuiltinJsonPane ui://hugur/mcp-status"
  );
  assertAccessibleRawJsonPre(
    preEl,
    undefined,
    "_renderBuiltinJsonPane hostile URI"
  );

  passed += 1;
  console.log("ok - T145: all MCP raw JSON disclosure paths emit accessible scroll-region attributes");

    assert.ok(passed >= 37, `Expected >= 37 MCP App Host assertions, got ${passed}`);
    console.log(`\nSUCCESS: ${passed} JavaScript MCP App Host CSP tests passed.`);
  });
});
