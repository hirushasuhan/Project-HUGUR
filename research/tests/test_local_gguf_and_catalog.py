"""Unit and negative-control tests for Local GGUF Import & Live Curated Catalog Refresh (Threat T86)."""

from __future__ import annotations

import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_DIR = REPO_ROOT / "research"
DESKTOP_DIR = REPO_ROOT / "desktop"

import desktop.bridge_server as bridge_server  # noqa: E402

local_sidecars = bridge_server._local_sidecars_mod


def _build_synthetic_gguf(
    arch: str = "llama",
    name: str = "Meta-Llama-3.1-8B-Instruct",
    layers: int = 32,
    ctx: int = 131072,
) -> bytes:
    """Construct a minimal valid GGUF v3 binary header for testing inspect_gguf_metadata."""
    buf = io.BytesIO()
    buf.write(b"GGUF")
    kvs = [
        ("general.architecture", 8, arch),
        ("general.name", 8, name),
        (f"{arch}.block_count", 4, layers),
        (f"{arch}.context_length", 4, ctx),
        (f"{arch}.attention.head_count", 4, 32),
        (f"{arch}.attention.head_count_kv", 4, 8),
        (f"{arch}.embedding_length", 4, 4096),
    ]
    buf.write(struct.pack("<IQQ", 3, 0, len(kvs)))
    for k, vtype, val in kvs:
        kb = k.encode("utf-8")
        buf.write(struct.pack("<Q", len(kb)))
        buf.write(kb)
        buf.write(struct.pack("<I", vtype))
        if vtype == 8:
            vb = str(val).encode("utf-8")
            buf.write(struct.pack("<Q", len(vb)))
            buf.write(vb)
        elif vtype == 4:
            buf.write(struct.pack("<I", int(val)))
    # Pad a few bytes so file size is non-trivial
    buf.write(b"\x00" * 1024)
    return buf.getvalue()


