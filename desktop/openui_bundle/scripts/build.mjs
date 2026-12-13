import { createRequire } from "node:module";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const bundleDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(bundleDir, "..", "..");
const outAssetsDir = path.join(repoRoot, "desktop", "ui", "assets", "openui");
const uiAssetsDir = path.join(repoRoot, "desktop", "ui", "assets");
const specOutPath = path.join(repoRoot, "research", "openui_spec.json");

mkdirSync(outAssetsDir, { recursive: true });
mkdirSync(uiAssetsDir, { recursive: true });

// 1. Build browser IIFE bundle (React 19 + @openuidev/react-lang + @openuidev/react-ui)
const result = await esbuild.build({
  entryPoints: [path.join(bundleDir, "src", "entry.tsx")],
  bundle: true,
  format: "iife",
  minify: true,
  sourcemap: false,
  target: ["es2020"],
  outfile: path.join(outAssetsDir, "openui-bundle.min.js"),
  define: {
    "process.env.NODE_ENV": '"production"',
  },
  metafile: true,
});

const jsBytes = readFileSync(path.join(outAssetsDir, "openui-bundle.min.js")).length;
console.log(`Built openui-bundle.min.js (${jsBytes.toLocaleString()} bytes)`);

// 2. Concatenate @openuidev/react-ui defaults + styles CSS
const require = createRequire(import.meta.url);
const cssInputs = [
  require.resolve("@openuidev/react-ui/defaults.css"),
  require.resolve("@openuidev/react-ui/index.css"),
];
const combinedCss = cssInputs.map((p) => readFileSync(p, "utf8")).join("\n");
writeFileSync(path.join(outAssetsDir, "openui-styles.css"), combinedCss, "utf8");
console.log(`Built openui-styles.css (${combinedCss.length.toLocaleString()} bytes)`);

// 3. Build a temporary Node CJS/ESM spec emitter to export openui_spec.json from hugurLibrary
const specBuildOut = path.join(bundleDir, ".spec_gen.mjs");
await esbuild.build({
  entryPoints: [path.join(bundleDir, "src", "exportSpec.ts")],
  bundle: true,
  platform: "node",
  format: "esm",
  outfile: specBuildOut,
  external: [],
});

const { default: buildSpec } = await import(`file:///${specBuildOut.replace(/\\/g, "/")}`);
const specPayload = buildSpec();
rmSync(specBuildOut, { force: true });
writeFileSync(specOutPath, JSON.stringify(specPayload, null, 2) + "\n", "utf8");
console.log(`Wrote ${specOutPath} (${Object.keys(specPayload.components || {}).length} components)`);

// 4. Build bundled ES modules for Tauri 2.0 IPC bridge and splash screen (zero global __TAURI__, strict CSP)
await esbuild.build({
  entryPoints: [path.join(bundleDir, "src", "tauriBridge.ts")],
  bundle: true,
  format: "esm",
  minify: true,
  sourcemap: false,
  target: ["es2020"],
  outfile: path.join(uiAssetsDir, "tauri-bridge.mjs"),
});
const bridgeBytes = readFileSync(path.join(uiAssetsDir, "tauri-bridge.mjs")).length;
console.log(`Built tauri-bridge.mjs (${bridgeBytes.toLocaleString()} bytes)`);

await esbuild.build({
  entryPoints: [path.join(bundleDir, "src", "splash.ts")],
  bundle: true,
  format: "esm",
  minify: true,
  sourcemap: false,
  target: ["es2020"],
  outfile: path.join(uiAssetsDir, "splash.mjs"),
});
const splashBytes = readFileSync(path.join(uiAssetsDir, "splash.mjs")).length;
console.log(`Built splash.mjs (${splashBytes.toLocaleString()} bytes)`);
