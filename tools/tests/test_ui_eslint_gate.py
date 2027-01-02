"""Pinning, lockfile, CI, pre-commit, positive/negative-control, and runtime tests for the UI ESLint gate."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

ESLINT_DIR = REPO_ROOT / "tools" / "eslint"
ESLINT_CONFIG = REPO_ROOT / "eslint.config.mjs"
DESKTOP_CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "desktop-ci.yml"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
EXPECTED_FIRST_PARTY_UI_JS_COUNT = 73
EXPECTED_TOTAL_FIRST_PARTY_JS_COUNT = 110
ESLINT_ALL_TARGETS = (
    "desktop/ui",
    "tests",
    "desktop/openui_bundle",
    "desktop/rich_bundle",
)


def _resolve_eslint_bin() -> Path:
    bin_name = "eslint.cmd" if os.name == "nt" else "eslint"
    return ESLINT_DIR / "node_modules" / ".bin" / bin_name


def _extract_yaml_job_block(workflow_text: str, job_id: str) -> str | None:
    match = re.search(
        rf"(?ms)^  {re.escape(job_id)}:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)",
        workflow_text,
    )
    return match.group(1) if match else None


def _extract_pre_commit_hook_block(pre_commit_text: str, hook_id: str) -> str | None:
    match = re.search(
        rf"(?ms)^      - id:\s*{re.escape(hook_id)}\s*\n(.*?)(?=^      - id:|\Z)",
        pre_commit_text,
    )
    return match.group(1) if match else None


class TestUIEslintGate(unittest.TestCase):
    """Verify ESLint pinning, lockfile parity, CI/pre-commit wiring, and positive/negative controls."""

    def _run_eslint(
        self,
        target: Path | str,
        *,
        extra_args: list[str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        eslint_bin = _resolve_eslint_bin()
        self.assertTrue(
            eslint_bin.is_file(),
            f"Locked ESLint binary not found at {eslint_bin}; run `npm ci --prefix tools/eslint`",
        )
        cmd = [
            str(eslint_bin),
            "--config",
            str(ESLINT_CONFIG),
            "--format",
            "json",
        ]
        if extra_args:
            cmd.extend(extra_args)
        cmd.append(str(target))
        return subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_eslint_toolchain_is_exact_pinned_and_locked(self) -> None:
        pkg_path = ESLINT_DIR / "package.json"
        lock_path = ESLINT_DIR / "package-lock.json"
        self.assertTrue(pkg_path.is_file(), "Missing tools/eslint/package.json")
        self.assertTrue(lock_path.is_file(), "Missing tools/eslint/package-lock.json")

        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        dev_deps = pkg.get("devDependencies", {})
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        packages = lock.get("packages", {})

        for dep_name in ("eslint", "@eslint/js", "globals", "typescript-eslint"):
            version = dev_deps.get(dep_name, "")
            self.assertRegex(
                version,
                r"^\d+\.\d+\.\d+$",
                f"{dep_name} must be pinned to an exact semver without ^/~, got {version!r}",
            )
            locked_entry = packages.get(f"node_modules/{dep_name}", {})
            self.assertEqual(
                locked_entry.get("version"),
                version,
                f"package-lock.json version for {dep_name} must match package.json",
            )

    def test_desktop_ci_eslint_steps_are_sha_pinned_and_use_lockfile(self) -> None:
        workflow_text = DESKTOP_CI_WORKFLOW.read_text(encoding="utf-8")
        job_block = _extract_yaml_job_block(
            workflow_text, "desktop-frontend-and-config"
        )
        self.assertIsNotNone(
            job_block,
            "desktop-frontend-and-config job not found in .github/workflows/desktop-ci.yml",
        )
        assert job_block is not None

        for action in (
            "actions/checkout",
            "actions/setup-node",
            "actions/setup-python",
        ):
            self.assertRegex(
                job_block,
                rf"uses:\s+{re.escape(action)}@[0-9a-f]{{40}}\b",
                f"{action} in desktop-frontend-and-config must be pinned to a full 40-char commit SHA",
            )
        self.assertNotIn(
            "npx --yes",
            job_block,
            "desktop-frontend-and-config must not invoke floating npx --yes packages",
        )
        self.assertIn(
            "npm ci --prefix tools/eslint",
            job_block,
            "desktop-frontend-and-config must install ESLint from the committed lockfile via npm ci",
        )
        self.assertIn(
            "tools/eslint/package-lock.json",
            job_block,
            "desktop-frontend-and-config must include tools/eslint/package-lock.json in cache-dependency-path",
        )
        self.assertIn(
            "./tools/eslint/node_modules/.bin/eslint desktop/ui "
            "desktop/openui_bundle/src desktop/openui_bundle/scripts "
            "desktop/rich_bundle/src desktop/rich_bundle/scripts",
            job_block,
            "desktop-frontend-and-config must run the locked ESLint binary on desktop/ui and both bundle packages",
        )
        self.assertIn(
            "npm run typecheck",
            job_block,
            "desktop-frontend-and-config must run npm run typecheck for desktop/openui_bundle",
        )
        self.assertGreaterEqual(
            job_block.count("run: npm test"),
            2,
            "desktop-frontend-and-config must run npm test for both openui_bundle and rich_bundle",
        )
        self.assertIn(
            "python tools/ci_gate_runner.py tools-suite --profile ui-eslint",
            job_block,
            "desktop-frontend-and-config must run ui-eslint gate tests enforcing --max-warnings 0 across all first-party JS targets",
        )

    def test_pre_commit_ui_eslint_hook_contract_and_fail_closed_negative_control(
        self,
    ) -> None:
        pre_commit_text = PRE_COMMIT_CONFIG.read_text(encoding="utf-8")
        hook_block = _extract_pre_commit_hook_block(pre_commit_text, "ui-eslint")
        self.assertIsNotNone(
            hook_block, "ui-eslint hook missing from .pre-commit-config.yaml"
        )
        assert hook_block is not None

        self.assertIn("language: system", hook_block)
        self.assertIn("pass_filenames: false", hook_block)
        self.assertNotIn("npx --yes", hook_block)
        self.assertIn(
            "tools/eslint/node_modules/eslint/bin/eslint.js",
            hook_block,
        )
        self.assertIn("npm ci --prefix tools/eslint", hook_block)
        self.assertIn("'--max-warnings', '0'", hook_block)
        self.assertIn(
            r"files: ^(desktop/ui/.*\.js|tests/.*\.(js|mjs|cjs)|tools/.*\.(js|cjs)|desktop/(openui|rich)_bundle/.*\.(js|mjs|tsx?)|eslint\.config\.mjs|tools/eslint/package(-lock)?\.json)$",
            hook_block,
        )

        for bundle_hook_id, expected_dir, expected_hint in (
            (
                "openui-bundle-typecheck-and-test",
                "desktop/openui_bundle",
                "npm ci --prefix desktop/openui_bundle",
            ),
            (
                "rich-bundle-test",
                "desktop/rich_bundle",
                "npm ci --prefix desktop/rich_bundle",
            ),
        ):
            bundle_hook = _extract_pre_commit_hook_block(
                pre_commit_text, bundle_hook_id
            )
            self.assertIsNotNone(
                bundle_hook,
                f"{bundle_hook_id} hook missing from .pre-commit-config.yaml",
            )
            assert bundle_hook is not None
            self.assertIn("language: system", bundle_hook)
            self.assertIn("pass_filenames: false", bundle_hook)
            self.assertIn(f"files: ^{expected_dir}/", bundle_hook)
            self.assertIn(expected_hint, bundle_hook)

            bundle_entry_match = re.search(
                r"^\s+entry:\s*(.+)$", bundle_hook, flags=re.MULTILINE
            )
            self.assertIsNotNone(
                bundle_entry_match, f"{bundle_hook_id} hook missing entry:"
            )
            assert bundle_entry_match is not None
            bundle_argv = shlex.split(bundle_entry_match.group(1).strip())
            if bundle_argv and bundle_argv[0] == "python":
                bundle_argv[0] = sys.executable
            with tempfile.TemporaryDirectory(prefix="bundle-missing-nm-") as tmp_dir:
                proc = subprocess.run(
                    bundle_argv,
                    cwd=tmp_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"{bundle_hook_id} must fail closed when node_modules is missing",
                )
                self.assertIn(
                    expected_hint,
                    f"{proc.stdout}\n{proc.stderr}",
                )

        # Negative control: running the entry command when tools/eslint/node_modules is missing
        # must fail closed with an actionable `npm ci --prefix tools/eslint` install hint.
        entry_match = re.search(r"^\s+entry:\s*(.+)$", hook_block, flags=re.MULTILINE)
        self.assertIsNotNone(entry_match, "ui-eslint hook missing entry:")
        assert entry_match is not None
        entry_argv = shlex.split(entry_match.group(1).strip())
        if entry_argv and entry_argv[0] == "python":
            entry_argv[0] = sys.executable

        with tempfile.TemporaryDirectory(prefix="eslint-missing-nm-") as tmp_dir:
            proc = subprocess.run(
                entry_argv,
                cwd=tmp_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertNotEqual(
                proc.returncode,
                0,
                "ui-eslint hook must fail closed when tools/eslint/node_modules is missing",
            )
            combined = f"{proc.stdout}\n{proc.stderr}"
            self.assertIn(
                "npm ci --prefix tools/eslint",
                combined,
                f"ui-eslint failure must include install hint; got: {combined!r}",
            )

    def test_detect_desktop_ci_changes_registers_eslint_gate_paths(self) -> None:
        from tools.detect_desktop_ci_changes import evaluate_changed_files

        for path in (
            "desktop/ui/app.js",
            "eslint.config.mjs",
            "tools/eslint/package.json",
            "tools/eslint/package-lock.json",
            "tools/tests/test_ui_eslint_gate.py",
        ):
            result = evaluate_changed_files([path], repo_root=REPO_ROOT)
            self.assertTrue(
                result.desktop,
                f"Modifying {path!r} must trigger Desktop CI (reason={result.reason!r})",
            )

    def test_zero_compat_global_scraping_and_minimal_legacy_bridge(self) -> None:
        config_text = ESLINT_CONFIG.read_text(encoding="utf-8")
        self.assertNotIn(
            "collectCompatModuleGlobals",
            config_text,
            "eslint.config.mjs must not scrape compat globals",
        )
        self.assertIn("js.configs.recommended.rules", config_text)
        self.assertIn('"no-unused-vars": "error"', config_text)
        self.assertIn('"no-shadow": "error"', config_text)

        modules_dir = REPO_ROOT / "desktop" / "ui" / "modules"
        for mod_path in sorted(modules_dir.rglob("*.js")):
            rel = mod_path.relative_to(modules_dir).as_posix()
            if rel in ("main.js", "compat/globals.js"):
                continue
            src = mod_path.read_text(encoding="utf-8")
            self.assertNotIn(
                "defineGlobalState(",
                src,
                f"Feature module {rel} must not call defineGlobalState()",
            )
            self.assertNotIn(
                "registerCompatGlobals(",
                src,
                f"Feature module {rel} must not call registerCompatGlobals()",
            )

        compat_src = (modules_dir / "compat" / "globals.js").read_text(encoding="utf-8")
        self.assertNotIn("defineGlobalState", compat_src)
        allowlist_match = re.search(
            r"LEGACY_SCRIPT_GLOBALS\s*=\s*Object\.freeze\(\s*\[([\s\S]*?)\]\s*\)",
            compat_src,
        )
        self.assertIsNotNone(
            allowlist_match, "compat/globals.js must export LEGACY_SCRIPT_GLOBALS"
        )
        assert allowlist_match is not None
        symbols = re.findall(r'"([A-Za-z_$][A-Za-z0-9_$]*)"', allowlist_match.group(1))
        self.assertGreater(len(symbols), 0)
        self.assertLessEqual(
            len(symbols),
            23,
            f"compat/globals.js must register at most 23 legacy-script symbols, got {len(symbols)}",
        )

    def test_positive_control_lints_all_14_first_party_ui_files_cleanly(self) -> None:
        eslint_bin = _resolve_eslint_bin()
        self.assertTrue(eslint_bin.is_file())
        proc = subprocess.run(
            [
                str(eslint_bin),
                "--config",
                str(ESLINT_CONFIG),
                "--max-warnings",
                "0",
                "--format",
                "json",
                *ESLINT_ALL_TARGETS,
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"ESLint with --max-warnings 0 on all first-party targets must exit 0, got {proc.returncode}: "
            f"stdout={proc.stdout[:1000]!r} stderr={proc.stderr!r}",
        )
        payload = json.loads(proc.stdout)
        linted_rel_paths = sorted(
            Path(entry["filePath"]).resolve().relative_to(REPO_ROOT).as_posix()
            for entry in payload
        )
        ui_rel_paths = [p for p in linted_rel_paths if p.startswith("desktop/ui/")]
        self.assertEqual(
            len(ui_rel_paths),
            EXPECTED_FIRST_PARTY_UI_JS_COUNT,
            f"Expected {EXPECTED_FIRST_PARTY_UI_JS_COUNT} first-party JS files in desktop/ui/, "
            f"got {len(ui_rel_paths)}: {ui_rel_paths}",
        )
        self.assertEqual(
            len(linted_rel_paths),
            EXPECTED_TOTAL_FIRST_PARTY_JS_COUNT,
            f"Expected {EXPECTED_TOTAL_FIRST_PARTY_JS_COUNT} total first-party JS/MJS/CJS files, "
            f"got {len(linted_rel_paths)}: {linted_rel_paths}",
        )
        self.assertIn("desktop/ui/assets/artifact_preview_host.js", linted_rel_paths)
        self.assertIn("desktop/ui/markdown_worker.js", linted_rel_paths)
        self.assertIn("tests/_ui_module_loader.mjs", linted_rel_paths)
        self.assertIn("tests/_ui_module_loader.cjs", linted_rel_paths)
        self.assertIn("desktop/openui_bundle/scripts/build.mjs", linted_rel_paths)
        self.assertIn("desktop/rich_bundle/scripts/build.mjs", linted_rel_paths)
        for rel in linted_rel_paths:
            self.assertFalse(
                rel.startswith("desktop/ui/assets/vendor/"),
                f"Vendor file must be excluded from ESLint: {rel}",
            )
            self.assertFalse(
                rel.startswith("desktop/ui/assets/openui/"),
                f"Generated openui file must be excluded from ESLint: {rel}",
            )
        error_count = sum(entry.get("errorCount", 0) for entry in payload)
        warning_count = sum(entry.get("warningCount", 0) for entry in payload)
        self.assertEqual(
            error_count, 0, "Expected 0 ESLint errors across all first-party targets"
        )
        self.assertEqual(
            warning_count,
            0,
            "Expected 0 ESLint warnings across all first-party targets",
        )

        # Clean temporary fixture under desktop/ui/ must also pass.
        with tempfile.TemporaryDirectory(
            prefix="eslint-pos-", dir=str(REPO_ROOT / "desktop" / "ui")
        ) as tmp_dir:
            valid_fixture = Path(tmp_dir) / "valid_ui_fixture.js"
            valid_fixture.write_text(
                "function greetUser(name) {\n"
                "  const el = document.getElementById('greeting');\n"
                "  if (el) el.textContent = String(name || '');\n"
                "}\n"
                "window.greetUser = greetUser;\n",
                encoding="utf-8",
            )
            proc_valid = self._run_eslint(valid_fixture)
            self.assertEqual(
                proc_valid.returncode,
                0,
                f"Valid UI JS fixture must pass ESLint: {proc_valid.stdout} {proc_valid.stderr}",
            )

    def test_negative_controls_fail_on_undeclared_variables_and_blocking_rules(
        self,
    ) -> None:
        fixtures = [
            (
                "undeclared-var",
                "function broken() { return undeclaredSymbol + 1; }\nbroken();\n",
                "no-undef",
            ),
            (
                "duplicate-keys",
                "const cfg = { a: 1, a: 2 };\nwindow.__cfg = cfg;\n",
                "no-dupe-keys",
            ),
            (
                "unreachable-code",
                "function dead() { return 1; const x = 2; return x; }\ndead();\n",
                "no-unreachable",
            ),
            (
                "const-assign",
                "const k = 1; k = 2; window.__k = k;\n",
                "no-const-assign",
            ),
            (
                "redeclare-var",
                "var dup = 1; var dup = 2; window.__dup = dup;\n",
                "no-redeclare",
            ),
            (
                "use-isnan",
                "function isBad(v) { return v === NaN; }\nwindow.__isBad = isBad;\n",
                "use-isnan",
            ),
            (
                "valid-typeof",
                "function badType(v) { return typeof v === 'strng'; }\nwindow.__badType = badType;\n",
                "valid-typeof",
            ),
            (
                "func-assign",
                "function fn() {} fn = 123;\n",
                "no-func-assign",
            ),
        ]

        with tempfile.TemporaryDirectory(
            prefix="eslint-neg-", dir=str(REPO_ROOT / "desktop" / "ui")
        ) as tmp_dir:
            for name, js_body, expected_rule in fixtures:
                fixture_path = Path(tmp_dir) / f"{name}.js"
                fixture_path.write_text(js_body, encoding="utf-8")
                proc = self._run_eslint(fixture_path)
                self.assertEqual(
                    proc.returncode,
                    1,
                    f"Expected ESLint to fail (exit 1) for {name}, got {proc.returncode}: "
                    f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
                )
                payload = json.loads(proc.stdout)
                reported_error_rules = {
                    msg["ruleId"]
                    for entry in payload
                    for msg in entry.get("messages", [])
                    if msg.get("severity") == 2
                }
                self.assertIn(
                    expected_rule,
                    reported_error_rules,
                    f"Expected blocking error {expected_rule!r} for {name}, got {reported_error_rules}",
                )

    def test_positive_and_negative_controls_for_bundle_eslint_targets(self) -> None:
        bundle_targets = (
            REPO_ROOT / "desktop" / "openui_bundle" / "src",
            REPO_ROOT / "desktop" / "openui_bundle" / "scripts",
            REPO_ROOT / "desktop" / "rich_bundle" / "src",
            REPO_ROOT / "desktop" / "rich_bundle" / "scripts",
        )
        for target in bundle_targets:
            proc = self._run_eslint(target)
            self.assertEqual(
                proc.returncode,
                0,
                f"ESLint on {target.relative_to(REPO_ROOT).as_posix()} must exit 0, "
                f"got {proc.returncode}: stdout={proc.stdout[:1000]!r} stderr={proc.stderr!r}",
            )
            payload = json.loads(proc.stdout)
            self.assertGreater(
                len(payload),
                0,
                f"Expected ESLint to lint at least one file under {target}",
            )
            error_count = sum(entry.get("errorCount", 0) for entry in payload)
            self.assertEqual(
                error_count,
                0,
                f"Expected 0 ESLint errors under {target.relative_to(REPO_ROOT).as_posix()}",
            )

        bundle_negatives = (
            (
                REPO_ROOT / "desktop" / "openui_bundle" / "src",
                "bad_openui_fixture.ts",
                "export function dead(): number { return 1; const x = 2; return x; }\n",
                "no-unreachable",
            ),
            (
                REPO_ROOT / "desktop" / "openui_bundle" / "scripts",
                "bad_openui_script.mjs",
                "export function bad() { return missingBundleVar + 1; }\n",
                "no-undef",
            ),
            (
                REPO_ROOT / "desktop" / "rich_bundle" / "src",
                "bad_rich_entry.js",
                "export const cfg = { a: 1, a: 2 };\n",
                "no-dupe-keys",
            ),
            (
                REPO_ROOT / "desktop" / "rich_bundle" / "scripts",
                "bad_rich_script.mjs",
                "export function bad() { return missingRichVar + 1; }\n",
                "no-undef",
            ),
        )
        for parent_dir, filename, body, expected_rule in bundle_negatives:
            with tempfile.TemporaryDirectory(
                prefix="eslint-bundle-neg-", dir=str(parent_dir)
            ) as tmp_dir:
                fixture_path = Path(tmp_dir) / filename
                fixture_path.write_text(body, encoding="utf-8")
                proc = self._run_eslint(fixture_path)
                self.assertEqual(
                    proc.returncode,
                    1,
                    f"Expected ESLint to fail (exit 1) for {filename}, got {proc.returncode}: "
                    f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
                )
                payload = json.loads(proc.stdout)
                reported_error_rules = {
                    msg["ruleId"]
                    for entry in payload
                    for msg in entry.get("messages", [])
                    if msg.get("severity") == 2
                }
                self.assertIn(
                    expected_rule,
                    reported_error_rules,
                    f"Expected blocking error {expected_rule!r} for {filename}, got {reported_error_rules}",
                )

    def test_repaired_app_js_paths_execute_without_reference_error(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js binary not found on PATH")
        assert node_bin is not None

        script = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");

function readModularUiSources() {
  const parts = [fs.readFileSync("desktop/ui/app.js", "utf8")];
  const modulesRoot = path.join("desktop", "ui", "modules");
  if (fs.existsSync(modulesRoot)) {
    const files = [];
    const walk = (dir) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(full);
        else if (entry.isFile() && entry.name.endsWith(".js")) files.push(full);
      }
    };
    walk(modulesRoot);
    files.sort();
    for (const f of files) {
      parts.push(fs.readFileSync(f, "utf8"));
    }
  }
  return parts.join("\n");
}

const appSrc = readModularUiSources();

function extractFunction(src, fnHeader) {
  const start = src.indexOf(fnHeader);
  assert.notEqual(start, -1, `Could not find ${fnHeader}`);
  const paramOpen = src.indexOf("(", start);
  assert.notEqual(paramOpen, -1, `Could not find '(' for ${fnHeader}`);
  let parenDepth = 0;
  let paramClose = -1;
  for (let i = paramOpen; i < src.length; i++) {
    if (src[i] === "(") parenDepth++;
    else if (src[i] === ")") {
      parenDepth--;
      if (parenDepth === 0) { paramClose = i; break; }
    }
  }
  assert.notEqual(paramClose, -1, `Unbalanced parens for ${fnHeader}`);
  const braceStart = src.indexOf("{", paramClose);
  let depth = 0;
  let inSingle = false, inDouble = false, inTemplate = false, escaped = false;
  for (let i = braceStart; i < src.length; i++) {
    const ch = src[i];
    if (escaped) { escaped = false; continue; }
    if (ch === "\\") { escaped = true; continue; }
    if (!inDouble && !inTemplate && ch === "'") { inSingle = !inSingle; continue; }
    if (!inSingle && !inTemplate && ch === '"') { inDouble = !inDouble; continue; }
    if (!inSingle && !inDouble && ch === "`") { inTemplate = !inTemplate; continue; }
    if (inSingle || inDouble || inTemplate) continue;
    if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`Unbalanced braces for ${fnHeader}`);
}

async function run() {
  // 1. Verify renderMcpVerifiedRegistry secret-backed MCP install delegates cleanly without ReferenceError
  {
    const fnSrc = extractFunction(appSrc, "function renderMcpVerifiedRegistry()");
    const modalCalls = [];
    let clickHandler = null;
    const fakeBtn = {
      addEventListener(ev, fn) { if (ev === "click") clickHandler = fn; },
    };
    const fakeGrid = {
      innerHTML: "",
      appendChild() {},
    };
    const ctx = {
      mcpVerifiedCatalog: [{
        name: "github",
        title: "GitHub MCP",
        transport: "stdio",
        command: "github-mcp-server stdio",
        description: "GitHub tools",
        requires_secret_ref: true,
        secret_env_var: "GITHUB_TOKEN",
        toolsets: ["repos"],
        supports_read_only: true,
        supports_lockdown: true,
      }],
      mcpInstalledNamesSet: new Set(),
      escapeHtml: (s) => String(s || ""),
      sanitizeUrl: (s) => String(s || ""),
      _formatStarCount: (n) => String(n || 0),
      openMcpRegistrySecretModal: (item, btn) => modalCalls.push({ item, btn }),
      document: {
        getElementById(id) {
          if (id === "mcp-verified-registry-grid") return fakeGrid;
          return null;
        },
        createElement() {
          return {
            className: "",
            dataset: {},
            innerHTML: "",
            querySelector: () => fakeBtn,
          };
        },
      },
    };
    vm.runInNewContext(fnSrc + "\nrenderMcpVerifiedRegistry();", ctx);
    assert.equal(typeof clickHandler, "function");
    await clickHandler();
    assert.equal(modalCalls.length, 1);
    assert.equal(modalCalls[0].item.name, "github");
    assert.equal(modalCalls[0].btn, fakeBtn);
  }

  // 2. Verify btn-change-model-path uses #model-storage-path-display without ReferenceError
  {
    const marker = 'const btnChangePath = document.getElementById("btn-change-model-path");';
    const start = appSrc.indexOf(marker);
    assert.notEqual(start, -1, "Could not find btn-change-model-path handler");
    const end = appSrc.indexOf("loadModelStoragePath();", start);
    assert.notEqual(end, -1);
    const snippet = appSrc.slice(start, end);
    assert.ok(snippet.includes('document.getElementById("model-storage-path-display")'));
    assert.ok(!snippet.includes("modelStoragePathValue"));
  }

  // 3. Verify executeMemoryOptimization + openMemoryOptimizerModal + closeMemoryOptimizerModal run cleanly
  {
    const execSrc = extractFunction(appSrc, "async function executeMemoryOptimization(");
    const openSrc = extractFunction(appSrc, "function openMemoryOptimizerModal(");
    const closeSrc = extractFunction(appSrc, "function closeMemoryOptimizerModal(");
    const calls = [];
    const legacyModal = {
      classes: new Set(),
      attrs: {},
      classList: { add(c) { legacyModal.classes.add(c); } },
      setAttribute(k, v) { legacyModal.attrs[k] = v; },
    };
    const ctx = {
      API_BASE: "http://127.0.0.1:8765",
      _latestMemoryStatus: null,
      hwFitCache: {},
      fetch: async () => ({
        ok: true,
        json: async () => ({ success: true, freed_mb: 512, avail_ram_mb: 8192 }),
      }),
      updateUnifiedHeaderTrigger: () => calls.push("header"),
      renderUnifiedMemoryPane: () => calls.push("pane"),
      refreshMemoryOptimizerPill: async () => calls.push("pill"),
      refreshHardwareFitCache: async () => calls.push("hwfit"),
      showToast: (msg) => calls.push(`toast:${msg}`),
      runSharedMemoryOptimization: async (opts) => {
        calls.push(`shared:${opts.idleLabel}`);
        return { success: true };
      },
      document: {
        getElementById(id) {
          if (id === "memory-optimizer-modal") return legacyModal;
          return null;
        },
      },
    };
    ctx.uiState = ctx;
    vm.runInNewContext(
      `${execSrc}\n${openSrc}\n${closeSrc}\nthis.__out = { executeMemoryOptimization, openMemoryOptimizerModal, closeMemoryOptimizerModal };`,
      ctx
    );
    const res = await ctx.__out.executeMemoryOptimization({ stopAllEngines: true });
    assert.equal(res.freed_mb, 512);
    assert.deepEqual(calls.slice(0, 4), ["header", "pane", "pill", "hwfit"]);
    await ctx.__out.openMemoryOptimizerModal({ idleLabel: "Optimize RAM / VRAM" });
    assert.ok(calls.includes("shared:Optimize RAM / VRAM"));
    ctx.__out.closeMemoryOptimizerModal();
    assert.equal(legacyModal.classes.has("hidden"), true);
    assert.equal(legacyModal.attrs["aria-hidden"], "true");
  }

  // 4. Verify setChatHistoryCollapsed is top-level and callable from focusSidebarChatSearch
  {
    const collapseSrc = extractFunction(appSrc, "function setChatHistoryCollapsed(");
    const focusSrc = extractFunction(appSrc, "function focusSidebarChatSearch(");
    const sidebar = {
      collapsed: true,
      inert: true,
      attrs: {},
      contains: () => false,
      classList: {
        contains: (c) => c === "collapsed" && sidebar.collapsed,
        toggle: (c, force) => { if (c === "collapsed") sidebar.collapsed = Boolean(force); },
        remove: (c) => { if (c === "collapsed") sidebar.collapsed = false; },
      },
      setAttribute(k, v) { sidebar.attrs[k] = v; },
    };
    const toggleBtn = { attrs: {}, setAttribute(k, v) { toggleBtn.attrs[k] = v; } };
    let focused = false;
    const searchInput = { focus() { focused = true; }, select() {} };
    const ctx = {
      chatHistorySidebar: sidebar,
      btnToggleChatHistory: toggleBtn,
      localStorage: { setItem() {} },
      document: {
        activeElement: null,
        getElementById(id) {
          if (id === "chat-history-sidebar") return sidebar;
          if (id === "chat-history-search") return searchInput;
          return null;
        },
      },
    };
    vm.runInNewContext(
      `${collapseSrc}\n${focusSrc}\nthis.__focused = focusSidebarChatSearch();`,
      ctx
    );
    assert.equal(ctx.__focused, true);
    assert.equal(sidebar.collapsed, false);
    assert.equal(toggleBtn.attrs["aria-expanded"], "true");
    assert.equal(focused, true);
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-"],
            cwd=str(REPO_ROOT),
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Runtime verification of repaired app.js paths failed: "
            f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )

    def test_modules_global_mutation_ban_and_compat_globals_exemption(self) -> None:
        eslint_bin = _resolve_eslint_bin()
        self.assertTrue(eslint_bin.is_file())

        def _lint_stdin(filename: str, code: str) -> tuple[int, list[dict]]:
            proc = subprocess.run(
                [
                    str(eslint_bin),
                    "--config",
                    str(ESLINT_CONFIG),
                    "--format",
                    "json",
                    "--stdin",
                    "--stdin-filename",
                    filename,
                ],
                cwd=str(REPO_ROOT),
                input=code,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            results = json.loads(proc.stdout)
            messages = results[0].get("messages", []) if results else []
            return proc.returncode, messages

        rc_win, msgs_win = _lint_stdin(
            "desktop/ui/modules/state/store.js",
            "window.__leakedGlobal = 1;\n",
        )
        self.assertNotEqual(
            rc_win, 0, "window.* assignment must fail ESLint in modules/"
        )
        self.assertTrue(
            any(m.get("ruleId") == "no-restricted-syntax" for m in msgs_win),
            f"Expected no-restricted-syntax error for window.* assignment, got: {msgs_win}",
        )

        rc_gt, msgs_gt = _lint_stdin(
            "desktop/ui/modules/client/bridge.js",
            "globalThis.__leakedGlobal = 2;\n",
        )
        self.assertNotEqual(
            rc_gt, 0, "globalThis.* assignment must fail ESLint in modules/"
        )
        self.assertTrue(
            any(m.get("ruleId") == "no-restricted-syntax" for m in msgs_gt),
            f"Expected no-restricted-syntax error for globalThis.* assignment, got: {msgs_gt}",
        )

        rc_compat, msgs_compat = _lint_stdin(
            "desktop/ui/modules/compat/globals.js",
            "window.__legacyBridge = 1;\nglobalThis.__legacyBridge2 = 2;\n",
        )
        self.assertEqual(
            rc_compat,
            0,
            f"compat/globals.js must remain exempted from global-mutation ban, got: {msgs_compat}",
        )

    def test_max_lines_ratchet_positive_and_negative_controls(self) -> None:
        eslint_bin = _resolve_eslint_bin()
        self.assertTrue(eslint_bin.is_file())

        def _lint_stdin(filename: str, code: str) -> tuple[int, list[dict]]:
            proc = subprocess.run(
                [
                    str(eslint_bin),
                    "--config",
                    str(ESLINT_CONFIG),
                    "--format",
                    "json",
                    "--stdin",
                    "--stdin-filename",
                    filename,
                ],
                cwd=str(REPO_ROOT),
                input=code,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            results = json.loads(proc.stdout)
            messages = results[0].get("messages", []) if results else []
            return proc.returncode, messages

        # Positive control: a 1,500-line module under desktop/ui/modules/ passes.
        ok_body = "export const ok = 1;\n" + ("// ok\n" * 1499)
        rc_ok, msgs_ok = _lint_stdin("desktop/ui/modules/ui/max_lines_ok.js", ok_body)
        self.assertEqual(
            rc_ok,
            0,
            f"1,500-line module must pass default max-lines cap, got: {msgs_ok}",
        )

        # Negative control: a 1,501-line module under desktop/ui/modules/ fails with max-lines.
        too_long_body = "export const ok = 1;\n" + ("// over\n" * 1500)
        rc_bad, msgs_bad = _lint_stdin(
            "desktop/ui/modules/ui/max_lines_over.js", too_long_body
        )
        self.assertEqual(
            rc_bad,
            1,
            f"1,501-line module must fail default max-lines cap, got rc={rc_bad}: {msgs_bad}",
        )
        self.assertTrue(
            any(
                m.get("ruleId") == "max-lines" and m.get("severity") == 2
                for m in msgs_bad
            ),
            f"Expected blocking max-lines error for 1,501-line module, got: {msgs_bad}",
        )

        # Negative control: growing a ratcheted legacy file by 1 line fails max-lines.
        legacy_over = "export const ok = 1;\n" + ("// legacy\n" * 1610)
        rc_legacy, msgs_legacy = _lint_stdin(
            "desktop/ui/modules/models/header_memory.js", legacy_over
        )
        self.assertEqual(
            rc_legacy,
            1,
            f"Growing ratcheted legacy module past its cap must fail, got rc={rc_legacy}: {msgs_legacy}",
        )
        self.assertTrue(
            any(
                m.get("ruleId") == "max-lines" and m.get("severity") == 2
                for m in msgs_legacy
            ),
            f"Expected blocking max-lines error on legacy ratchet overflow, got: {msgs_legacy}",
        )

        # None of the six decomposed monoliths may have a legacy max-lines override.
        config_text = ESLINT_CONFIG.read_text(encoding="utf-8")
        for decomposed in (
            "desktop/ui/modules/security/trust_drawer.js",
            "desktop/ui/modules/office/virtual_office.js",
            "desktop/ui/modules/chat/folders.js",
            "desktop/ui/modules/models/hardware_fit.js",
            "desktop/ui/modules/chat/bulk_select.js",
            "desktop/ui/modules/chat/archiving.js",
        ):
            self.assertNotIn(
                decomposed,
                config_text,
                f"Decomposed module {decomposed} must not carry a legacy max-lines override",
            )


if __name__ == "__main__":
    unittest.main()
