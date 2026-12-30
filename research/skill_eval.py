"""Skill Eval Dual Grader, Blind A/B Comparator & Trigger Optimizer (Phase 3 / Plan 02).

Ports Anthropic `skill-creator` evaluation methodology (`grader.md`, `analyzer.md`,
and `should_trigger` / near-miss `should_not_trigger` 60/40 trigger optimization) into
HUGUR AI's skill ecosystem, enforcing `PluginScanner` + secret scanning fail-closed.
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

if __package__ == "research":
    from research import ingest
    from research.plugin_manager import PluginScanner
else:
    from research import ingest
    from research.plugin_manager import PluginScanner


@dataclass
class ExpectationResult:
    text: str
    passed: bool
    evidence: str
    discriminating: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SkillBenchmarkRun:
    eval_id: int
    configuration: str  # "with_skill" | "without_skill"
    run_number: int
    pass_rate: float
    tokens_used: int
    duration_ms: float
    expectations: list[ExpectationResult] = field(default_factory=list)
    eval_critique: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TriggerEvalReport:
    skill_id: str
    recall: float
    false_positive_rate: float
    heldout_accuracy: float
    passed_slo: bool
    false_positives: list[str] = field(default_factory=list)
    false_negatives: list[str] = field(default_factory=list)
    refined_description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SkillGrader:
    """Assertion-based grader with verbatim evidence enforcement and blind A/B swaps."""

    @staticmethod
    def _match_assertion_deterministic(
        output_text: str, assertion: str
    ) -> tuple[bool, str]:
        out = str(output_text or "")
        low_out = out.lower()
        clean_a = str(assertion or "").strip()
        if not clean_a or not out.strip():
            return False, "No output content available to substantiate assertion."

        # Exact quoted substrings in assertion (e.g., "Contains `foo` or 'bar'")
        quoted = re.findall(r"[`\"']([^`\"']{2,80})[`\"']", clean_a)
        if quoted:
            hits = [q for q in quoted if q.lower() in low_out]
            if len(hits) == len(quoted):
                idx = low_out.find(hits[0].lower())
                snippet = out[max(0, idx - 20) : idx + 100].replace("\n", " ").strip()
                return True, snippet
            return (
                False,
                f"Missing expected literal token(s): {[q for q in quoted if q.lower() not in low_out]}",
            )

        # Keyword recall across non-stopword assertion terms (>=60% key terms required)
        stops = {
            "the",
            "and",
            "for",
            "with",
            "that",
            "this",
            "from",
            "into",
            "must",
            "should",
            "without",
            "output",
            "include",
            "includes",
            "including",
            "explain",
            "explains",
            "mention",
            "mentions",
            "contain",
            "contains",
            "describe",
            "describes",
            "show",
            "shows",
            "use",
            "uses",
            "using",
            "provide",
            "provides",
            "ensure",
            "ensures",
            "check",
            "checks",
            "verify",
            "verifies",
            "answer",
            "response",
        }
        terms = [
            w for w in re.findall(r"[a-z0-9_]{3,}", clean_a.lower()) if w not in stops
        ]
        if not terms:
            return False, "Assertion contains no verifiable keywords."
        matched = [t for t in terms if t in low_out]
        ratio = len(matched) / len(terms)
        if ratio >= 0.6:
            idx = low_out.find(matched[0])
            snippet = out[max(0, idx - 15) : idx + 110].replace("\n", " ").strip()
            return True, snippet
        return (
            False,
            f"Only {len(matched)}/{len(terms)} assertion terms substantiated ({matched}).",
        )

    @classmethod
    def grade_output(
        cls,
        output_text: str,
        assertions: Sequence[str],
        *,
        eval_id: int = 1,
        configuration: str = "with_skill",
        run_number: int = 1,
        duration_ms: float = 0.0,
        baseline_output: str | None = None,
    ) -> SkillBenchmarkRun:
        results: list[ExpectationResult] = []
        critiques: list[str] = []
        passed_cnt = 0

        for ast_text in assertions:
            ok, ev = cls._match_assertion_deterministic(output_text, ast_text)
            if ok and not ev.strip():
                ok = False
                ev = "Rejected pass: empty verbatim evidence."
            disc = True
            if baseline_output is not None:
                base_ok, _ = cls._match_assertion_deterministic(
                    baseline_output, ast_text
                )
                if ok and base_ok:
                    disc = False
                    critiques.append(
                        f"Non-discriminating assertion passed identically in baseline: '{ast_text[:70]}'"
                    )
            if ok:
                passed_cnt += 1
            results.append(
                ExpectationResult(
                    text=ast_text, passed=ok, evidence=ev, discriminating=disc
                )
            )

        total = max(1, len(assertions))
        return SkillBenchmarkRun(
            eval_id=eval_id,
            configuration=configuration,
            run_number=run_number,
            pass_rate=round(passed_cnt / total, 4),
            tokens_used=max(1, len(output_text or "") // 4),
            duration_ms=round(float(duration_ms), 2),
            expectations=results,
            eval_critique=critiques,
        )

    @classmethod
    def blind_ab_compare(
        cls,
        with_skill_output: str,
        baseline_output: str,
        assertions: Sequence[str],
        *,
        seed: int = 42,
    ) -> dict[str, Any]:
        """Randomizes A/B presentation before scoring to suppress positional bias."""
        rng = random.Random(seed)
        swapped = rng.choice([True, False])
        first_txt = baseline_output if swapped else with_skill_output
        second_txt = with_skill_output if swapped else baseline_output

        run_first = cls.grade_output(first_txt, assertions, configuration="blind_A")
        run_second = cls.grade_output(second_txt, assertions, configuration="blind_B")

        if swapped:
            score_with, score_base = run_second.pass_rate, run_first.pass_rate
        else:
            score_with, score_base = run_first.pass_rate, run_second.pass_rate

        if score_with > score_base:
            winner = "with_skill"
        elif score_base > score_with:
            winner = "without_skill"
        else:
            winner = "tie"

        return {
            "winner": winner,
            "swapped_order": swapped,
            "with_skill_pass_rate": score_with,
            "without_skill_pass_rate": score_base,
            "delta": round(score_with - score_base, 4),
        }

    @staticmethod
    def aggregate_benchmark(runs: Sequence[SkillBenchmarkRun]) -> dict[str, Any]:
        grouped: dict[str, list[SkillBenchmarkRun]] = {
            "with_skill": [],
            "without_skill": [],
        }
        for r in runs:
            grouped.setdefault(r.configuration, []).append(r)

        def _stats(vals: list[float]) -> dict[str, float]:
            if not vals:
                return {"mean": 0.0, "stddev": 0.0, "n": 0}
            mean = sum(vals) / len(vals)
            var = sum((x - mean) ** 2 for x in vals) / max(1, len(vals))
            return {
                "mean": round(mean, 4),
                "stddev": round(math.sqrt(var), 4),
                "n": len(vals),
            }

        ws_stats = _stats([r.pass_rate for r in grouped["with_skill"]])
        bl_stats = _stats([r.pass_rate for r in grouped["without_skill"]])
        return {
            "with_skill": ws_stats,
            "without_skill": bl_stats,
            "delta_mean": round(ws_stats["mean"] - bl_stats["mean"], 4),
        }


class TriggerOptimizer:
    """Evaluates and hardens skill trigger descriptions on 60/40 positive + near-miss splits."""

    @staticmethod
    def evaluate_trigger_accuracy(
        skill_id: str,
        positive_queries: Sequence[str],
        negative_near_miss_queries: Sequence[str],
        match_fn: Callable[[str], bool],
        refined_description: str = "",
    ) -> TriggerEvalReport:
        pos = list(positive_queries)
        neg = list(negative_near_miss_queries)
        fn = [q for q in pos if not match_fn(q)]
        fp = [q for q in neg if match_fn(q)]

        recall = (len(pos) - len(fn)) / max(1, len(pos))
        fpr = len(fp) / max(1, len(neg))
        total = max(1, len(pos) + len(neg))
        acc = ((len(pos) - len(fn)) + (len(neg) - len(fp))) / total

        return TriggerEvalReport(
            skill_id=skill_id,
            recall=round(recall, 4),
            false_positive_rate=round(fpr, 4),
            heldout_accuracy=round(acc, 4),
            passed_slo=(fpr <= 0.03 and recall >= 0.85),
            false_positives=fp,
            false_negatives=fn,
            refined_description=refined_description,
        )

    @classmethod
    def optimize_skill_description(
        cls,
        skill_id: str,
        description: str,
        positive_queries: Sequence[str],
        negative_near_miss_queries: Sequence[str],
        scanner_fn: Callable[[str], dict[str, Any]] | None = None,
    ) -> TriggerEvalReport:
        """Filters near-miss keywords and checks candidates fail-closed through PluginScanner."""
        if ingest.scan_secret_content(description) is not None:
            raise ValueError("Blocked secret-bearing skill description.")
        scan_res = (
            scanner_fn(description)
            if scanner_fn
            else PluginScanner.scan(
                {"id": skill_id, "name": skill_id, "description": description},
                skill_text=description,
            )
        )
        blocked = bool(
            scan_res.get("blocked")
            if isinstance(scan_res, dict)
            else getattr(scan_res, "blocked", False)
        )
        findings = (
            scan_res.get("findings")
            if isinstance(scan_res, dict)
            else getattr(scan_res, "findings", ())
        )
        if blocked:
            raise ValueError(f"Blocked unsafe skill description: {findings}")

        # Extract negative disambiguation terms appearing in near-misses but absent in positives
        pos_words = {
            w for q in positive_queries for w in re.findall(r"[a-z0-9_]{4,}", q.lower())
        }
        neg_words = {
            w
            for q in negative_near_miss_queries
            for w in re.findall(r"[a-z0-9_]{4,}", q.lower())
        }
        anti_terms = sorted(neg_words - pos_words)[:6]

        desc_tokens = {w for w in re.findall(r"[a-z0-9_]{4,}", description.lower())}

        def _match(q: str) -> bool:
            q_toks = set(re.findall(r"[a-z0-9_]{4,}", q.lower()))
            if any(at in q_toks for at in anti_terms):
                return False
            return len(q_toks & desc_tokens) >= 1

        # Evaluate specifically on held-out 40% split (deterministic slice)
        p_split = max(1, int(len(positive_queries) * 0.6))
        n_split = max(1, int(len(negative_near_miss_queries) * 0.6))
        held_pos = positive_queries[p_split:] or positive_queries
        held_neg = negative_near_miss_queries[n_split:] or negative_near_miss_queries

        anti_clause = (
            f" Do NOT trigger for: {', '.join(anti_terms)}." if anti_terms else ""
        )
        refined = f"{description.strip()}{anti_clause}".strip()
        if ingest.scan_secret_content(refined) is not None:
            raise ValueError("Blocked secret-bearing refined description.")
        return cls.evaluate_trigger_accuracy(
            skill_id=skill_id,
            positive_queries=held_pos,
            negative_near_miss_queries=held_neg,
            match_fn=_match,
            refined_description=refined,
        )
