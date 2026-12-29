"""Tests for Centralized Security & Verification Drawer, download-time Ed25519/SHA-256
verification surfacing, GET /api/security/status, idempotent HITL resolution, and MCP Policy Matrix.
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

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
import urllib.parse
import urllib.request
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

import ed25519_ref  # noqa: E402

from desktop import bridge_server  # noqa: E402

_TEST_ED25519_SEED = bytes(range(10, 42))  # Deterministic test-only Ed25519 seed


def _make_signed_release_zip(
    tmp_dir: Path, *, version: str = "9.9.1", tamper_sig: bool = False
) -> dict:
    """Create a real Ed25519-signed release archive and matching trust.json using pure-Python ed25519_ref."""
    pub_hex = ed25519_ref.secret_to_public(_TEST_ED25519_SEED).hex()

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
    sig_bytes = ed25519_ref.sign(_TEST_ED25519_SEED, manifest_bytes)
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


def _serve_update_assets(routes: dict[str, tuple[bytes, str]]):
    """Start an ephemeral loopback HTTP server serving test update assets."""

    class _AssetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            item = routes.get(self.path)
            if item is None:
                self.send_response(404)
                self.end_headers()
                return
            payload, ctype = item
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            return

    srv = HTTPServer(("127.0.0.1", 0), _AssetHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


class TestDownloadVerificationSurfacing(unittest.TestCase):
    """Verify PAIUpdateManager preserves _verify_staged_release_signature and never reaches ready on invalid signature/hash."""

    def _run_download(
        self,
        *,
        pai_dir: Path,
        target_version: str,
        download_url: str,
        manifest_url: str | None = None,
        signature_url: str | None = None,
    ) -> dict:
        mgr = bridge_server.PAIUpdateManager(current_version="1.5.4-beta.1")
        with (
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch.object(mgr, "_resolve_install_dir", return_value=pai_dir),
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
                target_version=target_version,
                download_url=download_url,
                manifest_url=manifest_url,
                signature_url=signature_url,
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
        return mgr.get_status()["download_state"]

    def test_valid_ed25519_release_reaches_ready_with_verified_breakdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle = _make_signed_release_zip(
                Path(td), version="9.9.1", tamper_sig=False
            )
            zip_bytes = bundle["zip_path"].read_bytes()
            outer_manifest = json.dumps(
                {
                    "version": "9.9.1",
                    "files": {
                        "payload-9.9.1.zip": {
                            "sha256": bundle["zip_sha256"],
                            "size": len(zip_bytes),
                        }
                    },
                }
            ).encode("utf-8")
            srv, port = _serve_update_assets(
                {
                    "/payload-9.9.1.zip": (zip_bytes, "application/zip"),
                    "/manifest.json": (outer_manifest, "application/json"),
                }
            )
            try:
                final_state = self._run_download(
                    pai_dir=bundle["pai_dir"],
                    target_version="9.9.1",
                    download_url=f"http://127.0.0.1:{port}/payload-9.9.1.zip",
                    manifest_url=f"http://127.0.0.1:{port}/manifest.json",
                )
                self.assertEqual(final_state["status"], "ready", final_state)
                self.assertEqual(final_state["verification_mode"], "ed25519_verified")
                verif = final_state["verification"]
                self.assertTrue(verif["verified"])
                self.assertEqual(verif["mode"], "ed25519_signed")
                self.assertEqual(verif["signature"]["status"], "verified")
                self.assertEqual(verif["digest"]["status"], "verified")
                self.assertEqual(verif["trust_root"]["status"], "verified")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_negative_control_tampered_staged_signature_never_reaches_ready(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_bundle = _make_signed_release_zip(
                Path(td), version="9.9.3", tamper_sig=True
            )
            zip_bytes = bad_bundle["zip_path"].read_bytes()
            srv, port = _serve_update_assets(
                {"/payload-9.9.3.zip": (zip_bytes, "application/zip")}
            )
            try:
                final_state = self._run_download(
                    pai_dir=bad_bundle["pai_dir"],
                    target_version="9.9.3",
                    download_url=f"http://127.0.0.1:{port}/payload-9.9.3.zip",
                )
                self.assertNotEqual(final_state["status"], "ready")
                self.assertEqual(
                    final_state["status"],
                    "error",
                    f"Tampered signature must not enter ready: {final_state}",
                )
                self.assertIsNone(final_state.get("staged_path"))
                self.assertFalse(final_state["verification"]["verified"])
                self.assertEqual(
                    final_state["verification"]["signature"]["status"], "failed"
                )
            finally:
                srv.shutdown()
                srv.server_close()

    def test_negative_control_mismatched_staged_sha256_hash_never_reaches_ready(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle = _make_signed_release_zip(
                Path(td), version="9.9.4", tamper_sig=False
            )
            zip_bytes = bundle["zip_path"].read_bytes()
            wrong_sha256 = "0" * 64
            outer_manifest = json.dumps(
                {
                    "version": "9.9.4",
                    "files": {
                        "payload-9.9.4.zip": {
                            "sha256": wrong_sha256,
                            "size": len(zip_bytes),
                        }
                    },
                }
            ).encode("utf-8")
            srv, port = _serve_update_assets(
                {
                    "/payload-9.9.4.zip": (zip_bytes, "application/zip"),
                    "/manifest.json": (outer_manifest, "application/json"),
                }
            )
            try:
                final_state = self._run_download(
                    pai_dir=bundle["pai_dir"],
                    target_version="9.9.4",
                    download_url=f"http://127.0.0.1:{port}/payload-9.9.4.zip",
                    manifest_url=f"http://127.0.0.1:{port}/manifest.json",
                )
                self.assertNotEqual(final_state["status"], "ready")
                self.assertEqual(
                    final_state["status"],
                    "error",
                    f"Mismatched SHA-256 hash must not enter ready: {final_state}",
                )
                self.assertIsNone(final_state.get("staged_path"))
                self.assertFalse(final_state["verification"]["verified"])
                self.assertEqual(
                    final_state["verification"]["digest"]["status"], "failed"
                )
            finally:
                srv.shutdown()
                srv.server_close()

    def test_simulated_verification_snapshot_clearly_labeled(self) -> None:
        snap = bridge_server._build_update_verification_snapshot(
            verified=True,
            mode="simulated",
            signature_status="simulated",
            signature_label="Simulated (Dev Test)",
            signature_detail="Developer simulation flow - no release signature checked.",
            digest_status="simulated",
            digest_label="Simulated",
            digest_detail="Developer simulation flow - no archive payload hashed.",
        )
        self.assertTrue(snap["verified"])
        self.assertEqual(snap["mode"], "simulated")
        self.assertEqual(snap["signature"]["status"], "simulated")
        self.assertEqual(snap["digest"]["status"], "simulated")
        self.assertNotIn("Ed25519 Verified", snap["signature"]["label"])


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
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        auth: bool = True,
        token_override: str | None = None,
    ):
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self._port}"}
        if token_override is not None:
            headers["X-PAI-Token"] = token_override
        elif auth:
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
        status_missing, data_missing = self._req(
            "GET", "/api/security/status", auth=False
        )
        self.assertEqual(status_missing, 403)
        self.assertTrue("error" in data_missing or data_missing.get("success") is False)

        status_wrong, data_wrong = self._req(
            "GET",
            "/api/security/status",
            auth=False,
            token_override="invalid-token-value",
        )
        self.assertEqual(status_wrong, 403)
        self.assertTrue("error" in data_wrong or data_wrong.get("success") is False)

    def test_duplicate_hitl_approval_never_executes_twice_negative_control(
        self,
    ) -> None:
        action_id = f"act-dup-approve-{int(time.time() * 1000)}"
        with tempfile.TemporaryDirectory() as td:
            bridge_server._store_pending_hitl(
                {
                    "action_id": action_id,
                    "kind": "terminal_command",
                    "app": "Terminal",
                    "step_description": "pytest -q",
                    "spec": {
                        "command": "pytest -q",
                        "shell": "powershell",
                        "cwd": td,
                    },
                }
            )
            try:
                with mock.patch.object(
                    bridge_server.terminal_executor,
                    "run_terminal_task",
                    return_value={
                        "success": True,
                        "summary": "Executed pytest -q once.",
                        "markdown": "ok",
                    },
                ) as mock_run:
                    # 1st confirmed approval executes the command once
                    st1, d1 = self._req(
                        "POST",
                        "/api/desktop/confirm_action",
                        {
                            "action_id": action_id,
                            "approved": True,
                            "confirm": True,
                        },
                    )
                    self.assertEqual(st1, 200)
                    self.assertTrue(d1.get("success"))
                    self.assertEqual(d1.get("status"), "completed")
                    self.assertFalse(d1.get("already_resolved", False))
                    self.assertEqual(mock_run.call_count, 1)

                    # 2nd duplicate approval returns idempotent 200 already_resolved and NEVER executes again
                    st2, d2 = self._req(
                        "POST",
                        "/api/desktop/confirm_action",
                        {
                            "action_id": action_id,
                            "approved": True,
                            "confirm": True,
                        },
                    )
                    self.assertEqual(st2, 200)
                    self.assertTrue(d2.get("already_resolved"))
                    self.assertEqual(d2.get("status"), "already_resolved")
                    self.assertEqual(d2.get("previous_status"), "completed")
                    self.assertEqual(
                        mock_run.call_count,
                        1,
                        "Duplicate HITL approval must never execute the underlying command twice",
                    )
            finally:
                with bridge_server._pending_hitl_lock:
                    bridge_server._pending_hitl_actions.pop(action_id, None)
                    bridge_server._resolved_hitl_actions.pop(action_id, None)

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
        app_js = read_desktop_ui_js()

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
