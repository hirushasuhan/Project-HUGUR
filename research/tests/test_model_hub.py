"""Unit, Integration & Negative-Control Tests for Unified Model Hub, GGUF Indexer & Resumable Downloader (T65)."""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import socketserver
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from research import local_sidecars, model_hub, net_guard


def _make_minimal_gguf_bytes(
    arch: str = "qwen2",
    name: str = "Test-Qwen2.5-Coder-14B",
    block_count: int = 48,
    ctx_len: int = 32768,
    heads: int = 40,
    kv_heads: int = 8,
) -> bytes:
    """Builds a valid binary GGUF v3 header readable by inspect_gguf_metadata."""

    def _pack_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    kvs = [
        ("general.architecture", 8, _pack_str(arch)),
        ("general.name", 8, _pack_str(name)),
        (f"{arch}.block_count", 4, struct.pack("<I", block_count)),
        (f"{arch}.context_length", 4, struct.pack("<I", ctx_len)),
        (f"{arch}.attention.head_count", 4, struct.pack("<I", heads)),
        (f"{arch}.attention.head_count_kv", 4, struct.pack("<I", kv_heads)),
        (f"{arch}.embedding_length", 4, struct.pack("<I", 5120)),
    ]
    buf = bytearray()
    buf.extend(b"GGUF")
    buf.extend(struct.pack("<IQQ", 3, 1, len(kvs)))
    for k, vtype, raw_v in kvs:
        buf.extend(_pack_str(k))
        buf.extend(struct.pack("<I", vtype))
        buf.extend(raw_v)
    buf.extend(b"\x00" * 512)
    return bytes(buf)


