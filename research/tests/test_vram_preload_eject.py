"""Tests & Negative Controls for Bounded Single-Flight Async Local-Model Preload."""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import local_sidecars


class _FakeHTTPResp:
    def __init__(self, body: bytes = b"{}", status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args) -> None:
        return None


class TestAsyncLocalModelPreload(unittest.TestCase):
    def test_bridge_preload_switch_memory_status_eject_cleanup_and_negative_controls(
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

        headers = {
            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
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
            preload_started = threading.Event()
            preload_called: list[tuple[str, str]] = []

            def _fake_preload_worker(model_name: str, runtime: str, gguf_path):
                preload_called.append((model_name, runtime))
                preload_started.set()
                preload_gate.wait(timeout=2.0)

            fake_mgr = local_sidecars.SidecarRuntimeManager()
            bs_mem = bridge_server.memory_optimizer

            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
                ),
                patch.object(
                    bridge_server,
                    "_preload_local_model_worker",
                    side_effect=_fake_preload_worker,
                ),
                patch.object(
                    bs_mem,
                    "prepare_memory_for_engine",
                    return_value=None,
                ),
                patch.object(
                    bs_mem,
                    "get_memory_optimizer_status",
                    return_value={
                        "total_ram_mb": 32768,
                        "avail_ram_mb": 16384,
                        "vram_mb": 8192,
                        "vram_total_mb": 8192,
                        "vram_used_mb": 4915,
                        "vram_free_mb": 3277,
                        "llama_running": False,
                        "ollama_loaded_models": ["qwen2.5-coder:14b"],
                        "ollama_models_detail": [
                            {
                                "name": "qwen2.5-coder:14b",
                                "size_mb": 9000.0,
                                "vram_mb": 4915.0,
                                "ram_mb": 4085.0,
                            }
                        ],
                        "resident_models": [
                            {
                                "name": "qwen2.5-coder:14b",
                                "engine": "ollama",
                                "vram_mb": 4915.0,
                                "size_mb": 9000.0,
                                "ram_mb": 4085.0,
                                "status": "resident",
                            }
                        ],
                        "active_engines": ["Ollama (qwen2.5-coder:14b)"],
                    },
                ),
                patch.object(
                    bs_mem,
                    "eject_resident_model",
                    return_value={
                        "evicted": ["qwen2.5-coder:14b"],
                        "llama_stopped": False,
                        "status": {
                            "total_ram_mb": 32768,
                            "avail_ram_mb": 16384,
                            "vram_total_mb": 8192,
                            "vram_used_mb": 512,
                            "vram_free_mb": 7680,
                            "llama_running": False,
                            "ollama_loaded_models": [],
                            "ollama_models_detail": [],
                            "resident_models": [],
                            "active_engines": [],
                        },
                    },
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
                self.assertTrue(preload_started.wait(timeout=2.0))

                st_mem, mem_body = _req("GET", "/api/system/memory_status")
                self.assertEqual(st_mem, 200)
                self.assertEqual(mem_body["loading_model"], "qwen2.5-coder:14b")

                # 2. Ejecting the warming model via #112's POST /api/models/eject clears loading_model
                st_ej, ej_body = _req(
                    "POST",
                    "/api/models/eject",
                    {"model": "qwen2.5-coder:14b", "engine": "ollama"},
                )
                self.assertEqual(st_ej, 200)
                self.assertTrue(ej_body["success"])
                self.assertIsNone(ej_body["status"]["loading_model"])
                self.assertIsNone(bridge_server._get_loading_model())

                # Release preload worker cleanly
                preload_gate.set()
                time.sleep(0.05)

                # 3. Negative control: virtual preset does not preload
                st_virt, virt_body = _req(
                    "POST", "/api/models/switch", {"model": "auto", "preload": True}
                )
                self.assertEqual(st_virt, 200)
                self.assertFalse(virt_body["preloading"])
                self.assertIsNone(virt_body["loading_model"])

                # 4. Negative controls: control chars / oversized model name rejected with 400
                st_bad1, _ = _req(
                    "POST", "/api/models/switch", {"model": "bad\x00model"}
                )
                self.assertEqual(st_bad1, 400)
                st_bad2, _ = _req(
                    "POST", "/api/models/switch", {"model": "x" * 201, "preload": True}
                )
                self.assertEqual(st_bad2, 400)
        finally:
            bridge_server._clear_loading_model()
            server.shutdown()
            server.server_close()

    def test_preload_worker_uses_guarded_urlopen_for_ollama_and_sidecar_for_llamacpp(
        self,
    ) -> None:
        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        seen_reqs = []

        def _fake_guarded_urlopen(req, timeout=None, allow_loopback=False):
            seen_reqs.append((req.full_url, req.method, allow_loopback, req.data))
            return _FakeHTTPResp()

        with patch.object(
            bridge_server.net_guard,
            "guarded_urlopen",
            side_effect=_fake_guarded_urlopen,
        ):
            bridge_server._preload_local_model_worker("qwen2.5:7b", "ollama", None)

        self.assertEqual(len(seen_reqs), 1)
        url, method, allow_loopback, data = seen_reqs[0]
        self.assertEqual(url, "http://127.0.0.1:11434/api/generate")
        self.assertEqual(method, "POST")
        self.assertTrue(allow_loopback)
        self.assertEqual(
            json.loads(data.decode("utf-8")),
            {"model": "qwen2.5:7b", "prompt": "", "stream": False},
        )

        fake_mgr = local_sidecars.SidecarRuntimeManager()
        called_gguf = []
        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
            ),
            patch.object(
                fake_mgr,
                "ensure_llama_server",
                side_effect=lambda model_path=None, timeout=90.0: called_gguf.append(
                    model_path
                ),
            ),
        ):
            sample_path = Path("/tmp/sample.gguf")
            bridge_server._preload_local_model_worker(
                "ternary-bonsai-2.5", "llama.cpp", sample_path
            )
        self.assertEqual(called_gguf, [sample_path])

    def test_concurrent_preload_switches_single_flight_bounded_and_generation_guarded(
        self,
    ) -> None:
        """Negative control: repeated concurrent preload=True switches stay single-flight
        bounded (1 worker thread, coalesced intermediate switches) and an older worker
        cannot clear a newer model's loading_model state (including A->B->A ABA races).
        """
        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        server = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        port = server.server_address[1]
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        headers = {
            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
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

        real_thread_cls = threading.Thread
        preload_threads_spawned: list[threading.Thread] = []

        def _tracking_thread(*args, **kwargs):
            t = real_thread_cls(*args, **kwargs)
            if kwargs.get("name") == "hugur_model_preload":
                preload_threads_spawned.append(t)
            return t

        state_lock = threading.Lock()
        active_workers = 0
        max_concurrent_workers = 0
        executed_models: list[str] = []
        gates: dict[int, threading.Event] = {
            1: threading.Event(),
            2: threading.Event(),
            3: threading.Event(),
            4: threading.Event(),
        }
        started: dict[int, threading.Event] = {
            1: threading.Event(),
            2: threading.Event(),
            3: threading.Event(),
            4: threading.Event(),
        }
        call_index = 0

        def _gated_worker(model_name: str, runtime: str, gguf_path):
            nonlocal active_workers, max_concurrent_workers, call_index
            with state_lock:
                call_index += 1
                idx = call_index
                active_workers += 1
                max_concurrent_workers = max(max_concurrent_workers, active_workers)
                executed_models.append(model_name)
            started[idx].set()
            try:
                gates[idx].wait(timeout=3.0)
            finally:
                with state_lock:
                    active_workers -= 1

        fake_mgr = local_sidecars.SidecarRuntimeManager()
        try:
            bridge_server._clear_loading_model()
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
                ),
                patch.object(
                    bridge_server.threading, "Thread", side_effect=_tracking_thread
                ),
                patch.object(
                    bridge_server,
                    "_preload_local_model_worker",
                    side_effect=_gated_worker,
                ),
                patch.object(
                    bridge_server.memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value=None,
                ),
            ):
                # 1. Start preload for model-a and wait until worker #1 is inside _gated_worker
                st, body = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-a:7b", "preload": True},
                )
                self.assertEqual(st, 200)
                self.assertTrue(body["preloading"])
                self.assertTrue(started[1].wait(timeout=2.0))
                self.assertEqual(len(preload_threads_spawned), 1)

                # 2. Repeated duplicate preload for same model is deduplicated (no extra thread)
                for _ in range(3):
                    st_dup, body_dup = _req(
                        "POST",
                        "/api/models/switch",
                        {"model": "model-a:7b", "preload": True},
                    )
                    self.assertEqual(st_dup, 200)
                    self.assertEqual(body_dup["loading_model"], "model-a:7b")
                self.assertEqual(len(preload_threads_spawned), 1)

                # 3. Burst of concurrent switches (model-b, model-c, then final model-d)
                #    while model-a is still blocked in flight.
                burst_errors: list[Exception] = []

                def _fire_switch(name: str):
                    try:
                        s_code, _ = _req(
                            "POST",
                            "/api/models/switch",
                            {"model": name, "preload": True},
                        )
                        if s_code != 200:
                            burst_errors.append(RuntimeError(f"HTTP {s_code}"))
                    except Exception as exc:
                        burst_errors.append(exc)

                t_b = real_thread_cls(target=_fire_switch, args=("model-b:7b",))
                t_c = real_thread_cls(target=_fire_switch, args=("model-c:7b",))
                t_b.start()
                t_c.start()
                t_b.join(timeout=3.0)
                t_c.join(timeout=3.0)
                self.assertEqual(burst_errors, [])

                st_d, body_d = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-d:7b", "preload": True},
                )
                self.assertEqual(st_d, 200)
                self.assertEqual(body_d["loading_model"], "model-d:7b")
                # Bounded: still only 1 preload coordinator thread spawned
                self.assertEqual(len(preload_threads_spawned), 1)
                self.assertEqual(max_concurrent_workers, 1)

                # 4. Release older worker (model-a). It MUST NOT clear model-d's loading_model!
                gates[1].set()
                self.assertTrue(started[2].wait(timeout=2.0))
                self.assertEqual(bridge_server._get_loading_model(), "model-d:7b")
                self.assertEqual(max_concurrent_workers, 1)
                self.assertEqual(executed_models, ["model-a:7b", "model-d:7b"])

                # 5. Stale generation clear negative control cannot clear active generation
                stale_gen = bridge_server._LOADING_MODEL_GENERATION - 1
                self.assertFalse(
                    bridge_server._clear_loading_model(expected_generation=stale_gen)
                )
                self.assertEqual(bridge_server._get_loading_model(), "model-d:7b")

                # 6. Release model-d and verify loading_model clears cleanly
                gates[2].set()
                preload_threads_spawned[0].join(timeout=2.0)
                self.assertIsNone(bridge_server._get_loading_model())

                # 7. ABA negative control: model-a (gen N) -> model-b -> model-a (gen N+2)
                #    When older model-a worker finishes, it MUST NOT clear newer model-a state.
                st_aba1, _ = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-a:7b", "preload": True},
                )
                self.assertEqual(st_aba1, 200)
                self.assertTrue(started[3].wait(timeout=2.0))

                _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-b:7b", "preload": True},
                )
                _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-a:7b", "preload": True},
                )
                gates[3].set()
                self.assertTrue(started[4].wait(timeout=2.0))
                self.assertEqual(bridge_server._get_loading_model(), "model-a:7b")
                gates[4].set()
                preload_threads_spawned[-1].join(timeout=2.0)
                self.assertIsNone(bridge_server._get_loading_model())
                self.assertEqual(max_concurrent_workers, 1)
        finally:
            for ev in gates.values():
                ev.set()
            bridge_server._clear_loading_model()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
