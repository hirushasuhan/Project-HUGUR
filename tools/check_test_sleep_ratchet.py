#!/usr/bin/env python3
"""AST baseline ratchet preventing new direct time.sleep() calls in non-browser tests.

Enforces two invariants:
  1. All clean and newly hardened non-browser Python test files (any test module
     absent from ``tools/test_sleep_baseline.json``) must contain strictly 0
     direct ``time.sleep()`` calls (including aliased ``time`` imports and
     ``from time import sleep`` bindings).
  2. Legacy test modules listed in ``tools/test_sleep_baseline.json`` may not
     exceed their committed baseline ``time.sleep()`` count.

Playwright browser test modules (governed separately by
``tools/check_playwright_waits.py``), frozen evaluation datasets under
``research/eval_sets/``, and string-embedded subprocess scripts (e.g.
``subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])``)
are excluded from scanning.

When legacy test sleeps are remediated, run:
    python tools/check_test_sleep_ratchet.py --update-baseline
to lock in the lower counts (and automatically promote 0-sleep files to strict checking).
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

try:
    from tools.ci_gate_runner import discover_browser_test_files
except ImportError:
    from ci_gate_runner import (  # type: ignore[import-not-found,no-redef]
        discover_browser_test_files,
    )

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE_PATH = REPO_ROOT / "tools" / "test_sleep_baseline.json"
_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "__pycache__",
        "node_modules",
        "target",
        "dist",
        "build",
        ".venv",
        "venv",
    }
)
_TEST_SEARCH_ROOTS: tuple[str, ...] = (
    "research/tests",
    "tests",
    "desktop/tests",
    "desktop/scripts",
    "tools",
)


def discover_non_browser_test_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Return sorted POSIX-relative paths of non-browser Python test files."""
    resolved_root = repo_root.resolve()
    browser_rel: set[str] = set()
    for browser_path in discover_browser_test_files(resolved_root):
        try:
            browser_rel.add(
                browser_path.resolve().relative_to(resolved_root).as_posix()
            )
        except ValueError:
            pass

    discovered: set[str] = set()
    for rel_root in _TEST_SEARCH_ROOTS:
        root_dir = resolved_root / rel_root
        if not root_dir.is_dir():
            continue
        for path in sorted(root_dir.rglob("test_*.py")):
            rel_path = path.relative_to(resolved_root)
            parts = rel_path.parts
            if any(part in _IGNORED_DIRS for part in parts):
                continue
            rel_posix = rel_path.as_posix()
            if rel_posix.startswith("research/eval_sets/"):
                continue
            if rel_posix.startswith("desktop/tests/browser/"):
                continue
            if rel_posix in browser_rel:
                continue
            discovered.add(rel_posix)

    return sorted(discovered)


