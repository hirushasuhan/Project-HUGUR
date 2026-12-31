"""Full-stack tests for sidebar chat clone and message split (T185).

Covers:
1. Bridge server `POST /api/sessions/<id>/clone` for full conversation clones and
   partial turn splits (`up_to_turn_id`), verifying linear DAG creation, flat turn
   metadata preservation (`thinking`, `model`, `sources`, `timestamp`), unchanged
   source DAG/flat JSON, and security negative controls (unauthenticated 403,
   path traversal 400, invalid payload types 400, missing session 404, missing
   turn 404).
2. UI contract checks for `.btn-clone-session`, `.btn-split-msg`, widened
   `.chat-history-row-buttons` (`max-width: 244px`), and intact `forkFromTurnId`.
3. Live Chromium Playwright E2E tests for nine-icon sidebar hover visibility,
   full sidebar clone with metadata copy, user & assistant message split,
   active-generation guard, and offline/client-only IndexedDB fallback.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from desktop import bridge_server
from research.conversation_dag import ConversationDAG

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
APP_JS = UI_DIR / "app.js"
VIEWS_CSS = UI_DIR / "styles" / "views.css"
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


class TestBridgeChatCloneAndSplitAPI(unittest.TestCase):
    """Tests bridge_server.py POST /api/sessions/<id>/clone and security guards."""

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

    def _seed_branched_session(self, sid: str = "sess_deadlock") -> dict[str, str]:
        dag = ConversationDAG(session_id=sid)
        main = dag.spawn_branch(label="Main", activate=True)
        u1 = dag.append_turn(
            main.topic_id, "user", "Why does asyncio.Lock deadlock across threads?"
        )
        a1 = dag.append_turn(
            main.topic_id,
            "assistant",
            "asyncio.Lock is bound to a single event loop and is not thread-safe.",
            parent_turn_id=u1.turn_id,
        )
        u2 = dag.append_turn(
            main.topic_id,
            "user",
            "Show me the call_soon_threadsafe fix.",
            parent_turn_id=a1.turn_id,
        )
        a2 = dag.append_turn(
            main.topic_id,
            "assistant",
            "Use loop.call_soon_threadsafe(lock.release).",
            parent_turn_id=u2.turn_id,
        )
        alt = dag.fork_from_turn(a1.turn_id, label="Queue Alt", activate=False)
        u2_alt = dag.append_turn(
            alt.topic_id,
            "user",
            "What about using a queue instead?",
            parent_turn_id=a1.turn_id,
        )
        turn_records = {
            u1.turn_id: {"timestamp": "2026-12-28T14:22:00Z"},
            a1.turn_id: {
                "timestamp": "2026-12-28T14:22:10Z",
                "thinking": "Check event loop affinity of asyncio.Lock.",
                "model": "qwen2.5-coder:14b",
                "sources": [
                    {
                        "title": "Python asyncio docs",
                        "url": "https://docs.python.org/3/library/asyncio-sync.html",
                    }
                ],
            },
            u2.turn_id: {"timestamp": "2026-12-28T14:23:00Z"},
            a2.turn_id: {
                "timestamp": "2026-12-28T14:23:12Z",
                "thinking": "Provide minimal cross-thread handoff snippet.",
                "model": "qwen2.5-coder:14b",
            },
            u2_alt.turn_id: {"timestamp": "2026-12-28T14:24:00Z"},
        }
        bridge_server._chat_job_manager.persist_session_mutation(
            sid,
            dag,
            turn_records=turn_records,
            force_compact=True,
            meta_overrides={
                "title": "Debug Python async deadlock",
                "force_title": True,
                "titleEdited": True,
                "pinned": True,
                "tags": ["python", "async"],
            },
            replace_existing_flat=True,
        )
        return {
            "u1": u1.turn_id,
            "a1": a1.turn_id,
            "u2": u2.turn_id,
            "a2": a2.turn_id,
            "u2_alt": u2_alt.turn_id,
        }

    def test_workspace_policy_registered(self) -> None:
        self.assertIsNotNone(
            bridge_server.get_bridge_route_workspace_policy(
                "POST", "/api/sessions/sess_1/clone"
            )
        )

    def test_full_clone_preserves_metadata_and_leaves_source_unchanged(self) -> None:
        self._seed_branched_session("sess_src")
        src_dag_before = (self.sessions_dir / "sess_src_dag.json").read_text(
            encoding="utf-8"
        )
        src_flat_before = (self.sessions_dir / "sess_src.json").read_text(
            encoding="utf-8"
        )

        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_src/clone",
            token=self.token,
            body={},
        )
        self.assertEqual(code, 200)
        self.assertTrue(body["success"])
        self.assertEqual(body["source_session_id"], "sess_src")
        self.assertIsNone(body["up_to_turn_id"])

        cloned = body["session"]
        new_sid = cloned["id"]
        self.assertNotEqual(new_sid, "sess_src")
        self.assertTrue(new_sid.startswith("sess_src_copy_"))
        self.assertEqual(cloned["title"], "Debug Python async deadlock (Copy)")
        self.assertTrue(cloned["titleEdited"])
        self.assertFalse(cloned["pinned"])
        self.assertFalse(cloned["archived"])
        self.assertEqual(cloned["tags"], ["python", "async"])

        msgs = cloned["messages"]
        self.assertEqual(len(msgs), 4)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(
            msgs[0]["text"], "Why does asyncio.Lock deadlock across threads?"
        )
        self.assertEqual(msgs[1]["role"], "assistant")
        self.assertEqual(
            msgs[1]["thinking"], "Check event loop affinity of asyncio.Lock."
        )
        self.assertEqual(msgs[1]["model"], "qwen2.5-coder:14b")
        self.assertEqual(len(msgs[1]["sources"]), 1)
        self.assertEqual(msgs[1]["timestamp"], "2026-12-28T14:22:10Z")

        # Clean linear DAG persisted on disk
        self.assertTrue((self.sessions_dir / f"{new_sid}_dag.json").is_file())
        self.assertTrue((self.sessions_dir / f"{new_sid}.json").is_file())
        self.assertEqual(len(body["dag"]["branches"]), 1)

        # Source session DAG and flat JSON remain completely untouched
        self.assertEqual(
            (self.sessions_dir / "sess_src_dag.json").read_text(encoding="utf-8"),
            src_dag_before,
        )
        self.assertEqual(
            (self.sessions_dir / "sess_src.json").read_text(encoding="utf-8"),
            src_flat_before,
        )

    def test_partial_turn_split_copies_prefix_and_alt_branch_path(self) -> None:
        turns = self._seed_branched_session("sess_split")
        src_dag_before = (self.sessions_dir / "sess_split_dag.json").read_text(
            encoding="utf-8"
        )

        # Split up to a1 -> only [u1, a1]
        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_split/clone",
            token=self.token,
            body={"up_to_turn_id": turns["a1"]},
        )
        self.assertEqual(code, 200)
        self.assertTrue(body["success"])
        self.assertEqual(body["up_to_turn_id"], turns["a1"])
        cloned = body["session"]
        self.assertEqual(cloned["title"], "Debug Python async deadlock (Split)")
        self.assertEqual(len(cloned["messages"]), 2)
        self.assertEqual(cloned["messages"][0]["role"], "user")
        self.assertEqual(cloned["messages"][1]["role"], "assistant")
        self.assertEqual(cloned["messages"][1]["model"], "qwen2.5-coder:14b")

        # Split up to a turn on the non-active branch -> [u1, a1, u2_alt]
        code2, body2 = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_split/clone",
            token=self.token,
            body={"up_to_turn_id": turns["u2_alt"], "title": "Queue Approach"},
        )
        self.assertEqual(code2, 200)
        self.assertEqual(body2["session"]["title"], "Queue Approach")
        self.assertEqual(len(body2["session"]["messages"]), 3)
        self.assertEqual(
            body2["session"]["messages"][2]["text"],
            "What about using a queue instead?",
        )

        # Source DAG unchanged
        self.assertEqual(
            (self.sessions_dir / "sess_split_dag.json").read_text(encoding="utf-8"),
            src_dag_before,
        )

    def test_clone_security_negative_controls(self) -> None:
        self._seed_branched_session("sess_guard")

        # 1. Missing auth token -> 403
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            body={},
        )
        self.assertEqual(code, 403)

        # 2. Path traversal in session_id -> 400
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/..%2F..%2Fetc/clone",
            token=self.token,
            body={},
        )
        self.assertEqual(code, 400)

        # 3. Path traversal in up_to_turn_id -> 400
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"up_to_turn_id": "../evil"},
        )
        self.assertEqual(code, 400)

        # 4. Non-string up_to_turn_id / title -> 400
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"up_to_turn_id": 12345},
        )
        self.assertEqual(code, 400)
        code, _ = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"title": ["not-a-string"]},
        )
        self.assertEqual(code, 400)

        # 5. Missing session -> 404
        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/nonexistent_session/clone",
            token=self.token,
            body={},
        )
        self.assertEqual(code, 404)
        self.assertEqual(body.get("error_code"), "session_not_found")

        # 6. Missing up_to_turn_id -> 404
        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"up_to_turn_id": "turn_does_not_exist"},
        )
        self.assertEqual(code, 404)
        self.assertEqual(body.get("error_code"), "turn_not_found")

        # 7. mode='split' without up_to_turn_id (or blank) -> 400
        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"mode": "split"},
        )
        self.assertEqual(code, 400)
        self.assertIn("up_to_turn_id", body.get("error", ""))

        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"mode": "split", "up_to_turn_id": "   "},
        )
        self.assertEqual(code, 400)
        self.assertIn("up_to_turn_id", body.get("error", ""))

        # 8. Invalid mode value or type -> 400
        for bad_mode in ("invalid", 123, ["split"]):
            code, body = _http_request(
                self.port,
                "POST",
                "/api/sessions/sess_guard/clone",
                token=self.token,
                body={"mode": bad_mode},
            )
            self.assertEqual(code, 400)
            self.assertIn("mode", body.get("error", ""))

        # 9. Explicit mode='clone' without up_to_turn_id -> 200 full clone
        code, body = _http_request(
            self.port,
            "POST",
            "/api/sessions/sess_guard/clone",
            token=self.token,
            body={"mode": "clone"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(body.get("success"))
        self.assertGreaterEqual(len(body["session"]["messages"]), 1)
        self.assertTrue(
            all(m.get("source_turn_id") for m in body["session"]["messages"])
        )


class TestChatCloneAndSplitUiContracts(unittest.TestCase):
    """Static UI contract checks for sidebar clone, message split, and CSS width."""

    def test_ui_contracts_present(self) -> None:
        from tests._ui_modules import (
            read_all_ui_modules_source,
            read_all_views_css_source,
        )

        app_src = read_all_ui_modules_source()
        css_src = read_all_views_css_source()

        self.assertIn("async function cloneOrSplitChatSession(", app_src)
        self.assertIn("btn-clone-session", app_src)
        self.assertIn('title="Clone conversation"', app_src)
        self.assertGreaterEqual(app_src.count("btn-split-msg"), 4)
        self.assertIn("async function forkFromTurnId(", app_src)
        self.assertIn("/branches/fork", app_src)

        m = re.search(
            r"\.chat-history-item:hover\s+\.chat-history-row-buttons[^{]*\{[^}]*max-width:\s*(\d+)px",
            css_src,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "Expanded .chat-history-row-buttons rule not found")
        assert m is not None
        self.assertGreaterEqual(int(m.group(1)), 244)


class _MockCloneUiHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/sessions/<id>/clone for Playwright."""

    recorded_requests: list[tuple[str, str, dict[str, Any]]] = []
    clone_mode: str = "ok"  # "ok" | "not_found"
    clone_counter: int = 0
    seeded_messages: dict[str, list[dict[str, Any]]] = {}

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
            if path.startswith("/api/sessions/") and path.endswith("/dag"):
                self._send_json({"success": True, "branches": [], "active_path": []})
                return
            self._send_json({"success": True, "data": {}})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except json.JSONDecodeError:
            body = {}
        self.__class__.recorded_requests.append(("POST", path, body))

        if path.startswith("/api/sessions/") and path.endswith("/clone"):
            if self.__class__.clone_mode == "not_found":
                self._send_json(
                    {
                        "success": False,
                        "error": "Session not found.",
                        "error_code": "session_not_found",
                    },
                    status=404,
                )
                return
            parts = path.strip("/").split("/")
            src_sid = parts[2] if len(parts) >= 4 else "unknown"
            mode = body.get("mode")
            up_to = body.get("up_to_turn_id")
            if mode == "split" and not (isinstance(up_to, str) and up_to.strip()):
                self._send_json(
                    {
                        "success": False,
                        "error": "Field 'up_to_turn_id' is required when mode is 'split'.",
                    },
                    status=400,
                )
                return
            self.__class__.clone_counter += 1
            new_sid = f"{src_sid}_copy_{self.__class__.clone_counter}"
            msgs = list(self.__class__.seeded_messages.get(src_sid, []))
            if up_to:
                idx = next(
                    (i for i, m in enumerate(msgs) if m.get("turn_id") == up_to),
                    len(msgs) - 1,
                )
                msgs = msgs[: idx + 1]
            copied_msgs = [
                {
                    **m,
                    "source_turn_id": m.get("turn_id"),
                    "turn_id": f"{new_sid}_t{i + 1}",
                }
                for i, m in enumerate(msgs)
            ]
            self._send_json(
                {
                    "success": True,
                    "source_session_id": src_sid,
                    "up_to_turn_id": up_to,
                    "session": {
                        "id": new_sid,
                        "title": body.get("title") or f"{src_sid} (Copy)",
                        "titleEdited": True,
                        "pinned": False,
                        "archived": False,
                        "messages": copied_msgs,
                    },
                },
                status=200,
            )
            return

        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed (set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail).",
)
class TestChatCloneAndSplitPlaywright(unittest.TestCase):
    """Live Chromium Playwright E2E tests for sidebar clone and message split."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright is not installed.")
        _MockCloneUiHandler.recorded_requests = []
        _MockCloneUiHandler.clone_mode = "ok"
        _MockCloneUiHandler.clone_counter = 0
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockCloneUiHandler)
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
        _MockCloneUiHandler.recorded_requests.clear()
        _MockCloneUiHandler.clone_mode = "ok"
        _MockCloneUiHandler.seeded_messages = {
            "s_deadlock": [
                {
                    "role": "user",
                    "text": "Why does asyncio.Lock deadlock across threads?",
                    "turn_id": "t_u1",
                },
                {
                    "role": "assistant",
                    "text": "asyncio.Lock is bound to a single event loop and is not thread-safe.",
                    "turn_id": "t_a1",
                    "model": "qwen2.5-coder:14b",
                },
                {
                    "role": "user",
                    "text": "Show me the call_soon_threadsafe fix.",
                    "turn_id": "t_u2",
                },
                {
                    "role": "assistant",
                    "text": "Use loop.call_soon_threadsafe(lock.release).",
                    "turn_id": "t_a2",
                    "model": "qwen2.5-coder:14b",
                },
            ]
        }
        context = self.browser.new_context(
            viewport={"width": 1440, "height": 900}, bypass_csp=True
        )
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        page.wait_for_function(
            "typeof chatHistoryStore !== 'undefined' && typeof cloneOrSplitChatSession === 'function'"
        )
        page.evaluate(
            """async () => {
                await ensureChatHistoryReady();
                const now = Date.now();
                const seeded = [
                    {
                        id: "s_deadlock",
                        title: "Debug Python async deadlock",
                        createdAt: new Date(now - 7200000).toISOString(),
                        updatedAt: new Date(now - 3600000).toISOString(),
                        pinned: true,
                        titleEdited: true,
                        archived: false,
                        archivedAt: null,
                        folderId: "folder_py",
                        tags: ["python", "async"],
                        presetId: "preset_coder",
                        inferenceParams: {
                            custom_system_prompt: "Be concise.",
                            temperature: 0.2,
                            top_p: 0.85,
                            max_tokens: 1024,
                            num_ctx: 8192,
                        },
                        messages: [
                            { role: "user", text: "Why does asyncio.Lock deadlock across threads?", turn_id: "t_u1" },
                            { role: "assistant", text: "asyncio.Lock is bound to a single event loop and is not thread-safe.", turn_id: "t_a1", model: "qwen2.5-coder:14b" },
                            { role: "user", text: "Show me the call_soon_threadsafe fix.", turn_id: "t_u2" },
                            { role: "assistant", text: "Use loop.call_soon_threadsafe(lock.release).", turn_id: "t_a2", model: "qwen2.5-coder:14b" },
                        ],
                        _messagesLoaded: true,
                    },
                ];
                chatFolders = [{ id: "folder_py", name: "Python", parentId: null, collapsed: false }];
                chatSessions = seeded;
                activeSessionId = "s_deadlock";
                await saveChatSessions("s_deadlock", { immediate: true });
                renderChatHistorySidebar();
                loadSessionMessages(chatSessions[0]);
            }"""
        )
        return context, page

    def test_sidebar_clone_and_nine_icon_layout(self) -> None:
        context, page = self._open_seeded_page()
        try:
            row = page.locator('.chat-history-item[data-session-id="s_deadlock"]')
            row.hover()
            page.evaluate(
                """() => Promise.all(
                    document.getAnimations()
                        .filter((a) => a instanceof CSSTransition)
                        .map((a) => a.finished.catch(() => {}))
                ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
            )

            metrics = row.evaluate(
                """(el) => {
                    const bar = el.querySelector('.chat-history-row-buttons');
                    const btns = Array.from(bar.querySelectorAll('button'));
                    const cloneBtn = bar.querySelector('.btn-clone-session');
                    return {
                        count: btns.length,
                        scrollWidth: bar.scrollWidth,
                        clientWidth: bar.clientWidth,
                        cloneTitle: cloneBtn ? cloneBtn.getAttribute('title') : null,
                        cloneIndex: cloneBtn ? btns.indexOf(cloneBtn) : -1,
                    };
                }"""
            )
            self.assertEqual(metrics["count"], 9)
            self.assertEqual(metrics["cloneTitle"], "Clone conversation")
            self.assertEqual(metrics["cloneIndex"], 5)
            self.assertLessEqual(metrics["scrollWidth"], metrics["clientWidth"] + 2)

            row.locator(".btn-clone-session").click()
            page.wait_for_function("activeSessionId !== 's_deadlock'")

            state = page.evaluate(
                """() => {
                    const cloned = chatSessions.find((s) => s.id === activeSessionId);
                    const orig = chatSessions.find((s) => s.id === 's_deadlock');
                    return { cloned, origCount: orig ? orig.messages.length : -1, origPinned: orig ? orig.pinned : null };
                }"""
            )
            cloned = state["cloned"]
            self.assertIsNotNone(cloned)
            self.assertEqual(cloned["title"], "Debug Python async deadlock (Copy)")
            self.assertEqual(cloned["folderId"], "folder_py")
            self.assertEqual(cloned["tags"], ["python", "async"])
            self.assertEqual(cloned["presetId"], "preset_coder")
            self.assertEqual(cloned["inferenceParams"]["temperature"], 0.2)
            self.assertTrue(cloned["titleEdited"])
            self.assertFalse(cloned["pinned"])
            self.assertEqual(len(cloned["messages"]), 4)
            # Original untouched
            self.assertEqual(state["origCount"], 4)
            self.assertTrue(state["origPinned"])

            clone_posts = [
                r
                for r in _MockCloneUiHandler.recorded_requests
                if r[1].endswith("/clone")
            ]
            self.assertEqual(len(clone_posts), 1)
            self.assertEqual(clone_posts[0][1], "/api/sessions/s_deadlock/clone")
            self.assertNotIn("up_to_turn_id", clone_posts[0][2])
        finally:
            context.close()

    def test_message_split_assistant_and_user_turns_plus_guards(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # Verify Split button appears on both user and assistant messages
            split_btns = page.locator("#messages-list .btn-split-msg")
            self.assertEqual(split_btns.count(), 4)

            # Click Split on the first assistant reply (turn t_a1 -> index 1)
            page.locator(
                '#messages-list .message[data-turn-id="t_a1"] .btn-split-msg'
            ).click()
            page.wait_for_function("activeSessionId !== 's_deadlock'")

            split_state = page.evaluate(
                """() => {
                    const splitSes = chatSessions.find((s) => s.id === activeSessionId);
                    const origSes = chatSessions.find((s) => s.id === 's_deadlock');
                    return {
                        splitTitle: splitSes ? splitSes.title : null,
                        splitLen: splitSes ? splitSes.messages.length : -1,
                        origLen: origSes ? origSes.messages.length : -1,
                    };
                }"""
            )
            self.assertEqual(
                split_state["splitTitle"], "Debug Python async deadlock (Split)"
            )
            self.assertEqual(split_state["splitLen"], 2)
            self.assertEqual(split_state["origLen"], 4)

            clone_posts = [
                r
                for r in _MockCloneUiHandler.recorded_requests
                if r[1].endswith("/clone")
            ]
            self.assertEqual(len(clone_posts), 1)
            self.assertEqual(clone_posts[0][2].get("up_to_turn_id"), "t_a1")

            # Active-generation guard: block clone/split while session is generating
            blocked = page.evaluate(
                """async () => {
                    const prevCount = chatSessions.length;
                    const origGen = isSessionGenerating;
                    isSessionGenerating = (sid) => sid === activeSessionId;
                    try {
                        const res = await cloneOrSplitChatSession(activeSessionId);
                        return { res, countDelta: chatSessions.length - prevCount };
                    } finally {
                        isSessionGenerating = origGen;
                    }
                }"""
            )
            self.assertIsNone(blocked["res"])
            self.assertEqual(blocked["countDelta"], 0)

            # Offline / 404 client-only fallback: slice locally from IndexedDB messages
            _MockCloneUiHandler.clone_mode = "not_found"
            fallback_res = page.evaluate(
                """async () => {
                    await switchChatSession("s_deadlock");
                    const res = await cloneOrSplitChatSession("s_deadlock", { upToTurnId: "t_u1" });
                    return {
                        id: res ? res.id : null,
                        title: res ? res.title : null,
                        len: res ? res.messages.length : -1,
                        firstText: res && res.messages[0] ? res.messages[0].text : null,
                    };
                }"""
            )
            self.assertIsNotNone(fallback_res["id"])
            self.assertEqual(
                fallback_res["title"], "Debug Python async deadlock (Split)"
            )
            self.assertEqual(fallback_res["len"], 1)
            self.assertEqual(
                fallback_res["firstText"],
                "Why does asyncio.Lock deadlock across threads?",
            )
        finally:
            context.close()

    def test_chunked_local_split_attachment_alignment_and_origin_banner(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # --- Case A: Chunked history (> HISTORY_TAIL_WINDOW_SIZE=16) without turn_ids ---
            _MockCloneUiHandler.recorded_requests = []
            _MockCloneUiHandler.clone_mode = "ok"

            page.evaluate(
                """async () => {
                    const chunkedMsgs = [];
                    for (let i = 0; i < 22; i++) {
                        const isUser = i % 2 === 0;
                        const rec = {
                            id: `chunk_msg_${i}`,
                            role: isUser ? "user" : "assistant",
                            text: isUser ? `Chunked user prompt #${i}` : `Chunked assistant reply #${i}`,
                        };
                        if (i === 0) {
                            rec.attachments = [{ name: "schema.sql", size: 120, type: "text" }];
                        } else if (i === 18) {
                            rec.attachments = [{ name: "migration.sql", size: 240, type: "text" }];
                        }
                        chunkedMsgs.push(rec);
                    }
                    const chunkedSession = {
                        id: "s_chunked_local",
                        title: "API Migration Debug",
                        createdAt: "2026-04-06T12:00:00Z",
                        updatedAt: "2026-04-06T12:05:00Z",
                        pinned: false,
                        archived: false,
                        messages: chunkedMsgs,
                        _messagesLoaded: true,
                    };
                    chatSessions.unshift(chunkedSession);
                    await saveChatSessions(chunkedSession.id, { immediate: true });
                    await switchChatSession(chunkedSession.id);
                    renderChatHistorySidebar();
                }"""
            )
            page.wait_for_selector(
                '#messages-list .message.user[data-session-msg-id="chunk_msg_18"] .btn-split-msg'
            )

            # Click Split on chunk_msg_18 (index 18 in 22-msg session, mounted in 16-msg tail)
            page.locator(
                '#messages-list .message.user[data-session-msg-id="chunk_msg_18"] .btn-split-msg'
            ).click()
            page.wait_for_function("activeSessionId !== 's_chunked_local'")

            # Verify ZERO /clone backend requests were sent (no silent full-session clone!)
            clone_posts = [
                r
                for r in _MockCloneUiHandler.recorded_requests
                if r[1].endswith("/clone")
            ]
            self.assertEqual(
                len(clone_posts),
                0,
                f"Expected no /clone POST when turn_id is absent, got: {clone_posts}",
            )

            chunked_res = page.evaluate(
                """() => {
                    const ses = chatSessions.find((s) => s.id === activeSessionId);
                    const banner = document.getElementById("split-origin-banner");
                    const textEl = document.getElementById("split-origin-banner-text");
                    const badgeEl = document.getElementById("split-origin-banner-badge");
                    const srcBtn = document.getElementById("btn-split-origin-view-source");
                    return {
                        len: ses ? ses.messages.length : -1,
                        lastText: ses && ses.messages.length ? ses.messages[ses.messages.length - 1].text : null,
                        bannerVisible: Boolean(banner && !banner.classList.contains("hidden")),
                        bannerText: textEl ? textEl.textContent : "",
                        badgeText: badgeEl ? badgeEl.textContent : "",
                        viewSourceVisible: Boolean(srcBtn && !srcBtn.classList.contains("hidden")),
                    };
                }"""
            )
            self.assertEqual(chunked_res["len"], 19)
            self.assertEqual(chunked_res["lastText"], "Chunked user prompt #18")
            self.assertTrue(chunked_res["bannerVisible"])
            self.assertIn("API Migration Debug", chunked_res["bannerText"])
            self.assertIn("19 messages", chunked_res["bannerText"])
            self.assertIn("2 attachments preserved", chunked_res["bannerText"])
            self.assertEqual(chunked_res["badgeText"], "Local History")
            self.assertTrue(chunked_res["viewSourceVisible"])

            # Capture visual verification screenshot of the split-origin banner
            page.set_viewport_size({"width": 1280, "height": 840})
            page.screenshot(path="/tmp/split_origin_banner_verification.png")

            # Click "View source" -> returns to source session and hides split banner
            split_sid = page.evaluate("activeSessionId")
            page.locator("#btn-split-origin-view-source").click()
            page.wait_for_function("activeSessionId === 's_chunked_local'")
            self.assertTrue(
                page.evaluate(
                    'document.getElementById("split-origin-banner").classList.contains("hidden")'
                )
            )

            # Switch back to split session and dismiss banner
            page.evaluate(f"switchChatSession({json.dumps(split_sid)})")
            page.wait_for_function(
                '!document.getElementById("split-origin-banner").classList.contains("hidden")'
            )
            page.locator("#btn-split-origin-dismiss").click()
            page.wait_for_function(
                'document.getElementById("split-origin-banner").classList.contains("hidden")'
            )

            # --- Case B: Synced split with client-only error record + attachment alignment ---
            _MockCloneUiHandler.recorded_requests = []
            _MockCloneUiHandler.seeded_messages["s_synced_err"] = [
                {"role": "user", "text": "Inspect schema.sql", "turn_id": "t_sync_u1"},
                {"role": "assistant", "text": "Looks good", "turn_id": "t_sync_a1"},
                {"role": "user", "text": "Check migration.sql", "turn_id": "t_sync_u2"},
                {"role": "assistant", "text": "Ready to run", "turn_id": "t_sync_a2"},
            ]
            page.evaluate(
                """async () => {
                    const syncedSes = {
                        id: "s_synced_err",
                        title: '<img src=x onerror="window.__splitBannerXss=1">Synced Session',
                        createdAt: "2026-04-06T12:10:00Z",
                        updatedAt: "2026-04-06T12:15:00Z",
                        pinned: false,
                        archived: false,
                        messages: [
                            { id: "sm_1", role: "user", text: "Inspect schema.sql", turn_id: "t_sync_u1", attachments: [{ name: "schema.sql", size: 120, type: "text" }] },
                            { id: "sm_err", role: "assistant", text: "Temporary network error", isError: true },
                            { id: "sm_2", role: "assistant", text: "Looks good", turn_id: "t_sync_a1" },
                            { id: "sm_3", role: "user", text: "Check migration.sql", turn_id: "t_sync_u2", attachments: [{ name: "migration.sql", size: 240, type: "text" }] },
                            { id: "sm_4", role: "assistant", text: "Ready to run", turn_id: "t_sync_a2" },
                        ],
                        _messagesLoaded: true,
                    };
                    chatSessions.unshift(syncedSes);
                    await saveChatSessions(syncedSes.id, { immediate: true });
                    await switchChatSession(syncedSes.id);
                }"""
            )
            page.wait_for_selector(
                '#messages-list .message.user[data-turn-id="t_sync_u2"] .btn-split-msg'
            )
            page.locator(
                '#messages-list .message.user[data-turn-id="t_sync_u2"] .btn-split-msg'
            ).click()
            page.wait_for_function("activeSessionId !== 's_synced_err'")

            clone_posts = [
                r
                for r in _MockCloneUiHandler.recorded_requests
                if r[1].endswith("/clone")
            ]
            self.assertEqual(len(clone_posts), 1)
            self.assertEqual(clone_posts[0][2].get("mode"), "split")
            self.assertEqual(clone_posts[0][2].get("up_to_turn_id"), "t_sync_u2")

            synced_res = page.evaluate(
                """() => {
                    const ses = chatSessions.find((s) => s.id === activeSessionId);
                    const banner = document.getElementById("split-origin-banner");
                    const textEl = document.getElementById("split-origin-banner-text");
                    const badgeEl = document.getElementById("split-origin-banner-badge");
                    return {
                        len: ses ? ses.messages.length : -1,
                        att0: ses && ses.messages[0] && ses.messages[0].attachments ? ses.messages[0].attachments.map(a => a.name) : [],
                        att1: ses && ses.messages[1] && ses.messages[1].attachments ? ses.messages[1].attachments.map(a => a.name) : [],
                        att2: ses && ses.messages[2] && ses.messages[2].attachments ? ses.messages[2].attachments.map(a => a.name) : [],
                        badgeText: badgeEl ? badgeEl.textContent : "",
                        bannerText: textEl ? textEl.textContent : "",
                        xssImgCount: banner ? banner.querySelectorAll("img").length : -1,
                        xssTriggered: Boolean(window.__splitBannerXss),
                    };
                }"""
            )
            self.assertEqual(synced_res["len"], 3)
            self.assertEqual(synced_res["att0"], ["schema.sql"])
            self.assertEqual(synced_res["att1"], [])
            self.assertEqual(synced_res["att2"], ["migration.sql"])
            self.assertEqual(synced_res["badgeText"], "Synced History")
            self.assertIn("2 attachments preserved", synced_res["bannerText"])
            # XSS negative control: HTML in source title must render as text, never DOM elements
            self.assertEqual(synced_res["xssImgCount"], 0)
            self.assertFalse(synced_res["xssTriggered"])

            # --- Case C: Unresolvable split target negative control ---
            _MockCloneUiHandler.recorded_requests = []
            unresolvable = page.evaluate(
                """async () => {
                    const prevCount = chatSessions.length;
                    const orphanEl = document.createElement("div");
                    const res = await cloneOrSplitChatSession("s_synced_err", { messageEl: orphanEl });
                    return { res, countDelta: chatSessions.length - prevCount };
                }"""
            )
            self.assertIsNone(unresolvable["res"])
            self.assertEqual(unresolvable["countDelta"], 0)
            self.assertEqual(
                len(
                    [
                        r
                        for r in _MockCloneUiHandler.recorded_requests
                        if r[1].endswith("/clone")
                    ]
                ),
                0,
            )
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
