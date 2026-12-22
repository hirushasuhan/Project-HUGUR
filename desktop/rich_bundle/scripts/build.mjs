import { createRequire } from "node:module";
import { copyFileSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const bundleDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(bundleDir, "..", "..");
const outVendorDir = path.join(repoRoot, "desktop", "ui", "assets", "vendor");
const outFontsDir = path.join(outVendorDir, "fonts");

mkdirSync(outVendorDir, { recursive: true });
mkdirSync(outFontsDir, { recursive: true });

// 1. Build worker-safe Highlight.js (common languages) IIFE bundle
await esbuild.build({
  entryPoints: [path.join(bundleDir, "src", "hljs-entry.js")],
  bundle: true,
  format: "iife",
  minify: true,
  sourcemap: false,
  target: ["es2020"],
  outfile: path.join(outVendorDir, "hljs.min.js"),
  define: {
    "process.env.NODE_ENV": '"production"',
  },
});
const hljsBytes = readFileSync(path.join(outVendorDir, "hljs.min.js")).length;
console.log(`Built hljs.min.js (${hljsBytes.toLocaleString()} bytes)`);

// 2. Build worker-safe KaTeX + mhchem IIFE bundle
await esbuild.build({
  entryPoints: [path.join(bundleDir, "src", "katex-entry.js")],
  bundle: true,
  format: "iife",
  minify: true,
  sourcemap: false,
  target: ["es2020"],
  outfile: path.join(outVendorDir, "katex.min.js"),
  define: {
    "process.env.NODE_ENV": '"production"',
  },
});
const katexJsBytes = readFileSync(path.join(outVendorDir, "katex.min.js")).length;
console.log(`Built katex.min.js (${katexJsBytes.toLocaleString()} bytes)`);

// 3. Vendor KaTeX CSS (rewritten to reference only local .woff2 fonts) + .woff2 font files
const require = createRequire(import.meta.url);
const katexCssPath = require.resolve("katex/dist/katex.min.css");
const katexDistDir = path.dirname(katexCssPath);
const katexFontsSrc = path.join(katexDistDir, "fonts");

// Remove stale font files first for reproducibility
for (const existing of readdirSync(outFontsDir)) {
  rmSync(path.join(outFontsDir, existing), { force: true });
}

let woff2Count = 0;
for (const fname of readdirSync(katexFontsSrc)) {
  if (fname.endsWith(".woff2")) {
    copyFileSync(path.join(katexFontsSrc, fname), path.join(outFontsDir, fname));
    woff2Count++;
  }
}

// Keep only woff2 src entries in @font-face declarations so no missing .woff/.ttf requests occur
const rawKatexCss = readFileSync(katexCssPath, "utf8");
const woff2OnlyCss = rawKatexCss.replace(
  /src:url\((fonts\/[^)]+\.woff2)\) format\("woff2"\)(?:,url\([^)]+\) format\("[^"]+"\))*/g,
  'src:url($1) format("woff2")'
);
writeFileSync(path.join(outVendorDir, "katex.min.css"), woff2OnlyCss, "utf8");
console.log(`Built katex.min.css (${woff2OnlyCss.length.toLocaleString()} bytes) + ${woff2Count} .woff2 fonts`);

// 4. Vendor standalone Mermaid browser bundle (main-thread only; never imported in Web Worker)
const mermaidMinPath = require.resolve("mermaid/dist/mermaid.min.js");
copyFileSync(mermaidMinPath, path.join(outVendorDir, "mermaid.min.js"));
const mermaidBytes = readFileSync(path.join(outVendorDir, "mermaid.min.js")).length;
console.log(`Copied mermaid.min.js (${mermaidBytes.toLocaleString()} bytes)`);
