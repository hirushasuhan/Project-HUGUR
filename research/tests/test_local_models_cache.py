"""Unit and regression tests for local model discovery TTL cache, single-flight coalescing, and write invalidation."""

from __future__ import annotations

import io
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bs  # noqa: E402


def _write_manifest_and_blob(
    models_root: Path, model_name: str, tag: str, digest_suffix: str
) -> None:
    manifest_dir = (
        models_root / "manifests" / "registry.ollama.ai" / "library" / model_name
    )
    manifest_dir.mkdir(parents=True, exist_ok=True)
    blobs_dir = models_root / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)

    digest = f"sha256:{digest_suffix}"
    blob_file = blobs_dir / digest.replace(":", "-")
    blob_file.write_bytes(b"X" * 64)

    manifest_file = manifest_dir / tag
    manifest_file.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "config": {"digest": f"sha256:cfg{digest_suffix}"},
                "layers": [{"digest": digest, "size": 60 * 1024 * 1024}],
            }
        ),
        encoding="utf-8",
    )


class TestLocalModelsCache(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())
        self.models_root = self.temp_dir / "models"
        (self.models_root / "manifests").mkdir(parents=True, exist_ok=True)
        (self.models_root / "blobs").mkdir(parents=True, exist_ok=True)
        self.state_dir = self.temp_dir / "pai_state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.state_dir / "desktop_config.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "models_path": str(self.models_root),
                    "known_storage_roots": [str(self.models_root)],
                }
            ),
            encoding="utf-8",
        )
        self.prev_model = bs.get_current_model()
        self.prev_ttl = bs._LOCAL_MODELS_CACHE_TTL
        self.prev_neg_ttl = bs._LOCAL_MODELS_NEGATIVE_TTL
        self.prev_env_models = os.environ.get("OLLAMA_MODELS")
        os.environ.pop("OLLAMA_MODELS", None)
        fake_home = self.temp_dir / "fake_home"
        fake_home.mkdir(parents=True, exist_ok=True)
        home_patch = patch.object(Path, "home", return_value=fake_home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        bs.invalidate_local_models_cache()

    def tearDown(self):
        bs._LOCAL_MODELS_CACHE_TTL = self.prev_ttl
        bs._LOCAL_MODELS_NEGATIVE_TTL = self.prev_neg_ttl
        bs.set_current_model(self.prev_model)
        if self.prev_env_models is None:
            os.environ.pop("OLLAMA_MODELS", None)
        else:
            os.environ["OLLAMA_MODELS"] = self.prev_env_models
        bs.invalidate_local_models_cache()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_ttl_cache_deduplicates_http_and_config_reads_and_returns_copies(self):
        _write_manifest_and_blob(self.models_root, "diskmodel", "7b", "0001")
        bs.set_current_model("alpha:latest")

        http_calls = 0
        config_reads = 0
        real_read_text = Path.read_text

        def counting_read_text(path_self: Path, *args, **kwargs):
            nonlocal config_reads
            if path_self == self.cfg_path:
                config_reads += 1
            return real_read_text(path_self, *args, **kwargs)

        def fake_fetch_tags(*args, **kwargs):
            nonlocal http_calls
            http_calls += 1
            return {
                "models": [
                    {
                        "name": "zeta:latest",
                        "size": 2 * 1024**3,
                        "modified_at": "2026-01-01T00:00:00Z",
                    },
                    {
                        "name": "alpha:latest",
                        "size": 1024**3,
                        "modified_at": "2026-01-02T00:00:00Z",
                    },
                ]
            }

        with (
            patch.object(bs, "get_pai_config_path", return_value=self.cfg_path),
            patch.object(bs, "_is_ephemeral_temp_path", return_value=False),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=fake_fetch_tags),
            patch.object(Path, "read_text", counting_read_text),
        ):
            first_models, first_online = bs.get_all_installed_local_models()
            self.assertTrue(first_online)
            self.assertEqual(
                [m["name"] for m in first_models],
                ["alpha:latest", "diskmodel:7b", "zeta:latest"],
            )
            self.assertTrue(first_models[0]["is_active"])
            self.assertFalse(first_models[1]["is_active"])

            # Mutate returned list and dict to verify cache isolation
            first_models[0]["name"] = "corrupted"
            first_models[0]["is_active"] = False
            first_models.append({"name": "injected"})

            latencies_ms = []
            for _ in range(29):
                t0 = time.perf_counter()
                models, online = bs.get_all_installed_local_models()
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                self.assertTrue(online)
                self.assertEqual(
                    [m["name"] for m in models],
                    ["alpha:latest", "diskmodel:7b", "zeta:latest"],
                )
                self.assertTrue(models[0]["is_active"])

        self.assertEqual(http_calls, 1)
        self.assertEqual(config_reads, 2)
        self.assertLess(statistics.median(latencies_ms), 1.0)

    def test_set_current_model_updates_is_active_immediately_without_rescan(self):
        bs.set_current_model("alpha:latest")
        http_calls = 0

        def fake_fetch_tags(*args, **kwargs):
            nonlocal http_calls
            http_calls += 1
            return {
                "models": [
                    {"name": "alpha:latest", "size": 1024**3, "modified_at": ""},
                    {"name": "beta:7b", "size": 2 * 1024**3, "modified_at": ""},
                ]
            }

        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=fake_fetch_tags),
        ):
            m1, _ = bs.get_all_installed_local_models()
            self.assertEqual(
                {m["name"]: m["is_active"] for m in m1},
                {"alpha:latest": True, "beta:7b": False},
            )

            bs.set_current_model("beta:7b")
            m2, _ = bs.get_all_installed_local_models()
            self.assertEqual(
                {m["name"]: m["is_active"] for m in m2},
                {"alpha:latest": False, "beta:7b": True},
            )

        self.assertEqual(http_calls, 1)

    def test_negative_ttl_caches_offline_probe_and_recovers_after_expiry(self):
        bs._LOCAL_MODELS_CACHE_TTL = 10.0
        bs._LOCAL_MODELS_NEGATIVE_TTL = 3.0
        now = [100.0]
        http_calls = 0

        def fake_fetch_tags(*args, **kwargs):
            nonlocal http_calls
            http_calls += 1
            if http_calls == 1:
                raise OSError("Connection refused")
            return {
                "models": [{"name": "recovered:1b", "size": 1024**3, "modified_at": ""}]
            }

        with (
            patch.object(bs.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=fake_fetch_tags),
        ):
            models1, online1 = bs.get_all_installed_local_models()
            self.assertFalse(online1)
            self.assertEqual(models1, [])
            self.assertEqual(http_calls, 1)

            # Within negative TTL (2.0s < 3.0s) -> cached offline result, no second probe
            now[0] = 102.0
            models2, online2 = bs.get_all_installed_local_models()
            self.assertFalse(online2)
            self.assertEqual(models2, [])
            self.assertEqual(http_calls, 1)

            # Past negative TTL (3.1s >= 3.0s) -> rescans and recovers
            now[0] = 103.1
            models3, online3 = bs.get_all_installed_local_models()
            self.assertTrue(online3)
            self.assertEqual([m["name"] for m in models3], ["recovered:1b"])
            self.assertEqual(http_calls, 2)

    def test_concurrent_calls_coalesce_single_flight(self):
        http_calls = 0
        scan_started = threading.Event()
        release_scan = threading.Event()
        lock = threading.Lock()

        def slow_fetch_tags(*args, **kwargs):
            nonlocal http_calls
            with lock:
                http_calls += 1
            scan_started.set()
            release_scan.wait(timeout=5.0)
            return {
                "models": [{"name": "shared:3b", "size": 1024**3, "modified_at": ""}]
            }

        results = []
        errors = []
        barrier = threading.Barrier(8)

        def worker():
            try:
                barrier.wait(timeout=5.0)
                results.append(bs.get_all_installed_local_models())
            except Exception as exc:
                errors.append(exc)

        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=slow_fetch_tags),
        ):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            self.assertTrue(scan_started.wait(timeout=5.0))
            time.sleep(0.05)
            release_scan.set()
            for t in threads:
                t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        self.assertEqual(http_calls, 1)
        for models, online in results:
            self.assertTrue(online)
            self.assertEqual([m["name"] for m in models], ["shared:3b"])

    def test_invalidation_during_inflight_scan_prevents_stale_cache_write(self):
        scan_started = threading.Event()
        release_scan = threading.Event()
        call_num = [0]

        def fake_fetch_tags(*args, **kwargs):
            call_num[0] += 1
            if call_num[0] == 1:
                scan_started.set()
                release_scan.wait(timeout=5.0)
                return {
                    "models": [{"name": "stale:1b", "size": 1024**3, "modified_at": ""}]
                }
            return {
                "models": [{"name": "fresh:2b", "size": 1024**3, "modified_at": ""}]
            }

        first_res = []

        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=fake_fetch_tags),
        ):
            t = threading.Thread(
                target=lambda: first_res.append(bs.get_all_installed_local_models())
            )
            t.start()
            self.assertTrue(scan_started.wait(timeout=5.0))
            bs.invalidate_local_models_cache()
            release_scan.set()
            t.join(timeout=5.0)

            models_after, _ = bs.get_all_installed_local_models()

        self.assertEqual([m["name"] for m in first_res[0][0]], ["stale:1b"])
        self.assertEqual([m["name"] for m in models_after], ["fresh:2b"])
        self.assertEqual(call_num[0], 2)

    def test_delete_local_model_invalidates_before_active_fallback(self):
        _write_manifest_and_blob(self.models_root, "deleteme", "1b", "aaaa")
        _write_manifest_and_blob(self.models_root, "keeper", "2b", "bbbb")
        bs.set_current_model("deleteme:1b")

        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "ensure_ollama_server", return_value=False),
            patch.object(bs, "fetch_ollama_tags", side_effect=OSError("offline")),
        ):
            # Populate cache while both models exist
            before, _ = bs.get_all_installed_local_models()
            self.assertEqual([m["name"] for m in before], ["deleteme:1b", "keeper:2b"])

            ok, _msg = bs.delete_local_model("deleteme:1b")
            self.assertTrue(ok)
            # Active fallback must NOT re-select the deleted model from stale cache
            self.assertEqual(bs.get_current_model(), "keeper:2b")

            after, _ = bs.get_all_installed_local_models()
            self.assertEqual([m["name"] for m in after], ["keeper:2b"])

    def test_set_installed_image_model_invalidates_cache(self):
        img_cfg = self.state_dir / "installed_image_models.json"
        with (
            patch.object(bs, "_get_installed_image_models_path", return_value=img_cfg),
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=OSError("offline")),
        ):
            m1, _ = bs.get_all_installed_local_models()
            self.assertEqual(m1, [])

            bs.set_installed_image_model("pollinations-flux", is_installed=True)
            m2, _ = bs.get_all_installed_local_models()
            self.assertIn("pollinations-flux", [m["name"] for m in m2])

    def test_set_model_storage_path_invalidates_cache(self):
        other_root = self.temp_dir / "models_alt"
        _write_manifest_and_blob(other_root, "relocated", "3b", "cccc")

        with (
            patch.object(bs, "get_pai_config_path", return_value=self.cfg_path),
            patch.object(bs, "_is_ephemeral_temp_path", return_value=False),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=OSError("offline")),
        ):
            m1, _ = bs.get_all_installed_local_models()
            self.assertEqual(m1, [])

            ok = bs.set_model_storage_path(str(other_root))
            self.assertTrue(ok)

            m2, _ = bs.get_all_installed_local_models()
            self.assertIn("relocated:3b", [m["name"] for m in m2])

    def test_refresh_recommended_catalog_invalidates_cache(self):
        rec_cfg = self.state_dir / "recommended_models.json"
        http_calls = 0

        def fake_fetch_tags(*args, **kwargs):
            nonlocal http_calls
            http_calls += 1
            return {
                "models": [
                    {"name": "llama3.2:3b", "size": 2 * 1024**3, "modified_at": ""}
                ]
            }

        with (
            patch.object(bs, "get_recommended_catalog_path", return_value=rec_cfg),
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=fake_fetch_tags),
        ):
            bs.get_all_installed_local_models()
            self.assertEqual(http_calls, 1)

            bs.refresh_recommended_catalog()
            self.assertEqual(http_calls, 2)

    def test_handle_pull_model_invalidates_cache_on_all_three_paths(self):
        def _make_handler():
            handler = bs.PAIBridgeHandler.__new__(bs.PAIBridgeHandler)
            handler.wfile = io.BytesIO()
            handler.send_response = MagicMock()
            handler.send_header = MagicMock()
            handler._send_cors_headers = MagicMock()
            handler.end_headers = MagicMock()
            handler._send_json = MagicMock()
            return handler

        # 1. Free cloud preset path
        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "is_internet_enabled", return_value=True),
            patch.object(bs, "set_installed_image_model"),
            patch.object(bs, "create_physical_model_folder"),
            patch.object(bs, "get_provider_key", return_value=""),
            patch.object(bs, "invalidate_local_models_cache") as mock_inv,
        ):
            _make_handler()._handle_pull_model({"model": "pollinations-flux"})
            mock_inv.assert_called_once()

        # 2. Sidecar provisioning path
        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_model_spec", return_value={"model_type": "text"}),
            patch.object(
                bs, "assess_install_and_run_readiness", return_value={"disk_ok": True}
            ),
            patch.object(bs, "get_provider_key", return_value=""),
            patch.object(
                bs, "provision_runtime_and_model", return_value=(True, "Provisioned")
            ),
            patch.object(bs, "create_physical_model_folder"),
            patch.object(bs, "invalidate_local_models_cache") as mock_inv,
        ):
            _make_handler()._handle_pull_model({"model": "ternary-bonsai-2.5-27b-q2_0"})
            mock_inv.assert_called_once()

        # 3. Standard Ollama pull path
        fake_stream = MagicMock()
        fake_stream.__iter__.return_value = iter(
            [b'{"status":"downloading"}\n', b'{"status":"success"}\n']
        )
        fake_stream.__enter__.return_value = fake_stream
        fake_stream.__exit__.return_value = False

        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_model_spec", return_value=None),
            patch.object(bs, "ensure_ollama_server", return_value=True),
            patch.object(
                bs, "assess_install_and_run_readiness", return_value={"disk_ok": True}
            ),
            patch.object(bs.urllib.request, "urlopen", return_value=fake_stream),
            patch.object(bs, "create_physical_model_folder"),
            patch.object(bs, "invalidate_local_models_cache") as mock_inv,
        ):
            _make_handler()._handle_pull_model({"model": "llama3.2:3b"})
            mock_inv.assert_called_once()

    def test_force_refresh_bypasses_cache(self):
        http_calls = 0

        def fake_fetch_tags(*args, **kwargs):
            nonlocal http_calls
            http_calls += 1
            return {
                "models": [
                    {
                        "name": f"m{http_calls}:latest",
                        "size": 1024**3,
                        "modified_at": "",
                    }
                ]
            }

        with (
            patch.object(
                bs, "get_model_storage_path", return_value=str(self.models_root)
            ),
            patch.object(bs, "get_known_storage_roots", return_value=[]),
            patch.object(bs, "get_installed_image_models", return_value=[]),
            patch.object(bs, "fetch_ollama_tags", side_effect=fake_fetch_tags),
        ):
            m1, _ = bs.get_all_installed_local_models()
            m2, _ = bs.get_all_installed_local_models()
            m3, _ = bs.get_all_installed_local_models(force_refresh=True)

        self.assertEqual([m["name"] for m in m1], ["m1:latest"])
        self.assertEqual([m["name"] for m in m2], ["m1:latest"])
        self.assertEqual([m["name"] for m in m3], ["m2:latest"])
        self.assertEqual(http_calls, 2)


if __name__ == "__main__":
    unittest.main()
