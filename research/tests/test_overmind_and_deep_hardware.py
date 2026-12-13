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

from research import (
    agent_trace_otel,
    ast_chassis_verifier,
    context_engine,
    finetune_studio,
    hardware_deep_probe,
    hardware_telemetry,
    local_sidecars,
    mcp_apps_host,
    model_family_spec,
    model_resource_manager,
    replay_simulator,
    skill_learner,
    thinking_engine,
    trajectory_evals,
)


def _dynamic_fake_secret() -> str:
    return "".join(["ghp_", "A1B2C3D4" * 4, "E5F6"])


def _build_minimal_gguf(path: Path, arch: str = "qwen3", layers: int = 36, kv_heads: int = 8, key_len: int = 128, ctx: int = 40960) -> None:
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
                self.assertIsNone(hardware_deep_probe._resolve_pinned_system_dll("./nvml.dll"))
                self.assertIsNone(hardware_deep_probe._resolve_pinned_system_dll("..\\nvml.dll"))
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
        self.assertEqual(snap["schema_version"], 2)
        self.assertIn("cpu", snap)
        self.assertIn("memory", snap)
        self.assertIn("gpu", snap)
        for gpu in snap["gpu"].get("gpus") or []:
            for proc in gpu.get("compute_processes") or []:
                self.assertNotIn(proc.get("pid"), (0, 0xFFFFFFFF))
        self.assertIn(snap["budget"]["compute_tier"], ("HIGH", "BALANCED", "COMPRESSED"))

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
            ctx_b = bridge_server._get_adaptive_budget(is_cloud=False, deep_mode=False, has_project=False)
            self.assertEqual(ctx_b.tier, "COMPRESSED")

    def test_gguf_header_parser_and_t52_negative_controls(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test_qwen3.gguf"
            _build_minimal_gguf(p, arch="qwen3", layers=36, kv_heads=8, key_len=128, ctx=40960)
            meta = model_resource_manager.inspect_gguf_metadata(p)
            self.assertTrue(meta["valid"])
            self.assertEqual(meta["arch"], "qwen3")
            self.assertEqual(meta["num_layers"], 36)
            self.assertEqual(meta["num_kv_heads"], 8)
            self.assertEqual(meta["head_dim"], 128)
            self.assertEqual(meta["native_ctx"], 40960)

            # T52 negative controls: bad magic & inflated kv_count bomb
            bad_magic = Path(td) / "bad.gguf"
            bad_magic.write_bytes(b"NOPE" + b"\x00" * 32)
            self.assertFalse(model_resource_manager.inspect_gguf_metadata(bad_magic)["valid"])

            bomb = Path(td) / "bomb.gguf"
            bomb.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 0xFFFFFFFF))
            bomb_res = model_resource_manager.inspect_gguf_metadata(bomb)
            self.assertFalse(bomb_res["valid"])
            self.assertIn("limit exceeded", bomb_res["error"])

    def test_kv_cache_math_and_solver(self):
        arch = model_resource_manager.ModelArchSpec(
            model_id="qwen3-8b", arch="qwen3", num_layers=36, num_full_attn_layers=36,
            num_kv_heads=8, head_dim=128, native_ctx=40960, params_b=8.0,
        )
        f16_gb = model_resource_manager.kv_cache_gb(arch, 8192, kv_dtype="f16")
        q8_gb = model_resource_manager.kv_cache_gb(arch, 8192, kv_dtype="q8_0")
        q4_gb = model_resource_manager.kv_cache_gb(arch, 8192, kv_dtype="q4_0")
        self.assertGreater(f16_gb, q8_gb)
        self.assertGreater(q8_gb, q4_gb)

        fake_hw = {
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "memory": {"avail_phys_mb": 12000.0, "commit_total_mb": 10000.0, "commit_limit_mb": 24000.0},
            "gpu": {"gpus": [{"name": "Test GPU 12GB", "vram_free_mb": 10500.0, "vram_total_mb": 12288.0}]},
        }
        solved = model_resource_manager.solve_optimal_runtime_profile("qwen3-8b", weight_gb=4.8, hw_snapshot=fake_hw)
        self.assertTrue(solved["allowed"])
        self.assertEqual(solved["fit_mode"], "GPU_FULL")
        self.assertEqual(solved["n_gpu_layers"], 999)
        self.assertGreater(solved["cache_ram_mb"], 0)

        # Overflowing tight RAM/Commit MUST fail-closed (`allowed: False`, `LOW_HEADROOM_WARN`)
        tight_hw = {
            "cpu": {"physical_cores": 6, "logical_cores": 12},
            "memory": {"avail_phys_mb": 3000.0, "commit_total_mb": 27000.0, "commit_limit_mb": 31000.0},
            "gpu": {"gpus": [{"name": "RTX 4050", "vram_free_mb": 5000.0, "vram_total_mb": 6141.0}]},
        }
        over = model_resource_manager.solve_optimal_runtime_profile("ternary-bonsai-2.5-27b-q2_0", weight_gb=7.67, hw_snapshot=tight_hw)
        self.assertEqual(over["fit_mode"], "LOW_HEADROOM_WARN")
        self.assertFalse(over["allowed"])

    def test_reserve_output_cascade_and_t54_canonical_prefix(self):
        sec_str = f"API key is {_dynamic_fake_secret()}"
        canon = model_resource_manager.canonicalize_zone_blocks([
            ("z_file.py", "def z(): pass"),
            ("secret.py", sec_str),
            ("a_file.py", "def a(): pass"),
        ])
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
            src.write_text("def helper():\n    return 1\n\ndef entry():\n    return helper()\n", encoding="utf-8")
            chassis = ast_chassis_verifier.extract_chassis(td)
            reach = ast_chassis_verifier.reachable_names("demo_mod.entry", chassis)
            self.assertIn("helper", reach)

            checked = ast_chassis_verifier.verify_capability_anchors(
                {
                    "anchors": [
                        {"file": "demo_mod.py", "qualname": "entry", "span": "demo_mod.py#L4-L5"},
                        {"file": "demo_mod.py", "qualname": "ghost_fn"},
                    ]
                },
                chassis,
            )
            self.assertTrue(checked["anchors"][0]["anchor_matched"])
            self.assertFalse(checked["anchors"][1]["anchor_matched"])

    def test_replay_tool_provider_idempotency_and_step_headroom(self):
        spans = [
            {"span_type": "tool", "tool_name": "read_file", "tool_args": {"path": "a.py"}, "tool_result": "code", "status": "ok"},
            {"span_type": "tool", "tool_name": "write_file", "tool_args": {"path": "a.py"}, "tool_result": "saved", "status": "ok"},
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
            trajectory_evals.run_sandboxed_eval_script("import os\ndef evaluate(s): return 1.0", {})
        with self.assertRaises(PermissionError):
            trajectory_evals.run_sandboxed_eval_script("def evaluate(s): return __import__('os')", {})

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
                {"group_id": "conv_1", "user": "How do I sort a list?", "assistant": "Use sorted(items) cleanly."},
                {"group_id": "conv_2", "user": "Explain Python dicts.", "assistant": "Dicts map hashable keys to values."},
                {"group_id": "conv_3", "user": "What is KV cache?", "assistant": "KV cache stores past attention keys and values."},
                {"group_id": "conv_4", "user": "Show secret leak", "assistant": f"Here is {sec}"},
            ]
            empty_sess = Path(td) / "empty_sess"
            empty_sess.mkdir()
            splits = finetune_studio.build_group_safe_splits(sessions_dir=empty_sess, extra_pairs=pairs, output_dir=Path(td) / "ds")
            self.assertTrue(splits["success"])
            self.assertTrue(splits["zero_group_overlap"])
            self.assertEqual(splits["kept_examples"], 3)
            self.assertGreaterEqual(splits["skipped_reasons"].get("secret_detected", 0), 1)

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
            log_p.write_text("Traceback...\ntorch.OutOfMemoryError: CUDA out of memory.\n", encoding="utf-8")
            fail = finetune_studio.classify_training_failure(log_p)
            self.assertEqual(fail["code"], "gpu_memory_exhausted")

    def test_mcp_apps_host_includes_hardware_and_eval_panes(self):
        mgr = mcp_apps_host.McpAppsHostManager()
        uris = {r["uri"] for r in mgr.list_resources()}
        self.assertIn("ui://hugur/hardware-resource-inspector", uris)
        self.assertIn("ui://hugur/eval-replay-matrix", uris)

        # Ensure Studio MCP host uses monochrome theme tokens and textContent (no innerHTML sinks)
        host_js = (_ROOT_DIR / "desktop" / "ui" / "mcp_app_host.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", host_js)
        self.assertNotIn("#0f172a", host_js)
        self.assertIn("hugur-aux-drawer", host_js)
        self.assertIn("sandbox", host_js)


class TestLiveHttpBridgeEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from desktop.bridge_server import PAIBridgeHandler, PAI_BRIDGE_TOKEN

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

    def _req(self, path: str, *, method: str = "GET", payload: dict | None = None, auth: bool = True):
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if auth:
            headers["X-PAI-Token"] = self.token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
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
        self.assertEqual(doc["deep_hardware"]["schema_version"], 2)

        code_hw, hw = self._req("/api/hardware/deep_status")
        self.assertEqual(code_hw, 200)
        self.assertTrue(hw["success"])
        self.assertIn("cpu", hw["deep_hardware"])

        code_mat, mat = self._req("/api/hardware/model_fit_matrix?profile=max_context")
        self.assertEqual(code_mat, 200)
        self.assertTrue(mat["success"])

        # 3. Profile persistence inside isolated PAI_CONFIG_DIR
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"PAI_CONFIG_DIR": td}):
            c_bad, _ = self._req("/api/hardware/tune_profile", method="POST", payload={"profile": "hacked"})
            self.assertEqual(c_bad, 400)
            c_ok, r_ok = self._req("/api/hardware/tune_profile", method="POST", payload={"profile": "max_speed"})
            self.assertEqual(c_ok, 200)
            self.assertEqual(r_ok["profile"], "max_speed")

            # 4. Group-safe splits + GRPO generate + telemetry containment
            c_sp, sp = self._req("/api/finetune/build_splits", method="POST", payload={
                "extra_pairs": [
                    {"group_id": "g1", "user": "Explain Python generators cleanly.", "assistant": "Generators yield values lazily via yield."},
                    {"group_id": "g2", "user": "What is CUDA VRAM?", "assistant": "VRAM is high-bandwidth GPU memory for tensors."},
                ]
            })
            self.assertEqual(c_sp, 200)
            self.assertTrue(sp["zero_group_overlap"])

            c_gen, gen = self._req("/api/finetune/generate", method="POST", payload={
                "recipe_id": "gemma3-270m",
                "dataset_path": sp["dataset_path"],
                "output_name": "live-http-test",
                "enable_grpo_stage": True,
            })
            self.assertEqual(c_gen, 200)
            self.assertTrue(gen["success"])
            self.assertTrue(Path(gen["grpo_script_path"]).is_file())

            c_tel, tel = self._req(f"/api/finetune/telemetry?job_dir={urllib.parse.quote(gen['output_dir'])}")
            self.assertEqual(c_tel, 200)
            self.assertTrue(tel["success"])

            c_esc, _ = self._req(f"/api/finetune/telemetry?job_dir={urllib.parse.quote(str(Path(td).parent))}")
            self.assertEqual(c_esc, 403)

        # 5. Eval Replay Compare & Traces
        c_cmp, cmp_res = self._req("/api/eval/replay_compare", method="POST", payload={
            "baseline_rows": {"1": {"score": 0.5}},
            "candidate_rows": {"1": {"score": 0.9}},
        })
        self.assertEqual(c_cmp, 200)
        self.assertEqual(cmp_res["comparison"]["overall"]["status"], "improved")

        c_tr, tr = self._req("/api/traces/recent")
        self.assertEqual(c_tr, 200)
        self.assertIn("spans", tr)

        # 6. SEP-1865 MCP Apps Hardware Inspector & destructive confirm gate
        c_res, res_p = self._req("/api/mcp_apps/resource?uri=ui://hugur/hardware-resource-inspector")
        self.assertEqual(c_res, 200)
        self.assertIn("CPU / Memory / GPU", res_p["resource"]["html"])

        c_call_ro, call_ro = self._req("/api/mcp_apps/call", method="POST", payload={"name": "refresh_hardware_deep_status", "confirm": False})
        self.assertEqual(c_call_ro, 200)
        self.assertIn("cpu", call_ro["structuredContent"])

        c_call_mut, call_mut = self._req("/api/mcp_apps/call", method="POST", payload={"name": "reclaim_idle_memory", "confirm": False})
        self.assertEqual(c_call_mut, 403)
        self.assertTrue(call_mut["needs_confirmation"])


