"""Unit, semantic-invariant, and bridge security tests for research/humanizer_engine.py."""

from __future__ import annotations

import json
import re
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import humanizer_engine  # noqa: E402
from humanizer_engine import (  # noqa: E402
    AIDetector,
    GrammarChecker,
    PlagiarismChecker,
    PyODStylometricScorer,
    SemanticGuard,
    TextHumanizer,
    scrub_watermarks,
    strip_llm_artifacts,
)

from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402

AI_SAMPLE_PROSE = (
    "It is worth noting that modern neural architectures are not just statistical predictors, "
    "but a pivotal cornerstone in today's ever-evolving technological landscape. "
    "Moreover, these robust and seamless systems leverage multifaceted embeddings to bolster "
    "accuracy by 34.5% across 12 benchmarks (Smith et al., 2025) — underscoring a groundbreaking "
    "paradigm shift. Furthermore, researchers must delve into intricate trade-offs in order to "
    "foster transparent, reliable, and scalable deployments. Ultimately, this serves as a "
    "testament to how thoughtful engineering shapes the future."
)

HUMAN_SAMPLE_PROSE = (
    "I ran the script twice before breakfast. Both runs crashed on line 42 because the CSV parser "
    "hated trailing commas in the third column. After stripping empty cells, latency dropped from "
    "910 ms down to 140 ms—still slower than I'd like, honestly, though good enough for Tuesday's "
    "demo. If the cache holds up under load, we won't need to touch the worker pool until next month."
)


