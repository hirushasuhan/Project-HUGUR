"""Leaf verification contracts for ``research.verify_loop`` and ``research.pai_core_bridge``.

Extracted to break the circular dependency between ``pai_core_bridge`` and ``verify_loop``.
"""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
import math
import re
from typing import Any

from research.value_codec import (
    MAX_COLLECTION_LENGTH,
    MAX_INT64,
    MAX_ITEM_COUNT,
    MAX_RECURSION_DEPTH,
    MIN_INT64,
)

MAX_VERDICT_STREAM_BYTES = 1_048_576
MAX_VERDICT_FRAME_BYTES = 262_144
MAX_VERDICT_COUNT_VALUE = 1_000_000
MAX_EXTRACTED_STATEMENTS = 50


_FORBIDDEN_EXAMPLE_NAMES: set[str] = {
    "open",
    "eval",
    "exec",
    "compile",
    "__import__",
    "system",
    "popen",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "input",
    "breakpoint",
    "print",
    "int",
    "float",
    "str",
    "bytes",
    "bool",
    "list",
    "tuple",
    "set",
    "dict",
    "frozenset",
    "type",
    "object",
    "super",
    "os",
    "sys",
    "subprocess",
    "shutil",
    "pathlib",
    "socket",
    "urllib",
}


def _split_code_and_comment(text: str) -> tuple[str, str]:
    """Splits a line/block into (code_part, comment_part), respecting string quotes."""
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_quote:
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ("'", '"'):
                in_quote = ch
            elif ch == "#":
                return text[:idx].strip(), text[idx + 1 :].strip()
    return text.strip(), ""


def _is_valid_example_identifier(s: str) -> bool:
    if not isinstance(s, str) or not s or not s.isidentifier():
        return False
    for ch in s:
        cp = ord(ch)
        if (
            ("a" <= ch <= "z")
            or ("A" <= ch <= "Z")
            or ("0" <= ch <= "9")
            or ch == "_"
            or (0x0D80 <= cp <= 0x0DFF)
            or cp == 0x200C
            or cp == 0x200D
        ):
            continue
        return False
    return True


def _is_safe_literal(
    node: ast.AST,
    allowed_vars: set[str] | None = None,
    allow_inexact_floats: bool = True,
    depth: int = 0,
) -> bool:
    """

    Returns True only if `node` is a safe literal (int, float, str, bytes, bool, None),

    `float('inf')`/`float('-inf')`, a literal container (list, tuple, set, dict) of safe literals,

    or a reference to a previously validated local variable in `allowed_vars`.

    Strictly rejects Ellipsis (...), arbitrary function/method calls, attributes, subscripts, etc.

    """

    if depth > MAX_RECURSION_DEPTH:
        return False

    if isinstance(node, ast.Constant):
        if node.value is Ellipsis:
            return False

        if isinstance(node.value, int) and not isinstance(node.value, bool):
            if node.value < MIN_INT64 or node.value > MAX_INT64:
                return False

        if isinstance(node.value, float) and not isinstance(node.value, bool):
            if not math.isfinite(node.value):
                return False

            if not allow_inexact_floats and round(node.value, 2) != node.value:
                return False

        if isinstance(node.value, str):
            if "\0" in node.value or any(
                0xD800 <= ord(c) <= 0xDFFF for c in node.value
            ):
                return False

        if isinstance(node.value, bytes) and b"\0" in node.value:
            return False

        return isinstance(node.value, (int, float, str, bytes, bool, type(None)))

    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        if (
            isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, (int, float))
            and not isinstance(node.operand.value, bool)
        ):
            op_val = node.operand.value

            if isinstance(op_val, int):
                signed_val = -op_val if isinstance(node.op, ast.USub) else op_val

                if signed_val < MIN_INT64 or signed_val > MAX_INT64:
                    return False

            elif isinstance(op_val, float):
                if not math.isfinite(op_val):
                    return False

                if not allow_inexact_floats and round(op_val, 2) != op_val:
                    return False

            return True

        return False

    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "float"
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value in ("inf", "-inf", "+inf")
    ):
        return True

    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        if len(node.elts) > MAX_COLLECTION_LENGTH:
            return False

        return all(
            _is_safe_literal(elt, allowed_vars, allow_inexact_floats, depth + 1)
            for elt in node.elts
        )

    if isinstance(node, ast.Dict):
        if len(node.keys) > MAX_COLLECTION_LENGTH:
            return False

        return all(
            k is not None
            and _is_safe_literal(k, allowed_vars, allow_inexact_floats, depth + 1)
            and _is_safe_literal(v, allowed_vars, allow_inexact_floats, depth + 1)
            for k, v in zip(node.keys, node.values, strict=True)
        )

    if (
        allowed_vars
        and isinstance(node, ast.Name)
        and node.id in allowed_vars
        and _is_valid_example_identifier(node.id)
    ):
        return True

    return False


