"""Tests for full-stack Temporary Chat mode and session promotion (Threat T109).

Verifies:
1. Sync `/api/chat` with `ephemeral: true` writes zero session disk files and
   zero `_auto_memory_mgr` entries (explicit directives & implicit preferences).
2. Async `/api/chat/submit` with `ephemeral: true` writes zero session disk
   files and zero `_auto_memory_mgr` entries.
3. Aborted temporary jobs (`cancel_job` with `ephemeral=True` and partial text)
   write zero session disk files, whereas persistent aborted jobs still persist.
4. `POST /api/chat/sessions/promote` writes `{session_id}_dag.json`,
   `{session_id}_dag.wal.jsonl`, and `{session_id}.json`, preserving turn order,
   timestamps, and model metadata without duplicating user messages.
5. Negative controls: missing auth token (401), path-traversal `session_id`
   (400), non-list or oversized `messages` (400), and persistent non-regression.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_RESEARCH_DIR = _REPO_ROOT / "research"
if str(_RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(_RESEARCH_DIR))

from desktop import bridge_server  # noqa: E402


class _FakeAutoMemory:
    def __init__(self) -> None:
        self.saved: list[dict] = []

    def save(self, mem_type: str, key: str, content: str, source: str = "explicit"):
        rec = {"mem_type": mem_type, "key": key, "content": content, "source": source}
        self.saved.append(rec)

        class _Entry:
            def __init__(self, data: dict) -> None:
                self.__dict__.update(data)

        return _Entry(rec)


class TemporaryChatBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.sessions_dir = Path(self.tmpdir.name) / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = self.sessions_dir
        self.token = "test-temp-chat-token-0123456789"
        self.orig_token = bridge_server.PAI_BRIDGE_TOKEN
        bridge_server.PAI_BRIDGE_TOKEN = self.token

        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5.0)
        bridge_server._chat_job_manager.sessions_dir = self.orig_sessions_dir
        bridge_server.PAI_BRIDGE_TOKEN = self.orig_token
        self.tmpdir.cleanup()

    def _post_json(
        self, path: str, payload: dict, *, include_token: bool = True
    ) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {
            "Content-Type": "application/json",
            "Host": f"127.0.0.1:{self.port}",
        }
        if include_token:
            headers["X-HUGUR-Token"] = self.token
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8")
            try:
                body = json.loads(raw)
            except Exception:
                body = {"raw": raw}
            return err.code, body

    def test_sync_chat_ephemeral_skips_disk_persistence(self) -> None:
        sid = "temp_sync_001"
        fake_res = {
            "success": True,
            "response": "Ephemeral answer",
            "thinking": "",
            "model": "qwen2.5:7b",
        }
        with mock.patch.object(
            bridge_server.PAIBridgeHandler,
            "_execute_chat_pipeline_sync",
            return_value=fake_res,
        ):
            status, data = self._post_json(
                "/api/chat",
                {
                    "session_id": sid,
                    "prompt": "Secret temporary prompt",
                    "ephemeral": True,
                },
            )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        self.assertEqual(list(self.sessions_dir.iterdir()), [])

    def test_sync_chat_persistent_writes_session_disk(self) -> None:
        sid = "persist_sync_001"
        fake_res = {
            "success": True,
            "response": "Persistent answer",
            "thinking": "",
            "model": "qwen2.5:7b",
        }
        with mock.patch.object(
            bridge_server.PAIBridgeHandler,
            "_execute_chat_pipeline_sync",
            return_value=fake_res,
        ):
            status, data = self._post_json(
                "/api/chat",
                {
                    "session_id": sid,
                    "prompt": "Normal saved prompt",
                    "ephemeral": False,
                },
            )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        self.assertTrue((self.sessions_dir / f"{sid}_dag.json").is_file())
        self.assertTrue((self.sessions_dir / f"{sid}.json").is_file())

    def test_async_chat_submit_ephemeral_skips_disk_persistence(self) -> None:
        sid = "temp_async_001"
        done_ev = threading.Event()
        fake_res = {
            "success": True,
            "response": "Async ephemeral reply",
            "thinking": "",
            "model": "qwen2.5:7b",
        }

        def _fake_exec(handler_self, body, task_id=None):
            done_ev.set()
            return dict(fake_res)

        with mock.patch.object(
            bridge_server.PAIBridgeHandler,
            "_execute_chat_pipeline_sync",
            side_effect=_fake_exec,
            autospec=True,
        ):
            status, data = self._post_json(
                "/api/chat/submit",
                {
                    "session_id": sid,
                    "prompt": "Temporary async question",
                    "ephemeral": True,
                },
            )
            self.assertEqual(status, 200)
            self.assertTrue(data.get("success"))
            self.assertTrue(data.get("ephemeral"))
            self.assertTrue(done_ev.wait(timeout=5.0))
            task_id = data["task_id"]
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                job = bridge_server._chat_job_manager.get_job(task_id)
                if job and job.get("status") == "completed":
                    break
                time.sleep(0.02)

        job = bridge_server._chat_job_manager.get_job(task_id)
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(list(self.sessions_dir.iterdir()), [])

    def test_cancel_job_ephemeral_skips_disk_while_persistent_saves(self) -> None:
        mgr = bridge_server._chat_job_manager
        temp_tid = "task_temp_abort_001"
        temp_sid = "temp_abort_sess_001"
        mgr.register_job(
            temp_tid, temp_sid, "Partial temp prompt", "qwen2.5:7b", ephemeral=True
        )
        mgr.emit_event(temp_tid, "token", {"delta": "Partial secret output"})
        mgr.emit_event(temp_tid, "think", {"delta": "Partial secret thought"})
        self.assertTrue(mgr.cancel_job(temp_tid))
        self.assertEqual(list(self.sessions_dir.iterdir()), [])

        # Negative control: non-ephemeral aborted turn with partial text persists
        perm_tid = "task_perm_abort_001"
        perm_sid = "perm_abort_sess_001"
        mgr.register_job(
            perm_tid, perm_sid, "Partial saved prompt", "qwen2.5:7b", ephemeral=False
        )
        mgr.emit_event(perm_tid, "token", {"delta": "Partial saved output"})
        self.assertTrue(mgr.cancel_job(perm_tid))
        self.assertTrue((self.sessions_dir / f"{perm_sid}.json").is_file())

    def test_execute_pipeline_ephemeral_skips_auto_memory_writes(self) -> None:
        fake_mem = _FakeAutoMemory()
        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)

        with (
            mock.patch.object(bridge_server, "_auto_memory_mgr", fake_mem),
            mock.patch.object(
                bridge_server,
                "detect_memory_intent",
                return_value=("preference", "lang", "Prefer Rust"),
            ) as mock_explicit,
            mock.patch.object(
                bridge_server,
                "detect_implicit_preferences",
                return_value=[("preference", "indent", "Use tabs")],
            ) as mock_implicit,
            mock.patch.object(
                bridge_server,
                "asdict",
                side_effect=lambda obj: dict(obj.__dict__),
            ),
            mock.patch.object(
                bridge_server,
                "_get_workspace_graph_bridge",
                side_effect=RuntimeError("stop-after-memory-check"),
            ),
        ):
            with self.assertRaises(RuntimeError):
                handler._execute_chat_pipeline_sync(
                    {
                        "prompt": "Remember that I prefer Rust",
                        "session_id": "temp_mem_001",
                        "project_path": "dummy",
                        "ephemeral": True,
                    }
                )
            self.assertEqual(fake_mem.saved, [])
            mock_explicit.assert_not_called()
            mock_implicit.assert_not_called()

            # Negative control: persistent request DOES invoke _auto_memory_mgr.save
            with self.assertRaises(RuntimeError):
                handler._execute_chat_pipeline_sync(
                    {
                        "prompt": "Remember that I prefer Rust",
                        "session_id": "perm_mem_001",
                        "project_path": "dummy",
                        "ephemeral": False,
                    }
                )
            self.assertEqual(len(fake_mem.saved), 1)
            self.assertEqual(fake_mem.saved[0]["key"], "lang")

    def test_promote_endpoint_writes_dag_wal_and_flat_without_duplicating_users(
        self,
    ) -> None:
        sid = "temp_promote_001"
        messages = [
            {
                "role": "user",
                "text": "Draft a confidential incident summary",
                "timestamp": "10:01 AM",
            },
            {
                "role": "assistant",
                "text": "Summary: Primary gateway recovered after rollback.",
                "thinking": "Reviewing timeline",
                "model": "qwen2.5:14b",
                "timestamp": "10:01 AM",
            },
            {
                "role": "user",
                "text": "Add follow-up action items",
                "timestamp": "10:02 AM",
            },
            {
                "role": "assistant",
                "text": "1. Increase pool limits. 2. Add migration preflight check.",
                "model": "qwen2.5:14b",
                "timestamp": "10:02 AM",
            },
        ]
        status, data = self._post_json(
            "/api/chat/sessions/promote",
            {
                "session_id": sid,
                "title": "Temporary Chat",
                "created_at": "2026-12-21T10:00:00Z",
                "updated_at": "2026-12-21T10:02:00Z",
                "messages": messages,
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        self.assertFalse(data.get("ephemeral"))
        self.assertEqual(data.get("promoted_messages"), 4)
        self.assertEqual(data.get("promoted_turns"), 4)

        dag_file = self.sessions_dir / f"{sid}_dag.json"
        wal_file = self.sessions_dir / f"{sid}_dag.wal.jsonl"
        flat_file = self.sessions_dir / f"{sid}.json"
        self.assertTrue(dag_file.is_file())
        self.assertTrue(wal_file.is_file())
        self.assertTrue(flat_file.is_file())

        flat_data = json.loads(flat_file.read_text(encoding="utf-8"))
        self.assertFalse(flat_data.get("ephemeral"))
        self.assertEqual(len(flat_data["messages"]), 4)
        self.assertEqual(
            [m["role"] for m in flat_data["messages"]],
            ["user", "assistant", "user", "assistant"],
        )
        self.assertEqual(
            [m["text"] for m in flat_data["messages"]],
            [m["text"] for m in messages],
        )
        self.assertEqual(flat_data["messages"][0]["timestamp"], "10:01 AM")
        self.assertEqual(flat_data["messages"][1]["model"], "qwen2.5:14b")
        self.assertEqual(flat_data["messages"][3]["timestamp"], "10:02 AM")
        self.assertEqual(flat_data["messages"][3]["model"], "qwen2.5:14b")

    def test_promote_endpoint_negative_controls(self) -> None:
        # 1. Missing token -> 403
        status_no_auth, _ = self._post_json(
            "/api/chat/sessions/promote",
            {"session_id": "temp_unauth_001", "messages": []},
            include_token=False,
        )
        self.assertEqual(status_no_auth, 403)

        # 2. Path traversal session_id -> 400
        status_trav, data_trav = self._post_json(
            "/api/chat/sessions/promote",
            {"session_id": "../escape_attempt", "messages": []},
        )
        self.assertEqual(status_trav, 400)
        self.assertFalse(data_trav.get("success", True))

        # 3. Invalid messages type -> 400
        status_bad_msgs, _ = self._post_json(
            "/api/chat/sessions/promote",
            {"session_id": "temp_bad_msgs", "messages": "not-a-list"},
        )
        self.assertEqual(status_bad_msgs, 400)

        # 4. Oversized messages (> 2000) -> 400
        status_oversize, _ = self._post_json(
            "/api/chat/sessions/promote",
            {
                "session_id": "temp_oversize",
                "messages": [{"role": "user", "text": "x"}] * 2001,
            },
        )
        self.assertEqual(status_oversize, 400)


if __name__ == "__main__":
    unittest.main()
