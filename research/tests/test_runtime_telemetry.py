"""Unit, integration, and security negative-control tests for SSE Runtime Telemetry & VRAM Drawer (T99)."""

from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402
from research import local_sidecars, memory_optimizer  # noqa: E402


class TestNvidiaVramMetrics(unittest.TestCase):
    def test_detect_nvidia_vram_metrics_parses_largest_gpu(self):
        fake_proc = MagicMock(
            returncode=0, stdout="4096, 1024, 3072\n8192, 4915, 3277\n"
        )
        with (
            patch.object(Path, "is_file", return_value=True),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "_resolve_trusted_linux_path",
                return_value=Path("/usr/bin/nvidia-smi"),
            ),
            patch.object(local_sidecars.subprocess, "run", return_value=fake_proc),
        ):
            m = local_sidecars.detect_nvidia_vram_metrics()
        self.assertEqual(m["vram_total_mb"], 8192)
        self.assertEqual(m["vram_used_mb"], 4915)
        self.assertEqual(m["vram_free_mb"], 3277)
        self.assertAlmostEqual(m["vram_used_pct"], 60.0, places=1)

    def test_detect_nvidia_vram_metrics_missing_smi_returns_empty(self):
        with (
            patch.object(Path, "is_file", return_value=False),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "_resolve_trusted_linux_path",
                return_value=None,
            ),
        ):
            m = local_sidecars.detect_nvidia_vram_metrics()
        self.assertIsNone(m["vram_total_mb"])
        self.assertIsNone(m["vram_used_mb"])
        self.assertIsNone(m["vram_free_mb"])
        self.assertEqual(m["vram_used_pct"], 0.0)

    def test_vram_probe_shares_positive_ttl_across_all_helpers_and_resets(self):
        mono = [1000.0]
        fake_proc = MagicMock(returncode=0, stdout="4915, 3277, 8192\n")
        local_sidecars.reset_nvidia_vram_probe_cache()
        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(local_sidecars.time, "monotonic", side_effect=lambda: mono[0]),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "_query_gpu_vram_via_nvml",
                return_value=None,
            ) as mock_nvml,
            patch.object(
                local_sidecars,
                "_find_nvidia_smi_binary",
                return_value=Path("/usr/bin/nvidia-smi"),
            ),
            patch.object(
                local_sidecars.subprocess, "run", return_value=fake_proc
            ) as mock_run,
        ):
            m = local_sidecars.detect_nvidia_vram_metrics()
            s = local_sidecars._detect_nvidia_vram_stats()
            mb = local_sidecars._detect_nvidia_vram_mb()
            # All 3 helpers within 1.5s positive TTL share 1 subprocess & 1 NVML attempt
            self.assertEqual(m["vram_total_mb"], 8192)
            self.assertEqual(m["vram_used_mb"], 4915)
            self.assertEqual(m["vram_free_mb"], 3277)
            self.assertAlmostEqual(m["vram_used_pct"], 60.0, places=1)
            self.assertEqual(
                s, {"vram_used_mb": 4915, "vram_free_mb": 3277, "vram_total_mb": 8192}
            )
            self.assertEqual(mb, 8192)
            self.assertEqual(mock_run.call_count, 1)
            self.assertEqual(mock_nvml.call_count, 1)

            # Still within TTL -> 0 new subprocesses
            mono[0] += 0.5
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 8192)
            self.assertEqual(mock_run.call_count, 1)

            # Explicit reset forces fresh probe even without advancing clock
            local_sidecars.reset_nvidia_vram_probe_cache()
            self.assertEqual(local_sidecars._detect_nvidia_vram_mb(), 8192)
            self.assertEqual(mock_run.call_count, 2)

            # Advancing past positive TTL refreshes cache
            mono[0] += local_sidecars._VRAM_PROBE_POSITIVE_TTL_SEC + 0.1
            self.assertEqual(
                local_sidecars.detect_nvidia_vram_metrics()["vram_total_mb"], 8192
            )
            self.assertEqual(mock_run.call_count, 3)

    def test_vram_probe_negative_backoff_and_single_flight_coalescing(self):
        mono = [2000.0]
        fail_proc = MagicMock(returncode=1, stdout="", stderr="driver error")
        local_sidecars.reset_nvidia_vram_probe_cache()

        # 1. Negative backoff caps failing probes to 1 subprocess until negative TTL expires
        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(local_sidecars.time, "monotonic", side_effect=lambda: mono[0]),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "_query_gpu_vram_via_nvml",
                return_value=None,
            ),
            patch.object(
                local_sidecars,
                "_find_nvidia_smi_binary",
                return_value=Path("/usr/bin/nvidia-smi"),
            ),
            patch.object(
                local_sidecars.subprocess, "run", return_value=fail_proc
            ) as mock_run,
        ):
            self.assertIsNone(local_sidecars._detect_nvidia_vram_stats())
            self.assertIsNone(local_sidecars._detect_nvidia_vram_mb())
            self.assertIsNone(
                local_sidecars.detect_nvidia_vram_metrics()["vram_total_mb"]
            )
            self.assertEqual(mock_run.call_count, 1)

            # Advance past positive TTL but still within negative backoff TTL -> still cached
            mono[0] += local_sidecars._VRAM_PROBE_POSITIVE_TTL_SEC + 0.5
            self.assertIsNone(local_sidecars._detect_nvidia_vram_stats())
            self.assertEqual(mock_run.call_count, 1)

            # Advance past negative backoff TTL -> re-probes once
            mono[0] += local_sidecars._VRAM_PROBE_NEGATIVE_TTL_SEC + 0.1
            self.assertIsNone(local_sidecars._detect_nvidia_vram_stats())
            self.assertEqual(mock_run.call_count, 2)

        # 2. Single-flight coalescing across concurrent threads
        local_sidecars.reset_nvidia_vram_probe_cache()
        entered = threading.Event()
        release = threading.Event()
        ok_proc = MagicMock(returncode=0, stdout="2048, 6144, 8192\n")

        def _gated_run(*_args, **_kwargs):
            entered.set()
            release.wait(timeout=2.0)
            return ok_proc

        results: list = []
        errors: list = []

        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "_query_gpu_vram_via_nvml",
                return_value=None,
            ),
            patch.object(
                local_sidecars,
                "_find_nvidia_smi_binary",
                return_value=Path("/usr/bin/nvidia-smi"),
            ),
            patch.object(
                local_sidecars.subprocess, "run", side_effect=_gated_run
            ) as mock_run,
        ):
            threads = [
                threading.Thread(
                    target=lambda: results.append(
                        local_sidecars.detect_nvidia_vram_metrics()
                    ),
                    daemon=True,
                )
                for _ in range(4)
            ]
            try:
                threads[0].start()
                self.assertTrue(entered.wait(timeout=2.0))
                for t in threads[1:]:
                    t.start()
                # Give follower threads a moment to attach to the in-flight Event
                time.sleep(0.05)
                release.set()
            finally:
                release.set()
                for t in threads:
                    t.join(timeout=2.0)

            self.assertFalse(errors)
            self.assertEqual(len(results), 4)
            self.assertEqual(mock_run.call_count, 1)
            for item in results:
                self.assertEqual(item["vram_total_mb"], 8192)
                self.assertEqual(item["vram_used_mb"], 2048)

    def test_query_gpu_vram_via_nvml_memory_only_skips_heavy_telemetry(self):
        hdp = local_sidecars.hardware_deep_probe

        class _FakeNvmlLib:
            def __init__(self):
                self.calls = []

            def nvmlDeviceGetCount_v2(self, count_ptr):
                self.calls.append("count")
                count_ptr._obj.value = 1
                return 0

            def nvmlDeviceGetHandleByIndex_v2(self, idx, handle_ptr):
                self.calls.append(f"handle:{idx}")
                handle_ptr._obj.value = 0x100 + idx
                return 0

            def nvmlDeviceGetMemoryInfo(self, _handle, mem_ptr):
                self.calls.append("memory")
                mem_ptr._obj.total = 8192 * hdp.MiB
                mem_ptr._obj.used = 2048 * hdp.MiB
                mem_ptr._obj.free = 6144 * hdp.MiB
                return 0

            def nvmlDeviceGetUtilizationRates(self, *_args):
                raise AssertionError("Utilization query should not be called")

            def nvmlDeviceGetTemperature(self, *_args):
                raise AssertionError("Temperature query should not be called")

            def nvmlDeviceGetPowerUsage(self, *_args):
                raise AssertionError("Power query should not be called")

            def nvmlDeviceGetClockInfo(self, *_args):
                raise AssertionError("Clock query should not be called")

            def nvmlDeviceGetComputeRunningProcesses_v3(self, *_args):
                raise AssertionError("Per-PID process query should not be called")

            def nvmlSystemGetProcessName(self, *_args):
                raise AssertionError("Process name query should not be called")

        fake_lib = _FakeNvmlLib()
        with patch.object(hdp, "_load_nvml_dll", return_value=(fake_lib, "")):
            res = hdp._query_gpu_vram_via_nvml()

        self.assertIsNotNone(res)
        self.assertTrue(res["available"])
        self.assertEqual(len(res["gpus"]), 1)
        self.assertEqual(res["gpus"][0]["vram_total_mb"], 8192.0)
        self.assertEqual(res["gpus"][0]["vram_used_mb"], 2048.0)
        self.assertEqual(res["gpus"][0]["vram_free_mb"], 6144.0)
        self.assertEqual(fake_lib.calls, ["count", "handle:0", "memory"])