def _is_safe_numeric_literal(node: ast.AST, allowed_vars: set[str]) -> bool:
    """
    Returns True only if node is a safe numeric literal (int in [MIN_INT64, MAX_INT64] or finite float,
    but NOT bool, and NOT containers, strings, bytes, or None). For variables in allowed_vars,
    returns True only if the identifier is valid.
    """
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return False
        if isinstance(node.value, int):
            return MIN_INT64 <= node.value <= MAX_INT64
        if isinstance(node.value, float):
            return math.isfinite(node.value)
        return False
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        if isinstance(node.operand, ast.Constant) and not isinstance(
            node.operand.value, bool
        ):
            op_val = node.operand.value
            if isinstance(op_val, int):
                signed_val = -op_val if isinstance(node.op, ast.USub) else op_val
                return MIN_INT64 <= signed_val <= MAX_INT64
            if isinstance(op_val, float):
                return math.isfinite(op_val)
    if (
        allowed_vars
        and isinstance(node, ast.Name)
        and node.id in allowed_vars
        and _is_valid_example_identifier(node.id)
    ):
        return True
    return False


def _is_safe_entry_call(
    node: ast.AST, entry_point: str, allowed_vars: set[str]
) -> bool:
    """
    Returns True only if `node` is a direct call `entry_point(...)` where every
    positional and keyword argument is a safe literal, literal container, or allowed variable.
    """
    if (
        not entry_point
        or entry_point.startswith("_")
        or entry_point in _FORBIDDEN_EXAMPLE_NAMES
        or not _is_valid_example_identifier(entry_point)
    ):
        return False
    if not isinstance(node, ast.Call):
        return False
    if (
        not isinstance(node.func, ast.Name)
        or node.func.id != entry_point
        or not _is_valid_example_identifier(node.func.id)
    ):
        return False
    if (
        len(node.args) > MAX_COLLECTION_LENGTH
        or len(node.keywords) > MAX_COLLECTION_LENGTH
    ):
        return False
    for arg in node.args:
        if not _is_safe_literal(arg, allowed_vars, allow_inexact_floats=True):
            return False
    for kw in node.keywords:
        if kw.arg is None or not _is_safe_literal(
            kw.value, allowed_vars, allow_inexact_floats=True
        ):
            return False
    return True


def _infer_entry_point(prompt: str, section: str) -> str | None:
    marker = "Example:" if "Example:" in prompt else "Examples:"
    header = prompt.split(marker, 1)[0] if marker in prompt else prompt
    for pat in (
        r"\bdef\s+`?([^\s()`,]+)`?\s*\(",
        r"`([^\s()`,]+)\s*\(",
        r"\bfunction\s+`?([^\s()`,]+)`?",
    ):
        matches = [
            m
            for m in re.findall(pat, header)
            if _is_valid_example_identifier(m)
            and not m.startswith("_")
            and m not in _FORBIDDEN_EXAMPLE_NAMES
        ]
        if matches:
            return matches[0]

    sec_matches = [
        m
        for m in re.findall(r"^\s*`?([^\s()`,]+)`?\s*\(", section, re.MULTILINE)
        if _is_valid_example_identifier(m)
        and not m.startswith("_")
        and m not in _FORBIDDEN_EXAMPLE_NAMES
    ]
    if sec_matches:
        return sec_matches[0]
    return None


