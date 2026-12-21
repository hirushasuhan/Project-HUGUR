"""Unit and negative-control tests for live VRAM telemetry, resident-model reporting, and POST /api/models/eject."""

from __future__ import annotations

import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
for p in (str(RESEARCH_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import local_sidecars  # noqa: E402
import memory_optimizer  # noqa: E402


class _FakeHTTPResp:
    def __init__(self, payload: dict | bytes, status: int = 200) -> None:
        self._body = (
            json.dumps(payload).encode("utf-8")
            if isinstance(payload, dict)
            else payload
        )
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args) -> None:
        return None


class TestLiveVramTelemetryAndModelEject(unittest.TestCase):
    def test_detect_nvidia_vram_stats_parses_used_free_total_and_picks_largest_gpu(
        self,
    ) -> None:
        hdp = local_sidecars.hardware_deep_probe
        fake_smi = Path("/usr/bin/nvidia-smi")
        csv_out = (
            "0, NVIDIA GPU 0, 4096, 1024, 3072\n1, NVIDIA GPU 1, 8192, 4915, 3277\n"
        )
        fake_proc = SimpleNamespace(returncode=0, stdout=csv_out, stderr="")
        with (
            patch.object(hdp.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpus_via_nvml", return_value=None),
            patch.object(hdp, "_SMI_CACHE", None),
            patch.object(hdp, "_SMI_CACHE_TS", 0.0),
            patch.object(hdp, "_resolve_trusted_linux_path", return_value=fake_smi),
            patch.object(hdp.subprocess, "run", return_value=fake_proc) as mock_run,
        ):
            stats = local_sidecars._detect_nvidia_vram_stats()
            self.assertEqual(
                stats,
                {
                    "vram_used_mb": 4915,
                    "vram_free_mb": 3277,
                    "vram_total_mb": 8192,
                },
            )
            # Backward-compatible wrapper returns total MB and reuses _SMI_CACHE
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 8192)
            self.assertEqual(mock_run.call_count, 1)
            # Verify shell=False, stdin=DEVNULL, and hardware_deep_probe CSV query
            cmd = mock_run.call_args.args[0]
            self.assertIn("memory.total,memory.used,memory.free", cmd[1])
            self.assertIs(mock_run.call_args.kwargs.get("shell"), False)
            self.assertEqual(
                mock_run.call_args.kwargs.get("stdin"), hdp.subprocess.DEVNULL
            )

    def test_detect_nvidia_vram_stats_handles_na_and_missing_binary(self) -> None:
        hdp = local_sidecars.hardware_deep_probe
        with (
            patch.object(hdp.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpus_via_nvml", return_value=None),
            patch.object(hdp, "_SMI_CACHE", None),
            patch.object(hdp, "_SMI_CACHE_TS", 0.0),
            patch.object(hdp, "_resolve_trusted_linux_path", return_value=None),
        ):
            self.assertIsNone(local_sidecars._detect_nvidia_vram_stats())
            self.assertIsNone(local_sidecars._detect_nvidia_vram_mb())

        fake_proc = SimpleNamespace(
            returncode=0, stdout="0, NVIDIA GPU, 6144, [N/A], [N/A]\n", stderr=""
        )
        with (
            patch.object(hdp.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpus_via_nvml", return_value=None),
            patch.object(hdp, "_SMI_CACHE", None),
            patch.object(hdp, "_SMI_CACHE_TS", 0.0),
            patch.object(
                hdp,
                "_resolve_trusted_linux_path",
                return_value=Path("/usr/bin/nvidia-smi"),
            ),
            patch.object(hdp.subprocess, "run", return_value=fake_proc),
        ):
            stats = local_sidecars._detect_nvidia_vram_stats()
            self.assertEqual(
                stats,
                {
                    "vram_used_mb": None,
                    "vram_free_mb": None,
                    "vram_total_mb": 6144,
                },
            )

    def test_memory_status_includes_live_vram_and_per_model_allocations(self) -> None:
        ps_payload = {
            "models": [
                {
                    "name": "qwen2.5-coder:14b",
                    "size": 5 * 1024 * 1024 * 1024,
                    "size_vram": int(4.8 * 1024 * 1024 * 1024),
                },
                {
                    "name": "llama3.2:3b",
                    "size": 2 * 1024 * 1024 * 1024,
                    "size_vram": int(1.5 * 1024 * 1024 * 1024),
                },
            ]
        }
        fake_mgr = MagicMock()
        fake_mgr.is_llama_server_running.return_value = True
        fake_mgr._active_model_name = "Bonsai 2.5"

        with (
            patch.object(
                memory_optimizer,
                "get_host_ram_stats",
                return_value={
                    "total_ram_mb": 16384.0,
                    "avail_ram_mb": 9625.6,
                    "memory_load_pct": 41.2,
                    "page_avail_mb": 12000.0,
                },
            ),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_stats",
                return_value={
                    "vram_used_mb": 4915,
                    "vram_free_mb": 3277,
                    "vram_total_mb": 8192,
                },
            ),
            patch.object(memory_optimizer, "fetch_ollama_ps", return_value=ps_payload),
        ):
            status = memory_optimizer.get_memory_optimizer_status(
                sidecar_mgr=fake_mgr, include_top_apps=False
            )

        self.assertEqual(status["vram_total_mb"], 8192)
        self.assertEqual(status["vram_used_mb"], 4915)
        self.assertEqual(status["vram_free_mb"], 3277)
        self.assertEqual(status["vram_mb"], 8192)
        self.assertEqual(
            status["ollama_loaded_models"], ["qwen2.5-coder:14b", "llama3.2:3b"]
        )
        self.assertEqual(len(status["ollama_models_detail"]), 2)
        self.assertAlmostEqual(
            status["ollama_models_detail"][0]["vram_mb"], 4915.2, places=1
        )
        self.assertEqual(len(status["resident_models"]), 3)
        self.assertEqual(status["resident_models"][0]["engine"], "ollama")
        self.assertEqual(status["resident_models"][2]["engine"], "llama.cpp")
        self.assertIn("Bonsai 2.5", status["resident_models"][2]["name"])

    def test_targeted_single_model_eject_preserves_other_models_sidecar_and_host_ram(
        self,
    ) -> None:
        evicted_calls = []

        def _fake_evict(model_name, **kwargs):
            evicted_calls.append(model_name)
            return True

        ps_payload = {
            "models": [
                {
                    "name": "qwen2.5-coder:14b",
                    "size": 5_000_000_000,
                    "size_vram": 4_800_000_000,
                },
                {
                    "name": "llama3.2:3b",
                    "size": 2_000_000_000,
                    "size_vram": 1_500_000_000,
                },
            ]
        }

        fake_mgr = MagicMock()
        fake_mgr.is_llama_server_running.return_value = True
        fake_mgr._llama_proc = object()

        with (
            patch.object(memory_optimizer, "fetch_ollama_ps", return_value=ps_payload),
            patch.object(
                memory_optimizer, "evict_ollama_model", side_effect=_fake_evict
            ),
            patch.object(
                memory_optimizer, "trim_own_and_sidecar_working_sets"
            ) as mock_trim,
            patch.object(memory_optimizer.time, "sleep"),
        ):
            res = memory_optimizer.eject_resident_model(
                model="qwen2.5-coder:14b",
                engine="ollama",
                eject_all=False,
                sidecar_mgr=fake_mgr,
            )

        self.assertEqual(res["evicted_models"], ["qwen2.5-coder:14b"])
        self.assertFalse(res["stopped_llama"])
        self.assertEqual(evicted_calls, ["qwen2.5-coder:14b"])
        # Single-model Ollama eviction must NOT stop llama.cpp sidecar or trim host working sets
        fake_mgr.stop_llama_server.assert_not_called()
        mock_trim.assert_not_called()

    def test_llama_sidecar_stop_does_not_evict_ollama_and_eject_all_clears_both(
        self,
    ) -> None:
        fake_mgr = MagicMock()
        fake_mgr.is_llama_server_running.return_value = True
        fake_mgr._llama_proc = object()

        with (
            patch.object(
                memory_optimizer,
                "evict_ollama_loaded_models",
                return_value=["qwen2.5-coder:14b"],
            ) as mock_evict,
            patch.object(
                memory_optimizer,
                "get_memory_optimizer_status",
                return_value={"vram_used_mb": 0},
            ),
            patch.object(memory_optimizer.time, "sleep"),
        ):
            res_llama = memory_optimizer.eject_resident_model(
                model="llama.cpp (Bonsai 2.5)",
                engine="llama.cpp",
                eject_all=False,
                sidecar_mgr=fake_mgr,
            )
            self.assertTrue(res_llama["stopped_llama"])
            self.assertEqual(res_llama["evicted_models"], [])
            mock_evict.assert_not_called()
            fake_mgr.stop_llama_server.assert_called_once()

            fake_mgr.stop_llama_server.reset_mock()
            res_all = memory_optimizer.eject_resident_model(
                eject_all=True,
                sidecar_mgr=fake_mgr,
            )
            self.assertTrue(res_all["stopped_llama"])
            self.assertEqual(res_all["evicted_models"], ["qwen2.5-coder:14b"])
            mock_evict.assert_called_once_with()
            fake_mgr.stop_llama_server.assert_called_once()

    def test_bridge_models_eject_endpoint_validation_and_nonblocking_switch(
        self,
    ) -> None:
        from desktop import bridge_server

        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        token = bridge_server.HUGUR_BRIDGE_TOKEN

        def _post(path: str, payload: dict) -> tuple[int, dict]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                path,
                body=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-HUGUR-Token": token,
                    "Origin": f"http://127.0.0.1:{port}",
                },
            )
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            conn.close()
            return resp.status, json.loads(raw)

        try:
            # 1. Negative controls: bad engine, missing model, control chars in model name
            st, body = _post("/api/models/eject", {"engine": "shell", "model": "foo"})
            self.assertEqual(st, 400)
            self.assertFalse(body["success"])

            st, body = _post("/api/models/eject", {"engine": "ollama", "model": ""})
            self.assertEqual(st, 400)
            self.assertFalse(body["success"])

            st, body = _post(
                "/api/models/eject", {"engine": "ollama", "model": "qwen\x00evil"}
            )
            self.assertEqual(st, 400)
            self.assertFalse(body["success"])

            # 2. Valid targeted eviction routes to memory_optimizer.eject_resident_model
            fake_res = {
                "evicted_models": ["qwen2.5-coder:14b"],
                "stopped_llama": False,
                "status": {
                    "vram_used_mb": 0,
                    "vram_total_mb": 8192,
                    "resident_models": [],
                },
            }
            with patch.object(
                bridge_server.memory_optimizer,
                "eject_resident_model",
                return_value=fake_res,
            ) as mock_ej:
                st, body = _post(
                    "/api/models/eject",
                    {"engine": "ollama", "model": "qwen2.5-coder:14b"},
                )
                self.assertEqual(st, 200)
                self.assertTrue(body["success"])
                self.assertEqual(body["evicted_models"], ["qwen2.5-coder:14b"])
                self.assertEqual(mock_ej.call_args.kwargs["model"], "qwen2.5-coder:14b")
                self.assertEqual(mock_ej.call_args.kwargs["engine"], "ollama")
                self.assertFalse(mock_ej.call_args.kwargs["eject_all"])

            # 3. POST /api/models/switch remains instant and non-blocking (never calls eject/load)
            with (
                patch.object(bridge_server, "set_current_model") as mock_set,
                patch.object(
                    bridge_server.memory_optimizer, "eject_resident_model"
                ) as mock_ej2,
            ):
                st, body = _post("/api/models/switch", {"model": "qwen2.5-coder:14b"})
                self.assertEqual(st, 200)
                self.assertTrue(body["success"])
                self.assertEqual(body["active_model"], "qwen2.5-coder:14b")
                mock_set.assert_called_once_with("qwen2.5-coder:14b")
                mock_ej2.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