def _collect_time_sleep_bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return (time_module_aliases, sleep_function_aliases) imported in the AST."""
    time_aliases: set[str] = set()
    sleep_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "time":
                    time_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module == "time":
                for alias in node.names:
                    if alias.name == "sleep":
                        sleep_aliases.add(alias.asname or alias.name)

    return time_aliases, sleep_aliases


def scan_python_source(rel_path: str, source: str) -> list[str]:
    """Parse Python source with AST and return formatted direct time.sleep() violations.

    Because scanning operates on parsed ``ast.Call`` nodes, string literals such as
    subprocess ``-c`` scripts containing ``time.sleep(...)`` are naturally ignored.
    """
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        line = exc.lineno or 1
        col = exc.offset or 1
        return [f"{rel_path}:{line}:{col}: SyntaxError {exc.msg}"]

    time_aliases, sleep_aliases = _collect_time_sleep_bindings(tree)
    if not time_aliases and not sleep_aliases:
        return []

    hits: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        lineno = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0) + 1

        if (
            isinstance(func, ast.Attribute)
            and func.attr == "sleep"
            and isinstance(func.value, ast.Name)
            and func.value.id in time_aliases
        ):
            hits.append(
                (
                    lineno,
                    col,
                    f"{rel_path}:{lineno}:{col}: direct {func.value.id}.sleep() call",
                )
            )
        elif isinstance(func, ast.Name) and func.id in sleep_aliases:
            hits.append(
                (
                    lineno,
                    col,
                    f"{rel_path}:{lineno}:{col}: direct {func.id}() call (from time import sleep)",
                )
            )

    hits.sort(key=lambda item: (item[0], item[1], item[2]))
    return [msg for _, _, msg in hits]


def scan_repository(
    test_files: list[str],
    repo_root: Path = REPO_ROOT,
) -> dict[str, list[str]]:
    """Scan all discovered non-browser test files and return path -> violations."""
    violations_by_file: dict[str, list[str]] = {}
    resolved_root = repo_root.resolve()
    for rel_path in test_files:
        full_path = resolved_root / rel_path
        source = full_path.read_text(encoding="utf-8")
        hits = scan_python_source(rel_path, source)
        if hits:
            violations_by_file[rel_path] = hits
    return violations_by_file


def load_baseline(baseline_path: Path = DEFAULT_BASELINE_PATH) -> dict[str, int]:
    """Load committed per-file time.sleep() baseline counts."""
    if not baseline_path.is_file():
        raise FileNotFoundError(f"Test sleep baseline file not found: {baseline_path}")
    raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    counts_map = raw.get("baseline_sleeps", {})
    if not isinstance(counts_map, dict):
        raise ValueError(
            "Invalid test_sleep_baseline.json: 'baseline_sleeps' must be a dict."
        )
    result: dict[str, int] = {}
    for k, v in counts_map.items():
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ValueError(
                f"Invalid test_sleep_baseline.json: count for {k!r} must be a non-negative int, got {v!r}"
            )
        if v > 0:
            result[str(k).replace("\\", "/")] = v
    return result


def save_baseline(
    violations_by_file: dict[str, list[str]],
    test_files: list[str],
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> dict[str, object]:
    """Write an updated test sleep baseline JSON file (omitting 0-sleep clean files)."""
    test_set = set(test_files)
    counts = {
        path: len(lines)
        for path, lines in sorted(violations_by_file.items())
        if path in test_set and len(lines) > 0
    }
    payload: dict[str, object] = {
        "schema_version": 1,
        "test_file_count": len(test_files),
        "clean_file_count": len(test_files) - len(counts),
        "legacy_file_count": len(counts),
        "total_legacy_sleeps": sum(counts.values()),
        "baseline_sleeps": counts,
    }
    baseline_path.write_text(
        json.dumps(payload, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return payload


def evaluate_ratchet(
    test_files: list[str],
    violations_by_file: dict[str, list[str]],
    baseline: dict[str, int],
) -> tuple[bool, list[str]]:
    """Compare live direct time.sleep() counts against committed baseline counts."""
    regressions: list[tuple[str, int, int, list[str]]] = []
    improvements: list[tuple[str, int, int]] = []
    clean_count = 0
    total_actual = 0

    for rel_path in test_files:
        actual_lines = violations_by_file.get(rel_path, [])
        actual_count = len(actual_lines)
        expected_max = baseline.get(rel_path, 0)
        total_actual += actual_count
        if actual_count == 0:
            clean_count += 1
        if actual_count > expected_max:
            regressions.append((rel_path, expected_max, actual_count, actual_lines))
        elif actual_count < expected_max:
            improvements.append((rel_path, expected_max, actual_count))

    lines: list[str] = [
        "=" * 80,
        "NON-BROWSER TEST time.sleep() AST BASELINE RATCHET GATE",
        "=" * 80,
        f"Non-browser test files checked : {len(test_files)}",
        f"Strict 0-sleep clean files     : {clean_count}",
        f"Total legacy time.sleep() count: {total_actual} (baseline cap: {sum(baseline.values())})",
    ]

    if improvements:
        lines.append("")
        lines.append(
            f"IMPROVEMENTS ({len(improvements)} file(s) reduced time.sleep() calls; "
            "run `python tools/check_test_sleep_ratchet.py --update-baseline` to lock in):"
        )
        for rel_path, old_cnt, new_cnt in improvements:
            promo = " [PROMOTED TO STRICT 0-SLEEP]" if new_cnt == 0 else ""
            lines.append(f"  - {rel_path}: {old_cnt} -> {new_cnt}{promo}")

    if regressions:
        lines.append("")
        lines.append(f"REGRESSIONS ({len(regressions)} file(s) exceeded baseline):")
        for rel_path, old_cnt, new_cnt, err_lines in regressions:
            status = "STRICT 0-SLEEP" if old_cnt == 0 else f"baseline {old_cnt}"
            lines.append(
                f"  [FAIL] {rel_path}: {new_cnt} time.sleep() call(s) (allowed: {status})"
            )
            for err in err_lines[:20]:
                lines.append(f"         {err}")
            if len(err_lines) > 20:
                lines.append(f"         ... and {len(err_lines) - 20} more call(s)")
        lines.append("=" * 80)
        lines.append("TEST SLEEP RATCHET VERDICT: FAIL")
        lines.append("=" * 80)
        return False, lines

    lines.append("=" * 80)
    lines.append("TEST SLEEP RATCHET VERDICT: PASS")
    lines.append("=" * 80)
    return True, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Enforce zero direct time.sleep() calls in clean non-browser Python test "
            "files and a non-increasing baseline ratchet on legacy test files."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (default: parent of tools/).",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Path to test_sleep_baseline.json (default: <repo-root>/tools/test_sleep_baseline.json).",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="Regenerate tools/test_sleep_baseline.json from current AST scan results.",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    baseline_path = (
        args.baseline.resolve()
        if args.baseline is not None
        else repo_root / "tools" / "test_sleep_baseline.json"
    )

    try:
        test_files = discover_non_browser_test_files(repo_root)
        if not test_files:
            print(
                "ERROR: No non-browser Python test files discovered.",
                file=sys.stderr,
            )
            return 1

        violations_by_file = scan_repository(test_files, repo_root=repo_root)

        if args.update_baseline:
            payload = save_baseline(
                violations_by_file,
                test_files,
                baseline_path=baseline_path,
            )
            print(
                f"Updated {baseline_path}: "
                f"{payload['clean_file_count']} clean files, "
                f"{payload['legacy_file_count']} legacy files, "
                f"{payload['total_legacy_sleeps']} total legacy time.sleep() calls."
            )
            return 0

        baseline = load_baseline(baseline_path)
        passed, report_lines = evaluate_ratchet(
            test_files, violations_by_file, baseline
        )
        print("\n".join(report_lines))
        return 0 if passed else 1
    except Exception as exc:
        print(f"ERROR: Test sleep ratchet check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
