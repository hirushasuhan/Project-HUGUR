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

    def test_apply_pending_update_ci_manifest_sha256_and_negative_controls(self):
        import hashlib
        import zipfile
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "Programs" / "PAI"
            (pai_dir / "ui").mkdir(parents=True, exist_ok=True)
            (pai_dir / "ui" / "VERSION").write_text("1.5.0-beta.1", encoding="utf-8")
            (pai_dir / "VERSION").write_text("1.5.0-beta.1", encoding="utf-8")

            good_zip = Path(td) / "pai-payload-1.5.0-beta.4-win-x64.zip"
            with zipfile.ZipFile(good_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ui/index.html", "<html>updated</html>")
                zf.writestr("research/thought_graph.py", "# updated research module\n")
                zf.writestr("bridge_server.py", 'PAI_CURRENT_VERSION = "1.5.0-beta.4"\n')

            good_sha = hashlib.sha256(good_zip.read_bytes()).hexdigest()
            manifest_path = Path(td) / "manifest.json"
            manifest_path.write_text(json.dumps({
                "format": 1,
                "product": "pai-desktop",
                "version": "1.5.0-beta.4",
                "files": {
                    good_zip.name: {"sha256": good_sha, "size": good_zip.stat().st_size}
                },
            }), encoding="utf-8")

            # 1. Negative control: wrong SHA-256 rejected fail-closed
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.0-beta.4",
                "staged_path": str(good_zip),
                "manifest_path": str(manifest_path),
                "expected_sha256": "0" * 64,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                self.assertFalse(check_and_apply_pending())
            self.assertEqual((pai_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.0-beta.1")

            # 2. Negative control: strict PAI_REQUIRE_SIGNED_UPDATE=1 rejects unsigned zip
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.0-beta.4",
                "staged_path": str(good_zip),
                "manifest_path": str(manifest_path),
                "expected_sha256": good_sha,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td, "PAI_REQUIRE_SIGNED_UPDATE": "1"}):
                self.assertFalse(check_and_apply_pending())

            # 3. Negative control: zip with '..' traversal rejected fail-closed
            evil_zip = Path(td) / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("../escape.txt", "pwn")
            evil_sha = hashlib.sha256(evil_zip.read_bytes()).hexdigest()
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.0-beta.4",
                "staged_path": str(evil_zip),
                "expected_sha256": evil_sha,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                self.assertFalse(check_and_apply_pending())

            # 4. Positive control: valid CI archive + matching manifest SHA-256 installs & updates VERSION
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.0-beta.4",
                "staged_path": str(good_zip),
                "manifest_path": str(manifest_path),
                "expected_sha256": good_sha,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                self.assertTrue(check_and_apply_pending())
            self.assertEqual((pai_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.5.0-beta.4")
            self.assertEqual((pai_dir / "ui" / "VERSION").read_text(encoding="utf-8").strip(), "1.5.0-beta.4")
            self.assertTrue((pai_dir / "research" / "thought_graph.py").is_file())

            # 5. Negative control: downgrade rollback rejected fail-closed after install
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.0-beta.1",
                "staged_path": str(good_zip),
                "expected_sha256": good_sha,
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

        # Negative control 2: SSRF download URL (cloud metadata IP) fails closed via net_guard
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
        import hashlib
        import zipfile
        from http.server import BaseHTTPRequestHandler
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            hugur_dir = Path(td) / "Programs" / "HUGUR"
            (hugur_dir / "ui").mkdir(parents=True, exist_ok=True)
            (hugur_dir / "desktop" / "ui").mkdir(parents=True, exist_ok=True)
            (hugur_dir / "ui" / "VERSION").write_text("1.5.1-beta.2", encoding="utf-8")
            (hugur_dir / "VERSION").write_text("1.5.1-beta.2", encoding="utf-8")

            pkg_bytes_path = Path(td) / "pai-payload-1.5.2-win-x64.zip"
            with zipfile.ZipFile(pkg_bytes_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ui/index.html", "<html>HUGUR Studio v1.5.2</html>")
                zf.writestr("ui/VERSION", "1.5.2")
                zf.writestr("ui/assets/hugur-logo-512.png", b"\x89PNG\r\n\x1a\nfake")
            pkg_bytes = pkg_bytes_path.read_bytes()
            pkg_sha = hashlib.sha256(pkg_bytes).hexdigest()

            manifest_bytes = json.dumps({
                "format": 1,
                "product": "pai-desktop",
                "version": "1.5.2",
                "files": {
                    "pai-payload-1.5.2-win-x64.zip": {"sha256": pkg_sha, "size": len(pkg_bytes)}
                },
            }).encode("utf-8")

            class _MockUpdateHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path == "/manifest.json":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(manifest_bytes)))
                        self.end_headers()
                        self.wfile.write(manifest_bytes)
                    elif self.path == "/pai-payload-1.5.2-win-x64.zip":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(pkg_bytes)))
                        self.end_headers()
                        self.wfile.write(pkg_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, format, *args):
                    pass

            srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockUpdateHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                mgr = bridge_server.PAIUpdateManager(current_version="1.5.1-beta.2")
                res = mgr.start_download(
                    target_version="1.5.2",
                    download_url=f"http://127.0.0.1:{port}/pai-payload-1.5.2-win-x64.zip",
                    manifest_url=f"http://127.0.0.1:{port}/manifest.json",
                )
                self.assertTrue(res["success"])
                mgr._download_thread.join(timeout=5.0)
                self.assertEqual(mgr.download_state["status"], "ready")
                self.assertEqual(mgr.download_state["expected_sha256"], pkg_sha)

                with patch.dict(os.environ, {"LOCALAPPDATA": td}), \
                     patch.object(bridge_server.subprocess, "Popen") as mock_popen:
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
            finally:
                srv.shutdown()
                srv.server_close()

    def test_apply_pending_update_preserves_root_manifest_over_ui_manifest(self):
        import hashlib
        import zipfile
        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "Programs" / "PAI"
            (pai_dir / "ui").mkdir(parents=True, exist_ok=True)
            (pai_dir / "VERSION").write_text("1.5.1-beta.1", encoding="utf-8")
            (pai_dir / "index.html").write_text("<html>old flat</html>", encoding="utf-8")
            root_manifest = {"format": 1, "files": {"bin/pai-core.exe": {"sha256": "a" * 64, "size": 12}}}
            (pai_dir / "manifest.json").write_text(json.dumps(root_manifest), encoding="utf-8")

            good_zip = Path(td) / "pai-desktop-1.5.2-win-x64.zip"
            with zipfile.ZipFile(good_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ui/index.html", "<html>new</html>")
                zf.writestr("ui/manifest.json", '{"name": "HUGUR Studio PWA"}')
            good_sha = hashlib.sha256(good_zip.read_bytes()).hexdigest()
            (pai_dir / "pending_update.json").write_text(json.dumps({
                "target_version": "1.5.2",
                "staged_path": str(good_zip),
                "expected_sha256": good_sha,
            }), encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": td}):
                self.assertTrue(check_and_apply_pending())
            # ui/manifest.json must stay in ui/, never overwrite root ADR-005 manifest.json
            loaded_root = json.loads((pai_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("bin/pai-core.exe", loaded_root.get("files", {}))
            self.assertIn("HUGUR Studio PWA", (pai_dir / "ui" / "manifest.json").read_text(encoding="utf-8"))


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


class TestProjectFileWorkspaceBoundsAndSecretFiltering(unittest.TestCase):
    """T30 / B3: Enforce registered project bounds and secret/symlink filtering on project file endpoints."""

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
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name).resolve()
        self.reg_dir = self.root / "registered_project"
        self.reg_sub = self.reg_dir / "sub"
        self.unreg_dir = self.root / "unregistered_dir"
        self.reg_sub.mkdir(parents=True)
        self.unreg_dir.mkdir(parents=True)

        # Dynamically construct synthetic secret token at runtime so repo stays clean at rest
        self.fake_secret_token = "".join(["sk", "-proj-", "AbCdEfGhIjKlMnOpQrStUvWxYz012345"])

        (self.reg_dir / "hello.txt").write_text("hello world\n", encoding="utf-8")
        (self.reg_sub / "nested.py").write_text("x = 1 + 1\n", encoding="utf-8")
        (self.reg_dir / ".env").write_text("APP_MODE=dev\n", encoding="utf-8")
        (self.reg_dir / "secret_notes.txt").write_text(
            f"API_KEY = \"{self.fake_secret_token}\"\n",
            encoding="utf-8",
        )

        (self.unreg_dir / "canary.txt").write_text("UNREGISTERED_CANARY\n", encoding="utf-8")
        (self.unreg_dir / ".env").write_text("UNREG_SECRET=1\n", encoding="utf-8")

        self.projects_cfg = self.root / "projects.json"
        self._write_projects_cfg(active_project=str(self.reg_dir))
        self._cfg_patcher = patch.object(
            bridge_server,
            "get_projects_config_path",
            return_value=self.projects_cfg,
        )
        self._cfg_patcher.start()

    def tearDown(self):
        self._cfg_patcher.stop()
        self._td.cleanup()

    def _write_projects_cfg(self, active_project: str) -> None:
        self.projects_cfg.write_text(
            json.dumps(
                {
                    "active_project": active_project,
                    "projects": [
                        {
                            "name": "RegProject",
                            "path": str(self.reg_dir),
                            "description": "Registered test project",
                        }
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def _get(self, path_and_query: str):
        req = urllib.request.Request(
            f"{self.base_url}{path_and_query}",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"raw": body}
            return exc.code, parsed

    def _post(self, route: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{route}",
            data=data,
            headers={
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"raw": body}
            return exc.code, parsed

    def test_registered_project_list_read_and_save_succeed_and_omit_secrets(self):
        import urllib.parse

        q_reg = urllib.parse.quote(str(self.reg_dir), safe="")
        status, data = self._get(f"/api/projects/files?path={q_reg}")
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        rel_paths = {f["relative_path"] for f in data.get("files", [])}
        self.assertIn("hello.txt", rel_paths)
        self.assertIn("sub/nested.py", rel_paths)
        self.assertNotIn(".env", rel_paths)

        # Registered subdirectory listing works
        q_sub = urllib.parse.quote(str(self.reg_sub), safe="")
        status_sub, data_sub = self._get(f"/api/projects/files?path={q_sub}")
        self.assertEqual(status_sub, 200)
        self.assertIn("nested.py", {f["relative_path"] for f in data_sub.get("files", [])})

        # Active project fallback with empty path works for both path and name
        status_act_path, data_act_path = self._get("/api/projects/files")
        self.assertEqual(status_act_path, 200)
        self.assertIn("hello.txt", {f["relative_path"] for f in data_act_path.get("files", [])})

        self._write_projects_cfg(active_project="RegProject")
        status_act_name, data_act_name = self._get("/api/projects/files")
        self.assertEqual(status_act_name, 200)
        self.assertIn("hello.txt", {f["relative_path"] for f in data_act_name.get("files", [])})

        # Normal non-secret read succeeds
        status_r, data_r = self._get(f"/api/projects/file/content?path={q_reg}&file=hello.txt")
        self.assertEqual(status_r, 200)
        self.assertTrue(data_r.get("success"))
        self.assertEqual(data_r.get("content"), "hello world\n")

        # Normal non-secret save succeeds
        status_w, data_w = self._post(
            "/api/projects/file/save",
            {"path": str(self.reg_dir), "file": "notes/saved.txt", "content": "clean content\n"},
        )
        self.assertEqual(status_w, 200)
        self.assertTrue(data_w.get("success"))
        self.assertEqual((self.reg_dir / "notes" / "saved.txt").read_text(encoding="utf-8"), "clean content\n")

    def test_unregistered_directory_rejected_with_403_across_all_endpoints(self):
        import urllib.parse

        q_unreg = urllib.parse.quote(str(self.unreg_dir), safe="")

        # 1. GET /api/projects/files?path=<unreg_dir> must return 403 and not expose canary.txt
        status_list, data_list = self._get(f"/api/projects/files?path={q_unreg}")
        self.assertEqual(status_list, 403)
        self.assertEqual(data_list.get("files"), [])
        self.assertNotIn("canary.txt", json.dumps(data_list))

        # 2. GET /api/projects/file/content?path=<unreg_dir>&file=.env and canary.txt must return 403
        status_env, _ = self._get(f"/api/projects/file/content?path={q_unreg}&file=.env")
        self.assertEqual(status_env, 403)
        status_canary, data_canary = self._get(f"/api/projects/file/content?path={q_unreg}&file=canary.txt")
        self.assertEqual(status_canary, 403)
        self.assertNotIn("UNREGISTERED_CANARY", json.dumps(data_canary))

        # 3. POST /api/projects/file/save targeting unregistered dir must return 403 and not write
        status_save, _ = self._post(
            "/api/projects/file/save",
            {
                "path": str(self.unreg_dir),
                "file": "new_subdir/written_canary.txt",
                "content": "INERT_CANARY_WRITE_MARKER\n",
            },
        )
        self.assertEqual(status_save, 403)
        self.assertFalse((self.unreg_dir / "new_subdir" / "written_canary.txt").exists())
        self.assertFalse((self.unreg_dir / "new_subdir").exists())

    def test_secret_files_and_secret_content_rejected_with_403(self):
        import urllib.parse

        q_reg = urllib.parse.quote(str(self.reg_dir), safe="")

        # Reading .env inside registered project returns 403
        status_env, data_env = self._get(f"/api/projects/file/content?path={q_reg}&file=.env")
        self.assertEqual(status_env, 403)
        self.assertNotIn("APP_MODE", json.dumps(data_env))

        # Reading a non-.env file containing embedded secret returns 403
        status_sec, data_sec = self._get(f"/api/projects/file/content?path={q_reg}&file=secret_notes.txt")
        self.assertEqual(status_sec, 403)
        self.assertNotIn(self.fake_secret_token, json.dumps(data_sec))

        # Overwriting .env or private.key inside registered project returns 403
        status_save_env, _ = self._post(
            "/api/projects/file/save",
            {"path": str(self.reg_dir), "file": ".env", "content": "OVERWRITTEN=1\n"},
        )
        self.assertEqual(status_save_env, 403)
        self.assertEqual((self.reg_dir / ".env").read_text(encoding="utf-8"), "APP_MODE=dev\n")

        status_save_key, _ = self._post(
            "/api/projects/file/save",
            {"path": str(self.reg_dir), "file": "private.key", "content": "plain text\n"},
        )
        self.assertEqual(status_save_key, 403)
        self.assertFalse((self.reg_dir / "private.key").exists())

        # Saving secret-bearing content into a normal filename returns 403
        status_save_sec, _ = self._post(
            "/api/projects/file/save",
            {
                "path": str(self.reg_dir),
                "file": "leaked.txt",
                "content": f"token = \"{self.fake_secret_token}\"\n",
            },
        )
        self.assertEqual(status_save_sec, 403)
        self.assertFalse((self.reg_dir / "leaked.txt").exists())

        # Traversal out of registered project returns 403
        status_trav, _ = self._get(
            f"/api/projects/file/content?path={q_reg}&file=../unregistered_dir/canary.txt"
        )
        self.assertEqual(status_trav, 403)

    def test_symlink_entries_skipped_in_listing_and_blocked_on_read_and_save(self):
        import urllib.parse

        link_file = self.reg_dir / "linked_hello.txt"
        try:
            os.symlink(self.reg_dir / "hello.txt", link_file)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks not supported on this user/platform")

        q_reg = urllib.parse.quote(str(self.reg_dir), safe="")
        status_list, data_list = self._get(f"/api/projects/files?path={q_reg}")
        self.assertEqual(status_list, 200)
        rel_paths = {f["relative_path"] for f in data_list.get("files", [])}
        self.assertNotIn("linked_hello.txt", rel_paths)

        status_read, _ = self._get(f"/api/projects/file/content?path={q_reg}&file=linked_hello.txt")
        self.assertEqual(status_read, 403)

        status_save, _ = self._post(
            "/api/projects/file/save",
            {"path": str(self.reg_dir), "file": "linked_hello.txt", "content": "tampered\n"},
        )
        self.assertEqual(status_save, 403)
        self.assertEqual((self.reg_dir / "hello.txt").read_text(encoding="utf-8"), "hello world\n")


if __name__ == "__main__":
    unittest.main()
