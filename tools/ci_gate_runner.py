#!/usr/bin/env python3
"""
Unified CI Gate Runner for Project HUGUR (PAI).

Centralizes Windows and Linux CI test gates into one stdlib-only runner with
structured pass (0) and fail (1) exit codes across fourteen gate modes:

- sandbox-probe: Verifies live OS containment boundaries (Win32 AppContainer /
  Linux Bubblewrap) and fails closed if host isolation is broken.
- sandbox-suite: Executes platform sandbox adversarial test suite
  (`tests.test_sandbox_win32` on Windows, `tests.test_sandbox_linux` on Linux)
  and requires zero skips with per-platform discovery floors from
  `tools/ci_gate_floors.json` and runtime execution parity.
- full-suite: Runs the full `research/tests` unittest discovery with per-platform
  discovery floors from `tools/ci_gate_floors.json`, runtime execution parity,
  and narrowly scoped OS-specific skip allowlists.
- differential: Runs Rust-vs-Python differential suites under both
  `PAI_USE_RUST_CORE=0` and `PAI_USE_RUST_CORE=1` with discovery floors from
  `tools/ci_gate_floors.json`, runtime execution parity, and explicit skip
  allowlists.
- browser-suite: Discovers all Playwright browser test modules directly from
  `desktop/tests/browser/` and `research/tests/`, sets
  `HUGUR_REQUIRE_BROWSER_TESTS=1`, enforces zero skips, runtime execution parity,
  and the discovery floor from `tools/ci_gate_floors.json`.
- root-unit-suite: Discovers all Python unit test modules under root `tests/`
  (excluding `tests/e2e_security/`), enforces zero skips, runtime execution
  parity, and the discovery floor from `tools/ci_gate_floors.json`.
- desktop-scripts: Discovers all Python unit test modules under
  `desktop/scripts/test_*.py`, enforces strict zero skips, runtime execution
  parity, the discovery floor from `tools/ci_gate_floors.json`, and a suite
  timeout guard.
- desktop-unit-suite: Discovers all non-browser Python unit test modules under
  `desktop/tests/` (excluding `desktop/tests/browser/`), enforces strict zero
  skips, runtime execution parity, the discovery floor from
  `tools/ci_gate_floors.json`, and a suite timeout guard.
- tools-suite: Discovers all `tools/test_*.py` suites, verifies every file is
  assigned to a CI profile (failing closed on unassigned or missing files), and
  runs the selected profile with zero-skip or allowlisted-skip enforcement.
- tools-unit-suite: Discovers `tools/test_*.py` suites (excluding dedicated-job
  packaging/OS-specific suites) plus `tests/e2e_security/test_harness_smoke.py`,
  enforces zero skips, runtime execution parity, and the discovery floor from
  `tools/ci_gate_floors.json`.
- js-suite: Discovers all Node.js `test_*.mjs` suites under `tests/` and
  `research/tests/` and all standalone `tools/test_*_js.js` scripts, runs `.mjs`
  suites via `node --test --test-reporter=tap` and standalone scripts via `node`,
  enforcing the suite floor from `tools/ci_gate_floors.json`, timeout guard, and
  zero skips.
- terminal-security-suite: Runs `test_security_and_bug_fixes` and
  `test_desktop_security` under `research/` with zero-skip enforcement.
- packaging-suite: Runs a named packaging test module under `tools/`
  (`--module`), emitting `::error` annotations and supporting `--allow-skip`.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import faulthandler
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
TESTS_DIR = RESEARCH_DIR / "tests"
ROOT_TESTS_DIR = REPO_ROOT / "tests"
DESKTOP_TESTS_DIR = REPO_ROOT / "desktop" / "tests"
DESKTOP_BROWSER_TESTS_DIR = REPO_ROOT / "desktop" / "tests" / "browser"
DESKTOP_SCRIPTS_DIR = REPO_ROOT / "desktop" / "scripts"
TOOLS_DIR = REPO_ROOT / "tools"
FLOORS_MANIFEST_PATH = TOOLS_DIR / "ci_gate_floors.json"
FLOORS_SCHEMA_VERSION = 1
FLOORED_MODES: tuple[str, ...] = (
    "sandbox-suite",
    "full-suite",
    "differential",
    "browser-suite",
    "root-unit-suite",
    "desktop-scripts",
    "desktop-unit-suite",
    "tools-unit-suite",
    "js-suite",
)
TOOLS_TESTS_DIR = TOOLS_DIR / "tests"
UI_JS_TESTS_DIR = ROOT_TESTS_DIR / "ui"


@dataclasses.dataclass(frozen=True)
class ToolsSuiteSpec:
    """Declarative CI registration for a Python test suite under tools/tests/."""

    profiles: tuple[str, ...]
    run_in_tools_unit: bool = True
    exclude_reason: str = ""


TOOLS_SUITE_PROFILE_ORDER: tuple[str, ...] = (
    "ui-stylelint",
    "ui-eslint",
    "python-lint",
    "trust-root-guard",
    "threat-model-sync",
    "codeowners-parity",
    "unsafe-isolation",
    "core-tools",
    "packaging-linux",
    "packaging-win32",
)

# Single declarative manifest for every tools/tests/test_*.py suite.
# Defines both CI profile membership and whether tools-unit-suite runs each suite.
# tools-suite fails closed if any tools/tests/test_*.py file on disk is unassigned
# or if any mapped file is missing.
TOOLS_SUITE_MANIFEST: dict[str, ToolsSuiteSpec] = {
    "test_ai_pr_bot.py": ToolsSuiteSpec(
        profiles=("trust-root-guard",),
    ),
    "test_build_payload.py": ToolsSuiteSpec(
        profiles=("packaging-linux", "packaging-win32"),
        run_in_tools_unit=False,
        exclude_reason="dedicated packaging-ci / linux-portability job",
    ),
    "test_check_codeowners_parity.py": ToolsSuiteSpec(
        profiles=("codeowners-parity",),
    ),
    "test_check_dead_css.py": ToolsSuiteSpec(
        profiles=("ui-stylelint",),
    ),
    "test_check_import_boundaries.py": ToolsSuiteSpec(
        profiles=("python-lint",),
    ),
    "test_check_js_import_boundaries.py": ToolsSuiteSpec(
        profiles=("ui-eslint",),
    ),
    "test_check_n_plus_1.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_check_pins.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_check_playwright_waits.py": ToolsSuiteSpec(
        profiles=("python-lint",),
    ),
    "test_check_ruleset_drift.py": ToolsSuiteSpec(
        profiles=("trust-root-guard",),
    ),
    "test_check_secrets.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_check_subprocess_win32.py": ToolsSuiteSpec(
        profiles=("python-lint",),
    ),
    "test_check_test_sleep_ratchet.py": ToolsSuiteSpec(
        profiles=("python-lint",),
    ),
    "test_check_threat_model_sync.py": ToolsSuiteSpec(
        profiles=("threat-model-sync",),
    ),
    "test_check_unsafe_isolation.py": ToolsSuiteSpec(
        profiles=("unsafe-isolation",),
        run_in_tools_unit=False,
        exclude_reason="dedicated rust-core / linux-portability job",
    ),
    "test_check_workflow_hygiene.py": ToolsSuiteSpec(
        profiles=("python-lint",),
    ),
    "test_ci_gate_runner_timeout.py": ToolsSuiteSpec(
        profiles=("trust-root-guard",),
    ),
    "test_ci_gate_workflow.py": ToolsSuiteSpec(
        profiles=("trust-root-guard",),
        run_in_tools_unit=False,
        exclude_reason="dedicated ci-gate workflow meta-test job",
    ),
    "test_docs_supported_exts.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_import_ecc_assets.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_installer_p5.py": ToolsSuiteSpec(
        profiles=("packaging-win32",),
        run_in_tools_unit=False,
        exclude_reason="dedicated Windows packaging-ci job",
    ),
    "test_launcher_and_zip.py": ToolsSuiteSpec(
        profiles=("packaging-win32",),
        run_in_tools_unit=False,
        exclude_reason="dedicated Windows packaging-ci job",
    ),
    "test_make_catalog_input.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_make_icons.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_mypy_ratchet.py": ToolsSuiteSpec(
        profiles=("python-lint",),
        run_in_tools_unit=False,
        exclude_reason="dedicated python-lint job (requires mypy and ruff CLIs)",
    ),
    "test_prune_agents_scope.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_release_gates.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_release_packaging.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_ruff_typing_gate.py": ToolsSuiteSpec(
        profiles=("python-lint",),
        run_in_tools_unit=False,
        exclude_reason="dedicated python-lint job (requires ruff CLI)",
    ),
    "test_rust_verifier_e2e.py": ToolsSuiteSpec(
        profiles=("packaging-linux", "packaging-win32"),
        run_in_tools_unit=False,
        exclude_reason="dedicated packaging-ci / linux-portability job",
    ),
    "test_s110_ratchet.py": ToolsSuiteSpec(
        profiles=("python-lint",),
        run_in_tools_unit=False,
        exclude_reason="dedicated python-lint job (requires ruff CLI)",
    ),
    "test_save_unit_test_evidence.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_shadow_ba_gate.py": ToolsSuiteSpec(
        profiles=("core-tools",),
        run_in_tools_unit=False,
        exclude_reason="dedicated Shadow BA & BB gate step",
    ),
    "test_sign_catalog.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_stitch_pr_review_sync.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_stitch_sync.py": ToolsSuiteSpec(
        profiles=("core-tools",),
    ),
    "test_ui_eslint_gate.py": ToolsSuiteSpec(
        profiles=("ui-eslint",),
        run_in_tools_unit=False,
        exclude_reason="dedicated desktop-ci ESLint job (requires tools/eslint/node_modules)",
    ),
    "test_ui_stylelint_gate.py": ToolsSuiteSpec(
        profiles=("ui-stylelint",),
        run_in_tools_unit=False,
        exclude_reason="dedicated ui-stylelint job (requires tools/stylelint/node_modules)",
    ),
}


def _derive_tools_suite_profiles(
    manifest: dict[str, ToolsSuiteSpec],
) -> dict[str, tuple[str, ...]]:
    grouped: dict[str, list[str]] = {p: [] for p in TOOLS_SUITE_PROFILE_ORDER}
    for suite_name in sorted(manifest):
        for profile in manifest[suite_name].profiles:
            grouped.setdefault(profile, []).append(suite_name)
    return {profile: tuple(names) for profile, names in grouped.items()}


def _derive_tools_unit_excluded_files(
    manifest: dict[str, ToolsSuiteSpec],
) -> dict[str, str]:
    return {
        f"tools/tests/{suite_name}": spec.exclude_reason
        for suite_name, spec in sorted(manifest.items())
        if not spec.run_in_tools_unit
    }


TOOLS_SUITE_PROFILES: dict[str, tuple[str, ...]] = _derive_tools_suite_profiles(
    TOOLS_SUITE_MANIFEST
)

# Strict environment overrides applied when running targeted CI profiles so
# missing required binaries fail closed instead of skipping.
TOOLS_PROFILE_ENV: dict[str, dict[str, str]] = {
    "python-lint": {
        "HUGUR_REQUIRE_MYPY_TESTS": "1",
        "HUGUR_REQUIRE_RUFF_TESTS": "1",
    },
    "ui-stylelint": {"HUGUR_REQUIRE_STYLELINT_TESTS": "1"},
    "packaging-linux": {"HUGUR_REQUIRE_PACKAGING_TESTS": "1"},
    "packaging-win32": {"HUGUR_REQUIRE_PACKAGING_TESTS": "1"},
}

# Narrowly scoped skip allowlists for tools-suite profiles.
# Profiles not listed here enforce strict zero skips.
TOOLS_PROFILE_ALLOWED_SKIPS: dict[str, tuple[str, ...]] = {
    "packaging-win32": ("Symlinks not permitted by OS user privileges",),
    "all": (
        "Windows-only Inno Setup/PowerShell installer test",
        "Release binary core/target/release/",
        "Locked Stylelint binary not installed",
        "ruff CLI not installed",
        "Production pai-core not built",
        "Evaluated core binary not found",
        "Symlinks not permitted by OS user privileges",
    ),
}


def load_gate_floors(
    manifest_path: Path = FLOORS_MANIFEST_PATH,
) -> dict[str, dict[str, int]]:
    """Loads and validates per-mode, per-platform discovery floors from ci_gate_floors.json."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"CI gate floor manifest not found at {manifest_path}")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(
            f"Invalid floor manifest {manifest_path}: top-level JSON must be an object."
        )
    floors_obj = raw.get("floors")
    if not isinstance(floors_obj, dict) or not floors_obj:
        raise ValueError(
            f"Invalid floor manifest {manifest_path}: missing non-empty 'floors' mapping."
        )
    parsed: dict[str, dict[str, int]] = {}
    for mode, platform_map in floors_obj.items():
        if not isinstance(mode, str) or not mode.strip():
            raise ValueError(
                f"Invalid floor manifest {manifest_path}: mode key must be a non-empty string."
            )
        if not isinstance(platform_map, dict) or not platform_map:
            raise ValueError(
                f"Invalid floor manifest {manifest_path}: mode {mode!r} must map platforms to positive ints."
            )
        parsed_platforms: dict[str, int] = {}
        for plat, count in platform_map.items():
            if not isinstance(plat, str) or not plat.strip():
                raise ValueError(
                    f"Invalid floor manifest {manifest_path}: platform key in {mode!r} must be a non-empty string."
                )
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise ValueError(
                    f"Invalid floor manifest {manifest_path}: floor for {mode!r}[{plat!r}] "
                    f"must be a positive integer, got {count!r}."
                )
            parsed_platforms[plat] = count
        parsed[mode] = parsed_platforms
    return parsed


