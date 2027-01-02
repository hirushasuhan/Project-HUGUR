"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const REPO_ROOT = path.resolve(__dirname, "..");
const UI_DIR = path.join(REPO_ROOT, "desktop", "ui");
const MODULES_DIR = path.join(UI_DIR, "modules");

function listUiModuleFiles() {
  const results = [];
  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full);
      } else if (entry.isFile() && entry.name.endsWith(".js")) {
        const rel = path.relative(MODULES_DIR, full).replace(/\\/g, "/");
        if (rel !== "main.js" && rel !== "compat/globals.js") {
          results.push(full);
        }
      }
    }
  }
  walk(MODULES_DIR);
  return results.sort();
}

function importUiModule(relPath) {
  const fullPath = path.join(MODULES_DIR, relPath);
  return import(pathToFileURL(fullPath).href);
}

function readAllUiModulesSource() {
  return listUiModuleFiles()
    .map((file) =>
      fs
        .readFileSync(file, "utf8")
        .replace(/^import\s+[\s\S]*?from\s+["'][^"']+["'];?\s*$/gm, "")
        .replace(/^export\s+\*\s+from\s+["'][^"']+["'];?\s*$/gm, "")
        .replace(/^export\s*\{[\s\S]*?\}(?:\s*from\s*["'][^"']+["'])?;?\s*$/gm, "")
        .replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, "")
    )
    .join("\n");
}

module.exports = {
  REPO_ROOT,
  UI_DIR,
  MODULES_DIR,
  listUiModuleFiles,
  importUiModule,
  readAllUiModulesSource,
};
