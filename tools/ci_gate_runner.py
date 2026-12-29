#!/usr/bin/env python3
"""
Unified CI Gate Runner for Project HUGUR (PAI).

Centralizes Windows and Linux CI test gates into one stdlib-only runner with
structured pass (0) and fail (1) exit codes across eight gate modes:

- sandbox-probe: Verifies live OS containment boundaries (Win32 AppContainer /
  Linux Bubblewrap) and fails closed if host isolation is broken.
- sandbox-suite: Executes platform sandbox adversarial test suite
  (`tests.test_sandbox_win32` on Windows, `tests.test_sandbox_linux` on Linux)
  and requires zero skips with per-platform minimum test floors
  (`>= 25` on Windows, `>= 22` on Linux).
- full-suite: Runs the full `research/tests` unittest discovery with per-platform
  minimum test floors (`>= 2000`) and narrowly scoped OS-specific skip allowlists.
- differential: Runs Rust-vs-Python differential suites under both
  `PAI_USE_RUST_CORE=0` and `PAI_USE_RUST_CORE=1` with minimum test floors
  (`>= 90`) and explicit skip allowlists.
- browser-suite: Discovers all Playwright browser test modules under
  `research/tests/` and `tests/`, sets `HUGUR_REQUIRE_BROWSER_TESTS=1`,
  enforces zero skips, and enforces a minimum test floor (`>= 270`).
- root-unit-suite: Discovers all non-Playwright Python unit test modules under
  root `tests/` (excluding `tests/e2e_security/`), loads them by file path,
  enforces zero skips, and enforces a minimum test floor (`>= 120`).
- tools-unit-suite: Discovers `tools/test_*.py` suites (excluding dedicated-job
  packaging/OS-specific suites) plus `tests/e2e_security/test_harness_smoke.py`,
  enforces zero skips, and enforces a minimum test floor (`>= 180`).
- js-suite: Discovers Node.js `.mjs` suites under `tests/` and `research/tests/`
  plus standalone `tools/test_*_js.js` scripts (excluding Python-wrapped and
  dedicated-step scripts), enforces zero skips, and enforces a minimum suite
  floor (`>= 10`).
"""

from __future__ import annotations

import argparse
import ast
import faulthandler
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import unittest
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
TESTS_DIR = RESEARCH_DIR / "tests"
ROOT_TESTS_DIR = REPO_ROOT / "tests"
TOOLS_DIR = REPO_ROOT / "tools"

# Default minimum test floors per gate mode and platform.
DEFAULT_MIN_TESTS: dict[str, dict[str, int]] = {
    "sandbox-suite": {
        "win32": 25,
        "linux": 22,
    },
    "full-suite": {
        "win32": 2000,
        "linux": 2000,
    },
    "differential": {
        "win32": 90,
        "linux": 90,
    },
    "browser-suite": {
        "win32": 270,
        "linux": 270,
    },
    "root-unit-suite": {
        "win32": 120,
        "linux": 120,
    },
    "tools-unit-suite": {
        "win32": 180,
        "linux": 180,
    },
    "js-suite": {
        "win32": 10,
        "linux": 10,
    },
}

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
    "browser-suite": 600,
    "root-unit-suite": 600,
    "tools-unit-suite": 600,
    "js-suite": 600,
}

# Explicit exclusion registry for tools-unit-suite: packaging, OS-specific,
# or dedicated-job suites that stay in their dedicated CI jobs.
TOOLS_UNIT_EXCLUDED_FILES: dict[str, str] = {
    "tools/test_build_payload.py": "dedicated packaging-ci / linux-portability job",
    "tools/test_check_unsafe_isolation.py": "dedicated rust-core / linux-portability job",
    "tools/test_ci_gate_workflow.py": "dedicated ci-gate workflow meta-test job",
    "tools/test_installer_p5.py": "dedicated Windows packaging-ci job",
    "tools/test_launcher_and_zip.py": "dedicated Windows packaging-ci job",
    "tools/test_rust_verifier_e2e.py": "dedicated packaging-ci / linux-portability job",
    "tools/test_shadow_ba_gate.py": "dedicated Shadow BA & BB gate step",
    "tools/test_ui_stylelint_gate.py": "dedicated ui-stylelint job (requires tools/stylelint/node_modules)",
}

