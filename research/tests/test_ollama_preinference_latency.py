"""Regression tests for local Ollama pre-inference latency optimizations.

Verifies that warm steady-state local Ollama calls execute:
  - 0 time.sleep() calls
  - 0 gc.collect() calls
  - 0 _detect_nvidia_vram_mb() calls
  - 1 Ollama pre-inference HTTP probe (GET /api/ps, no trailing GET /api/version)
  - concurrent sidecar + Ollama probing in prepare_memory_for_engine
  - bounded parallel eviction across multiple unrelated Ollama models
  - single-probe warm desktop chat via _execute_chat_pipeline_sync
  - preserved cold-start recovery, conditional GC, and full optimize_memory telemetry
"""

from __future__ import annotations

import gc
import http.server
import json
import os
import socketserver
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from research.tests import _bootstrap  # noqa: E402, F401

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

from desktop import bridge_server  # noqa: E402
from research import (  # noqa: E402
    hardware_deep_probe,
    hardware_telemetry,
    local_sidecars,
    memory_optimizer,
    model_resource_manager,
    service_manager,
)


class _ReusableThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_mock_ollama_server(loaded_models: list[str]):
    """Starts a lightweight loopback mock Ollama server recording every request."""
    requests_seen: list[tuple[str, str]] = []
    lock = threading.Lock()
    state = {"loaded": list(loaded_models)}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            with lock:
                requests_seen.append(("GET", self.path))
            if self.path == "/api/ps":
                with lock:
                    models = [{"name": m, "model": m} for m in state["loaded"]]
                body = json.dumps({"models": models}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path in ("/api/version", "/api/tags"):
                body = json.dumps({"version": "0.6.0", "models": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            with lock:
                requests_seen.append(("POST", self.path))
            if self.path == "/api/generate" and payload.get("keep_alive") == 0:
                m = payload.get("model")
                with lock:
                    state["loaded"] = [x for x in state["loaded"] if x != m]
                body = json.dumps({"done": True}).encode("utf-8")
            elif self.path == "/api/generate":
                body = json.dumps({"response": "ok", "done": True}).encode("utf-8")
            elif self.path == "/api/chat":
                body = json.dumps(
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "done": True,
                        "prompt_eval_count": 4,
                        "eval_count": 2,
                    }
                ).encode("utf-8")
            elif self.path == "/api/embed":
                body = json.dumps(
                    {"embeddings": [[0.1, 0.2]], "prompt_eval_count": 3}
                ).encode("utf-8")
            else:
                body = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = _ReusableThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, requests_seen, lock


class _FakeSidecarMgr:
    _llama_proc = None

    def __init__(self, running: bool = False) -> None:
        self._running = running
        self.probe_calls = 0

    def is_llama_server_running(self, timeout: float = 0.4) -> bool:
        self.probe_calls += 1
        return self._running

    def stop_llama_server(self) -> None:
        self._running = False

    def list_installed_gguf_models(self) -> list[dict]:
        return []


def _make_plenty_deep_snap(vram_free_mb: float | None = 0.0) -> dict:
    gpus = (
        [{"name": "CPU/NoVRAM", "vram_free_mb": vram_free_mb, "vram_total_mb": 0.0}]
        if vram_free_mb is not None
        else []
    )
    return {
        "cpu": {"physical_cores": 8, "logical_cores": 16},
        "memory": {
            "avail_phys_mb": 16384.0,
            "commit_total_mb": 4000.0,
            "commit_limit_mb": 32000.0,
        },
        "gpu": {"gpus": gpus},
        "budget": {"compute_tier": "HIGH"},
    }


class TestOllamaPreinferenceLatency(unittest.TestCase):
    def test_warm_steady_state_zero_sleep_zero_gc_zero_vram_and_single_ollama_probe(
        self,
    ) -> None:
        srv, reqs, lock = _start_mock_ollama_server(["qwen3:8b"])
        port = srv.server_address[1]
        endpoint = f"http://127.0.0.1:{port}"
        orig_urlopen = bridge_server.urllib.request.urlopen

        def _redirect_urlopen(req, *args, **kwargs):
            if isinstance(req, str):
                req = req.replace("127.0.0.1:11434", f"127.0.0.1:{port}")
            elif hasattr(req, "full_url") and "127.0.0.1:11434" in req.full_url:
                req.full_url = req.full_url.replace(
                    "127.0.0.1:11434", f"127.0.0.1:{port}"
                )
            return orig_urlopen(req, *args, **kwargs)

        try:
            for entry_name in ("query", "chat", "embeddings"):
                with self.subTest(entry=entry_name):
                    with lock:
                        reqs.clear()
                    mgr = _FakeSidecarMgr(running=False)
                    real_sleep = time.sleep
                    preexisting_tids = {
                        t.ident
                        for t in threading.enumerate()
                        if t.ident is not None and t.ident != threading.get_ident()
                    }
                    sleep_calls: list[float] = []
                    sleep_lock = threading.Lock()

                    def _isolated_sleep(
                        seconds: float,
                        _preexisting_tids=preexisting_tids,
                        _real_sleep=real_sleep,
                        _sleep_lock=sleep_lock,
                        _sleep_calls=sleep_calls,
                    ) -> None:
                        if threading.get_ident() in _preexisting_tids:
                            _real_sleep(seconds)
                            return
                        with _sleep_lock:
                            _sleep_calls.append(seconds)

                    with (
                        patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
                        patch.object(
                            service_manager, "OLLAMA_LOOPBACK_ENDPOINT", endpoint
                        ),
                        patch.object(
                            memory_optimizer, "OLLAMA_LOOPBACK_ENDPOINT", endpoint
                        ),
                        patch.object(
                            bridge_server, "OLLAMA_LOOPBACK_ENDPOINT", endpoint
                        ),
                        patch.object(
                            bridge_server,
                            "_get_active_sidecar_manager",
                            return_value=mgr,
                        ),
                        patch.object(
                            bridge_server.urllib.request,
                            "urlopen",
                            side_effect=_redirect_urlopen,
                        ),
                        patch.object(
                            memory_optimizer,
                            "get_host_ram_stats",
                            return_value={
                                "total_ram_mb": 32768.0,
                                "avail_ram_mb": 16384.0,
                                "memory_load_pct": 50.0,
                                "page_avail_mb": 8192.0,
                            },
                        ),
                        patch.object(
                            hardware_deep_probe,
                            "get_deep_hardware_snapshot",
                            return_value=_make_plenty_deep_snap(0.0),
                        ) as mock_deep,
                        patch.object(
                            bridge_server,
                            "ensure_ollama_server",
                            wraps=bridge_server.ensure_ollama_server,
                        ) as mock_ensure,
                        patch.object(time, "sleep", side_effect=_isolated_sleep),
                        patch.object(gc, "collect") as mock_gc,
                        patch.object(
                            local_sidecars, "_detect_nvidia_vram_mb", return_value=None
                        ) as mock_vram,
                    ):
                        if entry_name == "query":
                            ok, res = bridge_server._execute_local_ollama_query(
                                "qwen3:8b", "hello", timeout=5.0
                            )
                            self.assertTrue(ok)
                            self.assertEqual(res, "ok")
                        elif entry_name == "chat":
                            msgs = [{"role": "user", "content": "hello"}]
                            ok, res = bridge_server._execute_local_ollama_chat(
                                "qwen3:8b",
                                msgs,
                                msgs,
                                timeout=5.0,
                            )
                            self.assertTrue(ok)
                            self.assertEqual(res["content"], "ok")
                        else:
                            ok, res = bridge_server._execute_local_ollama_embeddings(
                                "qwen3:8b", ["hello"], timeout=5.0
                            )
                            self.assertTrue(ok)
                            self.assertEqual(res["embeddings"], [[0.1, 0.2]])

                        with sleep_lock:
                            self.assertEqual(
                                sleep_calls,
                                [],
                                f"Expected zero time.sleep calls, got: {sleep_calls!r}",
                            )
                        mock_gc.assert_not_called()
                        mock_vram.assert_not_called()
                        mock_ensure.assert_not_called()
                        mock_deep.assert_called_once_with(cpu_sample_ms=0)
                        self.assertEqual(mgr.probe_calls, 1)

                        with lock:
                            get_paths = [p for m, p in reqs if m == "GET"]
                        self.assertEqual(get_paths, ["/api/ps"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_desktop_chat_pipeline_probes_ollama_at_most_once_in_warm_steady_state(
        self,
    ) -> None:
        srv, reqs, lock = _start_mock_ollama_server(["qwen3:8b"])
        port = srv.server_address[1]
        endpoint = f"http://127.0.0.1:{port}"
        orig_urlopen = bridge_server.urllib.request.urlopen

        def _redirect_urlopen(req, *args, **kwargs):
            if isinstance(req, str):
                req = req.replace("127.0.0.1:11434", f"127.0.0.1:{port}")
            elif hasattr(req, "full_url") and "127.0.0.1:11434" in req.full_url:
                req.full_url = req.full_url.replace(
                    "127.0.0.1:11434", f"127.0.0.1:{port}"
                )
            return orig_urlopen(req, *args, **kwargs)

        mgr = _FakeSidecarMgr(running=False)
        handler = object.__new__(bridge_server.PAIBridgeHandler)
        try:
            with (
                patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
                patch.object(service_manager, "OLLAMA_LOOPBACK_ENDPOINT", endpoint),
                patch.object(memory_optimizer, "OLLAMA_LOOPBACK_ENDPOINT", endpoint),
                patch.object(bridge_server, "OLLAMA_LOOPBACK_ENDPOINT", endpoint),
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=mgr
                ),
                patch.object(
                    bridge_server,
                    "get_all_installed_local_models",
                    return_value=([{"name": "qwen3:8b"}], True),
                ),
                patch.object(
                    bridge_server.urllib.request,
                    "urlopen",
                    side_effect=_redirect_urlopen,
                ),
                patch.object(
                    memory_optimizer,
                    "get_host_ram_stats",
                    return_value={
                        "total_ram_mb": 32768.0,
                        "avail_ram_mb": 16384.0,
                        "memory_load_pct": 50.0,
                        "page_avail_mb": 8192.0,
                    },
                ),
                patch.object(
                    hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    return_value=_make_plenty_deep_snap(0.0),
                ),
                patch.object(
                    bridge_server,
                    "ensure_ollama_server",
                    wraps=bridge_server.ensure_ollama_server,
                ) as mock_ensure,
                patch.object(gc, "collect") as mock_gc,
                patch.object(
                    local_sidecars, "_detect_nvidia_vram_mb", return_value=None
                ) as mock_vram,
            ):
                res = handler._execute_chat_pipeline_sync(
                    {
                        "prompt": "hello",
                        "model": "qwen3:8b",
                        "history": [],
                        "use_web": False,
                        "mode": "chat",
                    }
                )
                self.assertTrue(res.get("success"), f"Unexpected failure: {res}")
                mock_ensure.assert_not_called()
                mock_gc.assert_not_called()
                mock_vram.assert_not_called()

                with lock:
                    get_paths = [p for m, p in reqs if m == "GET"]
                self.assertEqual(get_paths, ["/api/ps"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cold_start_invokes_ensure_ollama_server_and_fails_cleanly_when_offline(
        self,
    ) -> None:
        mgr = _FakeSidecarMgr(running=False)
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=mgr
            ),
            patch.object(
                memory_optimizer,
                "fetch_ollama_ps",
                side_effect=OSError("connection refused"),
            ),
            patch.object(
                memory_optimizer,
                "get_host_ram_stats",
                return_value={
                    "total_ram_mb": 32768.0,
                    "avail_ram_mb": 16384.0,
                    "memory_load_pct": 50.0,
                    "page_avail_mb": 8192.0,
                },
            ),
            patch.object(
                hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=_make_plenty_deep_snap(0.0),
            ),
            patch.object(
                bridge_server, "ensure_ollama_server", return_value=False
            ) as mock_ensure,
            patch.object(bridge_server.urllib.request, "urlopen") as mock_urlopen,
        ):
            ok, msg = bridge_server._execute_local_ollama_query(
                "qwen3:8b", "hello", timeout=5.0
            )
            self.assertFalse(ok)
            self.assertIn("not running on 127.0.0.1:11434", msg)
            mock_ensure.assert_called_once_with(timeout=8.0)
            mock_urlopen.assert_not_called()

    def test_evict_ollama_loaded_models_runs_in_parallel_bounded_pool(self) -> None:
        barrier = threading.Barrier(3, timeout=3.0)
        seen_threads: set[int] = set()
        lock = threading.Lock()

        def _fake_evict(model_name, **_kwargs):
            with lock:
                seen_threads.add(threading.get_ident())
            # All 3 evictions must arrive concurrently; sequential loop would time out.
            barrier.wait()
            return True

        with (
            patch.object(
                memory_optimizer,
                "fetch_ollama_ps",
                return_value={
                    "models": [
                        {"name": "m1:7b"},
                        {"name": "target:8b"},
                        {"name": "m2:7b"},
                        {"name": "m3:7b"},
                    ]
                },
            ),
            patch.object(
                memory_optimizer, "evict_ollama_model", side_effect=_fake_evict
            ),
        ):
            evicted = memory_optimizer.evict_ollama_loaded_models(
                except_model="target:8b"
            )
            self.assertEqual(evicted, ["m1:7b", "m2:7b", "m3:7b"])
            self.assertEqual(len(seen_threads), 3)

    def test_prepare_memory_for_engine_parallel_probes_conditional_gc_and_telemetry(
        self,
    ) -> None:
        # 1. Sidecar health check and Ollama /api/ps run concurrently
        probe_barrier = threading.Barrier(2, timeout=3.0)
        mgr = _FakeSidecarMgr(running=False)

        def _concurrent_llama(timeout: float = 0.4) -> bool:
            probe_barrier.wait()
            return False

        def _concurrent_ps(*_args, **_kwargs):
            probe_barrier.wait()
            return {"models": [{"name": "qwen3:8b"}]}

        mgr.is_llama_server_running = _concurrent_llama  # type: ignore[method-assign]
        with (
            patch.object(
                memory_optimizer, "fetch_ollama_ps", side_effect=_concurrent_ps
            ),
            patch.object(
                memory_optimizer,
                "get_host_ram_stats",
                return_value={
                    "total_ram_mb": 32768.0,
                    "avail_ram_mb": 16384.0,
                    "memory_load_pct": 50.0,
                    "page_avail_mb": 8192.0,
                },
            ) as mock_ram,
            patch.object(
                local_sidecars, "_detect_nvidia_vram_mb", return_value=8192
            ) as mock_vram,
            patch.object(gc, "collect") as mock_gc,
        ):
            res_fast = memory_optimizer.prepare_memory_for_engine(
                "ollama",
                sidecar_mgr=mgr,
                target_model="qwen3:8b",
                include_post_telemetry=False,
            )
            self.assertTrue(res_fast["ollama_online"])
            self.assertEqual(mock_ram.call_count, 1)
            mock_vram.assert_not_called()
            mock_gc.assert_not_called()

        # 2. Default include_post_telemetry=True returns full telemetry and runs GC for manual
        mgr2 = _FakeSidecarMgr(running=False)
        with (
            patch.object(
                memory_optimizer,
                "fetch_ollama_ps",
                return_value={"models": []},
            ),
            patch.object(
                memory_optimizer,
                "get_host_ram_stats",
                side_effect=[
                    {
                        "total_ram_mb": 32768.0,
                        "avail_ram_mb": 8000.0,
                        "memory_load_pct": 75.6,
                        "page_avail_mb": 4096.0,
                    },
                    {
                        "total_ram_mb": 32768.0,
                        "avail_ram_mb": 8512.0,
                        "memory_load_pct": 74.0,
                        "page_avail_mb": 4096.0,
                    },
                ],
            ) as mock_ram2,
            patch.object(
                local_sidecars, "_detect_nvidia_vram_stats", return_value=None
            ),
            patch.object(
                local_sidecars, "_detect_nvidia_vram_mb", return_value=8192
            ) as mock_vram2,
            patch.object(gc, "collect") as mock_gc2,
        ):
            res_full = memory_optimizer.prepare_memory_for_engine(
                "manual", sidecar_mgr=mgr2
            )
            self.assertEqual(mock_ram2.call_count, 2)
            mock_vram2.assert_called_once()
            mock_gc2.assert_called_once()
            self.assertEqual(res_full["avail_ram_before_mb"], 8000.0)
            self.assertEqual(res_full["avail_ram_mb"], 8512.0)
            self.assertEqual(res_full["freed_mb"], 512.0)
            self.assertEqual(res_full["vram_mb"], 8192)
            self.assertTrue(res_full["ollama_online"])

        # 3. Low RAM (< 1500 MB) still triggers GC even without eviction
        mgr3 = _FakeSidecarMgr(running=False)
        with (
            patch.object(
                memory_optimizer,
                "fetch_ollama_ps",
                return_value={"models": [{"name": "qwen3:8b"}]},
            ),
            patch.object(
                memory_optimizer,
                "get_host_ram_stats",
                return_value={
                    "total_ram_mb": 16384.0,
                    "avail_ram_mb": 1200.0,
                    "memory_load_pct": 92.7,
                    "page_avail_mb": 1024.0,
                },
            ),
            patch.object(gc, "collect") as mock_gc3,
        ):
            res_low = memory_optimizer.prepare_memory_for_engine(
                "ollama",
                sidecar_mgr=mgr3,
                target_model="qwen3:8b",
                include_post_telemetry=False,
            )
            mock_gc3.assert_called_once()
            self.assertIn("Free system RAM is low", res_low["advisory"])

    def test_check_runtime_admission_zero_sleep_single_snapshot_and_zero_vram_no_reprobe(
        self,
    ) -> None:
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                hardware_telemetry,
                "HardwareTelemetry",
                side_effect=AssertionError("Should not construct second telemetry"),
            ),
            patch.object(
                hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=_make_plenty_deep_snap(0.0),
            ) as mock_deep,
            patch.object(
                local_sidecars, "_detect_nvidia_vram_mb", return_value=8192
            ) as mock_vram,
        ):
            adm = local_sidecars.check_runtime_admission("qwen3:8b", size_gb=4.7)
            self.assertTrue(adm["allowed"])
            self.assertEqual(adm["tier"], "HIGH")
            self.assertEqual(adm["vram_mb"], 0.0)
            mock_deep.assert_called_once_with(cpu_sample_ms=0)
            mock_vram.assert_not_called()

        # Fallback only runs when solved["vram_free_mb"] is None
        fake_solved = {
            "allowed": True,
            "fit_mode": "CPU_RAM_ONLY",
            "n_gpu_layers": 0,
            "recommended_ctx_size": 4096,
            "kv_dtype": "q8_0",
            "kv_cache_gb": 0.5,
            "kv_on_gpu": False,
            "cache_ram_mb": 512.0,
            "fit_target_mb": 4800.0,
            "n_threads": 8,
            "effective_ram_mb": 16384.0,
            "vram_free_mb": None,
            "advisory": "ok",
        }
        with (
            patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
            patch.object(
                hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=_make_plenty_deep_snap(None),
            ),
            patch.object(
                model_resource_manager,
                "solve_optimal_runtime_profile",
                return_value=fake_solved,
            ),
            patch.object(
                local_sidecars, "_detect_nvidia_vram_mb", return_value=4096
            ) as mock_vram_none,
        ):
            adm_none = local_sidecars.check_runtime_admission("qwen3:8b", size_gb=4.7)
            self.assertEqual(adm_none["vram_mb"], 4096)
            mock_vram_none.assert_called_once()

    def test_rag_chat_embedding_coresidency_zero_evictions_and_zero_sleep(self) -> None:
        """3 consecutive RAG chat turns with qwen3:8b + nomic-embed-text trigger 0 evictions and 0 sleeps."""
        srv, reqs, lock = _start_mock_ollama_server(["qwen3:8b", "nomic-embed-text"])
        port = srv.server_address[1]
        endpoint = f"http://127.0.0.1:{port}"
        orig_urlopen = bridge_server.urllib.request.urlopen

        def _redirect_urlopen(req, *args, **kwargs):
            if isinstance(req, str):
                req = req.replace("127.0.0.1:11434", f"127.0.0.1:{port}")
            elif hasattr(req, "full_url") and "127.0.0.1:11434" in req.full_url:
                req.full_url = req.full_url.replace(
                    "127.0.0.1:11434", f"127.0.0.1:{port}"
                )
            return orig_urlopen(req, *args, **kwargs)

        mgr = _FakeSidecarMgr(running=False)
        try:
            with (
                patch.dict(os.environ, {"HUGUR_KV_PHYSICS_ADMISSION": "1"}),
                patch.object(service_manager, "OLLAMA_LOOPBACK_ENDPOINT", endpoint),
                patch.object(memory_optimizer, "OLLAMA_LOOPBACK_ENDPOINT", endpoint),
                patch.object(bridge_server, "OLLAMA_LOOPBACK_ENDPOINT", endpoint),
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=mgr
                ),
                patch.object(
                    bridge_server,
                    "detect_local_embedding_model",
                    return_value="nomic-embed-text",
                ),
                patch.object(
                    bridge_server.urllib.request,
                    "urlopen",
                    side_effect=_redirect_urlopen,
                ),
                patch.object(
                    memory_optimizer,
                    "get_host_ram_stats",
                    return_value={
                        "total_ram_mb": 32768.0,
                        "avail_ram_mb": 16384.0,
                        "memory_load_pct": 50.0,
                        "page_avail_mb": 8192.0,
                    },
                ),
                patch.object(
                    hardware_deep_probe,
                    "get_deep_hardware_snapshot",
                    return_value=_make_plenty_deep_snap(0.0),
                ),
                patch.object(
                    memory_optimizer,
                    "evict_ollama_model",
                    wraps=memory_optimizer.evict_ollama_model,
                ) as mock_evict,
                patch.object(time, "sleep") as mock_sleep,
            ):
                for turn in range(3):
                    vecs, emb_model = bridge_server._compute_local_rag_embeddings(
                        [f"follow-up query {turn}"]
                    )
                    self.assertEqual(emb_model, "nomic-embed-text")
                    self.assertEqual(vecs, [[0.1, 0.2]])

                    if turn == 2:
                        ok_q, res_q = bridge_server._execute_local_ollama_query(
                            "qwen3:8b", f"prompt {turn}", timeout=5.0
                        )
                        self.assertTrue(ok_q)
                        self.assertEqual(res_q, "ok")
                    else:
                        msgs = [{"role": "user", "content": f"question {turn}"}]
                        ok_c, res_c = bridge_server._execute_local_ollama_chat(
                            "qwen3:8b", msgs, msgs, timeout=5.0
                        )
                        self.assertTrue(ok_c)
                        self.assertEqual(res_c["content"], "ok")

                mock_evict.assert_not_called()
                mock_sleep.assert_not_called()
                with lock:
                    embed_posts = [
                        p for m, p in reqs if m == "POST" and p == "/api/embed"
                    ]
                    chat_posts = [
                        p for m, p in reqs if m == "POST" and p == "/api/chat"
                    ]
                    gen_posts = [
                        p for m, p in reqs if m == "POST" and p == "/api/generate"
                    ]
                self.assertEqual(len(embed_posts), 3)
                self.assertEqual(len(chat_posts), 2)
                self.assertEqual(len(gen_posts), 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_coresidency_falls_back_to_eviction_under_low_ram(self) -> None:
        """Under low host RAM (< 1500 MB), co-residency is disabled and eviction + sleep still run."""
        mgr = _FakeSidecarMgr(running=False)
        low_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 1200.0,
            "memory_load_pct": 92.7,
            "page_avail_mb": 1024.0,
        }
        with (
            patch.object(
                memory_optimizer,
                "fetch_ollama_ps",
                return_value={
                    "models": [{"name": "qwen3:8b"}, {"name": "nomic-embed-text"}]
                },
            ),
            patch.object(memory_optimizer, "get_host_ram_stats", return_value=low_ram),
            patch.object(
                memory_optimizer, "evict_ollama_model", return_value=True
            ) as mock_evict,
            patch.object(time, "sleep") as mock_sleep,
            patch.object(gc, "collect") as mock_gc,
        ):
            # 1. Embedding call under low RAM evicts qwen3:8b
            res_emb = memory_optimizer.prepare_memory_for_engine(
                "ollama",
                sidecar_mgr=mgr,
                target_model="nomic-embed-text",
                include_post_telemetry=False,
                allow_embedding_coresidency=True,
            )
            self.assertIn("qwen3:8b", " ".join(res_emb["actions"]))
            mock_evict.assert_called_once()
            self.assertEqual(mock_evict.call_args.args[0], "qwen3:8b")
            mock_sleep.assert_called_once_with(0.35)
            mock_gc.assert_called_once()

            mock_evict.reset_mock()
            mock_sleep.reset_mock()
            mock_gc.reset_mock()

            # 2. Chat call under low RAM evicts nomic-embed-text
            res_chat = memory_optimizer.prepare_memory_for_engine(
                "ollama",
                sidecar_mgr=mgr,
                target_model="qwen3:8b",
                include_post_telemetry=False,
                preserve_embedding_models=True,
            )
            self.assertIn("nomic-embed-text", " ".join(res_chat["actions"]))
            mock_evict.assert_called_once()
            self.assertEqual(mock_evict.call_args.args[0], "nomic-embed-text")
            mock_sleep.assert_called_once_with(0.35)
            mock_gc.assert_called_once()

    def test_cross_engine_and_competing_model_eviction_preserved(self) -> None:
        """Competing non-embedding models and cross-engine / stop_all_sidecars calls still evict strictly."""
        plenty_ram = {
            "total_ram_mb": 32768.0,
            "avail_ram_mb": 16384.0,
            "memory_load_pct": 50.0,
            "page_avail_mb": 8192.0,
        }
        # 1. Chat model switch preserves resident embedding model but evicts competing chat model & stops llama.cpp
        mgr_running = _FakeSidecarMgr(running=True)
        evicted_names: list[str] = []

        def _rec_evict(model_name: str, **_kwargs) -> bool:
            evicted_names.append(model_name)
            return True

        with (
            patch.object(
                memory_optimizer,
                "fetch_ollama_ps",
                return_value={
                    "models": [
                        {"name": "llama3:8b"},
                        {"name": "nomic-embed-text"},
                        {"name": "qwen3:8b"},
                    ]
                },
            ),
            patch.object(
                memory_optimizer, "get_host_ram_stats", return_value=plenty_ram
            ),
            patch.object(
                memory_optimizer, "evict_ollama_model", side_effect=_rec_evict
            ),
            patch.object(time, "sleep"),
            patch.object(gc, "collect"),
        ):
            memory_optimizer.prepare_memory_for_engine(
                "ollama",
                sidecar_mgr=mgr_running,
                target_model="qwen3:8b",
                include_post_telemetry=False,
                preserve_embedding_models=True,
            )
            self.assertEqual(evicted_names, ["llama3:8b"])
            self.assertFalse(mgr_running._running)

            # 2. Cross-engine switches & stop_all_sidecars=True strictly evict all Ollama models incl. embeddings
            for engine_name, stop_all in (
                ("sd.cpp", False),
                ("llama.cpp", False),
                ("manual", False),
                ("ollama", True),
            ):
                with self.subTest(engine=engine_name, stop_all=stop_all):
                    evicted_names.clear()
                    mgr_x = _FakeSidecarMgr(running=False)
                    memory_optimizer.prepare_memory_for_engine(
                        engine_name,
                        sidecar_mgr=mgr_x,
                        target_model="qwen3:8b" if engine_name == "ollama" else "",
                        stop_all_sidecars=stop_all,
                        include_post_telemetry=False,
                        preserve_embedding_models=True,
                        allow_embedding_coresidency=True,
                    )
                    if engine_name == "ollama":
                        self.assertEqual(
                            set(evicted_names), {"llama3:8b", "nomic-embed-text"}
                        )
                    else:
                        self.assertEqual(
                            set(evicted_names),
                            {"llama3:8b", "nomic-embed-text", "qwen3:8b"},
                        )


if __name__ == "__main__":
    unittest.main()
