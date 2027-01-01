import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const bundleDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(bundleDir, "..", "..");

let tmpDir = "";
let hugurLib = null;
let exportSpecMod = null;
let zodJitlessMod = null;
let zodMod = null;

async function buildAndImport(entryFile, outName) {
  const outPath = path.join(tmpDir, outName);
  await esbuild.build({
    entryPoints: [path.join(bundleDir, "src", entryFile)],
    bundle: true,
    platform: "node",
    format: "esm",
    outfile: outPath,
  });
  return import(pathToFileURL(outPath).href);
}

before(async () => {
  tmpDir = mkdtempSync(path.join(os.tmpdir(), "hugur-openui-tests-"));
  // Build zodJitless first and also import zod from the same bundle via exportSpec/hugurLibrary
  zodJitlessMod = await buildAndImport("zodJitless.ts", "zodJitless.mjs");
  hugurLib = await buildAndImport("hugurLibrary.tsx", "hugurLibrary.mjs");
  exportSpecMod = await buildAndImport("exportSpec.ts", "exportSpec.mjs");
  zodMod = await import("zod");
});

after(() => {
  if (tmpDir) {
    rmSync(tmpDir, { recursive: true, force: true });
  }
});

describe("hugurSanitizeHref", () => {
  it("allows safe web, mailto, relative, and hash URLs", () => {
    assert.equal(hugurLib.hugurSanitizeHref("https://example.com/docs"), "https://example.com/docs");
    assert.equal(hugurLib.hugurSanitizeHref("  http://localhost:8765/help  "), "http://localhost:8765/help");
    assert.equal(hugurLib.hugurSanitizeHref("mailto:support@example.com"), "mailto:support@example.com");
    assert.equal(hugurLib.hugurSanitizeHref("/assets/guide.html"), "/assets/guide.html");
    assert.equal(hugurLib.hugurSanitizeHref("./section"), "./section");
    assert.equal(hugurLib.hugurSanitizeHref("#heading-1"), "#heading-1");
  });

  it("blocks dangerous schemes, unknown protocols, and non-strings", () => {
    assert.equal(hugurLib.hugurSanitizeHref("javascript:alert(1)"), "");
    assert.equal(hugurLib.hugurSanitizeHref("  JaVaScRiPt:alert(1) "), "");
    assert.equal(hugurLib.hugurSanitizeHref("vbscript:msgbox(1)"), "");
    assert.equal(hugurLib.hugurSanitizeHref("data:text/html,<script>alert(1)</script>"), "");
    assert.equal(hugurLib.hugurSanitizeHref("file:///etc/passwd"), "");
    assert.equal(hugurLib.hugurSanitizeHref("ftp://example.com/file"), "");
    assert.equal(hugurLib.hugurSanitizeHref(""), "");
    assert.equal(hugurLib.hugurSanitizeHref(null), "");
    assert.equal(hugurLib.hugurSanitizeHref(undefined), "");
    assert.equal(hugurLib.hugurSanitizeHref(42), "");
  });
});

describe("hugurSanitizeImageSrc", () => {
  it("allows CSP-approved local paths, loopback URLs, and raster base64 data URIs", () => {
    const pngData = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
    assert.equal(hugurLib.hugurSanitizeImageSrc(pngData), pngData);
    assert.equal(hugurLib.hugurSanitizeImageSrc("data:image/webp;base64,UklGRh4AAABXRUJQ"), "data:image/webp;base64,UklGRh4AAABXRUJQ");
    assert.equal(hugurLib.hugurSanitizeImageSrc("http://127.0.0.1:8765/generated_images/a.png"), "http://127.0.0.1:8765/generated_images/a.png");
    assert.equal(hugurLib.hugurSanitizeImageSrc("https://localhost:3000/img.jpg"), "https://localhost:3000/img.jpg");
    assert.equal(hugurLib.hugurSanitizeImageSrc("/generated_images/chart.png"), "/generated_images/chart.png");
    assert.equal(hugurLib.hugurSanitizeImageSrc("/assets/logo.png"), "/assets/logo.png");
    assert.equal(hugurLib.hugurSanitizeImageSrc("asset://localhost/photo.png"), "asset://localhost/photo.png");
    assert.equal(hugurLib.hugurSanitizeImageSrc("tauri://localhost/photo.png"), "tauri://localhost/photo.png");
  });

  it("blocks SVG data URIs, external hosts, malformed data URIs, and non-strings", () => {
    assert.equal(hugurLib.hugurSanitizeImageSrc("data:image/svg+xml;base64,PHN2Zy8+"), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc("data:image/svg+xml,<svg onload=alert(1)>"), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc("data:image/png,not-base64!"), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc("https://picsum.photos/200/300"), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc("javascript:alert(1)"), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc("file:///tmp/secret.png"), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc(""), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc(null), "");
    assert.equal(hugurLib.hugurSanitizeImageSrc({ src: "/assets/a.png" }), "");
  });
});

