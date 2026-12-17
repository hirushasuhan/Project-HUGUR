"""Tests & Negative Controls for Overmind Integration (Plans 01-03) and Deep Hardware Manager.

Covers:
  - hardware_deep_probe.py: commit/ISA/GPU probes + T53 CWD DLL planting negative control.
  - bridge_server.py bugfixes: _get_adaptive_budget() reading snap['budget'].compute_tier & _handle_doctor() free RAM.
  - model_resource_manager.py: GGUF binary parser + T52 malformed GGUF fail-closed, KV physics, reserve_output cascader, T54 canonical prefix.
  - agent_trace_otel.py + ast_chassis_verifier.py + replay_simulator.py + trajectory_evals.py (incl. T51 sandbox escape negative control).
  - model_family_spec.py + finetune_studio.py v2: group splits zero overlap, FamilySpec masks, GRPO script gen, failure classification.
  - mcp_apps_host.py: new ui://hugur/hardware-resource-inspector and ui://hugur/eval-replay-matrix descriptors.
"""

from __future__ import annotations

import ast
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent
_RESEARCH_DIR = _TESTS_DIR.parent
_ROOT_DIR = _RESEARCH_DIR.parent
for _p in (str(_TESTS_DIR), str(_RESEARCH_DIR), str(_ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from research import (  # noqa: E402
    agent_trace_otel,
    ast_chassis_verifier,
    finetune_studio,
    hardware_deep_probe,
    hardware_telemetry,
    mcp_apps_host,
    model_resource_manager,
    replay_simulator,
    trajectory_evals,
)


def _dynamic_fake_secret() -> str:
    return "".join(["ghp_", "A1B2C3D4" * 4, "E5F6"])


def _build_minimal_gguf(
    path: Path,
    arch: str = "qwen3",
    layers: int = 36,
    kv_heads: int = 8,
    key_len: int = 128,
    ctx: int = 40960,
) -> None:
    def _wstr(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    kvs = [
        ("general.architecture", 8, _wstr(arch)),
        (f"{arch}.block_count", 4, struct.pack("<I", layers)),
        (f"{arch}.attention.head_count_kv", 4, struct.pack("<I", kv_heads)),
        (f"{arch}.attention.key_length", 4, struct.pack("<I", key_len)),
        (f"{arch}.context_length", 4, struct.pack("<I", ctx)),
    ]
    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<IQQ", 3, 0, len(kvs))
    for k, vt, vbytes in kvs:
        buf += _wstr(k) + struct.pack("<I", vt) + vbytes
    path.write_bytes(bytes(buf))


class TestDeepHardwareAndResourcePhysics(unittest.TestCase):
    def test_t53_rejects_cwd_and_relative_dll_planting(self):
        with tempfile.TemporaryDirectory() as td:
            planted = Path(td) / "nvml.dll"
            planted.write_bytes(b"MZ_FAKE_PLANTED_DLL")
            old_cwd = os.getcwd()
            try:
                os.chdir(td)
                # Relative or CWD-planted path must never resolve via _resolve_pinned_system_dll
                self.assertIsNone(
                    hardware_deep_probe._resolve_pinned_system_dll("./nvml.dll")
                )
                self.assertIsNone(
                    hardware_deep_probe._resolve_pinned_system_dll("..\\nvml.dll")
                )
            finally:
                os.chdir(old_cwd)

    def test_deep_snapshot_and_memory_commit(self):
        import ctypes
        import gc

        self.assertEqual(ctypes.sizeof(hardware_deep_probe._NvmlProcessInfo), 16)
        self.assertEqual(ctypes.sizeof(hardware_deep_probe._NvmlProcessInfoV2), 24)
        for _ in range(3):
            snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=10)
            gc.collect()
        self.assertEqual(snap["schema_version"], 3)
        self.assertIn("vram_spillover_risk", snap)
        self.assertIn("wddm_spillover_risk", snap)
        self.assertEqual(snap["vram_spillover_risk"], snap["wddm_spillover_risk"])
        self.assertIn("cpu", snap)
        self.assertIn("memory", snap)
        self.assertIn("gpu", snap)
        for gpu in snap["gpu"].get("gpus") or []:
            for proc in gpu.get("compute_processes") or []:
                self.assertNotIn(proc.get("pid"), (0, 0xFFFFFFFF))
        self.assertIn(
            snap["budget"]["compute_tier"], ("HIGH", "BALANCED", "COMPRESSED")
        )

    def test_resolve_trusted_linux_path_allows_trusted_symlinks_and_rejects_escapes(
        self,
    ):
        import stat
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "trusted"
            untrusted = Path(td) / "untrusted"
            root.mkdir()
            untrusted.mkdir()

            real_lib = root / "libnvidia-ml.so.550.54.14"
            real_lib.write_bytes(b"\x7fELF_FAKE_NVML")
            evil_lib = untrusted / "evil.so"
            evil_lib.write_bytes(b"\x7fELF_EVIL")

            good_link = root / "libnvidia-ml.so.1"
            escape_link = root / "escape.so"
            broken_link = root / "broken.so"
            loop_a = root / "loop_a.so"
            loop_b = root / "loop_b.so"
            try:
                os.symlink(real_lib.name, good_link)
                os.symlink(str(evil_lib), escape_link)
                os.symlink(str(root / "missing.so"), broken_link)
                os.symlink(loop_b.name, loop_a)
                os.symlink(loop_a.name, loop_b)
            except OSError:
                self.skipTest("OS lacks symlink creation privileges")

            root_stat = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0)
            with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"):
                # Negative controls with real os.stat: broken symlink, circular symlink loop, relative path
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        broken_link, trusted_roots=(root,)
                    )
                )
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        loop_a, trusted_roots=(root,)
                    )
                )
                self.assertIsNone(
                    hardware_deep_probe._resolve_trusted_linux_path(
                        "libnvidia-ml.so.1", trusted_roots=(root,)
                    )
                )

                with mock.patch.object(
                    hardware_deep_probe.os, "stat", return_value=root_stat
                ):
                    resolved = hardware_deep_probe._resolve_trusted_linux_path(
                        good_link, trusted_roots=(root,)
                    )
                    self.assertEqual(resolved, real_lib.resolve())
                    # Negative control: symlink escaping outside trusted roots (e.g. /tmp or untrusted dir)
                    self.assertIsNone(
                        hardware_deep_probe._resolve_trusted_linux_path(
                            escape_link, trusted_roots=(root,)
                        )
                    )

                # Negative controls: non-root owner, group-writable, world-writable, non-regular file
                for bad_stat in (
                    SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=1000),
                    SimpleNamespace(st_mode=stat.S_IFREG | 0o775, st_uid=0),
                    SimpleNamespace(st_mode=stat.S_IFREG | 0o757, st_uid=0),
                    SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0),
                ):
                    with mock.patch.object(
                        hardware_deep_probe.os, "stat", return_value=bad_stat
                    ):
                        self.assertIsNone(
                            hardware_deep_probe._resolve_trusted_linux_path(
                                good_link, trusted_roots=(root,)
                            )
                        )

    def test_linux_nvml_loading_caching_and_source_label(self):

        class _FakeNvml:
            def nvmlInit_v2(self):
                return 0

            def nvmlDeviceGetCount_v2(self, count_ptr):
                count_ptr._obj.value = 1
                return 0

            def nvmlDeviceGetHandleByIndex_v2(self, idx, handle_ptr):
                handle_ptr._obj.value = 1234
                return 0

            def nvmlDeviceGetName(self, handle, buf, size):
                buf.value = b"NVIDIA RTX 4090"
                return 0

            def nvmlDeviceGetMemoryInfo(self, handle, mem_ptr):
                mem_ptr._obj.total = 24576 * hardware_deep_probe.MiB
                mem_ptr._obj.used = 2048 * hardware_deep_probe.MiB
                mem_ptr._obj.free = 22528 * hardware_deep_probe.MiB
                return 0

        fake_nvml = _FakeNvml()
        resolved_so = Path("/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.550.54.14")

        def _fake_resolve(cand, **_kw):
            return (
                resolved_so
                if str(cand) == "/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.1"
                else None
            )

        with (
            mock.patch.object(hardware_deep_probe.sys, "platform", "linux"),
            mock.patch.object(hardware_deep_probe, "_NVML_DLL", None),
            mock.patch.object(hardware_deep_probe, "_NVML_INITIALIZED", False),
            mock.patch.object(hardware_deep_probe, "_NVML_LOAD_ERROR", ""),
            mock.patch.object(
                hardware_deep_probe,
                "_resolve_trusted_linux_path",
                side_effect=_fake_resolve,
            ),
            mock.patch.object(
                hardware_deep_probe.ctypes, "CDLL", return_value=fake_nvml
            ) as mock_cdll,
        ):
            lib1, err1 = hardware_deep_probe._load_nvml_dll()
            lib2, err2 = hardware_deep_probe._load_nvml_dll()
            self.assertIs(lib1, fake_nvml)
            self.assertIs(lib2, fake_nvml)
            self.assertEqual(err1, "")
            self.assertEqual(err2, "")
            mock_cdll.assert_called_once_with(str(resolved_so))

            res = hardware_deep_probe._query_gpus_via_nvml()
            self.assertIsNotNone(res)
            self.assertTrue(res["available"])
            self.assertEqual(res["source"], "linux-nvml")
            self.assertEqual(len(res["gpus"]), 1)
            self.assertEqual(res["gpus"][0]["name"], "NVIDIA RTX 4090")
            self.assertEqual(res["gpus"][0]["vram_total_mb"], 24576.0)

    def test_linux_nvidia_smi_symlink_resolution_and_rejection(self):
        from types import SimpleNamespace

        resolved_smi = Path("/usr/lib/nvidia/current/nvidia-smi")
        fake_proc = SimpleNamespace(
            returncode=0,
            stdout="0, NVIDIA RTX 4090, 24576, 1024, 23552, 12, 48, 35.5, 450.0, 2100, 10501\n",
            stderr="",
        )
        with (
            mock.patch.object(hardware_deep_probe.sys, "platform", "linux"),
            mock.patch.object(hardware_deep_probe, "_SMI_CACHE", None),
            mock.patch.object(hardware_deep_probe, "_SMI_CACHE_TS", 0.0),
            mock.patch.object(
                hardware_deep_probe,
                "_resolve_trusted_linux_path",
                side_effect=lambda p, **_kw: (
                    resolved_smi if str(p) == "/usr/bin/nvidia-smi" else None
                ),
            ),
            mock.patch.object(
                hardware_deep_probe.subprocess, "run", return_value=fake_proc
            ) as mock_run,
        ):
            res = hardware_deep_probe._query_gpus_via_nvidia_smi()
            self.assertIsNotNone(res)
            self.assertTrue(res["available"])
            self.assertEqual(res["source"], "nvidia-smi")
            self.assertEqual(res["gpus"][0]["vram_total_mb"], 24576.0)
            args, kwargs = mock_run.call_args
            self.assertEqual(args[0][0], str(resolved_smi))
            self.assertIs(kwargs.get("shell"), False)
            self.assertEqual(kwargs.get("creationflags"), 0)

        # Negative control: untrusted/missing symlink returns None without invoking subprocess
        with (
            mock.patch.object(hardware_deep_probe.sys, "platform", "linux"),
            mock.patch.object(hardware_deep_probe, "_SMI_CACHE", None),
            mock.patch.object(hardware_deep_probe, "_SMI_CACHE_TS", 0.0),
            mock.patch.object(
                hardware_deep_probe, "_resolve_trusted_linux_path", return_value=None
            ),
            mock.patch.object(
                hardware_deep_probe.subprocess, "run"
            ) as mock_run_blocked,
        ):
            self.assertIsNone(hardware_deep_probe._query_gpus_via_nvidia_smi())
            mock_run_blocked.assert_not_called()

    def test_bridge_adaptive_budget_bugfix(self):
        from desktop import bridge_server

        comp_budget = hardware_telemetry.HardwareBudget(
            compute_tier="COMPRESSED",
            max_context_bytes=2 * 1024 * 1024,
            allow_speculation=False,
            thread_pool_limit=1,
            throttle_warning="Critical RAM pressure",
            reasons=["critical-memory"],
            avail_ram_mb=400.0,
        )
        fake_snap = {"budget": comp_budget, "source": "mock"}
        with mock.patch.object(bridge_server, "HardwareTelemetry") as mock_ht:
            mock_ht.return_value.get_system_snapshot.return_value = fake_snap
            ctx_b = bridge_server._get_adaptive_budget(
                is_cloud=False, deep_mode=False, has_project=False
            )
            self.assertEqual(ctx_b.tier, "COMPRESSED")

    def test_gguf_header_parser_and_t52_negative_controls(self):
        def _wstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return struct.pack("<Q", len(b)) + b

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test_qwen3.gguf"
            _build_minimal_gguf(
                p, arch="qwen3", layers=36, kv_heads=8, key_len=128, ctx=40960
            )
            meta = model_resource_manager.inspect_gguf_metadata(p)
            self.assertTrue(meta["valid"])
            self.assertEqual(meta["arch"], "qwen3")
            self.assertEqual(meta["num_layers"], 36)
            self.assertEqual(meta["num_full_attn_layers"], 36)
            self.assertEqual(meta["num_kv_heads"], 8)
            self.assertEqual(meta["head_dim"], 128)
            self.assertEqual(meta["native_ctx"], 40960)

            # Hybrid attention interval parsing (full_attention_interval=4 -> 32 // 4 = 8)
            hybrid_p = Path(td) / "test_hybrid.gguf"
            hybrid_kvs = [
                ("general.architecture", 8, _wstr("qwen35")),
                ("qwen35.block_count", 4, struct.pack("<I", 32)),
                ("qwen35.attention.head_count_kv", 4, struct.pack("<I", 4)),
                ("qwen35.attention.key_length", 4, struct.pack("<I", 128)),
                ("qwen35.context_length", 4, struct.pack("<I", 131072)),
                ("qwen35.full_attention_interval", 4, struct.pack("<I", 4)),
            ]
            hbuf = bytearray(b"GGUF" + struct.pack("<IQQ", 3, 0, len(hybrid_kvs)))
            for k, vt, vbytes in hybrid_kvs:
                hbuf += _wstr(k) + struct.pack("<I", vt) + vbytes
            hybrid_p.write_bytes(bytes(hbuf))
            hmeta = model_resource_manager.inspect_gguf_metadata(hybrid_p)
            self.assertTrue(hmeta["valid"])
            self.assertEqual(hmeta["num_layers"], 32)
            self.assertEqual(hmeta["num_full_attn_layers"], 8)

            # T52 Guard 1: symlink / non-file rejection
            missing_res = model_resource_manager.inspect_gguf_metadata(
                Path(td) / "does_not_exist.gguf"
            )
            self.assertFalse(missing_res["valid"])
            sym_p = Path(td) / "symlink.gguf"
            try:
                os.symlink(p, sym_p)
                sym_res = model_resource_manager.inspect_gguf_metadata(sym_p)
                self.assertFalse(sym_res["valid"])
                self.assertIn("symlink", sym_res["error"].lower())
            except OSError:
                with mock.patch.object(
                    model_resource_manager.ingest,
                    "_is_symlink_or_reparse",
                    return_value=True,
                ):
                    sym_res = model_resource_manager.inspect_gguf_metadata(p)
                    self.assertFalse(sym_res["valid"])
                    self.assertIn("symlink", sym_res["error"].lower())

            # T52 Guard 2: bad magic
            bad_magic = Path(td) / "bad.gguf"
            bad_magic.write_bytes(b"NOPE" + b"\x00" * 32)
            bad_magic_res = model_resource_manager.inspect_gguf_metadata(bad_magic)
            self.assertFalse(bad_magic_res["valid"])
            self.assertIn("magic", bad_magic_res["error"].lower())

            # T52 Guard 3: unsupported versions (0 and > MAX_GGUF_VERSION)
            for bad_ver in (0, model_resource_manager.MAX_GGUF_VERSION + 1):
                ver_p = Path(td) / f"ver_{bad_ver}.gguf"
                ver_p.write_bytes(b"GGUF" + struct.pack("<IQQ", bad_ver, 0, 0))
                ver_res = model_resource_manager.inspect_gguf_metadata(ver_p)
                self.assertFalse(ver_res["valid"])
                self.assertIn("version", ver_res["error"].lower())

            # T52 Guard 4: tensor_count > MAX_GGUF_TENSORS
            tensor_bomb = Path(td) / "tensor_bomb.gguf"
            tensor_bomb.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, model_resource_manager.MAX_GGUF_TENSORS + 1, 0)
            )
            tensor_res = model_resource_manager.inspect_gguf_metadata(tensor_bomb)
            self.assertFalse(tensor_res["valid"])
            self.assertIn("limit exceeded", tensor_res["error"])

            # T52 Guard 5: kv_count > MAX_GGUF_KV_COUNT
            bomb = Path(td) / "bomb.gguf"
            bomb.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 0xFFFFFFFF))
            bomb_res = model_resource_manager.inspect_gguf_metadata(bomb)
            self.assertFalse(bomb_res["valid"])
            self.assertIn("limit exceeded", bomb_res["error"])

            # T52 Guard 6: oversized string key and oversized kept string value
            big_key = Path(td) / "big_key.gguf"
            big_key.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + struct.pack("<Q", model_resource_manager.MAX_GGUF_STRING_BYTES + 1)
            )
            big_key_res = model_resource_manager.inspect_gguf_metadata(big_key)
            self.assertFalse(big_key_res["valid"])
            self.assertIn("string", big_key_res["error"].lower())

            big_val = Path(td) / "big_val.gguf"
            big_val.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("general.name")
                + struct.pack(
                    "<IQ", 8, model_resource_manager.MAX_GGUF_STRING_BYTES + 1
                )
            )
            big_val_res = model_resource_manager.inspect_gguf_metadata(big_val)
            self.assertFalse(big_val_res["valid"])
            self.assertIn("string", big_val_res["error"].lower())

            # T52 Guard 7: oversized array (> MAX_GGUF_SKIP_ARRAY_LEN)
            big_arr = Path(td) / "big_arr.gguf"
            big_arr.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("tokenizer.ggml.tokens")
                + struct.pack(
                    "<IIQ", 9, 4, model_resource_manager.MAX_GGUF_SKIP_ARRAY_LEN + 1
                )
            )
            big_arr_res = model_resource_manager.inspect_gguf_metadata(big_arr)
            self.assertFalse(big_arr_res["valid"])
            self.assertIn("array", big_arr_res["error"].lower())

            # T52 Guard 8: header scan budget cap (> MAX_HEADER_SCAN_BYTES)
            skip_str_budget = Path(td) / "skip_str_budget.gguf"
            skip_str_budget.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.large_blob")
                + struct.pack(
                    "<IQ", 8, model_resource_manager.MAX_HEADER_SCAN_BYTES + 1
                )
            )
            skip_str_res = model_resource_manager.inspect_gguf_metadata(skip_str_budget)
            self.assertFalse(skip_str_res["valid"])
            self.assertIn("budget", skip_str_res["error"].lower())

            # Skipped UINT64 array exceeding header scan budget
            arr_budget = Path(td) / "arr_budget.gguf"
            arr_budget.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.arr_0")
                + struct.pack("<IIQ", 9, 10, 64)
            )
            with mock.patch.object(
                model_resource_manager, "MAX_HEADER_SCAN_BYTES", 256
            ):
                arr_budget_res = model_resource_manager.inspect_gguf_metadata(
                    arr_budget
                )
            self.assertFalse(arr_budget_res["valid"])
            self.assertIn("budget", arr_budget_res["error"].lower())

            # T52 Guard 9: unknown metadata value type
            unknown_type = Path(td) / "unknown_type.gguf"
            unknown_type.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.bad_type")
                + struct.pack("<I", 99)
            )
            unknown_res = model_resource_manager.inspect_gguf_metadata(unknown_type)
            self.assertFalse(unknown_res["valid"])
            self.assertIn("Unknown GGUF metadata type", unknown_res["error"])

            # T52 Guard 10: truncated header / unexpected EOF
            eof_hdr = Path(td) / "eof_hdr.gguf"
            eof_hdr.write_bytes(b"GGUF\x03\x00")
            eof_hdr_res = model_resource_manager.inspect_gguf_metadata(eof_hdr)
            self.assertFalse(eof_hdr_res["valid"])
            self.assertIn("EOF", eof_hdr_res["error"])

            eof_kv = Path(td) / "eof_kv.gguf"
            eof_kv.write_bytes(
                b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + b"\x04\x00\x00\x00"
            )
            eof_kv_res = model_resource_manager.inspect_gguf_metadata(eof_kv)
            self.assertFalse(eof_kv_res["valid"])
            self.assertIn("EOF", eof_kv_res["error"])

    def test_gguf_skip_seeks_enforce_file_size_bounds(self):
        def _wstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return struct.pack("<Q", len(b)) + b

        big_str_len = model_resource_manager.MAX_GGUF_STRING_BYTES + 16
        with tempfile.TemporaryDirectory() as td:
            # Truncated skipped string (> 64 KiB) must fail closed with EOF
            trunc_str = Path(td) / "trunc_skip_str.gguf"
            trunc_str_hdr = (
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.large_str")
                + struct.pack("<IQ", 8, big_str_len)
            )
            trunc_str.write_bytes(trunc_str_hdr)
            trunc_str_res = model_resource_manager.inspect_gguf_metadata(trunc_str)
            self.assertFalse(trunc_str_res["valid"])
            self.assertIn("EOF", trunc_str_res["error"])

            # Exact-boundary skipped string ending at file_size must succeed
            exact_str = Path(td) / "exact_skip_str.gguf"
            exact_str.write_bytes(trunc_str_hdr + (b"a" * big_str_len))
            exact_str_res = model_resource_manager.inspect_gguf_metadata(exact_str)
            self.assertTrue(exact_str_res["valid"])

            # Truncated skipped primitive array must fail closed with EOF
            trunc_arr = Path(td) / "trunc_skip_arr.gguf"
            trunc_arr_hdr = (
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.u32_arr")
                + struct.pack("<IIQ", 9, 4, 1024)
            )
            trunc_arr.write_bytes(trunc_arr_hdr)
            trunc_arr_res = model_resource_manager.inspect_gguf_metadata(trunc_arr)
            self.assertFalse(trunc_arr_res["valid"])
            self.assertIn("EOF", trunc_arr_res["error"])

            # Exact-boundary skipped primitive array ending at file_size must succeed
            exact_arr = Path(td) / "exact_skip_arr.gguf"
            exact_arr.write_bytes(trunc_arr_hdr + (b"\x00" * (1024 * 4)))
            exact_arr_res = model_resource_manager.inspect_gguf_metadata(exact_arr)
            self.assertTrue(exact_arr_res["valid"])

            # Truncated nested array containing a skipped primitive array must fail closed
            trunc_nested = Path(td) / "trunc_nested_arr.gguf"
            trunc_nested.write_bytes(
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 1)
                + _wstr("ignored.nested_arr")
                + struct.pack("<IIQ", 9, 9, 1)
                + struct.pack("<IQ", 4, 64)
            )
            trunc_nested_res = model_resource_manager.inspect_gguf_metadata(
                trunc_nested
            )
            self.assertFalse(trunc_nested_res["valid"])
            self.assertIn("EOF", trunc_nested_res["error"])

    def test_intel_sysfs_preserves_zero_vram_and_explicit_fallbacks(self):
        gib = 1024 * 1024 * 1024
        mib = 1024 * 1024
        with tempfile.TemporaryDirectory() as td:
            # Case 1: Idle Intel Arc GPU with mem_info_vram_used == 0
            dev_idle = Path(td) / "card0"
            dev_idle.mkdir()
            (dev_idle / "mem_info_vram_total").write_text(
                str(8 * gib), encoding="ascii"
            )
            (dev_idle / "mem_info_vram_used").write_text("0", encoding="ascii")
            # Even if lmem_used_bytes exists with a non-zero value, 0 must be preserved
            (dev_idle / "lmem_used_bytes").write_text(str(512 * mib), encoding="ascii")

            gpus_idle = hardware_deep_probe._query_intel_gpus_via_sysfs(
                [
                    {
                        "vendor": "intel",
                        "name": "Intel Arc A750",
                        "device_dir": str(dev_idle),
                    }
                ],
                vulkan_present=True,
            )
            self.assertEqual(len(gpus_idle), 1)
            self.assertEqual(gpus_idle[0]["vram_total_mb"], 8192.0)
            self.assertEqual(gpus_idle[0]["vram_used_mb"], 0.0)
            self.assertEqual(gpus_idle[0]["vram_free_mb"], 8192.0)

            # Case 2: mem_info_vram_used missing -> falls back to lmem_used_bytes == 0
            dev_lmem_zero = Path(td) / "card1"
            dev_lmem_zero.mkdir()
            (dev_lmem_zero / "lmem_total_bytes").write_text(
                str(4 * gib), encoding="ascii"
            )
            (dev_lmem_zero / "lmem_used_bytes").write_text("0", encoding="ascii")

            gpus_lmem_zero = hardware_deep_probe._query_intel_gpus_via_sysfs(
                [
                    {
                        "vendor": "intel",
                        "name": "Intel Arc A380",
                        "device_dir": str(dev_lmem_zero),
                    }
                ],
                vulkan_present=False,
            )
            self.assertEqual(len(gpus_lmem_zero), 1)
            self.assertEqual(gpus_lmem_zero[0]["vram_total_mb"], 4096.0)
            self.assertEqual(gpus_lmem_zero[0]["vram_used_mb"], 0.0)
            self.assertEqual(gpus_lmem_zero[0]["vram_free_mb"], 4096.0)

            # Case 3: mem_info_vram_total == 0 (non-positive) falls back to lmem_total_bytes,
            # and missing mem_info_vram_used falls back to positive lmem_used_bytes
            dev_lmem_pos = Path(td) / "card2"
            dev_lmem_pos.mkdir()
            (dev_lmem_pos / "mem_info_vram_total").write_text("0", encoding="ascii")
            (dev_lmem_pos / "lmem_total_bytes").write_text(
                str(16 * gib), encoding="ascii"
            )
            (dev_lmem_pos / "lmem_used_bytes").write_text(
                str(1024 * mib), encoding="ascii"
            )

            gpus_lmem_pos = hardware_deep_probe._query_intel_gpus_via_sysfs(
                [
                    {
                        "vendor": "intel",
                        "name": "Intel Arc A770",
                        "device_dir": str(dev_lmem_pos),
                    }
                ],
                vulkan_present=True,
            )
            self.assertEqual(len(gpus_lmem_pos), 1)
            self.assertEqual(gpus_lmem_pos[0]["vram_total_mb"], 16384.0)
            self.assertEqual(gpus_lmem_pos[0]["vram_used_mb"], 1024.0)
            self.assertEqual(gpus_lmem_pos[0]["vram_free_mb"], 15360.0)

    def test_kv_cache_math_and_solver(self):
        arch = model_resource_manager.ModelArchSpec(
            model_id="qwen3-8b",
            arch="qwen3",
            num_layers=36,
            num_full_attn_layers=36,
            num_kv_heads=8,
            head_dim=128,
            native_ctx=40960,
            params_b=8.0,
        )
        f16_gb = model_resource_manager.kv_cache_gb(arch, 8192, kv_dtype="f16")
        q8_gb = model_resource_manager.kv_cache_gb(arch, 8192, kv_dtype="q8_0")
        q4_gb = model_resource_manager.kv_cache_gb(arch, 8192, kv_dtype="q4_0")
        # Exact KV cache physics: 2 * 36 * 8 * 128 * bpe * 8192 / 2^30
        self.assertEqual(f16_gb, 1.125)
        self.assertEqual(q8_gb, 0.598)
        self.assertEqual(q4_gb, 0.316)
        self.assertEqual(
            model_resource_manager.kv_cache_gb(
                arch, 8192, kv_dtype="f16", n_parallel=2
            ),
            2.25,
        )

        # Hybrid attention layers (num_full_attn_layers < num_layers) scale KV proportionally
        hybrid_arch = model_resource_manager.ModelArchSpec(
            model_id="qwen3.5-4b",
            arch="qwen35",
            num_layers=32,
            num_full_attn_layers=8,
            num_kv_heads=4,
            head_dim=128,
            native_ctx=262144,
            params_b=4.0,
        )
        full_32_arch = model_resource_manager.ModelArchSpec(
            model_id="full-32",
            arch="qwen3",
            num_layers=32,
            num_full_attn_layers=32,
            num_kv_heads=4,
            head_dim=128,
            native_ctx=262144,
            params_b=4.0,
        )
        self.assertEqual(
            model_resource_manager.kv_cache_gb(hybrid_arch, 8192, kv_dtype="f16"), 0.125
        )
        self.assertEqual(
            model_resource_manager.kv_cache_gb(full_32_arch, 8192, kv_dtype="f16"), 0.5
        )

        fake_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 12000.0,
                "commit_total_mb": 10000.0,
                "commit_limit_mb": 24000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 12GB",
                        "vram_free_mb": 10500.0,
                        "vram_total_mb": 12288.0,
                    }
                ]
            },
        }
        solved = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b", weight_gb=4.8, hw_snapshot=fake_hw
        )
        self.assertTrue(solved["allowed"])
        self.assertEqual(solved["fit_mode"], "GPU_FULL")
        self.assertEqual(solved["n_gpu_layers"], 999)
        self.assertGreater(solved["cache_ram_mb"], 0)

        # Hybrid GPU + RAM offload boundary
        hybrid_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 8000.0,
                "commit_limit_mb": 28000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 4GB",
                        "vram_free_mb": 3500.0,
                        "vram_total_mb": 4096.0,
                    }
                ]
            },
        }
        hybrid_solved = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b", weight_gb=4.8, hw_snapshot=hybrid_hw
        )
        self.assertTrue(hybrid_solved["allowed"])
        self.assertEqual(hybrid_solved["fit_mode"], "HYBRID_GPU_RAM_OFFLOAD")
        self.assertGreater(hybrid_solved["n_gpu_layers"], 0)
        self.assertLess(hybrid_solved["n_gpu_layers"], 36)

        # CPU RAM-only boundary (no GPU)
        cpu_only_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 8000.0,
                "commit_limit_mb": 28000.0,
            },
            "gpu": {"gpus": []},
        }
        cpu_solved = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b", weight_gb=4.8, hw_snapshot=cpu_only_hw
        )
        self.assertTrue(cpu_solved["allowed"])
        self.assertEqual(cpu_solved["fit_mode"], "CPU_RAM_ONLY")
        self.assertEqual(cpu_solved["n_gpu_layers"], 0)

        # Overflowing tight RAM/Commit MUST fail-closed (`allowed: False`, `LOW_HEADROOM_WARN`)
        tight_hw = {
            "cpu": {"physical_cores": 6, "logical_cores": 12},
            "memory": {
                "avail_phys_mb": 3000.0,
                "commit_total_mb": 27000.0,
                "commit_limit_mb": 31000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "RTX 4050",
                        "vram_free_mb": 5000.0,
                        "vram_total_mb": 6141.0,
                    }
                ]
            },
        }
        over = model_resource_manager.solve_optimal_runtime_profile(
            "ternary-bonsai-2.5-27b-q2_0", weight_gb=7.67, hw_snapshot=tight_hw
        )
        self.assertEqual(over["fit_mode"], "LOW_HEADROOM_WARN")
        self.assertFalse(over["allowed"])

        # Zero, None/missing, negative RAM, and zero/negative commit headroom MUST fail closed (never inflate to 4096 MB)
        for mem_case in (
            {"avail_phys_mb": 0.0},
            {"avail_phys_mb": None},
            {},
            {"avail_phys_mb": -512.0},
            {"avail_phys_mb": 12000.0, "commit_total_mb": 0.0, "commit_limit_mb": 0.0},
            {
                "avail_phys_mb": 12000.0,
                "commit_total_mb": 12000.0,
                "commit_limit_mb": 10000.0,
            },
        ):
            zero_hw = {
                "cpu": {"physical_cores": 8, "logical_cores": 16},
                "memory": mem_case,
                "gpu": {
                    "gpus": [
                        {
                            "name": "Test GPU 12GB",
                            "vram_free_mb": 10500.0,
                            "vram_total_mb": 12288.0,
                        }
                    ]
                },
            }
            res = model_resource_manager.solve_optimal_runtime_profile(
                "qwen3-8b", weight_gb=4.8, hw_snapshot=zero_hw
            )
            self.assertEqual(
                res["effective_ram_mb"], 0.0, f"Failed for memory={mem_case}"
            )
            self.assertEqual(
                res["fit_mode"], "LOW_HEADROOM_WARN", f"Failed for memory={mem_case}"
            )
            self.assertFalse(res["allowed"], f"Failed for memory={mem_case}")

    def test_gguf_hybrid_array_metadata_and_malformed_types(self):
        def _wstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return struct.pack("<Q", len(b)) + b

        def _u32_array(vals: list[int]) -> bytes:
            return struct.pack("<IQ", 4, len(vals)) + b"".join(
                struct.pack("<I", v) for v in vals
            )

        def _str_array(vals: list[str]) -> bytes:
            return struct.pack("<IQ", 8, len(vals)) + b"".join(_wstr(v) for v in vals)

        def _write_gguf(path: Path, kvs: list[tuple[str, int, bytes]]) -> None:
            buf = bytearray(b"GGUF")
            buf += struct.pack("<IQQ", 3, 0, len(kvs))
            for k, vt, vbytes in kvs:
                buf += _wstr(k) + struct.pack("<I", vt) + vbytes
            path.write_bytes(bytes(buf))

        with tempfile.TemporaryDirectory() as td:
            # Hybrid GGUF v3 with per-layer arrays (e.g. Jamba / Qwen hybrid)
            hybrid_path = Path(td) / "hybrid_jamba.gguf"
            _write_gguf(
                hybrid_path,
                [
                    ("general.architecture", 8, _wstr("jamba")),
                    ("jamba.block_count", 4, struct.pack("<I", 6)),
                    ("jamba.attention.head_count", 9, _u32_array([0, 0, 32, 0, 0, 32])),
                    (
                        "jamba.attention.head_count_kv",
                        9,
                        _u32_array([0, 0, 8, 0, 0, 8]),
                    ),
                    (
                        "jamba.attention.key_length",
                        9,
                        _u32_array([0, 0, 128, 0, 0, 128]),
                    ),
                    ("jamba.context_length", 4, struct.pack("<I", 32768)),
                ],
            )
            meta = model_resource_manager.inspect_gguf_metadata(hybrid_path)
            self.assertTrue(meta["valid"])
            self.assertEqual(meta["arch"], "jamba")
            self.assertEqual(meta["num_layers"], 6)
            self.assertEqual(meta["num_full_attn_layers"], 2)
            self.assertEqual(meta["num_heads"], 32)
            self.assertEqual(meta["num_kv_heads"], 8)
            self.assertEqual(meta["head_dim"], 128)
            self.assertEqual(meta["native_ctx"], 32768)

            spec = model_resource_manager.resolve_model_arch(
                "jamba-hybrid", gguf_path=hybrid_path
            )
            self.assertEqual(spec.source, "gguf-header")
            self.assertEqual(spec.arch, "jamba")
            self.assertEqual(spec.num_layers, 6)
            self.assertEqual(spec.num_full_attn_layers, 2)
            self.assertEqual(spec.num_kv_heads, 8)
            self.assertEqual(spec.head_dim, 128)

            # Negative control: non-numeric string in numeric field must fail closed without raising
            bad_scalar = Path(td) / "bad_scalar.gguf"
            _write_gguf(
                bad_scalar,
                [
                    ("general.architecture", 8, _wstr("qwen3")),
                    ("qwen3.block_count", 8, _wstr("not-a-number")),
                ],
            )
            res_scalar = model_resource_manager.inspect_gguf_metadata(bad_scalar)
            self.assertFalse(res_scalar["valid"])
            self.assertIn("error", res_scalar)
            # resolve_model_arch fails closed by default on invalid GGUF
            with self.assertRaises(ValueError):
                model_resource_manager.resolve_model_arch(
                    "qwen3-8b", gguf_path=bad_scalar
                )
            # Explicit strict_gguf=False allows heuristic/curated fallback
            fallback_spec = model_resource_manager.resolve_model_arch(
                "qwen3-8b", gguf_path=bad_scalar, strict_gguf=False
            )
            self.assertEqual(fallback_spec.source, "curated-arch")

            # Negative control: non-numeric elements inside per-layer array fail closed
            bad_arr = Path(td) / "bad_arr.gguf"
            _write_gguf(
                bad_arr,
                [
                    ("general.architecture", 8, _wstr("jamba")),
                    ("jamba.block_count", 4, struct.pack("<I", 4)),
                    ("jamba.attention.head_count_kv", 9, _str_array(["bad", "vals"])),
                ],
            )
            res_arr = model_resource_manager.inspect_gguf_metadata(bad_arr)
            self.assertFalse(res_arr["valid"])
            self.assertIn("error", res_arr)

    def test_gguf_nested_array_depth_limit_and_fail_closed_admission(self):
        def _wstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return struct.pack("<Q", len(b)) + b

        def _write_nested_array_gguf(path: Path, nesting_depth: int) -> None:
            buf = bytearray(b"GGUF")
            buf += struct.pack("<IQQ", 3, 0, 1)
            buf += _wstr("ignored.nested")
            buf += struct.pack("<I", 9)  # outer vtype = ARRAY
            for _ in range(nesting_depth - 1):
                buf += struct.pack("<IQ", 9, 1)  # elem_type = ARRAY, len = 1
            buf += struct.pack("<IQ", 4, 1)  # innermost elem_type = UINT32, len = 1
            buf += struct.pack("<I", 42)
            path.write_bytes(bytes(buf))

        ample_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 4000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Test GPU 12GB",
                        "vram_free_mb": 10500.0,
                        "vram_total_mb": 12288.0,
                    }
                ]
            },
        }

        with tempfile.TemporaryDirectory() as td:
            # 1. Depth-limit boundary: MAX_GGUF_ARRAY_DEPTH succeeds, MAX_GGUF_ARRAY_DEPTH + 1 fails closed
            max_depth = model_resource_manager.MAX_GGUF_ARRAY_DEPTH
            at_limit = Path(td) / "nested_at_limit.gguf"
            _write_nested_array_gguf(at_limit, max_depth)
            at_limit_res = model_resource_manager.inspect_gguf_metadata(at_limit)
            self.assertTrue(
                at_limit_res["valid"],
                f"Expected depth={max_depth} to pass: {at_limit_res}",
            )

            over_limit = Path(td) / "nested_over_limit.gguf"
            _write_nested_array_gguf(over_limit, max_depth + 1)
            over_limit_res = model_resource_manager.inspect_gguf_metadata(over_limit)
            self.assertFalse(over_limit_res["valid"])
            self.assertIn("depth", over_limit_res["error"].lower())

            # 2. Adversarial 1,200-level nested array returns valid: False without RecursionError
            deep_bomb = Path(td) / "nested_1200.gguf"
            _write_nested_array_gguf(deep_bomb, 1200)
            deep_res = model_resource_manager.inspect_gguf_metadata(deep_bomb)
            self.assertFalse(deep_res["valid"])
            self.assertIn("depth", deep_res["error"].lower())

            # 3. Unexpected RecursionError in parser is caught and returned as valid: False
            valid_gguf = Path(td) / "valid_qwen3.gguf"
            _build_minimal_gguf(
                valid_gguf, arch="qwen3", layers=36, kv_heads=8, key_len=128, ctx=40960
            )
            with mock.patch.object(
                model_resource_manager,
                "_skip_or_read_gguf_value",
                side_effect=RecursionError("simulated recursion"),
            ):
                rec_res = model_resource_manager.inspect_gguf_metadata(valid_gguf)
            self.assertFalse(rec_res["valid"])
            self.assertIn("simulated recursion", rec_res["error"])

            # 4. T52-rejected GGUF files fail closed in resolve_model_arch & solve_optimal_runtime_profile
            kv_bomb = Path(td) / "kv_bomb.gguf"
            kv_bomb.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 0xFFFFFFFF))
            bad_magic = Path(td) / "bad_magic.gguf"
            bad_magic.write_bytes(b"NOPE" + b"\x00" * 64)

            for bad_path in (kv_bomb, bad_magic, deep_bomb, over_limit):
                with self.assertRaises(ValueError):
                    model_resource_manager.resolve_model_arch(
                        "qwen3-8b", gguf_path=bad_path
                    )
                with self.assertRaises(ValueError):
                    model_resource_manager.resolve_model_arch(
                        "unknown-7b-model", gguf_path=bad_path
                    )

                solved = model_resource_manager.solve_optimal_runtime_profile(
                    "qwen3-8b", weight_gb=4.8, hw_snapshot=ample_hw, gguf_path=bad_path
                )
                self.assertFalse(
                    solved["allowed"], f"Expected denied profile for {bad_path.name}"
                )
                self.assertEqual(solved["fit_mode"], "INVALID_GGUF")
                self.assertEqual(solved["n_gpu_layers"], 0)
                self.assertIn("T52", solved["advisory"])

            # 5. build_model_fit_matrix stays resilient across mixed valid, invalid, and name-only models
            matrix = model_resource_manager.build_model_fit_matrix(
                [
                    {"name": "qwen3-valid", "size_gb": 4.8, "path": str(valid_gguf)},
                    {"name": "qwen3-corrupt", "size_gb": 4.8, "path": str(kv_bomb)},
                    {"name": "qwen3-8b", "size_gb": 4.8},
                ],
                hw_snapshot=ample_hw,
            )
            self.assertEqual(len(matrix), 3)
            self.assertTrue(matrix[0]["allowed"])
            self.assertEqual(matrix[0]["arch"]["source"], "gguf-header")
            self.assertFalse(matrix[1]["allowed"])
            self.assertEqual(matrix[1]["fit_mode"], "INVALID_GGUF")
            self.assertEqual(matrix[1]["n_gpu_layers"], 0)
            self.assertTrue(matrix[2]["allowed"])
            self.assertEqual(matrix[2]["arch"]["source"], "curated-arch")

    def test_solver_zero_ram_fails_closed_and_tight_vram_avoids_full_gpu_overcommit(
        self,
    ):
        # 1. Zero free physical RAM must stay 0.0 MB and fail closed (not substitute 4096 MB)
        zero_ram_cpu_hw = {
            "cpu": {"physical_cores": 4, "logical_cores": 8},
            "memory": {"avail_phys_mb": 0.0},
            "gpu": {"gpus": []},
        }
        zero_cpu = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b", weight_gb=4.8, hw_snapshot=zero_ram_cpu_hw
        )
        self.assertEqual(zero_cpu["fit_mode"], "LOW_HEADROOM_WARN")
        self.assertFalse(zero_cpu["allowed"])
        self.assertEqual(zero_cpu["effective_ram_mb"], 0.0)

        zero_ram_gpu_hw = {
            "cpu": {"physical_cores": 4, "logical_cores": 8},
            "memory": {"avail_phys_mb": 0.0},
            "gpu": {
                "gpus": [
                    {
                        "name": "Big GPU 24GB",
                        "vram_free_mb": 20000.0,
                        "vram_total_mb": 24576.0,
                    }
                ]
            },
        }
        zero_gpu = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b", weight_gb=4.8, hw_snapshot=zero_ram_gpu_hw
        )
        self.assertEqual(zero_gpu["fit_mode"], "LOW_HEADROOM_WARN")
        self.assertFalse(zero_gpu["allowed"])
        self.assertEqual(zero_gpu["effective_ram_mb"], 0.0)

        # 2. Tight VRAM where vram_for_weights is in [num_layers * per_layer_mb, weight_mb)
        #    must NOT select GPU_FULL (n_gpu_layers=999) and must leave remaining weights on CPU RAM.
        arch = model_resource_manager.resolve_model_arch("qwen3-8b")
        weight_gb = 4.8
        weight_mb = weight_gb * 1024.0  # 4915.2 MB
        dwm_reserve_mb = 640.0 if model_resource_manager.sys_is_windows() else 256.0
        compute_scratch_mb = max(320.0, min(1024.0, weight_gb * 96.0))
        kv_4096_mb = (
            model_resource_manager.kv_cache_gb(arch, 4096, kv_dtype="q8_0") * 1024.0
        )
        # Target vram_for_weights = 4750 MB (< 4915.2 MB weight_mb, but > 36 * (4915.2 / 38) = 4656.5 MB)
        target_vram_free_mb = 4750.0 + kv_4096_mb + dwm_reserve_mb + compute_scratch_mb
        tight_vram_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 8000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Tight GPU",
                        "vram_free_mb": target_vram_free_mb,
                        "vram_total_mb": 8192.0,
                    }
                ]
            },
        }
        hybrid = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b",
            weight_gb=weight_gb,
            hw_snapshot=tight_vram_hw,
            requested_ctx=4096,
        )
        self.assertTrue(hybrid["allowed"])
        self.assertNotEqual(hybrid["fit_mode"], "GPU_FULL")
        self.assertNotEqual(hybrid["n_gpu_layers"], 999)
        self.assertEqual(hybrid["fit_mode"], "HYBRID_GPU_RAM_OFFLOAD")
        self.assertLess(hybrid["n_gpu_layers"], arch.num_layers)
        self.assertGreater(hybrid["ram_weights_gb"], 0.0)

        # 3. When vram_for_weights >= weight_mb, GPU_FULL accounts full weight_mb on GPU and 0.0 on RAM
        exact_vram_free_mb = (
            weight_mb + kv_4096_mb + dwm_reserve_mb + compute_scratch_mb + 64.0
        )
        exact_vram_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "avail_phys_mb": 16000.0,
                "commit_total_mb": 8000.0,
                "commit_limit_mb": 32000.0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "Exact GPU",
                        "vram_free_mb": exact_vram_free_mb,
                        "vram_total_mb": 8192.0,
                    }
                ]
            },
        }
        full = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3-8b",
            weight_gb=weight_gb,
            hw_snapshot=exact_vram_hw,
            requested_ctx=4096,
        )
        self.assertEqual(full["fit_mode"], "GPU_FULL")
        self.assertEqual(full["n_gpu_layers"], 999)
        self.assertEqual(full["gpu_weights_gb"], round(weight_mb / 1024.0, 2))
        self.assertEqual(full["ram_weights_gb"], 0.0)

    def test_reserve_output_cascade_and_t54_canonical_prefix(self):
        sec_str = f"API key is {_dynamic_fake_secret()}"
        canon = model_resource_manager.canonicalize_zone_blocks(
            [
                ("z_file.py", "def z(): pass"),
                ("secret.py", sec_str),
                ("a_file.py", "def a(): pass"),
            ]
        )
        self.assertNotIn(_dynamic_fake_secret(), canon)
        self.assertLess(canon.index("def a()"), canon.index("def z()"))

        cascade = model_resource_manager.enforce_context_budget_with_cascade(
            sections={
                "system": "System core",
                "grounded_web": "W" * 3000,
                "project_files": "P" * 4000,
                "user_query": "Keep my question intact",
            },
            deployed_n_ctx=2048,
            max_output_tokens=768,
        )
        self.assertEqual(cascade["sections"]["user_query"], "Keep my question intact")
        self.assertTrue(any(s.startswith("stage") for s in cascade["stages_applied"]))

    def test_linux_memory_commit_overcommit_modes_and_advisories(self):
        fake_meminfo = (
            "MemTotal:       32768000 kB\n"
            "MemFree:         4096000 kB\n"
            "MemAvailable:   20971520 kB\n"
            "Cached:          4194304 kB\n"
            "SwapTotal:       4194304 kB\n"
            "SwapFree:        4194304 kB\n"
            "CommitLimit:    16777216 kB\n"
            "Committed_AS:   18432000 kB\n"
        )

        def _make_fake_path(overcommit_content: str | Exception):
            class _FakePath:
                def __init__(self, raw: str | Path):
                    self._raw = str(raw).replace("\\", "/")

                def read_text(self, *args, **kwargs) -> str:
                    if self._raw == "/proc/meminfo":
                        return fake_meminfo
                    if self._raw == "/proc/sys/vm/overcommit_memory":
                        if isinstance(overcommit_content, Exception):
                            raise overcommit_content
                        return overcommit_content
                    raise FileNotFoundError(self._raw)

            return _FakePath

        with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"):
            for raw_val, expected_mode, expected_enforced in (
                ("0\n", 0, False),
                ("1\n", 1, False),
                ("2\n", 2, True),
                (OSError("permission denied"), 0, False),
            ):
                with mock.patch.object(
                    hardware_deep_probe, "Path", _make_fake_path(raw_val)
                ):
                    mem = hardware_deep_probe.read_memory_commit_info()
                self.assertTrue(mem["available"])
                self.assertEqual(mem["source"], "linux-procfs")
                self.assertEqual(mem["overcommit_mode"], expected_mode)
                self.assertEqual(mem["commit_enforced"], expected_enforced)
                self.assertEqual(mem["avail_phys_mb"], 20480.0)
                self.assertEqual(mem["commit_limit_mb"], 16384.0)
                self.assertEqual(mem["commit_total_mb"], 18000.0)
                self.assertGreater(mem["commit_pct"], 100.0)
                self.assertEqual(mem["page_avail_mb"], 4096.0)

        fake_budget = hardware_telemetry.HardwareBudget(
            compute_tier="HIGH",
            max_context_bytes=8 * 1024 * 1024,
            allow_speculation=True,
            thread_pool_limit=4,
            throttle_warning=None,
            reasons=[],
            avail_ram_mb=20480.0,
        )
        fake_base = {
            "platform": "Linux",
            "cpu_load_pct": 10.0,
            "battery": None,
            "budget": fake_budget,
        }
        fake_static = {
            "os": "Linux-test",
            "cpu_name": "Test CPU",
            "physical_cores": 8,
            "logical_cores": 16,
            "cpu_max_mhz": 3600,
            "l2_cache_kb": None,
            "l3_cache_kb": None,
            "isa": {
                "sse2": True,
                "sse3": True,
                "avx": True,
                "avx2": True,
                "avx512f": False,
            },
            "dxgi_adapters": [],
            "vulkan_present": False,
        }
        fake_gpu = {
            "available": True,
            "source": "linux-nvml",
            "gpus": [{"name": "Test GPU", "vram_free_mb": 11000.0}],
        }

        with (
            mock.patch.object(
                hardware_deep_probe.hardware_telemetry.HardwareTelemetry,
                "get_system_snapshot",
                return_value=fake_base,
            ),
            mock.patch.object(
                hardware_deep_probe,
                "_query_static_host_metadata",
                return_value=fake_static,
            ),
            mock.patch.object(hardware_deep_probe, "probe_gpus", return_value=fake_gpu),
            mock.patch.object(
                hardware_deep_probe,
                "_read_storage_stats",
                return_value={
                    "drive": "/",
                    "total_gb": 500.0,
                    "used_gb": 100.0,
                    "free_gb": 400.0,
                },
            ),
        ):
            # Linux overcommit_mode=0 with commit_pct >= 88% emits NO Windows Commit Charge advisory
            linux_oc0 = {
                "available": True,
                "source": "linux-procfs",
                "avail_phys_mb": 20480.0,
                "memory_load_pct": 36.0,
                "page_avail_mb": 4096.0,
                "commit_total_mb": 18000.0,
                "commit_limit_mb": 16384.0,
                "commit_pct": 109.9,
                "overcommit_mode": 0,
                "commit_enforced": False,
            }
            with mock.patch.object(
                hardware_deep_probe, "read_memory_commit_info", return_value=linux_oc0
            ):
                snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=1)
            self.assertEqual(snap["advisories"], [])

            # Linux overcommit_mode=2 with commit_pct >= 88% emits Linux commit-limit advisory (not Windows)
            linux_oc2 = dict(
                linux_oc0, overcommit_mode=2, commit_enforced=True, commit_pct=94.5
            )
            with mock.patch.object(
                hardware_deep_probe, "read_memory_commit_info", return_value=linux_oc2
            ):
                snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=1)
            self.assertTrue(
                any("Linux Commit Limit high" in a for a in snap["advisories"])
            )
            self.assertFalse(
                any("Windows Commit Charge" in a for a in snap["advisories"])
            )

            # Linux overcommit_mode=0 with high memory_load_pct and low swap emits Linux memory-pressure advisory
            linux_pressure = dict(linux_oc0, memory_load_pct=93.5, page_avail_mb=256.0)
            with mock.patch.object(
                hardware_deep_probe,
                "read_memory_commit_info",
                return_value=linux_pressure,
            ):
                snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=1)
            self.assertTrue(
                any("Linux memory pressure high" in a for a in snap["advisories"])
            )
            self.assertFalse(
                any("Windows Commit Charge" in a for a in snap["advisories"])
            )

            # Windows snapshot and legacy snapshot without source emit Windows Commit Charge advisory
            for win_mem in (
                {
                    "source": "win32-kernel32+psapi",
                    "commit_pct": 92.0,
                    "commit_enforced": True,
                },
                {"commit_pct": 92.0},
            ):
                with mock.patch.object(
                    hardware_deep_probe, "read_memory_commit_info", return_value=win_mem
                ):
                    snap = hardware_deep_probe.get_deep_hardware_snapshot(
                        cpu_sample_ms=1
                    )
                self.assertTrue(
                    any("Windows Commit Charge high" in a for a in snap["advisories"])
                )

    def test_solver_os_aware_linux_overcommit_and_windows_commit_clamping(self):
        # Linux linux-procfs with overcommit_mode=0 admits model using MemAvailable (not Collapsed Committed_AS)
        linux_oc0_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "source": "linux-procfs",
                "avail_phys_mb": 20480.0,
                "page_avail_mb": 8192.0,
                "commit_total_mb": 18000.0,
                "commit_limit_mb": 16384.0,
                "overcommit_mode": 0,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "RTX 3060 12GB",
                        "vram_free_mb": 11000.0,
                        "vram_total_mb": 12288.0,
                    }
                ]
            },
        }
        solved_oc0 = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3.5:4b", weight_gb=2.8, hw_snapshot=linux_oc0_hw
        )
        self.assertEqual(solved_oc0["fit_mode"], "GPU_FULL")
        self.assertTrue(solved_oc0["allowed"])
        self.assertEqual(solved_oc0["effective_ram_mb"], 20480.0)

        # Linux linux-procfs with overcommit_mode=2 (commit_enforced=True) clamps to 0.0 and blocks
        linux_oc2_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {
                "source": "linux-procfs",
                "avail_phys_mb": 20480.0,
                "page_avail_mb": 8192.0,
                "commit_total_mb": 18000.0,
                "commit_limit_mb": 16384.0,
                "overcommit_mode": 2,
                "commit_enforced": True,
            },
            "gpu": {
                "gpus": [
                    {
                        "name": "RTX 3060 12GB",
                        "vram_free_mb": 11000.0,
                        "vram_total_mb": 12288.0,
                    }
                ]
            },
        }
        solved_oc2 = model_resource_manager.solve_optimal_runtime_profile(
            "qwen3.5:4b", weight_gb=2.8, hw_snapshot=linux_oc2_hw
        )
        self.assertEqual(solved_oc2["effective_ram_mb"], 0.0)
        self.assertEqual(solved_oc2["fit_mode"], "LOW_HEADROOM_WARN")
        self.assertFalse(solved_oc2["allowed"])

        # Windows snapshot and legacy snapshot without source continue clamping by commit_limit - commit_total
        for mem_payload in (
            {
                "source": "win32-kernel32+psapi",
                "avail_phys_mb": 20480.0,
                "commit_total_mb": 18000.0,
                "commit_limit_mb": 16384.0,
                "commit_enforced": True,
            },
            {
                "avail_phys_mb": 20480.0,
                "commit_total_mb": 18000.0,
                "commit_limit_mb": 16384.0,
            },
        ):
            hw = {
                "cpu": {"physical_cores": 8, "logical_cores": 16},
                "memory": mem_payload,
                "gpu": {
                    "gpus": [
                        {
                            "name": "RTX 3060 12GB",
                            "vram_free_mb": 11000.0,
                            "vram_total_mb": 12288.0,
                        }
                    ]
                },
            }
            res = model_resource_manager.solve_optimal_runtime_profile(
                "qwen3.5:4b", weight_gb=2.8, hw_snapshot=hw
            )
            self.assertEqual(res["effective_ram_mb"], 0.0)
            self.assertEqual(res["fit_mode"], "LOW_HEADROOM_WARN")
            self.assertFalse(res["allowed"])

    def test_gguf_nested_array_depth_cap_and_recursion_error_guard(self):
        def _wstr(s: str) -> bytes:
            b = s.encode("utf-8")
            return struct.pack("<Q", len(b)) + b

        with tempfile.TemporaryDirectory() as td:
            # Negative control: 1,200 nested ARRAY headers must fail closed without RecursionError
            nested_path = Path(td) / "nested_arrays_bomb.gguf"
            buf = bytearray(b"GGUF")
            buf += struct.pack("<IQQ", 3, 0, 1)
            buf += _wstr("evil.nested") + struct.pack("<I", 9)
            for _ in range(1200):
                buf += struct.pack("<IQ", 9, 1)
            buf += struct.pack("<IQ", 4, 1) + struct.pack("<I", 42)
            nested_path.write_bytes(bytes(buf))

            res = model_resource_manager.inspect_gguf_metadata(nested_path)
            self.assertFalse(res["valid"])
            self.assertIn("depth", res["error"].lower())

            # resolve_model_arch fails closed by default on malformed GGUF; explicit strict_gguf=False allows fallback
            with self.assertRaises(ValueError):
                model_resource_manager.resolve_model_arch(
                    "qwen3.5:4b", gguf_path=nested_path
                )
            spec = model_resource_manager.resolve_model_arch(
                "qwen3.5:4b", gguf_path=nested_path, strict_gguf=False
            )
            self.assertEqual(spec.source, "curated-arch")

            # Defense-in-depth negative control: unexpected RecursionError returns valid=False
            valid_path = Path(td) / "valid.gguf"
            _build_minimal_gguf(
                valid_path, arch="qwen3", layers=32, kv_heads=8, key_len=128, ctx=32768
            )
            with mock.patch.object(
                model_resource_manager,
                "_skip_or_read_gguf_value",
                side_effect=RecursionError("simulated recursion"),
            ):
                rec_res = model_resource_manager.inspect_gguf_metadata(valid_path)
            self.assertFalse(rec_res["valid"])
            self.assertIn("simulated recursion", rec_res["error"])

    def test_linux_cpu_isa_flags_token_parsing(self):
        def _run_with_cpuinfo(cpuinfo_text: str) -> dict[str, bool]:
            class _FakeCpuInfoPath:
                def __init__(self, _raw: str | Path):
                    pass

                def read_text(self, *args, **kwargs) -> str:
                    return cpuinfo_text

            with (
                mock.patch.object(hardware_deep_probe.sys, "platform", "linux"),
                mock.patch.object(hardware_deep_probe, "Path", _FakeCpuInfoPath),
            ):
                return hardware_deep_probe._query_cpu_isa_flags()

        # pni maps to sse3; avx2 does NOT trigger avx substring false positive
        res_pni_avx2 = _run_with_cpuinfo(
            "processor\t: 0\n"
            "model name\t: Intel(R) Core(TM) avx avx512f\n"
            "flags\t\t: fpu vme de pse tsc sse sse2 pni ssse3 avx2\n"
        )
        self.assertTrue(res_pni_avx2["sse2"])
        self.assertTrue(res_pni_avx2["sse3"])
        self.assertFalse(res_pni_avx2["avx"])
        self.assertTrue(res_pni_avx2["avx2"])
        self.assertFalse(res_pni_avx2["avx512f"])

        # Non-flags lines such as model name must be ignored
        res_non_flags = _run_with_cpuinfo(
            "processor\t: 0\n"
            "model name\t: Fake CPU sse2 sse3 pni avx avx2 avx512f\n"
            "bugs\t\t: sse2 pni avx2\n"
            "flags\t\t: fpu sse\n"
        )
        self.assertEqual(
            res_non_flags,
            {
                "sse2": False,
                "sse3": False,
                "avx": False,
                "avx2": False,
                "avx512f": False,
            },
        )


