"""Unit, integration, and security negative-control tests for SSE Runtime Telemetry & VRAM Drawer (T99)."""

from __future__ import annotations

import http.client
import json
import shutil
import socket
import subprocess
import threading
import time
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        from . import _bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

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
                # Instrument the in-flight Event so we know deterministically when all
                # 3 follower threads have attached before releasing the leader.
                key = local_sidecars._vram_probe_cache_key()
                with local_sidecars._VRAM_PROBE_CACHE_LOCK:
                    inflight_entry = local_sidecars._VRAM_PROBE_INFLIGHT.get(key)
                self.assertIsNotNone(inflight_entry)
                assert inflight_entry is not None
                inflight_ev = inflight_entry[0]
                orig_wait = inflight_ev.wait
                attach_lock = threading.Lock()
                attached_count = 0
                all_attached = threading.Event()

                def _tracked_wait(timeout=None):
                    nonlocal attached_count
                    with attach_lock:
                        attached_count += 1
                        if attached_count >= len(threads) - 1:
                            all_attached.set()
                    return orig_wait(timeout=timeout)

                with patch.object(inflight_ev, "wait", side_effect=_tracked_wait):
                    for t in threads[1:]:
                        t.start()
                    self.assertTrue(all_attached.wait(timeout=2.0))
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

    def test_probe_nvidia_vram_metrics_nvml_unavailable_falls_back_to_nvidia_smi(self):
        hdp = local_sidecars.hardware_deep_probe
        smi_payload = {
            "available": True,
            "source": "nvidia-smi",
            "gpus": [
                {
                    "vendor": "amd",
                    "vram_total_mb": 24576.0,
                    "vram_used_mb": 1000.0,
                    "vram_free_mb": 23576.0,
                },
                {
                    "vendor": "nvidia",
                    "vram_total_mb": 8192.0,
                    "vram_used_mb": 2048.0,
                    "vram_free_mb": 6144.0,
                },
                {
                    "vendor": "nvidia",
                    "vram_total_mb": 16384.9,
                    "vram_used_mb": 4096.2,
                    "vram_free_mb": 12288.7,
                },
            ],
        }
        nvml_unavailable_cases = [
            {"return_value": None},
            {"side_effect": RuntimeError("nvml unavailable")},
            {
                "return_value": {
                    "available": False,
                    "source": "nvml",
                    "gpus": [],
                    "error": "no_nvidia_devices",
                }
            },
        ]
        for nvml_kwargs in nvml_unavailable_cases:
            with (
                patch.object(hdp.sys, "platform", "linux"),
                patch.object(
                    hdp, "_query_gpu_vram_via_nvml", **nvml_kwargs
                ) as mock_nvml,
                patch.object(
                    hdp, "_query_gpus_via_nvidia_smi", return_value=smi_payload
                ) as mock_smi,
            ):
                metrics = hdp.probe_nvidia_vram_metrics()
            self.assertEqual(
                metrics,
                {
                    "vram_total_mb": 16384,
                    "vram_used_mb": 4096,
                    "vram_free_mb": 12289,
                    "vram_used_pct": 25.0,
                },
            )
            self.assertEqual(mock_nvml.call_count, 1)
            self.assertEqual(mock_smi.call_count, 1)

        # Negative control: both NVML and nvidia-smi failing returns None cleanly
        with (
            patch.object(hdp.sys, "platform", "linux"),
            patch.object(
                hdp, "_query_gpu_vram_via_nvml", side_effect=OSError("no nvml")
            ),
            patch.object(
                hdp, "_query_gpus_via_nvidia_smi", side_effect=OSError("no smi")
            ),
        ):
            self.assertIsNone(hdp.probe_nvidia_vram_metrics())

        # Negative control: unsupported platform exits before invoking NVML or nvidia-smi
        with (
            patch.object(hdp.sys, "platform", "darwin"),
            patch.object(hdp, "_query_gpu_vram_via_nvml") as mock_nvml_mac,
            patch.object(hdp, "_query_gpus_via_nvidia_smi") as mock_smi_mac,
        ):
            self.assertIsNone(hdp.probe_nvidia_vram_metrics())
            mock_nvml_mac.assert_not_called()
            mock_smi_mac.assert_not_called()

    def test_probe_nvidia_vram_metrics_rejects_malformed_metrics_and_falls_back(self):
        hdp = local_sidecars.hardware_deep_probe
        malformed_payloads = [
            None,
            "not-a-dict",
            {"gpus": "not-a-list"},
            {"gpus": ["not-a-dict"]},
            {"gpus": [{"vendor": "amd", "vram_total_mb": 16384}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": None}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": True}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": 0}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": -8192}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": float("nan")}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": float("inf")}]},
            {"gpus": [{"vendor": "nvidia", "vram_total_mb": "invalid"}]},
        ]
        for bad in malformed_payloads:
            self.assertIsNone(hdp._extract_max_nvidia_vram_metrics(bad))

        # Partial malformed used/free derives the missing half when one side is finite
        derived_from_used = hdp._extract_max_nvidia_vram_metrics(
            {
                "gpus": [
                    {
                        "vendor": "nvidia",
                        "vram_total_mb": 8192,
                        "vram_used_mb": 2048,
                        "vram_free_mb": float("nan"),
                    }
                ]
            }
        )
        self.assertEqual(
            derived_from_used,
            {
                "vram_total_mb": 8192,
                "vram_used_mb": 2048,
                "vram_free_mb": 6144,
                "vram_used_pct": 25.0,
            },
        )
        both_malformed = hdp._extract_max_nvidia_vram_metrics(
            {
                "gpus": [
                    {
                        "vendor": "nvidia",
                        "vram_total_mb": 8192,
                        "vram_used_mb": "bad",
                        "vram_free_mb": -10,
                    }
                ]
            }
        )
        self.assertEqual(
            both_malformed,
            {
                "vram_total_mb": 8192,
                "vram_used_mb": None,
                "vram_free_mb": None,
                "vram_used_pct": 0.0,
            },
        )

        # Malformed NVML response triggers fallback to nvidia-smi
        smi_fallback = {
            "available": True,
            "source": "nvidia-smi",
            "gpus": [
                {
                    "vendor": "nvidia",
                    "vram_total_mb": 12288,
                    "vram_used_mb": 3072,
                    "vram_free_mb": 9216,
                }
            ],
        }
        with (
            patch.object(hdp.sys, "platform", "linux"),
            patch.object(
                hdp,
                "_query_gpu_vram_via_nvml",
                return_value={
                    "available": True,
                    "gpus": [
                        {"vendor": "nvidia", "vram_total_mb": float("nan")},
                        {"vendor": "nvidia", "vram_total_mb": True},
                    ],
                },
            ),
            patch.object(
                hdp, "_query_gpus_via_nvidia_smi", return_value=smi_fallback
            ) as mock_smi,
        ):
            metrics = hdp.probe_nvidia_vram_metrics()
        self.assertEqual(mock_smi.call_count, 1)
        self.assertEqual(
            metrics,
            {
                "vram_total_mb": 12288,
                "vram_used_mb": 3072,
                "vram_free_mb": 9216,
                "vram_used_pct": 25.0,
            },
        )

    def test_probe_nvidia_vram_metrics_nvidia_smi_fallback_subprocess_hardening(self):
        hdp = local_sidecars.hardware_deep_probe
        fake_smi = Path("/usr/bin/nvidia-smi")
        csv_out = (
            "0, NVIDIA GPU 0, 4096, 1024, 3072\n1, NVIDIA GPU 1, 8192, 4915, 3277\n"
        )
        fake_proc = MagicMock(returncode=0, stdout=csv_out, stderr="")
        with (
            patch.object(hdp.sys, "platform", "linux"),
            patch.object(hdp, "_query_gpu_vram_via_nvml", return_value=None),
            patch.object(hdp, "_SMI_CACHE", None),
            patch.object(hdp, "_SMI_CACHE_TS", 0.0),
            patch.object(hdp, "_resolve_trusted_linux_path", return_value=fake_smi),
            patch.object(hdp.subprocess, "run", return_value=fake_proc) as mock_run,
        ):
            m1 = hdp.probe_nvidia_vram_metrics()
            m2 = hdp.probe_nvidia_vram_metrics()

        self.assertEqual(
            m1,
            {
                "vram_total_mb": 8192,
                "vram_used_mb": 4915,
                "vram_free_mb": 3277,
                "vram_used_pct": 60.0,
            },
        )
        self.assertEqual(m2, m1)
        self.assertEqual(mock_run.call_count, 1)
        cmd = mock_run.call_args.args[0]
        self.assertIn("memory.total,memory.used,memory.free", cmd[1])
        self.assertIs(mock_run.call_args.kwargs.get("shell"), False)
        self.assertEqual(mock_run.call_args.kwargs.get("stdin"), hdp.subprocess.DEVNULL)

    def test_local_sidecars_adapters_parity_with_hardware_deep_probe_and_cache(self):
        hdp = local_sidecars.hardware_deep_probe
        mono = [3000.0]
        smi_payload = {
            "available": True,
            "source": "nvidia-smi",
            "gpus": [
                {
                    "vendor": "nvidia",
                    "vram_total_mb": 8192.0,
                    "vram_used_mb": 2048.0,
                    "vram_free_mb": 6144.0,
                }
            ],
        }
        local_sidecars.reset_nvidia_vram_probe_cache()
        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(local_sidecars.time, "monotonic", side_effect=lambda: mono[0]),
            patch.object(
                hdp, "_query_gpu_vram_via_nvml", return_value=None
            ) as mock_nvml,
            patch.object(
                hdp, "_query_gpus_via_nvidia_smi", return_value=smi_payload
            ) as mock_smi,
        ):
            expected = hdp.probe_nvidia_vram_metrics()
            self.assertEqual(mock_nvml.call_count, 1)
            self.assertEqual(mock_smi.call_count, 1)

            # All 3 local_sidecars adapters delegate to probe_nvidia_vram_metrics
            # and share one cached probe slot within positive TTL
            m = local_sidecars.detect_nvidia_vram_metrics()
            s = local_sidecars._detect_nvidia_vram_stats()
            mb = local_sidecars._detect_nvidia_vram_mb()

            self.assertEqual(m, expected)
            self.assertEqual(
                s,
                {
                    "vram_used_mb": expected["vram_used_mb"],
                    "vram_free_mb": expected["vram_free_mb"],
                    "vram_total_mb": expected["vram_total_mb"],
                },
            )
            self.assertEqual(mb, expected["vram_total_mb"])
            self.assertEqual(mock_nvml.call_count, 2)
            self.assertEqual(mock_smi.call_count, 2)

        # Negative control: GPU-less host via memory_optimizer._probe_vram_metrics()
        # probes NVML once and nvidia-smi once, then serves negative cache
        local_sidecars.reset_nvidia_vram_probe_cache()
        with (
            patch.object(local_sidecars.sys, "platform", "linux"),
            patch.object(local_sidecars.time, "monotonic", side_effect=lambda: mono[0]),
            patch.object(
                hdp, "_query_gpu_vram_via_nvml", return_value=None
            ) as mock_nvml2,
            patch.object(
                hdp, "_query_gpus_via_nvidia_smi", return_value=None
            ) as mock_smi2,
        ):
            empty1 = memory_optimizer._probe_vram_metrics()
            empty2 = memory_optimizer._probe_vram_metrics()
            self.assertIsNone(empty1["vram_total_mb"])
            self.assertEqual(empty1["vram_used_pct"], 0.0)
            self.assertEqual(empty2, empty1)
            self.assertEqual(mock_nvml2.call_count, 1)
            self.assertEqual(mock_smi2.call_count, 1)


