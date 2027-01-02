"""Characterization unit tests for research.humanizer_engine and research.graph_bridge.

Written prior to Wave 3 facade decomposition to lock down public/internal API
contracts, return shapes, edge cases, and monkeypatch compatibility.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import graph_bridge, humanizer_engine


class TestHumanizerEngineCharacterization(unittest.TestCase):
    """Characterization tests covering all subsystems of research.humanizer_engine."""

    def test_watermark_and_llm_artifact_scrubbing(self) -> None:
        raw = "Hello\u200b world\ufeff — As an AI language model, certainly! Here is the answer."
        scrubbed, stats = humanizer_engine.scrub_watermarks(raw)
        self.assertIsInstance(stats, dict)
        self.assertGreaterEqual(stats.get("total_removed", 0), 2)
        self.assertNotIn("\u200b", scrubbed)
        self.assertNotIn("\ufeff", scrubbed)

        cleaned = humanizer_engine.strip_llm_artifacts(
            "Certainly! Here is your summary:\nThe server listens on port 8080."
        )
        self.assertIn("8080", cleaned)

    def test_sentence_and_word_tokenization_and_zippy_metrics(self) -> None:
        text = (
            "Dr. Smith deployed v2.1 on 2025-01-15. "
            "Latency dropped by 42.5% across 3 regions! "
            "Did throughput improve?"
        )
        sents = humanizer_engine.split_sentences(text)
        self.assertGreaterEqual(len(sents), 2)
        words = humanizer_engine.tokenize_words(text)
        self.assertIn("latency", [w.lower() for w in words])

        entropy, cross_bias = humanizer_engine.compute_zippy_metrics(text * 4)
        self.assertIsInstance(entropy, float)
        self.assertIsInstance(cross_bias, float)
        self.assertGreater(entropy, 0.0)

    def test_semantic_guard_preserves_anchors_and_flags_drift(self) -> None:
        src = "Deploy `v1.2.3` to https://example.com/api with timeout 30 seconds."
        locked, locks = humanizer_engine.SemanticGuard.lock_spans(src)
        self.assertEqual(
            humanizer_engine.SemanticGuard.unlock_spans(locked, locks), src
        )

        ok_res = humanizer_engine.SemanticGuard.verify_preservation(
            src,
            "Roll out `v1.2.3` to https://example.com/api using a 30 second timeout.",
        )
        self.assertIsInstance(ok_res, humanizer_engine.SemanticVerification)
        self.assertTrue(ok_res.passed)

        bad_res = humanizer_engine.SemanticGuard.verify_preservation(
            src,
            "Roll out to an internal endpoint with a 99 second timeout.",
        )
        self.assertFalse(bad_res.passed)

    def test_ai_detector_and_text_humanizer_end_to_end(self) -> None:
        sample = (
            "Furthermore, it is important to note that utilizing comprehensive "
            "methodologies facilitates robust outcomes in modern software systems. "
            "Moreover, leveraging cutting-edge paradigms delves into intricate "
            "architectural landscapes with remarkable precision."
        )
        detector = humanizer_engine.AIDetector()
        report = detector.analyze(sample)
        self.assertIsInstance(report, dict)
        self.assertIn("ai_probability", report)
        self.assertGreaterEqual(report["ai_probability"], 0.0)
        self.assertLessEqual(report["ai_probability"], 100.0)

        result = humanizer_engine.TextHumanizer.humanize(
            sample, mode="deterministic", tone="standard"
        )
        self.assertIsInstance(result, dict)
        self.assertIn("humanized_text", result)
        self.assertTrue(result["humanized_text"].strip())

    def test_grammar_and_plagiarism_checkers(self) -> None:
        g_res = humanizer_engine.GrammarChecker.analyze(
            "This is a a simple test sentence with with duplicate words."
        )
        self.assertIsInstance(g_res, dict)
        self.assertIn("issues", g_res)
        self.assertGreaterEqual(len(g_res["issues"]), 1)

        fixed, fix_count = humanizer_engine.GrammarChecker.apply_safe_fixes(
            "This is  a  test."
        )
        self.assertIsInstance(fixed, str)
        self.assertGreaterEqual(fix_count, 0)

        p_res = humanizer_engine.PlagiarismChecker.check_originality(
            "Unique local technical documentation describing custom cache invalidation.",
            reference_text=(
                "Unique local technical documentation describing custom cache invalidation."
            ),
        )
        self.assertIsInstance(p_res, dict)
        self.assertIn("originality_score", p_res)

    def test_facade_patch_propagation_for_humanizer_helpers(self) -> None:
        with patch.object(
            humanizer_engine,
            "scrub_watermarks",
            return_value=("patched text", {"total_removed": 0}),
        ) as mock_scrub:
            out, stats = humanizer_engine.scrub_watermarks("abc")
            self.assertEqual(out, "patched text")
            self.assertEqual(stats["total_removed"], 0)
            mock_scrub.assert_called_once()


class TestGraphBridgeCharacterization(unittest.TestCase):
    """Characterization tests covering AST extraction, indexing, query, and impact analysis."""

    def test_python_ast_and_generic_text_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            py_file = Path(td) / "sample.py"
            py_file.write_text(
                "import os\n\n"
                "class Engine:\n"
                "    def run(self, x: int) -> int:\n"
                "        return helper(x)\n\n"
                "def helper(v: int) -> int:\n"
                "    return v + 1\n",
                encoding="utf-8",
            )
            nodes, edges = graph_bridge._extract_python_file_ast(py_file, "sample.py")
            names = {n.get("name") or n.get("label") for n in nodes}
            self.assertTrue(len(nodes) >= 1)
            self.assertIn("sample.py", names)
            self.assertIsInstance(edges, list)

            md_text = "# Architecture\n\nSee `sample.py` for Engine details.\n"
            g_nodes, g_edges = graph_bridge._extract_generic_file_text(
                "notes.md", md_text, "markdown"
            )
            self.assertTrue(len(g_nodes) >= 1)
            self.assertIsInstance(g_edges, list)

    def test_workspace_graph_bridge_index_query_and_affected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            (root / "core_mod.py").write_text(
                "def compute_total(a: int, b: int) -> int:\n    return a + b\n",
                encoding="utf-8",
            )
            (root / "caller_mod.py").write_text(
                "from core_mod import compute_total\n\n"
                "def render_invoice() -> int:\n    return compute_total(2, 3)\n",
                encoding="utf-8",
            )
            bridge = graph_bridge.WorkspaceGraphBridge(root)
            report = bridge.ensure_index(incremental=False)
            self.assertGreaterEqual(report.parsed_files, 2)
            self.assertGreaterEqual(report.total_nodes, 2)

            pack = bridge.query_context("compute_total")
            self.assertIsInstance(pack, graph_bridge.GraphQueryPack)
            self.assertIn("compute_total", pack.text)

            affected = bridge.affected(["core_mod.py"])
            self.assertIsInstance(affected, graph_bridge.AffectedReport)
            self.assertTrue(len(affected.affected_files) >= 1)

            self.assertTrue(bridge.has_any_symbol(["compute_total"]))
            self.assertIsInstance(bridge.architecture_overview(), str)

    def test_unique_ngrams_and_topology_hash_determinism(self) -> None:
        ng1 = graph_bridge._unique_ngrams("alpha_beta", 3)
        ng2 = graph_bridge._unique_ngrams("alpha_beta", 3)
        self.assertEqual(ng1, ng2)
        self.assertTrue(len(ng1) > 0)

        h1 = graph_bridge._topology_hash(
            ["a", "b"],
            [("a", "b", "calls")],
        )
        h2 = graph_bridge._topology_hash(
            ["b", "a"],
            [("a", "b", "calls")],
        )
        self.assertEqual(h1, h2)


if __name__ == "__main__":
    unittest.main()
