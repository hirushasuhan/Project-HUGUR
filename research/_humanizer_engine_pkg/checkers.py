"""Grammar and plagiarism checkers for humanizer_engine."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from research._humanizer_engine_pkg.text_utils import (
    _VULGAR_SLANG_RE,
    CONTRACTIONS_MAP,
    _make_case_replacer,
    _match_case,
    invoke_llm_callback,
    split_sentences,
    tokenize_words,
)

_log = logging.getLogger("research.humanizer_engine")


class GrammarChecker:
    """Rule-based + optional LLM-assisted English grammar, concord & mechanics checker."""

    _PLURAL_QUANTIFIERS = "two|three|four|five|six|seven|eight|nine|ten|several|many|multiple|dozens|hundreds|millions|numerous|few"
    _AN_TO_A_EXC = ("hour", "honest", "honor", "honour", "heir")
    _A_TO_AN_EXC = (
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

    @classmethod
    def apply_safe_fixes(cls, text: str, tone: str = "standard") -> tuple[str, int]:
        """Apply conservative, meaning-safe grammar and mechanics fixes."""
        if not text or not text.strip():
            return text, 0
        fixes = 0
        out = text

        # 1. Fix repeated adjacent words ("the the", "and and")
        dup_rx = re.compile(r"\b([A-Za-z]{2,})\s+\1\b", re.IGNORECASE)
        out, n_dup = dup_rx.subn(r"\1", out)
        fixes += n_dup

        # 2. Fix "the both <noun>" artifact
        out, n_tb = re.subn(r"\bthe\s+both\b", "both", out, flags=re.IGNORECASE)
        fixes += n_tb

        # 3. Fix existential plural concord ("there's three species" -> "there are three species")
        concord_rx = re.compile(
            rf"\b(there|here)(?:'s|\s+is)\s+({cls._PLURAL_QUANTIFIERS})\b",
            re.IGNORECASE,
        )
        out, n_conc = concord_rx.subn(
            lambda m: f"{m.group(1)} are {m.group(2)}",
            out,
        )
        fixes += n_conc

        # 4. Fix obvious pronoun + verb concord ("they is", "we was", "he/she/it don't")
        for pat, rep in (
            (r"\b(they|we|you)\s+is\b", r"\1 are"),
            (r"\b(they|we|you)\s+was\b", r"\1 were"),
            (r"\b(they|we|you)\s+has\b", r"\1 have"),
            (r"\b(he|she|it)\s+are\b", r"\1 is"),
            (r"\b(he|she|it)\s+were\b", r"\1 was"),
            (r"\b(he|she|it)\s+have\b", r"\1 has"),
        ):
            out, n_pv = re.subn(pat, rep, out, flags=re.IGNORECASE)
            fixes += n_pv

        # 5. Fix indefinite articles a/an
        def _fix_art(m: re.Match[str]) -> str:
            nonlocal fixes
            art, nxt = m.group(1), m.group(2)
            low = nxt.lower()
            is_vowel = low[0] in "aeiou" and not any(
                low.startswith(p) for p in cls._A_TO_AN_EXC
            )
            if any(low.startswith(p) for p in cls._AN_TO_A_EXC):
                is_vowel = True
            target = "an" if is_vowel else "a"
            if art[0].isupper():
                target = target.capitalize()
            if target != art:
                fixes += 1
            return f"{target} {nxt}"

        out = re.sub(r"\b(an?)\s+([A-Za-z][A-Za-z-]*)\b", _fix_art, out)

        # 6. Punctuation spacing & sentence start capitalization
        out, n_sp = re.subn(r"[ \t]+([,.;:!?])", r"\1", out)
        fixes += n_sp
        out = re.sub(r"([.!?])([A-Za-z])", r"\1 \2", out)

        def _cap_sent(m: re.Match[str]) -> str:
            nonlocal fixes
            fixes += 1
            return f"{m.group(1)}{m.group(2).upper()}"

        out = re.sub(r"(^|[.!?]\s+)([a-z])", _cap_sent, out)

        if tone in ("academic", "technical"):
            for full_form, short_form in CONTRACTIONS_MAP.items():
                rx_short = re.compile(rf"\b{re.escape(short_form)}\b", re.IGNORECASE)
                if rx_short.search(out):
                    out, n_c = rx_short.subn(_make_case_replacer(full_form), out)
                    fixes += n_c

        out = re.sub(r"[ \t]{2,}", " ", out).strip()
        return out, fixes

    @classmethod
    def analyze(
        cls,
        text: str,
        tone: str = "standard",
        llm_callback: Callable[..., tuple[bool, str]] | None = None,
    ) -> dict[str, Any]:
        """Inspect text for grammar, agreement, mechanics, and register issues."""
        raw = (text or "").strip()
        if not raw:
            return {
                "success": False,
                "error": "Input text is empty.",
                "grammar_score": 0.0,
                "issue_count": 0,
                "verdict": "No Text",
                "risk_level": "mixed",
                "issues": [],
                "corrected_text": "",
                "auto_fix_count": 0,
            }

        issues: list[dict[str, str]] = []

        # Rule 1: Subject-verb concord checks
        for rx, msg in (
            (
                re.compile(
                    rf"\b(?:there|here)(?:'s|\s+is)\s+(?:{cls._PLURAL_QUANTIFIERS})\b",
                    re.IGNORECASE,
                ),
                "Plural noun phrase paired with singular 'there's / there is' — use 'there are'.",
            ),
            (
                re.compile(r"\b(?:they|we|you)\s+(?:is|was|has)\b", re.IGNORECASE),
                "Plural pronoun paired with singular verb ('is/was/has').",
            ),
            (
                re.compile(r"\b(?:he|she|it)\s+(?:are|were|have)\b", re.IGNORECASE),
                "Singular third-person pronoun paired with plural verb.",
            ),
        ):
            for m in rx.finditer(raw):
                issues.append(
                    {
                        "rule": "Subject-Verb Agreement",
                        "severity": "error",
                        "original": m.group(0),
                        "suggestion": re.sub(
                            r"(?:'s|\bis)\b",
                            " are",
                            m.group(0),
                            count=1,
                            flags=re.IGNORECASE,
                        ),
                        "message": msg,
                    }
                )

        # Rule 2: Indefinite article a/an mismatch
        for m in re.finditer(r"\b(an?)\s+([A-Za-z][A-Za-z-]*)\b", raw):
            art, nxt = m.group(1), m.group(2)
            low = nxt.lower()
            is_vowel = low[0] in "aeiou" and not any(
                low.startswith(p) for p in cls._A_TO_AN_EXC
            )
            if any(low.startswith(p) for p in cls._AN_TO_A_EXC):
                is_vowel = True
            expected = (
                ("An" if art[0].isupper() else "an")
                if is_vowel
                else ("A" if art[0].isupper() else "a")
            )
            if art.lower() != expected.lower():
                issues.append(
                    {
                        "rule": "Article Usage (a / an)",
                        "severity": "error",
                        "original": m.group(0),
                        "suggestion": f"{expected} {nxt}",
                        "message": f"Use '{expected}' before '{nxt}'.",
                    }
                )

        # Rule 3: Repeated consecutive words
        for m in re.finditer(r"\b([A-Za-z]{2,})\s+\1\b", raw, re.IGNORECASE):
            issues.append(
                {
                    "rule": "Repeated Word",
                    "severity": "warning",
                    "original": m.group(0),
                    "suggestion": m.group(1),
                    "message": f"Duplicate consecutive word '{m.group(1)}'.",
                }
            )

        # Rule 4: Lowercase sentence start
        for m in re.finditer(r"(?:^|[.!?]\s+)([a-z][A-Za-z]{1,20})", raw):
            issues.append(
                {
                    "rule": "Capitalization",
                    "severity": "warning",
                    "original": m.group(0).strip(),
                    "suggestion": m.group(1).capitalize(),
                    "message": "Sentence should start with a capital letter.",
                }
            )

        # Rule 5: Spacing before punctuation or missing space after punctuation
        for m in re.finditer(r"\S+[ \t]+[,.;:!?]", raw):
            issues.append(
                {
                    "rule": "Punctuation Spacing",
                    "severity": "style",
                    "original": m.group(0),
                    "suggestion": re.sub(r"[ \t]+([,.;:!?])", r"\1", m.group(0)),
                    "message": "Remove extra space before punctuation mark.",
                }
            )

        # Rule 6: Register / slang / contraction warnings
        for m in _VULGAR_SLANG_RE.finditer(raw):
            issues.append(
                {
                    "rule": "Register / Slang",
                    "severity": "error",
                    "original": m.group(0),
                    "suggestion": "(replace with neutral wording)",
                    "message": "Avoid informal slang or profanity in standard/academic prose.",
                }
            )
        if tone in ("academic", "technical"):
            for full_form, short_form in list(CONTRACTIONS_MAP.items())[:14]:
                for m in re.finditer(
                    rf"\b{re.escape(short_form)}\b", raw, re.IGNORECASE
                ):
                    issues.append(
                        {
                            "rule": "Academic Register",
                            "severity": "style",
                            "original": m.group(0),
                            "suggestion": _match_case(m.group(0), full_form),
                            "message": f"Expand contraction '{m.group(0)}' to '{full_form}' in {tone} writing.",
                        }
                    )

        # Deduplicate issues preserving order
        dedup: list[dict[str, str]] = []
        seen_keys = set()
        for it in issues:
            k = (it["rule"], it["original"].lower())
            if k not in seen_keys:
                seen_keys.add(k)
                dedup.append(it)

        corrected, fix_count = cls.apply_safe_fixes(raw, tone=tone)

        # Optional LLM review for subtle comma splices or missing prepositions (only short texts/first 2500 chars)
        if llm_callback is not None and len(raw) <= 6000 and len(dedup) < 8:
            sys_p = (
                "You are an English copy-editor. Check the user text ONLY for genuine grammar, tense, comma-splice, "
                "or subject-verb mistakes. Return a JSON array of up to 4 objects with keys: "
                "rule, original, suggestion, message. If there are no real errors, return []. Output JSON ONLY."
            )
            try:
                ok_g, rep_g = invoke_llm_callback(llm_callback, sys_p, raw[:2500], 0.1)
                if ok_g and "[" in str(rep_g):
                    m_json = re.search(r"\[[\s\S]*\]", str(rep_g))
                    if m_json:
                        arr = json.loads(m_json.group(0))
                        if isinstance(arr, list):
                            for item in arr[:4]:
                                if (
                                    isinstance(item, dict)
                                    and item.get("original")
                                    and item.get("suggestion")
                                ):
                                    orig_sn = str(item["original"]).strip()
                                    if (
                                        orig_sn in raw
                                        and orig_sn != str(item["suggestion"]).strip()
                                    ):
                                        k = ("LLM Grammar", orig_sn.lower())
                                        if k not in seen_keys:
                                            seen_keys.add(k)
                                            dedup.append(
                                                {
                                                    "rule": str(
                                                        item.get("rule")
                                                        or "Grammar / Syntax"
                                                    ),
                                                    "severity": "warning",
                                                    "original": orig_sn,
                                                    "suggestion": str(
                                                        item["suggestion"]
                                                    ).strip(),
                                                    "message": str(
                                                        item.get("message")
                                                        or "Suggested grammar improvement."
                                                    ),
                                                }
                                            )
            except Exception as exc:
                _log.debug("LLM grammar check fallback failed: %s", exc)

        err_weight = sum(
            8.0
            if it["severity"] == "error"
            else (4.5 if it["severity"] == "warning" else 2.0)
            for it in dedup
        )
        word_cnt = max(len(tokenize_words(raw)), 1)
        norm_penalty = err_weight * min(1.3, 120.0 / max(word_cnt, 40))
        grammar_score = round(max(12.0, min(100.0, 100.0 - norm_penalty)), 1)

        if grammar_score >= 88.0:
            verdict, risk = "Clean Grammar", "human"
        elif grammar_score >= 68.0:
            verdict, risk = "Minor Issues Found", "mixed"
        else:
            verdict, risk = "Needs Grammar Fixes", "ai"

        return {
            "success": True,
            "grammar_score": grammar_score,
            "issue_count": len(dedup),
            "verdict": verdict,
            "risk_level": risk,
            "issues": dedup[:25],
            "corrected_text": corrected,
            "auto_fix_count": fix_count,
        }


# ---------------------------------------------------------------------------
# 10. Plagiarism & Originality Checker (N-Gram Shingling + Web Match)
# ---------------------------------------------------------------------------


class PlagiarismChecker:
    """Checks verbatim & near-paraphrase overlap against source text and live web snippets."""

    @staticmethod
    def _word_shingles(text: str, n: int = 5) -> set:
        toks = [w.lower() for w in tokenize_words(text)]
        if len(toks) < n:
            return {" ".join(toks)} if toks else set()
        return {" ".join(toks[i : i + n]) for i in range(len(toks) - n + 1)}

    @staticmethod
    def _longest_common_word_run(text_a: str, text_b: str) -> int:
        wa = [w.lower() for w in tokenize_words(text_a)]
        wb = [w.lower() for w in tokenize_words(text_b)]
        if not wa or not wb:
            return 0
        wb_index: dict[str, list[int]] = {}
        for j, w in enumerate(wb):
            wb_index.setdefault(w, []).append(j)
        best = 0
        prev_row: dict[int, int] = {}
        for w in wa:
            curr_row: dict[int, int] = {}
            for j in wb_index.get(w, ()):
                val = prev_row.get(j - 1, 0) + 1
                curr_row[j] = val
                if val > best:
                    best = val
            prev_row = curr_row
        return best

    @classmethod
    def extract_search_queries(cls, text: str, max_queries: int = 3) -> list[str]:
        """Select representative distinctive sentences/phrases for web originality checks."""
        sents = split_sentences(text)
        candidates: list[tuple[int, str]] = []
        for s in sents:
            words = tokenize_words(s)
            if len(words) >= 8:
                # Middle distinctive 9-word window avoids leading transitions
                start = min(2, max(0, len(words) - 9))
                phrase = " ".join(words[start : start + 9])
                candidates.append((len(words), phrase))
        if not candidates:
            words = tokenize_words(text)
            if len(words) >= 5:
                return [" ".join(words[:9])]
            return []
        # Evenly spread across document
        if len(candidates) <= max_queries:
            return [c[1] for c in candidates]
        step = len(candidates) / max_queries
        return [candidates[int(i * step)][1] for i in range(max_queries)]

    @classmethod
    def check_originality(
        cls,
        text: str,
        reference_text: str = "",
        web_results: list[dict[str, Any]] | None = None,
        web_checked: bool = False,
        status_note: str | None = None,
    ) -> dict[str, Any]:
        """Score originality using 4/5-gram shingling, longest matching phrase, and optional web snippets."""
        raw = (text or "").strip()
        if not raw:
            return {
                "success": False,
                "error": "Input text is empty.",
                "originality_score": 0.0,
                "similarity_percent": 0.0,
                "risk_level": "mixed",
                "verdict": "No Text",
                "web_checked": False,
                "matched_sources": [],
                "flagged_passages": [],
                "longest_shared_words": 0,
                "status_note": status_note or "",
            }

        sh5_main = cls._word_shingles(raw, n=5)
        sh4_main = cls._word_shingles(raw, n=4)
        sents = split_sentences(raw)

        sim_scores: list[float] = []
        longest_run = 0
        matched_sources: list[dict[str, Any]] = []
        flagged_passages: list[dict[str, Any]] = []

        # 1. Reference / Source text comparison (Paraphrase uniqueness)
        ref_clean = (reference_text or "").strip()
        if ref_clean and ref_clean != raw:
            sh5_ref = cls._word_shingles(ref_clean, n=5)
            sh4_ref = cls._word_shingles(ref_clean, n=4)
            ov5 = len(sh5_main & sh5_ref) / max(len(sh5_main), 1)
            ov4 = len(sh4_main & sh4_ref) / max(len(sh4_main), 1)
            ref_sim = round(min(100.0, (0.65 * ov5 + 0.35 * ov4) * 100.0), 1)
            longest_run = max(longest_run, cls._longest_common_word_run(raw, ref_clean))
            sim_scores.append(ref_sim)
            if ref_sim >= 5.0:
                shared_phrases = sorted(list(sh5_main & sh5_ref))[:4]
                matched_sources.append(
                    {
                        "title": "Source Input Overlap (Paraphrase Distance)",
                        "url": "",
                        "similarity_pct": ref_sim,
                        "snippet": "Verbatim overlap between original source and rewritten output.",
                        "matched_phrases": shared_phrases,
                    }
                )

        # 2. Live Web snippet matching (if web_results supplied by bridge)
        if web_results:
            by_url: dict[str, dict[str, Any]] = {}
            all_web_sh4 = set()
            all_web_sh5 = set()
            for item in web_results:
                snip = str(item.get("snippet") or item.get("body") or "").strip()
                title = str(item.get("title") or "Web Match").strip()
                url = str(item.get("url") or "").strip()
                if not snip:
                    continue
                sh5_w = cls._word_shingles(snip, n=5)
                sh4_w = cls._word_shingles(snip, n=4)
                all_web_sh5 |= sh5_w
                all_web_sh4 |= sh4_w
                hit5 = sh5_main & sh5_w
                hit4 = sh4_main & sh4_w
                run_w = cls._longest_common_word_run(raw, snip)
                longest_run = max(longest_run, run_w)
                if hit4 or run_w >= 5:
                    pct = round(
                        min(
                            100.0,
                            max((len(hit4) / max(len(sh4_w), 1)) * 100.0, run_w * 4.5),
                        ),
                        1,
                    )
                    key = url or title
                    prev = by_url.get(key)
                    if not prev or pct > prev["similarity_pct"]:
                        by_url[key] = {
                            "title": title,
                            "url": url,
                            "similarity_pct": pct,
                            "snippet": snip[:220],
                            "matched_phrases": sorted(list(hit5 or hit4))[:4],
                        }
            if all_web_sh4:
                cov5 = len(sh5_main & all_web_sh5) / max(len(sh5_main), 1)
                cov4 = len(sh4_main & all_web_sh4) / max(len(sh4_main), 1)
                web_sim = round(min(100.0, (0.60 * cov5 + 0.40 * cov4) * 140.0), 1)
                sim_scores.append(web_sim)
            matched_sources.extend(
                sorted(
                    by_url.values(), key=lambda x: x["similarity_pct"], reverse=True
                )[:6]
            )

            for idx, s in enumerate(sents):
                s_sh4 = cls._word_shingles(s, n=4)
                if s_sh4 and (s_sh4 & all_web_sh4):
                    ov = round(len(s_sh4 & all_web_sh4) / max(len(s_sh4), 1) * 100.0, 1)
                    flagged_passages.append(
                        {
                            "index": idx,
                            "text": s,
                            "overlap_pct": ov,
                            "reason": "Matched phrase against live web results",
                        }
                    )

        # 3. Internal boilerplate / repeated phrase self-check (always runs locally)
        if not ref_clean and not web_results:
            toks = [w.lower() for w in tokenize_words(raw)]
            sh5_list = [" ".join(toks[i : i + 5]) for i in range(max(0, len(toks) - 4))]
            dup_cnt = len(sh5_list) - len(set(sh5_list))
            internal_dup = round(
                min(100.0, (dup_cnt / max(len(sh5_list), 1)) * 100.0), 1
            )
            sim_scores.append(internal_dup)

        similarity_pct = round(max(sim_scores) if sim_scores else 0.0, 1)
        originality_score = round(max(0.0, min(100.0, 100.0 - similarity_pct)), 1)

        if similarity_pct >= 35.0:
            verdict, risk = "High Overlap / Plagiarism Risk", "ai"
        elif similarity_pct >= 15.0:
            verdict, risk = "Moderate Similarity", "mixed"
        else:
            verdict, risk = "High Originality", "human"

        return {
            "success": True,
            "originality_score": originality_score,
            "similarity_percent": similarity_pct,
            "risk_level": risk,
            "verdict": verdict,
            "web_checked": bool(web_checked),
            "matched_sources": matched_sources[:8],
            "flagged_passages": flagged_passages[:12],
            "longest_shared_words": longest_run,
            "status_note": status_note
            or (
                "Checked live web sources + n-gram shingling."
                if web_checked
                else "Checked n-gram shingling locally (enable Internet for live web match)."
            ),
        }
