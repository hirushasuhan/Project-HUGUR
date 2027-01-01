#!/usr/bin/env python3
"""Stdlib-only static ES module import boundary verifier for desktop/ui/modules/.

Enforces architectural invariants across Desktop UI ES modules:
  1. NO_UPWARD_LAYER_IMPORT: Strict layered dependency order
       compat (0) < state (1) < client (2) < ui/diagnostics (3) < features (4)
     with desktop/ui/modules/main.js as the composition root (exempt).
     Any static import from a lower layer to a higher layer fails the gate.
  2. MAX_SCC_SIZE_RATCHET: Strongly connected components (cycles) in the static
     import graph must not grow beyond the achieved post-inversion baseline.
  3. MAX_TDZ_CIRCULAR_BINDINGS_RATCHET: Named imports of non-hoisted bindings
     (`export let`, `export const`, `export class`) across intra-SCC circular
     edges must not grow beyond the achieved post-inversion baseline.

Uses only Python 3.12 standard library modules. Exits 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import dataclasses
import posixpath
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODULES_DIR = REPO_ROOT / "desktop" / "ui" / "modules"

# Strict layer hierarchy (lower layers may never import higher layers).
LAYER_ORDER: dict[str, int] = {
    "compat": 0,
    "state": 1,
    "client": 2,
    "ui": 3,
    "diagnostics": 3,
}
FEATURE_LAYER_RANK: int = 4
COMPOSITION_ROOT: str = "main.js"

# Post-inversion baseline ratchets (may shrink over time, must never grow).
# Down from 30-module SCC spanning all layers to 24 feature-only modules (0 lower-layer modules in any SCC).
MAX_SCC_SIZE: int = 24
MAX_TDZ_CIRCULAR_BINDINGS: int = 238

# Regexes for static ES import / re-export statements (applied after comment stripping).
_IMPORT_FROM_RE = re.compile(
    r"""(?m)(?:^|;)\s*(?:import|export)\s+(?P<clause>[^;"']+?)\s+from\s+["'](?P<spec>\.\.?/[^"']+)["']""",
    re.DOTALL,
)
_BARE_IMPORT_RE = re.compile(
    r"""(?m)(?:^|;)\s*import\s+["'](?P<spec>\.\.?/[^"']+)["']"""
)
_TDZ_EXPORT_RE = re.compile(
    r"""(?m)^\s*export\s+(?:let|const|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)"""
)


@dataclasses.dataclass(frozen=True)
class BoundaryViolation:
    code: str
    source: str
    target: str
    message: str


@dataclasses.dataclass(frozen=True)
class AnalysisResult:
    module_count: int
    edge_count: int
    upward_violations: list[BoundaryViolation]
    sccs: list[list[str]]
    max_scc_size: int
    tdz_circular_bindings: list[tuple[str, str, str]]
    ratchet_violations: list[BoundaryViolation]

    @property
    def all_violations(self) -> list[BoundaryViolation]:
        return [*self.upward_violations, *self.ratchet_violations]


def strip_js_comments(source: str) -> str:
    """Remove // and /* */ comments while preserving string/template literals."""
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    i += 1
                    out.append(source[i])
                elif c == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def classify_layer(rel_posix: str) -> tuple[str, int] | None:
    """Return (layer_name, rank) for a module path relative to desktop/ui/modules/."""
    if rel_posix == COMPOSITION_ROOT:
        return None
    top_dir = rel_posix.split("/", 1)[0]
    if top_dir in LAYER_ORDER:
        return (top_dir, LAYER_ORDER[top_dir])
    return ("features", FEATURE_LAYER_RANK)


def _extract_named_imports(clause: str) -> list[str]:
    """Extract original imported symbol names from an ES import/export clause."""
    brace_match = re.search(r"\{([\s\S]*?)\}", clause)
    if not brace_match:
        return []
    names: list[str] = []
    for raw_item in brace_match.group(1).split(","):
        item = raw_item.strip()
        if not item:
            continue
        parts = re.split(r"\s+as\s+", item, maxsplit=1)
        orig = parts[0].strip()
        if orig and orig != "*":
            names.append(orig)
    return names


def _resolve_relative_specifier(src_rel: str, spec: str) -> str:
    src_dir = posixpath.dirname(src_rel)
    joined = posixpath.normpath(posixpath.join(src_dir, spec))
    return joined


def parse_module_imports(
    rel_posix: str, source: str
) -> tuple[list[tuple[str, list[str]]], set[str]]:
    """Return ([(target_rel, [named_symbols])], tdz_exported_names) for a module."""
    cleaned = strip_js_comments(source)
    tdz_exports = set(_TDZ_EXPORT_RE.findall(cleaned))
    edges: dict[str, list[str]] = {}

    for m in _IMPORT_FROM_RE.finditer(cleaned):
        target = _resolve_relative_specifier(rel_posix, m.group("spec"))
        syms = _extract_named_imports(m.group("clause"))
        edges.setdefault(target, []).extend(syms)

    for m in _BARE_IMPORT_RE.finditer(cleaned):
        target = _resolve_relative_specifier(rel_posix, m.group("spec"))
        edges.setdefault(target, [])

    return ([(t, sorted(set(s))) for t, s in sorted(edges.items())], tdz_exports)