def extract_example_assertions(
    prompt: str,
    entry_point: str | None = None,
) -> list[str]:
    """
    Deterministically extracts canonical example statements and assertions from a task prompt's
    `Example:` or `Examples:` docstring section (H1) using a strict AST allow-list:
    - Variable assignments must bind a simple variable name to a literal or container of literals.
    - Assertions must be direct calls to `entry_point` with literal/container/variable arguments.
    - Expected outputs must be safe literals or literal containers (no Ellipsis `...`, no arbitrary calls).
    - Examples with approximation comments (`# approximately`, `# ~`, etc.) or inexact float
      expectations (>2 decimal places like `0.333`) are skipped; exact scalar float expectations
      are compared with a tolerance (`1e-3`).
    """
    if not isinstance(prompt, str) or not prompt:
        return []
    if len(prompt.encode("utf-8", errors="surrogatepass")) > MAX_VERDICT_STREAM_BYTES:
        return []
    if "Example:" not in prompt and "Examples:" not in prompt:
        return []

    marker = "Example:" if "Example:" in prompt else "Examples:"
    section = prompt.split(marker, 1)[1]

    if not entry_point:
        entry_point = _infer_entry_point(prompt, section)
    if (
        not entry_point
        or entry_point.startswith("_")
        or entry_point in _FORBIDDEN_EXAMPLE_NAMES
        or not _is_valid_example_identifier(entry_point)
    ):
        return []

    lines = section.splitlines()
    example_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if (
            not line.startswith(" ")
            and not line.startswith("\t")
            and example_lines
            and ":" in stripped
        ):
            break
        example_lines.append(stripped)

    blocks: list[str] = []
    current_block: list[str] = []
    for line in example_lines:
        if current_block:
            joined = " ".join(current_block)
            code_part, _ = _split_code_and_comment(joined)
            open_parens = code_part.count("(") - code_part.count(")")
            open_brackets = code_part.count("[") - code_part.count("]")
            open_braces = code_part.count("{") - code_part.count("}")
            if open_parens <= 0 and open_brackets <= 0 and open_braces <= 0:
                blocks.append(joined)
                current_block = [line]
                continue
        current_block.append(line)

    if current_block:
        blocks.append(" ".join(current_block))

    statements: list[str] = []
    allowed_vars: set[str] = set()

    def _try_append(stmt: str) -> bool:
        if len(statements) >= MAX_EXTRACTED_STATEMENTS:
            return False
        try:
            ast.parse(stmt)
            statements.append(stmt)
            return len(statements) < MAX_EXTRACTED_STATEMENTS
        except SyntaxError:
            return True

    for blk in blocks:
        if len(statements) >= MAX_EXTRACTED_STATEMENTS:
            break

        clean_blk, comment_part = _split_code_and_comment(blk)
        if not clean_blk:
            continue
        clean_blk = clean_blk.rstrip()
        while clean_blk.endswith(","):
            clean_blk = clean_blk[:-1].rstrip()
        if not clean_blk:
            continue
        if "\0" in clean_blk or r"\N{" in clean_blk:
            continue
        if any(0xD800 <= ord(c) <= 0xDFFF for c in clean_blk):
            continue
        if re.search(r"\\[uU][dD][89a-fA-F][0-9a-fA-F]{2,6}", clean_blk):
            continue
        if any(ord(c) < 32 and c not in ("\t", "\n", "\r") for c in clean_blk):
            continue

        # Skip lines marked as approximate in comments
        if comment_part and re.search(
            r"\b(approx|approximately|roughly|about|estimate|rounded)\b|~",
            comment_part,
            re.IGNORECASE,
        ):
            continue

        # Pattern 1: Arrow assertion: `expr -> expected`
        if "->" in clean_blk:
            parts = clean_blk.split("->", 1)
            expr = parts[0].strip()
            expected = parts[1].strip()
            try:
                expr_ast = ast.parse(expr, mode="eval").body
                expected_ast = ast.parse(expected, mode="eval").body
                if not _is_safe_entry_call(expr_ast, entry_point, allowed_vars):
                    continue
                if not _is_safe_literal(
                    expected_ast, allowed_vars=None, allow_inexact_floats=False
                ):
                    continue
                is_scalar_float = (
                    isinstance(expected_ast, ast.Constant)
                    and isinstance(expected_ast.value, float)
                    and not isinstance(expected_ast.value, bool)
                ) or (
                    isinstance(expected_ast, ast.UnaryOp)
                    and isinstance(expected_ast.op, (ast.USub, ast.UAdd))
                    and isinstance(expected_ast.operand, ast.Constant)
                    and isinstance(expected_ast.operand.value, float)
                )
                if is_scalar_float:
                    candidate = (
                        f"assert isinstance(({expr}), (int, float)) and not isinstance(({expr}), bool) "
                        f"and abs(({expr}) - ({expected})) <= 1e-3"
                    )
                else:
                    candidate = f"assert {expr} == {expected}"
                if not _try_append(candidate):
                    break
                continue
            except (
                SyntaxError,
                ValueError,
                TypeError,
                OverflowError,
                RecursionError,
                MemoryError,
            ):
                continue

        # Pattern 2: Direct comparison assertion: e.g. `call(...) > 0` or `call(...) == ...`
        if any(op in clean_blk for op in [">", "<", ">=", "<=", "=="]):
            if entry_point in clean_blk:
                try:
                    expr_ast = ast.parse(clean_blk, mode="eval").body
                    if (
                        isinstance(expr_ast, ast.Compare)
                        and len(expr_ast.ops) == 1
                        and len(expr_ast.comparators) == 1
                    ):
                        left_node = expr_ast.left
                        right_node = expr_ast.comparators[0]
                        has_entry_call = _is_safe_entry_call(
                            left_node, entry_point, allowed_vars
                        ) or _is_safe_entry_call(right_node, entry_point, allowed_vars)
                        if not has_entry_call:
                            continue
                        if isinstance(
                            expr_ast.ops[0], (ast.Gt, ast.Lt, ast.GtE, ast.LtE)
                        ):
                            left_is_call = _is_safe_entry_call(
                                left_node, entry_point, allowed_vars
                            )
                            right_is_call = _is_safe_entry_call(
                                right_node, entry_point, allowed_vars
                            )
                            left_ok = left_is_call or _is_safe_numeric_literal(
                                left_node, allowed_vars
                            )
                            right_ok = right_is_call or _is_safe_numeric_literal(
                                right_node, allowed_vars
                            )
                            if not (left_ok and right_ok):
                                continue
                            lhs = ast.get_source_segment(clean_blk, left_node)
                            rhs = ast.get_source_segment(clean_blk, right_node)
                            if lhs and rhs:
                                candidate = (
                                    f"assert isinstance(({lhs}), (int, float)) and not isinstance(({lhs}), bool) "
                                    f"and isinstance(({rhs}), (int, float)) and not isinstance(({rhs}), bool) "
                                    f"and ({clean_blk})"
                                )
                                if not _try_append(candidate):
                                    break
                                continue
                        elif isinstance(expr_ast.ops[0], ast.Eq):
                            left_ok = _is_safe_entry_call(
                                left_node, entry_point, allowed_vars
                            ) or _is_safe_literal(
                                left_node, allowed_vars, allow_inexact_floats=False
                            )
                            right_ok = _is_safe_entry_call(
                                right_node, entry_point, allowed_vars
                            ) or _is_safe_literal(
                                right_node, allowed_vars, allow_inexact_floats=False
                            )
                            if not (left_ok and right_ok):
                                continue
                            candidate = f"assert {clean_blk}"
                            if not _try_append(candidate):
                                break
                            continue
                except (
                    SyntaxError,
                    ValueError,
                    TypeError,
                    OverflowError,
                    RecursionError,
                    MemoryError,
                ):
                    continue

        # Pattern 3: Variable assignment: `var = <safe_literal_or_container>`
        if "=" in clean_blk and not clean_blk.startswith("assert"):
            try:
                parsed_stmt = ast.parse(clean_blk)
                if len(parsed_stmt.body) == 1 and isinstance(
                    parsed_stmt.body[0], ast.Assign
                ):
                    assign_node = parsed_stmt.body[0]
                    if len(assign_node.targets) == 1 and isinstance(
                        assign_node.targets[0], ast.Name
                    ):
                        var_name = assign_node.targets[0].id
                        if (
                            not var_name.startswith("_")
                            and var_name != entry_point
                            and var_name not in _FORBIDDEN_EXAMPLE_NAMES
                            and _is_valid_example_identifier(var_name)
                            and _is_safe_literal(
                                assign_node.value,
                                allowed_vars,
                                allow_inexact_floats=False,
                            )
                        ):
                            allowed_vars.add(var_name)
                            if not _try_append(clean_blk):
                                break
                            continue
            except (
                SyntaxError,
                ValueError,
                TypeError,
                OverflowError,
                RecursionError,
                MemoryError,
            ):
                continue

    if not any(s.startswith("assert ") for s in statements):
        return []
    return statements


