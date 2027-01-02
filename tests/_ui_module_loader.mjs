/**
 * Helper for Node.js unit tests loading HUGUR Studio native ES modules
 * under `desktop/ui/modules/`.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(__dirname, "..");
export const UI_DIR = path.join(REPO_ROOT, "desktop", "ui");
export const MODULES_DIR = path.join(UI_DIR, "modules");

/**
 * Recursively collect all domain ES module files under desktop/ui/modules/
 * (excluding compat/globals.js and main.js).
 * @returns {string[]}
 */
export function listUiModuleFiles() {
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

/**
 * Import a native ES module under desktop/ui/modules/ directly by relative path
 * (e.g. "state/store.js" or "chat/inference_params.js").
 * @param {string} relPath
 * @returns {Promise<Record<string, unknown>>}
 */
export function importUiModule(relPath) {
  const fullPath = path.join(MODULES_DIR, relPath);
  return import(pathToFileURL(fullPath).href);
}

/**
 * Read concatenated source of all domain ES modules under desktop/ui/modules/
 * (normalizing top-level `export ` prefixes for vm-based extraction tests).
 * @returns {string}
 */
export function readAllUiModulesSource() {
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
