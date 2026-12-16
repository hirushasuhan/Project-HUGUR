"""Trajectory Evaluators, Deterministic Check Sandbox & Paired Run Comparator.

Adapted from `overmind-core/overmind` (`overbae/innermind/{trajectory,evals,comparison}.py`):
- Trajectory Evaluators: `OutcomeEvaluator`, `WeakestStepEvaluator`, `EfficiencyEvaluator`, `ReferenceEvaluator`.
- Deterministic Catalog Checks + AST-sandboxed `evaluate(span)` runner (T51 fail-closed).
- Paired `compare_eval_runs()` with `EPSILON = 0.005` separating `UNMEASURED` from `0.0`.
"""

from __future__ import annotations

import ast
import json
import math
import re
from statistics import mean
from typing import Any, Dict, List, Optional, Sequence, Tuple

EPSILON = 0.005
FAIL_BELOW = 0.5

IMPROVED = "improved"
REGRESSED = "regressed"
UNCHANGED = "unchanged"
ADDED = "added"
REMOVED = "removed"
UNMEASURED = "unmeasured"

STATUS_ORDER = {
    REGRESSED: 0,
    REMOVED: 1,
    ADDED: 2,
    IMPROVED: 3,
    UNCHANGED: 4,
    UNMEASURED: 5,
}

_FORBIDDEN_CALLS = frozenset(
    {
        "__import__",
        "eval",
        "exec",
        "compile",
        "open",
        "input",
        "breakpoint",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
    }
)


def is_in_order(expected: Sequence[str], actual: Sequence[str]) -> bool:
    it = iter(actual)
    return all(item in it for item in expected)


def _metric(
    expectation: str,
    *,
    score: Optional[float] = None,
    verdict: str = "",
    reason: str = "",
    error: str = "",
) -> Dict[str, Any]:
    out: Dict[str, Any] = {"expectation": expectation, "score": score}
    if verdict:
        out["verdict"] = verdict
    if reason:
        out["reason"] = reason
    if error:
        out["error"] = error
    return out


