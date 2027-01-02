"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const repoRoot = path.resolve(__dirname, "..", "..");
const markdownCoreSrc = fs.readFileSync(
  path.join(repoRoot, "desktop", "ui", "markdown_core.js"),
  "utf8"
);
const pythonRunnerSrc = fs.readFileSync(
  path.join(repoRoot, "desktop", "ui", "modules", "chat", "python_runner.js"),
  "utf8"
);

function loadMarkdownCore() {
  const ctx = {
    window: {},
    self: null,
    console,
    setTimeout,
    clearTimeout,
  };
  ctx.self = ctx.window;
  ctx.globalThis = ctx;
  vm.runInNewContext(markdownCoreSrc, ctx, { filename: "markdown_core.js" });
  return ctx.window.HugurMarkdownCore;
}

const tests = [
  {
    name: "markdown_core renders Run button on closed python and py code blocks",
    run() {
      const core = loadMarkdownCore();
      assert.equal(core._isRunnablePythonCodeBlock("python"), true);
      assert.equal(core._isRunnablePythonCodeBlock("PY"), true);
      assert.equal(core._isRunnablePythonCodeBlock("javascript"), false);

      const pyHtml = core._buildCodeBlockHtml("python", "print(42)", true);
      assert.match(pyHtml, /data-runnable="true"/);
      assert.match(pyHtml, /data-run-lang="python"/);
      assert.match(pyHtml, /class="btn-run-code"/);
      assert.match(pyHtml, /data-action="run-code-block"/);
      assert.match(pyHtml, /aria-label="Run Python code block"/);
      assert.match(pyHtml, /class="btn-copy-code"/);

      const shortPyHtml = core._buildCodeBlockHtml("py", "1 + 1", true);
      assert.match(shortPyHtml, /class="btn-run-code"/);
    },
  },
  {
    name: "markdown_core omits Run button on unclosed or non-Python blocks",
    run() {
      const core = loadMarkdownCore();
      const unclosedPy = core._buildCodeBlockHtml("python", "print(1)", false);
      assert.doesNotMatch(unclosedPy, /btn-run-code/);

      const jsHtml = core._buildCodeBlockHtml("javascript", "console.log(1)", true);
      assert.doesNotMatch(jsHtml, /btn-run-code/);

      const htmlBlock = core._buildCodeBlockHtml("html", "<h1>Hi</h1>", true);
      assert.match(htmlBlock, /btn-preview-code/);
      assert.doesNotMatch(htmlBlock, /btn-run-code/);
    },
  },
  {
    name: "python_runner renders textContent safely and validates PNG data URLs",
    run() {
      // Static security invariants on python_runner.js (no innerHTML injection, strict PNG validation)
      assert.doesNotMatch(pythonRunnerSrc, /\.innerHTML\s*=/);
      assert.match(pythonRunnerSrc, /_VALID_PNG_B64_RE/);
      assert.match(pythonRunnerSrc, /img\.mime === "image\/png"/);
      assert.match(pythonRunnerSrc, /\/api\/chat\/execute-python/);
      assert.match(pythonRunnerSrc, /\/api\/chat\/execute-python\/stop/);
      assert.match(pythonRunnerSrc, /OS Sandbox Unavailable \(Fail-Closed\)/);
      assert.match(pythonRunnerSrc, /data-action", "rerun-code-block"/);
      assert.match(pythonRunnerSrc, /data-action", "clear-code-output"/);
    },
  },
];

const caseArgIdx = process.argv.indexOf("--case");
const selectedCase = caseArgIdx !== -1 ? process.argv[caseArgIdx + 1] : null;

let passed = 0;
for (const t of tests) {
  if (selectedCase && t.name !== selectedCase) continue;
  t.run();
  passed += 1;
  console.log(`PASS: ${t.name}`);
}
if (passed === 0) {
  console.error(`No matching test case for: ${selectedCase}`);
  process.exit(1);
}
console.log(`PASS (${passed}/${tests.length})`);
