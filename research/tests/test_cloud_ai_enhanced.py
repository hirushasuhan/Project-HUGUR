"""Unit Tests for Enhanced Cloud AI Subsystem, 4D Quota Ledger, and Fallback Engine."""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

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


class TestCloudConfigStatCacheAndReuse(unittest.TestCase):
    """Tests for stat-validated cloud config caching, invalidation, and config reuse."""

    @staticmethod
    def _invalidate_all_cloud_caches():
        cloud_ai._invalidate_cloud_config_cache()
        r_cloud = sys.modules.get("research.cloud_ai")
        if (
            r_cloud is not None
            and r_cloud is not cloud_ai
            and hasattr(r_cloud, "_invalidate_cloud_config_cache")
        ):
            r_cloud._invalidate_cloud_config_cache()

    def setUp(self):
        import tempfile

        self._tmp_dir = tempfile.TemporaryDirectory()
        self._orig_cfg_dir = os.environ.get("PAI_CONFIG_DIR")
        os.environ["PAI_CONFIG_DIR"] = self._tmp_dir.name
        self._invalidate_all_cloud_caches()
        QuotaLedger._instance = QuotaLedger(persistent=False)

    def tearDown(self):
        self._invalidate_all_cloud_caches()
        if self._orig_cfg_dir is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._orig_cfg_dir
        self._tmp_dir.cleanup()

    @staticmethod
    def _build_multi_key_config(num_keys: int = 20):
        providers = ["gemini", "groq", "cerebras", "nvidia", "openrouter"]
        keys = {p: [] for p in providers}
        for i in range(num_keys):
            prov = providers[i % len(providers)]
            # Construct synthetic test key dynamically to keep secret scanners clean
            keys[prov].append("".join(["hugur-test-", prov, "-", str(i), "-val"]))
        return {
            "active_provider": "gemini",
            "active_model": "gemini-2.5-flash",
            "keys": keys,
            "custom_endpoint": "",
            "configured_models": [],
            "key_rotation_strategy": "round-robin",
        }

    def test_cache_invalidation_on_save_external_edit_delete_and_env_switch(self):
        import tempfile
        from pathlib import Path

        k1 = "".join(["hugur-key-", "alpha-1"])
        k2 = "".join(["hugur-key-", "beta-2"])
        k3 = "".join(["hugur-key-", "gamma-3"])
        k_other = "".join(["hugur-key-", "other-dir-4"])

        # 1. Initial save & load populates cache
        cloud_ai.save_cloud_config(
            {"active_provider": "groq", "keys": {"groq": [k1]}, "configured_models": []}
        )
        first = cloud_ai.load_cloud_config()
        self.assertEqual(first["keys"]["groq"], [k1])

        # 2. save_cloud_config invalidates cache immediately
        cloud_ai.save_cloud_config(
            {"active_provider": "groq", "keys": {"groq": [k2]}, "configured_models": []}
        )
        second = cloud_ai.load_cloud_config()
        self.assertEqual(second["keys"]["groq"], [k2])

        # 3. External disk overwrite invalidates cache via stat change
        cfg_path = cloud_ai.get_cloud_credentials_path()
        external_payload = json.dumps(
            {
                "active_provider": "gemini",
                "keys": {"gemini": [k3, k1]},
                "configured_models": [],
            }
        )
        cfg_path.write_text(external_payload, encoding="utf-8")
        # Bump mtime explicitly in case filesystem mtime granularity matches the previous write
        st = cfg_path.stat()
        os.utime(cfg_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        third = cloud_ai.load_cloud_config()
        self.assertEqual(third["keys"].get("gemini"), [k3, k1])
        self.assertNotIn("groq", third["keys"])

        # 4. PAI_CONFIG_DIR switch returns the new directory's config
        with tempfile.TemporaryDirectory() as other_dir:
            other_cfg = Path(other_dir) / "cloud_ai.json"
            other_cfg.write_text(
                json.dumps(
                    {
                        "active_provider": "nvidia",
                        "keys": {"nvidia": [k_other]},
                        "configured_models": [],
                    }
                ),
                encoding="utf-8",
            )
            os.environ["PAI_CONFIG_DIR"] = other_dir
            switched = cloud_ai.load_cloud_config()
            self.assertEqual(switched["keys"].get("nvidia"), [k_other])
            self.assertNotIn("gemini", switched["keys"])
            os.environ["PAI_CONFIG_DIR"] = self._tmp_dir.name

        # 5. File deletion invalidates cache and returns default empty config
        cfg_path.unlink()
        deleted = cloud_ai.load_cloud_config()
        self.assertEqual(deleted["keys"], {})
        self.assertEqual(deleted["active_provider"], "")

    def test_mutation_isolation_deepcopy(self):
        k1 = "".join(["hugur-iso-", "key-1"])
        cloud_ai.save_cloud_config(
            {
                "active_provider": "groq",
                "active_model": "llama-3.3-70b-versatile",
                "keys": {"groq": [k1]},
                "configured_models": [{"model_name": "m1", "api_key": k1}],
            }
        )

        # Cold load -> mutate returned dict
        cfg1 = cloud_ai.load_cloud_config()
        cfg1["active_provider"] = "mutated"
        cfg1["keys"]["groq"].append("injected-key")
        cfg1["configured_models"][0]["model_name"] = "tampered"

        # Warm hit -> must be untouched, and mutating again must not affect subsequent hits
        cfg2 = cloud_ai.load_cloud_config()
        self.assertEqual(cfg2["active_provider"], "groq")
        self.assertEqual(cfg2["keys"]["groq"], [k1])
        self.assertEqual(cfg2["configured_models"][0]["model_name"], "m1")

        cfg2["keys"]["groq"].clear()
        cfg3 = cloud_ai.load_cloud_config()
        self.assertEqual(cfg3["keys"]["groq"], [k1])

    def test_cold_and_warm_load_regression_guard(self):
        from pathlib import Path

        import multi_agent

        repo_root = os.path.dirname(os.path.dirname(TEST_DIR))
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        num_keys = 20
        cloud_ai.save_cloud_config(self._build_multi_key_config(num_keys))

        orig_read_text = Path.read_text
        orig_load = cloud_ai.load_cloud_config
        orig_unprotect = cloud_ai.unprotect_secret

        def _measure_cloud_ai_call(fn):
            cloud_ai._invalidate_cloud_config_cache()
            counts = {"load_calls": 0, "disk_reads": 0, "unprotect_calls": 0}

            def _counting_read_text(self_path, *args, **kwargs):
                if self_path.name == "cloud_ai.json":
                    counts["disk_reads"] += 1
                return orig_read_text(self_path, *args, **kwargs)

            def _counting_load():
                counts["load_calls"] += 1
                return orig_load()

            def _counting_unprotect(blob):
                counts["unprotect_calls"] += 1
                return orig_unprotect(blob)

            with (
                patch.object(Path, "read_text", _counting_read_text),
                patch.object(cloud_ai, "load_cloud_config", side_effect=_counting_load),
                patch.object(
                    cloud_ai, "unprotect_secret", side_effect=_counting_unprotect
                ),
            ):
                fn()
                cold = dict(counts)
                counts["load_calls"] = 0
                counts["disk_reads"] = 0
                counts["unprotect_calls"] = 0
                fn()
                warm = dict(counts)
            return cold, warm

        for label, fn in [
            ("list_available_cloud_models", cloud_ai.list_available_cloud_models),
            ("has_usable_cloud_keys", cloud_ai.has_usable_cloud_keys),
            (
                "_resolve_candidate_chain",
                lambda: cloud_ai._resolve_candidate_chain("auto"),
            ),
            ("format_cloud_status", cloud_ai.format_cloud_status),
        ]:
            cold, warm = _measure_cloud_ai_call(fn)
            self.assertLessEqual(
                cold["load_calls"], 1, f"{label} cold load_calls={cold['load_calls']}"
            )
            self.assertEqual(
                cold["disk_reads"], 1, f"{label} cold disk_reads={cold['disk_reads']}"
            )
            self.assertLessEqual(
                cold["unprotect_calls"],
                num_keys,
                f"{label} cold unprotect={cold['unprotect_calls']}",
            )
            self.assertEqual(
                warm["disk_reads"], 0, f"{label} warm disk_reads={warm['disk_reads']}"
            )
            self.assertEqual(
                warm["unprotect_calls"],
                0,
                f"{label} warm unprotect={warm['unprotect_calls']}",
            )

        # Verify _handle_get_cloud_config and _has_usable_cloud_models via bridge_server's cloud_ai module
        bridge_cloud = bridge_server._cloud_ai_mod
        bridge_cloud._invalidate_cloud_config_cache()
        orig_bridge_load = bridge_cloud.load_cloud_config
        orig_bridge_unprotect = bridge_cloud.unprotect_secret

        counts = {"load_calls": 0, "disk_reads": 0, "unprotect_calls": 0}

        def _counting_read_text(self_path, *args, **kwargs):
            if self_path.name == "cloud_ai.json":
                counts["disk_reads"] += 1
            return orig_read_text(self_path, *args, **kwargs)

        def _counting_bridge_load():
            counts["load_calls"] += 1
            return orig_bridge_load()

        def _counting_bridge_unprotect(blob):
            counts["unprotect_calls"] += 1
            return orig_bridge_unprotect(blob)

        sent_payloads = []
        fake_handler = MagicMock()
        fake_handler._send_json = lambda payload: sent_payloads.append(payload)

        with (
            patch.object(Path, "read_text", _counting_read_text),
            patch.object(
                bridge_cloud, "load_cloud_config", side_effect=_counting_bridge_load
            ),
            patch.object(
                bridge_server, "load_cloud_config", side_effect=_counting_bridge_load
            ),
            patch.object(
                bridge_cloud, "unprotect_secret", side_effect=_counting_bridge_unprotect
            ),
        ):
            bridge_server.PAIBridgeHandler._handle_get_cloud_config(fake_handler)
            self.assertEqual(counts["load_calls"], 1)
            self.assertEqual(counts["disk_reads"], 1)
            self.assertEqual(counts["unprotect_calls"], num_keys)
            self.assertEqual(len(sent_payloads), 1)
            self.assertIn("providers", sent_payloads[0])

            # Warm _has_usable_cloud_models check
            counts["disk_reads"] = 0
            counts["unprotect_calls"] = 0
            self.assertTrue(multi_agent._has_usable_cloud_models())
            self.assertEqual(counts["disk_reads"], 0)
            self.assertEqual(counts["unprotect_calls"], 0)

    def test_concurrent_startup_pair_single_cold_read(self):
        import threading
        from pathlib import Path

        repo_root = os.path.dirname(os.path.dirname(TEST_DIR))
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        bridge_cloud = bridge_server._cloud_ai_mod
        num_keys = 20
        bridge_cloud.save_cloud_config(self._build_multi_key_config(num_keys))
        bridge_cloud._invalidate_cloud_config_cache()

        orig_read_text = Path.read_text
        orig_unprotect = bridge_cloud.unprotect_secret
        counts = {"disk_reads": 0, "unprotect_calls": 0}
        count_lock = threading.Lock()

        def _counting_read_text(self_path, *args, **kwargs):
            if self_path.name == "cloud_ai.json":
                with count_lock:
                    counts["disk_reads"] += 1
            return orig_read_text(self_path, *args, **kwargs)

        def _counting_unprotect(blob):
            with count_lock:
                counts["unprotect_calls"] += 1
            return orig_unprotect(blob)

        barrier = threading.Barrier(2)
        payloads = {}
        errors = []

        def _run_models():
            try:
                handler = MagicMock()
                handler._send_json = lambda p: payloads.__setitem__("models", p)
                barrier.wait(timeout=5)
                bridge_server.PAIBridgeHandler._handle_get_models(handler)
            except Exception as exc:
                errors.append(exc)

        def _run_config():
            try:
                handler = MagicMock()
                handler._send_json = lambda p: payloads.__setitem__("config", p)
                barrier.wait(timeout=5)
                bridge_server.PAIBridgeHandler._handle_get_cloud_config(handler)
            except Exception as exc:
                errors.append(exc)

        with (
            patch.object(Path, "read_text", _counting_read_text),
            patch.object(
                bridge_cloud, "unprotect_secret", side_effect=_counting_unprotect
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            patch.object(
                bridge_server, "get_current_model", return_value="gemini-2.5-flash"
            ),
        ):
            t1 = threading.Thread(target=_run_models)
            t2 = threading.Thread(target=_run_config)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

            self.assertEqual(errors, [])
            self.assertIn("models", payloads)
            self.assertIn("config", payloads)
            self.assertEqual(counts["disk_reads"], 1)
            self.assertEqual(counts["unprotect_calls"], num_keys)

            # Steady-state routing checks must perform 0 disk reads and 0 decryptions
            counts["disk_reads"] = 0
            counts["unprotect_calls"] = 0
            self.assertTrue(bridge_server.has_usable_cloud_keys())
            self.assertTrue(bridge_server.is_cloud_model("gemini-2.5-flash"))
            self.assertTrue(bridge_server._can_route_model_via_cloud("auto"))
            self.assertEqual(counts["disk_reads"], 0)
            self.assertEqual(counts["unprotect_calls"], 0)

    def test_windows_migration_caches_migrated_state(self):
        from pathlib import Path

        legacy_key = "".join(["hugur-win-", "legacy-1"])
        cfg_path = cloud_ai.get_cloud_credentials_path()
        cfg_path.write_text(
            json.dumps(
                {
                    "active_provider": "gemini",
                    "keys": {"gemini": [legacy_key]},
                    "configured_models": [],
                }
            ),
            encoding="utf-8",
        )
        cloud_ai._invalidate_cloud_config_cache()

        orig_read_text = Path.read_text
        counts = {"disk_reads": 0, "unprotect_calls": 0}

        def _counting_read_text(self_path, *args, **kwargs):
            if self_path.name == "cloud_ai.json":
                counts["disk_reads"] += 1
            return orig_read_text(self_path, *args, **kwargs)

        def _fake_protect(s):
            return f"dpapi:enc:{s}"

        def _fake_unprotect(s):
            counts["unprotect_calls"] += 1
            if s.startswith("dpapi:enc:"):
                return s[len("dpapi:enc:") :]
            return s

        with (
            patch.object(sys, "platform", "win32"),
            patch.object(Path, "read_text", _counting_read_text),
            patch.object(cloud_ai, "protect_secret", side_effect=_fake_protect),
            patch.object(cloud_ai, "unprotect_secret", side_effect=_fake_unprotect),
        ):
            first = cloud_ai.load_cloud_config()
            self.assertEqual(first["keys"]["gemini"], [legacy_key])
            self.assertEqual(counts["disk_reads"], 1)
            self.assertEqual(counts["unprotect_calls"], 1)
            # Verify on-disk migration occurred
            raw_disk = orig_read_text(cfg_path, encoding="utf-8")
            self.assertIn("dpapi:enc:", raw_disk)

            # Second load must hit the post-migration cache with 0 disk reads / 0 decryptions
            counts["disk_reads"] = 0
            counts["unprotect_calls"] = 0
            second = cloud_ai.load_cloud_config()
            self.assertEqual(second["keys"]["gemini"], [legacy_key])
            self.assertEqual(counts["disk_reads"], 0)
            self.assertEqual(counts["unprotect_calls"], 0)


class TestCloudStatusJsonRedaction(unittest.TestCase):
    """Verify API keys are redacted via mask_cloud_config in cmd_cloud status --json."""

    def test_mask_cloud_config_preserves_has_key_and_immutability(self):
        long_list_key = "".join(["sk-", "TESTSECRETKEY", "1234567890"])
        long_str_key = "".join(["gsk_", "LONGSTRINGKEY", "9876543210"])
        short_key = "".join(["ab", "cd123456"])  # 10 chars -> ***
        model_secret = "".join(["sk-", "CUSTOMMODELSECRET", "5555"])

        original = {
            "active_provider": "openai",
            "active_model": "gpt-4o",
            "keys": {
                "openai": [long_list_key, short_key, "", "   "],
                "groq": long_str_key,
                "empty_str": "",
                "short_str": "tiny",
            },
            "configured_models": [
                {
                    "model_name": "custom-gpt",
                    "provider": "custom",
                    "provider_url": "https://example.invalid/v1",
                    "api_key": model_secret,
                },
                {"model_name": "keyless-model", "provider": "custom"},
                "non-dict-placeholder",
            ],
        }

        masked = cloud_ai.mask_cloud_config(original)

        # Verify masked list keys (blank entries omitted by mask_cloud_config)
        self.assertEqual(
            masked["keys"]["openai"],
            ["sk-TES...7890", "***"],
        )
        # Verify masked string keys and edge cases
        self.assertEqual(masked["keys"]["groq"], "gsk_LO...3210")
        self.assertEqual(masked["keys"]["empty_str"], "")
        self.assertEqual(masked["keys"]["short_str"], "***")

        # Verify configured_models strips api_key, sets has_key, and preserves non-dict entries
        self.assertNotIn("api_key", masked["configured_models"][0])
        self.assertTrue(masked["configured_models"][0]["has_key"])
        self.assertEqual(masked["configured_models"][0]["model_name"], "custom-gpt")
        self.assertNotIn("api_key", masked["configured_models"][1])
        self.assertFalse(masked["configured_models"][1]["has_key"])
        self.assertEqual(masked["configured_models"][2], "non-dict-placeholder")

        # Verify raw secrets never appear in serialized masked output
        serialized = json.dumps(masked)
        for secret in (long_list_key, long_str_key, short_key, model_secret):
            self.assertNotIn(secret, serialized)

        # Verify original nested structures were not mutated
        self.assertEqual(original["keys"]["openai"][0], long_list_key)
        self.assertEqual(original["keys"]["groq"], long_str_key)
        self.assertEqual(original["configured_models"][0]["api_key"], model_secret)

    def test_cmd_cloud_status_json_negative_control_no_raw_keys(self):
        import argparse
        import io
        from contextlib import redirect_stdout

        import pai  # noqa: E402

        list_secret = "".join(["sk-", "LISTSECRETKEY", "1234567890"])
        str_secret = "".join(["gsk_", "STRINGSECRET", "0987654321"])
        short_secret = "".join(["s", "hortkey"])
        model_secret = "".join(["sk-", "MODELSECRET", "7777888899"])

        fake_cfg = {
            "active_provider": "openai",
            "active_model": "auto",
            "keys": {
                "openai": [list_secret, short_secret],
                "groq": str_secret,
            },
            "custom_endpoint": "",
            "configured_models": [
                {
                    "model_name": "my-custom-model",
                    "provider": "custom",
                    "provider_url": "https://api.example.invalid/v1",
                    "api_key": model_secret,
                },
                {
                    "model_name": "my-keyless-model",
                    "provider": "custom",
                    "provider_url": "https://api.example.invalid/v1",
                },
            ],
            "key_rotation_strategy": "round-robin",
        }
        fake_models = [{"model": "auto", "provider": "virtual", "has_key": True}]

        args = argparse.Namespace(cloud_action="status", json=True)
        buf = io.StringIO()
        with (
            patch.object(cloud_ai, "load_cloud_config", return_value=fake_cfg),
            patch.object(
                cloud_ai, "list_available_cloud_models", return_value=fake_models
            ),
            redirect_stdout(buf),
        ):
            rc = pai.cmd_cloud(args)

        self.assertEqual(rc, 0)
        raw_out = buf.getvalue()

        # Negative controls: raw keys must never appear in CLI JSON stdout
        for secret in (list_secret, str_secret, short_secret, model_secret):
            self.assertNotIn(secret, raw_out)

        payload = json.loads(raw_out)
        self.assertIn("config", payload)
        self.assertIn("models", payload)
        self.assertEqual(payload["models"], fake_models)

        cfg_out = payload["config"]
        self.assertEqual(cfg_out["keys"]["openai"], ["sk-LIS...7890", "***"])
        self.assertEqual(cfg_out["keys"]["groq"], "gsk_ST...4321")
        self.assertEqual(len(cfg_out["configured_models"]), 2)
        self.assertNotIn("api_key", cfg_out["configured_models"][0])
        self.assertTrue(cfg_out["configured_models"][0]["has_key"])
        self.assertEqual(
            cfg_out["configured_models"][0]["model_name"], "my-custom-model"
        )
        self.assertNotIn("api_key", cfg_out["configured_models"][1])
        self.assertFalse(cfg_out["configured_models"][1]["has_key"])

        # Ensure fake_cfg itself was not mutated
        self.assertEqual(fake_cfg["keys"]["openai"][0], list_secret)
        self.assertEqual(fake_cfg["configured_models"][0]["api_key"], model_secret)

    def test_cmd_cloud_status_json_e2e_persisted_config_negative_control(self):
        import argparse
        import io
        import tempfile
        from contextlib import redirect_stdout

        import pai  # noqa: E402

        provider_secret = "".join(["sk-", "PERSISTEDPROVIDER", "11223344"])
        model_secret = "".join(["sk-", "PERSISTEDMODEL", "55667788"])

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.dict(os.environ, {"PAI_CONFIG_DIR": tmp_dir}):
                cloud_ai._invalidate_cloud_config_cache()
                cloud_ai.save_cloud_config(
                    {
                        "active_provider": "openai",
                        "active_model": "gpt-4o",
                        "keys": {"openai": [provider_secret]},
                        "configured_models": [
                            {
                                "model_name": "persisted-custom",
                                "provider": "custom",
                                "provider_url": "https://api.example.invalid/v1",
                                "api_key": model_secret,
                            }
                        ],
                    }
                )
                args = argparse.Namespace(cloud_action="status", json=True)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = pai.cmd_cloud(args)

        self.assertEqual(rc, 0)
        raw_out = buf.getvalue()

        # Negative control: raw keys loaded from persisted config must never appear in stdout
        self.assertNotIn(provider_secret, raw_out)
        self.assertNotIn(model_secret, raw_out)

        payload = json.loads(raw_out)
        cfg_out = payload["config"]
        self.assertEqual(cfg_out["keys"]["openai"], ["sk-PER...3344"])
        self.assertNotIn("api_key", cfg_out["configured_models"][0])
        self.assertTrue(cfg_out["configured_models"][0]["has_key"])


class TestCloudEndpointAuthAndOfflineGating(unittest.TestCase):
    """Tests for centralized endpoint resolution, strict zero_key gating, and Cloudflare config errors."""

    def test_cloudflare_valid_account_id_formats_across_chat_and_ping(self):
        import urllib.parse

        acct_id = "cf_acct_1234567890"
        cf_key = "".join(["cf-tok-", "valid12345"])
        expected_url = (
            f"https://api.cloudflare.com/client/v4/accounts/{acct_id}"
            "/ai/v1/chat/completions"
        )
        captured_urls = []

        class _OkResp:
            headers = {"Content-Type": "application/json"}

            def read(self, n=-1):
                return b'{"choices":[{"message":{"content":"PONG"}}]}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, **kwargs):
            captured_urls.append(req.full_url)
            return _OkResp()

        with (
            patch.object(
                cloud_ai,
                "load_cloud_config",
                return_value={"keys": {}, "configured_models": []},
            ),
            patch.dict(
                os.environ,
                {
                    "PAI_INTERNET_ENABLED": "1",
                    "CLOUDFLARE_API_KEY": cf_key,
                    "CLOUDFLARE_ACCOUNT_ID": acct_id,
                },
                clear=True,
            ),
            patch.object(
                cloud_ai,
                "validate_url",
                return_value=(
                    urllib.parse.urlsplit(expected_url),
                    ["104.19.192.29"],
                ),
            ),
            patch.object(cloud_ai, "_guarded_urlopen", side_effect=_fake_urlopen),
        ):
            candidates = cloud_ai._resolve_candidate_chain(
                "@cf/meta/llama-3.3-70b-instruct", requested_prov="cloudflare"
            )
            cf_cands = [c for c in candidates if c["provider"] == "cloudflare"]
            self.assertTrue(cf_cands)
            for cand in cf_cands:
                self.assertEqual(cand["endpoint"], expected_url)
                self.assertNotIn("{account_id}", cand["endpoint"])

            ok_ping, msg_ping, _ = cloud_ai.test_provider_connection(
                "cloudflare", key=cf_key
            )
            self.assertTrue(ok_ping, msg_ping)
            self.assertEqual(captured_urls[-1], expected_url)
            self.assertNotIn("{account_id}", captured_urls[-1])

    def test_cloudflare_missing_or_invalid_account_id_fails_cleanly_without_network(
        self,
    ):
        cf_key = "".join(["cf-tok-", "missingacct"])
        for bad_acct in ("", "short", "bad/acct!id", "a" * 65):
            env = {"PAI_INTERNET_ENABLED": "1", "CLOUDFLARE_API_KEY": cf_key}
            if bad_acct:
                env["CLOUDFLARE_ACCOUNT_ID"] = bad_acct
            with (
                patch.object(
                    cloud_ai,
                    "load_cloud_config",
                    return_value={"keys": {}, "configured_models": []},
                ),
                patch.dict(os.environ, env, clear=True),
                patch.object(
                    cloud_ai,
                    "_guarded_urlopen",
                    side_effect=AssertionError("Network must not be called"),
                ) as mock_open,
            ):
                candidates = cloud_ai._resolve_candidate_chain(
                    "@cf/meta/llama-3.3-70b-instruct", requested_prov="cloudflare"
                )
                self.assertFalse(
                    any("{account_id}" in (c.get("endpoint") or "") for c in candidates)
                )
                self.assertFalse(any(c["provider"] == "cloudflare" for c in candidates))

                ok_q, msg_q = cloud_ai.query_cloud_ai(
                    "hello",
                    model="@cf/meta/llama-3.3-70b-instruct",
                    provider="cloudflare",
                )
                self.assertFalse(ok_q)
                self.assertIn("CLOUDFLARE_ACCOUNT_ID", msg_q)

                ok_exec, msg_exec, code_exec = cloud_ai._execute_single_cloud_request(
                    candidate={
                        "provider": "cloudflare",
                        "model": "@cf/meta/llama-3.3-70b-instruct",
                        "endpoint": cloud_ai.CLOUD_PROVIDERS["cloudflare"]["endpoint"],
                        "key": cf_key,
                    },
                    prompt="hi",
                    system_prompt="sys",
                )
                self.assertFalse(ok_exec)
                self.assertEqual(code_exec, 400)
                self.assertIn("CLOUDFLARE_ACCOUNT_ID", msg_exec)

                ok_p, msg_p, lat_p = cloud_ai.test_provider_connection(
                    "cloudflare", key=cf_key
                )
                self.assertFalse(ok_p)
                self.assertEqual(lat_p, 0.0)
                self.assertIn("CLOUDFLARE_ACCOUNT_ID", msg_p)
                mock_open.assert_not_called()

    def test_unresolved_generic_placeholder_rejected(self):
        ep, err = cloud_ai._resolve_provider_endpoint(
            "https://api.example.com/v1/{tenant_id}/chat/completions",
            provider="custom",
        )
        self.assertEqual(ep, "")
        self.assertIsNotNone(err)
        self.assertIn("{tenant_id}", err)

    def test_keyed_is_free_providers_never_emit_zero_key_open(self):
        keyed_free_providers = [
            prov
            for prov, meta in cloud_ai.CLOUD_PROVIDERS.items()
            if meta.get("is_free", False) and not meta.get("zero_key", False)
        ]
        self.assertEqual(len(keyed_free_providers), 12)

        with (
            patch.object(
                cloud_ai,
                "load_cloud_config",
                return_value={"keys": {}, "configured_models": []},
            ),
            patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}, clear=True),
        ):
            for prov in keyed_free_providers:
                meta = cloud_ai.CLOUD_PROVIDERS[prov]
                model = meta.get("default_model") or meta["models"][0]
                candidates = cloud_ai._resolve_candidate_chain(
                    model, requested_prov=prov
                )
                matching = [c for c in candidates if c["provider"] == prov]
                self.assertEqual(
                    matching,
                    [],
                    f"Keyed free-tier provider '{prov}' unexpectedly emitted candidate without API key: {matching}",
                )

            # Positive control: true zero_key provider still emits zero-key-open
            pol_cands = cloud_ai._resolve_candidate_chain(
                "openai", requested_prov="pollinations"
            )
            self.assertTrue(
                any(
                    c["provider"] == "pollinations" and c["key"] == "zero-key-open"
                    for c in pol_cands
                )
            )


if __name__ == "__main__":
    unittest.main()
