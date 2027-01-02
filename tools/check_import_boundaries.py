#!/usr/bin/env python3
"""Stdlib-only AST verifier for Python package import boundaries, cycles, and module size.

Enforces five architectural invariants across HUGUR AI:
  1. NO_SYS_PATH_MUTATION: Production modules under desktop/, packaging/, research/,
     non-protected tools/, and unit test suites under tests/, research/tests/ (excluding
     the single shared _bootstrap.py), and desktop/scripts/ must not call
     sys.path.insert() or sys.path.append().
  2. NO_RESEARCH_TO_DESKTOP_IMPORT: Production modules under research/ (excluding
     research/tests/ and research/eval_sets/) must not import desktop or any desktop.*
     submodule.
  3. NO_BARE_SIBLING_IMPORT: Production modules under research/ must use canonical
     `research.*` or package-relative imports rather than bare top-level sibling imports.
  4. NO_INTRA_RESEARCH_CYCLE: Full-graph AST dependency analysis (including lazy
     function-level imports) over production research/ modules must contain zero
     strongly connected components of size > 1.
  5. MODULE_SIZE_RATCHET: Production research/ modules must stay at or below 1,500 LOC
     (with explicit per-file ratchet ceilings for deferred legacy monoliths).

Uses only Python 3.12 standard library modules. Exits 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent

# Trust-root-protected tools/ files derived directly from tools/check_trust_root.py
# (single source of truth; zero drift from PROTECTED_TRUST_ROOT_FILES).
try:
    from tools import check_trust_root as _check_trust_root
except ModuleNotFoundError:
    import check_trust_root as _check_trust_root  # type: ignore[no-redef]

PROTECTED_TOOL_FILES: frozenset[str] = frozenset(
    path
    for path in _check_trust_root.PROTECTED_TRUST_ROOT_FILES
    if path.startswith("tools/") and not path.endswith("/")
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

# Default maximum line count for production research/ modules (including the 5 refactored
# facades: shell.py, pai.py, multi_agent.py, pai_core_bridge.py, verify_loop.py).
DEFAULT_MAX_RESEARCH_MODULE_LOC: int = 1500

# Maximum allowed unused headroom (cap - actual LOC) for a grandfathered legacy module
# before CI requires lowering its ceiling in LEGACY_MODULE_SIZE_RATCHET.
MAX_RATCHET_HEADROOM_LOC: int = 20

# Explicit per-file LOC ratchet ceilings for deferred legacy monoliths in research/.
# Every ceiling matches actual LOC (0 unburned headroom); modules may shrink over
# follow-up waves (with caps lowered in the same PR) and must never grow past their cap.
LEGACY_MODULE_SIZE_RATCHET: dict[str, int] = {
    "research/eval_harness.py": 1881,
    "research/hardware_deep_probe.py": 1821,
    "research/mcp_client.py": 1735,
    "research/automation.py": 1721,
    "research/plugin_manager.py": 1710,
    "research/terminal_executor.py": 1640,
    "research/ingest.py": 1632,
    "research/thinking_engine.py": 1528,
}


@dataclasses.dataclass(frozen=True)
class BoundaryViolation:
    rel_path: str
    lineno: int
    rule: str
    message: str

    def format(self) -> str:
        return f"{self.rel_path}:{self.lineno}: [{self.rule}] {self.message}"


def _is_sys_path_attr(node: ast.AST) -> bool:
    """Return True if node is the `sys.path` attribute expression."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "path"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _is_sys_path_mutation(node: ast.AST) -> str | None:
    """Return mutation kind if node mutates `sys.path` (method call, slice/item assign, +=, or del)."""
    if isinstance(node, ast.Call):
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in ("insert", "append", "extend", "clear")
            and _is_sys_path_attr(func.value)
        ):
            return func.attr
        return None
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and _is_sys_path_attr(target.value):
                return "slice_assign"
        return None
    if isinstance(node, ast.AugAssign):
        if _is_sys_path_attr(node.target):
            return "aug_assign"
        return None
    if isinstance(node, ast.Delete):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and _is_sys_path_attr(target.value):
                return "del_slice"
        return None
    return None


