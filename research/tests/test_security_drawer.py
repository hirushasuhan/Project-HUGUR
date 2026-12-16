"""Tests for Centralized Security & Verification Drawer, shared download-time Ed25519 verification,
GET /api/security/status, idempotent HITL resolution, and MCP Policy Matrix controls.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent
_RESEARCH_DIR = _TESTS_DIR.parent
_REPO_ROOT = _RESEARCH_DIR.parent
for _p in (str(_REPO_ROOT), str(_RESEARCH_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop import apply_pending_update, bridge_server  # noqa: E402


def _make_signed_release_zip(
    tmp_dir: Path, *, version: str = "9.9.1", tamper_sig: bool = False
):
    """Create a real Ed25519-signed release archive and matching trust.json using research.updater."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    except ImportError:
        return None

    priv = Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    const_bytes = b"# Test Constitution\nSafety first.\n"
    const_sha = hashlib.sha256(const_bytes).hexdigest()

    trust_dir = tmp_dir / "research"
    trust_dir.mkdir(parents=True, exist_ok=True)
    (trust_dir / "trust.json").write_bytes(
        json.dumps(
            {
                "keys": [{"id": "rel-test", "public_hex": pub_hex, "revoked": False}],
                "constitution_sha256": const_sha,
            }
        ).encode("utf-8")
    )

    rel_files = {
        "docs/CONSTITUTION.md": const_bytes,
        "ui/VERSION": version.encode("utf-8"),
        "ui/index.html": b"<!doctype html><html><body>HUGUR</body></html>",
    }
    manifest_files = {}
    for rel_path, content in rel_files.items():
        manifest_files[rel_path] = {
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content),
        }

    manifest_obj = {
        "format": 1,
        "product": "pai-desktop",
        "version": version,
        "key_id": "rel-test",
        "constitution_sha256": const_sha,
        "files": manifest_files,
    }
    manifest_bytes = json.dumps(manifest_obj, sort_keys=True).encode("utf-8")
    sig_bytes = priv.sign(manifest_bytes)
    if tamper_sig:
        sig_bytes = bytes([sig_bytes[0] ^ 0xFF]) + sig_bytes[1:]

    zip_path = tmp_dir / f"payload-{version}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in rel_files.items():
            zf.writestr(rel_path, content)
        zf.writestr("manifest.json", manifest_bytes)
        zf.writestr("manifest.sig", sig_bytes)

    return {
        "zip_path": zip_path,
        "manifest_bytes": manifest_bytes,
        "sig_bytes": sig_bytes,
        "pai_dir": tmp_dir,
        "zip_sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(),
    }


