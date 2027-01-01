import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import * as esbuild from "esbuild";
import { rewriteKatexFontFaceToWoff2Only } from "../scripts/fontRewrite.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const bundleDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(bundleDir, "..", "..");
const require = createRequire(import.meta.url);

async function executeEntrypointInVm(entryRelPath) {
  const built = await esbuild.build({
    entryPoints: [path.join(bundleDir, entryRelPath)],
    bundle: true,
    format: "iife",
    write: false,
    target: ["es2020"],
    define: {
      "process.env.NODE_ENV": '"production"',
    },
  });
  const code = built.outputFiles[0].text;
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
  };
  sandbox.globalThis = sandbox;
  sandbox.self = sandbox;
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);
  return sandbox;
}

describe("rewriteKatexFontFaceToWoff2Only", () => {
  it("keeps .woff2 entries and strips .woff and .ttf fallbacks", () => {
    const sampleCss =
      '@font-face{font-family:KaTeX_Main;src:url(fonts/KaTeX_Main-Regular.woff2) format("woff2"),url(fonts/KaTeX_Main-Regular.woff) format("woff"),url(fonts/KaTeX_Main-Regular.ttf) format("truetype");font-weight:400}' +
      '@font-face{font-family:KaTeX_Math;src:url(fonts/KaTeX_Math-Italic.woff2) format("woff2"),url(fonts/KaTeX_Math-Italic.woff) format("woff");font-style:italic}';

    const rewritten = rewriteKatexFontFaceToWoff2Only(sampleCss);
    assert.equal(
      rewritten,
      '@font-face{font-family:KaTeX_Main;src:url(fonts/KaTeX_Main-Regular.woff2) format("woff2");font-weight:400}' +
        '@font-face{font-family:KaTeX_Math;src:url(fonts/KaTeX_Math-Italic.woff2) format("woff2");font-style:italic}',
    );
    assert.doesNotMatch(rewritten, /\.woff["')]/);
    assert.doesNotMatch(rewritten, /\.ttf["')]/);
  });

  it("preserves every .woff2 entry in real katex.min.css and matches committed vendor CSS", () => {
    const katexCssPath = require.resolve("katex/dist/katex.min.css");
    const rawKatexCss = readFileSync(katexCssPath, "utf8");
    const inputWoff2Matches = rawKatexCss.match(/fonts\/[^)]+\.woff2/g) || [];
    assert.ok(inputWoff2Matches.length > 0, "Expected KaTeX CSS to contain .woff2 font references");

    const rewritten = rewriteKatexFontFaceToWoff2Only(rawKatexCss);
    const outputWoff2Matches = rewritten.match(/fonts\/[^)]+\.woff2/g) || [];
    assert.equal(
      outputWoff2Matches.length,
      inputWoff2Matches.length,
      "Rewritten KaTeX CSS must preserve all .woff2 font entries",
    );
    assert.doesNotMatch(rewritten, /format\("woff"\)/);
    assert.doesNotMatch(rewritten, /format\("truetype"\)/);

    const committedVendorCss = readFileSync(
      path.join(repoRoot, "desktop", "ui", "assets", "vendor", "katex.min.css"),
      "utf8",
    );
    assert.equal(rewritten, committedVendorCss);
  });

  it("rejects non-string input and detects dropped .woff2 entries", () => {
    assert.throws(() => rewriteKatexFontFaceToWoff2Only(null), TypeError);
    assert.throws(() => rewriteKatexFontFaceToWoff2Only(undefined), TypeError);

    // Negative control: verify an assertion catches a broken rewrite that drops .woff2 entries
    const sample =
      '@font-face{font-family:KaTeX_Main;src:url(fonts/KaTeX_Main-Regular.woff2) format("woff2"),url(fonts/KaTeX_Main-Regular.woff) format("woff")}';
    const brokenOutput = sample.replace(/src:[^}]+/, "src:none");
    assert.throws(() => {
      const expectedCount = (sample.match(/fonts\/[^)]+\.woff2/g) || []).length;
      const actualCount = (brokenOutput.match(/fonts\/[^)]+\.woff2/g) || []).length;
      assert.equal(actualCount, expectedCount, "Expected .woff2 entries to be preserved");
    }, /Expected \.woff2 entries to be preserved/);
  });
});

describe("rich_bundle entrypoints", () => {
  it("hljs-entry.js exports Highlight.js on globalThis, self, and window", async () => {
    const ctx = await executeEntrypointInVm("src/hljs-entry.js");
    assert.ok(ctx.hljs, "Expected globalThis.hljs to be defined");
    assert.equal(ctx.self.hljs, ctx.hljs);
    assert.equal(ctx.window.hljs, ctx.hljs);
    assert.equal(typeof ctx.hljs.highlight, "function");
    assert.equal(typeof ctx.hljs.highlightAuto, "function");

    const jsResult = ctx.hljs.highlight("const answer = 42;", { language: "javascript" });
    assert.match(jsResult.value, /hljs-keyword/);
    const pyResult = ctx.hljs.highlight("def greet(name):\n    return name", { language: "python" });
    assert.match(pyResult.value, /hljs-keyword/);
  });

  it("katex-entry.js exports KaTeX with mhchem on globalThis, self, and window", async () => {
    const ctx = await executeEntrypointInVm("src/katex-entry.js");
    assert.ok(ctx.katex, "Expected globalThis.katex to be defined");
    assert.equal(ctx.self.katex, ctx.katex);
    assert.equal(ctx.window.katex, ctx.katex);
    assert.equal(typeof ctx.katex.renderToString, "function");

    const mathHtml = ctx.katex.renderToString("E = mc^2", { throwOnError: true });
    assert.match(mathHtml, /katex/);

    const chemHtml = ctx.katex.renderToString("\\ce{H2O}", { throwOnError: true });
    assert.match(chemHtml, /katex/);
  });
});
