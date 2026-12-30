#!/usr/bin/env python3
"""Unit and negative-control tests for /api/team/para_memory CRUD and pause gating."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from desktop import bridge_server
from desktop.bridge import handler as bridge_handler
from research.office_control_plane import OfficeControlPlane


def _build_synthetic_secret() -> str:
    """Assemble a synthetic token dynamically so static secret scanners stay clean."""
    return "".join(["ghp", "_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"])


def _http_json(
    port: int,
    method: str,
    path: str,
    token: str,
    payload: dict | None = None,
) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "X-HUGUR-Token": token,
            "X-PAI-Token": token,
        }
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip() else {}
    finally:
        conn.close()


class TestTeamParaMemoryHandler(unittest.TestCase):
    """Covers /api/team/para_memory list/save/update/delete/context, pause gating, and negative controls."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.token = "test-para-memory-token-0123456789abcdef"
        self.office = OfficeControlPlane(office_dir=self.tmp_dir / "virtual_office")
        self._prev_memory_enabled = bridge_server.is_memory_enabled()
        bridge_server.set_memory_enabled(True)
        self._patches = [
            mock.patch.dict(
                os.environ,
                {
                    "PAI_CONFIG_DIR": str(self.tmp_dir),
                    "HUGUR_CONFIG_DIR": str(self.tmp_dir),
                },
            ),
            mock.patch.object(bridge_server, "PAI_BRIDGE_TOKEN", self.token),
            mock.patch.object(bridge_server, "HUGUR_BRIDGE_TOKEN", self.token),
            mock.patch.object(bridge_handler, "_office_control", self.office),
        ]
        for p in self._patches:
            p.start()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self) -> None:
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        self.thread.join(timeout=3.0)
        for p in reversed(self._patches):
            try:
                p.stop()
            except Exception:
                pass
        bridge_server.set_memory_enabled(self._prev_memory_enabled)
        self._tmp.cleanup()

    def _post_para(self, payload: dict) -> tuple[int, dict]:
        return _http_json(
            self.port, "POST", "/api/team/para_memory", self.token, payload
        )

    def test_crud_save_list_update_and_delete_across_categories(self) -> None:
        status, data = self._post_para(
            {
                "action": "save",
                "category": "projects",
                "key": "release-cadence",
                "content": "Ship weekly on Thursdays after CI green.",
            }
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertTrue(data["memory_enabled"])
        self.assertFalse(data["paused"])
        matches = [
            e
            for e in data["entries"]
            if e["category"] == "projects" and e["key"] == "release-cadence"
        ]
        self.assertEqual(len(matches), 1)

        # Update content and move category from projects -> areas
        status, updated = self._post_para(
            {
                "action": "update",
                "old_category": "projects",
                "old_key": "release-cadence",
                "category": "areas",
                "key": "release-policy",
                "content": "Ship bi-weekly after security audit.",
            }
        )
        self.assertEqual(status, 200)
        self.assertTrue(updated["success"])
        old_matches = [e for e in updated["entries"] if e["key"] == "release-cadence"]
        new_matches = [
            e
            for e in updated["entries"]
            if e["category"] == "areas" and e["key"] == "release-policy"
        ]
        self.assertEqual(old_matches, [])
        self.assertEqual(len(new_matches), 1)
        self.assertIn("bi-weekly", new_matches[0]["content"])

        # Delete entry
        status, deleted = self._post_para(
            {
                "action": "delete",
                "category": "areas",
                "key": "release-policy",
            }
        )
        self.assertEqual(status, 200)
        self.assertTrue(deleted["success"])
        self.assertTrue(deleted["deleted"])
        self.assertEqual(
            [e for e in deleted["entries"] if e["key"] == "release-policy"], []
        )

    def test_tacit_and_daily_line_update_and_delete(self) -> None:
        status, saved = self._post_para(
            {
                "action": "save",
                "category": "tacit",
                "key": "code-style",
                "content": "Prefer explicit error messages over silent catches.",
            }
        )
        self.assertEqual(status, 200)
        tacit_matches = [
            e
            for e in saved["entries"]
            if e["category"] == "tacit" and "silent catches" in e["content"]
        ]
        self.assertEqual(len(tacit_matches), 1)
        entry = tacit_matches[0]
        raw_line = entry.get("raw_line", "")
        self.assertTrue(raw_line)

        status, updated = self._post_para(
            {
                "action": "update",
                "old_category": "tacit",
                "old_key": entry["key"],
                "old_raw_line": raw_line,
                "category": "tacit",
                "key": entry["key"],
                "content": "Always show inline error banner and toast on failure.",
            }
        )
        self.assertEqual(status, 200)
        updated_matches = [
            e
            for e in updated["entries"]
            if e["category"] == "tacit" and "inline error banner" in e["content"]
        ]
        self.assertEqual(len(updated_matches), 1)

        status, deleted = self._post_para(
            {
                "action": "delete",
                "category": "tacit",
                "key": updated_matches[0]["key"],
                "raw_line": updated_matches[0].get("raw_line", ""),
            }
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [e for e in deleted["entries"] if "inline error banner" in e["content"]],
            [],
        )

    def test_global_memory_pause_blocks_automatic_reads_and_writes(self) -> None:
        self._post_para(
            {
                "action": "save",
                "category": "resources",
                "key": "api-guide",
                "content": "Internal REST conventions.",
            }
        )

        # Active state returns context
        status, ctx_active = self._post_para(
            {"action": "context", "project_name": "api-guide"}
        )
        self.assertEqual(status, 200)
        self.assertFalse(ctx_active["paused"])

        # Pause global memory
        bridge_server.set_memory_enabled(False)

        # Automatic context read is blocked
        status, ctx_paused = self._post_para(
            {"action": "context", "project_name": "api-guide"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(ctx_paused["paused"])
        self.assertTrue(ctx_paused["blocked"])
        self.assertEqual(ctx_paused["context"], "")

        # Automatic list read is blocked
        status, auto_list = self._post_para({"action": "list", "automatic": True})
        self.assertEqual(status, 200)
        self.assertTrue(auto_list["paused"])
        self.assertTrue(auto_list["blocked"])
        self.assertEqual(auto_list["entries"], [])

        # Automatic write is blocked with HTTP 409
        status, auto_save = self._post_para(
            {
                "action": "save",
                "category": "projects",
                "key": "auto-note",
                "content": "Auto-captured note.",
                "source": "agent",
            }
        )
        self.assertEqual(status, 409)
        self.assertFalse(auto_save["success"])
        self.assertTrue(auto_save["paused"])
        self.assertTrue(auto_save["blocked"])

        # Manual inspection and manual edit still work while paused
        status, manual_list = self._post_para({"action": "list"})
        self.assertEqual(status, 200)
        self.assertTrue(manual_list["paused"])
        self.assertTrue(
            any(
                e["category"] == "resources" and e["key"] == "api-guide"
                for e in manual_list["entries"]
            )
        )

    def test_negative_controls_reject_secrets_traversal_and_symlinks(self) -> None:
        # Secret rejection
        status, secret_res = self._post_para(
            {
                "action": "save",
                "category": "projects",
                "key": "leaked-key",
                "content": f"Token is {_build_synthetic_secret()}",
            }
        )
        self.assertEqual(status, 400)
        self.assertFalse(secret_res["success"])

        # Invalid category rejection
        status, bad_cat = self._post_para(
            {
                "action": "save",
                "category": "../escape",
                "key": "note",
                "content": "Should fail.",
            }
        )
        self.assertEqual(status, 400)
        self.assertFalse(bad_cat["success"])

        # Symlink target rejection on delete/update
        outside = self.tmp_dir / "outside_dir"
        outside.mkdir(parents=True, exist_ok=True)
        outside_file = outside / "secret.txt"
        outside_file.write_text("DO NOT TOUCH", encoding="utf-8")
        self.office.para.ensure_structure()
        symlink_path = self.office.para.life_dir / "projects" / "linked-note"
        try:
            os.symlink(outside, symlink_path, target_is_directory=True)
        except OSError:
            self.skipTest("Symlinks not supported in this environment")

        status, del_sym = self._post_para(
            {
                "action": "delete",
                "category": "projects",
                "key": "linked-note",
            }
        )
        self.assertIn(status, (400, 403))
        self.assertFalse(del_sym["success"])
        self.assertTrue(outside_file.exists())
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "DO NOT TOUCH")


if __name__ == "__main__":
    unittest.main()
