"""Full-stack tests for chat archiving API and Archived Chats modal UI.

Covers:
1. Bridge server flat-session schema (`archived`, `archivedAt`), backward compatibility,
   `GET /api/sessions?status=active|archived|all`, `POST /api/sessions/<id>/archive`,
   `POST /api/sessions/archive-all`, `POST /api/sessions/unarchive-all`, active job
   cancellation on archive, and security negative controls (missing token 403, path
   traversal 400, non-boolean payload 400, invalid status 400, missing session 404).
2. Live Chromium Playwright E2E tests for sidebar archiving + Undo toast, folder count
   exclusion, Archived Chats modal (search by title & message digest, sort by date/title,
   open, restore, export, delete with confirmation, unarchive all), Clear History dialog
   `Archive All` option, Command Palette commands, ephemeral chat guard, reload
   persistence, XSS escaping, and Escape/focus restoration.
"""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from desktop import bridge_server

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | list[Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers: dict[str, str] = {"Host": f"127.0.0.1:{port}"}
    if token is not None:
        headers["X-PAI-Token"] = token
    payload_bytes = b""
    if body is not None:
        payload_bytes = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(
            method,
            path,
            body=payload_bytes if body is not None else None,
            headers=headers,
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return resp.status, parsed
    finally:
        conn.close()


class TestBridgeChatArchivingAPI(unittest.TestCase):
    """Tests bridge_server.py chat archiving endpoints, job cancellation, and guards."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.sessions_dir = Path(self._tmp.name) / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

        self._orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = self.sessions_dir
        bridge_server._chat_job_manager.invalidate_session_cache()

        self.token = bridge_server.PAI_BRIDGE_TOKEN
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)
        bridge_server._chat_job_manager.sessions_dir = self._orig_sessions_dir
        bridge_server._chat_job_manager.invalidate_session_cache()
        self._tmp.cleanup()

    def _write_legacy_session(
        self, sid: str, title: str, *, archived: bool | None = None
    ) -> Path:
        data: dict[str, Any] = {
            "id": sid,
            "title": title,
            "createdAt": "2026-12-01T10:00:00Z",
            "updatedAt": "2026-12-02T10:00:00Z",
            "messages": [
                {"role": "user", "text": f"Hello from {title}"},
                {"role": "assistant", "text": f"Reply for {title}"},
            ],
        }
        if archived is not None:
            data["archived"] = archived
            data["archivedAt"] = "2026-12-10T12:00:00Z" if archived else None
        path = self.sessions_dir / f"{sid}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_workspace_policies_registered(self) -> None:
        self.assertIsNotNone(
            bridge_server.get_bridge_route_workspace_policy(
                "POST", "/api/sessions/archive-all"
            )
        )
        self.assertIsNotNone(
            bridge_server.get_bridge_route_workspace_policy(
                "POST", "/api/sessions/unarchive-all"
            )
        )
        self.assertIsNotNone(
            bridge_server.get_bridge_route_workspace_policy(
                "POST", "/api/sessions/s1/archive"
            )
        )

    def test_get_sessions_status_filtering_and_legacy_compatibility(self) -> None:
        self._write_legacy_session("sess_active", "Active Legacy Chat")
        self._write_legacy_session("sess_arch", "Old Archived Chat", archived=True)

        # Default status=active
        code, body = _http_request(self.port, "GET", "/api/sessions", token=self.token)
        self.assertEqual(code, 200)
        ids = [s["id"] for s in body["sessions"]]
        self.assertEqual(ids, ["sess_active"])
        self.assertFalse(body["sessions"][0]["archived"])
        self.assertIsNone(body["sessions"][0]["archivedAt"])

        # status=archived
        code, body = _http_request(
            self.port, "GET", "/api/sessions?status=archived", token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual([s["id"] for s in body["sessions"]], ["sess_arch"])
        self.assertTrue(body["sessions"][0]["archived"])
        self.assertEqual(body["sessions"][0]["archivedAt"], "2026-12-10T12:00:00Z")

        # status=all
        code, body = _http_request(
            self.port, "GET", "/api/sessions?status=all", token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual(
            set(s["id"] for s in body["sessions"]), {"sess_active", "sess_arch"}
        )

        # Negative control: invalid status -> 400
        code, body = _http_request(
            self.port, "GET", "/api/sessions?status=deleted", token=self.token
        )
        self.assertEqual(code, 400)
        self.assertFalse(body.get("success", True))

        # Negative control: missing token -> 403
        code, _ = _http_request(self.port, "GET", "/api/sessions")
        self.assertEqual(code, 403)

    def test_archive_unarchive_toggle_and_job_cancellation(self) -> None:
        sess_path = self._write_legacy_session("sess_live", "Live Thread")

        # Inject a simulated running generation job for sess_live
        task_id = "task_archive_cancel_test"
        ev_abort = threading.Event()
        with bridge_server._chat_job_manager.lock:
            bridge_server._chat_job_manager.jobs[task_id] = {
                "task_id": task_id,
                "session_id": "sess_live",
                "status": "running",
                "partial_text": "partial reply",
                "partial_thinking": "",
                "events": [],
                "turn_persisted": False,
                "terminal_published": False,
            }
            bridge_server._chat_job_manager._abort_events[task_id] = ev_abort

        try:
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_live/archive",
                token=self.token,
                body={"archived": True},
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["success"])
            self.assertTrue(body["archived"])
            self.assertIsInstance(body["archivedAt"], str)
            self.assertEqual(body["cancelled_jobs"], 1)
            self.assertTrue(ev_abort.is_set())

            # Verify original messages and cancelled partial turn are preserved on disk
            self.assertEqual(len(body["session"]["messages"]), 4)
            saved = json.loads(sess_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["archived"])
            self.assertEqual(len(saved["messages"]), 4)
            self.assertEqual(saved["messages"][-1]["role"], "assistant")
            self.assertEqual(saved["messages"][-1]["text"], "partial reply")
            self.assertTrue(saved["messages"][-1]["stopped"])
            self.assertTrue(saved["messages"][-1]["aborted"])

            # Toggle back to active by omitting `archived`
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_live/archive",
                token=self.token,
                body={},
            )
            self.assertEqual(code, 200)
            self.assertFalse(body["archived"])
            self.assertIsNone(body["archivedAt"])
            self.assertEqual(len(body["session"]["messages"]), 4)
        finally:
            with bridge_server._chat_job_manager.lock:
                bridge_server._chat_job_manager.jobs.pop(task_id, None)
                bridge_server._chat_job_manager._abort_events.pop(task_id, None)

    def test_archive_active_job_partial_text_stays_synced_with_dag_and_flat_json(
        self,
    ) -> None:
        sess_path = self._write_legacy_session("sess_partial_dag", "Streaming Thread")
        task_id = "task_archive_partial_text_dag"
        ev_abort = threading.Event()
        with bridge_server._chat_job_manager.lock:
            bridge_server._chat_job_manager.jobs[task_id] = {
                "task_id": task_id,
                "session_id": "sess_partial_dag",
                "prompt": "Hello again from Streaming Thread",
                "model": "qwen2.5-coder:7b",
                "status": "running",
                "partial_text": "WAL entries are replayed on load...",
                "partial_thinking": "Checking flat snapshot sync",
                "events": [],
                "turn_persisted": False,
                "terminal_published": False,
            }
            bridge_server._chat_job_manager._abort_events[task_id] = ev_abort

        try:
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_partial_dag/archive",
                token=self.token,
                body={"archived": True},
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["success"])
            self.assertTrue(body["archived"])
            self.assertEqual(body["cancelled_jobs"], 1)
            self.assertTrue(ev_abort.is_set())

            resp_msgs = body["session"]["messages"]
            saved = json.loads(sess_path.read_text(encoding="utf-8"))
            dag = bridge_server._chat_job_manager.load_or_migrate_session_dag(
                "sess_partial_dag"
            )
            dag_active = dag.get_active_path()

            self.assertEqual(len(dag.turns), 4)
            self.assertEqual(len(dag_active), 4)
            self.assertEqual(len(resp_msgs), 4)
            self.assertEqual(len(saved["messages"]), 4)
            self.assertEqual(resp_msgs, saved["messages"])
            self.assertEqual(saved["messages"][-2]["role"], "user")
            self.assertEqual(
                saved["messages"][-2]["text"], "Hello again from Streaming Thread"
            )
            self.assertEqual(saved["messages"][-1]["role"], "assistant")
            self.assertEqual(
                saved["messages"][-1]["text"], "WAL entries are replayed on load..."
            )
            self.assertEqual(
                saved["messages"][-1]["thinking"], "Checking flat snapshot sync"
            )
            self.assertTrue(saved["messages"][-1]["stopped"])
            self.assertTrue(saved["messages"][-1]["aborted"])
        finally:
            with bridge_server._chat_job_manager.lock:
                bridge_server._chat_job_manager.jobs.pop(task_id, None)
                bridge_server._chat_job_manager._abort_events.pop(task_id, None)

    def test_archive_active_job_without_partial_output_keeps_existing_messages(
        self,
    ) -> None:
        sess_path = self._write_legacy_session("sess_empty_partial", "Quiet Stream")
        task_id = "task_archive_empty_partial"
        ev_abort = threading.Event()
        with bridge_server._chat_job_manager.lock:
            bridge_server._chat_job_manager.jobs[task_id] = {
                "task_id": task_id,
                "session_id": "sess_empty_partial",
                "prompt": "Pending prompt",
                "model": "qwen2.5-coder:7b",
                "status": "running",
                "partial_text": "",
                "partial_thinking": "",
                "events": [],
                "turn_persisted": False,
                "terminal_published": False,
            }
            bridge_server._chat_job_manager._abort_events[task_id] = ev_abort

        try:
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_empty_partial/archive",
                token=self.token,
                body={"archived": True},
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["success"])
            self.assertTrue(body["archived"])
            self.assertEqual(body["cancelled_jobs"], 1)
            self.assertTrue(ev_abort.is_set())

            saved = json.loads(sess_path.read_text(encoding="utf-8"))
            self.assertEqual(len(body["session"]["messages"]), 2)
            self.assertEqual(len(saved["messages"]), 2)
        finally:
            with bridge_server._chat_job_manager.lock:
                bridge_server._chat_job_manager.jobs.pop(task_id, None)
                bridge_server._chat_job_manager._abort_events.pop(task_id, None)

    def test_archive_active_job_partial_thinking_only_preserves_cancelled_turn(
        self,
    ) -> None:
        sess_path = self._write_legacy_session(
            "sess_partial_thinking", "Thinking Thread"
        )
        task_id = "task_archive_partial_thinking_only"
        ev_abort = threading.Event()
        with bridge_server._chat_job_manager.lock:
            bridge_server._chat_job_manager.jobs[task_id] = {
                "task_id": task_id,
                "session_id": "sess_partial_thinking",
                "prompt": "Derive the recurrence",
                "model": "qwen2.5-coder:7b",
                "status": "running",
                "partial_text": "",
                "partial_thinking": "Step 1: inspect base case...",
                "events": [],
                "turn_persisted": False,
                "terminal_published": False,
            }
            bridge_server._chat_job_manager._abort_events[task_id] = ev_abort

        try:
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_partial_thinking/archive",
                token=self.token,
                body={"archived": True},
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["success"])
            self.assertTrue(body["archived"])
            self.assertEqual(body["cancelled_jobs"], 1)
            self.assertTrue(ev_abort.is_set())

            saved = json.loads(sess_path.read_text(encoding="utf-8"))
            self.assertEqual(len(body["session"]["messages"]), 4)
            self.assertEqual(len(saved["messages"]), 4)
            self.assertEqual(saved["messages"][-2]["text"], "Derive the recurrence")
            self.assertEqual(
                saved["messages"][-1]["thinking"], "Step 1: inspect base case..."
            )
            self.assertTrue(saved["messages"][-1]["stopped"])
            self.assertTrue(saved["messages"][-1]["aborted"])
        finally:
            with bridge_server._chat_job_manager.lock:
                bridge_server._chat_job_manager.jobs.pop(task_id, None)
                bridge_server._chat_job_manager._abort_events.pop(task_id, None)

    def test_archive_all_preserves_active_job_partial_turn_without_regressing_idle(
        self,
    ) -> None:
        active_path = self._write_legacy_session("sess_bulk_active", "Bulk Active")
        idle_path = self._write_legacy_session("sess_bulk_idle", "Bulk Idle")
        task_id = "task_archive_all_partial"
        ev_abort = threading.Event()
        with bridge_server._chat_job_manager.lock:
            bridge_server._chat_job_manager.jobs[task_id] = {
                "task_id": task_id,
                "session_id": "sess_bulk_active",
                "prompt": "Summarize benchmark results",
                "model": "qwen2.5-coder:7b",
                "status": "running",
                "partial_text": "Throughput improved by 2x...",
                "partial_thinking": "",
                "events": [],
                "turn_persisted": False,
                "terminal_published": False,
            }
            bridge_server._chat_job_manager._abort_events[task_id] = ev_abort

        try:
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/archive-all",
                token=self.token,
                body={},
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["success"])
            self.assertEqual(body["archived_count"], 2)
            self.assertEqual(body["cancelled_jobs"], 1)
            self.assertTrue(ev_abort.is_set())

            saved_active = json.loads(active_path.read_text(encoding="utf-8"))
            saved_idle = json.loads(idle_path.read_text(encoding="utf-8"))
            dag_active = bridge_server._chat_job_manager.load_or_migrate_session_dag(
                "sess_bulk_active"
            ).get_active_path()

            self.assertTrue(saved_active["archived"])
            self.assertEqual(len(dag_active), 4)
            self.assertEqual(len(saved_active["messages"]), 4)
            self.assertEqual(
                saved_active["messages"][-1]["text"], "Throughput improved by 2x..."
            )
            self.assertTrue(saved_active["messages"][-1]["aborted"])

            # Idle session retains exact original 2 messages and archived metadata
            self.assertTrue(saved_idle["archived"])
            self.assertIsInstance(saved_idle["archivedAt"], str)
            self.assertEqual(len(saved_idle["messages"]), 2)

            # Unarchive flow remains intact and preserves all 4 messages
            code, unarch_body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_bulk_active/archive",
                token=self.token,
                body={"archived": False},
            )
            self.assertEqual(code, 200)
            self.assertFalse(unarch_body["archived"])
            self.assertIsNone(unarch_body["archivedAt"])
            self.assertEqual(unarch_body["cancelled_jobs"], 0)
            self.assertEqual(len(unarch_body["session"]["messages"]), 4)
        finally:
            with bridge_server._chat_job_manager.lock:
                bridge_server._chat_job_manager.jobs.pop(task_id, None)
                bridge_server._chat_job_manager._abort_events.pop(task_id, None)

    def test_archive_negative_controls(self) -> None:
        self._write_legacy_session("sess_ok", "Valid Session")

        # Unauthenticated -> 403
        code, _ = _http_request(
            self.port, "POST", "/api/sessions/sess_ok/archive", body={"archived": True}
        )
        self.assertEqual(code, 403)

        # Path traversal -> 400
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/..%2Fevil/archive",
            token=self.token,
            body={"archived": True},
        )
        self.assertEqual(code, 400)

        # Non-boolean `archived` -> 400
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_ok/archive",
            token=self.token,
            body={"archived": "yes"},
        )
        self.assertEqual(code, 400)

        # Missing session -> 404
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/nonexistent_id/archive",
            token=self.token,
            body={"archived": True},
        )
        self.assertEqual(code, 404)

    def test_archive_all_and_unarchive_all(self) -> None:
        self._write_legacy_session("s1", "Chat One")
        self._write_legacy_session("s2", "Chat Two")
        self._write_legacy_session("s3", "Already Archived", archived=True)

        # Unauthenticated bulk archive -> 403
        code, _ = _http_request(self.port, "POST", "/api/sessions/archive-all", body={})
        self.assertEqual(code, 403)

        # Archive all active
        code, body = _http_request(
            self.port, "POST", "/api/sessions/archive-all", token=self.token, body={}
        )
        self.assertEqual(code, 200)
        self.assertTrue(body["success"])
        self.assertEqual(body["archived_count"], 2)

        code, active_body = _http_request(
            self.port, "GET", "/api/sessions", token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual(active_body["sessions"], [])

        code, arch_body = _http_request(
            self.port, "GET", "/api/sessions?status=archived", token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(arch_body["sessions"]), 3)

        # Unarchive all
        code, body = _http_request(
            self.port, "POST", "/api/sessions/unarchive-all", token=self.token, body={}
        )
        self.assertEqual(code, 200)
        self.assertEqual(body["unarchived_count"], 3)

        code, active_body = _http_request(
            self.port, "GET", "/api/sessions", token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(active_body["sessions"]), 3)


class _MockUiHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and records mock API calls for Playwright tests."""

    recorded_requests: list[tuple[str, str, dict[str, Any]]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "ready": True})
                return
            if path == "/api/system/preflight":
                self._send_json({"success": True, "all_ready": True, "checks": []})
                return
            if path == "/api/models":
                self._send_json({"success": True, "models": [], "installed": []})
                return
            if path == "/api/cloud/models":
                self._send_json({"success": True, "models": [], "providers": {}})
                return
            if path == "/api/sessions":
                self._send_json({"success": True, "sessions": []})
                return
            self._send_json({"success": True, "data": {}})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            body = {}
        self.__class__.recorded_requests.append(
            ("POST", path, body if isinstance(body, dict) else {})
        )
        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed in this Python environment.",
)
class TestChatArchivingBrowserE2E(unittest.TestCase):
    """Live Chromium E2E tests for chat archiving UX, modal, and security controls."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright is not installed.")
        _MockUiHandler.recorded_requests = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockUiHandler)
        cls.port = cls.server.server_address[1]
        cls._thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls._thread.start()

        cls._pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        chrome_bin = Path("/usr/bin/google-chrome")
        if chrome_bin.is_file():
            launch_kwargs["executable_path"] = str(chrome_bin)
        cls.browser = cls._pw.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "browser"):
            cls.browser.close()
        if hasattr(cls, "_pw"):
            cls._pw.stop()
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
            cls._thread.join(timeout=3)

    def _open_seeded_page(self) -> tuple[Any, Any]:
        _MockUiHandler.recorded_requests.clear()
        context = self.browser.new_context(
            viewport={"width": 1440, "height": 900}, bypass_csp=True
        )
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        page.wait_for_function(
            "typeof chatHistoryStore !== 'undefined' && typeof archiveChatSession === 'function'"
        )
        page.evaluate(
            """async () => {
                await ensureChatHistoryReady();
                const now = Date.now();
                const seeded = [
                    {
                        id: "s_active_1",
                        title: "Refactor IndexedDB store",
                        createdAt: new Date(now - 7200000).toISOString(),
                        updatedAt: new Date(now - 3600000).toISOString(),
                        pinned: false,
                        titleEdited: true,
                        archived: false,
                        archivedAt: null,
                        folderId: null,
                        messages: [{ role: "user", text: "Help refactor IndexedDB" }],
                        _messagesLoaded: true,
                    },
                    {
                        id: "s_active_2",
                        title: "Bridge server API audit",
                        createdAt: new Date(now - 10800000).toISOString(),
                        updatedAt: new Date(now - 7200000).toISOString(),
                        pinned: false,
                        titleEdited: true,
                        archived: false,
                        archivedAt: null,
                        folderId: null,
                        messages: [{ role: "user", text: "Audit session routes" }],
                        _messagesLoaded: true,
                    },
                    {
                        id: "s_arch_1",
                        title: "SQLite WAL tuning notes",
                        createdAt: new Date(now - 86400000 * 5).toISOString(),
                        updatedAt: new Date(now - 86400000 * 4).toISOString(),
                        pinned: false,
                        titleEdited: true,
                        archived: true,
                        archivedAt: new Date(now - 86400000 * 3).toISOString(),
                        folderId: null,
                        messages: [
                            { role: "user", text: "How do we tune pragma journal_mode=WAL?" },
                            { role: "assistant", text: "Use synchronous=NORMAL and wal_autocheckpoint." }
                        ],
                        _messagesLoaded: true,
                    },
                    {
                        id: "s_arch_2",
                        title: "Alpha <img src=x onerror=window.__xss=1> Notes",
                        createdAt: new Date(now - 86400000 * 10).toISOString(),
                        updatedAt: new Date(now - 86400000 * 9).toISOString(),
                        pinned: false,
                        titleEdited: true,
                        archived: true,
                        archivedAt: new Date(now - 86400000 * 7).toISOString(),
                        folderId: null,
                        messages: [{ role: "user", text: "UniqueDigestNeedle9941" }],
                        _messagesLoaded: true,
                    }
                ];
                chatSessions = seeded;
                activeSessionId = "s_active_1";
                for (const s of seeded) {
                    chatHistoryStore.markDirty(s.id);
                }
                await chatHistoryStore.flushDirty();
                renderChatHistorySidebar();
            }"""
        )
        return context, page

    def test_archive_row_undo_modal_search_sort_restore_delete_and_persistence(
        self,
    ) -> None:
        context, page = self._open_seeded_page()
        try:
            # Initial state: 2 active chats in sidebar, 2 archived in footer badge
            self.assertEqual(
                page.locator("#chat-history-list .chat-history-item").count(), 2
            )
            self.assertEqual(page.locator("#archived-chats-count").text_content(), "2")

            # Click Archive on Bridge server API audit
            row = page.locator(
                "#chat-history-list .chat-history-item[data-session-id='s_active_2']"
            )
            row.hover()
            row.locator(".btn-archive-session").click()

            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '3'"
            )
            self.assertEqual(
                page.locator("#chat-history-list .chat-history-item").count(), 1
            )

            # Verify no attachment deletion occurred
            delete_calls = [
                r
                for r in _MockUiHandler.recorded_requests
                if r[1] == "/api/chat/attachments/delete"
            ]
            self.assertEqual(delete_calls, [])

            # Undo toast should appear and clicking Undo restores s_active_2
            undo_btn = page.locator("#toast-container .toast-action-btn").first
            self.assertEqual(undo_btn.text_content(), "Undo")
            undo_btn.click()
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '2'"
            )
            self.assertEqual(
                page.locator("#chat-history-list .chat-history-item").count(), 2
            )

            # Open Archived Chats modal via footer button
            page.locator("#btn-open-archived-chats").click()
            page.wait_for_selector("#archived-chats-modal:not(.hidden)")
            self.assertEqual(
                page.locator("#archived-chats-list .archived-chat-row").count(), 2
            )

            # Negative control: XSS title must be escaped, window.__xss undefined
            self.assertIsNone(page.evaluate("window.__xss"))

            # Default sort is archivedAt_desc -> s_arch_1 (3 days ago) before s_arch_2 (7 days ago)
            first_id = page.locator(
                "#archived-chats-list .archived-chat-row"
            ).first.get_attribute("data-session-id")
            self.assertEqual(first_id, "s_arch_1")

            # Sort by Title (A-Z) -> Alpha ... (s_arch_2) before SQLite ... (s_arch_1)
            page.select_option("#archived-chats-sort", "title_asc")
            first_id_alpha = page.locator(
                "#archived-chats-list .archived-chat-row"
            ).first.get_attribute("data-session-id")
            self.assertEqual(first_id_alpha, "s_arch_2")

            # Search by message digest
            page.fill("#archived-chats-search", "UniqueDigestNeedle9941")
            page.wait_for_function(
                "() => document.querySelectorAll('#archived-chats-list .archived-chat-row').length === 1",
                timeout=5000,
            )
            self.assertEqual(
                page.locator("#archived-chats-list .archived-chat-row").count(), 1
            )
            self.assertEqual(
                page.locator(
                    "#archived-chats-list .archived-chat-row"
                ).first.get_attribute("data-session-id"),
                "s_arch_2",
            )
            page.fill("#archived-chats-search", "")

            # Restore s_arch_1 from modal
            arch1_row = page.locator(
                "#archived-chats-list .archived-chat-row[data-session-id='s_arch_1']"
            )
            arch1_row.locator(".btn-archived-restore").click()
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '1'"
            )
            self.assertEqual(
                page.locator("#chat-history-list .chat-history-item").count(), 3
            )

            # Escape closes modal and restores focus to #btn-open-archived-chats
            page.keyboard.press("Escape")
            page.wait_for_selector("#archived-chats-modal.hidden", state="attached")
            focused_id = page.evaluate(
                "document.activeElement && document.activeElement.id"
            )
            self.assertEqual(focused_id, "btn-open-archived-chats")

            # Reload preserves archive state (3 active, 1 archived)
            page.reload(wait_until="load")
            page.wait_for_function("typeof chatHistoryReadyPromise !== 'undefined'")
            page.evaluate("() => ensureChatHistoryReady()")
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '1'"
            )
            self.assertEqual(
                page.locator("#chat-history-list .chat-history-item").count(), 3
            )

            # Re-open modal and verify per-row Delete with confirmation removes s_arch_2
            page.locator("#btn-open-archived-chats").click()
            page.wait_for_selector("#archived-chats-modal:not(.hidden)")
            arch2_row = page.locator(
                "#archived-chats-list .archived-chat-row[data-session-id='s_arch_2']"
            )
            arch2_row.locator(".btn-archived-delete").click()
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
            page.locator("#pai-dialog-confirm").click()
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '0'"
            )
            self.assertEqual(
                page.locator("#archived-chats-list .archived-chat-row").count(), 0
            )
            page.locator("#btn-done-archived-chats-modal").click()
            page.wait_for_selector("#archived-chats-modal.hidden", state="attached")
        finally:
            context.close()

    def test_clear_dialog_archive_all_and_command_palette_and_ephemeral_guard(
        self,
    ) -> None:
        context, page = self._open_seeded_page()
        try:
            # Command Palette exposes Archive Current Chat, Archive All Chats, Manage Archived Chats
            # and hides archived chats from Saved Chats
            page.evaluate("() => openCommandPalette()")
            page.wait_for_selector("#command-palette-modal:not(.hidden)")
            palette_text = page.locator("#command-palette-list").text_content() or ""
            self.assertIn("Archive Current Chat", palette_text)
            self.assertIn("Archive All Chats", palette_text)
            self.assertIn("Manage Archived Chats", palette_text)
            self.assertNotIn("SQLite WAL tuning notes", palette_text)
            page.keyboard.press("Escape")
            page.wait_for_selector("#command-palette-modal.hidden", state="attached")

            # Ephemeral chat cannot be archived
            ephemeral_archived = page.evaluate(
                """async () => {
                    createNewTemporaryChatSession(false);
                    const tempId = activeSessionId;
                    await archiveChatSession(tempId);
                    const tempSess = chatSessions.find(s => s.id === tempId);
                    return Boolean(tempSess && tempSess.archived);
                }"""
            )
            self.assertFalse(ephemeral_archived)

            # Clear History dialog offers Archive All alternative
            page.locator("#btn-clear-all-history").click()
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
            sec_btn = page.locator("#pai-dialog-secondary")
            self.assertTrue(sec_btn.is_visible())
            self.assertEqual(sec_btn.text_content(), "Archive All")
            sec_btn.click()

            # All previously active chats are now archived (2 old + 2 active = 4) and no attachments deleted
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '4'"
            )
            delete_calls = [
                r
                for r in _MockUiHandler.recorded_requests
                if r[1] == "/api/chat/attachments/delete"
            ]
            self.assertEqual(delete_calls, [])

            # Unarchive All from modal restores all 4
            page.locator("#btn-open-archived-chats").click()
            page.wait_for_selector("#archived-chats-modal:not(.hidden)")
            page.locator("#btn-unarchive-all-chats").click()
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '0'"
            )
        finally:
            context.close()

    def test_modal_focus_preservation_and_border_contrast_dark_light(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # Seed 3 archived chats so we can test middle-row, last-row, and empty-list focus transitions
            page.evaluate(
                """async () => {
                    const now = Date.now();
                    chatSessions.push({
                        id: "s_arch_3",
                        title: "Zeta Archival Checkpoint",
                        createdAt: new Date(now - 86400000 * 14).toISOString(),
                        updatedAt: new Date(now - 86400000 * 13).toISOString(),
                        pinned: false,
                        titleEdited: true,
                        archived: true,
                        archivedAt: new Date(now - 86400000 * 12).toISOString(),
                        folderId: null,
                        messages: [{ role: "user", text: "Third archived thread" }],
                        _messagesLoaded: true,
                    });
                    chatHistoryStore.markDirty("s_arch_3");
                    await chatHistoryStore.flushDirty();
                    renderChatHistorySidebar();
                }"""
            )
            page.locator("#btn-open-archived-chats").click()
            page.wait_for_selector("#archived-chats-modal:not(.hidden)")
            self.assertEqual(
                page.locator("#archived-chats-list .archived-chat-row").count(), 3
            )

            # Verify >= 3:1 non-text border contrast (WCAG 2.2 SC 1.4.11) in dark and light modes
            for theme in ("dark", "light"):
                ratios = page.evaluate(
                    """(theme) => {
                        document.documentElement.setAttribute("data-theme", theme);
                        for (const anim of document.getAnimations()) {
                            anim.finish();
                        }
                        const parseRgb = (cssColor) => {
                            const m = cssColor.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                            return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : [0, 0, 0];
                        };
                        const relLum = ([r, g, b]) => {
                            const lin = [r, g, b].map((c) => {
                                const s = c / 255;
                                return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                            });
                            return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
                        };
                        const contrast = (c1, c2) => {
                            const l1 = relLum(parseRgb(c1));
                            const l2 = relLum(parseRgb(c2));
                            return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                        };
                        const toolbarBg = getComputedStyle(
                            document.querySelector(".archived-chats-toolbar")
                        ).backgroundColor;
                        const bodyBg = getComputedStyle(
                            document.querySelector(".archived-chats-modal-body")
                        ).backgroundColor;
                        const checks = [
                            [".archived-chats-search-input", toolbarBg],
                            [".archived-chats-sort-select", toolbarBg],
                            [".btn-archived-restore", bodyBg],
                            [".btn-archived-icon", bodyBg],
                        ];
                        const out = {};
                        for (const [sel, bg] of checks) {
                            const el = document.querySelector(sel);
                            const borderCol = getComputedStyle(el).borderTopColor;
                            out[sel] = contrast(borderCol, bg);
                        }
                        return out;
                    }""",
                    theme,
                )
                for sel, ratio in ratios.items():
                    self.assertGreaterEqual(
                        ratio,
                        3.0,
                        f"{sel} border contrast in {theme} mode was {ratio:.2f}:1 (< 3.0:1)",
                    )

            # Typing in search and changing sort must keep focus uninterrupted
            search_input = page.locator("#archived-chats-search")
            search_input.focus()
            page.keyboard.type("SQLite")
            self.assertEqual(
                page.evaluate("document.activeElement && document.activeElement.id"),
                "archived-chats-search",
            )
            page.fill("#archived-chats-search", "")

            sort_select = page.locator("#archived-chats-sort")
            sort_select.focus()
            sort_select.select_option("title_asc")
            self.assertEqual(
                page.evaluate("document.activeElement && document.activeElement.id"),
                "archived-chats-sort",
            )
            sort_select.select_option("archivedAt_desc")

            # Order is now [s_arch_1, s_arch_2, s_arch_3].
            # Focus middle row (s_arch_2) restore button and press Enter -> clamps to s_arch_3 restore button.
            middle_restore = page.locator(
                "#archived-chats-list .archived-chat-row[data-session-id='s_arch_2'] .btn-archived-restore"
            )
            middle_restore.focus()
            page.keyboard.press("Enter")
            page.wait_for_function(
                "document.querySelectorAll('#archived-chats-list .archived-chat-row').length === 2"
            )
            active_after_middle = page.evaluate(
                """() => {
                    const el = document.activeElement;
                    const row = el && el.closest ? el.closest('.archived-chat-row') : null;
                    return {
                        tag: el ? el.tagName : null,
                        inModal: Boolean(el && document.getElementById('archived-chats-modal').contains(el)),
                        isRestore: Boolean(el && el.classList.contains('btn-archived-restore')),
                        sessionId: row ? row.dataset.sessionId : null,
                    };
                }"""
            )
            self.assertTrue(active_after_middle["inModal"])
            self.assertTrue(active_after_middle["isRestore"])
            self.assertEqual(active_after_middle["sessionId"], "s_arch_3")

            # Press Enter again on last row (s_arch_3) -> clamps to new last row (s_arch_1) restore button.
            page.keyboard.press("Enter")
            page.wait_for_function(
                "document.querySelectorAll('#archived-chats-list .archived-chat-row').length === 1"
            )
            active_after_last = page.evaluate(
                """() => {
                    const el = document.activeElement;
                    const row = el && el.closest ? el.closest('.archived-chat-row') : null;
                    return {
                        inModal: Boolean(el && document.getElementById('archived-chats-modal').contains(el)),
                        isRestore: Boolean(el && el.classList.contains('btn-archived-restore')),
                        sessionId: row ? row.dataset.sessionId : null,
                    };
                }"""
            )
            self.assertTrue(active_after_last["inModal"])
            self.assertTrue(active_after_last["isRestore"])
            self.assertEqual(active_after_last["sessionId"], "s_arch_1")

            # Press Enter on sole remaining row (s_arch_1) -> moves focus to #archived-chats-search
            page.keyboard.press("Enter")
            page.wait_for_function(
                "document.querySelectorAll('#archived-chats-list .archived-chat-row').length === 0"
            )
            self.assertEqual(
                page.evaluate("document.activeElement && document.activeElement.id"),
                "archived-chats-search",
            )

            # Re-archive two sessions and invoke #btn-unarchive-all-chats via keyboard Enter
            page.evaluate(
                """async () => {
                    for (const sid of ["s_arch_1", "s_arch_2"]) {
                        const s = chatSessions.find(item => item.id === sid);
                        if (s) {
                            s.archived = true;
                            s.archivedAt = new Date().toISOString();
                            chatHistoryStore.markDirty(sid);
                        }
                    }
                    await chatHistoryStore.flushDirty();
                    renderArchivedChatsModal();
                }"""
            )
            page.wait_for_function(
                "document.querySelectorAll('#archived-chats-list .archived-chat-row').length === 2"
            )
            unarchive_all_btn = page.locator("#btn-unarchive-all-chats")
            unarchive_all_btn.focus()
            page.keyboard.press("Enter")
            page.wait_for_function(
                "document.getElementById('btn-unarchive-all-chats').disabled === true"
            )
            self.assertEqual(
                page.evaluate("document.activeElement && document.activeElement.id"),
                "archived-chats-search",
            )

            # Fallback to #btn-close-archived-chats-modal if #archived-chats-search is disabled
            page.evaluate(
                """async () => {
                    const s = chatSessions.find(item => item.id === "s_arch_1");
                    s.archived = true;
                    s.archivedAt = new Date().toISOString();
                    chatHistoryStore.markDirty("s_arch_1");
                    await chatHistoryStore.flushDirty();
                    renderArchivedChatsModal();
                    document.getElementById("archived-chats-search").disabled = true;
                }"""
            )
            page.locator(
                "#archived-chats-list .archived-chat-row[data-session-id='s_arch_1'] .btn-archived-restore"
            ).focus()
            page.keyboard.press("Enter")
            page.wait_for_function(
                "document.querySelectorAll('#archived-chats-list .archived-chat-row').length === 0"
            )
            self.assertEqual(
                page.evaluate("document.activeElement && document.activeElement.id"),
                "btn-close-archived-chats-modal",
            )
        finally:
            context.close()

    def test_archived_banner_restore_button_and_auto_restore_on_send(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # Initially active session is non-archived -> banner hidden
            self.assertTrue(
                page.evaluate(
                    "document.getElementById('archived-chat-banner').classList.contains('hidden')"
                )
            )

            # Open Archived Chats modal and click s_arch_1
            page.locator("#btn-open-archived-chats").click()
            page.wait_for_selector("#archived-chats-modal:not(.hidden)")
            page.locator(
                "#archived-chats-list .archived-chat-row[data-session-id='s_arch_1'] .archived-chat-open-btn"
            ).click()

            # Banner becomes visible with non-live role="region", temp banner stays hidden, composer stays active
            page.wait_for_selector("#archived-chat-banner:not(.hidden)")
            banner_state = page.evaluate(
                """() => {
                    const arch = document.getElementById('archived-chat-banner');
                    const temp = document.getElementById('temporary-chat-banner');
                    const input = document.getElementById('chat-input');
                    return {
                        role: arch.getAttribute('role'),
                        ariaLive: arch.getAttribute('aria-live'),
                        ariaLabel: arch.getAttribute('aria-label'),
                        text: arch.textContent.trim(),
                        archVisible: !arch.classList.contains('hidden'),
                        tempVisible: !temp.classList.contains('hidden'),
                        inputDisabled: Boolean(input && input.disabled),
                        activeId: activeSessionId,
                    };
                }"""
            )
            self.assertEqual(banner_state["role"], "region")
            self.assertIsNone(banner_state["ariaLive"])
            self.assertTrue(bool(banner_state["ariaLabel"]))
            self.assertIn("Archived Chat", banner_state["text"])
            self.assertIn("Hidden from Saved Chats", banner_state["text"])
            self.assertTrue(banner_state["archVisible"])
            self.assertFalse(banner_state["tempVisible"])
            self.assertFalse(banner_state["inputDisabled"])
            self.assertEqual(banner_state["activeId"], "s_arch_1")

            # Activating Restore Chat with keyboard unarchives the active session, hides banner,
            # restores focus to #chat-input (not BODY), and moves it to Saved Chats
            page.locator("#btn-restore-archived-chat").focus()
            page.keyboard.press("Enter")
            page.wait_for_selector("#archived-chat-banner.hidden", state="attached")
            self.assertEqual(
                page.evaluate("document.activeElement && document.activeElement.id"),
                "chat-input",
            )
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '1'"
            )
            self.assertEqual(
                page.locator("#chat-history-list .chat-history-item").count(), 3
            )
            unarchive_calls = [
                r
                for r in _MockUiHandler.recorded_requests
                if r[1] == "/api/sessions/s_arch_1/archive"
                and r[2].get("archived") is False
            ]
            self.assertGreaterEqual(len(unarchive_calls), 1)

            # Open s_arch_2 from Archived Chats modal and submit a follow-up message to auto-restore
            page.locator("#btn-open-archived-chats").click()
            page.wait_for_selector("#archived-chats-modal:not(.hidden)")
            page.locator(
                "#archived-chats-list .archived-chat-row[data-session-id='s_arch_2'] .archived-chat-open-btn"
            ).click()
            page.wait_for_selector("#archived-chat-banner:not(.hidden)")

            # Stub network dispatch so submit completes deterministically without a live LLM
            page.evaluate(
                """() => {
                    window.__origValidate = typeof validateBeforeChatSubmit === 'function' ? validateBeforeChatSubmit : null;
                    validateBeforeChatSubmit = () => ({ ok: true });
                    dispatchChatRequest = async () => {};
                }"""
            )
            page.fill("#chat-input", "Follow-up reply on archived thread")
            page.locator("#btn-send").click()

            # Auto-restore hides banner, updates archived count to 0, moves s_arch_2 to Saved Chats, and appends user message
            page.wait_for_selector("#archived-chat-banner.hidden", state="attached")
            page.wait_for_function(
                "document.getElementById('archived-chats-count').textContent === '0'"
            )
            after_send = page.evaluate(
                """() => {
                    const s = chatSessions.find((x) => x && x.id === 's_arch_2');
                    const toastText = document.getElementById('toast-container')?.textContent || '';
                    return {
                        archived: Boolean(s && s.archived),
                        msgCount: s && Array.isArray(s.messages) ? s.messages.length : 0,
                        lastMsgText: s && s.messages ? s.messages[s.messages.length - 1].text : '',
                        sidebarCount: document.querySelectorAll('#chat-history-list .chat-history-item').length,
                        toastText,
                    };
                }"""
            )
            self.assertFalse(after_send["archived"])
            self.assertEqual(after_send["msgCount"], 2)
            self.assertEqual(
                after_send["lastMsgText"], "Follow-up reply on archived thread"
            )
            self.assertEqual(after_send["sidebarCount"], 4)
            self.assertIn("Restored", after_send["toastText"])

            # Negative control: ephemeral session never shows #archived-chat-banner simultaneously with #temporary-chat-banner
            both_visible = page.evaluate(
                """() => {
                    createNewTemporaryChatSession(false);
                    const temp = chatSessions.find((x) => x && x.id === activeSessionId);
                    if (temp) temp.archived = true;
                    syncTemporaryChatUi(temp);
                    syncArchivedChatUi(temp);
                    return {
                        tempVisible: !document.getElementById('temporary-chat-banner').classList.contains('hidden'),
                        archVisible: !document.getElementById('archived-chat-banner').classList.contains('hidden'),
                    };
                }"""
            )
            self.assertTrue(both_visible["tempVisible"])
            self.assertFalse(both_visible["archVisible"])
        finally:
            context.close()

    def test_unified_fallback_and_ui_sync_on_delete_archive_and_bulk_delete(
        self,
    ) -> None:
        context, page = self._open_seeded_page()
        try:
            # Seed sessions with archived + ephemeral entries placed BEFORE active entries
            # and distinct tags, inferenceParams, presetId, and drafts per session.
            page.evaluate(
                """async () => {
                    const now = Date.now();
                    chatSessions = [
                        {
                            id: "s_arch_first",
                            title: "Archived First",
                            createdAt: new Date(now - 900000).toISOString(),
                            updatedAt: new Date(now - 800000).toISOString(),
                            archived: true,
                            archivedAt: new Date(now - 700000).toISOString(),
                            ephemeral: false,
                            tags: ["archived-tag"],
                            presetId: "preset_arch",
                            inferenceParams: { custom_system_prompt: "arch", temperature: 0.9, top_p: 0.9, max_tokens: null, num_ctx: null },
                            messages: [],
                            _messagesLoaded: true,
                        },
                        {
                            id: "s_temp_second",
                            title: "Temporary Second",
                            createdAt: new Date(now - 600000).toISOString(),
                            updatedAt: new Date(now - 500000).toISOString(),
                            archived: false,
                            archivedAt: null,
                            ephemeral: true,
                            tags: [],
                            presetId: "",
                            inferenceParams: { custom_system_prompt: "temp", temperature: 0.8, top_p: 0.9, max_tokens: null, num_ctx: null },
                            messages: [],
                            _messagesLoaded: true,
                        },
                        {
                            id: "s_active_a",
                            title: "Active A",
                            createdAt: new Date(now - 400000).toISOString(),
                            updatedAt: new Date(now - 300000).toISOString(),
                            archived: false,
                            archivedAt: null,
                            ephemeral: false,
                            tags: ["alpha"],
                            presetId: "preset_a",
                            inferenceParams: { custom_system_prompt: "sys A", temperature: 0.15, top_p: 0.9, max_tokens: null, num_ctx: null },
                            messages: [{ role: "user", text: "Hello A" }],
                            _messagesLoaded: true,
                        },
                        {
                            id: "s_active_b",
                            title: "Active B",
                            createdAt: new Date(now - 200000).toISOString(),
                            updatedAt: new Date(now - 100000).toISOString(),
                            archived: false,
                            archivedAt: null,
                            ephemeral: false,
                            tags: ["beta", "ops"],
                            presetId: "preset_b",
                            inferenceParams: { custom_system_prompt: "sys B", temperature: 0.65, top_p: 0.9, max_tokens: null, num_ctx: null },
                            messages: [{ role: "user", text: "Hello B" }],
                            _messagesLoaded: true,
                        },
                        {
                            id: "s_active_c",
                            title: "Active C",
                            createdAt: new Date(now - 50000).toISOString(),
                            updatedAt: new Date(now - 10000).toISOString(),
                            archived: false,
                            archivedAt: null,
                            ephemeral: false,
                            tags: ["gamma", "docs", "qa"],
                            presetId: "preset_c",
                            inferenceParams: { custom_system_prompt: "sys C", temperature: 0.45, top_p: 0.9, max_tokens: null, num_ctx: null },
                            messages: [{ role: "user", text: "Hello C" }],
                            _messagesLoaded: true,
                        },
                    ];
                    setChatDraft("s_active_a", "Draft for A");
                    setChatDraft("s_active_b", "Draft for B");
                    setChatDraft("s_active_c", "Draft for C");
                    flushChatDrafts();
                    activateChatSession(chatSessions.find(s => s.id === "s_active_a"));
                    renderChatHistorySidebar();
                }"""
            )

            # 1. Single delete active chat s_active_a -> must fall back to s_active_b (not s_arch_first or s_temp_second)
            state_after_single_del = page.evaluate(
                """async () => {
                    await deleteChatSession("s_active_a");
                    return {
                        activeId: activeSessionId,
                        tempVal: document.getElementById("chat-param-temperature-val")?.textContent,
                        sysPrompt: document.getElementById("chat-param-system-prompt")?.value,
                        tagsLabel: document.getElementById("chat-header-tags-label")?.textContent,
                        presetId: activePresetId,
                        draft: document.getElementById("chat-input")?.value,
                        tempBannerHidden: document.getElementById("temporary-chat-banner").classList.contains("hidden"),
                        archBannerHidden: document.getElementById("archived-chat-banner").classList.contains("hidden"),
                    };
                }"""
            )
            self.assertEqual(state_after_single_del["activeId"], "s_active_b")
            self.assertEqual(state_after_single_del["tempVal"], "0.65")
            self.assertEqual(state_after_single_del["sysPrompt"], "sys B")
            self.assertEqual(state_after_single_del["tagsLabel"], "Tags (2)")
            self.assertEqual(state_after_single_del["presetId"], "preset_b")
            self.assertEqual(state_after_single_del["draft"], "Draft for B")
            self.assertTrue(state_after_single_del["tempBannerHidden"])
            self.assertTrue(state_after_single_del["archBannerHidden"])

            # 2. Archive active chat s_active_b -> must fall back to s_active_c with all panels synced
            state_after_archive = page.evaluate(
                """async () => {
                    await archiveChatSession("s_active_b");
                    return {
                        activeId: activeSessionId,
                        tempVal: document.getElementById("chat-param-temperature-val")?.textContent,
                        sysPrompt: document.getElementById("chat-param-system-prompt")?.value,
                        tagsLabel: document.getElementById("chat-header-tags-label")?.textContent,
                        presetId: activePresetId,
                        draft: document.getElementById("chat-input")?.value,
                        tempBannerHidden: document.getElementById("temporary-chat-banner").classList.contains("hidden"),
                        archBannerHidden: document.getElementById("archived-chat-banner").classList.contains("hidden"),
                    };
                }"""
            )
            self.assertEqual(state_after_archive["activeId"], "s_active_c")
            self.assertEqual(state_after_archive["tempVal"], "0.45")
            self.assertEqual(state_after_archive["sysPrompt"], "sys C")
            self.assertEqual(state_after_archive["tagsLabel"], "Tags (3)")
            self.assertEqual(state_after_archive["presetId"], "preset_c")
            self.assertEqual(state_after_archive["draft"], "Draft for C")
            self.assertTrue(state_after_archive["tempBannerHidden"])
            self.assertTrue(state_after_archive["archBannerHidden"])

            # 3. Bulk delete remaining active chat s_active_c while s_arch_first, s_active_b (archived), and s_temp_second (ephemeral) remain
            #    Must NOT activate archived or temporary sessions; must create a fresh non-ephemeral chat and sync all panels.
            state_after_bulk_del = page.evaluate(
                """async () => {
                    showPaiConfirm = async () => true;
                    selectedSessionIds.clear();
                    selectedSessionIds.add("s_active_c");
                    await deleteSelectedChatSessions();
                    const activeSes = chatSessions.find(s => s && s.id === activeSessionId);
                    return {
                        activeId: activeSessionId,
                        isArchived: Boolean(activeSes && activeSes.archived),
                        isEphemeral: Boolean(activeSes && activeSes.ephemeral),
                        tagsLabel: document.getElementById("chat-header-tags-label")?.textContent,
                        tempBannerHidden: document.getElementById("temporary-chat-banner").classList.contains("hidden"),
                        archBannerHidden: document.getElementById("archived-chat-banner").classList.contains("hidden"),
                    };
                }"""
            )
            self.assertNotIn(
                state_after_bulk_del["activeId"],
                {"s_arch_first", "s_temp_second", "s_active_b", "s_active_c"},
            )
            self.assertFalse(state_after_bulk_del["isArchived"])
            self.assertFalse(state_after_bulk_del["isEphemeral"])
            self.assertEqual(state_after_bulk_del["tagsLabel"], "Tags")
            self.assertTrue(state_after_bulk_del["tempBannerHidden"])
            self.assertTrue(state_after_bulk_del["archBannerHidden"])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()


class TestArchivedChatsControlBorderContracts(unittest.TestCase):
    """CSS contract assertions for WCAG 2.2 SC 1.4.11 control border tokens."""

    def test_archived_chats_controls_use_border_control_and_border_glow(self) -> None:
        from tests._ui_modules import read_all_views_css_source

        views_css = read_all_views_css_source()

        def _extract_rule(selector: str) -> str:
            import re

            m = re.search(
                rf"{re.escape(selector)}\s*\{{([^}}]*)\}}",
                views_css,
                flags=re.DOTALL,
            )
            self.assertIsNotNone(m, f"CSS rule not found for {selector}")
            return m.group(1)

        for selector in (
            ".archived-chats-search-input",
            ".archived-chats-sort-select",
            ".btn-archived-restore",
            ".btn-archived-icon",
        ):
            body = _extract_rule(selector)
            self.assertIn(
                "border: 1px solid var(--border-control);",
                body,
                f"{selector} must use var(--border-control) for >= 3:1 border contrast",
            )
            self.assertNotIn(
                "var(--border-frost)",
                body,
                f"{selector} must not regress to low-contrast var(--border-frost)",
            )
            self.assertIn(
                "border-color: var(--border-glow);",
                _extract_rule(f"{selector}:hover"),
                f"{selector}:hover must use var(--border-glow)",
            )
            self.assertIn(
                "border-color: var(--border-glow);",
                _extract_rule(f"{selector}:focus-visible"),
                f"{selector}:focus-visible must use var(--border-glow)",
            )

        self.assertIn(
            "border-color: var(--status-danger-border);",
            _extract_rule(".btn-archived-icon.btn-archived-delete:hover"),
            ".btn-archived-icon.btn-archived-delete:hover must keep var(--status-danger-border)",
        )