def compute_sccs(graph: dict[str, list[str]]) -> list[list[str]]:
    """Iterative-safe Tarjan's SCC algorithm returning components of size > 1."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for neighbor in graph.get(node, ()):
            if neighbor not in graph:
                continue
            if neighbor not in indices:
                strongconnect(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])

        if lowlink[node] == indices[node]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == node:
                    break
            if len(comp) > 1:
                sccs.append(sorted(comp))

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)

    sccs.sort(key=lambda c: (-len(c), c[0]))
    return sccs


def analyze_modules(
    modules_dir: Path = DEFAULT_MODULES_DIR,
    *,
    max_scc_size: int = MAX_SCC_SIZE,
    max_tdz_bindings: int = MAX_TDZ_CIRCULAR_BINDINGS,
) -> AnalysisResult:
    """Analyze all ES modules under modules_dir and verify layer and ratchet invariants."""
    module_files = sorted(modules_dir.rglob("*.js"))
    graph: dict[str, list[str]] = {}
    edge_symbols: dict[tuple[str, str], list[str]] = {}
    tdz_exports_by_mod: dict[str, set[str]] = {}

    for path in module_files:
        rel = path.relative_to(modules_dir).as_posix()
        src = path.read_text(encoding="utf-8")
        imports, tdz_exports = parse_module_imports(rel, src)
        graph[rel] = [target for target, _ in imports]
        tdz_exports_by_mod[rel] = tdz_exports
        for target, syms in imports:
            edge_symbols[(rel, target)] = syms

    upward_violations: list[BoundaryViolation] = []
    edge_count = 0
    for src, targets in sorted(graph.items()):
        src_layer = classify_layer(src)
        for dst in targets:
            edge_count += 1
            if src_layer is None:
                continue
            dst_layer = classify_layer(dst)
            if dst_layer is None:
                upward_violations.append(
                    BoundaryViolation(
                        code="NO_UPWARD_LAYER_IMPORT",
                        source=src,
                        target=dst,
                        message=(
                            f"{src} (layer {src_layer[0]}={src_layer[1]}) must not import "
                            f"composition root {dst}"
                        ),
                    )
                )
                continue
            if src_layer[1] < dst_layer[1]:
                upward_violations.append(
                    BoundaryViolation(
                        code="NO_UPWARD_LAYER_IMPORT",
                        source=src,
                        target=dst,
                        message=(
                            f"{src} (layer {src_layer[0]}={src_layer[1]}) imports higher layer "
                            f"{dst} (layer {dst_layer[0]}={dst_layer[1]})"
                        ),
                    )
                )

    sccs = compute_sccs(graph)
    largest_scc = max((len(c) for c in sccs), default=0)

    mod_to_scc: dict[str, int] = {}
    for idx, comp in enumerate(sccs):
        for mod in comp:
            mod_to_scc[mod] = idx

    tdz_bindings: list[tuple[str, str, str]] = []
    for (src, dst), syms in sorted(edge_symbols.items()):
        if (
            src in mod_to_scc
            and dst in mod_to_scc
            and mod_to_scc[src] == mod_to_scc[dst]
        ):
            dst_tdz = tdz_exports_by_mod.get(dst, set())
            for sym in syms:
                if sym in dst_tdz:
                    tdz_bindings.append((src, dst, sym))

    ratchet_violations: list[BoundaryViolation] = []
    if largest_scc > max_scc_size:
        ratchet_violations.append(
            BoundaryViolation(
                code="MAX_SCC_SIZE_RATCHET",
                source=sccs[0][0] if sccs else "",
                target="",
                message=(
                    f"Largest static import SCC has {largest_scc} modules "
                    f"(ratchet ceiling: {max_scc_size}): {sccs[0]}"
                ),
            )
        )
    if len(tdz_bindings) > max_tdz_bindings:
        ratchet_violations.append(
            BoundaryViolation(
                code="MAX_TDZ_CIRCULAR_BINDINGS_RATCHET",
                source="",
                target="",
                message=(
                    f"Found {len(tdz_bindings)} TDZ-sensitive circular bindings "
                    f"(ratchet ceiling: {max_tdz_bindings})"
                ),
            )
        )

    return AnalysisResult(
        module_count=len(module_files),
        edge_count=edge_count,
        upward_violations=upward_violations,
        sccs=sccs,
        max_scc_size=largest_scc,
        tdz_circular_bindings=tdz_bindings,
        ratchet_violations=ratchet_violations,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Desktop UI ES module layer boundaries and cycle ratchets."
    )
    parser.add_argument(
        "--modules-dir",
        type=Path,
        default=DEFAULT_MODULES_DIR,
        help="Path to desktop/ui/modules directory",
    )
    parser.add_argument(
        "--max-scc-size",
        type=int,
        default=MAX_SCC_SIZE,
        help="Maximum allowed SCC size",
    )
    parser.add_argument(
        "--max-tdz-bindings",
        type=int,
        default=MAX_TDZ_CIRCULAR_BINDINGS,
        help="Maximum allowed TDZ-sensitive circular bindings",
    )
    args = parser.parse_args(argv)

    if not args.modules_dir.is_dir():
        print(
            f"ERROR: Modules directory not found: {args.modules_dir}", file=sys.stderr
        )
        return 1

    result = analyze_modules(
        args.modules_dir,
        max_scc_size=args.max_scc_size,
        max_tdz_bindings=args.max_tdz_bindings,
    )

    print(
        f"Desktop UI JS module boundary check: "
        f"{result.module_count} modules, {result.edge_count} static import edges, "
        f"{len(result.upward_violations)} upward-layer edges, "
        f"largest SCC={result.max_scc_size}/{args.max_scc_size}, "
        f"TDZ circular bindings={len(result.tdz_circular_bindings)}/{args.max_tdz_bindings}"
    )

    if result.all_violations:
        for v in result.all_violations:
            print(f"FAIL [{v.code}]: {v.message}", file=sys.stderr)
        return 1

    print("PASS: Desktop UI JS module layer boundaries and cycle ratchets satisfied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
