"""Unit and regression tests for AttachmentVault in-memory BM25 index caching."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import desktop.attachment_vault as attachment_vault
from desktop.attachment_vault import (
    AttachmentVault,
    _build_bm25_index,
    _PrecomputedBM25Index,
    _score_and_select_from_index,
    score_and_select_chunks,
)


def _sample_chunks() -> list[dict]:
    return [
        {
            "chunk_id": 0,
            "section": "Executive Summary",
            "text": "Overview of annual revenue targets and operating margin milestones for Q1.",
            "tokens": 20,
        },
        {
            "chunk_id": 1,
            "section": "Sheet 9",
            "text": "Quarterly forecast for EMEA region with gross margin 42 percent.",
            "tokens": 18,
        },
        {
            "chunk_id": 2,
            "section": "Architecture Notes",
            "text": "See appendix b for the failover runbook and recovery time objective 42 minutes.",
            "tokens": 22,
        },
        {
            "chunk_id": 3,
            "section": "Appendix B",
            "text": "RTO target is 42 minutes. RPO target is 5 minutes. Telemetry pipeline details.",
            "tokens": 25,
        },
        {
            "chunk_id": 4,
            "section": "Table 2 Compliance",
            "text": "Retention policy requires audit logs for 365 days and encryption at rest.",
            "tokens": 60,
        },
        {
            "chunk_id": 5,
            "section": "Page 3 Operations",
            "text": "Latency budget is 10 ms p95 for warm cache retrieval in local studio.",
            "tokens": 16,
        },
        {
            "chunk_id": 6,
            "section": "Glossary",
            "text": "BM25 inverted index postings map terms to document frequency and term frequency.",
            "tokens": 19,
        },
    ]


class TestAttachmentVaultBM25Cache(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vault = AttachmentVault(root_dir=self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_disk_attachment(
        self,
        vault: AttachmentVault,
        session_id: str,
        attachment_id: str,
        chunks: list[dict],
    ) -> Path:
        att_dir = vault._safe_attachment_dir(session_id, attachment_id, create=True)
        chunks_path = att_dir / "chunks.json"
        chunks_path.write_text(
            json.dumps({"sections_count": len(chunks), "chunks": chunks}),
            encoding="utf-8",
        )
        return chunks_path

    def test_parity_between_score_and_select_chunks_and_cached_index(self) -> None:
        chunks = _sample_chunks()
        index = _build_bm25_index(chunks)
        sid = "parity_sess"
        aid = "1" * 32
        self._write_disk_attachment(self.vault, sid, aid, chunks)

        cases = [
            # Normal queries
            ("revenue operating margin forecast", 4000, 4),
            ("telemetry pipeline latency budget", 4000, 3),
            # Duplicate terms in query
            ("margin margin revenue revenue", 4000, 4),
            # Generic / stopword-only / empty queries
            ("", 4000, 3),
            ("the and or of", 4000, 3),
            ("a", 4000, 2),
            # Special phrases (section match and text-only match)
            ("What is on sheet 9?", 4000, 3),
            ("Check appendix b recovery objective", 4000, 4),
            ("Compare sheet 9 and appendix b and page 3", 4000, 5),
            ("details in table 2 compliance", 4000, 3),
            # No-match fallback -> chunk 0
            ("zzzz_nonexistent_token_xyz", 4000, 4),
            # Tight token budget enforcement
            ("compliance audit retention encryption latency margin", 45, 5),
            ("compliance audit retention", 10, 5),
            # Small top_k
            ("margin target", 4000, 1),
        ]

        for query, token_budget, top_k in cases:
            with self.subTest(query=query, token_budget=token_budget, top_k=top_k):
                expected = score_and_select_chunks(
                    chunks, query=query, token_budget=token_budget, top_k=top_k
                )
                from_index = _score_and_select_from_index(
                    index, query=query, token_budget=token_budget, top_k=top_k
                )
                from_vault = self.vault.retrieve_relevant_chunks(
                    sid, aid, query=query, token_budget=token_budget, top_k=top_k
                )
                self.assertEqual(from_index, expected)
                self.assertEqual(from_vault, expected)

    def test_chunks_json_read_only_once_across_repeated_turns(self) -> None:
        chunks = _sample_chunks()
        sid = "read_once_sess"
        aid = "2" * 32
        chunks_path = self._write_disk_attachment(self.vault, sid, aid, chunks)

        read_count = 0
        orig_read_text = Path.read_text

        def spy_read_text(path_self: Path, *args, **kwargs) -> str:
            nonlocal read_count
            if path_self.resolve() == chunks_path.resolve():
                read_count += 1
            return orig_read_text(path_self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", new=spy_read_text):
            for q in [
                "revenue margin",
                "appendix b recovery",
                "sheet 9 forecast",
                "summarize",
                "latency budget",
            ]:
                res = self.vault.retrieve_relevant_chunks(sid, aid, query=q, top_k=3)
                self.assertGreaterEqual(len(res), 1)

        self.assertEqual(read_count, 1)
        self.assertIn((sid, aid), self.vault._bm25_cache)

    def test_cache_invalidates_when_chunks_json_mtime_or_size_changes(self) -> None:
        sid = "mtime_sess"
        aid = "3" * 32
        chunks_v1 = [
            {
                "chunk_id": 0,
                "section": "Alpha",
                "text": "Original marker ALPHA_TOKEN_V1.",
                "tokens": 10,
            }
        ]
        chunks_path = self._write_disk_attachment(self.vault, sid, aid, chunks_v1)

        res1 = self.vault.retrieve_relevant_chunks(sid, aid, query="ALPHA_TOKEN_V1")
        self.assertIn("ALPHA_TOKEN_V1", res1[0]["text"])

        # Rewrite chunks.json with updated content and bumped mtime_ns
        st_before = os.lstat(chunks_path)
        chunks_v2 = [
            {
                "chunk_id": 0,
                "section": "Beta",
                "text": "Updated marker BETA_TOKEN_V2.",
                "tokens": 10,
            }
        ]
        chunks_path.write_text(
            json.dumps({"sections_count": 1, "chunks": chunks_v2}), encoding="utf-8"
        )
        os.utime(
            chunks_path,
            ns=(st_before.st_atime_ns, st_before.st_mtime_ns + 5_000_000_000),
        )

        res2 = self.vault.retrieve_relevant_chunks(sid, aid, query="BETA_TOKEN_V2")
        self.assertIn("BETA_TOKEN_V2", res2[0]["text"])

    def test_cache_invalidated_on_delete_attachment_session_and_clear_all(self) -> None:
        chunks = _sample_chunks()
        s1, s2, s3 = "sess_one", "sess_two", "sess_three"
        a1, a2, a3, a4 = "a" * 32, "b" * 32, "c" * 32, "d" * 32
        self._write_disk_attachment(self.vault, s1, a1, chunks)
        self._write_disk_attachment(self.vault, s1, a2, chunks)
        self._write_disk_attachment(self.vault, s2, a3, chunks)
        self._write_disk_attachment(self.vault, s3, a4, chunks)

        # Populate cache for all 4 attachments
        for sid, aid in [(s1, a1), (s1, a2), (s2, a3), (s3, a4)]:
            self.vault.retrieve_relevant_chunks(sid, aid, query="revenue")
            self.assertIn((sid, aid), self.vault._bm25_cache)

        # delete_attachment evicts only (s1, a1)
        self.assertTrue(self.vault.delete_attachment(s1, a1))
        self.assertNotIn((s1, a1), self.vault._bm25_cache)
        self.assertIn((s1, a2), self.vault._bm25_cache)
        self.assertEqual(
            self.vault.retrieve_relevant_chunks(s1, a1, query="revenue"), []
        )

        # delete_session evicts remaining entries in s1 only
        self.assertGreaterEqual(self.vault.delete_session(s1), 1)
        self.assertNotIn((s1, a2), self.vault._bm25_cache)
        self.assertIn((s2, a3), self.vault._bm25_cache)
        self.assertIn((s3, a4), self.vault._bm25_cache)

        # clear_all_sessions(keep_session_ids=[s3]) evicts s2 and preserves s3
        self.vault.clear_all_sessions(keep_session_ids=[s3])
        self.assertNotIn((s2, a3), self.vault._bm25_cache)
        self.assertIn((s3, a4), self.vault._bm25_cache)

        # clear_all_sessions() evicts everything and resets byte counter
        self.vault.clear_all_sessions()
        self.assertEqual(len(self.vault._bm25_cache), 0)
        self.assertEqual(self.vault._bm25_cache_bytes, 0)

    def test_ephemeral_mem_entry_reuses_index_and_invalidates_on_cleanup_and_promote(
        self,
    ) -> None:
        vault = AttachmentVault(root_dir=self.root, ephemeral_ttl_seconds=10.0)
        doc_bytes = (
            b"# Section 1\nRevenue forecast alpha_unique_term_1.\n\n"
            b"# Appendix B\nRecovery time objective 42 minutes.\n"
        )
        meta = vault.save_attachment(
            "eph_sess",
            "plan.md",
            doc_bytes,
            declared_mime="text/markdown",
            ephemeral=True,
        )
        aid = meta["attachment_id"]

        build_calls = 0
        orig_build = attachment_vault._build_bm25_index

        def spy_build(chunks_arg):
            nonlocal build_calls
            build_calls += 1
            return orig_build(chunks_arg)

        with mock.patch.object(
            attachment_vault, "_build_bm25_index", side_effect=spy_build
        ):
            for q in [
                "alpha_unique_term_1",
                "appendix b recovery",
                "summarize",
                "revenue forecast",
            ]:
                res = vault.retrieve_relevant_chunks("eph_sess", aid, query=q)
                self.assertGreaterEqual(len(res), 1)

        self.assertEqual(build_calls, 1)
        mem_entry = vault._get_mem_entry("eph_sess", aid)
        self.assertIsNotNone(mem_entry)
        self.assertIsInstance(mem_entry.get("bm25_index"), _PrecomputedBM25Index)

        # Promote ephemeral attachments to disk and confirm stale disk cache is invalidated
        promoted = vault.promote_ephemeral_attachments("eph_sess")
        self.assertEqual(promoted, 1)
        self.assertNotIn(("eph_sess", aid), vault._bm25_cache)
        res_after_promote = vault.retrieve_relevant_chunks(
            "eph_sess", aid, query="alpha_unique_term_1"
        )
        self.assertTrue(
            any("alpha_unique_term_1" in c["text"] for c in res_after_promote)
        )
        self.assertIn(("eph_sess", aid), vault._bm25_cache)

        # clear_ephemeral_session also invalidates disk cache for the session
        vault.clear_ephemeral_session("eph_sess")
        self.assertNotIn(("eph_sess", aid), vault._bm25_cache)

        # purge_expired_ephemeral_sessions drops expired memory entry and disk cache
        meta2 = vault.save_attachment(
            "eph_exp",
            "exp.txt",
            b"Temporary secret EPHEMERAL_EXPIRE_TOKEN.",
            declared_mime="text/plain",
            ephemeral=True,
        )
        aid2 = meta2["attachment_id"]
        vault.retrieve_relevant_chunks("eph_exp", aid2, query="EPHEMERAL_EXPIRE_TOKEN")
        with vault._mem_lock:
            vault._mem_session_timestamps["eph_exp"] = 1.0
        expired = vault.purge_expired_ephemeral_sessions(now=100.0)
        self.assertIn("eph_exp", expired)
        self.assertIsNone(vault._get_mem_entry("eph_exp", aid2))

    def test_bounded_lru_eviction_by_entries_and_bytes(self) -> None:
        chunks = _sample_chunks()
        small_entry_vault = AttachmentVault(
            root_dir=self.root / "lru_entries",
            max_bm25_cache_entries=2,
            max_bm25_cache_bytes=10 * 1024 * 1024,
        )
        sid = "lru_sess"
        a1, a2, a3 = "1" * 32, "2" * 32, "3" * 32
        for aid in (a1, a2, a3):
            self._write_disk_attachment(small_entry_vault, sid, aid, chunks)

        small_entry_vault.retrieve_relevant_chunks(sid, a1, query="revenue")
        small_entry_vault.retrieve_relevant_chunks(sid, a2, query="revenue")
        # Touch a1 so a2 becomes LRU
        small_entry_vault.retrieve_relevant_chunks(sid, a1, query="margin")
        # Insert a3 -> a2 should be evicted, a1 and a3 retained
        small_entry_vault.retrieve_relevant_chunks(sid, a3, query="revenue")

        self.assertEqual(len(small_entry_vault._bm25_cache), 2)
        self.assertIn((sid, a1), small_entry_vault._bm25_cache)
        self.assertIn((sid, a3), small_entry_vault._bm25_cache)
        self.assertNotIn((sid, a2), small_entry_vault._bm25_cache)

        # Byte budget cap: single entry exceeding budget still scores without caching
        idx = _build_bm25_index(chunks)
        tiny_byte_vault = AttachmentVault(
            root_dir=self.root / "lru_bytes",
            max_bm25_cache_entries=16,
            max_bm25_cache_bytes=max(1, idx.approx_bytes - 1),
        )
        self._write_disk_attachment(tiny_byte_vault, sid, a1, chunks)
        res = tiny_byte_vault.retrieve_relevant_chunks(sid, a1, query="revenue")
        self.assertGreaterEqual(len(res), 1)
        self.assertEqual(len(tiny_byte_vault._bm25_cache), 0)
        self.assertEqual(tiny_byte_vault._bm25_cache_bytes, 0)

    def test_returned_chunks_are_isolated_from_caller_mutation(self) -> None:
        sid = "mut_sess"
        aid = "4" * 32
        self._write_disk_attachment(self.vault, sid, aid, _sample_chunks())

        first = self.vault.retrieve_relevant_chunks(sid, aid, query="revenue", top_k=2)
        orig_text = first[0]["text"]
        first[0]["text"] = "CORRUPTED_BY_CALLER"

        second = self.vault.retrieve_relevant_chunks(sid, aid, query="revenue", top_k=2)
        self.assertEqual(second[0]["text"], orig_text)

    def test_concurrent_retrieval_and_invalidation_thread_safety(self) -> None:
        sid = "conc_sess"
        aid = "5" * 32
        self._write_disk_attachment(self.vault, sid, aid, _sample_chunks())
        errors: list[Exception] = []

        def reader() -> None:
            try:
                for _ in range(30):
                    res = self.vault.retrieve_relevant_chunks(
                        sid, aid, query="appendix b revenue margin", top_k=3
                    )
                    self.assertIsInstance(res, list)
            except Exception as exc:
                errors.append(exc)

        def invalidator() -> None:
            try:
                for _ in range(15):
                    self.vault._invalidate_bm25_cache_entry(sid, aid)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(4)] + [
            threading.Thread(target=invalidator)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertGreaterEqual(self.vault._bm25_cache_bytes, 0)


if __name__ == "__main__":
    unittest.main()
