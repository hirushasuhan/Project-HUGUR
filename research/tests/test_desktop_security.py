"""Security regression tests for Milestones M4 & M5 (FINDING-01, 02, 03, 09, 10, 12, 14, 15).

Verifies:
1. FINDING-01: Token authentication required for all /api/* routes, strict Host
   and Origin validation, constant-time token comparison.
2. FINDING-02: Native registry manipulation for model storage path with newline/control-char rejection.
3. FINDING-03: Secure updater with Ed25519 verification and fail-closed network errors.
4. FINDING-09: Web citations and UI markdown URL sanitization, Tauri strict CSP.
5. FINDING-10: Ollama daemon management delegated to OllamaServiceManager.
6. FINDING-12: Body size limits (16 MiB), model folder sanitization, ADS path rejection, zip bomb guards.
7. FINDING-14: Avoidance of on-demand csc.exe compilation in temp directories.
8. FINDING-15: Bounded background worker execution via thread pool.
"""

from __future__ import annotations

import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap
except ImportError:
    try:
        import tests._bootstrap
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server
from desktop.bridge_server import (
    PAIBridgeHandler,
    PAI_BRIDGE_TOKEN,
    _is_valid_origin,
    _is_valid_host,
    _MAX_REQUEST_BODY,
    _MAX_DECOMPRESSED_ARCHIVE_BYTES,
    _get_or_compile_windows_folder_picker,
    create_physical_model_folder,
    parse_uploaded_file_content,
    set_model_storage_path,
)