def format_authenticated_verdict_frame(
    verdict_payload: dict[str, Any], hmac_key: str
) -> str:
    """
    Signs a verdict payload dictionary using HMAC-SHA256 over canonical sorted-keys JSON
    and wraps it in the single-frame `---PAI_VERDICT_START---` / `---PAI_VERDICT_END---` markers.
    """
    payload_without_mac = {k: v for k, v in verdict_payload.items() if k != "mac"}
    canonical_bytes = json.dumps(payload_without_mac, sort_keys=True).encode("utf-8")
    mac_sig = hmac.new(
        hmac_key.encode("utf-8"), canonical_bytes, hashlib.sha256
    ).hexdigest()
    signed_data = {**payload_without_mac, "mac": mac_sig}
    return (
        "\n---PAI_VERDICT_START---\n"
        + json.dumps(signed_data, sort_keys=True)
        + "\n---PAI_VERDICT_END---\n"
    )


def _reject_verdict_json_constant(const_str: str) -> Any:
    raise ValueError(f"Non-standard JSON constant in verdict payload: {const_str!r}")


def _reject_verdict_json_float(float_str: str) -> Any:
    raise ValueError(f"Float literal not permitted in verdict payload: {float_str!r}")


def _parse_verdict_json_int(int_str: str) -> int:
    if len(int_str) > 32:
        raise ValueError("Integer literal in verdict payload exceeds digit limit")
    val = int(int_str)
    if val < MIN_INT64 or val > MAX_INT64:
        raise ValueError(f"Integer literal in verdict payload out of i64 range: {val}")
    return val