class _RangeHTTPServer:
    """Local loopback HTTP server supporting Range (206) and optional 302 redirects."""

    def __init__(
        self,
        files: dict[str, bytes],
        redirects: dict[str, str] | None = None,
    ) -> None:
        self.files = files
        self.redirects = dict(redirects or {})
        self.range_requests = 0
        self.redirect_hits = 0
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                key = self.path.lstrip("/")
                target = outer.redirects.get(key)
                if target is not None:
                    outer.redirect_hits += 1
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.end_headers()
                    return
                data = outer.files.get(key)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                range_hdr = self.headers.get("Range")
                if range_hdr and range_hdr.startswith("bytes="):
                    outer.range_requests += 1
                    start = int(range_hdr.split("=", 1)[1].split("-", 1)[0] or 0)
                    chunk = data[start:]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
                    )
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def url(self, filename: str) -> str:
        return f"http://127.0.0.1:{self.port}/{filename}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class TestModelHubSearchAndSecurity(unittest.TestCase):
    def test_validate_hub_url_blocks_ssrf_and_non_allowlisted_hosts(self) -> None:
        with self.assertRaises(net_guard.UrlRejected):
            model_hub.validate_hub_url("http://127.0.0.1:8080/model.gguf")
        with self.assertRaises(net_guard.UrlRejected):
            model_hub.validate_hub_url("https://169.254.169.254/latest/meta-data/")
        with self.assertRaises(net_guard.UrlRejected):
            model_hub.validate_hub_url("http://huggingface.co/model.gguf")
        with self.assertRaises(net_guard.UrlRejected):
            model_hub.validate_hub_url("https://evil.example.com/model.gguf")

    def test_offline_search_fallback_makes_zero_network_calls(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            with patch.object(
                model_hub,
                "_fetch_hub_json",
                side_effect=AssertionError("Must not call network offline"),
            ):
                res = model_hub.search_models(
                    query="coder",
                    registry="all",
                    capability="coding",
                    fits_hardware=False,
                    internet_enabled_fn=lambda: False,
                )
                curated_detail = model_hub.get_model_detail(
                    "deepseek-r1:14b",
                    registry="ollama",
                    internet_enabled_fn=lambda: False,
                )
                unknown_remote_detail = model_hub.get_model_detail(
                    "unlisted-org/private-remote-model-GGUF",
                    registry="huggingface",
                    internet_enabled_fn=lambda: False,
                )
            self.assertTrue(res["success"])
            self.assertTrue(res["offline"])
            self.assertGreater(res["count"], 0)
            regs = {m["registry"] for m in res["models"]}
            self.assertIn("huggingface", regs)
            self.assertIn("ollama", regs)
            for m in res["models"]:
                self.assertIn("coding", m["capabilities"])
                self.assertIn("fit", m)
                self.assertIn("fit_badge", m["fit"])
            self.assertTrue(curated_detail["success"])
            self.assertTrue(curated_detail["offline"])
            self.assertEqual(curated_detail["model"]["id"], "deepseek-r1:14b")
            self.assertFalse(unknown_remote_detail["success"])
            self.assertTrue(unknown_remote_detail.get("offline"))

    def test_redirect_handler_blocks_ssrf_non_https_and_redirect_loops(self) -> None:
        import urllib.request

        base_req = urllib.request.Request(
            "https://huggingface.co/org/model/resolve/main/model.gguf",
            headers={"Range": "bytes=0-1023"},
        )
        blocked_targets = [
            "http://127.0.0.1:8080/secret.gguf",
            "https://169.254.169.254/latest/meta-data/",
            "http://huggingface.co/org/model/resolve/main/model.gguf",
            "file:///etc/passwd",
        ]
        for target in blocked_targets:
            handler = model_hub._GuardedHubRedirectHandler(allow_private=False)
            with self.assertRaises(
                net_guard.UrlRejected,
                msg=f"Redirect to {target!r} must be rejected fail-closed",
            ):
                handler.redirect_request(base_req, None, 302, "Found", {}, target)

        # Redirect loop beyond max_redirects must also fail closed
        loop_handler = model_hub._GuardedHubRedirectHandler(
            allow_private=True, max_redirects=2
        )
        loop_handler.redirect_request(
            base_req, None, 302, "Found", {}, "http://127.0.0.1:9000/hop1"
        )
        loop_handler.redirect_request(
            base_req, None, 302, "Found", {}, "http://127.0.0.1:9000/hop2"
        )
        with self.assertRaises(net_guard.UrlRejected):
            loop_handler.redirect_request(
                base_req, None, 302, "Found", {}, "http://127.0.0.1:9000/hop3"
            )

    def test_redirect_handler_isolates_budget_across_separate_requests(self) -> None:
        import urllib.request

        handler = model_hub._GuardedHubRedirectHandler(
            allow_private=True, max_redirects=2
        )
        for idx in range(4):
            req = urllib.request.Request(
                f"http://127.0.0.1:9000/shard-{idx}/start",
                headers={"Range": f"bytes={idx * 100}-"},
            )
            hop1 = handler.redirect_request(
                req, None, 302, "Found", {}, f"http://127.0.0.1:9000/shard-{idx}/hop1"
            )
            self.assertIsNotNone(hop1)
            self.assertEqual(hop1.headers.get("Range"), f"bytes={idx * 100}-")
            hop2 = handler.redirect_request(
                hop1, None, 302, "Found", {}, f"http://127.0.0.1:9000/shard-{idx}/hop2"
            )
            self.assertIsNotNone(hop2)
            self.assertEqual(hop2.headers.get("Range"), f"bytes={idx * 100}-")
            with self.assertRaises(net_guard.UrlRejected):
                handler.redirect_request(
                    hop2,
                    None,
                    302,
                    "Found",
                    {},
                    f"http://127.0.0.1:9000/shard-{idx}/hop3",
                )

    def test_hf_group_split_shards_and_mmproj(self) -> None:
        tree = [
            {
                "path": "Qwen2.5-VL-72B-Q4_K_M-00001-of-00002.gguf",
                "lfs": {"size": 20_000_000_000, "oid": "a" * 64},
            },
            {
                "path": "Qwen2.5-VL-72B-Q4_K_M-00002-of-00002.gguf",
                "lfs": {"size": 21_000_000_000, "oid": "b" * 64},
            },
            {
                "path": "mmproj-Qwen2.5-VL-72B-f16.gguf",
                "lfs": {"size": 1_500_000_000, "oid": "c" * 64},
            },
            {
                "path": "../escape.gguf",
                "lfs": {"size": 1000, "oid": "d" * 64},
            },
        ]
        quants, mmprojs = model_hub._group_hf_gguf_files(
            "org/Qwen2.5-VL-72B-GGUF", tree
        )
        self.assertEqual(len(quants), 1)
        self.assertEqual(quants[0]["quant"], "Q4_K_M")
        self.assertEqual(quants[0]["shard_count"], 2)
        self.assertEqual(quants[0]["size_bytes"], 41_000_000_000)
        self.assertEqual(len(quants[0]["shards"]), 2)
        self.assertEqual(len(mmprojs), 1)
        self.assertEqual(mmprojs[0]["filename"], "mmproj-Qwen2.5-VL-72B-f16.gguf")

    def test_quantization_parsing_unified_and_no_duplicate_regex(self) -> None:
        self.assertFalse(hasattr(model_hub, "QUANT_RE"))
        cases = {
            "model-Q4_K_M.gguf": "Q4_K_M",
            "model-IQ4_XS.gguf": "IQ4_XS",
            "model-FP16.gguf": "FP16",
            "model-Q2_0.gguf": "Q2_0",
            "model-TQ1_0.gguf": "TQ1_0",
            "model-TQ2_0.gguf": "TQ2_0",
            "model-MXFP4.gguf": "MXFP4",
            "model-PTQ1_0.gguf": "PTQ1_0",
            "model-bf16.gguf": "BF16",
            "plain-model.gguf": "GGUF",
        }
        for fname, expected in cases.items():
            self.assertEqual(local_sidecars.parse_gguf_quantization(fname), expected)
            self.assertEqual(model_hub._extract_quant_from_filename(fname), expected)

    def test_infer_param_label_checks_tags_and_default(self) -> None:
        self.assertEqual(model_hub._infer_param_label("org/Qwen-7B-GGUF"), "7B")
        self.assertEqual(
            model_hub._infer_param_label(
                "org/custom-gguf", tags=["gguf", "14b"], default=""
            ),
            "14B",
        )
        self.assertEqual(
            model_hub._infer_param_label("org/custom-gguf", tags=["gguf"], default=""),
            "",
        )
        self.assertEqual(model_hub._infer_param_label("org/custom-gguf"), "—")

    def test_shared_gguf_walker_enforces_depth_caps_and_symlink_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            (root / "sub1" / "sub2").mkdir(parents=True)
            f0 = root / "a-Q4_K_M.gguf"
            f1 = root / "sub1" / "b-Q4_K_M.gguf"
            f2 = root / "sub1" / "sub2" / "c-Q4_K_M.gguf"
            for f in (f0, f1, f2):
                f.write_bytes(_make_minimal_gguf_bytes())

            outside = Path(td) / "outside.gguf"
            outside.write_bytes(_make_minimal_gguf_bytes())
            sym = root / "sym.gguf"
            sym_created = False
            try:
                os.symlink(outside, sym)
                sym_created = True
            except OSError:
                pass

            rejected_syms: list[Path] = []
            found, skipped, capped = local_sidecars._walk_safe_gguf_files(
                root,
                max_depth=1,
                max_files=1,
                rejected_symlinks=rejected_syms,
            )
            self.assertEqual(len(found), 1)
            self.assertTrue(capped)
            if sym_created:
                found_all, skipped_all, capped_all = (
                    local_sidecars._walk_safe_gguf_files(
                        root,
                        max_depth=1,
                        rejected_symlinks=rejected_syms,
                    )
                )
                self.assertEqual(len(found_all), 2)
                self.assertFalse(capped_all)
                self.assertGreaterEqual(skipped_all, 1)
                self.assertIn(sym, rejected_syms)


class TestLocalGGUFIndexer(unittest.TestCase):
    def test_nested_indexing_incremental_skip_shards_mmproj_and_non_destructive_unlink(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            lib_root = Path(td) / "lmstudio_models"
            nested = lib_root / "bartowski" / "Qwen2.5-VL-7B-GGUF"
            nested.mkdir(parents=True)

            shard1 = nested / "Qwen2.5-VL-7B-Q4_K_M-00001-of-00002.gguf"
            shard2 = nested / "Qwen2.5-VL-7B-Q4_K_M-00002-of-00002.gguf"
            mmproj = nested / "mmproj-Qwen2.5-VL-7B-f16.gguf"
            gguf_bytes = _make_minimal_gguf_bytes(
                arch="qwen2", name="Qwen2.5-VL-7B", block_count=28, ctx_len=32768
            )
            shard1.write_bytes(gguf_bytes)
            shard2.write_bytes(gguf_bytes)
            mmproj.write_bytes(gguf_bytes)

            indexer = model_hub.LocalGGUFIndexer()
            add_res = indexer.add_watch_folder(
                str(lib_root), label="LM Studio", scan_now=True
            )
            self.assertTrue(add_res["success"])
            self.assertEqual(add_res["scan"]["parsed"], 1)
            self.assertEqual(add_res["scan"]["total_models"], 1)

            models = indexer.list_indexed_models()
            self.assertEqual(len(models), 1)
            m = models[0]
            self.assertEqual(m["quantization"], "Q4_K_M")
            self.assertEqual(m["shard_count"], 2)
            self.assertEqual(Path(m["mmproj_path"]).resolve(), mmproj.resolve())
            self.assertEqual(m["native_ctx"], 32768)
            self.assertIn("fit", m)
            self.assertIn("fit_badge", m["fit"])

            # Verify persistence to ~/.pai/gguf_index.json
            self.assertTrue(model_hub.get_gguf_index_path().is_file())

            # Subsequent re-scan must skip unchanged files
            rescan = indexer.reindex(force=False)
            self.assertEqual(rescan["parsed"], 0)
            self.assertEqual(rescan["skipped_unchanged"], 1)

            # Runtime toggle persistence
            rt_res = indexer.set_model_runtime(m["name"], "ollama")
            self.assertTrue(rt_res["success"])
            self.assertEqual(indexer.get_model_runtime(m["name"]), "ollama")

            # CRITICAL: Unlinking watch folder must ONLY remove index records and NEVER delete disk files!
            unlink_res = indexer.remove_watch_folder(str(lib_root))
            self.assertTrue(unlink_res["success"])
            self.assertEqual(unlink_res["removed_index_records"], 1)
            self.assertEqual(len(indexer.list_indexed_models()), 0)
            self.assertTrue(
                shard1.is_file(),
                "Unlinking watch folder MUST NOT delete external GGUF files!",
            )
            self.assertTrue(shard2.is_file())
            self.assertTrue(mmproj.is_file())

    def test_indexer_rejects_symlinks_and_enforces_depth_and_file_caps(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            lib_root = Path(td) / "watch"
            lib_root.mkdir()
            outside = Path(td) / "outside.gguf"
            outside.write_bytes(_make_minimal_gguf_bytes())

            # Create symlink if supported
            sym_link = lib_root / "evil-link.gguf"
            symlink_created = False
            try:
                os.symlink(outside, sym_link)
                symlink_created = True
            except OSError:
                pass

            # Create deep nested file beyond max_depth=1
            deep = lib_root / "a" / "b" / "c"
            deep.mkdir(parents=True)
            (deep / "too-deep.gguf").write_bytes(_make_minimal_gguf_bytes())

            # Create 3 valid root files to test max_files=2
            for i in range(3):
                (lib_root / f"model-{i}-Q4_K_M.gguf").write_bytes(
                    _make_minimal_gguf_bytes(name=f"M{i}")
                )

            indexer = model_hub.LocalGGUFIndexer(max_depth=1, max_files=2)
            res = indexer.add_watch_folder(str(lib_root), scan_now=True)
            self.assertTrue(res["success"])
            self.assertTrue(res["scan"]["capped"])
            self.assertLessEqual(res["scan"]["total_models"], 2)
            if symlink_created:
                self.assertGreaterEqual(res["scan"]["skipped_symlinks"], 1)
                indexed_names = [m["name"] for m in indexer.list_indexed_models()]
                self.assertNotIn("evil-link", indexed_names)

    def test_indexer_rejects_junction_reparse_paths_and_corrupt_gguf_files(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            junction_root = Path(td) / "junction_root"
            junction_root.mkdir()
            lib_root = Path(td) / "watch_clean"
            lib_root.mkdir()
            junction_sub = lib_root / "junction_subdir"
            junction_sub.mkdir()
            (junction_sub / "inside-junction-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="InsideJunction")
            )
            junction_file = lib_root / "reparse-model-Q4_K_M.gguf"
            junction_file.write_bytes(_make_minimal_gguf_bytes(name="ReparseFile"))

            # Corrupt GGUF files (invalid magic + truncated header)
            corrupt_magic = lib_root / "corrupt-magic-Q4_K_M.gguf"
            corrupt_magic.write_bytes(b"NOT_A_GGUF_HEADER" + b"\x00" * 64)
            corrupt_trunc = lib_root / "corrupt-truncated-Q4_K_M.gguf"
            corrupt_trunc.write_bytes(b"GGUF\x03\x00")

            # Valid GGUF file that must still be indexed cleanly
            valid_file = lib_root / "valid-model-Q4_K_M.gguf"
            valid_file.write_bytes(_make_minimal_gguf_bytes(name="ValidModel"))

            flagged = {
                os.path.normcase(str(junction_root)),
                os.path.normcase(str(junction_root.resolve())),
                os.path.normcase(str(junction_sub)),
                os.path.normcase(str(junction_sub.resolve())),
                os.path.normcase(str(junction_file)),
                os.path.normcase(str(junction_file.resolve())),
            }
            orig_reparse = model_hub.ingest._is_symlink_or_reparse

            def _fake_reparse(path_str: str) -> bool:
                if os.path.normcase(str(path_str)) in flagged:
                    return True
                return orig_reparse(path_str)

            indexer = model_hub.LocalGGUFIndexer()
            with patch.object(
                model_hub.ingest, "_is_symlink_or_reparse", side_effect=_fake_reparse
            ):
                # Direct junction/reparse watch folder must be rejected fail-closed
                bad_wf = indexer.add_watch_folder(str(junction_root), scan_now=True)
                self.assertFalse(bad_wf["success"])
                self.assertIn("symlink or reparse", bad_wf["error"].lower())

                # Watch folder containing junction subdir, reparse file, and corrupt GGUFs
                res = indexer.add_watch_folder(str(lib_root), scan_now=True)
                self.assertTrue(res["success"])
                self.assertGreaterEqual(res["scan"]["skipped_symlinks"], 2)
                self.assertEqual(res["scan"]["invalid"], 2)
                self.assertEqual(res["scan"]["parsed"], 1)
                names = [m["name"] for m in indexer.list_indexed_models()]
                self.assertEqual(names, ["valid-model-Q4_K_M"])

    def test_indexer_shares_bundle_helper_and_skips_incomplete_split_bundles(
        self,
    ) -> None:
        self.assertIs(model_hub.SHARD_RE, local_sidecars.GGUF_SHARD_RE)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            watch_root = Path(td) / "watch"
            watch_root.mkdir()
            complete_dir = watch_root / "complete_bundle"
            incomplete_dir = watch_root / "incomplete_bundle"
            complete_dir.mkdir()
            incomplete_dir.mkdir()

            gguf_bytes = _make_minimal_gguf_bytes(name="SplitModel")
            c1 = complete_dir / "Llama-3-70B-Q4_K_M-00001-of-00002.gguf"
            c2 = complete_dir / "Llama-3-70B-Q4_K_M-00002-of-00002.gguf"
            cmm = complete_dir / "mmproj-Llama-3-70B-f16.gguf"
            c1.write_bytes(gguf_bytes)
            c2.write_bytes(gguf_bytes + b"\x00" * 16)
            cmm.write_bytes(gguf_bytes)

            # Missing shard 2 of 3
            (incomplete_dir / "Broken-70B-Q4_K_M-00001-of-00003.gguf").write_bytes(
                gguf_bytes
            )
            (incomplete_dir / "Broken-70B-Q4_K_M-00003-of-00003.gguf").write_bytes(
                gguf_bytes
            )

            indexer = model_hub.LocalGGUFIndexer()
            res = indexer.add_watch_folder(str(watch_root), scan_now=True)
            self.assertTrue(res["success"])
            indexed = indexer.list_indexed_models(include_fit=False)
            self.assertEqual(len(indexed), 1)
            self.assertEqual(indexed[0]["name"], "Llama-3-70B-Q4_K_M")
            self.assertEqual(indexed[0]["shard_count"], 2)
            self.assertEqual(
                indexed[0]["size_bytes"], c1.stat().st_size + c2.stat().st_size
            )
            self.assertEqual(Path(indexed[0]["mmproj_path"]).resolve(), cmm.resolve())

            mgr = local_sidecars.SidecarRuntimeManager(
                storage_root=Path(td) / "empty_storage",
                external_gguf_roots=[complete_dir, incomplete_dir],
            )
            sidecar_models = mgr.list_installed_gguf_models()
            self.assertEqual(len(sidecar_models), 1)
            self.assertEqual(sidecar_models[0]["name"], indexed[0]["name"])
            self.assertEqual(
                Path(sidecar_models[0]["path"]).resolve(),
                Path(indexed[0]["path"]).resolve(),
            )
            self.assertEqual(
                sidecar_models[0]["shard_count"], indexed[0]["shard_count"]
            )
            self.assertEqual(sidecar_models[0]["size_bytes"], indexed[0]["size_bytes"])
            self.assertEqual(
                Path(sidecar_models[0]["mmproj_path"]).resolve(),
                Path(indexed[0]["mmproj_path"]).resolve(),
            )

    def test_list_indexed_models_include_fit_false_and_state_cache(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            wf = Path(td) / "watch_models"
            wf.mkdir()
            (wf / "zeta-model-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="ZetaModel")
            )
            (wf / "alpha-model-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="AlphaModel")
            )

            indexer = model_hub.LocalGGUFIndexer()
            add_res = indexer.add_watch_folder(str(wf), scan_now=True)
            self.assertTrue(add_res["success"])
            indexer.set_model_runtime("alpha-model-Q4_K_M", "ollama")

            # 1. include_fit=False must not invoke build_model_fit_matrix and must return sorted models
            with patch.object(
                model_hub.model_resource_manager,
                "build_model_fit_matrix",
                side_effect=AssertionError("Must not call build_model_fit_matrix"),
            ):
                fast_models = indexer.list_indexed_models(include_fit=False)

            self.assertEqual(
                [m["name"] for m in fast_models],
                ["alpha-model-Q4_K_M", "zeta-model-Q4_K_M"],
            )
            self.assertEqual(fast_models[0]["runtime"], "ollama")
            self.assertEqual(fast_models[1]["runtime"], "llama.cpp")
            for m in fast_models:
                self.assertTrue(m["external"])
                self.assertNotIn("fit", m)

            # 2. Warm _load_state() calls must hit stat-keyed cache without re-reading JSON from disk
            index_path = indexer._get_index_path()
            orig_read_text = Path.read_text
            read_calls = 0

            def _counting_read_text(self_path, *args, **kwargs):
                nonlocal read_calls
                if self_path.resolve() == index_path.resolve():
                    read_calls += 1
                return orig_read_text(self_path, *args, **kwargs)

            with patch.object(Path, "read_text", _counting_read_text):
                self.assertEqual(
                    indexer.get_model_runtime("alpha-model-Q4_K_M"), "ollama"
                )
                self.assertEqual(len(indexer.list_indexed_models(include_fit=False)), 2)
            self.assertEqual(read_calls, 0)

            # 3. External edit to gguf_index.json with bumped mtime_ns invalidates state cache
            raw = json.loads(index_path.read_text(encoding="utf-8"))
            raw.setdefault("runtime_prefs", {})["zeta-model-q4_k_m"] = "ollama"
            old_stat = index_path.stat()
            index_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            bumped_ns = old_stat.st_mtime_ns + 1_000_000_000
            os.utime(index_path, ns=(bumped_ns, bumped_ns))

            self.assertEqual(indexer.get_model_runtime("zeta-model-Q4_K_M"), "ollama")

    def test_reindex_does_not_block_concurrent_readers_during_scan(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            wf = Path(td) / "watch_models"
            wf.mkdir()
            (wf / "initial-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="InitialModel")
            )

            indexer = model_hub.LocalGGUFIndexer()
            add_res = indexer.add_watch_folder(str(wf), label="Watch", scan_now=True)
            self.assertTrue(add_res["success"])
            indexer.set_model_runtime("initial-Q4_K_M", "ollama")

            # Add a second GGUF so reindex must parse it via inspect_gguf_metadata
            (wf / "new-model-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="NewModel")
            )

            orig_inspect = model_hub.model_resource_manager.inspect_gguf_metadata
            entered_scan = threading.Event()
            release_scan = threading.Event()
            scan_result: dict[str, object] = {}
            scan_error: list[BaseException] = []

            def _paused_inspect(path: Path):
                if path.name == "new-model-Q4_K_M.gguf":
                    entered_scan.set()
                    release_scan.wait(timeout=5.0)
                return orig_inspect(path)

            def _run_reindex() -> None:
                try:
                    scan_result["res"] = indexer.reindex(force=False)
                except BaseException as exc:  # pragma: no cover - defensive
                    scan_error.append(exc)

            with patch.object(
                model_hub.model_resource_manager,
                "inspect_gguf_metadata",
                side_effect=_paused_inspect,
            ):
                worker = threading.Thread(target=_run_reindex, daemon=True)
                worker.start()
                self.assertTrue(
                    entered_scan.wait(timeout=5.0),
                    "reindex did not reach inspect_gguf_metadata in time",
                )

                try:
                    # All readers must return immediately from cached state while scan is paused
                    self.assertEqual(
                        indexer.get_model_runtime("initial-Q4_K_M"), "ollama"
                    )
                    cached_models = indexer.list_indexed_models(include_fit=False)
                    self.assertEqual(
                        [m["name"] for m in cached_models], ["initial-Q4_K_M"]
                    )
                    folders = indexer.list_watch_folders()
                    self.assertEqual(len(folders), 1)
                    self.assertTrue(
                        worker.is_alive(),
                        "reindex worker should still be paused inside inspect_gguf_metadata",
                    )
                finally:
                    release_scan.set()
                    worker.join(timeout=5.0)

            self.assertFalse(worker.is_alive())
            self.assertEqual(scan_error, [])
            self.assertEqual(scan_result["res"]["parsed"], 1)
            final_names = [
                m["name"] for m in indexer.list_indexed_models(include_fit=False)
            ]
            self.assertEqual(final_names, ["initial-Q4_K_M", "new-model-Q4_K_M"])

    def test_reindex_preserves_concurrent_runtime_pref_and_watch_folder_removal(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            wf_keep = Path(td) / "wf_keep"
            wf_drop = Path(td) / "wf_drop"
            unregistered = Path(td) / "unregistered_dir"
            wf_keep.mkdir()
            wf_drop.mkdir()
            unregistered.mkdir()

            (wf_keep / "keep-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="KeepModel")
            )
            (wf_drop / "drop-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="DropModel")
            )
            (unregistered / "adhoc-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="AdhocModel")
            )

            indexer = model_hub.LocalGGUFIndexer()
            self.assertTrue(
                indexer.add_watch_folder(str(wf_keep), scan_now=False)["success"]
            )
            self.assertTrue(
                indexer.add_watch_folder(str(wf_drop), scan_now=False)["success"]
            )

            orig_inspect = model_hub.model_resource_manager.inspect_gguf_metadata
            entered_drop = threading.Event()
            release_drop = threading.Event()
            scan_error: list[BaseException] = []

            def _paused_inspect(path: Path):
                if path.name == "drop-Q4_K_M.gguf":
                    entered_drop.set()
                    release_drop.wait(timeout=5.0)
                return orig_inspect(path)

            def _run_reindex() -> None:
                try:
                    indexer.reindex(force=True)
                except BaseException as exc:  # pragma: no cover - defensive
                    scan_error.append(exc)

            with patch.object(
                model_hub.model_resource_manager,
                "inspect_gguf_metadata",
                side_effect=_paused_inspect,
            ):
                worker = threading.Thread(target=_run_reindex, daemon=True)
                worker.start()
                self.assertTrue(entered_drop.wait(timeout=5.0))

                try:
                    # Concurrent mutations while scan is in flight:
                    # 1. Update runtime preference for keep-Q4_K_M
                    rt_res = indexer.set_model_runtime("keep-Q4_K_M", "ollama")
                    self.assertTrue(rt_res["success"])
                    # 2. Remove wf_drop watch folder before commit
                    rm_res = indexer.remove_watch_folder(str(wf_drop))
                    self.assertTrue(rm_res["success"])
                    self.assertTrue(rm_res["removed"])
                finally:
                    release_drop.set()
                    worker.join(timeout=5.0)

            self.assertFalse(worker.is_alive())
            self.assertEqual(scan_error, [])

            # Unlinked folder and its models must NOT be resurrected
            wf_paths = [Path(w["path"]).resolve() for w in indexer.list_watch_folders()]
            self.assertEqual(wf_paths, [wf_keep.resolve()])
            models = indexer.list_indexed_models(include_fit=False)
            self.assertEqual([m["name"] for m in models], ["keep-Q4_K_M"])
            # Concurrent runtime preference must be preserved on the merged record
            self.assertEqual(models[0]["preferred_runtime"], "ollama")
            self.assertEqual(models[0]["runtime"], "ollama")
            self.assertEqual(indexer.get_model_runtime("keep-Q4_K_M"), "ollama")

            # Explicit unregistered folders argument must still be indexed normally
            adhoc_res = indexer.reindex(folders=[str(unregistered)])
            self.assertTrue(adhoc_res["success"])
            self.assertEqual(adhoc_res["parsed"], 1)
            all_names = [
                m["name"] for m in indexer.list_indexed_models(include_fit=False)
            ]
            self.assertEqual(all_names, ["adhoc-Q4_K_M", "keep-Q4_K_M"])

    def test_overlapping_reindex_serializes_and_releases_lock_on_error(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            wf = Path(td) / "watch_serial"
            wf.mkdir()
            (wf / "serial-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="SerialModel")
            )

            indexer = model_hub.LocalGGUFIndexer()
            self.assertTrue(indexer.add_watch_folder(str(wf), scan_now=True)["success"])

            orig_inspect = model_hub.model_resource_manager.inspect_gguf_metadata
            state_guard = threading.Lock()
            active_scans = 0
            max_concurrent = 0
            first_entered = threading.Event()
            release_first = threading.Event()
            call_count = 0

            def _tracking_inspect(path: Path):
                nonlocal active_scans, max_concurrent, call_count
                with state_guard:
                    call_count += 1
                    my_call = call_count
                    active_scans += 1
                    max_concurrent = max(max_concurrent, active_scans)
                try:
                    if my_call == 1:
                        first_entered.set()
                        release_first.wait(timeout=5.0)
                    return orig_inspect(path)
                finally:
                    with state_guard:
                        active_scans -= 1

            results: list[dict] = []
            errors: list[BaseException] = []

            def _worker() -> None:
                try:
                    results.append(indexer.reindex(force=True))
                except BaseException as exc:  # pragma: no cover - defensive
                    errors.append(exc)

            # Fit enrichment runs after the scan lock and can read metadata again.
            # Count only the two forced disk scans whose serialization is tested.
            with (
                patch.object(
                    model_hub.model_resource_manager,
                    "inspect_gguf_metadata",
                    side_effect=_tracking_inspect,
                ),
                patch.object(
                    model_hub.model_resource_manager,
                    "build_model_fit_matrix",
                    return_value=[],
                ),
            ):
                t1 = threading.Thread(target=_worker, daemon=True)
                t2 = threading.Thread(target=_worker, daemon=True)
                t1.start()
                self.assertTrue(first_entered.wait(timeout=5.0))
                t2.start()
                # Give t2 time to block on _reindex_lock while t1 is inside scan
                time.sleep(0.05)
                release_first.set()
                t1.join(timeout=5.0)
                t2.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(call_count, 2)
            self.assertEqual(
                max_concurrent,
                1,
                "Overlapping reindex calls must serialize via _reindex_lock",
            )
            self.assertEqual(
                [m["name"] for m in indexer.list_indexed_models(include_fit=False)],
                ["serial-Q4_K_M"],
            )

            # Negative control: exception during disk I/O must release _reindex_lock
            # and leave previously committed index state intact.
            with (
                patch.object(
                    model_hub.model_resource_manager,
                    "inspect_gguf_metadata",
                    side_effect=RuntimeError("simulated disk read error"),
                ),
                self.assertRaises(RuntimeError),
            ):
                indexer.reindex(force=True)

            self.assertFalse(indexer._reindex_lock.locked())
            self.assertEqual(
                [m["name"] for m in indexer.list_indexed_models(include_fit=False)],
                ["serial-Q4_K_M"],
            )
            recovery = indexer.reindex(force=True)
            self.assertTrue(recovery["success"])
            self.assertEqual(recovery["parsed"], 1)

    def test_reader_latency_during_simulated_slow_scan(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            wf = Path(td) / "watch_latency"
            wf.mkdir()
            (wf / "cached-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="CachedModel")
            )

            indexer = model_hub.LocalGGUFIndexer()
            self.assertTrue(indexer.add_watch_folder(str(wf), scan_now=True)["success"])
            indexer.set_model_runtime("cached-Q4_K_M", "ollama")

            (wf / "slow-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(name="SlowModel")
            )

            orig_inspect = model_hub.model_resource_manager.inspect_gguf_metadata
            scan_started = threading.Event()
            simulated_scan_delay_s = 0.25

            def _slow_inspect(path: Path):
                if path.name == "slow-Q4_K_M.gguf":
                    scan_started.set()
                    time.sleep(simulated_scan_delay_s)
                return orig_inspect(path)

            with patch.object(
                model_hub.model_resource_manager,
                "inspect_gguf_metadata",
                side_effect=_slow_inspect,
            ):
                worker = threading.Thread(
                    target=lambda: indexer.reindex(force=False), daemon=True
                )
                worker.start()
                self.assertTrue(scan_started.wait(timeout=5.0))

                t_read0 = time.perf_counter()
                rt = indexer.get_model_runtime("cached-Q4_K_M")
                models = indexer.list_indexed_models(include_fit=False)
                folders = indexer.list_watch_folders()
                reader_elapsed_s = time.perf_counter() - t_read0

                worker.join(timeout=5.0)

            self.assertEqual(rt, "ollama")
            self.assertEqual([m["name"] for m in models], ["cached-Q4_K_M"])
            self.assertEqual(len(folders), 1)
            self.assertLess(
                reader_elapsed_s,
                simulated_scan_delay_s / 2.0,
                f"Readers stalled for {reader_elapsed_s:.3f}s during a "
                f"{simulated_scan_delay_s:.3f}s scan",
            )


class TestResumableDownloadManager(unittest.TestCase):
    def test_http_range_resume_multi_file_and_sha256_verification(self) -> None:
        shard1_data = _make_minimal_gguf_bytes(name="Shard1") + (b"A" * 4096)
        mmproj_data = _make_minimal_gguf_bytes(name="MMProj") + (b"B" * 2048)
        sha1 = hashlib.sha256(shard1_data).hexdigest()
        sha_mm = hashlib.sha256(mmproj_data).hexdigest()

        srv = _RangeHTTPServer(
            {
                "model-Q4_K_M-00001-of-00001.gguf": shard1_data,
                "mmproj-model-f16.gguf": mmproj_data,
            }
        )
        try:
            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            ):
                dl_dir = Path(td) / "downloads"
                dl_dir.mkdir()
                # Pre-populate half of shard1 as .part to verify HTTP Range resume (206)!
                part_file = dl_dir / "model-Q4_K_M-00001-of-00001.gguf.part"
                part_file.write_bytes(shard1_data[:1024])

                indexer = model_hub.LocalGGUFIndexer()
                mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: dl_dir,
                    internet_enabled_fn=lambda: True,
                    indexer=indexer,
                    allow_private_for_tests=True,
                )
                sub_q = mgr.subscribe()
                res = mgr.enqueue(
                    model_id="org/test-vision-gguf",
                    quantization="Q4_K_M",
                    target_dir=str(dl_dir),
                    files=[
                        {
                            "filename": "model-Q4_K_M-00001-of-00001.gguf",
                            "url": srv.url("model-Q4_K_M-00001-of-00001.gguf"),
                            "size_bytes": len(shard1_data),
                            "sha256": sha1,
                        },
                        {
                            "filename": "mmproj-model-f16.gguf",
                            "url": srv.url("mmproj-model-f16.gguf"),
                            "size_bytes": len(mmproj_data),
                            "sha256": sha_mm,
                            "is_mmproj": True,
                        },
                    ],
                )
                self.assertTrue(res["success"])
                job = mgr.wait_for_job(res["job"]["job_id"], timeout=15.0)
                self.assertIsNotNone(job)
                self.assertEqual(job["status"], "completed")
                self.assertGreaterEqual(
                    srv.range_requests,
                    1,
                    "Expected HTTP Range resume request for pre-existing .part file",
                )
                self.assertTrue((dl_dir / "model-Q4_K_M-00001-of-00001.gguf").is_file())
                self.assertTrue((dl_dir / "mmproj-model-f16.gguf").is_file())
                self.assertEqual(
                    (dl_dir / "model-Q4_K_M-00001-of-00001.gguf").read_bytes(),
                    shard1_data,
                )
                self.assertTrue(all(f["sha256_verified"] for f in job["files"]))

                # Verify SSE events were emitted
                events = []
                while not sub_q.empty():
                    events.append(sub_q.get_nowait()["type"])
                self.assertIn("completed", events)
                self.assertIn("file_verified", events)
        finally:
            srv.close()

    def test_download_rejects_sha256_mismatch_and_airgap(self) -> None:
        payload = _make_minimal_gguf_bytes() + b"CORRUPT"
        srv = _RangeHTTPServer({"bad.gguf": payload})
        try:
            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            ):
                dl_dir = Path(td) / "downloads"
                dl_dir.mkdir()
                # Air-gap negative control
                offline_mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: dl_dir,
                    internet_enabled_fn=lambda: False,
                    allow_private_for_tests=True,
                )
                off_res = offline_mgr.enqueue(
                    model_id="org/bad",
                    target_dir=str(dl_dir),
                    files=[
                        {
                            "filename": "bad.gguf",
                            "url": srv.url("bad.gguf"),
                            "size_bytes": len(payload),
                        }
                    ],
                )
                self.assertFalse(off_res["success"])

                # SHA-256 mismatch negative control
                online_mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: dl_dir,
                    internet_enabled_fn=lambda: True,
                    allow_private_for_tests=True,
                )
                res = online_mgr.enqueue(
                    model_id="org/bad",
                    target_dir=str(dl_dir),
                    files=[
                        {
                            "filename": "bad.gguf",
                            "url": srv.url("bad.gguf"),
                            "size_bytes": len(payload),
                            "sha256": "0" * 64,
                        }
                    ],
                )
                self.assertTrue(res["success"])
                job = online_mgr.wait_for_job(res["job"]["job_id"], timeout=10.0)
                self.assertEqual(job["status"], "error")
                self.assertIn("SHA-256", job["error"])
                self.assertFalse(
                    (dl_dir / "bad.gguf").exists(),
                    "Corrupted file must never be promoted to final .gguf",
                )
        finally:
            srv.close()

    def test_download_rejects_corrupt_shard_digest_and_preserves_external_files(
        self,
    ) -> None:
        shard1 = _make_minimal_gguf_bytes(name="Shard1") + (b"1" * 1024)
        shard2_corrupt = _make_minimal_gguf_bytes(name="Shard2") + (b"X" * 1024)
        sha1 = hashlib.sha256(shard1).hexdigest()
        srv = _RangeHTTPServer(
            {
                "split-Q4_K_M-00001-of-00002.gguf": shard1,
                "split-Q4_K_M-00002-of-00002.gguf": shard2_corrupt,
            }
        )
        try:
            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            ):
                dl_dir = Path(td) / "user_models"
                dl_dir.mkdir()
                external_user_file = dl_dir / "existing-user-model-Q4_K_M.gguf"
                external_user_file.write_bytes(_make_minimal_gguf_bytes(name="UserOwn"))

                mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: dl_dir,
                    internet_enabled_fn=lambda: True,
                    allow_private_for_tests=True,
                )
                res = mgr.enqueue(
                    model_id="org/split-corrupt",
                    quantization="Q4_K_M",
                    target_dir=str(dl_dir),
                    files=[
                        {
                            "filename": "split-Q4_K_M-00001-of-00002.gguf",
                            "url": srv.url("split-Q4_K_M-00001-of-00002.gguf"),
                            "size_bytes": len(shard1),
                            "sha256": sha1,
                        },
                        {
                            "filename": "split-Q4_K_M-00002-of-00002.gguf",
                            "url": srv.url("split-Q4_K_M-00002-of-00002.gguf"),
                            "size_bytes": len(shard2_corrupt),
                            "sha256": "f" * 64,
                        },
                    ],
                )
                self.assertTrue(res["success"])
                job_id = res["job"]["job_id"]
                job = mgr.wait_for_job(job_id, timeout=10.0)
                self.assertEqual(job["status"], "error")
                self.assertIn("SHA-256", job["error"])
                self.assertFalse(
                    (dl_dir / "split-Q4_K_M-00002-of-00002.gguf").exists(),
                    "Corrupt shard must never be promoted to final .gguf",
                )
                self.assertFalse(
                    (dl_dir / "split-Q4_K_M-00002-of-00002.gguf.part").exists(),
                    "Corrupt shard .part payload must be deleted fail-closed",
                )

                # Cancelling and removing the job must NEVER delete pre-existing external user files
                mgr.cancel(job_id)
                rm_res = mgr.remove(job_id)
                self.assertTrue(rm_res["success"])
                self.assertTrue(
                    external_user_file.is_file(),
                    "Cancel/remove download job MUST NOT delete pre-existing external user files",
                )
        finally:
            srv.close()

    def test_multishard_download_isolates_redirect_budgets_and_preserves_range(
        self,
    ) -> None:
        shards: dict[str, bytes] = {}
        redirects: dict[str, str] = {}
        file_specs: list[dict[str, object]] = []
        for idx in range(1, 5):
            fname = f"split-Q4_K_M-{idx:05d}-of-00004.gguf"
            payload = _make_minimal_gguf_bytes(name=f"Shard{idx}") + (
                bytes([64 + idx]) * 1024
            )
            final_key = f"cdn/{fname}"
            hop1_key = f"hop1/{fname}"
            entry_key = f"resolve/{fname}"
            shards[final_key] = payload
            redirects[entry_key] = f"/{hop1_key}"
            redirects[hop1_key] = f"/{final_key}"
            file_specs.append(
                {
                    "filename": fname,
                    "entry_key": entry_key,
                    "payload": payload,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )

        srv = _RangeHTTPServer(shards, redirects=redirects)
        try:
            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            ):
                dl_dir = Path(td) / "downloads"
                dl_dir.mkdir()
                # Pre-populate partial data for shard 1 to verify Range persists across redirects
                first_spec = file_specs[0]
                first_payload = first_spec["payload"]
                assert isinstance(first_payload, bytes)
                (dl_dir / f"{first_spec['filename']}.part").write_bytes(
                    first_payload[:512]
                )

                mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: dl_dir,
                    internet_enabled_fn=lambda: True,
                    allow_private_for_tests=True,
                )
                res = mgr.enqueue(
                    model_id="org/four-shard-redirect-model",
                    quantization="Q4_K_M",
                    target_dir=str(dl_dir),
                    files=[
                        {
                            "filename": spec["filename"],
                            "url": srv.url(str(spec["entry_key"])),
                            "size_bytes": len(spec["payload"]),
                            "sha256": spec["sha256"],
                        }
                        for spec in file_specs
                    ],
                )
                self.assertTrue(res["success"])
                job = mgr.wait_for_job(res["job"]["job_id"], timeout=15.0)
                self.assertIsNotNone(job)
                self.assertEqual(job["status"], "completed")
                # 4 shards * 2 redirects each = 8 redirects (> MAX_REDIRECTS = 6)
                self.assertEqual(srv.redirect_hits, 8)
                self.assertGreaterEqual(
                    srv.range_requests,
                    1,
                    "Expected Range header to be preserved across redirect hops",
                )
                for spec in file_specs:
                    final_path = dl_dir / str(spec["filename"])
                    self.assertTrue(final_path.is_file())
                    self.assertEqual(final_path.read_bytes(), spec["payload"])
                self.assertTrue(all(f["sha256_verified"] for f in job["files"]))
        finally:
            srv.close()

    def test_single_shard_exceeding_max_redirects_fails_closed(self) -> None:
        fname = "loop-Q4_K_M-00001-of-00001.gguf"
        payload = _make_minimal_gguf_bytes(name="TooManyHops") + (b"Z" * 512)
        redirects: dict[str, str] = {}
        # Build MAX_REDIRECTS + 1 distinct redirect hops before the final payload
        for hop in range(model_hub.MAX_REDIRECTS + 1):
            src = f"hop{hop}/{fname}"
            dst = (
                f"/hop{hop + 1}/{fname}"
                if hop < model_hub.MAX_REDIRECTS
                else f"/cdn/{fname}"
            )
            redirects[src] = dst

        srv = _RangeHTTPServer({f"cdn/{fname}": payload}, redirects=redirects)
        try:
            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            ):
                dl_dir = Path(td) / "downloads"
                dl_dir.mkdir()
                mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: dl_dir,
                    internet_enabled_fn=lambda: True,
                    allow_private_for_tests=True,
                )
                res = mgr.enqueue(
                    model_id="org/redirect-loop-model",
                    quantization="Q4_K_M",
                    target_dir=str(dl_dir),
                    files=[
                        {
                            "filename": fname,
                            "url": srv.url(f"hop0/{fname}"),
                            "size_bytes": len(payload),
                            "sha256": hashlib.sha256(payload).hexdigest(),
                        }
                    ],
                )
                self.assertTrue(res["success"])
                job = mgr.wait_for_job(res["job"]["job_id"], timeout=15.0)
                self.assertIsNotNone(job)
                self.assertEqual(job["status"], "error")
                self.assertIn("Too many redirects", job["error"])
                self.assertFalse((dl_dir / fname).exists())
        finally:
            srv.close()

    def test_download_confines_target_dir_rejects_symlinks_dotfiles_and_bad_magic(
        self,
    ) -> None:
        valid_gguf = _make_minimal_gguf_bytes(name="ValidModel") + (b"G" * 256)
        fake_gguf = b"NOT_GGUF_PAYLOAD" + (b"X" * 256)
        inert_txt = b"inert canary payload content!"
        srv = _RangeHTTPServer(
            {
                "valid-model.gguf": valid_gguf,
                "fake-magic.gguf": fake_gguf,
                "inert.txt": inert_txt,
            }
        )
        try:
            with (
                tempfile.TemporaryDirectory() as td,
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            ):
                root = Path(td)
                storage_root = root / "models_storage"
                storage_root.mkdir()
                watch_root = root / "registered_watch"
                watch_root.mkdir()
                outside_dir = root / "outside_write_target"
                outside_target = root / "outside_target"
                outside_target.mkdir()

                indexer = model_hub.LocalGGUFIndexer()
                wf_res = indexer.add_watch_folder(
                    str(watch_root), label="Watch", scan_now=False
                )
                self.assertTrue(wf_res["success"])

                mgr = model_hub.HubDownloadManager(
                    storage_root_fn=lambda: storage_root,
                    internet_enabled_fn=lambda: True,
                    indexer=indexer,
                    allow_private_for_tests=True,
                )

                # 1. Out-of-root target_dir must fail closed without creating the directory
                out_res = mgr.enqueue(
                    model_id="test/inert-write",
                    target_dir=str(outside_dir),
                    files=[
                        {
                            "url": srv.url("inert.txt"),
                            "filename": ".inert_dotfile.txt",
                            "size_bytes": len(inert_txt),
                        }
                    ],
                )
                self.assertFalse(out_res["success"])
                self.assertFalse(
                    outside_dir.exists(),
                    "Out-of-root target_dir must not be created on rejection",
                )

                # 2. Out-of-root target_dir even with valid .gguf filename must fail closed
                out_gguf_res = mgr.enqueue(
                    model_id="test/outside-gguf",
                    target_dir=str(outside_dir / "nested"),
                    files=[
                        {
                            "url": srv.url("valid-model.gguf"),
                            "filename": "valid-model.gguf",
                            "size_bytes": len(valid_gguf),
                        }
                    ],
                )
                self.assertFalse(out_gguf_res["success"])
                self.assertFalse(outside_dir.exists())

                # 3. Symlinked parent (outside -> outside, outside -> inside, inside -> outside)
                symlink_outside = root / "symlink_parent"
                symlink_to_storage = root / "symlink_to_storage"
                symlink_inside = storage_root / "sym_subdir"
                symlinks_ok = False
                try:
                    os.symlink(
                        outside_target, symlink_outside, target_is_directory=True
                    )
                    os.symlink(
                        storage_root, symlink_to_storage, target_is_directory=True
                    )
                    os.symlink(outside_target, symlink_inside, target_is_directory=True)
                    symlinks_ok = True
                except OSError:
                    symlinks_ok = False

                if symlinks_ok:
                    for bad_target in (
                        symlink_outside / "created_through_symlink",
                        symlink_to_storage / "created_through_symlink",
                        symlink_inside / "created_through_symlink",
                    ):
                        sym_res = mgr.enqueue(
                            model_id="test/sym",
                            target_dir=str(bad_target),
                            files=[
                                {
                                    "url": srv.url("valid-model.gguf"),
                                    "filename": "valid-model.gguf",
                                    "size_bytes": len(valid_gguf),
                                }
                            ],
                        )
                        self.assertFalse(
                            sym_res["success"],
                            f"Symlinked ancestor {bad_target} must be rejected",
                        )
                    self.assertFalse(
                        (outside_target / "created_through_symlink").exists()
                    )
                    self.assertFalse(
                        (storage_root / "created_through_symlink").exists()
                    )

                # 4. Dotfile and non-GGUF extensions inside allowed root must be rejected before mkdir
                uncreated_sub = storage_root / "never_created_sub"
                for bad_name in (
                    ".inert_dotfile.txt",
                    ".hidden.gguf",
                    "script.sh",
                    "payload.txt",
                    ".gguf",
                    "../escape.gguf",
                ):
                    bad_fn_res = mgr.enqueue(
                        model_id="test/bad-name",
                        target_dir=str(uncreated_sub),
                        files=[
                            {
                                "url": srv.url("inert.txt"),
                                "filename": bad_name,
                                "size_bytes": len(inert_txt),
                            }
                        ],
                    )
                    self.assertFalse(
                        bad_fn_res["success"],
                        f"Disallowed filename {bad_name!r} must be rejected",
                    )
                self.assertFalse(
                    uncreated_sub.exists(),
                    "Subdirectory must not be created when filename validation fails",
                )

                # 5. Non-GGUF magic header must be rejected before os.replace and .part deleted
                bad_magic_res = mgr.enqueue(
                    model_id="test/bad-magic",
                    target_dir=str(storage_root),
                    files=[
                        {
                            "url": srv.url("fake-magic.gguf"),
                            "filename": "fake-magic.gguf",
                            "size_bytes": len(fake_gguf),
                        }
                    ],
                )
                self.assertTrue(bad_magic_res["success"])
                bad_magic_job = mgr.wait_for_job(
                    bad_magic_res["job"]["job_id"], timeout=10.0
                )
                self.assertEqual(bad_magic_job["status"], "error")
                self.assertIn("GGUF magic", bad_magic_job["error"])
                self.assertFalse((storage_root / "fake-magic.gguf").exists())
                self.assertFalse((storage_root / "fake-magic.gguf.part").exists())

                # 6. Valid GGUF without expected SHA-256 succeeds into registered watch folder
                #    and keeps sha256_verified == False
                no_sha_res = mgr.enqueue(
                    model_id="test/no-sha",
                    target_dir=str(watch_root),
                    files=[
                        {
                            "url": srv.url("valid-model.gguf"),
                            "filename": "valid-model.gguf",
                            "size_bytes": len(valid_gguf),
                        }
                    ],
                )
                self.assertTrue(no_sha_res["success"])
                no_sha_job = mgr.wait_for_job(no_sha_res["job"]["job_id"], timeout=10.0)
                self.assertEqual(no_sha_job["status"], "completed")
                self.assertTrue((watch_root / "valid-model.gguf").is_file())
                self.assertFalse(
                    no_sha_job["files"][0]["sha256_verified"],
                    "sha256_verified must remain False when no expected digest is supplied",
                )
        finally:
            srv.close()

    def test_validate_target_dir_allows_short_path_alias_and_blocks_symlink_parent(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            root = Path(td)
            long_home = root / "runneradmin"
            long_home.mkdir()
            storage_root = long_home / "models_storage"
            storage_root.mkdir()
            watch_long = long_home / "registered_watch"
            watch_long.mkdir()

            indexer = model_hub.LocalGGUFIndexer()
            wf_res = indexer.add_watch_folder(
                str(watch_long), label="Watch", scan_now=False
            )
            self.assertTrue(wf_res["success"])

            mgr = model_hub.HubDownloadManager(
                storage_root_fn=lambda: storage_root,
                internet_enabled_fn=lambda: True,
                indexer=indexer,
                allow_private_for_tests=True,
            )

            # Simulate a non-symlink OS path alias (e.g. Windows 8.3 short name RUNNER~1 -> runneradmin)
            short_watch = root / "RUNNER~1" / "registered_watch"
            orig_resolve = Path.resolve

            def _fake_short_resolve(path_obj: Path, strict: bool = False) -> Path:
                s = str(path_obj)
                if "RUNNER~1" in s:
                    return orig_resolve(
                        Path(s.replace("RUNNER~1", "runneradmin")), strict=strict
                    )
                return orig_resolve(path_obj, strict=strict)

            with patch.object(Path, "resolve", _fake_short_resolve):
                ok_alias, err_alias, res_alias = mgr.validate_target_dir(
                    str(short_watch)
                )
            self.assertTrue(
                ok_alias,
                f"Non-symlink OS path alias (e.g. Windows 8.3 short path) should be accepted, got: {err_alias}",
            )
            self.assertEqual(res_alias, watch_long.resolve())

            # Negative control: symlinked parent pointing to long_home MUST still be rejected
            sym_parent = root / "sym_home"
            try:
                os.symlink(long_home, sym_parent, target_is_directory=True)
                sym_ok = True
            except OSError:
                sym_ok = False
            if sym_ok:
                ok_sym, _err_sym, _res_sym = mgr.validate_target_dir(
                    str(sym_parent / "registered_watch" / "sub")
                )
                self.assertFalse(
                    ok_sym,
                    "Symlinked ancestor above approved root must be rejected",
                )

    @staticmethod
    def _make_blocking_opener_factory(
        payload: bytes,
        *,
        first_chunk_size: int = 512,
        block_on_calls: set[int] | None = None,
    ):
        """Return (opener_factory, state) for deterministic blocked-read download tests."""
        state: dict[str, object] = {
            "open_calls": 0,
            "range_headers": [],
            "in_read": threading.Event(),
            "release_read": threading.Event(),
        }
        block_calls = block_on_calls if block_on_calls is not None else {1}

        class _BlockingResponse:
            def __init__(self, data: bytes, status: int, should_block: bool) -> None:
                self._data = data
                self._offset = 0
                self._reads = 0
                self._should_block = should_block
                self.status = status
                self.headers = {"Content-Length": str(len(data))}

            def read(self, size: int = -1) -> bytes:
                self._reads += 1
                if self._should_block and self._reads == 1:
                    in_read = state["in_read"]
                    release_read = state["release_read"]
                    assert isinstance(in_read, threading.Event)
                    assert isinstance(release_read, threading.Event)
                    in_read.set()
                    release_read.wait(timeout=10.0)
                if self._offset >= len(self._data):
                    return b""
                if self._reads == 1:
                    n = min(first_chunk_size, len(self._data) - self._offset)
                else:
                    n = (
                        len(self._data) - self._offset
                        if size is None or size < 0
                        else min(size, len(self._data) - self._offset)
                    )
                chunk = self._data[self._offset : self._offset + n]
                self._offset += len(chunk)
                return chunk

            def __enter__(self) -> _BlockingResponse:
                return self

            def __exit__(self, exc_type, exc, tb) -> bool:
                return False

        class _BlockingOpener:
            def open(self, req, timeout: float = 30.0) -> _BlockingResponse:
                state["open_calls"] = int(state["open_calls"]) + 1
                call_num = int(state["open_calls"])
                range_hdr = req.headers.get("Range")
                range_headers = state["range_headers"]
                assert isinstance(range_headers, list)
                range_headers.append(range_hdr)
                if range_hdr and range_hdr.startswith("bytes="):
                    start = int(range_hdr.split("=", 1)[1].split("-", 1)[0] or 0)
                    return _BlockingResponse(
                        payload[start:], 206, call_num in block_calls
                    )
                return _BlockingResponse(payload, 200, call_num in block_calls)

        def _factory(*, allow_private: bool = False) -> _BlockingOpener:
            return _BlockingOpener()

        return _factory, state

    def test_pause_then_resume_during_blocked_read_completes_without_sticking(
        self,
    ) -> None:
        payload = _make_minimal_gguf_bytes(name="PauseResume") + (b"P" * 4096)
        sha = hashlib.sha256(payload).hexdigest()
        opener_factory, state = self._make_blocking_opener_factory(payload)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            patch.object(model_hub, "_build_hub_opener", side_effect=opener_factory),
        ):
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir()
            mgr = model_hub.HubDownloadManager(
                storage_root_fn=lambda: dl_dir,
                internet_enabled_fn=lambda: True,
                allow_private_for_tests=True,
            )
            res = mgr.enqueue(
                model_id="org/pause-resume-race",
                target_dir=str(dl_dir),
                files=[
                    {
                        "filename": "pause-resume.gguf",
                        "url": "http://127.0.0.1:9999/pause-resume.gguf",
                        "size_bytes": len(payload),
                        "sha256": sha,
                    }
                ],
            )
            self.assertTrue(res["success"])
            job_id = res["job"]["job_id"]

            in_read = state["in_read"]
            release_read = state["release_read"]
            assert isinstance(in_read, threading.Event)
            assert isinstance(release_read, threading.Event)
            self.assertTrue(
                in_read.wait(timeout=5.0), "Worker did not enter resp.read()"
            )

            pause_res = mgr.pause(job_id)
            self.assertTrue(pause_res["success"])
            self.assertEqual(pause_res["job"]["status"], "paused")

            resume_res = mgr.resume(job_id)
            self.assertTrue(resume_res["success"])
            self.assertEqual(resume_res["job"]["status"], "queued")

            release_read.set()
            final_job = mgr.wait_for_job(job_id, timeout=10.0)
            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "completed")
            final_path = dl_dir / "pause-resume.gguf"
            self.assertTrue(final_path.is_file())
            self.assertEqual(final_path.read_bytes(), payload)
            self.assertTrue(all(f["sha256_verified"] for f in final_job["files"]))
            persisted = json.loads(mgr._get_queue_path().read_text(encoding="utf-8"))
            self.assertEqual(persisted[0]["status"], "completed")

    def test_pause_during_worker_exit_then_resume_restarts_worker(self) -> None:
        payload = _make_minimal_gguf_bytes(name="ExitHandoff") + (b"E" * 4096)
        sha = hashlib.sha256(payload).hexdigest()
        opener_factory, state = self._make_blocking_opener_factory(
            payload, first_chunk_size=512, block_on_calls={1}
        )

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            patch.object(model_hub, "_build_hub_opener", side_effect=opener_factory),
        ):
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir()
            mgr = model_hub.HubDownloadManager(
                storage_root_fn=lambda: dl_dir,
                internet_enabled_fn=lambda: True,
                allow_private_for_tests=True,
            )
            in_worker_pause_exit = threading.Event()
            release_worker_exit = threading.Event()
            orig_emit = mgr._emit_event

            def _intercept_emit(event_type, job, extra=None):
                orig_emit(event_type, job, extra)
                if (
                    event_type == "paused"
                    and threading.current_thread().name.startswith("hub-dl-")
                ):
                    in_worker_pause_exit.set()
                    release_worker_exit.wait(timeout=10.0)

            mgr._emit_event = _intercept_emit  # type: ignore[method-assign]

            res = mgr.enqueue(
                model_id="org/exit-handoff-race",
                target_dir=str(dl_dir),
                files=[
                    {
                        "filename": "exit-handoff.gguf",
                        "url": "http://127.0.0.1:9999/exit-handoff.gguf",
                        "size_bytes": len(payload),
                        "sha256": sha,
                    }
                ],
            )
            self.assertTrue(res["success"])
            job_id = res["job"]["job_id"]

            in_read = state["in_read"]
            release_read = state["release_read"]
            assert isinstance(in_read, threading.Event)
            assert isinstance(release_read, threading.Event)
            self.assertTrue(
                in_read.wait(timeout=5.0), "Worker did not enter resp.read()"
            )

            pause_res = mgr.pause(job_id)
            self.assertTrue(pause_res["success"])
            release_read.set()

            self.assertTrue(
                in_worker_pause_exit.wait(timeout=5.0),
                "Worker did not reach post-lock pause teardown",
            )
            old_thread = mgr._threads.get(job_id)
            self.assertIsNotNone(old_thread)
            self.assertTrue(old_thread.is_alive())

            resume_res = mgr.resume(job_id)
            self.assertTrue(resume_res["success"])
            self.assertEqual(resume_res["job"]["status"], "queued")

            release_worker_exit.set()
            final_job = mgr.wait_for_job(job_id, timeout=10.0)
            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "completed")
            self.assertEqual(state["open_calls"], 2)
            self.assertEqual(state["range_headers"][1], "bytes=512-")
            final_path = dl_dir / "exit-handoff.gguf"
            self.assertTrue(final_path.is_file())
            self.assertEqual(final_path.read_bytes(), payload)
            self.assertTrue(all(f["sha256_verified"] for f in final_job["files"]))

    def test_pause_resume_pause_during_blocked_read_stays_paused(self) -> None:
        payload = _make_minimal_gguf_bytes(name="PauseResumePause") + (b"Q" * 4096)
        sha = hashlib.sha256(payload).hexdigest()
        opener_factory, state = self._make_blocking_opener_factory(payload)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            patch.object(model_hub, "_build_hub_opener", side_effect=opener_factory),
        ):
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir()
            mgr = model_hub.HubDownloadManager(
                storage_root_fn=lambda: dl_dir,
                internet_enabled_fn=lambda: True,
                allow_private_for_tests=True,
            )
            res = mgr.enqueue(
                model_id="org/pause-resume-pause",
                target_dir=str(dl_dir),
                files=[
                    {
                        "filename": "pause-resume-pause.gguf",
                        "url": "http://127.0.0.1:9999/pause-resume-pause.gguf",
                        "size_bytes": len(payload),
                        "sha256": sha,
                    }
                ],
            )
            self.assertTrue(res["success"])
            job_id = res["job"]["job_id"]

            in_read = state["in_read"]
            release_read = state["release_read"]
            assert isinstance(in_read, threading.Event)
            assert isinstance(release_read, threading.Event)
            self.assertTrue(
                in_read.wait(timeout=5.0), "Worker did not enter resp.read()"
            )

            self.assertEqual(mgr.pause(job_id)["job"]["status"], "paused")
            self.assertEqual(mgr.resume(job_id)["job"]["status"], "queued")
            self.assertEqual(mgr.pause(job_id)["job"]["status"], "paused")

            release_read.set()
            final_job = mgr.wait_for_job(job_id, timeout=10.0)
            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "paused")
            self.assertEqual(state["open_calls"], 1)
            self.assertNotIn(job_id, mgr._threads)
            self.assertNotIn(job_id, mgr._restart_requested)
            self.assertFalse((dl_dir / "pause-resume-pause.gguf").exists())
            self.assertTrue((dl_dir / "pause-resume-pause.gguf.part").is_file())
            persisted = json.loads(mgr._get_queue_path().read_text(encoding="utf-8"))
            self.assertEqual(persisted[0]["status"], "paused")

    def test_cancel_then_resume_during_blocked_read_spawns_fresh_worker(self) -> None:
        payload = _make_minimal_gguf_bytes(name="CancelResume") + (b"C" * 4096)
        sha = hashlib.sha256(payload).hexdigest()
        opener_factory, state = self._make_blocking_opener_factory(
            payload, first_chunk_size=512, block_on_calls={1}
        )

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
            patch.object(model_hub, "_build_hub_opener", side_effect=opener_factory),
        ):
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir()
            mgr = model_hub.HubDownloadManager(
                storage_root_fn=lambda: dl_dir,
                internet_enabled_fn=lambda: True,
                allow_private_for_tests=True,
            )
            res = mgr.enqueue(
                model_id="org/cancel-resume-race",
                target_dir=str(dl_dir),
                files=[
                    {
                        "filename": "cancel-resume.gguf",
                        "url": "http://127.0.0.1:9999/cancel-resume.gguf",
                        "size_bytes": len(payload),
                        "sha256": sha,
                    }
                ],
            )
            self.assertTrue(res["success"])
            job_id = res["job"]["job_id"]

            in_read = state["in_read"]
            release_read = state["release_read"]
            assert isinstance(in_read, threading.Event)
            assert isinstance(release_read, threading.Event)
            self.assertTrue(
                in_read.wait(timeout=5.0), "Worker did not enter resp.read()"
            )

            old_thread = mgr._threads.get(job_id)
            old_ctrl = mgr._controls.get(job_id)
            self.assertIsNotNone(old_thread)
            self.assertIsNotNone(old_ctrl)

            cancel_res = mgr.cancel(job_id)
            self.assertTrue(cancel_res["success"])
            self.assertEqual(cancel_res["job"]["status"], "cancelled")
            self.assertTrue(old_ctrl["cancel"].is_set())

            resume_res = mgr.resume(job_id)
            self.assertTrue(resume_res["success"])
            self.assertEqual(resume_res["job"]["status"], "queued")
            self.assertTrue(
                old_ctrl["cancel"].is_set(),
                "Cancelled worker must keep its cancel event set while tearing down",
            )

            release_read.set()
            final_job = mgr.wait_for_job(job_id, timeout=10.0)
            self.assertIsNotNone(final_job)
            self.assertEqual(final_job["status"], "completed")
            self.assertEqual(state["open_calls"], 2)
            self.assertFalse(old_thread.is_alive())
            self.assertIsNot(mgr._controls.get(job_id), old_ctrl)
            final_path = dl_dir / "cancel-resume.gguf"
            self.assertTrue(final_path.is_file())
            self.assertEqual(final_path.read_bytes(), payload)
            self.assertTrue(all(f["sha256_verified"] for f in final_job["files"]))
            persisted = json.loads(mgr._get_queue_path().read_text(encoding="utf-8"))
            self.assertEqual(persisted[0]["status"], "completed")