def _load_default_min_tests() -> dict[str, dict[str, int]]:
    """Loads DEFAULT_MIN_TESTS from FLOORS_MANIFEST_PATH when available on disk.

    When ci_gate_runner.py is extracted standalone to a temporary directory by
    desktop-ci.yml's change detector (which only imports discovery helpers),
    returns an empty mapping so import succeeds; gate execution still fails
    closed via get_min_tests_floor().
    """
    if not FLOORS_MANIFEST_PATH.is_file():
        return {}
    return load_gate_floors(FLOORS_MANIFEST_PATH)


# Default minimum discovery floors per gate mode and platform (loaded from tools/ci_gate_floors.json).
DEFAULT_MIN_TESTS: dict[str, dict[str, int]] = _load_default_min_tests()

# Read-only alias retained for backward compatibility with existing tests.
DESKTOP_SCRIPTS_MIN_TESTS: int = DEFAULT_MIN_TESTS.get("desktop-scripts", {}).get(
    "linux", 0
)


def get_min_tests_floor(
    mode: str,
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    manifest_path: Path | None = None,
) -> int:
    """Resolves the effective discovery floor for a gate mode and platform.

    Preserves explicit --min-tests CLI overrides and otherwise reads from
    tools/ci_gate_floors.json (failing closed if the manifest or mode is missing).
    """
    if min_tests is not None:
        return max(1, min_tests)
    plat = normalize_platform(platform_name)
    floors = (
        load_gate_floors(manifest_path)
        if manifest_path is not None
        else (DEFAULT_MIN_TESTS if DEFAULT_MIN_TESTS else load_gate_floors())
    )
    platform_floors = floors.get(mode)
    if not platform_floors:
        raise KeyError(
            f"No discovery floor configured for gate mode {mode!r} in {manifest_path or FLOORS_MANIFEST_PATH}"
        )
    if plat in platform_floors:
        return platform_floors[plat]
    return min(platform_floors.values())


# Narrowly scoped OS-specific skip allowlists for full-suite mode.
# Any skip reason not matching an allowlisted substring fails the build.
FULL_SUITE_ALLOWED_SKIPS: dict[str, tuple[str, ...]] = {
    "win32": (
        "Linux sandbox tests run only on Linux",
        "Linux sandbox unit tests run only on Linux",
        "POSIX symlink ownership tests require non-Windows host",
        "Live /proc/meminfo test runs on Linux",
        "symlinks need privileges on Windows",
        "symlink creation needs privileges on Windows",
        "Symlinks require privilege on Windows",
        "Symlink creation requires administrative privilege on Windows",
        "Symlinks not supported on this user/platform",
        "Symlink creation unavailable on this platform",
        "OS lacks symlink creation privileges",
        "needs a non-root POSIX user",
        "mklink /J not permitted in current environment",
        "mklink /J failed",
        "POSIX symlink test runs on Linux/POSIX",
        "POSIX process-group teardown test requires POSIX",
        "Linux root drive check",
        "POSIX live process teardown test",
        "POSIX parent-PID watchdog test",
        "playwright is not installed in this environment",
        "Chromium unavailable for Playwright",
        "Playwright browser tests run in Desktop CI (set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail closed)",
    ),
    "linux": (
        "Win32 sandbox tests run only on Windows",
        "Windows DPAPI roundtrip requires Win32 host",
        "Directory junctions are Windows-specific",
        "Hardware survey is Windows-only (ADR-012)",
        "Real hardware telemetry survey requires Windows",
        "Win32 telemetry parity is Windows-specific",
        "Windows %LOCALAPPDATA% official path check requires Windows",
        "Process tree kill test requires Windows taskkill",
        "playwright is not installed in this environment",
        "Chromium unavailable for Playwright",
        "Playwright browser tests run in Desktop CI (set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail closed)",
    ),
}

# Narrowly scoped skip allowlists for differential mode.
DIFFERENTIAL_ALLOWED_SKIPS: dict[str, tuple[str, ...]] = {
    "win32": (
        "Directory junctions are Windows-specific",
        "Symlinks require privilege on Windows",
        "Symlinks not supported on this user/platform",
        "mklink /J not permitted in current environment",
        "mklink /J failed",
    ),
    "linux": ("Directory junctions are Windows-specific",),
}

# Default suite timeout budgets (seconds) per gate mode.
# Set --timeout-seconds 0 locally to disable the timeout guard.
DEFAULT_TIMEOUT_SECONDS: dict[str, int] = {
    "sandbox-suite": 600,
    "full-suite": 1200,
    "differential": 600,
    "browser-suite": 1500,
    "root-unit-suite": 600,
    "desktop-scripts": 300,
    "desktop-unit-suite": 300,
    "tools-suite": 600,
    "tools-unit-suite": 600,
    "js-suite": 300,
    "terminal-security-suite": 600,
    "packaging-suite": 600,
}

# Derived exclusion registry for tools-unit-suite (from TOOLS_SUITE_MANIFEST).
TOOLS_UNIT_EXCLUDED_FILES: dict[str, str] = _derive_tools_unit_excluded_files(
    TOOLS_SUITE_MANIFEST
)

# Explicit exclusion registry for standalone tests/ui/test_*_js.js scripts (empty by default;
# all tests/ui/test_*_js.js scripts are executed by js-suite).
TOOLS_JS_EXCLUDED_FILES: dict[str, str] = {}

# Explicit exclusion registry for **/test_*.mjs files (empty by default).
JS_MJS_EXCLUDED_FILES: dict[str, str] = {}

_AUDIT_IGNORED_DIRS: frozenset[str] = frozenset(
    {".git", "node_modules", "target", "dist", "__pycache__", ".venv", "venv"}
)

TERMINAL_SECURITY_MODULES: tuple[str, ...] = (
    "test_security_and_bug_fixes",
    "test_desktop_security",
)

PACKAGING_MODULES: tuple[str, ...] = (
    "test_rust_verifier_e2e",
    "test_build_payload",
    "test_launcher_and_zip",
    "test_installer_p5",
)

BRIDGE_ENV_KEYS: tuple[str, ...] = (
    "PAI_USE_RUST_CORE",
    "HUGUR_USE_RUST_CORE",
    "PAI_RUST_FALLBACK_PYTHON",
    "HUGUR_RUST_FALLBACK_PYTHON",
    "PAI_SHADOW_COMPARE",
    "HUGUR_SHADOW_COMPARE",
    "PAI_REQUIRE_RUST_CORE",
    "HUGUR_REQUIRE_RUST_CORE",
)

BRIDGE_ATTR_KEYS: tuple[str, ...] = (
    "PAI_USE_RUST_CORE",
    "HUGUR_USE_RUST_CORE",
    "PAI_RUST_FALLBACK_PYTHON",
    "HUGUR_RUST_FALLBACK_PYTHON",
    "PAI_SHADOW_COMPARE",
    "HUGUR_SHADOW_COMPARE",
)

