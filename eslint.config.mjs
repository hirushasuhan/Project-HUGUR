import { createRequire } from "node:module";

const requireFromToolchain = createRequire(
  new URL("./tools/eslint/package.json", import.meta.url)
);
const js = requireFromToolchain("@eslint/js");
const globals = requireFromToolchain("globals");

// Strict first-party JavaScript rules: full @eslint/js recommended set plus no-shadow.
const STRICT_JS_RULES = {
  ...js.configs.recommended.rules,
  "no-unused-vars": "error",
  "no-shadow": "error",
};

// Shared first-party globals exported by classic <script> helpers loaded before modules/main.js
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
      "**/node_modules/**",
      "desktop/ui/assets/vendor/**",
      "desktop/ui/assets/openui/**",
      "tools/eslint/**",
      "tools/stylelint/**",
      "tools/axe/**",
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
    rules: STRICT_JS_RULES,
  },
  {
    files: ["desktop/ui/modules/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.browser,
        ...SHARED_FIRST_PARTY_GLOBALS,
      },
    },
    rules: STRICT_JS_RULES,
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
    rules: STRICT_JS_RULES,
  },
  {
    files: [
      "tests/**/*.mjs",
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
    rules: STRICT_JS_RULES,
  },
  {
    files: ["desktop/rich_bundle/src/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      globals: {
        ...globals.browser,
      },
    },
    rules: STRICT_JS_RULES,
  },
  {
    files: ["tools/**/*.js", "tools/**/*.cjs"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "commonjs",
      globals: {
        ...globals.node,
      },
    },
    rules: STRICT_JS_RULES,
  },
];
