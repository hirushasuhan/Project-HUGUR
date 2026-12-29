#!/usr/bin/env python3
"""Stdlib-only AST verifier for Python package import boundaries and sys.path hygiene.

Enforces two architectural invariants across HUGUR AI:
  1. NO_SYS_PATH_MUTATION: Production modules under desktop/, packaging/, research/,
     non-protected tools/, and unit test suites under tests/, research/tests/ (excluding
     the single shared _bootstrap.py), and desktop/scripts/ must not call
     sys.path.insert() or sys.path.append().
  2. NO_RESEARCH_TO_DESKTOP_IMPORT: Production modules under research/ (excluding
     research/tests/) must not import desktop or any desktop.* submodule.

Uses only Python 3.12 standard library modules. Exits 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent

# Trust-root-protected tools/ scripts (mirrored from tools/check_trust_root.py)
# that are deferred from sys.path cleanup unless authorized under trust-root-approved.
PROTECTED_TOOL_FILES: frozenset[str] = frozenset(
    {
        "tools/apply_ruleset.py",
        "tools/check_codeowners_parity.py",
        "tools/check_n_plus_1.py",
        "tools/check_pins.py",
        "tools/check_release_version.py",
        "tools/check_ruleset_drift.py",
        "tools/check_secrets.py",
        "tools/check_subprocess_win32.py",
        "tools/check_threat_model_sync.py",
        "tools/check_trust_root.py",
        "tools/check_unsafe_isolation.py",
        "tools/ci_gate_runner.py",
        "tools/detect_desktop_ci_changes.py",
        "tools/playwright_test_helper.py",
        "tools/release_manifest.py",
        "tools/windows_parity_run.py",
    }
)

# Directories skipped during tree traversal
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "__pycache__",
        "node_modules",
        "target",
        "dist",
        "build",
    }
)

# Top-level directories scanned by this verifier
SCANNED_ROOTS: tuple[str, ...] = (
    "desktop",
    "packaging",
    "research",
    "tests",
    "tools",
)


@dataclasses.dataclass(frozen=True)
class BoundaryViolation:
    rel_path: str
    lineno: int
    rule: str
    message: str

    def format(self) -> str:
        return f"{self.rel_path}:{self.lineno}: [{self.rule}] {self.message}"


def _is_sys_path_mutation(node: ast.AST) -> str | None:
    """Return method name ('insert' or 'append') if node calls sys.path.insert/append."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in ("insert", "append"):
        return None
    owner = func.value
    if (
        isinstance(owner, ast.Attribute)
        and owner.attr == "path"
        and isinstance(owner.value, ast.Name)
        and owner.value.id == "sys"
    ):
        return func.attr
    return None


def _should_check_sys_path(rel_path: str) -> bool:
    """Return True if rel_path is subject to the NO_SYS_PATH_MUTATION rule."""
    if rel_path.startswith("research/eval_sets/"):
        return False
    if rel_path == "research/tests/_bootstrap.py":
        return False
    if rel_path in PROTECTED_TOOL_FILES:
        return False
    if rel_path.startswith("tools/test_"):
        return False
    return True


def _should_check_research_desktop_import(rel_path: str) -> bool:
    """Return True if rel_path is subject to NO_RESEARCH_TO_DESKTOP_IMPORT."""
    return (
        rel_path.startswith("research/")
        and not rel_path.startswith("research/tests/")
        and not rel_path.startswith("research/eval_sets/")
    )


def scan_file(file_path: Path, rel_path: str) -> list[BoundaryViolation]:
    """Parse a single Python file and return any boundary violations."""
    violations: list[BoundaryViolation] = []
    try:
        source = file_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        violations.append(
            BoundaryViolation(
                rel_path=rel_path,
                lineno=exc.lineno or 1,
                rule="SYNTAX_ERROR",
                message=f"Failed to parse Python source: {exc.msg}",
            )
        )
        return violations

    check_syspath = _should_check_sys_path(rel_path)
    check_layer = _should_check_research_desktop_import(rel_path)
    if not check_syspath and not check_layer:
        return violations

    for node in ast.walk(tree):
        if check_syspath:
            mut_method = _is_sys_path_mutation(node)
            if mut_method is not None:
                violations.append(
                    BoundaryViolation(
                        rel_path=rel_path,
                        lineno=getattr(node, "lineno", 1),
                        rule="NO_SYS_PATH_MUTATION",
                        message=(
                            f"Forbidden runtime sys.path.{mut_method}() call; "
                            "resolve imports via canonical package roots."
                        ),
                    )
                )
        if check_layer:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "desktop" or alias.name.startswith("desktop."):
                        violations.append(
                            BoundaryViolation(
                                rel_path=rel_path,
                                lineno=node.lineno,
                                rule="NO_RESEARCH_TO_DESKTOP_IMPORT",
                                message=(
                                    f"Forbidden import of '{alias.name}' inside research/; "
                                    "research/ must not depend on desktop/."
                                ),
                            )
                        )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "desktop" or mod.startswith("desktop."):
                    violations.append(
                        BoundaryViolation(
                            rel_path=rel_path,
                            lineno=node.lineno,
                            rule="NO_RESEARCH_TO_DESKTOP_IMPORT",
                            message=(
                                f"Forbidden import from '{mod}' inside research/; "
                                "research/ must not depend on desktop/."
                            ),
                        )
                    )

    violations.sort(key=lambda v: (v.lineno, v.rule, v.message))
    return violations


def check_repo_import_boundaries(
    repo_root: Path = REPO_ROOT,
) -> tuple[bool, list[BoundaryViolation], int]:
    """Scan all relevant Python files under repo_root.

    Returns (passed, violations, files_scanned).
    """
    root = Path(repo_root).resolve()
    violations: list[BoundaryViolation] = []
    files_scanned = 0

    for subdir in SCANNED_ROOTS:
        base = root / subdir
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if any(part in _SKIP_DIRS for part in py_file.parts):
                continue
            rel_path = py_file.relative_to(root).as_posix()
            files_scanned += 1
            violations.extend(scan_file(py_file, rel_path))

    violations.sort(key=lambda v: (v.rel_path, v.lineno, v.rule))
    return len(violations) == 0, violations, files_scanned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify Python package import boundaries (no research->desktop imports, "
            "no runtime sys.path.insert/append mutations)."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory to scan (default: parent of tools/).",
    )
    args = parser.parse_args(argv)

    passed, violations, files_scanned = check_repo_import_boundaries(args.repo_root)
    print("=" * 80)
    print("HUGUR AI PYTHON IMPORT BOUNDARY & SYS.PATH HYGIENE AUDIT")
    print("=" * 80)
    print(f"Files scanned : {files_scanned}")
    print(f"Violations    : {len(violations)}")
    if violations:
        print("")
        for v in violations:
            print(f"  [FAIL] {v.format()}")
    print("=" * 80)
    print(f"IMPORT BOUNDARY AUDIT VERDICT: {'PASS' if passed else 'FAIL'}")
    print("=" * 80)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
