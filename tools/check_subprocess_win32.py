#!/usr/bin/env python3
"""Static lint guard enforcing canonical `research/subprocess_win32.no_window_kwargs` usage.

Scans production Python modules under `research/`, `desktop/`, and `tools/`
(excluding test suites) and rejects hand-rolled Windows `CREATE_NO_WINDOW` or
`0x08000000` subprocess flag definitions outside an explicit allowlist:

- `research/subprocess_win32.py` (canonical helper)
- `research/sandbox_win32.py` (ctypes CreateProcessW)
- `research/eval_harness.py` (inline isolated `python -I -B -s` worker template)
- `research/verify_loop.py` (inline isolated `python -I -B -s` worker template)
- The documented `ImportError` fallback `no_window_kwargs` function in
  `desktop/apply_pending_update.py` (for standalone updater execution)

Stdlib-only so it runs identically on Windows and Linux without extra packages.
"""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Set, Tuple

SCAN_ROOTS: Tuple[str, ...] = ("research", "desktop", "tools")

ALLOWED_FILES: frozenset[str] = frozenset(
    {
        "research/subprocess_win32.py",
        "research/sandbox_win32.py",
        "research/eval_harness.py",
        "research/verify_loop.py",
    }
)

ALLOWED_FALLBACK_FILE = "desktop/apply_pending_update.py"

# Construct targets dynamically so this checker itself does not trigger its own rules.
_CREATE_NO_WINDOW_INT = 1 << 27
_FLAG_NAME = "CREATE_" + "NO_WINDOW"


@dataclass(frozen=True)
class Violation:
    rel_path: str
    line: int
    kind: str
    snippet: str


def _is_test_path(rel_parts: Tuple[str, ...]) -> bool:
    if "__pycache__" in rel_parts:
        return True
    if "tests" in rel_parts or "target" in rel_parts or "corpus" in rel_parts:
        return True
    filename = rel_parts[-1] if rel_parts else ""
    if filename.startswith("test_") and filename.endswith(".py"):
        return True
    return False


def _iter_production_py_files(repo_root: Path) -> Iterable[Tuple[str, Path]]:
    for root_name in SCAN_ROOTS:
        root_dir = repo_root / root_name
        if not root_dir.is_dir():
            continue
        for path in sorted(root_dir.rglob("*.py")):
            rel = path.relative_to(repo_root)
            if _is_test_path(rel.parts):
                continue
            yield rel.as_posix(), path


def _is_import_error_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return False
    if isinstance(handler.type, ast.Name):
        return handler.type.id in ("ImportError", "ModuleNotFoundError")
    if isinstance(handler.type, ast.Tuple):
        return any(
            isinstance(elt, ast.Name)
            and elt.id in ("ImportError", "ModuleNotFoundError")
            for elt in handler.type.elts
        )
    return False


def _collect_fallback_allowed_nodes(tree: ast.AST) -> Set[int]:
    """Return AST node ids inside the documented ImportError fallback `no_window_kwargs`."""
    allowed: Set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if not _is_import_error_handler(node):
            continue
        for stmt in node.body:
            if isinstance(stmt, ast.FunctionDef) and stmt.name == "no_window_kwargs":
                for sub in ast.walk(stmt):
                    allowed.add(id(sub))
    return allowed


def scan_python_source(
    rel_path: str,
    source: str,
    *,
    allow_fallback_fn: bool = False,
) -> List[Violation]:
    """Parse Python source and return any raw CREATE_NO_WINDOW / 0x08000000 violations."""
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
    allowed_ids = _collect_fallback_allowed_nodes(tree) if allow_fallback_fn else set()
    violations: List[Violation] = []
    seen: Set[Tuple[int, str]] = set()

    def _record(node: ast.AST, kind: str) -> None:
        if id(node) in allowed_ids:
            return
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
        if isinstance(node, ast.Constant):
            if (
                isinstance(node.value, int)
                and not isinstance(node.value, bool)
                and node.value == _CREATE_NO_WINDOW_INT
            ):
                _record(node, "raw 0x08000000 literal")
        elif isinstance(node, ast.Attribute):
            if node.attr == _FLAG_NAME:
                _record(node, f"raw {_FLAG_NAME} attribute")
        elif isinstance(node, ast.Name):
            if node.id == _FLAG_NAME:
                _record(node, f"raw {_FLAG_NAME} identifier")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "subprocess" and any(
                alias.name == _FLAG_NAME for alias in node.names
            ):
                _record(node, f"from subprocess import {_FLAG_NAME}")
        elif isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == _FLAG_NAME
            ):
                _record(node, f"getattr {_FLAG_NAME} lookup")

    violations.sort(key=lambda v: (v.line, v.kind))
    return violations


def audit_subprocess_win32(repo_root: Path) -> Tuple[bool, List[Violation], int]:
    """Audit production Python files under repo_root.

    Returns (passed, violations, scanned_file_count).
    """
    violations: List[Violation] = []
    scanned = 0

    for rel_path, file_path in _iter_production_py_files(repo_root):
        scanned += 1
        if rel_path in ALLOWED_FILES and not file_path.is_symlink():
            continue
        allow_fallback_fn = (
            rel_path == ALLOWED_FALLBACK_FILE and not file_path.is_symlink()
        )
        source = file_path.read_text(encoding="utf-8", errors="replace")
        violations.extend(
            scan_python_source(
                rel_path,
                source,
                allow_fallback_fn=allow_fallback_fn,
            )
        )

    return len(violations) == 0, violations, scanned


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify all production subprocess callers use "
            "research/subprocess_win32.no_window_kwargs."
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

    passed, violations, scanned = audit_subprocess_win32(args.repo_root.resolve())
    if passed:
        if not args.quiet:
            print(
                f"OK: subprocess_win32 guard passed ({scanned} production Python files scanned, 0 violations)."
            )
        return 0

    print(
        f"FAIL: found {len(violations)} raw {_FLAG_NAME} / 0x08000000 violation(s) "
        f"across {scanned} scanned files:"
    )
    for v in violations:
        print(f"  - {v.rel_path}:{v.line} [{v.kind}]: {v.snippet}")
    print(
        "Use `no_window_kwargs` from `research/subprocess_win32.py` instead of "
        "hand-rolling Windows hidden-console flags."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
