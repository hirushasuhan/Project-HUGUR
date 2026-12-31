import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const requireFromToolchain = createRequire(
  new URL("./tools/eslint/package.json", import.meta.url)
);
const js = requireFromToolchain("@eslint/js");
const globals = requireFromToolchain("globals");
const tseslint = requireFromToolchain("typescript-eslint");

// Discover symbols registered on globalThis via registerCompatGlobals / defineGlobalState
// across desktop/ui/modules/**/*.js so ESLint enforces no-undef on genuine ReferenceErrors
// while recognizing cross-module compat bridge bindings.
function collectCompatModuleGlobals() {
  const modulesDir = path.join(__dirname, "desktop", "ui", "modules");
  const result = {};
  if (!fs.existsSync(modulesDir)) return result;

  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const fullPath = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(fullPath);
      } else if (entry.isFile() && entry.name.endsWith(".js")) {
        const src = fs.readFileSync(fullPath, "utf8");
        for (const match of src.matchAll(
          /registerCompatGlobals\s*\(\s*\{([\s\S]*?)\}\s*(?:,|\))/g
        )) {
          const body = match[1];
          for (const rawItem of body.split(",")) {
            const key = rawItem.split(":")[0].trim();
            if (/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(key) && !(key in result)) {
              result[key] = "readonly";
            }
          }
        }
        for (const match of src.matchAll(
          /defineGlobalState\s*\(\s*["']([A-Za-z_$][A-Za-z0-9_$]*)["']/g
        )) {
          result[match[1]] = "writable";
        }
      }
    }
  };
  walk(modulesDir);
  return result;
}

const COMPAT_MODULE_GLOBALS = collectCompatModuleGlobals();

// Phased desktop UI JavaScript rules:
// - Blocking errors prevent confirmed runtime crashes (ReferenceError, syntax/logic faults).
// - Debt rules (no-unused-vars, no-shadow) are tracked as non-blocking warnings initially.
const PHASED_UI_RULES = {
  ...Object.fromEntries(
    Object.keys(js.configs.recommended.rules).map((rule) => [rule, "off"])
  ),
  "no-undef": "error",
  "no-dupe-keys": "error",
  "no-unreachable": "error",
  "no-const-assign": "error",
  "no-redeclare": "error",
  "use-isnan": "error",
  "valid-typeof": "error",
  "no-func-assign": "error",
  "no-unused-vars": "warn",
  "no-shadow": "warn",
};

// Shared first-party globals exported by classic <script> helpers loaded before app.js
// in desktop/ui/index.html (plus CommonJS UMD guards for Node test harnesses).
const SHARED_FIRST_PARTY_GLOBALS = {
  HugurSseStream: "readonly",
  consumeSseStream: "readonly",
  createManagedPoller: "readonly",
  module: "readonly",
  require: "readonly",
};

export default [
  {
    ignores: [
      "desktop/ui/assets/vendor/**",
      "desktop/ui/assets/openui/**",
    ],
  },
  {
    files: ["desktop/ui/**/*.js"],
    ignores: [
      "desktop/ui/markdown_worker.js",
      "desktop/ui/modules/**/*.js",
    ],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: {
        ...globals.browser,
        ...SHARED_FIRST_PARTY_GLOBALS,
      },
    },
    rules: PHASED_UI_RULES,
  },
  {
    files: ["desktop/ui/modules/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.browser,
        ...SHARED_FIRST_PARTY_GLOBALS,
        ...COMPAT_MODULE_GLOBALS,
      },
    },
    rules: PHASED_UI_RULES,
  },
  {
    files: ["desktop/ui/sse_stream.js"],
    languageOptions: {
      globals: {
        getAdaptiveStreamRenderIntervalMs: "readonly",
      },
    },
  },
  {
    files: ["desktop/ui/markdown_worker.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: {
        ...globals.worker,
        module: "readonly",
      },
    },
    rules: PHASED_UI_RULES,
  },
  {
    files: ["desktop/openui_bundle/src/**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      parser: tseslint.parser,
      parserOptions: {
        ecmaFeatures: {
          jsx: true,
        },
      },
      globals: {
        ...globals.browser,
      },
    },
    plugins: {
      "@typescript-eslint": tseslint.plugin,
    },
    rules: {
      ...PHASED_UI_RULES,
      // TypeScript's `tsc --noEmit` enforces undefined symbol and type checks for .ts/.tsx.
      "no-undef": "off",
      "no-redeclare": "off",
      "@typescript-eslint/no-redeclare": "error",
      "no-unused-vars": "off",
      "@typescript-eslint/no-unused-vars": [
        "warn",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
      "no-shadow": "off",
      "@typescript-eslint/no-shadow": "warn",
    },
  },
  {
    files: [
      "desktop/openui_bundle/scripts/**/*.mjs",
      "desktop/rich_bundle/scripts/**/*.mjs",
    ],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.node,
      },
    },
    rules: PHASED_UI_RULES,
  },
  {
    files: ["desktop/rich_bundle/src/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.browser,
        ...globals.worker,
      },
    },
    rules: PHASED_UI_RULES,
  },
];