class TestOvermindTraceChassisReplayAndEvals(unittest.TestCase):
    def test_t51_trace_redaction_and_otel_attributes(self):
        with tempfile.TemporaryDirectory() as td:
            tc = agent_trace_otel.TraceCollector(traces_dir=Path(td))
            ids = tc.new_ids()
            rec = tc.record_span(
                agent_trace_otel.TraceSpan(
                    trace_id=ids["trace_id"],
                    span_id=ids["span_id"],
                    name="chat.turn",
                    span_type="llm_call",
                    capability_id="chat.general",
                    conversation_id="conv_1",
                    topic_branch_id="branch_a",
                    input_redacted=f"Token={_dynamic_fake_secret()}",
                    output_redacted="ok",
                    input_tokens=None,
                )
            )
            self.assertEqual(rec["input_redacted"], "[REDACTED_SECRET]")
            self.assertNotIn("gen_ai.usage.input_tokens", rec["otel_attributes"])
            self.assertEqual(rec["otel_attributes"]["gen_ai.agent.id"], "chat.general")

    def test_ast_chassis_anchor_matching_and_unmatched_stamping(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "demo_mod.py"
            src.write_text(
                "def helper():\n    return 1\n\ndef entry():\n    return helper()\n",
                encoding="utf-8",
            )
            chassis = ast_chassis_verifier.extract_chassis(td)
            reach = ast_chassis_verifier.reachable_names("demo_mod.entry", chassis)
            self.assertIn("helper", reach)

            checked = ast_chassis_verifier.verify_capability_anchors(
                {
                    "anchors": [
                        {
                            "file": "demo_mod.py",
                            "qualname": "entry",
                            "span": "demo_mod.py#L4-L5",
                        },
                        {"file": "demo_mod.py", "qualname": "ghost_fn"},
                    ]
                },
                chassis,
            )
            self.assertTrue(checked["anchors"][0]["anchor_matched"])
            self.assertFalse(checked["anchors"][1]["anchor_matched"])

    def test_replay_tool_provider_idempotency_and_step_headroom(self):
        spans = [
            {
                "span_type": "tool",
                "tool_name": "read_file",
                "tool_args": {"path": "a.py"},
                "tool_result": "code",
                "status": "ok",
            },
            {
                "span_type": "tool",
                "tool_name": "write_file",
                "tool_args": {"path": "a.py"},
                "tool_result": "saved",
                "status": "ok",
            },
        ]
        prov = replay_simulator.ReplayToolProvider.from_trace_spans(spans)
        # First read hits exact; second read reuses via idempotent_read
        r1 = prov.execute("read_file", {"path": "a.py"})
        r2 = prov.execute("read_file", {"path": "a.py"})
        self.assertEqual(r1.match_tier, "exact")
        self.assertEqual(r2.match_tier, "idempotent_read")
        # Mutating tool consumes strictly once; second call misses
        w1 = prov.execute("write_file", {"path": "a.py"})
        w2 = prov.execute("write_file", {"path": "a.py"})
        self.assertTrue(w1.matched)
        self.assertFalse(w2.matched)
        self.assertEqual(replay_simulator.resolve_max_steps(recorded_tool_calls=10), 20)

    def test_t51_sandboxed_eval_blocks_escape_and_compares_runs(self):
        with self.assertRaises(PermissionError):
            trajectory_evals.run_sandboxed_eval_script(
                "import os\ndef evaluate(s): return 1.0", {}
            )
        with self.assertRaises(PermissionError):
            trajectory_evals.run_sandboxed_eval_script(
                "def evaluate(s): return __import__('os')", {}
            )

        ok_res = trajectory_evals.run_sandboxed_eval_script(
            "def evaluate(s): return ('ok' in s.get('output', ''), 'checked')",
            {"output": "all ok"},
        )
        self.assertEqual(ok_res["score"], 1.0)

        diff = trajectory_evals.compare_eval_runs(
            baseline_rows={"r1": {"score": 0.4}, "r2": {"score": None}},
            candidate_rows={"r1": {"score": 0.9}, "r2": {"score": 0.5}},
        )
        self.assertEqual(diff["paired"], 1)
        self.assertEqual(diff["overall"]["status"], trajectory_evals.IMPROVED)
        self.assertEqual(diff["wins"], 1)


class TestLeakageSafeFineTuneAndMcpApps(unittest.TestCase):
    def test_group_splits_zero_leakage_and_familyspec_grpo(self):
        with tempfile.TemporaryDirectory() as td:
            sec = _dynamic_fake_secret()
            pairs = [
                {
                    "group_id": "conv_1",
                    "user": "How do I sort a list?",
                    "assistant": "Use sorted(items) cleanly.",
                },
                {
                    "group_id": "conv_2",
                    "user": "Explain Python dicts.",
                    "assistant": "Dicts map hashable keys to values.",
                },
                {
                    "group_id": "conv_3",
                    "user": "What is KV cache?",
                    "assistant": "KV cache stores past attention keys and values.",
                },
                {
                    "group_id": "conv_4",
                    "user": "Show secret leak",
                    "assistant": f"Here is {sec}",
                },
            ]
            empty_sess = Path(td) / "empty_sess"
            empty_sess.mkdir()
            splits = finetune_studio.build_group_safe_splits(
                sessions_dir=empty_sess, extra_pairs=pairs, output_dir=Path(td) / "ds"
            )
            self.assertTrue(splits["success"])
            self.assertTrue(splits["zero_group_overlap"])
            self.assertEqual(splits["kept_examples"], 3)
            self.assertGreaterEqual(
                splits["skipped_reasons"].get("secret_detected", 0), 1
            )

            art = finetune_studio.generate_finetune_artifacts(
                "gemma3-270m",
                splits["dataset_path"],
                output_name="test-lora",
                output_dir=Path(td) / "job",
                enable_grpo_stage=True,
            )
            self.assertTrue(art["success"])
            self.assertEqual(art["family_spec"]["key"], "gemma3")
            script_txt = Path(art["script_path"]).read_text(encoding="utf-8")
            self.assertIn("train_on_responses_only", script_txt)
            self.assertIn("zero supervised tokens", script_txt)
            self.assertTrue(Path(art["grpo_script_path"]).is_file())

            log_p = Path(td) / "oom.log"
            log_p.write_text(
                "Traceback...\ntorch.OutOfMemoryError: CUDA out of memory.\n",
                encoding="utf-8",
            )
            fail = finetune_studio.classify_training_failure(log_p)
            self.assertEqual(fail["code"], "gpu_memory_exhausted")

    def test_generate_finetune_artifacts_rejects_control_chars_and_encodes_literals(
        self,
    ):
        def _extract_top_level_assigns(src: str) -> dict[str, list[ast.Assign]]:
            tree = ast.parse(src)
            found: dict[str, list[ast.Assign]] = {}
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            found.setdefault(tgt.id, []).append(node)
            return found

        with tempfile.TemporaryDirectory() as td:
            # 1. Control characters (\n, \r, \x00) must fail closed before writing artifacts
            bad_inputs = [
                'dataset.jsonl"\nHUGUR_INJECTION_MARKER = "inert_marker"\n_tail = "',
                "dataset.jsonl\n",
                "dataset.jsonl\rtrain.jsonl",
                "dataset.jsonl\x00.jsonl",
            ]
            for idx, bad_ds in enumerate(bad_inputs):
                job_dir = Path(td) / f"bad_job_{idx}"
                res = finetune_studio.generate_finetune_artifacts(
                    "gemma3-270m",
                    bad_ds,
                    output_name=f"bad-case-{idx}",
                    output_dir=job_dir,
                    enable_grpo_stage=True,
                )
                self.assertFalse(res["success"])
                self.assertFalse(job_dir.exists())

            # 2. Valid edge-case paths (empty default, Windows backslashes/spaces/single quotes, POSIX double quotes)
            cases = [
                ("   ", "dataset.jsonl"),
                (
                    r"  C:\datasets\my 'quoted' dir\train.jsonl  ",
                    r"C:\datasets\my 'quoted' dir\train.jsonl",
                ),
                (
                    '/tmp/datasets/my "quoted" `md` train.jsonl',
                    '/tmp/datasets/my "quoted" `md` train.jsonl',
                ),
            ]
            for idx, (raw_ds, expected_ds) in enumerate(cases):
                job_dir = Path(td) / f"ok_job_{idx}"
                art = finetune_studio.generate_finetune_artifacts(
                    "gemma3-270m",
                    raw_ds,
                    output_name=f"ok-case-{idx}",
                    output_dir=job_dir,
                    enable_grpo_stage=True,
                )
                self.assertTrue(
                    art["success"], msg=f"Unexpected failure for {raw_ds!r}: {art}"
                )

                script_src = Path(art["script_path"]).read_text(encoding="utf-8")
                grpo_src = Path(art["grpo_script_path"]).read_text(encoding="utf-8")
                nb = json.loads(Path(art["notebook_path"]).read_text(encoding="utf-8"))
                nb_code_src = "".join(nb["cells"][2]["source"])
                nb_md_src = "".join(nb["cells"][0]["source"])

                for src in (script_src, grpo_src, nb_code_src):
                    assigns = _extract_top_level_assigns(src)
                    self.assertEqual(len(assigns.get("DATASET_PATH", [])), 1)
                    val_node = assigns["DATASET_PATH"][0].value
                    self.assertIsInstance(val_node, ast.Constant)
                    self.assertEqual(val_node.value, expected_ds)
                    self.assertNotIn("HUGUR_INJECTION_MARKER", assigns)

                # Markdown header cell must not contain raw backticks inside the inline code span
                self.assertEqual(nb_md_src.count("`"), 2)

    def test_mcp_apps_host_includes_hardware_and_eval_panes(self):
        mgr = mcp_apps_host.McpAppsHostManager()
        uris = {r["uri"] for r in mgr.list_resources()}
        self.assertIn("ui://hugur/hardware-resource-inspector", uris)
        self.assertIn("ui://hugur/eval-replay-matrix", uris)

        # Ensure Studio MCP host uses monochrome theme tokens and textContent (no innerHTML sinks)
        host_js = (_ROOT_DIR / "desktop" / "ui" / "mcp_app_host.js").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("innerHTML", host_js)
        self.assertNotIn("#0f172a", host_js)
        self.assertIn("hugur-aux-drawer", host_js)
        self.assertIn("sandbox", host_js)


class TestLiveHttpBridgeEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler

        cls.token = PAI_BRIDGE_TOKEN
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _req(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict | None = None,
        auth: bool = True,
    ):
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if auth:
            headers["X-PAI-Token"] = self.token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_live_endpoints_auth_hardware_finetune_traces_and_mcp_apps(self):
        # 1. Auth guard (B1) rejects unauthenticated hardware deep_status (403 Forbidden)
        code_noauth, _ = self._req("/api/hardware/deep_status", auth=False)
        self.assertEqual(code_noauth, 403)

        # 2. Live /api/doctor & /api/hardware/deep_status & /api/hardware/model_fit_matrix
        code_doc, doc = self._req("/api/doctor")
        self.assertEqual(code_doc, 200)
        self.assertLessEqual(doc["ram"]["available_gb"], doc["ram"]["total_gb"])
        self.assertEqual(doc["deep_hardware"]["schema_version"], 3)

        code_hw, hw = self._req("/api/hardware/deep_status")
        self.assertEqual(code_hw, 200)
        self.assertTrue(hw["success"])
        self.assertIn("cpu", hw["deep_hardware"])

        code_mat, mat = self._req("/api/hardware/model_fit_matrix?profile=max_context")
        self.assertEqual(code_mat, 200)
        self.assertTrue(mat["success"])

        # 3. Profile persistence inside isolated PAI_CONFIG_DIR
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            c_bad, _ = self._req(
                "/api/hardware/tune_profile",
                method="POST",
                payload={"profile": "hacked"},
            )
            self.assertEqual(c_bad, 400)
            c_ok, r_ok = self._req(
                "/api/hardware/tune_profile",
                method="POST",
                payload={"profile": "max_speed"},
            )
            self.assertEqual(c_ok, 200)
            self.assertEqual(r_ok["profile"], "max_speed")

            # 4. Group-safe splits + GRPO generate + telemetry containment
            c_sp, sp = self._req(
                "/api/finetune/build_splits",
                method="POST",
                payload={
                    "extra_pairs": [
                        {
                            "group_id": "g1",
                            "user": "Explain Python generators cleanly.",
                            "assistant": "Generators yield values lazily via yield.",
                        },
                        {
                            "group_id": "g2",
                            "user": "What is CUDA VRAM?",
                            "assistant": "VRAM is high-bandwidth GPU memory for tensors.",
                        },
                    ]
                },
            )
            self.assertEqual(c_sp, 200)
            self.assertTrue(sp["zero_group_overlap"])

            c_gen, gen = self._req(
                "/api/finetune/generate",
                method="POST",
                payload={
                    "recipe_id": "gemma3-270m",
                    "dataset_path": sp["dataset_path"],
                    "output_name": "live-http-test",
                    "enable_grpo_stage": True,
                },
            )
            self.assertEqual(c_gen, 200)
            self.assertTrue(gen["success"])
            self.assertTrue(Path(gen["grpo_script_path"]).is_file())

            c_tel, tel = self._req(
                f"/api/finetune/telemetry?job_dir={urllib.parse.quote(gen['output_dir'])}"
            )
            self.assertEqual(c_tel, 200)
            self.assertTrue(tel["success"])

            c_esc, _ = self._req(
                f"/api/finetune/telemetry?job_dir={urllib.parse.quote(str(Path(td).parent))}"
            )
            self.assertEqual(c_esc, 403)

        # 5. Eval Replay Compare & Traces
        c_cmp, cmp_res = self._req(
            "/api/eval/replay_compare",
            method="POST",
            payload={
                "baseline_rows": {"1": {"score": 0.5}},
                "candidate_rows": {"1": {"score": 0.9}},
            },
        )
        self.assertEqual(c_cmp, 200)
        self.assertEqual(cmp_res["comparison"]["overall"]["status"], "improved")

        c_tr, tr = self._req("/api/traces/recent")
        self.assertEqual(c_tr, 200)
        self.assertIn("spans", tr)

        # 6. SEP-1865 MCP Apps Hardware Inspector & destructive confirm gate
        c_res, res_p = self._req(
            "/api/mcp_apps/resource?uri=ui://hugur/hardware-resource-inspector"
        )
        self.assertEqual(c_res, 200)
        self.assertIn("CPU / Memory / GPU", res_p["resource"]["html"])

        c_call_ro, call_ro = self._req(
            "/api/mcp_apps/call",
            method="POST",
            payload={"name": "refresh_hardware_deep_status", "confirm": False},
        )
        self.assertEqual(c_call_ro, 200)
        self.assertIn("cpu", call_ro["structuredContent"])

        c_call_mut, call_mut = self._req(
            "/api/mcp_apps/call",
            method="POST",
            payload={"name": "reclaim_idle_memory", "confirm": False},
        )
        self.assertEqual(c_call_mut, 403)
        self.assertTrue(call_mut["needs_confirmation"])

    def test_finetune_generate_rejects_dataset_path_injection_and_encodes_quotes(self):
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            dataset_input = (
                'dataset.jsonl"\nHUGUR_INJECTION_MARKER = "inert_marker"\n_tail = "'
            )
            code_inj, res_inj = self._req(
                "/api/finetune/generate",
                method="POST",
                payload={
                    "recipe_id": "gemma3-270m",
                    "dataset_path": dataset_input,
                    "output_name": "inj-test-lora",
                    "enable_grpo_stage": True,
                },
            )
            self.assertEqual(code_inj, 400)
            self.assertFalse(res_inj["success"])

            code_trail, res_trail = self._req(
                "/api/finetune/generate",
                method="POST",
                payload={
                    "recipe_id": "gemma3-270m",
                    "dataset_path": "dataset.jsonl\n",
                    "output_name": "trail-nl-lora",
                    "enable_grpo_stage": True,
                },
            )
            self.assertEqual(code_trail, 400)
            self.assertFalse(res_trail["success"])

            quoted_input = (
                'dataset.jsonl"; HUGUR_INJECTION_MARKER = "inert_marker"; _tail = "'
            )
            code_q, res_q = self._req(
                "/api/finetune/generate",
                method="POST",
                payload={
                    "recipe_id": "gemma3-270m",
                    "dataset_path": quoted_input,
                    "output_name": "quoted-ds-lora",
                    "enable_grpo_stage": True,
                },
            )
            self.assertEqual(code_q, 200)
            self.assertTrue(res_q["success"])

            nb = json.loads(Path(res_q["notebook_path"]).read_text(encoding="utf-8"))
            sources = [
                Path(res_q["script_path"]).read_text(encoding="utf-8"),
                Path(res_q["grpo_script_path"]).read_text(encoding="utf-8"),
                "".join(nb["cells"][2]["source"]),
            ]
            for src in sources:
                tree = ast.parse(src)
                assigns = [
                    (tgt.id, node.value)
                    for node in tree.body
                    if isinstance(node, ast.Assign)
                    for tgt in node.targets
                    if isinstance(tgt, ast.Name)
                ]
                names = [n for n, _ in assigns]
                self.assertNotIn("HUGUR_INJECTION_MARKER", names)
                ds_vals = [
                    v.value
                    for n, v in assigns
                    if n == "DATASET_PATH" and isinstance(v, ast.Constant)
                ]
                self.assertEqual(ds_vals, [quoted_input])

    def test_model_workbench_endpoint_auth_cache_and_ui_retirement(self):
        import desktop.bridge_server as bs

        # 1. Negative control: unauthenticated request rejected (403)
        code_noauth, _ = self._req("/api/hardware/model_workbench", auth=False)
        self.assertEqual(code_noauth, 403)

        # 2. Negative control: invalid profile rejected (400)
        code_bad_prof, res_bad = self._req(
            "/api/hardware/model_workbench?profile=evil_mode"
        )
        self.assertEqual(code_bad_prof, 400)
        self.assertFalse(res_bad["success"])

        # 3. 5-second server-side hardware snapshot cache & invalidation
        bs._invalidate_workbench_hw_cache()
        fake_snap = {
            "schema_version": 2,
            "cpu": {"physical_cores": 8, "logical_cores": 16, "isa": {"avx2": True}},
            "memory": {
                "ram_total_mb": 32768.0,
                "ram_available_mb": 11673.6,
                "commit_total_mb": 20000.0,
                "commit_limit_mb": 40000.0,
                "commit_pct": 50.0,
            },
            "gpu": {
                "available": True,
                "source": "mock",
                "gpus": [
                    {
                        "name": "NVIDIA RTX 4060",
                        "vram_total_mb": 8192.0,
                        "vram_free_mb": 6348.8,
                        "vram_used_mb": 1843.2,
                        "temp_c": 44,
                    }
                ],
            },
            "budget": {"compute_tier": "BALANCED"},
            "wddm_spillover_risk": False,
            "advisories": [],
        }
        fake_models = [
            {"name": "qwen2.5-coder:7b", "size_gb": 4.7},
            {"name": "gemma3:27b", "size_gb": 18.0},
        ]
        fake_sidecar_tel = {"running": False, "slots": [], "metrics_excerpt": {}}
        fake_mem_status = {
            "ram_total_mb": 32768.0,
            "ram_available_mb": 11673.6,
            "vram_mb": 8192,
            "llama_running": False,
            "ollama_loaded_models": [],
            "active_engines": [],
            "top_external_apps": [{"name": "chrome", "ram_mb": 1200.0}],
        }
        fake_mgr = mock.MagicMock()
        fake_mgr.get_llama_runtime_telemetry.return_value = fake_sidecar_tel
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            mock.patch.object(
                bs.hardware_deep_probe,
                "get_deep_hardware_snapshot",
                return_value=fake_snap,
            ) as mock_probe,
            mock.patch.object(
                bs, "get_all_installed_local_models", return_value=(fake_models, "mock")
            ),
            mock.patch.object(bs, "_get_active_sidecar_manager", return_value=fake_mgr),
            mock.patch.object(
                bs.memory_optimizer,
                "get_memory_optimizer_status",
                return_value=fake_mem_status,
            ),
            mock.patch.object(
                bs.memory_optimizer,
                "prepare_memory_for_engine",
                return_value={
                    "freed_mb": 512,
                    "avail_ram_mb": 12185.6,
                    "actions": ["trimmed"],
                },
            ),
            mock.patch.object(
                bs.memory_optimizer,
                "get_top_external_memory_consumers",
                return_value=[{"name": "chrome", "ram_mb": 1200.0}],
            ),
        ):
            c1, r1 = self._req("/api/hardware/model_workbench")
            self.assertEqual(c1, 200)
            self.assertTrue(r1["success"])
            self.assertFalse(r1["cached"])
            self.assertEqual(r1["cache_ttl_s"], 5.0)
            self.assertIn("deep_hardware", r1)
            self.assertIn("sidecar_telemetry", r1)
            self.assertIn("profile", r1)
            self.assertIn("memory_status", r1)
            self.assertIn("active_model", r1)
            self.assertEqual(len(r1["fit_matrix"]), 2)
            self.assertEqual(mock_probe.call_count, 1)

            # Second rapid call hits 5-second cache
            c2, r2 = self._req("/api/hardware/model_workbench?profile=max_context")
            self.assertEqual(c2, 200)
            self.assertTrue(r2["cached"])
            self.assertEqual(r2["profile"], "max_context")
            self.assertEqual(mock_probe.call_count, 1)

            # Explicit refresh=1 bypasses cache
            c3, r3 = self._req("/api/hardware/model_workbench?refresh=1")
            self.assertEqual(c3, 200)
            self.assertFalse(r3["cached"])
            self.assertEqual(mock_probe.call_count, 2)

            # POST /api/system/optimize_memory invalidates cache
            c_opt, r_opt = self._req(
                "/api/system/optimize_memory",
                method="POST",
                payload={"stop_all_engines": True},
            )
            self.assertEqual(c_opt, 200)
            self.assertTrue(r_opt["success"])

            c4, r4 = self._req("/api/hardware/model_workbench")
            self.assertEqual(c4, 200)
            self.assertFalse(r4["cached"])
            self.assertEqual(mock_probe.call_count, 3)

        # 4. UI contract: unified slide-over drawer present, fragmented controls retired
        ui_html = (_ROOT_DIR / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        ui_js = (_ROOT_DIR / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")
        for required_id in (
            'id="model-hardware-drawer"',
            'id="workbench-tab-models"',
            'id="workbench-tab-diagnostics"',
            'id="workbench-preflight-banner"',
            'id="btn-workbench-free-and-activate"',
            'id="btn-workbench-proceed-anyway"',
            'id="btn-settings-open-workbench"',
        ):
            self.assertIn(required_id, ui_html)
        for retired_id in (
            'id="memory-optimizer-modal"',
            'id="btn-models-optimize-ram"',
            'id="btn-reclaim-hw-mem"',
            'id="hw-resource-inline-panel"',
        ):
            self.assertNotIn(retired_id, ui_html)
        self.assertIn("/api/hardware/model_workbench", ui_js)
        self.assertIn("/api/models/preflight_fit", ui_js)

    def test_workbench_preflight_never_silently_activates_over_budget_and_no_duplicate_ids_or_pollers(
        self,
    ):
        import collections
        import re
        import shutil
        import subprocess

        ui_html = (_ROOT_DIR / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        ui_js = (_ROOT_DIR / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")
        ui_css = (_ROOT_DIR / "desktop" / "ui" / "style.css").read_text(
            encoding="utf-8"
        )

        # 1. Zero duplicate HTML IDs (prevents #155/#158 header-memory-pill or selector collisions)
        ids = re.findall(r'\bid="([^"]+)"', ui_html)
        dups = {k: v for k, v in collections.Counter(ids).items() if v > 1}
        self.assertEqual(dups, {}, f"Duplicate HTML IDs detected: {dups}")
        self.assertEqual(ids.count("header-memory-pill"), 1)
        self.assertEqual(ids.count("custom-model-trigger"), 1)
        self.assertEqual(ids.count("header-model-select"), 1)
        self.assertEqual(ids.count("model-hardware-drawer"), 1)

        # 2. Single visibility-aware memory poller, zero raw setInterval calls
        self.assertNotIn("setInterval(", ui_js)
        mem_pollers = re.findall(
            r"const\s+_[a-zA-Z0-9_]*[Mm]emory[a-zA-Z0-9_]*Poller\s*=", ui_js
        )
        self.assertEqual(len(mem_pollers), 1)

        # 3. Workbench drawer participates in master deterministic z-index scale
        drawer_css_match = re.search(
            r"\.workbench-drawer\s*\{[^}]*z-index:\s*var\(--z-drawer\);", ui_css
        )
        self.assertIsNotNone(
            drawer_css_match, ".workbench-drawer must use z-index: var(--z-drawer);"
        )

        # 4. Behavioral Node.js check: switchModel and Free Memory & Activate never silently
        # activate an over-budget, INVALID_GGUF, or preflight-error local model.
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary unavailable for JS behavioral verification")

        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const appJs = fs.readFileSync(process.argv[1], "utf8");

function extractFn(src, name) {
  const re = new RegExp(`^(?:async\\s+)?function\\s+${name}\\s*\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Missing function ${name}`);
  const endIdx = src.indexOf("\n}\n", m.index);
  if (endIdx === -1) throw new Error(`Unclosed function ${name}`);
  return src.slice(m.index, endIdx + 2);
}

const snippet = [
  extractFn(appJs, "_isLocalModelForPreflight"),
  extractFn(appJs, "_isPreflightOverBudgetOrBlocked"),
  extractFn(appJs, "switchModel"),
  extractFn(appJs, "renderWorkbenchPreflightBanner"),
].join("\n\n");

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...c) => c.forEach((x) => set.add(x)),
    remove: (...c) => c.forEach((x) => set.delete(x)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) set.delete(c);
        else set.add(c);
      } else if (force) set.add(c);
      else set.delete(c);
    },
    contains: (c) => set.has(c),
  };
}

