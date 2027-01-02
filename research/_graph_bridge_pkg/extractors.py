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
import json
import os
import re
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from research import ingest
from research.atomic_io import atomic_write_bytes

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
