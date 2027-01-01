#!/usr/bin/env python3
"""Static AST lint guard banning unannotated fixed sleeps in Playwright browser tests.

Scans all Playwright browser test modules discovered by
``tools.ci_gate_runner.discover_browser_test_files`` (under
``desktop/tests/browser/`` and ``research/tests/``) and rejects:

- ``*.wait_for_timeout(...)`` calls
- test-body ``time.sleep(...)`` (and ``from time import sleep``) calls

unless either:
1. The call is inside a mock HTTP server request handler class/method
   (e.g., ``BaseHTTPRequestHandler`` subclasses or ``do_GET`` / ``do_POST`` /
   ``do_PUT`` / ``do_PATCH`` / ``do_DELETE`` / ``do_HEAD`` / ``do_OPTIONS``
   methods simulating server latency), or
2. The call carries an inline ``# allow-fixed-wait: <non-empty reason>``
   comment explaining why a bounded fixed wait is intentionally required
   (for example, negative timing assertions proving no stale DOM update).

Stdlib-only so it runs identically on Windows and Linux without extra packages.
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

try:
    from tools.ci_gate_runner import discover_browser_test_files
except ImportError:
    from ci_gate_runner import (  # type: ignore[import-not-found,no-redef]
        discover_browser_test_files,
    )

_ALLOW_MARKER_RE = re.compile(r"#\s*allow-fixed-wait:(.*)$", re.IGNORECASE)

_HTTP_HANDLER_BASE_SUFFIXES: tuple[str, ...] = (
    "HTTPRequestHandler",
    "StreamRequestHandler",
    "DatagramRequestHandler",
    "BaseRequestHandler",
)

_HTTP_HANDLER_METHOD_NAMES: frozenset[str] = frozenset(
    {
        "do_GET",
        "do_POST",
        "do_PUT",
        "do_PATCH",
        "do_DELETE",
        "do_HEAD",
        "do_OPTIONS",
        "handle",
        "handle_one_request",
    }
)


@dataclass(frozen=True)
class Violation:
    rel_path: str
    line: int
    kind: str
    snippet: str


def _extract_comments_by_line(source: str) -> dict[int, list[str]]:
    """Return mapping of 1-based line number to list of comment strings."""
    comments: dict[int, list[str]] = {}
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                lineno = tok.start[0]
                comments.setdefault(lineno, []).append(tok.string)
    except tokenize.TokenError:
        pass
    return comments


def _base_name(expr: ast.expr) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return ""


def _collect_http_handler_exempt_nodes(tree: ast.AST) -> set[int]:
    """Return AST node ids inside mock HTTP server request handler classes/methods."""
    classes: list[ast.ClassDef] = [
        node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
    ]

    handler_class_names: set[str] = set()
    handler_class_nodes: list[ast.ClassDef] = []

    changed = True
    while changed:
        changed = False
        for cls in classes:
            if cls.name in handler_class_names:
                continue
            for base in cls.bases:
                bname = _base_name(base)
                if bname in handler_class_names or bname.endswith(
                    _HTTP_HANDLER_BASE_SUFFIXES
                ):
                    handler_class_names.add(cls.name)
                    handler_class_nodes.append(cls)
                    changed = True
                    break

    exempt: set[int] = set()
    for cls in handler_class_nodes:
        for sub in ast.walk(cls):
            exempt.add(id(sub))

    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in _HTTP_HANDLER_METHOD_NAMES
        ):
            for sub in ast.walk(node):
                exempt.add(id(sub))

    return exempt


def _collect_time_sleep_bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return (time_module_aliases, sleep_function_aliases) imported in the module."""
    time_aliases: set[str] = {"time"}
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