def _reject_duplicate_verdict_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(pairs) > MAX_COLLECTION_LENGTH:
        raise ValueError("Verdict JSON object exceeds maximum collection length")
    res: dict[str, Any] = {}
    for k, v in pairs:
        k.encode("utf-8")
        if k in res:
            raise ValueError(f"Duplicate key in verdict JSON object: {k!r}")
        res[k] = v
    return res


def _validate_verdict_json_structure(root: Any) -> None:
    if type(root) is not dict:
        raise ValueError("Verdict payload must be a JSON object")
    stack: list[tuple[Any, int]] = [(root, 0)]
    node_count = 0
    while stack:
        node, depth = stack.pop()
        node_count += 1
        if node_count > MAX_ITEM_COUNT:
            raise ValueError("Verdict JSON exceeds maximum item count")
        if depth > MAX_RECURSION_DEPTH:
            raise ValueError("Verdict JSON exceeds maximum recursion depth")
        t = type(node)
        if t is dict:
            if len(node) > MAX_COLLECTION_LENGTH:
                raise ValueError(
                    "Verdict JSON object exceeds maximum collection length"
                )
            for k, v in node.items():
                if type(k) is not str:
                    raise ValueError("Verdict JSON object keys must be strings")
                k.encode("utf-8")
                node_count += 1
                if node_count > MAX_ITEM_COUNT:
                    raise ValueError("Verdict JSON exceeds maximum item count")
                stack.append((v, depth + 1))
        elif t is list:
            if len(node) > MAX_COLLECTION_LENGTH:
                raise ValueError("Verdict JSON array exceeds maximum collection length")
            for elt in node:
                stack.append((elt, depth + 1))
        elif t is str:
            node.encode("utf-8")
        elif t in (bool, type(None)):
            pass
        elif t is int:
            if node < MIN_INT64 or node > MAX_INT64:
                raise ValueError("Verdict JSON integer out of i64 bounds")
        else:
            raise ValueError(f"Unsupported value type in verdict JSON: {t.__name__}")

    for count_key in ("discovered", "executed", "passed", "failed", "errors"):
        if count_key in root:
            cval = root[count_key]
            if type(cval) is not int or cval < 0 or cval > MAX_VERDICT_COUNT_VALUE:
                raise ValueError(f"Invalid verdict count field {count_key!r}: {cval!r}")

    if "status" in root and type(root["status"]) is not str:
        raise ValueError("Verdict 'status' field must be a string")
    if "mac" in root and type(root["mac"]) is not str:
        raise ValueError("Verdict 'mac' field must be a string")
    if (
        "session_nonce" in root
        and root["session_nonce"] is not None
        and type(root["session_nonce"]) is not str
    ):
        raise ValueError("Verdict 'session_nonce' field must be a string or null")
    if (
        "test_hash" in root
        and root["test_hash"] is not None
        and type(root["test_hash"]) is not str
    ):
        raise ValueError("Verdict 'test_hash' field must be a string or null")
    if "executed_test_ids" in root:
        ids = root["executed_test_ids"]
        if type(ids) is not list or any(type(x) is not str for x in ids):
            raise ValueError("Verdict 'executed_test_ids' must be a list of strings")
    if "failures" in root:
        fl = root["failures"]
        if type(fl) is not list or any(type(item) is not dict for item in fl):
            raise ValueError("Verdict 'failures' must be a list of objects")
        for item in fl:
            if (
                "type" in item
                and item["type"] is not None
                and type(item["type"]) is not str
            ):
                raise ValueError("Failure entry 'type' must be a string or null")


