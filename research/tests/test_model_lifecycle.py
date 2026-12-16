"""Unit tests for PAI Studio Model Lifecycle and Uninstall / Purge Engine."""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop.bridge_server import (  # noqa: E402
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    _is_safe_delete_target,
    delete_local_model,
    get_current_model,
    set_current_model,
)


class TestModelLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.models_root = Path(self.temp_dir) / "models"
        self.manifests_dir = (
            self.models_root / "manifests" / "registry.ollama.ai" / "library"
        )
        self.blobs_dir = self.models_root / "blobs"
        self.manifests_dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_delete_empty_name(self):
        ok, msg = delete_local_model("")
        self.assertFalse(ok)
        self.assertIn("empty", msg.lower())

    def test_delete_model_manifest_and_unreferenced_blobs(self):
        # Create testmodel:1b manifest and blobs
        m1_dir = self.manifests_dir / "testmodel"
        m1_dir.mkdir(parents=True, exist_ok=True)
        m1_file = m1_dir / "1b"

        # Two layers: blob_unique and blob_shared
        d_unique = (
            "sha256:1111111111111111111111111111111111111111111111111111111111111111"
        )
        d_shared = (
            "sha256:2222222222222222222222222222222222222222222222222222222222222222"
        )

        m1_file.write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "config": {"digest": "sha256:cfg111"},
                    "layers": [
                        {"digest": d_unique, "size": 1048576},  # 1MB
                        {"digest": d_shared, "size": 2097152},  # 2MB
                    ],
                }
            ),
            encoding="utf-8",
        )

        # Create another model (othermodel:2b) that shares d_shared
        m2_dir = self.manifests_dir / "othermodel"
        m2_dir.mkdir(parents=True, exist_ok=True)
        m2_file = m2_dir / "2b"
        m2_file.write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "layers": [
                        {"digest": d_shared, "size": 2097152},
                    ],
                }
            ),
            encoding="utf-8",
        )

        # Create the blob files on disk
        b_unique = self.blobs_dir / d_unique.replace(":", "-")
        b_shared = self.blobs_dir / d_shared.replace(":", "-")
        b_cfg = self.blobs_dir / "sha256-cfg111"

        b_unique.write_bytes(b"U" * 1048576)
        b_shared.write_bytes(b"S" * 2097152)
        b_cfg.write_bytes(b"C" * 256)

        self.assertTrue(m1_file.is_file())
        self.assertTrue(b_unique.is_file())
        self.assertTrue(b_shared.is_file())

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                ok, msg = delete_local_model("testmodel:1b")

        self.assertTrue(ok)
        self.assertIn("successfully uninstalled", msg)

        # 1. m1_file should be deleted
        self.assertFalse(m1_file.is_file())
        # 2. b_unique and b_cfg should be deleted because no other manifest uses them
        self.assertFalse(b_unique.is_file())
        self.assertFalse(b_cfg.is_file())
        # 3. b_shared should still exist because othermodel:2b still uses it!
        self.assertTrue(b_shared.is_file())

    def test_active_model_fallback(self):
        set_current_model("deleteme:latest")
        self.assertEqual(get_current_model(), "deleteme:latest")

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                with patch(
                    "desktop.bridge_server.get_all_installed_local_models",
                    return_value=([{"name": "fallback:3b"}], True),
                ):
                    ok, msg = delete_local_model("deleteme:latest")

        self.assertTrue(ok)
        self.assertEqual(get_current_model(), "fallback:3b")

    def test_rejects_traversal_backslash_leading_slash_and_control_chars(self):
        canary_dir = Path(self.temp_dir) / "canary_outside"
        canary_dir.mkdir(parents=True, exist_ok=True)
        canary_file = canary_dir / "canary.txt"
        canary_file.write_text("inert-canary-marker\n", encoding="utf-8")

        invalid_names = [
            "",
            "   ",
            "..",
            ".",
            "../canary_outside",
            "foo/../bar",
            "foo/..",
            "..:latest",
            "foo:..",
            "foo\\bar",
            "..\\canary_outside",
            "/etc/passwd",
            "org//model",
            "org/model/",
            "model\x00bad",
            "model\nnewline",
            "model\r\n",
        ]

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server") as mock_ollama:
                for bad in invalid_names:
                    ok, msg = delete_local_model(bad)
                    self.assertFalse(
                        ok, f"Expected rejection for {bad!r}, got ok=True ({msg})"
                    )
                    self.assertTrue(
                        msg, f"Expected non-empty error message for {bad!r}"
                    )
                mock_ollama.assert_not_called()

        self.assertTrue(canary_file.is_file())
        self.assertEqual(
            canary_file.read_text(encoding="utf-8"), "inert-canary-marker\n"
        )

    def test_rejects_symlinked_model_folder_in_active_storage(self):
        canary_dir = Path(self.temp_dir) / "canary_outside"
        canary_dir.mkdir(parents=True, exist_ok=True)
        canary_file = canary_dir / "canary.txt"
        canary_file.write_text("inert-canary-marker\n", encoding="utf-8")

        sym_folder = self.models_root / "symmodel"
        try:
            os.symlink(canary_dir, sym_folder, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Symlink creation unavailable on this platform: {exc}")

        self.assertFalse(_is_safe_delete_target(sym_folder, self.models_root))

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                ok, _msg = delete_local_model("symmodel:latest")

        self.assertTrue(ok)
        self.assertTrue(canary_file.is_file())
        self.assertEqual(
            canary_file.read_text(encoding="utf-8"), "inert-canary-marker\n"
        )
        self.assertTrue(sym_folder.is_symlink())

    def test_rejects_out_of_root_and_symlinked_blobs(self):
        canary_dir = Path(self.temp_dir) / "canary_outside"
        canary_dir.mkdir(parents=True, exist_ok=True)
        canary_file = canary_dir / "canary.txt"
        canary_file.write_text("inert-canary-marker\n", encoding="utf-8")
        sym_target = canary_dir / "sym_target.txt"
        sym_target.write_text("sym-target-marker\n", encoding="utf-8")

        legit_blob = self.blobs_dir / "sha256-legitblob"
        legit_blob.write_bytes(b"L" * 64)

        sym_blob = self.blobs_dir / "sha256-symblob"
        symlink_created = False
        try:
            os.symlink(sym_target, sym_blob)
            symlink_created = True
        except OSError:
            pass

        m_dir = self.manifests_dir / "badblobs"
        m_dir.mkdir(parents=True, exist_ok=True)
        m_file = m_dir / "1b"
        m_file.write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "config": {"digest": "../../canary_outside/canary.txt"},
                    "layers": [
                        {"digest": "..\\..\\canary_outside\\canary.txt", "size": 10},
                        {"digest": "sha256:symblob", "size": 10},
                        {"digest": "sha256:legitblob", "size": 64},
                    ],
                }
            ),
            encoding="utf-8",
        )

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                ok, _msg = delete_local_model("badblobs:1b")

        self.assertTrue(ok)
        self.assertFalse(m_file.is_file())
        self.assertFalse(legit_blob.is_file())
        self.assertTrue(canary_file.is_file())
        self.assertTrue(sym_target.is_file())
        if symlink_created:
            self.assertTrue(sym_blob.is_symlink())

    def test_rejects_out_of_root_and_symlinked_sidecar_manifest_entries(self):
        canary_dir = Path(self.temp_dir) / "canary_outside"
        canary_dir.mkdir(parents=True, exist_ok=True)
        canary_file = canary_dir / "canary.txt"
        canary_file.write_text("inert-canary-marker\n", encoding="utf-8")
        sym_target = canary_dir / "sym_weight.gguf"
        sym_target.write_bytes(b"W" * 32)

        gguf_dir = self.models_root / "pai_gguf"
        gguf_dir.mkdir(parents=True, exist_ok=True)
        legit_weight = gguf_dir / "legit.gguf"
        legit_weight.write_bytes(b"G" * 128)

        sym_weight = gguf_dir / "sym_weight.gguf"
        symlink_created = False
        try:
            os.symlink(sym_target, sym_weight)
            symlink_created = True
        except OSError:
            pass

        man_file = gguf_dir / "ternary-bonsai-test.manifest.json"
        man_file.write_text(
            json.dumps(
                {
                    "files": [
                        "../../canary_outside/canary.txt",
                        "..\\..\\canary_outside\\canary.txt",
                        str(canary_file),
                        "sym_weight.gguf",
                        "legit.gguf",
                    ]
                }
            ),
            encoding="utf-8",
        )

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                with patch("desktop.bridge_server._sidecar_mgr.stop_llama_server"):
                    ok, _msg = delete_local_model("ternary-bonsai-test")

        self.assertTrue(ok)
        self.assertFalse(man_file.is_file())
        self.assertFalse(legit_weight.is_file())
        self.assertTrue(canary_file.is_file())
        self.assertTrue(sym_target.is_file())
        if symlink_created:
            self.assertTrue(sym_weight.is_symlink())

    def test_valid_namespaced_model_and_physical_folder_deletion(self):
        ns_manifest_dir = (
            self.models_root / "manifests" / "registry.ollama.ai" / "org" / "model"
        )
        ns_manifest_dir.mkdir(parents=True, exist_ok=True)
        ns_manifest = ns_manifest_dir / "tag"
        ns_manifest.write_text(
            json.dumps({"schemaVersion": 2, "layers": []}), encoding="utf-8"
        )

        phys_folder = self.models_root / "org_model_tag"
        phys_folder.mkdir(parents=True, exist_ok=True)
        (phys_folder / "model_manifest.json").write_text("{}", encoding="utf-8")

        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                ok, msg = delete_local_model("org/model:tag")

        self.assertTrue(ok, msg)
        self.assertFalse(ns_manifest.is_file())
        self.assertFalse(phys_folder.exists())


class TestModelsDeleteEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.fake_home = Path(self.temp_dir) / "home"
        self.models_root = self.fake_home / ".ollama" / "models"
        self.canary_dir = self.fake_home / ".ollama" / "canary_outside"
        self.models_root.mkdir(parents=True, exist_ok=True)
        self.canary_dir.mkdir(parents=True, exist_ok=True)
        self.canary_file = self.canary_dir / "canary.txt"
        self.canary_file.write_text("inert-canary-marker\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _post_delete(self, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/models/delete",
            data=data,
            headers={
                "Content-Type": "application/json",
                "X-HUGUR-Token": PAI_BRIDGE_TOKEN,
            },
            method="POST",
        )
        return urllib.request.urlopen(req, timeout=5)

    def test_post_delete_parent_traversal_returns_400_and_preserves_canary(self):
        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                for bad_name in (
                    "..",
                    "../canary_outside",
                    "..\\canary_outside",
                    "/etc/passwd",
                    "llama3\n",
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        self._post_delete({"name": bad_name})
                    self.assertEqual(
                        ctx.exception.code, 400, f"Expected HTTP 400 for {bad_name!r}"
                    )
                    body = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertFalse(body.get("success"))
                    self.assertTrue(body.get("error"))

        self.assertTrue(self.canary_file.is_file())
        self.assertEqual(
            self.canary_file.read_text(encoding="utf-8"), "inert-canary-marker\n"
        )

    def test_post_delete_valid_model_returns_200(self):
        phys_folder = self.models_root / "validmodel_1b"
        phys_folder.mkdir(parents=True, exist_ok=True)
        with patch(
            "desktop.bridge_server.get_model_storage_path",
            return_value=str(self.models_root),
        ):
            with patch("desktop.bridge_server.ensure_ollama_server"):
                with self._post_delete({"name": "validmodel:1b"}) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body.get("success"))

        self.assertFalse(phys_folder.exists())
        self.assertTrue(self.canary_file.is_file())


if __name__ == "__main__":
    unittest.main()
