"""Unit and negative-control tests for ECC skills list and toggle bridge endpoints."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import desktop.bridge.controllers.skills_runtime as skills_runtime_controller
import desktop.bridge_server as bridge_server


class TestEccSkillsBridge(unittest.TestCase):
    """Verify /api/skills includes skill_prompt and /api/skills/toggle persists ECC state."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_token = bridge_server.PAI_BRIDGE_TOKEN
        self._orig_hugur_token = getattr(bridge_server, "HUGUR_BRIDGE_TOKEN", None)
        self._token = "test-ecc-bridge-token"
        bridge_server.PAI_BRIDGE_TOKEN = self._token
        if hasattr(bridge_server, "HUGUR_BRIDGE_TOKEN"):
            bridge_server.HUGUR_BRIDGE_TOKEN = self._token
        # Also patch token on bridge.auth if present
        self._auth_patches = []
        try:
            import desktop.bridge.auth as bridge_auth

            for attr in ("PAI_BRIDGE_TOKEN", "HUGUR_BRIDGE_TOKEN"):
                if hasattr(bridge_auth, attr):
                    p = mock.patch.object(bridge_auth, attr, self._token)
                    p.start()
                    self._auth_patches.append(p)
        except Exception:
            pass

        self._plugins_path = Path(self._tmpdir.name) / "plugins.json"
        self._ecc_catalog = [
            {
                "id": "ecc_skill_accessibility",
                "slug": "accessibility",
                "name": "ECC: Accessibility",
                "category": "ECC Design",
                "description": "WCAG 2.2 AA design and audit.",
                "tags": ["ecc", "design", "accessibility"],
                "enabled": True,
                "trust_score": 100,
                "trust_badge": "VERIFIED",
                "skill_prompt": "# Accessibility (WCAG 2.2)\n\nEnsure 4.5:1 contrast.",
            }
        ]
        self._patches = [
            mock.patch.object(
                skills_runtime_controller,
                "get_plugins_config_path",
                return_value=self._plugins_path,
            ),
            mock.patch.object(
                skills_runtime_controller,
                "load_ecc_skills_catalog",
                return_value=self._ecc_catalog,
            ),
            mock.patch.object(
                skills_runtime_controller,
                "load_plugins_list",
                return_value=[],
            ),
        ]
        for p in self._patches:
            p.start()

        self._server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        try:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)
        finally:
            for p in reversed(self._patches):
                p.stop()
            for p in reversed(self._auth_patches):
                p.stop()
            bridge_server.PAI_BRIDGE_TOKEN = self._orig_token
            if self._orig_hugur_token is not None:
                bridge_server.HUGUR_BRIDGE_TOKEN = self._orig_hugur_token
            self._tmpdir.cleanup()

    def _request(
        self, method: str, path: str, body: dict | None = None
    ) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self._port}{path}"
        headers = {
            "X-PAI-Token": self._token,
            "X-HUGUR-Token": self._token,
            "Origin": f"http://127.0.0.1:{self._port}",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_skills_list_includes_skill_prompt_and_persisted_toggle_state(self) -> None:
        status, payload = self._request("GET", "/api/skills")
        self.assertEqual(status, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(len(payload["ecc_skills"]), 1)
        sk = payload["ecc_skills"][0]
        self.assertEqual(sk["id"], "ecc_skill_accessibility")
        self.assertTrue(sk["enabled"])
        self.assertIn("WCAG 2.2", sk["skill_prompt"])

        # Toggle ECC skill off via /api/skills/toggle
        t_status, t_payload = self._request(
            "POST",
            "/api/skills/toggle",
            {"skill": "ecc_skill_accessibility", "enabled": False},
        )
        self.assertEqual(t_status, 200)
        self.assertTrue(t_payload["success"])
        self.assertFalse(t_payload["enabled"])

        state_file = self._plugins_path.parent / "ecc_skills_state.json"
        self.assertTrue(state_file.is_file())
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertFalse(saved["ecc_skill_accessibility"])

        # Re-fetching /api/skills reflects persisted disabled state even if catalog default is True
        self._ecc_catalog[0]["enabled"] = True
        status2, payload2 = self._request("GET", "/api/skills")
        self.assertEqual(status2, 200)
        self.assertFalse(payload2["ecc_skills"][0]["enabled"])

    def test_negative_control_empty_skill_id_returns_400(self) -> None:
        status, payload = self._request(
            "POST", "/api/skills/toggle", {"skill": "   ", "enabled": False}
        )
        self.assertEqual(status, 400)
        self.assertFalse(payload["success"])

    def test_negative_control_symlink_state_file_fails_closed_500(self) -> None:
        outside = Path(self._tmpdir.name) / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        state_file = self._plugins_path.parent / "ecc_skills_state.json"
        orig_is_symlink = Path.is_symlink

        def _assert_fails_closed() -> None:
            status, payload = self._request(
                "POST",
                "/api/skills/toggle",
                {"skill": "ecc_skill_accessibility", "enabled": False},
            )
            self.assertEqual(status, 500)
            self.assertFalse(payload["success"])
            # In-memory state must remain untouched when persistence fails
            self.assertTrue(self._ecc_catalog[0]["enabled"])

        try:
            state_file.symlink_to(outside)
        except OSError:
            # Windows without symlink creation privilege (WinError 1314):
            # exercise the symlink guard via Path.is_symlink mock without skipping.
            with mock.patch.object(
                Path,
                "is_symlink",
                autospec=True,
                side_effect=lambda p: p == state_file or orig_is_symlink(p),
            ):
                _assert_fails_closed()
        else:
            _assert_fails_closed()


if __name__ == "__main__":
    unittest.main()