DIFFERENTIAL_MODULES: tuple[str, ...] = (
    "test_bridge_differential",
    "test_ingest_differential",
    "test_updater_differential",
    "test_native_core_ext",
)


def _get_bridge_module():
    """Returns the pai_core_bridge module, importing it if available."""
    mod = sys.modules.get("pai_core_bridge")
    if mod is not None:
        return mod
    try:
        ensure_research_paths()
        import pai_core_bridge as mod  # type: ignore[import-not-found]

        return mod
    except Exception:
        return None


def snapshot_bridge_state() -> dict[str, object]:
    """Captures bridge environment variables, module attributes, and effective mode."""
    state: dict[str, object] = {}
    for key in BRIDGE_ENV_KEYS:
        state[f"env.{key}"] = os.environ.get(key)
    mod = _get_bridge_module()
    if mod is not None:
        for attr in BRIDGE_ATTR_KEYS:
            if hasattr(mod, attr):
                state[f"attr.{attr}"] = getattr(mod, attr)
        if hasattr(mod, "is_rust_core_enabled"):
            state["effective.is_rust_core_enabled"] = mod.is_rust_core_enabled()
        if hasattr(mod, "get_bridge_mode"):
            state["effective.get_bridge_mode"] = mod.get_bridge_mode()
    return state


def diff_bridge_state(
    before: dict[str, object],
    after: dict[str, object],
) -> list[str]:
    """Returns human-readable descriptions of any bridge flag drift between snapshots."""
    diffs: list[str] = []
    for key in sorted(set(before.keys()) | set(after.keys())):
        if before.get(key) != after.get(key):
            diffs.append(f"{key}: {before.get(key)!r} -> {after.get(key)!r}")
    return diffs


def normalize_platform(platform_name: str | None = None) -> str:
    """Normalizes sys.platform or explicit platform argument to 'win32', 'linux', or raw value."""
    raw = (platform_name or sys.platform).lower()
    if raw == "auto":
        raw = sys.platform.lower()
    if raw == "win32" or raw.startswith("win"):
        return "win32"
    if raw.startswith("linux"):
        return "linux"
    return raw


