"""Semantic preservation guard for humanizer_engine."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from research._humanizer_engine_pkg.text_utils import (
    _CORRELATIVE_RE,
    _IMPLICIT_NEG_RE,
    _LITOTES_RE,
    split_sentences,
    tokenize_words,
)

NEGATION_WORDS = frozenset(
    {
        "not",
        "no",
        "never",
        "neither",
        "nor",
        "none",
        "nothing",
        "nowhere",
        "without",
        "cannot",
        "can't",
        "don't",
        "doesn't",
        "didn't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "won't",
        "wouldn't",
        "shouldn't",
        "couldn't",
        "hardly",
        "scarcely",
        "barely",
        "unless",
        "except",
    }
)

MODAL_UNCERTAINTY = frozenset(
    {
        "may",
        "might",
        "could",
        "possibly",
        "perhaps",
        "likely",
        "unlikely",
        "suggests",
        "indicates",
        "appears",
        "seems",
        "correlates",
        "associated",
        "approximately",
        "around",
        "roughly",
        "about",
    }
)

MODAL_CERTAINTY = frozenset(
    {
        "will",
        "must",
        "always",
        "definitely",
        "certainly",
        "proves",
        "causes",
        "guarantees",
        "undoubtedly",
    }
)

_PROPER_NON_ENTITIES = frozenset(
    {
        "The",
        "This",
        "That",
        "These",
        "Those",
        "There",
        "Here",
        "Today",
        "Meanwhile",
        "Moreover",
        "Furthermore",
        "Additionally",
        "However",
        "Although",
        "Because",
        "While",
        "Since",
        "Despite",
        "Beyond",
        "When",
        "Where",
        "And",
        "But",
        "For",
        "With",
        "In",
        "On",
        "At",
        "By",
        "As",
        "It",
        "Its",
        "They",
        "Their",
        "We",
        "Our",
        "Every",
        "Some",
        "Many",
        "Most",
        "All",
        "Both",
        "Each",
        "Even",
        "Also",
        "Still",
        "Yet",
        "So",
        "Then",
        "Thus",
        "Therefore",
        "Consequently",
        "Notably",
        "Ultimately",
        "Overall",
        "Indeed",
        "Certainly",
        "Sure",
        "Earth",
        "World",
        "Nature",
        "Internet",
    }
)


@dataclass
class SemanticVerification:
    fidelity_score: float
    passed: bool
    similarity_score: float
    anchor_retention: float
    missing_anchors: list[str] = field(default_factory=list)
    polarity_warnings: list[str] = field(default_factory=list)
    modality_warnings: list[str] = field(default_factory=list)


class SemanticGuard:
    """Locks immutable spans & proper entities and validates meaning preservation."""

    LOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"```[\s\S]*?```"),
        re.compile(r"`[^`\n]+`"),
        re.compile(r"\$\$[\s\S]*?\$\$|\$[^$\n]+\$"),
        re.compile(r"https?://[^\s<>()]+"),
        re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
        re.compile(r"\[\d+(?:[,\s–-]+\d+)*\]"),
        re.compile(r"\([A-Z][A-Za-z\-]+(?:\s+et\s+al\.?)?,\s*\d{4}[a-z]?\)"),
    )

    NUMBER_TOKEN_RE = re.compile(
        r"(?<![A-Za-z_])[$€£¥]?\d+(?:[.,:/-]\d+)*(?:%|(?:[kKmMbBtT])?\b)"
    )
    PROPER_ENTITY_RE = re.compile(
        r"(?<=[a-z0-9,;:\(\s])\b([A-Z][a-zA-Z]{2,}(?:\s+[A-Z][a-zA-Z]{2,})*)\b"
    )
    SCOPE_NOUN_RE = re.compile(
        r"\b(?:only|primarily|mostly|exclusively|mainly)\s+(?:in|by|for|among)\s+([a-z]{3,18})\b",
        re.IGNORECASE,
    )

    @classmethod
    def lock_spans(
        cls,
        text: str,
        protected_terms: Sequence[str] | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Replace code, math, URLs, citations, and protected terms with immutable tokens."""
        locks: dict[str, str] = {}
        counter = 0
        masked = text

        def _store(match_str: str) -> str:
            nonlocal counter
            token = f"__PAILOCK{counter}__"
            counter += 1
            locks[token] = match_str
            return token

        for pat in cls.LOCK_PATTERNS:
            masked = pat.sub(lambda m: _store(m.group(0)), masked)

        if protected_terms:
            clean_terms = sorted(
                {t.strip() for t in protected_terms if t and t.strip()},
                key=len,
                reverse=True,
            )
            for term in clean_terms:
                escaped = re.escape(term)
                boundary_re = re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)
                masked = boundary_re.sub(lambda m: _store(m.group(0)), masked)

        return masked, locks

    @staticmethod
    def unlock_spans(text: str, locks: dict[str, str]) -> str:
        """Restore locked tokens back to their exact original strings."""
        restored = text
        for token in sorted(
            locks.keys(), key=lambda k: int(re.findall(r"\d+", k)[0]), reverse=True
        ):
            restored = restored.replace(token, locks[token])
        return restored

    @classmethod
    def extract_entities(cls, text: str) -> list[str]:
        """Extract mid-sentence capitalized proper nouns / places / species."""
        seen: set[str] = set()
        entities: list[str] = []
        for s in split_sentences(text):
            # Skip index 0 word (sentence start capitalization)
            words = s.split()
            tail = " ".join(words[1:]) if len(words) > 1 else ""
            for m in cls.PROPER_ENTITY_RE.finditer(tail):
                ent = m.group(1).strip()
                if ent in _PROPER_NON_ENTITIES or ent.lower() in seen:
                    continue
                seen.add(ent.lower())
                entities.append(ent)
        return entities[:20]

    @classmethod
    def extract_anchors(
        cls,
        text: str,
        protected_terms: Sequence[str] | None = None,
        include_proper_entities: bool = True,
    ) -> list[str]:
        """Extract factual anchors (numbers, dates, citations, URLs, terms, entities)."""
        anchors: list[str] = []
        for pat in cls.LOCK_PATTERNS:
            anchors.extend(pat.findall(text))
        anchors.extend(cls.NUMBER_TOKEN_RE.findall(text))
        if include_proper_entities:
            anchors.extend(cls.extract_entities(text))
            anchors.extend(cls.SCOPE_NOUN_RE.findall(text))
        if protected_terms:
            for term in protected_terms:
                t = term.strip()
                if t and re.search(
                    rf"(?<!\w){re.escape(t)}(?!\w)", text, re.IGNORECASE
                ):
                    anchors.append(t.lower())
        dedup: list[str] = []
        seen: set[str] = set()
        for a in anchors:
            low = a.strip().lower()
            if low and low not in seen:
                seen.add(low)
                dedup.append(a.strip())
        return dedup

    @staticmethod
    def _char_ngram_cosine(a: str, b: str, n: int = 3) -> float:
        a_norm = re.sub(r"\s+", " ", a.lower()).strip()
        b_norm = re.sub(r"\s+", " ", b.lower()).strip()
        if not a_norm or not b_norm:
            return 1.0 if a_norm == b_norm else 0.0
        if len(a_norm) < n or len(b_norm) < n:
            wa, wb = set(tokenize_words(a_norm)), set(tokenize_words(b_norm))
            if not wa or not wb:
                return 0.0
            return len(wa & wb) / math.sqrt(len(wa) * len(wb))

        va: dict[str, int] = {}
        vb: dict[str, int] = {}
        for i in range(len(a_norm) - n + 1):
            g = a_norm[i : i + n]
            va[g] = va.get(g, 0) + 1
        for i in range(len(b_norm) - n + 1):
            g = b_norm[i : i + n]
            vb[g] = vb.get(g, 0) + 1

        dot = sum(cnt * vb.get(k, 0) for k, cnt in va.items())
        norm_a = math.sqrt(sum(c * c for c in va.values()))
        norm_b = math.sqrt(sum(c * c for c in vb.values()))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    @staticmethod
    def _content_word_overlap(a: str, b: str) -> float:
        stop = {
            "the",
            "a",
            "an",
            "is",
            "are",
            "was",
            "were",
            "be",
            "been",
            "being",
            "of",
            "in",
            "to",
            "for",
            "on",
            "at",
            "by",
            "with",
            "and",
            "or",
            "but",
            "that",
            "this",
            "it",
            "as",
            "from",
            "into",
            "which",
            "also",
            "plus",
        }
        wa = [
            w.lower() for w in tokenize_words(a) if w.lower() not in stop and len(w) > 2
        ]
        wb = [
            w.lower() for w in tokenize_words(b) if w.lower() not in stop and len(w) > 2
        ]
        if not wa or not wb:
            return 1.0 if wa == wb else 0.5
        sa, sb = set(wa), set(wb)
        return len(sa & sb) / max(len(sa | sb), 1)

    @classmethod
    def verify_preservation(
        cls,
        original: str,
        candidate: str,
        protected_terms: Sequence[str] | None = None,
        allow_heavy_paraphrase: bool = False,
    ) -> SemanticVerification:
        """Check whether candidate preserves numbers, entities, polarity, and meaning."""
        orig_anchors = cls.extract_anchors(
            original, protected_terms, include_proper_entities=True
        )
        cand_lower = candidate.lower()
        missing: list[str] = []
        for anc in orig_anchors:
            if anc.lower() not in cand_lower:
                missing.append(anc)

        anchor_retention = (
            1.0
            if not orig_anchors
            else max(0.0, (len(orig_anchors) - len(missing)) / len(orig_anchors))
        )

        orig_neg_src = _CORRELATIVE_RE.sub("", original)
        cand_neg_src = _CORRELATIVE_RE.sub("", candidate)
        if allow_heavy_paraphrase:
            cand_neg_src = _LITOTES_RE.sub("", cand_neg_src)
        orig_words = [w.lower() for w in tokenize_words(original)]
        cand_words = [w.lower() for w in tokenize_words(candidate)]
        orig_neg = sum(
            1 for w in tokenize_words(orig_neg_src) if w.lower() in NEGATION_WORDS
        )
        cand_neg = sum(
            1 for w in tokenize_words(cand_neg_src) if w.lower() in NEGATION_WORDS
        )

        polarity_warnings: list[str] = []
        implicit_neg_credit = (
            1
            if (
                allow_heavy_paraphrase
                and orig_neg == 0
                and _IMPLICIT_NEG_RE.search(original)
            )
            else 0
        )
        if orig_neg > cand_neg or (cand_neg - orig_neg) > implicit_neg_credit:
            polarity_warnings.append(
                f"Negation marker count shifted ({orig_neg} -> {cand_neg}); verify polarity."
            )

        orig_unc = sum(1 for w in orig_words if w in MODAL_UNCERTAINTY)
        cand_unc = sum(1 for w in cand_words if w in MODAL_UNCERTAINTY)
        orig_cert = sum(1 for w in orig_words if w in MODAL_CERTAINTY)
        cand_cert = sum(1 for w in cand_words if w in MODAL_CERTAINTY)

        modality_warnings: list[str] = []
        if orig_unc > cand_unc and cand_cert > orig_cert:
            modality_warnings.append(
                "Uncertainty qualifier weakened while certainty escalated (e.g. 'may' -> 'will')."
            )

        char_sim = cls._char_ngram_cosine(original, candidate, n=3)
        word_sim = cls._content_word_overlap(original, candidate)
        similarity = 0.55 * char_sim + 0.45 * word_sim

        # Guard against heavy summarization/omission on multi-sentence LLM rewrites
        len_ratio = len(cand_words) / max(len(orig_words), 1)
        length_ok = True if not allow_heavy_paraphrase else (0.58 <= len_ratio <= 1.48)

        penalty = 0.0
        if missing:
            penalty += 0.35 * (1.0 - anchor_retention)
        if polarity_warnings:
            penalty += 0.15
        if modality_warnings:
            penalty += 0.15
        if not length_ok:
            penalty += 0.25

        sim_boost = 1.35 if allow_heavy_paraphrase else 1.22
        fidelity = max(
            0.0,
            min(
                100.0,
                (
                    0.55 * anchor_retention
                    + 0.45 * min(1.0, similarity * sim_boost)
                    - penalty
                )
                * 100.0,
            ),
        )
        min_fid = 54.0 if allow_heavy_paraphrase else 58.0
        passed = (
            (len(missing) == 0)
            and (not polarity_warnings)
            and (not modality_warnings)
            and length_ok
            and (fidelity >= min_fid)
        )

        return SemanticVerification(
            fidelity_score=round(fidelity, 1),
            passed=passed,
            similarity_score=round(similarity * 100.0, 1),
            anchor_retention=round(anchor_retention * 100.0, 1),
            missing_anchors=missing[:12],
            polarity_warnings=polarity_warnings,
            modality_warnings=modality_warnings,
        )