def verify_verdict_frame(
    comb_out: str,
    parent_nonce: str,
    parent_hmac_key: str,
    expected_test_ids: tuple[str, ...] = (),
    exit_code: int = 0,
    res_status: str = "ok",
    expected_test_hash: str | None = None,
) -> dict[str, Any]:
    """
    Verifies a driver stdout stream containing an authenticated verdict frame (ADR-011 H2/H3):
    1. Enforces stream size <= MAX_VERDICT_STREAM_BYTES (1 MiB) and strictly 1
       `---PAI_VERDICT_START---` and 1 `---PAI_VERDICT_END---` marker in valid order.
    2. Parses the JSON verdict payload with strict bounds (no duplicate keys, no floats/NaN,
       depth <= 32, collection length <= 1000, item count <= 50000) and validates field types.
    3. Verifies the HMAC-SHA256 signature (`mac`) over canonical sorted-keys JSON in constant time.
    4. Verifies `session_nonce == parent_nonce`.
    5. Verifies `test_hash == expected_test_hash` (when `expected_test_hash` is provided) or `status == 'mutation_error'`.
    6. Verifies `executed_test_ids` matches `expected_test_ids` (when non-empty).
    Returns a canonical verification dictionary suitable for golden-vector conformance checks.
    """
    if (
        not isinstance(comb_out, str)
        or len(comb_out.encode("utf-8", errors="surrogatepass"))
        > MAX_VERDICT_STREAM_BYTES
    ):
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "VerdictParseError",
            "discovered": 0,
            "executed": 0,
            "failed": 0,
            "errors": 1,
        }

    start_marker = "---PAI_VERDICT_START---"
    end_marker = "---PAI_VERDICT_END---"
    start_count = comb_out.count(start_marker)
    end_count = comb_out.count(end_marker)

    if start_count > 1 or end_count > 1:
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "MultipleVerdictFramesError",
            "discovered": 0,
            "executed": 0,
            "failed": 0,
            "errors": 1,
        }

    if start_count != 1 or end_count != 1:
        status_val = "timeout" if res_status == "timeout" else "ERROR"
        return {
            "passed": False,
            "status": status_val,
            "error_type": "DriverPreemptedError",
            "discovered": 0,
            "executed": 0,
            "failed": 0,
            "errors": 1,
        }

    try:
        start_idx = comb_out.find(start_marker)
        end_idx = comb_out.find(end_marker)
        payload_start = start_idx + len(start_marker)
        if end_idx < payload_start:
            raise ValueError("End marker precedes start marker")
        payload = comb_out[payload_start:end_idx].strip()
        if len(payload.encode("utf-8")) > MAX_VERDICT_FRAME_BYTES:
            raise ValueError("Verdict payload exceeds maximum frame byte limit")
        verdict_data = json.loads(
            payload,
            object_pairs_hook=_reject_duplicate_verdict_json_keys,
            parse_constant=_reject_verdict_json_constant,
            parse_float=_reject_verdict_json_float,
            parse_int=_parse_verdict_json_int,
        )
        _validate_verdict_json_structure(verdict_data)
    except Exception:
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "VerdictParseError",
            "discovered": 0,
            "executed": 0,
            "failed": 0,
            "errors": 1,
        }

    received_mac = verdict_data.get("mac", "")
    payload_without_mac = {k: v for k, v in verdict_data.items() if k != "mac"}
    canonical_bytes = json.dumps(payload_without_mac, sort_keys=True).encode("utf-8")
    expected_mac = hmac.new(
        parent_hmac_key.encode("utf-8"), canonical_bytes, hashlib.sha256
    ).hexdigest()
    mac_valid = bool(
        isinstance(received_mac, str)
        and received_mac
        and received_mac.isascii()
        and hmac.compare_digest(
            received_mac.encode("ascii"), expected_mac.encode("ascii")
        )
    )

    discovered = int(verdict_data.get("discovered", 0))
    executed = int(verdict_data.get("executed", 0))
    failed_c = int(verdict_data.get("failed", 0))
    errors_c = int(verdict_data.get("errors", 0))
    status_val = verdict_data.get("status", "ERROR" if exit_code != 0 else "PASS")

    if status_val == "mutation_error":
        return {
            "passed": False,
            "status": "mutation_error",
            "error_type": "TestMutationError",
            "discovered": discovered,
            "executed": executed,
            "failed": failed_c,
            "errors": max(1, errors_c),
        }

    if not mac_valid:
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "InvalidHmacSignatureError",
            "discovered": discovered,
            "executed": executed,
            "failed": failed_c,
            "errors": max(1, errors_c),
        }

    session_nonce = verdict_data.get("session_nonce")
    if session_nonce != parent_nonce:
        return {
            "passed": False,
            "status": "INTEGRITY_VIOLATION",
            "error_type": "InvalidNonceError",
            "discovered": discovered,
            "executed": executed,
            "failed": failed_c,
            "errors": max(1, errors_c),
        }

    if (
        expected_test_hash is not None
        and verdict_data.get("test_hash") != expected_test_hash
    ):
        return {
            "passed": False,
            "status": "mutation_error",
            "error_type": "TestMutationError",
            "discovered": discovered,
            "executed": executed,
            "failed": failed_c,
            "errors": max(1, errors_c),
        }

    executed_ids = verdict_data.get("executed_test_ids", [])
    error_type: str | None = None

    if expected_test_ids and set(executed_ids) != set(expected_test_ids):
        status_val = "ERROR"
        errors_c = max(1, errors_c)
        error_type = "TestIdMismatchError"

    if res_status == "timeout":
        return {
            "passed": False,
            "status": "timeout",
            "error_type": error_type or "TimeoutError",
            "discovered": discovered,
            "executed": executed,
            "failed": failed_c,
            "errors": errors_c + 1,
        }

    is_pass = (
        status_val == "PASS"
        and exit_code == 0
        and failed_c == 0
        and errors_c == 0
        and executed > 0
        and executed == discovered
        and session_nonce == parent_nonce
        and mac_valid
        and (
            expected_test_hash is None
            or verdict_data.get("test_hash") == expected_test_hash
        )
        and (not expected_test_ids or set(executed_ids) == set(expected_test_ids))
    )
    if not is_pass and error_type is None:
        failures_l = verdict_data.get("failures", [])
        if (
            failures_l
            and isinstance(failures_l, list)
            and isinstance(failures_l[0], dict)
        ):
            error_type = failures_l[0].get("type")

    return {
        "passed": is_pass,
        "status": status_val,
        "error_type": error_type,
        "discovered": discovered,
        "executed": executed,
        "failed": failed_c,
        "errors": errors_c,
    }