def ensure_research_paths() -> None:
    """Ensures repo root, research/, and research/tests/ are on sys.path for consistent imports."""
    for p in (str(REPO_ROOT), str(TESTS_DIR), str(RESEARCH_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)


def is_playwright_test_file(path: Path) -> bool:
    """Return True if a Python test file imports playwright or playwright_test_helper.

    Fails closed (propagating SyntaxError/OSError) if the candidate file cannot
    be read or parsed.
    """
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if (
                    name == "playwright"
                    or name.startswith("playwright.")
                    or name
                    in ("playwright_test_helper", "tools.playwright_test_helper")
                ):
                    return True
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if (
                mod == "playwright"
                or mod.startswith("playwright.")
                or mod in ("playwright_test_helper", "tools.playwright_test_helper")
            ):
                return True
            if mod == "tools" and any(
                alias.name == "playwright_test_helper" for alias in node.names
            ):
                return True
    return False


def discover_browser_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Playwright browser test modules from research/tests/ and desktop/tests/browser/."""
    discovered: list[Path] = []
    research_tests_dir = repo_root / "research" / "tests"
    if research_tests_dir.is_dir():
        for candidate in sorted(research_tests_dir.rglob("test_*.py")):
            if not candidate.is_file() or "__pycache__" in candidate.parts:
                continue
            if is_playwright_test_file(candidate):
                discovered.append(candidate)

    desktop_browser_dir = repo_root / "desktop" / "tests" / "browser"
    if desktop_browser_dir.is_dir():
        for candidate in sorted(desktop_browser_dir.rglob("test_*.py")):
            if not candidate.is_file() or "__pycache__" in candidate.parts:
                continue
            discovered.append(candidate)
    return discovered


def discover_root_unit_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Python unit test modules under root tests/, excluding tests/e2e_security/."""
    root_tests_dir = repo_root / "tests"
    if not root_tests_dir.is_dir():
        return []
    discovered: list[Path] = []
    for candidate in sorted(root_tests_dir.rglob("test_*.py")):
        rel_parts = candidate.relative_to(root_tests_dir).parts
        if "__pycache__" in rel_parts or "e2e_security" in rel_parts:
            continue
        discovered.append(candidate)
    return discovered


def discover_desktop_scripts_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Python unit test modules matching desktop/scripts/test_*.py."""
    scripts_dir = repo_root / "desktop" / "scripts"
    if not scripts_dir.is_dir():
        return []
    return sorted(
        candidate
        for candidate in scripts_dir.glob("test_*.py")
        if candidate.is_file() and "__pycache__" not in candidate.parts
    )


def discover_desktop_unit_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all non-browser Python unit test modules under desktop/tests/, excluding desktop/tests/browser/."""
    desktop_tests_dir = repo_root / "desktop" / "tests"
    if not desktop_tests_dir.is_dir():
        return []
    discovered: list[Path] = []
    for candidate in sorted(desktop_tests_dir.rglob("test_*.py")):
        if not candidate.is_file():
            continue
        rel_parts = candidate.relative_to(desktop_tests_dir).parts
        if "__pycache__" in rel_parts or "browser" in rel_parts:
            continue
        discovered.append(candidate)
    return discovered


def discover_tools_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Python test modules matching tools/tests/test_*.py."""
    tools_tests_dir = repo_root / "tools" / "tests"
    if not tools_tests_dir.is_dir():
        return []
    return sorted(
        candidate
        for candidate in tools_tests_dir.glob("test_*.py")
        if candidate.is_file() and "__pycache__" not in candidate.parts
    )


def validate_tools_suite_mapping(
    repo_root: Path = REPO_ROOT,
) -> tuple[list[str], list[str]]:
    """Return (unassigned_files, missing_files) comparing tools/tests/test_*.py against TOOLS_SUITE_MANIFEST."""
    discovered_names = {p.name for p in discover_tools_test_files(repo_root=repo_root)}
    assigned_names = set(TOOLS_SUITE_MANIFEST.keys())
    unassigned = sorted(discovered_names - assigned_names)
    missing = sorted(assigned_names - discovered_names)
    return unassigned, missing


def discover_root_js_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Node.js .mjs test modules under root tests/."""
    root_tests_dir = repo_root / "tests"
    if not root_tests_dir.is_dir():
        return []
    discovered: list[Path] = []
    for candidate in sorted(root_tests_dir.rglob("test_*.mjs")):
        rel_parts = candidate.relative_to(root_tests_dir).parts
        if (
            "__pycache__" in rel_parts
            or "node_modules" in rel_parts
            or "e2e_security" in rel_parts
        ):
            continue
        discovered.append(candidate)
    return discovered


def discover_tools_unit_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover tools/tests/test_*.py (excluding dedicated-job suites) plus e2e_security smoke tests."""
    discovered: list[Path] = []
    tools_tests_dir = repo_root / "tools" / "tests"
    if tools_tests_dir.is_dir():
        for candidate in sorted(tools_tests_dir.rglob("test_*.py")):
            rel_parts = candidate.relative_to(tools_tests_dir).parts
            if "__pycache__" in rel_parts or "node_modules" in rel_parts:
                continue
            rel_posix = candidate.relative_to(repo_root).as_posix()
            if rel_posix in TOOLS_UNIT_EXCLUDED_FILES:
                continue
            discovered.append(candidate)

    smoke_test = repo_root / "tests" / "e2e_security" / "test_harness_smoke.py"
    if smoke_test.is_file():
        discovered.append(smoke_test)
    return discovered


def discover_mjs_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Node.js test_*.mjs modules under tests/ and research/tests/."""
    discovered: list[Path] = []
    search_dirs = (
        repo_root / "tests",
        repo_root / "research" / "tests",
    )
    for base_dir in search_dirs:
        if not base_dir.is_dir():
            continue
        for candidate in sorted(base_dir.rglob("test_*.mjs")):
            rel_parts = candidate.relative_to(base_dir).parts
            if (
                "__pycache__" in rel_parts
                or "node_modules" in rel_parts
                or "e2e_security" in rel_parts
            ):
                continue
            rel_posix = candidate.relative_to(repo_root).as_posix()
            if rel_posix in JS_MJS_EXCLUDED_FILES:
                continue
            discovered.append(candidate)
    return sorted(discovered)


def discover_tools_js_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all standalone Node.js test_*_js.js scripts under tests/ui/."""
    ui_js_dir = repo_root / "tests" / "ui"
    if not ui_js_dir.is_dir():
        return []
    discovered: list[Path] = []
    for candidate in sorted(ui_js_dir.rglob("test_*_js.js")):
        rel_parts = candidate.relative_to(ui_js_dir).parts
        if "__pycache__" in rel_parts or "node_modules" in rel_parts:
            continue
        rel_posix = candidate.relative_to(repo_root).as_posix()
        if rel_posix in TOOLS_JS_EXCLUDED_FILES:
            continue
        discovered.append(candidate)
    return discovered


discover_ui_js_test_files = discover_tools_js_test_files


def discover_js_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all Node.js test suites across tests/, tests/ui/, and research/tests/."""
    return [
        *discover_mjs_test_files(repo_root=repo_root),
        *discover_tools_js_test_files(repo_root=repo_root),
    ]


def audit_tools_and_js_test_coverage(
    repo_root: Path = REPO_ROOT,
    *,
    discovered_tools_unit: Sequence[Path] | None = None,
    discovered_standalone_js: Sequence[Path] | None = None,
    discovered_mjs: Sequence[Path] | None = None,
) -> list[str]:
    """Verify every tools/tests/test_*.py, tests/ui/test_*_js.js, and **/test_*.mjs file is covered or excluded."""
    violations: list[str] = []

    tools_unit_paths = (
        discover_tools_unit_test_files(repo_root)
        if discovered_tools_unit is None
        else list(discovered_tools_unit)
    )
    tools_unit_rel = {p.relative_to(repo_root).as_posix() for p in tools_unit_paths}

    standalone_js_paths = (
        discover_tools_js_test_files(repo_root)
        if discovered_standalone_js is None
        else list(discovered_standalone_js)
    )
    standalone_js_rel = {
        p.relative_to(repo_root).as_posix() for p in standalone_js_paths
    }

    mjs_paths = (
        discover_mjs_test_files(repo_root)
        if discovered_mjs is None
        else list(discovered_mjs)
    )
    mjs_rel = {p.relative_to(repo_root).as_posix() for p in mjs_paths}

    tools_dir = repo_root / "tools"
    if tools_dir.is_dir():
        for candidate in sorted(tools_dir.rglob("test_*.py")):
            rel_parts = candidate.relative_to(repo_root).parts
            if any(part in _AUDIT_IGNORED_DIRS for part in rel_parts):
                continue
            rel_posix = candidate.relative_to(repo_root).as_posix()
            if (
                rel_posix not in tools_unit_rel
                and rel_posix not in TOOLS_UNIT_EXCLUDED_FILES
            ):
                violations.append(
                    f"Uncovered Python tooling test {rel_posix!r} "
                    "(not discovered by tools-unit-suite or listed in TOOLS_SUITE_MANIFEST)"
                )

        for candidate in sorted(tools_dir.rglob("test_*_js.js")):
            rel_parts = candidate.relative_to(repo_root).parts
            if any(part in _AUDIT_IGNORED_DIRS for part in rel_parts):
                continue
            rel_posix = candidate.relative_to(repo_root).as_posix()
            violations.append(
                f"Misplaced standalone JS test {rel_posix!r} under tools/ "
                "(move to tests/ui/)"
            )

    ui_js_dir = repo_root / "tests" / "ui"
    if ui_js_dir.is_dir():
        for candidate in sorted(ui_js_dir.rglob("test_*_js.js")):
            rel_parts = candidate.relative_to(repo_root).parts
            if any(part in _AUDIT_IGNORED_DIRS for part in rel_parts):
                continue
            rel_posix = candidate.relative_to(repo_root).as_posix()
            if (
                rel_posix not in standalone_js_rel
                and rel_posix not in TOOLS_JS_EXCLUDED_FILES
            ):
                violations.append(
                    f"Uncovered standalone JS test {rel_posix!r} "
                    "(not discovered by js-suite or listed in TOOLS_JS_EXCLUDED_FILES)"
                )

    for candidate in sorted(repo_root.rglob("test_*.mjs")):
        rel_parts = candidate.relative_to(repo_root).parts
        if any(part in _AUDIT_IGNORED_DIRS for part in rel_parts):
            continue
        rel_posix = candidate.relative_to(repo_root).as_posix()
        if rel_posix not in mjs_rel and rel_posix not in JS_MJS_EXCLUDED_FILES:
            violations.append(
                f"Uncovered .mjs test {rel_posix!r} "
                "(not discovered by js-suite or listed in JS_MJS_EXCLUDED_FILES)"
            )

    return violations


def _browser_test_module_name(test_file: Path, repo_root: Path = REPO_ROOT) -> str:
    """Compute a deterministic module name for a discovered browser test file."""
    research_tests = repo_root / "research" / "tests"
    try:
        rel = test_file.relative_to(research_tests)
        return ".".join(rel.with_suffix("").parts)
    except ValueError:
        pass
    rel = test_file.relative_to(repo_root)
    return ".".join(rel.with_suffix("").parts)


def _load_test_module_from_file(mod_name: str, test_file: Path) -> ModuleType:
    """Load a Python test module by file path and register it in sys.modules."""
    spec = importlib.util.spec_from_file_location(mod_name, test_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {test_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def _load_browser_test_module(
    test_file: Path, repo_root: Path = REPO_ROOT
) -> ModuleType:
    """Load a discovered browser test file by path to avoid research/tests vs tests/ shadowing."""
    mod_name = _browser_test_module_name(test_file, repo_root=repo_root)
    return _load_test_module_from_file(mod_name, test_file)


def _load_root_unit_test_module(
    test_file: Path, repo_root: Path = REPO_ROOT
) -> ModuleType:
    """Load a discovered root unit test file by path to avoid tests/ vs research/tests/ shadowing."""
    rel = test_file.relative_to(repo_root)
    mod_name = ".".join(rel.with_suffix("").parts)
    return _load_test_module_from_file(mod_name, test_file)


def _load_desktop_scripts_test_module(
    test_file: Path, repo_root: Path = REPO_ROOT
) -> ModuleType:
    """Load a discovered desktop/scripts/test_*.py module by file path."""
    rel = test_file.relative_to(repo_root)
    mod_name = ".".join(rel.with_suffix("").parts)
    return _load_test_module_from_file(mod_name, test_file)


def _load_desktop_unit_test_module(
    test_file: Path, repo_root: Path = REPO_ROOT
) -> ModuleType:
    """Load a discovered desktop/tests/test_*.py module by file path."""
    rel = test_file.relative_to(repo_root)
    mod_name = ".".join(rel.with_suffix("").parts)
    return _load_test_module_from_file(mod_name, test_file)


def _load_tools_test_module(test_file: Path, repo_root: Path = REPO_ROOT) -> ModuleType:
    """Load a discovered tools/test_*.py module by file path."""
    rel = test_file.relative_to(repo_root)
    mod_name = ".".join(rel.with_suffix("").parts)
    spec = importlib.util.spec_from_file_location(mod_name, test_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {test_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


_FIXTURE_SKIP_RE = re.compile(r"^(setUpClass|setUpModule) \((.+)\)$")


def _collect_suite_fixture_skip_counts(suite: unittest.TestSuite) -> dict[str, int]:
    """Maps unittest setUpClass/setUpModule _ErrorHolder descriptions to discovered test counts."""
    counts: dict[str, int] = {}

    def _walk(node: object) -> None:
        if isinstance(node, unittest.TestSuite):
            for child in node:
                _walk(child)
        elif isinstance(node, unittest.TestCase):
            cls = type(node)
            cls_key = f"setUpClass ({cls.__module__}.{cls.__qualname__})"
            mod_key = f"setUpModule ({cls.__module__})"
            counts[cls_key] = counts.get(cls_key, 0) + 1
            counts[mod_key] = counts.get(mod_key, 0) + 1

    _walk(suite)
    return counts


def validate_test_result(
    result: unittest.TestResult,
    *,
    gate_label: str,
    min_tests: int,
    allowed_skips: Sequence[str] | None = None,
    allow_any_skips: bool = True,
    discovered_tests: int | None = None,
    fixture_skip_counts: dict[str, int] | None = None,
) -> tuple[bool, str]:
    """
    Validates a unittest.TestResult against failure/error, discovery floor,
    skip policies, and (when discovered_tests is provided) runtime execution parity.
    Returns (passed, summary_message).
    """
    skipped = list(getattr(result, "skipped", []))
    fixture_counts = fixture_skip_counts or {}
    method_skips = 0
    fixture_skipped_cases = 0
    for test_case, _reason in skipped:
        desc = str(test_case)
        if type(test_case).__name__ == "_ErrorHolder" and _FIXTURE_SKIP_RE.match(desc):
            fixture_skipped_cases += fixture_counts.get(desc, 1)
        else:
            method_skips += 1

    executed = max(0, result.testsRun - method_skips)
    accounted_skips = method_skips + fixture_skipped_cases

    if not result.wasSuccessful():
        return (
            False,
            f"FATAL: {gate_label} failed "
            f"(failures={len(result.failures)}, errors={len(result.errors)}, "
            f"executed={executed}, total={result.testsRun}, skipped={accounted_skips})",
        )

    if discovered_tests is not None:
        if discovered_tests == 0 or discovered_tests < min_tests:
            return (
                False,
                f"FATAL: {gate_label} discovered {discovered_tests} test(s) "
                f"(executed={executed}, total={result.testsRun}, skipped={accounted_skips}), "
                f"below required minimum floor of {min_tests}",
            )
        if executed == 0:
            return (
                False,
                f"FATAL: {gate_label} executed 0 test(s) "
                f"(discovered={discovered_tests}, total={result.testsRun}, skipped={accounted_skips}), "
                f"below required minimum floor of {min_tests}",
            )
    else:
        if executed == 0 or executed < min_tests:
            return (
                False,
                f"FATAL: {gate_label} executed {executed} test(s) "
                f"(total={result.testsRun}, skipped={accounted_skips}), "
                f"below required minimum floor of {min_tests}",
            )

    if not allow_any_skips:
        if skipped:
            details = "; ".join(
                f"{tc}: {str(reason).strip()}" for tc, reason in skipped
            )
            return (
                False,
                f"FATAL: {gate_label} recorded {accounted_skips} skipped test(s) "
                f"(executed={executed}, total={result.testsRun}, skipped={accounted_skips}), "
                f"but zero skips are allowed: {details}",
            )
    else:
        allowlist = tuple(allowed_skips or ())
        unauthorized: list[str] = []
        for test_case, reason in skipped:
            reason_str = str(reason).strip()
            if not any(allowed in reason_str for allowed in allowlist):
                unauthorized.append(f"{test_case} -> {reason_str!r}")
        if unauthorized:
            return (
                False,
                f"FATAL: {gate_label} recorded {len(unauthorized)} unauthorized skip(s) "
                f"(executed={executed}, total={result.testsRun}, skipped={accounted_skips}): "
                + "; ".join(unauthorized),
            )

    if discovered_tests is not None:
        accounted = executed + accounted_skips
        if accounted != discovered_tests:
            return (
                False,
                f"FATAL: {gate_label} execution parity mismatch "
                f"(executed={executed}, skipped={accounted_skips}, "
                f"accounted={accounted}, discovered={discovered_tests})",
            )
        return (
            True,
            f"SUCCESS: {gate_label} passed "
            f"({executed} executed, {discovered_tests} discovered, "
            f"{result.testsRun} total tests run, {accounted_skips} allowed skips).",
        )

    return (
        True,
        f"SUCCESS: {gate_label} passed "
        f"({executed} executed, {result.testsRun} total tests run, {accounted_skips} allowed skips).",
    )


def run_sandbox_probe(platform_name: str | None = None) -> int:
    """Runs the live OS containment boundary probe and fails closed on any error."""
    plat = normalize_platform(platform_name)
    ensure_research_paths()

    if plat == "win32":
        try:
            from sandbox_win32 import probe_win32_boundary
        except Exception as exc:
            print(
                f"FATAL: Failed to import probe_win32_boundary on Windows: {exc}",
                file=sys.stderr,
            )
            return 1

        try:
            ok, msg = probe_win32_boundary()
        except Exception as exc:
            print(
                f"FATAL: probe_win32_boundary() raised exception: {exc}",
                file=sys.stderr,
            )
            return 1

        if not ok:
            print(
                f"FATAL: probe_win32_boundary() failed on Windows CI: {msg}",
                file=sys.stderr,
            )
            return 1

        print(f"SUCCESS: Win32 AppContainer boundary probe verified: {msg}")
        return 0

    if plat == "linux":
        try:
            from sandbox_linux import (
                is_bwrap_available,
                is_bwrap_functional,
                probe_linux_boundary,
            )
        except Exception as exc:
            print(
                f"FATAL: Failed to import Linux sandbox probe functions: {exc}",
                file=sys.stderr,
            )
            return 1

        try:
            if not is_bwrap_available():
                print(
                    "FATAL: bwrap executable not found in PATH on Linux CI",
                    file=sys.stderr,
                )
                return 1
            if not is_bwrap_functional():
                print(
                    "FATAL: is_bwrap_functional() returned False on Linux CI "
                    "(unprivileged namespaces restricted or mount resolution failed)",
                    file=sys.stderr,
                )
                return 1
            ok, msg = probe_linux_boundary()
        except Exception as exc:
            print(
                f"FATAL: Linux boundary probe raised exception: {exc}", file=sys.stderr
            )
            return 1

        if not ok:
            print(
                f"FATAL: probe_linux_boundary() failed on Linux CI: {msg}",
                file=sys.stderr,
            )
            return 1

        print(f"SUCCESS: Bubblewrap sandbox and behavioural probe verified: {msg}")
        return 0

    print(
        f"FATAL: sandbox-probe is not supported on platform '{plat}'", file=sys.stderr
    )
    return 1


def _non_negative_int(value: str) -> int:
    """argparse type validator accepting non-negative integers (0 disables timeout)."""
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("timeout must be >= 0 (0 disables timeout)")
    return parsed


@contextmanager
def _suite_timeout_guard(timeout_seconds: int) -> Iterator[None]:
    """
    Arms a cross-platform faulthandler watchdog around in-process unittest execution.
    When timeout_seconds == 0, the guard is disabled.
    """
    if timeout_seconds < 0:
        raise ValueError(f"timeout_seconds must be >= 0, got {timeout_seconds}")
    armed = False
    if timeout_seconds > 0:
        try:
            sys.stderr.fileno()
        except Exception:
            if sys.__stderr__ is not None:
                faulthandler.dump_traceback_later(
                    timeout_seconds, exit=True, file=sys.__stderr__
                )
                armed = True
        else:
            faulthandler.dump_traceback_later(timeout_seconds, exit=True)
            armed = True
    try:
        yield
    finally:
        if armed:
            faulthandler.cancel_dump_traceback_later()


def _resolve_timeout_seconds(mode: str, timeout_seconds: int | None) -> int | None:
    """Resolve effective timeout for a gate mode, printing FATAL and returning None if negative."""
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS[mode] if timeout_seconds is None else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return None
    return effective_timeout


def _execute_and_validate_suite(
    suite: unittest.TestSuite,
    *,
    gate_label: str,
    min_tests: int,
    verbosity: int,
    timeout_seconds: int,
    allowed_skips: Sequence[str] | None = None,
    allow_any_skips: bool = True,
    check_bridge_drift: bool = False,
) -> int:
    """Runs a unittest suite under the timeout guard, validates execution parity & results, and optionally checks bridge drift."""
    discovered_tests = suite.countTestCases()
    fixture_skip_counts = _collect_suite_fixture_skip_counts(suite)
    before_bridge_state = snapshot_bridge_state() if check_bridge_drift else {}
    runner = unittest.TextTestRunner(verbosity=verbosity)
    with _suite_timeout_guard(timeout_seconds):
        result = runner.run(suite)
    after_bridge_state = snapshot_bridge_state() if check_bridge_drift else {}

    passed, msg = validate_test_result(
        result,
        gate_label=gate_label,
        min_tests=min_tests,
        allowed_skips=allowed_skips,
        allow_any_skips=allow_any_skips,
        discovered_tests=discovered_tests,
        fixture_skip_counts=fixture_skip_counts,
    )
    print(msg, file=sys.stdout if passed else sys.stderr)
    if check_bridge_drift:
        drift = diff_bridge_state(before_bridge_state, after_bridge_state)
        if drift:
            print(
                f"FATAL: {gate_label} detected bridge flag state drift: "
                + "; ".join(drift),
                file=sys.stderr,
            )
            return 1
    return 0 if passed else 1


def _run_file_based_suite(
    *,
    mode: str,
    platform_name: str | None,
    min_tests: int | None,
    verbosity: int,
    timeout_seconds: int | None,
    repo_root: Path,
    discover_fn: Callable[..., list[Path]],
    load_module_fn: Callable[..., ModuleType],
    empty_discovery_msg: str,
    discovered_heading: str,
    failure_context: str,
    gate_label_prefix: str,
    extra_env: dict[str, str] | None = None,
) -> int:
    """Shared runner for file-discovered unittest suites under repo_root with zero-skip enforcement."""
    plat = normalize_platform(platform_name)
    effective_timeout = _resolve_timeout_seconds(mode, timeout_seconds)
    if effective_timeout is None:
        return 1

    floor = get_min_tests_floor(mode, plat, min_tests=min_tests)
    test_files = discover_fn(repo_root=repo_root)
    if not test_files:
        print(empty_discovery_msg, file=sys.stderr)
        return 1

    ensure_research_paths()
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    orig_cwd = os.getcwd()
    orig_env: dict[str, str | None] = (
        {key: os.environ.get(key) for key in extra_env} if extra_env else {}
    )
    try:
        if extra_env:
            for key, val in extra_env.items():
                os.environ[key] = val
        os.chdir(str(repo_root))
        print(f"=== DISCOVERED {len(test_files)} {discovered_heading} ===")
        for tf in test_files:
            try:
                rel_display = tf.relative_to(repo_root).as_posix()
            except ValueError:
                rel_display = str(tf)
            print(f"  - {rel_display}")

        loader = unittest.TestLoader()
        suites: list[unittest.TestSuite] = []
        for tf in test_files:
            mod = load_module_fn(tf, repo_root=repo_root)
            suites.append(loader.loadTestsFromModule(mod))

        all_suite = unittest.TestSuite(suites)
        return _execute_and_validate_suite(
            all_suite,
            gate_label=f"{gate_label_prefix} ({plat})",
            min_tests=max(1, floor),
            verbosity=verbosity,
            timeout_seconds=effective_timeout,
            allow_any_skips=False,
        )
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute {failure_context}: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)
        for key, val in orig_env.items():
            if val is not None:
                os.environ[key] = val
            else:
                os.environ.pop(key, None)


def run_sandbox_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
) -> int:
    """Runs the platform sandbox adversarial suite enforcing zero skips and non-zero test count."""
    plat = normalize_platform(platform_name)
    ensure_research_paths()

    if plat == "win32":
        module_name = "tests.test_sandbox_win32"
        label = "Win32 sandbox suite"
    elif plat == "linux":
        module_name = "tests.test_sandbox_linux"
        label = "Linux sandbox suite"
    else:
        print(
            f"FATAL: sandbox-suite is not supported on platform '{plat}'",
            file=sys.stderr,
        )
        return 1

    effective_timeout = _resolve_timeout_seconds("sandbox-suite", timeout_seconds)
    if effective_timeout is None:
        return 1

    floor = get_min_tests_floor("sandbox-suite", plat, min_tests=min_tests)
    orig_cwd = os.getcwd()
    try:
        os.chdir(str(RESEARCH_DIR))
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(module_name)
        return _execute_and_validate_suite(
            suite,
            gate_label=label,
            min_tests=max(1, floor),
            verbosity=verbosity,
            timeout_seconds=effective_timeout,
            allow_any_skips=False,
        )
    except Exception as exc:
        print(f"FATAL: Failed to load or execute {module_name}: {exc}", file=sys.stderr)
        return 1
    finally:
        os.chdir(orig_cwd)


def run_full_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    extra_allowed_skips: Sequence[str] | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
) -> int:
    """Runs full research/tests unittest discovery with minimum test floor and skip allowlist."""
    plat = normalize_platform(platform_name)
    if plat not in FULL_SUITE_ALLOWED_SKIPS:
        print(
            f"FATAL: full-suite has no configured policy for platform '{plat}'",
            file=sys.stderr,
        )
        return 1

    effective_timeout = _resolve_timeout_seconds("full-suite", timeout_seconds)
    if effective_timeout is None:
        return 1

    ensure_research_paths()
    floor = get_min_tests_floor("full-suite", plat, min_tests=min_tests)
    allowlist = list(FULL_SUITE_ALLOWED_SKIPS[plat])
    if extra_allowed_skips:
        allowlist.extend(extra_allowed_skips)

    orig_cwd = os.getcwd()
    try:
        os.chdir(str(RESEARCH_DIR))
        loader = unittest.TestLoader()
        suite = loader.discover("tests")
        return _execute_and_validate_suite(
            suite,
            gate_label=f"Full test suite ({plat})",
            min_tests=floor,
            verbosity=verbosity,
            timeout_seconds=effective_timeout,
            allowed_skips=allowlist,
            allow_any_skips=True,
            check_bridge_drift=True,
        )
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute full test suite: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)


def run_differential(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    extra_allowed_skips: Sequence[str] | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
) -> int:
    """Runs differential Rust-vs-Python suites for PAI_USE_RUST_CORE=0 and PAI_USE_RUST_CORE=1."""
    plat = normalize_platform(platform_name)
    if plat not in DIFFERENTIAL_ALLOWED_SKIPS:
        print(
            f"FATAL: differential has no configured policy for platform '{plat}'",
            file=sys.stderr,
        )
        return 1

    effective_timeout = _resolve_timeout_seconds("differential", timeout_seconds)
    if effective_timeout is None:
        return 1

    ensure_research_paths()
    floor = get_min_tests_floor("differential", plat, min_tests=min_tests)
    allowlist = list(DIFFERENTIAL_ALLOWED_SKIPS[plat])
    if extra_allowed_skips:
        allowlist.extend(extra_allowed_skips)

    orig_cwd = os.getcwd()
    orig_env = {k: os.environ.get(k) for k in BRIDGE_ENV_KEYS}
    bridge_mod = _get_bridge_module()
    orig_attrs = (
        {
            attr: getattr(bridge_mod, attr)
            for attr in BRIDGE_ATTR_KEYS
            if hasattr(bridge_mod, attr)
        }
        if bridge_mod is not None
        else {}
    )
    try:
        os.chdir(str(RESEARCH_DIR))
        for flag_val in ("0", "1"):
            os.environ["PAI_USE_RUST_CORE"] = flag_val
            os.environ.pop("HUGUR_USE_RUST_CORE", None)
            if flag_val == "0":
                os.environ.pop("PAI_REQUIRE_RUST_CORE", None)
                os.environ.pop("HUGUR_REQUIRE_RUST_CORE", None)
            else:
                if orig_env["PAI_REQUIRE_RUST_CORE"] is not None:
                    os.environ["PAI_REQUIRE_RUST_CORE"] = orig_env[
                        "PAI_REQUIRE_RUST_CORE"
                    ]
                if orig_env["HUGUR_REQUIRE_RUST_CORE"] is not None:
                    os.environ["HUGUR_REQUIRE_RUST_CORE"] = orig_env[
                        "HUGUR_REQUIRE_RUST_CORE"
                    ]

            bridge_mod = _get_bridge_module()
            if bridge_mod is not None:
                bridge_mod.PAI_USE_RUST_CORE = flag_val == "1"
                if hasattr(bridge_mod, "HUGUR_USE_RUST_CORE"):
                    bridge_mod.HUGUR_USE_RUST_CORE = flag_val == "1"

            print(
                f"=== RUNNING DIFFERENTIAL SUITES ({plat}) WITH PAI_USE_RUST_CORE={flag_val} ==="
            )
            loader = unittest.TestLoader()
            suites = [loader.loadTestsFromName(mod) for mod in DIFFERENTIAL_MODULES]
            all_suite = unittest.TestSuite(suites)
            rc = _execute_and_validate_suite(
                all_suite,
                gate_label=f"Differential suite ({plat}, PAI_USE_RUST_CORE={flag_val})",
                min_tests=floor,
                verbosity=verbosity,
                timeout_seconds=effective_timeout,
                allowed_skips=allowlist,
                allow_any_skips=True,
                check_bridge_drift=True,
            )
            if rc != 0:
                return rc
        return 0
    except Exception as exc:
        print(f"FATAL: Failed to execute differential suites: {exc}", file=sys.stderr)
        return 1
    finally:
        os.chdir(orig_cwd)
        for key, val in orig_env.items():
            if val is not None:
                os.environ[key] = val
            else:
                os.environ.pop(key, None)
        bridge_mod = sys.modules.get("pai_core_bridge")
        if bridge_mod is not None:
            for attr, val in orig_attrs.items():
                setattr(bridge_mod, attr, val)


def run_browser_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs all Playwright browser test modules with zero skips and fail-closed enforcement."""
    return _run_file_based_suite(
        mode="browser-suite",
        platform_name=platform_name,
        min_tests=min_tests,
        verbosity=verbosity,
        timeout_seconds=timeout_seconds,
        repo_root=repo_root,
        discover_fn=discover_browser_test_files,
        load_module_fn=_load_browser_test_module,
        empty_discovery_msg=(
            "FATAL: browser-suite discovered 0 Playwright test modules under "
            "research/tests/ and desktop/tests/browser/"
        ),
        discovered_heading="PLAYWRIGHT BROWSER TEST MODULE(S)",
        failure_context="browser test suite",
        gate_label_prefix="Browser test suite",
        extra_env={"HUGUR_REQUIRE_BROWSER_TESTS": "1"},
    )


def run_root_unit_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs all non-Playwright Python unit test modules under root tests/ with zero skips."""
    return _run_file_based_suite(
        mode="root-unit-suite",
        platform_name=platform_name,
        min_tests=min_tests,
        verbosity=verbosity,
        timeout_seconds=timeout_seconds,
        repo_root=repo_root,
        discover_fn=discover_root_unit_test_files,
        load_module_fn=_load_root_unit_test_module,
        empty_discovery_msg=(
            "FATAL: root-unit-suite discovered 0 Python test modules under tests/"
        ),
        discovered_heading="ROOT UNIT TEST MODULE(S)",
        failure_context="root unit test suite",
        gate_label_prefix="Root unit test suite",
    )


def run_desktop_scripts_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs desktop/scripts/test_*.py suites with zero skips and a minimum floor."""
    return _run_file_based_suite(
        mode="desktop-scripts",
        platform_name=platform_name,
        min_tests=min_tests,
        verbosity=verbosity,
        timeout_seconds=timeout_seconds,
        repo_root=repo_root,
        discover_fn=discover_desktop_scripts_test_files,
        load_module_fn=_load_desktop_scripts_test_module,
        empty_discovery_msg=(
            "FATAL: desktop-scripts discovered 0 Python test modules under desktop/scripts/"
        ),
        discovered_heading="DESKTOP SCRIPTS TEST MODULE(S)",
        failure_context="desktop scripts test suite",
        gate_label_prefix="Desktop scripts test suite",
    )


def run_desktop_unit_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs non-browser desktop/tests/test_*.py suites with zero skips and a minimum floor."""
    return _run_file_based_suite(
        mode="desktop-unit-suite",
        platform_name=platform_name,
        min_tests=min_tests,
        verbosity=verbosity,
        timeout_seconds=timeout_seconds,
        repo_root=repo_root,
        discover_fn=discover_desktop_unit_test_files,
        load_module_fn=_load_desktop_unit_test_module,
        empty_discovery_msg=(
            "FATAL: desktop-unit-suite discovered 0 Python test modules under desktop/tests/"
        ),
        discovered_heading="DESKTOP UNIT TEST MODULE(S)",
        failure_context="desktop unit test suite",
        gate_label_prefix="Desktop unit test suite",
    )


def run_tools_suite(
    platform_name: str | None = None,
    *,
    profile: str = "all",
    min_tests: int | None = None,
    extra_allowed_skips: Sequence[str] | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers tools/test_*.py suites, fails closed on unassigned files, and runs a CI profile."""
    plat = normalize_platform(platform_name)
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["tools-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    if profile != "all" and profile not in TOOLS_SUITE_PROFILES:
        print(
            f"FATAL: unknown tools-suite profile {profile!r}; "
            f"valid profiles: {', '.join(('all', *sorted(TOOLS_SUITE_PROFILES)))}",
            file=sys.stderr,
        )
        return 1

    unassigned, missing = validate_tools_suite_mapping(repo_root=repo_root)
    if unassigned:
        print(
            "FATAL: tools-suite found unassigned tools/test_*.py file(s) not mapped in "
            f"TOOLS_SUITE_PROFILES: {', '.join(unassigned)}",
            file=sys.stderr,
        )
        return 1
    if missing:
        print(
            "FATAL: tools-suite profile mapping references missing tools/test_*.py file(s): "
            f"{', '.join(missing)}",
            file=sys.stderr,
        )
        return 1

    if profile == "all":
        test_files = discover_tools_test_files(repo_root=repo_root)
    else:
        test_files = [
            repo_root / "tools" / "tests" / name
            for name in TOOLS_SUITE_PROFILES[profile]
        ]

    if not test_files:
        print(
            f"FATAL: tools-suite (profile={profile}) discovered 0 test modules under tools/tests/",
            file=sys.stderr,
        )
        return 1

    ensure_research_paths()
    tools_dir_str = str(repo_root / "tools")
    for p in (str(repo_root), tools_dir_str):
        if p not in sys.path:
            sys.path.insert(0, p)

    profile_env = TOOLS_PROFILE_ENV.get(profile, {})
    orig_env = {key: os.environ.get(key) for key in profile_env}
    orig_cwd = os.getcwd()
    try:
        for key, value in profile_env.items():
            os.environ[key] = value
        os.chdir(str(repo_root))
        print(
            f"=== DISCOVERED {len(test_files)} TOOLS TEST MODULE(S) (profile={profile}) ==="
        )
        for tf in test_files:
            try:
                rel_display = tf.relative_to(repo_root).as_posix()
            except ValueError:
                rel_display = str(tf)
            print(f"  - {rel_display}")

        loader = unittest.TestLoader()
        suites: list[unittest.TestSuite] = []
        for tf in test_files:
            mod = _load_tools_test_module(tf, repo_root=repo_root)
            suites.append(loader.loadTestsFromModule(mod))

        all_suite = unittest.TestSuite(suites)
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(all_suite)
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute tools test suite (profile={profile}): {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)
        for key, orig_val in orig_env.items():
            if orig_val is not None:
                os.environ[key] = orig_val
            else:
                os.environ.pop(key, None)

    skipped = list(getattr(result, "skipped", []))
    if skipped:
        print(
            f"=== TOOLS SUITE SKIPS ({len(skipped)} skipped in profile={profile}) ==="
        )
        for test_case, reason in skipped:
            print(f"  - SKIP {test_case}: {str(reason).strip()}")

    allowlist = list(TOOLS_PROFILE_ALLOWED_SKIPS.get(profile, ()))
    if extra_allowed_skips:
        allowlist.extend(extra_allowed_skips)
    allow_any_skips = bool(allowlist)

    gate_label = f"Tools test suite ({plat}, profile={profile})"
    passed, msg = validate_test_result(
        result,
        gate_label=gate_label,
        min_tests=max(1, min_tests if min_tests is not None else 1),
        allowed_skips=allowlist,
        allow_any_skips=allow_any_skips,
    )
    print(msg, file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


def run_tools_unit_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs tools/test_*.py suites plus e2e_security smoke tests with zero skips."""
    return _run_file_based_suite(
        mode="tools-unit-suite",
        platform_name=platform_name,
        min_tests=min_tests,
        verbosity=verbosity,
        timeout_seconds=timeout_seconds,
        repo_root=repo_root,
        discover_fn=discover_tools_unit_test_files,
        load_module_fn=_load_root_unit_test_module,
        empty_discovery_msg=(
            "FATAL: tools-unit-suite discovered 0 Python test modules under tools/"
        ),
        discovered_heading="TOOLS UNIT TEST MODULE(S)",
        failure_context="tools unit test suite",
        gate_label_prefix="Tools unit test suite",
    )


_NODE_TAP_COUNTER_RE = re.compile(
    r"^# (tests|pass|fail|cancelled|skipped|todo) (\d+)\s*$",
    re.MULTILINE,
)


def parse_node_tap_summary(output: str) -> dict[str, int]:
    """Parse top-level TAP summary counters emitted by `node --test --test-reporter=tap`."""
    counts: dict[str, int] = {}
    for match in _NODE_TAP_COUNTER_RE.finditer(output):
        counts[match.group(1)] = int(match.group(2))
    return counts


def _remaining_timeout(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    return max(0.001, deadline - time.monotonic())


def run_js_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs all Node.js .mjs and tools/test_*_js.js suites with zero skips."""
    plat = normalize_platform(platform_name)
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["js-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    floor = get_min_tests_floor("js-suite", plat, min_tests=min_tests)

    mjs_files = discover_mjs_test_files(repo_root=repo_root)
    tools_js_files = discover_tools_js_test_files(repo_root=repo_root)
    total_suites = len(mjs_files) + len(tools_js_files)

    if not mjs_files:
        print(
            "FATAL: js-suite discovered 0 Node.js .mjs test suites under "
            "tests/ and research/tests/",
            file=sys.stderr,
        )
        return 1
    if not tools_js_files:
        print(
            "FATAL: js-suite discovered 0 standalone tests/ui/test_*_js.js scripts",
            file=sys.stderr,
        )
        return 1
    if total_suites < max(1, floor):
        print(
            f"FATAL: Node.js test suite ({plat}) discovered {total_suites} suite(s), "
            f"below required minimum floor of {max(1, floor)}",
            file=sys.stderr,
        )
        return 1

    node_bin = shutil.which("node")
    if not node_bin:
        print("FATAL: node executable not found in PATH", file=sys.stderr)
        return 1

    def _rel_display(path: Path) -> str:
        try:
            return path.relative_to(repo_root).as_posix()
        except ValueError:
            return str(path)

    print(
        f"=== DISCOVERED {total_suites} NODE.JS TEST SUITE(S) "
        f"({len(mjs_files)} .mjs, {len(tools_js_files)} tests/ui/test_*_js.js) ==="
    )
    for path in (*mjs_files, *tools_js_files):
        print(f"  - {_rel_display(path)}")

    deadline = time.monotonic() + effective_timeout if effective_timeout > 0 else None

    # 1. Execute all discovered .mjs suites via `node --test --test-reporter=tap`.
    mjs_cmd = [node_bin, "--test", "--test-reporter=tap", *(str(p) for p in mjs_files)]
    try:
        mjs_proc = subprocess.run(
            mjs_cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_remaining_timeout(deadline),
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(
            f"FATAL: Node.js .mjs test runner timed out after {effective_timeout}s",
            file=sys.stderr,
        )
        return 1
    except OSError as exc:
        print(
            f"FATAL: Failed to execute Node.js .mjs test runner: {exc}",
            file=sys.stderr,
        )
        return 1

    if verbosity > 0 or mjs_proc.returncode != 0:
        if mjs_proc.stdout:
            print(mjs_proc.stdout, end="" if mjs_proc.stdout.endswith("\n") else "\n")
        if mjs_proc.stderr:
            print(
                mjs_proc.stderr,
                end="" if mjs_proc.stderr.endswith("\n") else "\n",
                file=sys.stderr,
            )

    if mjs_proc.returncode != 0:
        print(
            f"FATAL: Node.js .mjs test suites failed with exit code {mjs_proc.returncode}",
            file=sys.stderr,
        )
        return 1

    tap_summary = parse_node_tap_summary(mjs_proc.stdout or "")
    mjs_tests = tap_summary.get("tests", 0)
    mjs_fail = tap_summary.get("fail", 0)
    mjs_cancelled = tap_summary.get("cancelled", 0)
    mjs_skipped = tap_summary.get("skipped", 0)
    mjs_todo = tap_summary.get("todo", 0)

    if mjs_tests <= 0:
        print(
            "FATAL: Node.js .mjs test runner reported 0 executed tests in TAP summary",
            file=sys.stderr,
        )
        return 1
    if mjs_fail > 0 or mjs_cancelled > 0:
        print(
            f"FATAL: Node.js .mjs test runner reported failures "
            f"(fail={mjs_fail}, cancelled={mjs_cancelled})",
            file=sys.stderr,
        )
        return 1
    if mjs_skipped > 0 or mjs_todo > 0:
        print(
            f"FATAL: Node.js .mjs test runner recorded skipped/todo test(s), "
            f"but zero skips are allowed (skipped={mjs_skipped}, todo={mjs_todo})",
            file=sys.stderr,
        )
        return 1

    # 2. Execute each standalone tools/test_*_js.js script via `node`.
    for script in tools_js_files:
        rel_script = _rel_display(script)
        if deadline is not None and time.monotonic() >= deadline:
            print(
                f"FATAL: Node.js test suite timed out after {effective_timeout}s "
                f"before running {rel_script}",
                file=sys.stderr,
            )
            return 1
        if verbosity > 0:
            print(f"--- Running {rel_script} ---")
        try:
            proc = subprocess.run(
                [node_bin, str(script)],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_remaining_timeout(deadline),
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(
                f"FATAL: Standalone Node.js suite {rel_script} timed out "
                f"(budget={effective_timeout}s)",
                file=sys.stderr,
            )
            return 1
        except OSError as exc:
            print(
                f"FATAL: Failed to execute standalone Node.js suite {rel_script}: {exc}",
                file=sys.stderr,
            )
            return 1

        if verbosity > 0 or proc.returncode != 0:
            if proc.stdout:
                print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n")
            if proc.stderr:
                print(
                    proc.stderr,
                    end="" if proc.stderr.endswith("\n") else "\n",
                    file=sys.stderr,
                )

        if proc.returncode != 0:
            print(
                f"FATAL: Standalone Node.js suite {rel_script} failed with exit code "
                f"{proc.returncode}",
                file=sys.stderr,
            )
            return 1

    print(
        f"SUCCESS: Node.js test suite ({plat}) passed "
        f"({total_suites} suites: {len(mjs_files)} .mjs [{mjs_tests} tests, 0 skipped], "
        f"{len(tools_js_files)} standalone scripts)."
    )
    return 0


def _format_traceback_summary(tb: str) -> str:
    """Formats the tail of a unittest traceback into a single-line GitHub Actions annotation message."""
    return " | ".join(tb.strip().splitlines()[-4:])[:500]


def _emit_github_error_annotations(
    result: unittest.TestResult,
    *,
    title_prefix: str,
    allowed_skips: Sequence[str] | None = None,
    allow_any_skips: bool = False,
) -> None:
    """Emits GitHub Actions ::error annotations for failures, errors, and unauthorized skips."""
    for test, tb in list(result.failures) + list(result.errors):
        msg = _format_traceback_summary(tb)
        print(f"::error title={title_prefix} {test}::{msg}")

    allowlist = tuple(allowed_skips or ())
    for test, reason in getattr(result, "skipped", []):
        reason_str = str(reason).strip()
        if allow_any_skips and any(allowed in reason_str for allowed in allowlist):
            continue
        print(f"::error title={title_prefix} skipped {test}::{reason_str}")


def run_terminal_security_suite(
    *,
    min_tests: int | None = None,
    extra_allowed_skips: Sequence[str] | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
) -> int:
    """Runs terminal and desktop security regression suites under research/ with zero-skip enforcement."""
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["terminal-security-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    ensure_research_paths()
    floor = max(1, min_tests if min_tests is not None else 1)
    allowlist = tuple(extra_allowed_skips or ())
    allow_any_skips = bool(allowlist)

    orig_cwd = os.getcwd()
    try:
        os.chdir(str(RESEARCH_DIR))
        loader = unittest.TestLoader()
        suite = unittest.TestSuite(
            [loader.loadTestsFromName(mod) for mod in TERMINAL_SECURITY_MODULES]
        )
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(suite)
    except Exception as exc:
        msg = f"FATAL: Failed to load or execute terminal/desktop security suite: {exc}"
        print(f"::error title=terminal_security_suite::{msg}")
        print(msg, file=sys.stderr)
        return 1
    finally:
        os.chdir(orig_cwd)

    passed, msg = validate_test_result(
        result,
        gate_label="Terminal & desktop security suite",
        min_tests=floor,
        allowed_skips=allowlist,
        allow_any_skips=allow_any_skips,
    )
    if not passed:
        _emit_github_error_annotations(
            result,
            title_prefix="terminal_security_suite",
            allowed_skips=allowlist,
            allow_any_skips=allow_any_skips,
        )
    print(msg, file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


def run_packaging_suite(
    *,
    module_name: str,
    min_tests: int | None = None,
    extra_allowed_skips: Sequence[str] | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Runs a named packaging test module under tools/ with ::error annotations and skip enforcement."""
    if module_name not in PACKAGING_MODULES:
        print(
            f"FATAL: Unknown packaging module '{module_name}' "
            f"(expected one of: {', '.join(PACKAGING_MODULES)})",
            file=sys.stderr,
        )
        return 1

    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["packaging-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    tools_dir = str(repo_root / "tools")
    tools_tests_dir = str(repo_root / "tools" / "tests")
    for p in (str(repo_root), tools_dir, tools_tests_dir):
        if p not in sys.path:
            sys.path.insert(0, p)

    floor = max(1, min_tests if min_tests is not None else 1)
    allowlist = tuple(extra_allowed_skips or ())
    allow_any_skips = bool(allowlist)

    orig_cwd = os.getcwd()
    try:
        os.chdir(str(repo_root))
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(module_name)
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(suite)
    except Exception as exc:
        msg = f"FATAL: Failed to load or execute {module_name}: {exc}"
        print(f"::error title={module_name}::{msg}")
        print(msg, file=sys.stderr)
        return 1
    finally:
        os.chdir(orig_cwd)

    passed, msg = validate_test_result(
        result,
        gate_label=f"Packaging suite ({module_name})",
        min_tests=floor,
        allowed_skips=allowlist,
        allow_any_skips=allow_any_skips,
    )
    if not passed:
        _emit_github_error_annotations(
            result,
            title_prefix=module_name,
            allowed_skips=allowlist,
            allow_any_skips=allow_any_skips,
        )
    print(msg, file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


def run_js_import_boundaries_guard(repo_root: Path = REPO_ROOT) -> int:
    """Runs the desktop UI ES module boundary & cycle guard."""
    guard_path = repo_root / "tools" / "check_js_import_boundaries.py"
    if not guard_path.is_file():
        print(
            f"FATAL: JS import boundaries guard not found at {guard_path}",
            file=sys.stderr,
        )
        return 1
    spec = importlib.util.spec_from_file_location(
        "check_js_import_boundaries", guard_path
    )
    if spec is None or spec.loader is None:
        print(
            f"FATAL: Unable to load JS import boundaries guard from {guard_path}",
            file=sys.stderr,
        )
        return 1
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return int(mod.main(["--repo-root", str(repo_root)]))


def run_playwright_waits_guard(repo_root: Path = REPO_ROOT) -> int:
    """Runs the AST Playwright deterministic-wait lint guard across discovered browser tests."""
    guard_path = repo_root / "tools" / "check_playwright_waits.py"
    if not guard_path.is_file():
        print(
            f"FATAL: Playwright waits guard not found at {guard_path}",
            file=sys.stderr,
        )
        return 1
    spec = importlib.util.spec_from_file_location("check_playwright_waits", guard_path)
    if spec is None or spec.loader is None:
        print(
            f"FATAL: Unable to load Playwright waits guard from {guard_path}",
            file=sys.stderr,
        )
        return 1
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return int(mod.main(["--repo-root", str(repo_root)]))


def run_test_sleep_ratchet_guard(repo_root: Path = REPO_ROOT) -> int:
    """Runs the AST non-browser test time.sleep() baseline ratchet guard."""
    guard_path = repo_root / "tools" / "check_test_sleep_ratchet.py"
    if not guard_path.is_file():
        print(
            f"FATAL: Test sleep ratchet guard not found at {guard_path}",
            file=sys.stderr,
        )
        return 1
    spec = importlib.util.spec_from_file_location(
        "check_test_sleep_ratchet", guard_path
    )
    if spec is None or spec.loader is None:
        print(
            f"FATAL: Unable to load test sleep ratchet guard from {guard_path}",
            file=sys.stderr,
        )
        return 1
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return int(mod.main(["--repo-root", str(repo_root)]))


def discover_all_floored_counts(
    repo_root: Path = REPO_ROOT,
) -> dict[str, dict[str, int]]:
    """Discovers live test counts for every floored gate mode across win32 and linux."""
    ensure_research_paths()
    orig_cwd = os.getcwd()
    orig_modules = dict(sys.modules)
    loader = unittest.TestLoader()
    research_dir = repo_root / "research"
    try:
        os.chdir(str(research_dir))
        full_count = loader.discover("tests").countTestCases()
        differential_count = unittest.TestSuite(
            [loader.loadTestsFromName(mod) for mod in DIFFERENTIAL_MODULES]
        ).countTestCases()
        sandbox_counts = {
            "win32": loader.loadTestsFromName(
                "tests.test_sandbox_win32"
            ).countTestCases(),
            "linux": loader.loadTestsFromName(
                "tests.test_sandbox_linux"
            ).countTestCases(),
        }

        os.chdir(str(repo_root))
        browser_count = sum(
            loader.loadTestsFromModule(
                _load_browser_test_module(tf, repo_root=repo_root)
            ).countTestCases()
            for tf in discover_browser_test_files(repo_root=repo_root)
        )
        root_unit_count = sum(
            loader.loadTestsFromModule(
                _load_root_unit_test_module(tf, repo_root=repo_root)
            ).countTestCases()
            for tf in discover_root_unit_test_files(repo_root=repo_root)
        )
        desktop_scripts_count = sum(
            loader.loadTestsFromModule(
                _load_desktop_scripts_test_module(tf, repo_root=repo_root)
            ).countTestCases()
            for tf in discover_desktop_scripts_test_files(repo_root=repo_root)
        )
        desktop_unit_count = sum(
            loader.loadTestsFromModule(
                _load_desktop_unit_test_module(tf, repo_root=repo_root)
            ).countTestCases()
            for tf in discover_desktop_unit_test_files(repo_root=repo_root)
        )
        tools_unit_count = sum(
            loader.loadTestsFromModule(
                _load_root_unit_test_module(tf, repo_root=repo_root)
            ).countTestCases()
            for tf in discover_tools_unit_test_files(repo_root=repo_root)
        )
    finally:
        os.chdir(orig_cwd)
        for mod_name in list(sys.modules):
            if mod_name not in orig_modules:
                sys.modules.pop(mod_name, None)
        for mod_name, mod_obj in orig_modules.items():
            if sys.modules.get(mod_name) is not mod_obj:
                sys.modules[mod_name] = mod_obj

    js_suite_count = len(discover_js_test_files(repo_root=repo_root))
    return {
        "sandbox-suite": sandbox_counts,
        "full-suite": {"win32": full_count, "linux": full_count},
        "differential": {"win32": differential_count, "linux": differential_count},
        "browser-suite": {"win32": browser_count, "linux": browser_count},
        "root-unit-suite": {"win32": root_unit_count, "linux": root_unit_count},
        "desktop-scripts": {
            "win32": desktop_scripts_count,
            "linux": desktop_scripts_count,
        },
        "desktop-unit-suite": {
            "win32": desktop_unit_count,
            "linux": desktop_unit_count,
        },
        "tools-unit-suite": {"win32": tools_unit_count, "linux": tools_unit_count},
        "js-suite": {"win32": js_suite_count, "linux": js_suite_count},
    }


def refresh_floors_manifest(
    manifest_path: Path = FLOORS_MANIFEST_PATH,
    repo_root: Path = REPO_ROOT,
) -> dict[str, dict[str, int]]:
    """Refreshes tools/ci_gate_floors.json from current live discovered counts."""
    discovered = discover_all_floored_counts(repo_root=repo_root)
    payload = {
        "schema_version": FLOORS_SCHEMA_VERSION,
        "floors": discovered,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )
    return discovered


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Unified CI gate runner for Project HUGUR "
            "(sandbox-probe, sandbox-suite, full-suite, differential, "
            "browser-suite, playwright-waits, test-sleep-ratchet, "
            "js-import-boundaries, root-unit-suite, desktop-scripts, "
            "desktop-unit-suite, tools-suite, tools-unit-suite, js-suite, "
            "terminal-security-suite, packaging-suite)."
        )
    )
    parser.add_argument(
        "mode",
        nargs="?",
        choices=(
            "sandbox-probe",
            "sandbox-suite",
            "full-suite",
            "differential",
            "browser-suite",
            "playwright-waits",
            "test-sleep-ratchet",
            "js-import-boundaries",
            "root-unit-suite",
            "desktop-scripts",
            "desktop-unit-suite",
            "tools-suite",
            "tools-unit-suite",
            "js-suite",
            "terminal-security-suite",
            "packaging-suite",
        ),
        help="CI gate mode to execute (optional when --refresh-floors is set).",
    )
    parser.add_argument(
        "--refresh-floors",
        action="store_true",
        help="Discover live test counts for all floored modes and write tools/ci_gate_floors.json.",
    )
    parser.add_argument(
        "--module",
        default="",
        help="Named packaging test module under tools/ (required for packaging-suite).",
    )
    parser.add_argument(
        "--platform",
        default="auto",
        choices=("auto", "win32", "linux"),
        help="Target platform policy (default: auto-detected from sys.platform).",
    )
    parser.add_argument(
        "--profile",
        default="all",
        choices=("all", *sorted(TOOLS_SUITE_PROFILES)),
        help="Target CI profile for tools-suite mode (default: all).",
    )
    parser.add_argument(
        "--min-tests",
        type=int,
        default=None,
        help="Optional override for minimum required test count floor.",
    )
    parser.add_argument(
        "--allow-skip",
        action="append",
        default=[],
        help="Additional allowed skip reason substring (may be repeated).",
    )
    parser.add_argument(
        "--verbosity",
        type=int,
        default=2,
        help="unittest runner verbosity (default: 2).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=_non_negative_int,
        default=None,
        help=(
            "Optional suite timeout in seconds (0 disables the timeout guard; "
            "defaults: sandbox-suite=600, full-suite=1200, differential=600, "
            "browser-suite=1500, root-unit-suite=600, desktop-scripts=300, "
            "desktop-unit-suite=300, tools-suite=600, tools-unit-suite=600, "
            "js-suite=300, terminal-security-suite=600, packaging-suite=600)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.refresh_floors:
        try:
            refreshed = refresh_floors_manifest()
        except Exception as exc:
            print(f"FATAL: Failed to refresh floor manifest: {exc}", file=sys.stderr)
            return 1
        print(
            f"SUCCESS: Refreshed {FLOORS_MANIFEST_PATH.relative_to(REPO_ROOT).as_posix()} "
            f"for {len(refreshed)} gate modes."
        )
        return 0

    if not args.mode:
        parser.error("the following arguments are required: mode (or --refresh-floors)")

    if args.mode == "sandbox-probe":
        return run_sandbox_probe(platform_name=args.platform)
    if args.mode == "sandbox-suite":
        return run_sandbox_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "full-suite":
        return run_full_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            extra_allowed_skips=args.allow_skip,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "differential":
        return run_differential(
            platform_name=args.platform,
            min_tests=args.min_tests,
            extra_allowed_skips=args.allow_skip,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "browser-suite":
        return run_browser_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "playwright-waits":
        return run_playwright_waits_guard()
    if args.mode == "test-sleep-ratchet":
        return run_test_sleep_ratchet_guard()
    if args.mode == "js-import-boundaries":
        return run_js_import_boundaries_guard()
    if args.mode == "root-unit-suite":
        return run_root_unit_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "desktop-scripts":
        return run_desktop_scripts_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "desktop-unit-suite":
        return run_desktop_unit_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "tools-suite":
        return run_tools_suite(
            platform_name=args.platform,
            profile=args.profile,
            min_tests=args.min_tests,
            extra_allowed_skips=args.allow_skip,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "tools-unit-suite":
        return run_tools_unit_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "js-suite":
        return run_js_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "terminal-security-suite":
        return run_terminal_security_suite(
            min_tests=args.min_tests,
            extra_allowed_skips=args.allow_skip,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )
    if args.mode == "packaging-suite":
        if not args.module:
            print("FATAL: packaging-suite requires --module <name>", file=sys.stderr)
            return 2
        return run_packaging_suite(
            module_name=args.module,
            min_tests=args.min_tests,
            extra_allowed_skips=args.allow_skip,
            verbosity=args.verbosity,
            timeout_seconds=args.timeout_seconds,
        )

    print(f"FATAL: Unknown gate mode: {args.mode}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