class _FakeHTTPResponse:
    def __init__(self, payload_bytes: bytes, status: int = 200):
        self._buf = io.BytesIO(payload_bytes)
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestLocalGgufImport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.pai_home = self.tmp_path / ".pai"
        self.pai_home.mkdir(parents=True, exist_ok=True)
        self.gguf_file = self.tmp_path / "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
        self.gguf_file.write_bytes(_build_synthetic_gguf())

    def tearDown(self):
        self.tmp.cleanup()

    def test_inspect_single_valid_gguf(self):
        res = bridge_server.inspect_local_gguf_target(str(self.gguf_file))
        self.assertTrue(res["success"], res)
        self.assertEqual(len(res["models"]), 1)
        m = res["models"][0]
        self.assertEqual(m["arch"], "llama")
        self.assertEqual(m["num_layers"], 32)
        self.assertEqual(m["native_ctx"], 131072)
        self.assertEqual(m["filename"], self.gguf_file.name)
        self.assertIn("vram_fit", m)

    def test_inspect_rejects_bad_magic_header(self):
        bad_file = self.tmp_path / "corrupt.gguf"
        bad_file.write_bytes(b"NOTG" + b"\x00" * 64)
        res = bridge_server.inspect_local_gguf_target(str(bad_file))
        self.assertFalse(res["success"])
        self.assertIn("magic", res["error"].lower())

    def test_inspect_rejects_symlinked_gguf(self):
        link_path = self.tmp_path / "linked-model.gguf"
        try:
            os.symlink(self.gguf_file, link_path)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks not supported on this user/platform")
        res = bridge_server.inspect_local_gguf_target(str(link_path))
        self.assertFalse(res["success"])
        self.assertIn("symlink", res["error"].lower())

    def test_inspect_rejects_newline_injection_path(self):
        res = bridge_server.inspect_local_gguf_target(
            f"{self.gguf_file}\nSYSTEM injected"
        )
        self.assertFalse(res["success"])
        self.assertIn("newline", res["error"].lower())

    def test_inspect_and_register_reject_control_character_injection(self):
        for bad_path in (
            f"{self.gguf_file}\rFROM /etc/passwd",
            f"{self.gguf_file}\x00.gguf",
            f"{self.gguf_file}\x1b[31m",
        ):
            res = bridge_server.inspect_local_gguf_target(bad_path)
            self.assertFalse(res["success"])
            self.assertIn("control", res["error"].lower())

            with mock.patch.object(
                bridge_server.net_guard, "guarded_urlopen"
            ) as mock_guarded:
                ok, msg = bridge_server.register_gguf_in_ollama(
                    Path(bad_path), "bad-tag"
                )
            self.assertFalse(ok)
            self.assertIn("control", msg.lower())
            mock_guarded.assert_not_called()

    def test_register_gguf_in_ollama_sends_from_modelfile(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse(json.dumps({"status": "success"}).encode("utf-8"))

        with (
            mock.patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            mock.patch.object(
                bridge_server.urllib.request, "urlopen", side_effect=fake_urlopen
            ),
        ):
            res = bridge_server.import_local_gguf_models(
                str(self.gguf_file), runtime="ollama"
            )

        self.assertTrue(res["success"], res)
        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api/create")
        self.assertEqual(
            captured["body"]["modelfile"], f"FROM {self.gguf_file.resolve()}"
        )
        self.assertEqual(captured["body"]["from"], str(self.gguf_file.resolve()))
        self.assertFalse(captured["body"]["stream"])

    def test_inspect_rejects_unc_network_paths(self):
        for unc_path in (
            r"\\attacker-host\share\model.gguf",
            "//attacker-host/share/model.gguf",
        ):
            res = bridge_server.inspect_local_gguf_target(unc_path)
            self.assertFalse(res["success"])
            self.assertIn("unc", res["error"].lower())

    def test_register_gguf_in_llamacpp_persists_and_discovers_and_unlinks_safely(self):
        cfg_file = self.pai_home / "desktop_config.json"
        index_file = self.pai_home / "gguf_index.json"
        isolated_indexer = bridge_server._model_hub_mod.LocalGGUFIndexer(
            index_path=index_file
        )
        with (
            mock.patch.object(
                bridge_server, "get_pai_config_path", return_value=cfg_file
            ),
            mock.patch.object(bridge_server, "_gguf_indexer", isolated_indexer),
            mock.patch.object(
                bridge_server._model_hub_mod,
                "_get_pai_home",
                return_value=self.pai_home,
            ),
            mock.patch.object(
                local_sidecars, "_get_pai_home", return_value=self.pai_home
            ),
        ):
            # Default runtime (omitted) persists zero-copy watch folder in gguf_index.json
            res = bridge_server.import_local_gguf_models(str(self.gguf_file))
            self.assertTrue(res["success"], res)
            self.assertEqual(res["runtime"], "llama.cpp")
            self.assertEqual(res["persistence"], "gguf_index.watch_folders")
            self.assertEqual(
                Path(res["root"]).resolve(), self.gguf_file.parent.resolve()
            )
            self.assertGreaterEqual(len(res["roots"]), 1)
            self.assertEqual(len(res["imported"]), 1)
            reg_name = res["registered"][0]["registered_name"]

            # Persisted in gguf_index.json under watch_folders (not duplicated in desktop_config.json)
            idx_data = json.loads(index_file.read_text(encoding="utf-8"))
            wf_paths = [w["path"] for w in idx_data.get("watch_folders", [])]
            self.assertIn(str(self.gguf_file.parent.resolve()), wf_paths)
            self.assertFalse(cfg_file.exists())
            self.assertFalse((self.pai_home / "external_gguf_models.json").exists())

            ext_roots = bridge_server.get_external_gguf_roots()
            sc = local_sidecars.SidecarRuntimeManager(
                storage_root=self.tmp_path / "storage",
                external_gguf_roots=ext_roots,
            )
            installed = sc.list_installed_gguf_models()
            names = [m["name"].lower() for m in installed]
            self.assertIn(reg_name.lower(), names)
            matched = next(
                m for m in installed if m["name"].lower() == reg_name.lower()
            )
            self.assertTrue(matched["is_external"])
            self.assertEqual(matched["quantization"], "Q4_K_M")

            # delete_local_model must refuse to delete user's externally linked .gguf file
            with (
                mock.patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=sc
                ),
                mock.patch.object(
                    bridge_server,
                    "get_model_storage_path",
                    return_value=str(self.tmp_path / "storage"),
                ),
            ):
                ok_del, msg_del = bridge_server.delete_local_model(reg_name)
            self.assertFalse(ok_del)
            self.assertIn("unlink", msg_del.lower())
            self.assertTrue(self.gguf_file.is_file())

            # Unlinking root removes it from gguf_index.json without deleting the user's .gguf file
            status_code, unlink_res = bridge_server.unlink_external_gguf_root(
                str(self.gguf_file.parent)
            )
            self.assertEqual(status_code, 200)
            self.assertTrue(unlink_res["success"])
            self.assertTrue(self.gguf_file.is_file())
            self.assertEqual(bridge_server.get_external_gguf_roots(), [])

            sc_after = local_sidecars.SidecarRuntimeManager(
                storage_root=self.tmp_path / "storage",
                external_gguf_roots=bridge_server.get_external_gguf_roots(),
            )
            installed_after = sc_after.list_installed_gguf_models()
            self.assertNotIn(
                reg_name.lower(), [m["name"].lower() for m in installed_after]
            )

    def test_directory_import_skips_corrupt_and_registers_valid(self):
        folder = self.tmp_path / "models_dir"
        folder.mkdir()
        good = folder / "qwen-coder.gguf"
        good.write_bytes(
            _build_synthetic_gguf(
                arch="qwen2", name="Qwen2.5-Coder-7B", layers=28, ctx=32768
            )
        )
        bad = folder / "broken.gguf"
        bad.write_bytes(b"BAD!" + b"\x00" * 32)
        cfg_file = self.pai_home / "desktop_config.json"

        with (
            mock.patch.object(
                bridge_server, "get_pai_config_path", return_value=cfg_file
            ),
            mock.patch.object(
                local_sidecars, "_get_pai_home", return_value=self.pai_home
            ),
        ):
            res = bridge_server.import_local_gguf_models(
                str(folder), runtime="llamacpp"
            )
            self.assertTrue(res["success"], res)
            self.assertEqual(Path(res["root"]).resolve(), folder.resolve())
            self.assertEqual(len(res["registered"]), 1)
            self.assertEqual(res["registered"][0]["arch"], "qwen2")
            self.assertEqual(len(res["rejected"]), 1)

    def test_inspect_rejects_symlinked_ancestor_directory(self):
        real_dir = self.tmp_path / "real_models"
        real_dir.mkdir()
        real_gguf = real_dir / "model.gguf"
        real_gguf.write_bytes(_build_synthetic_gguf())
        link_dir = self.tmp_path / "symlink_ancestor"
        try:
            os.symlink(real_dir, link_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Directory symlinks not supported on this user/platform")

        res_file = bridge_server.inspect_local_gguf_target(str(link_dir / "model.gguf"))
        self.assertFalse(res_file["success"])
        self.assertIn("symlink", res_file["error"].lower())

        res_dir = bridge_server.inspect_local_gguf_target(str(link_dir))
        self.assertFalse(res_dir["success"])
        self.assertIn("symlink", res_dir["error"].lower())

    def test_unlink_external_gguf_root_fails_closed_when_save_fails(self):
        index_file = self.pai_home / "gguf_index.json"
        isolated_indexer = bridge_server._model_hub_mod.LocalGGUFIndexer(
            index_path=index_file
        )
        root_dir = self.gguf_file.parent.resolve()
        add_res = isolated_indexer.add_watch_folder(str(root_dir), scan_now=True)
        self.assertTrue(add_res["success"])
        initial_index_text = index_file.read_text(encoding="utf-8")

        fake_sidecar = mock.MagicMock()
        fake_sidecar._loaded_model_path = self.gguf_file

        # 1) Mocked remove_watch_folder returning failure must not return 200,
        # invalidate the local-models cache, or stop the active llama-server.
        with (
            mock.patch.object(bridge_server, "_gguf_indexer", isolated_indexer),
            mock.patch.object(
                isolated_indexer,
                "remove_watch_folder",
                return_value={
                    "success": False,
                    "removed": False,
                    "error": "write blocked",
                },
            ),
            mock.patch.object(
                bridge_server, "invalidate_local_models_cache"
            ) as mock_invalidate,
            mock.patch.object(bridge_server, "_sidecar_mgr", fake_sidecar),
        ):
            status_code, payload = bridge_server.unlink_external_gguf_root(
                str(root_dir)
            )
            self.assertEqual(status_code, 500)
            self.assertFalse(payload["success"])
            mock_invalidate.assert_not_called()
            fake_sidecar.stop_llama_server.assert_not_called()
            self.assertEqual(index_file.read_text(encoding="utf-8"), initial_index_text)

        # 2) Simulated _save_state OSError must also fail closed without
        # corrupting gguf_index.json or invalidating cache.
        with (
            mock.patch.object(bridge_server, "_gguf_indexer", isolated_indexer),
            mock.patch.object(
                isolated_indexer,
                "_save_state",
                side_effect=OSError("disk full"),
            ),
            mock.patch.object(
                bridge_server, "invalidate_local_models_cache"
            ) as mock_invalidate,
            mock.patch.object(bridge_server, "_sidecar_mgr", fake_sidecar),
        ):
            status_code, payload = bridge_server.unlink_external_gguf_root(
                str(root_dir)
            )
            self.assertEqual(status_code, 500)
            self.assertFalse(payload["success"])
            self.assertIn("gguf_index.json", payload["error"])
            mock_invalidate.assert_not_called()
            fake_sidecar.stop_llama_server.assert_not_called()
            self.assertEqual(index_file.read_text(encoding="utf-8"), initial_index_text)


class TestRemoteCatalogRefresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.catalog_path = Path(self.tmp.name) / "recommended_catalog.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_online_refresh_merges_curated_remote_feed_and_persists(self):
        remote_feed = [
            {
                "name": "Qwen3-Coder-14B",
                "tag": "qwen3-coder:14b",
                "size": "8.9 GB",
                "desc": "Next-gen coding and repository refactoring model.",
                "category": "Software Engineering",
            },
            {
                "id": "bartowski/DeepSeek-R1-Distill-Qwen-7B-GGUF",
                "downloads": 125000,
                "tags": ["gguf", "reasoning"],
            },
        ]
        payload = json.dumps(remote_feed).encode("utf-8")

        with (
            mock.patch.object(
                bridge_server,
                "get_recommended_catalog_path",
                return_value=self.catalog_path,
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch("research.net_guard.is_internet_enabled", return_value=True),
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            mock.patch(
                "research.net_guard.validate_url",
                return_value=(None, ["93.184.216.34"]),
            ),
            mock.patch.object(
                bridge_server.urllib.request,
                "urlopen",
                return_value=_FakeHTTPResponse(payload),
            ),
        ):
            models, sync = bridge_server.refresh_recommended_catalog_with_status(
                feed_url="https://example.com/catalog.json"
            )

        self.assertTrue(sync["synced"])
        self.assertEqual(sync["source"], "remote")
        self.assertEqual(sync["added_count"], 2)
        tags = {m["tag"] for m in models}
        self.assertIn("qwen3-coder:14b", tags)
        self.assertIn("hf.co/bartowski/DeepSeek-R1-Distill-Qwen-7B-GGUF:Q4_K_M", tags)
        self.assertIn("qwen2.5-coder:7b", tags)  # Default curated models preserved
        self.assertTrue(self.catalog_path.is_file())

    def test_offline_refresh_makes_zero_network_calls_and_uses_defaults(self):
        with (
            mock.patch.object(
                bridge_server,
                "get_recommended_catalog_path",
                return_value=self.catalog_path,
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=False),
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            mock.patch.object(bridge_server.urllib.request, "urlopen") as mock_open,
        ):
            models, sync = bridge_server.refresh_recommended_catalog_with_status()

        mock_open.assert_not_called()
        self.assertFalse(sync["synced"])
        self.assertEqual(sync["source"], "offline_cache")
        self.assertGreaterEqual(
            len(models), len(bridge_server.DEFAULT_RECOMMENDED_MODELS)
        )

    def test_ssrf_private_url_blocked_by_net_guard_with_graceful_fallback(self):
        for bad_url in (
            "http://127.0.0.1:8080/catalog.json",
            "http://169.254.169.254/latest/meta-data/",
        ):
            with (
                mock.patch.object(
                    bridge_server,
                    "get_recommended_catalog_path",
                    return_value=self.catalog_path,
                ),
                mock.patch.object(
                    bridge_server, "is_internet_enabled", return_value=True
                ),
                mock.patch.object(
                    bridge_server,
                    "get_all_installed_local_models",
                    return_value=([], False),
                ),
                mock.patch.object(bridge_server.urllib.request, "urlopen") as mock_open,
            ):
                models, sync = bridge_server.refresh_recommended_catalog_with_status(
                    feed_url=bad_url
                )

            mock_open.assert_not_called()
            self.assertFalse(sync["synced"])
            self.assertEqual(sync["source"], "fallback_defaults")
            self.assertIn("blocked", sync["message"].lower())
            self.assertGreaterEqual(
                len(models), len(bridge_server.DEFAULT_RECOMMENDED_MODELS)
            )

    def test_timeout_or_malformed_json_falls_back_gracefully(self):
        with (
            mock.patch.object(
                bridge_server,
                "get_recommended_catalog_path",
                return_value=self.catalog_path,
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch("research.net_guard.is_internet_enabled", return_value=True),
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            mock.patch(
                "research.net_guard.validate_url",
                return_value=(None, ["93.184.216.34"]),
            ),
            mock.patch.object(
                bridge_server.urllib.request,
                "urlopen",
                side_effect=TimeoutError("timed out"),
            ),
        ):
            models, sync = bridge_server.refresh_recommended_catalog_with_status(
                feed_url="https://example.com/slow.json"
            )

        self.assertFalse(sync["synced"])
        self.assertEqual(sync["source"], "fallback_defaults")
        self.assertGreaterEqual(
            len(models), len(bridge_server.DEFAULT_RECOMMENDED_MODELS)
        )

    def test_ssrf_redirect_to_private_ip_blocked_with_graceful_fallback(self):
        handler = bridge_server.net_guard.GuardedRedirectHandler(
            allow_private=False, allow_loopback=False
        )
        orig_req = bridge_server.urllib.request.Request(
            "https://example.com/catalog.json"
        )
        for redirect_target in (
            "http://127.0.0.1:8080/internal.json",
            "http://169.254.169.254/latest/meta-data/",
        ):
            with self.assertRaises(bridge_server.net_guard.UrlRejected):
                handler.redirect_request(
                    orig_req, None, 302, "Found", {}, redirect_target
                )

        def fake_guarded_urlopen(req, **kwargs):
            self.assertFalse(kwargs.get("allow_private", True))
            self.assertFalse(kwargs.get("allow_loopback", True))
            raise bridge_server.net_guard.UrlRejected(
                "Redirect to loopback/private IP blocked"
            )

        with (
            mock.patch.object(
                bridge_server,
                "get_recommended_catalog_path",
                return_value=self.catalog_path,
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            mock.patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["93.184.216.34"]),
            ),
            mock.patch.object(
                bridge_server.net_guard,
                "guarded_urlopen",
                side_effect=fake_guarded_urlopen,
            ),
        ):
            models, sync = bridge_server.refresh_recommended_catalog_with_status(
                feed_url="https://example.com/redirect-to-loopback.json"
            )

        self.assertFalse(sync["synced"])
        self.assertEqual(sync["source"], "fallback_defaults")
        self.assertIn("blocked", sync["message"].lower())
        self.assertGreaterEqual(
            len(models), len(bridge_server.DEFAULT_RECOMMENDED_MODELS)
        )

    def test_oversized_catalog_response_rejected_at_2mib_cap(self):
        oversized = b"[" + (b" " * (bridge_server.MAX_REMOTE_CATALOG_BYTES + 16)) + b"]"
        with (
            mock.patch.object(
                bridge_server,
                "get_recommended_catalog_path",
                return_value=self.catalog_path,
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch("research.net_guard.is_internet_enabled", return_value=True),
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            mock.patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["93.184.216.34"]),
            ),
            mock.patch.object(
                bridge_server.net_guard,
                "guarded_urlopen",
                return_value=_FakeHTTPResponse(oversized),
            ),
        ):
            models, sync = bridge_server.refresh_recommended_catalog_with_status(
                feed_url="https://example.com/huge-catalog.json"
            )

        self.assertFalse(sync["synced"])
        self.assertEqual(sync["source"], "fallback_defaults")
        self.assertIn("2 mib", sync["message"].lower())
        self.assertGreaterEqual(
            len(models), len(bridge_server.DEFAULT_RECOMMENDED_MODELS)
        )


class TestGgufRootScanCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.root_dir = self.tmp_path / "empty_models"
        self.root_dir.mkdir(parents=True, exist_ok=True)
        (self.root_dir / "readme.txt").write_text("not a model", encoding="utf-8")
        bridge_server._invalidate_gguf_root_scan_cache()

    def tearDown(self):
        bridge_server._invalidate_gguf_root_scan_cache()
        self.tmp.cleanup()

    def _watch_folders(self) -> list[dict]:
        return [
            {
                "path": str(self.root_dir),
                "label": "empty_models",
                "model_count": 0,
                "exists": True,
            }
        ]

    def test_zero_model_root_caches_fallback_scan_and_skips_repeat_walk(self):
        import desktop.bridge.models_storage as models_storage

        with (
            mock.patch.object(
                models_storage._gguf_indexer,
                "list_watch_folders",
                return_value=self._watch_folders(),
            ),
            mock.patch.object(
                models_storage,
                "_iter_safe_gguf_files",
                wraps=models_storage._iter_safe_gguf_files,
            ) as mock_iter,
        ):
            first = models_storage.list_external_gguf_roots_info()
            second = models_storage.list_external_gguf_roots_info()

        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["gguf_count"], 0)
        self.assertEqual(second, first)
        self.assertEqual(mock_iter.call_count, 1)

    def test_root_mtime_change_triggers_rescan(self):
        import desktop.bridge.models_storage as models_storage

        with (
            mock.patch.object(
                models_storage._gguf_indexer,
                "list_watch_folders",
                return_value=self._watch_folders(),
            ),
            mock.patch.object(
                models_storage,
                "_iter_safe_gguf_files",
                wraps=models_storage._iter_safe_gguf_files,
            ) as mock_iter,
        ):
            first = models_storage.list_external_gguf_roots_info()
            self.assertEqual(first[0]["gguf_count"], 0)
            self.assertEqual(mock_iter.call_count, 1)

            gguf_path = self.root_dir / "added-model.gguf"
            gguf_path.write_bytes(_build_synthetic_gguf())
            st = os.stat(self.root_dir)
            os.utime(self.root_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

            second = models_storage.list_external_gguf_roots_info()
            self.assertEqual(second[0]["gguf_count"], 1)
            self.assertEqual(mock_iter.call_count, 2)

    def test_ttl_expiry_triggers_rescan(self):
        import desktop.bridge.models_storage as models_storage

        now = [1000.0]

        with (
            mock.patch.object(
                models_storage._gguf_indexer,
                "list_watch_folders",
                return_value=self._watch_folders(),
            ),
            mock.patch.object(
                models_storage,
                "_iter_safe_gguf_files",
                wraps=models_storage._iter_safe_gguf_files,
            ) as mock_iter,
            mock.patch.object(
                models_storage.time,
                "monotonic",
                side_effect=lambda: now[0],
            ),
        ):
            models_storage.list_external_gguf_roots_info()
            now[0] += models_storage._GGUF_ROOT_SCAN_CACHE_TTL - 1.0
            models_storage.list_external_gguf_roots_info()
            self.assertEqual(mock_iter.call_count, 1)

            now[0] += 2.0
            models_storage.list_external_gguf_roots_info()
            self.assertEqual(mock_iter.call_count, 2)

    def test_force_refresh_and_invalidate_cache_trigger_rescan(self):
        import desktop.bridge.models_storage as models_storage

        with (
            mock.patch.object(
                models_storage._gguf_indexer,
                "list_watch_folders",
                return_value=self._watch_folders(),
            ),
            mock.patch.object(
                models_storage,
                "_iter_safe_gguf_files",
                wraps=models_storage._iter_safe_gguf_files,
            ) as mock_iter,
        ):
            models_storage.list_external_gguf_roots_info()
            self.assertEqual(mock_iter.call_count, 1)

            models_storage.list_external_gguf_roots_info(force_refresh=True)
            self.assertEqual(mock_iter.call_count, 2)

            models_storage.list_external_gguf_roots_info()
            self.assertEqual(mock_iter.call_count, 2)

            bridge_server.invalidate_local_models_cache()
            self.assertEqual(len(models_storage._GGUF_ROOT_SCAN_CACHE), 0)

            models_storage.list_external_gguf_roots_info()
            self.assertEqual(mock_iter.call_count, 3)

    def test_get_models_gguf_roots_route_forwards_refresh_query_param(self):
        from desktop.bridge.router import RouteContext
        from desktop.bridge.routes import models as models_routes

        sent: list[dict] = []

        class _FakeHandler:
            def _send_json(self, payload, status=200):
                sent.append({"payload": payload, "status": status})

        handler = _FakeHandler()
        with mock.patch.object(
            models_routes,
            "list_external_gguf_roots_info",
            return_value=[],
        ) as mock_list:
            models_routes.get_models_gguf_roots(
                handler,
                RouteContext(
                    method="GET", path="/api/models/gguf_roots", query_params={}
                ),
            )
            models_routes.get_models_gguf_roots(
                handler,
                RouteContext(
                    method="GET",
                    path="/api/models/gguf_roots",
                    query_params={"refresh": ["1"]},
                ),
            )

        self.assertEqual(
            mock_list.call_args_list,
            [mock.call(force_refresh=False), mock.call(force_refresh=True)],
        )
        self.assertEqual(len(sent), 2)
        self.assertTrue(sent[0]["payload"]["success"])

    def test_stat_failure_bypasses_cache_fail_closed(self):
        import desktop.bridge.models_storage as models_storage

        real_stat = os.stat
        target_str = str(self.root_dir)

        def flaky_stat(path, *args, **kwargs):
            if str(path) == target_str and not args and not kwargs:
                raise OSError("stat failed")
            return real_stat(path, *args, **kwargs)

        with (
            mock.patch.object(
                models_storage._gguf_indexer,
                "list_watch_folders",
                return_value=self._watch_folders(),
            ),
            mock.patch.object(
                models_storage,
                "_iter_safe_gguf_files",
                return_value=[],
            ) as mock_iter,
            mock.patch.object(models_storage.os, "stat", side_effect=flaky_stat),
        ):
            res = models_storage.list_external_gguf_roots_info()

        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["gguf_count"], 0)
        self.assertEqual(mock_iter.call_count, 1)
        self.assertEqual(len(models_storage._GGUF_ROOT_SCAN_CACHE), 0)


class TestInspectGgufMetadataNegativeCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.mrm = bridge_server._model_resource_manager_mod
        self.mrm._GGUF_METADATA_CACHE.clear()

    def tearDown(self):
        self.mrm._GGUF_METADATA_CACHE.clear()
        self.tmp.cleanup()

    def test_corrupt_gguf_errors_are_cached_with_exact_error_schema(self):
        cases = [
            ("bad_magic.gguf", b"NOTG" + b"\x00" * 32, "magic"),
            (
                "bad_version.gguf",
                b"GGUF" + struct.pack("<IQQ", 99, 0, 0),
                "unsupported gguf version",
            ),
            (
                "bad_counts.gguf",
                b"GGUF" + struct.pack("<IQQ", 3, 999999, 0),
                "limit exceeded",
            ),
            ("truncated.gguf", b"GGUF\x03\x00", "eof"),
        ]
        for filename, payload, expected_err in cases:
            with self.subTest(filename=filename):
                p = self.tmp_path / filename
                p.write_bytes(payload)
                first = self.mrm.inspect_gguf_metadata(p)
                self.assertFalse(first["valid"])
                self.assertIn(expected_err, first["error"].lower())
                self.assertNotIn("path", first)

                with mock.patch.object(
                    Path, "open", side_effect=AssertionError("should not reopen")
                ):
                    second = self.mrm.inspect_gguf_metadata(p)

                self.assertEqual(second, first)
                self.assertNotIn("path", second)

    def test_corrupt_gguf_cache_invalidates_on_mtime_or_size_change(self):
        p = self.tmp_path / "mutable.gguf"
        p.write_bytes(b"NOTG" + b"\x00" * 32)
        first = self.mrm.inspect_gguf_metadata(p)
        self.assertFalse(first["valid"])

        # Change file size and contents to a valid GGUF header
        p.write_bytes(_build_synthetic_gguf())
        second = self.mrm.inspect_gguf_metadata(p)
        self.assertTrue(second["valid"], second)
        self.assertEqual(second["path"], str(p))

        # Replace back with corrupt bytes of same size but bumped mtime_ns
        corrupt_same_size = b"NOTG" + b"\x00" * (p.stat().st_size - 4)
        st_before = p.stat()
        p.write_bytes(corrupt_same_size)
        os.utime(p, ns=(st_before.st_atime_ns, st_before.st_mtime_ns + 5_000_000_000))
        third = self.mrm.inspect_gguf_metadata(p)
        self.assertFalse(third["valid"])
        self.assertNotIn("path", third)

    def test_oserror_is_not_cached_and_retries(self):
        p = self.tmp_path / "transient.gguf"
        p.write_bytes(_build_synthetic_gguf())

        with mock.patch.object(
            Path, "open", side_effect=PermissionError("transient lock")
        ):
            first = self.mrm.inspect_gguf_metadata(p)

        self.assertFalse(first["valid"])
        self.assertIn("io error", first["error"].lower())
        self.assertEqual(len(self.mrm._GGUF_METADATA_CACHE), 0)

        second = self.mrm.inspect_gguf_metadata(p)
        self.assertTrue(second["valid"], second)

    def test_missing_and_symlink_paths_are_not_cached(self):
        missing = self.tmp_path / "does_not_exist.gguf"
        res_missing = self.mrm.inspect_gguf_metadata(missing)
        self.assertFalse(res_missing["valid"])
        self.assertEqual(len(self.mrm._GGUF_METADATA_CACHE), 0)

        target = self.tmp_path / "real.gguf"
        target.write_bytes(_build_synthetic_gguf())
        link = self.tmp_path / "link.gguf"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            return
        res_link = self.mrm.inspect_gguf_metadata(link)
        self.assertFalse(res_link["valid"])
        self.assertEqual(len(self.mrm._GGUF_METADATA_CACHE), 0)


if __name__ == "__main__":
    unittest.main()