def evaluate_outcome(spans: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    expectation = "The agent achieves the intent."
    scores = [
        float(sp["eval_attributes"]["score"])
        for sp in spans
        if sp.get("span_type") in ("entry_point", "workflow", "llm_call")
        and isinstance((sp.get("eval_attributes") or {}).get("score"), (int, float))
    ]
    if not scores:
        return _metric(expectation, error="no answering span has a score")
    val = round(sum(scores) / len(scores), 4)
    return _metric(expectation, score=val, verdict="yes" if val >= FAIL_BELOW else "no")


def evaluate_weakest_step(spans: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    expectation = "Every step meets its expectations."
    steps = [
        sp
        for sp in spans
        if sp.get("parent_span_id") is not None
        and isinstance((sp.get("eval_attributes") or {}).get("score"), (int, float))
    ]
    if not steps:
        return None
    weakest = min(steps, key=lambda s: float(s["eval_attributes"]["score"]))
    w_score = float(weakest["eval_attributes"]["score"])
    return _metric(
        expectation,
        score=w_score,
        reason=f"weakest step: {weakest.get('name', 'step')}",
    )


def evaluate_efficiency(spans: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    expectation = "The agent makes no redundant calls and recovers from every error."
    if not spans:
        return _metric(expectation, error="empty trace")

    seen_ok: Dict[Tuple[str, str], int] = {}
    redundant = 0
    unrecovered = 0
    llm_durations: List[float] = []
    tokens_list: List[int] = []
    cost_list: List[float] = []

    for i, sp in enumerate(spans):
        stype = sp.get("span_type")
        status = sp.get("status", "ok")
        if stype in ("tool", "retrieval", "desktop_action") and status == "ok":
            key = (
                str(sp.get("tool_name") or ""),
                json.dumps(sp.get("tool_args") or {}, sort_keys=True, default=str),
            )
            seen_ok[key] = seen_ok.get(key, 0) + 1
            if seen_ok[key] > 1:
                redundant += 1
        if status == "error":
            recovered = any(
                later.get("parent_span_id") == sp.get("parent_span_id")
                and later.get("name") == sp.get("name")
                and later.get("status") == "ok"
                for later in spans[i + 1 :]
            )
            if not recovered:
                unrecovered += 1
        if stype == "llm_call":
            if isinstance(sp.get("duration_s"), (int, float)):
                llm_durations.append(float(sp["duration_s"]))
            inp = sp.get("input_tokens")
            out = sp.get("output_tokens")
            if isinstance(inp, int) or isinstance(out, int):
                tokens_list.append((inp or 0) + (out or 0))
            if isinstance(sp.get("cost_usd"), (int, float)):
                cost_list.append(float(sp["cost_usd"]))

    parts = [f"{redundant} redundant calls", f"{unrecovered} unrecovered errors"]
    if tokens_list:
        parts.append(f"{sum(tokens_list)} tokens")
    if cost_list:
        parts.append(f"${sum(cost_list):.4f}")
    if llm_durations:
        parts.append(f"{sum(llm_durations):.2f}s in LLM calls")

    score = round(max(0.0, 1.0 - (redundant + unrecovered) / max(1, len(spans))), 4)
    return _metric(expectation, score=score, reason=", ".join(parts))


def evaluate_reference(
    spans: Sequence[Dict[str, Any]], expected_tools: Optional[Sequence[str]] = None
) -> Optional[Dict[str, Any]]:
    expectation = "The agent calls the reference tools in order."
    ref = list(expected_tools or [])
    if not ref and spans:
        ref = list((spans[0].get("reference_trajectory") or []))
    if not ref:
        return None
    actual = [
        str(sp.get("tool_name") or "")
        for sp in spans
        if sp.get("span_type") in ("tool", "retrieval", "desktop_action")
        and sp.get("tool_name")
    ]
    recall = sum(1 for item in ref if item in actual) / len(ref)
    precision = (
        (sum(1 for item in actual if item in ref) / len(actual)) if actual else 0.0
    )
    score = round((recall + precision) / 2.0, 4)
    verdict = "in order" if is_in_order(ref, actual) else "out of order"
    return _metric(
        expectation,
        score=score,
        verdict=verdict,
        reason=f"{recall:.0%} recall, {precision:.0%} precision",
    )


def _validate_eval_script_ast(source: str) -> None:
    """Fails closed (T51) if custom `evaluate(span)` source uses imports or dunder/forbidden escapes."""
    tree = ast.parse(source, mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise PermissionError(
                "Imports are prohibited in deterministic eval sandbox (T51)."
            )
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise PermissionError(
                f"Dunder/private attribute '{node.attr}' prohibited in eval sandbox (T51)."
            )
        if isinstance(node, ast.Name) and node.id in _FORBIDDEN_CALLS:
            raise PermissionError(
                f"Forbidden builtin '{node.id}' in eval sandbox (T51)."
            )


def run_sandboxed_eval_script(source: str, span: Dict[str, Any]) -> Dict[str, Any]:
    """Runs custom `evaluate(span)` Python snippet under strict AST isolation (no imports, json/re/math only)."""
    _validate_eval_script_ast(source)
    safe_builtins = {
        "len": len,
        "min": min,
        "max": max,
        "sum": sum,
        "abs": abs,
        "round": round,
        "all": all,
        "any": any,
        "bool": bool,
        "int": int,
        "float": float,
        "str": str,
        "list": list,
        "dict": dict,
        "set": set,
        "tuple": tuple,
        "sorted": sorted,
        "enumerate": enumerate,
        "isinstance": isinstance,
        "None": None,
        "True": True,
        "False": False,
    }
    ns: Dict[str, Any] = {
        "__builtins__": safe_builtins,
        "json": json,
        "re": re,
        "math": math,
    }
    exec(compile(source, "<eval_sandbox>", "exec"), ns, ns)  # noqa: S102 — AST validated immediately above
    fn = ns.get("evaluate")
    if not callable(fn):
        return {
            "outcome": "error",
            "score": None,
            "explanation": "Script must define evaluate(span).",
        }
    frozen_span = json.loads(json.dumps(span, default=str))
    res = fn(frozen_span)
    if res is None:
        return {"outcome": "abstained", "score": None, "explanation": "abstained"}
    if isinstance(res, bool):
        return {"outcome": "scored", "score": 1.0 if res else 0.0, "explanation": ""}
    if isinstance(res, (int, float)):
        return {
            "outcome": "scored",
            "score": max(0.0, min(1.0, float(res))),
            "explanation": "",
        }
    if isinstance(res, tuple) and len(res) == 2:
        sc, exp = res
        if sc is None:
            return {
                "outcome": "abstained",
                "score": None,
                "explanation": str(exp or ""),
            }
        return {
            "outcome": "scored",
            "score": max(0.0, min(1.0, float(sc))),
            "explanation": str(exp or ""),
        }
    return {
        "outcome": "error",
        "score": None,
        "explanation": "Unsupported evaluate(span) return value.",
    }


def classify_delta(
    baseline: Optional[float], candidate: Optional[float]
) -> Tuple[Optional[float], str]:
    if candidate is not None and baseline is None:
        return None, ADDED
    if candidate is None and baseline is not None:
        return None, REMOVED
    if candidate is None and baseline is None:
        return None, UNMEASURED
    delta = candidate - baseline  # type: ignore[operator]
    if delta > EPSILON:
        return round(delta, 4), IMPROVED
    if delta < -EPSILON:
        return round(delta, 4), REGRESSED
    return round(delta, 4), UNCHANGED


def compare_eval_runs(
    baseline_rows: Dict[str, Dict[str, Any]],
    candidate_rows: Dict[str, Dict[str, Any]],
    *,
    baseline_label: str = "baseline",
    candidate_label: str = "candidate",
) -> Dict[str, Any]:
    """Paired row-by-row comparator (`EPSILON = 0.005`), ignoring unpaired/unscored rows."""
    paired = sorted(set(baseline_rows) & set(candidate_rows))
    scored_pairs = [
        k
        for k in paired
        if isinstance(baseline_rows[k].get("score"), (int, float))
        and isinstance(candidate_rows[k].get("score"), (int, float))
    ]
    overall_base = [float(baseline_rows[k]["score"]) for k in scored_pairs]
    overall_cand = [float(candidate_rows[k]["score"]) for k in scored_pairs]

    wins = losses = ties = 0
    for k in scored_pairs:
        b = float(baseline_rows[k]["score"])
        c = float(candidate_rows[k]["score"])
        if c - b > EPSILON:
            wins += 1
        elif b - c > EPSILON:
            losses += 1
        else:
            ties += 1

    metric_names = {
        m
        for k in paired
        for m in (
            *(baseline_rows[k].get("metrics") or {}).keys(),
            *(candidate_rows[k].get("metrics") or {}).keys(),
        )
    }
    metric_diffs: List[Dict[str, Any]] = []
    for name in sorted(metric_names):
        b_vals: List[float] = []
        c_vals: List[float] = []
        for k in paired:
            bv = ((baseline_rows[k].get("metrics") or {}).get(name) or {}).get("score")
            cv = ((candidate_rows[k].get("metrics") or {}).get(name) or {}).get("score")
            if isinstance(bv, (int, float)) and isinstance(cv, (int, float)):
                b_vals.append(float(bv))
                c_vals.append(float(cv))
        b_mean = round(mean(b_vals), 4) if b_vals else None
        c_mean = round(mean(c_vals), 4) if c_vals else None
        d, st = classify_delta(b_mean, c_mean)
        metric_diffs.append(
            {
                "name": name,
                "baseline": b_mean,
                "candidate": c_mean,
                "delta": d,
                "status": st,
            }
        )
    metric_diffs.sort(
        key=lambda r: (STATUS_ORDER[r["status"]], -abs(r["delta"] or 0.0))
    )

    b_ov = round(mean(overall_base), 4) if overall_base else None
    c_ov = round(mean(overall_cand), 4) if overall_cand else None
    ov_delta, ov_status = classify_delta(b_ov, c_ov)

    return {
        "baseline_label": baseline_label,
        "candidate_label": candidate_label,
        "overall": {
            "baseline": b_ov,
            "candidate": c_ov,
            "delta": ov_delta,
            "status": ov_status,
        },
        "paired": len(scored_pairs),
        "coverage": {
            "observed_rows": len(set(baseline_rows) | set(candidate_rows)),
            "baseline_scored": sum(
                1
                for r in baseline_rows.values()
                if isinstance(r.get("score"), (int, float))
            ),
            "candidate_scored": sum(
                1
                for r in candidate_rows.values()
                if isinstance(r.get("score"), (int, float))
            ),
        },
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "metrics": metric_diffs,
    }