# Explicit exclusion registry for standalone tools/test_*_js.js scripts:
# scripts already executed via Python unittest wrappers or dedicated CI steps.
TOOLS_JS_EXCLUDED_FILES: dict[str, str] = {
    "tools/test_a11y_live_js.js": "wrapped by research/tests/test_desktop_a11y_live.py",
    "tools/test_bridge_poller_store_js.js": "wrapped by research/tests/test_desktop_security.py",
    "tools/test_chat_find_bar_js.js": "wrapped by desktop/scripts/test_chat_find_bar.py",
    "tools/test_dictation_audio_a11y_js.js": "wrapped by research/tests/test_desktop_a11y_live.py",
    "tools/test_header_model_memory_popover_js.js": "wrapped by desktop/scripts/test_header_model_memory_popover.py",
    "tools/test_mcp_app_host_js.js": "dedicated T50 MCP App Host CSP step in windows-ci.yml",
    "tools/test_virtual_office_a11y_js.js": "wrapped by research/tests/test_desktop_a11y_live.py",
}

# Explicit exclusion registry for **/test_*.mjs files (empty by default).
JS_MJS_EXCLUDED_FILES: dict[str, str] = {}

_AUDIT_IGNORED_DIRS: frozenset[str] = frozenset(
    {".git", "node_modules", "target", "dist", "__pycache__", ".venv", "venv"}
)

DIFFERENTIAL_MODULES: tuple[str, ...] = (
    "test_bridge_differential",
    "test_ingest_differential",
    "test_updater_differential",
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
    """Return True if a Python test file imports playwright or playwright_test_helper."""
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError):
        return False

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
    """Discover all Playwright test modules under research/tests/ and tests/."""
    discovered: list[Path] = []
    search_dirs = (
        repo_root / "research" / "tests",
        repo_root / "tests",
    )
    for base_dir in search_dirs:
        if not base_dir.is_dir():
            continue
        for candidate in sorted(base_dir.rglob("test_*.py")):
            if "__pycache__" in candidate.parts:
                continue
            if is_playwright_test_file(candidate):
                discovered.append(candidate)
    return discovered


def discover_root_unit_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover all non-Playwright Python test modules under root tests/, excluding tests/e2e_security/."""
    root_tests_dir = repo_root / "tests"
    if not root_tests_dir.is_dir():
        return []
    discovered: list[Path] = []
    for candidate in sorted(root_tests_dir.rglob("test_*.py")):
        rel_parts = candidate.relative_to(root_tests_dir).parts
        if "__pycache__" in rel_parts or "e2e_security" in rel_parts:
            continue
        if not is_playwright_test_file(candidate):
            discovered.append(candidate)
    return discovered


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
    """Discover tools/test_*.py (excluding dedicated-job suites) plus e2e_security smoke tests."""
    discovered: list[Path] = []
    tools_dir = repo_root / "tools"
    if tools_dir.is_dir():
        for candidate in sorted(tools_dir.rglob("test_*.py")):
            rel_parts = candidate.relative_to(tools_dir).parts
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


def discover_js_mjs_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover Node.js .mjs test suites under root tests/ and research/tests/."""
    discovered: list[Path] = []
    search_roots = (
        (repo_root / "tests", True),
        (repo_root / "research" / "tests", False),
    )
    for base_dir, exclude_e2e_security in search_roots:
        if not base_dir.is_dir():
            continue
        for candidate in sorted(base_dir.rglob("test_*.mjs")):
            rel_parts = candidate.relative_to(base_dir).parts
            if "__pycache__" in rel_parts or "node_modules" in rel_parts:
                continue
            if exclude_e2e_security and "e2e_security" in rel_parts:
                continue
            rel_posix = candidate.relative_to(repo_root).as_posix()
            if rel_posix in JS_MJS_EXCLUDED_FILES:
                continue
            discovered.append(candidate)
    return discovered