class TestRuntimeLifecycleManager(unittest.TestCase):
    def test_explicit_state_transitions_and_wakeup(self):
        mgr = memory_optimizer.RuntimeLifecycleManager()
        self.assertEqual(mgr.state, "IDLE")

        v0 = mgr.version
        woke = threading.Event()
        waiting = threading.Event()
        orig_cond_wait = mgr._cond.wait

        def _tracked_cond_wait(timeout=None):
            waiting.set()
            return orig_cond_wait(timeout=timeout)

        def _waiter():
            v1 = mgr.wait_for_change(v0, timeout=2.0)
            if v1 > v0:
                woke.set()

        with patch.object(mgr._cond, "wait", side_effect=_tracked_cond_wait):
            t = threading.Thread(target=_waiter, daemon=True)
            t.start()
            self.assertTrue(waiting.wait(timeout=2.0))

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

    def test_get_snapshot_reuses_bounded_persistent_probe_pool(self):
        mgr = memory_optimizer.RuntimeLifecycleManager()
        self.assertIsNone(mgr._probe_pool)
        worker_tids: set[int] = set()
        tid_lock = threading.Lock()

        def _record_tid():
            with tid_lock:
                worker_tids.add(threading.get_ident())

        fake_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 9600.0,
            "memory_load_pct": 41.0,
            "page_avail_mb": 12000.0,
        }
        fake_sidecar = MagicMock()
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None

        def _fake_llama(timeout=0.35):
            _record_tid()
            return False

        fake_sidecar.is_llama_server_running.side_effect = _fake_llama

        def _fake_vram():
            _record_tid()
            return {
                "vram_total_mb": 8192,
                "vram_used_mb": 2048,
                "vram_free_mb": 6144,
                "vram_used_pct": 25.0,
            }

        def _fake_ollama(timeout=0.5):
            _record_tid()
            return []

        def _fake_top_apps(limit=4):
            _record_tid()
            return []

        try:
            with (
                patch.object(
                    memory_optimizer, "get_host_ram_stats", return_value=fake_ram
                ),
                patch.object(
                    memory_optimizer, "_probe_vram_metrics", side_effect=_fake_vram
                ),
                patch.object(
                    memory_optimizer,
                    "_probe_ollama_loaded_details",
                    side_effect=_fake_ollama,
                ),
                patch.object(
                    memory_optimizer,
                    "get_top_external_memory_consumers",
                    side_effect=_fake_top_apps,
                ),
            ):
                first_pool = None
                for i in range(60):
                    snap = mgr.get_snapshot(
                        sidecar_mgr=fake_sidecar, include_top_apps=(i >= 55)
                    )
                    self.assertEqual(snap["vram_total_mb"], 8192)
                    if first_pool is None:
                        first_pool = mgr._probe_pool
                        self.assertIsNotNone(first_pool)
                    else:
                        self.assertIs(mgr._probe_pool, first_pool)

            self.assertGreaterEqual(len(worker_tids), 1)
            self.assertLessEqual(
                len(worker_tids),
                4,
                f"Expected at most 4 persistent worker threads, got {len(worker_tids)}",
            )
        finally:
            mgr.shutdown_probe_pool(wait=True)
            self.assertIsNone(mgr._probe_pool)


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

            broadcaster = bridge_server._runtime_telemetry_broadcaster
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with bridge_server._RUNTIME_SSE_LOCK:
                    if bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS == 0:
                        break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                with broadcaster._cond:
                    broadcaster._cond.wait(timeout=min(0.05, remaining))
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

    def test_multi_client_runtime_stream_shares_single_producer_o1_snapshots(self):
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
        mo = bridge_server.memory_optimizer
        ls = mo.local_sidecars
        fake_sidecar = MagicMock()
        fake_sidecar.is_llama_server_running.return_value = False
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None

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
        with (
            patch.object(mo, "get_host_ram_stats", return_value=fake_ram),
            patch.object(ls, "detect_nvidia_vram_metrics", return_value=fake_vram),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(mo, "list_loaded_ollama_models_detailed", return_value=[]),
            patch.object(
                bridge_server._runtime_lifecycle_mgr,
                "get_snapshot",
                side_effect=_counting_get_snapshot,
            ),
        ):
            try:
                # Open 3 simultaneous runtime_stream clients
                for _ in range(3):
                    conn = http.client.HTTPConnection(
                        "127.0.0.1", self.port, timeout=10.0
                    )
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
                    conns.append((conn, resp))

                for _, resp in conns:
                    ev, snap = _read_sse_event(resp)
                    self.assertEqual(ev, "telemetry")
                    self.assertEqual(snap["state"], "IDLE")

                # All 3 clients must share a single O(1) initial snapshot
                with snap_lock:
                    initial_calls = snap_calls["n"]
                self.assertEqual(
                    initial_calls,
                    1,
                    f"Expected 1 shared initial snapshot for 3 clients, got {initial_calls}",
                )

                # Trigger one lifecycle transition -> all 3 clients receive it from O(1) snapshot
                bridge_server._runtime_lifecycle_mgr.mark_resident(
                    "qwen2.5-coder:7b", engine="ollama"
                )
                for _, resp in conns:
                    ev, snap = _read_sse_event(resp)
                    self.assertEqual(ev, "telemetry")
                    self.assertEqual(snap["state"], "RESIDENT")
                    self.assertEqual(snap["active_model"], "qwen2.5-coder:7b")

                with snap_lock:
                    after_transition_calls = snap_calls["n"]
                self.assertLessEqual(
                    after_transition_calls,
                    2,
                    f"Expected O(1) snapshots (<=2) across 3 clients, got {after_transition_calls}",
                )
            finally:
                for conn, resp in conns:
                    _close_conn(conn, resp)

            # Broadcaster must stop once all subscribers disconnect
            broadcaster = bridge_server._runtime_telemetry_broadcaster
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with bridge_server._RUNTIME_SSE_LOCK:
                    clients = bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS
                if clients == 0 and not broadcaster.is_running():
                    break
                worker = None
                with broadcaster._lock:
                    if broadcaster._subscribers == 0:
                        worker = broadcaster._worker
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if worker is not None and worker.is_alive():
                    worker.join(timeout=min(0.1, remaining))
                else:
                    with broadcaster._cond:
                        broadcaster._cond.wait(timeout=min(0.05, remaining))

            with bridge_server._RUNTIME_SSE_LOCK:
                self.assertEqual(bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS, 0)
            self.assertFalse(broadcaster.is_running())

            # Zero snapshots while 0 subscribers are connected
            with snap_lock:
                calls_at_stop = snap_calls["n"]
            mo.get_runtime_lifecycle_manager().wake_waiters()
            threading.Event().wait(timeout=0.1)
            with snap_lock:
                self.assertEqual(snap_calls["n"], calls_at_stop)

    def test_build_memory_status_payload_reuses_fresh_broadcaster_cache(self):
        fake_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 10240.0,
            "memory_load_pct": 37.5,
            "page_avail_mb": 12000.0,
        }
        fake_vram = {
            "vram_total_mb": 8192,
            "vram_used_mb": 2048,
            "vram_free_mb": 6144,
            "vram_used_pct": 25.0,
        }
        mo = bridge_server.memory_optimizer
        ls = mo.local_sidecars
        fake_sidecar = MagicMock()
        fake_sidecar.is_llama_server_running.return_value = False
        fake_sidecar._llama_proc = None
        fake_sidecar._sd_proc = None

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        resp = None
        with (
            patch.object(mo, "get_host_ram_stats", return_value=fake_ram),
            patch.object(ls, "detect_nvidia_vram_metrics", return_value=fake_vram),
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_sidecar
            ),
            patch.object(mo, "list_loaded_ollama_models_detailed", return_value=[]),
        ):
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
                # Drain initial telemetry event so broadcaster cache is populated
                while True:
                    line = resp.readline().decode("utf-8")
                    if not line or line.strip() == "":
                        break

                from desktop.bridge.controllers.diagnostics import (
                    build_memory_status_payload,
                )

                dummy_handler = object.__new__(PAIBridgeHandler)
                with patch.object(
                    mo,
                    "get_memory_optimizer_status",
                    wraps=mo.get_memory_optimizer_status,
                ) as spy_mem_status:
                    payload_cached = build_memory_status_payload(
                        dummy_handler, include_apps=False
                    )
                    self.assertTrue(payload_cached["success"])
                    self.assertEqual(payload_cached["vram_total_mb"], 8192)
                    self.assertEqual(payload_cached["vram_used_mb"], 2048)
                    self.assertEqual(
                        spy_mem_status.call_count,
                        0,
                        "include_apps=False should reuse fresh broadcaster cache",
                    )

                    # include_apps=True must bypass cache and probe directly
                    with patch.object(
                        mo, "get_top_external_memory_consumers", return_value=[]
                    ):
                        payload_apps = build_memory_status_payload(
                            dummy_handler, include_apps=True
                        )
                    self.assertTrue(payload_apps["success"])
                    self.assertEqual(spy_mem_status.call_count, 1)
            finally:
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

            broadcaster = bridge_server._runtime_telemetry_broadcaster
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if not broadcaster.is_running():
                    break
                worker = None
                with broadcaster._lock:
                    if broadcaster._subscribers == 0:
                        worker = broadcaster._worker
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if worker is not None and worker.is_alive():
                    worker.join(timeout=min(0.1, remaining))
                else:
                    with broadcaster._cond:
                        broadcaster._cond.wait(timeout=min(0.05, remaining))

            # Once broadcaster is inactive, include_apps=False probes fresh
            dummy_handler = object.__new__(PAIBridgeHandler)
            with patch.object(
                mo,
                "get_memory_optimizer_status",
                wraps=mo.get_memory_optimizer_status,
            ) as spy_mem_status:
                payload_fresh = build_memory_status_payload(
                    dummy_handler, include_apps=False
                )
                self.assertTrue(payload_fresh["success"])
                self.assertEqual(spy_mem_status.call_count, 1)