class TestSidecarExplicitPathAndMmproj(unittest.TestCase):
    def test_ensure_llama_server_passes_mmproj_and_switches_models(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
        ):
            m1 = Path(td) / "model1-Q4_K_M.gguf"
            m2 = Path(td) / "model2-Q4_K_M.gguf"
            mm = Path(td) / "mmproj-f16.gguf"
            m1.write_bytes(_make_minimal_gguf_bytes(name="M1"))
            m2.write_bytes(_make_minimal_gguf_bytes(name="M2"))
            mm.write_bytes(_make_minimal_gguf_bytes(name="MM"))

            fake_bin = Path(td) / "llama-server"
            fake_bin.write_bytes(b"ELF")

            launched_cmds = []

            class _FakeProc:
                def __init__(self):
                    self.terminated = False

                def poll(self):
                    return 0 if self.terminated else None

                def terminate(self):
                    self.terminated = True

                def wait(self, timeout=3):
                    return 0

            def _fake_popen(cmd, **_kwargs):
                launched_cmds.append(list(cmd))
                return _FakeProc()

            sc = local_sidecars.SidecarRuntimeManager()
            health_calls = [False, True, True, True]

            def _fake_health(timeout=0.8):
                return health_calls.pop(0) if health_calls else True

            with (
                patch.object(
                    local_sidecars, "find_llama_server_binary", return_value=fake_bin
                ),
                patch.object(
                    local_sidecars,
                    "check_runtime_admission",
                    return_value={
                        "allowed": True,
                        "fit_mode": "GPU_FULL",
                        "recommended_ctx_size": 8192,
                        "recommended_gpu_layers": 32,
                        "kv_dtype": "q8_0",
                        "n_threads": 4,
                    },
                ),
                patch.object(
                    local_sidecars.subprocess, "Popen", side_effect=_fake_popen
                ),
                patch.object(sc, "is_llama_server_running", side_effect=_fake_health),
                patch.object(sc, "_start_idle_reaper", return_value=None),
            ):
                ok1, _msg1 = sc.ensure_llama_server(
                    model_path=m1, mmproj_path=mm, timeout=5.0
                )
                self.assertTrue(ok1)
                self.assertEqual(len(launched_cmds), 1)
                self.assertIn("-m", launched_cmds[0])
                self.assertIn(str(m1), launched_cmds[0])
                self.assertIn("--mmproj", launched_cmds[0])
                self.assertIn(str(mm), launched_cmds[0])

                # Switching to m2 must stop old server and launch with m2 (without mmproj)
                ok2, _msg2 = sc.ensure_llama_server(model_path=m2, timeout=5.0)
                self.assertTrue(ok2)
                self.assertEqual(len(launched_cmds), 2)
                self.assertIn(str(m2), launched_cmds[1])
                self.assertNotIn("--mmproj", launched_cmds[1])

                # Negative control: symlink/reparse model_path or mmproj_path must be rejected fail-closed
                sc.stop_llama_server()
                with (
                    patch.object(sc, "is_llama_server_running", return_value=False),
                    patch.object(
                        local_sidecars.ingest,
                        "_is_symlink_or_reparse",
                        return_value=True,
                    ),
                ):
                    ok_sym_m, msg_sym_m = sc.ensure_llama_server(
                        model_path=m1, timeout=2.0
                    )
                    self.assertFalse(ok_sym_m)
                    self.assertIn("symlink", msg_sym_m.lower())

                with (
                    patch.object(sc, "is_llama_server_running", return_value=False),
                    patch.object(
                        local_sidecars.ingest,
                        "_is_symlink_or_reparse",
                        side_effect=lambda p: (
                            os.path.normcase(str(p)) == os.path.normcase(str(mm))
                        ),
                    ),
                ):
                    ok_sym_mm, msg_sym_mm = sc.ensure_llama_server(
                        model_path=m1, mmproj_path=mm, timeout=2.0
                    )
                    self.assertFalse(ok_sym_mm)
                    self.assertIn("symlink", msg_sym_mm.lower())


