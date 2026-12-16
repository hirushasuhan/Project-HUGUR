"""AST Chassis & Capability Anchor Verifier for HUGUR AI.

Adapted directly from `overmind-core/overmind` (`overmind/chassis.py` & `overmind/enrich.py`):
- Walks workspace Python/JS/TS source files safely (`FOLLOW_SYMLINKS=False`, skipping secrets).
- Builds a symbolic function inventory (`qualname -> rel_path`) and call adjacency map.
- Verifies claimed capability/ticket anchors and trajectory maps against live AST symbols,
  stamping non-matching anchors with `anchor_matched: False` rather than deleting evidence.
"""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

try:
    from research import ingest
except ModuleNotFoundError:
    import ingest


_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        "target",
        ".pai",
    }
)
_PY_EXTS = frozenset({".py"})
_JS_TS_EXTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs"})
_MAX_SOURCE_BYTES = 1_048_576
_JS_FUNC_RE = re.compile(
    r"(?:export\s+(?:async\s+)?)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)|"
    r"(?:export\s+)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?\(",
    re.MULTILINE,
)
_JS_CALL_RE = re.compile(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\s*\(")
_PROVENANCE_SPAN_RE = re.compile(r"^(?P<path>.+?)#L(?P<start>\d+)(?:-L?(?P<end>\d+))?$")


@dataclass
class Chassis:
    functions: Dict[str, str] = field(default_factory=dict)  # qualname -> rel_path
    calls: Dict[str, Set[str]] = field(
        default_factory=dict
    )  # qualname -> set[bare_called_name]
    line_counts: Dict[str, int] = field(default_factory=dict)  # rel_path -> total lines


def module_dotted_path(rel_path: str) -> str:
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    if parts:
        stem, _ = os.path.splitext(parts[-1])
        parts[-1] = stem
        if stem == "__init__":
            parts = parts[:-1]
    return ".".join(parts)


def _dotted(node: ast.expr) -> str:
    parts: List[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def _walk_python_functions(
    tree: ast.Module, rel_path: str, module: str, chassis: Chassis
) -> None:
    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = f"{prefix}{child.name}"
                full = f"{module}.{qualname}" if module else qualname
                chassis.functions[full] = rel_path
                called: Set[str] = set()
                for inner in ast.walk(child):
                    if isinstance(inner, ast.Call):
                        d = _dotted(inner.func)
                        if d:
                            called.add(d.rsplit(".", 1)[-1])
                chassis.calls[full] = called
                visit(child, f"{qualname}.<locals>.")
            elif isinstance(child, ast.ClassDef):
                qualname = f"{prefix}{child.name}"
                full = f"{module}.{qualname}" if module else qualname
                chassis.functions[full] = rel_path
                visit(child, f"{qualname}.")
            else:
                visit(child, prefix)

    visit(tree, "")


def extract_chassis(repo_root: str | Path, max_files: int = 800) -> Chassis:
    """Walks Python and JS/TS files inside `repo_root` safely (symlink/secret gated) to build AST Chassis."""
    chassis = Chassis()
    root_path = Path(repo_root).resolve()
    if not root_path.is_dir() or ingest._is_symlink_or_reparse(str(root_path)):
        return chassis

    scanned = 0
    for cur_root, dirs, files in os.walk(root_path, followlinks=False):
        dirs[:] = [
            d
            for d in sorted(dirs)
            if d.lower() not in _EXCLUDED_DIRS
            and not ingest.is_junk_dir(d)
            and not ingest._is_symlink_or_reparse(os.path.join(cur_root, d))
        ]
        for fname in sorted(files):
            if scanned >= max_files:
                return chassis
            fpath = Path(cur_root) / fname
            if not fpath.is_file() or ingest._is_symlink_or_reparse(str(fpath)):
                continue
            if ingest.is_secret_file(str(fpath)):
                continue
            ext = fpath.suffix.lower()
            if ext not in _PY_EXTS and ext not in _JS_TS_EXTS:
                continue
            try:
                if fpath.stat().st_size > _MAX_SOURCE_BYTES:
                    continue
                rel_path = fpath.relative_to(root_path).as_posix()
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            chassis.line_counts[rel_path] = text.count("\n") + 1
            module = module_dotted_path(rel_path)
            if ext in _PY_EXTS:
                try:
                    tree = ast.parse(text)
                    _walk_python_functions(tree, rel_path, module, chassis)
                except SyntaxError:
                    pass
            else:
                calls_global = set(_JS_CALL_RE.findall(text))
                for m in _JS_FUNC_RE.finditer(text):
                    fn_name = m.group(1) or m.group(2)
                    if fn_name:
                        full = f"{module}.{fn_name}" if module else fn_name
                        chassis.functions[full] = rel_path
                        chassis.calls[full] = calls_global
            scanned += 1
    return chassis


def _name_index(chassis: Chassis) -> Dict[str, Set[str]]:
    index: Dict[str, Set[str]] = {}
    for q in chassis.functions:
        index.setdefault(q.rsplit(".", 1)[-1], set()).add(q)
    return index


def resolve_qualname(
    qualname: str, chassis: Chassis, index: Optional[Dict[str, Set[str]]] = None
) -> Optional[str]:
    if not qualname:
        return None
    if qualname in chassis.functions:
        return qualname
    idx = index if index is not None else _name_index(chassis)
    candidates = idx.get(qualname.rsplit(".", 1)[-1], set())
    for cand in candidates:
        if cand.endswith(qualname) or qualname.endswith(cand):
            return cand
    return next(iter(candidates), None)


def reachable_names(
    entry_qualname: str, chassis: Chassis, max_depth: int = 12
) -> Set[str]:
    """Conservatively computes reachable called bare names from an AST entrypoint."""
    idx = _name_index(chassis)
    entry = resolve_qualname(entry_qualname, chassis, idx)
    if entry is None:
        return set()
    seen: Set[str] = {entry.rsplit(".", 1)[-1]}
    frontier: Set[str] = {entry}
    for _ in range(max_depth):
        next_frontier: Set[str] = set()
        for q in frontier:
            for called in chassis.calls.get(q, ()):
                if called in seen:
                    continue
                seen.add(called)
                next_frontier.update(idx.get(called, set()))
        if not next_frontier:
            break
        frontier = next_frontier
    return seen


def verify_provenance_span(span_ref: str, chassis: Chassis) -> bool:
    """Checks `rel/path.py#L10-L40` stays inside tracked source file line bounds."""
    m = _PROVENANCE_SPAN_RE.match((span_ref or "").strip())
    if not m:
        return False
    rel = m.group("path").replace("\\", "/")
    if rel.startswith(("/", "~")) or ".." in rel.split("/"):
        return False
    total_lines = chassis.line_counts.get(rel)
    if not total_lines:
        return False
    start = int(m.group("start"))
    end = int(m.group("end") or start)
    return 1 <= start <= end <= total_lines


def verify_capability_anchors(card: Dict[str, Any], chassis: Chassis) -> Dict[str, Any]:
    """Tiered verification of capability anchors & trajectory_map against AST Chassis."""
    index = _name_index(chassis)
    out = dict(card)
    verified_anchors: List[Dict[str, Any]] = []
    matched_count = 0
    unmatched_count = 0

    for anchor in card.get("anchors") or []:
        if not isinstance(anchor, dict):
            continue
        item = dict(anchor)
        qn = str(item.get("qualname") or "").strip()
        rel = str(item.get("file") or "").split("#", 1)[0].strip().replace("\\", "/")
        resolved = resolve_qualname(qn, chassis, index)
        file_ok = (not rel) or (
            resolved is not None and chassis.functions.get(resolved) == rel
        )
        span_ok = True
        if item.get("span"):
            span_ok = verify_provenance_span(str(item["span"]), chassis)
        matched = bool(resolved is not None and file_ok and span_ok)
        item["anchor_matched"] = matched
        item["resolved_qualname"] = resolved
        if matched:
            matched_count += 1
        else:
            unmatched_count += 1
        verified_anchors.append(item)

    if verified_anchors:
        out["anchors"] = verified_anchors

    new_tmap: List[Dict[str, Any]] = []
    for entry in card.get("trajectory_map") or []:
        if not isinstance(entry, dict):
            continue
        ent = dict(entry)
        anchors = [str(a) for a in ent.get("anchors") or [] if str(a).strip()]
        ent["anchor_matched"] = bool(anchors) and all(
            resolve_qualname(a, chassis, index) is not None for a in anchors
        )
        new_tmap.append(ent)
    if new_tmap:
        out["trajectory_map"] = new_tmap

    out["chassis_summary"] = {
        "total_functions": len(chassis.functions),
        "matched_anchors": matched_count,
        "unmatched_anchors": unmatched_count,
    }
    return out