class TestHeaderPopoverAndResidencyUIContract(unittest.TestCase):
    def test_header_popover_uses_z_popover_token_and_safe_dom_rendering(self):
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        ui_dir = REPO_ROOT / "desktop" / "ui"
        style_css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in [ui_dir / "style.css", *sorted((ui_dir / "styles").rglob("*.css"))]
        )
        app_js = read_desktop_ui_js()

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


class TestRuntimeTelemetryVisibilityJS(unittest.TestCase):
    """Behavior tests for visibility-aware runtime telemetry stream in desktop/ui/app.js."""

    def test_visibility_hide_aborts_stream_and_show_reconnects(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in this environment")

        app_js = read_desktop_ui_js()
        sse_stream_js = (REPO_ROOT / "desktop" / "ui" / "sse_stream.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("function bindRuntimeTelemetryVisibility()", app_js)
        self.assertIn("registerVisibilityListener(", app_js)

        start_idx = app_js.index("function _isRuntimeWindowHidden()")
        end_idx = app_js.index(
            "// =========================================================================\n"
            "// Unified Header Model, Live VRAM Meter",
            start_idx,
        )
        runtime_stream_src = app_js[start_idx:end_idx]

        harness = f"""
const assert = require("assert");
const API_BASE = "http://127.0.0.1:8765";
let _memOptTimer = null;
let _runtimeSseController = null;
let _runtimeSseConnected = false;
let _runtimeSseReconnectAttempt = 0;
let _runtimeSseReconnectTimer = null;
let _runtimeSsePaused = false;
let _runtimeSseVisibilityBound = false;

let windowHidden = false;
const visibilityListeners = new Set();
const isAppWindowHidden = () => windowHidden;
const registerVisibilityListener = (fn) => {{
  visibilityListeners.add(fn);
  return () => visibilityListeners.delete(fn);
}};

const badges = [];
const appliedPayloads = [];
const fetchCalls = [];
let fallbackPollCalls = 0;

const updateRuntimeStreamBadge = (mode) => badges.push(mode);
const applyMemoryStatusPayload = (payload) => appliedPayloads.push(payload);
const renderRuntimeTelemetry = (payload) => appliedPayloads.push(payload);
const refreshMemoryOptimizerPill = async () => {{ fallbackPollCalls += 1; }};

const fetch = (url, opts) => {{
  const rec = {{ url, signal: opts.signal, aborted: false }};
  fetchCalls.push(rec);
  return new Promise((resolve) => {{
    const encoder = new TextEncoder();
    const frame = encoder.encode('event: telemetry\\ndata: {{"state":"IDLE","vram_total_mb":8192}}\\n\\n');
    let delivered = false;
    let pendingReject = null;
    opts.signal.addEventListener("abort", () => {{
      rec.aborted = true;
      if (pendingReject) {{
        const err = new Error("Aborted");
        err.name = "AbortError";
        pendingReject(err);
      }}
    }});
    resolve({{
      ok: true,
      status: 200,
      body: {{
        getReader: () => ({{
          read: () => {{
            if (!delivered) {{
              delivered = true;
              return Promise.resolve({{ done: false, value: frame }});
            }}
            return new Promise((_, reject) => {{
              pendingReject = reject;
              if (opts.signal.aborted) {{
                const err = new Error("Aborted");
                err.name = "AbortError";
                reject(err);
              }}
            }});
          }},
        }}),
      }},
    }});
  }});
}};

{sse_stream_js}

{runtime_stream_src}

(async () => {{
  bindRuntimeTelemetryVisibility();
  assert.strictEqual(visibilityListeners.size, 1);

  // 1. Visible startup connects to /api/system/runtime_stream and receives live telemetry
  connectRuntimeTelemetryStream();
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, API_BASE + "/api/system/runtime_stream");
  assert.strictEqual(_runtimeSseConnected, true);
  assert.strictEqual(appliedPayloads.length, 1);
  assert.ok(badges.includes("connecting"));
  assert.strictEqual(badges[badges.length - 1], "live");

  // 2. Window hidden -> aborts stream, clears timers, zero fallback polls or reconnects
  windowHidden = true;
  for (const fn of visibilityListeners) fn(true, "tauri");
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(fetchCalls[0].aborted, true);
  assert.strictEqual(_runtimeSseConnected, false);
  assert.strictEqual(_runtimeSseController, null);
  assert.strictEqual(_runtimeSseReconnectTimer, null);
  assert.strictEqual(_memOptTimer, null);

  // Calling fallback/reconnect/connect while hidden must be a no-op
  startRuntimePollingFallback();
  scheduleRuntimeSseReconnect();
  await connectRuntimeTelemetryStream();
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fallbackPollCalls, 0);
  assert.strictEqual(_runtimeSseReconnectTimer, null);
  assert.strictEqual(_memOptTimer, null);

  // 3. Window shown -> reconnects immediately and resumes live updates
  windowHidden = false;
  for (const fn of visibilityListeners) fn(false, "tauri");
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(fetchCalls.length, 2);
  assert.strictEqual(_runtimeSseConnected, true);
  assert.strictEqual(appliedPayloads.length, 2);
  assert.strictEqual(badges[badges.length - 1], "live");

  // Clean up
  disconnectRuntimeTelemetryStream({{ paused: true }});
  assert.strictEqual(fetchCalls[1].aborted, true);
  console.log("OK");
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(
            [node_bin, "-e", harness],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node JS visibility test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