class TestBridgeHubEndpoints(unittest.TestCase):
    def test_hub_endpoints_auth_and_end_to_end_flow(self) -> None:
        import urllib.error
        import urllib.request

        import desktop.bridge_server as bridge_server

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(
                os.environ,
                {
                    "PAI_CONFIG_DIR": td,
                    "PAI_DISABLE_WINREG": "1",
                    "PAI_INTERNET_ENABLED": "0",
                },
            ),
        ):
            wf_dir = Path(td) / "ext_ggufs"
            wf_dir.mkdir()
            gfile = wf_dir / "qwen-test-Q4_K_M.gguf"
            gfile.write_bytes(_make_minimal_gguf_bytes(arch="qwen2", name="qwen-test"))

            srv = bridge_server.ThreadingHTTPServer(
                ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            token = bridge_server.PAI_BRIDGE_TOKEN
            base = f"http://127.0.0.1:{port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def _req(
                method: str, path: str, body: dict | None = None, auth: bool = True
            ):
                headers = {"Host": f"127.0.0.1:{port}", "Origin": base}
                if auth:
                    headers["X-PAI-Token"] = token
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode("utf-8")
                req = urllib.request.Request(
                    base + path, data=data, headers=headers, method=method
                )
                with opener.open(req, timeout=10.0) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            try:
                # Negative control: missing token rejected with 403
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _req("GET", "/api/hub/search?q=coder", auth=False)
                self.assertEqual(ctx.exception.code, 403)

                # Search (offline fallback)
                st, data = _req(
                    "GET", "/api/hub/search?q=coder&registry=all&capability=coding"
                )
                self.assertEqual(st, 200)
                self.assertTrue(data["success"])
                self.assertGreater(data["count"], 0)

                # Model detail
                st, det = _req(
                    "GET", "/api/hub/model_detail?id=deepseek-r1:14b&registry=ollama"
                )
                self.assertEqual(st, 200)
                self.assertTrue(det["success"])
                self.assertEqual(det["model"]["id"], "deepseek-r1:14b")

                # Add watch folder
                st, wf_add = _req(
                    "POST",
                    "/api/hub/watch_folders",
                    {"action": "add", "path": str(wf_dir), "label": "Ext"},
                )
                self.assertEqual(st, 200)
                self.assertTrue(wf_add["success"])
                self.assertEqual(wf_add["scan"]["total_models"], 1)

                # Reindex
                st, reidx = _req("POST", "/api/hub/reindex", {"force": False})
                self.assertEqual(st, 200)
                self.assertEqual(reidx["skipped_unchanged"], 1)

                # Backward-compatible /api/models includes indexed GGUF model
                st, mods = _req("GET", "/api/models")
                self.assertEqual(st, 200)
                local_models = mods.get("local_models", [])
                names = [m["name"] for m in local_models]
                self.assertIn("qwen-test-Q4_K_M", names)

                # Queue list
                st, qlist = _req("GET", "/api/hub/queue")
                self.assertEqual(st, 200)
                self.assertTrue(qlist["success"])

                # Negative control: POST /api/hub/queue rejects out-of-root target_dir
                # and symlinked parent with HTTP 403 without creating directories
                outside_target = Path(td) / "outside_target"
                outside_target.mkdir()
                outside_new = outside_target / "created_out_of_root"
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _req(
                        "POST",
                        "/api/hub/queue",
                        {
                            "action": "enqueue",
                            "model_id": "test/inert",
                            "target_dir": str(outside_new),
                            "files": [
                                {
                                    "url": "http://127.0.0.1:1/inert_canary.txt",
                                    "filename": ".inert_dotfile.txt",
                                    "size_bytes": 32,
                                }
                            ],
                        },
                    )
                self.assertEqual(ctx.exception.code, 403)
                self.assertFalse(outside_new.exists())

                symlink_parent = Path(td) / "symlink_parent"
                try:
                    os.symlink(outside_target, symlink_parent, target_is_directory=True)
                    sym_created = True
                except OSError:
                    sym_created = False
                if sym_created:
                    with self.assertRaises(urllib.error.HTTPError) as ctx_sym:
                        _req(
                            "POST",
                            "/api/hub/queue",
                            {
                                "action": "enqueue",
                                "model_id": "test/inert",
                                "target_dir": str(
                                    symlink_parent / "created_through_symlink"
                                ),
                                "files": [
                                    {
                                        "url": "http://127.0.0.1:1/inert_canary.txt",
                                        "filename": ".inert_dotfile.txt",
                                        "size_bytes": 32,
                                    }
                                ],
                            },
                        )
                    self.assertEqual(ctx_sym.exception.code, 403)
                    self.assertFalse(
                        (outside_target / "created_through_symlink").exists()
                    )

                # Unlink watch folder must preserve disk file
                st, wf_rm = _req(
                    "POST",
                    "/api/hub/watch_folders",
                    {"action": "remove", "path": str(wf_dir)},
                )
                self.assertEqual(st, 200)
                self.assertTrue(gfile.is_file())
            finally:
                srv.shutdown()
                srv.server_close()

    def test_curated_search_filter_and_force_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pai_home = Path(td)
            fake_snap = {
                "gpu_vram_gb": 12.0,
                "system_ram_gb": 32.0,
                "available_ram_gb": 24.0,
            }
            with patch.object(model_hub, "_get_pai_home", return_value=pai_home):
                res = model_hub.search_models(
                    "",
                    registry="curated",
                    capability="coding",
                    hw_snapshot=fake_snap,
                    internet_enabled_fn=lambda: False,
                )
                self.assertTrue(res["success"])
                self.assertEqual(res["registry"], "curated")
                self.assertIn("curated_catalog", res["sources"])
                self.assertGreater(res["count"], 0)
                for m in res["models"]:
                    self.assertTrue(m.get("curated"))
                    self.assertIn("coding", m.get("capabilities", []))
                    self.assertIn("fit", m)
                    self.assertIn("fit_badge", m["fit"])

                # force_refresh bypasses fresh HF cache when online
                live_calls = {"n": 0}

                def _fake_hf_remote(q, limit=24, **kwargs):
                    live_calls["n"] += 1
                    return [
                        {
                            "id": f"org/model-{live_calls['n']}",
                            "name": f"model-{live_calls['n']}",
                            "registry": "huggingface",
                            "downloads": 5000,
                            "size_gb": 4.2,
                            "capabilities": ["coding"],
                        }
                    ]

                with patch.object(
                    model_hub, "_search_huggingface_remote", side_effect=_fake_hf_remote
                ):
                    r1 = model_hub.search_models(
                        "qwen",
                        registry="huggingface",
                        hw_snapshot=fake_snap,
                        internet_enabled_fn=lambda: True,
                    )
                    r2 = model_hub.search_models(
                        "qwen",
                        registry="huggingface",
                        hw_snapshot=fake_snap,
                        internet_enabled_fn=lambda: True,
                    )
                    r3 = model_hub.search_models(
                        "qwen",
                        registry="huggingface",
                        hw_snapshot=fake_snap,
                        internet_enabled_fn=lambda: True,
                        force_refresh=True,
                    )
                    self.assertEqual(live_calls["n"], 2)
                    self.assertIn("hf_live", r1["sources"])
                    self.assertIn("hf_cache", r2["sources"])
                    self.assertIn("hf_live", r3["sources"])

                    # Offline negative control: force_refresh=True offline must make zero outbound calls
                    r_offline = model_hub.search_models(
                        "qwen",
                        registry="huggingface",
                        hw_snapshot=fake_snap,
                        internet_enabled_fn=lambda: False,
                        force_refresh=True,
                    )
                    self.assertEqual(live_calls["n"], 2)
                    self.assertTrue(r_offline["offline"])
                    self.assertNotIn("hf_live", r_offline["sources"])

    def test_migrate_external_gguf_roots_to_indexer_is_idempotent_and_rejects_symlinks(
        self,
    ) -> None:
        import desktop.bridge_server as bridge_server

        with tempfile.TemporaryDirectory() as td:
            root_base = Path(td)
            pai_home = root_base / ".pai"
            pai_home.mkdir()
            cfg_file = pai_home / "desktop_config.json"
            index_file = pai_home / "gguf_index.json"
            indexer = model_hub.LocalGGUFIndexer(index_path=index_file)

            folder_a = root_base / "lmstudio_models"
            folder_a.mkdir()
            (folder_a / "qwen2.5-coder-7b-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes()
            )

            folder_b = root_base / "extra_gguf"
            folder_b.mkdir()
            (folder_b / "llama-3.2-3b-Q4_K_M.gguf").write_bytes(
                _make_minimal_gguf_bytes(arch="llama", name="Llama-3.2-3B")
            )

            symlink_dir = root_base / "symlink_models"
            has_symlink = False
            try:
                os.symlink(folder_b, symlink_dir, target_is_directory=True)
                has_symlink = True
            except (OSError, NotImplementedError):
                has_symlink = False

            legacy_roots = [
                str(folder_a),
                str(folder_a),
                str(folder_b),
                r"\\evil-host\share\models",
                f"{folder_a}\ninjected",
            ]
            if has_symlink:
                legacy_roots.append(str(symlink_dir))

            cfg_file.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "models_path": str(root_base / "managed"),
                        "external_gguf_roots": legacy_roots,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            with (
                patch.object(bridge_server, "_gguf_indexer", indexer),
                patch.object(
                    bridge_server, "get_pai_config_path", return_value=cfg_file
                ),
            ):
                first = bridge_server.migrate_external_gguf_roots_to_indexer(
                    indexer=indexer, cfg_path=cfg_file
                )
                self.assertTrue(first["cleaned_config"])
                self.assertEqual(len(first["migrated"]), 2)
                expected_rejected = 3 if has_symlink else 2
                self.assertEqual(len(first["rejected"]), expected_rejected)

                # Unrelated desktop_config.json settings preserved, external_gguf_roots removed
                cfg_after = json.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertEqual(cfg_after.get("theme"), "dark")
                self.assertNotIn("external_gguf_roots", cfg_after)

                # Watch folders deduplicated and models indexed
                wfs = indexer.list_watch_folders()
                self.assertEqual(len(wfs), 2)
                self.assertEqual(len(indexer.list_indexed_models()), 2)

                # Second pass is a strict no-op (idempotent)
                second = bridge_server.migrate_external_gguf_roots_to_indexer(
                    indexer=indexer, cfg_path=cfg_file
                )
                self.assertEqual(second["migrated"], [])
                self.assertEqual(len(indexer.list_watch_folders()), 2)


