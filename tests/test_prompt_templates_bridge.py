"""Backend and security negative-control tests for the Prompt Template Library routes."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402
import desktop.workspace_guard as workspace_guard  # noqa: E402


class TestPromptTemplatesBridge(unittest.TestCase):
    """End-to-end HTTP and security negative-control tests for /api/prompts*."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name).resolve()
        self.pai_dir = self.root / "pai_state"
        self.pai_dir.mkdir(parents=True, exist_ok=True)
        self.ws_dir = self.root / "registered_ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.unregistered_dir = self.root / "unregistered_ws"
        self.unregistered_dir.mkdir(parents=True, exist_ok=True)

        self.token = "test-prompt-bridge-token-123456"
        self.store = bridge_server.PromptTemplateStore()

        self._patches = [
            mock.patch.object(bridge_server, "PAI_BRIDGE_TOKEN", self.token),
            mock.patch.object(
                bridge_server, "_pai_state_dir", return_value=self.pai_dir
            ),
            mock.patch.object(bridge_server, "_prompt_template_store", self.store),
            mock.patch.object(
                workspace_guard,
                "collect_registered_workspace_roots",
                return_value=[self.ws_dir],
            ),
            mock.patch.object(
                bridge_server,
                "load_projects_data",
                return_value={"projects": [{"path": str(self.ws_dir)}]},
            ),
        ]
        for p in self._patches:
            p.start()

        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        for p in reversed(self._patches):
            p.stop()
        self._tmpdir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        include_token: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if include_token:
            headers["X-PAI-Token"] = self.token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read().decode("utf-8")
                return resp.status, json.loads(body)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"raw": body}
            return exc.code, parsed

    def test_unauthenticated_requests_rejected_403(self) -> None:
        status, _ = self._request("GET", "/api/prompts", include_token=False)
        self.assertEqual(status, 403)
        status, _ = self._request(
            "POST",
            "/api/prompts",
            {"command": "review", "title": "Review", "content": "Check this"},
            include_token=False,
        )
        self.assertEqual(status, 403)

    def test_global_crud_and_validation(self) -> None:
        # Initially empty
        status, data = self._request("GET", "/api/prompts")
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["prompts"], [])
        self.assertIn("user_name", data)

        # Create global template
        status, created = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "/Code-Review",
                "title": "Code Review",
                "description": "Review pasted code",
                "category": "Code",
                "content": "Review:\n{{CLIPBOARD}}\nFocus: {{focus | textarea:required}}",
                "scope": "global",
            },
        )
        self.assertEqual(status, 201)
        self.assertTrue(created["success"])
        tpl = created["prompt"]
        self.assertEqual(tpl["command"], "/code-review")
        self.assertEqual(tpl["scope"], "global")
        self.assertTrue((self.pai_dir / "prompt_templates.json").is_file())

        # Duplicate command rejected with 409
        status, dup = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "code-review",
                "title": "Duplicate",
                "content": "Dup",
                "scope": "global",
            },
        )
        self.assertEqual(status, 409)
        self.assertFalse(dup["success"])

        # Update existing template by id
        status, updated = self._request(
            "POST",
            "/api/prompts",
            {
                "id": tpl["id"],
                "command": "code-review",
                "title": "Code Review v2",
                "category": "Engineering",
                "content": "Updated body",
                "scope": "global",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["prompt"]["title"], "Code Review v2")

        # Invalid command (no valid slug characters) rejected with 400
        status, bad = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "!!!",
                "title": "Bad",
                "content": "Hello",
                "scope": "global",
            },
        )
        self.assertEqual(status, 400)
        self.assertFalse(bad["success"])

        # Oversized content (> 64 KiB) rejected with 400
        status, big = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "huge",
                "title": "Huge",
                "content": "a" * (65 * 1024),
                "scope": "global",
            },
        )
        self.assertEqual(status, 400)
        self.assertFalse(big["success"])

        # Delete template
        status, deleted = self._request(
            "POST",
            "/api/prompts/delete",
            {"id": tpl["id"], "scope": "global"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(deleted["success"])

        # Deleting again returns 404
        status, missing = self._request(
            "POST",
            "/api/prompts/delete",
            {"id": tpl["id"], "scope": "global"},
        )
        self.assertEqual(status, 404)
        self.assertFalse(missing["success"])

    def test_workspace_scoped_templates_and_unregistered_rejection(self) -> None:
        # Unregistered workspace rejected with 403 on GET and POST
        unreg_q = urllib.parse.quote(str(self.unregistered_dir), safe="")
        status, _ = self._request("GET", f"/api/prompts?project_path={unreg_q}")
        self.assertEqual(status, 403)

        status, _ = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "deploy-check",
                "title": "Deploy Check",
                "content": "Verify release",
                "scope": "workspace",
                "project_path": str(self.unregistered_dir),
            },
        )
        self.assertEqual(status, 403)

        # Registered workspace succeeds and writes .hugur/prompt_templates.json
        status, created = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "deploy-check",
                "title": "Deploy Check",
                "content": "Verify {{WORKSPACE_PATH}}",
                "scope": "workspace",
                "project_path": str(self.ws_dir),
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["prompt"]["scope"], "workspace")
        ws_store_file = self.ws_dir / ".hugur" / "prompt_templates.json"
        self.assertTrue(ws_store_file.is_file())

        # Listing with registered project_path returns workspace template
        reg_q = urllib.parse.quote(str(self.ws_dir), safe="")
        status, listed = self._request("GET", f"/api/prompts?project_path={reg_q}")
        self.assertEqual(status, 200)
        cmds = [t["command"] for t in listed["prompts"]]
        self.assertIn("/deploy-check", cmds)

    def test_symlinked_workspace_prompt_file_rejected(self) -> None:
        hugur_dir = self.ws_dir / ".hugur"
        hugur_dir.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside_secret.json"
        outside.write_text("[]", encoding="utf-8")
        symlink_path = hugur_dir / "prompt_templates.json"
        try:
            os.symlink(outside, symlink_path)
        except OSError:
            self.skipTest("Symlinks not supported in this environment")

        status, resp = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "symlink-attempt",
                "title": "Symlink Attempt",
                "content": "Should fail",
                "scope": "workspace",
                "project_path": str(self.ws_dir),
            },
        )
        self.assertEqual(status, 403)
        self.assertFalse(resp["success"])

    def test_open_webui_json_import_deduplicates_and_rejects_invalid(self) -> None:
        # Seed one existing template
        status, _ = self._request(
            "POST",
            "/api/prompts",
            {
                "command": "review",
                "title": "Existing Review",
                "content": "Existing content",
                "scope": "global",
            },
        )
        self.assertEqual(status, 201)

        # Import Open WebUI style array containing one duplicate and one new item
        status, imported = self._request(
            "POST",
            "/api/prompts/import",
            {
                "scope": "global",
                "prompts": [
                    {
                        "command": "/review",
                        "title": "Duplicate Review",
                        "content": "Should be skipped",
                    },
                    {
                        "command": "/summarize",
                        "title": "Summarize Notes",
                        "content": "Summarize:\n{{CLIPBOARD}}",
                    },
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(imported["success"])
        self.assertEqual(imported["imported"], 1)
        self.assertEqual(imported["skipped"], 1)

        status, listed = self._request("GET", "/api/prompts")
        self.assertEqual(status, 200)
        cmds = [t["command"] for t in listed["prompts"]]
        self.assertEqual(sorted(cmds), ["/review", "/summarize"])

        # Malformed import payload rejected with 400
        status, bad = self._request(
            "POST",
            "/api/prompts/import",
            {"scope": "global", "prompts": "not-a-list"},
        )
        self.assertEqual(status, 400)
        self.assertFalse(bad["success"])


if __name__ == "__main__":
    unittest.main()
