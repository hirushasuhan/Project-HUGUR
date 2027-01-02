#!/usr/bin/env python3
"""Derive Desktop CI path filters from canonical packaging manifests and AST imports.

Replaces static allowlists in `.github/workflows/desktop-ci.yml` by computing the
set of desktop-relevant repository paths at CI runtime from:
  1. Explicit shared dependency rules (desktop/**, core/**, tools/axe/**,
     desktop workflows, VERSION, packaging/release_artifacts.json,
     docs/CONSTITUTION.md, release packaging/verification scripts, desktop CI
     helpers, and this script).
  2. Dynamic root, Node.js, and Playwright test discovery via `tools/ci_gate_runner.py`
     (`discover_browser_test_files()`, `discover_root_unit_test_files()`, and
     `discover_js_test_files()`).
  3. `RESEARCH_DATA_FILES` declared in `desktop/asset_manifest.py`.
  4. `research_data_files` and `required_paths` declared in
     `packaging/release_artifacts.json`.
  5. Python AST imports (`research.<module>` and `_LazyModuleProxy(...)`) across
     `desktop/**/*.py`, plus a bounded local AST walk for transitive `research/`
     imports (ignoring external third-party packages).

Fails open (`desktop=true`) if manifest loading, AST parsing, or `git diff` fails,
or when the triggering workflow event has no diff base.

Uses Python 3.12+ standard library modules only.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import fnmatch
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.release_manifest import (  # noqa: E402
    ARTIFACT_MANIFEST_REL,
    list_categorized_artifact_paths,
    load_release_artifact_manifest,
)

# Maximum depth for bounded local transitive import walk inside research/.
MAX_TRANSITIVE_DEPTH = 4

# Explicit shared dependency prefixes (directory trees).
EXPLICIT_PREFIX_RULES: tuple[tuple[str, str], ...] = (
    ("desktop/", "explicit:desktop/**"),
    ("core/", "explicit:core/**"),
    ("tools/axe/", "explicit:tools/axe/**"),
    ("tools/eslint/", "explicit:tools/eslint/**"),
)

# Explicit shared dependency glob patterns.
EXPLICIT_GLOB_RULES: tuple[tuple[str, str], ...] = (
    (".github/workflows/desktop-*.yml", "explicit:.github/workflows/desktop-*.yml"),
)

# Explicit shared dependency exact repository-relative paths.
EXPLICIT_EXACT_RULES: tuple[tuple[str, str], ...] = (
    ("VERSION", "explicit:VERSION"),
    ("packaging/release_artifacts.json", "explicit:packaging/release_artifacts.json"),
    ("docs/CONSTITUTION.md", "explicit:docs/CONSTITUTION.md"),
    ("eslint.config.mjs", "explicit:eslint.config.mjs"),
    ("tools/package_release.py", "explicit:tools/package_release.py"),
    ("tools/release_manifest.py", "explicit:tools/release_manifest.py"),
    ("tools/verify_release_archive.py", "explicit:tools/verify_release_archive.py"),
    ("tools/check_release_version.py", "explicit:tools/check_release_version.py"),
    (
        "tools/check_import_boundaries.py",
        "explicit:tools/check_import_boundaries.py",
    ),
    (
        "tools/check_js_import_boundaries.py",
        "explicit:tools/check_js_import_boundaries.py",
    ),
    (
        "tools/tests/test_check_js_import_boundaries.py",
        "explicit:desktop-frontend-test",
    ),
    (
        "tools/detect_desktop_ci_changes.py",
        "explicit:tools/detect_desktop_ci_changes.py",
    ),
    # Desktop CI browser/UI test runner, helper, and JS tests executed by desktop-frontend-and-config.
    ("tools/ci_gate_runner.py", "explicit:desktop-ci-gate"),
    ("tools/playwright_test_helper.py", "explicit:desktop-playwright-helper"),
    ("tests/_ui_modules.py", "explicit:desktop-ui-test-loader"),
    ("tests/_ui_module_loader.mjs", "explicit:desktop-ui-test-loader"),
    ("tests/_ui_module_loader.cjs", "explicit:desktop-ui-test-loader"),
    ("research/tests/_desktop_sources.py", "explicit:desktop-ui-test-loader"),
    ("research/tests/_bootstrap.py", "explicit:desktop-test-bootstrap"),
    (
        "tests/ui/test_header_model_memory_popover_js.js",
        "explicit:desktop-frontend-test",
    ),
    ("tests/ui/test_chat_find_bar_js.js", "explicit:desktop-frontend-test"),
    (
        "tools/tests/test_ui_eslint_gate.py",
        "explicit:desktop-frontend-test",
    ),
)


class DependencyDiscoveryError(RuntimeError):
    """Raised when manifest loading or AST parsing fails."""


@dataclasses.dataclass(frozen=True)
class DesktopDependencyRules:
    """Normalized rule sets derived from manifests, AST imports, and explicit rules."""

    exact_paths: dict[str, str]
    prefixes: dict[str, str]
    globs: dict[str, str]


@dataclasses.dataclass(frozen=True)
class EvaluationResult:
    """Result of evaluating changed paths against desktop dependency rules."""

    desktop: bool
    reason: str
    changed_files: tuple[str, ...]
    matches: tuple[tuple[str, str], ...]
    fail_open: bool = False


def normalize_path(path: str) -> str:
    """Normalize Windows/POSIX separators and strip leading './' prefixes."""
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _add_rule(target: dict[str, str], key: str, reason: str) -> None:
    """Record a rule key -> reason if not already registered (preserving first reason)."""
    if key and key not in target:
        target[key] = reason


def load_asset_manifest_data_files(repo_root: Path) -> list[str]:
    """Extract `RESEARCH_DATA_FILES` from `desktop/asset_manifest.py` via AST."""
    manifest_path = repo_root / "desktop" / "asset_manifest.py"
    try:
        source = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DependencyDiscoveryError(
            f"Unable to read {manifest_path}: {exc}"
        ) from exc

    try:
        tree = ast.parse(source, filename=str(manifest_path))
    except SyntaxError as exc:
        raise DependencyDiscoveryError(
            f"Syntax error parsing {manifest_path}: {exc}"
        ) from exc

    value_node: ast.expr | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "RESEARCH_DATA_FILES":
                    value_node = node.value
                    break
        elif isinstance(node, ast.AnnAssign):
            if (
                isinstance(node.target, ast.Name)
                and node.target.id == "RESEARCH_DATA_FILES"
            ):
                value_node = node.value
        if value_node is not None:
            break

    if value_node is None:
        raise DependencyDiscoveryError(
            f"RESEARCH_DATA_FILES not found in {manifest_path}"
        )

    try:
        evaluated = ast.literal_eval(value_node)
    except (ValueError, TypeError) as exc:
        raise DependencyDiscoveryError(
            f"RESEARCH_DATA_FILES in {manifest_path} is not a literal sequence: {exc}"
        ) from exc

    if not isinstance(evaluated, (list, tuple, set, frozenset)) or not evaluated:
        raise DependencyDiscoveryError(
            f"RESEARCH_DATA_FILES in {manifest_path} must be a non-empty sequence of strings"
        )

    paths: list[str] = []
    for item in evaluated:
        if not isinstance(item, str) or not item.strip():
            raise DependencyDiscoveryError(
                f"Invalid entry in RESEARCH_DATA_FILES ({item!r}) in {manifest_path}"
            )
        norm = normalize_path(item)
        if not norm.startswith("research/"):
            norm = f"research/{norm}"
        paths.append(norm)
    return paths


def load_release_artifact_paths(repo_root: Path) -> list[tuple[str, str]]:
    """Extract `research_data_files` and `required_paths` from `packaging/release_artifacts.json`."""
    manifest_path = repo_root / ARTIFACT_MANIFEST_REL
    try:
        manifest = load_release_artifact_manifest(
            manifest_path,
            require_research_data_files=True,
            require_required_paths=True,
            require_forbidden_paths=False,
            strict_entries=True,
        )
    except (OSError, ValueError) as exc:
        raise DependencyDiscoveryError(str(exc)) from exc
    return list_categorized_artifact_paths(manifest)


def _is_desktop_loader_kwarg(call: ast.Call) -> bool:
    """Return True if `_LazyModuleProxy(..., loader=_import_desktop_module)`."""
    for kw in call.keywords:
        if kw.arg == "loader":
            if (
                isinstance(kw.value, ast.Name)
                and kw.value.id == "_import_desktop_module"
            ):
                return True
            if (
                isinstance(kw.value, ast.Attribute)
                and kw.value.attr == "_import_desktop_module"
            ):
                return True
    return False


def _extract_research_imports_from_ast(
    tree: ast.AST,
    *,
    research_stems: set[str],
    include_bare_local: bool,
) -> tuple[set[str], set[str]]:
    """Return `(direct_modules, lazy_modules)` of `research` submodules referenced in `tree`."""
    direct: set[str] = set()
    lazy: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "research" and len(parts) >= 2:
                    direct.add(".".join(parts[1:]))
                elif include_bare_local and parts[0] in research_stems:
                    direct.add(parts[0])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            parts = mod.split(".") if mod else []
            if node.level > 0:
                if include_bare_local:
                    if parts and parts[0] in research_stems:
                        direct.add(parts[0])
                    elif not parts:
                        for alias in node.names:
                            if alias.name in research_stems:
                                direct.add(alias.name)
            elif mod == "research":
                for alias in node.names:
                    if alias.name != "*":
                        direct.add(alias.name)
            elif parts and parts[0] == "research" and len(parts) >= 2:
                direct.add(".".join(parts[1:]))
            elif include_bare_local and parts and parts[0] in research_stems:
                direct.add(parts[0])
        elif isinstance(node, ast.Call):
            fn = node.func
            fn_name = (
                fn.id
                if isinstance(fn, ast.Name)
                else (fn.attr if isinstance(fn, ast.Attribute) else "")
            )
            if (
                fn_name == "_LazyModuleProxy"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and node.args[0].value.strip()
                and not _is_desktop_loader_kwarg(node)
            ):
                lazy.add(node.args[0].value.strip())

    return direct, lazy


def _module_to_research_paths(
    module_name: str, research_dir: Path
) -> tuple[list[str], list[str]]:
    """Map a submodule name under `research` to `(exact_paths, prefix_paths)`."""
    rel_parts = [part for part in module_name.split(".") if part]
    if not rel_parts:
        return [], []

    exact: list[str] = []
    prefixes: list[str] = []

    rel_posix = "/".join(rel_parts)
    candidate_dir = research_dir.joinpath(*rel_parts)
    if candidate_dir.is_dir():
        prefixes.append(f"research/{rel_posix}/")
    else:
        exact.append(f"research/{rel_posix}.py")

    # If a nested submodule (e.g. research.foo.bar) was imported, also watch
    # parent package __init__.py if present.
    if len(rel_parts) > 1:
        top_pkg_init = research_dir / rel_parts[0] / "__init__.py"
        if top_pkg_init.is_file():
            exact.append(f"research/{rel_parts[0]}/__init__.py")

    return exact, prefixes


def collect_desktop_ast_research_dependencies(
    repo_root: Path,
    *,
    max_transitive_depth: int = MAX_TRANSITIVE_DEPTH,
) -> tuple[dict[str, str], dict[str, str]]:
    """Scan `desktop/**/*.py` (and bounded transitive `research/` imports) via AST."""
    desktop_dir = repo_root / "desktop"
    research_dir = repo_root / "research"
    if not desktop_dir.is_dir():
        raise DependencyDiscoveryError(f"Missing desktop directory: {desktop_dir}")

    desktop_py_files = [
        p
        for p in sorted(desktop_dir.rglob("*.py"))
        if not {"tests", "target", "node_modules", "__pycache__", ".venv"}.intersection(
            p.relative_to(desktop_dir).parts
        )
    ]
    if not desktop_py_files:
        raise DependencyDiscoveryError(f"No Python files found under {desktop_dir}")

    research_stems: set[str] = set()
    if research_dir.is_dir():
        for entry in research_dir.iterdir():
            if entry.is_file() and entry.suffix == ".py" and entry.stem != "__init__":
                research_stems.add(entry.stem)
            elif entry.is_dir() and (entry / "__init__.py").is_file():
                research_stems.add(entry.name)

    exact_paths: dict[str, str] = {}
    prefixes: dict[str, str] = {}
    seed_modules: set[str] = set()

    for py_file in desktop_py_files:
        rel_src = normalize_path(py_file.relative_to(repo_root).as_posix())
        try:
            source = py_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise DependencyDiscoveryError(f"Unable to read {rel_src}: {exc}") from exc

        try:
            tree = ast.parse(source, filename=rel_src)
        except SyntaxError as exc:
            raise DependencyDiscoveryError(
                f"Syntax error parsing {rel_src}: {exc}"
            ) from exc

        direct_mods, lazy_mods = _extract_research_imports_from_ast(
            tree, research_stems=research_stems, include_bare_local=False
        )

        for mod in sorted(direct_mods):
            seed_modules.add(mod.split(".")[0])
            mod_exact, mod_prefixes = _module_to_research_paths(mod, research_dir)
            for p in mod_exact:
                _add_rule(exact_paths, p, f"desktop_ast_import:{rel_src}")
            for p in mod_prefixes:
                _add_rule(prefixes, p, f"desktop_ast_import:{rel_src}")

        for mod in sorted(lazy_mods):
            seed_modules.add(mod.split(".")[0])
            mod_exact, mod_prefixes = _module_to_research_paths(mod, research_dir)
            for p in mod_exact:
                _add_rule(exact_paths, p, f"desktop_lazy_import:{rel_src}")
            for p in mod_prefixes:
                _add_rule(prefixes, p, f"desktop_lazy_import:{rel_src}")

    # Bounded local AST walk for transitive research/ imports (ignoring third-party packages).
    if max_transitive_depth > 0 and research_dir.is_dir():
        visited: set[str] = set(seed_modules)
        frontier: set[str] = set(seed_modules)
        depth = 0
        while frontier and depth < max_transitive_depth:
            next_frontier: set[str] = set()
            for mod in sorted(frontier):
                mod_path = research_dir / f"{mod}.py"
                if not mod_path.is_file():
                    continue
                rel_mod = f"research/{mod}.py"
                try:
                    source = mod_path.read_text(encoding="utf-8")
                    tree = ast.parse(source, filename=rel_mod)
                except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                    raise DependencyDiscoveryError(
                        f"Unable to parse transitive dependency {rel_mod}: {exc}"
                    ) from exc

                sub_direct, sub_lazy = _extract_research_imports_from_ast(
                    tree, research_stems=research_stems, include_bare_local=True
                )
                for dep in sorted(sub_direct | sub_lazy):
                    dep_top = dep.split(".")[0]
                    if dep_top not in research_stems:
                        continue
                    if dep_top not in visited:
                        visited.add(dep_top)
                        next_frontier.add(dep_top)
                        dep_exact, dep_prefixes = _module_to_research_paths(
                            dep_top, research_dir
                        )
                        for p in dep_exact:
                            _add_rule(
                                exact_paths,
                                p,
                                f"desktop_transitive_import:{rel_mod}",
                            )
                        for p in dep_prefixes:
                            _add_rule(
                                prefixes,
                                p,
                                f"desktop_transitive_import:{rel_mod}",
                            )
            frontier = next_frontier
            depth += 1

    return exact_paths, prefixes


def _load_discover_browser_test_files() -> Callable[[Path], list[Path]]:
    """Import `discover_browser_test_files` from `tools/ci_gate_runner.py`."""
    try:
        from ci_gate_runner import discover_browser_test_files
    except ModuleNotFoundError:
        from tools.ci_gate_runner import discover_browser_test_files
    return discover_browser_test_files


def _load_discover_root_unit_test_files() -> Callable[[Path], list[Path]]:
    """Import `discover_root_unit_test_files` from `tools/ci_gate_runner.py`."""
    try:
        from ci_gate_runner import discover_root_unit_test_files
    except ModuleNotFoundError:
        from tools.ci_gate_runner import discover_root_unit_test_files
    return discover_root_unit_test_files


def _load_discover_root_js_test_files() -> Callable[[Path], list[Path]]:
    """Import `discover_root_js_test_files` from `tools/ci_gate_runner.py`."""
    try:
        from ci_gate_runner import discover_root_js_test_files
    except ModuleNotFoundError:
        from tools.ci_gate_runner import discover_root_js_test_files
    return discover_root_js_test_files


def _load_discover_js_test_files() -> Callable[[Path], list[Path]]:
    """Import `discover_js_test_files` from `tools/ci_gate_runner.py` (with legacy fallback)."""
    try:
        from ci_gate_runner import discover_js_test_files
    except ImportError:
        try:
            from tools.ci_gate_runner import discover_js_test_files
        except ImportError:
            return _load_discover_root_js_test_files()
    return discover_js_test_files


def build_desktop_dependency_rules(
    repo_root: Path = REPO_ROOT,
    *,
    max_transitive_depth: int = MAX_TRANSITIVE_DEPTH,
) -> DesktopDependencyRules:
    """Build complete normalized desktop dependency rules for `repo_root`."""
    exact_paths: dict[str, str] = {}
    prefixes: dict[str, str] = {}
    globs: dict[str, str] = {}

    for prefix, reason in EXPLICIT_PREFIX_RULES:
        _add_rule(prefixes, normalize_path(prefix), reason)
    for pattern, reason in EXPLICIT_GLOB_RULES:
        _add_rule(globs, normalize_path(pattern), reason)
    for path, reason in EXPLICIT_EXACT_RULES:
        _add_rule(exact_paths, normalize_path(path), reason)

    discover_browser_test_files = _load_discover_browser_test_files()
    for test_file in discover_browser_test_files(repo_root):
        rel_path = normalize_path(test_file.relative_to(repo_root).as_posix())
        _add_rule(exact_paths, rel_path, "browser_suite:discover_browser_test_files")

    discover_root_unit_test_files = _load_discover_root_unit_test_files()
    for test_file in discover_root_unit_test_files(repo_root):
        rel_path = normalize_path(test_file.relative_to(repo_root).as_posix())
        _add_rule(
            exact_paths, rel_path, "root_unit_suite:discover_root_unit_test_files"
        )

    discover_js_test_files = _load_discover_js_test_files()
    for test_file in discover_js_test_files(repo_root):
        rel_path = normalize_path(test_file.relative_to(repo_root).as_posix())
        _add_rule(exact_paths, rel_path, "js_suite:discover_js_test_files")

    for path in load_asset_manifest_data_files(repo_root):
        _add_rule(exact_paths, path, "asset_manifest:RESEARCH_DATA_FILES")

    for path, reason in load_release_artifact_paths(repo_root):
        _add_rule(exact_paths, path, reason)

    ast_exact, ast_prefixes = collect_desktop_ast_research_dependencies(
        repo_root, max_transitive_depth=max_transitive_depth
    )
    for path, reason in ast_exact.items():
        _add_rule(exact_paths, path, reason)
    for prefix, reason in ast_prefixes.items():
        _add_rule(prefixes, prefix, reason)

    return DesktopDependencyRules(
        exact_paths=exact_paths,
        prefixes=prefixes,
        globs=globs,
    )


def match_path(path: str, rules: DesktopDependencyRules) -> str | None:
    """Return the matched dependency reason for `path`, or `None` if unrelated."""
    norm = normalize_path(path)
    if not norm:
        return None

    exact_reason = rules.exact_paths.get(norm)
    if exact_reason is not None:
        return exact_reason

    for prefix, reason in rules.prefixes.items():
        if norm.startswith(prefix):
            return reason

    for pattern, reason in rules.globs.items():
        if fnmatch.fnmatch(norm, pattern):
            return reason

    return None


def _is_deleted_browser_test_candidate(path: str, repo_root: Path) -> bool:
    """Return True if `path` is a deleted `test_*.py` under `desktop/tests/`,
    `tests/`, or `research/tests/`, a deleted `test_*.mjs` under `tests/` or
    `research/tests/`, or a deleted `test_*_js.js` under `tests/ui/`."""
    if not path.startswith(("desktop/tests/", "tests/", "research/tests/")):
        return False
    rel_path = Path(path)
    if (
        ".." in rel_path.parts
        or "__pycache__" in rel_path.parts
        or "node_modules" in rel_path.parts
    ):
        return False
    filename = rel_path.name
    is_py_test = (
        path.startswith(("desktop/tests/", "tests/", "research/tests/"))
        and filename.startswith("test_")
        and filename.endswith(".py")
    )
    is_mjs_test = (
        path.startswith(("tests/", "research/tests/"))
        and filename.startswith("test_")
        and filename.endswith(".mjs")
    )
    is_ui_js_test = (
        path.startswith("tests/ui/")
        and filename.startswith("test_")
        and filename.endswith("_js.js")
    )
    if not (is_py_test or is_mjs_test or is_ui_js_test):
        return False
    return not (repo_root / rel_path).exists()


def evaluate_changed_files(
    changed_files: Iterable[str],
    *,
    repo_root: Path = REPO_ROOT,
    max_transitive_depth: int = MAX_TRANSITIVE_DEPTH,
    rules: DesktopDependencyRules | None = None,
) -> EvaluationResult:
    """Evaluate a list of changed repository paths, failing open on discovery errors."""
    normalized_files = tuple(norm for f in changed_files if (norm := normalize_path(f)))
    if rules is None:
        try:
            rules = build_desktop_dependency_rules(
                repo_root, max_transitive_depth=max_transitive_depth
            )
        except Exception as exc:  # noqa: BLE001 — fail open by design for CI safety
            return EvaluationResult(
                desktop=True,
                reason=f"fail-open: dependency discovery failed ({exc})",
                changed_files=normalized_files,
                matches=(),
                fail_open=True,
            )

    matches: list[tuple[str, str]] = []
    for path in normalized_files:
        matched_reason = match_path(path, rules)
        if matched_reason is None and _is_deleted_browser_test_candidate(
            path, repo_root
        ):
            matched_reason = "deleted_test:potential_browser_suite"
        if matched_reason is not None:
            matches.append((path, matched_reason))

    if matches:
        return EvaluationResult(
            desktop=True,
            reason=f"matched {len(matches)} desktop-relevant path(s)",
            changed_files=normalized_files,
            matches=tuple(matches),
            fail_open=False,
        )

    return EvaluationResult(
        desktop=False,
        reason="no desktop-relevant paths modified",
        changed_files=normalized_files,
        matches=(),
        fail_open=False,
    )


def resolve_base_ref(
    event_name: str, pr_base_sha: str, push_before_sha: str
) -> str | None:
    """Resolve git diff base commit from GitHub Actions event metadata."""
    event = event_name.strip()
    if event == "pull_request":
        base = pr_base_sha.strip()
        return base if base else None
    if event == "push":
        before = push_before_sha.strip()
        if before and set(before) != {"0"}:
            return before
        return None
    return None


def get_git_changed_files(
    repo_root: Path, base_ref: str, head_ref: str = "HEAD"
) -> list[str]:
    """Run `git diff --name-only` between `base_ref` and `head_ref`."""
    try:
        proc = subprocess.run(
            [
                "git",
                "-c",
                "core.quotepath=false",
                "diff",
                "--name-only",
                base_ref,
                head_ref,
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"git diff execution failed: {exc}") from exc

    if proc.returncode != 0:
        raise RuntimeError(
            f"git diff failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )

    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def evaluate_git_event(
    *,
    repo_root: Path = REPO_ROOT,
    event_name: str = "",
    pr_base_sha: str = "",
    push_before_sha: str = "",
    head_ref: str = "HEAD",
) -> EvaluationResult:
    """Evaluate changed files for a GitHub Actions event, failing open on errors."""
    event = event_name.strip()
    base_ref = resolve_base_ref(event, pr_base_sha, push_before_sha)
    if event == "workflow_dispatch" or not base_ref:
        return EvaluationResult(
            desktop=True,
            reason=f"fail-open: event '{event}' has no diff base; defaulting desktop=true",
            changed_files=(),
            matches=(),
            fail_open=True,
        )

    try:
        changed_files = get_git_changed_files(repo_root, base_ref, head_ref)
    except RuntimeError as exc:
        return EvaluationResult(
            desktop=True,
            reason=f"fail-open: {exc}; defaulting desktop=true",
            changed_files=(),
            matches=(),
            fail_open=True,
        )

    return evaluate_changed_files(changed_files, repo_root=repo_root)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Detect whether changed repository paths affect Desktop CI using "
            "packaging manifests and desktop Python AST imports."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Path to the repository root (default: auto-detected).",
    )
    parser.add_argument(
        "--event-name",
        default=os.environ.get("EVENT_NAME", ""),
        help="GitHub Actions event name (default: $EVENT_NAME).",
    )
    parser.add_argument(
        "--pr-base-sha",
        default=os.environ.get("PR_BASE_SHA", ""),
        help="Pull request base SHA (default: $PR_BASE_SHA).",
    )
    parser.add_argument(
        "--push-before-sha",
        default=os.environ.get("PUSH_BEFORE_SHA", ""),
        help="Push event before SHA (default: $PUSH_BEFORE_SHA).",
    )
    parser.add_argument(
        "--head-ref",
        default="HEAD",
        help="Git head ref to diff against base (default: HEAD).",
    )
    parser.add_argument(
        "--changed-file",
        action="append",
        default=None,
        help=(
            "Explicit changed path to evaluate instead of running git diff. "
            "May be specified multiple times."
        ),
    )
    parser.add_argument(
        "--github-output",
        default=os.environ.get("GITHUB_OUTPUT", ""),
        help="Path to GitHub Actions GITHUB_OUTPUT file (default: $GITHUB_OUTPUT).",
    )
    parser.add_argument(
        "--require-github-output",
        action="store_true",
        help="Exit non-zero if GITHUB_OUTPUT is not provided.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Print structured JSON result to stdout.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = args.repo_root.resolve()

    if args.changed_file is not None:
        result = evaluate_changed_files(args.changed_file, repo_root=repo_root)
    else:
        result = evaluate_git_event(
            repo_root=repo_root,
            event_name=args.event_name,
            pr_base_sha=args.pr_base_sha,
            push_before_sha=args.push_before_sha,
            head_ref=args.head_ref,
        )

    if args.emit_json:
        payload = {
            "desktop": result.desktop,
            "reason": result.reason,
            "fail_open": result.fail_open,
            "changed_files": list(result.changed_files),
            "matches": [
                {"path": path, "reason": reason} for path, reason in result.matches
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"Decision: desktop={'true' if result.desktop else 'false'} ({result.reason})"
        )
        if result.changed_files:
            print(
                f"Changed files ({len(result.changed_files)}): {list(result.changed_files)}"
            )
        if result.matches:
            print(f"Desktop-relevant matches ({len(result.matches)}):")
            for path, reason in result.matches:
                print(f"  - {path} [{reason}]")

    gh_out = (args.github_output or "").strip()
    if args.require_github_output and not gh_out:
        print("ERROR: GITHUB_OUTPUT is not set", file=sys.stderr)
        return 1
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"desktop={'true' if result.desktop else 'false'}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