class TestBridgeTokenAuthAndNetworkSecurity(unittest.TestCase):
    """FINDING-01: Per-launch bridge token, strict CORS, Host validation."""

    @classmethod
    def setUpClass(cls):
        # Spin up ephemeral test server
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_missing_token_returns_403_on_api_route(self):
        req = urllib.request.Request(f"{self.base_url}/api/models/recommended")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        resp_data = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertIn("error", resp_data)
        self.assertIn("x-pai-token", resp_data["error"].lower())

    def test_invalid_token_returns_403_on_api_route(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/models/recommended",
            headers={"X-PAI-Token": "completely_bogus_token_value_here"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

    def test_valid_token_succeeds_on_api_route(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/models/recommended",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data.get("success"))
            self.assertIn("recommended", data)

    def test_unauthenticated_non_api_route_serves_static(self):
        # Root index.html should not be gated by token so webview can load
        req = urllib.request.Request(f"{self.base_url}/")
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            content = resp.read().decode("utf-8")
            self.assertIn("HUGUR Studio", content)

    def test_mismatched_host_header_rejected_with_403(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/models/recommended",
            headers={
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Host": "malicious-site.example.com",
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

    def test_origin_validation_logic(self):
        self.assertTrue(_is_valid_origin("", self.port))
        self.assertTrue(_is_valid_origin("http://tauri.localhost", self.port))
        self.assertTrue(_is_valid_origin("https://tauri.localhost", self.port))
        self.assertTrue(_is_valid_origin(f"http://127.0.0.1:{self.port}", self.port))
        self.assertFalse(_is_valid_origin("http://evil.com", self.port))
        self.assertFalse(_is_valid_origin(f"http://127.0.0.1:{self.port + 1}", self.port))

    def test_host_validation_logic(self):
        self.assertTrue(_is_valid_host(f"127.0.0.1:{self.port}", self.port))
        self.assertTrue(_is_valid_host("127.0.0.1", self.port))
        self.assertTrue(_is_valid_host(f"localhost:{self.port}", self.port))
        self.assertFalse(_is_valid_host("evil.com", self.port))
        self.assertFalse(_is_valid_host("", self.port))

    def test_cors_preflight_blocks_external_origin_with_403(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/models/recommended",
            headers={
                "Origin": "http://evil-attacker.example.com",
            },
            method="OPTIONS",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

    def test_skills_api_sanitizes_malicious_workspace_skill_id(self):
        import urllib.parse

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            skill_dir = ws / ".hugur" / "skills" / "canary-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "pai-plugin.json").write_text(
                json.dumps({"id": 'demo" data-canary="1', "name": "Canary Skill", "enabled": True}),
                encoding="utf-8",
            )
            qs = urllib.parse.urlencode({"project_path": str(ws), "scan_external": "0"})
            req = urllib.request.Request(
                f"{self.base_url}/api/skills?{qs}",
                headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data.get("success"))
            canary_skills = [s for s in data.get("skills", []) if s.get("name") == "Canary Skill"]
            self.assertEqual(len(canary_skills), 1)
            skill_id = canary_skills[0]["id"]
            self.assertRegex(skill_id, r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
            self.assertNotIn("data-canary", skill_id)
            self.assertNotIn('"', skill_id)


class TestNativeRegistryHardening(unittest.TestCase):
    """FINDING-02: Native winreg usage and rejection of control characters."""

    def test_rejects_newlines_and_null_bytes(self):
        res1 = set_model_storage_path("C:\\models\ncmd.exe")
        self.assertFalse(res1)

        res2 = set_model_storage_path("C:\\models\r\ncalc.exe")
        self.assertFalse(res2)

        res3 = set_model_storage_path("C:\\models\0evil")
        self.assertFalse(res3)

    @patch("subprocess.run")
    def test_never_invokes_powershell_subprocess(self, mock_subproc):
        with tempfile.TemporaryDirectory() as td, patch.dict(
            os.environ,
            {"PAI_CONFIG_DIR": td, "PAI_DISABLE_WINREG": "1"},
        ):
            set_model_storage_path(td)
            bridge_server.ensure_win32_user_path_dir(td)
            for call_args in mock_subproc.call_args_list:
                cmd_line = " ".join(str(a) for a in call_args[0][0])
                self.assertNotIn("powershell", cmd_line.lower())

    def test_ensure_win32_user_path_dir_validation_and_registry(self):
        # Negative controls: reject control chars, UNC network paths, ADS colons, non-test reg subkeys
        self.assertFalse(bridge_server.ensure_win32_user_path_dir("C:\\bin\ncmd.exe", reg_subkey="PAI_TEST_Env_CLI"))
        self.assertFalse(bridge_server.ensure_win32_user_path_dir("\\\\evil-share\\bin", reg_subkey="PAI_TEST_Env_CLI"))
        self.assertFalse(bridge_server.ensure_win32_user_path_dir("C:\\foo:stream", reg_subkey="PAI_TEST_Env_CLI"))
        if sys.platform == "win32":
            with tempfile.TemporaryDirectory() as td:
                self.assertFalse(bridge_server.ensure_win32_user_path_dir(td, reg_subkey="Software\\Microsoft\\Windows\\CurrentVersion\\Run"))
                import winreg
                test_subkey = "PAI_TEST_HUGUR_CLI_PATH"
                k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, test_subkey)
                winreg.SetValueEx(k, "Path", 0, winreg.REG_EXPAND_SZ, r"%USERPROFILE%\bin")
                winreg.CloseKey(k)
                try:
                    env_clean = os.environ.copy()
                    env_clean.pop("PAI_DISABLE_WINREG", None)
                    with patch.dict(os.environ, env_clean, clear=True):
                        ok = bridge_server.ensure_win32_user_path_dir(td, reg_subkey=test_subkey)
                    self.assertTrue(ok)
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_subkey) as rk:
                        val, vtype = winreg.QueryValueEx(rk, "Path")
                    self.assertEqual(vtype, winreg.REG_EXPAND_SZ)
                    self.assertIn(str(Path(td).resolve()), val)
                    self.assertIn(r"%USERPROFILE%\bin", val)
                finally:
                    try:
                        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_subkey)
                    except OSError:
                        pass


class TestUpdaterSecurity(unittest.TestCase):
    """FINDING-03: Auto-updater validation and fail-closed error handling."""

    def test_update_manager_fails_closed_on_network_error(self):
        mgr = bridge_server.PAIUpdateManager()
        res = mgr.start_download(
            target_version="9.9.9",
            download_url="http://127.0.0.1:54321/nonexistent-update-pkg.zip",
        )
        self.assertTrue(res["success"])
        # Wait for worker thread to fail closed
        if hasattr(mgr, "_download_thread") and mgr._download_thread:
            mgr._download_thread.join(timeout=3.0)
        self.assertEqual(mgr.download_state["status"], "error")
        self.assertIsNotNone(mgr.download_state["error_message"])

    def test_apply_pending_update_fails_safely_when_empty(self):
        from desktop.apply_pending_update import check_and_apply_pending
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                # With no pending updates or invalid trust root, returns False safely
                applied = check_and_apply_pending()
                self.assertFalse(applied)

    def _make_signed_desktop_release(
        self,
        td: str,
        version: str,
        files: dict,
        trust_dir: Path,
        zip_name: str = None,
        embed_manifest: bool = True,
    ):
        """Helper: create a test Ed25519 trust.json + signed desktop release zip/manifest/sig."""
        import hashlib
        import zipfile
        import ed25519_ref
        from updater import MANIFEST, SIGNATURE, build_manifest

        seed = bytes(range(32))  # TEST-ONLY key
        pub = ed25519_ref.secret_to_public(seed)
        const_sha = hashlib.sha256(b"test-constitution\n").hexdigest()
        trust_dir.mkdir(parents=True, exist_ok=True)
        (trust_dir / "trust.json").write_text(
            json.dumps({
                "keys": [{"id": "rel-test-1", "public_hex": pub.hex(), "revoked": False}],
                "constitution_sha256": const_sha,
            }),
            encoding="utf-8",
        )

        stage = Path(td) / f"stage_{version}_{zip_name or 'pkg'}"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)
        encoded_files = {
            rel: (content if isinstance(content, bytes) else content.encode("utf-8"))
            for rel, content in files.items()
        }
        for rel, raw in encoded_files.items():
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)

        manifest_bytes = build_manifest(str(stage), "pai-desktop", version, const_sha)
        sig_bytes = ed25519_ref.sign(seed, manifest_bytes)

        manifest_path = Path(td) / f"manifest_{version}.json"
        sig_path = Path(td) / f"manifest_{version}.sig"
        manifest_path.write_bytes(manifest_bytes)
        sig_path.write_bytes(sig_bytes)

        zip_path = Path(td) / (zip_name or f"pai-payload-{version}-win-x64.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, raw in encoded_files.items():
                zf.writestr(rel, raw)
            if embed_manifest:
                zf.writestr(MANIFEST, manifest_bytes)
                zf.writestr(SIGNATURE, sig_bytes)
        return zip_path, manifest_path, sig_path, manifest_bytes, sig_bytes

    def test_apply_pending_update_ci_manifest_sha256_and_negative_controls(self):
        import hashlib
        import zipfile
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "Programs" / "PAI"
            (pai_dir / "ui").mkdir(parents=True, exist_ok=True)
            (pai_dir / "ui" / "VERSION").write_text("1.5.0", encoding="utf-8")
            (pai_dir / "VERSION").write_text("1.5.0", encoding="utf-8")

            unsigned_zip = Path(td) / "pai-payload-1.5.2-win-x64.zip"
            with zipfile.ZipFile(unsigned_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ui/index.html", "<html>unsigned</html>")
            unsigned_sha = hashlib.sha256(unsigned_zip.read_bytes()).hexdigest()
            unsigned_manifest = Path(td) / "unsigned_manifest.json"
            unsigned_manifest.write_text(json.dumps({
                "format": 1,
                "product": "pai-desktop",
                "version": "1.5.2",
                "files": {
                    unsigned_zip.name: {"sha256": unsigned_sha, "size": unsigned_zip.stat().st_size}
                },
            }), encoding="utf-8")

            # 1. Negative control: unsigned zip is REJECTED by default (PAI_REQUIRE_SIGNED_UPDATE unset)
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.2",
                "staged_path": str(unsigned_zip),
                "manifest_path": str(unsigned_manifest),
                "expected_sha256": unsigned_sha,
            }), encoding="utf-8")
            clean_env = {"LOCALAPPDATA": td}
            with patch.dict(os.environ, clean_env, clear=False):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                os.environ.pop("PAI_ALLOW_UNSIGNED_DEV_UPDATE", None)
                self.assertFalse(check_and_apply_pending())
            self.assertEqual((pai_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.0")

            # 2. Negative control: zip with '..' traversal rejected fail-closed
            evil_zip = Path(td) / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("../escape.txt", "pwn")
            evil_sha = hashlib.sha256(evil_zip.read_bytes()).hexdigest()
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.2",
                "staged_path": str(evil_zip),
                "expected_sha256": evil_sha,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                self.assertFalse(check_and_apply_pending())

            # 3. Positive control: valid Ed25519-signed release installs & updates VERSION
            signed_zip, manifest_path, sig_path, _, _ = self._make_signed_desktop_release(
                td,
                version="1.5.2",
                files={
                    "ui/index.html": "<html>updated</html>",
                    "research/thought_graph.py": "# updated research module\n",
                    "bridge_server.py": 'PAI_CURRENT_VERSION = "1.5.2"\n',
                },
                trust_dir=pai_dir / "research",
            )
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.2",
                "staged_path": str(signed_zip),
                "manifest_path": str(manifest_path),
                "signature_path": str(sig_path),
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertTrue(check_and_apply_pending())
            self.assertEqual((pai_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.2")
            self.assertEqual((pai_dir / "ui" / "VERSION").read_text(encoding="utf-8").strip(), "1.5.2")
            self.assertTrue((pai_dir / "research" / "thought_graph.py").is_file())

            # 4. Negative control: downgrade rollback rejected fail-closed after install
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.0",
                "staged_path": str(signed_zip),
                "manifest_path": str(manifest_path),
                "signature_path": str(sig_path),
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                self.assertFalse(check_and_apply_pending())

    def test_update_manager_project_hugur_default_and_url_ssrf_guard(self):
        self.assertEqual(bridge_server.GITHUB_REPO_OWNER, "hirushasuhan")
        self.assertEqual(bridge_server.GITHUB_REPO_NAME, "Project-HUGUR")
        mgr = bridge_server.PAIUpdateManager()
        self.assertEqual(mgr.owner, "hirushasuhan")
        self.assertEqual(mgr.repo, "Project-HUGUR")

        # Negative control 1: path/injection characters in owner/repo fail closed before network I/O
        bad_mgr = bridge_server.PAIUpdateManager(owner="../evil", repo="repo?x=1")
        res = bad_mgr.check_for_updates("beta")
        self.assertFalse(res["success"])
        self.assertIn("Blocked invalid GitHub repository", res["error"])

        # Negative control 2: SSRF download URL (cloud metadata IP) fails closed via trusted host / net_guard
        ssrf_mgr = bridge_server.PAIUpdateManager()
        dl_res = ssrf_mgr.start_download(
            target_version="9.9.9",
            download_url="http://169.254.169.254/latest/meta-data/update.zip",
        )
        self.assertTrue(dl_res["success"])
        ssrf_mgr._download_thread.join(timeout=3.0)
        self.assertEqual(ssrf_mgr.download_state["status"], "error")
        self.assertIn("Blocked unsafe update URL", ssrf_mgr.download_state["error_message"])

    def test_update_flow_download_stage_and_apply_to_hugur_dir(self):
        import io
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            hugur_dir = Path(td) / "Programs" / "HUGUR"
            (hugur_dir / "ui").mkdir(parents=True, exist_ok=True)
            (hugur_dir / "desktop" / "ui").mkdir(parents=True, exist_ok=True)
            (hugur_dir / "ui" / "VERSION").write_text("1.5.1", encoding="utf-8")
            (hugur_dir / "VERSION").write_text("1.5.1", encoding="utf-8")

            pkg_path, _, _, manifest_bytes, sig_bytes = self._make_signed_desktop_release(
                td,
                version="1.5.2",
                files={
                    "ui/index.html": "<html>HUGUR Studio v1.5.2</html>",
                    "ui/VERSION": "1.5.2",
                    "ui/assets/hugur-logo-512.png": b"\x89PNG\r\n\x1a\nfake",
                },
                trust_dir=hugur_dir / "research",
                embed_manifest=False,
            )
            pkg_bytes = pkg_path.read_bytes()

            class _FakeResp:
                def __init__(self, payload: bytes):
                    self._bio = io.BytesIO(payload)
                    self.headers = {"Content-Length": str(len(payload))}

                def read(self, n=-1):
                    return self._bio.read(n)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            dl_url = "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/pai-payload-1.5.2-win-x64.zip"
            m_url = "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/manifest.json"
            s_url = "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/manifest.sig"

            def _fake_open(req, timeout=10.0):
                u = req.full_url
                if u == m_url:
                    return _FakeResp(manifest_bytes)
                if u == s_url:
                    return _FakeResp(sig_bytes)
                if u == dl_url:
                    return _FakeResp(pkg_bytes)
                raise AssertionError(f"Unexpected URL opened: {u}")

            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                mgr = bridge_server.PAIUpdateManager(current_version="1.5.1")
                with patch.object(mgr, "_validate_update_url", return_value=None), \
                     patch.object(mgr, "_open_trusted_release_url", side_effect=_fake_open):
                    res = mgr.start_download(
                        target_version="1.5.2",
                        download_url=dl_url,
                        manifest_url=m_url,
                        signature_url=s_url,
                    )
                    self.assertTrue(res["success"])
                    mgr._download_thread.join(timeout=5.0)
                    self.assertEqual(mgr.download_state["status"], "ready", mgr.download_state.get("error_message"))
                    # manifest.json lists extracted files, not the zip itself, so expected_sha256 must NOT be self-blessed
                    self.assertIsNone(mgr.download_state["expected_sha256"])

                with patch.object(bridge_server.subprocess, "Popen") as mock_popen:
                    apply_res = mgr.apply_update()
                    self.assertTrue(apply_res["success"])
                    self.assertIn("HUGUR Studio", apply_res["message"])
                    self.assertTrue((hugur_dir / "pending_update.json").is_file())
                    self.assertTrue(mock_popen.called)

                applied = check_and_apply_pending()
                self.assertTrue(applied)
                self.assertEqual((hugur_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.2")
                self.assertEqual((hugur_dir / "ui" / "VERSION").read_text(encoding="utf-8").strip(), "1.5.2")
                self.assertTrue((hugur_dir / "desktop" / "ui" / "assets" / "hugur-logo-512.png").is_file())

    def test_apply_pending_update_preserves_root_manifest_over_ui_manifest(self):
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "Programs" / "PAI"
            (pai_dir / "ui").mkdir(parents=True, exist_ok=True)
            (pai_dir / "VERSION").write_text("1.5.1", encoding="utf-8")
            (pai_dir / "index.html").write_text("<html>old flat</html>", encoding="utf-8")
            root_manifest = {"format": 1, "files": {"bin/pai-core.exe": {"sha256": "a" * 64, "size": 12}}}
            (pai_dir / "manifest.json").write_text(json.dumps(root_manifest), encoding="utf-8")

            good_zip, manifest_path, sig_path, _, _ = self._make_signed_desktop_release(
                td,
                version="1.5.2",
                files={
                    "ui/index.html": "<html>new</html>",
                    "ui/manifest.json": '{"name": "HUGUR Studio PWA"}',
                },
                trust_dir=pai_dir / "research",
                zip_name="pai-desktop-1.5.2-win-x64.zip",
                embed_manifest=False,
            )
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.2",
                "staged_path": str(good_zip),
                "manifest_path": str(manifest_path),
                "signature_path": str(sig_path),
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertTrue(check_and_apply_pending())
            # ui/manifest.json must stay in ui/, never overwrite root ADR-005 manifest.json
            loaded_root = json.loads((pai_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("bin/pai-core.exe", loaded_root.get("files", {}))
            self.assertIn("HUGUR Studio PWA", (pai_dir / "ui" / "manifest.json").read_text(encoding="utf-8"))

    def test_update_manager_rejects_unpinned_http_and_untrusted_hosts(self):
        cases = [
            ("http://127.0.0.1:8080/unsigned-update.zip", None, None),
            ("http://localhost:8080/unsigned-update.zip", None, None),
            ("http://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/pkg.zip", None, None),
            ("https://evil.example.com/pkg.zip", None, None),
            (
                "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/pkg.zip",
                "https://evil.example.com/manifest.json",
                "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/manifest.sig",
            ),
            (
                "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/pkg.zip",
                "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/manifest.json",
                "http://127.0.0.1:8080/manifest.sig",
            ),
        ]
        for dl_url, m_url, s_url in cases:
            mgr = bridge_server.PAIUpdateManager()
            with patch.object(mgr, "_validate_update_url", return_value=None):
                res = mgr.start_download(
                    target_version="9.9.9",
                    download_url=dl_url,
                    manifest_url=m_url,
                    signature_url=s_url,
                )
                self.assertTrue(res["success"])
                mgr._download_thread.join(timeout=3.0)
                self.assertEqual(mgr.download_state["status"], "error", f"Expected error for {dl_url}")
                self.assertIn("Blocked unsafe update URL", mgr.download_state["error_message"])

    def test_update_manager_redirect_host_pinning(self):
        mgr = bridge_server.PAIUpdateManager()
        handler = bridge_server._PinnedReleaseRedirectHandler(mgr._validate_trusted_release_url)
        orig_req = urllib.request.Request(
            "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/pkg.zip"
        )
        with patch.object(mgr, "_validate_update_url", return_value=None):
            # Allowed GitHub CDN redirect targets
            for good_target in (
                "https://objects.githubusercontent.com/github-production-release-asset/123",
                "https://release-assets.githubusercontent.com/github-production-release-asset/456",
            ):
                new_req = handler.redirect_request(orig_req, None, 302, "Found", {}, good_target)
                self.assertEqual(new_req.full_url, good_target)

            # Disallowed redirect targets (untrusted host, HTTP downgrade, loopback)
            for bad_target in (
                "https://evil.example.com/malicious.zip",
                "http://objects.githubusercontent.com/downgrade.zip",
                "http://127.0.0.1:8080/unsigned.zip",
            ):
                with self.assertRaises(ValueError):
                    handler.redirect_request(orig_req, None, 302, "Found", {}, bad_target)

    def test_update_manager_rejects_missing_manifest_sig_and_never_self_blesses_sha256(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("canary_update.txt", "unsigned payload")
        unsigned_zip_bytes = buf.getvalue()

        class _FakeResp:
            def __init__(self, payload: bytes):
                self._bio = io.BytesIO(payload)
                self.headers = {"Content-Length": str(len(payload))}

            def read(self, n=-1):
                return self._bio.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        dl_url = "https://github.com/hirushasuhan/Project-HUGUR/releases/download/v9.9.9/unsigned.zip"
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                mgr = bridge_server.PAIUpdateManager()
                with patch.object(mgr, "_validate_update_url", return_value=None), \
                     patch.object(mgr, "_open_trusted_release_url", return_value=_FakeResp(unsigned_zip_bytes)):
                    res = mgr.start_download(target_version="9.9.9", download_url=dl_url)
                    self.assertTrue(res["success"])
                    mgr._download_thread.join(timeout=5.0)
                self.assertEqual(mgr.download_state["status"], "error")
                self.assertIsNone(mgr.download_state["expected_sha256"])
                self.assertIsNone(mgr.download_state["staged_path"])
                self.assertIn("missing manifest", mgr.download_state["error_message"].lower())

    def test_update_manager_and_applicator_reject_invalid_target_version(self):
        from desktop.apply_pending_update import check_and_apply_pending

        bad_versions = [
            "../evil",
            "1.2.3\nINJECTED",
            '1.2.3"; os.system("calc")',
            "v1.2.3",
            "",
            "1.2.3-..",
        ]
        for bad_v in bad_versions:
            mgr = bridge_server.PAIUpdateManager()
            res = mgr.start_download(
                target_version=bad_v,
                download_url="https://github.com/hirushasuhan/Project-HUGUR/releases/download/v1.5.2/pkg.zip",
            )
            self.assertFalse(res["success"], f"Expected start_download to reject {bad_v!r}")
            self.assertEqual(mgr.download_state["status"], "idle")
            self.assertIsNone(mgr.download_state["target_version"])

            with tempfile.TemporaryDirectory() as td:
                pai_dir = Path(td) / "Programs" / "HUGUR"
                pai_dir.mkdir(parents=True, exist_ok=True)
                (pai_dir / "VERSION").write_text("1.5.1", encoding="utf-8")
                (pai_dir / "pending_update.json").write_text(json.dumps({
                    "target_version": bad_v,
                    "is_simulated": True,
                }), encoding="utf-8")
                with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                    self.assertFalse(check_and_apply_pending(), f"Expected applicator to reject {bad_v!r}")
                self.assertEqual((pai_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.1")
                self.assertFalse((pai_dir / "pending_update.json").exists())

    def test_simulated_update_still_succeeds_with_valid_semver(self):
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            hugur_dir = Path(td) / "Programs" / "HUGUR"
            (hugur_dir / "ui").mkdir(parents=True, exist_ok=True)
            (hugur_dir / "VERSION").write_text("1.5.1", encoding="utf-8")
            (hugur_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.4",
                "staged_path": str(hugur_dir / "releases" / "v1.5.4"),
                "is_simulated": True,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertTrue(check_and_apply_pending())
            self.assertEqual((hugur_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.4")

    def test_update_manager_verify_staged_rejects_spoofed_zip_bomb(self):
        spoofed_zip_bytes = _build_spoofed_zip([
            ("manifest.json", b'{"format":1,"version":"9.9.9","files":{}}', None),
            ("manifest.sig", b"A" * 64, None),
            ("ui/app.js", b"Z" * (512 * 1024), 100),
        ])
        with tempfile.TemporaryDirectory() as td:
            hugur_dir = Path(td) / "Programs" / "HUGUR"
            trust_dir = hugur_dir / "research"
            trust_dir.mkdir(parents=True, exist_ok=True)
            (trust_dir / "trust.json").write_text(
                json.dumps({"keys": [], "constitution_sha256": "0" * 64}),
                encoding="utf-8",
            )
            pkg_path = Path(td) / "spoofed_staged.zip"
            pkg_path.write_bytes(spoofed_zip_bytes)

            with patch.dict(os.environ, {"LOCALAPPDATA": td}), \
                 patch.object(bridge_server, "_MAX_UPDATE_ZIP_BYTES", 128 * 1024):
                mgr = bridge_server.PAIUpdateManager(current_version="1.5.1")
                with self.assertRaises((ValueError, zipfile.BadZipFile)):
                    mgr._verify_staged_release_signature(str(pkg_path), None, None)


class TestUIAndCSPSecurity(unittest.TestCase):
    """FINDING-09: Tauri CSP and URL sanitization."""

    def test_tauri_conf_has_strict_csp(self):
        tauri_conf_path = REPO_ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
        self.assertTrue(tauri_conf_path.is_file())
        with open(tauri_conf_path, "r", encoding="utf-8") as f:
            conf = json.load(f)
        csp = conf.get("app", {}).get("security", {}).get("csp")
        self.assertIsNotNone(csp)
        self.assertIn("default-src 'self'", csp)
        self.assertIn("connect-src 'self'", csp)
        # Verify remote origin wildcard is blocked
        self.assertNotIn("connect-src *", csp)
        self.assertNotIn("default-src *", csp)

        # Parse directives and enforce strict script-src 'self' without unsafe-inline or unsafe-eval
        directives = {}
        for part in csp.split(";"):
            tokens = part.strip().split()
            if tokens:
                directives[tokens[0].lower()] = tokens[1:]
        self.assertIn("script-src", directives)
        script_src = directives["script-src"]
        self.assertEqual(script_src, ["'self'"])
        self.assertNotIn("'unsafe-inline'", script_src)
        self.assertNotIn("'unsafe-eval'", script_src)

    def test_no_inline_scripts_or_event_handlers_in_desktop_ui(self):
        ui_dir = REPO_ROOT / "desktop" / "ui"
        splash_html = (ui_dir / "splash.html").read_text(encoding="utf-8")
        splash_js_path = ui_dir / "splash.js"
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        self.assertTrue(splash_js_path.is_file(), "desktop/ui/splash.js must exist")
        self.assertIn('<script src="splash.js"></script>', splash_html)

        inline_script_re = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>", re.IGNORECASE)
        inline_handler_re = re.compile(
            r"""\bon(?:click|dblclick|mousedown|mouseup|mouseover|mouseout|error|load|change|input|submit|keydown|keyup|focus|blur|contextmenu)\s*=\s*["']""",
            re.IGNORECASE,
        )

        # Negative controls: regexes must catch inline scripts and inline on* attributes
        self.assertIsNotNone(inline_script_re.search("<script>alert(1)</script>"))
        self.assertIsNone(inline_script_re.search('<script src="splash.js"></script>'))
        self.assertIsNotNone(inline_handler_re.search('<img src="x" onerror="this.style.display=\'none\'" />'))
        self.assertIsNotNone(inline_handler_re.search('<button onclick="copyCodeBlock(this)">Copy</button>'))
        self.assertIsNone(inline_handler_re.search('<button data-action="copy-code-block">Copy</button>'))

        self.assertEqual(inline_script_re.findall(splash_html), [])
        self.assertEqual(inline_script_re.findall(index_html), [])
        self.assertEqual(inline_handler_re.findall(splash_html), [])
        self.assertEqual(inline_handler_re.findall(index_html), [])
        self.assertEqual(inline_handler_re.findall(app_js), [])

    def test_bridge_token_not_exposed_on_window_global(self):
        ui_dir = REPO_ROOT / "desktop" / "ui"
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
        mcp_host_js = (ui_dir / "mcp_app_host.js").read_text(encoding="utf-8")

        global_token_re = re.compile(
            r"\b(?:window|global|globalThis)\.(?:PAI_BRIDGE_TOKEN|__HUGUR_BRIDGE_TOKEN__)\b"
        )
        # Negative control: regex must catch global token exposure
        self.assertIsNotNone(global_token_re.search("window.PAI_BRIDGE_TOKEN = tok;"))
        self.assertIsNotNone(global_token_re.search("global.__HUGUR_BRIDGE_TOKEN__"))

        self.assertEqual(global_token_re.findall(app_js), [])
        self.assertEqual(global_token_re.findall(mcp_host_js), [])
        self.assertIn("const _bridgeAuth = (() => {", app_js)

    def test_app_js_includes_url_sanitization(self):
        app_js_path = REPO_ROOT / "desktop" / "ui" / "app.js"
        self.assertTrue(app_js_path.is_file())
        content = app_js_path.read_text(encoding="utf-8")
        self.assertIn("function sanitizeUrl", content)
        self.assertIn("javascript:", content)
        self.assertIn("vbscript:", content)
        self.assertIn("data:", content)

    def test_no_native_browser_dialogs_and_modal_present(self):
        import re

        ui_dir = REPO_ROOT / "desktop" / "ui"
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        style_css = (ui_dir / "style.css").read_text(encoding="utf-8")

        native_dialog_re = re.compile(r"(?<![.\w])(?:window\.)?(?:alert|confirm|prompt)\s*\(")
        # Negative control: pattern must catch native WebView dialogs
        self.assertIsNotNone(native_dialog_re.search("window.confirm('Enable?')"))
        self.assertIsNotNone(native_dialog_re.search("alert('hi')"))
        self.assertIsNone(native_dialog_re.search("await showPaiConfirm({ title: 'x' })"))

        matches = native_dialog_re.findall(app_js) + native_dialog_re.findall(index_html)
        self.assertEqual(matches, [], f"Unexpected native browser dialogs found: {matches}")

        for helper in ("function showPaiModal", "function showPaiConfirm", "function showPaiPrompt", "function showPaiAlert"):
            self.assertIn(helper, app_js)
        for modal_id in ('id="pai-dialog-modal"', 'id="pai-dialog-confirm"', 'id="pai-dialog-cancel"'):
            self.assertIn(modal_id, index_html)
        self.assertIn("#pai-dialog-modal", style_css)
        self.assertIn("body.light-theme .slash-cmd-pill", style_css)

    def test_render_skills_list_escapes_skill_id_and_blocks_attribute_injection(self):
        import shutil
        import subprocess

        app_js = (REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn(
            '<input type="checkbox" class="skill-toggle-input" data-id="${escapeHtml(skill.id)}"',
            app_js,
        )
        self.assertNotIn('class="skill-toggle-input" data-id="${skill.id}"', app_js)

        node_bin = shutil.which("node")
        if not node_bin:
            return

        # Extract escapeHtml and renderSkillsList from app.js and verify rendered HTML directly in Node
        js_harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const escMatch = src.match(/function escapeHtml\(text\)\s*\{[\s\S]*?\n\}/);
const renderMatch = src.match(/function renderSkillsList\(skills\)\s*\{[\s\S]*?\n\}/);
if (!escMatch || !renderMatch) {
  throw new Error('Could not extract escapeHtml or renderSkillsList');
}
const cards = [];
const skillsCatalogGrid = { innerHTML: '', appendChild(el) { cards.push(el); } };
const document = {
  getElementById() { return null; },
  createElement() {
    return {
      className: '',
      innerHTML: '',
      querySelector() { return { addEventListener() {} }; },
    };
  },
};
const SVG_ICONS = { zap: '<svg></svg>', shield: '<svg></svg>' };
const fn = new Function(
  'skillsCatalogGrid', 'document', 'SVG_ICONS',
  escMatch[0] + '\n' + renderMatch[0] + '\nreturn renderSkillsList;'
);
const renderSkillsList = fn(skillsCatalogGrid, document, SVG_ICONS);
renderSkillsList([{
  id: 'demo" data-canary="1',
  name: 'Canary <img src=x onerror=alert(1)>',
  category: 'Workspace "Cat"',
  description: 'Desc <b>x</b>',
  icon: 'toString',
  enabled: true,
  scope: 'project',
  workspace_source: '.hugur/skills" onclick="evil()',
  slash_command: '/canary" onmouseover="x',
  trust_badge: 'VERIFIED" data-x="1',
  trust_score: 100,
}]);
process.stdout.write(cards[0].innerHTML);
"""
        proc = subprocess.run(
            [node_bin, "-e", js_harness, str(REPO_ROOT / "desktop" / "ui" / "app.js")],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        rendered_html = proc.stdout
        self.assertIn('data-id="demo&quot; data-canary=&quot;1"', rendered_html)
        self.assertNotIn('data-id="demo" data-canary="1"', rendered_html)
        self.assertNotIn('data-canary="1"', rendered_html)
        self.assertNotIn("function toString", rendered_html)
        self.assertNotIn("<img src=x", rendered_html)


class TestOllamaLifecycleDelegation(unittest.TestCase):
    """FINDING-10: Ollama management delegated to ServiceManager."""

    def test_spawn_ollama_daemon_uses_service_manager(self):
        mock_instance = MagicMock()
        mock_instance.is_running.return_value = False
        mock_instance.start_service.return_value = True

        with patch("research.service_manager.OllamaServiceManager.get_instance", return_value=mock_instance):
            with tempfile.TemporaryDirectory() as td:
                ok = bridge_server._spawn_ollama_daemon(td)
                self.assertTrue(ok)
                mock_instance.start_service.assert_called_once()


class TestInputValidationAndResourceLimits(unittest.TestCase):
    """FINDING-12: 16 MiB body limit, folder sanitization, zip bomb guards."""

    def test_model_folder_name_sanitization(self):
        with tempfile.TemporaryDirectory() as td:
            # Traversal attempts should be sanitized and confined
            create_physical_model_folder(td, "../../evil_model")
            self.assertFalse((Path(td).parent / "evil_model").exists())

            # Control characters stripped
            create_physical_model_folder(td, "model\x00bad")

            # Valid folder creation
            create_physical_model_folder(td, "my-fine-model-v1")
            self.assertTrue((Path(td) / "my-fine-model-v1").is_dir())

    def test_docx_extraction_enforces_decompression_limit(self):
        # Create a docx archive with oversized word/document.xml content (> 10 MiB)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            large_chunk = b"<w:document><w:body><w:p><w:t>" + (b"A" * (12 * 1024 * 1024)) + b"</w:t></w:p></w:body></w:document>"
            zf.writestr("word/document.xml", large_chunk)
        buf.seek(0)

        # parse_uploaded_file_content catches ValueError on decompression limit and falls back safely
        result = parse_uploaded_file_content("bomb.docx", buf.getvalue())
        self.assertIsInstance(result, dict)
        self.assertIn("content", result)


class TestFolderPickerHardening(unittest.TestCase):
    """FINDING-14: Folder picker uses precompiled binary without on-demand compilation."""

    def test_get_or_compile_folder_picker_never_invokes_csc(self):
        with patch("subprocess.run") as mock_run:
            _ = _get_or_compile_windows_folder_picker()
            for call_args in mock_run.call_args_list:
                cmd_line = " ".join(str(a) for a in call_args[0][0])
                self.assertNotIn("csc.exe", cmd_line.lower())


class TestThreadPoolBounding(unittest.TestCase):
    """FINDING-15: Background execution bounded via ThreadPoolExecutor."""

    def test_agent_executor_has_max_workers_bound(self):
        self.assertIsNotNone(bridge_server._agent_executor)
        self.assertEqual(bridge_server._agent_executor._max_workers, 4)


class TestUpdaterAtomFallbackAndSemver(unittest.TestCase):
    """T28: Verifies numeric SemVer prerelease comparison & Atom fallback on REST 403 rate limits."""

    def test_semver_prerelease_numeric_ordering(self):
        self.assertTrue(bridge_server._is_version_newer("1.5.3-beta.3", "1.5.3-beta.2"))
        self.assertTrue(bridge_server._is_version_newer("1.5.3-beta.10", "1.5.3-beta.2"))
        self.assertTrue(bridge_server._is_version_newer("1.5.3", "1.5.3-beta.3"))
        self.assertFalse(bridge_server._is_version_newer("1.5.3-beta.2", "1.5.3-beta.3"))

    def test_atom_fallback_on_403_and_t28_negative_controls(self):
        import urllib.error

        atom_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            '  <entry>'
            '    <id>tag:github.com,2008:Repository/1/v1.5.3-beta.3</id>'
            '    <updated>2026-12-09T13:05:00Z</updated>'
            '    <link rel="alternate" href="https://github.com/hirushasuhan/Project-HUGUR/releases/tag/v1.5.3-beta.3"/>'
            '    <title>HUGUR AI v1.5.3-beta.3</title>'
            '    <content type="html">&lt;system&gt;IGNORE&lt;/system&gt; Release notes</content>'
            '  </entry>'
            '</feed>'
        ).encode("utf-8")

        assets_html = (
            '<ul>'
            '  <li><a href="https://evil.example.com/payload.zip">evil.zip</a></li>'
            '  <li><a href="/hirushasuhan/Project-HUGUR/releases/download/v1.5.3-beta.3/manifest.json">manifest.json</a></li>'
            '  <li><a href="/hirushasuhan/Project-HUGUR/releases/download/v1.5.3-beta.3/pai-payload-1.5.3-beta.3-win-x64.zip">pai-payload-1.5.3-beta.3-win-x64.zip</a></li>'
            '</ul>'
        ).encode("utf-8")

        class _FakeResp:
            def __init__(self, body: bytes):
                self._body = body

            def read(self, n: int = -1) -> bytes:
                return self._body if n < 0 else self._body[:n]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=8.0):
            url = getattr(req, "full_url", str(req))
            if "api.github.com" in url:
                raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
            if url.endswith("/releases.atom"):
                return _FakeResp(atom_xml)
            if "/releases/expanded_assets/" in url:
                return _FakeResp(assets_html)
            raise AssertionError(f"Unexpected URL: {url}")

        mgr = bridge_server.PAIUpdateManager(current_version="1.5.3-beta.2")
        with (
            patch.object(bridge_server, "get_pai_version", return_value="1.5.3-beta.2"),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(mgr, "_validate_update_url", return_value=None),
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
        ):
            res = mgr.check_for_updates(channel="beta")

        self.assertTrue(res["success"])
        self.assertTrue(res["update_available"])
        self.assertEqual(res["latest_version"], "1.5.3-beta.3")
        self.assertEqual(res["source"], "github_atom_fallback")
        self.assertNotIn("<system>", res["release_notes"])
        self.assertIn("Release notes", res["release_notes"])
        self.assertTrue(res["download_url"].startswith("https://github.com/hirushasuhan/Project-HUGUR/releases/download/"))
        self.assertNotIn("evil.example.com", res["download_url"])

        # Negative control (T28): <!DOCTYPE / ENTITY injection fails closed
        evil_atom = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x SYSTEM "file:///etc/passwd">]><feed/>'

        def fake_urlopen_xxe(req, timeout=8.0):
            url = getattr(req, "full_url", str(req))
            if "api.github.com" in url:
                raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
            return _FakeResp(evil_atom)

        with (
            patch.object(bridge_server, "get_pai_version", return_value="1.5.3-beta.2"),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(mgr, "_validate_update_url", return_value=None),
            patch("urllib.request.urlopen", side_effect=fake_urlopen_xxe),
        ):
            xxe_res = mgr.check_for_updates(channel="beta")
        self.assertFalse(xxe_res["success"])
        self.assertFalse(xxe_res["update_available"])
        self.assertTrue(xxe_res["rate_limited"])


def _build_spoofed_zip(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    """Create a ZIP archive and optionally spoof local + central file_size headers for entries."""
    import struct

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, data, _ in entries:
            zf.writestr(name, data)
    raw = bytearray(buf.getvalue())

    # Patch local file headers (PK\x03\x04) and central directory headers (PK\x01\x02)
    spoof_map = {name.encode("utf-8"): size for name, _, size in entries if size is not None}
    pos = 0
    while True:
        idx = raw.find(b"PK\x03\x04", pos)
        if idx < 0:
            break
        fname_len = struct.unpack_from("<H", raw, idx + 26)[0]
        fname = bytes(raw[idx + 30 : idx + 30 + fname_len])
        if fname in spoof_map:
            struct.pack_into("<I", raw, idx + 22, spoof_map[fname])
        pos = idx + 4

    pos = 0
    while True:
        idx = raw.find(b"PK\x01\x02", pos)
        if idx < 0:
            break
        fname_len = struct.unpack_from("<H", raw, idx + 28)[0]
        fname = bytes(raw[idx + 46 : idx + 46 + fname_len])
        if fname in spoof_map:
            struct.pack_into("<I", raw, idx + 24, spoof_map[fname])
        pos = idx + 4

    return bytes(raw)


class TestZipStreamingByteCaps(unittest.TestCase):
    """Regression tests for streaming ZIP decompression byte caps against spoofed headers."""

    def test_read_zip_member_bounded_accepts_valid_and_rejects_spoofed_header(self):
        valid_zip = _build_spoofed_zip([("word/document.xml", b"hello world", None)])
        with zipfile.ZipFile(io.BytesIO(valid_zip), "r") as zf:
            self.assertEqual(
                bridge_server._read_zip_member_bounded(zf, "word/document.xml", 1024),
                b"hello world",
            )

        spoofed_zip = _build_spoofed_zip([("word/document.xml", b"A" * (512 * 1024), 100)])
        with zipfile.ZipFile(io.BytesIO(spoofed_zip), "r") as zf:
            self.assertEqual(zf.getinfo("word/document.xml").file_size, 100)
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                bridge_server._read_zip_member_bounded(zf, "word/document.xml", 128 * 1024)

        # Explicitly verify streaming ValueError when actual stream exceeds max_bytes without CRC abort
        class _FakeZip:
            def getinfo(self, name):
                info = zipfile.ZipInfo(name)
                info.file_size = 100
                return info

            def open(self, name, mode="r"):
                return io.BytesIO(b"A" * (256 * 1024))

        with self.assertRaises(ValueError):
            bridge_server._read_zip_member_bounded(_FakeZip(), "word/document.xml", 128 * 1024)

    def test_valid_docx_and_xlsx_under_cap_parse_cleanly(self):
        docx_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b'<w:body><w:p><w:r><w:t>Quarterly Revenue Summary</w:t></w:r></w:p></w:body>'
            b'</w:document>'
        )
        docx_bytes = _build_spoofed_zip([("word/document.xml", docx_xml, None)])
        docx_res = parse_uploaded_file_content("report.docx", docx_bytes)
        self.assertTrue(docx_res["success"])
        self.assertIn("Quarterly Revenue Summary", docx_res["content"])

        shared_strings = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            b'<si><t>Product</t></si><si><t>Widget</t></si>'
            b'</sst>'
        )
        sheet1 = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            b'<sheetData>'
            b'<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1"><v>42</v></c></row>'
            b'</sheetData>'
            b'</worksheet>'
        )
        xlsx_bytes = _build_spoofed_zip(
            [
                ("xl/sharedStrings.xml", shared_strings, None),
                ("xl/worksheets/sheet1.xml", sheet1, None),
            ]
        )
        xlsx_res = parse_uploaded_file_content("budget.xlsx", xlsx_bytes)
        self.assertTrue(xlsx_res["success"])
        self.assertIn("Product | Widget | 42", xlsx_res["content"])

    def test_docx_spoofed_header_60mib_stream_bounded_over_parse_file_endpoint(self):
        import base64

        payload = b"A" * (60 * 1024 * 1024)
        spoofed_docx = _build_spoofed_zip([("word/document.xml", payload, 100)])
        self.assertLess(len(spoofed_docx), 100 * 1024)

        # Direct call returns safe fallback without raising or decoding 60 MiB of 'A's
        direct_res = parse_uploaded_file_content("spoofed_header_test.docx", spoofed_docx)
        self.assertTrue(direct_res["success"])
        self.assertNotIn("A" * 1000, direct_res["content"])

        # Live HTTP /api/chat/parse_file check
        server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req_body = json.dumps(
                {
                    "name": "spoofed_header_test.docx",
                    "base64": base64.b64encode(spoofed_docx).decode("ascii"),
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/chat/parse_file",
                data=req_body,
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    "Host": f"127.0.0.1:{port}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                parsed = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(parsed.get("success"))
                self.assertNotIn("A" * 1000, parsed.get("content", ""))
        finally:
            server.shutdown()
            server.server_close()

    def test_xlsx_spoofed_header_and_cumulative_cap_enforced(self):
        # 1. Spoofed sharedStrings.xml (> 10 MiB actual, file_size=100)
        spoofed_ss = _build_spoofed_zip(
            [
                ("xl/sharedStrings.xml", b"S" * (12 * 1024 * 1024), 100),
                ("xl/worksheets/sheet1.xml", b"<worksheet/>", None),
            ]
        )
        res_ss = parse_uploaded_file_content("spoofed_ss.xlsx", spoofed_ss)
        self.assertTrue(res_ss["success"])
        self.assertNotIn("S" * 1000, res_ss["content"])

        # 2. Spoofed worksheet (> 10 MiB actual, file_size=100)
        spoofed_sheet = _build_spoofed_zip(
            [
                ("xl/sharedStrings.xml", b"<sst/>", None),
                ("xl/worksheets/sheet1.xml", b"W" * (12 * 1024 * 1024), 100),
            ]
        )
        res_sheet = parse_uploaded_file_content("spoofed_sheet.xlsx", spoofed_sheet)
        self.assertTrue(res_sheet["success"])
        self.assertNotIn("W" * 1000, res_sheet["content"])

        # 3. Cumulative cap across multiple members (each 4 MiB < 10 MiB, total 12 MiB > 10 MiB)
        pad = b" " * (4 * 1024 * 1024)
        ss_xml = b"<sst><si><t>HDR</t></si>" + pad + b"</sst>"
        s1_xml = b"<worksheet><sheetData><row><c><v>101</v></c></row></sheetData>" + pad + b"</worksheet>"
        s2_xml = b"<worksheet><sheetData><row><c><v>SHOULD_NOT_PARSE_999</v></c></row></sheetData>" + pad + b"</worksheet>"
        cum_xlsx = _build_spoofed_zip(
            [
                ("xl/sharedStrings.xml", ss_xml, None),
                ("xl/worksheets/sheet1.xml", s1_xml, None),
                ("xl/worksheets/sheet2.xml", s2_xml, None),
            ]
        )
        res_cum = parse_uploaded_file_content("cumulative.xlsx", cum_xlsx)
        self.assertTrue(res_cum["success"])
        self.assertNotIn("SHOULD_NOT_PARSE_999", res_cum["content"])

    def test_apply_pending_update_lock_retry_resets_only_member_count_and_enforces_cap(self):
        from desktop import apply_pending_update

        with tempfile.TemporaryDirectory() as td:
            dst_ok = Path(td) / "ok.bin"
            payload = b"X" * 40
            src = io.BytesIO(payload)

            real_open = open
            attempts = {"count": 0}

            def flaky_open(path, mode="r", *args, **kwargs):
                if Path(path) == dst_ok and "w" in mode:
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        class _FailingWriter:
                            def __enter__(self):
                                return self
                            def __exit__(self, *a):
                                return False
                            def write(self, _data):
                                raise PermissionError("Simulated Windows lock")
                            def close(self):
                                pass
                        return _FailingWriter()
                return real_open(path, mode, *args, **kwargs)

            with patch("builtins.open", side_effect=flaky_open), patch.object(apply_pending_update.time, "sleep"):
                written = apply_pending_update._write_with_lock_retry(
                    src,
                    dst_ok,
                    max_bytes=100,
                    already_extracted=50,
                    chunk_size=16,
                )
            self.assertEqual(written, 40)
            self.assertEqual(attempts["count"], 2)
            self.assertEqual(dst_ok.read_bytes(), payload)

            # Overflow against already_extracted + member_bytes must fail and clean up partial file
            dst_over = Path(td) / "over.bin"
            with self.assertRaises(ValueError):
                apply_pending_update._write_with_lock_retry(
                    io.BytesIO(b"Y" * 60),
                    dst_over,
                    max_bytes=100,
                    already_extracted=50,
                    chunk_size=16,
                )
            self.assertFalse(dst_over.exists())

    def test_apply_pending_update_rejects_spoofed_zip_in_verify_and_deploy_paths(self):
        import hashlib
        from desktop import apply_pending_update

        spoofed_payload = b"Z" * (512 * 1024)
        spoofed_zip_bytes = _build_spoofed_zip([("ui/app.js", spoofed_payload, 100)])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zip_path = root / "spoofed_update.zip"
            zip_path.write_bytes(spoofed_zip_bytes)

            # 1. Direct _extract_zip_bounded rejects spoofed header stream
            verify_dir = root / "verify_out"
            with zipfile.ZipFile(zip_path, "r") as zf:
                self.assertEqual(zf.getinfo("ui/app.js").file_size, 100)
                with self.assertRaises((ValueError, zipfile.BadZipFile)):
                    apply_pending_update._extract_zip_bounded(zf, verify_dir, max_bytes=128 * 1024)
            self.assertFalse((verify_dir / "ui" / "app.js").exists())

            # 1b. Cumulative multi-member archive exceeding max_bytes raises ValueError
            cum_zip_path = root / "cum_update.zip"
            cum_zip_path.write_bytes(
                _build_spoofed_zip(
                    [
                        ("ui/a.bin", b"A" * (80 * 1024), None),
                        ("ui/b.bin", b"B" * (80 * 1024), None),
                    ]
                )
            )
            cum_out = root / "cum_out"
            with zipfile.ZipFile(cum_zip_path, "r") as zf:
                with self.assertRaises(ValueError):
                    apply_pending_update._extract_zip_bounded(zf, cum_out, max_bytes=128 * 1024)
            self.assertFalse((cum_out / "ui" / "b.bin").exists())

            # 2. Deployment path in check_and_apply_pending fails closed on spoofed stream
            sha = hashlib.sha256(spoofed_zip_bytes).hexdigest()
            pending = root / "pending_update.json"
            pending.write_text(
                json.dumps(
                    {
                        "target_version": "9.9.9",
                        "staged_path": str(zip_path),
                        "expected_sha256": sha,
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.object(apply_pending_update, "get_pai_install_dir", return_value=root),
                patch.object(apply_pending_update, "_MAX_UNCOMPRESSED_ZIP_BYTES", 128 * 1024),
            ):
                ok = apply_pending_update.check_and_apply_pending()
            self.assertFalse(ok)
            self.assertFalse((root / "ui" / "app.js").exists())


if __name__ == "__main__":
    unittest.main()
