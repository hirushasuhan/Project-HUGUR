"""Text humanization pipeline for humanizer_engine."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import asdict
from typing import Any

from research._humanizer_engine_pkg.checkers import (
    GrammarChecker,
    PlagiarismChecker,
)
from research._humanizer_engine_pkg.detectors import AIDetector
from research._humanizer_engine_pkg.semantic_guard import (
    SemanticGuard,
)
from research._humanizer_engine_pkg.text_utils import (
    _BUZZWORD_PATTERNS,
    _CONTRACTION_PATTERNS,
    _DOUBLE_COMMA_RE,
    _EM_DASH_PAIR_RE,
    _EM_DASH_SINGLE_RE,
    _FIX_A_AN_RE,
    _MULTI_DOT_RE,
    _MULTI_SPACE_RE,
    _SPACE_BEFORE_PUNCT_RE,
    _TRIAD_CTX_RE,
    _VULGAR_SLANG_RE,
    AI_BUZZWORD_REPLACEMENTS,
    CHAT_LEFTOVERS_RE,
    CJK_AI_REPLACEMENTS,
    CJK_NEGATIVE_PARALLEL_RE,
    FORMAL_CONNECTOR_STARTERS,
    GRAND_CLOSERS_RE,
    NEGATIVE_PARALLELISM_RE,
    NOMINALIZATION_PATTERNS,
    PARTICIPLE_SPLIT_RE,
    PARTICIPLE_TAIL_MAP,
    STAGED_OPENERS_RE,
    WITH_PARTICIPLE_TAIL_RE,
    _ensure_capital_start,
    _lowercase_lead,
    _make_case_replacer,
    _plural_present_verb,
    _singular_present_verb,
    _stable_variant_index,
    scrub_watermarks,
    split_sentences,
    strip_llm_artifacts,
    tokenize_words,
)


class TextHumanizer:
    """Multi-pass syntactic, lexical & closed-loop adversarial humanizer."""

    SAFE_ALTERNATIVES: dict[str, tuple[str, ...]] = {
        "delve into": ("examine", "look into", "explore"),
        "delving into": ("examining", "looking into", "exploring"),
        "delves into": ("examines", "looks into", "explores"),
        "delve": ("look", "dig", "explore"),
        "leverage": ("use", "apply", "draw on"),
        "leveraging": ("using", "applying", "relying on"),
        "leveraged": ("used", "applied"),
        "leverages": ("uses", "applies"),
        "utilize": ("use", "apply"),
        "utilizing": ("using", "applying"),
        "utilized": ("used", "applied"),
        "utilizes": ("uses", "applies"),
        "bolster": ("strengthen", "support", "back up"),
        "bolstering": ("strengthening", "supporting", "backing up"),
        "bolstered": ("strengthened", "backed up"),
        "foster": ("encourage", "support", "build"),
        "fostering": ("encouraging", "building", "supporting"),
        "underscore": ("highlight", "show", "point to"),
        "underscoring": ("highlighting", "showing"),
        "underscores": ("highlights", "shows"),
        "showcase": ("show", "present", "display"),
        "showcasing": ("showing", "displaying"),
        "showcases": ("shows", "presents"),
        "streamline": ("simplify", "speed up"),
        "streamlining": ("simplifying", "speeding up"),
        "pivotal": ("key", "central", "major"),
        "crucial": ("important", "key", "main"),
        "vital": ("essential", "key", "core"),
        "paramount": ("essential", "critical", "central"),
        "multifaceted": ("complex", "varied", "layered"),
        "holistic": ("complete", "full", "broad"),
        "comprehensive": ("thorough", "full", "detailed"),
        "meticulous": ("careful", "close"),
        "meticulously": ("carefully", "closely"),
        "seamless": ("smooth", "clean", "direct"),
        "seamlessly": ("smoothly", "cleanly"),
        "robust": ("strong", "reliable", "solid"),
        "intricate": ("detailed", "complex"),
        "tapestry": ("mix", "blend"),
        "landscape": ("field", "area", "space"),
        "realm": ("area", "domain", "field"),
        "paradigm": ("model", "approach", "framework"),
        "synergy": ("coordination", "combined effect"),
        "cornerstone": ("foundation", "basis"),
        "beacon": ("example", "model"),
        "vibrant": ("active", "lively"),
        "ever-evolving": ("changing", "shifting"),
        "fast-paced": ("busy", "rapid"),
        "groundbreaking": ("original", "new"),
        "cutting-edge": ("modern", "recent"),
        "state-of-the-art": ("modern", "current"),
        "transformative": ("major", "far-reaching"),
        "unprecedented": ("rare", "unmatched"),
        "myriad": ("many", "numerous"),
        "plethora": ("many", "a range of"),
        "facilitate": ("support", "enable", "help"),
        "facilitating": ("supporting", "enabling"),
        "facilitated": ("enabled", "supported"),
        "serves as a testament to": ("shows", "demonstrates", "points to"),
        "stands as a testament to": ("shows", "demonstrates"),
        "stand as a testament to": ("show", "demonstrate"),
        "plays a crucial role in": ("matters for", "shapes"),
        "plays a vital role in": ("drives", "shapes"),
        "plays a pivotal role in": ("drives", "shapes"),
        "plays a significant role in": ("influences", "shapes"),
        "play an irreplaceable role in": ("have a unique part in", "matter deeply for"),
        "plays an irreplaceable role in": (
            "has a unique part in",
            "matters deeply for",
        ),
        "in order to": ("to",),
        "due to the fact that": ("because", "since"),
        "in light of the fact that": ("since", "because"),
        "with respect to": ("regarding", "on"),
        "a wide array of": ("many", "various"),
        "a wide range of": ("many", "different"),
        "a broad spectrum of": ("many", "different"),
        "a myriad of": ("many", "dozens of"),
    }

    @classmethod
    def _rewrite_sentence_deterministic(
        cls,
        sentence: str,
        sent_idx: int,
        tone: str,
        strength: str,
    ) -> str:
        s = sentence.strip()
        if not s:
            return s

        for rx in CHAT_LEFTOVERS_RE:
            s = rx.sub("", s).strip()
        for rx, repl in STAGED_OPENERS_RE:
            if rx.search(s):
                s = rx.sub(repl, s, count=1).strip()
                s = _ensure_capital_start(s)
        for rx, repl in GRAND_CLOSERS_RE:
            if rx.search(s):
                s = rx.sub(repl, s, count=1).strip()
                s = _ensure_capital_start(s)

        if not s:
            return ""

        m_conn = re.match(r"^\s*([A-Za-z]+)\s*,\s+(.*)$", s)
        if m_conn:
            conn_key = m_conn.group(1).lower()
            rest = m_conn.group(2).strip()
            if conn_key in FORMAL_CONNECTOR_STARTERS:
                acad_alt, cas_alt = FORMAL_CONNECTOR_STARTERS[conn_key]
                if strength == "strong" and sent_idx % 2 == 1:
                    s = _ensure_capital_start(rest)
                elif (
                    conn_key in ("moreover", "furthermore", "additionally", "meanwhile")
                    and strength in ("balanced", "strong")
                    and sent_idx % 3 == 0
                ):
                    s = _ensure_capital_start(rest)
                else:
                    chosen = acad_alt if tone in ("academic", "technical") else cas_alt
                    if chosen:
                        s = f"{chosen} {_lowercase_lead(rest)}".strip()
                    else:
                        s = _ensure_capital_start(rest)

        m_np = NEGATIVE_PARALLELISM_RE.search(s)
        if m_np:
            x_part = m_np.group(1).strip().rstrip(",;")
            y_part = m_np.group(2).strip()
            if tone == "academic":
                replacement = (
                    f"{x_part} along with {y_part}"
                    if sent_idx % 2 == 0
                    else f"both {x_part} and {y_part}"
                )
            else:
                replacement = f"{x_part} and {y_part}"
            s = s[: m_np.start()] + replacement + s[m_np.end() :]

        m_cjk_np = CJK_NEGATIVE_PARALLEL_RE.search(s)
        if m_cjk_np:
            s = CJK_NEGATIVE_PARALLEL_RE.sub(r"\1，同时也\2", s)

        if strength in ("balanced", "strong"):

            def _break_triad(m: re.Match[str]) -> str:
                a, b, c = m.group(1), m.group(2), m.group(3)
                after = m.group(4) or ""
                if after:
                    return f"{b}, {a}, and {c}{after}"
                if sent_idx % 2 == 0:
                    return f"{a} and {b}, plus {c}"
                return f"{a} and {b}, along with {c}"

            s = _TRIAD_CTX_RE.sub(_break_triad, s, count=1)

        if tone in ("standard", "casual") and "as well as" in s.lower():
            s = re.sub(r",?\s*\bas well as\b\s*", ", and ", s, flags=re.IGNORECASE)

        if "—" in s or " -- " in s:
            if _EM_DASH_PAIR_RE.search(s):
                s = _EM_DASH_PAIR_RE.sub(r", \1, ", s)
            s = _EM_DASH_SINGLE_RE.sub(", ", s)
            s = _DOUBLE_COMMA_RE.sub(",", s)

        for nom_rx, nom_rep in NOMINALIZATION_PATTERNS:
            if nom_rx.search(s):
                s = nom_rx.sub(_make_case_replacer(nom_rep), s)

        if strength in ("balanced", "strong"):
            m_roam = re.match(
                r"^\s*(?:Beyond|Aside from|On top of)\s+([^,\n]{4,70}),\s+(elephants|they|people|animals|teams|systems)\s+(.+)$",
                s,
                re.IGNORECASE,
            )
            if m_roam:
                noun_p = m_roam.group(1).strip()
                subj_p = m_roam.group(2).strip()
                rest_p = m_roam.group(3).strip()
                s = f"{_ensure_capital_start(subj_p)} bring {noun_p}, and they also {rest_p}"
            m_part_op = re.match(
                r"^\s*Roaming\s+([^,\n]{4,75}),\s+(?:these|the)\s+([a-z\s]{3,30}?)\s+(have\s+.+|are\s+.+|live\s+.+)$",
                s,
                re.IGNORECASE,
            )
            if m_part_op:
                place_p = m_part_op.group(1).strip()
                subj_p = m_part_op.group(2).strip()
                rest_p = m_part_op.group(3).strip()
                s = f"{_ensure_capital_start(subj_p)} roam {place_p}, and they {rest_p}"

        if strength in ("balanced", "strong"):
            m_with = WITH_PARTICIPLE_TAIL_RE.search(s)
            if m_with and len(tokenize_words(s[: m_with.start()])) >= 6:
                subj = m_with.group(1).strip()
                ing_v = m_with.group(2).strip()
                rest_tail = m_with.group(3).strip().rstrip(".")
                lead = s[: m_with.start()].rstrip(",; ")
                if not lead.endswith((".", "!", "?")):
                    lead += "."
                is_plural = subj.lower().endswith("s") and not subj.lower().endswith(
                    ("ss", "us", "is")
                )
                v_finite = (
                    _plural_present_verb(ing_v)
                    if is_plural
                    else _singular_present_verb(ing_v)
                )
                rest_tail = re.sub(
                    r"\band\s+([a-z]{3,}ing)\b",
                    lambda m2: (
                        "and "
                        + (
                            _plural_present_verb(m2.group(1))
                            if is_plural
                            else _singular_present_verb(m2.group(1))
                        )
                    ),
                    rest_tail,
                    count=1,
                )
                s = f"{lead} {_ensure_capital_start(subj)} {v_finite} {rest_tail}."

        if strength in ("balanced", "strong"):
            m_pt = PARTICIPLE_SPLIT_RE.search(s)
            if m_pt:
                part_key = re.sub(r"\s+", " ", m_pt.group(1).lower().strip())
                tail_rest = m_pt.group(2).strip().rstrip(".")
                conj_verb = PARTICIPLE_TAIL_MAP.get(part_key)
                if conj_verb and len(tokenize_words(s[: m_pt.start()])) >= 7:
                    lead = s[: m_pt.start()].rstrip(",; ")
                    if not lead.endswith((".", "!", "?")):
                        lead += "."
                    pronoun = "This" if tone in ("academic", "technical") else "That"
                    s = f"{lead} {pronoun} {conj_verb} {tail_rest}."

        if strength in ("balanced", "strong"):
            m_by = re.match(
                r"^\s*By\s+([a-z]+ing)\s+([^,\n]{3,65}),\s+(they|we|it|people|teams|companies|animals|elephants)\s+([a-z]+)\s+(.+)$",
                s,
                re.IGNORECASE,
            )
            if m_by:
                ing_v = m_by.group(1)
                obj_x = m_by.group(2).strip()
                subj = m_by.group(3).strip()
                main_v = m_by.group(4).strip()
                rest_p = m_by.group(5).strip()
                is_plural = subj.lower() in (
                    "they",
                    "we",
                    "people",
                    "teams",
                    "companies",
                    "animals",
                    "elephants",
                )
                first_v = (
                    _plural_present_verb(ing_v)
                    if is_plural
                    else _singular_present_verb(ing_v)
                )
                s = f"{_ensure_capital_start(subj)} {first_v} {obj_x}. As a result, {_lowercase_lead(subj)} {main_v} {rest_p}"

        if strength == "strong" and len(tokenize_words(s)) >= 16 and sent_idx % 2 == 1:
            inv_m = re.match(
                r"^([^.;!?]{25,}?),\s+(because|although|while|since)\s+([^.;!?]{15,})([.!?])$",
                s,
                re.IGNORECASE,
            )
            if inv_m:
                main_c = inv_m.group(1).strip()
                conj = inv_m.group(2).strip()
                sub_c = inv_m.group(3).strip()
                punct = inv_m.group(4)
                s = f"{_ensure_capital_start(conj)} {sub_c}, {_lowercase_lead(main_c)}{punct}"

        s_lower = s.lower()
        for phrase, pat in _BUZZWORD_PATTERNS:
            if phrase in s_lower and pat.search(s):
                choices = cls.SAFE_ALTERNATIVES.get(phrase)
                if choices:
                    if tone in ("academic", "technical"):
                        pick = choices[0]
                    else:
                        pick = choices[_stable_variant_index(s, sent_idx, len(choices))]
                else:
                    acad_rep, cas_rep = AI_BUZZWORD_REPLACEMENTS[phrase]
                    pick = acad_rep if tone in ("academic", "technical") else cas_rep
                s = pat.sub(_make_case_replacer(pick), s)
                s_lower = s.lower()

        for cjk_k, cjk_v in CJK_AI_REPLACEMENTS.items():
            if cjk_k in s:
                s = s.replace(cjk_k, cjk_v)

        if tone in ("standard", "casual") and strength in ("balanced", "strong"):
            s_lower = s.lower()
            for full_form, short_form, rx_c in _CONTRACTION_PATTERNS:
                if full_form in s_lower and rx_c.search(s):
                    s = rx_c.sub(_make_case_replacer(short_form), s)
                    s_lower = s.lower()

        _an_to_a_exc = ("hour", "honest", "honor", "honour", "heir")
        _a_to_an_exc = (
            "use",
            "user",
            "used",
            "useful",
            "useless",
            "usual",
            "usually",
            "uni",
            "euro",
            "one",
            "once",
        )

        def _fix_a_an(m: re.Match[str]) -> str:
            art, nxt = m.group(1), m.group(2)
            low = nxt.lower()
            is_vowel_sound = low[0] in "aeiou" and not any(
                low.startswith(p) for p in _a_to_an_exc
            )
            if any(low.startswith(p) for p in _an_to_a_exc):
                is_vowel_sound = True
            target = "an" if is_vowel_sound else "a"
            if art[0].isupper():
                target = target.capitalize()
            return f"{target} {nxt}"

        s = _FIX_A_AN_RE.sub(_fix_a_an, s)
        s = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", s)
        s = _MULTI_DOT_RE.sub(".", s)
        s = _MULTI_SPACE_RE.sub(" ", s).strip()
        return _ensure_capital_start(s)

    @staticmethod
    def _rebalance_burstiness(sentences: list[str], strength: str) -> list[str]:
        if len(sentences) < 2 or strength == "light":
            return sentences

        split_threshold = 17 if strength == "strong" else 21
        out: list[str] = []
        i = 0
        while i < len(sentences):
            curr = sentences[i]
            w_curr = len(tokenize_words(curr))

            if w_curr >= split_threshold:
                split_m = re.search(
                    r"^(.{24,}?)(?:;\s+|,\s+(?:which|thereby|while|whereas|although)\s+|,\s+and\s+(?=(?:this|it|they|these|that|prominent|smaller|most|some|many)\b))(.{14,})$",
                    curr,
                )
                if split_m:
                    left = split_m.group(1).strip().rstrip(",;:")
                    right_raw = split_m.group(2).strip()
                    if not left.endswith((".", "!", "?")):
                        left += "."
                    mid_slice = curr[len(split_m.group(1)) : len(split_m.group(1)) + 16]
                    if re.search(r",\s+which\s+", mid_slice, re.IGNORECASE):
                        right_raw = "This " + right_raw
                    elif re.search(r",\s+thereby\s+", mid_slice, re.IGNORECASE):
                        right_raw = "Doing so " + right_raw
                    elif re.search(r",\s+while\s+", mid_slice, re.IGNORECASE):
                        right_raw = "At the same time, " + _lowercase_lead(right_raw)
                    out.append(left)
                    out.append(_ensure_capital_start(right_raw))
                    i += 1
                    continue

            if (
                strength == "strong"
                and i + 1 < len(sentences)
                and 7 <= w_curr <= 14
                and 7 <= len(tokenize_words(sentences[i + 1])) <= 14
                and i % 4 == 1
                and curr.endswith(".")
                and not curr.endswith("..")
            ):
                nxt = sentences[i + 1].strip()
                skip_starts = (
                    "__PAILOCK",
                    "Note ",
                    "Remember ",
                    "Consider ",
                    "Keep ",
                    "However,",
                    "Still,",
                    "Yet ",
                    "Also,",
                    "Plus,",
                    "Overall,",
                    "On balance,",
                    "Beyond that,",
                    "So,",
                    "This ",
                    "That ",
                    "On top of that,",
                    "Because of that,",
                    "What's more,",
                    "Even so,",
                    "As a result,",
                    "At the same time,",
                )
                if nxt and not any(nxt.startswith(p) for p in skip_starts):
                    merged = f"{curr[:-1]}, and {_lowercase_lead(nxt)}"
                    out.append(merged)
                    i += 2
                    continue

            out.append(curr)
            i += 1
        return out

    @classmethod
    def _humanize_paragraph_deterministic(
        cls,
        paragraph: str,
        tone: str,
        strength: str,
        protected_terms: Sequence[str] | None,
    ) -> tuple[str, list[dict[str, str]]]:
        masked, locks = SemanticGuard.lock_spans(paragraph, protected_terms)
        sentences = split_sentences(masked)
        if not sentences:
            return paragraph, []

        rewritten_sents: list[str] = []
        changes: list[dict[str, str]] = []

        for idx, sent in enumerate(sentences):
            cand = cls._rewrite_sentence_deterministic(
                sent, idx, tone=tone, strength=strength
            )
            if not cand:
                orig_unlocked = SemanticGuard.unlock_spans(sent, locks)
                if len(tokenize_words(orig_unlocked)) <= 10:
                    changes.append(
                        {"original": orig_unlocked, "rewritten": "(removed AI filler)"}
                    )
                else:
                    rewritten_sents.append(sent)
                continue

            orig_unlocked = SemanticGuard.unlock_spans(sent, locks)
            cand_unlocked = SemanticGuard.unlock_spans(cand, locks)

            check = SemanticGuard.verify_preservation(
                orig_unlocked, cand_unlocked, protected_terms
            )
            if not check.passed:
                rewritten_sents.append(sent)
            else:
                rewritten_sents.append(cand)
                if orig_unlocked.strip() != cand_unlocked.strip():
                    changes.append(
                        {
                            "original": orig_unlocked.strip(),
                            "rewritten": cand_unlocked.strip(),
                        }
                    )

        expanded_sents: list[str] = []
        for rs in rewritten_sents:
            expanded_sents.extend(split_sentences(rs))

        balanced = cls._rebalance_burstiness(expanded_sents, strength=strength)

        if strength in ("balanced", "strong") and len(balanced) >= 3:
            seen_starters: set[str] = set()
            for idx, b_sent in enumerate(balanced):
                b_words = tokenize_words(b_sent)
                if not b_words:
                    continue
                first = b_words[0].lower()
                if first in seen_starters and first in (
                    "this",
                    "these",
                    "additionally",
                    "also",
                    "furthermore",
                ):
                    if first == "also" and b_sent.lower().startswith("also, "):
                        balanced[idx] = _ensure_capital_start(b_sent[6:])
                seen_starters.add(first)

        joined = " ".join(balanced)
        restored = SemanticGuard.unlock_spans(joined, locks)
        return restored, changes

    @classmethod
    def _build_chunk_prompt(
        cls,
        chunk_text: str,
        anchors: list[str],
        tone: str,
        variant_idx: int,
        voice_sample: str = "",
    ) -> tuple[str, str]:
        anchors_str = (
            ", ".join(anchors)
            if anchors
            else "(keep every fact, number, place, and entity)"
        )
        voice_block = (
            f"\nAUTHOR VOICE REFERENCE (mirror this sentence rhythm & register, NEVER copy its facts):\n{voice_sample[:600]}\n"
            if voice_sample.strip()
            else ""
        )
        style_directive = (
            "Strategy A — High-Burstiness Plainspoken Prose: Mix at least ONE very short 4-7 word punchy sentence "
            "directly beside a longer 18-24 word conversational sentence. Use verbs instead of stacked adjective-noun pairs."
            if variant_idx == 0
            else "Strategy B — Natural Inverted Flow: Start with concrete action or cause-before-effect, use unexpected everyday "
            "word choices (not safe textbook idioms), include contractions when appropriate for tone, and keep sentences uneven."
        )
        tone_note = (
            "Keep formal academic register (NO contractions like don't/it's), but write plainly like a sharp human scholar."
            if tone == "academic"
            else (
                "Keep technical precision without padded transitions or clichés."
                if tone == "technical"
                else "Use natural contractions (they're, it's, don't, that's) and everyday spoken rhythm."
            )
        )

        sys_prompt = (
            "You rewrite AI text so it scores below 15% AI on Turnitin, GPTZero, Originality.ai, ZeroGPT, and Copyleaks.\n"
            "EXAMPLE OF THE EXACT STYLE SHIFT NEEDED:\n"
            'AI: "Beyond their towering size and gentle presence, elephants play an irreplaceable role in maintaining the balance of the natural world."\n'
            'HUMAN: "Elephants are huge and calm, sure, yet they also do heavy work that keeps whole ecosystems running smoothly."\n\n'
            f"{style_directive}\n"
            f"REGISTER: {tone_note}\n"
            "NON-NEGOTIABLE RULES:\n"
            f"1. REQUIRED ANCHORS (keep EVERY one intact, never mix facts between subjects): {anchors_str}\n"
            "2. Keep ALL facts, species distinctions, and scope qualifiers ('only in males'). Keep all original polarity (never invert positive claims into negatives).\n"
            "3. Clean, respectful English: NEVER use profanity or vulgar slang (like '-ass', 'damn', 'crap'), and NEVER invent filler.\n"
            "4. FORBIDDEN PHRASES & INTROS: NEVER write 'Here is a rewritten version', 'In fact,', 'Indeed,', 'Moreover,', 'Furthermore,', 'Beyond', "
            "'as well as', 'iconic symbol', 'gentle nature', 'massive size', 'capable of', 'able to', 'immense', 'notable', 'irreplaceable'.\n"
            "5. Destroy adjective-noun pairs: replace them with plain verbs or ordinary nouns ('dense tropical forests' -> 'thick rain woods').\n"
            "6. Avoid '-ing' participial openers ('Roaming...', 'By pushing...', 'Trekking...', 'Crushing...') and trailing participle clauses.\n"
            "7. Vary sentence lengths sharply (4-7 word sentences next to 18-25 word sentences) with unexpected, natural everyday phrasing.\n"
            "8. Output ONLY one continuous rewritten paragraph with zero preamble or commentary."
            f"{voice_block}"
        )
        return sys_prompt, f"REWRITE THIS PARAGRAPH:\n{chunk_text}"

    @classmethod
    def _build_refinement_prompt(
        cls,
        flagged_sentences: list[dict[str, Any]],
        anchors: list[str],
        tone: str,
        high_logprob: bool = False,
    ) -> tuple[str, str]:
        lines = [
            f'{i + 1}. "{s["text"]}"  [Flags: {", ".join(s.get("flags") or ["Uniform cadence / predictable phrasing"])}]'
            for i, s in enumerate(flagged_sentences)
        ]
        anchors_str = (
            ", ".join(anchors) if anchors else "(preserve all facts and entities)"
        )
        lp_note = (
            "IMPORTANT: Word choices are currently too statistically predictable (top-5 LLM token match). "
            "Swap standard idioms for fresh, concrete everyday phrasing!\n"
            if high_logprob
            else ""
        )
        sys_prompt = (
            "Rewrite ONLY these flagged sentences so Turnitin, GPTZero, and stylometry score them as human (<15% AI).\n"
            f"Tone: {tone}. Keep EVERY anchor/entity/number intact: {anchors_str}.\n"
            f"{lp_note}"
            "Fixes required:\n"
            "- Split any long uniform sentence into a short 4-7 word punchy sentence plus a natural follow-up clause.\n"
            "- Strip adjective-noun stacking ('strong family bonds', 'severe threats') into plain active verbs.\n"
            "- Avoid 'In fact,', 'as well as', '-ing' openers/tails, and clichés.\n"
            "Return the rewritten items separated by newlines in exact numbered order (1., 2., ...)."
        )
        return sys_prompt, "FLAGGED SENTENCES:\n" + "\n".join(lines)

    @classmethod
    def _invoke_llm(
        cls,
        llm_callback: Callable[..., tuple[bool, str]],
        sys_p: str,
        usr_p: str,
        temperature: float = 0.78,
    ) -> tuple[bool, str]:
        """Support both 2-arg (sys, usr) and 3-arg (sys, usr, temperature) callbacks."""
        try:
            return llm_callback(sys_p, usr_p, temperature)  # type: ignore[call-arg]
        except TypeError:
            return llm_callback(sys_p, usr_p)

    @classmethod
    def humanize(
        cls,
        text: str,
        mode: str = "deterministic",
        tone: str = "academic",
        strength: str = "balanced",
        protected_terms: Sequence[str] | None = None,
        voice_sample: str = "",
        llm_callback: Callable[..., tuple[bool, str]] | None = None,
        allow_ollama_probe: bool = False,
    ) -> dict[str, Any]:
        """Run detection -> chunked multi-candidate tournament -> Round 2 refinement -> re-detection."""
        raw_text = text or ""
        if not raw_text.strip():
            return {
                "success": False,
                "error": "Input text is empty.",
                "original_text": raw_text,
                "humanized_text": "",
            }

        norm_tone = tone.lower().strip() if tone else "academic"
        if norm_tone not in ("academic", "standard", "casual", "technical"):
            norm_tone = "academic"
        norm_strength = strength.lower().strip() if strength else "balanced"
        if norm_strength not in ("light", "balanced", "strong"):
            norm_strength = "balanced"
        norm_mode = mode.lower().strip() if mode else "deterministic"
        if norm_mode not in ("deterministic", "hybrid"):
            norm_mode = "deterministic"

        clean_terms = [t.strip() for t in (protected_terms or []) if t and t.strip()]
        scrubbed, wm_stats = scrub_watermarks(raw_text)
        before_report = AIDetector.analyze(
            raw_text, allow_ollama_probe=allow_ollama_probe
        )

        pass_history: list[dict[str, Any]] = [
            {"stage": "Original", "ai_score": before_report["ai_probability"]}
        ]

        paragraphs = re.split(r"(\n\s*\n)", scrubbed)
        det_parts: list[str] = []
        all_changes: list[dict[str, str]] = []

        for part in paragraphs:
            if (
                not part
                or re.fullmatch(r"\n\s*\n", part)
                or re.match(r"^\s*(?:#{1,6}\s+|```)", part)
            ):
                det_parts.append(part)
                continue
            rewritten_p, p_changes = cls._humanize_paragraph_deterministic(
                part,
                tone=norm_tone,
                strength=norm_strength,
                protected_terms=clean_terms,
            )
            det_parts.append(rewritten_p)
            all_changes.extend(p_changes)

        candidate_text = "".join(det_parts).strip()
        used_engine = "deterministic"
        llm_fallback_reason: str | None = None

        # Phase 2: Paragraph-Chunked Multi-Candidate Adversarial Tournament
        if norm_mode == "hybrid" and llm_callback is not None:
            hybrid_parts: list[str] = []
            chunk_successes = 0
            chunk_attempts = 0
            temps = (0.86, 0.98) if norm_strength in ("balanced", "strong") else (0.76,)

            for p_idx, part in enumerate(paragraphs):
                if (
                    not part
                    or re.fullmatch(r"\n\s*\n", part)
                    or re.match(r"^\s*(?:#{1,6}\s+|```)", part)
                ):
                    hybrid_parts.append(part)
                    continue

                chunk_attempts += 1
                det_fallback = det_parts[p_idx] if p_idx < len(det_parts) else part
                chunk_anchors = SemanticGuard.extract_anchors(
                    part, clean_terms, include_proper_entities=True
                )

                # Always include deterministic rewrite as safe contender in tournament
                contenders: list[tuple[str, float, str]] = []
                det_sem = SemanticGuard.verify_preservation(
                    part, det_fallback, clean_terms, allow_heavy_paraphrase=True
                )
                if det_sem.passed:
                    det_det = AIDetector.analyze(det_fallback, allow_ollama_probe=False)
                    contenders.append((det_fallback, det_det["ai_probability"], "det"))

                for v_idx, temp in enumerate(temps):
                    sys_p, usr_p = cls._build_chunk_prompt(
                        part,
                        chunk_anchors,
                        tone=norm_tone,
                        variant_idx=v_idx,
                        voice_sample=voice_sample,
                    )
                    try:
                        ok_llm, llm_reply = cls._invoke_llm(
                            llm_callback, sys_p, usr_p, temperature=temp
                        )
                    except Exception:
                        ok_llm, llm_reply = False, ""

                    if not ok_llm or not str(llm_reply).strip():
                        continue

                    cleaned_llm, _ = scrub_watermarks(
                        strip_llm_artifacts(str(llm_reply))
                    )
                    if _VULGAR_SLANG_RE.search(cleaned_llm):
                        continue
                    # Post-clean leftover AI tells & grammar glitches without hurting natural LLM flow
                    polished, _ = cls._humanize_paragraph_deterministic(
                        cleaned_llm,
                        tone=norm_tone,
                        strength="balanced",
                        protected_terms=clean_terms,
                    )
                    polished, _ = GrammarChecker.apply_safe_fixes(
                        polished, tone=norm_tone
                    )
                    sem = SemanticGuard.verify_preservation(
                        part, polished, clean_terms, allow_heavy_paraphrase=True
                    )
                    if sem.passed:
                        rep = AIDetector.analyze(polished, allow_ollama_probe=False)
                        contenders.append(
                            (polished, rep["ai_probability"], f"llm_v{v_idx + 1}")
                        )

                llm_contenders = [c for c in contenders if c[2].startswith("llm")]
                if llm_contenders:
                    # Pick LLM candidate with lowest AI score (preferring LLM over deterministic when both pass)
                    best_chunk, _score, _tag = min(llm_contenders, key=lambda x: x[1])
                    hybrid_parts.append(best_chunk)
                    chunk_successes += 1
                else:
                    hybrid_parts.append(det_fallback)

            if chunk_successes > 0:
                curr_text = "".join(hybrid_parts).strip()
                curr_stylo_rep = AIDetector.analyze(curr_text, allow_ollama_probe=False)
                curr_rep = (
                    AIDetector.analyze(curr_text, allow_ollama_probe=True)
                    if allow_ollama_probe
                    else curr_stylo_rep
                )
                pass_history.append(
                    {
                        "stage": "Round 1 Tournament",
                        "ai_score": curr_rep["ai_probability"],
                    }
                )
                candidate_text = curr_text
                used_engine = "hybrid_adversarial_v2"

                # Closed-loop critic rounds (Round 2 & 3) until target < 19.5% AI (Green)
                if (
                    norm_strength in ("balanced", "strong")
                    and curr_rep["ai_probability"] >= 19.5
                ):
                    doc_anchors = SemanticGuard.extract_anchors(
                        scrubbed, clean_terms, include_proper_entities=True
                    )
                    high_lp = bool(
                        (
                            (curr_rep.get("metrics") or {}).get("logprob_top5_rate")
                            or (before_report.get("metrics") or {}).get(
                                "logprob_top5_rate"
                            )
                            or 0.0
                        )
                        >= 0.45
                    )
                    for round_num, ref_temp in ((2, 0.94), (3, 1.02)):
                        if curr_rep["ai_probability"] < 19.5:
                            break
                        flagged = sorted(
                            [
                                s
                                for s in curr_rep.get("sentence_analysis", [])
                                if s.get("ai_score", 0) >= 20.0
                            ],
                            key=lambda item: item.get("ai_score", 0),
                            reverse=True,
                        )[:7]
                        if not flagged:
                            break
                        ref_sys, ref_usr = cls._build_refinement_prompt(
                            flagged, doc_anchors, tone=norm_tone, high_logprob=high_lp
                        )
                        try:
                            ok_ref, ref_reply = cls._invoke_llm(
                                llm_callback, ref_sys, ref_usr, temperature=ref_temp
                            )
                        except Exception:
                            ok_ref, ref_reply = False, ""
                        if not ok_ref or not str(ref_reply).strip():
                            continue
                        ref_clean = strip_llm_artifacts(str(ref_reply))
                        parsed_lines: dict[int, str] = {}
                        fallback_seq: list[str] = []
                        for ln in ref_clean.splitlines():
                            st_ln = ln.strip()
                            if not st_ln:
                                continue
                            m_num = re.match(r"^\s*(\d+)[.)]\s*(.+)$", st_ln)
                            if m_num:
                                parsed_lines[int(m_num.group(1)) - 1] = (
                                    m_num.group(2).strip().strip('"')
                                )
                            else:
                                fallback_seq.append(st_ln.strip('"'))

                        updated_text = candidate_text
                        applied_any = False
                        for f_idx, orig_s in enumerate(flagged):
                            new_raw = parsed_lines.get(f_idx)
                            if new_raw is None and len(fallback_seq) == len(flagged):
                                new_raw = fallback_seq[f_idx]
                            if not new_raw:
                                continue
                            new_raw = strip_llm_artifacts(new_raw)
                            if not new_raw or _VULGAR_SLANG_RE.search(new_raw):
                                continue
                            new_polished, _ = cls._humanize_paragraph_deterministic(
                                new_raw,
                                tone=norm_tone,
                                strength="balanced",
                                protected_terms=clean_terms,
                            )
                            new_polished, _ = GrammarChecker.apply_safe_fixes(
                                new_polished, tone=norm_tone
                            )
                            s_sem = SemanticGuard.verify_preservation(
                                orig_s["text"],
                                new_polished,
                                clean_terms,
                                allow_heavy_paraphrase=True,
                            )
                            if s_sem.passed and orig_s["text"] in updated_text:
                                updated_text = updated_text.replace(
                                    orig_s["text"], new_polished, 1
                                )
                                applied_any = True

                        if applied_any:
                            full_sem = SemanticGuard.verify_preservation(
                                scrubbed,
                                updated_text,
                                clean_terms,
                                allow_heavy_paraphrase=True,
                            )
                            if full_sem.passed:
                                r_stylo = AIDetector.analyze(
                                    updated_text, allow_ollama_probe=False
                                )
                                if (
                                    r_stylo["ai_probability"]
                                    <= curr_stylo_rep["ai_probability"]
                                ):
                                    candidate_text = updated_text
                                    curr_stylo_rep = r_stylo
                                    curr_rep = (
                                        AIDetector.analyze(
                                            updated_text, allow_ollama_probe=True
                                        )
                                        if allow_ollama_probe and round_num == 2
                                        else r_stylo
                                    )
                                    pass_history.append(
                                        {
                                            "stage": f"Round {round_num} Refinement",
                                            "ai_score": curr_rep["ai_probability"],
                                        }
                                    )

                # Final burstiness polish if still above Green (<20%) or flat rhythm
                if curr_rep["ai_probability"] >= 19.5 and norm_strength in (
                    "balanced",
                    "strong",
                ):
                    sculpt_paras = [
                        (
                            " ".join(
                                cls._rebalance_burstiness(split_sentences(pr), "strong")
                            )
                            if (
                                pr.strip()
                                and not re.fullmatch(r"\n\s*\n", pr)
                                and not re.match(r"^\s*(?:#{1,6}\s+|```)", pr)
                            )
                            else pr
                        )
                        for pr in re.split(r"(\n\s*\n)", candidate_text)
                    ]
                    sculpted = "".join(sculpt_paras).strip()
                    sc_sem = SemanticGuard.verify_preservation(
                        scrubbed, sculpted, clean_terms, allow_heavy_paraphrase=True
                    )
                    if sc_sem.passed:
                        sc_rep = AIDetector.analyze(sculpted, allow_ollama_probe=False)
                        if sc_rep["ai_probability"] < curr_stylo_rep["ai_probability"]:
                            candidate_text = sculpted
                            curr_stylo_rep = sc_rep
                            pass_history.append(
                                {
                                    "stage": "Burstiness Polish",
                                    "ai_score": sc_rep["ai_probability"],
                                }
                            )

                orig_sents = split_sentences(scrubbed)
                new_sents = split_sentences(candidate_text)
                all_changes = [
                    {"original": o, "rewritten": n}
                    for o, n in zip(orig_sents, new_sents, strict=False)
                    if o.strip() != n.strip()
                ] or [{"original": scrubbed[:140], "rewritten": candidate_text[:140]}]

                if chunk_successes < chunk_attempts:
                    llm_fallback_reason = (
                        f"{chunk_attempts - chunk_successes} of {chunk_attempts} paragraph(s) "
                        "used deterministic fallback to protect exact factual anchors."
                    )
            else:
                llm_fallback_reason = (
                    "Active AI model did not pass SemanticGuard or was offline; "
                    "used deterministic zero-hallucination engine."
                )

        semantic_check = SemanticGuard.verify_preservation(
            scrubbed,
            candidate_text,
            clean_terms,
            allow_heavy_paraphrase=(used_engine != "deterministic"),
        )
        if not semantic_check.passed:
            # Fall back cleanly to deterministic output if hybrid drifted globally
            det_text = "".join(det_parts).strip()
            det_sem = SemanticGuard.verify_preservation(scrubbed, det_text, clean_terms)
            if det_sem.passed:
                candidate_text = det_text
                semantic_check = det_sem
                used_engine = "deterministic"
                llm_fallback_reason = (
                    llm_fallback_reason or ""
                ) + " Used deterministic rewrite to preserve anchors."
            else:
                candidate_text = scrubbed
                semantic_check = SemanticGuard.verify_preservation(
                    scrubbed, candidate_text, clean_terms
                )
                llm_fallback_reason = (
                    llm_fallback_reason or ""
                ) + " Reverted to clean source to protect anchors."

        candidate_text, gram_fixes_applied = GrammarChecker.apply_safe_fixes(
            candidate_text, tone=norm_tone
        )
        grammar_report = GrammarChecker.analyze(candidate_text, tone=norm_tone)
        paraphrase_originality = PlagiarismChecker.check_originality(
            candidate_text, reference_text=scrubbed, web_results=None
        )
        after_report = AIDetector.analyze(
            candidate_text, allow_ollama_probe=allow_ollama_probe
        )
        if pass_history[-1]["stage"] == "Original":
            pass_history.append(
                {
                    "stage": "Deterministic Pass",
                    "ai_score": after_report["ai_probability"],
                }
            )
        else:
            pass_history[-1]["ai_score"] = after_report["ai_probability"]

        ai_reduction = round(
            before_report["ai_probability"] - after_report["ai_probability"], 1
        )

        return {
            "success": True,
            "engine_used": used_engine,
            "fallback_note": llm_fallback_reason,
            "tone": norm_tone,
            "strength": norm_strength,
            "original_text": raw_text,
            "humanized_text": candidate_text,
            "watermark_stats": wm_stats,
            "semantic_check": asdict(semantic_check),
            "before": before_report,
            "after": after_report,
            "ai_score_reduction": ai_reduction,
            "grammar_summary": {
                "grammar_score": grammar_report["grammar_score"],
                "issue_count": grammar_report["issue_count"],
                "auto_fixed": gram_fixes_applied,
            },
            "paraphrase_originality": {
                "originality_score": paraphrase_originality["originality_score"],
                "source_overlap_pct": paraphrase_originality["similarity_percent"],
                "longest_shared_words": paraphrase_originality["longest_shared_words"],
            },
            "pass_history": pass_history,
            "changes": all_changes[:30],
        }
