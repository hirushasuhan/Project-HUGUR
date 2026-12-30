"""Graphify Structural Workspace Engine & Anti-Corruption Bridge (Phase 2 / Plan 04).

Embedded Hybrid ACL implementing Graphify's deterministic code/doc graph capabilities
inside HUGUR AI without requiring heavy external setup on offline Windows hosts:
  1. Incremental SHA-256 cached AST extraction (Python `ast` + regex fallback for JS/TS/Rust/Go/C/MD).
  2. Community clustering (Leiden/Louvain via networkx if installed, deterministic label-prop fallback)
     with order-independent XOR topology-hash partition caching.
  3. Structural analytics: `god_nodes()` (filtered by `_BUILTIN_NOISE_LABELS`),
     `surprising_connections()`, `find_import_cycles()`, and `blast_radius()` (`affected`).
  4. Seed-first, file-first, hop-ordered `query_context()` cut cleanly at `token_budget * 3` chars
     with relational-intent verb exclusion and Plane C `ReflectionStore` overlay attachment.
  5. Debounced `WorkspaceGraphWatcher` for sub-350ms incremental file-save sync.

Security (`T49`): Rejects symlink/reparse escapes via `is_relative_to()` + `FOLLOW_SYMLINKS=False`,
blocks secret files via `ingest.is_secret_file()`, and bounds graph payload sizes (`64 MiB` local /
`512 MiB` hard ceiling matching `graphify/security.py`).
"""

from __future__ import annotations

import ast
import bisect
import concurrent.futures
import hashlib
import heapq
import json
import multiprocessing
import os
import pickle
import re
import stat
import threading
import time
import zlib
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from research import ingest, path_security
    from research.atomic_io import atomic_write_bytes
    from research.memory_reflector import ReflectionStore
else:
    if __package__ == "research":
        from research import ingest, path_security
        from research.atomic_io import atomic_write_bytes
        from research.memory_reflector import ReflectionStore
    else:
        import ingest
        import path_security
        from atomic_io import atomic_write_bytes
        from memory_reflector import ReflectionStore


try:
    import networkx as _nx  # type: ignore[import-not-found]
except Exception:
    _nx = None  # type: ignore[assignment]


DEFAULT_MAX_GRAPH_BYTES = 64 * 1024 * 1024
HARD_MAX_GRAPH_BYTES = 512 * 1024 * 1024
_STAT_CACHE_SAFETY_WINDOW_NS = 2_000_000_000
_PARALLEL_PYTHON_THRESHOLD = 24
_MAX_PARSE_WORKERS = 4
_DELTA_COMPACT_MAX_ENTRIES = 64
_DELTA_COMPACT_MAX_BYTES = 2 * 1024 * 1024
_SECRET_FILENAMES = frozenset(
    {".env", "cloud_ai.json", "credentials.json", "tokens.json"}
)
_POP_SCOPE = object()
_LEAF_NODE_TYPES = frozenset(
    {
        ast.Constant,
        ast.Name,
        ast.Load,
        ast.Store,
        ast.Del,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.MatMult,
        ast.Div,
        ast.Mod,
        ast.Pow,
        ast.LShift,
        ast.RShift,
        ast.BitOr,
        ast.BitXor,
        ast.BitAnd,
        ast.FloorDiv,
        ast.Invert,
        ast.Not,
        ast.UAdd,
        ast.USub,
        ast.And,
        ast.Or,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.Is,
        ast.IsNot,
        ast.In,
        ast.NotIn,
        ast.Pass,
        ast.Break,
        ast.Continue,
        ast.Global,
        ast.Nonlocal,
        ast.alias,
    }
)
_TRY_STAR_TYPE = getattr(ast, "TryStar", None)
_MATCH_TYPE = getattr(ast, "Match", None)
_MATCH_CASE_TYPE = getattr(ast, "match_case", None)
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
        ".hugur",
        ".idea",
        ".vscode",
        "coverage",
        ".pytest_cache",
    }
)
_CODE_EXTS = frozenset(
    {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".rs",
        ".go",
        ".c",
        ".cpp",
        ".h",
        ".md",
        ".html",
    }
)
_BUILTIN_NOISE_LABELS = frozenset(
    {
        "dict",
        "list",
        "set",
        "tuple",
        "str",
        "int",
        "float",
        "bool",
        "len",
        "print",
        "range",
        "enumerate",
        "isinstance",
        "hasattr",
        "getattr",
        "setattr",
        "super",
        "open",
        "Exception",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "tostring",
        "console",
        "log",
        "json",
        "math",
        "object",
        "array",
        "string",
        "number",
    }
)
_RELATIONAL_INTENT_VERBS = frozenset(
    {
        "call",
        "calls",
        "called",
        "use",
        "uses",
        "used",
        "import",
        "imports",
        "imported",
        "depend",
        "depends",
        "affect",
        "affects",
        "affected",
        "trace",
        "path",
        "between",
    }
)
_GENERIC_FN_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function|class|const|fn|struct|impl|interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_GENERIC_IMPORT_RE = re.compile(
    r"(?:from\s+['\"]([^'\"]+)['\"]|import\s+['\"]([^'\"]+)['\"]|use\s+([A-Za-z0-9_:]+)\s*;)",
)
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$", re.MULTILINE)


def _max_graph_bytes_limit() -> int:
    raw = os.environ.get("HUGUR_MAX_GRAPH_BYTES", "").strip()
    if raw:
        try:
            val = int(raw)
            return max(1024 * 1024, min(HARD_MAX_GRAPH_BYTES, val))
        except ValueError:
            pass
    return DEFAULT_MAX_GRAPH_BYTES


def _atomic_write_json(path: Path, payload: Any) -> None:
    raw_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    if len(raw_bytes) > _max_graph_bytes_limit():
        raise ValueError("Graph payload exceeds configured max graph byte limit.")
    atomic_write_bytes(path, raw_bytes)


_MASK64 = 0xFFFFFFFFFFFFFFFF
_NODE_HASH_SEED_LO = 0x243F6A88
_NODE_HASH_SEED_HI = 0x85A308D3
_EDGE_HASH_SEED_LO = 0x13198A2E
_EDGE_HASH_SEED_HI = 0x03707344
_CRC32 = zlib.crc32


def _node_topo_hash(nid: str, _crc32: Any = _CRC32) -> int:
    raw = nid.encode()
    c1 = _crc32(raw, _NODE_HASH_SEED_LO)
    c2 = _crc32(raw, c1 ^ _NODE_HASH_SEED_HI)
    x = (((c1 << 32) | c2) + 0x9E3779B97F4A7C15) & _MASK64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    lo = (x ^ (x >> 31)) & _MASK64
    hi = ((lo * 0x94D049BB133111EB) ^ (c2 << 32) ^ c1) & _MASK64
    return (hi << 64) | lo


def _edge_topo_hash(u: str, v: str, rel: str, _crc32: Any = _CRC32) -> int:
    a, b = (u, v) if u <= v else (v, u)
    raw = f"{a}\x00{b}\x00{rel}".encode()
    c1 = _crc32(raw, _EDGE_HASH_SEED_LO)
    c2 = _crc32(raw, c1 ^ _EDGE_HASH_SEED_HI)
    x = (((c1 << 32) | c2) + 0x9E3779B97F4A7C15) & _MASK64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    lo = (x ^ (x >> 31)) & _MASK64
    hi = ((lo * 0x94D049BB133111EB) ^ (c2 << 32) ^ c1) & _MASK64
    return (hi << 64) | lo


def _topology_hash(nodes: Iterable[str], edges: Iterable[tuple[str, str, str]]) -> str:
    """Order-independent 128-bit XOR topology fingerprint."""
    acc = 0
    for nid in nodes:
        acc ^= _node_topo_hash(nid)
    for u, v, rel in edges:
        acc ^= _edge_topo_hash(u, v, rel)
    return f"{acc:032x}"


def _walk_order_key(rel_path: str) -> tuple[tuple[int, str], ...]:
    """Deterministic key matching sorted top-down directory traversal order."""
    parts = rel_path.split("/")
    return tuple((1, p) for p in parts[:-1]) + ((0, parts[-1]),)


def _unique_ngrams(text: str, n: int) -> set[str]:
    length = len(text)
    if length < n:
        return set()
    return {text[i : i + n] for i in range(length - n + 1)}


