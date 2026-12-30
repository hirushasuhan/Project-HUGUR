"""Playwright E2E tests for inline MCP approval persistence, error retry, and deny checks.

Verifies:
1. Approving (`Allow Once` / `Always Allow (Session)`) or denying (`Deny`) clears
   `pending_mcp_confirmation` on `sessionMsgRef` and its active version, writes
   `mcp_confirmation_resolution`, persists via `saveChatSessions()`, and renders a
   compact read-only resolved card across chat switches and full page reloads.
2. Transient execution failures (HTTP 400 / HTTP 500 / `{ success: false }`) keep
   the card interactive with an inline error banner, `Execution Failed` badge,
   `Retry` primary button, and working `Retry` and `Deny` recovery paths.
3. Permanent policy rejections (HTTP 403 `PermissionDenied`) lock the card as
   `Blocked by Policy` and persist that resolution across reloads.
4. Failed `Deny` requests (non-OK HTTP or `{ success: false }`) keep `Deny`
   enabled, show an inline error notice, and do not falsely claim ToolFirewall
   logging succeeded.
5. Multi-version assistant messages maintain independent MCP approval/resolution
   state per version when switching versions.
6. Negative control: hostile HTML in server error or resolution fields is escaped
   and never executes script.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _McpApprovalMockHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and programmable /api/mcp/call_tool responses."""

    call_tool_queue: list[tuple[int, dict[str, Any]]] = []
    recorded_calls: list[dict[str, Any]] = []
    sessions_store: dict[str, dict[str, Any]] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send_json(
        self, payload: dict[str, Any] | list[Any], status: int = 200
    ) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "ready": True})
                return
            if path == "/api/sessions":
                items = list(self.__class__.sessions_store.values())
                self._send_json({"success": True, "sessions": items})
                return
            if path.startswith("/api/sessions/"):
                sid = path.split("/api/sessions/", 1)[1].split("/", 1)[0]
                ses = self.__class__.sessions_store.get(sid)
                if ses is not None:
                    self._send_json({"success": True, "session": ses})
                else:
                    self._send_json(
                        {"success": False, "error": "Not found"}, status=404
                    )
                return
            if path == "/api/security/status":
                self._send_json(
                    {
                        "success": True,
                        "pending_actions": [],
                        "recent_resolved": [],
                        "mcp_servers": [],
                    }
                )
                return
            if path == "/api/system/preflight":
                self._send_json({"success": True, "ready": True, "checks": []})
                return
            self._send_json({"success": True})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        if path == "/api/mcp/call_tool":
            self.__class__.recorded_calls.append(body)
            if self.__class__.call_tool_queue:
                status, resp = self.__class__.call_tool_queue.pop(0)
            else:
                status, resp = 200, {"success": True, "result": "Completed."}
            self._send_json(resp, status=status)
            return
        if path == "/api/sessions" or path.startswith("/api/sessions/"):
            ses = body.get("session") if isinstance(body.get("session"), dict) else body
            if isinstance(ses, dict) and ses.get("id"):
                self.__class__.sessions_store[str(ses["id"])] = ses
            self._send_json({"success": True})
            return
        self._send_json({"success": True})

    def do_PUT(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        if path.startswith("/api/sessions/"):
            ses = body.get("session") if isinstance(body.get("session"), dict) else body
            if isinstance(ses, dict) and ses.get("id"):
                self.__class__.sessions_store[str(ses["id"])] = ses
        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed in this Python environment.",
)
class TestMcpApprovalPersistenceAndRetry(unittest.TestCase):
    """Live Chromium E2E tests for inline MCP approval persistence and error retry."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright is not installed.")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _McpApprovalMockHandler)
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

    def setUp(self) -> None:
        _McpApprovalMockHandler.call_tool_queue = []
        _McpApprovalMockHandler.recorded_calls = []
        _McpApprovalMockHandler.sessions_store = {}

    def _open_seeded_page(
        self, sessions: list[dict[str, Any]], active_id: str
    ) -> tuple[Any, Any]:
        for ses in sessions:
            _McpApprovalMockHandler.sessions_store[str(ses["id"])] = ses
        context = self.browser.new_context(
            viewport={"width": 1440, "height": 900}, bypass_csp=True
        )
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        page.wait_for_function(
            "typeof chatHistoryStore !== 'undefined' && typeof switchChatSession === 'function'"
        )
        page.evaluate(
            """async ({ sessions, activeId }) => {
                await ensureChatHistoryReady();
                chatSessions = sessions;
                activeSessionId = activeId;
                for (const s of sessions) {
                    chatHistoryStore.markDirty(s.id);
                }
                await chatHistoryStore.flushDirty();
                renderChatHistorySidebar();
                const activeSes = chatSessions.find((s) => s.id === activeId);
                if (activeSes) {
                    loadSessionMessages(activeSes);
                }
            }""",
            {"sessions": sessions, "activeId": active_id},
        )
        return context, page

    def _make_pending_session(
        self,
        sid: str,
        title: str,
        *,
        server: str = "github-mcp",
        tool: str = "create_branch",
        risk: str = "WRITE",
        arguments: dict[str, Any] | None = None,
        reason: str = "Side-effect tool execution",
    ) -> dict[str, Any]:
        return {
            "id": sid,
            "title": title,
            "createdAt": "2026-12-29T10:00:00Z",
            "updatedAt": "2026-12-29T10:05:00Z",
            "archived": False,
            "messages": [
                {"id": f"{sid}_u1", "role": "user", "text": "Run the release action"},
                {
                    "id": f"{sid}_a1",
                    "role": "assistant",
                    "text": "Ready to run the MCP tool.",
                    "pending_mcp_confirmation": {
                        "server": server,
                        "tool": tool,
                        "risk": risk,
                        "arguments": arguments
                        or {"repo": "hugur/studio", "branch": "release/v2.4.0"},
                        "reason": reason,
                        "tainted": False,
                    },
                },
            ],
            "_messagesLoaded": True,
        }

    def test_allow_once_and_session_allow_persist_across_chat_switch_and_reload(
        self,
    ) -> None:
        s1 = self._make_pending_session(
            "s_mcp_allow", "Release Branch", tool="create_branch"
        )
        s2 = self._make_pending_session(
            "s_mcp_sess", "Release Issue", tool="create_issue"
        )
        _McpApprovalMockHandler.call_tool_queue = [
            (
                200,
                {
                    "success": True,
                    "result": "Branch release/v2.4.0 created.",
                    "session_approved": False,
                },
            ),
            (
                200,
                {
                    "success": True,
                    "result": "Issue #240 filed.",
                    "session_approved": True,
                },
            ),
        ]

        context, page = self._open_seeded_page([s1, s2], "s_mcp_allow")
        try:
            card = page.locator(".hitl-action-card").first
            card.wait_for(state="visible")
            self.assertEqual(card.locator(".btn-approve-mcp-tool").count(), 1)

            card.locator(".btn-approve-mcp-tool").click()
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
            )
            self.assertEqual(
                card.locator(".hitl-status-badge").text_content(), "Allowed Once"
            )
            self.assertEqual(card.locator(".hitl-actions button").count(), 0)
            self.assertEqual(
                card.locator(".hitl-args-toggle").get_attribute("aria-expanded"),
                "false",
            )

            # Verify stored record cleared pending_mcp_confirmation and wrote resolution
            persisted = page.evaluate(
                """() => {
                    const s = chatSessions.find((x) => x.id === 's_mcp_allow');
                    const m = s.messages[1];
                    return {
                        pending: m.pending_mcp_confirmation,
                        resolution: m.mcp_confirmation_resolution,
                    };
                }"""
            )
            self.assertIsNone(persisted["pending"])
            self.assertEqual(persisted["resolution"]["decision"], "approved")
            self.assertEqual(persisted["resolution"]["badgeText"], "Allowed Once")

            # Switch to second session and approve for session
            page.evaluate("switchChatSession('s_mcp_sess')")
            card2 = page.locator(".hitl-action-card").first
            card2.locator(".btn-always-allow-mcp-tool").click()
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-resolved.is-session-approved') !== null"
            )
            self.assertEqual(
                card2.locator(".hitl-status-badge").text_content(), "Allowed (Session)"
            )
            self.assertEqual(card2.locator(".hitl-actions button").count(), 0)

            # Switch back to first session: must stay read-only resolved with zero buttons
            page.evaluate("switchChatSession('s_mcp_allow')")
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
            )
            card_back = page.locator(".hitl-action-card").first
            self.assertEqual(
                card_back.locator(".hitl-status-badge").text_content(), "Allowed Once"
            )
            self.assertEqual(card_back.locator(".hitl-actions button").count(), 0)
            # Collapsible arguments still toggle cleanly on hydrated resolved card
            self.assertEqual(
                card_back.locator(".hitl-args-toggle").get_attribute("aria-expanded"),
                "false",
            )
            card_back.locator(".hitl-args-toggle").click()
            self.assertEqual(
                card_back.locator(".hitl-args-toggle").get_attribute("aria-expanded"),
                "true",
            )

            # Flush IndexedDB/storage and reload full page
            page.evaluate("async () => { await chatHistoryStore.flushDirty(); }")
            page.reload(wait_until="load")
            page.wait_for_function(
                "typeof switchChatSession === 'function' && Array.isArray(chatSessions) && chatSessions.length > 0"
            )
            page.evaluate("switchChatSession('s_mcp_allow')")
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
            )
            reloaded_card = page.locator(".hitl-action-card").first
            self.assertEqual(
                reloaded_card.locator(".hitl-status-badge").text_content(),
                "Allowed Once",
            )
            self.assertEqual(reloaded_card.locator(".hitl-actions button").count(), 0)
        finally:
            context.close()

    def test_transient_error_unlocks_retry_and_allows_recovery_or_deny(self) -> None:
        s1 = self._make_pending_session(
            "s_mcp_retry",
            "Release Issue Retry",
            tool="create_issue",
            arguments={"repo": "hugur/studio", "title": "Release v2.4.0 tracking"},
        )
        s2 = self._make_pending_session(
            "s_mcp_retry_deny", "Release Tag Deny", tool="create_tag"
        )
        _McpApprovalMockHandler.call_tool_queue = [
            (
                400,
                {
                    "success": False,
                    "error": "Transient error: GitHub MCP server timed out after 15s. Your approval was not consumed.",
                },
            ),
            (500, {"success": False, "error": "Upstream MCP worker returned 500"}),
            (
                200,
                {
                    "success": True,
                    "result": "Issue #241 created.",
                    "session_approved": False,
                },
            ),
            (400, {"success": False, "error": "Temporary rate limit"}),
            (200, {"success": True, "denied": True}),
        ]

        context, page = self._open_seeded_page([s1, s2], "s_mcp_retry")
        try:
            card = page.locator(".hitl-action-card").first
            card.locator(".btn-approve-mcp-tool").click()

            # HTTP 400 transient error keeps card unlocked with Retry + inline banner
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-error') !== null"
            )
            self.assertFalse(
                page.evaluate(
                    "document.querySelector('.hitl-action-card').classList.contains('is-resolved')"
                )
            )
            self.assertEqual(
                card.locator(".hitl-status-badge").text_content(), "Execution Failed"
            )
            self.assertIn(
                "timed out after 15s",
                card.locator(".hitl-error-notice").text_content() or "",
            )
            retry_btn = card.locator(".btn-approve-mcp-tool")
            self.assertEqual(retry_btn.text_content(), "Retry")
            self.assertFalse(retry_btn.is_disabled())
            self.assertFalse(card.locator(".btn-deny-mcp-tool").is_disabled())

            # Retry hits HTTP 500 -> stays unlocked with updated error notice
            retry_btn.click()
            page.wait_for_function(
                "document.querySelector('.hitl-error-notice')?.textContent?.includes('500')"
            )
            self.assertFalse(retry_btn.is_disabled())

            # Second retry hits HTTP 200 -> resolves and persists
            retry_btn.click()
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
            )
            self.assertEqual(card.locator(".hitl-actions button").count(), 0)
            self.assertEqual(card.locator(".hitl-error-notice").count(), 0)

            # On second session, transient failure followed by Deny succeeds
            page.evaluate("switchChatSession('s_mcp_retry_deny')")
            card2 = page.locator(".hitl-action-card").first
            card2.locator(".btn-approve-mcp-tool").click()
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-error') !== null"
            )
            card2.locator(".btn-deny-mcp-tool").click()
            page.wait_for_function(
                "document.querySelector('.hitl-action-card.is-resolved.is-denied') !== null"
            )
            self.assertEqual(
                card2.locator(".hitl-status-badge").text_content(), "Denied"
            )
            self.assertIn(
                "ToolFirewall",
                card2.locator(".hitl-detail").text_content() or "",
            )
        finally:
            context.close()

    def test_http_403_policy_block_and_deny_failure_recovery(self) -> None:
        with self.subTest("http_403_permission_denied_locks_card_as_blocked_by_policy"):
            s1 = self._make_pending_session(
                "s_mcp_403",
                "Policy Blocked Tool",
                tool="delete_repo",
                risk="DESTRUCTIVE",
            )
            _McpApprovalMockHandler.call_tool_queue = [
                (
                    403,
                    {
                        "success": False,
                        "error": "PermissionDenied: Server is locked in read-only mode.",
                    },
                )
            ]
            context, page = self._open_seeded_page([s1], "s_mcp_403")
            try:
                card = page.locator(".hitl-action-card").first
                card.locator(".btn-approve-mcp-tool").click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-resolved.is-blocked') !== null"
                )
                self.assertEqual(
                    card.locator(".hitl-status-badge").text_content(),
                    "Blocked by Policy",
                )
                self.assertEqual(card.locator(".hitl-actions button").count(), 0)
                self.assertIn(
                    "read-only mode",
                    card.locator(".hitl-detail").text_content() or "",
                )

                # Verify persisted across reload
                page.evaluate("async () => { await chatHistoryStore.flushDirty(); }")
                page.reload(wait_until="load")
                page.wait_for_function(
                    "typeof switchChatSession === 'function' && Array.isArray(chatSessions) && chatSessions.length > 0"
                )
                page.evaluate("switchChatSession('s_mcp_403')")
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-resolved.is-blocked') !== null"
                )
                self.assertEqual(
                    page.locator(".hitl-action-card .hitl-actions button").count(), 0
                )
            finally:
                context.close()

        with self.subTest("deny_failure_keeps_card_actionable_and_reports_error"):
            s2 = self._make_pending_session("s_mcp_deny_err", "Deny Failure Flow")
            _McpApprovalMockHandler.call_tool_queue = [
                (
                    500,
                    {"success": False, "error": "ToolFirewall audit write unavailable"},
                ),
                (200, {"success": False, "error": "Denial rejected by bridge"}),
                (200, {"success": True, "denied": True}),
            ]
            context, page = self._open_seeded_page([s2], "s_mcp_deny_err")
            try:
                card = page.locator(".hitl-action-card").first
                deny_btn = card.locator(".btn-deny-mcp-tool")

                # First attempt: HTTP 500 -> stays unlocked, no ToolFirewall logged claim
                deny_btn.click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-error') !== null"
                )
                self.assertFalse(deny_btn.is_disabled())
                self.assertEqual(
                    card.locator(".hitl-status-badge").text_content(), "Deny Failed"
                )
                self.assertIn(
                    "audit write unavailable",
                    card.locator(".hitl-error-notice").text_content() or "",
                )
                self.assertNotIn(
                    "logged to ToolFirewall",
                    card.locator(".hitl-detail").text_content() or "",
                )

                # Second attempt: HTTP 200 with success: false -> still unlocked
                deny_btn.click()
                page.wait_for_function(
                    "document.querySelector('.hitl-error-notice')?.textContent?.includes('Denial rejected')"
                )
                self.assertFalse(deny_btn.is_disabled())

                # Third attempt: HTTP 200 with success: true -> locks as Denied
                deny_btn.click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-resolved.is-denied') !== null"
                )
                self.assertEqual(
                    card.locator(".hitl-status-badge").text_content(), "Denied"
                )
                self.assertIn(
                    "logged to ToolFirewall",
                    card.locator(".hitl-detail").text_content() or "",
                )
                self.assertEqual(card.locator(".hitl-actions button").count(), 0)
            finally:
                context.close()

    def test_multi_version_approval_state_and_xss_negative_control(self) -> None:
        with self.subTest(
            "multi_version_assistant_preserves_independent_mcp_approval_state"
        ):
            s1 = {
                "id": "s_mcp_versions",
                "title": "Versioned Approvals",
                "createdAt": "2026-12-29T10:00:00Z",
                "updatedAt": "2026-12-29T10:05:00Z",
                "archived": False,
                "messages": [
                    {"id": "v_u1", "role": "user", "text": "Prepare release"},
                    {
                        "id": "v_a1",
                        "role": "assistant",
                        "text": "Version 2 text",
                        "activeVersionIndex": 1,
                        "versions": [
                            {
                                "text": "Version 1 text",
                                "pending_mcp_confirmation": {
                                    "server": "github-mcp",
                                    "tool": "create_branch",
                                    "risk": "WRITE",
                                    "arguments": {"branch": "v1"},
                                    "reason": "Version 1 tool",
                                },
                                "mcp_confirmation_resolution": None,
                            },
                            {
                                "text": "Version 2 text",
                                "pending_mcp_confirmation": {
                                    "server": "github-mcp",
                                    "tool": "create_issue",
                                    "risk": "WRITE",
                                    "arguments": {"title": "v2"},
                                    "reason": "Version 2 tool",
                                },
                                "mcp_confirmation_resolution": None,
                            },
                        ],
                    },
                ],
                "_messagesLoaded": True,
            }
            _McpApprovalMockHandler.call_tool_queue = [
                (
                    200,
                    {
                        "success": True,
                        "result": "Version 2 issue created.",
                        "session_approved": False,
                    },
                )
            ]
            context, page = self._open_seeded_page([s1], "s_mcp_versions")
            try:
                card = page.locator(".hitl-action-card").first
                self.assertIn(
                    "create_issue", card.locator(".hitl-detail").text_content() or ""
                )
                card.locator(".btn-approve-mcp-tool").click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
                )

                # Switch to version 0: must still show live pending approval for create_branch
                page.locator(".btn-version-prev").first.click()
                page.wait_for_function(
                    "document.querySelector('.hitl-detail')?.textContent?.includes('create_branch')"
                )
                self.assertEqual(
                    page.locator(".hitl-action-card .btn-approve-mcp-tool").count(), 1
                )

                # Switch back to version 1: must show resolved read-only card for create_issue
                page.locator(".btn-version-next").first.click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
                )
                self.assertEqual(
                    page.locator(".hitl-action-card .hitl-actions button").count(), 0
                )
            finally:
                context.close()

        with self.subTest("negative_control_xss_escaped_in_error_and_resolution"):
            s2 = self._make_pending_session(
                "s_mcp_xss",
                "XSS Guard",
                server="srv<img src=x onerror=window.__mcpXss=1>",
                tool="tool<b>bold</b>",
                arguments={"payload": "<script>window.__mcpXss=2</script>"},
            )
            _McpApprovalMockHandler.call_tool_queue = [
                (
                    400,
                    {
                        "success": False,
                        "error": "<img src=x onerror=window.__mcpXss=3>",
                    },
                ),
                (
                    200,
                    {
                        "success": True,
                        "result": "<img src=x onerror=window.__mcpXss=4>",
                    },
                ),
            ]
            context, page = self._open_seeded_page([s2], "s_mcp_xss")
            try:
                card = page.locator(".hitl-action-card").first
                card.locator(".btn-approve-mcp-tool").click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-error') !== null"
                )
                card.locator(".btn-approve-mcp-tool").click()
                page.wait_for_function(
                    "document.querySelector('.hitl-action-card.is-resolved.is-approved') !== null"
                )
                xss_val = page.evaluate("window.__mcpXss || null")
                self.assertIsNone(xss_val)
                self.assertIn(
                    "<img src=x onerror=window.__mcpXss=4>",
                    card.locator(".hitl-detail").text_content() or "",
                )
            finally:
                context.close()


if __name__ == "__main__":
    unittest.main()
