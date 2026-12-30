#!/usr/bin/env python3
"""Stdlib-only AST verifier for Python package import boundaries and sys.path hygiene.

Enforces three architectural invariants across HUGUR AI:
  1. NO_SYS_PATH_MUTATION: Production modules under desktop/, packaging/, research/,
     non-protected tools/, and unit test suites under tests/, research/tests/ (excluding
     the single shared _bootstrap.py), and desktop/scripts/ must not call
     sys.path.insert() or sys.path.append().
  2. NO_RESEARCH_TO_DESKTOP_IMPORT: Production modules under research/ (excluding
     research/tests/) must not import desktop or any desktop.* submodule.
  3. NO_UNGUARDED_SIBLING_IMPORT: Production modules under research/ (excluding
     research/tests/ and research/eval_sets/) must not perform bare imports of
     research/ sibling modules outside an `if __package__:` script-mode branch or a
     package-first `try: from .<mod>/research.<mod> ... except (ImportError, ModuleNotFoundError):`
     fallback.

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


def _should_check_unguarded_sibling_import(rel_path: str) -> bool:
    """Return True if rel_path is subject to NO_UNGUARDED_SIBLING_IMPORT."""
    return _should_check_research_desktop_import(rel_path)


def discover_research_sibling_modules(repo_root: Path) -> frozenset[str]:
    """Return top-level module and package names residing under <repo_root>/research/."""
    research_dir = Path(repo_root) / "research"
    if not research_dir.is_dir():
        return frozenset()
    siblings: set[str] = set()
    for entry in research_dir.iterdir():
        if entry.name.startswith("__") or entry.name in ("tests", "eval_sets"):
            continue
        if entry.is_file() and entry.suffix == ".py":
            siblings.add(entry.stem)
        elif entry.is_dir() and (entry / "__init__.py").is_file():
            siblings.add(entry.name)
    return frozenset(siblings)


def _is_falsy_pkg_constant(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in (None, "")


def _is_truthy_pkg_constant(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and bool(node.value)
    )


def _is_package_truthy_test(test: ast.AST) -> bool:
    """Match `if __package__:`, `if __package__ == 'research':`, or `if __package__ in ('research', ...)`."""
    if isinstance(test, ast.Name) and test.id == "__package__":
        return True
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__package__"
        and len(test.ops) == 1
        and len(test.comparators) == 1
    ):
        op = test.ops[0]
        comp = test.comparators[0]
        if isinstance(op, ast.Eq) and _is_truthy_pkg_constant(comp):
            return True
        if isinstance(op, ast.In) and isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
            return bool(comp.elts) and all(
                _is_truthy_pkg_constant(elt) for elt in comp.elts
            )
        if isinstance(op, (ast.IsNot, ast.NotEq)) and _is_falsy_pkg_constant(comp):
            return True
    return False


def _is_package_falsy_test(test: ast.AST) -> bool:
    """Match `if not __package__:`, `if __package__ is None:`, `if __package__ == '':`, etc."""
    if (
        isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Name)
        and test.operand.id == "__package__"
    ):
        return True
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__package__"
        and len(test.ops) == 1
        and len(test.comparators) == 1
    ):
        op = test.ops[0]
        comp = test.comparators[0]
        if isinstance(op, (ast.Is, ast.Eq)) and _is_falsy_pkg_constant(comp):
            return True
        if isinstance(op, ast.In) and isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
            return bool(comp.elts) and all(
                _is_falsy_pkg_constant(elt) for elt in comp.elts
            )
        if isinstance(op, ast.NotEq) and _is_truthy_pkg_constant(comp):
            return True
    return False


def _is_import_error_handler(handler: ast.ExceptHandler) -> bool:
    """Return True if an except handler catches ImportError or ModuleNotFoundError."""
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name) and handler.type.id in (
        "ImportError",
        "ModuleNotFoundError",
    ):
        return True
    if isinstance(handler.type, ast.Tuple):
        return any(
            isinstance(elt, ast.Name)
            and elt.id in ("ImportError", "ModuleNotFoundError")
            for elt in handler.type.elts
        )
    return False


def _collect_package_qualified_siblings(stmts: list[ast.stmt]) -> frozenset[str]:
    """Collect sibling module names imported via relative `.` or `research.` in stmts."""
    found: set[str] = set()
    wrapper = ast.Module(body=stmts, type_ignores=[])
    for node in ast.walk(wrapper):
        if isinstance(node, ast.ImportFrom):
            if node.level >= 1:
                if node.module:
                    found.add(node.module.split(".")[0])
                else:
                    for alias in node.names:
                        found.add(alias.name.split(".")[0])
            elif node.level == 0 and node.module:
                if node.module == "research":
                    for alias in node.names:
                        found.add(alias.name.split(".")[0])
                elif node.module.startswith("research."):
                    found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("research."):
                    found.add(alias.name.split(".")[1])
    return frozenset(found)


class _SiblingImportVisitor(ast.NodeVisitor):
    """AST visitor detecting unguarded bare sibling imports in research/ modules."""

    def __init__(self, rel_path: str, sibling_modules: frozenset[str]) -> None:
        self.rel_path = rel_path
        self.sibling_modules = sibling_modules
        self.in_script_fallback = False
        self.except_allowed_siblings: list[frozenset[str]] = []
        self.violations: list[BoundaryViolation] = []

    def _is_guarded_for(self, sibling_name: str) -> bool:
        if self.in_script_fallback:
            return True
        return any(sibling_name in allowed for allowed in self.except_allowed_siblings)

    def visit_If(self, node: ast.If) -> None:
        if _is_package_truthy_test(node.test):
            for stmt in node.body:
                self.visit(stmt)
            prev = self.in_script_fallback
            self.in_script_fallback = True
            for stmt in node.orelse:
                self.visit(stmt)
            self.in_script_fallback = prev
            return
        if _is_package_falsy_test(node.test):
            prev = self.in_script_fallback
            self.in_script_fallback = True
            for stmt in node.body:
                self.visit(stmt)
            self.in_script_fallback = prev
            for stmt in node.orelse:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        for stmt in node.body:
            self.visit(stmt)
        pkg_mods = _collect_package_qualified_siblings(node.body)
        for handler in node.handlers:
            if pkg_mods and _is_import_error_handler(handler):
                self.except_allowed_siblings.append(pkg_mods)
                try:
                    for stmt in handler.body:
                        self.visit(stmt)
                finally:
                    self.except_allowed_siblings.pop()
            else:
                for stmt in handler.body:
                    self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)
        for stmt in node.finalbody:
            self.visit(stmt)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split(".")[0]
            if top in self.sibling_modules and not self._is_guarded_for(top):
                self.violations.append(
                    BoundaryViolation(
                        rel_path=self.rel_path,
                        lineno=node.lineno,
                        rule="NO_UNGUARDED_SIBLING_IMPORT",
                        message=(
                            f"Unguarded bare sibling import 'import {alias.name}' "
                            "inside research/; guard with `if __package__:` relative "
                            "import or package-first try/except fallback."
                        ),
                    )
                )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            top = node.module.split(".")[0]
            if top in self.sibling_modules and not self._is_guarded_for(top):
                self.violations.append(
                    BoundaryViolation(
                        rel_path=self.rel_path,
                        lineno=node.lineno,
                        rule="NO_UNGUARDED_SIBLING_IMPORT",
                        message=(
                            f"Unguarded bare sibling import 'from {node.module} import ...' "
                            "inside research/; guard with `if __package__:` relative "
                            "import or package-first try/except fallback."
                        ),
                    )
                )


def scan_file(
    file_path: Path,
    rel_path: str,
    sibling_modules: frozenset[str] | None = None,
) -> list[BoundaryViolation]:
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
    check_siblings = _should_check_unguarded_sibling_import(rel_path)
    if not check_syspath and not check_layer and not check_siblings:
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

    if check_siblings:
        if sibling_modules is None:
            inferred_root = file_path.resolve().parent
            while (
                inferred_root.name != "research"
                and inferred_root != inferred_root.parent
            ):
                inferred_root = inferred_root.parent
            sibling_modules = (
                discover_research_sibling_modules(inferred_root.parent)
                if inferred_root.name == "research"
                else frozenset()
            )
        if sibling_modules:
            visitor = _SiblingImportVisitor(rel_path, sibling_modules)
            visitor.visit(tree)
            violations.extend(visitor.violations)

    violations.sort(key=lambda v: (v.lineno, v.rule, v.message))
    return violations


def check_repo_import_boundaries(
    repo_root: Path = REPO_ROOT,
) -> tuple[bool, list[BoundaryViolation], int]:
    """Scan all relevant Python files under repo_root.

    Returns (passed, violations, files_scanned).
    """
    root = Path(repo_root).resolve()
    sibling_modules = discover_research_sibling_modules(root)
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
            violations.extend(
                scan_file(py_file, rel_path, sibling_modules=sibling_modules)
            )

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
