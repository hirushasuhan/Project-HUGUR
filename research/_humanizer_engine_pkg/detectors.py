"""Stylometric scoring and AI text detection for humanizer_engine."""

from __future__ import annotations

import bisect
import math
import re
import statistics
from typing import Any

from research._humanizer_engine_pkg.text_utils import (
    _BUZZWORD_PATTERNS,
    ADJ_NOUN_PAIR_RE,
    CJK_AI_REPLACEMENTS,
    CJK_NEGATIVE_PARALLEL_RE,
    CONTRACTIONS_MAP,
    FORCED_TRIAD_RE,
    FORMAL_CONNECTOR_STARTERS,
    GRAND_CLOSERS_RE,
    NEGATIVE_PARALLELISM_RE,
    NOMINALIZATION_PATTERNS,
    PARTICIPIAL_OPENER_RE,
    PARTICIPIAL_TAIL_DETECT_RE,
    PASSIVE_BE_RE,
    STAGED_OPENERS_RE,
    SUPERFICIAL_PARTICIPLE_RE,
    VAGUE_ATTRIBUTION_RE,
    OllamaLogprobScorer,
    _np,
    _scipy_stats,
    compute_zippy_metrics,
    scrub_watermarks,
    split_sentences,
    tokenize_words,
)

FEATURE_CALIBRATION: dict[str, tuple[float, float, float, float, int]] = {
    "compression_predictability": (0.46, 0.08, 0.62, 0.08, 1),
    "zippy_cross_bias": (-0.15, 0.18, 0.24, 0.18, 1),
    "burstiness_cv": (0.54, 0.15, 0.27, 0.10, -1),
    "avg_sentence_length": (14.5, 4.0, 22.5, 4.5, 1),
    "short_sentence_ratio": (0.28, 0.14, 0.04, 0.06, -1),
    "long_sentence_ratio": (0.14, 0.10, 0.48, 0.18, 1),
    "sentence_length_entropy": (2.05, 0.40, 1.45, 0.38, -1),
    "ai_vocab_density": (0.003, 0.005, 0.028, 0.018, 1),
    "adj_noun_stack_density": (0.022, 0.014, 0.065, 0.022, 1),
    "rhetorical_template_density": (0.04, 0.06, 0.35, 0.20, 1),
    "participial_clause_density": (0.10, 0.09, 0.52, 0.22, 1),
    "connector_starter_ratio": (0.04, 0.05, 0.22, 0.14, 1),
    "em_dash_density": (0.004, 0.007, 0.018, 0.014, 1),
    "ngram_repetition": (0.06, 0.04, 0.16, 0.07, 1),
    "starter_repetition": (0.09, 0.08, 0.28, 0.15, 1),
    "passive_nominal_density": (0.040, 0.024, 0.095, 0.038, 1),
    "contraction_absence_score": (0.45, 0.25, 0.94, 0.10, 1),
    "paragraph_uniformity": (0.45, 0.22, 0.85, 0.12, 1),
}

FEATURE_WEIGHTS: dict[str, float] = {
    "compression_predictability": 1.15,
    "zippy_cross_bias": 1.50,
    "burstiness_cv": 1.35,
    "avg_sentence_length": 1.35,
    "short_sentence_ratio": 1.45,
    "long_sentence_ratio": 1.35,
    "sentence_length_entropy": 0.95,
    "ai_vocab_density": 1.55,
    "adj_noun_stack_density": 1.55,
    "rhetorical_template_density": 1.45,
    "participial_clause_density": 1.65,
    "connector_starter_ratio": 1.10,
    "em_dash_density": 0.70,
    "ngram_repetition": 0.95,
    "starter_repetition": 0.90,
    "passive_nominal_density": 0.85,
    "contraction_absence_score": 1.05,
    "paragraph_uniformity": 1.00,
}


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _sigmoid(x: float) -> float:
    if x >= 35:
        return 1.0
    if x <= -35:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