class TestLinuxPlatformGuardsAndFallbacks(unittest.TestCase):
    def test_open_native_folder_dialog_runs_tkinter_fallback_on_linux(self):
        from desktop import bridge_server

        with tempfile.TemporaryDirectory() as selected_dir:
            def _fake_run(cmd, **kwargs):
                # cmd is [bin_to_run, "-c", py_code, title, tmp_path, ...]
                out_path = cmd[4]
                Path(out_path).write_text(selected_dir, encoding="utf-8")
                return mock.MagicMock(returncode=0)

            with mock.patch.object(bridge_server.sys, "platform", "linux"), \
                 mock.patch.object(bridge_server.subprocess, "run", side_effect=_fake_run) as mock_run:
                picked = bridge_server.open_native_folder_dialog(
                    title="Select Workspace",
                    initial_path=selected_dir,
                )
                self.assertEqual(picked, os.path.normpath(selected_dir))
                mock_run.assert_called_once()
                self.assertIn("tkinter", mock_run.call_args[0][0][2])

    def test_detect_system_hardware_uses_root_drive_on_linux(self):
        from desktop import bridge_server

        old_cache = bridge_server._HARDWARE_CACHE
        old_ts = bridge_server._HARDWARE_CACHE_TS
        try:
            bridge_server._HARDWARE_CACHE = None
            bridge_server._HARDWARE_CACHE_TS = 0.0
            with mock.patch.object(bridge_server.sys, "platform", "linux"), \
                 mock.patch.object(bridge_server, "hardware_deep_probe", None):
                hw = bridge_server.detect_system_hardware()
            self.assertEqual(hw["storage"]["drive"], "/")
            self.assertGreater(hw["storage"]["total_gb"], 0.0)
            self.assertGreater(hw["storage"]["free_gb"], 0.0)
        finally:
            bridge_server._HARDWARE_CACHE = old_cache
            bridge_server._HARDWARE_CACHE_TS = old_ts

    def test_t53_linux_symlink_validation_allows_system_roots_and_rejects_tmp(self):
        import stat as stat_mod

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            trusted_root = td_path / "trusted_lib"
            trusted_root.mkdir()
            real_lib = trusted_root / "libnvidia-ml.so.550.54.14"
            real_lib.write_bytes(b"\x7fELF_FAKE_NVML")
            soname_link = trusted_root / "libnvidia-ml.so.1"
            # Symlink escaping to /tmp must be rejected even when root-owned
            evil_tmp = Path(tempfile.gettempdir()) / f"hugur_evil_nvml_{os.getpid()}.so"
            evil_tmp.write_bytes(b"\x7fELF_EVIL")
            escape_link = trusted_root / "libnvidia-ml-escape.so.1"
            try:
                soname_link.symlink_to(real_lib)
                escape_link.symlink_to(evil_tmp)
                symlinks_created = True
            except OSError:
                symlinks_created = False
            try:
                fake_root_stat = mock.MagicMock(st_mode=stat_mod.S_IFREG | 0o644, st_uid=0)
                fake_user_stat = mock.MagicMock(st_mode=stat_mod.S_IFREG | 0o644, st_uid=1000)

                orig_resolve = Path.resolve

                def _mock_resolve(self, strict=False):
                    if self == soname_link:
                        return orig_resolve(real_lib, strict=strict)
                    if self == escape_link:
                        return orig_resolve(evil_tmp, strict=strict)
                    return orig_resolve(self, strict=strict)

                resolve_cm = (
                    mock.patch.object(Path, "resolve", autospec=True, side_effect=_mock_resolve)
                    if not symlinks_created
                    else mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: False)
                )

                # Valid SONAME symlink inside allowlisted root + root-owned -> accepted
                with resolve_cm, \
                     mock.patch.object(hardware_deep_probe, "_LINUX_TRUSTED_SYSTEM_ROOTS", (trusted_root,)), \
                     mock.patch.object(Path, "stat", return_value=fake_root_stat):
                    resolved = hardware_deep_probe._resolve_trusted_linux_path(soname_link)
                    self.assertEqual(resolved, real_lib.resolve())

                # Non-root-owned file inside allowlisted root -> rejected
                with resolve_cm, \
                     mock.patch.object(hardware_deep_probe, "_LINUX_TRUSTED_SYSTEM_ROOTS", (trusted_root,)), \
                     mock.patch.object(Path, "stat", return_value=fake_user_stat):
                    self.assertIsNone(hardware_deep_probe._resolve_trusted_linux_path(soname_link))

                # Symlink resolving to /tmp -> rejected
                with resolve_cm, \
                     mock.patch.object(hardware_deep_probe, "_LINUX_TRUSTED_SYSTEM_ROOTS", (trusted_root,)), \
                     mock.patch.object(Path, "stat", return_value=fake_root_stat):
                    self.assertIsNone(hardware_deep_probe._resolve_trusted_linux_path(escape_link))
            finally:
                evil_tmp.unlink(missing_ok=True)

    def test_nvml_source_and_advisories_on_linux(self):
        fake_lib = mock.MagicMock()

        def _fake_count(ptr):
            ptr._obj.value = 1
            return 0

        def _fake_handle(idx, ptr):
            ptr._obj.value = 1
            return 0

        def _fake_name(handle, buf, size):
            buf.value = b"NVIDIA RTX 4090"
            return 0

        def _fake_mem(handle, ptr):
            ptr._obj.total = 24 * 1024 * 1024 * 1024
            ptr._obj.used = 23 * 1024 * 1024 * 1024
            ptr._obj.free = 512 * 1024 * 1024
            return 0

        fake_lib.nvmlDeviceGetCount_v2.side_effect = _fake_count
        fake_lib.nvmlDeviceGetHandleByIndex_v2.side_effect = _fake_handle
        fake_lib.nvmlDeviceGetName.side_effect = _fake_name
        fake_lib.nvmlDeviceGetMemoryInfo.side_effect = _fake_mem
        fake_lib.nvmlDeviceGetUtilizationRates.return_value = 1
        fake_lib.nvmlDeviceGetTemperature.return_value = 1
        fake_lib.nvmlDeviceGetPowerUsage.return_value = 1
        fake_lib.nvmlDeviceGetEnforcedPowerLimit.return_value = 1
        fake_lib.nvmlDeviceGetClockInfo.return_value = 1
        fake_lib.nvmlDeviceGetCudaComputeCapability.return_value = 1
        fake_lib.nvmlDeviceGetCurrentClocksThrottleReasons.return_value = 1
        fake_lib.nvmlDeviceGetComputeRunningProcesses_v3.return_value = 1

        with mock.patch.object(hardware_deep_probe.sys, "platform", "linux"), \
             mock.patch.object(hardware_deep_probe, "_load_nvml_dll", return_value=(fake_lib, "")):
            res = hardware_deep_probe._query_gpus_via_nvml()
            self.assertIsNotNone(res)
            self.assertEqual(res["source"], "linux-nvml")
            self.assertEqual(len(res["gpus"]), 1)

            with mock.patch.object(hardware_deep_probe, "read_memory_commit_info", return_value={
                "available": True, "source": "linux-procfs",
                "total_phys_mb": 16384.0, "avail_phys_mb": 1200.0,
                "commit_pct": 92.5,
            }), mock.patch.object(hardware_deep_probe, "probe_gpus", return_value=res):
                snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=5)
                self.assertEqual(snap["gpu"]["source"], "linux-nvml")
                joined = " ".join(snap["advisories"])
                self.assertNotIn("Windows Commit Charge", joined)
                self.assertNotIn("WDDM", joined)
                self.assertIn("System memory commit pressure high", joined)
                self.assertIn("host-RAM spillover", joined)

    def test_memory_optimizer_get_host_ram_stats_on_linux(self):
        from research import memory_optimizer

        fake_commit = {
            "available": True,
            "source": "linux-procfs",
            "total_phys_mb": 16384.0,
            "avail_phys_mb": 8192.0,
            "memory_load_pct": 50.0,
            "page_avail_mb": 4096.0,
        }
        with mock.patch.object(memory_optimizer.sys, "platform", "linux"), \
             mock.patch.object(memory_optimizer.memory_probe, "get_windows_ram_stats", return_value=None), \
             mock.patch.object(hardware_deep_probe, "read_memory_commit_info", return_value=fake_commit):
            stats = memory_optimizer.get_host_ram_stats()
            self.assertEqual(stats["total_ram_mb"], 16384.0)
            self.assertEqual(stats["avail_ram_mb"], 8192.0)
            self.assertEqual(stats["memory_load_pct"], 50.0)
            self.assertEqual(stats["page_avail_mb"], 4096.0)

        if sys.platform.startswith("linux") and Path("/proc/meminfo").is_file():
            with mock.patch.object(memory_optimizer.memory_probe, "get_windows_ram_stats", return_value=None):
                live_stats = memory_optimizer.get_host_ram_stats()
                self.assertGreater(live_stats["total_ram_mb"], 0.0)
                self.assertGreater(live_stats["avail_ram_mb"], 0.0)

    def test_ensure_ollama_server_restarts_on_linux_when_models_path_changes(self):
        from desktop import bridge_server
        from research.service_manager import OllamaServiceManager

        old_path = bridge_server._CURRENT_ACTIVE_OLLAMA_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                dir_a = Path(td) / "models_a"
                dir_b = Path(td) / "models_b"
                dir_a.mkdir()
                dir_b.mkdir()
                bridge_server._CURRENT_ACTIVE_OLLAMA_PATH = str(dir_a.resolve())

                fake_resp = mock.MagicMock()
                fake_resp.status = 200
                fake_resp.__enter__.return_value = fake_resp
                fake_resp.__exit__.return_value = False

                fake_mgr = mock.MagicMock()
                fake_mgr.child_pid = None
                fake_mgr.child_process = None
                fake_mgr.is_running.return_value = False

                with mock.patch.object(bridge_server.sys, "platform", "linux"), \
                     mock.patch.object(bridge_server.urllib.request, "urlopen", return_value=fake_resp), \
                     mock.patch.object(OllamaServiceManager, "get_instance", return_value=fake_mgr), \
                     mock.patch.object(bridge_server.subprocess, "run") as mock_sub, \
                     mock.patch.object(bridge_server.time, "sleep"), \
                     mock.patch.object(bridge_server, "_spawn_ollama_daemon", return_value=True) as mock_spawn:
                    ok = bridge_server.ensure_ollama_server(custom_models_path=str(dir_b))
                    self.assertTrue(ok)
                    fake_mgr.stop_service.assert_called_once()
                    mock_sub.assert_called_once_with(
                        ["pkill", "-TERM", "-x", "ollama"],
                        capture_output=True,
                        timeout=3.0,
                    )
                    mock_spawn.assert_called_once_with(str(dir_b.resolve()), timeout=8.0)
        finally:
            bridge_server._CURRENT_ACTIVE_OLLAMA_PATH = old_path

    def test_ui_files_have_no_windows_only_settings_or_fallback_strings(self):
        index_html = (_ROOT_DIR / "desktop" / "ui" / "index.html").read_text(encoding="utf-8")
        app_js = (_ROOT_DIR / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        self.assertNotIn("Windows Task Tray", index_html)
        self.assertNotIn("Windows Desktop Notification", index_html)
        self.assertNotIn("Windows Taskbar Notification Area", index_html)
        self.assertNotIn("C:\\\\Users\\\\hp\\\\.ollama\\\\models", app_js)
        self.assertNotIn('|| "Windows 11"', app_js)


if __name__ == "__main__":
    unittest.main()