function makeEl(id, initialClasses = []) {
  const children = [];
  return {
    id,
    value: "",
    textContent: "",
    classList: makeClassList(initialClasses),
    children,
    replaceChildren() { children.length = 0; },
    appendChild(n) { children.push(n); return n; },
    setAttribute() {},
  };
}

async function run() {
  const els = {
    "workbench-preflight-banner": makeEl("workbench-preflight-banner", ["hidden"]),
    "workbench-preflight-msg": makeEl("workbench-preflight-msg"),
    "btn-workbench-free-and-activate": makeEl("btn-workbench-free-and-activate"),
    "btn-workbench-proceed-anyway": makeEl("btn-workbench-proceed-anyway"),
  };
  const headerModelSelect = { value: "qwen2.5:7b" };
  const calls = [];
  let preflightResponder = async () => ({
    ok: true,
    status: 200,
    json: async () => ({ success: true, fit_mode: "LOW_HEADROOM_WARN", run_ready: false, size_gb: 18, vram_mb: 8192 }),
  });

  const sandbox = {
    API_BASE: "http://127.0.0.1:8765",
    window: { __cloudProviders: [], __configuredCloudModels: [] },
    console: { warn: () => {}, error: () => {} },
    document: {
      getElementById: (id) => els[id] || null,
      createElement: (tag) => makeEl(tag),
      createTextNode: (t) => ({ textContent: t }),
      querySelectorAll: () => [],
    },
    headerModelSelect,
    activeModel: "qwen2.5:7b",
    _workbenchState: { open: false, data: null, pendingPreflight: null },
    openModelHardwareDrawer: async () => { sandbox._workbenchState.open = true; },
    renderWorkbenchModelsTab: () => {},
    updateTriggerLabel: () => {},
    _formatTriggerLabelWithFit: (m) => m,
    updateChatPlaceholderForActiveModel: () => {},
    updateVirtualModelsBarActive: () => {},
    showToast: () => {},
    loadInstalledModels: () => {},
    fetchModelWorkbench: async () => null,
    fetch: async (url, opts = {}) => {
      calls.push({ url, method: opts.method || "GET" });
      if (url.includes("/api/models/preflight_fit")) {
        return preflightResponder(url);
      }
      if (url.includes("/api/models/switch")) {
        return { ok: true, status: 200, json: async () => ({ success: true }) };
      }
      throw new Error(`Unexpected fetch: ${url}`);
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(snippet, sandbox);

  // Case 1: LOW_HEADROOM_WARN never calls /api/models/switch
  headerModelSelect.value = "gemma3:27b";
  const r1 = await sandbox.switchModel("gemma3:27b");
  assert.strictEqual(r1, false);
  assert.strictEqual(calls.some((c) => c.url.includes("/api/models/switch")), false);
  assert.strictEqual(headerModelSelect.value, "qwen2.5:7b");
  assert.strictEqual(sandbox._workbenchState.open, true);
  assert.strictEqual(els["workbench-preflight-banner"].classList.contains("hidden"), false);
  assert.strictEqual(els["btn-workbench-free-and-activate"].classList.contains("hidden"), false);

  // Case 2: INVALID_GGUF blocks activation AND hides Free/Proceed buttons
  calls.length = 0;
  preflightResponder = async () => ({
    ok: true,
    status: 200,
    json: async () => ({ success: true, fit_mode: "INVALID_GGUF", run_ready: false, advisory: "corrupt header" }),
  });
  const r2 = await sandbox.switchModel("bad.gguf");
  assert.strictEqual(r2, false);
  assert.strictEqual(calls.some((c) => c.url.includes("/api/models/switch")), false);
  assert.strictEqual(els["btn-workbench-free-and-activate"].classList.contains("hidden"), true);
  assert.strictEqual(els["btn-workbench-proceed-anyway"].classList.contains("hidden"), true);

  // Case 3: HTTP 500 or network error on preflight_fit fails closed (never silently activates)
  calls.length = 0;
  preflightResponder = async () => ({ ok: false, status: 500, json: async () => ({}) });
  const r3 = await sandbox.switchModel("gemma3:27b");
  assert.strictEqual(r3, false);
  assert.strictEqual(calls.some((c) => c.url.includes("/api/models/switch")), false);

  calls.length = 0;
  preflightResponder = async () => { throw new Error("bridge offline"); };
  const r4 = await sandbox.switchModel("gemma3:27b");
  assert.strictEqual(r4, false);
  assert.strictEqual(calls.some((c) => c.url.includes("/api/models/switch")), false);

  // Case 4: After Free Memory, if model now fits (GPU_FULL, run_ready: true), switchModel activates
  calls.length = 0;
  preflightResponder = async () => ({
    ok: true,
    status: 200,
    json: async () => ({ success: true, fit_mode: "GPU_FULL", run_ready: true }),
  });
  const r5 = await sandbox.switchModel("qwen2.5:14b");
  assert.strictEqual(r5, true);
  assert.strictEqual(calls.some((c) => c.url.includes("/api/models/switch")), true);
  assert.strictEqual(sandbox.activeModel, "qwen2.5:14b");

  // Case 5: Confirm Free Memory & Activate handler does not pass skipPreflight: true
  const freeHandlerIdx = appJs.indexOf("if (btnFreeActivate)");
  assert.ok(freeHandlerIdx !== -1);
  const freeHandlerSlice = appJs.slice(freeHandlerIdx, freeHandlerIdx + 700);
  assert.strictEqual(freeHandlerSlice.includes("skipPreflight: true"), false);
  assert.ok(freeHandlerSlice.includes("await switchModel(targetModel)"));
}

run().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [node_bin, "-e", script, str(_ROOT_DIR / "desktop" / "ui" / "app.js")],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node preflight fail-closed check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