def _extract_generic_file_text(
    rel_path: str, text: str, lang: str = "text"
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    file_nid = f"file::{rel_path}"
    nodes: list[dict[str, Any]] = [
        {
            "id": file_nid,
            "label": Path(rel_path).name,
            "kind": "doc" if rel_path.endswith(".md") else "file",
            "source_file": rel_path,
            "line": 1,
            "lang": lang,
        }
    ]
    edges: list[dict[str, Any]] = []
    if rel_path.endswith(".md"):
        for m in _MD_HEADING_RE.finditer(text[:24000]):
            title = m.group(2).strip()[:80]
            if not title:
                continue
            sec_nid = (
                f"{rel_path}#{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')}"
            )
            line_no = text[: m.start()].count("\n") + 1
            nodes.append(
                {
                    "id": sec_nid,
                    "label": title,
                    "kind": "doc_section",
                    "source_file": rel_path,
                    "line": line_no,
                    "lang": "markdown",
                }
            )
            edges.append(
                {
                    "source": file_nid,
                    "target": sec_nid,
                    "relation": "contains_doc",
                    "confidence": "EXTRACTED",
                }
            )
    else:
        for m in _GENERIC_FN_RE.finditer(text[:48000]):
            name = m.group(1)
            if name.lower() in _BUILTIN_NOISE_LABELS:
                continue
            line_no = text[: m.start()].count("\n") + 1
            sym_nid = f"{rel_path}::{name}"
            nodes.append(
                {
                    "id": sym_nid,
                    "label": name,
                    "kind": "symbol",
                    "source_file": rel_path,
                    "line": line_no,
                    "lang": lang,
                }
            )
            edges.append(
                {
                    "source": file_nid,
                    "target": sym_nid,
                    "relation": "defines",
                    "confidence": "EXTRACTED",
                }
            )
        for m in _GENERIC_IMPORT_RE.finditer(text[:24000]):
            mod = m.group(1) or m.group(2) or m.group(3)
            if mod:
                edges.append(
                    {
                        "source": file_nid,
                        "target": f"mod::{mod}",
                        "target_name": mod,
                        "relation": "imports",
                        "confidence": "EXTRACTED",
                    }
                )
    return nodes, edges


def _extract_python_file_ast(
    rel_path: str, text: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    file_nid = f"file::{rel_path}"
    nodes: list[dict[str, Any]] = [
        {
            "id": file_nid,
            "label": Path(rel_path).name,
            "kind": "file",
            "source_file": rel_path,
            "line": 1,
            "lang": "python",
        }
    ]
    edges: list[dict[str, Any]] = []
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return _extract_generic_file_text(rel_path, text, lang="python")

    scope_stack: list[str] = []
    seen_calls: set[tuple[str, str]] = set()
    stack: list[Any] = list(reversed(tree.body))

    stack_pop = stack.pop
    stack_append = stack.append
    nodes_append = nodes.append
    edges_append = edges.append
    seen_add = seen_calls.add
    leaf_types = _LEAF_NODE_TYPES
    pop_sentinel = _POP_SCOPE
    noise = _BUILTIN_NOISE_LABELS

    class_type = ast.ClassDef
    fn_type = ast.FunctionDef
    async_fn_type = ast.AsyncFunctionDef
    call_type = ast.Call
    name_type = ast.Name
    attr_type = ast.Attribute
    import_type = ast.Import
    import_from_type = ast.ImportFrom
    expr_type = ast.Expr
    assign_type = ast.Assign
    aug_assign_type = ast.AugAssign
    ann_assign_type = ast.AnnAssign
    return_type = ast.Return
    subscript_type = ast.Subscript
    binop_type = ast.BinOp
    unaryop_type = ast.UnaryOp
    boolop_type = ast.BoolOp
    compare_type = ast.Compare
    if_type = ast.If
    ifexp_type = ast.IfExp
    for_type = ast.For
    async_for_type = ast.AsyncFor
    while_type = ast.While
    with_type = ast.With
    async_with_type = ast.AsyncWith
    withitem_type = ast.withitem
    try_type = ast.Try
    try_star_type = _TRY_STAR_TYPE
    except_handler_type = ast.ExceptHandler
    match_type = _MATCH_TYPE
    match_case_type = _MATCH_CASE_TYPE
    list_type = ast.List
    tuple_type = ast.Tuple
    set_type = ast.Set
    dict_type = ast.Dict
    keyword_type = ast.keyword
    arg_type = ast.arg
    arguments_type = ast.arguments
    joined_str_type = ast.JoinedStr
    formatted_val_type = ast.FormattedValue
    listcomp_type = ast.ListComp
    setcomp_type = ast.SetComp
    genexp_type = ast.GeneratorExp
    dictcomp_type = ast.DictComp
    comprehension_type = ast.comprehension
    lambda_type = ast.Lambda
    raise_type = ast.Raise
    assert_type = ast.Assert
    await_type = ast.Await
    yield_type = ast.Yield
    yield_from_type = ast.YieldFrom
    starred_type = ast.Starred
    slice_type = ast.Slice
    named_expr_type = ast.NamedExpr
    delete_type = ast.Delete
    ast_base = ast.AST

    while stack:
        node = stack_pop()
        if node is pop_sentinel:
            scope_stack.pop()
            continue
        ntype = type(node)
        if ntype in leaf_types:
            continue

        if ntype is fn_type or ntype is async_fn_type:
            sym_nid = f"{rel_path}::{node.name}"
            nodes_append(
                {
                    "id": sym_nid,
                    "label": node.name,
                    "kind": "function",
                    "source_file": rel_path,
                    "line": int(getattr(node, "lineno", 1) or 1),
                    "lang": "python",
                }
            )
            edges_append(
                {
                    "source": file_nid,
                    "target": sym_nid,
                    "relation": "defines",
                    "confidence": "EXTRACTED",
                }
            )
            scope_stack.append(sym_nid)
            stack_append(pop_sentinel)
            type_params = getattr(node, "type_params", None)
            if type_params:
                for tp in reversed(type_params):
                    if type(tp) not in leaf_types:
                        stack_append(tp)
            ret = node.returns
            if ret is not None and type(ret) not in leaf_types:
                stack_append(ret)
            for dec in reversed(node.decorator_list):
                if type(dec) not in leaf_types:
                    stack_append(dec)
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            if node.args is not None:
                stack_append(node.args)
            continue

        if ntype is class_type:
            sym_nid = f"{rel_path}::{node.name}"
            nodes_append(
                {
                    "id": sym_nid,
                    "label": node.name,
                    "kind": "class",
                    "source_file": rel_path,
                    "line": int(getattr(node, "lineno", 1) or 1),
                    "lang": "python",
                }
            )
            edges_append(
                {
                    "source": file_nid,
                    "target": sym_nid,
                    "relation": "defines",
                    "confidence": "EXTRACTED",
                }
            )
            scope_stack.append(sym_nid)
            stack_append(pop_sentinel)
            type_params = getattr(node, "type_params", None)
            if type_params:
                for tp in reversed(type_params):
                    if type(tp) not in leaf_types:
                        stack_append(tp)
            for dec in reversed(node.decorator_list):
                if type(dec) not in leaf_types:
                    stack_append(dec)
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            for kw in reversed(node.keywords):
                stack_append(kw)
            for base in reversed(node.bases):
                if type(base) not in leaf_types:
                    stack_append(base)
            continue

        if ntype is import_type:
            for alias in node.names:
                edges_append(
                    {
                        "source": file_nid,
                        "target": f"mod::{alias.name}",
                        "target_name": alias.name,
                        "relation": "imports",
                        "confidence": "EXTRACTED",
                    }
                )
            continue

        if ntype is import_from_type:
            if node.module:
                edges_append(
                    {
                        "source": file_nid,
                        "target": f"mod::{node.module}",
                        "target_name": node.module,
                        "relation": "imports",
                        "confidence": "EXTRACTED",
                    }
                )
            continue

        if not scope_stack:
            # Module level: traverse only statement suites (body, handlers, orelse, finalbody, cases).
            if (
                ntype is if_type
                or ntype is for_type
                or ntype is async_for_type
                or ntype is while_type
            ):
                for stmt in reversed(node.orelse):
                    if type(stmt) not in leaf_types:
                        stack_append(stmt)
                for stmt in reversed(node.body):
                    if type(stmt) not in leaf_types:
                        stack_append(stmt)
            elif (
                ntype is with_type
                or ntype is async_with_type
                or ntype is except_handler_type
                or ntype is match_case_type
            ):
                for stmt in reversed(node.body):
                    if type(stmt) not in leaf_types:
                        stack_append(stmt)
            elif ntype is try_type or ntype is try_star_type:
                for stmt in reversed(node.finalbody):
                    if type(stmt) not in leaf_types:
                        stack_append(stmt)
                for stmt in reversed(node.orelse):
                    if type(stmt) not in leaf_types:
                        stack_append(stmt)
                for h in reversed(node.handlers):
                    stack_append(h)
                for stmt in reversed(node.body):
                    if type(stmt) not in leaf_types:
                        stack_append(stmt)
            elif ntype is match_type:
                for mc in reversed(node.cases):
                    stack_append(mc)
            continue

        # In-scope traversal with direct AST attribute dispatch
        if ntype is call_type:
            func = node.func
            ftype = type(func)
            callee = (
                func.id
                if ftype is name_type
                else (func.attr if ftype is attr_type else "")
            )
            if callee and len(callee) >= 2:
                callee_low = callee.lower()
                if callee_low not in noise:
                    for enclosing_sym_nid in scope_stack:
                        call_key = (enclosing_sym_nid, callee_low)
                        if call_key not in seen_calls:
                            seen_add(call_key)
                            edges_append(
                                {
                                    "source": enclosing_sym_nid,
                                    "target": f"sym::{callee}",
                                    "target_name": callee,
                                    "relation": "calls",
                                    "confidence": "EXTRACTED",
                                }
                            )
            for kw in reversed(node.keywords):
                val = kw.value
                if type(val) not in leaf_types:
                    stack_append(val)
            for a in reversed(node.args):
                if type(a) not in leaf_types:
                    stack_append(a)
            if ftype not in leaf_types:
                stack_append(func)
            continue

        if (
            ntype is attr_type
            or ntype is expr_type
            or ntype is keyword_type
            or ntype is await_type
            or ntype is yield_from_type
            or ntype is starred_type
        ):
            val = node.value
            if type(val) not in leaf_types:
                stack_append(val)
        elif ntype is return_type or ntype is yield_type:
            val = node.value
            if val is not None and type(val) not in leaf_types:
                stack_append(val)
        elif ntype is arg_type:
            ann = node.annotation
            if ann is not None and type(ann) not in leaf_types:
                stack_append(ann)
        elif ntype is assign_type:
            val = node.value
            if type(val) not in leaf_types:
                stack_append(val)
            for t in reversed(node.targets):
                if type(t) not in leaf_types:
                    stack_append(t)
        elif ntype is subscript_type:
            sl = node.slice
            if type(sl) not in leaf_types:
                stack_append(sl)
            val = node.value
            if type(val) not in leaf_types:
                stack_append(val)
        elif ntype is binop_type:
            right = node.right
            if type(right) not in leaf_types:
                stack_append(right)
            left = node.left
            if type(left) not in leaf_types:
                stack_append(left)
        elif ntype is compare_type:
            for c in reversed(node.comparators):
                if type(c) not in leaf_types:
                    stack_append(c)
            left = node.left
            if type(left) not in leaf_types:
                stack_append(left)
        elif ntype is if_type or ntype is while_type:
            for stmt in reversed(node.orelse):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            test = node.test
            if type(test) not in leaf_types:
                stack_append(test)
        elif ntype is list_type or ntype is tuple_type or ntype is set_type:
            for elt in reversed(node.elts):
                if type(elt) not in leaf_types:
                    stack_append(elt)
        elif ntype is dict_type:
            for v in reversed(node.values):
                if type(v) not in leaf_types:
                    stack_append(v)
            for k in reversed(node.keys):
                if k is not None and type(k) not in leaf_types:
                    stack_append(k)
        elif ntype is boolop_type or ntype is joined_str_type:
            for v in reversed(node.values):
                if type(v) not in leaf_types:
                    stack_append(v)
        elif ntype is unaryop_type:
            op = node.operand
            if type(op) not in leaf_types:
                stack_append(op)
        elif ntype is formatted_val_type:
            fs = node.format_spec
            if fs is not None and type(fs) not in leaf_types:
                stack_append(fs)
            val = node.value
            if type(val) not in leaf_types:
                stack_append(val)
        elif ntype is ann_assign_type:
            val = node.value
            if val is not None and type(val) not in leaf_types:
                stack_append(val)
            ann = node.annotation
            if type(ann) not in leaf_types:
                stack_append(ann)
            tgt = node.target
            if type(tgt) not in leaf_types:
                stack_append(tgt)
        elif ntype is aug_assign_type or ntype is named_expr_type:
            val = node.value
            if type(val) not in leaf_types:
                stack_append(val)
            tgt = node.target
            if type(tgt) not in leaf_types:
                stack_append(tgt)
        elif ntype is ifexp_type:
            oe = node.orelse
            if type(oe) not in leaf_types:
                stack_append(oe)
            bd = node.body
            if type(bd) not in leaf_types:
                stack_append(bd)
            test = node.test
            if type(test) not in leaf_types:
                stack_append(test)
        elif ntype is for_type or ntype is async_for_type:
            for stmt in reversed(node.orelse):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            it = node.iter
            if type(it) not in leaf_types:
                stack_append(it)
            tgt = node.target
            if type(tgt) not in leaf_types:
                stack_append(tgt)
        elif ntype is with_type or ntype is async_with_type:
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            for item in reversed(node.items):
                stack_append(item)
        elif ntype is withitem_type:
            ov = node.optional_vars
            if ov is not None and type(ov) not in leaf_types:
                stack_append(ov)
            ce = node.context_expr
            if type(ce) not in leaf_types:
                stack_append(ce)
        elif ntype is try_type or ntype is try_star_type:
            for stmt in reversed(node.finalbody):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            for stmt in reversed(node.orelse):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            for h in reversed(node.handlers):
                stack_append(h)
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
        elif ntype is except_handler_type:
            for stmt in reversed(node.body):
                if type(stmt) not in leaf_types:
                    stack_append(stmt)
            et = node.type
            if et is not None and type(et) not in leaf_types:
                stack_append(et)
        elif ntype is arguments_type:
            for d in reversed(node.defaults):
                if type(d) not in leaf_types:
                    stack_append(d)
            kwarg = node.kwarg
            if (
                kwarg is not None
                and kwarg.annotation is not None
                and type(kwarg.annotation) not in leaf_types
            ):
                stack_append(kwarg.annotation)
            for kd in reversed(node.kw_defaults):
                if kd is not None and type(kd) not in leaf_types:
                    stack_append(kd)
            for a in reversed(node.kwonlyargs):
                ann = a.annotation
                if ann is not None and type(ann) not in leaf_types:
                    stack_append(ann)
            vararg = node.vararg
            if (
                vararg is not None
                and vararg.annotation is not None
                and type(vararg.annotation) not in leaf_types
            ):
                stack_append(vararg.annotation)
            for a in reversed(node.args):
                ann = a.annotation
                if ann is not None and type(ann) not in leaf_types:
                    stack_append(ann)
            for a in reversed(node.posonlyargs):
                ann = a.annotation
                if ann is not None and type(ann) not in leaf_types:
                    stack_append(ann)
        elif ntype is listcomp_type or ntype is setcomp_type or ntype is genexp_type:
            for gen in reversed(node.generators):
                stack_append(gen)
            elt = node.elt
            if type(elt) not in leaf_types:
                stack_append(elt)
        elif ntype is dictcomp_type:
            for gen in reversed(node.generators):
                stack_append(gen)
            val = node.value
            if type(val) not in leaf_types:
                stack_append(val)
            key = node.key
            if type(key) not in leaf_types:
                stack_append(key)
        elif ntype is comprehension_type:
            for cond in reversed(node.ifs):
                if type(cond) not in leaf_types:
                    stack_append(cond)
            it = node.iter
            if type(it) not in leaf_types:
                stack_append(it)
            tgt = node.target
            if type(tgt) not in leaf_types:
                stack_append(tgt)
        elif ntype is lambda_type:
            bd = node.body
            if type(bd) not in leaf_types:
                stack_append(bd)
            if node.args is not None:
                stack_append(node.args)
        elif ntype is raise_type:
            cause = node.cause
            if cause is not None and type(cause) not in leaf_types:
                stack_append(cause)
            exc = node.exc
            if exc is not None and type(exc) not in leaf_types:
                stack_append(exc)
        elif ntype is assert_type:
            msg = node.msg
            if msg is not None and type(msg) not in leaf_types:
                stack_append(msg)
            test = node.test
            if type(test) not in leaf_types:
                stack_append(test)
        elif ntype is slice_type:
            st_node = node.step
            if st_node is not None and type(st_node) not in leaf_types:
                stack_append(st_node)
            up = node.upper
            if up is not None and type(up) not in leaf_types:
                stack_append(up)
            lo = node.lower
            if lo is not None and type(lo) not in leaf_types:
                stack_append(lo)
        elif ntype is delete_type:
            for t in reversed(node.targets):
                if type(t) not in leaf_types:
                    stack_append(t)
        else:
            # Generic fallback for rare AST nodes (Match, TypeAlias, TypeVar, etc.)
            for field_name in reversed(node._fields):
                field_val = getattr(node, field_name, None)
                if field_val is None:
                    continue
                if isinstance(field_val, ast_base):
                    if type(field_val) not in leaf_types:
                        stack_append(field_val)
                elif isinstance(field_val, list):
                    for item in reversed(field_val):
                        if isinstance(item, ast_base) and type(item) not in leaf_types:
                            stack_append(item)

    return nodes, edges


def _extract_python_batch_worker(
    batch: Sequence[tuple[int, str, str, str]],
) -> list[tuple[int, bool, list[dict[str, Any]], list[dict[str, Any]]]]:
    """Top-level picklable worker for bounded ProcessPoolExecutor scan and extraction."""
    out: list[tuple[int, bool, list[dict[str, Any]], list[dict[str, Any]]]] = []
    for idx, rel_path, text, suffix in batch:
        if ingest.scan_secret_content(text, file_path=rel_path) is not None:
            out.append((idx, False, [], []))
            continue
        if suffix == ".py":
            f_nodes, f_edges = _extract_python_file_ast(rel_path, text)
        else:
            f_nodes, f_edges = _extract_generic_file_text(
                rel_path, text, lang=suffix.lstrip(".")
            )
        out.append((idx, True, f_nodes, f_edges))
    return out


def _partition_python_tasks(
    tasks: Sequence[tuple[str, str, int, int, str, str]],
    num_chunks: int,
) -> list[list[tuple[int, str, str, str]]]:
    """Load-balances uncached file scan/parse tasks into chunks by text length."""
    bucket_count = max(1, min(num_chunks, len(tasks)))
    buckets: list[list[tuple[int, str, str, str]]] = [[] for _ in range(bucket_count)]
    weights = [0] * bucket_count
    indexed = sorted(
        (
            (idx, rel_path, text, suffix)
            for idx, (rel_path, text, _m, _s, _d, suffix) in enumerate(tasks)
        ),
        key=lambda item: len(item[2]),
        reverse=True,
    )
    for item in indexed:
        target_bucket = min(range(bucket_count), key=weights.__getitem__)
        buckets[target_bucket].append(item)
        weights[target_bucket] += len(item[2])
    return [b for b in buckets if b]


@dataclass
class GraphBuildReport:
    workspace: str
    total_nodes: int
    total_edges: int
    total_communities: int
    parsed_files: int
    cached_files: int
    skipped_files: int
    build_ms: float
    graph_path: str


@dataclass
class GraphQueryPack:
    text: str
    seed_node_ids: list[str] = field(default_factory=list)
    cluster_ids: list[int] = field(default_factory=list)
    files_touched: list[str] = field(default_factory=list)
    overlay_warnings: list[str] = field(default_factory=list)
    query_ms: float = 0.0


@dataclass
class AffectedReport:
    seeds: list[str]
    affected_nodes: list[str]
    affected_files: list[str]
    affected_tests: list[str]
    cycles_detected: list[list[str]]


class WorkspaceGraphBridge:
    """Anti-corruption facade around Graphify-style AST graphs, clusters, and queries."""

    def __init__(self, workspace_path: Path) -> None:
        self.root = Path(workspace_path).resolve()
        if ingest._is_symlink_or_reparse(str(self.root)):
            raise ValueError(
                "Workspace root cannot be a symlink or reparse point (T49)."
            )
        self.storage_dir = (self.root / ".hugur" / "graphify").resolve()
        self.graph_path = self.storage_dir / "graph.json"
        self.cache_path = self.storage_dir / "file_cache.json"
        self.partition_cache_path = self.storage_dir / "partition_cache.json"
        self.delta_path = self.storage_dir / "delta.jsonl"
        self.reflector = ReflectionStore(self.storage_dir)

        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.adj_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.adj_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.communities: dict[str, int] = {}
        self._file_cache: dict[str, Any] = {}
        self._file_cache_loaded: bool = False

        # In-memory search indexes for O(candidates) query_context
        self._exact_label: dict[str, set[str]] = {}
        self._symbol_index: dict[str, set[str]] = {}
        self._node_symbol_key: dict[str, str] = {}
        self._nodes_by_source_file: dict[str, set[str]] = {}
        self._label_bigrams: dict[str, set[str]] = {}
        self._label_trigrams: dict[str, set[str]] = {}
        self._path_bigrams: dict[str, set[str]] = {}
        self._path_trigrams: dict[str, set[str]] = {}
        self._node_search_meta: dict[str, tuple[str, str, bool]] = {}
        self._ngram_indexes_built: bool = False
        self._search_index_gen: int = 0
        self._ngram_warmup_in_flight: bool = False
        self._ngram_warmup_thread: threading.Thread | None = None

        # Per-file incremental resolution & reverse dependency state
        self._file_nodes: dict[str, list[str]] = {}
        self._node_order: dict[str, tuple[tuple[tuple[int, str], ...], int]] = {}
        self._file_resolved_edges: dict[str, list[dict[str, Any]]] = {}
        self._file_edge_spans: dict[str, tuple[int, int]] = {}
        self._ordered_files: list[str] = []
        self._ordered_file_keys: list[tuple[tuple[int, str], ...]] = []
        self._by_label: dict[str, list[str]] = {}
        self._stem_files: dict[str, list[str]] = {}
        self._sym_dependents: dict[str, set[str]] = {}
        self._mod_dependents: dict[str, set[str]] = {}
        self._direct_dependents: dict[str, set[str]] = {}
        self._file_sym_refs: dict[str, set[str]] = {}
        self._file_mod_refs: dict[str, set[str]] = {}
        self._file_direct_refs: dict[str, set[str]] = {}
        self._topo_acc_value: int = 0
        self._topo_acc_dirty: bool = False
        self._last_topo_hash: str = ""
        self._incremental_ready: bool = False
        self._secret_file_cache: dict[str, bool] = {}

        # Non-blocking delta persistence & compaction state
        self._persist_gen: int = 0
        self._persist_target_gen: int = 0
        self._pending_partition_to_write: tuple[str, dict[str, int]] | None = None
        self._delta_entries: int = 0
        self._delta_bytes: int = 0
        self._compact_thread: threading.Thread | None = None

        self._load_existing()

    @property
    def _topo_acc(self) -> int:
        if self._topo_acc_dirty:
            acc = 0
            for nid in self.nodes:
                acc ^= _node_topo_hash(nid)
            for ed in self.edges:
                acc ^= _edge_topo_hash(ed["source"], ed["target"], ed["relation"])
            self._topo_acc_value = acc
            self._topo_acc_dirty = False
        return self._topo_acc_value

    @_topo_acc.setter
    def _topo_acc(self, value: int) -> None:
        self._topo_acc_value = value
        self._topo_acc_dirty = False

    def _is_secret_rel_cached(self, rel: str, name: str) -> bool:
        cached = self._secret_file_cache.get(rel)
        if cached is not None:
            return cached
        is_sec = bool(name.lower() in _SECRET_FILENAMES or ingest.is_secret_file(rel))
        self._secret_file_cache[rel] = is_sec
        return is_sec

    def _safe_rel_path(self, candidate: Path) -> str | None:
        if ingest._is_symlink_or_reparse(str(candidate)):
            return None
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(self.root):
            return None
        rel = resolved.relative_to(self.root).as_posix()
        if self._is_secret_rel_cached(rel, candidate.name):
            return None
        return rel

    # --- In-memory search index maintenance ---

    def _clear_search_indexes(self) -> None:
        self._exact_label.clear()
        self._symbol_index.clear()
        self._node_symbol_key.clear()
        self._nodes_by_source_file.clear()
        self._label_bigrams.clear()
        self._label_trigrams.clear()
        self._path_bigrams.clear()
        self._path_trigrams.clear()
        self._node_search_meta.clear()
        self._ngram_indexes_built = False
        self._search_index_gen += 1

    def _add_label_ngrams(self, nid: str, lbl_low: str) -> None:
        lbl_bi = self._label_bigrams
        for bg in _unique_ngrams(lbl_low, 2):
            b = lbl_bi.get(bg)
            if b is None:
                lbl_bi[bg] = {nid}
            else:
                b.add(nid)
        lbl_tri = self._label_trigrams
        for tg in _unique_ngrams(lbl_low, 3):
            b = lbl_tri.get(tg)
            if b is None:
                lbl_tri[tg] = {nid}
            else:
                b.add(nid)

    def _remove_label_ngrams(self, nid: str, lbl_low: str) -> None:
        lbl_bi = self._label_bigrams
        for bg in _unique_ngrams(lbl_low, 2):
            b = lbl_bi.get(bg)
            if b is not None:
                b.discard(nid)
                if not b:
                    lbl_bi.pop(bg, None)
        lbl_tri = self._label_trigrams
        for tg in _unique_ngrams(lbl_low, 3):
            b = lbl_tri.get(tg)
            if b is not None:
                b.discard(nid)
                if not b:
                    lbl_tri.pop(tg, None)

    def _add_path_ngrams(self, sf_low: str) -> None:
        path_bi = self._path_bigrams
        for bg in _unique_ngrams(sf_low, 2):
            b = path_bi.get(bg)
            if b is None:
                path_bi[bg] = {sf_low}
            else:
                b.add(sf_low)
        path_tri = self._path_trigrams
        for tg in _unique_ngrams(sf_low, 3):
            b = path_tri.get(tg)
            if b is None:
                path_tri[tg] = {sf_low}
            else:
                b.add(sf_low)

    def _remove_path_ngrams(self, sf_low: str) -> None:
        path_bi = self._path_bigrams
        for bg in _unique_ngrams(sf_low, 2):
            b = path_bi.get(bg)
            if b is not None:
                b.discard(sf_low)
                if not b:
                    path_bi.pop(bg, None)
        path_tri = self._path_trigrams
        for tg in _unique_ngrams(sf_low, 3):
            b = path_tri.get(tg)
            if b is not None:
                b.discard(sf_low)
                if not b:
                    path_tri.pop(tg, None)

    def _index_node_search(self, nid: str, nd: dict[str, Any]) -> None:
        raw_lbl = str(nd.get("label") or "")
        lbl_low = raw_lbl.lower()
        sf_low = str(nd.get("source_file") or "").lower()
        is_doc = nd.get("kind") == "doc_section"
        lbl_stripped = raw_lbl.strip()
        sym_key = (
            lbl_stripped.lower() if (not is_doc and len(lbl_stripped) >= 3) else ""
        )
        meta = (lbl_low, sf_low, is_doc)
        prev = self._node_search_meta.get(nid)
        if prev == meta and self._node_symbol_key.get(nid, "") == sym_key:
            return
        if prev is not None:
            self._unindex_node_search(nid)
        self._search_index_gen += 1
        self._node_search_meta[nid] = meta
        if sym_key:
            self._node_symbol_key[nid] = sym_key
            sym_bucket = self._symbol_index.get(sym_key)
            if sym_bucket is None:
                self._symbol_index[sym_key] = {nid}
            else:
                sym_bucket.add(nid)
        if lbl_low:
            bucket = self._exact_label.get(lbl_low)
            if bucket is None:
                self._exact_label[lbl_low] = {nid}
            else:
                bucket.add(nid)
        sf_added = False
        if sf_low:
            sf_bucket = self._nodes_by_source_file.get(sf_low)
            if sf_bucket is None:
                self._nodes_by_source_file[sf_low] = {nid}
                sf_added = True
            else:
                sf_bucket.add(nid)
        if self._ngram_indexes_built:
            if lbl_low:
                self._add_label_ngrams(nid, lbl_low)
            if sf_added:
                self._add_path_ngrams(sf_low)

    def _unindex_node_search(self, nid: str) -> None:
        prev = self._node_search_meta.pop(nid, None)
        sym_key = self._node_symbol_key.pop(nid, "")
        if sym_key:
            sym_bucket = self._symbol_index.get(sym_key)
            if sym_bucket is not None:
                sym_bucket.discard(nid)
                if not sym_bucket:
                    self._symbol_index.pop(sym_key, None)
        if prev is None:
            if sym_key:
                self._search_index_gen += 1
            return
        self._search_index_gen += 1
        lbl_low, sf_low, _is_doc = prev
        if lbl_low:
            bucket = self._exact_label.get(lbl_low)
            if bucket is not None:
                bucket.discard(nid)
                if not bucket:
                    self._exact_label.pop(lbl_low, None)
        sf_removed = False
        if sf_low:
            sf_bucket = self._nodes_by_source_file.get(sf_low)
            if sf_bucket is not None:
                sf_bucket.discard(nid)
                if not sf_bucket:
                    self._nodes_by_source_file.pop(sf_low, None)
                    sf_removed = True
        if self._ngram_indexes_built:
            if lbl_low:
                self._remove_label_ngrams(nid, lbl_low)
            if sf_removed:
                self._remove_path_ngrams(sf_low)

    def _rebuild_search_indexes(self) -> None:
        self._clear_search_indexes()
        for nid, nd in self.nodes.items():
            self._index_node_search(nid, nd)

    @staticmethod
    def _build_ngram_dicts_from_snapshot(
        exact_label_snap: list[tuple[str, tuple[str, ...]]],
        source_files_snap: list[str],
    ) -> tuple[
        dict[str, set[str]],
        dict[str, set[str]],
        dict[str, set[str]],
        dict[str, set[str]],
    ]:
        lbl_bi: dict[str, set[str]] = {}
        lbl_tri: dict[str, set[str]] = {}
        path_bi: dict[str, set[str]] = {}
        path_tri: dict[str, set[str]] = {}

        for lbl_low, nids in exact_label_snap:
            if not nids:
                continue
            for tg in _unique_ngrams(lbl_low, 3):
                b = lbl_tri.get(tg)
                if b is None:
                    lbl_tri[tg] = set(nids)
                else:
                    b.update(nids)
            for bg in _unique_ngrams(lbl_low, 2):
                b = lbl_bi.get(bg)
                if b is None:
                    lbl_bi[bg] = set(nids)
                else:
                    b.update(nids)

        for sf_low in source_files_snap:
            for tg in _unique_ngrams(sf_low, 3):
                b = path_tri.get(tg)
                if b is None:
                    path_tri[tg] = {sf_low}
                else:
                    b.add(sf_low)
            for bg in _unique_ngrams(sf_low, 2):
                b = path_bi.get(bg)
                if b is None:
                    path_bi[bg] = {sf_low}
                else:
                    b.add(sf_low)

        return lbl_bi, lbl_tri, path_bi, path_tri

    def _schedule_ngram_warmup(self) -> None:
        """Starts a single-flight daemon thread to warm n-gram indexes off-lock."""
        with self._lock:
            if (
                self._ngram_indexes_built
                or self._ngram_warmup_in_flight
                or not self.nodes
            ):
                return
            self._ngram_warmup_in_flight = True
            t = threading.Thread(
                target=self._warm_ngram_indexes_worker,
                daemon=True,
                name="hugur_graph_ngram_warmup",
            )
            self._ngram_warmup_thread = t
            try:
                t.start()
            except Exception:
                self._ngram_warmup_in_flight = False
                if self._ngram_warmup_thread is t:
                    self._ngram_warmup_thread = None

    def _warm_ngram_indexes_worker(self) -> None:
        current = threading.current_thread()
        try:
            with self._lock:
                if self._ngram_indexes_built or not self.nodes:
                    return
                if len(self._node_search_meta) != len(self.nodes):
                    self._rebuild_search_indexes()
                gen = self._search_index_gen
                exact_label_snap = [
                    (lbl_low, tuple(nids))
                    for lbl_low, nids in self._exact_label.items()
                ]
                source_files_snap = list(self._nodes_by_source_file.keys())

            lbl_bi, lbl_tri, path_bi, path_tri = self._build_ngram_dicts_from_snapshot(
                exact_label_snap, source_files_snap
            )

            with self._lock:
                if self._search_index_gen == gen and not self._ngram_indexes_built:
                    self._label_bigrams = lbl_bi
                    self._label_trigrams = lbl_tri
                    self._path_bigrams = path_bi
                    self._path_trigrams = path_tri
                    self._ngram_indexes_built = True
        finally:
            with self._lock:
                self._ngram_warmup_in_flight = False
                if self._ngram_warmup_thread is current:
                    self._ngram_warmup_thread = None

    def wait_for_ngram_warmup(self, timeout: float = 5.0) -> bool:
        """Waits for any in-flight background n-gram warmup thread to finish."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        cur_thread = threading.current_thread()
        while True:
            with self._lock:
                t = self._ngram_warmup_thread
            if t is None or t is cur_thread or not t.is_alive():
                with self._lock:
                    return self._ngram_indexes_built
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                with self._lock:
                    return self._ngram_indexes_built
            t.join(timeout=remaining)

    def _ensure_ngram_indexes(self) -> None:
        if len(self._node_search_meta) != len(self.nodes):
            self._rebuild_search_indexes()
        if self._ngram_indexes_built:
            return
        exact_label_snap = [
            (lbl_low, tuple(nids)) for lbl_low, nids in self._exact_label.items()
        ]
        source_files_snap = list(self._nodes_by_source_file.keys())
        lbl_bi, lbl_tri, path_bi, path_tri = self._build_ngram_dicts_from_snapshot(
            exact_label_snap, source_files_snap
        )
        self._label_bigrams = lbl_bi
        self._label_trigrams = lbl_tri
        self._path_bigrams = path_bi
        self._path_trigrams = path_tri
        self._ngram_indexes_built = True

    @staticmethod
    def _ngram_candidates(
        bigrams: dict[str, set[str]],
        trigrams: dict[str, set[str]],
        term: str,
    ) -> set[str] | None:
        tlen = len(term)
        if tlen < 2:
            return None
        if tlen == 2:
            return bigrams.get(term)
        if tlen == 3:
            return trigrams.get(term)
        tris = _unique_ngrams(term, 3)
        postings: list[set[str]] = []
        for tg in tris:
            p = trigrams.get(tg)
            if not p:
                return None
            postings.append(p)
        if len(postings) == 1:
            return postings[0]
        postings.sort(key=len)
        cand = set(postings[0])
        for p in postings[1:]:
            cand.intersection_update(p)
            if not cand:
                return None
        return cand

    # --- Incremental resolution & reverse dependency maintenance ---

    def _reset_incremental_state(self) -> None:
        self._file_nodes.clear()
        self._node_order.clear()
        self._file_resolved_edges.clear()
        self._file_edge_spans.clear()
        self._ordered_files.clear()
        self._ordered_file_keys.clear()
        self._by_label.clear()
        self._stem_files.clear()
        self._sym_dependents.clear()
        self._mod_dependents.clear()
        self._direct_dependents.clear()
        self._file_sym_refs.clear()
        self._file_mod_refs.clear()
        self._file_direct_refs.clear()
        self._topo_acc_value = 0
        self._topo_acc_dirty = False
        self._last_topo_hash = ""
        self._incremental_ready = False

    def _update_file_raw_edge_refs(
        self, rel: str, raw_edges: Sequence[dict[str, Any]] | None
    ) -> None:
        old_syms = self._file_sym_refs.pop(rel, None)
        if old_syms:
            for s in old_syms:
                b = self._sym_dependents.get(s)
                if b is not None:
                    b.discard(rel)
                    if not b:
                        self._sym_dependents.pop(s, None)
        old_mods = self._file_mod_refs.pop(rel, None)
        if old_mods:
            for m in old_mods:
                b = self._mod_dependents.get(m)
                if b is not None:
                    b.discard(rel)
                    if not b:
                        self._mod_dependents.pop(m, None)
        old_direct = self._file_direct_refs.pop(rel, None)
        if old_direct:
            for d in old_direct:
                b = self._direct_dependents.get(d)
                if b is not None:
                    b.discard(rel)
                    if not b:
                        self._direct_dependents.pop(d, None)

        if not raw_edges:
            return
        new_syms: set[str] = set()
        new_mods: set[str] = set()
        new_direct: set[str] = set()
        for ed in raw_edges:
            tgt = ed["target"]
            if tgt.startswith("sym::"):
                tname = str(ed.get("target_name") or tgt[5:]).lower()
                new_syms.add(tname)
            elif tgt.startswith("mod::"):
                mname = (
                    str(ed.get("target_name") or tgt[5:])
                    .lstrip("./")
                    .replace("/", ".")
                    .lower()
                )
                stem = mname.split(".")[-1]
                new_mods.add(mname)
                new_mods.add(stem)
            else:
                new_direct.add(tgt)
        if new_syms:
            self._file_sym_refs[rel] = new_syms
            for s in new_syms:
                self._sym_dependents.setdefault(s, set()).add(rel)
        if new_mods:
            self._file_mod_refs[rel] = new_mods
            for m in new_mods:
                self._mod_dependents.setdefault(m, set()).add(rel)
        if new_direct:
            self._file_direct_refs[rel] = new_direct
            for d in new_direct:
                self._direct_dependents.setdefault(d, set()).add(rel)

    def _resolve_file_edges(
        self, raw_edges: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        resolved: list[dict[str, Any]] = []
        edge_dedup: set[tuple[str, str, str]] = set()
        by_label = self._by_label
        stem_files = self._stem_files
        all_nodes = self.nodes
        for ed in raw_edges:
            src = ed["source"]
            tgt = ed["target"]
            rel_kind = ed["relation"]
            conf = ed.get("confidence", "EXTRACTED")
            if tgt.startswith("sym::"):
                tname = str(ed.get("target_name") or tgt[5:]).lower()
                hits = [h for h in by_label.get(tname, ()) if h != src]
                if not hits:
                    continue
                for h in hits[:3]:
                    key = (src, h, rel_kind)
                    if key not in edge_dedup:
                        edge_dedup.add(key)
                        resolved.append(
                            {
                                "source": src,
                                "target": h,
                                "relation": rel_kind,
                                "confidence": conf if len(hits) == 1 else "AMBIGUOUS",
                            }
                        )
            elif tgt.startswith("mod::"):
                mname = (
                    str(ed.get("target_name") or tgt[5:])
                    .lstrip("./")
                    .replace("/", ".")
                    .lower()
                )
                stem = mname.split(".")[-1]
                m_hits = stem_files.get(mname)
                hit_file: str | None
                if m_hits:
                    hit_file = m_hits[-1]
                else:
                    s_hits = stem_files.get(stem)
                    hit_file = s_hits[-1] if s_hits else None
                if hit_file and hit_file != src:
                    key = (src, hit_file, rel_kind)
                    if key not in edge_dedup:
                        edge_dedup.add(key)
                        resolved.append(
                            {
                                "source": src,
                                "target": hit_file,
                                "relation": rel_kind,
                                "confidence": conf,
                            }
                        )
            elif tgt in all_nodes:
                key = (src, tgt, rel_kind)
                if key not in edge_dedup:
                    edge_dedup.add(key)
                    resolved.append(
                        {
                            "source": src,
                            "target": tgt,
                            "relation": rel_kind,
                            "confidence": conf,
                        }
                    )
        return resolved

    def _build_full_from_cache(self, cache: dict[str, Any]) -> None:
        """Rebuilds all graph structures, search indexes, and incremental maps from file_cache."""
        self._reset_incremental_state()
        self._clear_search_indexes()
        self.nodes = {}
        self.edges = []
        self.adj_out = defaultdict(list)
        self.adj_in = defaultdict(list)

        ordered_rels = sorted(cache.keys(), key=_walk_order_key)
        self._ordered_files = ordered_rels
        self._ordered_file_keys = [_walk_order_key(r) for r in ordered_rels]

        for rel, wk in zip(ordered_rels, self._ordered_file_keys, strict=False):
            entry = cache[rel]
            file_node_map: dict[str, dict[str, Any]] = {}
            for nd in entry.get("nodes") or ():
                file_node_map[nd["id"]] = nd
            f_nids: list[str] = []
            for idx, (nid, nd) in enumerate(file_node_map.items()):
                self.nodes[nid] = nd
                f_nids.append(nid)
                self._node_order[nid] = (wk, idx)
                self._index_node_search(nid, nd)
                lbl = str(nd.get("label") or "")
                kind = nd.get("kind")
                if lbl and kind != "file":
                    self._by_label.setdefault(lbl.lower(), []).append(nid)
                elif kind == "file":
                    sf = str(nd.get("source_file") or "")
                    stem_k = Path(sf).stem.lower()
                    dot_k = sf.replace("/", ".").removesuffix(".py").lower()
                    self._stem_files.setdefault(stem_k, []).append(nid)
                    if dot_k != stem_k:
                        self._stem_files.setdefault(dot_k, []).append(nid)
            self._file_nodes[rel] = f_nids
            self._update_file_raw_edge_refs(rel, entry.get("edges") or ())

        cursor = 0
        for rel in ordered_rels:
            raw_edges = cache[rel].get("edges") or ()
            resolved = self._resolve_file_edges(raw_edges)
            self._file_resolved_edges[rel] = resolved
            self._file_edge_spans[rel] = (cursor, cursor + len(resolved))
            cursor += len(resolved)
            self.edges.extend(resolved)
            for ed in resolved:
                u, v, r = ed["source"], ed["target"], ed["relation"]
                self.adj_out[u].append((v, r))
                self.adj_in[v].append((u, r))

        self._topo_acc_value = 0
        self._topo_acc_dirty = True
        self._file_cache = dict(cache)
        self._file_cache_loaded = True
        self._incremental_ready = True

    def _apply_delta_updates(
        self, upserts: dict[str, dict[str, Any]], deletes: set[str]
    ) -> None:
        """Patches nodes, edges, adjacency, search indexes, and XOR topology hash in place."""
        dirty_labels: set[str] = set()
        dirty_stems: set[str] = set()
        dirty_direct_nodes: set[str] = set()
        files_to_reresolve: set[str] = set()

        touched_files = set(deletes) | set(upserts.keys())

        # Phase 1: Remove old nodes and raw-edge references for touched files
        for rel in touched_files:
            self._update_file_raw_edge_refs(rel, None)
            old_nids = self._file_nodes.pop(rel, ())
            for nid in old_nids:
                old_nd = self.nodes.pop(nid, None)
                if old_nd is None:
                    continue
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _node_topo_hash(nid)
                self._unindex_node_search(nid)
                self._node_order.pop(nid, None)
                dirty_direct_nodes.add(nid)
                lbl = str(old_nd.get("label") or "")
                kind = old_nd.get("kind")
                if lbl and kind != "file":
                    lbl_low = lbl.lower()
                    bucket = self._by_label.get(lbl_low)
                    if bucket is not None:
                        try:
                            bucket.remove(nid)
                        except ValueError:
                            pass
                        dirty_labels.add(lbl_low)
                elif kind == "file":
                    sf = str(old_nd.get("source_file") or "")
                    stem_k = Path(sf).stem.lower()
                    dot_k = sf.replace("/", ".").removesuffix(".py").lower()
                    for sk in (stem_k, dot_k):
                        bucket = self._stem_files.get(sk)
                        if bucket is not None:
                            try:
                                bucket.remove(nid)
                            except ValueError:
                                pass
                            dirty_stems.add(sk)
            if rel in deletes:
                files_to_reresolve.add(rel)
                self._file_cache.pop(rel, None)

        # Phase 2: Insert new nodes and raw-edge references for upserted files
        for rel, entry in upserts.items():
            self._file_cache[rel] = entry
            wk = _walk_order_key(rel)
            if rel not in self._file_edge_spans:
                pos = bisect.bisect_left(self._ordered_file_keys, wk)
                if pos >= len(self._ordered_files) or self._ordered_files[pos] != rel:
                    self._ordered_files.insert(pos, rel)
                    self._ordered_file_keys.insert(pos, wk)

            file_node_map: dict[str, dict[str, Any]] = {}
            for nd in entry.get("nodes") or ():
                file_node_map[nd["id"]] = nd
            f_nids: list[str] = []
            for idx, (nid, nd) in enumerate(file_node_map.items()):
                self.nodes[nid] = nd
                f_nids.append(nid)
                self._node_order[nid] = (wk, idx)
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _node_topo_hash(nid)
                self._index_node_search(nid, nd)
                dirty_direct_nodes.add(nid)
                lbl = str(nd.get("label") or "")
                kind = nd.get("kind")
                if lbl and kind != "file":
                    lbl_low = lbl.lower()
                    self._by_label.setdefault(lbl_low, []).append(nid)
                    dirty_labels.add(lbl_low)
                elif kind == "file":
                    sf = str(nd.get("source_file") or "")
                    stem_k = Path(sf).stem.lower()
                    dot_k = sf.replace("/", ".").removesuffix(".py").lower()
                    self._stem_files.setdefault(stem_k, []).append(nid)
                    dirty_stems.add(stem_k)
                    if dot_k != stem_k:
                        self._stem_files.setdefault(dot_k, []).append(nid)
                        dirty_stems.add(dot_k)
            self._file_nodes[rel] = f_nids
            self._update_file_raw_edge_refs(rel, entry.get("edges") or ())
            files_to_reresolve.add(rel)

        # Phase 3: Re-sort dirty symbol/stem buckets and collect dependent files
        for lbl_low in dirty_labels:
            bucket = self._by_label.get(lbl_low)
            if bucket:
                if len(bucket) > 1:
                    bucket.sort(key=self._node_order.__getitem__)
            else:
                self._by_label.pop(lbl_low, None)
            deps = self._sym_dependents.get(lbl_low)
            if deps:
                files_to_reresolve.update(deps)

        for sk in dirty_stems:
            bucket = self._stem_files.get(sk)
            if bucket:
                if len(bucket) > 1:
                    bucket.sort(key=self._node_order.__getitem__)
            else:
                self._stem_files.pop(sk, None)
            deps = self._mod_dependents.get(sk)
            if deps:
                files_to_reresolve.update(deps)

        for nid in dirty_direct_nodes:
            deps = self._direct_dependents.get(nid)
            if deps:
                files_to_reresolve.update(deps)

        # Phase 4: Re-resolve affected files and patch edges, adj_out, adj_in, _topo_acc
        ordered_reresolve = sorted(files_to_reresolve, key=_walk_order_key)
        touched_in_targets: set[str] = set()
        span_changes: list[tuple[str, list[dict[str, Any]]]] = []

        for rel in ordered_reresolve:
            old_edges = self._file_resolved_edges.get(rel, [])
            is_deleted = rel in deletes or rel not in self._file_cache
            if is_deleted:
                new_edges: list[dict[str, Any]] = []
                self._file_resolved_edges.pop(rel, None)
            else:
                new_edges = self._resolve_file_edges(
                    self._file_cache[rel].get("edges") or ()
                )
                self._file_resolved_edges[rel] = new_edges

            if (
                old_edges == new_edges
                and not is_deleted
                and rel in self._file_edge_spans
            ):
                continue

            for ed in old_edges:
                u, v, r = ed["source"], ed["target"], ed["relation"]
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _edge_topo_hash(u, v, r)
                self.adj_out.pop(u, None)
                in_list = self.adj_in.get(v)
                if in_list:
                    try:
                        in_list.remove((u, r))
                    except ValueError:
                        pass
                    if not in_list:
                        self.adj_in.pop(v, None)

            for ed in new_edges:
                u, v, r = ed["source"], ed["target"], ed["relation"]
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _edge_topo_hash(u, v, r)
                self.adj_out[u].append((v, r))
                self.adj_in[v].append((u, r))
                touched_in_targets.add(v)

            span_changes.append((rel, new_edges))

        if span_changes or deletes:
            # Map file -> index in _ordered_files for reverse-order in-place splicing
            pos_map = {f: i for i, f in enumerate(self._ordered_files)}
            earliest_idx = len(self._ordered_files)
            for rel, new_edges in reversed(span_changes):
                file_idx = pos_map.get(rel)
                if file_idx is not None and file_idx < earliest_idx:
                    earliest_idx = file_idx
                span = self._file_edge_spans.get(rel)
                if span is not None:
                    start, end = span
                    self.edges[start:end] = new_edges
                    self._file_edge_spans[rel] = (start, start + len(new_edges))
                else:
                    # Newly added file: locate start of next existing file in walk order
                    ins_pos = len(self.edges)
                    if file_idx is not None:
                        for nxt_idx in range(file_idx + 1, len(self._ordered_files)):
                            nxt_span = self._file_edge_spans.get(
                                self._ordered_files[nxt_idx]
                            )
                            if nxt_span is not None:
                                ins_pos = nxt_span[0]
                                break
                    self.edges[ins_pos:ins_pos] = new_edges
                    self._file_edge_spans[rel] = (ins_pos, ins_pos + len(new_edges))

            if deletes:
                for rel in sorted(deletes, key=_walk_order_key, reverse=True):
                    self._file_edge_spans.pop(rel, None)
                    del_idx = pos_map.get(rel)
                    if del_idx is not None:
                        if del_idx < earliest_idx:
                            earliest_idx = del_idx
                        del self._ordered_files[del_idx]
                        del self._ordered_file_keys[del_idx]

            # Recompute edge spans from earliest_idx forward
            if earliest_idx < len(self._ordered_files):
                if earliest_idx == 0:
                    cursor = 0
                else:
                    prev_span = self._file_edge_spans.get(
                        self._ordered_files[earliest_idx - 1]
                    )
                    if prev_span is None:
                        earliest_idx = 0
                        cursor = 0
                    else:
                        cursor = prev_span[1]
                for idx in range(earliest_idx, len(self._ordered_files)):
                    f = self._ordered_files[idx]
                    elen = len(self._file_resolved_edges.get(f, ()))
                    self._file_edge_spans[f] = (cursor, cursor + elen)
                    cursor += elen

        for v in touched_in_targets:
            in_list = self.adj_in.get(v)
            if in_list and len(in_list) > 1:
                in_list.sort(key=lambda item: self._node_order.get(item[0], ((), 0)))

    # --- Fast os.scandir traversal ---

    def _scandir_workspace(
        self, max_files: int
    ) -> tuple[list[tuple[str, str, str, os.stat_result]], int]:
        """Walks workspace using os.scandir with directory-level symlink/reparse guards."""
        found: list[tuple[str, str, str, os.stat_result]] = []
        skipped_cnt = 0
        # Stack items: (abs_dir_path, rel_dir_posix)
        stack: list[tuple[str, str]] = [(str(self.root), "")]

        while stack and len(found) < max_files:
            cur_dir, rel_dir = stack.pop()
            try:
                with os.scandir(cur_dir) as it:
                    entries = list(it)
            except OSError:
                continue

            sub_dirs: list[tuple[str, str]] = []
            reg_files: list[os.DirEntry[str]] = []
            for entry in entries:
                name = entry.name
                try:
                    is_link = entry.is_symlink()
                except OSError:
                    skipped_cnt += 1
                    continue
                if is_link:
                    # Only count non-directory symlinks as skipped files if code ext
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            skipped_cnt += 1
                    except OSError:
                        skipped_cnt += 1
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    skipped_cnt += 1
                    continue
                if is_dir:
                    if (
                        name.lower() in _EXCLUDED_DIRS
                        or name.startswith(".")
                        or ingest.is_junk_dir(name)
                        or ingest._is_symlink_or_reparse(entry.path)
                    ):
                        continue
                    try:
                        if not Path(entry.path).resolve().is_relative_to(self.root):
                            continue
                    except OSError:
                        continue
                    child_rel = f"{rel_dir}/{name}" if rel_dir else name
                    sub_dirs.append((entry.path, child_rel))
                else:
                    reg_files.append(entry)

            reg_files.sort(key=lambda e: e.name)
            for entry in reg_files:
                if len(found) >= max_files:
                    break
                name = entry.name
                _, ext = os.path.splitext(name)
                suffix = ext.lower()
                if suffix not in _CODE_EXTS:
                    skipped_cnt += 1
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    skipped_cnt += 1
                    continue
                if path_security.stat_is_symlink_or_reparse(st):
                    skipped_cnt += 1
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > 512_000:
                    skipped_cnt += 1
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                found.append((entry.path, rel, suffix, st))

            if len(found) < max_files and sub_dirs:
                sub_dirs.sort(key=lambda item: item[1], reverse=True)
                stack.extend(sub_dirs)

        return found, skipped_cnt

    def _extract_python_file(
        self, rel_path: str, text: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return _extract_python_file_ast(rel_path, text)

    def _extract_generic_file(
        self, rel_path: str, text: str, lang: str = "text"
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return _extract_generic_file_text(rel_path, text, lang=lang)

    def _load_file_cache_from_disk(self) -> dict[str, Any]:
        if self.cache_path.is_file() and not ingest._is_symlink_or_reparse(
            str(self.cache_path)
        ):
            try:
                loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
                return loaded if isinstance(loaded, dict) else {}
            except Exception:
                return {}
        return {}

    def _parse_python_tasks(
        self, pending_py_tasks: Sequence[tuple[str, str, int, int, str, str]]
    ) -> list[tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]]:
        py_results: (
            list[tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]] | None
        ) = None
        worker_count = min(_MAX_PARSE_WORKERS, os.cpu_count() or 1)
        is_daemon = bool(getattr(multiprocessing.current_process(), "daemon", False))
        if (
            len(pending_py_tasks) >= _PARALLEL_PYTHON_THRESHOLD
            and worker_count > 1
            and not is_daemon
        ):
            chunks = _partition_python_tasks(pending_py_tasks, worker_count * 2)
            try:
                ordered_results: list[
                    tuple[bool, list[dict[str, Any]], list[dict[str, Any]]] | None
                ] = [None] * len(pending_py_tasks)
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=worker_count
                ) as pool:
                    for chunk_out in pool.map(_extract_python_batch_worker, chunks):
                        for idx, is_clean, f_nodes, f_edges in chunk_out:
                            ordered_results[idx] = (is_clean, f_nodes, f_edges)
                py_results = [res for res in ordered_results if res is not None]
                if len(py_results) != len(pending_py_tasks):
                    py_results = None
            except (
                OSError,
                RuntimeError,
                EOFError,
                ImportError,
                ValueError,
                pickle.PicklingError,
                concurrent.futures.BrokenExecutor,
            ):
                py_results = None

        if py_results is None:
            py_results = []
            for rel, text, _mtime_ns, _size, _digest, suffix in pending_py_tasks:
                if ingest.scan_secret_content(text, file_path=rel) is not None:
                    py_results.append((False, [], []))
                    continue
                if suffix == ".py":
                    f_nodes, f_edges = self._extract_python_file(rel, text)
                else:
                    f_nodes, f_edges = self._extract_generic_file(
                        rel, text, lang=suffix.lstrip(".")
                    )
                py_results.append((True, f_nodes, f_edges))
        return py_results

    def ensure_index(
        self,
        incremental: bool = True,
        max_files: int = 1200,
        changed_paths: Sequence[str] | None = None,
    ) -> GraphBuildReport:
        """Builds or incrementally updates AST + doc graph with SHA-256 cache."""
        t0 = time.perf_counter()
        if not self.root.is_dir():
            raise FileNotFoundError(f"Workspace path not found: {self.root}")

        file_cache: dict[str, Any] = {}
        use_delta_path = False
        if incremental:
            with self._lock:
                if not self._file_cache_loaded:
                    self._file_cache = self._load_file_cache_from_disk()
                    self._file_cache_loaded = True
                if not self._incremental_ready and self._file_cache:
                    self._build_full_from_cache(self._file_cache)
                file_cache = dict(self._file_cache)
                use_delta_path = bool(self._incremental_ready and self.nodes)

        now_ns = time.time_ns()
        parsed_cnt = cached_cnt = skipped_cnt = 0
        upserts: dict[str, dict[str, Any]] = {}
        deletes: set[str] = set()
        stat_refreshed: dict[str, Any] = {}
        pending_py_tasks: list[tuple[str, str, int, int, str, str]] = []

        # Fast path when WorkspaceGraphWatcher provides exact changed paths
        if (
            incremental
            and use_delta_path
            and changed_paths is not None
            and len(file_cache) + len(changed_paths) <= max_files
        ):
            norm_changed: list[str] = []
            seen_norm: set[str] = set()
            for raw_p in changed_paths:
                if not raw_p:
                    continue
                cand = Path(raw_p)
                if cand.is_absolute():
                    try:
                        rel_str = cand.resolve().relative_to(self.root).as_posix()
                    except Exception:
                        continue
                else:
                    rel_str = str(raw_p).replace("\\", "/").lstrip("./")
                if rel_str and rel_str not in seen_norm:
                    seen_norm.add(rel_str)
                    norm_changed.append(rel_str)

            for rel_hint in norm_changed:
                p = self.root / rel_hint
                suffix = p.suffix.lower()
                if suffix not in _CODE_EXTS:
                    if rel_hint in file_cache:
                        deletes.add(rel_hint)
                    skipped_cnt += 1
                    continue
                if not p.exists() and not p.is_symlink():
                    if rel_hint in file_cache:
                        deletes.add(rel_hint)
                    continue
                rel = self._safe_rel_path(p)
                if not rel:
                    if rel_hint in file_cache:
                        deletes.add(rel_hint)
                    skipped_cnt += 1
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > 512_000:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue

                cached = file_cache.get(rel)
                if (
                    isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("mtime_ns") == st.st_mtime_ns
                    and cached.get("size") == st.st_size
                    and (now_ns - st.st_mtime_ns) >= _STAT_CACHE_SAFETY_WINDOW_NS
                    and isinstance(cached.get("sha256"), str)
                ):
                    cached_cnt += 1
                    continue

                try:
                    raw_bytes = p.read_bytes()
                except OSError:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue
                if b"\x00" in raw_bytes or len(raw_bytes) > 512_000:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue

                digest = hashlib.sha256(raw_bytes).hexdigest()
                if (
                    isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("sha256") == digest
                ):
                    cached_cnt += 1
                    file_cache[rel] = {
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": cached.get("nodes") or [],
                        "edges": cached.get("edges") or [],
                    }
                    continue

                text = raw_bytes.decode("utf-8", errors="replace")
                pending_py_tasks.append(
                    (rel, text, st.st_mtime_ns, st.st_size, digest, suffix)
                )

            if pending_py_tasks:
                py_results = self._parse_python_tasks(pending_py_tasks)
                for (rel, _text, mtime_ns, size, digest, _suffix), (
                    is_clean,
                    f_nodes,
                    f_edges,
                ) in zip(pending_py_tasks, py_results, strict=False):
                    if not is_clean:
                        if rel in file_cache:
                            deletes.add(rel)
                        skipped_cnt += 1
                        continue
                    parsed_cnt += 1
                    upserts[rel] = {
                        "mtime_ns": mtime_ns,
                        "size": size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": f_nodes,
                        "edges": f_edges,
                    }
            cached_cnt += max(
                0, len(file_cache) - len(upserts) - len(deletes) - cached_cnt
            )

            if not upserts and not deletes:
                with self._lock:
                    self._file_cache.update(
                        {
                            k: file_cache[k]
                            for k in norm_changed
                            if k in file_cache and k in self._file_cache
                        }
                    )
                    dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    return GraphBuildReport(
                        workspace=str(self.root),
                        total_nodes=len(self.nodes),
                        total_edges=len(self.edges),
                        total_communities=len(set(self.communities.values())),
                        parsed_files=0,
                        cached_files=cached_cnt,
                        skipped_files=skipped_cnt,
                        build_ms=dt_ms,
                        graph_path=str(self.graph_path),
                    )
        else:
            # Full os.scandir workspace traversal
            entries, skipped_cnt = self._scandir_workspace(max_files)
            new_cache: dict[str, Any] = {}
            seen_rels: set[str] = set()

            for abs_path, rel_fast, suffix, st in entries:
                cached = file_cache.get(rel_fast) if incremental else None
                if (
                    incremental
                    and isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("mtime_ns") == st.st_mtime_ns
                    and cached.get("size") == st.st_size
                    and (now_ns - st.st_mtime_ns) >= _STAT_CACHE_SAFETY_WINDOW_NS
                    and isinstance(cached.get("sha256"), str)
                    and not self._is_secret_rel_cached(
                        rel_fast, os.path.basename(rel_fast)
                    )
                ):
                    cached_cnt += 1
                    seen_rels.add(rel_fast)
                    new_cache[rel_fast] = cached
                    continue

                p = Path(abs_path)
                rel = self._safe_rel_path(p)
                if not rel:
                    skipped_cnt += 1
                    continue

                cached = file_cache.get(rel) if incremental else None
                try:
                    raw_bytes = p.read_bytes()
                except OSError:
                    skipped_cnt += 1
                    continue
                if b"\x00" in raw_bytes or len(raw_bytes) > 512_000:
                    skipped_cnt += 1
                    continue

                digest = hashlib.sha256(raw_bytes).hexdigest()
                if (
                    incremental
                    and isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("sha256") == digest
                ):
                    cached_cnt += 1
                    seen_rels.add(rel)
                    new_cache[rel] = {
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": cached.get("nodes") or [],
                        "edges": cached.get("edges") or [],
                    }
                    continue

                text = raw_bytes.decode("utf-8", errors="replace")
                new_cache[rel] = None
                pending_py_tasks.append(
                    (rel, text, st.st_mtime_ns, st.st_size, digest, suffix)
                )

            if pending_py_tasks:
                py_results = self._parse_python_tasks(pending_py_tasks)
                for (rel, _text, mtime_ns, size, digest, _suffix), (
                    is_clean,
                    f_nodes,
                    f_edges,
                ) in zip(pending_py_tasks, py_results, strict=False):
                    if not is_clean:
                        new_cache.pop(rel, None)
                        skipped_cnt += 1
                        continue
                    seen_rels.add(rel)
                    parsed_cnt += 1
                    entry_dict = {
                        "mtime_ns": mtime_ns,
                        "size": size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": f_nodes,
                        "edges": f_edges,
                    }
                    new_cache[rel] = entry_dict
                    upserts[rel] = entry_dict

            if (
                incremental
                and parsed_cnt == 0
                and new_cache.keys() == file_cache.keys()
            ):
                with self._lock:
                    if self.nodes:
                        self._file_cache = new_cache
                        self._file_cache_loaded = True
                        total_nodes = len(self.nodes)
                        total_edges = len(self.edges)
                        total_communities = len(set(self.communities.values()))
                        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        return GraphBuildReport(
                            workspace=str(self.root),
                            total_nodes=total_nodes,
                            total_edges=total_edges,
                            total_communities=total_communities,
                            parsed_files=0,
                            cached_files=cached_cnt,
                            skipped_files=skipped_cnt,
                            build_ms=dt_ms,
                            graph_path=str(self.graph_path),
                        )

            stat_refreshed = {}
            if incremental and use_delta_path:
                deletes = set(file_cache.keys()) - seen_rels
                for rel, entry in new_cache.items():
                    if (
                        rel not in upserts
                        and rel in file_cache
                        and entry is not file_cache[rel]
                    ):
                        stat_refreshed[rel] = entry
            else:
                # Full rebuild path
                partition_to_write: tuple[str, dict[str, int]] | None = None
                with self._lock:
                    self._build_full_from_cache(new_cache)
                    if _nx is not None:
                        topo = f"{self._topo_acc:032x}"
                        self.communities, partition_to_write = (
                            self._compute_or_load_communities(
                                topo=topo, write_disk=False
                            )
                        )
                        self._last_topo_hash = topo
                    else:
                        self.communities, partition_to_write = (
                            self._compute_or_load_communities(write_disk=False)
                        )
                        self._last_topo_hash = ""
                    self.reflector.prune_stale_nodes(self.nodes.keys())
                    self._persist_gen += 1
                    gen = self._persist_gen
                    total_nodes = len(self.nodes)
                    total_edges = len(self.edges)
                    total_communities = len(set(self.communities.values()))
                    self._schedule_background_compaction(
                        target_gen=gen,
                        partition_to_write=partition_to_write,
                    )

                dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return GraphBuildReport(
                    workspace=str(self.root),
                    total_nodes=total_nodes,
                    total_edges=total_edges,
                    total_communities=total_communities,
                    parsed_files=parsed_cnt,
                    cached_files=cached_cnt,
                    skipped_files=skipped_cnt,
                    build_ms=dt_ms,
                    graph_path=str(self.graph_path),
                )

        # Incremental delta patch path
        partition_to_write = None
        need_full_snapshot = False
        with self._lock:
            if stat_refreshed:
                self._file_cache.update(stat_refreshed)
            self._apply_delta_updates(upserts, deletes)
            if _nx is not None:
                topo = f"{self._topo_acc:032x}"
                if topo != self._last_topo_hash or not self.communities:
                    self.communities, partition_to_write = (
                        self._compute_or_load_communities(topo=topo, write_disk=False)
                    )
                    self._last_topo_hash = topo
            else:
                self.communities, partition_to_write = (
                    self._compute_or_load_communities(write_disk=False)
                )
                self._last_topo_hash = ""
            self.reflector.prune_stale_nodes(self.nodes.keys())
            self._persist_gen += 1
            gen = self._persist_gen
            total_nodes = len(self.nodes)
            total_edges = len(self.edges)
            total_communities = len(set(self.communities.values()))
            snapshot_pending = self._persist_target_gen > 0 or (
                self._compact_thread is not None and self._compact_thread.is_alive()
            )
            if (
                snapshot_pending
                or not self.graph_path.is_file()
                or not self.cache_path.is_file()
            ):
                need_full_snapshot = True
                self._schedule_background_compaction(
                    target_gen=gen,
                    partition_to_write=partition_to_write,
                )

        if not need_full_snapshot:
            self._append_delta_journal(upserts, deletes, partition_to_write)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return GraphBuildReport(
            workspace=str(self.root),
            total_nodes=total_nodes,
            total_edges=total_edges,
            total_communities=total_communities,
            parsed_files=parsed_cnt,
            cached_files=cached_cnt,
            skipped_files=skipped_cnt,
            build_ms=dt_ms,
            graph_path=str(self.graph_path),
        )

    def _rebuild_adjacency(self) -> None:
        self.adj_out = defaultdict(list)
        self.adj_in = defaultdict(list)
        for ed in self.edges:
            u, v, r = ed["source"], ed["target"], ed["relation"]
            self.adj_out[u].append((v, r))
            self.adj_in[v].append((u, r))

    def _compute_directory_communities(self) -> dict[str, int]:
        partition: dict[str, int] = {}
        dir_groups: dict[str, list[str]] = defaultdict(list)
        parent_cache: dict[str, str] = {}
        for nid, nd in sorted(self.nodes.items()):
            sf = nd.get("source_file") or ""
            parent = parent_cache.get(sf)
            if parent is None:
                parent = str(Path(sf).parent)
                parent_cache[sf] = parent
            dir_groups[parent].append(nid)
        for cid, (_dir, members) in enumerate(sorted(dir_groups.items())):
            for m in members:
                partition[m] = cid
        return partition

    def _compute_or_load_communities(
        self,
        *,
        topo: str | None = None,
        write_disk: bool = True,
    ) -> tuple[dict[str, int], tuple[str, dict[str, int]] | None]:
        if _nx is None:
            return self._compute_directory_communities(), None

        if topo is None:
            topo = (
                f"{self._topo_acc:032x}"
                if self._incremental_ready
                else _topology_hash(
                    self.nodes.keys(),
                    ((e["source"], e["target"], e["relation"]) for e in self.edges),
                )
            )
        if self.partition_cache_path.is_file() and not ingest._is_symlink_or_reparse(
            str(self.partition_cache_path)
        ):
            try:
                pc = json.loads(self.partition_cache_path.read_text(encoding="utf-8"))
                if pc.get("topology_hash") == topo and isinstance(
                    pc.get("partition"), dict
                ):
                    return (
                        {
                            str(k): int(v)
                            for k, v in pc["partition"].items()
                            if k in self.nodes
                        },
                        None,
                    )
            except Exception:
                pass

        # Group deterministically via networkx louvain when available, else directory/component propagation
        partition: dict[str, int] = {}
        try:
            G = _nx.Graph()
            G.add_nodes_from(self.nodes.keys())
            for ed in self.edges:
                G.add_edge(ed["source"], ed["target"])
            comms = _nx.community.louvain_communities(G, seed=42)
            for cid, members in enumerate(
                sorted(comms, key=lambda c: (-len(c), min(c)))
            ):
                for m in members:
                    partition[m] = cid
        except Exception:
            # Pure-Python connected-component / directory grouping fallback
            partition = self._compute_directory_communities()

        if write_disk:
            try:
                _atomic_write_json(
                    self.partition_cache_path,
                    {"topology_hash": topo, "partition": partition},
                )
            except Exception:
                pass
            return partition, None
        return partition, (topo, partition)

    def _write_full_snapshots(
        self,
        gen: int,
        file_cache: dict[str, Any],
        nodes: dict[str, dict[str, Any]],
        edges: list[dict[str, Any]],
        communities: dict[str, int],
        partition_to_write: tuple[str, dict[str, int]] | None = None,
    ) -> None:
        with self._io_lock:
            if not self.root.is_dir():
                return
            if partition_to_write is not None:
                try:
                    _atomic_write_json(
                        self.partition_cache_path,
                        {
                            "topology_hash": partition_to_write[0],
                            "partition": partition_to_write[1],
                        },
                    )
                except Exception:
                    pass
            _atomic_write_json(self.cache_path, file_cache)
            _atomic_write_json(
                self.graph_path,
                {
                    "version": 1,
                    "workspace": str(self.root),
                    "nodes": [
                        {"id": nid, **nd, "community": communities.get(nid, 0)}
                        for nid, nd in nodes.items()
                    ],
                    "links": edges,
                },
            )
            with self._lock:
                if self._persist_gen == gen:
                    try:
                        if (
                            self.delta_path.is_file()
                            and not ingest._is_symlink_or_reparse(str(self.delta_path))
                        ):
                            self.delta_path.unlink()
                    except OSError:
                        pass
                    self._delta_entries = 0
                    self._delta_bytes = 0

    def _append_delta_journal(
        self,
        upserts: dict[str, dict[str, Any]],
        deletes: set[str],
        partition_to_write: tuple[str, dict[str, int]] | None = None,
    ) -> None:
        record = {
            "v": 1,
            "upserts": upserts,
            "deletes": sorted(deletes),
        }
        line_bytes = (
            json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode("utf-8")
        limit = _max_graph_bytes_limit()
        if len(line_bytes) > limit:
            raise ValueError(
                "Graph delta payload exceeds configured max graph byte limit."
            )

        should_compact = False
        with self._io_lock:
            if partition_to_write is not None:
                try:
                    _atomic_write_json(
                        self.partition_cache_path,
                        {
                            "topology_hash": partition_to_write[0],
                            "partition": partition_to_write[1],
                        },
                    )
                except Exception:
                    pass
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            if ingest._is_symlink_or_reparse(str(self.storage_dir)):
                raise ValueError(
                    "Refusing symlink/reparse graph storage directory (T49)."
                )
            if self.delta_path.exists() and ingest._is_symlink_or_reparse(
                str(self.delta_path)
            ):
                raise ValueError("Refusing symlink/reparse graph delta journal (T49).")
            existing_size = (
                self.delta_path.stat().st_size if self.delta_path.is_file() else 0
            )
            if existing_size + len(line_bytes) > limit:
                should_compact = True
            else:
                with open(self.delta_path, "ab") as fh:
                    fh.write(line_bytes)
                self._delta_entries += 1
                self._delta_bytes = existing_size + len(line_bytes)
                if (
                    self._delta_entries >= _DELTA_COMPACT_MAX_ENTRIES
                    or self._delta_bytes >= _DELTA_COMPACT_MAX_BYTES
                ):
                    should_compact = True

        if should_compact:
            self._schedule_background_compaction()

    def _schedule_background_compaction(
        self,
        *,
        target_gen: int | None = None,
        partition_to_write: tuple[str, dict[str, int]] | None = None,
    ) -> None:
        with self._lock:
            req_gen = self._persist_gen if target_gen is None else target_gen
            if req_gen > self._persist_target_gen:
                self._persist_target_gen = req_gen
            if partition_to_write is not None:
                self._pending_partition_to_write = partition_to_write
            if self._compact_thread is not None and self._compact_thread.is_alive():
                return
            t = threading.Thread(
                target=self._compact_snapshots_safe,
                daemon=True,
                name="hugur_graph_compact",
            )
            self._compact_thread = t
            t.start()

    def _compact_snapshots_safe(self) -> None:
        current = threading.current_thread()
        while True:
            with self._lock:
                if self._persist_target_gen <= 0:
                    if self._compact_thread is current:
                        self._compact_thread = None
                    return
                gen = self._persist_gen
                target_gen = self._persist_target_gen
                cache_snap = dict(self._file_cache)
                nodes_snap = dict(self.nodes)
                edges_snap = list(self.edges)
                comms_snap = dict(self.communities)
                part_snap = self._pending_partition_to_write
                self._pending_partition_to_write = None
            try:
                self._write_full_snapshots(
                    gen,
                    cache_snap,
                    nodes_snap,
                    edges_snap,
                    comms_snap,
                    part_snap,
                )
            except Exception:
                with self._lock:
                    if self._persist_target_gen <= target_gen:
                        self._persist_target_gen = 0
                        if self._compact_thread is current:
                            self._compact_thread = None
                        return
                continue
            with self._lock:
                if self._persist_target_gen <= gen:
                    self._persist_target_gen = 0
                    if self._compact_thread is current:
                        self._compact_thread = None
                    return

    def flush_compaction(self, timeout: float = 5.0) -> None:
        """Waits for any in-flight background snapshot persistence or compaction to finish."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        cur_thread = threading.current_thread()
        while True:
            with self._lock:
                t = self._compact_thread
            if t is None or t is cur_thread or not t.is_alive():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return
            t.join(timeout=remaining)

    def _replay_delta_journal(self) -> bool:
        """Replays any uncompacted delta.jsonl entries on top of file_cache.json."""
        if not self.delta_path.is_file() or ingest._is_symlink_or_reparse(
            str(self.delta_path)
        ):
            return False
        try:
            size = self.delta_path.stat().st_size
            if size <= 0 or size > _max_graph_bytes_limit():
                return False
            raw_text = self.delta_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False

        cache = self._load_file_cache_from_disk()
        applied = 0
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                # Tolerate a partial trailing line from an interrupted write
                continue
            if not isinstance(rec, dict):
                continue
            for rel in rec.get("deletes") or ():
                if isinstance(rel, str):
                    cache.pop(rel, None)
            upserts = rec.get("upserts")
            if isinstance(upserts, dict):
                for rel, entry in upserts.items():
                    if isinstance(rel, str) and isinstance(entry, dict):
                        cache[rel] = entry
            applied += 1

        if applied == 0:
            return False

        self._delta_entries = applied
        self._delta_bytes = size
        self._build_full_from_cache(cache)
        if _nx is not None:
            topo = f"{self._topo_acc:032x}"
            self.communities, _ = self._compute_or_load_communities(
                topo=topo, write_disk=False
            )
            self._last_topo_hash = topo
        else:
            self.communities, _ = self._compute_or_load_communities(write_disk=False)
            self._last_topo_hash = ""
        return True

    def _load_existing(self) -> None:
        if self._replay_delta_journal():
            return
        if not self.graph_path.is_file() or ingest._is_symlink_or_reparse(
            str(self.graph_path)
        ):
            return
        try:
            if self.graph_path.stat().st_size > _max_graph_bytes_limit():
                return
            data = json.loads(self.graph_path.read_text(encoding="utf-8"))
            for raw in data.get("nodes") or []:
                nid = str(raw.get("id") or "")
                if nid:
                    nd = dict(raw)
                    self.nodes[nid] = nd
                    self.communities[nid] = int(raw.get("community") or 0)
                    self._index_node_search(nid, nd)
            self.edges = [
                dict(e) for e in (data.get("links") or []) if isinstance(e, dict)
            ]
            self._topo_acc_value = 0
            self._topo_acc_dirty = True
            self._last_topo_hash = ""
            self._rebuild_adjacency()
        except Exception:
            self.nodes = {}
            self.edges = []
            self._clear_search_indexes()
            self._topo_acc_value = 0
            self._topo_acc_dirty = False
            self._last_topo_hash = ""

    def all_symbol_names(self) -> list[str]:
        with self._lock:
            return [
                str(nd.get("label") or "")
                for nd in self.nodes.values()
                if nd.get("kind") != "doc_section" and nd.get("label")
            ]

    def has_any_symbol(self, tokens: Iterable[str]) -> bool:
        with self._lock:
            if len(self._node_search_meta) != len(self.nodes):
                self._rebuild_search_indexes()
            sym_idx = self._symbol_index
            if not sym_idx:
                return False
            for tok in tokens:
                if not tok:
                    continue
                if tok in sym_idx:
                    return True
                norm = str(tok).strip().lower()
                if norm != tok and norm in sym_idx:
                    return True
            return False

    def god_nodes(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            ranked: list[tuple[int, str, dict[str, Any]]] = []
            for nid, nd in self.nodes.items():
                lbl = str(nd.get("label") or "")
                if lbl.lower() in _BUILTIN_NOISE_LABELS or nd.get("kind") in (
                    "file",
                    "doc",
                ):
                    continue
                deg = len(self.adj_out.get(nid, ())) + len(self.adj_in.get(nid, ()))
                if deg > 0:
                    ranked.append((deg, nid, nd))
            ranked.sort(key=lambda x: (-x[0], x[1]))
            return [
                {
                    "id": nid,
                    "label": nd.get("label"),
                    "source_file": nd.get("source_file"),
                    "line": nd.get("line", 1),
                    "degree": deg,
                    "community": self.communities.get(nid, 0),
                }
                for deg, nid, nd in ranked[:limit]
            ]

    def surprising_connections(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            bridges: list[dict[str, Any]] = []
            for ed in self.edges:
                if ed["relation"] in ("defines", "contains_doc"):
                    continue
                u, v = ed["source"], ed["target"]
                cu = self.communities.get(u, -1)
                cv = self.communities.get(v, -1)
                if cu != cv and cu >= 0 and cv >= 0:
                    bridges.append(
                        {
                            "source": u,
                            "target": v,
                            "relation": ed["relation"],
                            "source_community": cu,
                            "target_community": cv,
                            "confidence": ed.get("confidence", "EXTRACTED"),
                        }
                    )
            return bridges[:limit]

    def find_import_cycles(self, limit: int = 6) -> list[list[str]]:
        with self._lock:
            cycles: list[list[str]] = []
            state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
            stack: list[str] = []

            def _dfs(u: str) -> None:
                if len(cycles) >= limit:
                    return
                state[u] = 1
                stack.append(u)
                for v, rel in self.adj_out.get(u, ()):
                    if rel != "imports":
                        continue
                    st = state.get(v, 0)
                    if st == 1:
                        idx = stack.index(v)
                        cycles.append(stack[idx:] + [v])
                    elif st == 0:
                        _dfs(v)
                stack.pop()
                state[u] = 2

            for nid in sorted(self.nodes.keys()):
                if state.get(nid, 0) == 0 and len(cycles) < limit:
                    _dfs(nid)
            return cycles

    def affected(self, changed_files: Sequence[str], hops: int = 2) -> AffectedReport:
        """Traces blast-radius impact across callers, importers, and test modules."""
        with self._lock:
            norm_targets = {
                str(f).replace("\\", "/").lstrip("./").lower()
                for f in changed_files
                if f
            }
            seeds: list[str] = []
            for nid, nd in self.nodes.items():
                sf = str(nd.get("source_file") or "").lower()
                if sf in norm_targets or any(
                    sf.endswith("/" + t) or sf == t for t in norm_targets
                ):
                    seeds.append(nid)

            visited: set[str] = set(seeds)
            q: deque[tuple[str, int]] = deque((s, 0) for s in seeds)
            while q:
                cur, dist = q.popleft()
                if dist >= hops:
                    continue
                for nxt, _rel in list(self.adj_in.get(cur) or ()) + list(
                    self.adj_out.get(cur) or ()
                ):
                    if nxt not in visited:
                        visited.add(nxt)
                        q.append((nxt, dist + 1))

            aff_files = sorted(
                {
                    str(self.nodes[n].get("source_file") or "")
                    for n in visited
                    if n in self.nodes
                }
            )
            aff_tests = [f for f in aff_files if "test" in f.lower()]
            return AffectedReport(
                seeds=seeds,
                affected_nodes=sorted(visited),
                affected_files=aff_files,
                affected_tests=aff_tests,
                cycles_detected=self.find_import_cycles(limit=4),
            )

    def query_context(
        self,
        question: str,
        *,
        mode: str = "bfs",
        depth: int = 2,
        token_budget: int = 1800,
        seeds: Sequence[str] | None = None,
    ) -> GraphQueryPack:
        """Token-budgeted, seed-first + file-first subgraph retrieval with Reflect overlay."""
        t0 = time.perf_counter()
        schedule_warmup = False
        try:
            with self._lock:
                if not self.nodes:
                    return GraphQueryPack(text="", query_ms=0.0)

                terms = [
                    t.lower()
                    for t in re.findall(r"[A-Za-z0-9_.\-]{2,}", question or "")
                    if t.lower() not in _RELATIONAL_INTENT_VERBS
                ]
                scores: dict[str, float] = {}
                if seeds:
                    seed_ids = [s for s in seeds if s in self.nodes]
                else:
                    if len(self._node_search_meta) != len(self.nodes):
                        self._rebuild_search_indexes()
                    term_counts = Counter(terms)
                    meta = self._node_search_meta
                    exact_idx = self._exact_label
                    nodes_by_sf = self._nodes_by_source_file

                    if self._ngram_indexes_built:
                        lbl_bi = self._label_bigrams
                        lbl_tri = self._label_trigrams
                        path_bi = self._path_bigrams
                        path_tri = self._path_trigrams

                        for term, cnt in term_counts.items():
                            tlen = len(term)
                            exact_hits = exact_idx.get(term)
                            if exact_hits:
                                add_exact = 5.0 * cnt
                                for nid in exact_hits:
                                    scores[nid] = scores.get(nid, 0.0) + add_exact

                            lbl_cands = self._ngram_candidates(lbl_bi, lbl_tri, term)
                            if lbl_cands:
                                add_lbl = 2.5 * cnt
                                if tlen <= 3:
                                    if exact_hits:
                                        for nid in lbl_cands:
                                            if nid not in exact_hits:
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_lbl
                                                )
                                    else:
                                        for nid in lbl_cands:
                                            scores[nid] = scores.get(nid, 0.0) + add_lbl
                                else:
                                    if exact_hits:
                                        for nid in lbl_cands:
                                            if (
                                                nid not in exact_hits
                                                and term in meta[nid][0]
                                            ):
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_lbl
                                                )
                                    else:
                                        for nid in lbl_cands:
                                            if term in meta[nid][0]:
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_lbl
                                                )

                            path_cands = self._ngram_candidates(path_bi, path_tri, term)
                            if path_cands:
                                add_path = 1.5 * cnt
                                if tlen <= 3:
                                    for sf_low in path_cands:
                                        for nid in nodes_by_sf.get(sf_low, ()):
                                            scores[nid] = (
                                                scores.get(nid, 0.0) + add_path
                                            )
                                else:
                                    for sf_low in path_cands:
                                        if term in sf_low:
                                            for nid in nodes_by_sf.get(sf_low, ()):
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_path
                                                )
                    else:
                        schedule_warmup = True
                        for term, cnt in term_counts.items():
                            add_exact = 5.0 * cnt
                            add_lbl = 2.5 * cnt
                            add_path = 1.5 * cnt
                            for lbl_low, nids in exact_idx.items():
                                if term in lbl_low:
                                    add = add_exact if lbl_low == term else add_lbl
                                    for nid in nids:
                                        scores[nid] = scores.get(nid, 0.0) + add
                            for sf_low, nids in nodes_by_sf.items():
                                if term in sf_low:
                                    for nid in nids:
                                        scores[nid] = scores.get(nid, 0.0) + add_path

                    for nid in scores:
                        if meta[nid][2]:
                            scores[nid] *= 0.8

                    top6 = heapq.nsmallest(
                        6, scores.items(), key=lambda kv: (-kv[1], kv[0])
                    )
                    seed_ids = [nid for nid, _ in top6]

                if not seed_ids:
                    return GraphQueryPack(
                        text="", query_ms=round((time.perf_counter() - t0) * 1000.0, 2)
                    )

                visited: dict[str, int] = {s: 0 for s in seed_ids}
                frontier: deque[str] = deque(seed_ids)
                while frontier:
                    cur = frontier.popleft() if mode == "bfs" else frontier.pop()
                    d = visited[cur]
                    if d >= depth:
                        continue
                    for nxt, _rel in list(self.adj_out.get(cur) or ()) + list(
                        self.adj_in.get(cur) or ()
                    ):
                        if nxt not in visited:
                            visited[nxt] = d + 1
                            frontier.append(nxt)
                        if len(visited) >= 80:
                            break

                overlay = self.reflector.build_node_overlay(
                    known_node_ids=set(visited.keys())
                )
                char_budget = max(450, int(token_budget) * 3)
                ordered = sorted(
                    visited.keys(),
                    key=lambda n: (
                        visited[n],
                        -scores.get(n, 0.0),
                        -(len(self.adj_in.get(n, ())) + len(self.adj_out.get(n, ()))),
                        n,
                    ),
                )

                lines: list[str] = ["[WORKSPACE STRUCTURAL GRAPH]"]
                used_chars = len(lines[0])
                files_touched: set[str] = set()
                cluster_ids: set[int] = set()
                warnings: list[str] = []

                for nid in ordered:
                    nd = self.nodes.get(nid)
                    if not nd:
                        continue
                    sf = str(nd.get("source_file") or "")
                    if sf:
                        files_touched.add(sf)
                    cid = self.communities.get(nid, 0)
                    cluster_ids.add(cid)
                    entry = f"- NODE `{nd.get('label')}` ({nd.get('kind')}, c={cid}) @ {sf}:{nd.get('line', 1)}"
                    out_rels = [
                        f"->{self.nodes[v].get('label')}({r})"
                        for v, r in self.adj_out.get(nid, ())[:3]
                        if v in self.nodes
                    ]
                    if out_rels:
                        entry += " | " + ", ".join(out_rels)
                    notes = overlay.get(nid)
                    if notes:
                        entry += " | NOTES: " + " ; ".join(notes)
                        warnings.extend(notes)

                    if used_chars + len(entry) + 1 > char_budget:
                        break
                    lines.append(entry)
                    used_chars += len(entry) + 1

                return GraphQueryPack(
                    text="\n".join(lines),
                    seed_node_ids=seed_ids,
                    cluster_ids=sorted(cluster_ids),
                    files_touched=sorted(files_touched),
                    overlay_warnings=list(dict.fromkeys(warnings))[:6],
                    query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
        finally:
            if schedule_warmup:
                self._schedule_ngram_warmup()

    def architecture_overview(self, token_budget: int = 1200) -> str:
        """Compact workspace map (god nodes + bridges + cycles) for PM/Architect sprint start."""
        with self._lock:
            if not self.nodes:
                return ""
            gods = self.god_nodes(limit=6)
            bridges = self.surprising_connections(limit=5)
            cycles = self.find_import_cycles(limit=3)
            parts = [
                f"[GRAPHIFY ARCHITECTURE OVERVIEW: {len(self.nodes)} nodes, {len(self.edges)} edges, {len(set(self.communities.values()))} clusters]"
            ]
            if gods:
                parts.append(
                    "God Nodes: "
                    + ", ".join(
                        f"{g['label']} ({g['source_file']}:{g['line']}, deg={g['degree']})"
                        for g in gods
                    )
                )
            if bridges:
                parts.append(
                    "Cross-Module Bridges: "
                    + "; ".join(
                        f"{b['source']} -[{b['relation']}]-> {b['target']}"
                        for b in bridges
                    )
                )
            if cycles:
                parts.append(
                    "Import Cycles Warning: "
                    + "; ".join(" -> ".join(c) for c in cycles)
                )
            out = "\n".join(parts)
            return out[: token_budget * 3]


class WorkspaceGraphWatcher:
    """Debounced background watcher triggering incremental AST delta updates on save."""

    def __init__(self, bridge: WorkspaceGraphBridge, debounce_sec: float = 1.5) -> None:
        self.bridge = bridge
        self.debounce_sec = max(0.3, float(debounce_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_sig: tuple[int, float] | None = None
        self._last_stats: dict[str, tuple[int, int]] = {}

    def _scan_workspace_stats(self) -> dict[str, tuple[int, int]]:
        stats_map: dict[str, tuple[int, int]] = {}
        stack: list[tuple[str, str]] = [(str(self.bridge.root), "")]

        while stack:
            cur_dir, rel_dir = stack.pop()
            try:
                with os.scandir(cur_dir) as it:
                    entries = list(it)
            except OSError:
                continue
            for entry in entries:
                name = entry.name
                try:
                    if entry.is_symlink():
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if (
                        name.lower() in _EXCLUDED_DIRS
                        or name.startswith(".")
                        or ingest._is_symlink_or_reparse(entry.path)
                    ):
                        continue
                    child_rel = f"{rel_dir}/{name}" if rel_dir else name
                    stack.append((entry.path, child_rel))
                    continue
                _, ext = os.path.splitext(name)
                if ext.lower() not in _CODE_EXTS:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if path_security.stat_is_symlink_or_reparse(st):
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                stats_map[rel] = (st.st_mtime_ns, st.st_size)
        return stats_map

    def _poll_changed_paths(self) -> list[str]:
        cur_stats = self._scan_workspace_stats()
        prev_stats = self._last_stats
        changed: list[str] = []
        for rel, sig in cur_stats.items():
            if prev_stats.get(rel) != sig:
                changed.append(rel)
        for rel in prev_stats:
            if rel not in cur_stats:
                changed.append(rel)
        self._last_stats = cur_stats
        if cur_stats:
            latest_ns = max(v[0] for v in cur_stats.values())
            self._last_sig = (len(cur_stats), latest_ns / 1e9)
        else:
            self._last_sig = (0, 0.0)
        return changed

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._last_stats = self._scan_workspace_stats()
        if self._last_stats:
            latest_ns = max(v[0] for v in self._last_stats.values())
            self._last_sig = (len(self._last_stats), latest_ns / 1e9)
        else:
            self._last_sig = (0, 0.0)
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="hugur_graph_watcher"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self.bridge.flush_compaction(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.wait(self.debounce_sec):
            try:
                changed = self._poll_changed_paths()
                if changed:
                    self.bridge.ensure_index(incremental=True, changed_paths=changed)
            except Exception:
                pass
