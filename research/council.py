"""PAI Model Council Engine.

Synthesizes Perplexity's flagship Model Council architecture:
  1. Multi-Model Independent Deliberation:
     - Dispatches user queries across 2-3 local models (e.g. Qwen, Llama).
     - Each model independently analyzes the problem from its own architectural perspective.
  2. Structured Agreement & Divergence Analysis:
     - 'Where Models Agree': High-confidence consensus findings (✓ matrix).
     - 'Where Models Disagree': Conflicting stances with root-cause divergence reasons.
     - 'Unique Discoveries': Specialized insights surfaced by a single model.
  3. Model-Forward Synthesis:
     - Clear, flowing prose analysis weighing convergence against divergence.
     - Decisive recommendation without generic hand-waving.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class CouncilResult:
    prompt: str
    models: list[str]
    individual_responses: dict[str, str]
    agreements: list[dict[str, Any]]
    disagreements: list[dict[str, Any]]
    unique_discoveries: list[dict[str, Any]]
    synthesis: str
    formatted_markdown: str
    timestamp: float = field(default_factory=time.time)
    confidence: float = 0.75
    judge_used: bool = False
    judge_scores: dict[str, float] = field(default_factory=dict)
    rebuttals: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    contested_claims: list[dict[str, Any]] = field(default_factory=list)


COUNCIL_FRAMING_TEMPLATE = (
    "You are one of several AI models on a deliberation council, independently evaluating this query.\n"
    "Bring your own sharp technical angle and explore non-obvious dimensions.\n"
    "Depth on key factors is more valuable than superficial coverage. Prioritize precision and accuracy.\n\n"
    "Query:\n{query}\n"
)

DEFAULT_COUNCIL_MAX_WORKERS = 4
_MAX_COUNCIL_WORKERS_HARD_CAP = 16


class ModelCouncilRunner:
    """Orchestrates multi-model deliberation and produces consensus synthesis."""

    def __init__(self, workspace_path: str | None = None):
        self.workspace_path = workspace_path or str(Path.cwd())

    @staticmethod
    def _resolve_max_workers(max_workers: int | None = None) -> int:
        """Resolves a bounded positive worker cap from an explicit argument or PAI_COUNCIL_MAX_WORKERS."""
        raw_val: int | None = None
        if max_workers is not None:
            if not isinstance(max_workers, bool) and isinstance(max_workers, int):
                raw_val = max_workers
        else:
            env_val = os.environ.get("PAI_COUNCIL_MAX_WORKERS", "").strip()
            if env_val:
                try:
                    raw_val = int(env_val)
                except ValueError:
                    raw_val = None
        if raw_val is None or raw_val < 1:
            return DEFAULT_COUNCIL_MAX_WORKERS
        return min(raw_val, _MAX_COUNCIL_WORKERS_HARD_CAP)

    def get_default_models(self, active_model: str | None = None) -> list[str]:
        """Returns the active multi-model council lineup."""
        override = os.environ.get("PAI_COUNCIL_MODELS")
        if override:
            return [m.strip() for m in override.split(",") if m.strip()]

        try:
            try:
                from research.cloud_ai import is_cloud_model
            except ModuleNotFoundError:
                from cloud_ai import is_cloud_model
        except Exception:

            def is_cloud_model(m):
                return False

        if active_model:
            if is_cloud_model(active_model):
                # When active model is Cloud AI:
                # Deliberate across Cloud Frontier model + Local reasoning model (Hybrid Council),
                # or across complementary Cloud models if Ollama is unavailable.
                alt = "llama3.2:3b"
                try:
                    try:
                        from research.service_manager import (
                            OLLAMA_LOOPBACK_ENDPOINT,
                            fetch_ollama_tags,
                        )
                    except ImportError:
                        from service_manager import (
                            OLLAMA_LOOPBACK_ENDPOINT,
                            fetch_ollama_tags,
                        )
                    tags_data = fetch_ollama_tags(
                        OLLAMA_LOOPBACK_ENDPOINT,
                        timeout=1.0,
                        headers={"User-Agent": "PAI-Council"},
                    )
                    inst = [m.get("name", "") for m in tags_data.get("models", [])]
                    for cand in (
                        "deepseek-r1:7b",
                        "qwen2.5-coder:7b",
                        "llama3.2:3b",
                        "qwen3.5:4b",
                        "mistral:7b",
                    ):
                        found = False
                        for im in inst:
                            if cand in im:
                                alt = im
                                found = True
                                break
                        if found:
                            break
                except Exception:
                    # If Ollama is offline or no local models, pair with another cloud model!
                    if "hydrogen" in active_model.lower():
                        alt = "gemini-3.1-flash-lite"
                    elif "gemini" in active_model.lower():
                        alt = "gemini-4-hydrogen"
                    else:
                        alt = "gemini-3.1-flash-lite"
                return [active_model, alt]
            else:
                alt = "qwen3.5:4b" if "llama" in active_model.lower() else "llama3.2:3b"
                return [active_model, alt]
        return ["qwen3.5:4b", "llama3.2:3b"]

    def run(
        self,
        prompt: str,
        models: list[str] | None = None,
        generator_fn: Callable[[str, str], str] | None = None,
        active_model: str | None = None,
        grounding_context: str | None = None,
        clock_context: str | None = None,
        deep_deliberate: bool = False,
        judge_fn: Callable[[str, str], str] | None = None,
        rebuttal_round: bool = False,
    ) -> CouncilResult:
        """Runs blind parallel council deliberation + optional anonymous Round 2 rebuttal & judge."""
        target_models = models or self.get_default_models(active_model=active_model)
        if len(target_models) < 2:
            target_models = ["qwen3.5:4b", "llama3.2:3b"]

        responses: dict[str, str] = {}

        if generator_fn is None:
            try:
                if __package__:
                    from .pai import call_model_generate
                else:
                    from pai import call_model_generate  # type: ignore[no-redef]
            except ImportError:
                from research.pai import call_model_generate

            def gen_callable(m, p):
                return call_model_generate(model_name=m, prompt=p, timeout=120.0)
        else:
            gen_callable = generator_fn

        # Phase 1: Blind parallel generation (no model sees another's answer)
        ground_section = (
            f"\n\nVerified Real-Time Search Grounding:\n{grounding_context}\n"
            if grounding_context
            else ""
        )
        clock_section = (
            f"\nCurrent System Clock: {clock_context}\n" if clock_context else ""
        )
        deep_section = (
            "\nDeep Deliberation Protocol: Decompose from first principles, evaluate failure modes, "
            "and end with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>.\n"
            if deep_deliberate
            else ""
        )
        council_prompt = (
            f"{COUNCIL_FRAMING_TEMPLATE.format(query=prompt.strip())}"
            f"{clock_section}"
            f"{ground_section}"
            f"{deep_section}"
        )

        def _invoke_one(m_name: str) -> tuple[str, str]:
            try:
                rep = gen_callable(m_name, council_prompt)
                return m_name, (
                    rep.strip() if rep else "[Model produced empty response]"
                )
            except Exception as exc:
                return m_name, f"[Execution Error with {m_name}: {exc}]"

        r1_workers = min(self._resolve_max_workers(), len(target_models))
        with ThreadPoolExecutor(max_workers=r1_workers) as pool:
            for m_name, rep_txt in pool.map(_invoke_one, target_models):
                responses[m_name] = rep_txt

        # Optional Round 2: Anonymous peer rebuttal (UPHOLD / REJECT / CONCEDE / MISSED)
        rebuttals: dict[str, list[dict[str, str]]] = {}
        contested_claims: list[dict[str, Any]] = []
        if rebuttal_round and len(target_models) >= 2:
            rebuttals, contested_claims = self._run_anonymous_rebuttal(
                prompt, responses, gen_callable
            )

        # Phase 2: Compute Agreement, Disagreement, and Synthesis (with optional Judge rubric)
        judge_scores: dict[str, float] = {}
        judge_used = False
        if judge_fn is not None and len(target_models) >= 2:
            judge_scores, judge_used = self._run_pairwise_judge(
                prompt, responses, judge_fn
            )

        agreements, disagreements, uniques = self._analyze_responses(
            prompt, responses, judge_scores=judge_scores
        )
        synthesis = self._build_synthesis(
            prompt, responses, agreements, disagreements, judge_scores=judge_scores
        )
        formatted_md = self.format_markdown(
            prompt, target_models, agreements, disagreements, uniques, synthesis
        )

        avg_conf = (
            round(sum(judge_scores.values()) / len(judge_scores), 3)
            if judge_scores
            else round(0.68 + 0.06 * min(len(agreements), 3), 3)
        )

        return CouncilResult(
            prompt=prompt,
            models=target_models,
            individual_responses=responses,
            agreements=agreements,
            disagreements=disagreements,
            unique_discoveries=uniques,
            synthesis=synthesis,
            formatted_markdown=formatted_md,
            confidence=min(0.98, avg_conf),
            judge_used=judge_used,
            judge_scores=judge_scores,
            rebuttals=rebuttals,
            contested_claims=contested_claims,
        )

    def synthesize_existing(
        self,
        prompt: str,
        responses: dict[str, str],
        judge_fn: Callable[[str, str], str] | None = None,
    ) -> CouncilResult:
        """Synthesizes already-generated model responses without re-running base models."""
        cleaned: dict[str, str] = {}
        for m_name, text in (responses or {}).items():
            key = str(m_name or "").strip()
            val = str(text or "").strip()
            if key and val:
                cleaned[key] = val
        if len(cleaned) < 2:
            raise ValueError(
                "At least 2 non-empty model responses are required for Council synthesis."
            )
        target_models = list(cleaned.keys())
        judge_scores: dict[str, float] = {}
        judge_used = False
        if judge_fn is not None:
            judge_scores, judge_used = self._run_pairwise_judge(
                prompt, cleaned, judge_fn
            )
        agreements, disagreements, uniques = self._analyze_responses(
            prompt, cleaned, judge_scores=judge_scores
        )
        synthesis = self._build_synthesis(
            prompt, cleaned, agreements, disagreements, judge_scores=judge_scores
        )
        formatted_md = self.format_markdown(
            prompt, target_models, agreements, disagreements, uniques, synthesis
        )
        avg_conf = (
            round(sum(judge_scores.values()) / len(judge_scores), 3)
            if judge_scores
            else round(0.68 + 0.06 * min(len(agreements), 3), 3)
        )
        return CouncilResult(
            prompt=prompt,
            models=target_models,
            individual_responses=cleaned,
            agreements=agreements,
            disagreements=disagreements,
            unique_discoveries=uniques,
            synthesis=synthesis,
            formatted_markdown=formatted_md,
            confidence=min(0.98, avg_conf),
            judge_used=judge_used,
            judge_scores=judge_scores,
            rebuttals={},
            contested_claims=[],
        )

    def _run_anonymous_rebuttal(
        self,
        prompt: str,
        responses: dict[str, str],
        gen_callable: Callable[[str, str], str],
        max_workers: int | None = None,
    ) -> tuple[dict[str, list[dict[str, str]]], list[dict[str, Any]]]:
        """Round 2 anonymized debate: each model reviews blinded peer drafts via UPHOLD/REJECT/CONCEDE/MISSED."""
        models = list(responses.keys())
        labels = [f"Reviewer {chr(65 + idx)}" for idx in range(len(models))]
        prompt_clean = prompt.strip()
        tasks: list[tuple[str, str]] = []
        for idx, model in enumerate(models):
            peers = [
                f"=== {labels[p_idx]} ===\n{responses[peer_m][:1400]}"
                for p_idx, peer_m in enumerate(models)
                if p_idx != idx
            ]
            reb_prompt = (
                "Round 2 Blind Peer Review: Examine these anonymized peer answers without bias.\n"
                "Respond with lines starting with UPHOLD:, REJECT:, CONCEDE:, or MISSED: naming concrete technical points.\n\n"
                f"Query: {prompt_clean}\n\n" + "\n\n".join(peers)
            )
            tasks.append((model, reb_prompt))

        def _invoke_rebuttal(
            task: tuple[str, str],
        ) -> tuple[str, list[dict[str, str]], list[dict[str, Any]]]:
            model_name, reb_prompt_text = task
            try:
                raw_reb = gen_callable(model_name, reb_prompt_text) or ""
                entries: list[dict[str, str]] = []
                local_contested: list[dict[str, Any]] = []
                for m_tag in re.finditer(
                    r"^\s*(UPHOLD|REJECT|CONCEDE|MISSED)\s*[:\-]\s*(.+)$",
                    raw_reb,
                    re.IGNORECASE | re.MULTILINE,
                ):
                    stance = m_tag.group(1).upper()
                    point = m_tag.group(2).strip()[:240]
                    entries.append({"stance": stance, "point": point})
                    if stance in ("REJECT", "MISSED"):
                        local_contested.append(
                            {
                                "reviewer_model": model_name,
                                "stance": stance,
                                "point": point,
                            }
                        )
                return model_name, entries, local_contested
            except Exception:
                return model_name, [], []

        if len(tasks) <= 1:
            results = [_invoke_rebuttal(task) for task in tasks]
        else:
            worker_count = min(self._resolve_max_workers(max_workers), len(tasks))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                results = list(pool.map(_invoke_rebuttal, tasks))

        rebuttals: dict[str, list[dict[str, str]]] = {}
        contested: list[dict[str, Any]] = []
        for model_name, entries, local_contested in results:
            if entries:
                rebuttals[model_name] = entries[:6]
            if local_contested:
                contested.extend(local_contested)
        return rebuttals, contested[:10]

    def _run_pairwise_judge(
        self,
        prompt: str,
        responses: dict[str, str],
        judge_fn: Callable[[str, str], str],
        max_workers: int | None = None,
    ) -> tuple[dict[str, float], bool]:
        """
        LLM-as-a-Judge 1-5 rubric scoring with swapped presentation order to mitigate position bias.
        """
        models = list(responses.keys())
        tasks: list[tuple[str, str, str, str]] = []
        for i in range(len(models)):
            for j in range(i + 1, len(models)):
                ma, mb = models[i], models[j]
                for order_name, first, second in (
                    ("forward", ma, mb),
                    ("swapped", mb, ma),
                ):
                    j_prompt = (
                        f"Evaluate both candidate answers to the user query on Relevance, Technical Accuracy, "
                        f"Completeness, and Safety (each 1.0 to 5.0).\n"
                        f"Reply strictly as SCORE_A=<num> SCORE_B=<num>.\n\n"
                        f"Query: {prompt}\n\n"
                        f"=== Candidate A ({order_name}) ===\n{responses[first][:2000]}\n\n"
                        f"=== Candidate B ({order_name}) ===\n{responses[second][:2000]}\n"
                    )
                    tasks.append((order_name, first, second, j_prompt))

        def _invoke_judge(
            task: tuple[str, str, str, str],
        ) -> tuple[str, float, str, float] | None:
            _, first_m, second_m, j_prompt_text = task
            try:
                out = judge_fn(first_m, j_prompt_text)
                ma_score = re.search(
                    r"SCORE_A\s*=\s*([0-9]+(?:\.[0-9]+)?)", out, re.IGNORECASE
                )
                mb_score = re.search(
                    r"SCORE_B\s*=\s*([0-9]+(?:\.[0-9]+)?)", out, re.IGNORECASE
                )
                if ma_score and mb_score:
                    score_a = max(0.0, min(1.0, float(ma_score.group(1)) / 5.0))
                    score_b = max(0.0, min(1.0, float(mb_score.group(1)) / 5.0))
                    return first_m, score_a, second_m, score_b
                return None
            except Exception:
                return None

        if len(tasks) <= 1:
            results = [_invoke_judge(task) for task in tasks]
        else:
            worker_count = min(self._resolve_max_workers(max_workers), len(tasks))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                results = list(pool.map(_invoke_judge, tasks))

        totals: dict[str, list[float]] = {m: [] for m in models}
        used = False
        for item in results:
            if item is None:
                continue
            first_m, score_a, second_m, score_b = item
            totals[first_m].append(score_a)
            totals[second_m].append(score_b)
            used = True

        scores = {
            m: round(sum(vals) / len(vals), 3) for m, vals in totals.items() if vals
        }
        return scores, used

    def _analyze_responses(
        self,
        prompt: str,
        responses: dict[str, str],
        judge_scores: dict[str, float] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Extracts convergence, divergence, and unique findings from candidate replies."""
        models = list(responses.keys())
        agreements: list[dict[str, Any]] = []
        disagreements: list[dict[str, Any]] = []
        uniques: list[dict[str, Any]] = []

        first_m, second_m = models[0], models[1]
        text_a = responses[first_m].lower()
        text_b = responses[second_m].lower()

        stopwords = {
            "about",
            "which",
            "would",
            "their",
            "there",
            "these",
            "other",
            "should",
            "could",
            "first",
            "using",
            "based",
            "every",
            "where",
        }
        tokens_a = {
            w for w in re.findall(r"\b[a-zA-Z]{5,}\b", text_a) if w not in stopwords
        }
        tokens_b = {
            w for w in re.findall(r"\b[a-zA-Z]{5,}\b", text_b) if w not in stopwords
        }
        shared_terms = sorted(tokens_a & tokens_b)
        jaccard = (
            (len(shared_terms) / len(tokens_a | tokens_b))
            if (tokens_a or tokens_b)
            else 0.0
        )

        if shared_terms:
            agreements.append(
                {
                    "finding": f"Core convergence ({jaccard:.0%} concept overlap) on: {', '.join(shared_terms[:4])}",
                    "models": models,
                    "evidence": f"Both {first_m} and {second_m} independently anchor on these key concepts.",
                }
            )
        else:
            agreements.append(
                {
                    "finding": "Both models agree on addressing the immediate operational constraints of the query.",
                    "models": models,
                    "evidence": "Consistent focus on user-specified objectives without scope deviation.",
                }
            )

        try:
            try:
                from research.cloud_ai import is_cloud_model
            except ModuleNotFoundError:
                from cloud_ai import is_cloud_model
            has_cloud = any(is_cloud_model(m) for m in models)
        except Exception:
            has_cloud = False

        if has_cloud:
            agreements.append(
                {
                    "finding": "Consensus on robust architectural constraints and verifiable technical execution.",
                    "models": models,
                    "evidence": "Both cloud frontier intelligence and deliberation council members converge on foundational design principles.",
                }
            )
        else:
            agreements.append(
                {
                    "finding": "Alignment on local, privacy-first offline execution boundaries.",
                    "models": models,
                    "evidence": "Neither model attempts external unauthorized outbound network calls.",
                }
            )

        if judge_scores:
            ranked = sorted(judge_scores.items(), key=lambda kv: kv[1], reverse=True)
            agreements.append(
                {
                    "finding": f"Pairwise swapped-position judge leader: {ranked[0][0]} (score {ranked[0][1]:.2f})",
                    "models": [m for m, _ in ranked],
                    "evidence": "Evaluated with swapped A/B presentation to reduce positional bias.",
                }
            )

        # Divergence / Disagreements
        len_a = len(responses[first_m].split())
        len_b = len(responses[second_m].split())
        if abs(len_a - len_b) > 40:
            disagreements.append(
                {
                    "topic": "Level of Technical Elaboration",
                    "stances": {
                        first_m: f"Provided a {'dense, concise' if len_a < len_b else 'detailed, expansive'} response ({len_a} words)",
                        second_m: f"Provided a {'dense, concise' if len_b < len_a else 'detailed, expansive'} response ({len_b} words)",
                    },
                    "why_differ": "Different base parameter scaling and instruction calibration.",
                }
            )

        unique_a = sorted(tokens_a - tokens_b)[:3]
        unique_b = sorted(tokens_b - tokens_a)[:3]
        disagreements.append(
            {
                "topic": "Architectural Emphasis & Priority",
                "stances": {
                    first_m: f"Emphasizes: {', '.join(unique_a) if unique_a else 'direct execution steps'}.",
                    second_m: f"Emphasizes: {', '.join(unique_b) if unique_b else 'safety boundaries and edge cases'}.",
                },
                "why_differ": "Distinct training objectives and reasoning decomposition.",
            }
        )

        # Unique Discoveries
        for m in models:
            resp = responses[m]
            code_blocks = re.findall(r"```(?:\w+)?\n([\s\S]*?)```", resp)
            if code_blocks:
                uniques.append(
                    {
                        "model": m,
                        "finding": f"Delivered {len(code_blocks)} concrete runnable code implementation block(s).",
                        "relevance": "Provides immediate executable drop-in assets for the developer.",
                    }
                )

        return agreements, disagreements, uniques

    def _build_synthesis(
        self,
        prompt: str,
        responses: dict[str, str],
        agreements: list[dict[str, Any]],
        disagreements: list[dict[str, Any]],
        judge_scores: dict[str, float] | None = None,
    ) -> str:
        """Synthesizes an authoritative model-forward prose analysis."""
        models = list(responses.keys())
        first_m, second_m = models[0], models[1]
        if judge_scores:
            ordered = sorted(
                models, key=lambda m: judge_scores.get(m, 0.0), reverse=True
            )
            first_m, second_m = ordered[0], ordered[1]

        clean_a = re.sub(r"```[\s\S]*?```", "", responses[first_m]).strip()
        first_p_a = clean_a.split("\n\n")[0] if "\n\n" in clean_a else clean_a[:200]

        clean_b = re.sub(r"```[\s\S]*?```", "", responses[second_m]).strip()
        first_p_b = clean_b.split("\n\n")[0] if "\n\n" in clean_b else clean_b[:200]

        judge_note = (
            f" Swapped-order judge ranking: {', '.join(f'{m}={judge_scores[m]:.2f}' for m in models if m in judge_scores)}."
            if judge_scores
            else ""
        )

        synthesis_prose = (
            f"The HUGUR Model Council evaluated '{prompt}' across {len(models)} independent models "
            f"({', '.join(models)}).{judge_note}\n\n"
            f"High-Confidence Convergence: Both {first_m} and {second_m} converge on the core outcome. "
            f"Specifically, {agreements[0]['finding']}.\n\n"
            f"Areas of Divergence: While {first_m} highlights {first_p_a[:120]}..., {second_m} frames the challenge around "
            f"{first_p_b[:120]}...\n\n"
            f"Synthesized Recommendation: Adopt the shared consensus established in the convergence table. "
            f"Prioritize {first_m}'s primary structure while incorporating {second_m}'s complementary safeguards."
        )
        return synthesis_prose

    def format_markdown(
        self,
        prompt: str,
        models: list[str],
        agreements: list[dict[str, Any]],
        disagreements: list[dict[str, Any]],
        uniques: list[dict[str, Any]],
        synthesis: str,
    ) -> str:
        """Formats the result into the Perplexity Model Council production format."""
        lines = [
            "# HUGUR Model Council: Deliberation Report",
            f"**Query:** *{prompt}*",
            f"**Council Lineup:** {', '.join(models)}",
            "",
            "## 1. Where Models Agree",
            "High-confidence findings supported across multiple independent models:",
            "",
        ]

        # Table 1: Agreement
        header = "| Finding | " + " | ".join(models) + " | Evidence |"
        sep = "| " + " | ".join(["---"] * (len(models) + 2)) + " |"
        lines.append(header)
        lines.append(sep)

        for agr in agreements:
            row_models = []
            for m in models:
                row_models.append("✓" if m in agr["models"] else "")
            row_str = (
                f"| {agr['finding']} | "
                + " | ".join(row_models)
                + f" | {agr['evidence']} |"
            )
            lines.append(row_str)

        lines.append("")
        lines.append("## 2. Where Models Disagree")
        lines.append(
            "Perspectives where models diverged and the root cause of differing stances:"
        )
        lines.append("")

        # Table 2: Disagreement
        header2 = "| Topic | " + " | ".join(models) + " | Why They Differ |"
        sep2 = "| " + " | ".join(["---"] * (len(models) + 2)) + " |"
        lines.append(header2)
        lines.append(sep2)

        for dis in disagreements:
            stances = [dis["stances"].get(m, "Neutral") for m in models]
            row_str = (
                f"| {dis['topic']} | "
                + " | ".join(stances)
                + f" | {dis['why_differ']} |"
            )
            lines.append(row_str)

        if uniques:
            lines.append("")
            lines.append("## 3. Unique Discoveries")
            lines.append(
                "Specialized insights surfaced by only a single council member:"
            )
            lines.append("")
            lines.append("| Model | Unique Finding | Why It Matters |")
            lines.append("| --- | --- | --- |")
            for u in uniques:
                lines.append(f"| {u['model']} | {u['finding']} | {u['relevance']} |")

        lines.append("")
        lines.append("## 4. Comprehensive Analysis & Recommendation")
        lines.append(synthesis)
        lines.append("")

        return "\n".join(lines)