def _should_check_sys_path(rel_path: str) -> bool:
    """Return True if rel_path is subject to the NO_SYS_PATH_MUTATION rule."""
    if rel_path.startswith("research/eval_sets/"):
        return False
    if rel_path in ("research/tests/_bootstrap.py", "tools/tests/_bootstrap.py"):
        return False
    if rel_path in PROTECTED_TOOL_FILES:
        return False
    return True


def _should_check_research_desktop_import(rel_path: str) -> bool:
    """Return True if rel_path is a production module under research/."""
    return (
        rel_path.startswith("research/")
        and not rel_path.startswith("research/tests/")
        and not rel_path.startswith("research/eval_sets/")
    )


def _discover_research_siblings(
    repo_root: Path,
) -> tuple[frozenset[str], dict[str, str]]:
    """Return (top_level_sibling_names, module_name -> rel_path) for production research/."""
    research_dir = repo_root / "research"
    if not research_dir.is_dir():
        return frozenset(), {}

    siblings: set[str] = set()
    mod_to_path: dict[str, str] = {}

    for py_file in sorted(research_dir.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in py_file.parts):
            continue
        rel_path = py_file.relative_to(repo_root).as_posix()
        if not _should_check_research_desktop_import(rel_path):
            continue
        rel_to_res = py_file.relative_to(research_dir)
        parts = list(rel_to_res.parts)
        if parts[-1] == "__init__.py":
            mod_parts = parts[:-1]
        else:
            mod_parts = parts[:-1] + [parts[-1][:-3]]
        if mod_parts:
            siblings.add(mod_parts[0])
            mod_name = "research." + ".".join(mod_parts)
            mod_to_path[mod_name] = rel_path
        else:
            mod_to_path["research"] = rel_path

    siblings.discard("research")
    return frozenset(siblings), mod_to_path


def _rel_path_to_module_info(rel_path: str) -> tuple[str, list[str]]:
    """Return (canonical_module_name, package_parts) for a research/ POSIX rel_path."""
    rel_inside = rel_path.removeprefix("research/")
    parts = rel_inside.split("/")
    is_pkg = parts[-1] == "__init__.py"
    mod_parts = parts[:-1] if is_pkg else parts[:-1] + [parts[-1][:-3]]
    src_mod = "research" + ("." + ".".join(mod_parts) if mod_parts else "")
    pkg_parts = ["research"] + (mod_parts if is_pkg else mod_parts[:-1])
    return src_mod, pkg_parts


def _resolve_research_import_targets(
    node: ast.Import | ast.ImportFrom,
    pkg_parts: list[str],
    known_modules: set[str],
) -> list[str]:
    """Resolve canonical production research.* module targets referenced by an import AST node."""
    targets: list[str] = []

    def _match_deepest(cand: str) -> str | None:
        cur = cand
        while cur and cur != "research":
            if cur in known_modules:
                return cur
            cur = cur.rsplit(".", 1)[0]
        return None

    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.startswith("research."):
                matched = _match_deepest(alias.name)
                if matched:
                    targets.append(matched)
    else:
        if node.level > 0:
            drop = node.level - 1
            if drop <= len(pkg_parts):
                base = pkg_parts[: len(pkg_parts) - drop]
                full = (
                    ".".join(base + node.module.split("."))
                    if node.module
                    else ".".join(base)
                )
                matched = _match_deepest(full)
                if matched:
                    targets.append(matched)
                else:
                    for alias in node.names:
                        sub = _match_deepest(f"{full}.{alias.name}")
                        if sub:
                            targets.append(sub)
        else:
            mod = node.module or ""
            if mod == "research":
                for alias in node.names:
                    sub = _match_deepest(f"research.{alias.name}")
                    if sub:
                        targets.append(sub)
            elif mod.startswith("research."):
                matched = _match_deepest(mod)
                if matched:
                    targets.append(matched)

    return targets


