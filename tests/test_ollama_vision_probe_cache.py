"""Unit and regression tests for Ollama vision probe runtime filtering, negative caching, single-flight coalescing, and bounded parallel prefetch."""

from __future__ import annotations

import http.server
import io
import json
import socketserver
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent

import desktop.bridge_server as bs  # noqa: E402


def _make_show_response(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class TestOllamaVisionProbeCache(unittest.TestCase):
    def setUp(self):
        self.prev_ttl = bs._OLLAMA_VISION_CACHE_TTL
        self.prev_neg_ttl = bs._OLLAMA_VISION_NEGATIVE_TTL
        bs.invalidate_local_models_cache()

    def tearDown(self):
        bs._OLLAMA_VISION_CACHE_TTL = self.prev_ttl
        bs._OLLAMA_VISION_NEGATIVE_TTL = self.prev_neg_ttl
        bs.invalidate_local_models_cache()

    def test_non_ollama_models_never_probe_ollama_and_resolve_locally(self):
        gguf_with_mmproj = {
            "name": "custom-local-gguf-7b.gguf",
            "runtime": "llama.cpp",
            "model_type": "text",
            "mmproj_path": "/models/mmproj-model-f16.gguf",
        }
        gguf_pattern_vision = {
            "name": "qwen2.5-vl-7b-q4_k_m.gguf",
            "runtime": "llama.cpp",
            "model_type": "text",
            "mmproj_path": "",
        }
        gguf_text_only = {
            "name": "llama3.2-3b-q4_k_m.gguf",
            "runtime": "llama.cpp",
            "model_type": "text",
            "mmproj_path": "",
        }
        sd_image_model = {
            "name": "custom-vision-sd-model",
            "runtime": "stable-diffusion.cpp",
            "model_type": "image",
        }

        with patch.object(
            bs,
            "_probe_ollama_model_vision",
            side_effect=AssertionError("Non-Ollama model must never probe Ollama"),
        ) as mock_probe:
            self.assertTrue(
                bs.is_model_vision_capable(
                    gguf_with_mmproj["name"],
                    allow_ollama_probe=True,
                    model_meta=gguf_with_mmproj,
                )
            )
            self.assertTrue(
                bs.is_model_vision_capable(
                    gguf_with_mmproj["name"],
                    allow_ollama_probe=True,
                    runtime="llama.cpp",
                    model_type="text",
                    mmproj_path="/models/mmproj-model-f16.gguf",
                )
            )
            self.assertTrue(
                bs.is_model_vision_capable(
                    gguf_pattern_vision["name"],
                    allow_ollama_probe=True,
                    model_meta=gguf_pattern_vision,
                )
            )
            self.assertFalse(
                bs.is_model_vision_capable(
                    gguf_text_only["name"],
                    allow_ollama_probe=True,
                    model_meta=gguf_text_only,
                )
            )
            self.assertFalse(
                bs.is_model_vision_capable(
                    sd_image_model["name"],
                    allow_ollama_probe=True,
                    model_meta=sd_image_model,
                )
            )
            bs._prefetch_ollama_vision_capabilities(
                [gguf_with_mmproj, gguf_pattern_vision, gguf_text_only, sd_image_model],
                allow_ollama_probe=True,
            )
            mock_probe.assert_not_called()

    def test_allow_ollama_probe_false_performs_zero_network_io(self):
        with patch.object(
            bs.urllib.request,
            "urlopen",
            side_effect=AssertionError("allow_ollama_probe=False must not perform I/O"),
        ):
            self.assertFalse(
                bs.is_model_vision_capable(
                    "custom-unknown:latest", allow_ollama_probe=False
                )
            )
            self.assertTrue(
                bs.is_model_vision_capable("gemma3:12b", allow_ollama_probe=False)
            )

    def test_http_404_negative_cached_for_full_300s_ttl(self):
        now = [1000.0]
        calls = 0

        def fake_urlopen(*args, **kwargs):
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError(
                "http://127.0.0.1:11434/api/show", 404, "Not Found", {}, None
            )

        with (
            patch.object(bs.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(bs.urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            self.assertIsNone(bs._probe_ollama_model_vision("missing-model:latest"))
            self.assertEqual(calls, 1)

            # Still cached at 299s (< 300s)
            now[0] = 1299.0
            self.assertIsNone(bs._probe_ollama_model_vision("missing-model:latest"))
            self.assertEqual(calls, 1)

            # Expired at 300.1s -> re-probes
            now[0] = 1300.1
            self.assertIsNone(bs._probe_ollama_model_vision("missing-model:latest"))
            self.assertEqual(calls, 2)

    def test_transient_timeout_and_5xx_negative_cached_for_15s(self):
        now = [2000.0]
        calls = 0

        def fake_urlopen_timeout(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("timed out")
            return _make_show_response({"capabilities": ["completion", "vision"]})

        with (
            patch.object(bs.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(
                bs.urllib.request, "urlopen", side_effect=fake_urlopen_timeout
            ),
        ):
            self.assertIsNone(bs._probe_ollama_model_vision("flaky-model:latest"))
            self.assertEqual(calls, 1)

            # Cached within 15s short negative TTL
            now[0] = 2014.0
            self.assertIsNone(bs._probe_ollama_model_vision("flaky-model:latest"))
            self.assertEqual(calls, 1)

            # Recovers after 15s
            now[0] = 2015.5
            self.assertTrue(bs._probe_ollama_model_vision("flaky-model:latest"))
            self.assertEqual(calls, 2)

        # Also verify HTTP 503 uses 15s negative TTL
        bs.invalidate_local_models_cache()
        now[0] = 3000.0
        err_calls = 0

        def fake_urlopen_503(*args, **kwargs):
            nonlocal err_calls
            err_calls += 1
            raise urllib.error.HTTPError(
                "http://127.0.0.1:11434/api/show", 503, "Unavailable", {}, None
            )

        with (
            patch.object(bs.time, "monotonic", side_effect=lambda: now[0]),
            patch.object(bs.urllib.request, "urlopen", side_effect=fake_urlopen_503),
        ):
            self.assertIsNone(bs._probe_ollama_model_vision("busy-model:latest"))
            self.assertEqual(err_calls, 1)
            now[0] = 3010.0
            self.assertIsNone(bs._probe_ollama_model_vision("busy-model:latest"))
            self.assertEqual(err_calls, 1)
            now[0] = 3016.0
            self.assertIsNone(bs._probe_ollama_model_vision("busy-model:latest"))
            self.assertEqual(err_calls, 2)

    def test_concurrent_same_model_coalesces_into_single_http_request(self):
        probe_started = threading.Event()
        release_probe = threading.Event()
        http_calls = 0
        count_lock = threading.Lock()
        lock_held_during_io = [False]

        def slow_urlopen(*args, **kwargs):
            nonlocal http_calls
            # Verify vision cache lock is NOT held during network I/O
            acquired = bs._OLLAMA_VISION_CACHE_LOCK.acquire(blocking=False)
            if acquired:
                bs._OLLAMA_VISION_CACHE_LOCK.release()
            else:
                lock_held_during_io[0] = True
            with count_lock:
                http_calls += 1
            probe_started.set()
            release_probe.wait(timeout=5.0)
            return _make_show_response({"capabilities": ["completion", "vision"]})

        barrier = threading.Barrier(8)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5.0)
                results.append(bs._probe_ollama_model_vision("shared-mm:latest"))
            except Exception as exc:
                errors.append(exc)

        with patch.object(bs.urllib.request, "urlopen", side_effect=slow_urlopen):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            self.assertTrue(probe_started.wait(timeout=5.0))
            time.sleep(0.05)
            release_probe.set()
            for t in threads:
                t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertFalse(lock_held_during_io[0])
        self.assertEqual(http_calls, 1)
        self.assertEqual(results, [True] * 8)

    def test_invalidate_local_models_cache_clears_vision_cache_and_blocks_stale_inflight(
        self,
    ):
        probe_started = threading.Event()
        release_probe = threading.Event()
        call_num = [0]

        def fake_urlopen(*args, **kwargs):
            call_num[0] += 1
            if call_num[0] == 1:
                probe_started.set()
                release_probe.wait(timeout=5.0)
                return _make_show_response({"capabilities": ["completion"]})
            return _make_show_response({"capabilities": ["completion", "vision"]})

        first_result = []
        with patch.object(bs.urllib.request, "urlopen", side_effect=fake_urlopen):
            t = threading.Thread(
                target=lambda: first_result.append(
                    bs._probe_ollama_model_vision("updated-model:latest")
                )
            )
            t.start()
            self.assertTrue(probe_started.wait(timeout=5.0))
            bs.invalidate_local_models_cache()
            release_probe.set()
            t.join(timeout=5.0)

            self.assertEqual(first_result, [False])
            # Stale inflight result must NOT have been written; next call probes fresh
            self.assertTrue(bs._probe_ollama_model_vision("updated-model:latest"))
            self.assertEqual(call_num[0], 2)

            # Subsequent invalidation clears populated cache
            self.assertIn("updated-model:latest", bs._OLLAMA_VISION_CAP_CACHE)
            bs.invalidate_local_models_cache()
            self.assertEqual(bs._OLLAMA_VISION_CAP_CACHE, {})

    def test_bounded_parallel_prefetch_caps_workers_at_6(self):
        active = 0
        max_active = 0
        state_lock = threading.Lock()

        def fake_urlopen(req, *args, **kwargs):
            nonlocal active, max_active
            with state_lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with state_lock:
                active -= 1
            return _make_show_response({"capabilities": ["completion"]})

        models = [{"name": f"ollama-m-{i}:latest"} for i in range(18)]
        with patch.object(bs.urllib.request, "urlopen", side_effect=fake_urlopen):
            bs._prefetch_ollama_vision_capabilities(
                models, allow_ollama_probe=True, max_workers=20
            )

        self.assertGreater(max_active, 1)
        self.assertLessEqual(max_active, 6)
        self.assertEqual(len(bs._OLLAMA_VISION_CAP_CACHE), 18)

    def test_get_system_preflight_reuses_supports_vision_without_calling_is_vision_model_installed(
        self,
    ):
        models = [
            {"name": "llama3.2:3b", "size_gb": 2.0, "modified_at": ""},
            {
                "name": "local-mm.gguf",
                "runtime": "llama.cpp",
                "model_type": "text",
                "mmproj_path": "/tmp/mmproj.gguf",
            },
            {
                "name": "local-sd-img",
                "runtime": "stable-diffusion.cpp",
                "model_type": "image",
            },
        ]
        probed_names = []

        def fake_urlopen(req, *args, **kwargs):
            body = json.loads(req.data.decode("utf-8"))
            probed_names.append(body.get("name", ""))
            return _make_show_response({"capabilities": ["completion"]})

        with (
            patch.object(bs, "is_ollama_running", return_value=True),
            patch.object(
                bs, "get_all_installed_local_models", return_value=(models, True)
            ),
            patch.object(bs.urllib.request, "urlopen", side_effect=fake_urlopen),
            patch.object(
                bs,
                "is_vision_model_installed",
                side_effect=AssertionError(
                    "get_system_preflight must not call is_vision_model_installed"
                ),
            ),
            patch.object(bs, "load_recommended_catalog", return_value=[]),
            patch.object(
                bs,
                "detect_system_hardware",
                return_value={"cpu": "TestCPU", "gpus": [], "ram_total_gb": 16},
            ),
            patch.object(
                bs,
                "get_disk_free_for_path",
                return_value={
                    "drive": "/",
                    "free_gb": 100.0,
                    "total_gb": 500.0,
                    "used_gb": 400.0,
                },
            ),
            patch.object(bs, "get_configured_models", return_value=[]),
            patch.object(bs, "is_internet_enabled", return_value=False),
        ):
            data = bs.get_system_preflight()

        self.assertTrue(data["success"])
        self.assertTrue(data["models"]["vision_ready"])
        by_name = {m["name"]: m["supports_vision"] for m in data["models"]["installed"]}
        self.assertFalse(by_name["llama3.2:3b"])
        self.assertTrue(by_name["local-mm.gguf"])
        self.assertFalse(by_name["local-sd-img"])
        # Only the Ollama model was probed
        self.assertEqual(probed_names, ["llama3.2:3b"])

    def test_mixed_50_model_loopback_cold_and_warm_probe_counts(self):
        ollama_models = [f"ollama-model-{i:02d}:latest" for i in range(20)]
        gguf_models = [
            {
                "name": f"gguf-model-{i:02d}.gguf",
                "path": f"/tmp/models/gguf-model-{i:02d}.gguf",
                "size_gb": 4.2,
                "runtime": "llama.cpp",
                "mmproj_path": "",
            }
            for i in range(25)
        ]
        image_models = [
            {
                "tag": f"custom-sd-model-{i:02d}",
                "size_gb": 2.3,
                "runtime": "stable-diffusion.cpp",
                "category": "Image Synthesis (Local)",
            }
            for i in range(5)
        ]
        ollama_set = set(ollama_models)
        counts_lock = threading.Lock()
        stats = {"total": 0, "http_200": 0, "http_404": 0}

        class MockOllamaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                name = body.get("name", "")
                if name in ollama_set:
                    with counts_lock:
                        stats["total"] += 1
                        stats["http_200"] += 1
                    resp = json.dumps(
                        {
                            "capabilities": ["completion"],
                            "details": {"families": ["llama"]},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                else:
                    with counts_lock:
                        stats["total"] += 1
                        stats["http_404"] += 1
                    resp = json.dumps({"error": "model not found"}).encode("utf-8")
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        server = _ThreadedHTTPServer(("127.0.0.1", 0), MockOllamaHandler)
        port = server.server_address[1]
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        real_urlopen = bs.urllib.request.urlopen

        def redirected_urlopen(req, *args, **kwargs):
            if (
                isinstance(req, bs.urllib.request.Request)
                and "127.0.0.1:11434" in req.full_url
            ):
                new_req = bs.urllib.request.Request(
                    req.full_url.replace("127.0.0.1:11434", f"127.0.0.1:{port}"),
                    data=req.data,
                    headers=dict(req.header_items()),
                    method=req.get_method(),
                )
                return real_urlopen(new_req, *args, **kwargs)
            return real_urlopen(req, *args, **kwargs)

        try:
            fake_tags = {
                "models": [
                    {
                        "name": name,
                        "size": 2 * 1024**3,
                        "modified_at": "2026-01-01T00:00:00Z",
                    }
                    for name in ollama_models
                ]
            }
            fake_sc = MagicMock()
            fake_sc.list_installed_local_image_models.return_value = list(image_models)
            fake_sc.list_installed_gguf_models.return_value = list(gguf_models)

            with (
                tempfile.TemporaryDirectory(prefix="hugur-vision-home-") as fake_home,
                patch.object(Path, "home", return_value=Path(fake_home)),
                patch.object(
                    bs.urllib.request, "urlopen", side_effect=redirected_urlopen
                ),
                patch.object(bs, "fetch_ollama_tags", return_value=fake_tags),
                patch.object(bs, "is_ollama_running", return_value=True),
                patch.object(bs, "SidecarRuntimeManager", return_value=fake_sc),
                patch.object(bs, "get_installed_image_models", return_value=[]),
                patch.object(
                    bs,
                    "get_model_storage_path",
                    return_value="/tmp/nonexistent-hugur-test",
                ),
                patch.object(bs, "get_known_storage_roots", return_value=[]),
                patch.object(bs, "get_external_gguf_roots", return_value=[]),
                patch.object(bs, "load_recommended_catalog", return_value=[]),
                patch.object(
                    bs,
                    "detect_system_hardware",
                    return_value={"cpu": "TestCPU", "gpus": [], "ram_total_gb": 32},
                ),
                patch.object(
                    bs,
                    "get_disk_free_for_path",
                    return_value={
                        "drive": "/",
                        "free_gb": 100.0,
                        "total_gb": 500.0,
                        "used_gb": 400.0,
                    },
                ),
                patch.object(bs, "get_configured_models", return_value=[]),
                patch.object(bs, "is_internet_enabled", return_value=False),
                patch.object(
                    bs, "_get_ollama_health_state", return_value=(True, "ready")
                ),
                patch.object(bs, "list_available_cloud_models", return_value=[]),
            ):
                # 1. Cold startup preflight: exactly 20 Ollama calls, 0 404s
                preflight = bs.get_system_preflight()
                self.assertEqual(preflight["models"]["count"], 50)
                self.assertEqual(stats, {"total": 20, "http_200": 20, "http_404": 0})

                # 2. Warm SSE tick (build_status_payload): 0 calls
                from desktop.bridge.controllers import (
                    diagnostics as diagnostics_controller,
                )

                handler = bs.PAIBridgeHandler.__new__(bs.PAIBridgeHandler)
                handler._send_json = MagicMock()
                handler.wfile = io.BytesIO()
                stats.update({"total": 0, "http_200": 0, "http_404": 0})
                diagnostics_controller.build_status_payload(
                    handler, allow_blocking_ollama_probe=False
                )
                self.assertEqual(stats, {"total": 0, "http_200": 0, "http_404": 0})

                # 3. Warm /api/models (handle_get_models): 0 calls
                diagnostics_controller.handle_get_models(handler)
                self.assertEqual(stats, {"total": 0, "http_200": 0, "http_404": 0})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
