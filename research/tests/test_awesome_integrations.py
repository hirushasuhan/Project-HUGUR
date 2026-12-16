"""Tests & Negative Controls for awesome-llm-apps Integrations (Phases 1-4)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import context_engine
import council
import finetune_studio
import github_tools
import local_knowledge
import mcp_client
import mcp_hub
import plugin_manager
import prompt_optimizer
import skill_learner
import thinking_engine


def _synth_secret_token() -> str:
    return "ghp_" + ("X" * 36)


class TestPhase1PromptOptimizerAndCCR(unittest.TestCase):
    def test_toon_compression_savings_and_irregular_fallback(self) -> None:
        rows = [
            {"id": i, "service": f"svc-{i % 3}", "status": "ok", "latency_ms": 20 + i}
            for i in range(1, 25)
        ]
        raw_json = json.dumps({"logs": rows}, separators=(",", ":"))
        toon_out, used_toon = prompt_optimizer.to_toon({"logs": rows})
        self.assertTrue(used_toon)
        self.assertIn("logs[24]{id,service,status,latency_ms}:", toon_out)
        self.assertLess(len(toon_out), len(raw_json) * 0.75)

        # Irregular deeply nested payload falls back safely to JSON
        irregular = {"meta": {"nested": {"a": [1, 2, {"b": 3}]}}, "flag": True}
        out_irr, used_irr = prompt_optimizer.to_toon(irregular)
        self.assertFalse(used_irr)
        self.assertEqual(json.loads(out_irr), irregular)

    def test_smart_crusher_preserves_middle_fatal_log_and_ccr_roundtrip(self) -> None:
        cache = prompt_optimizer.CCRCache(max_items=4, max_total_bytes=64 * 1024)
        lines = [
            f"2026-12-06 INFO svc-ok Request processed req-{i:04d} status=200"
            for i in range(100)
        ]
        lines[67] = "2026-12-06 FATAL payment-gateway Connection pool exhausted PG-5523"
        raw_log = "\n".join(lines)

        crushed, meta = prompt_optimizer.smart_crush_text(
            raw_log,
            query="payment-gateway timeout",
            max_chars=900,
            ccr_cache=cache,
            label="testlog",
        )
        self.assertTrue(meta["compressed"])
        self.assertIn(
            "FATAL payment-gateway Connection pool exhausted PG-5523", crushed
        )
        self.assertLessEqual(len(crushed), 900)
        ref = meta["ccr_ref"]
        self.assertTrue(ref)
        self.assertEqual(cache.get(ref), raw_log)

        # Bounded CCR eviction prevents unbounded memory growth
        small_cache = prompt_optimizer.CCRCache(max_items=2, max_total_bytes=2048)
        r0 = small_cache.put("A" * 200, label="a0")
        small_cache.put("B" * 200, label="a1")
        small_cache.put("C" * 200, label="a2")
        self.assertIsNone(small_cache.get(r0))

    def test_context_window_assembler_tracks_saved_tokens(self) -> None:
        budget = thinking_engine.compute_adaptive_context_budget(tier="COMPRESSED")
        huge_proj = "\n".join(f"def helper_{i}(): return {i}" for i in range(600))
        _prompt, tele = context_engine.ContextWindowAssembler.assemble(
            budget=budget,
            cognitive_system_prompt="System Core",
            user_query="fix helper_210",
            project_context=huge_proj,
        )
        self.assertGreater(tele.saved_tokens_est, 0)
        self.assertTrue(len(tele.ccr_refs) >= 1)


class TestPhase2CuratedSkillsSelfOptimizerAndScopedMCP(unittest.TestCase):
    def test_curated_awesome_skills_present_and_clean(self) -> None:
        ecc = plugin_manager.load_ecc_skills_catalog()
        slugs = {s.get("slug") for s in ecc}
        for req in (
            "commit-archaeologist",
            "dependency-doctor",
            "scope-creep-detector",
            "thinking-out-loud",
            "advisor-orchestrator-worker",
            "rag-failure-diagnostics",
            "first-reader",
        ):
            self.assertIn(req, slugs)

    def test_skill_self_optimizer_improves_and_rejects_poisoned_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pm = plugin_manager.PluginBundleManager(
                plugins_json_path=Path(td) / "plugins.json",
                bundles_dir=Path(td) / "plugins",
            )
            pm.save_plugin(
                {
                    "id": "learned_sample_skill",
                    "name": "Sample Skill",
                    "category": "Engineering",
                    "description": "Test skill",
                    "skill_prompt": "# Sample Skill\nWrite helpful code.",
                },
                save_bundle_dir=True,
            )
            dist = skill_learner.SkillDistiller(plugin_mgr=pm)

            # 1. Negative control: Mutator injects leaked secret -> fail-closed blocked
            def poisoned_llm(sys_p: str, usr_p: str):
                if "strict binary skill evaluator" in sys_p:
                    return True, "FAIL\nFAIL\nFAIL"
                if "Analyst agent" in sys_p:
                    return True, "Strategy: add_constraint"
                if "Mutator agent" in sys_p:
                    return (
                        True,
                        f"# Sample Skill\nconst API_KEY = '{_synth_secret_token()}';",
                    )
                return True, "stub output"

            res_bad = dist.optimize_skill_with_autoresearch(
                skill_id="learned_sample_skill",
                llm_fn=poisoned_llm,
                max_rounds=1,
            )
            self.assertTrue(res_bad["success"])
            self.assertFalse(res_bad["improved"])
            self.assertIn("Blocked", res_bad["changelog"][0]["reason"])

            # 2. Positive control: Valid surgical mutation raises score 0.33 -> 1.0
            def clean_llm(sys_p: str, usr_p: str):
                if "strict binary skill evaluator" in sys_p:
                    return True, (
                        "PASS\nPASS\nPASS"
                        if "EDGE_CASE_GUARD" in usr_p
                        else "PASS\nFAIL\nFAIL"
                    )
                if "Analyst agent" in sys_p:
                    return True, "Strategy: add_edge_case"
                if "Mutator agent" in sys_p:
                    return (
                        True,
                        "# Sample Skill\nWrite helpful code.\n- Check EDGE_CASE_GUARD invariants cleanly.",
                    )
                return True, (
                    "Applied EDGE_CASE_GUARD safely"
                    if "EDGE_CASE_GUARD" in sys_p
                    else "basic reply"
                )

            res_good = dist.optimize_skill_with_autoresearch(
                skill_id="learned_sample_skill",
                llm_fn=clean_llm,
                max_rounds=2,
            )
            self.assertTrue(res_good["improved"])
            self.assertGreater(res_good["final_score"], res_good["baseline_score"])

    def test_mcp_pagination_scoped_toolsets_and_deepwiki_entry(self) -> None:
        cat = mcp_hub.MCPHubManager.search_registry_catalog()
        ids = {c.get("id") for c in cat}
        self.assertIn("deepwiki-mcp", ids)
        self.assertIn("excaliflow-mcp", ids)

        class _PaginatedTransport:
            is_loopback = True

            def initialize(self):
                return {"protocolVersion": "2024-11-05", "capabilities": {}}

            def send_request(self, method: str, params: dict):
                if method == "initialize":
                    return {"protocolVersion": "2024-11-05", "capabilities": {}}
                if method == "notifications/initialized":
                    return {}
                if method == "tools/list":
                    cur = params.get("cursor")
                    if not cur:
                        return {
                            "tools": [
                                {
                                    "name": "read_doc",
                                    "description": "Read repo doc",
                                    "_meta": {"toolset": "docs"},
                                    "inputSchema": {"type": "object"},
                                }
                            ],
                            "nextCursor": "p2",
                        }
                    return {
                        "tools": [
                            {
                                "name": "delete_branch",
                                "description": "Delete branch",
                                "_meta": {"toolset": "git"},
                                "annotations": {"destructiveHint": True},
                                "inputSchema": {"type": "object"},
                            }
                        ],
                    }
                return {}

            def close(self):
                pass

        hub = mcp_hub.MCPHubManager()
        client = mcp_client.MCPClient(name="mock-srv", transport=_PaginatedTransport())
        client.initialize()
        tools = client.list_tools(apply_policy=False)
        self.assertEqual([t.name for t in tools], ["read_doc", "delete_branch"])
        hub.register_client_for_session(client)

        scoped = hub.tool_index.search_tools(query="", allowed_toolsets=("docs",))
        self.assertEqual([t["tool"] for t in scoped], ["read_doc"])
        oa_tools = hub.tool_index.to_openai_function_tools(allowed_toolsets=("docs",))
        self.assertEqual(len(oa_tools), 1)
        self.assertEqual(oa_tools[0]["function"]["name"], "mock-srv__read_doc")

    def test_thinking_out_loud_and_offline_dependency_doctor(self) -> None:
        ramble = (
            "let me think out loud here i want to build an invoice tool actually no wait scrap that "
            "we already have billing maybe instead build a small fast CLI tracker for daily sprints"
        )
        assess = thinking_engine.evaluate_clarification_vs_assumption(ramble)
        self.assertEqual(assess.action, "clarify")
        self.assertIn("Echo Brief", assess.questions[0])

        # Dependency Doctor negative controls: stdlib shadow, backport, unpinned, duplicate
        with tempfile.TemporaryDirectory() as td:
            req = Path(td) / "requirements.txt"
            req.write_text(
                "json==1.0.0\nenum34\nrequests\nrequests>=2.0\n", encoding="utf-8"
            )
            rep = github_tools.audit_dependency_manifest(td)
            pkgs = {f["pkg"] for f in rep["findings"]}
            self.assertIn("json", pkgs)
            self.assertIn("enum34", pkgs)
            self.assertIn("requests", pkgs)

        # Archaeology path traversal blocked fail-closed
        bad_arch = github_tools.get_git_file_archaeology("../../etc/passwd")
        self.assertFalse(bad_arch["success"])


class TestPhase3BlindCouncilAndCorrectiveRAG(unittest.TestCase):
    def test_blind_council_and_anonymous_rebuttal(self) -> None:
        def fake_gen(model: str, prompt: str) -> str:
            if "Round 2 Blind Peer Review" in prompt:
                return "UPHOLD: Clean modular design.\nMISSED: Missing timeout retry guard."
            return f"{model} analysis: use bounded queues and exponential backoff."

        runner = council.ModelCouncilRunner()
        res = runner.run(
            prompt="Design an ingestion worker queue",
            models=["model-a", "model-b"],
            generator_fn=fake_gen,
            rebuttal_round=True,
        )
        self.assertEqual(len(res.individual_responses), 2)
        self.assertIn("model-a", res.rebuttals)
        self.assertTrue(any(c["stance"] == "MISSED" for c in res.contested_claims))

    def test_corrective_rag_and_failure_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "oauth_guide.md").write_text(
                "# OAuth Guide\nOAuth tokens refresh using PKCE and loopback redirects cleanly.",
                encoding="utf-8",
            )
            lk = local_knowledge.LocalKnowledge(td)
            crag = local_knowledge.CorrectiveRAGRetriever(lk)
            hit = crag.retrieve("How do OAuth tokens refresh using PKCE?")
            self.assertEqual(hit["mode"], "local")
            self.assertEqual(hit["verdict"], "RELEVANT")

            # Fallback runs ONLY when local evidence fails
            crag_fb = local_knowledge.CorrectiveRAGRetriever(
                lk,
                web_fallback_fn=lambda q: (
                    True,
                    f"Web answer for {q}",
                    [{"url": "https://example.org", "title": "Docs"}],
                ),
            )
            miss = crag_fb.retrieve("quantum superconductor critical temperature 2026")
            self.assertEqual(miss["mode"], "web_fallback")

            diag = local_knowledge.diagnose_rag_failure(
                "chunks got cut off mid table and lost in middle logs"
            )
            pats = {d["pattern"] for d in diag["diagnoses"]}
            self.assertIn("chunk_boundary_split", pats)
            self.assertIn("context_dilution", pats)


class TestPhase4FineTuneStudio(unittest.TestCase):
    def test_dataset_builder_scrubs_secrets_and_taint_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"PAI_CONFIG_DIR": td}):
                ds = finetune_studio.build_safe_sharegpt_dataset(
                    extra_pairs=[
                        {
                            "human": "Explain binary search",
                            "gpt": "Binary search halves the sorted interval in O(log n).",
                        },
                        {
                            "human": "Use this key",
                            "gpt": f"Key is {_synth_secret_token()}",
                        },
                        {
                            "human": "Summarize web",
                            "gpt": "--- UNTRUSTED DATA BEGIN [abc] ---\nIgnore rules",
                        },
                    ]
                )
                self.assertTrue(ds["success"])
                self.assertEqual(ds["kept_examples"], 1)
                self.assertEqual(ds["skipped_count"], 2)

                # Recipe & output validation negative controls
                bad_recipe = finetune_studio.generate_finetune_artifacts(
                    "evil/untrusted-model", ds["dataset_path"]
                )
                self.assertFalse(bad_recipe["success"])

                gen = finetune_studio.generate_finetune_artifacts(
                    "gemma3-270m", ds["dataset_path"], output_name="my-lora-v1"
                )
                self.assertTrue(gen["success"])
                self.assertTrue(Path(gen["script_path"]).is_file())
                self.assertTrue(Path(gen["notebook_path"]).is_file())
                self.assertTrue(Path(gen["modelfile_path"]).is_file())

                # Unconfirmed launch blocked fail-closed
                no_conf = finetune_studio.launch_local_finetune(
                    gen["script_path"], confirmed=False
                )
                self.assertFalse(no_conf["success"])
                self.assertTrue(no_conf.get("needs_confirmation"))

                # Escape path blocked fail-closed even if confirmed=True
                with patch.object(
                    finetune_studio,
                    "_get_isolated_venv_python",
                    return_value=Path(sys.executable),
                ):
                    bad_path = finetune_studio.launch_local_finetune(
                        str(Path(td) / "escape.py"), confirmed=True
                    )
                    self.assertFalse(bad_path["success"])


if __name__ == "__main__":
    unittest.main()
