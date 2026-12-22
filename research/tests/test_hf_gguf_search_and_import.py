"""Unit and integration tests for Hugging Face GGUF search, download, and zero-copy local folder import (T85)."""

from __future__ import annotations

import http.client
import io
import json
import struct
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "desktop"))

import bridge_server  # noqa: E402

from research import local_sidecars, sidecar_installer  # noqa: E402


def _pack_gguf_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_minimal_valid_gguf(
    dest: Path,
    arch: str = "qwen2",
    ctx: int = 32768,
    name: str = "Qwen2.5-Coder-7B-Instruct",
    layers: int = 28,
) -> Path:
    """Writes a minimal valid GGUF v3 binary header parseable by inspect_gguf_metadata."""
    kv_entries = [
        ("general.architecture", 8, _pack_gguf_str(arch)),  # GGUF_TYPE_STRING = 8
        ("general.name", 8, _pack_gguf_str(name)),
        (f"{arch}.block_count", 4, struct.pack("<I", layers)),  # GGUF_TYPE_UINT32 = 4
        (f"{arch}.context_length", 4, struct.pack("<I", ctx)),
        (f"{arch}.attention.head_count", 4, struct.pack("<I", 28)),
        (f"{arch}.attention.head_count_kv", 4, struct.pack("<I", 4)),
        (f"{arch}.embedding_length", 4, struct.pack("<I", 3584)),
    ]
    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<IQQ", 3, 1, len(kv_entries))
    for k, vtype, vbytes in kv_entries:
        buf += _pack_gguf_str(k)
        buf += struct.pack("<I", vtype)
        buf += vbytes
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(bytes(buf))
    return dest