class PyODStylometricScorer:
    """Implements PyOD ECOD, COPOD, Cosine-KNN, and Logprob fusion."""

    @staticmethod
    def _compute_sentence_ecod_dispersion(sentences: list[str]) -> float:
        """Use SciPy/NumPy empirical CDF (PyOD ECOD) across sentence lengths & modifiers."""
        if len(sentences) < 3:
            return 0.5
        lens = [len(tokenize_words(s)) for s in sentences]
        if _np is not None and _scipy_stats is not None:
            arr = _np.array(lens, dtype=float)
            ranks = _scipy_stats.rankdata(arr, method="average") / (len(arr) + 1.0)
            # Low tail spread around mean indicates robotic sentence uniformity
            iqr = float(_np.percentile(arr, 75) - _np.percentile(arr, 25))
            skew_val = abs(float(_scipy_stats.skew(arr))) if len(arr) >= 4 else 0.0
            uniformity = max(
                0.0,
                min(
                    1.0,
                    1.0
                    - (iqr / max(float(_np.mean(arr)), 1.0))
                    - 0.12 * skew_val
                    + 0.1 * float(_np.std(ranks)),
                ),
            )
            return round(uniformity, 4)
        return 0.5

    @classmethod
    def extract_features(
        cls, text: str, watermarks_found: int = 0
    ) -> tuple[dict[str, float], list[dict[str, Any]]]:
        words = tokenize_words(text)
        sentences = split_sentences(text)
        n_words = max(len(words), 1)
        n_sents = max(len(sentences), 1)

        comp_pred, zippy_cross = compute_zippy_metrics(text)

        sent_lens = [max(len(tokenize_words(s)), 1) for s in sentences] or [n_words]
        mean_len = statistics.mean(sent_lens)
        if len(sent_lens) >= 2 and mean_len > 0:
            std_len = statistics.pstdev(sent_lens)
            burstiness_cv = min(1.2, std_len / mean_len)
        else:
            burstiness_cv = 0.40

        short_sentence_ratio = sum(1 for l in sent_lens if l <= 10) / len(sent_lens)  # noqa: E741
        long_sentence_ratio = sum(1 for l in sent_lens if l >= 20) / len(sent_lens)  # noqa: E741

        bins: dict[int, int] = {}
        for l in sent_lens:  # noqa: E741
            b = min(8, l // 6)
            bins[b] = bins.get(b, 0) + 1
        sent_entropy = 0.0
        for cnt in bins.values():
            p = cnt / len(sent_lens)
            if p > 0:
                sent_entropy -= p * math.log2(p)

        lower_text = text.lower()
        patterns_found: list[dict[str, Any]] = []
        vocab_hits = 0
        span_starts: list[int] = []
        span_ends: list[int] = []

        for phrase, pat in _BUZZWORD_PATTERNS:
            if phrase not in lower_text:
                continue
            non_overlapping: list[re.Match[str]] = []
            for m in pat.finditer(text):
                start, end = m.start(), m.end()
                pos = bisect.bisect_left(span_starts, start)
                if (pos > 0 and span_ends[pos - 1] > start) or (
                    pos < len(span_starts) and span_starts[pos] < end
                ):
                    continue
                span_starts.insert(pos, start)
                span_ends.insert(pos, end)
                non_overlapping.append(m)
            if non_overlapping:
                vocab_hits += len(non_overlapping)
                patterns_found.append(
                    {
                        "category": "AI Phrase / Collocation",
                        "pattern": phrase,
                        "count": len(non_overlapping),
                        "sample": non_overlapping[0].group(0),
                    }
                )

        for cjk_pat in CJK_AI_REPLACEMENTS:
            cnt = text.count(cjk_pat)
            if cnt > 0:
                vocab_hits += cnt
                patterns_found.append(
                    {
                        "category": "CJK AI Marker",
                        "pattern": cjk_pat,
                        "count": cnt,
                        "sample": cjk_pat,
                    }
                )

        ai_vocab_density = min(0.25, vocab_hits / n_words)

        adj_pairs = list(ADJ_NOUN_PAIR_RE.finditer(text))
        adj_noun_stack_density = min(0.20, len(adj_pairs) / n_words)
        if len(adj_pairs) >= 4:
            patterns_found.append(
                {
                    "category": "Stacked Adjective-Noun Pairs",
                    "pattern": "Descriptive modifier stacking",
                    "count": len(adj_pairs),
                    "sample": ", ".join(m.group(0) for m in adj_pairs[:3]),
                }
            )

        template_hits = 0
        for label, rx in (
            ("Negative Parallelism", NEGATIVE_PARALLELISM_RE),
            ("Forced Triad (Rule of Three)", FORCED_TRIAD_RE),
            ("Vague Attribution", VAGUE_ATTRIBUTION_RE),
            ("Superficial Participle Tail", SUPERFICIAL_PARTICIPLE_RE),
        ):
            found = list(rx.finditer(text))
            if found:
                template_hits += len(found)
                patterns_found.append(
                    {
                        "category": label,
                        "pattern": label,
                        "count": len(found),
                        "sample": found[0].group(0).strip()[:90],
                    }
                )

        nom_hits = sum(len(rx.findall(text)) for rx, _ in NOMINALIZATION_PATTERNS)
        if nom_hits:
            template_hits += nom_hits
            patterns_found.append(
                {
                    "category": "Nominalization / Padding",
                    "pattern": "the implementation/utilization/preservation of...",
                    "count": nom_hits,
                    "sample": f"{nom_hits} phrase(s)",
                }
            )

        part_hits = 0
        for s in sentences:
            if PARTICIPIAL_OPENER_RE.search(s):
                part_hits += 1
            if PARTICIPIAL_TAIL_DETECT_RE.search(s):
                part_hits += 1
        if part_hits:
            patterns_found.append(
                {
                    "category": "Participial Framing (Opener / Tail)",
                    "pattern": "By/As/Ing..., ... , forcing/carrying/found...",
                    "count": part_hits,
                    "sample": f"{part_hits} participial clause(s)",
                }
            )
        participial_clause_density = min(1.0, part_hits / n_sents)

        cjk_np = list(CJK_NEGATIVE_PARALLEL_RE.finditer(text))
        if cjk_np:
            template_hits += len(cjk_np)
            patterns_found.append(
                {
                    "category": "CJK Negative Parallelism",
                    "pattern": "不仅…更…",
                    "count": len(cjk_np),
                    "sample": cjk_np[0].group(0)[:60],
                }
            )

        staged_hits = 0
        for rx, _ in STAGED_OPENERS_RE + GRAND_CLOSERS_RE:
            for s in sentences:
                if rx.search(s):
                    staged_hits += 1
                    patterns_found.append(
                        {
                            "category": "Staged Opener / Closer",
                            "pattern": rx.pattern[:45],
                            "count": 1,
                            "sample": s[:90],
                        }
                    )
                    break
        template_hits += staged_hits
        rhetorical_template_density = min(1.0, template_hits / n_sents)

        connector_hits = 0
        starters: list[str] = []
        for s in sentences:
            s_words = tokenize_words(s)
            if not s_words:
                continue
            first = s_words[0].lower()
            starters.append(first)
            if first in FORMAL_CONNECTOR_STARTERS and re.match(
                rf"^\s*{re.escape(first)}\s*,", s, re.IGNORECASE
            ):
                connector_hits += 1
        if connector_hits:
            patterns_found.append(
                {
                    "category": "Formal Connector Opener",
                    "pattern": "Moreover / Furthermore / Meanwhile / ...",
                    "count": connector_hits,
                    "sample": f"{connector_hits} sentence(s)",
                }
            )
        connector_starter_ratio = min(1.0, connector_hits / n_sents)

        em_dashes = text.count("—") + text.count(" -- ")
        em_dash_density = min(0.15, em_dashes / n_words)
        if em_dashes >= 2:
            patterns_found.append(
                {
                    "category": "Em-Dash Overuse",
                    "pattern": "—",
                    "count": em_dashes,
                    "sample": f"{em_dashes} em-dashes",
                }
            )

        low_words = [w.lower() for w in words]
        if len(low_words) >= 6:
            bigrams = [
                f"{low_words[i]} {low_words[i + 1]}" for i in range(len(low_words) - 1)
            ]
            unique_bi = len(set(bigrams))
            ngram_repetition = max(0.0, min(1.0, 1.0 - (unique_bi / len(bigrams))))
        else:
            ngram_repetition = 0.08

        if len(starters) >= 2:
            starter_repetition = max(0.0, 1.0 - (len(set(starters)) / len(starters)))
        else:
            starter_repetition = 0.10

        unique_words = len(set(low_words))
        root_ttr = unique_words / math.sqrt(n_words)
        lexical_diversity = max(0.15, min(0.98, root_ttr / 11.0))

        passive_cnt = len(PASSIVE_BE_RE.findall(text))
        nominal_cnt = sum(
            1
            for w in low_words
            if len(w) > 6
            and w.endswith(("tion", "sion", "ment", "ness", "ity", "ance", "ence"))
        )
        passive_nominal_density = min(0.35, (passive_cnt + 0.5 * nominal_cnt) / n_words)

        contraction_hits = len(
            re.findall(r"\b\w+(?:'|’)(?:t|s|re|ve|ll|d|m)\b", text, re.IGNORECASE)
        )
        uncontracted_hits = sum(lower_text.count(k) for k in CONTRACTIONS_MAP)
        if contraction_hits + uncontracted_hits == 0:
            contraction_absence_score = 0.85 if n_words > 60 else 0.65
        else:
            contraction_absence_score = uncontracted_hits / (
                contraction_hits + uncontracted_hits
            )

        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if len(paras) >= 2:
            p_lens = [max(len(tokenize_words(p)), 1) for p in paras]
            p_cv = statistics.pstdev(p_lens) / max(statistics.mean(p_lens), 1.0)
            paragraph_uniformity = max(0.05, min(0.98, 1.0 - p_cv * 1.4))
        else:
            paragraph_uniformity = 0.55

        if watermarks_found > 0:
            patterns_found.append(
                {
                    "category": "Hidden Unicode Watermarks",
                    "pattern": "Zero-Width / Tracking Unicode",
                    "count": watermarks_found,
                    "sample": f"{watermarks_found} invisible char(s)",
                }
            )

        features = {
            "compression_predictability": round(comp_pred, 4),
            "zippy_cross_bias": round(zippy_cross, 4),
            "burstiness_cv": round(burstiness_cv, 4),
            "avg_sentence_length": round(mean_len, 2),
            "short_sentence_ratio": round(short_sentence_ratio, 4),
            "long_sentence_ratio": round(long_sentence_ratio, 4),
            "sentence_length_entropy": round(sent_entropy, 4),
            "ai_vocab_density": round(ai_vocab_density, 4),
            "adj_noun_stack_density": round(adj_noun_stack_density, 4),
            "rhetorical_template_density": round(rhetorical_template_density, 4),
            "participial_clause_density": round(participial_clause_density, 4),
            "connector_starter_ratio": round(connector_starter_ratio, 4),
            "em_dash_density": round(em_dash_density, 4),
            "ngram_repetition": round(ngram_repetition, 4),
            "starter_repetition": round(starter_repetition, 4),
            "lexical_diversity": round(lexical_diversity, 4),
            "passive_nominal_density": round(passive_nominal_density, 4),
            "contraction_absence_score": round(contraction_absence_score, 4),
            "paragraph_uniformity": round(paragraph_uniformity, 4),
            "sentence_ecod_uniformity": cls._compute_sentence_ecod_dispersion(
                sentences
            ),
        }
        return features, patterns_found

    @staticmethod
    def score_features(
        features: dict[str, float],
        word_count: int,
        watermarks_found: int,
        logprob_stats: dict[str, Any] | None = None,
    ) -> dict[str, float]:
        """Compute ECOD, COPOD, Cosine-KNN margin, and Logprob-fused AI probability."""
        ecod_ai_tail = 0.0
        ecod_human_tail = 0.0
        copod_joint = 0.0
        ai_vec: list[float] = []
        obs_vec: list[float] = []

        weighted_margin = 0.0
        total_weight = 0.0

        for fname, (
            h_mean,
            h_std,
            a_mean,
            a_std,
            direction,
        ) in FEATURE_CALIBRATION.items():
            val = features.get(fname, h_mean)
            w = FEATURE_WEIGHTS.get(fname, 1.0)

            z_h = (val - h_mean) / max(h_std, 1e-4)
            z_a = (val - a_mean) / max(a_std, 1e-4)

            p_human_non_ai = _normal_cdf(-direction * z_h)
            p_ai_non_human = _normal_cdf(direction * z_a)

            ecod_ai_tail += w * (-math.log(max(p_human_non_ai, 1e-4)))
            ecod_human_tail += w * (-math.log(max(p_ai_non_human, 1e-4)))

            skew_boost = 1.18 if direction * z_h > 1.0 else 0.90
            copod_joint += w * skew_boost * (-math.log(max(p_human_non_ai, 1e-4)))

            ll_h = -0.5 * (z_h**2) - math.log(max(h_std, 1e-4))
            ll_a = -0.5 * (z_a**2) - math.log(max(a_std, 1e-4))
            feat_llr = max(-2.2, min(2.6, ll_a - ll_h))
            weighted_margin += w * feat_llr
            total_weight += w

            scale = max(abs(a_mean - h_mean), h_std, 1e-3)
            obs_vec.append((val - h_mean) / scale)
            ai_vec.append((a_mean - h_mean) / scale)

        if _np is not None:
            vo = _np.array(obs_vec, dtype=float)
            va = _np.array(ai_vec, dtype=float)
            d_human = float(_np.linalg.norm(vo))
            d_ai = float(_np.linalg.norm(vo - va))
        else:
            d_human = math.sqrt(sum(x * x for x in obs_vec))
            d_ai = math.sqrt(
                sum((x - y) ** 2 for x, y in zip(obs_vec, ai_vec, strict=True))
            )

        knn_margin = (d_human - d_ai) / max(d_human + d_ai, 1e-6)

        ecod_diff = (ecod_ai_tail - ecod_human_tail) / max(total_weight, 1.0)
        llr_norm = weighted_margin / max(total_weight, 1.0)
        raw_logit = 0.65 * llr_norm + 0.50 * ecod_diff + 1.25 * knn_margin

        # Fuse real Ollama token-logprob predictability when available
        if logprob_stats and logprob_stats.get("available"):
            top5 = float(logprob_stats.get("top5_rate", 0.35))
            mean_lp = float(logprob_stats.get("mean_logprob", -4.5))
            # Human prose ~ top5 <= 0.32, mean_lp <= -4.6; AI prose ~ top5 >= 0.48, mean_lp >= -3.9
            lp_z = ((top5 - 0.38) / 0.14) + ((mean_lp - (-4.25)) / 0.70)
            raw_logit += 0.55 * max(-2.0, min(2.4, lp_z))

        if watermarks_found > 0:
            raw_logit += min(1.2, 0.35 * watermarks_found)

        if word_count < 45:
            damp = max(0.35, word_count / 45.0)
            raw_logit *= damp

        ai_prob = max(2.0, min(98.5, _sigmoid(raw_logit) * 100.0))
        return {
            "ai_probability": round(ai_prob, 1),
            "ecod_score": round(ecod_ai_tail / max(total_weight, 1.0), 3),
            "copod_score": round(copod_joint / max(total_weight, 1.0), 3),
            "knn_ai_margin": round(knn_margin, 3),
        }


class AIDetector:
    """Full document & sentence-level AI text detector."""

    @classmethod
    def analyze(cls, text: str, allow_ollama_probe: bool = False) -> dict[str, Any]:
        cleaned, wm_stats = scrub_watermarks(text or "")
        words = tokenize_words(cleaned)
        sentences = split_sentences(cleaned)
        word_count = len(words)
        sent_count = len(sentences)

        if word_count == 0:
            return {
                "ai_probability": 0.0,
                "verdict": "No Text",
                "risk_level": "human",
                "confidence": "Low",
                "metrics": {
                    "word_count": 0,
                    "sentence_count": 0,
                    "avg_sentence_length": 0.0,
                    "zippy_entropy": 0.0,
                    "zippy_cross_bias": 0.0,
                    "burstiness_cv": 0.0,
                    "lexical_diversity": 0.0,
                    "ecod_score": 0.0,
                    "copod_score": 0.0,
                    "knn_ai_margin": 0.0,
                    "ai_tell_count": 0,
                    "watermarks_found": wm_stats["total_removed"],
                    "logprob_model": None,
                    "logprob_top5_rate": None,
                    "logprob_mean": None,
                },
                "features": {},
                "detected_patterns": [],
                "sentence_analysis": [],
                "watermark_stats": wm_stats,
            }

        features, patterns = PyODStylometricScorer.extract_features(
            cleaned, watermarks_found=wm_stats["total_removed"]
        )
        logprob_stats: dict[str, Any] = (
            OllamaLogprobScorer.score_text(cleaned)
            if (allow_ollama_probe and word_count >= 25)
            else {"available": False, "model": None}
        )
        top5_rate = float(logprob_stats.get("top5_rate") or 0.0)
        probes_cnt = int(logprob_stats.get("probes") or 1)
        if logprob_stats.get("available") and top5_rate >= 0.45:
            patterns.append(
                {
                    "category": f"LLM Token Predictability ({logprob_stats.get('model')})",
                    "pattern": "High Top-5 continuation match",
                    "count": int(round(top5_rate * probes_cnt)),
                    "sample": f"Top-5={int(top5_rate * 100)}%, mean logprob={logprob_stats.get('mean_logprob')}",
                }
            )

        scores = PyODStylometricScorer.score_features(
            features,
            word_count=word_count,
            watermarks_found=wm_stats["total_removed"],
            logprob_stats=logprob_stats,
        )

        sent_lens = [max(len(tokenize_words(s)), 1) for s in sentences]
        mean_sent_len = statistics.mean(sent_lens) if sent_lens else 15.0
        std_sent_len = statistics.pstdev(sent_lens) if len(sent_lens) > 1 else 6.0

        sentence_analysis: list[dict[str, Any]] = []
        for idx, sent in enumerate(sentences):
            s_words = tokenize_words(sent)
            s_flags: list[str] = []
            s_score = scores["ai_probability"] * 0.42

            sent_lower = sent.lower()
            for phrase, pat in _BUZZWORD_PATTERNS:
                if phrase in sent_lower and pat.search(sent):
                    s_flags.append(f"AI phrase: '{phrase}'")
                    s_score += 17.0
                    if len(s_flags) >= 4:
                        break
            for cjk_pat in CJK_AI_REPLACEMENTS:
                if cjk_pat in sent:
                    s_flags.append(f"CJK AI marker: '{cjk_pat}'")
                    s_score += 20.0

            adj_hits = len(ADJ_NOUN_PAIR_RE.findall(sent))
            if adj_hits >= 2:
                s_flags.append(f"Stacked modifiers ({adj_hits})")
                s_score += min(18.0, adj_hits * 6.0)

            if NEGATIVE_PARALLELISM_RE.search(sent) or CJK_NEGATIVE_PARALLEL_RE.search(
                sent
            ):
                s_flags.append("Negative parallelism ('not only/just ... but')")
                s_score += 20.0
            if FORCED_TRIAD_RE.search(sent):
                s_flags.append("Forced triad (rule of three)")
                s_score += 15.0
            if VAGUE_ATTRIBUTION_RE.search(sent):
                s_flags.append("Vague attribution")
                s_score += 15.0
            if PARTICIPIAL_OPENER_RE.search(sent):
                s_flags.append("Participial opener")
                s_score += 15.0
            if SUPERFICIAL_PARTICIPLE_RE.search(
                sent
            ) or PARTICIPIAL_TAIL_DETECT_RE.search(sent):
                s_flags.append("Participial tail")
                s_score += 16.0
            if any(rx.search(sent) for rx, _ in NOMINALIZATION_PATTERNS):
                s_flags.append("Nominalization padding")
                s_score += 12.0
            if any(rx.search(sent) for rx, _ in STAGED_OPENERS_RE + GRAND_CLOSERS_RE):
                s_flags.append("Staged opener / grand closer")
                s_score += 18.0

            if s_words:
                first_w = s_words[0].lower()
                if first_w in FORMAL_CONNECTOR_STARTERS and re.match(
                    rf"^\s*{re.escape(first_w)}\s*,", sent, re.IGNORECASE
                ):
                    s_flags.append(f"Formal starter: '{s_words[0]},'")
                    s_score += 14.0

            if "—" in sent or " -- " in sent:
                s_flags.append("Em-dash cadence")
                s_score += 9.0

            if len(s_words) >= 22:
                s_flags.append(f"Extended sentence ({len(s_words)} words)")
                s_score += 12.0
            elif (
                len(sent_lens) >= 3
                and features["burstiness_cv"] < 0.34
                and abs(len(s_words) - mean_sent_len) <= max(2.0, std_sent_len)
            ):
                s_flags.append("Uniform sentence length")
                s_score += 11.0

            if re.search(r"\b\w+(?:'|’)(?:t|s|re|ve|ll|d|m)\b", sent):
                s_score -= 12.0
            if len(s_words) <= 9 and not s_flags:
                s_score -= 15.0
            if "?" in sent and not s_flags:
                s_score -= 9.0

            s_score = max(3.0, min(98.0, s_score))
            s_label = (
                "ai" if s_score >= 60.0 else ("mixed" if s_score >= 35.0 else "human")
            )
            sentence_analysis.append(
                {
                    "index": idx,
                    "text": sent,
                    "word_count": len(s_words),
                    "ai_score": round(s_score, 1),
                    "label": s_label,
                    "flags": s_flags,
                }
            )

        ai_prob = scores["ai_probability"]
        if ai_prob >= 60.0:
            verdict = "Likely AI-Generated"
            risk_level = "ai"
        elif ai_prob >= 35.0:
            verdict = "Mixed / Lightly Edited"
            risk_level = "mixed"
        else:
            verdict = "Likely Human-Written"
            risk_level = "human"

        if word_count >= 100 and (ai_prob >= 72.0 or ai_prob <= 25.0):
            confidence = "High"
        elif word_count >= 40:
            confidence = "Medium"
        else:
            confidence = "Low"

        tell_count = sum(p.get("count", 1) for p in patterns)
        return {
            "ai_probability": ai_prob,
            "verdict": verdict,
            "risk_level": risk_level,
            "confidence": confidence,
            "metrics": {
                "word_count": word_count,
                "sentence_count": sent_count,
                "avg_sentence_length": features["avg_sentence_length"],
                "zippy_entropy": round(1.0 - features["compression_predictability"], 3),
                "zippy_cross_bias": features["zippy_cross_bias"],
                "burstiness_cv": features["burstiness_cv"],
                "lexical_diversity": features["lexical_diversity"],
                "ecod_score": scores["ecod_score"],
                "copod_score": scores["copod_score"],
                "knn_ai_margin": scores["knn_ai_margin"],
                "ai_tell_count": tell_count,
                "watermarks_found": wm_stats["total_removed"],
                "logprob_model": logprob_stats.get("model")
                if logprob_stats.get("available")
                else None,
                "logprob_top5_rate": logprob_stats.get("top5_rate")
                if logprob_stats.get("available")
                else None,
                "logprob_mean": logprob_stats.get("mean_logprob")
                if logprob_stats.get("available")
                else None,
            },
            "features": features,
            "detected_patterns": patterns,
            "sentence_analysis": sentence_analysis,
            "watermark_stats": wm_stats,
        }
