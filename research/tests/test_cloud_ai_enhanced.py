"""Unit Tests for Enhanced Cloud AI Subsystem, 4D Quota Ledger, and Fallback Engine."""

import json
import os
import sys
import unittest
from unittest.mock import patch

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
RESEARCH_DIR = os.path.dirname(TEST_DIR)
if RESEARCH_DIR not in sys.path:
    sys.path.insert(0, RESEARCH_DIR)

import cloud_ai  # noqa: E402
from quota_engine import QuotaLedger  # noqa: E402


class TestEnhancedCloudAI(unittest.TestCase):
    def setUp(self):
        # Reset singleton ledger with clean in-memory ledger for test isolation
        QuotaLedger._instance = QuotaLedger(persistent=False)
        self.ledger = QuotaLedger._instance

    def test_quota_ledger_sliding_window_rpm(self):
        """Verify that RPM window respects cap and sliding window expiry."""
        prov = "test_prov"
        key = "test_key_123"

        # Initially available
        avail, reason = self.ledger.is_available(prov, key, rpm_cap=2, rpd_cap=100)
        self.assertTrue(avail)

        # Acquire and release lease 1
        l1 = self.ledger.acquire_lease(prov, key, estimated_tokens=100)
        self.ledger.release_lease(l1, success=True, status_code=200)

        # 1 request in minute, cap is 2 -> still available
        avail, reason = self.ledger.is_available(prov, key, rpm_cap=2, rpd_cap=100)
        self.assertTrue(avail)

        # Acquire and release lease 2
        l2 = self.ledger.acquire_lease(prov, key, estimated_tokens=100)
        self.ledger.release_lease(l2, success=True, status_code=200)

        # 2 requests in minute, cap is 2 -> now throttled
        avail, reason = self.ledger.is_available(prov, key, rpm_cap=2, rpd_cap=100)
        self.assertFalse(avail)
        self.assertIn("RPM cap reached", reason)

    def test_in_flight_leases_block_concurrency_race(self):
        """In-flight leases must count toward RPM while requests are in flight."""
        prov = "race_prov"
        key = "key_abc"

        avail, _ = self.ledger.is_available(prov, key, rpm_cap=1)
        self.assertTrue(avail)

        # Acquire lease (request is now in flight)
        l1 = self.ledger.acquire_lease(prov, key)

        # Second caller should be blocked immediately due to active lease
        avail, reason = self.ledger.is_available(prov, key, rpm_cap=1)
        self.assertFalse(avail)
        self.assertIn("RPM cap reached", reason)

        # Release lease
        self.ledger.release_lease(l1, success=True)

    def test_cooldown_ladder_escalation(self):
        """HTTP 429 should place key in escalating cooldown ladder."""
        prov = "cooldown_prov"
        key = "fail_key"

        # Initially 0s cooldown
        self.assertEqual(self.ledger.get_cooldown_remaining(prov, key), 0.0)

        # First 429 -> Level 0 ladder (30s)
        dur1 = self.ledger.record_failure(prov, key, status_code=429)
        self.assertEqual(dur1, 30.0)
        self.assertGreater(self.ledger.get_cooldown_remaining(prov, key), 25.0)

        # Second 429 -> Level 1 ladder (60s)
        dur2 = self.ledger.record_failure(prov, key, status_code=429)
        self.assertEqual(dur2, 60.0)

        # Third 429 -> Level 2 ladder (300s)
        dur3 = self.ledger.record_failure(prov, key, status_code=429)
        self.assertEqual(dur3, 300.0)

    def test_multi_key_pooling_and_rotation(self):
        """Verify adding, removing, and pooling multiple keys per provider."""
        test_prov = "groq_test"
        k1 = "gsk_key_one"
        k2 = "gsk_key_two"

        with patch.object(cloud_ai, "get_cloud_credentials_path"):
            # Test in-memory config dict
            mem_cfg = {"keys": {}}
            with (
                patch.object(cloud_ai, "load_cloud_config", return_value=mem_cfg),
                patch.object(cloud_ai, "save_cloud_config"),
            ):
                # Add first key
                ok1 = cloud_ai.add_provider_key(test_prov, k1)
                self.assertTrue(ok1)

                # Add second key
                ok2 = cloud_ai.add_provider_key(test_prov, k2)
                self.assertTrue(ok2)

                keys = cloud_ai.get_provider_keys(test_prov)
                self.assertIn(k1, keys)
                self.assertIn(k2, keys)
                self.assertEqual(len(keys), 2)

                # Remove first key
                ok_rem = cloud_ai.remove_provider_key(test_prov, k1)
                self.assertTrue(ok_rem)
                keys_after = cloud_ai.get_provider_keys(test_prov)
                self.assertNotIn(k1, keys_after)
                self.assertIn(k2, keys_after)

    def test_virtual_models_identification(self):
        """Virtual models (auto, auto:fast, auto:smart, fusion) must be recognized as cloud models."""
        self.assertTrue(cloud_ai.is_cloud_model("auto"))
        self.assertTrue(cloud_ai.is_cloud_model("auto:fast"))
        self.assertTrue(cloud_ai.is_cloud_model("auto:smart"))
        self.assertTrue(cloud_ai.is_cloud_model("fusion"))
        self.assertTrue(cloud_ai.is_cloud_model("gemini-2.5-flash"))
        self.assertTrue(cloud_ai.is_cloud_model("llama-3.3-70b"))
        self.assertTrue(
            cloud_ai.is_cloud_model("meta-llama/llama-3.3-70b-instruct:free")
        )
        self.assertTrue(cloud_ai.is_cloud_model("deepseek-chat"))
        self.assertTrue(cloud_ai.is_cloud_model("deepseek-reasoner"))
        # Local Ollama models must strictly NOT be classified as cloud models
        self.assertFalse(cloud_ai.is_cloud_model("llama3.2:3b"))
        self.assertFalse(cloud_ai.is_cloud_model("deepseek-r1:7b"))
        self.assertFalse(cloud_ai.is_cloud_model("mistral:7b"))
        self.assertFalse(cloud_ai.is_cloud_model("qwen2.5-coder:7b"))

    def test_resolve_local_virtual_model(self):
        """Verify intelligent local mapping for fast, smart, and balanced auto models."""
        installed = ["deepseek-r1:7b", "llama3.2:1b", "llama3.2:3b", "qwen2.5-coder:7b"]

        # Fast should pick smallest/lightest model
        fast_choice = cloud_ai.resolve_local_virtual_model("auto:fast", installed)
        self.assertEqual(fast_choice, "llama3.2:1b")

        # Smart should pick deepest reasoning model (DeepSeek R1)
        smart_choice = cloud_ai.resolve_local_virtual_model("auto:smart", installed)
        self.assertEqual(smart_choice, "deepseek-r1:7b")

        # Auto should pick balanced model
        auto_choice = cloud_ai.resolve_local_virtual_model("auto", installed)
        self.assertIn(
            auto_choice, ["qwen2.5-coder:7b", "deepseek-r1:7b", "llama3.2:3b"]
        )

    def test_automatic_failover_on_429(self):
        """When candidate 1 returns 429, candidate 2 must be tried automatically and succeed."""
        fake_candidates = [
            {
                "provider": "prov1",
                "model": "m1",
                "endpoint": "http://prov1/v1",
                "key": "k1",
                "rpm_cap": 30,
                "rpd_cap": 1000,
            },
            {
                "provider": "prov2",
                "model": "m2",
                "endpoint": "http://prov2/v1",
                "key": "k2",
                "rpm_cap": 30,
                "rpd_cap": 1000,
            },
        ]

        # Candidate 1 fails with 429, Candidate 2 succeeds with 200
        call_count = 0

        def fake_single_request(candidate, prompt, system_prompt, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            if candidate["provider"] == "prov1":
                return False, "Rate limit exceeded (429)", 429
            return True, "Success from candidate 2!", 200

        with (
            patch.object(
                cloud_ai, "_resolve_candidate_chain", return_value=fake_candidates
            ),
            patch.object(
                cloud_ai,
                "_execute_single_cloud_request",
                side_effect=fake_single_request,
            ),
        ):
            ok, reply = cloud_ai.query_cloud_ai("Test question", model="auto")
            self.assertTrue(ok)
            self.assertEqual(reply, "Success from candidate 2!")
            self.assertEqual(call_count, 2)

    def test_model_fusion_synthesis(self):
        """Fusion virtual model should query panel in parallel and synthesize with judge."""
        fake_candidates = [
            {
                "provider": "groq",
                "model": "llama-3.3-70b",
                "endpoint": "http://ep1",
                "key": "k1",
                "rpm_cap": 30,
                "rpd_cap": 1000,
            },
            {
                "provider": "gemini",
                "model": "gemini-2.0-flash",
                "endpoint": "http://ep2",
                "key": "k2",
                "rpm_cap": 30,
                "rpd_cap": 1000,
            },
        ]

        def fake_single_request(cand, prompt, *args, **kwargs):
            if "Chief Intelligence Judge" in prompt:
                return True, "Synthesized consensus by Judge.", 200
            return True, f"Draft answer from {cand['provider']}", 200

        with (
            patch.object(
                cloud_ai, "_resolve_candidate_chain", return_value=fake_candidates
            ),
            patch.object(
                cloud_ai,
                "_execute_single_cloud_request",
                side_effect=fake_single_request,
            ),
        ):
            ok, reply = cloud_ai.query_cloud_ai("What is Rust?", model="fusion")
            self.assertTrue(ok)
            self.assertIn("Synthesized consensus", reply)

    def test_freellmapi_providers_and_zero_key_exclusion(self):
        """Verify FreeLLMAPI-sourced keyless/free providers stay isolated from usable user key checks."""
        for expected in (
            "kilo",
            "ovh",
            "llm7",
            "aihorde",
            "nvidia",
            "huggingface",
            "cohere",
            "zhipu",
            "siliconflow",
            "ollama_cloud",
        ):
            self.assertIn(expected, cloud_ai.CLOUD_PROVIDERS)
        for zero_p in ("kilo", "ovh", "llm7", "aihorde", "pollinations"):
            self.assertTrue(cloud_ai.CLOUD_PROVIDERS[zero_p].get("zero_key"))
        # Local Ollama model classification must stay False
        self.assertFalse(cloud_ai.is_cloud_model("llama3.2:3b"))
        self.assertTrue(
            cloud_ai.is_cloud_model("nvidia/nemotron-3-super-120b-a12b:free")
        )
        self.assertTrue(cloud_ai.is_cloud_model("qwen3-coder-next"))

        # Without personal keys, zero_key providers alone must not count as configured user keys
        with (
            patch.object(
                cloud_ai,
                "load_cloud_config",
                return_value={"keys": {}, "configured_models": []},
            ),
            patch.dict(os.environ, {}, clear=True),
        ):
            self.assertFalse(cloud_ai.has_usable_cloud_keys())

    def test_test_provider_connection_custom_url_and_image_probe(self):
        """Test custom Connect Cloud AI ping (success green / auth fail red) and image /models probe."""
        import urllib.parse

        captured_reqs = []

        class _OkResp:
            def __init__(self, body: bytes):
                self._body = body

            def read(self, n: int = -1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, timeout=15.0):
            captured_reqs.append(req)
            if req.get_method() == "GET":
                return _OkResp(b'{"models": []}')
            return _OkResp(
                json.dumps({"choices": [{"message": {"content": "PONG"}}]}).encode(
                    "utf-8"
                )
            )

        dyn_test_key = "".join(["sk-test-", "ConnProbe_" * 3])
        with (
            patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}),
            patch.object(
                cloud_ai,
                "validate_url",
                return_value=(
                    urllib.parse.urlsplit(
                        "https://api.example.com/v1/chat/completions"
                    ),
                    ["93.184.216.34"],
                ),
            ),
            patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            ok, msg, sec = cloud_ai.test_provider_connection(
                provider="custom",
                key=dyn_test_key,
                provider_url="https://api.example.com/v1",
                model_name="custom-fast-1",
                model_type="chat",
            )
            self.assertTrue(ok)
            self.assertIn("Connection verified", msg)
            self.assertGreaterEqual(sec, 0.0)
            sent_body = json.loads(captured_reqs[-1].data.decode("utf-8"))
            self.assertEqual(sent_body["model"], "custom-fast-1")
            self.assertGreaterEqual(sent_body["max_tokens"], 16)

        # Negative control: HTTP 401 returns False (red status trigger)
        import io
        import urllib.error

        err_401 = urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b"invalid key"),
        )
        with (
            patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}),
            patch.object(
                cloud_ai,
                "validate_url",
                return_value=(
                    urllib.parse.urlsplit(
                        "https://api.example.com/v1/chat/completions"
                    ),
                    ["93.184.216.34"],
                ),
            ),
            patch("urllib.request.urlopen", side_effect=err_401),
        ):
            ok_bad, msg_bad, _ = cloud_ai.test_provider_connection(
                provider="custom",
                key="bad-key",
                provider_url="https://api.example.com/v1",
                model_name="custom-fast-1",
            )
            self.assertFalse(ok_bad)
            self.assertIn("401", msg_bad)

        # Image endpoint probe uses GET /models with X-Goog-Api-Key header (never ?key= query)
        with (
            patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}),
            patch.object(
                cloud_ai,
                "validate_url",
                return_value=(
                    urllib.parse.urlsplit(
                        "https://generativelanguage.googleapis.com/v1beta/models"
                    ),
                    ["142.250.190.10"],
                ),
            ),
            patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            ok_img, msg_img, _ = cloud_ai.test_provider_connection(
                provider="gemini",
                key=dyn_test_key,
                provider_url="https://generativelanguage.googleapis.com/v1beta",
                model_name="imagen-3.0-generate-002",
                model_type="image",
            )
            self.assertTrue(ok_img)
            self.assertIn("models reachable", msg_img)
            last_req = captured_reqs[-1]
            self.assertNotIn("?key=", last_req.full_url)
            self.assertEqual(last_req.get_header("X-goog-api-key"), dyn_test_key)

    def test_cowork_and_team_support_zero_key_cloud_models(self):
        """Cowork tasks, bridge _can_route_model_via_cloud, and TeamRoleModelRegistry accept zero-key cloud models."""
        import tempfile
        from pathlib import Path

        import cowork
        import multi_agent

        repo_root = os.path.dirname(os.path.dirname(TEST_DIR))
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        # 1. Explicit zero-key cloud model routes via cloud when online even with zero personal API keys; fails closed offline
        with (
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=False),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
        ):
            self.assertTrue(
                bridge_server._can_route_model_via_cloud(
                    "nvidia/nemotron-3-super-120b-a12b:free"
                )
            )
            self.assertTrue(bridge_server._can_route_model_via_cloud("gpt-oss-20b"))
            self.assertFalse(bridge_server._can_route_model_via_cloud("auto"))
            self.assertFalse(bridge_server._can_route_model_via_cloud("llama3.2:3b"))
        with (
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
        ):
            self.assertFalse(
                bridge_server._can_route_model_via_cloud(
                    "nvidia/nemotron-3-super-120b-a12b:free"
                )
            )

        # 2. Cowork step runner executes explicit zero-key model via query_cloud_ai
        with (
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=False),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server,
                "query_cloud_ai",
                return_value=(True, "<verdict>CONFIRMED</verdict>"),
            ) as mock_qc,
        ):
            ok_cw, rep_cw = bridge_server._run_cowork_step_llm(
                "Step 1",
                "Sys",
                num_ctx=4096,
                max_tokens=512,
                target_model="gpt-oss-20b",
            )
            self.assertTrue(ok_cw)
            self.assertIn("CONFIRMED", rep_cw)
            mock_qc.assert_called_once()
            self.assertEqual(mock_qc.call_args.kwargs.get("model"), "gpt-oss-20b")

        # 3. TeamRoleModelRegistry honors zero-key cloud override & assignment even when local models exist
        with patch.object(
            multi_agent,
            "discover_available_models",
            return_value=["llama3.2:3b", "qwen2.5-coder:7b"],
        ):
            reg = multi_agent.TeamRoleModelRegistry(
                model_override="nvidia/nemotron-3-super-120b-a12b:free"
            )
            self.assertEqual(
                reg.role_models["senior_developer"],
                "nvidia/nemotron-3-super-120b-a12b:free",
            )
            ok_set, status_msg = reg.set_role_model("pm", "gpt-oss-20b", persist=False)
            self.assertTrue(ok_set)
            self.assertIn("Zero-Key", status_msg)

        # 4. CoworkOrchestrator persists explicit zero-key task model_name
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(Path, "home", return_value=Path(td)),
        ):
            orch = cowork.CoworkOrchestrator(workspace_path=td)
            task = orch.start_task(
                title="Zero-key Cowork Test",
                goal="Verify model storage",
                mode="solo",
                model_name="nvidia/nemotron-3-super-120b-a12b:free",
            )
            self.assertEqual(task.model_name, "nvidia/nemotron-3-super-120b-a12b:free")


if __name__ == "__main__":
    unittest.main()
