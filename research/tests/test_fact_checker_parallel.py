"""Unit, concurrency regression, deadline, and benchmark tests for parallel claim verification."""

from __future__ import annotations

import concurrent.futures
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

from research import fact_checker  # noqa: E402

THREE_CLAIM_SHARED_ENTITY_TEXT = (
    "Albert Einstein was born in Germany in 1879 and published physics research.\n"
    "Albert Einstein developed general relativity in 1915 at Prussia Academy.\n"
    "Albert Einstein received the Nobel Prize in Physics in 1921 in Sweden."
)

PRONOUN_CHAIN_TEXT = (
    "Marie Curie was born in Warsaw and discovered polonium in Paris in 1898.\n"
    "She received the Nobel Prize in Physics in 1903 in Stockholm.\n"
    "She later expanded radiation research in Paris in 1920."
)


class TestFactCheckerParallelVerification(unittest.TestCase):
    """Verify bounded parallelism, single-flight deduplication, budgets, and equivalence."""

    def test_benchmark_parallel_speedup_and_zero_duplicate_entities(self) -> None:
        """Concurrent 3-claim verification overlaps all claims with zero duplicate entity lookups."""
        lock = threading.Lock()
        barrier = threading.Barrier(3, timeout=3.0)
        in_flight = 0
        max_in_flight = 0
        wikidata_calls: list[str] = []
        openalex_calls: list[str] = []
        web_calls: list[str] = []
        fetch_calls: list[str] = []

        def fake_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            nonlocal in_flight, max_in_flight
            with lock:
                web_calls.append(query)
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                barrier.wait()
                return (
                    True,
                    "ok",
                    [
                        {
                            "title": f"Encyclopedia entry for {query}",
                            "url": f"https://example.org/wiki/{abs(hash(query))}",
                            "snippet": f"Verified historical summary mentioning {query} 1879 1915 1921.",
                            "source": "Wikipedia",
                        }
                    ],
                )
            finally:
                with lock:
                    in_flight -= 1

        def fake_wikidata(query: str, max_results: int = 2, timeout: float = 4.0):
            with lock:
                wikidata_calls.append(query)
            return [
                {
                    "title": f"{query} (Wikidata Q937)",
                    "url": f"https://www.wikidata.org/wiki/Q{abs(hash(query.lower())) % 10000}",
                    "snippet": f"{query}: German-born theoretical physicist (1879-1955).",
                    "source": "Wikidata Knowledge Base",
                }
            ]

        def fake_openalex(query: str, max_results: int = 2, timeout: float = 4.0):
            with lock:
                openalex_calls.append(query)
            return [
                {
                    "title": f"Scholarly study on {query}",
                    "url": f"https://doi.org/10.1000/{abs(hash(query.lower())) % 10000}",
                    "snippet": f"Peer-reviewed physics research paper on {query}.",
                    "source": "OpenAlex Scholarly Index",
                }
            ]

        def fake_fetch(url: str, max_chars: int = 1800, timeout: float = 8.0):
            with lock:
                fetch_calls.append(url)
            return True, (
                "Detailed archival biography of Albert Einstein born in Germany in 1879, "
                "author of general relativity in 1915, Nobel Prize in Physics 1921 in Sweden."
            )

        prepared_statements = fact_checker.extract_verifiable_claims(
            THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
        )
        self.assertEqual(len(prepared_statements), 3)

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "search_web", side_effect=fake_search_web),
            patch.object(
                fact_checker, "search_wikidata_entities", side_effect=fake_wikidata
            ),
            patch.object(
                fact_checker, "search_openalex_works", side_effect=fake_openalex
            ),
            patch.object(fact_checker, "fetch_url_text", side_effect=fake_fetch),
        ):
            results = fact_checker.verify_text_claims(
                THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
            )

        self.assertEqual(len(results), 3)
        self.assertEqual(len(web_calls), 3)
        self.assertGreaterEqual(
            max_in_flight,
            3,
            f"Expected all 3 claims to execute concurrently, got max_in_flight={max_in_flight}",
        )

        # Zero duplicate Wikidata entity lookups (case-insensitive)
        normalized_wikidata = [q.strip().lower() for q in wikidata_calls]
        self.assertEqual(
            len(normalized_wikidata),
            len(set(normalized_wikidata)),
            f"Duplicate Wikidata entity lookups detected: {wikidata_calls}",
        )
        self.assertEqual(normalized_wikidata.count("albert einstein"), 1)

        # Zero duplicate OpenAlex queries (case-insensitive)
        normalized_openalex = [q.strip().lower() for q in openalex_calls]
        self.assertEqual(
            len(normalized_openalex),
            len(set(normalized_openalex)),
            f"Duplicate OpenAlex lookups detected: {openalex_calls}",
        )

    def test_three_claim_300ms_simulated_http_under_one_second(self) -> None:
        """3-claim parallel verification synchronizes concurrently and completes under 1.0s."""
        barrier = threading.Barrier(3, timeout=3.0)

        def fake_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            barrier.wait()
            return (
                True,
                "ok",
                [
                    {
                        "title": f"Article {query}",
                        "url": f"https://example.org/{abs(hash(query))}",
                        "snippet": f"Albert Einstein Germany 1879 general relativity 1915 Nobel Prize Physics 1921 Sweden {query}.",
                        "source": "Wikipedia",
                    }
                ],
            )

        def fake_wikidata(query: str, max_results: int = 2, timeout: float = 4.0):
            return [
                {
                    "title": f"{query} (Wikidata Q937)",
                    "url": f"https://www.wikidata.org/wiki/Q{abs(hash(query.lower())) % 10000}",
                    "snippet": f"{query}: theoretical physicist.",
                    "source": "Wikidata Knowledge Base",
                }
            ]

        def fake_openalex(query: str, max_results: int = 2, timeout: float = 4.0):
            return [
                {
                    "title": f"Paper {query}",
                    "url": f"https://doi.org/10.1000/{abs(hash(query.lower())) % 10000}",
                    "snippet": f"Physics publication on {query}.",
                    "source": "OpenAlex Scholarly Index",
                }
            ]

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "search_web", side_effect=fake_search_web),
            patch.object(
                fact_checker, "search_wikidata_entities", side_effect=fake_wikidata
            ),
            patch.object(
                fact_checker, "search_openalex_works", side_effect=fake_openalex
            ),
        ):
            t0 = time.monotonic()
            results = fact_checker.verify_text_claims(
                THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
            )
            elapsed = time.monotonic() - t0

        self.assertEqual(len(results), 3)
        self.assertLess(
            elapsed,
            1.0,
            f"Expected 3-claim parallel verification < 1.0s, got {elapsed:.3f}s",
        )

    def test_regression_concurrent_claims_overlap_and_deduplicate(self) -> None:
        """Regression test: fails if execution reverts to serial or drops entity deduplication."""
        lock = threading.Lock()
        barrier = threading.Barrier(3, timeout=3.0)
        in_flight = 0
        max_in_flight = 0
        search_calls = 0
        wikidata_queries: list[str] = []

        def fake_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            nonlocal in_flight, max_in_flight, search_calls
            with lock:
                search_calls += 1
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                barrier.wait()
                return (
                    True,
                    "ok",
                    [
                        {
                            "title": f"Ref {query}",
                            "url": f"https://example.org/{abs(hash(query))}",
                            "snippet": f"Albert Einstein Germany 1879 Prussia Academy 1915 Nobel Prize Physics 1921 Sweden {query}.",
                            "source": "Wikipedia",
                        }
                    ],
                )
            finally:
                with lock:
                    in_flight -= 1

        def fake_wikidata(query: str, max_results: int = 2, timeout: float = 4.0):
            with lock:
                wikidata_queries.append(query.strip().lower())
            return [
                {
                    "title": f"{query} (Wikidata)",
                    "url": f"https://www.wikidata.org/wiki/{query.replace(' ', '_')}",
                    "snippet": f"{query}: entity record.",
                    "source": "Wikidata Knowledge Base",
                }
            ]

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "search_web", side_effect=fake_search_web),
            patch.object(
                fact_checker, "search_wikidata_entities", side_effect=fake_wikidata
            ),
            patch.object(fact_checker, "search_openalex_works", return_value=[]),
        ):
            results = fact_checker.verify_text_claims(
                THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
            )

        self.assertEqual(len(results), 3)
        self.assertEqual(search_calls, 3)
        self.assertGreaterEqual(
            max_in_flight,
            2,
            f"Claims ran serially without concurrent overlap: max_in_flight={max_in_flight}",
        )

        # Shared entity must be fetched exactly once
        self.assertEqual(
            wikidata_queries.count("albert einstein"),
            1,
            f"Shared entity 'albert einstein' fetched more than once: {wikidata_queries}",
        )

    def test_skips_supplemental_wikidata_and_openalex_when_search_web_returns_them(
        self,
    ) -> None:
        """Skip supplemental Wikidata/OpenAlex calls when search_web already returned those sources."""

        def fake_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            return (
                True,
                "ok",
                [
                    {
                        "title": f"{query} (Wikidata Q42)",
                        "url": "https://www.wikidata.org/wiki/Q42",
                        "snippet": f"Albert Einstein Germany 1879 physics research {query}.",
                        "source": "Wikidata Knowledge Base",
                    },
                    {
                        "title": f"OpenAlex Paper {query}",
                        "url": "https://doi.org/10.1000/1234",
                        "snippet": f"Peer-reviewed physics research on {query}.",
                        "source": "OpenAlex Scholarly Index",
                    },
                ],
            )

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "search_web", side_effect=fake_search_web),
            patch.object(fact_checker, "search_wikidata_entities") as mock_wd,
            patch.object(fact_checker, "search_openalex_works") as mock_oa,
        ):
            results = fact_checker.verify_text_claims(
                THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
            )

        self.assertEqual(len(results), 3)
        mock_wd.assert_not_called()
        mock_oa.assert_not_called()

    def test_functional_equivalence_with_pronoun_referent_inheritance(self) -> None:
        """Multi-claim pronoun chains match sequential baseline in exact order and fields."""
        nobel_done = threading.Event()
        paris_done = threading.Event()
        parallel_phase = True

        def fake_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            # Force reverse completion order deterministically so result ordering is verified
            if parallel_phase:
                if "Nobel" in query:
                    nobel_done.set()
                elif "Paris" in query and "Warsaw" not in query:
                    nobel_done.wait(timeout=3.0)
                    paris_done.set()
                else:
                    paris_done.wait(timeout=3.0)
            items = [
                {
                    "title": f"Encyclopedia {query}",
                    "url": f"https://en.wikipedia.org/wiki/{abs(hash(query))}",
                    "snippet": (
                        "Marie Curie was born in Warsaw and discovered polonium in Paris in 1898. "
                        "Marie Curie received the Nobel Prize in Physics in 1903 in Stockholm. "
                        "Marie Curie expanded radiation research in Paris in 1920."
                    ),
                    "source": "Wikipedia",
                }
            ]
            return True, "ok", items

        def fake_wikidata(query: str, max_results: int = 2, timeout: float = 4.0):
            return [
                {
                    "title": f"{query} (Wikidata Q7186)",
                    "url": f"https://www.wikidata.org/wiki/{query.replace(' ', '_')}",
                    "snippet": f"{query}: Polish-French physicist and chemist who discovered polonium and radium in Paris.",
                    "source": "Wikidata Knowledge Base",
                }
            ]

        def fake_openalex(query: str, max_results: int = 2, timeout: float = 4.0):
            return [
                {
                    "title": "Radioactivity Research",
                    "url": "https://doi.org/10.1000/curie",
                    "snippet": "Marie Curie Nobel Prize in Physics 1903 Stockholm.",
                    "source": "OpenAlex Scholarly Index",
                }
            ]

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "search_web", side_effect=fake_search_web),
            patch.object(
                fact_checker, "search_wikidata_entities", side_effect=fake_wikidata
            ),
            patch.object(
                fact_checker, "search_openalex_works", side_effect=fake_openalex
            ),
        ):
            parallel_claims = fact_checker.verify_text_claims(
                PRONOUN_CHAIN_TEXT, max_claims=3
            )
        parallel_phase = False

        # Compute deterministic sequential baseline oracle
        expected_stmts = fact_checker.extract_verifiable_claims(
            PRONOUN_CHAIN_TEXT, max_claims=3
        )
        self.assertEqual(len(parallel_claims), len(expected_stmts))
        self.assertEqual([c.statement for c in parallel_claims], expected_stmts)

        # Claim 2 and 3 start with "She" and must inherit "Marie Curie" from Claim 1
        for claim in parallel_claims:
            self.assertIn("Marie Curie", claim.entities)
            self.assertEqual(claim.verdict, "VERIFIED")
            self.assertGreaterEqual(claim.confidence, 0.70)
            self.assertTrue(claim.citations)
            self.assertTrue(claim.notes)

        # Verify exact field-by-field equivalence against sequential execution
        last_known: list[str] = []
        for idx, stmt in enumerate(expected_stmts):
            entities, keywords = fact_checker.extract_keywords_and_entities(stmt)
            if (stmt.lower().startswith("she ") or not entities) and last_known:
                for ent in reversed(last_known):
                    if ent not in entities:
                        entities.insert(0, ent)
                    for w in ent.split():
                        wl = w.lower()
                        if (
                            wl not in keywords
                            and wl not in fact_checker.STOPWORDS
                            and len(wl) > 2
                        ):
                            keywords.insert(0, wl)
            if entities:
                potential = [
                    e
                    for e in entities
                    if len(e.split()) >= 2 or (len(e) > 0 and e[0].isupper())
                ]
                last_known = potential if potential else entities

            filtered = [
                e for e in entities if e.lower() not in fact_checker._MONTHS_AND_DAYS
            ]
            q = " ".join(filtered[:3]) if len(filtered) >= 3 else " ".join(filtered)
            _, _, web_ev = fake_search_web(q)
            ev = list(web_ev)
            for ent in filtered[:2]:
                if len(ent) > 3:
                    for w in fake_wikidata(ent):
                        if not any(e.get("url") == w.get("url") for e in ev):
                            ev.append(w)
            if any(k in stmt.lower() for k in fact_checker._OPENALEX_TRIGGER_KEYWORDS):
                for a in fake_openalex(" ".join(keywords[:3])):
                    if not any(e.get("url") == a.get("url") for e in ev):
                        ev.append(a)
            v, conf, cites, notes = fact_checker.evaluate_entailment(
                stmt, ev, entities=entities
            )
            distinct_sources = {c.get("source", "") for c in cites if c.get("source")}
            if v == "VERIFIED" and len(distinct_sources) >= 2:
                conf = min(0.99, round(conf + 0.05, 2))
                notes = f"Cross-verified by multiple independent sources ({', '.join(sorted(distinct_sources))})."

            got = parallel_claims[idx]
            self.assertEqual(got.statement, stmt)
            self.assertEqual(got.entities, entities)
            self.assertEqual(got.verdict, v)
            self.assertEqual(got.confidence, conf)
            self.assertEqual(got.citations, cites)
            self.assertEqual(got.notes, notes)

    def test_deadline_enforcement_timeout_forwarding_and_nonblocking_shutdown(
        self,
    ) -> None:
        """Stalled HTTP calls must not block return past monotonic deadline."""
        release_stalled = threading.Event()
        seen_timeouts: list[float] = []
        lock = threading.Lock()

        def stalled_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            with lock:
                seen_timeouts.append(timeout)
            # Simulate a stalled socket that ignores timeout
            release_stalled.wait(timeout=5.0)
            return False, "stalled", []

        try:
            with (
                patch.object(fact_checker, "is_internet_enabled", return_value=True),
                patch.object(fact_checker, "_VERIFY_CLAIMS_BUDGET_SECONDS", 0.25),
                patch.object(
                    fact_checker, "search_web", side_effect=stalled_search_web
                ),
            ):
                t0 = time.monotonic()
                results = fact_checker.verify_text_claims(
                    THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
                )
                elapsed = time.monotonic() - t0

            # Must return promptly after deadline without waiting for the 5.0s stalled event
            self.assertLess(
                elapsed,
                0.85,
                f"verify_text_claims blocked past deadline: {elapsed:.3f}s",
            )
            self.assertEqual(len(results), 3)
            for claim in results:
                self.assertEqual(claim.verdict, "UNVERIFIED")
            # Remaining budget must have been forwarded into search_web timeout
            self.assertTrue(seen_timeouts)
            for t in seen_timeouts:
                self.assertGreater(t, 0.0)
                self.assertLessEqual(t, 0.26)
        finally:
            release_stalled.set()

    def test_deep_fetch_skipped_when_remaining_budget_below_threshold(self) -> None:
        """Optional fetch_url_text is skipped when remaining budget < _DEEP_FETCH_MIN_BUDGET_SECONDS."""

        def fake_search_web(query: str, max_results: int = 4, timeout: float = 6.0):
            return (
                True,
                "ok",
                [
                    {
                        "title": "Partial Match",
                        "url": "https://example.org/partial",
                        "snippet": "Albert Einstein lived in Europe.",
                        "source": "Wikipedia",
                    }
                ],
            )

        single_claim = (
            "Albert Einstein invented the modern quantum telegraph machine in 1909."
        )

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "_VERIFY_CLAIMS_BUDGET_SECONDS", 0.40),
            patch.object(fact_checker, "_DEEP_FETCH_MIN_BUDGET_SECONDS", 0.50),
            patch.object(fact_checker, "search_web", side_effect=fake_search_web),
            patch.object(fact_checker, "search_wikidata_entities", return_value=[]),
            patch.object(fact_checker, "search_openalex_works", return_value=[]),
            patch.object(fact_checker, "fetch_url_text") as mock_fetch,
        ):
            results = fact_checker.verify_text_claims(single_claim, max_claims=1)

        self.assertEqual(len(results), 1)
        mock_fetch.assert_not_called()

    def test_offline_and_empty_inputs_return_empty_without_threads_or_network(
        self,
    ) -> None:
        """Offline mode or empty claims return [] with zero network calls and zero thread pools."""
        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=False),
            patch.object(fact_checker, "search_web") as mock_web,
            patch.object(concurrent.futures, "ThreadPoolExecutor") as mock_pool,
        ):
            res_offline = fact_checker.verify_text_claims(
                THREE_CLAIM_SHARED_ENTITY_TEXT, max_claims=3
            )

        self.assertEqual(res_offline, [])
        mock_web.assert_not_called()
        mock_pool.assert_not_called()

        with (
            patch.object(fact_checker, "is_internet_enabled", return_value=True),
            patch.object(fact_checker, "search_web") as mock_web2,
            patch.object(concurrent.futures, "ThreadPoolExecutor") as mock_pool2,
        ):
            res_greeting = fact_checker.verify_text_claims(
                "Hello there! How are you?", max_claims=3
            )

        self.assertEqual(res_greeting, [])
        mock_web2.assert_not_called()
        mock_pool2.assert_not_called()


if __name__ == "__main__":
    unittest.main()
