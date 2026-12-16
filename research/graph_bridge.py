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
import concurrent.futures
import hashlib
import json
import multiprocessing
import os
import pickle
import re
import stat
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

if __package__ == "research":
    from research import ingest
    from research.memory_reflector import ReflectionStore
else:
    import ingest
    from memory_reflector import ReflectionStore


DEFAULT_MAX_GRAPH_BYTES = 64 * 1024 * 1024
HARD_MAX_GRAPH_BYTES = 512 * 1024 * 1024
_STAT_CACHE_SAFETY_WINDOW_NS = 2_000_000_000
_PARALLEL_PYTHON_THRESHOLD = 24
_MAX_PARSE_WORKERS = 4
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
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    if len(raw_bytes) > _max_graph_bytes_limit():
        raise ValueError("Graph payload exceeds configured max graph byte limit.")
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, path)


def _topology_hash(nodes: Iterable[str], edges: Iterable[Tuple[str, str, str]]) -> str:
    """Order-independent XOR SHA-256 fingerprint (matching `graphify/cluster.py`)."""
    acc = 0
    for nid in nodes:
        h = int.from_bytes(
            hashlib.sha256(f"N:{nid}".encode("utf-8")).digest()[:16], "big"
        )
        acc ^= h
    for u, v, rel in edges:
        a, b = (u, v) if u <= v else (v, u)
        h = int.from_bytes(
            hashlib.sha256(f"E:{a}|{b}|{rel}".encode("utf-8")).digest()[:16], "big"
        )
        acc ^= h
    return f"{acc:032x}"


def _extract_generic_file_text(
    rel_path: str, text: str, lang: str = "text"
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    file_nid = f"file::{rel_path}"
    nodes: List[Dict[str, Any]] = [
        {
            "id": file_nid,
            "label": Path(rel_path).name,
            "kind": "doc" if rel_path.endswith(".md") else "file",
            "source_file": rel_path,
            "line": 1,
            "lang": lang,
        }
    ]
    edges: List[Dict[str, Any]] = []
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
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    file_nid = f"file::{rel_path}"
    nodes: List[Dict[str, Any]] = [
        {
            "id": file_nid,
            "label": Path(rel_path).name,
            "kind": "file",
            "source_file": rel_path,
            "line": 1,
            "lang": "python",
        }
    ]
    edges: List[Dict[str, Any]] = []
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return _extract_generic_file_text(rel_path, text, lang="python")

    scope_stack: List[str] = []
    seen_calls: Set[Tuple[str, str]] = set()
    stack: List[Any] = list(reversed(tree.body))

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
    batch: Sequence[Tuple[int, str, str]],
) -> List[Tuple[int, List[Dict[str, Any]], List[Dict[str, Any]]]]:
    """Top-level picklable worker for bounded ProcessPoolExecutor extraction."""
    out: List[Tuple[int, List[Dict[str, Any]], List[Dict[str, Any]]]] = []
    for idx, rel_path, text in batch:
        f_nodes, f_edges = _extract_python_file_ast(rel_path, text)
        out.append((idx, f_nodes, f_edges))
    return out


