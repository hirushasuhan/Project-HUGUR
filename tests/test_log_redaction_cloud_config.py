"""Regression tests for loading cloud config once per log redaction pass."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
for _p in (str(REPO_ROOT), str(RESEARCH_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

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

    def test_bridge_log_store_record_loads_cloud_config_once_per_entry_and_redacts(
        self,
    ) -> None:
        """_BridgeLogStore.record must load cloud config once per entry and redact all secrets."""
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
            num_records,
            f"Expected {num_records} load_cloud_config calls for {num_records} records, "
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