def _find_strongly_connected_components(
    nodes: list[str],
    graph: dict[str, set[str]],
) -> list[list[str]]:
    """Return sorted list of strongly connected components of size > 1 (Tarjan's algorithm)."""
    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index_counter
        indices[v] = index_counter
        lowlinks[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)

        for w in sorted(graph.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlinks[v] = min(lowlinks[v], lowlinks[w])
            elif w in on_stack:
                lowlinks[v] = min(lowlinks[v], indices[w])

        if lowlinks[v] == indices[v]:
            scc: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) > 1:
                sccs.append(sorted(scc))

    for n in sorted(nodes):
        if n not in indices:
            strongconnect(n)

    sccs.sort()
    return sccs


def scan_file(
    file_path: Path,
    rel_path: str,
    *,
    research_siblings: frozenset[str] = frozenset(),
    size_ratchet: dict[str, int] | None = None,
    max_research_loc: int = DEFAULT_MAX_RESEARCH_MODULE_LOC,
) -> list[BoundaryViolation]:
    """Parse a single Python file and return any per-file boundary violations."""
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
    check_research_prod = _should_check_research_desktop_import(rel_path)
    if not check_syspath and not check_research_prod:
        return violations

    if check_research_prod:
        ratchet_map = (
            LEGACY_MODULE_SIZE_RATCHET if size_ratchet is None else size_ratchet
        )
        loc = len(source.splitlines())
        limit = ratchet_map.get(rel_path, max_research_loc)
        if loc > limit:
            violations.append(
                BoundaryViolation(
                    rel_path=rel_path,
                    lineno=1,
                    rule="MODULE_SIZE_RATCHET",
                    message=(
                        f"Module has {loc} LOC, exceeding ceiling of {limit} LOC; "
                        "split new logic into cohesive submodules."
                    ),
                )
            )
        elif rel_path in ratchet_map:
            if loc <= max_research_loc:
                violations.append(
                    BoundaryViolation(
                        rel_path=rel_path,
                        lineno=1,
                        rule="STALE_RATCHET_HEADROOM",
                        message=(
                            f"Module has {loc} LOC (at or below default ceiling of "
                            f"{max_research_loc} LOC); remove it from "
                            "LEGACY_MODULE_SIZE_RATCHET."
                        ),
                    )
                )
            elif limit - loc > MAX_RATCHET_HEADROOM_LOC:
                violations.append(
                    BoundaryViolation(
                        rel_path=rel_path,
                        lineno=1,
                        rule="STALE_RATCHET_HEADROOM",
                        message=(
                            f"Module has {loc} LOC, sitting {limit - loc} LOC below "
                            f"ratchet ceiling of {limit} LOC (max allowed headroom: "
                            f"{MAX_RATCHET_HEADROOM_LOC} LOC); lower its ceiling in "
                            "LEGACY_MODULE_SIZE_RATCHET."
                        ),
                    )
                )

    for node in ast.walk(tree):
        if check_syspath:
            mut_method = _is_sys_path_mutation(node)
            if mut_method is not None:
                if mut_method in ("insert", "append", "extend", "clear"):
                    mut_desc = f"sys.path.{mut_method}() call"
                elif mut_method == "slice_assign":
                    mut_desc = "sys.path[...] subscript/slice assignment"
                elif mut_method == "aug_assign":
                    mut_desc = "sys.path augmented assignment"
                else:
                    mut_desc = "sys.path subscript/slice deletion"
                violations.append(
                    BoundaryViolation(
                        rel_path=rel_path,
                        lineno=getattr(node, "lineno", 1),
                        rule="NO_SYS_PATH_MUTATION",
                        message=(
                            f"Forbidden runtime {mut_desc}; "
                            "resolve imports via canonical package roots."
                        ),
                    )
                )
        if check_research_prod:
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
                    else:
                        first = alias.name.split(".")[0]
                        if first in research_siblings:
                            violations.append(
                                BoundaryViolation(
                                    rel_path=rel_path,
                                    lineno=node.lineno,
                                    rule="NO_BARE_SIBLING_IMPORT",
                                    message=(
                                        f"Forbidden bare sibling import 'import {alias.name}' "
                                        f"inside research/; use 'from research import {alias.name}' "
                                        "or a relative import."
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
                elif node.level == 0 and mod:
                    first = mod.split(".")[0]
                    if first in research_siblings:
                        violations.append(
                            BoundaryViolation(
                                rel_path=rel_path,
                                lineno=node.lineno,
                                rule="NO_BARE_SIBLING_IMPORT",
                                message=(
                                    f"Forbidden bare sibling import 'from {mod} import ...' "
                                    f"inside research/; use 'from research.{mod} import ...' "
                                    "or a relative import."
                                ),
                            )
                        )

    violations.sort(key=lambda v: (v.lineno, v.rule, v.message))
    return violations


def check_intra_research_cycles(repo_root: Path) -> list[BoundaryViolation]:
    """Detect any strongly connected components (size > 1) across production research/ modules."""
    root = Path(repo_root).resolve()
    _siblings, mod_to_path = _discover_research_siblings(root)
    if not mod_to_path:
        return []

    known_modules = set(mod_to_path.keys())
    graph: dict[str, set[str]] = defaultdict(set)
    edge_lines: dict[tuple[str, str], int] = {}

    for _mod_name, rel_path in sorted(mod_to_path.items()):
        py_file = root / rel_path
        try:
            source = py_file.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=rel_path)
        except SyntaxError:
            continue

        src_mod, pkg_parts = _rel_path_to_module_info(rel_path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for target in _resolve_research_import_targets(
                    node, pkg_parts, known_modules
                ):
                    if target != src_mod:
                        graph[src_mod].add(target)
                        edge_key = (src_mod, target)
                        if (
                            edge_key not in edge_lines
                            or node.lineno < edge_lines[edge_key]
                        ):
                            edge_lines[edge_key] = node.lineno

    sccs = _find_strongly_connected_components(list(known_modules), graph)
    violations: list[BoundaryViolation] = []
    for scc in sccs:
        scc_set = set(scc)
        rep_mod = scc[0]
        rep_rel = mod_to_path[rep_mod]
        # Pick the earliest cycle edge leaving rep_mod into another SCC member
        out_edges = sorted(
            (edge_lines[(rep_mod, tgt)], tgt)
            for tgt in graph.get(rep_mod, ())
            if tgt in scc_set and (rep_mod, tgt) in edge_lines
        )
        lineno = out_edges[0][0] if out_edges else 1
        cycle_desc = " <-> ".join(scc)
        violations.append(
            BoundaryViolation(
                rel_path=rep_rel,
                lineno=lineno,
                rule="NO_INTRA_RESEARCH_CYCLE",
                message=(
                    f"Circular intra-research import cycle detected ({len(scc)} modules): "
                    f"{cycle_desc}"
                ),
            )
        )

    violations.sort(key=lambda v: (v.rel_path, v.lineno, v.rule))
    return violations


def check_repo_import_boundaries(
    repo_root: Path = REPO_ROOT,
    *,
    size_ratchet: dict[str, int] | None = None,
    max_research_loc: int = DEFAULT_MAX_RESEARCH_MODULE_LOC,
) -> tuple[bool, list[BoundaryViolation], int]:
    """Scan all relevant Python files under repo_root.

    Returns (passed, violations, files_scanned).
    """
    root = Path(repo_root).resolve()
    violations: list[BoundaryViolation] = []
    files_scanned = 0
    research_siblings, _ = _discover_research_siblings(root)

    for subdir in SCANNED_ROOTS:
        base = root / subdir
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if any(part in _SKIP_DIRS for part in py_file.parts):
                continue
            rel_path = py_file.relative_to(root).as_posix()
            # Historical benchmark inputs are data, outside the executed package tree.
            if rel_path.startswith("tools/corpus/frozen_snapshot/"):
                continue
            files_scanned += 1
            violations.extend(
                scan_file(
                    py_file,
                    rel_path,
                    research_siblings=research_siblings,
                    size_ratchet=size_ratchet,
                    max_research_loc=max_research_loc,
                )
            )

    violations.extend(check_intra_research_cycles(root))
    violations.sort(key=lambda v: (v.rel_path, v.lineno, v.rule))
    return len(violations) == 0, violations, files_scanned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify Python package import boundaries (no research->desktop imports, "
            "no runtime sys.path.insert/append mutations, no bare sibling imports, "
            "no intra-research import cycles, and module-size ratchet)."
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
    print("HUGUR AI PYTHON IMPORT BOUNDARY, CYCLE & MODULE-SIZE AUDIT")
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