class TestSharedUpdateVerification(unittest.TestCase):
    """Verify shared Ed25519 + SHA-256 verification runs identically at download time and apply time."""

    def test_verify_staged_update_ed25519_valid_and_tampered_negative_control(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle = _make_signed_release_zip(
                Path(td), version="9.9.1", tamper_sig=False
            )
            if bundle is None:
                self.skipTest("cryptography package not installed")

            res = apply_pending_update.verify_staged_update(
                str(bundle["zip_path"]),
                pai_dir=bundle["pai_dir"],
                expected_sha256=bundle["zip_sha256"],
                is_simulated=False,
                check_rollback=True,
            )
            self.assertTrue(
                res["verified"], f"Expected valid Ed25519 release to pass: {res}"
            )
            self.assertEqual(res["mode"], "ed25519_signed")
            self.assertEqual(res["signature"]["status"], "verified")
            self.assertEqual(res["digest"]["status"], "verified")
            self.assertEqual(res["trust_root"]["status"], "verified")

        # Negative control: tampered signature must fail closed
        with tempfile.TemporaryDirectory() as td:
            bad_bundle = _make_signed_release_zip(
                Path(td), version="9.9.2", tamper_sig=True
            )
            if bad_bundle is None:
                self.skipTest("cryptography package not installed")

            bad_res = apply_pending_update.verify_staged_update(
                str(bad_bundle["zip_path"]),
                pai_dir=bad_bundle["pai_dir"],
                expected_sha256=bad_bundle["zip_sha256"],
                is_simulated=False,
                check_rollback=True,
            )
            self.assertFalse(bad_res["verified"])
            self.assertEqual(bad_res["signature"]["status"], "failed")
            self.assertTrue(bad_res["error"])

    def test_verify_staged_update_unsigned_and_require_signed_negative_control(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            zpath = td_path / "payload-2.0.0.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("ui/VERSION", "2.0.0")
            zsha = hashlib.sha256(zpath.read_bytes()).hexdigest()

            res = apply_pending_update.verify_staged_update(
                str(zpath),
                pai_dir=td_path,
                expected_sha256=zsha,
                is_simulated=False,
                require_signed=False,
            )
            self.assertTrue(res["verified"])
            self.assertEqual(res["mode"], "sha256_unsigned")
            self.assertEqual(res["signature"]["status"], "not_present")
            self.assertEqual(res["digest"]["status"], "verified")

            # Negative control: require_signed=True must reject unsigned archive
            strict_res = apply_pending_update.verify_staged_update(
                str(zpath),
                pai_dir=td_path,
                expected_sha256=zsha,
                is_simulated=False,
                require_signed=True,
            )
            self.assertFalse(strict_res["verified"])
            self.assertEqual(strict_res["signature"]["status"], "failed")

    def test_verify_staged_update_simulated_clearly_labeled(self) -> None:
        res = apply_pending_update.verify_staged_update(None, is_simulated=True)
        self.assertTrue(res["verified"])
        self.assertEqual(res["mode"], "simulated")
        self.assertEqual(res["signature"]["status"], "simulated")
        self.assertEqual(res["digest"]["status"], "simulated")
        self.assertNotIn("Ed25519 Verified", res["signature"]["label"])

    def test_bridge_start_download_blocks_tampered_ed25519_before_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_bundle = _make_signed_release_zip(
                Path(td), version="9.9.3", tamper_sig=True
            )
            if bad_bundle is None:
                self.skipTest("cryptography package not installed")
            zip_bytes = bad_bundle["zip_path"].read_bytes()

            class _AssetHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)

                def log_message(self, format, *args):
                    return

            srv = HTTPServer(("127.0.0.1", 0), _AssetHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                import urllib.parse
                import urllib.request

                mgr = bridge_server.PAIUpdateManager(current_version="1.5.4-beta.1")
                with (
                    mock.patch.object(
                        bridge_server, "is_internet_enabled", return_value=True
                    ),
                    mock.patch.object(
                        apply_pending_update,
                        "get_pai_install_dir",
                        return_value=bad_bundle["pai_dir"],
                    ),
                    mock.patch.object(
                        mgr, "_resolve_install_dir", return_value=bad_bundle["pai_dir"]
                    ),
                    mock.patch.object(
                        mgr,
                        "_validate_trusted_release_url",
                        side_effect=lambda u, label="": urllib.parse.urlparse(u),
                    ),
                    mock.patch.object(
                        mgr,
                        "_open_trusted_release_url",
                        side_effect=lambda req, timeout=10.0: urllib.request.urlopen(
                            req, timeout=timeout
                        ),
                    ),
                ):
                    mgr.start_download(
                        target_version="9.9.3",
                        download_url=f"http://127.0.0.1:{port}/payload-9.9.3.zip",
                        is_simulated=False,
                    )
                    deadline = time.time() + 10.0
                    while time.time() < deadline:
                        st = mgr.get_status()["download_state"]
                        if st["status"] in ("ready", "error"):
                            break
                        time.sleep(0.05)
                    if getattr(mgr, "_download_thread", None):
                        mgr._download_thread.join(timeout=10.0)
                final_state = mgr.get_status()["download_state"]
                self.assertEqual(
                    final_state["status"],
                    "error",
                    f"Tampered signature must not enter ready: {final_state}",
                )
                self.assertEqual(
                    final_state["verification"]["signature"]["status"], "failed"
                )
            finally:
                srv.shutdown()
                srv.server_close()


class TestSecurityStatusAndHitlResolution(unittest.TestCase):
    """Verify GET /api/security/status, idempotent HITL resolution, and MCP Policy Matrix persistence."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._server = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._server.shutdown()
        cls._server.server_close()

    def _req(
        self, method: str, path: str, body: dict | None = None, *, auth: bool = True
    ):
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self._port}"}
        if auth:
            headers["X-PAI-Token"] = bridge_server.PAI_BRIDGE_TOKEN
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(raw) if raw else {}

    def test_security_status_requires_auth_token_negative_control(self) -> None:
        status, data = self._req("GET", "/api/security/status", auth=False)
        self.assertEqual(status, 403)
        self.assertTrue("error" in data or data.get("success") is False)

    def test_security_status_returns_structured_payload_and_prevents_stale_404(
        self,
    ) -> None:
        action_id = f"act-test-{int(time.time() * 1000)}"
        bridge_server._store_pending_hitl(
            {
                "action_id": action_id,
                "kind": "terminal_command",
                "app": "Terminal",
                "step_description": "npm run build --prefix desktop",
                "spec": {
                    "command": "npm run build --prefix desktop",
                    "shell": "powershell",
                },
            }
        )

        try:
            # 1. GET /api/security/status exposes pending action with safety_note and update_verification
            status, sec = self._req("GET", "/api/security/status")
            self.assertEqual(status, 200)
            self.assertTrue(sec["success"])
            pending_ids = [a["action_id"] for a in sec["pending_actions"]]
            self.assertIn(action_id, pending_ids)
            matched = next(
                a for a in sec["pending_actions"] if a["action_id"] == action_id
            )
            self.assertTrue(matched.get("safety_note"))
            self.assertIn("update_verification", sec)
            self.assertIn("verification", sec["update_verification"])
            self.assertIn("mcp_servers", sec)

            # 2. Negative control: approving without confirm: true returns 403 and preserves pending action
            st_403, d_403 = self._req(
                "POST",
                "/api/desktop/confirm_action",
                {
                    "action_id": action_id,
                    "approved": True,
                    "confirm": False,
                },
            )
            self.assertEqual(st_403, 403)
            self.assertFalse(d_403["success"])

            # 3. Decline action cleanly
            st_cancel, d_cancel = self._req(
                "POST",
                "/api/desktop/confirm_action",
                {
                    "action_id": action_id,
                    "approved": False,
                    "confirm": False,
                },
            )
            self.assertEqual(st_cancel, 200)
            self.assertEqual(d_cancel["status"], "cancelled")

            # 4. Subsequent click/reload on the already-resolved action returns 200 already_resolved (zero stale 404)
            st_again, d_again = self._req(
                "POST",
                "/api/desktop/confirm_action",
                {
                    "action_id": action_id,
                    "approved": False,
                    "confirm": False,
                },
            )
            self.assertEqual(st_again, 200)
            self.assertTrue(d_again.get("already_resolved"))
            self.assertEqual(d_again["status"], "already_resolved")
            self.assertEqual(d_again["previous_status"], "cancelled")

            # 5. GET /api/security/status now exposes action in resolved_actions and removes from pending_actions
            st_after, sec_after = self._req("GET", "/api/security/status")
            self.assertEqual(st_after, 200)
            self.assertNotIn(
                action_id, [a["action_id"] for a in sec_after["pending_actions"]]
            )
            self.assertIn(action_id, sec_after["resolved_actions"])
            self.assertEqual(
                sec_after["resolved_actions"][action_id]["status"], "cancelled"
            )
        finally:
            with bridge_server._pending_hitl_lock:
                bridge_server._pending_hitl_actions.pop(action_id, None)
                bridge_server._resolved_hitl_actions.pop(action_id, None)

    def test_mcp_toggle_persists_policy_flags_and_enforces_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "mcp_servers.json"
            cfg_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "github-mcp",
                            "transport": "stdio",
                            "command": "npx @modelcontextprotocol/server-github",
                            "enabled": True,
                            "read_only": True,
                            "lockdown_mode": False,
                        }
                    ]
                ),
                encoding="utf-8",
            )

            with mock.patch.object(
                bridge_server, "get_mcp_config_path", return_value=cfg_path
            ):
                # Negative control: missing confirm: true -> 403
                st_403, _ = self._req(
                    "POST",
                    "/api/mcp/toggle",
                    {
                        "name": "github-mcp",
                        "enabled": True,
                        "read_only": False,
                        "lockdown_mode": True,
                    },
                )
                self.assertEqual(st_403, 403)

                # Confirmed update persists all three policy flags
                st_ok, d_ok = self._req(
                    "POST",
                    "/api/mcp/toggle",
                    {
                        "name": "github-mcp",
                        "enabled": True,
                        "read_only": False,
                        "lockdown_mode": True,
                        "confirm": True,
                    },
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(d_ok["success"])
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved[0]["enabled"], True)
                self.assertEqual(saved[0]["read_only"], False)
                self.assertEqual(saved[0]["lockdown_mode"], True)


class TestSecurityDrawerStaticInvariants(unittest.TestCase):
    """Verify UI safetyNote wiring and removal of hardcoded Ed25519 claims."""

    def test_ui_modal_safety_note_and_dynamic_update_badge(self) -> None:
        index_html = (_REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        app_js = (_REPO_ROOT / "desktop" / "ui" / "app.js").read_text(encoding="utf-8")

        self.assertNotIn("ADR-005 Ed25519 Verified", index_html)
        self.assertIn('id="security-verification-drawer"', index_html)
        self.assertIn('id="security-drawer-toggle"', index_html)
        self.assertIn('id="sd-mcp-matrix-body"', index_html)
        self.assertIn('id="modal-security-badge"', index_html)
        self.assertIn("options.safety || options.safetyNote", app_js)
        self.assertIn("const TrustStateStore =", app_js)
        self.assertIn("/api/security/status", app_js)


if __name__ == "__main__":
    unittest.main()
