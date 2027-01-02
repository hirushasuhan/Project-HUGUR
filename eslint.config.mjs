import { createRequire } from "node:module";

const requireFromToolchain = createRequire(
  new URL("./tools/eslint/package.json", import.meta.url)
);
const js = requireFromToolchain("@eslint/js");
const globals = requireFromToolchain("globals");
const tseslint = requireFromToolchain("typescript-eslint");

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
    files: ["desktop/ui/modules/**/*.js"],
    ignores: ["desktop/ui/modules/compat/globals.js"],
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector:
            "AssignmentExpression[left.type='MemberExpression'][left.object.type='Identifier'][left.object.name=/^(window|globalThis)$/]",
          message:
            "Direct window.* or globalThis.* property assignments are banned in desktop/ui/modules/. Use explicit ES exports or compat/globals.js.",
        },
      ],
    },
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
      "research/tests/**/*.mjs",
      "desktop/openui_bundle/scripts/**/*.mjs",
      "desktop/openui_bundle/tests/**/*.mjs",
      "desktop/rich_bundle/scripts/**/*.mjs",
      "desktop/rich_bundle/tests/**/*.mjs",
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
        ...globals.worker,
      },
    },
    rules: STRICT_JS_RULES,
  },
  {
    files: ["tests/**/*.js", "tests/**/*.cjs", "tools/**/*.js", "tools/**/*.cjs"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "commonjs",
      globals: {
        ...globals.node,
      },
    },
    rules: STRICT_JS_RULES,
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
      ...STRICT_JS_RULES,
      // TypeScript's `tsc --noEmit` enforces undefined symbol and type checks for .ts/.tsx.
      "no-undef": "off",
      "no-redeclare": "off",
      "@typescript-eslint/no-redeclare": "error",
      "no-unused-vars": "off",
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
      "no-shadow": "off",
      "@typescript-eslint/no-shadow": "error",
    },
  },
];
