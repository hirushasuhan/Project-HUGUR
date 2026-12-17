"""
Local knowledge sources (ADR-002): answer from files on this machine - no network at all.

LocalKnowledge     : keyword search over a directory of .txt/.md files (your notes, offline docs)
CompositeKnowledge : try sources in order (e.g. local first, then network) and return the first valid payload

Both expose the same `query_live_knowledge(topic, max_bytes, lang)` as NetworkPipeline, so they plug
into StatelessAgentCore unchanged. Content still goes through DataVerifier (it is untrusted too: a
downloaded file can contain injected instructions).
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from research.data_verifier import DataVerifier, VerifiedPayload
except ImportError:
    from data_verifier import DataVerifier, VerifiedPayload


class LocalKnowledge:
    def __init__(
        self,
        root: str,
        verifier: Optional[DataVerifier] = None,
        extensions: Tuple[str, ...] = (".txt", ".md"),
        max_file_bytes: int = 2 * 1024 * 1024,
        max_files: int = 2000,
    ):
        self.root = os.path.realpath(root)
        if not os.path.isdir(self.root):
            raise ValueError(f"knowledge directory not found: {root}")
        self.verifier = verifier or DataVerifier()
        self.extensions = tuple(e.lower() for e in extensions)
        self.max_file_bytes = max_file_bytes
        self.max_files = max_files

    def _candidates(self):
        count = 0
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            dirnames[:] = [
                d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))
            ]
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                if not fn.lower().endswith(self.extensions) or os.path.islink(full):
                    continue
                real = os.path.realpath(full)
                if (
                    os.path.commonpath([real, self.root]) != self.root
                ):  # never leave the root
                    continue
                count += 1
                if count > self.max_files:
                    return
                yield real

    def query_live_knowledge(
        self, topic: str, max_bytes: int = 1 << 20, lang: str = "en"
    ) -> VerifiedPayload:
        tokens = [t for t in re.findall(r"\w+", (topic or "").lower()) if len(t) >= 2]
        if not tokens:
            return VerifiedPayload(False, 0.0, "", 0, 0, "Empty topic.", source="local")
        best: Optional[Tuple[int, str]] = None
        for path in self._candidates():
            try:
                with open(path, "rb") as f:
                    text = (
                        f.read(self.max_file_bytes)
                        .decode("utf-8", errors="replace")
                        .lower()
                    )
            except OSError:
                continue
            name = os.path.basename(path).lower()
            score = sum(5 for t in tokens if t in name) + sum(
                min(text.count(t), 20) for t in tokens
            )
            if score > 0 and (best is None or score > best[0]):
                best = (score, path)
        if best is None:
            return VerifiedPayload(
                False,
                0.0,
                "",
                0,
                0,
                "No local document matches this topic.",
                source="local",
            )
        with open(best[1], "rb") as f:
            raw = f.read(min(self.max_file_bytes, max_bytes)).decode(
                "utf-8", errors="replace"
            )
        rel = os.path.relpath(best[1], self.root)
        return self.verifier.sanitize_and_verify(
            raw, max_bytes_allowed=max_bytes, source=f"local:{rel}"
        )


class CompositeKnowledge:
    def __init__(self, sources: Sequence[object]):
        self.sources = list(sources)

    def query_live_knowledge(
        self, topic: str, max_bytes: int = 1 << 20, lang: str = "en"
    ) -> VerifiedPayload:
        reasons: List[str] = []
        for src in self.sources:
            p = src.query_live_knowledge(topic, max_bytes=max_bytes, lang=lang)
            if p.is_valid:
                return p
            reasons.append(f"{p.source or type(src).__name__}: {p.rejection_reason}")
        return VerifiedPayload(
            False,
            0.0,
            "",
            0,
            0,
            " | ".join(reasons) or "No knowledge sources configured.",
        )


_RAG_STOP = frozenset(
    {
        "what",
        "who",
        "when",
        "where",
        "why",
        "how",
        "is",
        "are",
        "was",
        "were",
        "the",
        "and",
        "for",
        "with",
        "about",
        "explain",
        "tell",
        "from",
        "into",
    }
)


def grade_chunk_relevance(query: str, chunk_text: str) -> Tuple[str, float]:
    """Deterministically grades retrieved knowledge against query terms (`RELEVANT`/`AMBIGUOUS`/`IRRELEVANT`)."""
    q_terms = {
        t
        for t in re.findall(r"[a-zA-Z0-9_]{3,}", (query or "").lower())
        if t not in _RAG_STOP
    }
    if not q_terms or not (chunk_text or "").strip():
        return "IRRELEVANT", 0.0
    c_low = chunk_text.lower()
    hits = sum(1 for t in q_terms if t in c_low)
    ratio = round(hits / len(q_terms), 3)
    if ratio >= 0.55:
        return "RELEVANT", ratio
    if ratio >= 0.25:
        return "AMBIGUOUS", ratio
    return "IRRELEVANT", ratio


class CorrectiveRAGRetriever:
    """Corrective RAG (CRAG) pipeline: retrieve locally -> grade -> rewrite -> air-gap-gated fallback."""

    def __init__(
        self,
        local_source: LocalKnowledge,
        web_fallback_fn: Optional[
            Callable[[str], Tuple[bool, str, List[Dict[str, str]]]]
        ] = None,
    ) -> None:
        self.local_source = local_source
        self.web_fallback_fn = web_fallback_fn

    def retrieve(self, query: str, max_bytes: int = 1 << 20) -> Dict[str, Any]:
        payload = self.local_source.query_live_knowledge(query, max_bytes=max_bytes)
        text = getattr(payload, "sanitized_text", "") or ""
        verdict, score = (
            grade_chunk_relevance(query, text)
            if payload.is_valid
            else ("IRRELEVANT", 0.0)
        )

        rewritten = ""
        if verdict != "RELEVANT":
            core_terms = [
                t
                for t in re.findall(r"[a-zA-Z0-9_]{3,}", (query or "").lower())
                if t not in _RAG_STOP
            ]
            rewritten = " ".join(core_terms[:4])
            if rewritten and rewritten != query.strip().lower():
                retry_p = self.local_source.query_live_knowledge(
                    rewritten, max_bytes=max_bytes
                )
                retry_txt = getattr(retry_p, "sanitized_text", "") or ""
                r_verdict, r_score = (
                    grade_chunk_relevance(rewritten, retry_txt)
                    if retry_p.is_valid
                    else ("IRRELEVANT", 0.0)
                )
                if r_score > score:
                    payload, text, verdict, score = (
                        retry_p,
                        retry_txt,
                        r_verdict,
                        r_score,
                    )

        if verdict == "RELEVANT" and payload.is_valid:
            return {
                "mode": "local",
                "verdict": verdict,
                "score": score,
                "text": text,
                "source": payload.source,
                "rewritten_query": rewritten,
                "citations": [],
            }

        # Fallback to web search ONLY if callable is supplied (caller enforces is_internet_enabled air-gap gate)
        if self.web_fallback_fn is not None:
            ok_w, ctx_w, cites_w = self.web_fallback_fn(rewritten or query)
            if ok_w and ctx_w:
                return {
                    "mode": "web_fallback",
                    "verdict": "FALLBACK",
                    "score": score,
                    "text": ctx_w,
                    "source": "web_fallback",
                    "rewritten_query": rewritten,
                    "citations": cites_w,
                }

        if payload.is_valid and verdict == "AMBIGUOUS":
            return {
                "mode": "local_ambiguous",
                "verdict": verdict,
                "score": score,
                "text": text,
                "source": payload.source,
                "rewritten_query": rewritten,
                "citations": [],
            }
        return {
            "mode": "insufficient_evidence",
            "verdict": "IRRELEVANT",
            "score": 0.0,
            "text": "",
            "source": "",
            "rewritten_query": rewritten,
            "citations": [],
        }


def diagnose_rag_failure(symptom: str) -> Dict[str, Any]:
    """RAG Failure Diagnostics Clinic: classifies pipeline failures and returns structural fixes."""
    low = (symptom or "").lower()
    patterns = [
        (
            "chunk_boundary_split",
            (
                "cut off",
                "half",
                "split",
                "table broken",
                "missing sentence",
                "chunk size",
            ),
            "Switch from fixed char cuts to heading/function-aware chunking with 15% overlap.",
        ),
        (
            "retrieval_zero_hit",
            (
                "not found",
                "empty",
                "zero results",
                "no documents",
                "synonym",
                "keyword",
            ),
            "Add query term expansion / rewrite + hybrid BM25 + semantic scoring before generation.",
        ),
        (
            "context_dilution",
            (
                "lost in middle",
                "buried",
                "ignored error",
                "too many chunks",
                "noisy logs",
            ),
            "Apply SmartCrusher anomaly-preserving compaction and restrict top-K to K<=5 graded chunks.",
        ),
        (
            "citation_mismatch",
            ("wrong citation", "stale link", "hallucinated source", "unrelated url"),
            "Enforce post-generation topical citation overlap filter and nonce-isolated <search_results>.",
        ),
    ]
    matched = [
        {"pattern": pid, "structural_fix": fix}
        for pid, kws, fix in patterns
        if any(kw in low for kw in kws)
    ]
    if not matched:
        matched = [
            {
                "pattern": "retrieval_grading_gap",
                "structural_fix": "Enable CorrectiveRAGRetriever chunk grading before context injection.",
            }
        ]
    return {"symptom": symptom, "diagnoses": matched}