def _check_allow_comment(
    node: ast.AST, comments_by_line: dict[int, list[str]]
) -> tuple[bool, bool]:
    """Check whether node has an inline ``# allow-fixed-wait: <reason>`` comment.

    Returns ``(has_valid_reason, has_empty_marker)``.
    """
    start_line = getattr(node, "lineno", 1)
    end_line = getattr(node, "end_lineno", start_line) or start_line
    saw_empty = False

    for lineno in range(start_line, end_line + 1):
        for comment in comments_by_line.get(lineno, ()):
            match = _ALLOW_MARKER_RE.search(comment)
            if match is None:
                continue
            reason = match.group(1).strip()
            if reason:
                return True, False
            saw_empty = True

    return False, saw_empty


def scan_python_source(rel_path: str, source: str) -> list[Violation]:
    """Parse Python source and return any unannotated fixed-wait violations."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return [
            Violation(
                rel_path=rel_path,
                line=exc.lineno or 1,
                kind="syntax error",
                snippet=str(exc.msg),
            )
        ]

    lines = source.splitlines()
    comments_by_line = _extract_comments_by_line(source)
    exempt_ids = _collect_http_handler_exempt_nodes(tree)
    time_aliases, sleep_aliases = _collect_time_sleep_bindings(tree)

    violations: list[Violation] = []
    seen: set[tuple[int, str]] = set()

    def _record(node: ast.AST, kind: str) -> None:
        lineno = getattr(node, "lineno", 1)
        key = (lineno, kind)
        if key in seen:
            return
        seen.add(key)
        snippet = lines[lineno - 1].strip() if 1 <= lineno <= len(lines) else ""
        violations.append(
            Violation(
                rel_path=rel_path,
                line=lineno,
                kind=kind,
                snippet=snippet,
            )
        )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        kind: str | None = None
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "wait_for_timeout":
                kind = "wait_for_timeout"
            elif (
                node.func.attr == "sleep"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in time_aliases
            ):
                if id(node) in exempt_ids:
                    continue
                kind = "time.sleep"
        elif isinstance(node.func, ast.Name) and node.func.id in sleep_aliases:
            if id(node) in exempt_ids:
                continue
            kind = "time.sleep"

        if kind is None:
            continue

        has_valid, has_empty = _check_allow_comment(node, comments_by_line)
        if has_valid:
            continue
        if has_empty:
            _record(node, f"{kind} (empty allow-fixed-wait reason)")
        else:
            _record(node, kind)

    violations.sort(key=lambda v: (v.line, v.kind))
    return violations


def audit_playwright_waits(repo_root: Path) -> tuple[bool, list[Violation], int]:
    """Audit all Playwright browser test files discovered under ``repo_root``.

    Returns ``(passed, violations, scanned_file_count)``.
    """
    violations: list[Violation] = []
    files = discover_browser_test_files(repo_root)

    for file_path in files:
        rel_path = file_path.relative_to(repo_root).as_posix()
        source = file_path.read_text(encoding="utf-8", errors="replace")
        violations.extend(scan_python_source(rel_path, source))

    return len(violations) == 0, violations, len(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify Playwright browser tests use deterministic waits instead of "
            "unannotated wait_for_timeout() or test-body time.sleep() calls."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to parent of tools/).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Only print output when violations are detected.",
    )
    args = parser.parse_args(argv)

    passed, violations, scanned = audit_playwright_waits(args.repo_root.resolve())
    if passed:
        if not args.quiet:
            print(
                f"OK: playwright_waits guard passed ({scanned} browser test files scanned, 0 violations)."
            )
        return 0

    print(
        f"FAIL: found {len(violations)} unannotated fixed-wait violation(s) "
        f"across {scanned} scanned browser test files:"
    )
    for v in violations:
        print(f"  - {v.rel_path}:{v.line} [{v.kind}]: {v.snippet}")
    print(
        "Replace fixed sleeps with deterministic Playwright waits "
        "(wait_for_selector, wait_for_function, expect, or animation-frame settlement), "
        "or annotate intentional negative timing checks with `# allow-fixed-wait: <reason>`."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