class TestRuntimeLifecycleManager(unittest.TestCase):
    def test_explicit_state_transitions_and_wakeup(self):
        mgr = memory_optimizer.RuntimeLifecycleManager()
        self.assertEqual(mgr.state, "IDLE")

        v0 = mgr.version
        woke = threading.Event()

        def _waiter():
            v1 = mgr.wait_for_change(v0, timeout=2.0)
            if v1 > v0:
                woke.set()

        t = threading.Thread(target=_waiter, daemon=True)
        t.start()
        time.sleep(0.05)

        mgr.begin_load("qwen2.5-coder:14b", engine="ollama", progress_pct=20)
        self.assertTrue(woke.wait(timeout=1.0))
        self.assertEqual(mgr.state, "LOADING")
        self.assertEqual(mgr.get_lifecycle_dict()["progress_pct"], 20)

        mgr.update_load_progress(140, "Allocating tensors")
        self.assertEqual(mgr.get_lifecycle_dict()["progress_pct"], 100)

        mgr.mark_resident("qwen2.5-coder:14b", engine="ollama")
        self.assertEqual(mgr.state, "RESIDENT")

        mgr.begin_evict(target_engine="ollama", model_name="qwen2.5-coder:14b")
        self.assertEqual(mgr.state, "EVICTING")

        mgr.mark_idle()
        self.assertEqual(mgr.state, "IDLE")

        mgr.mark_error("CUDA OOM", model_name="qwen2.5-coder:14b")
        self.assertEqual(mgr.state, "ERROR")
        self.assertEqual(mgr.get_lifecycle_dict()["error"], "CUDA OOM")

        with self.assertRaises(ValueError):
            mgr._transition_locked("BOGUS_STATE")

    def test_evict_engine_rejects_invalid_target(self):
        with self.assertRaises(ValueError):
            memory_optimizer.evict_engine(target_engine="rm -rf /")

    def test_evict_engine_unloads_ollama_and_sidecars(self):
        lc = memory_optimizer.RuntimeLifecycleManager()
        lc.mark_resident("qwen2.5-coder:14b", engine="ollama")

        fake_sidecar = MagicMock()
        fake_sidecar.is_llama_server_running.side_effect = [True, False, False]
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None

        with (
            patch.object(
                memory_optimizer,
                "evict_ollama_loaded_models",
                return_value=["qwen2.5-coder:14b"],
            ) as mock_evict_ol,
            patch.object(
                memory_optimizer, "list_loaded_ollama_models_detailed", return_value=[]
            ),
            patch.object(
                memory_optimizer, "trim_own_and_sidecar_working_sets", return_value=0
            ),
            patch.object(
                memory_optimizer,
                "get_host_ram_stats",
                return_value={
                    "total_ram_mb": 16384.0,
                    "avail_ram_mb": 9600.0,
                    "memory_load_pct": 41.0,
                    "page_avail_mb": 12000.0,
                },
            ),
            patch.object(
                memory_optimizer.local_sidecars,
                "detect_nvidia_vram_metrics",
                return_value={
                    "vram_total_mb": 8192,
                    "vram_used_mb": 512,
                    "vram_free_mb": 7680,
                    "vram_used_pct": 6.3,
                },
            ),
        ):
            res = memory_optimizer.evict_engine(
                target_engine="all",
                sidecar_mgr=fake_sidecar,
                lifecycle_mgr=lc,
            )

        self.assertTrue(res["success"])
        self.assertIn("qwen2.5-coder:14b", res["evicted"])
        self.assertIn("llama.cpp", res["evicted"])
        mock_evict_ol.assert_called_once()
        fake_sidecar.stop_llama_server.assert_called_once()
        self.assertEqual(lc.state, "IDLE")
        self.assertEqual(res["snapshot"]["state"], "IDLE")

    def test_get_memory_optimizer_status_honors_vram_metrics_and_legacy_override(self):
        fake_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 8192.0,
            "memory_load_pct": 50.0,
            "page_avail_mb": 4096.0,
        }
        fake_sidecar = MagicMock()
        fake_sidecar.is_llama_server_running.return_value = False
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None

        # 1. Live detect_nvidia_vram_metrics path returns full used/free/total breakdown
        with (
            patch.object(memory_optimizer, "get_host_ram_stats", return_value=fake_ram),
            patch.object(
                memory_optimizer.local_sidecars,
                "detect_nvidia_vram_metrics",
                return_value={
                    "vram_total_mb": 8192,
                    "vram_used_mb": 4096,
                    "vram_free_mb": 4096,
                    "vram_used_pct": 50.0,
                },
            ),
            patch.object(
                memory_optimizer, "list_loaded_ollama_models_detailed", return_value=[]
            ),
        ):
            st_live = memory_optimizer.get_memory_optimizer_status(
                sidecar_mgr=fake_sidecar, include_top_apps=False
            )
        self.assertEqual(st_live["vram_mb"], 8192)
        self.assertEqual(st_live["vram_total_mb"], 8192)
        self.assertEqual(st_live["vram_used_mb"], 4096)
        self.assertEqual(st_live["vram_free_mb"], 4096)
        self.assertAlmostEqual(st_live["vram_used_pct"], 50.0, places=1)

        # 2. Patching _detect_nvidia_vram_mb directly is honored even if nvidia-smi differs
        with (
            patch.object(memory_optimizer, "get_host_ram_stats", return_value=fake_ram),
            patch.object(
                memory_optimizer.local_sidecars,
                "_detect_nvidia_vram_mb",
                return_value=8192,
            ),
            patch.object(
                memory_optimizer, "list_loaded_ollama_models", return_value=[]
            ),
        ):
            st_override = memory_optimizer.get_memory_optimizer_status(
                sidecar_mgr=fake_sidecar, include_top_apps=False
            )
        self.assertEqual(st_override["vram_mb"], 8192)
        self.assertEqual(st_override["vram_total_mb"], 8192)


class TestRuntimeTelemetryEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        bridge_server._runtime_lifecycle_mgr.mark_idle("Standby")

    def _request_json(
        self, method: str, path: str, body=None, token: str = PAI_BRIDGE_TOKEN
    ):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if token is not None:
            headers["X-PAI-Token"] = token
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_unauthenticated_runtime_stream_and_eject_rejected_403(self):
        st_sse, _ = self._request_json("GET", "/api/system/runtime_stream", token=None)
        self.assertEqual(st_sse, 403)
        st_eject, _ = self._request_json(
            "POST", "/api/models/eject", body={"engine": "all"}, token=None
        )
        self.assertEqual(st_eject, 403)

    def test_eject_invalid_engine_rejected_400(self):
        status, payload = self._request_json(
            "POST", "/api/models/eject", body={"engine": "invalid_engine"}
        )
        self.assertEqual(status, 400)
        self.assertFalse(payload.get("success", True))

    def test_sse_max_clients_cap_returns_429(self):
        prev_active = bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS
        try:
            with bridge_server._RUNTIME_SSE_LOCK:
                bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS = (
                    bridge_server._MAX_RUNTIME_SSE_CLIENTS
                )
            status, payload = self._request_json("GET", "/api/system/runtime_stream")
            self.assertEqual(status, 429)
            self.assertFalse(payload.get("success", True))
        finally:
            with bridge_server._RUNTIME_SSE_LOCK:
                bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS = prev_active

    def test_sse_stream_lifecycle_transitions_and_clean_disconnect(self):
        fake_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 9600.0,
            "memory_load_pct": 41.0,
            "page_avail_mb": 12000.0,
        }
        fake_vram = {
            "vram_total_mb": 8192,
            "vram_used_mb": 4915,
            "vram_free_mb": 3277,
            "vram_used_pct": 60.0,
        }
        mo = bridge_server.memory_optimizer
        ls = mo.local_sidecars
        fake_sidecar = MagicMock()
        fake_sidecar.is_llama_server_running.return_value = False
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None
        with (
            patch.object(mo, "get_host_ram_stats", return_value=fake_ram),
            patch.object(ls, "detect_nvidia_vram_metrics", return_value=fake_vram),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(
                bridge_server, "_is_cloud_or_auto_model_name", return_value=False
            ),
            patch.object(mo, "list_loaded_ollama_models_detailed", return_value=[]),
            patch.object(
                mo, "evict_ollama_loaded_models", return_value=["qwen2.5-coder:14b"]
            ),
            patch.object(mo, "trim_own_and_sidecar_working_sets", return_value=0),
            patch.object(bridge_server, "set_current_model", return_value=None),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
            resp = None
            try:
                conn.request(
                    "GET",
                    "/api/system/runtime_stream",
                    headers={
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                        "Accept": "text/event-stream",
                    },
                )
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))

                def _read_sse_event():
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

                def _read_until_state(target_states, max_events: int = 8):
                    seen = []
                    for _ in range(max_events):
                        ev, snap = _read_sse_event()
                        self.assertEqual(ev, "telemetry")
                        self.assertIsNotNone(snap)
                        seen.append(snap.get("state"))
                        if snap.get("state") in target_states:
                            return ev, snap
                    self.fail(f"Did not observe state in {target_states}; saw {seen}")

                # 1. Immediate initial snapshot
                ev0, snap0 = _read_sse_event()
                self.assertEqual(ev0, "telemetry")
                self.assertIsNotNone(snap0)
                self.assertEqual(snap0["state"], "IDLE")
                self.assertEqual(snap0["vram_total_mb"], 8192)
                self.assertEqual(snap0["vram_used_mb"], 4915)

                # 2. Switch local model (preload=False emits LOADING -> RESIDENT; drain to RESIDENT)
                sw_status, sw_data = self._request_json(
                    "POST",
                    "/api/models/switch",
                    body={"model": "qwen2.5-coder:14b", "preload": False},
                )
                self.assertEqual(sw_status, 200)
                self.assertTrue(sw_data["success"])

                ev1, snap1 = _read_until_state({"RESIDENT"})
                self.assertEqual(ev1, "telemetry")
                self.assertEqual(snap1["state"], "RESIDENT")
                self.assertEqual(snap1["active_model"], "qwen2.5-coder:14b")

                # 3. Eject model -> emits EVICTING -> IDLE; drain to IDLE
                ej_status, ej_data = self._request_json(
                    "POST",
                    "/api/models/eject",
                    body={"engine": "ollama", "model": "qwen2.5-coder:14b"},
                )
                self.assertEqual(ej_status, 200)
                self.assertTrue(ej_data["success"])

                ev2, snap2 = _read_until_state({"IDLE"})
                self.assertEqual(ev2, "telemetry")
                self.assertEqual(snap2["state"], "IDLE")
            finally:
                # 4. Shut down & close client socket so handler detects disconnect immediately
                # Note: HTTPConnection.getresponse() detaches conn.sock on Connection: close,
                # so also inspect resp.fp.raw._sock to reliably signal EOF/FIN on Windows.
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

            deadline = time.time() + 5.0
            while time.time() < deadline:
                with bridge_server._RUNTIME_SSE_LOCK:
                    if bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS == 0:
                        break
                time.sleep(0.05)
            with bridge_server._RUNTIME_SSE_LOCK:
                self.assertEqual(bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS, 0)

    def test_switch_and_eject_reject_control_chars_and_oversized_model_names(self):
        """Negative control (T99): control characters and >200-char model names return 400."""
        bad_names = [
            "llama3.2:3b\nrm -rf /",
            "model\x00name",
            "model\x7fname",
            "a" * 201,
        ]
        for bad in bad_names:
            sw_status, sw_data = self._request_json(
                "POST",
                "/api/models/switch",
                body={"model": bad, "preload": False},
            )
            self.assertEqual(sw_status, 400, f"switch should reject {bad!r}")
            self.assertFalse(sw_data.get("success", True))

            ej_status, ej_data = self._request_json(
                "POST",
                "/api/models/eject",
                body={"engine": "ollama", "model": bad},
            )
            self.assertEqual(ej_status, 400, f"eject should reject {bad!r}")
            self.assertFalse(ej_data.get("success", True))

    def test_eject_supports_eject_all_flag(self):
        fake_mgr = MagicMock()
        fake_mgr.is_llama_server_running.return_value = False
        fake_mgr._llama_proc = None
        fake_mgr._sd_proc = None
        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
            ),
            patch.object(
                memory_optimizer,
                "evict_ollama_loaded_models",
                return_value=["qwen2.5-coder:14b"],
            ),
            patch.object(
                memory_optimizer, "list_loaded_ollama_models_detailed", return_value=[]
            ),
            patch.object(
                memory_optimizer, "trim_own_and_sidecar_working_sets", return_value=0
            ),
            patch.object(
                local_sidecars,
                "detect_nvidia_vram_metrics",
                return_value={
                    "vram_total_mb": 8192,
                    "vram_used_mb": 512,
                    "vram_free_mb": 7680,
                    "vram_used_pct": 6.2,
                },
            ),
        ):
            status, data = self._request_json(
                "POST",
                "/api/models/eject",
                body={"eject_all": True, "engine": "ollama", "model": "ignored"},
            )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["target_engine"], "all")
        self.assertEqual(data["model"], "")
        self.assertIn("qwen2.5-coder:14b", data["evicted"])


