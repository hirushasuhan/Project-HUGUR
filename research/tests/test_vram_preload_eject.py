"""Tests & Negative Controls for Live VRAM Telemetry, Active Preload, and 1-Click Eject."""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import local_sidecars
import memory_optimizer


class _FakeHTTPResp:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args) -> None:
        return None


class TestLiveVramPreloadAndEject(unittest.TestCase):
    def test_detect_nvidia_vram_stats_parses_total_used_free_and_picks_largest_gpu(
        self,
    ) -> None:
        fake_stdout = "4096, 512, 3584\n8192, 4915, 3277\n"
        with (
            patch.object(
                local_sidecars,
                "_find_nvidia_smi_binary",
                return_value=Path("/usr/bin/nvidia-smi"),
            ),
            patch.object(
                local_sidecars.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=0, stdout=fake_stdout, stderr=""
                ),
            ) as mock_run,
        ):
            stats = local_sidecars._detect_nvidia_vram_stats()
            self.assertEqual(
                stats,
                {"vram_total_mb": 8192, "vram_used_mb": 4915, "vram_free_mb": 3277},
            )
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 8192)
            # Confirm shell=True is never used
            _, kwargs = mock_run.call_args
            self.assertFalse(kwargs.get("shell", False))

    def test_memory_status_falls_back_to_ollama_ps_size_vram_when_no_nvidia(
        self,
    ) -> None:
        ps_data = {
            "models": [
                {
                    "name": "qwen2.5-coder:14b",
                    "size": 9 * 1024 * 1024 * 1024,
                    "size_vram": int(4.8 * 1024 * 1024 * 1024),
                    "expires_at": "2026-12-13T00:00:00Z",
                },
                {
                    "name": "llama3.2:3b",
                    "size": 2 * 1024 * 1024 * 1024,
                    "size_vram": int(1.2 * 1024 * 1024 * 1024),
                },
            ]
        }

        mgr = local_sidecars.SidecarRuntimeManager()
        with (
            patch.object(
                local_sidecars, "_detect_nvidia_vram_stats", return_value=None
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=None),
            patch.object(mgr, "is_llama_server_running", return_value=False),
            patch.object(memory_optimizer, "fetch_ollama_ps", return_value=ps_data),
        ):
            st = memory_optimizer.get_memory_optimizer_status(sidecar_mgr=mgr)
            self.assertIsNone(st["vram_total_mb"])
            self.assertIsNone(st["vram_free_mb"])
            self.assertEqual(st["vram_source"], "ollama_ps")
            self.assertAlmostEqual(st["vram_used_mb"], 6144.0, delta=2.0)
            self.assertEqual(
                st["ollama_loaded_models"], ["qwen2.5-coder:14b", "llama3.2:3b"]
            )
            self.assertEqual(len(st["ollama_loaded_details"]), 2)
            self.assertEqual(
                st["ollama_loaded_details"][0]["name"], "qwen2.5-coder:14b"
            )
            self.assertAlmostEqual(
                st["ollama_loaded_details"][0]["size_vram_mb"], 4915.2, delta=1.0
            )
            self.assertIn(
                "Ollama (qwen2.5-coder:14b, llama3.2:3b)", st["active_engines"]
            )

    def test_memory_status_degrades_cleanly_without_gpu_or_ollama(self) -> None:
        mgr = local_sidecars.SidecarRuntimeManager()
        with (
            patch.object(
                local_sidecars, "_detect_nvidia_vram_stats", return_value=None
            ),
            patch.object(local_sidecars, "_detect_nvidia_vram_mb", return_value=None),
            patch.object(mgr, "is_llama_server_running", return_value=False),
            patch.object(
                memory_optimizer, "list_loaded_ollama_models_detailed", return_value=[]
            ),
        ):
            st = memory_optimizer.get_memory_optimizer_status(sidecar_mgr=mgr)
            self.assertIsNone(st["vram_total_mb"])
            self.assertIsNone(st["vram_free_mb"])
            self.assertEqual(st["vram_used_mb"], 0.0)
            self.assertEqual(st["vram_source"], "none")
            self.assertEqual(st["ollama_loaded_models"], [])
            self.assertEqual(st["ollama_loaded_details"], [])

    def test_evict_ollama_loaded_models_targeted_vs_all(self) -> None:
        evicted_calls = []

        def _fake_evict(model_name, **kwargs):
            evicted_calls.append((model_name, kwargs))

        with (
            patch.object(
                memory_optimizer,
                "list_loaded_ollama_models",
                return_value=["qwen2.5-coder:14b", "llama3.2:latest"],
            ),
            patch.object(
                memory_optimizer, "evict_ollama_model", side_effect=_fake_evict
            ),
        ):
            evicted = memory_optimizer.evict_ollama_loaded_models(
                target_model="llama3.2"
            )
            self.assertEqual(evicted, ["llama3.2:latest"])
            self.assertEqual(len(evicted_calls), 1)
            self.assertEqual(evicted_calls[0][0], "llama3.2:latest")

    def test_bridge_endpoints_memory_status_preload_and_eject_with_negative_controls(
        self,
    ) -> None:
        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        server = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        token = bridge_server.PAI_BRIDGE_TOKEN
        headers = {
            "X-PAI-Token": token,
            "Content-Type": "application/json",
        }

        def _req(method: str, path: str, body: dict | None = None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            data = json.dumps(body).encode("utf-8") if body is not None else None
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            conn.close()
            return resp.status, json.loads(raw)

        try:
            preload_gate = threading.Event()
            preload_called = []

            def _fake_preload_worker(model_name: str, runtime: str, gguf_path):
                preload_called.append((model_name, runtime))
                preload_gate.wait(timeout=2.0)
                bridge_server._clear_loading_model(expected_model=model_name)

            fake_mgr = local_sidecars.SidecarRuntimeManager()
            llama_stopped = []

            bs_mem = bridge_server.memory_optimizer
            bs_sidecars = bs_mem.local_sidecars
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
                ),
                patch.object(
                    bridge_server,
                    "_preload_local_model_worker",
                    side_effect=_fake_preload_worker,
                ),
                patch.object(fake_mgr, "is_llama_server_running", return_value=True),
                patch.object(
                    fake_mgr,
                    "stop_llama_server",
                    side_effect=lambda: llama_stopped.append(True),
                ),
                patch.object(
                    bs_sidecars,
                    "_detect_nvidia_vram_stats",
                    return_value={
                        "vram_total_mb": 8192,
                        "vram_used_mb": 4915,
                        "vram_free_mb": 3277,
                    },
                ),
                patch.object(
                    bs_mem,
                    "list_loaded_ollama_models_detailed",
                    return_value=[
                        {
                            "name": "qwen2.5-coder:14b",
                            "size_mb": 9000.0,
                            "size_vram_mb": 4915.0,
                        }
                    ],
                ),
                patch.object(
                    bs_mem,
                    "evict_ollama_loaded_models",
                    side_effect=lambda target_model=None: (
                        [target_model] if target_model else ["qwen2.5-coder:14b"]
                    ),
                ),
            ):
                # 1. Switch local model with preload=True exposes loading_model in /api/system/memory_status
                st, body = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "qwen2.5-coder:14b", "preload": True},
                )
                self.assertEqual(st, 200)
                self.assertTrue(body["success"])
                self.assertTrue(body["preloading"])
                self.assertEqual(body["loading_model"], "qwen2.5-coder:14b")

                st_mem, mem_body = _req("GET", "/api/system/memory_status")
                self.assertEqual(st_mem, 200)
                self.assertEqual(mem_body["loading_model"], "qwen2.5-coder:14b")
                self.assertEqual(mem_body["vram_total_mb"], 8192)
                self.assertEqual(mem_body["vram_used_mb"], 4915)
                self.assertEqual(mem_body["vram_free_mb"], 3277)
                self.assertEqual(
                    mem_body["ollama_loaded_models"], ["qwen2.5-coder:14b"]
                )
                self.assertEqual(
                    mem_body["ollama_loaded_details"][0]["size_vram_mb"], 4915.0
                )

                # Release preload worker and confirm loading_model clears
                preload_gate.set()
                time.sleep(0.1)
                st_mem2, mem_body2 = _req("GET", "/api/system/memory_status")
                self.assertEqual(st_mem2, 200)
                self.assertIsNone(mem_body2["loading_model"])

                # 2. Targeted eject unloads only the requested model and does NOT stop llama.cpp
                # (Reset tracker after step 1's switch-triggered prepare_memory_for_engine)
                llama_stopped.clear()
                st_ej, ej_body = _req(
                    "POST", "/api/models/eject", {"model": "qwen2.5-coder:14b"}
                )
                self.assertEqual(st_ej, 200)
                self.assertTrue(ej_body["success"])
                self.assertEqual(ej_body["evicted_models"], ["qwen2.5-coder:14b"])
                self.assertFalse(ej_body["stopped_llama"])
                self.assertEqual(llama_stopped, [])

                # 3. Full eject (no model specified) evicts Ollama AND stops llama.cpp sidecar
                st_ej_all, ej_all_body = _req("POST", "/api/models/eject", {})
                self.assertEqual(st_ej_all, 200)
                self.assertTrue(ej_all_body["success"])
                self.assertEqual(ej_all_body["evicted_models"], ["qwen2.5-coder:14b"])
                self.assertTrue(ej_all_body["stopped_llama"])
                self.assertEqual(llama_stopped, [True])

                # 4. Negative control: virtual preset does not preload
                st_virt, virt_body = _req(
                    "POST", "/api/models/switch", {"model": "auto", "preload": True}
                )
                self.assertEqual(st_virt, 200)
                self.assertFalse(virt_body["preloading"])
                self.assertIsNone(virt_body["loading_model"])

                # 5. Negative controls: control chars / oversized model name rejected with 400
                st_bad1, _ = _req(
                    "POST", "/api/models/switch", {"model": "bad\x00model"}
                )
                self.assertEqual(st_bad1, 400)
                st_bad2, _ = _req("POST", "/api/models/eject", {"model": "x" * 250})
                self.assertEqual(st_bad2, 400)
        finally:
            bridge_server._clear_loading_model()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
