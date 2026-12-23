"""Unit and regression tests for shared hardware snapshot cache coalescing across Model Hub and GGUF handlers."""

from __future__ import annotations

import concurrent.futures
import http.server
import json
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
for _p in (str(REPO_ROOT), str(RESEARCH_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import desktop.bridge_server as bridge_server  # noqa: E402
import research.hardware_deep_probe as hardware_deep_probe  # noqa: E402
import research.model_hub as model_hub  # noqa: E402


def _make_fake_hw_snapshot() -> dict[str, Any]:
    """Returns a minimal valid deep hardware snapshot without probing host hardware."""
    return {
        "schema_version": "2.0",
        "timestamp": "2026-12-23T00:00:00Z",
        "host": {
            "os": "Linux",
            "arch": "x86_64",
            "cpu_model": "Mock CPU",
            "physical_cores": 8,
            "logical_cores": 16,
        },
        "cpu": {
            "physical_cores": 8,
            "logical_cores": 16,
            "usage_pct": 12.0,
            "frequency_mhz": 3600.0,
        },
        "memory": {
            "total_gb": 32.0,
            "available_gb": 22.0,
            "used_gb": 10.0,
            "used_pct": 31.25,
            "commit_total_gb": 32.0,
            "commit_available_gb": 22.0,
        },
        "gpus": [
            {
                "index": 0,
                "name": "Mock RTX 4070",
                "vendor": "nvidia",
                "backend": "cuda",
                "vram_total_mb": 12288.0,
                "vram_used_mb": 1024.0,
                "vram_free_mb": 11264.0,
                "vram_total_gb": 12.0,
                "vram_free_gb": 11.0,
                "is_unified": False,
            }
        ],
        "storage": {
            "total_gb": 500.0,
            "free_gb": 250.0,
            "used_gb": 250.0,
        },
        "summary": {
            "gpu_count": 1,
            "primary_gpu_name": "Mock RTX 4070",
            "primary_gpu_backend": "cuda",
            "primary_vram_total_gb": 12.0,
            "primary_vram_free_gb": 11.0,
            "ram_total_gb": 32.0,
            "ram_available_gb": 22.0,
        },
    }


def _write_minimal_valid_gguf(path: Path) -> None:
    """Writes a minimal syntactically valid GGUF v3 header (0 tensors, 0 KV pairs)."""
    # GGUF magic (4B) + version uint32 (3) + tensor_count uint64 (0) + metadata_kv_count uint64 (0)
    header = b"GGUF" + struct.pack("<IQQ", 3, 0, 0)
    path.write_bytes(header + b"\x00" * 4096)


class TestHubHardwareSnapshotCoalescing(unittest.TestCase):
    """Verifies Model Hub and GGUF endpoints coalesce hardware probes through _get_shared_deep_hardware_snapshot."""

    def setUp(self) -> None:
        bridge_server._invalidate_deep_hardware_snapshot_cache()

    def tearDown(self) -> None:
        bridge_server._invalidate_deep_hardware_snapshot_cache()

    def _start_test_server(
        self,
    ) -> tuple[http.server.ThreadingHTTPServer, str, threading.Thread]:
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        return server, base_url, srv_thread

    def _request_json(
        self,
        base_url: str,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        headers = {"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{base_url}{path}", data=data, headers=headers, method=method
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_sequential_hub_and_gguf_burst_runs_single_hardware_probe(self) -> None:
        call_lock = threading.Lock()
        probe_calls = 0

        def counting_probe(*, cpu_sample_ms: int = 15) -> dict[str, Any]:
            nonlocal probe_calls
            with call_lock:
                probe_calls += 1
            return _make_fake_hw_snapshot()

        fake_hf_entries = [
            {
                "type": "file",
                "path": "test-model-Q4_K_M.gguf",
                "size": 2 * 1024**3,
            }
        ]

        with tempfile.TemporaryDirectory() as td:
            root_dir = Path(td)
            models_dir = root_dir / "models"
            models_dir.mkdir(parents=True, exist_ok=True)
            gguf_file = models_dir / "sample-7b-q4_k_m.gguf"
            _write_minimal_valid_gguf(gguf_file)

            indexer = model_hub.LocalGGUFIndexer(
                index_path=root_dir / "gguf_index.json"
            )
            server, base_url, _ = self._start_test_server()
            try:
                with (
                    patch.object(
                        hardware_deep_probe,
                        "get_deep_hardware_snapshot",
                        side_effect=counting_probe,
                    ),
                    patch.object(
                        bridge_server.hardware_deep_probe,
                        "get_deep_hardware_snapshot",
                        side_effect=counting_probe,
                    ),
                    patch.object(
                        bridge_server._hardware_deep_probe_mod,
                        "get_deep_hardware_snapshot",
                        side_effect=counting_probe,
                    ),
                    patch.object(bridge_server, "_gguf_indexer", indexer),
                    patch.object(
                        bridge_server, "is_internet_enabled", return_value=True
                    ),
                    patch.object(
                        bridge_server,
                        "_hf_api_get_json",
                        return_value=fake_hf_entries,
                    ),
                ):
                    status, body = self._request_json(
                        base_url, "/api/hub/search?q=llama&registry=ollama"
                    )
                    self.assertEqual(status, 200)
                    self.assertTrue(body.get("success"))

                    status, body = self._request_json(
                        base_url, "/api/hub/model_detail?id=llama3.2&registry=ollama"
                    )
                    self.assertEqual(status, 200)
                    self.assertTrue(body.get("success"))

                    status, body = self._request_json(
                        base_url,
                        "/api/hub/watch_folders",
                        method="POST",
                        payload={
                            "action": "add",
                            "path": str(models_dir),
                            "label": "Test Models",
                        },
                    )
                    self.assertEqual(status, 200)
                    self.assertTrue(body.get("success"))

                    status, body = self._request_json(
                        base_url, "/api/hub/watch_folders"
                    )
                    self.assertEqual(status, 200)
                    self.assertTrue(body.get("success"))
                    self.assertEqual(len(body.get("models") or []), 1)

                    status, body = self._request_json(
                        base_url,
                        "/api/hub/reindex",
                        method="POST",
                        payload={"force": True},
                    )
                    self.assertEqual(status, 200)
                    self.assertTrue(body.get("success"))

                    imp_status, imp_body = bridge_server.import_external_gguf_path(
                        str(gguf_file), persist=True
                    )
                    self.assertEqual(imp_status, 200)
                    self.assertTrue(imp_body.get("success"))

                    hf_status, hf_body = bridge_server.list_huggingface_gguf_files(
                        "bartowski/sample-gguf"
                    )
                    self.assertEqual(hf_status, 200)
                    self.assertTrue(hf_body.get("success"))
                    self.assertEqual(len(hf_body.get("files") or []), 1)

                self.assertEqual(
                    probe_calls,
                    1,
                    f"Expected 1 coalesced hardware probe across all 7 handlers, got {probe_calls}",
                )
            finally:
                server.shutdown()
                server.server_close()

    def test_concurrent_four_way_burst_coalesces_to_single_probe(self) -> None:
        call_lock = threading.Lock()
        probe_calls = 0

        def slow_counting_probe(*, cpu_sample_ms: int = 15) -> dict[str, Any]:
            nonlocal probe_calls
            time.sleep(0.05)
            with call_lock:
                probe_calls += 1
            return _make_fake_hw_snapshot()

        fake_hf_entries = [
            {
                "type": "file",
                "path": "concurrent-model-Q4_K_M.gguf",
                "size": 3 * 1024**3,
            }
        ]

        with tempfile.TemporaryDirectory() as td:
            root_dir = Path(td)
            models_dir = root_dir / "models"
            models_dir.mkdir(parents=True, exist_ok=True)
            gguf_file = models_dir / "concurrent-7b-q4_k_m.gguf"
            _write_minimal_valid_gguf(gguf_file)

            indexer = model_hub.LocalGGUFIndexer(
                index_path=root_dir / "gguf_index.json"
            )
            indexer.add_watch_folder(
                str(models_dir),
                scan_now=True,
                hw_snapshot=_make_fake_hw_snapshot(),
            )
            bridge_server._invalidate_deep_hardware_snapshot_cache()

            server, base_url, _ = self._start_test_server()
            barrier = threading.Barrier(4)
            try:
                with (
                    patch.object(
                        hardware_deep_probe,
                        "get_deep_hardware_snapshot",
                        side_effect=slow_counting_probe,
                    ),
                    patch.object(
                        bridge_server.hardware_deep_probe,
                        "get_deep_hardware_snapshot",
                        side_effect=slow_counting_probe,
                    ),
                    patch.object(
                        bridge_server._hardware_deep_probe_mod,
                        "get_deep_hardware_snapshot",
                        side_effect=slow_counting_probe,
                    ),
                    patch.object(bridge_server, "_gguf_indexer", indexer),
                    patch.object(
                        bridge_server, "is_internet_enabled", return_value=True
                    ),
                    patch.object(
                        bridge_server,
                        "_hf_api_get_json",
                        return_value=fake_hf_entries,
                    ),
                ):
                    tasks = [
                        lambda: self._request_json(
                            base_url, "/api/hub/search?q=llama&registry=ollama"
                        ),
                        lambda: self._request_json(
                            base_url,
                            "/api/hub/model_detail?id=llama3.2&registry=ollama",
                        ),
                        lambda: self._request_json(base_url, "/api/hub/watch_folders"),
                        lambda: bridge_server.list_huggingface_gguf_files(
                            "bartowski/concurrent-gguf"
                        ),
                    ]

                    def run_with_barrier(fn):
                        barrier.wait(timeout=5)
                        return fn()

                    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                        results = list(pool.map(run_with_barrier, tasks))

                    for status, body in results:
                        self.assertEqual(status, 200)
                        self.assertTrue(body.get("success"))

                self.assertEqual(
                    probe_calls,
                    1,
                    f"Expected single-flight coalescing to run 1 probe, got {probe_calls}",
                )
            finally:
                server.shutdown()
                server.server_close()

    def test_import_external_gguf_persist_reuses_snapshot_for_watch_folder(
        self,
    ) -> None:
        probe_calls = 0

        def counting_probe(*, cpu_sample_ms: int = 15) -> dict[str, Any]:
            nonlocal probe_calls
            probe_calls += 1
            return _make_fake_hw_snapshot()

        with tempfile.TemporaryDirectory() as td:
            root_dir = Path(td)
            models_dir = root_dir / "ext_models"
            models_dir.mkdir(parents=True, exist_ok=True)
            gguf_file = models_dir / "persist-test-q4_k_m.gguf"
            _write_minimal_valid_gguf(gguf_file)

            indexer = model_hub.LocalGGUFIndexer(
                index_path=root_dir / "gguf_index.json"
            )
            with (
                patch.object(
                    hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=counting_probe,
                ),
                patch.object(
                    bridge_server.hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=counting_probe,
                ),
                patch.object(
                    bridge_server._hardware_deep_probe_mod,
                    "get_deep_hardware_snapshot",
                    side_effect=counting_probe,
                ),
                patch.object(bridge_server, "_gguf_indexer", indexer),
            ):
                status, body = bridge_server.import_external_gguf_path(
                    str(gguf_file), persist=True
                )
                self.assertEqual(status, 200)
                self.assertTrue(body.get("success"))
                self.assertEqual(body.get("action"), "link_root")
                self.assertEqual(probe_calls, 1)

    def test_resolve_gguf_model_metadata_runs_zero_hardware_probes(self) -> None:
        probe_calls = 0

        def fail_if_probed(*, cpu_sample_ms: int = 15) -> dict[str, Any]:
            nonlocal probe_calls
            probe_calls += 1
            return _make_fake_hw_snapshot()

        with tempfile.TemporaryDirectory() as td:
            root_dir = Path(td)
            models_dir = root_dir / "indexed_models"
            models_dir.mkdir(parents=True, exist_ok=True)
            gguf_file = models_dir / "metadata-only-q4_k_m.gguf"
            _write_minimal_valid_gguf(gguf_file)

            indexer = model_hub.LocalGGUFIndexer(
                index_path=root_dir / "gguf_index.json"
            )
            indexer.add_watch_folder(
                str(models_dir),
                scan_now=True,
                hw_snapshot=_make_fake_hw_snapshot(),
            )
            bridge_server._invalidate_deep_hardware_snapshot_cache()

            class _EmptySidecar:
                def list_installed_gguf_models(self) -> list[dict[str, Any]]:
                    return []

            with (
                patch.object(
                    hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=fail_if_probed,
                ),
                patch.object(
                    bridge_server.hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=fail_if_probed,
                ),
                patch.object(
                    bridge_server._hardware_deep_probe_mod,
                    "get_deep_hardware_snapshot",
                    side_effect=fail_if_probed,
                ),
                patch.object(bridge_server, "_gguf_indexer", indexer),
                patch.object(
                    bridge_server,
                    "_get_active_sidecar_manager",
                    return_value=_EmptySidecar(),
                ),
            ):
                resolved_path, resolved_size_gb = (
                    bridge_server._resolve_gguf_model_metadata("metadata-only-q4_k_m")
                )
                self.assertEqual(resolved_path, gguf_file.resolve())
                self.assertGreater(resolved_size_gb, 0.0)
                self.assertEqual(
                    probe_calls,
                    0,
                    f"_resolve_gguf_model_metadata must run 0 hardware probes, got {probe_calls}",
                )

    def test_probe_error_fallback_keeps_import_and_hf_listing_working(self) -> None:
        fake_hf_entries = [
            {
                "type": "file",
                "path": "fallback-model-Q4_K_M.gguf",
                "size": 2 * 1024**3,
            }
        ]

        with tempfile.TemporaryDirectory() as td:
            root_dir = Path(td)
            models_dir = root_dir / "fallback_models"
            models_dir.mkdir(parents=True, exist_ok=True)
            gguf_file = models_dir / "fallback-7b-q4_k_m.gguf"
            _write_minimal_valid_gguf(gguf_file)

            with (
                patch.object(
                    bridge_server,
                    "_get_shared_deep_hardware_snapshot",
                    side_effect=RuntimeError("simulated coordinator error"),
                ),
                patch.object(
                    hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    return_value=_make_fake_hw_snapshot(),
                ),
                patch.object(bridge_server, "is_internet_enabled", return_value=True),
                patch.object(
                    bridge_server,
                    "_hf_api_get_json",
                    return_value=fake_hf_entries,
                ),
            ):
                imp_status, imp_body = bridge_server.import_external_gguf_path(
                    str(gguf_file), persist=False
                )
                self.assertEqual(imp_status, 200)
                self.assertTrue(imp_body.get("success"))

                hf_status, hf_body = bridge_server.list_huggingface_gguf_files(
                    "bartowski/fallback-gguf"
                )
                self.assertEqual(hf_status, 200)
                self.assertTrue(hf_body.get("success"))
                self.assertEqual(len(hf_body.get("files") or []), 1)

    def test_cache_invalidation_allows_fresh_probe(self) -> None:
        probe_calls = 0

        def counting_probe(*, cpu_sample_ms: int = 15) -> dict[str, Any]:
            nonlocal probe_calls
            probe_calls += 1
            return _make_fake_hw_snapshot()

        server, base_url, _ = self._start_test_server()
        try:
            with (
                patch.object(
                    hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=counting_probe,
                ),
                patch.object(
                    bridge_server.hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    side_effect=counting_probe,
                ),
                patch.object(
                    bridge_server._hardware_deep_probe_mod,
                    "get_deep_hardware_snapshot",
                    side_effect=counting_probe,
                ),
                patch.object(bridge_server, "is_internet_enabled", return_value=False),
            ):
                status, body = self._request_json(
                    base_url, "/api/hub/search?q=llama&registry=ollama"
                )
                self.assertEqual(status, 200)
                self.assertTrue(body.get("success"))
                self.assertEqual(probe_calls, 1)

                bridge_server._invalidate_deep_hardware_snapshot_cache()

                status, body = self._request_json(
                    base_url, "/api/hub/search?q=llama&registry=ollama"
                )
                self.assertEqual(status, 200)
                self.assertTrue(body.get("success"))
                self.assertEqual(probe_calls, 2)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
