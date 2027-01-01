"""Unit, integration, and security negative-control tests for per-model GGUF load settings (T140)."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        from research.tests import _bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402
from research import (  # noqa: E402
    config,
    local_sidecars,
    memory_optimizer,
    model_resource_manager,
)
from research.model_resource_manager import ModelArchSpec  # noqa: E402


def _make_sample_hw(
    vram_free_mb: int = 8192, vram_total_mb: int = 8192, ram_free_mb: int = 16384
):
    return {
        "platform": "Linux",
        "os_name": "Linux",
        "memory": {
            "total_phys_mb": 32768,
            "avail_phys_mb": ram_free_mb,
            "avail_commit_mb": ram_free_mb,
            "ram_total_mb": 32768,
            "ram_free_mb": ram_free_mb,
            "unified_memory": False,
        },
        "cpu": {
            "physical_cores": 8,
            "logical_cores": 16,
            "cores_physical": 8,
            "cores_logical": 16,
        },
        "gpu": {
            "gpus": [
                {
                    "vendor": "nvidia",
                    "name": "Test RTX 4060",
                    "vram_total_mb": vram_total_mb,
                    "vram_free_mb": vram_free_mb,
                    "vram_used_mb": max(0, vram_total_mb - vram_free_mb),
                    "has_cuda": True,
                    "backend": "cuda",
                }
            ]
        },
        "recommended_backend": "cuda",
    }


def _make_sample_arch(num_layers: int = 32, native_ctx: int = 32768) -> ModelArchSpec:
    return ModelArchSpec(
        model_id="qwen2.5-7b.gguf",
        arch="qwen2",
        num_layers=num_layers,
        num_full_attn_layers=num_layers,
        num_kv_heads=8,
        head_dim=128,
        native_ctx=native_ctx,
        params_b=7.0,
        source="gguf_header",
    )


class TestConfigModelLoadSettings(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cfg = os.environ.get("PAI_CONFIG_DIR")
        os.environ["PAI_CONFIG_DIR"] = self._tmp.name

    def tearDown(self):
        if self._orig_cfg is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._orig_cfg
        self._tmp.cleanup()

    def test_roundtrip_and_effective_resolvers(self):
        cfg = {
            "hw_resource_profile": "max_speed",
            "default_idle_ttl_minutes": 15,
            "default_auto_evict": False,
            "model_load_configs": {
                "tokenizer-auth-7b-q4_k_m.gguf": {
                    "ctx_size": 8192,
                    "n_gpu_layers": 28,
                    "kv_cache_k": "q8_0",
                    "kv_cache_v": "q4_0",
                    "flash_attention": True,
                    "offload_kv_cache_to_gpu": True,
                    "idle_ttl_minutes": 0,
                    "auto_evict": True,
                }
            },
        }
        config.save_user_config(cfg)
        loaded = config.load_user_config()
        self.assertEqual(loaded["default_idle_ttl_minutes"], 15)
        self.assertIs(loaded["default_auto_evict"], False)
        self.assertEqual(config.get_saved_hw_resource_profile(), "max_speed")

        entry = config.get_model_load_config("tokenizer-auth-7b-q4_k_m.gguf")
        self.assertEqual(entry["ctx_size"], 8192)
        self.assertEqual(entry["kv_cache_k"], "q8_0")
        self.assertEqual(entry["kv_cache_v"], "q4_0")
        # Per-model TTL=0 -> Never (0.0s); other model inherits global default 15m -> 900.0s
        self.assertEqual(
            config.get_effective_idle_ttl_seconds("tokenizer-auth-7b-q4_k_m.gguf"), 0.0
        )
        self.assertEqual(
            config.get_effective_idle_ttl_seconds("other-model.gguf"), 900.0
        )
        # Per-model auto_evict=True overrides global default False
        self.assertTrue(
            config.get_effective_auto_evict("tokenizer-auth-7b-q4_k_m.gguf")
        )
        self.assertFalse(config.get_effective_auto_evict("other-model.gguf"))

    def test_negative_controls_reject_unknown_keys_secrets_and_invalid_values(self):
        # Unknown key inside per-model entry (T26)
        with self.assertRaises(ValueError):
            config.save_user_config(
                {"model_load_configs": {"m.gguf": {"shell_cmd": "whoami"}}}
            )

        # Secret value inside per-model entry (T22)
        with self.assertRaises(ValueError):
            config.save_user_config(
                {"model_load_configs": {"m.gguf": {"kv_cache_k": "sk-" + "a" * 32}}}
            )

        # Unsupported KV dtype (CLI injection attempt)
        ok_kv, err_kv = config.validate_model_load_config_entry(
            {"kv_cache_k": "f16 --host 0.0.0.0"}
        )
        self.assertFalse(ok_kv)
        self.assertTrue(err_kv)

        # Boolean passed where integer expected
        ok_b1, _ = config.validate_model_load_config_entry({"ctx_size": True})
        self.assertFalse(ok_b1)
        ok_b2, _ = config.validate_model_load_config_entry({"idle_ttl_minutes": False})
        self.assertFalse(ok_b2)

        # Out-of-range idle TTL
        ok_neg, _ = config.validate_model_load_config_entry({"idle_ttl_minutes": -5})
        self.assertFalse(ok_neg)
        ok_big, _ = config.validate_model_load_config_entry(
            {"idle_ttl_minutes": config.MAX_IDLE_TTL_MINUTES + 1}
        )
        self.assertFalse(ok_big)


class TestResourceManagerOverrides(unittest.TestCase):
    def test_clamping_and_kv_quant_and_offload_behavior(self):
        hw = _make_sample_hw(vram_free_mb=8192, vram_total_mb=8192)
        arch = _make_sample_arch(num_layers=32, native_ctx=32768)

        with patch.object(
            model_resource_manager, "resolve_model_arch", return_value=arch
        ):
            # Clamping ctx_size > native_ctx and n_gpu_layers > num_layers
            clamped = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=hw,
                profile="auto_balanced",
                overrides={"ctx_size": 999999, "n_gpu_layers": 500},
            )
            self.assertEqual(clamped["recommended_ctx_size"], 32768)
            self.assertEqual(clamped["offload_layers_actual"], 32)
            self.assertTrue(clamped["has_custom_override"])

            # Lower clamp
            clamped_low = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=hw,
                profile="auto_balanced",
                overrides={"ctx_size": 10, "n_gpu_layers": -5},
            )
            self.assertEqual(clamped_low["recommended_ctx_size"], 512)
            self.assertEqual(clamped_low["offload_layers_actual"], 0)

            # Separate K/V quantization sizing
            p_f16 = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=hw,
                profile="auto_balanced",
                overrides={
                    "ctx_size": 16384,
                    "n_gpu_layers": 32,
                    "kv_cache_k": "f16",
                    "kv_cache_v": "f16",
                    "offload_kv_cache_to_gpu": True,
                },
            )
            p_mix = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=hw,
                profile="auto_balanced",
                overrides={
                    "ctx_size": 16384,
                    "n_gpu_layers": 32,
                    "kv_cache_k": "q8_0",
                    "kv_cache_v": "q4_0",
                    "offload_kv_cache_to_gpu": True,
                },
            )
            p_q4 = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=hw,
                profile="auto_balanced",
                overrides={
                    "ctx_size": 16384,
                    "n_gpu_layers": 32,
                    "kv_cache_k": "q4_0",
                    "kv_cache_v": "q4_0",
                    "offload_kv_cache_to_gpu": True,
                },
            )
            self.assertGreater(p_f16["kv_cache_gb"], p_mix["kv_cache_gb"])
            self.assertGreater(p_mix["kv_cache_gb"], p_q4["kv_cache_gb"])
            self.assertEqual(p_mix["kv_cache_k"], "q8_0")
            self.assertEqual(p_mix["kv_cache_v"], "q4_0")

            # Turning off KV GPU offload shifts KV cache to RAM
            p_ram_kv = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=hw,
                profile="auto_balanced",
                overrides={
                    "ctx_size": 16384,
                    "n_gpu_layers": 32,
                    "kv_cache_k": "f16",
                    "kv_cache_v": "f16",
                    "offload_kv_cache_to_gpu": False,
                    "flash_attention": False,
                },
            )
            self.assertFalse(p_ram_kv["kv_on_gpu"])
            self.assertGreater(p_ram_kv["kv_cache_gb"], 0.0)
            self.assertLess(p_ram_kv["vram_used_est_gb"], p_f16["vram_used_est_gb"])
            self.assertFalse(p_ram_kv["flash_attention"])

    def test_invalid_kv_dtype_raises_value_error(self):
        hw = _make_sample_hw()
        arch = _make_sample_arch()
        with (
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=arch
            ),
            self.assertRaises(ValueError),
        ):
            model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf", 4.5, hw_snapshot=hw, overrides={"kv_cache_k": "q2_k"}
            )

    def test_insufficient_vram_negative_control_flags_spillover_and_low_headroom(self):
        # 2 GB VRAM GPU (1.5 GB free) and 2 GB free RAM cannot fit a 4.5 GB 7B model on GPU
        tight_hw = _make_sample_hw(
            vram_free_mb=1536, vram_total_mb=2048, ram_free_mb=2048
        )
        arch = _make_sample_arch(num_layers=32, native_ctx=32768)
        with patch.object(
            model_resource_manager, "resolve_model_arch", return_value=arch
        ):
            forced_gpu = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=tight_hw,
                profile="auto_balanced",
                overrides={
                    "ctx_size": 16384,
                    "n_gpu_layers": 32,
                    "kv_cache_k": "f16",
                    "kv_cache_v": "f16",
                    "offload_kv_cache_to_gpu": True,
                },
            )
            self.assertEqual(forced_gpu["fit_mode"], "LOW_HEADROOM_WARN")
            self.assertTrue(forced_gpu["vram_spillover_risk"])
            self.assertGreater(forced_gpu["vram_used_est_gb"], 1.5)
            self.assertNotEqual(forced_gpu["fit_mode"], "GPU_FULL")

            # Also verify zero-VRAM host with insufficient RAM cannot report GPU_FULL
            no_vram_hw = _make_sample_hw(
                vram_free_mb=0, vram_total_mb=0, ram_free_mb=1024
            )
            no_vram_res = model_resource_manager.solve_optimal_runtime_profile(
                "qwen2.5-7b.gguf",
                4.5,
                hw_snapshot=no_vram_hw,
                profile="auto_balanced",
                overrides={"ctx_size": 8192, "n_gpu_layers": 32},
            )
            self.assertEqual(no_vram_res["fit_mode"], "LOW_HEADROOM_WARN")
            self.assertNotEqual(no_vram_res["fit_mode"], "GPU_FULL")


class TestSidecarRuntimeLoadSettings(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cfg = os.environ.get("PAI_CONFIG_DIR")
        os.environ["PAI_CONFIG_DIR"] = self._tmp.name

    def tearDown(self):
        if self._orig_cfg is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._orig_cfg
        self._tmp.cleanup()

    def test_ensure_llama_server_wires_per_model_flags_and_force_restart(self):
        gguf_path = Path(self._tmp.name) / "qwen-test.gguf"
        gguf_path.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 0, 0))
        fake_bin = Path(self._tmp.name) / "llama-server"
        fake_bin.write_bytes(b"bin")

        config.save_user_config(
            {
                "hw_resource_profile": "max_speed",
                "model_load_configs": {
                    "qwen-test.gguf": {
                        "ctx_size": 8192,
                        "n_gpu_layers": 20,
                        "kv_cache_k": "q8_0",
                        "kv_cache_v": "q4_0",
                        "flash_attention": False,
                        "offload_kv_cache_to_gpu": False,
                    }
                },
            }
        )

        mgr = local_sidecars.SidecarRuntimeManager()
        spawned_cmds = []

        class _FakeProc:
            def __init__(self, pid: int):
                self.pid = pid
                self._terminated = False

            def poll(self):
                return 0 if self._terminated else None

            def terminate(self):
                self._terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self._terminated = True

        pid_counter = {"n": 1000}

        def _fake_popen(cmd, **kwargs):
            spawned_cmds.append(list(cmd))
            pid_counter["n"] += 1
            return _FakeProc(pid_counter["n"])

        with (
            patch.object(
                local_sidecars, "find_llama_server_binary", return_value=fake_bin
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=_make_sample_hw(),
            ),
            patch.object(
                model_resource_manager,
                "resolve_model_arch",
                return_value=_make_sample_arch(),
            ),
            patch.object(
                memory_optimizer,
                "prepare_memory_for_engine",
                return_value={"ok": True, "auto_evict_skipped": False},
            ) as mock_prep,
            patch.object(local_sidecars.subprocess, "Popen", side_effect=_fake_popen),
            patch.object(
                mgr,
                "is_llama_server_running",
                side_effect=lambda timeout=0.8: mgr._llama_proc is not None,
            ),
            patch.object(mgr, "_start_idle_reaper", return_value=None),
        ):
            ok, msg = mgr.ensure_llama_server(model_path=gguf_path)
            self.assertTrue(ok, msg)
            self.assertEqual(len(spawned_cmds), 1)
            cmd = spawned_cmds[0]
            self.assertIn("--ctx-size", cmd)
            self.assertEqual(cmd[cmd.index("--ctx-size") + 1], "8192")
            self.assertIn("-ngl", cmd)
            self.assertEqual(cmd[cmd.index("-ngl") + 1], "20")
            self.assertIn("--cache-type-k", cmd)
            self.assertEqual(cmd[cmd.index("--cache-type-k") + 1], "q8_0")
            self.assertIn("--cache-type-v", cmd)
            self.assertEqual(cmd[cmd.index("--cache-type-v") + 1], "q4_0")
            self.assertIn("--flash-attn", cmd)
            self.assertEqual(cmd[cmd.index("--flash-attn") + 1], "off")
            self.assertIn("--no-kv-offload", cmd)
            self.assertEqual(mgr._loaded_model_name, "qwen-test.gguf")
            mock_prep.assert_called_once()
            self.assertEqual(
                mock_prep.call_args.kwargs.get("target_model"), "qwen-test.gguf"
            )

            # Without force_restart, same model reuses running process
            ok2, _ = mgr.ensure_llama_server(model_path=gguf_path, force_restart=False)
            self.assertTrue(ok2)
            self.assertEqual(len(spawned_cmds), 1)

            # With force_restart=True, restarts and picks up updated config
            config.save_user_config(
                {
                    "hw_resource_profile": "auto_balanced",
                    "model_load_configs": {
                        "qwen-test.gguf": {
                            "ctx_size": 4096,
                            "n_gpu_layers": 16,
                            "kv_cache_k": "f16",
                            "kv_cache_v": "f16",
                            "flash_attention": True,
                            "offload_kv_cache_to_gpu": True,
                        }
                    },
                }
            )
            ok3, _ = mgr.ensure_llama_server(model_path=gguf_path, force_restart=True)
            self.assertTrue(ok3)
            self.assertEqual(len(spawned_cmds), 2)
            cmd2 = spawned_cmds[1]
            self.assertEqual(cmd2[cmd2.index("--ctx-size") + 1], "4096")
            self.assertEqual(cmd2[cmd2.index("-ngl") + 1], "16")
            self.assertEqual(cmd2[cmd2.index("--flash-attn") + 1], "on")
            self.assertNotIn("--no-kv-offload", cmd2)

    def test_dynamic_idle_reaper_respects_ttl_and_never(self):
        mgr = local_sidecars.SidecarRuntimeManager()
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        mgr._llama_proc = fake_proc
        mgr._loaded_model_name = "sticky-model.gguf"
        mgr._last_llama_used_ts = time.time() - 3600.0

        # TTL = 0 (Never) -> must NOT reap even after 1 hour idle
        config.save_user_config(
            {"model_load_configs": {"sticky-model.gguf": {"idle_ttl_minutes": 0}}}
        )
        reaped = mgr._reap_idle_llama_once()
        self.assertFalse(reaped)
        self.assertIsNotNone(mgr._llama_proc)

        # TTL = 5 minutes -> idle 1 hour -> MUST reap
        config.save_user_config(
            {"model_load_configs": {"sticky-model.gguf": {"idle_ttl_minutes": 5}}}
        )
        reaped2 = mgr._reap_idle_llama_once()
        self.assertTrue(reaped2)
        self.assertIsNone(mgr._llama_proc)

    def test_runtime_admission_insufficient_vram_negative_control(self):
        gguf_path = Path(self._tmp.name) / "oversized-7b.gguf"
        gguf_path.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 0, 0))
        config.save_user_config(
            {
                "hw_resource_profile": "max_speed",
                "model_load_configs": {
                    "oversized-7b.gguf": {
                        "ctx_size": 16384,
                        "n_gpu_layers": 32,
                        "kv_cache_k": "f16",
                        "kv_cache_v": "f16",
                        "offload_kv_cache_to_gpu": True,
                    }
                },
            }
        )
        tight_hw = _make_sample_hw(
            vram_free_mb=1024, vram_total_mb=2048, ram_free_mb=1536
        )
        with (
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=tight_hw,
            ),
            patch.object(
                model_resource_manager,
                "resolve_model_arch",
                return_value=_make_sample_arch(num_layers=32, native_ctx=32768),
            ),
        ):
            adm = local_sidecars.check_runtime_admission(
                "oversized-7b.gguf",
                size_gb=4.5,
                gguf_path=gguf_path,
            )
            self.assertFalse(adm["allowed"])
            self.assertEqual(adm["fit_mode"], "LOW_HEADROOM_WARN")
            self.assertTrue(adm["vram_spillover_risk"])
            self.assertTrue(adm["has_custom_override"])
            self.assertTrue(adm.get("reason"))


class TestMemoryOptimizerAutoEvict(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cfg = os.environ.get("PAI_CONFIG_DIR")
        os.environ["PAI_CONFIG_DIR"] = self._tmp.name

    def tearDown(self):
        if self._orig_cfg is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._orig_cfg
        self._tmp.cleanup()

    def test_auto_evict_false_skips_cross_engine_but_preserves_manual_eject(self):
        fake_mgr = MagicMock()
        fake_mgr.is_llama_server_running.return_value = True
        fake_mgr.stop_llama_server.return_value = True
        with patch.object(
            memory_optimizer,
            "evict_ollama_loaded_models",
            return_value=["llama3"],
        ) as mock_ollama:
            # Cross-engine switch with auto_evict=False skips eviction
            res_skip = memory_optimizer.prepare_memory_for_engine(
                "llama.cpp", sidecar_mgr=fake_mgr, auto_evict=False
            )
            self.assertTrue(res_skip["auto_evict_skipped"])
            mock_ollama.assert_not_called()
            fake_mgr.stop_llama_server.assert_not_called()

            # Explicit manual eject STILL evicts even when auto_evict=False
            res_manual = memory_optimizer.prepare_memory_for_engine(
                "manual", sidecar_mgr=fake_mgr, auto_evict=False
            )
            self.assertFalse(res_manual["auto_evict_skipped"])
            mock_ollama.assert_called_once()
            fake_mgr.stop_llama_server.assert_called_once()

            mock_ollama.reset_mock()
            fake_mgr.stop_llama_server.reset_mock()

            # Explicit stop_all_sidecars=True STILL evicts even when auto_evict=False
            res_all = memory_optimizer.prepare_memory_for_engine(
                "ollama",
                sidecar_mgr=fake_mgr,
                stop_all_sidecars=True,
                auto_evict=False,
            )
            self.assertFalse(res_all["auto_evict_skipped"])
            fake_mgr.stop_llama_server.assert_called_once()


class TestBridgeModelLoadConfigEndpoints(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cfg = os.environ.get("PAI_CONFIG_DIR")
        os.environ["PAI_CONFIG_DIR"] = self._tmp.name
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self._orig_cfg is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._orig_cfg
        self._tmp.cleanup()

    def _request(
        self, method: str, path: str, body: dict | None = None, auth: bool = True
    ):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if auth:
            headers["X-PAI-Token"] = PAI_BRIDGE_TOKEN
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return err.code, parsed

    def test_unauthenticated_requests_rejected_403(self):
        status_get, _ = self._request(
            "GET", "/api/models/load_config?model=test.gguf", auth=False
        )
        self.assertEqual(status_get, 403)
        status_post, _ = self._request(
            "POST", "/api/models/load_config", body={"model": "test.gguf"}, auth=False
        )
        self.assertEqual(status_post, 403)

    def test_get_preview_save_clamp_reject_invalid_and_reset(self):
        fake_arch = _make_sample_arch(num_layers=32, native_ctx=32768)
        fake_hw = _make_sample_hw(vram_free_mb=8192, vram_total_mb=8192)
        with (
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=True
            ) as mock_preload,
        ):
            # 1. GET live preview with query params (does not save or restart)
            q = urllib.parse.urlencode(
                {
                    "model": "qwen2.5-7b.gguf",
                    "ctx_size": 8192,
                    "n_gpu_layers": 24,
                    "kv_cache_k": "q8_0",
                    "kv_cache_v": "q4_0",
                    "flash_attention": "false",
                    "offload_kv_cache_to_gpu": "true",
                }
            )
            st, data = self._request("GET", f"/api/models/load_config?{q}")
            self.assertEqual(st, 200, data)
            self.assertTrue(data["success"])
            self.assertFalse(data["has_custom_override"])
            self.assertEqual(data["effective"]["ctx_size"], 8192)
            self.assertEqual(data["effective"]["n_gpu_layers"], 24)
            self.assertEqual(data["effective"]["kv_cache_k"], "q8_0")
            self.assertEqual(data["effective"]["kv_cache_v"], "q4_0")
            self.assertFalse(data["effective"]["flash_attention"])
            self.assertIn("vram_used_est_gb", data["fit"])
            mock_preload.assert_not_called()

            # 2. POST invalid KV dtype -> 400 negative control
            st_bad, bad_data = self._request(
                "POST",
                "/api/models/load_config",
                body={
                    "model": "qwen2.5-7b.gguf",
                    "overrides": {"kv_cache_k": "invalid_quant"},
                },
            )
            self.assertEqual(st_bad, 400, bad_data)

            # 3. POST valid overrides with out-of-range ctx_size & n_gpu_layers -> clamped & saved
            st_save, saved = self._request(
                "POST",
                "/api/models/load_config",
                body={
                    "model": "qwen2.5-7b.gguf",
                    "overrides": {
                        "ctx_size": 1000000,
                        "n_gpu_layers": 999,
                        "kv_cache_k": "q4_0",
                        "kv_cache_v": "q4_0",
                        "flash_attention": True,
                        "offload_kv_cache_to_gpu": True,
                        "idle_ttl_minutes": 30,
                        "auto_evict": False,
                    },
                    "reload": False,
                },
            )
            self.assertEqual(st_save, 200, saved)
            self.assertTrue(saved["has_custom_override"])
            self.assertEqual(saved["saved_override"]["ctx_size"], 32768)
            self.assertEqual(saved["saved_override"]["n_gpu_layers"], 32)
            self.assertEqual(saved["effective"]["idle_ttl_minutes"], 30)
            self.assertFalse(saved["effective"]["auto_evict"])
            mock_preload.assert_not_called()

            # 4. POST with reload=True triggers _start_async_model_preload(..., force_restart=True)
            st_reload, _ = self._request(
                "POST",
                "/api/models/load_config",
                body={
                    "model": "qwen2.5-7b.gguf",
                    "overrides": {"ctx_size": 4096},
                    "reload": True,
                },
            )
            self.assertEqual(st_reload, 200)
            mock_preload.assert_called_once()
            self.assertTrue(mock_preload.call_args.kwargs.get("force_restart"))

            # 5. POST reset=True removes per-model override
            st_reset, reset_data = self._request(
                "POST",
                "/api/models/load_config",
                body={"model": "qwen2.5-7b.gguf", "reset": True},
            )
            self.assertEqual(st_reset, 200, reset_data)
            self.assertFalse(reset_data["has_custom_override"])
            self.assertEqual(reset_data["saved_override"], {})

    def test_bridge_invalid_settings_negative_controls(self):
        fake_arch = _make_sample_arch(num_layers=32, native_ctx=32768)
        fake_hw = _make_sample_hw(vram_free_mb=8192, vram_total_mb=8192)
        with (
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=True
            ) as mock_preload,
        ):
            # GET negative controls: invalid query params & model traversal
            bad_get_queries = [
                {"model": "../escape.gguf"},
                {"model": "qwen2.5-7b.gguf", "ctx_size": "not-an-int"},
                {"model": "qwen2.5-7b.gguf", "n_gpu_layers": "3.5"},
                {"model": "qwen2.5-7b.gguf", "kv_cache_k": "f16 --host 0.0.0.0"},
                {"model": "qwen2.5-7b.gguf", "kv_cache_v": "q2_k"},
                {"model": "qwen2.5-7b.gguf", "flash_attention": "maybe"},
            ]
            for qp in bad_get_queries:
                qs = urllib.parse.urlencode(qp)
                st, payload = self._request("GET", f"/api/models/load_config?{qs}")
                self.assertEqual(st, 400, (qp, payload))
                self.assertFalse(payload.get("success", True))

            # POST negative controls: unknown keys, bool-as-int, bad TTL, bad bools, bad defaults
            bad_post_bodies = [
                {"model": "../escape.gguf", "config": {"ctx_size": 4096}},
                {"model": "qwen2.5-7b.gguf", "config": {"shell_cmd": "whoami"}},
                {"model": "qwen2.5-7b.gguf", "config": {"ctx_size": True}},
                {"model": "qwen2.5-7b.gguf", "config": {"n_gpu_layers": False}},
                {"model": "qwen2.5-7b.gguf", "config": {"idle_ttl_minutes": -1}},
                {
                    "model": "qwen2.5-7b.gguf",
                    "config": {"idle_ttl_minutes": config.MAX_IDLE_TTL_MINUTES + 1},
                },
                {"model": "qwen2.5-7b.gguf", "config": {"idle_ttl_minutes": True}},
                {"model": "qwen2.5-7b.gguf", "config": {"flash_attention": "yes"}},
                {"model": "qwen2.5-7b.gguf", "config": {"auto_evict": "no"}},
                {"defaults": {"idle_ttl_minutes": -5}},
                {"defaults": {"auto_evict": "true"}},
            ]
            for body in bad_post_bodies:
                st, payload = self._request(
                    "POST", "/api/models/load_config", body=body
                )
                self.assertEqual(st, 400, (body, payload))
                self.assertFalse(payload.get("success", True))

            # None of the invalid requests should persist overrides or trigger a reload
            self.assertEqual(config.get_model_load_config("qwen2.5-7b.gguf"), {})
            mock_preload.assert_not_called()

    def test_bridge_insufficient_vram_preview_negative_control(self):
        fake_arch = _make_sample_arch(num_layers=32, native_ctx=32768)
        tight_hw = _make_sample_hw(
            vram_free_mb=1536, vram_total_mb=2048, ram_free_mb=2048
        )
        with (
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                return_value=(None, 4.5),
            ),
            patch.object(
                model_resource_manager, "resolve_model_arch", return_value=fake_arch
            ),
            patch.object(
                bridge_server.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=tight_hw,
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=True
            ) as mock_preload,
        ):
            qs = urllib.parse.urlencode(
                {
                    "model": "qwen2.5-7b.gguf",
                    "ctx_size": 16384,
                    "n_gpu_layers": 32,
                    "kv_cache_k": "f16",
                    "kv_cache_v": "f16",
                    "offload_kv_cache_to_gpu": "true",
                }
            )
            st, data = self._request("GET", f"/api/models/load_config?{qs}")
            self.assertEqual(st, 200, data)
            self.assertTrue(data["success"])
            self.assertEqual(data["fit"]["fit_mode"], "LOW_HEADROOM_WARN")
            self.assertTrue(data["fit"]["vram_spillover_risk"])
            self.assertGreater(data["fit"]["vram_used_est_gb"], 1.5)
            mock_preload.assert_not_called()


def _pack_gguf_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_test_gguf(
    path: Path,
    kv_entries: list[tuple[str, int, Any]],
    pad_bytes: int = 0,
) -> Path:
    """Writes a minimal valid GGUF v3 binary file with typed KV metadata."""
    parts = [struct.pack("<4sIQQ", b"GGUF", 3, 0, len(kv_entries))]
    for key, vtype, val in kv_entries:
        parts.append(_pack_gguf_string(key))
        parts.append(struct.pack("<I", vtype))
        if vtype == 4:  # UINT32
            parts.append(struct.pack("<I", int(val)))
        elif vtype == 8:  # STRING
            parts.append(_pack_gguf_string(str(val)))
        elif vtype == 9:  # ARRAY of STRING
            items = list(val)
            parts.append(struct.pack("<IQ", 8, len(items)))
            for item in items:
                parts.append(_pack_gguf_string(str(item)))
        else:
            raise ValueError(f"Unsupported test GGUF vtype {vtype}")
    if pad_bytes > 0:
        parts.append(b"\x00" * pad_bytes)
    path.write_bytes(b"".join(parts))
    return path


class TestSpeculativeDecodingBackend(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cfg = os.environ.get("PAI_CONFIG_DIR")
        os.environ["PAI_CONFIG_DIR"] = self._tmp.name
        self._models_dir = Path(self._tmp.name) / "models"
        self._models_dir.mkdir(parents=True, exist_ok=True)
        model_resource_manager._GGUF_METADATA_CACHE.clear()

    def tearDown(self):
        if self._orig_cfg is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._orig_cfg
        self._tmp.cleanup()

    def _build_model_pair(self):
        target_p = _write_test_gguf(
            self._models_dir / "qwen2.5-14b-q4_k_m.gguf",
            [
                ("general.architecture", 8, "qwen2"),
                ("general.name", 8, "Qwen2.5-14B-Instruct"),
                ("qwen2.block_count", 4, 48),
                ("qwen2.context_length", 4, 32768),
                ("qwen2.attention.head_count", 4, 40),
                ("qwen2.attention.head_count_kv", 4, 8),
                ("qwen2.embedding_length", 4, 5120),
                ("tokenizer.ggml.model", 8, "gpt2"),
                ("tokenizer.ggml.pre", 8, "qwen2"),
                ("tokenizer.ggml.bos_token_id", 4, 0),
                ("tokenizer.ggml.eos_token_id", 4, 151645),
                ("tokenizer.ggml.tokens", 9, [f"t{i}" for i in range(64)]),
            ],
            pad_bytes=8192,
        )
        draft_ok = _write_test_gguf(
            self._models_dir / "qwen2.5-0.5b-q8_0.gguf",
            [
                ("general.architecture", 8, "qwen2"),
                ("general.name", 8, "Qwen2.5-0.5B-Instruct"),
                ("qwen2.block_count", 4, 24),
                ("qwen2.context_length", 4, 32768),
                ("qwen2.attention.head_count", 4, 14),
                ("qwen2.attention.head_count_kv", 4, 2),
                ("qwen2.embedding_length", 4, 896),
                ("tokenizer.ggml.model", 8, "gpt2"),
                ("tokenizer.ggml.pre", 8, "qwen2"),
                ("tokenizer.ggml.bos_token_id", 4, 0),
                ("tokenizer.ggml.eos_token_id", 4, 151645),
                ("tokenizer.ggml.tokens", 9, [f"t{i}" for i in range(64)]),
            ],
            pad_bytes=1024,
        )
        draft_mismatch = _write_test_gguf(
            self._models_dir / "llama-3.2-1b-q4_k_m.gguf",
            [
                ("general.architecture", 8, "llama"),
                ("llama.block_count", 4, 16),
                ("llama.context_length", 4, 8192),
                ("llama.attention.head_count", 4, 32),
                ("llama.attention.head_count_kv", 4, 8),
                ("llama.embedding_length", 4, 2048),
                ("tokenizer.ggml.model", 8, "llama"),
                ("tokenizer.ggml.pre", 8, "llama-bpe"),
                ("tokenizer.ggml.bos_token_id", 4, 128000),
                ("tokenizer.ggml.eos_token_id", 4, 128001),
                ("tokenizer.ggml.tokens", 9, [f"t{i}" for i in range(32)]),
            ],
            pad_bytes=1024,
        )
        draft_larger = _write_test_gguf(
            self._models_dir / "qwen2.5-32b-q4_k_m.gguf",
            [
                ("general.architecture", 8, "qwen2"),
                ("qwen2.block_count", 4, 64),
                ("qwen2.context_length", 4, 32768),
                ("qwen2.attention.head_count", 4, 40),
                ("qwen2.attention.head_count_kv", 4, 8),
                ("qwen2.embedding_length", 4, 5120),
                ("tokenizer.ggml.model", 8, "gpt2"),
                ("tokenizer.ggml.pre", 8, "qwen2"),
                ("tokenizer.ggml.bos_token_id", 4, 0),
                ("tokenizer.ggml.eos_token_id", 4, 151645),
                ("tokenizer.ggml.tokens", 9, [f"t{i}" for i in range(64)]),
            ],
            pad_bytes=16384,
        )
        return target_p, draft_ok, draft_mismatch, draft_larger

    def test_inspect_gguf_metadata_extracts_tokenizer_fingerprint_without_loading_tokens(
        self,
    ):
        target_p, draft_ok, draft_mismatch, draft_larger = self._build_model_pair()
        meta = model_resource_manager.inspect_gguf_metadata(target_p)
        self.assertTrue(meta["valid"])
        self.assertEqual(meta["tokenizer_model"], "gpt2")
        self.assertEqual(meta["tokenizer_pre"], "qwen2")
        self.assertEqual(meta["vocab_size"], 64)
        self.assertEqual(meta["bos_token_id"], 0)
        self.assertEqual(meta["eos_token_id"], 151645)
        self.assertNotIn("tokenizer.ggml.tokens", meta["raw_keys"])

        ok_match, label = model_resource_manager.check_draft_gguf_compatibility(
            target_p, draft_ok
        )
        self.assertTrue(ok_match, label)
        self.assertIn("Qwen2", label)

        # Negative controls: self-pairing, larger draft, mismatched tokenizer
        ok_self, msg_self = model_resource_manager.check_draft_gguf_compatibility(
            target_p, target_p
        )
        self.assertFalse(ok_self)
        self.assertIn("same", msg_self.lower())

        ok_big, msg_big = model_resource_manager.check_draft_gguf_compatibility(
            target_p, draft_larger
        )
        self.assertFalse(ok_big)
        self.assertIn("smaller", msg_big.lower())

        ok_mis, msg_mis = model_resource_manager.check_draft_gguf_compatibility(
            target_p, draft_mismatch
        )
        self.assertFalse(ok_mis)
        self.assertIn("mismatch", msg_mis.lower())

    def test_solve_optimal_runtime_profile_combined_vram_and_spillover(self):
        target_p, draft_ok, _, _ = self._build_model_pair()
        hw_16g = _make_sample_hw(
            vram_free_mb=16384, vram_total_mb=16384, ram_free_mb=32768
        )
        single = model_resource_manager.solve_optimal_runtime_profile(
            model_name="qwen2.5-14b-q4_k_m.gguf",
            weight_gb=9.0,
            hw_snapshot=hw_16g,
            gguf_path=target_p,
            overrides={"ctx_size": 8192, "n_gpu_layers": 48},
        )
        combined = model_resource_manager.solve_optimal_runtime_profile(
            model_name="qwen2.5-14b-q4_k_m.gguf",
            weight_gb=9.0,
            hw_snapshot=hw_16g,
            gguf_path=target_p,
            overrides={
                "ctx_size": 8192,
                "n_gpu_layers": 48,
                "draft_max_tokens": 12,
                "draft_p_min": 0.3,
            },
            draft_model_name="qwen2.5-0.5b-q8_0.gguf",
            draft_weight_gb=0.64,
            draft_gguf_path=draft_ok,
        )
        self.assertIsNone(single["draft_model"])
        self.assertEqual(single["draft_vram_est_gb"], 0.0)
        self.assertEqual(combined["draft_model"], "qwen2.5-0.5b-q8_0.gguf")
        self.assertGreater(combined["draft_vram_est_gb"], 0.6)
        self.assertGreater(combined["vram_used_est_gb"], single["vram_used_est_gb"])
        self.assertEqual(combined["draft_max_tokens"], 12)
        self.assertEqual(combined["draft_p_min"], 0.3)

        # Tight VRAM triggers spillover when draft pushes total over free VRAM
        hw_tight = _make_sample_hw(
            vram_free_mb=10240, vram_total_mb=10240, ram_free_mb=32768
        )
        tight_combined = model_resource_manager.solve_optimal_runtime_profile(
            model_name="qwen2.5-14b-q4_k_m.gguf",
            weight_gb=9.0,
            hw_snapshot=hw_tight,
            gguf_path=target_p,
            overrides={"ctx_size": 8192, "n_gpu_layers": 48},
            draft_model_name="qwen2.5-0.5b-q8_0.gguf",
            draft_weight_gb=1.2,
            draft_gguf_path=draft_ok,
        )
        self.assertTrue(tight_combined["vram_spillover_risk"])

    def test_config_validation_speculative_decoding_roundtrip_and_negative_controls(
        self,
    ):
        cfg = {
            "model_load_configs": {
                "qwen2.5-14b-q4_k_m.gguf": {
                    "ctx_size": 8192,
                    "draft_model": "qwen2.5-0.5b-q8_0.gguf",
                    "draft_max_tokens": 16,
                    "draft_p_min": 0.25,
                }
            }
        }
        ok, msg = config.validate_user_config(cfg)
        self.assertTrue(ok, msg)
        config.save_user_config(cfg)
        loaded = config.get_model_load_config("qwen2.5-14b-q4_k_m.gguf")
        self.assertEqual(loaded["draft_model"], "qwen2.5-0.5b-q8_0.gguf")
        self.assertEqual(loaded["draft_max_tokens"], 16)
        self.assertEqual(loaded["draft_p_min"], 0.25)

        bad_entries = [
            {"draft_model": "../escape.gguf"},
            {"draft_model": "sub/draft.gguf"},
            {"draft_max_tokens": 0},
            {"draft_max_tokens": 65},
            {"draft_max_tokens": True},
            {"draft_p_min": -0.1},
            {"draft_p_min": 1.2},
            {"draft_p_min": float("nan")},
            {"api_token": "leak"},
        ]
        for bad in bad_entries:
            ok_bad, _ = config.validate_user_config(
                {"model_load_configs": {"qwen2.5-14b-q4_k_m.gguf": bad}}
            )
            self.assertFalse(ok_bad, f"Should reject {bad}")

    def test_bridge_draft_candidates_validation_save_and_reset(self):
        target_p, draft_ok, draft_mismatch, draft_larger = self._build_model_pair()
        symlink_p = self._models_dir / "symlink-draft.gguf"
        try:
            symlink_p.symlink_to(draft_ok)
            has_symlink = True
        except OSError:
            has_symlink = False

        installed_entries = [
            {"name": target_p.name, "path": str(target_p), "size_gb": 9.0},
            {"name": draft_ok.name, "path": str(draft_ok), "size_gb": 0.64},
            {"name": draft_mismatch.name, "path": str(draft_mismatch), "size_gb": 0.8},
            {"name": draft_larger.name, "path": str(draft_larger), "size_gb": 18.0},
        ]
        if has_symlink:
            installed_entries.append(
                {"name": symlink_p.name, "path": str(symlink_p), "size_gb": 0.64}
            )

        lookup = {
            e["name"]: (Path(e["path"]), float(e["size_gb"])) for e in installed_entries
        }
        fake_mgr = MagicMock()
        fake_mgr.list_installed_gguf_models.return_value = installed_entries
        fake_hw = _make_sample_hw(
            vram_free_mb=16384, vram_total_mb=16384, ram_free_mb=32768
        )

        with (
            patch.object(
                bridge_server, "_get_active_sidecar_manager", return_value=fake_mgr
            ),
            patch.object(
                bridge_server._gguf_indexer, "list_indexed_models", return_value=[]
            ),
            patch.object(
                bridge_server,
                "_resolve_gguf_model_metadata",
                side_effect=lambda name: lookup.get(name, (None, 4.0)),
            ),
            patch.object(
                bridge_server,
                "_get_shared_deep_hardware_snapshot",
                return_value=fake_hw,
            ),
            patch.object(
                bridge_server, "_start_async_model_preload", return_value=True
            ),
            patch.object(bridge_server, "set_current_model"),
            patch.object(
                bridge_server,
                "_resolve_local_model_runtime",
                return_value=("llama.cpp", target_p),
            ),
        ):
            st, resp = bridge_server._handle_get_model_load_config(
                {"model": [target_p.name]}
            )
            self.assertEqual(st, 200, resp)
            cand_names = [c["name"] for c in resp["compatible_draft_models"]]
            self.assertEqual(cand_names, [draft_ok.name])
            self.assertIsNone(resp["effective"]["draft_model"])

            # Live preview with compatible draft
            st_prev, resp_prev = bridge_server._handle_get_model_load_config(
                {
                    "model": [target_p.name],
                    "draft_model": [draft_ok.name],
                    "draft_max_tokens": ["12"],
                    "draft_p_min": ["0.3"],
                }
            )
            self.assertEqual(st_prev, 200, resp_prev)
            self.assertEqual(resp_prev["effective"]["draft_model"], draft_ok.name)
            self.assertEqual(resp_prev["effective"]["draft_max_tokens"], 12)
            self.assertEqual(resp_prev["effective"]["draft_p_min"], 0.3)
            self.assertGreater(resp_prev["fit"]["draft_vram_est_gb"], 0.0)

            # Negative controls on POST: traversal, self-pairing, mismatch, larger, symlink
            bad_drafts = [
                "../evil.gguf",
                target_p.name,
                draft_mismatch.name,
                draft_larger.name,
            ]
            if has_symlink:
                bad_drafts.append(symlink_p.name)
            for bad_d in bad_drafts:
                st_bad, err_bad = bridge_server._handle_post_model_load_config(
                    {
                        "model": target_p.name,
                        "config": {"draft_model": bad_d},
                    }
                )
                self.assertEqual(st_bad, 400, (bad_d, err_bad))

            # Persist valid draft override
            st_save, resp_save = bridge_server._handle_post_model_load_config(
                {
                    "model": target_p.name,
                    "config": {
                        "ctx_size": 8192,
                        "draft_model": draft_ok.name,
                        "draft_max_tokens": 20,
                        "draft_p_min": 0.2,
                    },
                    "load_now": True,
                }
            )
            self.assertEqual(st_save, 200, resp_save)
            self.assertTrue(resp_save["reloading"])
            saved = config.get_model_load_config(target_p.name)
            self.assertEqual(saved["draft_model"], draft_ok.name)
            self.assertEqual(saved["draft_max_tokens"], 20)
            self.assertEqual(saved["draft_p_min"], 0.2)

            # Reset to Auto clears draft override
            st_rst, resp_rst = bridge_server._handle_post_model_load_config(
                {"model": target_p.name, "reset": True}
            )
            self.assertEqual(st_rst, 200, resp_rst)
            self.assertIsNone(resp_rst["effective"]["draft_model"])
            self.assertEqual(config.get_model_load_config(target_p.name), {})

    def test_ensure_llama_server_passes_draft_flags_and_restarts_on_draft_change(self):
        target_p, draft_ok, _, _ = self._build_model_pair()
        fake_bin = Path(self._tmp.name) / "llama-server"
        fake_bin.write_bytes(b"bin")

        config.save_user_config(
            {
                "model_load_configs": {
                    target_p.name: {
                        "ctx_size": 8192,
                        "draft_model": draft_ok.name,
                        "draft_max_tokens": 18,
                        "draft_p_min": 0.3,
                    }
                }
            }
        )

        mgr = local_sidecars.SidecarRuntimeManager()
        spawned_cmds = []

        class _FakeProc:
            def __init__(self, pid: int):
                self.pid = pid
                self._terminated = False

            def poll(self):
                return 0 if self._terminated else None

            def terminate(self):
                self._terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self._terminated = True

        pid_counter = {"n": 2000}

        def _fake_popen(cmd, **kwargs):
            spawned_cmds.append(list(cmd))
            pid_counter["n"] += 1
            return _FakeProc(pid_counter["n"])

        with (
            patch.object(
                local_sidecars, "find_llama_server_binary", return_value=fake_bin
            ),
            patch.object(
                local_sidecars.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=_make_sample_hw(
                    vram_free_mb=16384, vram_total_mb=16384, ram_free_mb=32768
                ),
            ),
            patch.object(
                memory_optimizer,
                "prepare_memory_for_engine",
                return_value={"ok": True, "auto_evict_skipped": False},
            ),
            patch.object(local_sidecars.subprocess, "Popen", side_effect=_fake_popen),
            patch.object(
                mgr,
                "is_llama_server_running",
                side_effect=lambda timeout=0.8: mgr._llama_proc is not None,
            ),
            patch.object(mgr, "_start_idle_reaper", return_value=None),
        ):
            ok1, msg1 = mgr.ensure_llama_server(model_path=target_p)
            self.assertTrue(ok1, msg1)
            self.assertEqual(len(spawned_cmds), 1)
            cmd1 = spawned_cmds[0]
            self.assertIn("--model-draft", cmd1)
            self.assertEqual(cmd1[cmd1.index("--model-draft") + 1], str(draft_ok))
            self.assertEqual(cmd1[cmd1.index("--draft-max") + 1], "18")
            self.assertEqual(cmd1[cmd1.index("--draft-p-min") + 1], "0.3")

            # Same config reuses existing llama-server process
            ok2, _ = mgr.ensure_llama_server(model_path=target_p, force_restart=False)
            self.assertTrue(ok2)
            self.assertEqual(len(spawned_cmds), 1)

            # Clearing draft override restarts llama-server without draft flags
            config.save_user_config({"model_load_configs": {}})
            ok3, msg3 = mgr.ensure_llama_server(
                model_path=target_p, force_restart=False
            )
            self.assertTrue(ok3, msg3)
            self.assertEqual(len(spawned_cmds), 2)
            cmd2 = spawned_cmds[1]
            self.assertNotIn("--model-draft", cmd2)
            self.assertNotIn("--draft-max", cmd2)
            self.assertNotIn("--draft-p-min", cmd2)


if __name__ == "__main__":
    unittest.main()