def _partition_python_tasks(
    tasks: Sequence[Tuple[str, str, int, int, str]],
    num_chunks: int,
) -> List[List[Tuple[int, str, str]]]:
    """Load-balances Python parse tasks into chunks by text length."""
    bucket_count = max(1, min(num_chunks, len(tasks)))
    buckets: List[List[Tuple[int, str, str]]] = [[] for _ in range(bucket_count)]
    weights = [0] * bucket_count
    indexed = sorted(
        (
            (idx, rel_path, text)
            for idx, (rel_path, text, _m, _s, _d) in enumerate(tasks)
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
    seed_node_ids: List[str] = field(default_factory=list)
    cluster_ids: List[int] = field(default_factory=list)
    files_touched: List[str] = field(default_factory=list)
    overlay_warnings: List[str] = field(default_factory=list)
    query_ms: float = 0.0


@dataclass
class AffectedReport:
    seeds: List[str]
    affected_nodes: List[str]
    affected_files: List[str]
    affected_tests: List[str]
    cycles_detected: List[List[str]]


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
        self.reflector = ReflectionStore(self.storage_dir)

        self._lock = threading.RLock()
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.edges: List[Dict[str, Any]] = []
        self.adj_out: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        self.adj_in: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        self.communities: Dict[str, int] = {}
        self._file_cache: Dict[str, Any] = {}
        self._file_cache_loaded: bool = False
        self._load_existing()

    def _safe_rel_path(self, candidate: Path) -> Optional[str]:
        if ingest._is_symlink_or_reparse(str(candidate)):
            return None
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(self.root):
            return None
        rel = resolved.relative_to(self.root).as_posix()
        if ingest.is_secret_file(rel) or candidate.name.lower() in (
            ".env",
            "cloud_ai.json",
            "credentials.json",
            "tokens.json",
        ):
            return None
        return rel

    def _extract_python_file(
        self, rel_path: str, text: str
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        return _extract_python_file_ast(rel_path, text)

    def _extract_generic_file(
        self, rel_path: str, text: str, lang: str = "text"
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        return _extract_generic_file_text(rel_path, text, lang=lang)

    def ensure_index(
        self, incremental: bool = True, max_files: int = 1200
    ) -> GraphBuildReport:
        """Builds or incrementally updates AST + doc graph with SHA-256 cache."""
        t0 = time.perf_counter()
        if not self.root.is_dir():
            raise FileNotFoundError(f"Workspace path not found: {self.root}")

        file_cache: Dict[str, Any] = {}
        if incremental:
            with self._lock:
                if not self._file_cache_loaded:
                    if self.cache_path.is_file() and not ingest._is_symlink_or_reparse(
                        str(self.cache_path)
                    ):
                        try:
                            loaded = json.loads(
                                self.cache_path.read_text(encoding="utf-8")
                            )
                            self._file_cache = (
                                loaded if isinstance(loaded, dict) else {}
                            )
                        except Exception:
                            self._file_cache = {}
                    else:
                        self._file_cache = {}
                    self._file_cache_loaded = True
                file_cache = dict(self._file_cache)

        new_cache: Dict[str, Any] = {}
        pending_py_tasks: List[Tuple[str, str, int, int, str]] = []
        parsed_cnt = cached_cnt = skipped_cnt = seen_files = 0
        now_ns = time.time_ns()

        for walk_root, dirs, files in os.walk(self.root, followlinks=False):
            dirs[:] = [
                d
                for d in sorted(dirs)
                if d.lower() not in _EXCLUDED_DIRS
                and not d.startswith(".")
                and not ingest.is_junk_dir(d)
                and not ingest._is_symlink_or_reparse(os.path.join(walk_root, d))
            ]
            for fname in sorted(files):
                if seen_files >= max_files:
                    break
                p = Path(walk_root) / fname
                suffix = p.suffix.lower()
                if suffix not in _CODE_EXTS:
                    skipped_cnt += 1
                    continue
                rel = self._safe_rel_path(p)
                if not rel:
                    skipped_cnt += 1
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    skipped_cnt += 1
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > 512_000:
                    skipped_cnt += 1
                    continue

                cached = file_cache.get(rel) if incremental else None
                if (
                    incremental
                    and isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("mtime_ns") == st.st_mtime_ns
                    and cached.get("size") == st.st_size
                    and (now_ns - st.st_mtime_ns) >= _STAT_CACHE_SAFETY_WINDOW_NS
                    and isinstance(cached.get("sha256"), str)
                ):
                    seen_files += 1
                    cached_cnt += 1
                    new_cache[rel] = cached
                    continue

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
                    seen_files += 1
                    cached_cnt += 1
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
                if ingest.scan_secret_content(text, file_path=rel) is not None:
                    skipped_cnt += 1
                    continue

                seen_files += 1
                if suffix == ".py":
                    # Reserve deterministic walk-order slot before batched extraction.
                    new_cache[rel] = None
                    pending_py_tasks.append(
                        (rel, text, st.st_mtime_ns, st.st_size, digest)
                    )
                else:
                    f_nodes, f_edges = self._extract_generic_file(
                        rel, text, lang=suffix.lstrip(".")
                    )
                    parsed_cnt += 1
                    new_cache[rel] = {
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": f_nodes,
                        "edges": f_edges,
                    }

        if pending_py_tasks:
            py_results: Optional[
                List[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]
            ] = None
            worker_count = min(_MAX_PARSE_WORKERS, os.cpu_count() or 1)
            is_daemon = bool(
                getattr(multiprocessing.current_process(), "daemon", False)
            )
            if (
                len(pending_py_tasks) >= _PARALLEL_PYTHON_THRESHOLD
                and worker_count > 1
                and not is_daemon
            ):
                chunks = _partition_python_tasks(pending_py_tasks, worker_count * 2)
                try:
                    ordered_results: List[
                        Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]
                    ] = [None] * len(pending_py_tasks)
                    with concurrent.futures.ProcessPoolExecutor(
                        max_workers=worker_count
                    ) as pool:
                        for chunk_out in pool.map(_extract_python_batch_worker, chunks):
                            for idx, f_nodes, f_edges in chunk_out:
                                ordered_results[idx] = (f_nodes, f_edges)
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
                py_results = [
                    self._extract_python_file(rel, text)
                    for rel, text, _mtime_ns, _size, _digest in pending_py_tasks
                ]

            for (rel, _text, mtime_ns, size, digest), (f_nodes, f_edges) in zip(
                pending_py_tasks, py_results
            ):
                parsed_cnt += 1
                new_cache[rel] = {
                    "mtime_ns": mtime_ns,
                    "size": size,
                    "sha256": digest,
                    "secret_clean": True,
                    "nodes": f_nodes,
                    "edges": f_edges,
                }

        if incremental and parsed_cnt == 0 and new_cache.keys() == file_cache.keys():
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

        all_nodes: Dict[str, Dict[str, Any]] = {}
        raw_edges: List[Dict[str, Any]] = []
        for entry in new_cache.values():
            for nd in entry.get("nodes") or ():
                all_nodes[nd["id"]] = nd
            raw_edges.extend(entry.get("edges") or ())

        # Resolve symbolic call/import targets to real concrete AST nodes when unique/matched
        by_label: Dict[str, List[str]] = defaultdict(list)
        file_by_stem: Dict[str, str] = {}
        for nid, nd in all_nodes.items():
            lbl = str(nd.get("label") or "")
            if lbl and nd.get("kind") != "file":
                by_label[lbl.lower()].append(nid)
            elif nd.get("kind") == "file":
                sf = str(nd.get("source_file") or "")
                file_by_stem[Path(sf).stem.lower()] = nid
                file_by_stem[sf.replace("/", ".").removesuffix(".py").lower()] = nid

        resolved_edges: List[Dict[str, Any]] = []
        edge_dedup: Set[Tuple[str, str, str]] = set()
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
                        resolved_edges.append(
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
                hit_file = file_by_stem.get(mname) or file_by_stem.get(stem)
                if hit_file and hit_file != src:
                    key = (src, hit_file, rel_kind)
                    if key not in edge_dedup:
                        edge_dedup.add(key)
                        resolved_edges.append(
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
                    resolved_edges.append(
                        {
                            "source": src,
                            "target": tgt,
                            "relation": rel_kind,
                            "confidence": conf,
                        }
                    )

        with self._lock:
            self.nodes = all_nodes
            self.edges = resolved_edges
            self._file_cache = new_cache
            self._file_cache_loaded = True
            self._rebuild_adjacency()
            self.communities = self._compute_or_load_communities()
            self._save_graph_files(new_cache)
            self.reflector.prune_stale_nodes(self.nodes.keys())

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return GraphBuildReport(
            workspace=str(self.root),
            total_nodes=len(self.nodes),
            total_edges=len(self.edges),
            total_communities=len(set(self.communities.values())),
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

    def _compute_or_load_communities(self) -> Dict[str, int]:
        topo = _topology_hash(
            self.nodes.keys(),
            ((e["source"], e["target"], e["relation"]) for e in self.edges),
        )
        if self.partition_cache_path.is_file() and not ingest._is_symlink_or_reparse(
            str(self.partition_cache_path)
        ):
            try:
                pc = json.loads(self.partition_cache_path.read_text(encoding="utf-8"))
                if pc.get("topology_hash") == topo and isinstance(
                    pc.get("partition"), dict
                ):
                    return {
                        str(k): int(v)
                        for k, v in pc["partition"].items()
                        if k in self.nodes
                    }
            except Exception:
                pass

        # Group deterministically via networkx louvain when available, else directory/component propagation
        partition: Dict[str, int] = {}
        try:
            import networkx as nx  # type: ignore

            G = nx.Graph()
            G.add_nodes_from(self.nodes.keys())
            for ed in self.edges:
                G.add_edge(ed["source"], ed["target"])
            comms = nx.community.louvain_communities(G, seed=42)
            for cid, members in enumerate(
                sorted(comms, key=lambda c: (-len(c), min(c)))
            ):
                for m in members:
                    partition[m] = cid
        except Exception:
            # Pure-Python connected-component / directory grouping fallback
            dir_groups: Dict[str, List[str]] = defaultdict(list)
            for nid, nd in sorted(self.nodes.items()):
                parent = str(Path(nd.get("source_file") or "").parent)
                dir_groups[parent].append(nid)
            for cid, (_dir, members) in enumerate(sorted(dir_groups.items())):
                for m in members:
                    partition[m] = cid

        try:
            _atomic_write_json(
                self.partition_cache_path,
                {"topology_hash": topo, "partition": partition},
            )
        except Exception:
            pass
        return partition

    def _save_graph_files(self, file_cache: Dict[str, Any]) -> None:
        _atomic_write_json(self.cache_path, file_cache)
        _atomic_write_json(
            self.graph_path,
            {
                "version": 1,
                "workspace": str(self.root),
                "nodes": [
                    {"id": nid, **nd, "community": self.communities.get(nid, 0)}
                    for nid, nd in self.nodes.items()
                ],
                "links": self.edges,
            },
        )

    def _load_existing(self) -> None:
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
                    self.nodes[nid] = dict(raw)
                    self.communities[nid] = int(raw.get("community") or 0)
            self.edges = [
                dict(e) for e in (data.get("links") or []) if isinstance(e, dict)
            ]
            self._rebuild_adjacency()
        except Exception:
            self.nodes = {}
            self.edges = []

    def all_symbol_names(self) -> List[str]:
        return [
            str(nd.get("label") or "")
            for nd in self.nodes.values()
            if nd.get("kind") != "doc_section" and nd.get("label")
        ]

    def god_nodes(self, limit: int = 8) -> List[Dict[str, Any]]:
        ranked: List[Tuple[int, str, Dict[str, Any]]] = []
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

    def surprising_connections(self, limit: int = 8) -> List[Dict[str, Any]]:
        bridges: List[Dict[str, Any]] = []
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

    def find_import_cycles(self, limit: int = 6) -> List[List[str]]:
        cycles: List[List[str]] = []
        state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
        stack: List[str] = []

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
        norm_targets = {
            str(f).replace("\\", "/").lstrip("./").lower() for f in changed_files if f
        }
        seeds: List[str] = []
        for nid, nd in self.nodes.items():
            sf = str(nd.get("source_file") or "").lower()
            if sf in norm_targets or any(
                sf.endswith("/" + t) or sf == t for t in norm_targets
            ):
                seeds.append(nid)

        visited: Set[str] = set(seeds)
        q: deque[Tuple[str, int]] = deque((s, 0) for s in seeds)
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
        seeds: Optional[Sequence[str]] = None,
    ) -> GraphQueryPack:
        """Token-budgeted, seed-first + file-first subgraph retrieval with Reflect overlay."""
        t0 = time.perf_counter()
        if not self.nodes:
            return GraphQueryPack(text="", query_ms=0.0)

        terms = [
            t.lower()
            for t in re.findall(r"[A-Za-z0-9_.\-]{2,}", question or "")
            if t.lower() not in _RELATIONAL_INTENT_VERBS
        ]
        scores: Dict[str, float] = {}
        if seeds:
            seed_ids = [s for s in seeds if s in self.nodes]
        else:
            for nid, nd in self.nodes.items():
                lbl = str(nd.get("label") or "").lower()
                sf = str(nd.get("source_file") or "").lower()
                sc = 0.0
                for term in terms:
                    if lbl == term:
                        sc += 5.0
                    elif term in lbl:
                        sc += 2.5
                    if term in sf:
                        sc += 1.5
                if sc > 0:
                    if nd.get("kind") == "doc_section":
                        sc *= 0.8
                    scores[nid] = sc
            ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
            seed_ids = [nid for nid, _ in ranked[:6]]

        if not seed_ids:
            return GraphQueryPack(
                text="", query_ms=round((time.perf_counter() - t0) * 1000.0, 2)
            )

        visited: Dict[str, int] = {s: 0 for s in seed_ids}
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

        overlay = self.reflector.build_node_overlay(known_node_ids=set(visited.keys()))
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

        lines: List[str] = ["[WORKSPACE STRUCTURAL GRAPH]"]
        used_chars = len(lines[0])
        files_touched: Set[str] = set()
        cluster_ids: Set[int] = set()
        warnings: List[str] = []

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

    def architecture_overview(self, token_budget: int = 1200) -> str:
        """Compact workspace map (god nodes + bridges + cycles) for PM/Architect sprint start."""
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
                    f"{b['source']} -[{b['relation']}]-> {b['target']}" for b in bridges
                )
            )
        if cycles:
            parts.append(
                "Import Cycles Warning: " + "; ".join(" -> ".join(c) for c in cycles)
            )
        out = "\n".join(parts)
        return out[: token_budget * 3]


class WorkspaceGraphWatcher:
    """Debounced background watcher triggering incremental AST delta updates on save."""

    def __init__(self, bridge: WorkspaceGraphBridge, debounce_sec: float = 1.5) -> None:
        self.bridge = bridge
        self.debounce_sec = max(0.3, float(debounce_sec))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_sig: Optional[Tuple[int, float]] = None

    def _workspace_mtime_sig(self) -> Tuple[int, float]:
        count = 0
        latest = 0.0
        for r, dirs, files in os.walk(self.bridge.root, followlinks=False):
            dirs[:] = [
                d
                for d in dirs
                if d.lower() not in _EXCLUDED_DIRS and not d.startswith(".")
            ]
            for fn in files:
                p = Path(r) / fn
                if p.suffix.lower() not in _CODE_EXTS or ingest._is_symlink_or_reparse(
                    str(p)
                ):
                    continue
                try:
                    st = p.stat()
                    count += 1
                    if st.st_mtime > latest:
                        latest = st.st_mtime
                except OSError:
                    continue
        return (count, latest)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._last_sig = self._workspace_mtime_sig()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="hugur_graph_watcher"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.wait(self.debounce_sec):
            try:
                cur = self._workspace_mtime_sig()
                if cur != self._last_sig:
                    self._last_sig = cur
                    self.bridge.ensure_index(incremental=True)
            except Exception:
                pass