class TestHumanizerEngine(unittest.TestCase):
    def test_watermark_scrubber(self):
        dirty = "Hello\u200b world\u200c!\ufeff Test\u00a0space\u200d."
        cleaned, stats = scrub_watermarks(dirty)
        self.assertEqual(cleaned, "Hello world! Test space.")
        self.assertEqual(stats["zero_width_removed"], 4)
        self.assertEqual(stats["nbsp_normalized"], 1)
        self.assertEqual(stats["total_removed"], 5)

    def test_ai_detector_separates_ai_from_human(self):
        ai_rep = AIDetector.analyze(AI_SAMPLE_PROSE)
        hu_rep = AIDetector.analyze(HUMAN_SAMPLE_PROSE)

        self.assertGreater(ai_rep["ai_probability"], hu_rep["ai_probability"])
        self.assertGreaterEqual(ai_rep["ai_probability"], 60.0)
        self.assertLess(hu_rep["ai_probability"], 50.0)
        self.assertGreater(
            ai_rep["metrics"]["ai_tell_count"], hu_rep["metrics"]["ai_tell_count"]
        )
        self.assertIn("ecod_score", ai_rep["metrics"])
        self.assertIn("copod_score", ai_rep["metrics"])
        self.assertIn("knn_ai_margin", ai_rep["metrics"])
        self.assertEqual(ai_rep["risk_level"], "ai")
        self.assertEqual(hu_rep["risk_level"], "human")
        self.assertTrue(len(ai_rep["sentence_analysis"]) >= 4)

    def test_expository_gpt_essay_detection_and_humanize(self):
        essay = (
            "In the wild, elephants act as true ecosystem engineers. As they travel through dense "
            "forests, they trample vegetation and create clear pathways that smaller animals rely on. "
            "By pushing down bushes and branches, they allow sunlight to reach the forest floor and "
            "keep grasslands open for grazing species. They are also essential seed dispersers, "
            "carrying seeds in their digestive tracts over long distances and depositing them in "
            "fertile dung, which helps regenerate forests and sustain biodiversity across vast landscapes.\n\n"
            "Despite their vital role in nature, elephants face severe threats to their survival. "
            "Habitat loss and fragmentation caused by expanding agriculture, settlements, and "
            "infrastructure have cut off traditional migration corridors, forcing herds into smaller, "
            "isolated areas. As their natural spaces shrink, human-elephant conflict has intensified, "
            "with elephants entering farmlands in search of food and facing dangerous retaliatory encounters."
        )
        before = AIDetector.analyze(essay)
        self.assertGreaterEqual(before["ai_probability"], 70.0)
        self.assertEqual(before["risk_level"], "ai")

        res = TextHumanizer.humanize(
            essay, mode="deterministic", tone="standard", strength="strong"
        )
        self.assertTrue(res["success"])
        self.assertTrue(res["semantic_check"]["passed"])
        self.assertGreaterEqual(res["semantic_check"]["fidelity_score"], 85.0)
        self.assertLess(res["after"]["ai_probability"], 35.0)
        self.assertEqual(res["after"]["risk_level"], "human")
        self.assertGreater(
            res["after"]["metrics"]["burstiness_cv"], before["metrics"]["burstiness_cv"]
        )

    def test_indefinite_article_correction_after_synonym_swap(self):
        src = "Artificial intelligence plays a vital role and marks a groundbreaking shift."
        res = TextHumanizer.humanize(
            src, mode="deterministic", tone="academic", strength="balanced"
        )
        out = res["humanized_text"].lower()
        self.assertNotIn("a essential", out)
        self.assertNotIn("a original", out)

    def test_cjk_pattern_detection_and_humanize(self):
        cjk_ai = (
            "值得注意的是，人工智能不仅提升了研发效率，更带来了深刻变革。"
            "此外，这种颠覆性技术对于企业赋能至关重要。总而言之，业内专家认为前景广阔。"
        )
        rep = AIDetector.analyze(cjk_ai)
        self.assertGreater(rep["metrics"]["ai_tell_count"], 0)
        res = TextHumanizer.humanize(
            cjk_ai, mode="deterministic", tone="standard", strength="balanced"
        )
        self.assertTrue(res["success"])
        self.assertTrue(res["semantic_check"]["passed"])
        self.assertNotIn("值得注意的是，", res["humanized_text"])
        self.assertNotIn("此外，", res["humanized_text"])

    def test_humanize_preserves_anchors_code_math_and_terms(self):
        src = (
            "It is worth noting that HUGUR Studio leverages `PyOD` and $E = mc^2$ to bolster "
            "throughput by 42.7% [1] (Patel, 2026). Moreover, it is not only fast, but also "
            "robust for IEEE 802.11 telemetry. Furthermore, it does not expose private keys."
        )
        res = TextHumanizer.humanize(
            src,
            mode="deterministic",
            tone="academic",
            strength="strong",
            protected_terms=["HUGUR Studio", "IEEE 802.11"],
        )
        self.assertTrue(res["success"])
        out = res["humanized_text"]
        self.assertIn("HUGUR Studio", out)
        self.assertIn("IEEE 802.11", out)
        self.assertIn("`PyOD`", out)
        self.assertIn("$E = mc^2$", out)
        self.assertIn("42.7%", out)
        self.assertIn("[1]", out)
        self.assertIn("(Patel, 2026)", out)
        self.assertIn(
            "does not", out
        )  # Academic tone preserves formal negation without contraction
        self.assertTrue(res["semantic_check"]["passed"])
        self.assertEqual(res["semantic_check"]["missing_anchors"], [])
        self.assertLess(res["after"]["ai_probability"], res["before"]["ai_probability"])

    def test_semantic_guard_rejects_meaning_drift_and_polarity_flip(self):
        orig = "The drug may reduce fever by 15%, and it does not cause drowsiness."
        bad_polarity = "The drug may reduce fever by 15%, and it causes drowsiness."
        bad_number = (
            "The drug may reduce fever by 50%, and it does not cause drowsiness."
        )
        bad_modality = "The drug will definitely reduce fever by 15%, and it does not cause drowsiness."

        v1 = SemanticGuard.verify_preservation(orig, bad_polarity)
        v2 = SemanticGuard.verify_preservation(orig, bad_number)
        v3 = SemanticGuard.verify_preservation(orig, bad_modality)

        self.assertFalse(v1.passed)
        self.assertTrue(v1.polarity_warnings)
        self.assertFalse(v2.passed)
        self.assertIn("15%", v2.missing_anchors)
        self.assertFalse(v3.passed)
        self.assertTrue(v3.modality_warnings)

    def test_hybrid_mode_falls_back_when_llm_hallucinates(self):
        def bad_llm(_sys_p: str, _usr_p: str):
            # Drops 34.5% and flips meaning
            return True, "Modern models always work well across benchmarks."

        res = TextHumanizer.humanize(
            AI_SAMPLE_PROSE,
            mode="hybrid",
            tone="academic",
            strength="balanced",
            protected_terms=["Smith"],
            llm_callback=bad_llm,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["engine_used"], "deterministic")
        self.assertIn("SemanticGuard", res["fallback_note"] or "")
        self.assertIn("34.5%", res["humanized_text"])
        self.assertTrue(res["semantic_check"]["passed"])

    def test_hybrid_mode_accepts_faithful_llm_rewrite(self):
        src = (
            "Moreover, the telemetry module leverages 18 sensors (Chen, 2025) to bolster "
            "reliability by 22% without increasing latency."
        )

        def good_llm(_sys_p: str, _usr_p: str):
            return (
                True,
                "The telemetry module uses 18 sensors (Chen, 2025) and raises reliability by 22% without adding latency.",
            )

        res = TextHumanizer.humanize(
            src,
            mode="hybrid",
            tone="standard",
            strength="balanced",
            llm_callback=good_llm,
        )
        self.assertTrue(res["success"])
        self.assertEqual(res["engine_used"], "hybrid_adversarial_v2")
        self.assertTrue(res["semantic_check"]["passed"])
        self.assertTrue(len(res["pass_history"]) >= 2)

    def test_strip_llm_artifacts_and_proper_entity_protection(self):
        noisy = "<think>reasoning trace</think>\nHere is the rewritten text:\n```markdown\nSri Lanka and India share marine habitats.\n```"
        cleaned = strip_llm_artifacts(noisy)
        self.assertEqual(cleaned, "Sri Lanka and India share marine habitats.")

        verbose_intro = "Here's a rewritten version of your text following the specified rules: Elephants roam Sri Lanka."
        self.assertEqual(
            strip_llm_artifacts(verbose_intro), "Elephants roam Sri Lanka."
        )

        orig = "Asian elephants live across Sri Lanka, India, and Thailand."
        dropped_country = "Asian elephants live across India and Thailand."
        v = SemanticGuard.verify_preservation(
            orig, dropped_country, allow_heavy_paraphrase=True
        )
        self.assertFalse(v.passed)
        self.assertIn("Sri Lanka", v.missing_anchors)

    def test_grammar_checker_detects_and_fixes_concord_articles_and_slang(self):
        bad = "there's three elephants near an big tree with the the herd and big-ass ears."
        rep = GrammarChecker.analyze(bad, tone="standard")
        self.assertTrue(rep["success"])
        self.assertGreaterEqual(rep["issue_count"], 4)
        self.assertLess(rep["grammar_score"], 90.0)
        fixed = rep["corrected_text"]
        self.assertIn("There are three elephants", fixed)
        self.assertIn("a big tree", fixed)
        self.assertNotIn("the the", fixed)

    def test_plagiarism_checker_separates_verbatim_copy_from_paraphrase(self):
        src = (
            "African forest elephants live across the dense woods of Central and West Africa, "
            "using straight tusks to move smoothly through thick brush along forest trails."
        )
        same_rep = PlagiarismChecker.check_originality(
            src, reference_text=src + " Extra trailing sentence."
        )
        self.assertGreaterEqual(same_rep["similarity_percent"], 60.0)
        self.assertEqual(same_rep["risk_level"], "ai")

        para = "In Central and West Africa, forest elephants rely on straight tusks when threading tight undergrowth."
        para_rep = PlagiarismChecker.check_originality(para, reference_text=src)
        self.assertLess(para_rep["similarity_percent"], 25.0)
        self.assertGreater(para_rep["originality_score"], 75.0)

    def test_extract_features_and_detect_overlapping_phrase_parity(self):
        # Overlapping phrases: longer phrase takes precedence in extract_features,
        # while AIDetector.analyze keeps longest-first nested phrase flags up to 4.
        sample = (
            "In the wild, elephants face severe threats to their survival across vast landscapes. "
            "This serves as a testament to how they play an irreplaceable role in dense tropical forests."
        )
        _, patterns = PyODStylometricScorer.extract_features(sample)
        found_phrases = {
            p["pattern"]: p["count"]
            for p in patterns
            if p["category"] == "AI Phrase / Collocation"
        }

        # Longest phrases must claim their spans so shorter nested phrases do not double-count
        self.assertEqual(found_phrases.get("face severe threats to their survival"), 1)
        self.assertNotIn("severe threats to their survival", found_phrases)
        self.assertNotIn("severe threats", found_phrases)
        self.assertEqual(found_phrases.get("across vast landscapes"), 1)
        self.assertNotIn("vast landscapes", found_phrases)
        self.assertEqual(found_phrases.get("serves as a testament to"), 1)
        self.assertNotIn("serves as a", found_phrases)
        self.assertNotIn("testament to", found_phrases)
        self.assertEqual(found_phrases.get("dense tropical forests"), 1)
        self.assertNotIn("dense forests", found_phrases)
        # Preserve trailing-comma word-boundary behavior for 'in the wild,' (followed by space)
        self.assertNotIn("in the wild,", found_phrases)

        rep = AIDetector.analyze(sample)
        self.assertEqual(len(rep["sentence_analysis"]), 2)
        sent0_flags = [
            f
            for f in rep["sentence_analysis"][0]["flags"]
            if f.startswith("AI phrase:")
        ]
        sent1_flags = [
            f
            for f in rep["sentence_analysis"][1]["flags"]
            if f.startswith("AI phrase:")
        ]
        # Each sentence caps AI phrase flags at 4 in descending phrase-length order
        self.assertEqual(len(sent0_flags), 4)
        self.assertEqual(
            sent0_flags,
            [
                "AI phrase: 'face severe threats to their survival'",
                "AI phrase: 'severe threats to their survival'",
                "AI phrase: 'across vast landscapes'",
                "AI phrase: 'vast landscapes'",
            ],
        )
        self.assertEqual(len(sent1_flags), 4)
        self.assertEqual(
            sent1_flags,
            [
                "AI phrase: 'play an irreplaceable role in'",
                "AI phrase: 'serves as a testament to'",
                "AI phrase: 'dense tropical forests'",
                "AI phrase: 'irreplaceable role in'",
            ],
        )

    def test_humanize_cascading_replacements_case_and_contractions_parity(self):
        # Cascading phrases:
        # - 'captured the human imagination' -> "held people's attention" -> "stuck in people's minds"
        # - 'magnificent mammals' -> 'remarkable creatures' -> 'striking creatures'
        # - 'serves as a' -> 'acts as a' -> 'functions like a'
        src = (
            "These magnificent mammals have captured the human imagination. "
            "The trunk serves as a vital guide, and researchers do not doubt that it is essential. "
            "Do not ignore how they cannot survive without corridors."
        )
        res_std = TextHumanizer.humanize(
            src, mode="deterministic", tone="standard", strength="strong"
        )
        out_std = res_std["humanized_text"]
        self.assertTrue(res_std["success"])
        # Verify cascading replacements ran (second-stage phrase replaced too)
        self.assertNotIn("captured the human imagination", out_std.lower())
        self.assertNotIn("held people's attention", out_std.lower())
        self.assertNotIn("magnificent mammals", out_std.lower())
        self.assertNotIn("remarkable creatures", out_std.lower())
        self.assertNotIn("serves as a", out_std.lower())
        self.assertNotIn("acts as a", out_std.lower())
        self.assertIn("functions like a", out_std.lower())
        # Verify contractions
        self.assertIn("don't", out_std)
        self.assertIn("can't", out_std)
        self.assertIn("it's", out_std)

        # Verify uppercase and title-case preservation on deterministic rewrite
        rewritten_upper = TextHumanizer._rewrite_sentence_deterministic(
            "Do not skip this VITAL and CRUCIAL step.",
            sent_idx=0,
            tone="standard",
            strength="balanced",
        )
        self.assertTrue(rewritten_upper.startswith("Don't "))
        self.assertTrue(
            any(tok in rewritten_upper for tok in ("ESSENTIAL", "KEY", "CORE"))
        )
        self.assertTrue(
            any(tok in rewritten_upper for tok in ("IMPORTANT", "KEY", "MAIN"))
        )

        # Academic tone preserves formal non-contracted forms
        res_acad = TextHumanizer.humanize(
            src, mode="deterministic", tone="academic", strength="balanced"
        )
        out_acad = res_acad["humanized_text"]
        self.assertTrue(res_acad["success"])
        self.assertIn("do not", out_acad.lower())
        self.assertIn("cannot", out_acad.lower())

    def test_semantic_guard_precompiled_negation_parity(self):
        # Correlative 'not only ... but' is excluded from polarity shift counting
        orig_corr = "The system is not only fast, but also reliable for telemetry."
        cand_corr = "The system is fast and reliable for telemetry."
        v_corr = SemanticGuard.verify_preservation(orig_corr, cand_corr)
        self.assertTrue(v_corr.passed)
        self.assertEqual(v_corr.polarity_warnings, [])

        # Litotes and implicit negation credit under allow_heavy_paraphrase=True
        orig_imp = "Elephants play an irreplaceable role in forest ecosystems."
        cand_litotes = "Elephants can't be replaced in forest ecosystems."
        v_litotes = SemanticGuard.verify_preservation(
            orig_imp, cand_litotes, allow_heavy_paraphrase=True
        )
        self.assertEqual(v_litotes.polarity_warnings, [])

        cand_imp_neg = "Forest ecosystems cannot replace elephants."
        v_imp = SemanticGuard.verify_preservation(
            orig_imp, cand_imp_neg, allow_heavy_paraphrase=True
        )
        self.assertEqual(v_imp.polarity_warnings, [])

    def test_bounded_regex_compile_calls_across_detect_humanize_and_guard(self):
        multi_sentence = " ".join([AI_SAMPLE_PROSE] * 6)

        with mock.patch.object(
            humanizer_engine.re, "compile", wraps=re.compile
        ) as compile_spy:
            AIDetector.analyze(multi_sentence)
            self.assertEqual(
                compile_spy.call_count,
                0,
                f"AIDetector.analyze should not recompile regexes, got {compile_spy.call_count}",
            )

        with mock.patch.object(
            humanizer_engine.re, "compile", wraps=re.compile
        ) as compile_spy:
            SemanticGuard.verify_preservation(
                multi_sentence, multi_sentence, allow_heavy_paraphrase=True
            )
            self.assertEqual(
                compile_spy.call_count,
                0,
                f"SemanticGuard.verify_preservation should not recompile regexes, got {compile_spy.call_count}",
            )

        with mock.patch.object(
            humanizer_engine.re, "compile", wraps=re.compile
        ) as compile_spy:
            TextHumanizer._rewrite_sentence_deterministic(
                "Moreover, these magnificent mammals — truly robust, seamless, and pivotal — do not fail.",
                sent_idx=0,
                tone="standard",
                strength="strong",
            )
            self.assertEqual(
                compile_spy.call_count,
                0,
                f"_rewrite_sentence_deterministic should not recompile regexes, got {compile_spy.call_count}",
            )

        with mock.patch.object(
            humanizer_engine.re, "compile", wraps=re.compile
        ) as compile_spy:
            TextHumanizer.humanize(
                multi_sentence, mode="deterministic", tone="standard", strength="strong"
            )
            # Bounded constant-per-document compiles only (not proportional to sentence count or buzzword count)
            self.assertLessEqual(
                compile_spy.call_count,
                20,
                f"TextHumanizer.humanize recompiled regexes too many times: {compile_spy.call_count}",
            )


class TestToolsBridgeEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _post(self, path: str, payload: dict, include_token: bool = True):
        headers = {"Content-Type": "application/json"}
        if include_token:
            headers["X-PAI-Token"] = PAI_BRIDGE_TOKEN
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            try:
                body = json.loads(err.read().decode("utf-8"))
            finally:
                err.close()
            return err.code, body

    def test_rejects_unauthenticated_detect_request(self):
        status, data = self._post(
            "/api/tools/detect", {"text": "Hello world."}, include_token=False
        )
        self.assertIn(status, (401, 403))
        self.assertIn("error", data)

    def test_rejects_empty_and_oversized_text(self):
        status_empty, _ = self._post("/api/tools/detect", {"text": "   "})
        self.assertEqual(status_empty, 400)

        status_big, data_big = self._post(
            "/api/tools/humanize", {"text": "a" * 120_005}
        )
        self.assertEqual(status_big, 400)
        self.assertIn("cap", data_big.get("error", "").lower())

    def test_detect_and_humanize_endpoints_succeed(self):
        st1, d1 = self._post(
            "/api/tools/detect", {"text": AI_SAMPLE_PROSE, "use_logprob_probe": False}
        )
        self.assertEqual(st1, 200)
        self.assertTrue(d1["success"])
        self.assertGreaterEqual(d1["ai_probability"], 50.0)

        st2, d2 = self._post(
            "/api/tools/humanize",
            {
                "text": AI_SAMPLE_PROSE,
                "mode": "deterministic",
                "tone": "academic",
                "strength": "balanced",
                "protected_terms": "Smith",
                "use_logprob_probe": False,
            },
        )
        self.assertEqual(st2, 200)
        self.assertTrue(d2["success"])
        self.assertTrue(d2["semantic_check"]["passed"])
        self.assertIn("34.5%", d2["humanized_text"])

    def test_tools_status_endpoint(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/tools/status",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(data["success"])
        self.assertIn(data["recommended_mode"], ("hybrid", "deterministic"))

    def test_hybrid_bypasses_llm_when_secret_detected(self):
        # Construct synthetic key dynamically at runtime so check_secrets.py stays clean at rest
        synth_key = "".join(
            ["sk", "-", "proj", "-", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"]
        )
        text = f"Moreover, the config uses {synth_key} to bolster telemetry."
        st, data = self._post(
            "/api/tools/humanize",
            {
                "text": text,
                "mode": "hybrid",
                "tone": "standard",
                "strength": "light",
                "use_logprob_probe": False,
            },
        )
        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["engine_used"], "deterministic")
        self.assertIn("Secret-like pattern", data.get("fallback_note", ""))

    def test_grammar_plagiarism_and_extract_file_endpoints(self):
        import base64
        import io
        import zipfile

        st_g, d_g = self._post(
            "/api/tools/grammar",
            {
                "text": "there's three elephants near an tree.",
                "tone": "standard",
                "use_llm": False,
            },
        )
        self.assertEqual(st_g, 200)
        self.assertTrue(d_g["success"])
        self.assertGreaterEqual(d_g["issue_count"], 2)

        synth_key = "".join(
            ["sk", "-", "proj", "-", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"]
        )
        st_p, d_p = self._post(
            "/api/tools/plagiarism",
            {
                "text": f"Token {synth_key} should not trigger outbound web plagiarism search.",
                "allow_web": True,
            },
        )
        self.assertEqual(st_p, 200)
        self.assertTrue(d_p["success"])
        self.assertFalse(d_p["web_checked"])
        self.assertIn("Secret-like pattern", d_p.get("status_note", ""))

        # Extract TXT via base64
        txt_b64 = base64.b64encode(
            b"Elephants migrate across wide seasonal corridors."
        ).decode("ascii")
        st_f1, d_f1 = self._post(
            "/api/tools/extract_file", {"filename": "notes.txt", "base64": txt_b64}
        )
        self.assertEqual(st_f1, 200)
        self.assertTrue(d_f1["success"])
        self.assertEqual(d_f1["word_count"], 6)

        # Extract DOCX via base64
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Docx paragraph sample text.</w:t></w:r></w:p></w:body></w:document>",
            )
        docx_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        st_f2, d_f2 = self._post(
            "/api/tools/extract_file", {"filename": "essay.docx", "base64": docx_b64}
        )
        self.assertEqual(st_f2, 200)
        self.assertIn("Docx paragraph sample text.", d_f2["content"])

        # Negative control: reject image upload on tools extractor
        st_bad, _ = self._post(
            "/api/tools/extract_file", {"filename": "pic.png", "base64": txt_b64}
        )
        self.assertEqual(st_bad, 400)


if __name__ == "__main__":
    unittest.main()