class TestHubQueueSSESubscriberCap(unittest.TestCase):
    """Negative-control and lifecycle tests for HubDownloadManager SSE subscriber cap (T144)."""

    def test_subscribe_enforces_max_subscribers_and_releases_on_unsubscribe(
        self,
    ) -> None:
        self.assertEqual(model_hub._MAX_HUB_QUEUE_SUBSCRIBERS, 8)
        with tempfile.TemporaryDirectory() as td:
            mgr = model_hub.HubDownloadManager(
                queue_path=Path(td) / "download_queue.json",
                storage_root_fn=lambda: Path(td),
                internet_enabled_fn=lambda: False,
                max_subscribers=3,
            )
            held = []
            try:
                for expected_count in range(1, 4):
                    q = mgr.subscribe()
                    self.assertIsNotNone(q)
                    held.append(q)
                    self.assertEqual(mgr.active_subscriber_count(), expected_count)

                # Cap reached: additional subscribers must be rejected with None
                self.assertIsNone(mgr.subscribe())
                self.assertEqual(mgr.active_subscriber_count(), 3)

                # Unsubscribing None is a safe no-op
                mgr.unsubscribe(None)
                self.assertEqual(mgr.active_subscriber_count(), 3)

                # Freeing a slot allows a new subscriber
                freed = held.pop()
                mgr.unsubscribe(freed)
                self.assertEqual(mgr.active_subscriber_count(), 2)

                replacement = mgr.subscribe()
                self.assertIsNotNone(replacement)
                held.append(replacement)
                self.assertEqual(mgr.active_subscriber_count(), 3)
                self.assertIsNone(mgr.subscribe())
            finally:
                for q in held:
                    mgr.unsubscribe(q)
            self.assertEqual(mgr.active_subscriber_count(), 0)

    def test_hub_queue_sse_stream_enforces_concurrent_client_cap(self) -> None:
        import time
        import urllib.error
        import urllib.request

        import desktop.bridge_server as bridge_server

        with tempfile.TemporaryDirectory() as td:
            mgr = model_hub.HubDownloadManager(
                queue_path=Path(td) / "download_queue.json",
                storage_root_fn=lambda: Path(td),
                internet_enabled_fn=lambda: False,
            )
            server = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
            )
            port = server.server_address[1]
            base_url = f"http://127.0.0.1:{port}"
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            held_queues = []
            try:
                with patch.object(bridge_server, "_hub_download_mgr", mgr):
                    for _ in range(model_hub._MAX_HUB_QUEUE_SUBSCRIBERS):
                        q = mgr.subscribe()
                        self.assertIsNotNone(q)
                        held_queues.append(q)

                    headers = {"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN}

                    # Excess SSE stream request must be rejected with HTTP 429 before SSE headers
                    sse_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue?stream=1", headers=headers
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(sse_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 429)
                    err_body = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertFalse(err_body.get("success", True))
                    self.assertIn("Too many concurrent", err_body.get("error", ""))

                    # Non-streaming JSON queue endpoint must remain unaffected at cap
                    json_req = urllib.request.Request(
                        f"{base_url}/api/hub/queue", headers=headers
                    )
                    with urllib.request.urlopen(json_req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(body.get("success"))
                        self.assertEqual(body.get("jobs"), [])

                    # Free one slot and verify SSE stream now connects with HTTP 200
                    mgr.unsubscribe(held_queues.pop())
                    sse_req_ok = urllib.request.Request(
                        f"{base_url}/api/hub/queue?stream=1", headers=headers
                    )
                    with urllib.request.urlopen(sse_req_ok, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn(
                            "text/event-stream",
                            resp.headers.get("Content-Type", ""),
                        )
                        first_line = resp.readline().decode("utf-8").strip()
                        self.assertTrue(
                            first_line.startswith("data: "),
                            f"Expected SSE data frame, got: {first_line!r}",
                        )
                        snapshot = json.loads(first_line[len("data: ") :])
                        self.assertEqual(snapshot.get("type"), "snapshot")

                    # Wake handler loop after client disconnect so finally: unsubscribes promptly
                    deadline = time.monotonic() + 3.0
                    while (
                        mgr.active_subscriber_count() > len(held_queues)
                        and time.monotonic() < deadline
                    ):
                        mgr._emit_event(
                            "ping",
                            {"job_id": "disconnect-probe", "status": "completed"},
                        )
                        time.sleep(0.05)
                    self.assertEqual(mgr.active_subscriber_count(), len(held_queues))
            finally:
                for q in held_queues:
                    mgr.unsubscribe(q)
                server.shutdown()
                server.server_close()
                srv_thread.join(timeout=3.0)


class TestModelHubAtomicWriteJson(unittest.TestCase):
    def test_atomic_write_json_delegates_with_fsync_and_five_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "nested" / "hub_state.json"
            payload = {"version": 1, "note": "caf\u00e9"}

            with (
                patch.object(
                    model_hub.atomic_io,
                    "atomic_write_json",
                    wraps=model_hub.atomic_io.atomic_write_json,
                ) as spy_write,
                patch.object(
                    model_hub.atomic_io.os, "fsync", wraps=os.fsync
                ) as spy_fsync,
            ):
                model_hub._atomic_write_json(target, payload)

            spy_write.assert_called_once_with(
                target,
                payload,
                indent=2,
                ensure_ascii=True,
                max_attempts=5,
            )
            self.assertEqual(spy_fsync.call_count, 1)
            raw = target.read_text(encoding="utf-8")
            self.assertIn("\\u00e9", raw)
            self.assertEqual(json.loads(raw), payload)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

            # Permanent PermissionError retries 5 times, cleans up temp file, and preserves target
            perm_calls = {"count": 0}

            def always_lock(src: str, dst: str) -> None:
                perm_calls["count"] += 1
                raise PermissionError("simulated persistent lock")

            with (
                patch("os.replace", side_effect=always_lock),
                patch.object(model_hub.atomic_io.time, "sleep") as spy_sleep,
            ):
                with self.assertRaises(PermissionError):
                    model_hub._atomic_write_json(target, {"version": 2})

            self.assertEqual(perm_calls["count"], 5)
            self.assertEqual(spy_sleep.call_count, 4)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), payload)


if __name__ == "__main__":
    unittest.main()
