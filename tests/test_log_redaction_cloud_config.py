"""Regression tests for loading cloud config once per log redaction pass."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"

import desktop.bridge_server as bridge_server  # noqa: E402


class TestLogRedactionCloudConfigSharing(unittest.TestCase):
    """Verify _collect_known_runtime_secrets loads cloud config at most once per pass."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._cfg_dir = Path(self._tmp.name) / "cfg"
        self._cfg_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = Path(self._tmp.name) / "logs" / "bridge.log"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_populated_cloud_config(self) -> dict[str, list[str]]:
        provider_keys: dict[str, list[str]] = {}
        for idx, prov_id in enumerate(bridge_server.CLOUD_PROVIDERS):
            # Construct inert test tokens dynamically so check_secrets.py stays clean.
            token = "".join(["hugur_inert_", f"prov{idx:02d}_", "secret9876543210"])
            provider_keys[prov_id] = [token]
        cfg_payload = {
            "active_provider": "openai",
            "active_model": "gpt-4o-mini",
            "keys": provider_keys,
            "configured_models": [],
        }
        (self._cfg_dir / "cloud_ai.json").write_text(
            json.dumps(cfg_payload), encoding="utf-8"
        )
        return provider_keys

    def test_collect_runtime_secrets_loads_cloud_config_once(self) -> None:
        """_collect_known_runtime_secrets must invoke load_cloud_config at most once per call."""
        provider_keys = self._write_populated_cloud_config()
        env_secret = "".join(["hugur_inert_", "env_key_", "112233445566"])
        bridge_cloud = bridge_server._cloud_ai_mod
        orig_load = bridge_cloud.load_cloud_config
        counts = {"load_calls": 0}

        def _counting_load() -> dict:
            counts["load_calls"] += 1
            return orig_load()

        with (
            patch.dict(
                os.environ,
                {
                    "PAI_CONFIG_DIR": str(self._cfg_dir),
                    "MISTRAL_API_KEY": env_secret,
                },
                clear=False,
            ),
            patch.object(bridge_cloud, "load_cloud_config", side_effect=_counting_load),
            patch.object(
                bridge_server, "load_cloud_config", side_effect=_counting_load
            ),
        ):
            bridge_cloud._invalidate_cloud_config_cache()
            secrets = bridge_server._collect_known_runtime_secrets()

        self.assertGreater(len(bridge_server.CLOUD_PROVIDERS), 1)
        self.assertEqual(
            counts["load_calls"],
            1,
            f"Expected 1 load_cloud_config call per pass, got {counts['load_calls']}",
        )
        self.assertIn(env_secret, secrets)
        for prov_id, keys in provider_keys.items():
            for key_val in keys:
                self.assertIn(
                    key_val,
                    secrets,
                    f"Missing configured key for provider {prov_id}",
                )

    def test_bridge_log_store_record_reuses_cached_secrets_and_redacts(
        self,
    ) -> None:
        """_BridgeLogStore.record must reuse cached secrets across calls and redact all secrets."""
        provider_keys = self._write_populated_cloud_config()
        sample_provider = next(iter(provider_keys))
        provider_secret = provider_keys[sample_provider][0]
        env_secret = "".join(["hugur_inert_", "record_env_", "556677889900"])
        bridge_cloud = bridge_server._cloud_ai_mod
        orig_load = bridge_cloud.load_cloud_config
        counts = {"load_calls": 0}

        def _counting_load() -> dict:
            counts["load_calls"] += 1
            return orig_load()

        store = bridge_server._BridgeLogStore(max_entries=100)
        store.configure_file(self._log_path)

        with (
            patch.dict(
                os.environ,
                {
                    "PAI_CONFIG_DIR": str(self._cfg_dir),
                    "OPENAI_API_KEY": env_secret,
                },
                clear=False,
            ),
            patch.object(bridge_cloud, "load_cloud_config", side_effect=_counting_load),
            patch.object(
                bridge_server, "load_cloud_config", side_effect=_counting_load
            ),
        ):
            bridge_cloud._invalidate_cloud_config_cache()
            num_records = 10
            for idx in range(num_records):
                store.record(
                    f"entry-{idx} provider={provider_secret} env={env_secret}",
                    level="INFO",
                    source="cloud-ai",
                )

        self.assertEqual(
            counts["load_calls"],
            1,
            f"Expected 1 cached load_cloud_config call across {num_records} records, "
            f"got {counts['load_calls']}",
        )
        entries, total = store.query(limit=50)
        self.assertEqual(total, num_records)
        for entry in entries:
            self.assertNotIn(provider_secret, entry["message"])
            self.assertNotIn(env_secret, entry["message"])
            self.assertIn("[REDACTED_TOKEN]", entry["message"])

        disk_text = self._log_path.read_text(encoding="utf-8")
        self.assertNotIn(provider_secret, disk_text)
        self.assertNotIn(env_secret, disk_text)
        self.assertIn("[REDACTED_TOKEN]", disk_text)

    def test_runtime_secrets_cache_invalidates_on_save_invalidate_env_and_ttl(
        self,
    ) -> None:
        """Cache invalidates immediately on save_cloud_config, cache invalidation, env changes, and TTL expiry."""
        provider_keys = self._write_populated_cloud_config()
        first_secret = provider_keys["openai"][0]
        saved_secret = "".join(["hugur_inert_", "saved_key_", "223344556677"])
        external_secret = "".join(["hugur_inert_", "external_edit_", "667788990011"])
        env_secret = "".join(["hugur_inert_", "dynamic_env_", "778899001122"])

        bridge_cloud = bridge_server._cloud_ai_mod
        from desktop.bridge import logging_store

        store = bridge_server._BridgeLogStore(max_entries=100)
        store.configure_file(self._log_path)
        fake_now = [1000.0]

        with (
            patch.dict(
                os.environ,
                {"PAI_CONFIG_DIR": str(self._cfg_dir)},
                clear=False,
            ),
            patch.object(
                logging_store.time, "monotonic", side_effect=lambda: fake_now[0]
            ),
        ):
            bridge_cloud._invalidate_cloud_config_cache()
            e1 = store.record(
                f"initial={first_secret}", level="INFO", source="bridge-server"
            )
            self.assertNotIn(first_secret, e1["message"])
            self.assertEqual(e1["source"], "bridge-server")

            # 1. Immediate invalidation on save_cloud_config()
            cfg = bridge_cloud.load_cloud_config()
            cfg["keys"]["openai"] = [first_secret, saved_secret]
            bridge_cloud.save_cloud_config(cfg)
            e2 = store.record(
                f"after-save={saved_secret}",
                level="INFO",
                source=f"svc-{saved_secret}",
            )
            self.assertNotIn(saved_secret, e2["message"])
            self.assertNotIn(saved_secret, e2["source"])
            self.assertIn("[REDACTED_TOKEN]", e2["source"])

            # 2. Immediate invalidation on environment variable change
            with patch.dict(os.environ, {"GROQ_API_KEY": env_secret}, clear=False):
                e3 = store.record(
                    f"after-env={env_secret}", level="INFO", source="bridge-server"
                )
            self.assertNotIn(env_secret, e3["message"])
            self.assertIn("[REDACTED_TOKEN]", e3["message"])

            # 3. External file edit is picked up immediately on _invalidate_cloud_config_cache()
            raw_disk = json.loads(
                (self._cfg_dir / "cloud_ai.json").read_text(encoding="utf-8")
            )
            raw_disk["keys"]["openai"] = [first_secret, saved_secret, external_secret]
            (self._cfg_dir / "cloud_ai.json").write_text(
                json.dumps(raw_disk), encoding="utf-8"
            )
            bridge_cloud._invalidate_cloud_config_cache()
            e4 = store.record(
                f"after-invalidate={external_secret}",
                level="INFO",
                source="bridge-server",
            )
            self.assertNotIn(external_secret, e4["message"])
            self.assertIn("[REDACTED_TOKEN]", e4["message"])

            # 4. External file edit without explicit invalidation is picked up after TTL expiry
            ttl_secret = "".join(["hugur_inert_", "ttl_edit_", "889900112233"])
            raw_disk["keys"]["openai"].append(ttl_secret)
            (self._cfg_dir / "cloud_ai.json").write_text(
                json.dumps(raw_disk), encoding="utf-8"
            )
            fake_now[0] += logging_store._RUNTIME_SECRETS_CACHE_TTL_SEC + 0.5
            e5 = store.record(
                f"after-ttl={ttl_secret}", level="INFO", source="bridge-server"
            )
            self.assertNotIn(ttl_secret, e5["message"])
            self.assertIn("[REDACTED_TOKEN]", e5["message"])

    def test_load_cloud_config_readonly_skips_deepcopy_on_cache_hit(self) -> None:
        """_load_cloud_config_readonly must avoid copy.deepcopy on cache hits."""
        self._write_populated_cloud_config()
        from desktop.bridge import lazy as bridge_lazy

        bridge_cloud = bridge_server._cloud_ai_mod._lazy_resolve()
        with patch.dict(
            os.environ, {"PAI_CONFIG_DIR": str(self._cfg_dir)}, clear=False
        ):
            bridge_cloud._invalidate_cloud_config_cache()
            # First call populates cloud_ai's stat-validated cache.
            cfg1 = bridge_lazy._load_cloud_config_readonly(bridge_cloud)
            self.assertIsInstance(cfg1, dict)
            with patch.object(
                bridge_cloud.copy,
                "deepcopy",
                side_effect=AssertionError(
                    "deepcopy should not be called on cache hit"
                ),
            ):
                cfg2 = bridge_lazy._load_cloud_config_readonly(bridge_cloud)
                cfg3 = bridge_lazy._load_cloud_config_readonly(bridge_cloud)
            self.assertIs(cfg2, cfg3)
            self.assertEqual(cfg1, cfg2)
            # Mutating callers using load_cloud_config() still receive isolated copies.
            copy_cfg = bridge_cloud.load_cloud_config()
            self.assertIsNot(copy_cfg, cfg2)

    def test_single_arg_get_provider_keys_mock_fallback(self) -> None:
        """Single-argument get_provider_keys test doubles must keep working via TypeError fallback."""
        mock_secret = "".join(["hugur_inert_", "single_arg_", "445566778899"])
        load_calls = {"n": 0}

        def _fake_load() -> dict:
            load_calls["n"] += 1
            return {"keys": {"custom": [mock_secret]}}

        with (
            patch.object(
                bridge_server, "CLOUD_PROVIDERS", {"mistral": {}, "custom": {}}
            ),
            patch.object(bridge_server, "load_cloud_config", side_effect=_fake_load),
            patch.object(
                bridge_server,
                "get_provider_keys",
                side_effect=lambda pid: [mock_secret] if pid == "custom" else [],
            ),
        ):
            secrets = bridge_server._collect_known_runtime_secrets()

        self.assertEqual(load_calls["n"], 1)
        self.assertIn(mock_secret, secrets)

    def test_load_cloud_config_failure_and_empty_providers_fallbacks(self) -> None:
        """Handle failing/unbound load_cloud_config and skip loading when CLOUD_PROVIDERS is empty."""
        fallback_secret = "".join(["hugur_inert_", "fallback_", "334455667788"])

        with (
            patch.object(bridge_server, "CLOUD_PROVIDERS", {"custom": {}}),
            patch.object(
                bridge_server,
                "load_cloud_config",
                side_effect=RuntimeError("disk unavailable"),
            ),
            patch.object(
                bridge_server,
                "get_provider_keys",
                side_effect=lambda pid: [fallback_secret] if pid == "custom" else [],
            ),
        ):
            secrets = bridge_server._collect_known_runtime_secrets()
        self.assertIn(fallback_secret, secrets)

        load_calls = {"n": 0}

        def _counting_load() -> dict:
            load_calls["n"] += 1
            return {}

        with (
            patch.object(bridge_server, "CLOUD_PROVIDERS", {}),
            patch.object(
                bridge_server, "load_cloud_config", side_effect=_counting_load
            ),
        ):
            bridge_server._collect_known_runtime_secrets()
        self.assertEqual(load_calls["n"], 0)


if __name__ == "__main__":
    unittest.main()
