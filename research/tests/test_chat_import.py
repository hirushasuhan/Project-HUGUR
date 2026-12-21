"""Unit, HTTP integration, and negative-control tests for Guided Chat Import (T110)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_DIR = REPO_ROOT / "research"
DESKTOP_DIR = REPO_ROOT / "desktop"
for _p in (str(REPO_ROOT), str(RESEARCH_DIR), str(DESKTOP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bridge_server  # noqa: E402


def _make_chatgpt_branched_session(session_id: str = "cgpt_branch_1") -> dict:
    """Builds a ChatGPT conversations.json entry with a null root, empty system node, and 2 branches."""
    return {
        "id": session_id,
        "title": "Debug Python async deadlock",
        "create_time": 1730000000.0,
        "update_time": 1730000600.0,
        "current_node": "a2_main",
        "mapping": {
            "root_sentinel": {
                "id": "root_sentinel",
                "message": None,
                "parent": None,
                "children": ["sys_placeholder"],
            },
            "sys_placeholder": {
                "id": "sys_placeholder",
                "message": {
                    "id": "sys_placeholder",
                    "author": {"role": "system"},
                    "content": {"content_type": "text", "parts": [""]},
                    "metadata": {"is_visually_hidden_from_conversation": True},
                },
                "parent": "root_sentinel",
                "children": ["u1"],
            },
            "u1": {
                "id": "u1",
                "message": {
                    "id": "u1",
                    "author": {"role": "user"},
                    "create_time": 1730000100.0,
                    "content": {
                        "content_type": "text",
                        "parts": ["Why does asyncio.Lock deadlock across threads?"],
                    },
                },
                "parent": "sys_placeholder",
                "children": ["a1"],
            },
            "a1": {
                "id": "a1",
                "message": {
                    "id": "a1",
                    "author": {"role": "assistant"},
                    "create_time": 1730000120.0,
                    "content": {
                        "content_type": "text",
                        "parts": [
                            "asyncio.Lock is not thread-safe and must only be awaited on its owning loop."
                        ],
                    },
                },
                "parent": "u1",
                "children": ["u2_main", "u2_alt"],
            },
            "u2_main": {
                "id": "u2_main",
                "message": {
                    "id": "u2_main",
                    "author": {"role": "user"},
                    "create_time": 1730000200.0,
                    "content": {
                        "content_type": "text",
                        "parts": ["Show me the fix using loop.call_soon_threadsafe."],
                    },
                },
                "parent": "a1",
                "children": ["a2_main"],
            },
            "a2_main": {
                "id": "a2_main",
                "message": {
                    "id": "a2_main",
                    "author": {"role": "assistant"},
                    "create_time": 1730000240.0,
                    "content": {
                        "content_type": "text",
                        "parts": [
                            "Schedule coroutines from worker threads with asyncio.run_coroutine_threadsafe."
                        ],
                    },
                },
                "parent": "u2_main",
                "children": [],
            },
            "u2_alt": {
                "id": "u2_alt",
                "message": {
                    "id": "u2_alt",
                    "author": {"role": "user"},
                    "create_time": 1730000300.0,
                    "content": {
                        "content_type": "text",
                        "parts": ["What about using a queue instead of a lock?"],
                    },
                },
                "parent": "a1",
                "children": ["a2_alt"],
            },
            "a2_alt": {
                "id": "a2_alt",
                "message": {
                    "id": "a2_alt",
                    "author": {"role": "assistant"},
                    "create_time": 1730000340.0,
                    "content": {
                        "content_type": "text",
                        "parts": [
                            "A thread-safe janus or queue.Queue decouples producers cleanly."
                        ],
                    },
                },
                "parent": "u2_alt",
                "children": [],
            },
        },
    }


def _make_open_webui_branched_session(session_id: str = "owui_1") -> dict:
    return {
        "id": session_id,
        "title": "Rust borrow checker notes",
        "created_at": 1730001000,
        "updated_at": 1730001500,
        "chat": {
            "title": "Rust borrow checker notes",
            "history": {
                "currentId": "m2",
                "messages": {
                    "m1": {
                        "id": "m1",
                        "parentId": None,
                        "childrenIds": ["m2", "m3"],
                        "role": "user",
                        "content": "Explain NLL in Rust.",
                        "timestamp": 1730001010,
                    },
                    "m2": {
                        "id": "m2",
                        "parentId": "m1",
                        "childrenIds": [],
                        "role": "assistant",
                        "content": "Non-lexical lifetimes end borrows at last use rather than scope end.",
                        "timestamp": 1730001020,
                    },
                    "m3": {
                        "id": "m3",
                        "parentId": "m1",
                        "childrenIds": [],
                        "role": "assistant",
                        "content": "Alternative explanation: NLL tracks control-flow liveness precisely.",
                        "timestamp": 1730001030,
                    },
                },
            },
        },
    }


class TestChatImportEndpoint(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = Path(self._tmp.name)
        bridge_server._chat_job_manager.invalidate_session_cache()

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
        bridge_server._chat_job_manager.sessions_dir = self._orig_sessions_dir
        bridge_server._chat_job_manager.invalidate_session_cache()
        self._tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        payload: object = None,
        *,
        include_token: bool = True,
        raw_body: bytes | None = None,
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }
        if include_token:
            headers["X-HUGUR-Token"] = bridge_server.HUGUR_BRIDGE_TOKEN
        if raw_body is not None:
            body_bytes = raw_body
        elif payload is not None:
            body_bytes = json.dumps(payload).encode("utf-8")
        else:
            body_bytes = b""
        conn.request(method, path, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            data = {"raw": raw}
        return resp.status, data

    def test_import_hugur_single_and_v1_backup_restores_metadata_and_messages(
        self,
    ) -> None:
        session_payload = {
            "id": "hugur_restored_1",
            "title": "SQLite WAL tuning",
            "createdAt": "2026-10-01T10:00:00Z",
            "updatedAt": "2026-10-01T11:30:00Z",
            "pinned": True,
            "titleEdited": True,
            "messages": [
                {"role": "user", "text": "How do I enable WAL mode in SQLite?"},
                {"role": "assistant", "text": "Run PRAGMA journal_mode=WAL;"},
            ],
        }
        status, data = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "skip", "sessions": [session_payload]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["imported_count"], 1)
        self.assertEqual(data["skipped_count"], 0)

        flat_path = Path(self._tmp.name) / "hugur_restored_1.json"
        dag_path = Path(self._tmp.name) / "hugur_restored_1_dag.json"
        self.assertTrue(flat_path.is_file())
        self.assertTrue(dag_path.is_file())

        flat = json.loads(flat_path.read_text(encoding="utf-8"))
        self.assertEqual(flat["title"], "SQLite WAL tuning")
        self.assertTrue(flat["pinned"])
        self.assertEqual(flat["createdAt"], "2026-10-01T10:00:00Z")
        self.assertEqual(len(flat["messages"]), 2)
        self.assertEqual(flat["messages"][0]["role"], "user")
        self.assertEqual(flat["messages"][1]["text"], "Run PRAGMA journal_mode=WAL;")

    def test_import_chatgpt_preserves_branches_and_skips_folders_and_empty_system(
        self,
    ) -> None:
        folder_node = {"id": "folder_1", "type": "folder", "title": "Work Folder"}
        cgpt_chat = _make_chatgpt_branched_session("cgpt_async_1")
        status, data = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "skip", "sessions": [folder_node, cgpt_chat]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["imported_count"], 1)
        self.assertEqual(data["imported"][0]["branch_count"], 2)
        self.assertEqual(data["imported"][0]["message_count"], 4)

        # Verify GET /api/sessions/<id>/dag exposes both branches and no empty system turns
        dag_status, dag_resp = self._request("GET", "/api/sessions/cgpt_async_1/dag")
        self.assertEqual(dag_status, 200)
        self.assertTrue(dag_resp["success"])
        self.assertGreaterEqual(len(dag_resp["branches"]), 2)
        active_texts = [t["content"] for t in dag_resp["active_path"]]
        self.assertEqual(len(active_texts), 4)
        self.assertNotIn("", active_texts)
        self.assertIn("asyncio.run_coroutine_threadsafe", active_texts[-1])

    def test_import_open_webui_tree_preserves_branches(self) -> None:
        owui = _make_open_webui_branched_session("owui_rust_1")
        status, data = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "skip", "sessions": [owui]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["imported_count"], 1)
        self.assertGreaterEqual(data["imported"][0]["branch_count"], 2)

        dag_status, dag_resp = self._request("GET", "/api/sessions/owui_rust_1/dag")
        self.assertEqual(dag_status, 200)
        self.assertGreaterEqual(len(dag_resp["branches"]), 2)

    def test_duplicate_conflict_modes_skip_keep_both_overwrite(self) -> None:
        base_chat = {
            "id": "dup_session_1",
            "title": "Original Title",
            "messages": [{"role": "user", "text": "Original message"}],
        }
        s1, _ = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "skip", "sessions": [base_chat]},
        )
        self.assertEqual(s1, 200)

        updated_chat = {
            "id": "dup_session_1",
            "title": "Updated Title",
            "messages": [{"role": "user", "text": "Updated message"}],
        }

        # 1. Skip
        s_skip, d_skip = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "skip", "sessions": [updated_chat]},
        )
        self.assertEqual(s_skip, 200)
        self.assertEqual(d_skip["imported_count"], 0)
        self.assertEqual(d_skip["skipped_count"], 1)
        flat_after_skip = json.loads(
            (Path(self._tmp.name) / "dup_session_1.json").read_text(encoding="utf-8")
        )
        self.assertEqual(flat_after_skip["title"], "Original Title")

        # 2. Keep both
        s_both, d_both = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "keep_both", "sessions": [updated_chat]},
        )
        self.assertEqual(s_both, 200)
        self.assertEqual(d_both["imported_count"], 1)
        copy_id = d_both["imported"][0]["id"]
        self.assertNotEqual(copy_id, "dup_session_1")
        self.assertTrue((Path(self._tmp.name) / f"{copy_id}.json").is_file())
        flat_orig = json.loads(
            (Path(self._tmp.name) / "dup_session_1.json").read_text(encoding="utf-8")
        )
        self.assertEqual(flat_orig["title"], "Original Title")

        # 3. Overwrite
        s_ow, d_ow = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "overwrite", "sessions": [updated_chat]},
        )
        self.assertEqual(s_ow, 200)
        self.assertEqual(d_ow["imported_count"], 1)
        flat_after_ow = json.loads(
            (Path(self._tmp.name) / "dup_session_1.json").read_text(encoding="utf-8")
        )
        self.assertEqual(flat_after_ow["title"], "Updated Title")
        self.assertEqual(flat_after_ow["messages"][0]["text"], "Updated message")

    def test_negative_controls_reject_traversal_malformed_unauth_and_secrets(
        self,
    ) -> None:
        # 1. Missing API token rejected (401/403)
        unauth_status, _ = self._request(
            "POST",
            "/api/sessions/import",
            {"conflict_mode": "skip", "sessions": [{"id": "s1", "messages": []}]},
            include_token=False,
        )
        self.assertIn(unauth_status, (401, 403))

        # 2. Malformed JSON rejected (400)
        malformed_status, _ = self._request(
            "POST", "/api/sessions/import", raw_body=b"{not valid json"
        )
        self.assertEqual(malformed_status, 400)

        # 3. Path-traversal session IDs rejected fail-closed (400) with zero files written
        for bad_id in ("../escape", "sub/dir", "sub\\dir", "bad\x00id"):
            st, resp = self._request(
                "POST",
                "/api/sessions/import",
                {
                    "conflict_mode": "skip",
                    "sessions": [
                        {
                            "id": bad_id,
                            "title": "Evil",
                            "messages": [{"role": "user", "text": "hi"}],
                        }
                    ],
                },
            )
            self.assertEqual(st, 400, f"Expected 400 for bad session ID {bad_id!r}")
            self.assertFalse(resp.get("success", True))
        self.assertEqual(list(Path(self._tmp.name).iterdir()), [])

        # 4. Invalid conflict_mode rejected (400)
        bad_mode_st, _ = self._request(
            "POST",
            "/api/sessions/import",
            {
                "conflict_mode": "clobber_all",
                "sessions": [{"id": "s1", "messages": []}],
            },
        )
        self.assertEqual(bad_mode_st, 400)

        # 5. Secret-bearing imported turn blocked fail-closed by ConversationDAG (T48)
        fake_secret = "".join(["sk-", "proj-", "ABCDEF1234567890abcdef1234567890"])
        sec_st, sec_resp = self._request(
            "POST",
            "/api/sessions/import",
            {
                "conflict_mode": "skip",
                "sessions": [
                    {
                        "id": "secret_session_1",
                        "title": "Secret Test",
                        "messages": [
                            {"role": "user", "text": f"My key is {fake_secret}"}
                        ],
                    }
                ],
            },
        )
        self.assertEqual(sec_st, 400)
        self.assertEqual(sec_resp.get("imported_count"), 0)
        self.assertEqual(sec_resp.get("error_count"), 1)
        self.assertFalse((Path(self._tmp.name) / "secret_session_1.json").is_file())


if __name__ == "__main__":
    unittest.main()
