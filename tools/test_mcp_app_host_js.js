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
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const HOST_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "mcp_app_host.js");
const HOST_JS_SRC = fs.readFileSync(HOST_JS_PATH, "utf8");

function loadHost(extraGlobals) {
  const sandbox = Object.assign(
    {
      console,
      URL,
      Set,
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
  vm.runInNewContext(HOST_JS_SRC, sandbox, { filename: HOST_JS_PATH });
  assert.ok(sandbox.HugurMcpAppHost, "HugurMcpAppHost must be attached to global");
  return sandbox.HugurMcpAppHost;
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

(async () => {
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
  console.log(`\nSUCCESS: ${passed} JavaScript MCP App Host CSP tests passed.`);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
