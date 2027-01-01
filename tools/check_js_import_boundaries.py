#!/usr/bin/env python3
"""Stdlib-only static verifier for desktop UI ES module import boundaries and cycles.

Enforces strict layered architecture across `desktop/ui/modules/**/*.js`:
  Layer 0: compat/        (legacy script bridge & DOM-ready helper)
  Layer 1: state/         (shared state stores)
  Layer 2: client/        (bridge transport & window lifecycle)
  Layer 3: ui/, diagnostics/  (shared UI coordinators & diagnostics panels)
  Layer 4: feature domains (chat/, cowork/, models/, office/, presets/,
                            projects/, rag/, security/, settings/)
  Root   : main.js        (composition root; may import any layer, never imported)

Checks:
  1. NO_UPWARD_LAYER_IMPORT: Lower layers must never statically import higher layers.
  2. NO_MAIN_IMPORT: No module under desktop/ui/modules/ may statically import main.js.
  3. SCC_SIZE_RATCHET: Largest strongly connected component (size > 1) must not exceed
     MAX_SCC_SIZE.
  4. TDZ_CIRCULAR_BINDINGS_RATCHET: Number of TDZ-sensitive (`let`/`const`/`class`)
     bindings imported across intra-SCC circular edges must not exceed
     MAX_TDZ_CIRCULAR_BINDINGS.

Uses only Python 3.12 standard library modules. Exits 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_MODULES_REL = Path("desktop/ui/modules")

LAYER_ORDER: dict[str, int] = {
    "compat": 0,
    "state": 1,
    "client": 2,
    "ui": 3,
    "diagnostics": 3,
}
FEATURE_LAYER = 4
COMPOSITION_ROOT = "main.js"

# Baseline ratchets (updated as same-layer feature cycles are reduced; must never grow).
MAX_SCC_SIZE: int = 24
MAX_TDZ_CIRCULAR_BINDINGS: int = 238

_STATIC_IMPORT_RE = re.compile(
    r"""^\s*(?P<kw>import|export)\s+(?:(?P<clause>[^;]*?)\s+from\s+)?["'](?P<spec>\.[^"']+)["']""",
    re.MULTILINE,
)
_TDZ_EXPORT_RE = re.compile(
    r"""^\s*export\s+(?:const|let|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b""",
    re.MULTILINE,
)


@dataclasses.dataclass(frozen=True)
class JsBoundaryViolation:
    rel_path: str
    lineno: int
    rule: str
    message: str

    def format(self) -> str:
        return f"{self.rel_path}:{self.lineno}: [{self.rule}] {self.message}"


@dataclasses.dataclass(frozen=True)
class JsImportEdge:
    src: str
    dst: str
    lineno: int
    imported_names: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class JsBoundaryReport:
    files_scanned: int
    total_edges: int
    upward_edges: int
    scc_count: int
    max_scc_size: int
    tdz_circular_bindings: int
    violations: tuple[JsBoundaryViolation, ...]

    @property
    def passed(self) -> bool:
        return len(self.violations) == 0


def get_module_layer(rel_to_modules: str) -> tuple[int | None, str]:
    """Return (layer_rank, layer_label) for a POSIX path relative to desktop/ui/modules/."""
    if rel_to_modules == COMPOSITION_ROOT:
        return None, "main"
    top_dir = rel_to_modules.split("/", 1)[0]
    if top_dir in LAYER_ORDER:
        rank = LAYER_ORDER[top_dir]
        label = "ui/diagnostics" if rank == 3 else top_dir
        return rank, label
    return FEATURE_LAYER, f"feature({top_dir})"


def _strip_js_comments_preserving_newlines(source: str) -> str:
    """Replace JS line/block comments with spaces while keeping line numbers intact."""
    out: list[str] = []
    i = 0
    n = len(source)
    state = "code"
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if state == "code":
            if ch == "/" and nxt == "/":
                out.append("  ")
                i += 2
                state = "line_comment"
                continue
            if ch == "/" and nxt == "*":
                out.append("  ")
                i += 2
                state = "block_comment"
                continue
            if ch in ("'", '"', "`"):
                out.append(ch)
                i += 1
                state = ch
                continue
            out.append(ch)
            i += 1
        elif state == "line_comment":
            if ch == "\n":
                out.append("\n")
                state = "code"
            else:
                out.append(" ")
            i += 1
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                out.append("  ")
                i += 2
                state = "code"
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
        else:
            # Inside string or template literal
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(source[i + 1])
                i += 2
                continue
            if ch == state:
                state = "code"
            i += 1
    return "".join(out)


def _parse_imported_names(clause: str | None) -> tuple[str, ...]:
    """Extract imported original binding names from an ES import clause."""
    if not clause:
        return ()
    names: list[str] = []
    brace_match = re.search(r"\{([^}]*)\}", clause)
    if brace_match:
        for item in brace_match.group(1).split(","):
            part = item.strip()
            if not part:
                continue
            orig = part.split(" as ", 1)[0].strip()
            if orig:
                names.append(orig)
    return tuple(names)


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


def check_js_import_boundaries(
    repo_root: Path = REPO_ROOT,
    *,
    max_scc_size: int = MAX_SCC_SIZE,
    max_tdz_circular_bindings: int = MAX_TDZ_CIRCULAR_BINDINGS,
) -> JsBoundaryReport:
    """Audit ES module import layers, SCCs, and TDZ circular bindings under desktop/ui/modules/."""
    root = Path(repo_root).resolve()
    modules_dir = (root / UI_MODULES_REL).resolve()
    if not modules_dir.is_dir():
        return JsBoundaryReport(
            files_scanned=0,
            total_edges=0,
            upward_edges=0,
            scc_count=0,
            max_scc_size=0,
            tdz_circular_bindings=0,
            violations=(),
        )

    js_files = sorted(modules_dir.rglob("*.js"))
    known_modules: set[str] = {
        f.relative_to(modules_dir).as_posix() for f in js_files
    }

    graph: dict[str, set[str]] = defaultdict(set)
    edges: list[JsImportEdge] = []
    tdz_exports: dict[str, set[str]] = defaultdict(set)
    violations: list[JsBoundaryViolation] = []
    upward_count = 0

    for js_file in js_files:
        src_rel = js_file.relative_to(modules_dir).as_posix()
        repo_rel = f"{UI_MODULES_REL.as_posix()}/{src_rel}"
        raw_source = js_file.read_text(encoding="utf-8", errors="replace")
        cleaned = _strip_js_comments_preserving_newlines(raw_source)

        for export_m in _TDZ_EXPORT_RE.finditer(cleaned):
            tdz_exports[src_rel].add(export_m.group(1))

        src_rank, src_label = get_module_layer(src_rel)
        seen_edge_targets: set[tuple[str, int]] = set()

        for imp_m in _STATIC_IMPORT_RE.finditer(cleaned):
            spec = imp_m.group("spec")
            try:
                resolved = (js_file.parent / spec).resolve()
                dst_rel = resolved.relative_to(modules_dir).as_posix()
            except ValueError:
                continue
            if dst_rel not in known_modules or dst_rel == src_rel:
                continue

            lineno = cleaned[: imp_m.start("kw")].count("\n") + 1
            if (dst_rel, lineno) in seen_edge_targets:
                continue
            seen_edge_targets.add((dst_rel, lineno))

            imported_names = _parse_imported_names(imp_m.group("clause"))
            graph[src_rel].add(dst_rel)
            edges.append(
                JsImportEdge(
                    src=src_rel,
                    dst=dst_rel,
                    lineno=lineno,
                    imported_names=imported_names,
                )
            )

            if dst_rel == COMPOSITION_ROOT:
                violations.append(
                    JsBoundaryViolation(
                        rel_path=repo_rel,
                        lineno=lineno,
                        rule="NO_MAIN_IMPORT",
                        message=(
                            f"Module '{src_rel}' must not import composition root "
                            f"'{COMPOSITION_ROOT}'."
                        ),
                    )
                )
                continue

            dst_rank, dst_label = get_module_layer(dst_rel)
            if src_rank is not None and dst_rank is not None and src_rank < dst_rank:
                upward_count += 1
                violations.append(
                    JsBoundaryViolation(
                        rel_path=repo_rel,
                        lineno=lineno,
                        rule="NO_UPWARD_LAYER_IMPORT",
                        message=(
                            f"Forbidden upward layer import from {src_label} "
                            f"('{src_rel}') to {dst_label} ('{dst_rel}')."
                        ),
                    )
                )

    sccs = _find_strongly_connected_components(sorted(known_modules), graph)
    largest_scc = max((len(s) for s in sccs), default=0)

    scc_membership: dict[str, int] = {}
    for idx, scc in enumerate(sccs):
        for mod in scc:
            scc_membership[mod] = idx

    tdz_circular_count = 0
    for edge in edges:
        src_scc = scc_membership.get(edge.src)
        if src_scc is not None and src_scc == scc_membership.get(edge.dst):
            dst_tdz = tdz_exports.get(edge.dst, set())
            for name in edge.imported_names:
                if name in dst_tdz:
                    tdz_circular_count += 1

    if largest_scc > max_scc_size:
        violations.append(
            JsBoundaryViolation(
                rel_path=f"{UI_MODULES_REL.as_posix()}/{COMPOSITION_ROOT}",
                lineno=1,
                rule="SCC_SIZE_RATCHET",
                message=(
                    f"Largest circular SCC has {largest_scc} modules, exceeding "
                    f"ratchet ceiling of {max_scc_size}."
                ),
            )
        )

    if tdz_circular_count > max_tdz_circular_bindings:
        violations.append(
            JsBoundaryViolation(
                rel_path=f"{UI_MODULES_REL.as_posix()}/{COMPOSITION_ROOT}",
                lineno=1,
                rule="TDZ_CIRCULAR_BINDINGS_RATCHET",
                message=(
                    f"Detected {tdz_circular_count} TDZ-sensitive circular bindings, "
                    f"exceeding ratchet ceiling of {max_tdz_circular_bindings}."
                ),
            )
        )

    violations.sort(key=lambda v: (v.rel_path, v.lineno, v.rule, v.message))
    return JsBoundaryReport(
        files_scanned=len(js_files),
        total_edges=len(edges),
        upward_edges=upward_count,
        scc_count=len(sccs),
        max_scc_size=largest_scc,
        tdz_circular_bindings=tdz_circular_count,
        violations=tuple(violations),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify desktop/ui/modules/ ES module layer boundaries, SCC size ratchet, "
            "and TDZ-sensitive circular binding ratchet."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory to scan (default: parent of tools/).",
    )
    args = parser.parse_args(argv)

    report = check_js_import_boundaries(args.repo_root)
    print("=" * 80)
    print("HUGUR AI DESKTOP UI ES MODULE BOUNDARY & CYCLE AUDIT")
    print("=" * 80)
    print(f"Files scanned          : {report.files_scanned}")
    print(f"Static import edges    : {report.total_edges}")
    print(f"Upward layer edges     : {report.upward_edges}")
    print(
        f"Circular SCCs (max)    : {report.scc_count} "
        f"(largest={report.max_scc_size}, cap={MAX_SCC_SIZE})"
    )
    print(
        f"TDZ circular bindings  : {report.tdz_circular_bindings} "
        f"(cap={MAX_TDZ_CIRCULAR_BINDINGS})"
    )
    print(f"Violations             : {len(report.violations)}")
    if report.violations:
        print("")
        for v in report.violations:
            print(f"  [FAIL] {v.format()}")
    print("=" * 80)
    print(f"JS IMPORT BOUNDARY AUDIT VERDICT: {'PASS' if report.passed else 'FAIL'}")
    print("=" * 80)
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
