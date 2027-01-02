#!/usr/bin/env python3
"""Static cross-layer HTTP route validator for desktop/ui/ <-> BRIDGE_ROUTER.

Verifies parity between:
1. All `API_BASE` HTTP call sites in `desktop/ui/**/*.js` (template literals
   and string concatenations), including inferred HTTP methods and normalized
   dynamic path segments.
2. All registered HTTP routes in `BRIDGE_ROUTER` (`desktop/bridge/router.py`
   populated by `desktop/bridge/routes`).

Fails closed on any unknown literal route, mismatched HTTP method, or
unallowlisted dynamic URL expression.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import sys
from pathlib import Path
from typing import Any

from desktop.bridge.router import RouteRegistry
from desktop.bridge.routes import BRIDGE_ROUTER

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

DEFAULT_UI_DIR = REPO_ROOT / "desktop" / "ui"
DEFAULT_SCHEMA_BASELINE_PATH = (
    Path(__file__).resolve().parent / "bridge_route_schema_baseline.json"
)
HTTP_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE")
_EXCLUDED_UI_SUBDIRS: frozenset[str] = frozenset({"vendor", "openui"})

# Explicit, documented allowlist for dynamic `${API_BASE}${...}` expressions
# whose route path is supplied dynamically at runtime and cannot be resolved
# statically at the `API_BASE` expression site.
ALLOWED_DYNAMIC_URL_EXPRESSIONS: dict[tuple[str, str], str] = {
    (
        "modules/chat/followups.js",
        "${API_BASE}${att.thumbnail_url}",
    ): (
        "Server-supplied attachment thumbnail URL (falls back to "
        "/api/chat/attachments/<session>/<id>/thumbnail)."
    ),
    (
        "modules/chat/followups.js",
        "${API_BASE}${previewPath}",
    ): (
        "Server-supplied attachment preview URL or fallback "
        "/api/chat/attachments/<session>/<id>/preview."
    ),
    (
        "modules/client/bridge.js",
        "${API_BASE}${pathOrUrl}",
    ): (
        "Generic fetchBridgeJson(pathOrUrl, options) transport helper "
        "invoked by callers with route paths."
    ),
    (
        "modules/models/header_memory.js",
        "${API_BASE}${getPath}",
    ): (
        "Local variable getPath = `/api/models/load_config?model=...` "
        "used in fetchBridgeJson fallback branch."
    ),
    (
        "modules/office/skills_library.js",
        "${API_BASE}${endpoint}",
    ): ("Local variable endpoint (`/api/skills?...`) in skill fetch handler."),
    (
        "modules/office/skill_distillation.js",
        "${API_BASE}${endpoint}",
    ): (
        "Local variable endpoint (`/api/skills/update` | `/api/skills/save_distilled`) "
        "in skill save handler."
    ),
}


@dataclasses.dataclass(frozen=True)
class UiRouteCall:
    file_rel: str
    line_number: int
    raw_expr: str
    method: str
    normalized_path: str | None
    is_dynamic_expr: bool = False


def _strip_js_comments_preserve_lines(text: str) -> str:
    """Remove // and /* ... */ comments while preserving line numbers.

    Single/double-quoted strings are scoped to a single line so JS regex
    literals containing quotes cannot desynchronize subsequent lines.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue

        if ch == "/" and nxt == "*":
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    i += 2
                    break
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            continue

        if ch in ('"', "'", "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = text[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    i += 1
                    out.append(text[i])
                    i += 1
                    continue
                if c == quote or c == "\n":
                    i += 1
                    break
                i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _find_matching_delimiter(
    text: str, open_idx: int, open_ch: str, close_ch: str
) -> int:
    """Return index of matching closing delimiter or -1 if unmatched."""
    depth = 0
    in_str: str | None = None
    escape = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if in_str is not None:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split a JS argument/object list on `sep`, respecting nested delimiters."""
    parts: list[str] = []
    buf: list[str] = []
    depth_paren = 0
    depth_bracket = 0
    depth_brace = 0
    in_str: str | None = None
    escape = False

    for ch in text:
        if in_str is not None:
            buf.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
            continue

        if ch in ('"', "'", "`"):
            in_str = ch
            buf.append(ch)
        elif ch == "(":
            depth_paren += 1
            buf.append(ch)
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
            buf.append(ch)
        elif ch == "[":
            depth_bracket += 1
            buf.append(ch)
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
            buf.append(ch)
        elif ch == "{":
            depth_brace += 1
            buf.append(ch)
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
            buf.append(ch)
        elif ch == sep and depth_paren == 0 and depth_bracket == 0 and depth_brace == 0:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
        else:
            buf.append(ch)

    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _is_query_string_interpolation(expr: str, preceding_source: str) -> bool:
    """Return True if a trailing `${expr}` clearly represents an optional `?query` string."""
    stripped = expr.strip()
    # Inline ternary or literal starting with `?`, e.g. `includeApps ? "?apps=1" : ""`
    if re.search(r"""["'`]\?""", stripped):
        return True
    # Local variable identifier assigned a `?` query string shortly before the call
    if re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", stripped):
        decl_re = re.compile(
            rf"""\b(?:const|let|var)\s+{re.escape(stripped)}\s*=\s*([^;\n]+)"""
        )
        matches = list(decl_re.finditer(preceding_source))
        if matches:
            rhs = matches[-1].group(1)
            if re.search(r"""["'`]\?""", rhs):
                return True
    return False


def _normalize_template_path(suffix: str, preceding_source: str = "") -> str | None:
    """Normalize a route suffix following `${API_BASE}` into a concrete match path.

    Returns None when the suffix does not begin with `/` (i.e. a fully dynamic
    expression like `${API_BASE}${endpoint}`).
    """
    if not suffix.startswith("/"):
        return None

    # Walk the suffix, replacing `${...}` interpolations with `__param__`
    # while stopping at `?` or `#` outside `${...}` interpolations.
    out: list[str] = []
    i = 0
    n = len(suffix)
    while i < n:
        ch = suffix[i]
        if ch in ("?", "#"):
            break
        if ch == "$" and i + 1 < n and suffix[i + 1] == "{":
            close_idx = _find_matching_delimiter(suffix, i + 1, "{", "}")
            if close_idx == -1:
                return None
            expr = suffix[i + 2 : close_idx]
            rest = suffix[close_idx + 1 :]
            # If this interpolation is directly after a non-`/` path character
            # and is a trailing `?query` expression, strip it as a query string.
            if (
                out
                and out[-1] != "/"
                and not rest
                and _is_query_string_interpolation(expr, preceding_source)
            ):
                break
            out.append("__param__")
            i = close_idx + 1
            continue
        out.append(ch)
        i += 1

    path = "".join(out)
    if not path.startswith("/"):
        return None
    return path


def _extract_method_from_options(
    options_expr: str,
    nearby_source: str,
    ternary_branch: int | None = None,
    ternary_cond: str | None = None,
) -> str:
    """Extract an HTTP method from a JS `fetch(url, options)` options expression."""
    stripped = options_expr.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return "GET"

    body = stripped[1:-1]
    for raw_entry in _split_top_level(body, ","):
        entry = raw_entry.strip()
        if not entry:
            continue
        # Explicit `method: "POST"` or `method: 'DELETE'`
        m_lit = re.match(
            r"""^(?:["']method["']|method)\s*:\s*["']([A-Za-z]+)["']\s*$""",
            entry,
        )
        if m_lit:
            return m_lit.group(1).upper()

        # Inline ternary `method: cond ? "PUT" : "POST"`
        m_tern = re.match(
            r"""^(?:["']method["']|method)\s*:\s*(.+?)\s*\?\s*["']([A-Za-z]+)["']\s*:\s*["']([A-Za-z]+)["']\s*$""",
            entry,
        )
        if m_tern and ternary_branch in (0, 1):
            return m_tern.group(2 if ternary_branch == 0 else 3).upper()

        # Shorthand `{ method, ... }` or `{ method: methodVar }`
        m_var = re.match(
            r"""^(?:(?:["']method["']|method)\s*:\s*([A-Za-z_$][A-Za-z0-9_$]*)|method)$""",
            entry,
        )
        if m_var:
            var_name = m_var.group(1) or "method"
            # Look for `const <var> = <cond> ? "A" : "B"` or `const <var> = "POST"`
            decl_tern = re.search(
                rf"""\b(?:const|let|var)\s+{re.escape(var_name)}\s*=\s*(.+?)\s*\?\s*["']([A-Za-z]+)["']\s*:\s*["']([A-Za-z]+)["']""",
                nearby_source,
            )
            if decl_tern:
                if ternary_branch in (0, 1) and (
                    ternary_cond is None
                    or decl_tern.group(1).strip() == ternary_cond.strip()
                ):
                    return decl_tern.group(2 if ternary_branch == 0 else 3).upper()
                return decl_tern.group(2).upper()

            decl_lit = re.search(
                rf"""\b(?:const|let|var)\s+{re.escape(var_name)}\s*=\s*["']([A-Za-z]+)["']""",
                nearby_source,
            )
            if decl_lit:
                return decl_lit.group(1).upper()

    return "GET"


def _infer_method_for_call_site(
    cleaned_source: str,
    expr_start: int,
    expr_end: int,
) -> str:
    """Infer HTTP method for an `API_BASE` URL expression at `[expr_start, expr_end)`."""
    prefix = cleaned_source[max(0, expr_start - 200) : expr_start]

    # Case 1: Direct argument to `fetch(` or `startAsyncOfficeAction(`
    direct_call = re.search(
        r"\b(fetch|startAsyncOfficeAction)\s*\(\s*$",
        prefix,
    )
    if direct_call:
        callee = direct_call.group(1)
        if callee == "startAsyncOfficeAction":
            return "POST"
        open_paren = expr_start - (len(prefix) - direct_call.end()) - 1
        # Find exact `(` of the call
        open_paren = cleaned_source.rfind("(", max(0, expr_start - 200), expr_start)
        if open_paren != -1:
            close_paren = _find_matching_delimiter(cleaned_source, open_paren, "(", ")")
            if close_paren != -1:
                args = _split_top_level(
                    cleaned_source[open_paren + 1 : close_paren], ","
                )
                if len(args) >= 2:
                    nearby = cleaned_source[
                        max(0, expr_start - 400) : min(
                            len(cleaned_source), close_paren + 100
                        )
                    ]
                    return _extract_method_from_options(args[1], nearby)
        return "GET"

    # Case 2: Assigned to a local variable (possibly via ternary) and passed to `fetch(var, opts)`
    # e.g. `const url = editId ? `${API_BASE}/a` : `${API_BASE}/b`;`
    stmt_start = cleaned_source.rfind(";", max(0, expr_start - 400), expr_start)
    stmt_prefix = cleaned_source[stmt_start + 1 : expr_start]
    assign_m = re.search(
        r"\b(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(.*)$",
        stmt_prefix,
        flags=re.DOTALL,
    )
    if assign_m:
        var_name = assign_m.group(1)
        rhs_prefix = assign_m.group(2).strip()
        ternary_branch: int | None = None
        ternary_cond: str | None = None
        if rhs_prefix.endswith("?"):
            ternary_branch = 0
            ternary_cond = rhs_prefix[:-1].strip()
        elif ":" in rhs_prefix and "?" in rhs_prefix:
            q_idx = rhs_prefix.find("?")
            ternary_branch = 1
            ternary_cond = rhs_prefix[:q_idx].strip()

        lookahead = cleaned_source[expr_end : min(len(cleaned_source), expr_end + 1500)]
        fetch_var_m = re.search(
            rf"\b(fetch|startAsyncOfficeAction)\s*\(\s*{re.escape(var_name)}\b",
            lookahead,
        )
        if fetch_var_m:
            callee = fetch_var_m.group(1)
            if callee == "startAsyncOfficeAction":
                return "POST"
            open_paren = expr_end + fetch_var_m.start() + callee.__len__()
            open_paren = cleaned_source.find("(", expr_end + fetch_var_m.start())
            if open_paren != -1:
                close_paren = _find_matching_delimiter(
                    cleaned_source, open_paren, "(", ")"
                )
                if close_paren != -1:
                    args = _split_top_level(
                        cleaned_source[open_paren + 1 : close_paren], ","
                    )
                    if len(args) >= 2:
                        nearby = cleaned_source[expr_start : close_paren + 1]
                        return _extract_method_from_options(
                            args[1],
                            nearby,
                            ternary_branch=ternary_branch,
                            ternary_cond=ternary_cond,
                        )
        return "GET"

    return "GET"


def extract_ui_route_calls(js_source: str, file_rel: str) -> list[UiRouteCall]:
    """Extract all `API_BASE` URL call sites from a JavaScript file."""
    cleaned = _strip_js_comments_preserve_lines(js_source)
    calls: list[UiRouteCall] = []

    # 1. Template literals containing `${API_BASE}`
    tpl_re = re.compile(r"`([^`\n]*\$\{API_BASE\}[^`\n]*)`")
    for m in tpl_re.finditer(cleaned):
        raw_tpl = m.group(1)
        line_no = cleaned.count("\n", 0, m.start()) + 1
        after_base = raw_tpl.split("${API_BASE}", 1)[1]
        preceding = cleaned[max(0, m.start() - 600) : m.start()]
        norm_path = _normalize_template_path(after_base, preceding)
        method = _infer_method_for_call_site(cleaned, m.start(), m.end())
        calls.append(
            UiRouteCall(
                file_rel=file_rel,
                line_number=line_no,
                raw_expr=raw_tpl,
                method=method,
                normalized_path=norm_path,
                is_dynamic_expr=norm_path is None,
            )
        )

    # 2. String concatenations `API_BASE + "..."` or `API_BASE + '...'`
    concat_re = re.compile(r"""\bAPI_BASE\s*\+\s*(["'])([^"']+)\1""")
    for m in concat_re.finditer(cleaned):
        line_no = cleaned.count("\n", 0, m.start()) + 1
        suffix = m.group(2)
        norm_path = _normalize_template_path(suffix)
        method = _infer_method_for_call_site(cleaned, m.start(), m.end())
        calls.append(
            UiRouteCall(
                file_rel=file_rel,
                line_number=line_no,
                raw_expr=m.group(0),
                method=method,
                normalized_path=norm_path,
                is_dynamic_expr=norm_path is None,
            )
        )

    calls.sort(key=lambda c: (c.line_number, c.raw_expr))
    return calls


def _iter_ui_js_files(ui_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(ui_dir.rglob("*.js")):
        rel_parts = path.relative_to(ui_dir).parts
        if any(part in _EXCLUDED_UI_SUBDIRS for part in rel_parts):
            continue
        files.append(path)
    return files


def _is_api_route_pattern(pattern: str) -> bool:
    return "/api/" in pattern


def _is_typed_route(spec: Any) -> bool:
    return bool(
        getattr(spec, "request_schema", None) is not None
        or getattr(spec, "query_schema", None) is not None
        or getattr(spec, "response_schema", None) is not None
    )


def load_legacy_untyped_routes(
    baseline_path: Path = DEFAULT_SCHEMA_BASELINE_PATH,
) -> set[tuple[str, str]]:
    """Load the tracked legacy untyped API route set ``{(method, pattern), ...}``."""
    data = json.loads(baseline_path.read_text(encoding="utf-8"))
    raw_entries = data.get("legacy_untyped_routes", [])
    return {(str(item[0]).upper(), str(item[1])) for item in raw_entries}


def build_schema_baseline_payload(
    router: RouteRegistry = BRIDGE_ROUTER,
) -> dict[str, Any]:
    """Build deterministic JSON payload for bridge_route_schema_baseline.json."""
    api_routes = [r for r in router.list_routes() if _is_api_route_pattern(r.pattern)]
    by_ns: dict[str, dict[str, int]] = {}
    legacy_untyped: list[list[str]] = []
    typed_count = 0
    for spec in sorted(api_routes, key=lambda r: (r.namespace, r.method, r.pattern)):
        ns_entry = by_ns.setdefault(spec.namespace, {"typed": 0, "total": 0})
        ns_entry["total"] += 1
        if _is_typed_route(spec):
            ns_entry["typed"] += 1
            typed_count += 1
        else:
            legacy_untyped.append([spec.method, spec.pattern, spec.namespace])
    return {
        "schema_version": 1,
        "summary": {
            "total_api_routes": len(api_routes),
            "typed_api_routes": typed_count,
            "untyped_api_routes": len(legacy_untyped),
        },
        "namespaces": dict(sorted(by_ns.items())),
        "legacy_untyped_routes": legacy_untyped,
    }


def validate_route_schemas(
    router: RouteRegistry = BRIDGE_ROUTER,
    *,
    legacy_untyped_routes: set[tuple[str, str]] | None = None,
    baseline_path: Path = DEFAULT_SCHEMA_BASELINE_PATH,
) -> tuple[list[str], dict[str, Any]]:
    """Enforce the route schema ratchet: block new untyped /api/* routes and stale legacy entries."""
    errors: list[str] = []
    if legacy_untyped_routes is None:
        if not baseline_path.is_file():
            return [f"Missing route schema baseline file: {baseline_path}"], {}
        legacy_set = load_legacy_untyped_routes(baseline_path)
    else:
        legacy_set = set(legacy_untyped_routes)

    api_routes = [r for r in router.list_routes() if _is_api_route_pattern(r.pattern)]
    by_ns: dict[str, dict[str, int]] = {}
    observed_untyped: set[tuple[str, str]] = set()
    typed_count = 0

    for spec in api_routes:
        ns_entry = by_ns.setdefault(spec.namespace, {"typed": 0, "total": 0})
        ns_entry["total"] += 1
        if _is_typed_route(spec):
            ns_entry["typed"] += 1
            typed_count += 1
            continue
        key = (spec.method, spec.pattern)
        observed_untyped.add(key)
        if key not in legacy_set:
            errors.append(
                f"Untyped new API route {spec.method} {spec.pattern} "
                f"(namespace={spec.namespace}) lacks request_schema, query_schema, "
                "or response_schema."
            )

    stale_legacy = sorted(legacy_set - observed_untyped)
    for method, pattern in stale_legacy:
        errors.append(
            f"Stale legacy untyped route baseline entry {method} {pattern}: "
            "route is now typed or removed; update bridge_route_schema_baseline.json."
        )

    schema_stats: dict[str, Any] = {
        "total_api_routes": len(api_routes),
        "typed_api_routes": typed_count,
        "untyped_api_routes": len(observed_untyped),
        "schema_coverage_by_namespace": dict(sorted(by_ns.items())),
    }
    return errors, schema_stats


def validate_bridge_routes(
    ui_dir: Path = DEFAULT_UI_DIR,
    router: RouteRegistry = BRIDGE_ROUTER,
    allowed_dynamic_expressions: dict[tuple[str, str], str] | None = None,
    *,
    check_schema_ratchet: bool | None = None,
    legacy_untyped_routes: set[tuple[str, str]] | None = None,
    baseline_path: Path = DEFAULT_SCHEMA_BASELINE_PATH,
) -> tuple[list[str], dict[str, Any]]:
    """Validate all `API_BASE` call sites in `ui_dir` against `router` and enforce schema ratchet.

    Returns `(errors, stats)`.
    """
    errors: list[str] = []
    allowlist = (
        ALLOWED_DYNAMIC_URL_EXPRESSIONS
        if allowed_dynamic_expressions is None
        else allowed_dynamic_expressions
    )

    if not ui_dir.is_dir():
        return [f"Missing desktop UI directory: {ui_dir}"], {}

    js_files = _iter_ui_js_files(ui_dir)
    if not js_files:
        return [f"No JavaScript files found under {ui_dir}"], {}

    all_calls: list[UiRouteCall] = []
    files_with_calls: set[str] = set()
    used_allowlist_keys: set[tuple[str, str]] = set()
    allowlisted_count = 0

    for js_path in js_files:
        rel = js_path.relative_to(ui_dir).as_posix()
        source = js_path.read_text(encoding="utf-8")
        calls = extract_ui_route_calls(source, rel)
        if calls:
            files_with_calls.add(rel)
            all_calls.extend(calls)

    for call in all_calls:
        if call.is_dynamic_expr or call.normalized_path is None:
            key = (call.file_rel, call.raw_expr)
            if key in allowlist:
                used_allowlist_keys.add(key)
                allowlisted_count += 1
                continue
            errors.append(
                f"{call.file_rel}:{call.line_number} uses unallowlisted dynamic API_BASE "
                f"expression `{call.raw_expr}` (method={call.method})"
            )
            continue

        matched = router.match(call.method, call.normalized_path)
        if matched is None:
            other_methods = [
                m
                for m in HTTP_METHODS
                if m != call.method
                and router.match(m, call.normalized_path) is not None
            ]
            if other_methods:
                errors.append(
                    f"{call.file_rel}:{call.line_number} calls {call.method} "
                    f"{call.normalized_path} which is not registered in BRIDGE_ROUTER "
                    f"(registered method(s) for path: {', '.join(other_methods)})"
                )
            else:
                errors.append(
                    f"{call.file_rel}:{call.line_number} calls {call.method} "
                    f"{call.normalized_path} which is not registered in BRIDGE_ROUTER"
                )

    for key in sorted(allowlist):
        if key not in used_allowlist_keys:
            errors.append(
                f"Stale ALLOWED_DYNAMIC_URL_EXPRESSIONS entry for {key[0]}: `{key[1]}` "
                "was not observed in desktop/ui/"
            )

    run_ratchet = (
        (router is BRIDGE_ROUTER)
        if check_schema_ratchet is None
        else check_schema_ratchet
    )
    schema_stats: dict[str, Any] = {}
    if run_ratchet:
        schema_errors, schema_stats = validate_route_schemas(
            router=router,
            legacy_untyped_routes=legacy_untyped_routes,
            baseline_path=baseline_path,
        )
        errors.extend(schema_errors)

    stats: dict[str, Any] = {
        "call_sites": len(all_calls),
        "files_with_calls": len(files_with_calls),
        "allowlisted_dynamic": allowlisted_count,
        "registered_routes": len(router.list_routes()),
        **schema_stats,
    }
    return errors, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate static desktop/ui API_BASE calls and route schemas against BRIDGE_ROUTER."
    )
    parser.add_argument("--ui-dir", type=Path, default=DEFAULT_UI_DIR)
    parser.add_argument(
        "--schema-baseline", type=Path, default=DEFAULT_SCHEMA_BASELINE_PATH
    )
    parser.add_argument(
        "--update-schema-baseline",
        action="store_true",
        help="Regenerate bridge_route_schema_baseline.json from current BRIDGE_ROUTER.",
    )
    args = parser.parse_args(argv)

    if args.update_schema_baseline:
        payload = build_schema_baseline_payload(BRIDGE_ROUTER)
        args.schema_baseline.write_text(
            json.dumps(payload, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
        print(
            f"Updated {args.schema_baseline} "
            f"({payload['summary']['typed_api_routes']}/{payload['summary']['total_api_routes']} API routes typed)."
        )
        return 0

    errors, stats = validate_bridge_routes(
        ui_dir=args.ui_dir,
        check_schema_ratchet=True,
        baseline_path=args.schema_baseline,
    )
    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        print(
            f"Bridge HTTP route validation FAILED with {len(errors)} error(s).",
            file=sys.stderr,
        )
        return 1

    print(
        "Bridge HTTP route validation passed "
        f"({stats['call_sites']} call site(s) across {stats['files_with_calls']} file(s), "
        f"{stats['allowlisted_dynamic']} allowlisted dynamic expression(s), "
        f"{stats['registered_routes']} registered BRIDGE_ROUTER route(s), "
        f"{stats.get('typed_api_routes', 0)}/{stats.get('total_api_routes', 0)} API route(s) typed)."
    )
    ns_cov = stats.get("schema_coverage_by_namespace") or {}
    if ns_cov:
        cov_summary = ", ".join(
            f"{ns}={info['typed']}/{info['total']}"
            for ns, info in sorted(ns_cov.items())
        )
        print(f"Schema coverage by namespace: {cov_summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