class TestHeaderPopoverAndResidencyUIContract(unittest.TestCase):
    def test_header_popover_uses_z_popover_token_and_safe_dom_rendering(self):
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        ui_dir = REPO_ROOT / "desktop" / "ui"
        style_css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in [ui_dir / "style.css", *sorted((ui_dir / "styles").glob("*.css"))]
        )
        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        # Unified header popover coexists with PR #124 residency badge, runtime bar, and VRAM drawer
        self.assertIn('id="custom-model-menu"', index_html)
        self.assertIn('id="cmd-model-status-badge"', index_html)
        self.assertIn('id="runtime-telemetry-bar"', index_html)
        self.assertIn('id="vram-inspector-drawer"', index_html)

        # Popover adheres to T64 standardized overlay z-index scale (--z-popover)
        self.assertIn("z-index: var(--z-popover);", style_css)

        # Runtime telemetry renderer uses textContent/createElement (no innerHTML)
        fn_start = app_js.index("function renderRuntimeTelemetry(")
        fn_end = app_js.index("async function ejectLocalEngine(", fn_start)
        fn_body = app_js[fn_start:fn_end]
        self.assertIn("textContent", fn_body)
        self.assertIn("createElement", fn_body)
        self.assertNotIn("innerHTML", fn_body)


if __name__ == "__main__":
    unittest.main()