describe("resolveSelectSize", () => {
  it("maps valid OpenUI sizes and falls back safely to md", () => {
    assert.equal(hugurLib.resolveSelectSize("small"), "sm");
    assert.equal(hugurLib.resolveSelectSize("medium"), "md");
    assert.equal(hugurLib.resolveSelectSize("large"), "lg");
    assert.equal(hugurLib.resolveSelectSize("unknown"), "md");
    assert.equal(hugurLib.resolveSelectSize(undefined), "md");
    assert.equal(hugurLib.resolveSelectSize(null), "md");
    assert.equal(hugurLib.resolveSelectSize(123), "md");
  });
});

describe("zodJitless", () => {
  it("configures jitless mode on Zod and handles missing or throwing config gracefully", () => {
    let received = null;
    const ok = zodJitlessMod.configureZodJitless({
      config(opts) {
        received = opts;
      },
    });
    assert.equal(ok, true);
    assert.deepEqual(received, { jitless: true });

    // Apply directly to the package's real Zod instance
    assert.equal(zodJitlessMod.configureZodJitless(zodMod.z), true);
    assert.equal(zodMod.z.config().jitless, true);

    // Negative controls: unsupported or throwing config must not throw
    assert.equal(zodJitlessMod.configureZodJitless({}), false);
    assert.equal(
      zodJitlessMod.configureZodJitless({
        config() {
          throw new Error("config unsupported");
        },
      }),
      false,
    );
  });
});

describe("exportSpec", () => {
  it("builds all 84 full, 38 compact, and 21 micro components matching research/openui_spec.json", () => {
    const generated = exportSpecMod.default();
    const committed = JSON.parse(
      readFileSync(path.join(repoRoot, "research", "openui_spec.json"), "utf8"),
    );

    assert.equal(Object.keys(generated.components).length, 84);
    assert.equal(generated.compact_components.length, 38);
    assert.equal(generated.micro_components.length, 21);

    assert.equal(Object.keys(committed.components).length, 84);
    assert.equal(committed.compact_components.length, 38);
    assert.equal(committed.micro_components.length, 21);

    assert.deepEqual(
      Object.keys(generated.components).sort(),
      Object.keys(committed.components).sort(),
    );
    assert.deepEqual(generated.compact_components, committed.compact_components);
    assert.deepEqual(generated.micro_components, committed.micro_components);

    for (const name of generated.compact_components) {
      assert.ok(generated.components[name], `Compact component ${name} missing from full spec`);
    }
    for (const name of generated.micro_components) {
      assert.ok(generated.components[name], `Micro component ${name} missing from full spec`);
    }
  });

  it("throws an explicit error when buildSubsetPrompt receives an unknown component name", () => {
    const fullSpec = hugurLib.hugurFullLibrary.toSpec();
    assert.throws(
      () =>
        exportSpecMod.buildSubsetPrompt(
          fullSpec,
          ["Card", "NonExistentWidget", "AnotherMissingComponent"],
          [],
        ),
      /NonExistentWidget, AnotherMissingComponent/,
    );
  });
});
