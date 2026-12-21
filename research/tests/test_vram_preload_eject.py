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

        def _fake_guarded_urlopen(
            req,
            timeout=None,
            allow_loopback=False,
            allow_redirects=True,
            allowed_loopback_ports=None,
        ):
            seen_reqs.append(
                (
                    req.full_url,
                    req.method,
                    allow_loopback,
                    allow_redirects,
                    allowed_loopback_ports,
                    req.data,
                )
            )
            return _FakeHTTPResp()

        with patch.object(
            bridge_server.net_guard,
            "guarded_urlopen",
            side_effect=_fake_guarded_urlopen,
        ):
            bridge_server._preload_local_model_worker("qwen2.5:7b", "ollama", None)

        self.assertEqual(len(seen_reqs), 1)
        (
            url,
            method,
            allow_loopback,
            allow_redirects,
            allowed_loopback_ports,
            data,
        ) = seen_reqs[0]
        self.assertEqual(url, "http://127.0.0.1:11434/api/generate")
        self.assertEqual(method, "POST")
        self.assertTrue(allow_loopback)
        self.assertFalse(allow_redirects)
        self.assertEqual(allowed_loopback_ports, (11434,))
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
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            data = json.dumps(body).encode("utf-8") if body is not None else None
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            conn.close()
            return resp.status, json.loads(raw)

        real_thread_cls = threading.Thread
        preload_threads_spawned: list[threading.Thread] = []
        burst_threads: list[threading.Thread] = []

        def _tracking_thread(*args, **kwargs):
            t = real_thread_cls(*args, **kwargs)
            if kwargs.get("name") == "hugur_model_preload":
                preload_threads_spawned.append(t)
            return t

        state_lock = threading.Lock()
        active_workers = 0
        max_concurrent_workers = 0
        executed_models: list[str] = []
        gate_cond = threading.Condition()
        released_gates: set[int] = set()
        teardown_requested = False
        started: dict[int, threading.Event] = {
            1: threading.Event(),
            2: threading.Event(),
            3: threading.Event(),
            4: threading.Event(),
        }
        call_index = 0

        def _release_gate(idx: int) -> None:
            with gate_cond:
                released_gates.add(idx)
                gate_cond.notify_all()

        def _release_all_gates() -> None:
            nonlocal teardown_requested
            with gate_cond:
                teardown_requested = True
                gate_cond.notify_all()

        def _gated_worker(model_name: str, runtime: str, gguf_path):
            nonlocal active_workers, max_concurrent_workers, call_index
            with state_lock:
                call_index += 1
                idx = call_index
                active_workers += 1
                max_concurrent_workers = max(max_concurrent_workers, active_workers)
                executed_models.append(model_name)
                started_ev = started.setdefault(idx, threading.Event())
            started_ev.set()
            try:
                with gate_cond:
                    # Block deterministically until the test explicitly releases
                    # this worker (or finally-block teardown wakes all workers).
                    gate_cond.wait_for(
                        lambda: teardown_requested or idx in released_gates
                    )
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
                self.assertTrue(started[1].wait(timeout=5.0))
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

                t_b = real_thread_cls(
                    target=_fire_switch, args=("model-b:7b",), daemon=True
                )
                t_c = real_thread_cls(
                    target=_fire_switch, args=("model-c:7b",), daemon=True
                )
                burst_threads.extend([t_b, t_c])
                t_b.start()
                t_c.start()
                t_b.join(timeout=10.0)
                t_c.join(timeout=10.0)
                self.assertFalse(t_b.is_alive())
                self.assertFalse(t_c.is_alive())
                self.assertEqual(burst_errors, [])

                st_d, body_d = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-d:7b", "preload": True},
                )
                self.assertEqual(st_d, 200)
                self.assertEqual(body_d["loading_model"], "model-d:7b")
                # Bounded: worker #1 is still blocked and only 1 coordinator thread exists
                self.assertEqual(len(preload_threads_spawned), 1)
                self.assertEqual(max_concurrent_workers, 1)
                with state_lock:
                    self.assertEqual(active_workers, 1)
                    self.assertEqual(list(executed_models), ["model-a:7b"])

                # 4. Release older worker (model-a). It MUST NOT clear model-d's loading_model!
                _release_gate(1)
                self.assertTrue(started[2].wait(timeout=5.0))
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
                _release_gate(2)
                preload_threads_spawned[0].join(timeout=5.0)
                self.assertFalse(preload_threads_spawned[0].is_alive())
                self.assertIsNone(bridge_server._get_loading_model())

                # 7. ABA negative control: model-a (gen N) -> model-b -> model-a (gen N+2)
                #    When older model-a worker finishes, it MUST NOT clear newer model-a state.
                st_aba1, _ = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "model-a:7b", "preload": True},
                )
                self.assertEqual(st_aba1, 200)
                self.assertTrue(started[3].wait(timeout=5.0))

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
                _release_gate(3)
                self.assertTrue(started[4].wait(timeout=5.0))
                self.assertEqual(bridge_server._get_loading_model(), "model-a:7b")
                _release_gate(4)
                preload_threads_spawned[-1].join(timeout=5.0)
                self.assertFalse(preload_threads_spawned[-1].is_alive())
                self.assertIsNone(bridge_server._get_loading_model())
                self.assertEqual(max_concurrent_workers, 1)
        finally:
            _release_all_gates()
            for client_t in list(burst_threads):
                client_t.join(timeout=5.0)
            for worker_t in list(preload_threads_spawned):
                worker_t.join(timeout=5.0)
            bridge_server._clear_loading_model()
            server.shutdown()
            server.server_close()
            srv_thread.join(timeout=5.0)

    def test_eject_endpoint_preserves_pr112_targeted_ollama_llamacpp_eject_all_and_negative_controls(
        self,
    ) -> None:
        """Verifies #112's POST /api/models/eject contract (targeted Ollama, targeted llama.cpp,
        eject_all, and 400 negative controls) remains intact alongside loading_model hooks.
        """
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

        fake_mgr = local_sidecars.SidecarRuntimeManager()
        bs_mem = bridge_server.memory_optimizer
        preload_gate = threading.Event()
        preload_started = threading.Event()

        def _blocked_worker(model_name: str, runtime: str, gguf_path):
            preload_started.set()
            preload_gate.wait(timeout=3.0)

        try:
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
                ),
                patch.object(
                    bridge_server,
                    "_preload_local_model_worker",
                    side_effect=_blocked_worker,
                ),
                patch.object(bs_mem, "prepare_memory_for_engine", return_value=None),
                patch.object(
                    bs_mem,
                    "eject_resident_model",
                    side_effect=lambda **kwargs: {
                        "evicted_models": (
                            [kwargs["model"]]
                            if kwargs.get("engine") == "ollama" and kwargs.get("model")
                            else (
                                ["qwen2.5-coder:14b"] if kwargs.get("eject_all") else []
                            )
                        ),
                        "stopped_llama": bool(
                            kwargs.get("eject_all")
                            or kwargs.get("engine") == "llama.cpp"
                        ),
                        "status": {
                            "vram_used_mb": 0,
                            "vram_total_mb": 8192,
                            "resident_models": [],
                        },
                    },
                ) as mock_eject,
            ):
                # Start an Ollama preload so we can verify per-engine isolation of loading_model
                st_sw, body_sw = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "qwen2.5-coder:14b", "preload": True},
                )
                self.assertEqual(st_sw, 200)
                self.assertEqual(body_sw["loading_model"], "qwen2.5-coder:14b")
                self.assertTrue(preload_started.wait(timeout=2.0))

                # 1. Negative controls (#112): bad engine, missing Ollama model, control chars -> 400
                for bad_payload in (
                    {"engine": "shell", "model": "qwen2.5-coder:14b"},
                    {"engine": "ollama", "model": ""},
                    {"engine": "ollama", "model": "qwen\x00evil"},
                ):
                    st_bad, body_bad = _req("POST", "/api/models/eject", bad_payload)
                    self.assertEqual(st_bad, 400)
                    self.assertFalse(body_bad["success"])
                mock_eject.assert_not_called()
                self.assertEqual(
                    bridge_server._get_loading_model(), "qwen2.5-coder:14b"
                )

                # 2. Targeted llama.cpp eject (named or engine-only) does NOT clear Ollama loading_model
                st_lc1, body_lc1 = _req(
                    "POST",
                    "/api/models/eject",
                    {"engine": "llama.cpp", "model": "llama.cpp (Bonsai 2.5)"},
                )
                self.assertEqual(st_lc1, 200)
                self.assertTrue(body_lc1["success"])
                self.assertTrue(body_lc1["stopped_llama"])
                self.assertEqual(body_lc1["evicted_models"], [])
                self.assertEqual(
                    body_lc1["status"]["loading_model"], "qwen2.5-coder:14b"
                )
                self.assertEqual(mock_eject.call_args.kwargs["engine"], "llama.cpp")
                self.assertFalse(mock_eject.call_args.kwargs["eject_all"])

                st_lc2, body_lc2 = _req(
                    "POST",
                    "/api/models/eject",
                    {"engine": "llama.cpp", "model": ""},
                )
                self.assertEqual(st_lc2, 200)
                self.assertTrue(body_lc2["stopped_llama"])
                self.assertEqual(
                    body_lc2["status"]["loading_model"], "qwen2.5-coder:14b"
                )

                # 3. Targeted Ollama eject for a DIFFERENT model preserves loading_model
                st_ol_other, body_ol_other = _req(
                    "POST",
                    "/api/models/eject",
                    {"engine": "ollama", "model": "llama3.2:3b"},
                )
                self.assertEqual(st_ol_other, 200)
                self.assertEqual(body_ol_other["evicted_models"], ["llama3.2:3b"])
                self.assertFalse(body_ol_other["stopped_llama"])
                self.assertEqual(
                    body_ol_other["status"]["loading_model"], "qwen2.5-coder:14b"
                )

                # 4. Targeted Ollama eject for the MATCHING model clears loading_model
                st_ol_match, body_ol_match = _req(
                    "POST",
                    "/api/models/eject",
                    {"engine": "ollama", "model": "qwen2.5-coder:14b"},
                )
                self.assertEqual(st_ol_match, 200)
                self.assertEqual(body_ol_match["evicted_models"], ["qwen2.5-coder:14b"])
                self.assertFalse(body_ol_match["stopped_llama"])
                self.assertIsNone(body_ol_match["status"]["loading_model"])
                self.assertIsNone(bridge_server._get_loading_model())

                # 5. Targeted llama.cpp engine-only eject clears a llama.cpp loading_model
                preload_gate.set()
                time.sleep(0.05)
                preload_gate.clear()
                preload_started.clear()
                st_sw2, body_sw2 = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "ternary-bonsai-2.5", "preload": True},
                )
                self.assertEqual(st_sw2, 200)
                self.assertEqual(body_sw2["loading_model"], "ternary-bonsai-2.5")
                self.assertTrue(preload_started.wait(timeout=2.0))

                st_lc_clear, body_lc_clear = _req(
                    "POST",
                    "/api/models/eject",
                    {"engine": "llama.cpp", "model": ""},
                )
                self.assertEqual(st_lc_clear, 200)
                self.assertTrue(body_lc_clear["stopped_llama"])
                self.assertIsNone(body_lc_clear["status"]["loading_model"])

                # 6. eject_all=True routes eject_all=True and clears any active loading_model
                preload_gate.set()
                time.sleep(0.05)
                preload_gate.clear()
                preload_started.clear()
                _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "qwen2.5-coder:14b", "preload": True},
                )
                self.assertTrue(preload_started.wait(timeout=2.0))

                st_all, body_all = _req(
                    "POST", "/api/models/eject", {"eject_all": True}
                )
                self.assertEqual(st_all, 200)
                self.assertTrue(body_all["success"])
                self.assertTrue(body_all["stopped_llama"])
                self.assertEqual(body_all["evicted_models"], ["qwen2.5-coder:14b"])
                self.assertIsNone(body_all["status"]["loading_model"])
                self.assertTrue(mock_eject.call_args.kwargs["eject_all"])
        finally:
            preload_gate.set()
            bridge_server._clear_loading_model()
            bridge_server._clear_preload_error()
            server.shutdown()
            server.server_close()

    def test_preload_failure_records_sanitized_error_publishes_sse_and_clears_on_retry_or_eject(
        self,
    ) -> None:
        """Failed preloads record sanitized preload_error, emit immediate memory SSE events,
        expose preload_error in HTTP & SSE payloads, and clear on retry or eject.
        """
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

        fake_mgr = local_sidecars.SidecarRuntimeManager()
        bs_mem = bridge_server.memory_optimizer
        published_events: list[tuple[str, dict]] = []
        fail_done = threading.Event()
        real_publish = bridge_server._bridge_event_bus.publish

        def _capture_publish(ev_type: str, payload: dict, **kwargs):
            published_events.append((ev_type, dict(payload)))
            if ev_type == "memory" and payload.get("preload_error"):
                fail_done.set()
            return real_publish(ev_type, payload, **kwargs)

        mem_stub = {
            "total_ram_mb": 32768.0,
            "avail_ram_mb": 14540.0,
            "vram_mb": 8192.0,
            "vram_total_mb": 8192.0,
            "vram_used_mb": 1843.0,
            "vram_free_mb": 6349.0,
            "llama_running": False,
            "ollama_loaded_models": [],
            "ollama_models_detail": [],
            "resident_models": [],
            "active_engines": [],
        }

        try:
            bridge_server._clear_loading_model()
            bridge_server._clear_preload_error()

            # Negative control: traceback details are stripped by sanitizer
            tb_msg = (
                "Traceback (most recent call last):\n"
                '  File "/internal/bridge.py", line 42, in run\n'
                "RuntimeError: Out of memory allocating KV cache"
            )
            sanitized = bridge_server._sanitize_preload_error_message(
                tb_msg, runtime="ollama"
            )
            self.assertNotIn("Traceback", sanitized)
            self.assertNotIn("/internal/bridge.py", sanitized)
            self.assertIn("VRAM", sanitized)

            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
                ),
                patch.object(
                    bridge_server.net_guard,
                    "guarded_urlopen",
                    side_effect=OSError("[Errno 111] Connection refused"),
                ),
                patch.object(bs_mem, "prepare_memory_for_engine", return_value=None),
                patch.object(
                    bs_mem,
                    "get_memory_optimizer_status",
                    side_effect=lambda **kwargs: dict(mem_stub),
                ),
                patch.object(
                    bridge_server._bridge_event_bus,
                    "publish",
                    side_effect=_capture_publish,
                ),
            ):
                st, body = _req(
                    "POST",
                    "/api/models/switch",
                    {"model": "qwen2.5:latest", "preload": True},
                )
                self.assertEqual(st, 200)
                self.assertTrue(body["preloading"])
                self.assertTrue(
                    fail_done.wait(timeout=3.0),
                    "Expected immediate SSE memory event with preload_error on failure",
                )

                # Verify both start (loading_model set) and failure (preload_error set) events were published
                mem_events = [p for et, p in published_events if et == "memory"]
                self.assertTrue(
                    any(
                        ev.get("loading_model") == "qwen2.5:latest" for ev in mem_events
                    )
                )
                err_events = [ev for ev in mem_events if ev.get("preload_error")]
                self.assertGreaterEqual(len(err_events), 1)
                err_obj = err_events[-1]["preload_error"]
                self.assertEqual(err_obj["model"], "qwen2.5:latest")
                self.assertEqual(err_obj["runtime"], "ollama")
                self.assertIn("unreachable", err_obj["message"].lower())
                self.assertIsInstance(err_obj["timestamp"], float)

                # Verify HTTP /api/system/memory_status and SSE payload helper match
                st_http, http_mem = _req("GET", "/api/system/memory_status")
                self.assertEqual(st_http, 200)
                self.assertIsNone(http_mem["loading_model"])
                self.assertEqual(http_mem["preload_error"]["model"], "qwen2.5:latest")

                sse_payload = bridge_server._build_memory_status_payload_dict(
                    include_apps=False
                )
                self.assertEqual(
                    sse_payload["preload_error"], http_mem["preload_error"]
                )
                self.assertEqual(
                    sse_payload["loading_model"], http_mem["loading_model"]
                )

                # Verify eject clears preload_error
                with patch.object(
                    bs_mem,
                    "eject_resident_model",
                    return_value={
                        "evicted_models": [],
                        "stopped_llama": False,
                        "evicted_count": 0,
                        "nothing_evicted": True,
                        "status": dict(mem_stub),
                    },
                ):
                    st_ej, ej_body = _req(
                        "POST",
                        "/api/models/eject",
                        {"engine": "ollama", "model": "qwen2.5"},
                    )
                    self.assertEqual(st_ej, 200)
                    self.assertIsNone(ej_body["status"]["preload_error"])
                    self.assertIsNone(bridge_server._get_preload_error())
        finally:
            bridge_server._clear_loading_model()
            bridge_server._clear_preload_error()
            server.shutdown()
            server.server_close()

    def test_sse_memory_event_key_tracks_vram_used_buckets_loading_model_and_preload_error(
        self,
    ) -> None:
        """SSE m_key changes when vram_used_mb shifts by >= 64 MB, loading_model changes,
        or preload_error timestamp changes, while staying bounded against small GPU jitter.
        """
        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        base = {
            "avail_ram_mb": 14500.0,
            "vram_mb": 8192.0,
            "vram_total_mb": 8192.0,
            "vram_used_mb": 1024.0,
            "active_engines": ["Ollama (qwen2.5:latest)"],
            "loading_model": None,
            "preload_error": None,
        }
        k_base = bridge_server._compute_memory_event_key(base)

        # Minor 8 MB GPU jitter stays in the same 64 MB bucket
        k_jitter = bridge_server._compute_memory_event_key(
            {**base, "vram_used_mb": 1032.0}
        )
        self.assertEqual(k_base, k_jitter)

        # >= 64 MB VRAM shift changes m_key even though avail_ram_mb and active_engines are constant
        k_vram_shift = bridge_server._compute_memory_event_key(
            {**base, "vram_used_mb": 1088.0}
        )
        self.assertNotEqual(k_base, k_vram_shift)

        # loading_model transition changes m_key
        k_loading = bridge_server._compute_memory_event_key(
            {**base, "loading_model": "qwen2.5:latest"}
        )
        self.assertNotEqual(k_base, k_loading)

        # preload_error timestamp transition changes m_key
        k_err = bridge_server._compute_memory_event_key(
            {
                **base,
                "preload_error": {
                    "model": "qwen2.5:latest",
                    "runtime": "ollama",
                    "message": "Ollama runtime unreachable on localhost.",
                    "timestamp": 1700000000.123,
                },
            }
        )
        self.assertNotEqual(k_base, k_err)

    def test_runtime_stream_broadcaster_includes_preload_error_eject_and_stays_nonblocking(
        self,
    ) -> None:
        """Negative control (T125): /api/system/runtime_stream uses the shared
        RuntimeTelemetryBroadcaster (O(1) snapshots, nonblocking across clients)
        to surface preload_error and post-eject state, and /api/events keeps
        allow_blocking_ollama_probe=False so SSE clients never block on Ollama probes.
        """
        import http.client
        import socket
        from http.server import ThreadingHTTPServer
        from unittest.mock import MagicMock

        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        bridge_server._clear_loading_model()
        bridge_server._clear_preload_error()
        bridge_server._runtime_lifecycle_mgr.mark_idle(message="Ready")
        fresh_broadcaster = bridge_server.RuntimeTelemetryBroadcaster()

        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        fake_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 9600.0,
            "memory_load_pct": 41.0,
            "page_avail_mb": 12000.0,
        }
        fake_vram = {
            "vram_total_mb": 8192,
            "vram_used_mb": 1024,
            "vram_free_mb": 7168,
            "vram_used_pct": 12.5,
        }
        fake_sidecar = MagicMock()
        fake_sidecar.is_llama_server_running.return_value = False
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None

        mo = bridge_server.memory_optimizer
        ls = mo.local_sidecars
        orig_get_snapshot = bridge_server._runtime_lifecycle_mgr.get_snapshot
        snap_calls = {"n": 0}
        snap_lock = threading.Lock()

        def _counting_get_snapshot(*args, **kwargs):
            with snap_lock:
                snap_calls["n"] += 1
            return orig_get_snapshot(*args, **kwargs)

        def _read_sse_event(resp):
            ev_name = None
            data_lines = []
            while True:
                line = resp.readline().decode("utf-8")
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    if data_lines:
                        return ev_name, json.loads("\n".join(data_lines))
                    continue
                if stripped.startswith(":"):
                    continue
                if stripped.startswith("event:"):
                    ev_name = stripped[6:].strip()
                elif stripped.startswith("data:"):
                    data_lines.append(stripped[5:].strip())
            return ev_name, None

        def _close_conn(conn, resp):
            raw_sock = conn.sock
            if raw_sock is None and resp is not None:
                raw_sock = getattr(getattr(resp.fp, "raw", None), "_sock", None)
            if raw_sock is not None:
                try:
                    raw_sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            if resp is not None:
                resp.close()
            conn.close()

        conns = []
        try:
            with (
                patch.object(
                    bridge_server,
                    "_runtime_telemetry_broadcaster",
                    fresh_broadcaster,
                ),
                patch.object(mo, "get_host_ram_stats", return_value=fake_ram),
                patch.object(ls, "detect_nvidia_vram_metrics", return_value=fake_vram),
                patch.object(
                    bridge_server,
                    "_get_active_sidecar_manager",
                    return_value=fake_sidecar,
                ),
                patch.object(mo, "list_loaded_ollama_models_detailed", return_value=[]),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "get_snapshot",
                    side_effect=_counting_get_snapshot,
                ),
            ):
                # Open two simultaneous runtime_stream clients; client 1 stops reading
                # after the initial frame to verify it never blocks client 2.
                for _ in range(2):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                    conn.request(
                        "GET",
                        "/api/system/runtime_stream",
                        headers={
                            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                            "Accept": "text/event-stream",
                        },
                    )
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    conns.append((conn, resp))

                for _, resp in conns:
                    ev, snap = _read_sse_event(resp)
                    self.assertEqual(ev, "telemetry")
                    self.assertEqual(snap["state"], "IDLE")
                    self.assertIsNone(snap["preload_error"])

                # Both clients share a single O(1) initial broadcaster snapshot
                with snap_lock:
                    self.assertEqual(snap_calls["n"], 1)

                # Record a preload failure; active client 2 receives it promptly even
                # though client 1 is not draining its socket.
                bridge_server._record_preload_error(
                    "qwen2.5:latest",
                    "ollama",
                    "Ollama runtime unreachable on localhost.",
                )
                ev_err, snap_err = _read_sse_event(conns[1][1])
                self.assertEqual(ev_err, "telemetry")
                self.assertIsNotNone(snap_err["preload_error"])
                self.assertEqual(snap_err["preload_error"]["model"], "qwen2.5:latest")
                self.assertEqual(snap_err["preload_error"]["runtime"], "ollama")
                self.assertIn(
                    "unreachable", snap_err["preload_error"]["message"].lower()
                )

                # Triggering /api/models/eject clears preload_error and streams IDLE status
                with patch.object(
                    mo,
                    "eject_resident_model",
                    return_value={
                        "evicted_models": ["qwen2.5:latest"],
                        "stopped_llama": False,
                        "evicted_count": 1,
                        "nothing_evicted": False,
                        "status": {"vram_used_mb": 0, "resident_models": []},
                    },
                ):
                    ej_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                    ej_body = json.dumps(
                        {"engine": "ollama", "model": "qwen2.5"}
                    ).encode("utf-8")
                    ej_conn.request(
                        "POST",
                        "/api/models/eject",
                        body=ej_body,
                        headers={
                            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                            "Content-Type": "application/json",
                            "Content-Length": str(len(ej_body)),
                        },
                    )
                    ej_resp = ej_conn.getresponse()
                    self.assertEqual(ej_resp.status, 200)
                    ej_resp.read()
                    ej_conn.close()

                # Drain until the post-eject IDLE frame with cleared preload_error arrives
                cleared_snap = None
                for _ in range(4):
                    ev_ej, snap_ej = _read_sse_event(conns[1][1])
                    if (
                        ev_ej == "telemetry"
                        and snap_ej.get("preload_error") is None
                        and snap_ej.get("state") == "IDLE"
                    ):
                        cleared_snap = snap_ej
                        break
                self.assertIsNotNone(
                    cleared_snap,
                    "Expected broadcaster telemetry frame with cleared preload_error and IDLE state after eject",
                )

                # Verify /api/events/stream keeps allow_blocking_ollama_probe=False (nonblocking)
                probe_flags = []
                orig_status_payload = (
                    bridge_server.PAIBridgeHandler._build_status_payload
                )

                def _spy_status_payload(handler_self, allow_blocking_ollama_probe=True):
                    probe_flags.append(allow_blocking_ollama_probe)
                    return {"ok": True, "ollama_running": False}

                with patch.object(
                    bridge_server.PAIBridgeHandler,
                    "_build_status_payload",
                    new=_spy_status_payload,
                ):
                    ev_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                    ev_conn.request(
                        "GET",
                        "/api/events/stream?mode=foreground",
                        headers={
                            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                            "Accept": "text/event-stream",
                        },
                    )
                    ev_resp = ev_conn.getresponse()
                    self.assertEqual(ev_resp.status, 200)
                    ev_name, ev_snap = _read_sse_event(ev_resp)
                    _close_conn(ev_conn, ev_resp)
                    self.assertEqual(ev_name, "snapshot")
                    self.assertIsInstance(ev_snap, dict)
                    self.assertTrue(
                        probe_flags and all(flag is False for flag in probe_flags),
                        f"Expected allow_blocking_ollama_probe=False on /api/events, got {probe_flags}",
                    )
                    _ = orig_status_payload
        finally:
            for conn, resp in conns:
                _close_conn(conn, resp)
            fresh_broadcaster.shutdown(wait_timeout=1.0)
            bridge_server._clear_loading_model()
            bridge_server._clear_preload_error()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
