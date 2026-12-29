import { createRequire } from "node:module";

const requireFromToolchain = createRequire(
  new URL("./tools/eslint/package.json", import.meta.url)
);
const js = requireFromToolchain("@eslint/js");
const globals = requireFromToolchain("globals");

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
    ignores: ["desktop/ui/markdown_worker.js"],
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
];
