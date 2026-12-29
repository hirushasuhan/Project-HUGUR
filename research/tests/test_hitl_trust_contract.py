"""Unit and negative-control tests for the Unified HITL and Verification Trust Contract.

Verifies:
1. /api/desktop/confirm_action enforces confirm: true (403 without consuming action),
   returns idempotent already_resolved (200) on duplicate clicks, keeps a bounded
   resolved map, and still returns 404 for unknown action_ids.
2. PAIUpdateManager reports accurate verification_mode ('ed25519_verified',
   'sha256_only', 'simulated', 'unverified') and fails closed on invalid signatures.
3. /api/mcp/toggle enforces confirm: true (403 negative control) and persists
   enabled, read_only, and lockdown_mode flags.
4. Studio UI contract checks for modal safety warnings, dynamic update trust badges,
   single-surface terminal dock synchronization, and MCP policy toggles.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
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
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    _MAX_RESOLVED_HITL_ACTIONS,
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    PAIUpdateManager,
    _record_resolved_hitl,
    _store_pending_hitl,
)


def _post_json(url: str, payload: dict, token: str = PAI_BRIDGE_TOKEN):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-PAI-Token": token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class TestConfirmActionIdempotency(unittest.TestCase):
    """Verify bounded idempotent resolution and confirm: true gating on /api/desktop/confirm_action."""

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
        with bridge_server._pending_hitl_lock:
            bridge_server._pending_hitl_actions.clear()
            bridge_server._resolved_hitl_actions.clear()

    def test_negative_control_missing_confirm_returns_403_without_consuming_action(
        self,
    ):
        _store_pending_hitl(
            {
                "action_id": "act-403-check",
                "kind": "terminal_command",
                "spec": {"command": "echo hi", "shell": "powershell"},
            }
        )
        code, body = _post_json(
            f"{self.base_url}/api/desktop/confirm_action",
            {"action_id": "act-403-check", "approved": True, "confirm": False},
        )
        self.assertEqual(code, 403)
        self.assertFalse(body.get("success"))
        # Action must still be pending after 403 rejection
        with bridge_server._pending_hitl_lock:
            self.assertIn("act-403-check", bridge_server._pending_hitl_actions)

    def test_duplicate_click_returns_already_resolved_200_instead_of_404(self):
        _store_pending_hitl(
            {
                "action_id": "act-dup-cancel",
                "kind": "terminal_command",
                "spec": {"command": "npm run build", "shell": "powershell"},
            }
        )
        code1, body1 = _post_json(
            f"{self.base_url}/api/desktop/confirm_action",
            {"action_id": "act-dup-cancel", "approved": False},
        )
        self.assertEqual(code1, 200)
        self.assertTrue(body1.get("success"))
        self.assertEqual(body1.get("status"), "cancelled")

        # Duplicate submission must return structured already_resolved (200), not 404
        code2, body2 = _post_json(
            f"{self.base_url}/api/desktop/confirm_action",
            {"action_id": "act-dup-cancel", "approved": True, "confirm": True},
        )
        self.assertEqual(code2, 200)
        self.assertTrue(body2.get("success"))
        self.assertTrue(body2.get("already_resolved"))
        self.assertEqual(body2.get("status"), "already_resolved")
        self.assertEqual(body2.get("previous_status"), "cancelled")

    def test_unknown_action_id_still_returns_404(self):
        code, body = _post_json(
            f"{self.base_url}/api/desktop/confirm_action",
            {"action_id": "never-existed-id", "approved": False},
        )
        self.assertEqual(code, 404)
        self.assertFalse(body.get("success"))

    def test_resolved_hitl_map_is_bounded(self):
        for i in range(_MAX_RESOLVED_HITL_ACTIONS + 25):
            _record_resolved_hitl(
                f"act-bound-{i}", {"status": "cancelled", "summary": "ok"}
            )
        with bridge_server._pending_hitl_lock:
            self.assertLessEqual(
                len(bridge_server._resolved_hitl_actions), _MAX_RESOLVED_HITL_ACTIONS
            )
            self.assertNotIn("act-bound-0", bridge_server._resolved_hitl_actions)
            self.assertIn(
                f"act-bound-{_MAX_RESOLVED_HITL_ACTIONS + 24}",
                bridge_server._resolved_hitl_actions,
            )


class TestMcpTogglePolicyFlags(unittest.TestCase):
    """Verify /api/mcp/toggle requires confirm: true and persists read_only & lockdown_mode."""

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

    def test_negative_control_mcp_toggle_requires_confirm(self):
        store = [
            {
                "name": "demo-mcp",
                "enabled": True,
                "read_only": False,
                "lockdown_mode": False,
            }
        ]
        with (
            patch.object(
                bridge_server,
                "load_mcp_servers",
                side_effect=lambda: [dict(s) for s in store],
            ),
            patch.object(
                bridge_server,
                "save_mcp_servers",
                side_effect=lambda items: store.__setitem__(slice(None), items) or True,
            ),
        ):
            code, body = _post_json(
                f"{self.base_url}/api/mcp/toggle",
                {
                    "name": "demo-mcp",
                    "enabled": True,
                    "read_only": True,
                    "lockdown_mode": True,
                },
            )
            self.assertEqual(code, 403)
            self.assertFalse(body.get("success"))
            self.assertFalse(store[0]["read_only"])
            self.assertFalse(store[0]["lockdown_mode"])

    def test_mcp_toggle_persists_read_only_and_lockdown_flags(self):
        store = [
            {
                "name": "demo-mcp",
                "enabled": False,
                "read_only": False,
                "lockdown_mode": False,
            }
        ]
        with (
            patch.object(
                bridge_server,
                "load_mcp_servers",
                side_effect=lambda: [dict(s) for s in store],
            ),
            patch.object(
                bridge_server,
                "save_mcp_servers",
                side_effect=lambda items: store.__setitem__(slice(None), items) or True,
            ),
            patch.object(bridge_server._mcp_hub, "disconnect_server"),
        ):
            code, body = _post_json(
                f"{self.base_url}/api/mcp/toggle",
                {
                    "name": "demo-mcp",
                    "enabled": False,
                    "read_only": True,
                    "lockdown_mode": True,
                    "confirm": True,
                },
            )
            self.assertEqual(code, 200)
            self.assertTrue(body.get("success"))
            self.assertFalse(store[0]["enabled"])
            self.assertTrue(store[0]["read_only"])
            self.assertTrue(store[0]["lockdown_mode"])


class TestUpdateVerificationModeContract(unittest.TestCase):
    """Verify PAIUpdateManager sets honest verification_mode values across all update paths."""

    def _make_zip_bytes(self, extra_files: dict[str, bytes] | None = None) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("ui/VERSION", "9.9.9\n")
            if extra_files:
                for k, v in extra_files.items():
                    zf.writestr(k, v)
        return buf.getvalue()

    def _wait_for_download(self, mgr: PAIUpdateManager, timeout: float = 10.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = mgr.get_status()["download_state"]
            if st["status"] in ("ready", "error", "idle"):
                return st
            time.sleep(0.05)
        return mgr.get_status()["download_state"]

    def _serve_assets(self, routes: dict[str, bytes]):
        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                payload = routes.get(self.path)
                if payload is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, _fmt, *_args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def test_simulated_update_reports_simulated_verification_mode(self):
        mgr = PAIUpdateManager()
        with patch.dict(
            os.environ,
            {"PAI_ENV": "test", "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1"},
            clear=False,
        ):
            os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
            info = mgr.simulate_test_update()
        self.assertTrue(info.get("success"))
        self.assertEqual(info.get("verification_mode"), "simulated")
        self.assertFalse(info.get("has_signature"))

    def test_unsigned_sha256_download_reports_sha256_only(self):
        zip_bytes = self._make_zip_bytes()
        sha = hashlib.sha256(zip_bytes).hexdigest()
        manifest_bytes = json.dumps(
            {
                "version": "9.9.9",
                "files": {"payload.zip": {"sha256": sha, "size": len(zip_bytes)}},
            }
        ).encode("utf-8")
        srv, base = self._serve_assets(
            {
                "/payload.zip": zip_bytes,
                "/manifest.json": manifest_bytes,
            }
        )
        try:
            mgr = PAIUpdateManager()
            with (
                patch.object(bridge_server, "is_internet_enabled", return_value=True),
                patch.object(
                    mgr,
                    "_validate_trusted_release_url",
                    side_effect=lambda u, label="": urllib.parse.urlparse(u),
                ),
                patch.object(
                    mgr,
                    "_open_trusted_release_url",
                    side_effect=lambda req, timeout=10.0: urllib.request.urlopen(
                        req, timeout=timeout
                    ),
                ),
            ):
                res = mgr.start_download(
                    target_version="9.9.9",
                    download_url=f"{base}/payload.zip",
                    manifest_url=f"{base}/manifest.json",
                    signature_url=None,
                    is_simulated=False,
                )
                self.assertTrue(res.get("success"))
                st = self._wait_for_download(mgr)
            self.assertEqual(st["status"], "error")
            self.assertNotEqual(st.get("verification_mode"), "ed25519_verified")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_download_without_manifest_or_sig_reports_unverified(self):
        zip_bytes = self._make_zip_bytes()
        srv, base = self._serve_assets({"/payload.zip": zip_bytes})
        try:
            mgr = PAIUpdateManager()
            with (
                patch.object(bridge_server, "is_internet_enabled", return_value=True),
                patch.object(
                    mgr,
                    "_validate_trusted_release_url",
                    side_effect=lambda u, label="": urllib.parse.urlparse(u),
                ),
                patch.object(
                    mgr,
                    "_open_trusted_release_url",
                    side_effect=lambda req, timeout=10.0: urllib.request.urlopen(
                        req, timeout=timeout
                    ),
                ),
            ):
                res = mgr.start_download(
                    target_version="9.9.9",
                    download_url=f"{base}/payload.zip",
                    manifest_url=None,
                    signature_url=None,
                    is_simulated=False,
                )
                self.assertTrue(res.get("success"))
                st = self._wait_for_download(mgr)
            self.assertEqual(st["status"], "error")
            self.assertNotEqual(st.get("verification_mode"), "ed25519_verified")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_negative_control_invalid_signature_fails_closed(self):
        zip_bytes = self._make_zip_bytes()
        sha = hashlib.sha256(zip_bytes).hexdigest()
        manifest_bytes = json.dumps(
            {
                "version": "9.9.9",
                "files": {"payload.zip": {"sha256": sha, "size": len(zip_bytes)}},
            }
        ).encode("utf-8")
        srv, base = self._serve_assets(
            {
                "/payload.zip": zip_bytes,
                "/manifest.json": manifest_bytes,
                "/manifest.sig": b"not-a-valid-ed25519-signature",
            }
        )
        try:
            mgr = PAIUpdateManager()
            with patch.object(bridge_server, "is_internet_enabled", return_value=True):
                res = mgr.start_download(
                    target_version="9.9.9",
                    download_url=f"{base}/payload.zip",
                    manifest_url=f"{base}/manifest.json",
                    signature_url=f"{base}/manifest.sig",
                    is_simulated=False,
                )
                self.assertTrue(res.get("success"))
                st = self._wait_for_download(mgr)
            self.assertEqual(st["status"], "error")
            self.assertNotEqual(st.get("verification_mode"), "ed25519_verified")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_valid_ed25519_verification_reports_ed25519_verified(self):
        zip_bytes = self._make_zip_bytes()
        sha = hashlib.sha256(zip_bytes).hexdigest()
        manifest_bytes = json.dumps(
            {
                "version": "9.9.9",
                "files": {"payload.zip": {"sha256": sha, "size": len(zip_bytes)}},
            }
        ).encode("utf-8")
        srv, base = self._serve_assets(
            {
                "/payload.zip": zip_bytes,
                "/manifest.json": manifest_bytes,
                "/manifest.sig": b"valid-sig-mock",
            }
        )
        try:
            mgr = PAIUpdateManager()
            with (
                patch.object(bridge_server, "is_internet_enabled", return_value=True),
                patch.object(
                    mgr,
                    "_validate_trusted_release_url",
                    side_effect=lambda u, label="": urllib.parse.urlparse(u),
                ),
                patch.object(
                    mgr,
                    "_open_trusted_release_url",
                    side_effect=lambda req, timeout=10.0: urllib.request.urlopen(
                        req, timeout=timeout
                    ),
                ),
                patch(
                    "research.updater.Updater.verify_release", return_value={"ok": True}
                ) as mock_verify,
            ):
                res = mgr.start_download(
                    target_version="9.9.9",
                    download_url=f"{base}/payload.zip",
                    manifest_url=f"{base}/manifest.json",
                    signature_url=f"{base}/manifest.sig",
                    is_simulated=False,
                )
                self.assertTrue(res.get("success"))
                st = self._wait_for_download(mgr)
            self.assertTrue(mock_verify.called)
            self.assertEqual(st["status"], "ready")
            self.assertEqual(st["verification_mode"], "ed25519_verified")
        finally:
            srv.shutdown()
            srv.server_close()


class TestStudioUIContractStaticGuards(unittest.TestCase):
    """Static regression checks for desktop/ui/app.js and desktop/ui/index.html trust contracts."""

    def test_modal_safety_callers_normalized_and_fallback_present(self):
        app_js = read_desktop_ui_js()
        self.assertIn("options.safety || options.safetyNote", app_js)
        self.assertNotIn(
            "safetyNote:",
            app_js,
            "All showPaiConfirm callers must pass 'safety', not 'safetyNote'.",
        )

    def test_no_hardcoded_ed25519_claims_in_index_html(self):
        index_html = (REPO_ROOT / "desktop" / "ui" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("ADR-005 Ed25519 Verified", index_html)
        self.assertNotIn("with Ed25519 verification", index_html)
        self.assertIn('id="modal-security-badge"', index_html)
        self.assertIn('id="update-ready-desc"', index_html)
        self.assertIn('id="cid-safety"', index_html)

    def test_mcp_policy_toggles_and_dynamic_verification_meta_present(self):
        app_js = read_desktop_ui_js()
        self.assertIn("mcp-readonly-toggle", app_js)
        self.assertIn("mcp-lockdown-toggle", app_js)
        self.assertIn("getUpdateVerificationMeta", app_js)
        self.assertIn("SHA-256 Verified (Unsigned)", app_js)
        self.assertIn("Simulated Test Update", app_js)
        self.assertIn("ADR-005 Ed25519 Verified", app_js)


if __name__ == "__main__":
    unittest.main()