def discover_standalone_js_test_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Discover standalone tools/test_*_js.js scripts not already wrapped or in dedicated steps."""
    tools_dir = repo_root / "tools"
    if not tools_dir.is_dir():
        return []
    discovered: list[Path] = []
    for candidate in sorted(tools_dir.rglob("test_*_js.js")):
        rel_parts = candidate.relative_to(tools_dir).parts
        if "__pycache__" in rel_parts or "node_modules" in rel_parts:
            continue
        rel_posix = candidate.relative_to(repo_root).as_posix()
        if rel_posix in TOOLS_JS_EXCLUDED_FILES:
            continue
        discovered.append(candidate)
    return discovered


def audit_tools_and_js_test_coverage(
    repo_root: Path = REPO_ROOT,
    *,
    discovered_tools_unit: Sequence[Path] | None = None,
    discovered_standalone_js: Sequence[Path] | None = None,
    discovered_mjs: Sequence[Path] | None = None,
) -> list[str]:
    """Verify every tools/test_*.py, tools/test_*_js.js, and **/test_*.mjs file is covered or excluded."""
    violations: list[str] = []

    tools_unit_paths = (
        discover_tools_unit_test_files(repo_root)
        if discovered_tools_unit is None
        else list(discovered_tools_unit)
    )
    tools_unit_rel = {p.relative_to(repo_root).as_posix() for p in tools_unit_paths}

    standalone_js_paths = (
        discover_standalone_js_test_files(repo_root)
        if discovered_standalone_js is None
        else list(discovered_standalone_js)
    )
    standalone_js_rel = {
        p.relative_to(repo_root).as_posix() for p in standalone_js_paths
    }

    mjs_paths = (
        discover_js_mjs_test_files(repo_root)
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
                    "(not discovered by tools-unit-suite or listed in TOOLS_UNIT_EXCLUDED_FILES)"
                )

        for candidate in sorted(tools_dir.rglob("test_*_js.js")):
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


def _load_browser_test_module(
    test_file: Path, repo_root: Path = REPO_ROOT
) -> ModuleType:
    """Load a discovered browser test file by path to avoid research/tests vs tests/ shadowing."""
    mod_name = _browser_test_module_name(test_file, repo_root=repo_root)
    spec = importlib.util.spec_from_file_location(mod_name, test_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {test_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def _load_root_unit_test_module(
    test_file: Path, repo_root: Path = REPO_ROOT
) -> ModuleType:
    """Load a discovered root unit test file by path to avoid tests/ vs research/tests/ shadowing."""
    rel = test_file.relative_to(repo_root)
    mod_name = ".".join(rel.with_suffix("").parts)
    spec = importlib.util.spec_from_file_location(mod_name, test_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {test_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def validate_test_result(
    result: unittest.TestResult,
    *,
    gate_label: str,
    min_tests: int,
    allowed_skips: Sequence[str] | None = None,
    allow_any_skips: bool = True,
) -> tuple[bool, str]:
    """
    Validates a unittest.TestResult against failure/error, test floor, and skip policies.
    Returns (passed, summary_message).
    """
    if not result.wasSuccessful():
        return (
            False,
            f"FATAL: {gate_label} failed "
            f"(failures={len(result.failures)}, errors={len(result.errors)}, ran={result.testsRun})",
        )

    if result.testsRun == 0 or result.testsRun < min_tests:
        return (
            False,
            f"FATAL: {gate_label} executed {result.testsRun} test(s), "
            f"below required minimum floor of {min_tests}",
        )

    skipped = list(getattr(result, "skipped", []))
    if not allow_any_skips:
        if skipped:
            details = "; ".join(
                f"{tc}: {str(reason).strip()}" for tc, reason in skipped
            )
            return (
                False,
                f"FATAL: {gate_label} recorded {len(skipped)} skipped test(s), "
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
                f"FATAL: {gate_label} recorded {len(unauthorized)} unauthorized skip(s): "
                + "; ".join(unauthorized),
            )

    return (
        True,
        f"SUCCESS: {gate_label} passed ({result.testsRun} tests run, {len(skipped)} allowed skips).",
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

    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["sandbox-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    floor = (
        min_tests if min_tests is not None else DEFAULT_MIN_TESTS["sandbox-suite"][plat]
    )
    orig_cwd = os.getcwd()
    try:
        os.chdir(str(RESEARCH_DIR))
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromName(module_name)
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(suite)
    except Exception as exc:
        print(f"FATAL: Failed to load or execute {module_name}: {exc}", file=sys.stderr)
        return 1
    finally:
        os.chdir(orig_cwd)

    passed, msg = validate_test_result(
        result,
        gate_label=label,
        min_tests=max(1, floor),
        allow_any_skips=False,
    )
    print(msg, file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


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

    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["full-suite"]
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
    floor = (
        min_tests if min_tests is not None else DEFAULT_MIN_TESTS["full-suite"][plat]
    )
    allowlist = list(FULL_SUITE_ALLOWED_SKIPS[plat])
    if extra_allowed_skips:
        allowlist.extend(extra_allowed_skips)

    orig_cwd = os.getcwd()
    before_bridge_state: dict[str, object] = {}
    after_bridge_state: dict[str, object] = {}
    try:
        os.chdir(str(RESEARCH_DIR))
        loader = unittest.TestLoader()
        suite = loader.discover("tests")
        before_bridge_state = snapshot_bridge_state()
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(suite)
        after_bridge_state = snapshot_bridge_state()
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute full test suite: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)

    gate_label = f"Full test suite ({plat})"
    passed, msg = validate_test_result(
        result,
        gate_label=gate_label,
        min_tests=floor,
        allowed_skips=allowlist,
        allow_any_skips=True,
    )
    print(msg, file=sys.stdout if passed else sys.stderr)
    drift = diff_bridge_state(before_bridge_state, after_bridge_state)
    if drift:
        print(
            f"FATAL: {gate_label} detected bridge flag state drift: "
            + "; ".join(drift),
            file=sys.stderr,
        )
        return 1
    return 0 if passed else 1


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

    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["differential"]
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
    floor = (
        min_tests if min_tests is not None else DEFAULT_MIN_TESTS["differential"][plat]
    )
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
            before_bridge_state = snapshot_bridge_state()
            runner = unittest.TextTestRunner(verbosity=verbosity)
            with _suite_timeout_guard(effective_timeout):
                result = runner.run(all_suite)
            after_bridge_state = snapshot_bridge_state()

            gate_label = f"Differential suite ({plat}, PAI_USE_RUST_CORE={flag_val})"
            passed, msg = validate_test_result(
                result,
                gate_label=gate_label,
                min_tests=floor,
                allowed_skips=allowlist,
                allow_any_skips=True,
            )
            print(msg, file=sys.stdout if passed else sys.stderr)
            drift = diff_bridge_state(before_bridge_state, after_bridge_state)
            if drift:
                print(
                    f"FATAL: {gate_label} detected bridge flag state drift: "
                    + "; ".join(drift),
                    file=sys.stderr,
                )
                return 1
            if not passed:
                return 1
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
    plat = normalize_platform(platform_name)
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["browser-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    floor = (
        min_tests
        if min_tests is not None
        else DEFAULT_MIN_TESTS["browser-suite"].get(
            plat, min(DEFAULT_MIN_TESTS["browser-suite"].values())
        )
    )
    test_files = discover_browser_test_files(repo_root=repo_root)
    if not test_files:
        print(
            "FATAL: browser-suite discovered 0 Playwright test modules under "
            "research/tests/ and tests/",
            file=sys.stderr,
        )
        return 1

    ensure_research_paths()
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    orig_cwd = os.getcwd()
    orig_require = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS")
    try:
        os.environ["HUGUR_REQUIRE_BROWSER_TESTS"] = "1"
        os.chdir(str(repo_root))
        print(f"=== DISCOVERED {len(test_files)} PLAYWRIGHT BROWSER TEST MODULE(S) ===")
        for tf in test_files:
            try:
                rel_display = tf.relative_to(repo_root).as_posix()
            except ValueError:
                rel_display = str(tf)
            print(f"  - {rel_display}")

        loader = unittest.TestLoader()
        suites: list[unittest.TestSuite] = []
        for tf in test_files:
            mod = _load_browser_test_module(tf, repo_root=repo_root)
            suites.append(loader.loadTestsFromModule(mod))

        all_suite = unittest.TestSuite(suites)
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(all_suite)
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute browser test suite: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)
        if orig_require is not None:
            os.environ["HUGUR_REQUIRE_BROWSER_TESTS"] = orig_require
        else:
            os.environ.pop("HUGUR_REQUIRE_BROWSER_TESTS", None)

    gate_label = f"Browser test suite ({plat})"
    passed, msg = validate_test_result(
        result,
        gate_label=gate_label,
        min_tests=max(1, floor),
        allow_any_skips=False,
    )
    print(msg, file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


def run_root_unit_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    verbosity: int = 2,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs all non-Playwright Python unit test modules under root tests/ with zero skips."""
    plat = normalize_platform(platform_name)
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["root-unit-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    floor = (
        min_tests
        if min_tests is not None
        else DEFAULT_MIN_TESTS["root-unit-suite"].get(plat, 120)
    )
    test_files = discover_root_unit_test_files(repo_root=repo_root)
    if not test_files:
        print(
            "FATAL: root-unit-suite discovered 0 non-Playwright Python test modules under tests/",
            file=sys.stderr,
        )
        return 1

    ensure_research_paths()
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    orig_cwd = os.getcwd()
    try:
        os.chdir(str(repo_root))
        print(f"=== DISCOVERED {len(test_files)} ROOT UNIT TEST MODULE(S) ===")
        for tf in test_files:
            try:
                rel_display = tf.relative_to(repo_root).as_posix()
            except ValueError:
                rel_display = str(tf)
            print(f"  - {rel_display}")

        loader = unittest.TestLoader()
        suites: list[unittest.TestSuite] = []
        for tf in test_files:
            mod = _load_root_unit_test_module(tf, repo_root=repo_root)
            suites.append(loader.loadTestsFromModule(mod))

        all_suite = unittest.TestSuite(suites)
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(all_suite)
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute root unit test suite: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)

    gate_label = f"Root unit test suite ({plat})"
    passed, msg = validate_test_result(
        result,
        gate_label=gate_label,
        min_tests=max(1, floor),
        allow_any_skips=False,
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
    plat = normalize_platform(platform_name)
    effective_timeout = (
        DEFAULT_TIMEOUT_SECONDS["tools-unit-suite"]
        if timeout_seconds is None
        else timeout_seconds
    )
    if effective_timeout < 0:
        print(
            f"FATAL: timeout_seconds must be >= 0 (got {effective_timeout})",
            file=sys.stderr,
        )
        return 1

    floor = (
        min_tests
        if min_tests is not None
        else DEFAULT_MIN_TESTS["tools-unit-suite"].get(plat, 180)
    )
    test_files = discover_tools_unit_test_files(repo_root=repo_root)
    if not test_files:
        print(
            "FATAL: tools-unit-suite discovered 0 Python test modules under tools/",
            file=sys.stderr,
        )
        return 1

    ensure_research_paths()
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    orig_cwd = os.getcwd()
    try:
        os.chdir(str(repo_root))
        print(f"=== DISCOVERED {len(test_files)} TOOLS UNIT TEST MODULE(S) ===")
        for tf in test_files:
            try:
                rel_display = tf.relative_to(repo_root).as_posix()
            except ValueError:
                rel_display = str(tf)
            print(f"  - {rel_display}")

        loader = unittest.TestLoader()
        suites: list[unittest.TestSuite] = []
        for tf in test_files:
            mod = _load_root_unit_test_module(tf, repo_root=repo_root)
            suites.append(loader.loadTestsFromModule(mod))

        all_suite = unittest.TestSuite(suites)
        runner = unittest.TextTestRunner(verbosity=verbosity)
        with _suite_timeout_guard(effective_timeout):
            result = runner.run(all_suite)
    except Exception as exc:
        print(
            f"FATAL: Failed to discover or execute tools unit test suite: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        os.chdir(orig_cwd)

    gate_label = f"Tools unit test suite ({plat})"
    passed, msg = validate_test_result(
        result,
        gate_label=gate_label,
        min_tests=max(1, floor),
        allow_any_skips=False,
    )
    print(msg, file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


def _check_node_tap_zero_skips(output: str) -> str | None:
    """Return an error reason if Node.js TAP output reports skipped, cancelled, or todo tests."""
    for label in ("skipped", "cancelled", "todo"):
        match = re.search(rf"^#\s*{label}\s+([1-9]\d*)\b", output, flags=re.MULTILINE)
        if match:
            return f"node --test recorded {match.group(1)} {label} test(s), but zero skips are allowed"
    return None


def run_js_suite(
    platform_name: str | None = None,
    *,
    min_tests: int | None = None,
    timeout_seconds: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Discovers and runs all .mjs suites and standalone tools/test_*_js.js scripts with zero skips."""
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

    floor = (
        min_tests
        if min_tests is not None
        else DEFAULT_MIN_TESTS["js-suite"].get(plat, 10)
    )
    mjs_files = discover_js_mjs_test_files(repo_root=repo_root)
    standalone_files = discover_standalone_js_test_files(repo_root=repo_root)
    total_suites = len(mjs_files) + len(standalone_files)

    if total_suites == 0 or total_suites < max(1, floor):
        print(
            f"FATAL: js-suite discovered {total_suites} JavaScript test suite(s) "
            f"({len(mjs_files)} .mjs, {len(standalone_files)} standalone), "
            f"below required minimum floor of {max(1, floor)}",
            file=sys.stderr,
        )
        return 1

    node_bin = shutil.which("node") or "node"
    subproc_timeout: int | None = effective_timeout if effective_timeout > 0 else None

    print(
        f"=== DISCOVERED {len(mjs_files)} .mjs SUITE(S) AND "
        f"{len(standalone_files)} STANDALONE JS SUITE(S) ==="
    )
    for path in (*mjs_files, *standalone_files):
        try:
            rel_display = path.relative_to(repo_root).as_posix()
        except ValueError:
            rel_display = str(path)
        print(f"  - {rel_display}")

    if mjs_files:
        cmd = [node_bin, "--test", *(str(p) for p in mjs_files)]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=subproc_timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(
                f"FATAL: Failed to execute node --test suites: {exc}", file=sys.stderr
            )
            return 1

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
                f"FATAL: JavaScript .mjs test suites failed (exit={proc.returncode})",
                file=sys.stderr,
            )
            return 1

        skip_err = _check_node_tap_zero_skips(f"{proc.stdout}\n{proc.stderr}")
        if skip_err:
            print(
                f"FATAL: JavaScript .mjs test suites failed: {skip_err}",
                file=sys.stderr,
            )
            return 1

    for script in standalone_files:
        try:
            rel_display = script.relative_to(repo_root).as_posix()
        except ValueError:
            rel_display = str(script)
        print(f"=== RUNNING STANDALONE JS SUITE: {rel_display} ===")
        try:
            proc = subprocess.run(
                [node_bin, str(script)],
                cwd=str(repo_root),
                timeout=subproc_timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(
                f"FATAL: Failed to execute standalone JS suite {rel_display}: {exc}",
                file=sys.stderr,
            )
            return 1
        if proc.returncode != 0:
            print(
                f"FATAL: Standalone JS suite {rel_display} failed (exit={proc.returncode})",
                file=sys.stderr,
            )
            return 1

    print(
        f"SUCCESS: JavaScript test suite ({plat}) passed "
        f"({len(mjs_files)} .mjs suites, {len(standalone_files)} standalone JS suites)."
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Unified CI gate runner for Project HUGUR "
            "(sandbox-probe, sandbox-suite, full-suite, differential, "
            "browser-suite, root-unit-suite, tools-unit-suite, js-suite)."
        )
    )
    parser.add_argument(
        "mode",
        choices=(
            "sandbox-probe",
            "sandbox-suite",
            "full-suite",
            "differential",
            "browser-suite",
            "root-unit-suite",
            "tools-unit-suite",
            "js-suite",
        ),
        help="CI gate mode to execute.",
    )
    parser.add_argument(
        "--platform",
        default="auto",
        choices=("auto", "win32", "linux"),
        help="Target platform policy (default: auto-detected from sys.platform).",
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
            "browser-suite=600, root-unit-suite=600, tools-unit-suite=600, js-suite=600)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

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
    if args.mode == "root-unit-suite":
        return run_root_unit_suite(
            platform_name=args.platform,
            min_tests=args.min_tests,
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
            timeout_seconds=args.timeout_seconds,
        )

    print(f"FATAL: Unknown gate mode: {args.mode}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