class _FakeHTTPResp:
    def __init__(self, payload: bytes, content_type: str = "application/json") -> None:
        self._bio = io.BytesIO(payload)
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(payload)),
        }
        self.status = 200

    def read(self, n: int = -1) -> bytes:
        return self._bio.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestHFGGUFSearchAndLocalImport(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.td.name)
        self.cfg_path = self.tmp_path / "desktop_config.json"
        self.managed_storage = self.tmp_path / "managed_storage"
        self.managed_storage.mkdir(parents=True, exist_ok=True)

        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.td.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        with_token: bool = True,
    ) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if with_token:
            headers["X-PAI-Token"] = bridge_server.PAI_BRIDGE_TOKEN
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        status = resp.status
        conn.close()
        return status, data

    def test_hf_search_online_offline_and_auth(self) -> None:
        # Negative control: missing token returns 403
        st_no_tok, _ = self._req(
            "GET", "/api/models/search?q=qwen2.5", with_token=False
        )
        self.assertEqual(st_no_tok, 403)

        mock_repos = [
            {
                "id": "bartowski/Qwen2.5-Coder-7B-Instruct-GGUF",
                "author": "bartowski",
                "downloads": 48200,
                "likes": 310,
                "tags": ["gguf", "qwen2", "7b"],
                "lastModified": "2026-01-10T00:00:00Z",
            },
            {
                "id": "Qwen/Qwen2.5-Coder-14B-Instruct-GGUF",
                "author": "Qwen",
                "downloads": 31400,
                "likes": 520,
                "tags": ["gguf", "14b"],
            },
        ]
        raw = json.dumps(mock_repos).encode("utf-8")

        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["1.2.3.4"]),
            ),
            patch.object(
                sidecar_installer, "_validated_open", return_value=_FakeHTTPResp(raw)
            ) as mock_open,
        ):
            st, data = self._req("GET", "/api/models/search?q=qwen2.5")
            self.assertEqual(st, 200)
            obj = json.loads(data.decode("utf-8"))
            self.assertTrue(obj["success"])
            self.assertFalse(obj["offline"])
            self.assertEqual(len(obj["results"]), 2)
            self.assertEqual(
                obj["results"][0]["repo_id"], "bartowski/Qwen2.5-Coder-7B-Instruct-GGUF"
            )
            self.assertEqual(obj["results"][0]["param_badge"], "7B")
            self.assertEqual(obj["results"][0]["downloads"], 48200)
            mock_open.assert_called_once()

        # Negative control: Offline Mode blocks all outbound HF traffic (zero sockets opened)
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(sidecar_installer, "_validated_open") as mock_open_off,
        ):
            st_off, data_off = self._req("GET", "/api/models/search?q=qwen2.5")
            self.assertEqual(st_off, 200)
            obj_off = json.loads(data_off.decode("utf-8"))
            self.assertFalse(obj_off["success"])
            self.assertTrue(obj_off["offline"])
            self.assertEqual(obj_off["results"], [])
            mock_open_off.assert_not_called()

    def test_hf_files_quantizations_fit_badges_and_invalid_repo_id(self) -> None:
        # Negative controls: traversal & malformed repo_id
        for bad_repo in (
            "../etc/passwd",
            "just-one-part",
            "owner/repo/extra",
            "owner/repo?foo=1",
        ):
            st_bad, _ = self._req(
                "GET", f"/api/models/hf_files?repo_id={urllib.parse.quote(bad_repo)}"
            )
            self.assertEqual(st_bad, 400)

        tree_entries = [
            {
                "type": "file",
                "path": "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
                "lfs": {"size": int(4.68 * (1024**3))},
            },
            {
                "type": "file",
                "path": "Qwen2.5-Coder-7B-Instruct-Q5_K_M.gguf",
                "lfs": {"size": int(5.44 * (1024**3))},
            },
            {
                "type": "file",
                "path": "Qwen2.5-Coder-7B-Instruct-Q8_0.gguf",
                "lfs": {"size": int(8.10 * (1024**3))},
            },
            {
                "type": "file",
                "path": "mmproj-model-f16.gguf",
                "lfs": {"size": 600 * 1024 * 1024},
            },
            {
                "type": "file",
                "path": "model-00001-of-00002.gguf",
                "lfs": {"size": 4 * (1024**3)},
            },
            {"type": "file", "path": "README.md", "size": 2048},
        ]
        raw_tree = json.dumps(tree_entries).encode("utf-8")

        fake_snap = {
            "cpu": {"physical_cores": 8},
            "memory": {
                "available_ram_mb": 16384.0,
                "commit_free_mb": 16384.0,
                "total_ram_mb": 32768.0,
            },
            "gpus": [
                {"name": "Test GPU", "vram_total_mb": 8192.0, "vram_free_mb": 7200.0}
            ],
        }

        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["1.2.3.4"]),
            ),
            patch.object(
                sidecar_installer,
                "_validated_open",
                return_value=_FakeHTTPResp(raw_tree),
            ),
            patch.object(
                bridge_server._hardware_deep_probe_mod,
                "get_deep_hardware_snapshot",
                return_value=fake_snap,
            ),
        ):
            st, data = self._req(
                "GET",
                "/api/models/hf_files?repo_id=bartowski/Qwen2.5-Coder-7B-Instruct-GGUF",
            )
            self.assertEqual(st, 200)
            obj = json.loads(data.decode("utf-8"))
            self.assertTrue(obj["success"])
            files = obj["files"]
            # Excludes README.md, mmproj, and split shard
            self.assertEqual(
                [f["quantization"] for f in files], ["Q4_K_M", "Q5_K_M", "Q8_0"]
            )
            for f in files:
                self.assertIn(
                    f["fit_badge"], ("GPU_FULL", "HYBRID", "LOW_HEADROOM_WARN")
                )
                self.assertGreater(f["size_bytes"], 0)
                self.assertTrue(
                    f["download_url"].startswith(
                        "https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/"
                    )
                )

    def test_pull_hf_gguf_sse_auto_provision_and_negative_controls(self) -> None:
        valid_gguf_src = _write_minimal_valid_gguf(self.tmp_path / "src_download.gguf")
        valid_bytes = valid_gguf_src.read_bytes()

        def _fake_download(url, dest_path, progress_cb=None, **kwargs):
            dest_path = Path(dest_path)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            dest_path.write_bytes(valid_bytes)
            if progress_cb:
                progress_cb(
                    "Downloading test.gguf...", len(valid_bytes), len(valid_bytes)
                )
            return dest_path

        with (
            patch.object(
                bridge_server, "get_pai_config_path", return_value=self.cfg_path
            ),
            patch.object(
                bridge_server,
                "get_model_storage_path",
                return_value=str(self.managed_storage),
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["1.2.3.4"]),
            ),
            patch.object(bridge_server, "find_llama_server_binary", return_value=None),
            patch.object(
                sidecar_installer,
                "ensure_sidecar_binary",
                return_value=(True, "Provisioned llama-server"),
            ) as mock_prov,
            patch.object(
                sidecar_installer,
                "_stream_download_resumable",
                side_effect=_fake_download,
            ),
        ):
            st, raw = self._req(
                "POST",
                "/api/models/pull",
                body={
                    "model": "qwen2.5-coder-7b-q4_k_m",
                    "hf_url": "https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
                    "repo_id": "bartowski/Qwen2.5-Coder-7B-Instruct-GGUF",
                    "filename": "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf",
                    "size_bytes": len(valid_bytes),
                },
            )
            self.assertEqual(st, 200)
            text = raw.decode("utf-8")
            self.assertIn('"status": "success"', text)
            mock_prov.assert_called_once()
            saved_file = (
                local_sidecars.get_gguf_models_dir(self.managed_storage)
                / "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf"
            )
            self.assertTrue(saved_file.is_file())

        # Negative control: non-HF host rejected in SSE stream
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["1.2.3.4"]),
            ),
        ):
            st_evil, raw_evil = self._req(
                "POST",
                "/api/models/pull",
                body={
                    "model": "evil",
                    "hf_url": "https://evil.example.com/malicious.gguf",
                },
            )
            self.assertEqual(st_evil, 200)
            self.assertIn('"status": "error"', raw_evil.decode("utf-8"))

        # Negative control: Offline Mode blocks HF download
        with patch.object(bridge_server, "is_internet_enabled", return_value=False):
            st_off, raw_off = self._req(
                "POST",
                "/api/models/pull",
                body={
                    "model": "qwen",
                    "hf_url": "https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/a.gguf",
                },
            )
            self.assertEqual(st_off, 200)
            self.assertIn("Offline Mode", raw_off.decode("utf-8"))

    def test_import_gguf_folder_zero_copy_mixed_corrupted_and_unlink(self) -> None:
        ext_dir = self.tmp_path / "lmstudio_models"
        ext_dir.mkdir(parents=True)
        valid_file = _write_minimal_valid_gguf(
            ext_dir / "qwen2.5-coder-7b-q4_k_m.gguf",
            arch="qwen2",
            ctx=32768,
            name="Qwen2.5-Coder-7B",
        )
        corrupt_file = ext_dir / "corrupted_payload.gguf"
        corrupt_file.write_bytes(b"NOT_A_VALID_GGUF_HEADER")

        with (
            patch.object(
                bridge_server, "get_pai_config_path", return_value=self.cfg_path
            ),
            patch.object(
                bridge_server,
                "get_model_storage_path",
                return_value=str(self.managed_storage),
            ),
            patch.object(bridge_server, "get_known_storage_roots", return_value=[]),
        ):
            # 1. Import mixed directory: succeeds for valid file, reports corrupted file cleanly
            st, raw = self._req(
                "POST", "/api/models/import_gguf", body={"path": str(ext_dir)}
            )
            self.assertEqual(st, 200)
            obj = json.loads(raw.decode("utf-8"))
            self.assertTrue(obj["success"])
            self.assertEqual(len(obj["imported"]), 1)
            self.assertEqual(obj["imported"][0]["arch"], "qwen2")
            self.assertEqual(obj["imported"][0]["native_ctx"], 32768)
            self.assertEqual(len(obj["rejected"]), 1)
            self.assertEqual(obj["rejected"][0]["filename"], "corrupted_payload.gguf")

            # Verify zero-copy: managed storage gguf dir has NO copy of the file
            managed_gguf = local_sidecars.get_gguf_models_dir(self.managed_storage)
            self.assertFalse((managed_gguf / valid_file.name).exists())

            # 2. GET /api/models/gguf_roots returns linked folder with count=1
            st_roots, raw_roots = self._req("GET", "/api/models/gguf_roots")
            self.assertEqual(st_roots, 200)
            roots_obj = json.loads(raw_roots.decode("utf-8"))
            self.assertEqual(len(roots_obj["roots"]), 1)
            self.assertEqual(roots_obj["roots"][0]["gguf_count"], 1)

            # 3. get_all_installed_local_models includes imported GGUF with arch & native_ctx
            installed, _ = bridge_server.get_all_installed_local_models()
            imported_entry = next(
                (m for m in installed if m["name"] == "qwen2.5-coder-7b-q4_k_m"), None
            )
            self.assertIsNotNone(imported_entry)
            self.assertTrue(imported_entry["is_external"])
            self.assertEqual(imported_entry["arch"], "qwen2")
            self.assertEqual(imported_entry["native_ctx"], 32768)
            # Corrupted file must NOT appear in installed models
            self.assertIsNone(
                next((m for m in installed if m["name"] == "corrupted_payload"), None)
            )

            # 4. Guardrail: delete_local_model refuses to delete external GGUF file
            ok_del, msg_del = bridge_server.delete_local_model(
                "qwen2.5-coder-7b-q4_k_m"
            )
            self.assertFalse(ok_del)
            self.assertIn("Unlink", msg_del)
            self.assertTrue(valid_file.is_file())

            # 5. DELETE /api/models/gguf_roots unlinks folder while keeping original files intact on disk
            # Also verify non-canonical path aliases (e.g. Windows 8.3 short paths like RUNNER~1 or parent symlink aliases)
            unlink_path = str(ext_dir)
            alias_parent = self.tmp_path / "RUNNER~1_alias"
            try:
                alias_parent.symlink_to(ext_dir.parent)
                unlink_path = str(alias_parent / ext_dir.name)
            except (OSError, NotImplementedError):
                unlink_path = str(ext_dir / ".." / ext_dir.name)

            st_un, raw_un = self._req(
                "DELETE",
                f"/api/models/gguf_roots?path={urllib.parse.quote(unlink_path)}",
            )
            self.assertEqual(st_un, 200)
            un_obj = json.loads(raw_un.decode("utf-8"))
            self.assertTrue(un_obj["success"])
            self.assertEqual(un_obj["roots"], [])
            # Original files untouched on disk
            self.assertTrue(valid_file.is_file())
            self.assertTrue(corrupt_file.is_file())
            # No longer appears in installed local models
            installed_after, _ = bridge_server.get_all_installed_local_models()
            self.assertIsNone(
                next(
                    (
                        m
                        for m in installed_after
                        if m["name"] == "qwen2.5-coder-7b-q4_k_m"
                    ),
                    None,
                )
            )

    def test_import_gguf_negative_controls_leave_config_unchanged(self) -> None:
        self.cfg_path.write_text(
            json.dumps({"models_path": str(self.managed_storage)}), encoding="utf-8"
        )
        initial_cfg = self.cfg_path.read_text(encoding="utf-8")

        bad_bin = self.tmp_path / "not_gguf.gguf"
        bad_bin.write_bytes(b"ELF_FAKE_BINARY_CONTENT")

        real_gguf = _write_minimal_valid_gguf(self.tmp_path / "real_target.gguf")
        sym_gguf = self.tmp_path / "symlink_model.gguf"
        try:
            sym_gguf.symlink_to(real_gguf)
            has_symlink = True
        except (OSError, NotImplementedError):
            has_symlink = False

        with patch.object(
            bridge_server, "get_pai_config_path", return_value=self.cfg_path
        ):
            bad_paths = [
                str(bad_bin),
                r"\\server\share\models",
                "//server/share/models",
                "C:\\models\\evil.gguf:hidden_ads",
                "C:\\models\\bad\x00char",
            ]
            if has_symlink:
                bad_paths.append(str(sym_gguf))

            for bp in bad_paths:
                st, raw = self._req(
                    "POST", "/api/models/import_gguf", body={"path": bp}
                )
                self.assertEqual(
                    st, 400, f"Expected HTTP 400 for {bp!r}, got {st}: {raw!r}"
                )
                obj = json.loads(raw.decode("utf-8"))
                self.assertFalse(obj.get("success", True))
                self.assertTrue(obj.get("error"))

            # Verify desktop_config.json was not mutated by any rejected import attempt
            self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), initial_cfg)

    def test_import_gguf_coordinated_contract_inspect_and_fail_closed_runtime(
        self,
    ) -> None:
        self.cfg_path.write_text(
            json.dumps({"models_path": str(self.managed_storage)}), encoding="utf-8"
        )
        initial_cfg = self.cfg_path.read_text(encoding="utf-8")

        ext_dir = self.tmp_path / "coordinated_models"
        ext_dir.mkdir(parents=True)
        _write_minimal_valid_gguf(
            ext_dir / "llama-3.2-3b-q4_k_m.gguf",
            arch="llama",
            ctx=8192,
            name="Llama-3.2-3B",
        )

        with (
            patch.object(
                bridge_server, "get_pai_config_path", return_value=self.cfg_path
            ),
            patch.object(
                bridge_server,
                "get_model_storage_path",
                return_value=str(self.managed_storage),
            ),
            patch.object(bridge_server, "get_known_storage_roots", return_value=[]),
        ):
            # 1. action='inspect' returns metadata without mutating desktop_config.json
            st_ins, raw_ins = self._req(
                "POST",
                "/api/models/import_gguf",
                body={"path": str(ext_dir), "action": "inspect"},
            )
            self.assertEqual(st_ins, 200)
            ins_obj = json.loads(raw_ins.decode("utf-8"))
            self.assertTrue(ins_obj["success"])
            self.assertEqual(ins_obj["action"], "inspect")
            self.assertTrue(ins_obj["is_directory"])
            self.assertEqual(len(ins_obj["models"]), 1)
            self.assertEqual(ins_obj["models"][0]["arch"], "llama")
            self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), initial_cfg)

            # 2. Negative controls: unsupported action or runtime (incl. link_root+ollama) fail closed with 400
            for bad_body in (
                {"path": str(ext_dir), "action": "delete_everything"},
                {
                    "path": str(ext_dir),
                    "action": "link_root",
                    "runtime": "ollama",
                },
                {
                    "path": str(ext_dir),
                    "action": "link_root",
                    "runtime": "unknown_rt",
                },
                {
                    "path": str(ext_dir),
                    "action": "register",
                    "runtime": "unknown_rt",
                },
            ):
                st_bad, raw_bad = self._req(
                    "POST", "/api/models/import_gguf", body=bad_body
                )
                self.assertEqual(st_bad, 400, f"Expected 400 for {bad_body!r}")
                bad_obj = json.loads(raw_bad.decode("utf-8"))
                self.assertFalse(bad_obj.get("success", True))
                self.assertTrue(bad_obj.get("error"))
            self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), initial_cfg)

            # 3. action='register' + runtime='llamacpp' links root in gguf_index.json (LocalGGUFIndexer)
            st_reg, raw_reg = self._req(
                "POST",
                "/api/models/import_gguf",
                body={
                    "path": str(ext_dir),
                    "action": "register",
                    "runtime": "llamacpp",
                },
            )
            self.assertEqual(st_reg, 200)
            reg_obj = json.loads(raw_reg.decode("utf-8"))
            self.assertTrue(reg_obj["success"])
            self.assertEqual(reg_obj["action"], "link_root")
            self.assertEqual(reg_obj["runtime"], "llamacpp")
            self.assertEqual(reg_obj["persistence"], "gguf_index.watch_folders")
            self.assertEqual(len(reg_obj["imported"]), 1)
            self.assertEqual(len(reg_obj["registered"]), 1)
            self.assertEqual(len(reg_obj["roots"]), 1)
            cfg_after_llamacpp = self.cfg_path.read_text(encoding="utf-8")
            self.assertEqual(cfg_after_llamacpp, initial_cfg)

            # 4. action='register' + runtime='ollama' registers via Ollama /api/create without mutating desktop_config.json
            ollama_calls: list[dict] = []

            class _FakeOllamaResp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return b'{"status":"success"}\n'

            def _fake_ollama_urlopen(req, **kwargs):
                ollama_calls.append({"url": req.full_url, "kwargs": kwargs})
                return _FakeOllamaResp()

            with (
                patch.object(bridge_server, "ensure_ollama_server", return_value=True),
                patch.object(
                    bridge_server.net_guard,
                    "guarded_urlopen",
                    side_effect=_fake_ollama_urlopen,
                ),
            ):
                st_ol, raw_ol = self._req(
                    "POST",
                    "/api/models/import_gguf",
                    body={
                        "path": str(ext_dir / "llama-3.2-3b-q4_k_m.gguf"),
                        "action": "register",
                        "runtime": "ollama",
                        "name": "llama-3.2-3b-local",
                    },
                )
            self.assertEqual(st_ol, 200)
            ol_obj = json.loads(raw_ol.decode("utf-8"))
            self.assertTrue(ol_obj["success"])
            self.assertEqual(ol_obj["runtime"], "ollama")
            self.assertEqual(len(ollama_calls), 1)
            self.assertEqual(
                ollama_calls[0]["url"], "http://127.0.0.1:11434/api/create"
            )
            self.assertEqual(
                self.cfg_path.read_text(encoding="utf-8"), cfg_after_llamacpp
            )

    def test_ensure_llama_server_tracks_active_gguf_and_restarts_on_switch(
        self,
    ) -> None:
        ext_dir = self.tmp_path / "switch_models"
        model_a = _write_minimal_valid_gguf(
            ext_dir / "model_a.gguf", arch="llama", ctx=8192
        )
        model_b = _write_minimal_valid_gguf(
            ext_dir / "model_b.gguf", arch="qwen2", ctx=32768
        )

        mgr = local_sidecars.SidecarRuntimeManager(
            storage_root=self.managed_storage,
            external_gguf_roots=[ext_dir],
        )

        running = {"flag": False}
        launched_models: list[str] = []

        class _DummyProc:
            def poll(self):
                return None if running["flag"] else 0

            def terminate(self):
                running["flag"] = False

            def wait(self, timeout=3):
                return 0

            def kill(self):
                running["flag"] = False

        def _fake_popen(cmd, **kwargs):
            idx = cmd.index("-m")
            launched_models.append(cmd[idx + 1])
            running["flag"] = True
            return _DummyProc()

        fake_bin = self.tmp_path / "llama-server"
        fake_bin.write_bytes(b"BIN")
        fake_adm = {
            "allowed": True,
            "fit_mode": "GPU_FULL",
            "recommended_gpu_layers": 999,
            "recommended_ctx_size": 8192,
            "kv_dtype": "q8_0",
            "n_threads": 4,
            "cache_ram_mb": 1024,
            "fit_target_mb": 512,
        }

        with (
            patch.object(
                mgr,
                "is_llama_server_running",
                side_effect=lambda timeout=0.8: running["flag"],
            ),
            patch.object(
                local_sidecars, "find_llama_server_binary", return_value=fake_bin
            ),
            patch.object(
                local_sidecars, "check_runtime_admission", return_value=fake_adm
            ),
            patch.object(local_sidecars.subprocess, "Popen", side_effect=_fake_popen),
            patch.object(local_sidecars.time, "sleep", return_value=None),
            patch.object(mgr, "_start_idle_reaper", return_value=None),
        ):
            # 1. Start with model_a
            ok1, _ = mgr.ensure_llama_server(model_path=model_a)
            self.assertTrue(ok1)
            self.assertEqual(mgr._loaded_model_path, model_a.resolve())
            self.assertEqual(len(launched_models), 1)

            # 2. Request same model_a again -> no restart
            ok2, _ = mgr.ensure_llama_server(model_path=model_a)
            self.assertTrue(ok2)
            self.assertEqual(len(launched_models), 1)

            # 3. Switch to model_b -> stops old process and launches model_b
            ok3, _ = mgr.ensure_llama_server(model_path=model_b)
            self.assertTrue(ok3)
            self.assertEqual(mgr._loaded_model_path, model_b.resolve())
            self.assertEqual(len(launched_models), 2)
            self.assertEqual(Path(launched_models[1]).resolve(), model_b.resolve())

    def test_unlink_external_gguf_root_fails_closed_on_persistence_error(self) -> None:
        ext_dir = self.tmp_path / "linked_models"
        ext_dir.mkdir(parents=True)
        model_file = _write_minimal_valid_gguf(
            ext_dir / "qwen2.5-7b-q4_k_m.gguf", arch="qwen2", ctx=32768
        )
        index_file = self.tmp_path / "gguf_index.json"
        isolated_indexer = bridge_server._model_hub_mod.LocalGGUFIndexer(
            index_path=index_file
        )
        add_res = isolated_indexer.add_watch_folder(
            str(ext_dir.resolve()), scan_now=True
        )
        self.assertTrue(add_res["success"])
        initial_index = index_file.read_text(encoding="utf-8")

        with (
            patch.object(bridge_server, "_gguf_indexer", isolated_indexer),
            patch.object(
                isolated_indexer, "_save_state", side_effect=OSError("disk full")
            ) as mock_save,
            patch.object(
                bridge_server, "invalidate_local_models_cache"
            ) as mock_invalidate,
            patch.object(
                bridge_server._sidecar_mgr, "_loaded_model_path", model_file.resolve()
            ),
            patch.object(bridge_server._sidecar_mgr, "stop_llama_server") as mock_stop,
        ):
            st, raw = self._req(
                "DELETE",
                f"/api/models/gguf_roots?path={urllib.parse.quote(str(ext_dir))}",
            )
            self.assertEqual(st, 500)
            obj = json.loads(raw.decode("utf-8"))
            self.assertFalse(obj.get("success", True))
            self.assertTrue(obj.get("error"))
            mock_save.assert_called_once()
            mock_invalidate.assert_not_called()
            mock_stop.assert_not_called()

        self.assertEqual(index_file.read_text(encoding="utf-8"), initial_index)

    def test_save_external_gguf_roots_uses_atomic_write_and_preserves_settings_on_failure(
        self,
    ) -> None:
        ext_dir = self.tmp_path / "atomic_models"
        ext_dir.mkdir(parents=True)
        _write_minimal_valid_gguf(ext_dir / "model.gguf", arch="llama", ctx=8192)

        initial_payload = {
            "models_path": str(self.managed_storage),
            "internet_enabled": False,
            "unrelated_setting": "preserve_me",
        }
        self.cfg_path.write_text(
            json.dumps(initial_payload, indent=2), encoding="utf-8"
        )

        with patch.object(
            bridge_server, "get_pai_config_path", return_value=self.cfg_path
        ):
            # 1. Normal atomic save preserves unrelated settings
            self.assertTrue(
                bridge_server.save_external_gguf_roots([str(ext_dir.resolve())])
            )
            saved_data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_data["unrelated_setting"], "preserve_me")
            self.assertEqual(saved_data["internet_enabled"], False)
            self.assertEqual(
                saved_data["external_gguf_roots"], [str(ext_dir.resolve())]
            )
            before_failure_text = self.cfg_path.read_text(encoding="utf-8")

            # 2. Failed atomic replace returns False without truncating desktop_config.json
            with patch(
                "research.atomic_io.os.replace",
                side_effect=OSError("simulated disk full"),
            ):
                self.assertFalse(bridge_server.save_external_gguf_roots([]))

            self.assertEqual(
                self.cfg_path.read_text(encoding="utf-8"), before_failure_text
            )
            leftover_tmps = [
                p
                for p in self.cfg_path.parent.iterdir()
                if p.name.startswith(f".{self.cfg_path.name}.")
                and p.name.endswith(".tmp")
            ]
            self.assertEqual(leftover_tmps, [])

    def test_import_gguf_rejects_symlink_and_reparse_ancestors(self) -> None:
        self.cfg_path.write_text(
            json.dumps({"models_path": str(self.managed_storage)}), encoding="utf-8"
        )
        initial_cfg = self.cfg_path.read_text(encoding="utf-8")

        real_parent = self.tmp_path / "real_parent"
        nested_dir = real_parent / "models"
        nested_dir.mkdir(parents=True)
        nested_file = _write_minimal_valid_gguf(
            nested_dir / "valid_model.gguf", arch="qwen2", ctx=32768
        )

        # 1. Real symlink ancestor negative control (when OS permits symlinks)
        sym_parent = self.tmp_path / "sym_ancestor"
        try:
            sym_parent.symlink_to(real_parent, target_is_directory=True)
            has_symlink = True
        except (OSError, NotImplementedError):
            has_symlink = False

        with patch.object(
            bridge_server, "get_pai_config_path", return_value=self.cfg_path
        ):
            if has_symlink:
                for alias_target in (
                    sym_parent / "models",
                    sym_parent / "models" / nested_file.name,
                ):
                    st, raw = self._req(
                        "POST",
                        "/api/models/import_gguf",
                        body={"path": str(alias_target)},
                    )
                    self.assertEqual(
                        st,
                        400,
                        f"Expected HTTP 400 for symlink ancestor {alias_target!r}, got {st}: {raw!r}",
                    )
                    obj = json.loads(raw.decode("utf-8"))
                    self.assertFalse(obj.get("success", True))
                    self.assertIn("Symlinked or reparse-point", obj.get("error", ""))

            # 2. Platform-independent reparse-point ancestor negative control
            # (simulates Windows junction/reparse ancestor while leaf is a normal dir/file)
            real_parent_str = str(real_parent)

            def _fake_reparse(path_str: str) -> bool:
                return str(path_str) == real_parent_str

            with patch.object(
                bridge_server.ingest,
                "_is_symlink_or_reparse",
                side_effect=_fake_reparse,
            ):
                for target in (nested_dir, nested_file):
                    st, raw = self._req(
                        "POST",
                        "/api/models/import_gguf",
                        body={"path": str(target)},
                    )
                    self.assertEqual(
                        st,
                        400,
                        f"Expected HTTP 400 for reparse ancestor {target!r}, got {st}: {raw!r}",
                    )
                    obj = json.loads(raw.decode("utf-8"))
                    self.assertFalse(obj.get("success", True))
                    self.assertIn("Symlinked or reparse-point", obj.get("error", ""))

        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), initial_cfg)

    def test_unified_import_gguf_and_offline_combined_negative_controls(self) -> None:
        """Combined T85+T86 negative controls across inspect/link_root/ollama and offline search+catalog refresh."""
        self.cfg_path.write_text(
            json.dumps({"models_path": str(self.managed_storage)}), encoding="utf-8"
        )
        initial_cfg = self.cfg_path.read_text(encoding="utf-8")

        bad_magic = self.tmp_path / "not_gguf.gguf"
        bad_magic.write_bytes(b"NOPE" + b"\x00" * 32)
        real_dir = self.tmp_path / "real_combo"
        real_dir.mkdir(parents=True)
        real_gguf = _write_minimal_valid_gguf(real_dir / "valid.gguf")

        bad_paths = [
            r"\\evil-smb\share\model.gguf",
            "//evil-smb/share/model.gguf",
            str(real_gguf) + ":ads",
            str(real_gguf) + "\nSYSTEM pwned",
            str(bad_magic),
        ]

        try:
            link_dir = self.tmp_path / "sym_combo"
            link_dir.symlink_to(real_dir, target_is_directory=True)
            bad_paths.append(str(link_dir / "valid.gguf"))
        except OSError:
            pass

        with (
            patch.object(
                bridge_server, "get_pai_config_path", return_value=self.cfg_path
            ),
            patch.object(
                bridge_server.net_guard,
                "guarded_urlopen",
                side_effect=AssertionError("guarded_urlopen must not be called"),
            ) as mock_guarded,
            patch.object(
                bridge_server,
                "is_internet_enabled",
                return_value=False,
            ),
        ):
            # 1. Every hostile path is rejected with HTTP 400 across inspect, link_root (llamacpp), and register (ollama)
            for bp in bad_paths:
                for body in (
                    {"path": bp, "action": "inspect"},
                    {"path": bp, "action": "link_root", "runtime": "llamacpp"},
                    {"path": bp, "action": "register", "runtime": "ollama"},
                ):
                    st, raw = self._req("POST", "/api/models/import_gguf", body=body)
                    self.assertEqual(
                        st, 400, f"Expected 400 for {body!r}, got {st}: {raw!r}"
                    )
                    obj = json.loads(raw.decode("utf-8"))
                    self.assertFalse(obj.get("success", True))
                    self.assertTrue(obj.get("error"))

            # 2. Combined offline air-gap: HF search (T85), HF files (T85), and curated catalog refresh (T86) make zero network calls
            st_s, raw_s = self._req("GET", "/api/models/search?q=qwen")
            self.assertEqual(st_s, 200)
            self.assertTrue(json.loads(raw_s.decode("utf-8")).get("offline"))

            st_f, raw_f = self._req(
                "GET", "/api/models/hf_files?repo_id=bartowski/Qwen2.5-Coder-7B-GGUF"
            )
            self.assertEqual(st_f, 200)
            self.assertTrue(json.loads(raw_f.decode("utf-8")).get("offline"))

            st_r, raw_r = self._req("POST", "/api/models/recommended/refresh", body={})
            self.assertEqual(st_r, 200)
            ref_obj = json.loads(raw_r.decode("utf-8"))
            self.assertTrue(ref_obj.get("success"))
            self.assertEqual(ref_obj.get("sync", {}).get("source"), "offline_cache")
            # A background Ollama health probe may use the shared opener while
            # these HTTP requests run. Offline mode permits that loopback probe;
            # the HF/catalog routes must never request an external URL.
            for call in mock_guarded.call_args_list:
                request = call.args[0]
                self.assertEqual(request.full_url.split("/", 3)[2], "127.0.0.1:11434")
                self.assertTrue(call.kwargs.get("allow_loopback"))

        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), initial_cfg)

    def test_bridge_delegates_hf_helpers_without_duplicate_regexes(self) -> None:
        self.assertFalse(hasattr(bridge_server, "_HF_PARAM_RE"))
        self.assertFalse(hasattr(bridge_server, "_HF_SPLIT_SHARD_RE"))
        self.assertFalse(hasattr(bridge_server, "_extract_param_badge"))

        mock_repos = [
            {
                "id": "org/custom-gguf-repo",
                "author": "org",
                "downloads": 123,
                "likes": 4,
                "tags": ["gguf", "32b"],
                "lastModified": "2026-01-10T00:00:00Z",
            },
        ]
        raw = json.dumps(mock_repos).encode("utf-8")
        captured_headers: dict[str, str] = {}

        def _fake_open(url, headers=None, timeout=15.0):
            if isinstance(headers, dict):
                captured_headers.update(headers)
            return _FakeHTTPResp(raw)

        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(
                bridge_server,
                "get_provider_key",
                return_value="test-bearer-placeholder",
            ),
            patch.object(
                bridge_server.net_guard,
                "validate_url",
                return_value=(None, ["1.2.3.4"]),
            ),
            patch.object(sidecar_installer, "_validated_open", side_effect=_fake_open),
        ):
            st, data = self._req("GET", "/api/models/search?q=custom")
            self.assertEqual(st, 200)
            obj = json.loads(data.decode("utf-8"))
            self.assertTrue(obj["success"])
            self.assertEqual(len(obj["results"]), 1)
            self.assertEqual(obj["results"][0]["param_badge"], "32B")
            self.assertEqual(
                captured_headers.get("Authorization"),
                "Bearer test-bearer-placeholder",
            )


if __name__ == "__main__":
    unittest.main()
