"""Unit, integration, and live Chromium tests for background LLM auto-titling.

Covers:
1. Heuristic title generation (60-char cap, stack-trace / code-block handling, leading punctuation).
2. Prompt truncation for pasted code blocks and stack traces.
3. Model output sanitization (`<think>` stripping, markdown/quotes/prefixes/newlines, <= 60 chars).
4. Model resolution obeying dedicated Title Model, resident/active model fallback, and air-gap mode.
5. `POST /api/chat/title` authentication, session-ID validation, `check_runtime_admission` fallback,
   15s timeout cap, offline heuristic fallback, and `titleEdited` protection vs `force=True`.
6. Persistence consistency across flat session sync, WAL delta append, auto-save, and temporary
   chat promotion.
7. Live Chromium UI verification of turn-1 background auto-titling, temporary chat promotion,
   manual rename race-condition protection, sidebar & header Regenerate Title buttons,
   Chat Options <-> Settings synchronization, and WCAG 2.2 target size (>= 24px, no clipping).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[3]

import desktop.bridge_server as bridge_server  # noqa: E402

UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _http_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return exc.code, parsed


class TestChatAutoTitlingBackend(unittest.TestCase):
    """Backend helpers, security guards, persistence, and POST /api/chat/title tests."""

    def test_heuristic_title_handles_stack_trace_and_60_char_cap(self) -> None:
        stack_trace = (
            "Traceback (most recent call last):\n"
            '  File "desktop/bridge_server.py", line 142, in handle_route\n'
            '    session = active_sessions[payload["session_id"]]\n'
            "KeyError: 'session_id'\n"
        )
        title = bridge_server._build_heuristic_chat_title(stack_trace)
        self.assertLessEqual(len(title), 60)
        self.assertIn("KeyError", title)
        self.assertNotIn("\n", title)

        long_prose = (
            "###   Explain how SQLite WAL checkpointing interacts with concurrent "
            "readers and writers in high-throughput Python desktop applications"
        )
        clamped = bridge_server._build_heuristic_chat_title(long_prose)
        self.assertLessEqual(len(clamped), 60)
        self.assertTrue(clamped.endswith("..."))
        self.assertFalse(clamped.startswith("#"))

    def test_truncate_title_context_bounds_fenced_code_and_tracebacks(self) -> None:
        big_code = "```python\n" + ("x = compute_value(i)\n" * 80) + "```"
        msg = f"Can you optimize this loop?\n{big_code}"
        compact = bridge_server._truncate_title_context_message(msg, max_chars=400)
        self.assertLessEqual(len(compact), 400)
        self.assertIn("optimize this loop", compact)
        self.assertIn("code/trace snippet", compact)

    def test_sanitize_generated_title_strips_think_markdown_quotes_and_newlines(
        self,
    ) -> None:
        raw = (
            "<think>Let me analyze the user's stack trace carefully.</think>\n"
            'Title: **"Fix Python KeyError in Bridge Router."**\n'
            "Second line should never appear"
        )
        clean = bridge_server._sanitize_generated_title(raw)
        self.assertEqual(clean, "Fix Python KeyError in Bridge Router")
        self.assertLessEqual(len(clean), 60)
        self.assertNotIn("\n", clean)
        self.assertNotIn("<think>", clean)

        overlong = "A" * 95
        clamped = bridge_server._sanitize_generated_title(overlong)
        self.assertLessEqual(len(clamped), 60)

    def test_airgap_blocks_cloud_title_model_and_falls_back_to_local(self) -> None:
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(
                bridge_server,
                "is_cloud_model",
                side_effect=lambda m: str(m).startswith("gpt-"),
            ),
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=False
            ),
            patch.object(
                bridge_server, "_get_resident_local_model_name", return_value=""
            ),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "qwen2.5:1.5b"}], []),
            ),
            patch.object(
                bridge_server,
                "resolve_local_virtual_model",
                return_value="qwen2.5:1.5b",
            ),
        ):
            model, kind = bridge_server._resolve_title_generation_model(
                requested_model="gpt-4o-mini", active_model="auto"
            )
            self.assertEqual(kind, "local")
            self.assertEqual(model, "qwen2.5:1.5b")

    def test_generate_title_falls_back_cleanly_on_admission_denial_or_offline(
        self,
    ) -> None:
        msgs = [
            {
                "role": "user",
                "text": "Fix Python KeyError in bridge_server handle_route",
            },
            {"role": "assistant", "text": "Use payload.get('session_id') safely."},
        ]
        # Negative control: check_runtime_admission denies loading the local model
        with (
            patch.object(
                bridge_server,
                "_resolve_title_generation_model",
                return_value=("qwen2.5:1.5b", "local"),
            ),
            patch.object(
                bridge_server,
                "_execute_local_ollama_query",
                return_value=(False, "Insufficient RAM/VRAM for model"),
            ) as mock_local,
        ):
            res = bridge_server._generate_chat_title_with_llm(
                msgs, requested_model="qwen2.5:1.5b", timeout=99.0
            )
            self.assertTrue(res["fallback"])
            self.assertEqual(res["source"], "heuristic")
            self.assertIn("KeyError", res["title"])
            self.assertLessEqual(len(res["title"]), 60)
            # Timeout must be clamped to <= 15.0 seconds
            _, kwargs = mock_local.call_args
            self.assertLessEqual(kwargs["timeout"], 15.0)

    def test_persistence_across_promote_wal_flat_and_title_edited_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = bridge_server.ChatJobManager()
            mgr.sessions_dir = Path(td)
            sid = "session_autotitle_test_1"
            long_prompt = (
                "Investigate SQLite WAL locking contention under concurrent "
                "desktop bridge background saves"
            )
            promoted = mgr.promote_ephemeral_session(
                sid,
                [
                    {"role": "user", "text": long_prompt},
                    {"role": "assistant", "text": "Here is how to fix WAL locks."},
                ],
                title="Temporary Chat",
            )
            self.assertTrue(promoted["success"])
            # Heuristic title should exceed old 28-char truncation while staying <= 60
            self.assertGreater(len(promoted["title"]), 31)
            self.assertLessEqual(len(promoted["title"]), 60)

            # Update title via update_session_title (persists to flat JSON + WAL + cache)
            upd = mgr.update_session_title(
                sid, "SQLite WAL Lock Debugging", force=False
            )
            self.assertTrue(upd["updated"])
            self.assertEqual(upd["title"], "SQLite WAL Lock Debugging")
            flat_doc = mgr.load_flat_session(sid)
            self.assertIsNotNone(flat_doc)
            self.assertEqual(flat_doc["title"], "SQLite WAL Lock Debugging")

            # Mark titleEdited=True and confirm non-forced auto-title does NOT overwrite
            flat_path = Path(td) / f"{sid}.json"
            flat_doc["title"] = "My Custom Manual Title"
            flat_doc["titleEdited"] = True
            mgr._atomic_write_json(flat_path, flat_doc)
            mgr.invalidate_session_cache(sid)

            skipped = mgr.update_session_title(sid, "Should Not Overwrite", force=False)
            self.assertFalse(skipped["updated"])
            self.assertTrue(skipped["skipped_edited"])
            self.assertEqual(skipped["title"], "My Custom Manual Title")

            # Forced manual Regenerate Title DOES update even when titleEdited was True
            forced = mgr.update_session_title(
                sid, "Refreshed AI Topic Title", force=True, title_edited=False
            )
            self.assertTrue(forced["updated"])
            self.assertEqual(forced["title"], "Refreshed AI Topic Title")
            reloaded = mgr.load_flat_session(sid)
            self.assertEqual(reloaded["title"], "Refreshed AI Topic Title")
            self.assertFalse(reloaded.get("titleEdited", False))

    def test_post_api_chat_title_http_endpoint_auth_and_persistence(self) -> None:
        token = bridge_server.PAI_BRIDGE_TOKEN or "test-hugur-title-token"
        with tempfile.TemporaryDirectory() as td:
            mgr = bridge_server.ChatJobManager()
            mgr.sessions_dir = Path(td)
            sid = "session_http_title_1"
            mgr.promote_ephemeral_session(
                sid,
                [
                    {
                        "role": "user",
                        "text": "Traceback (most recent call last):\nKeyError: 'session_id'",
                    },
                    {"role": "assistant", "text": "Use payload.get('session_id')."},
                ],
                title="Temporary Chat",
            )

            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{port}"
            auth_headers = {
                "X-HUGUR-Token": token,
                "Origin": base_url,
            }

            try:
                with (
                    patch.object(bridge_server, "PAI_BRIDGE_TOKEN", token),
                    patch.object(bridge_server, "HUGUR_BRIDGE_TOKEN", token),
                    patch.object(bridge_server, "_chat_job_manager", mgr),
                    patch.object(
                        bridge_server,
                        "_resolve_title_generation_model",
                        return_value=("qwen2.5:1.5b", "local"),
                    ),
                    patch.object(
                        bridge_server,
                        "_execute_local_ollama_query",
                        return_value=(
                            True,
                            '"Fix Python KeyError in Bridge Router"',
                        ),
                    ),
                ):
                    # 1. Negative control: unauthenticated request rejected with 403
                    st_unauth, _ = _http_json(
                        f"{base_url}/api/chat/title",
                        {"session_id": sid},
                        headers={"Origin": base_url},
                    )
                    self.assertEqual(st_unauth, 403)

                    # 2. Negative control: path traversal session_id rejected with 400
                    st_bad, _ = _http_json(
                        f"{base_url}/api/chat/title",
                        {"session_id": "../escape"},
                        headers=auth_headers,
                    )
                    self.assertEqual(st_bad, 400)

                    # 3. Happy path: generates sanitized title and persists to disk
                    st_ok, body_ok = _http_json(
                        f"{base_url}/api/chat/title",
                        {"session_id": sid, "model": "qwen2.5:1.5b"},
                        headers=auth_headers,
                    )
                    self.assertEqual(st_ok, 200)
                    self.assertTrue(body_ok["success"])
                    self.assertEqual(
                        body_ok["title"], "Fix Python KeyError in Bridge Router"
                    )
                    self.assertEqual(body_ok["source"], "llm")
                    self.assertFalse(body_ok["fallback"])
                    self.assertTrue(body_ok["persisted"])
                    self.assertEqual(
                        mgr.load_flat_session(sid)["title"],
                        "Fix Python KeyError in Bridge Router",
                    )

                    # 4. Negative control: titleEdited=True skips non-forced auto-titling
                    doc = mgr.load_flat_session(sid)
                    doc["title"] = "User Chosen Name"
                    doc["titleEdited"] = True
                    mgr._atomic_write_json(Path(td) / f"{sid}.json", doc)
                    mgr.invalidate_session_cache(sid)

                    st_skip, body_skip = _http_json(
                        f"{base_url}/api/chat/title",
                        {"session_id": sid, "force": False},
                        headers=auth_headers,
                    )
                    self.assertEqual(st_skip, 200)
                    self.assertTrue(body_skip["skipped_edited"])
                    self.assertEqual(body_skip["title"], "User Chosen Name")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


class _AutoTitleMockBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and records POST /api/chat/title calls."""

    title_requests: list[dict[str, Any]] = []
    next_title_response: str = "Fix KeyError in Bridge Router"
    title_delay_event: threading.Event | None = None
    fail_title_requests: bool = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json({"status": "ok", "version": "1.5.4-beta.9"})
            return
        if path == "/api/status":
            self._send_json(
                {
                    "status": "ok",
                    "internet_enabled": False,
                    "factcheck_enabled": False,
                    "ollama_running": True,
                    "active_model": "llama3.2:3b",
                }
            )
            return
        if path == "/api/system/preflight":
            self._send_json(
                {
                    "ok": True,
                    "ollama_running": True,
                    "installed_models": [
                        {"name": "qwen2.5:1.5b", "size": 1_000_000_000},
                        {"name": "llama3.2:3b", "size": 2_000_000_000},
                    ],
                    "models": {
                        "installed": [
                            {"name": "qwen2.5:1.5b", "size": 1_000_000_000},
                            {"name": "llama3.2:3b", "size": 2_000_000_000},
                        ]
                    },
                    "cloud_providers": [],
                    "configured_cloud_models": [],
                }
            )
            return
        if path in ("/api/models", "/api/installed-models"):
            self._send_json(
                {
                    "models": {
                        "installed": [
                            {"name": "qwen2.5:1.5b", "size": 1_000_000_000},
                            {"name": "llama3.2:3b", "size": 2_000_000_000},
                        ]
                    },
                    "installed": [
                        {"name": "qwen2.5:1.5b", "size": 1_000_000_000},
                        {"name": "llama3.2:3b", "size": 2_000_000_000},
                    ],
                }
            )
            return
        if path.startswith("/api/"):
            self._send_json({"success": True, "ok": True, "items": [], "sessions": []})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if path == "/api/chat/title":
            self.__class__.title_requests.append(body)
            ev = self.__class__.title_delay_event
            if ev is not None:
                ev.wait(timeout=3.0)
            if self.__class__.fail_title_requests:
                self._send_json({"success": False, "error": "offline"}, status=503)
                return
            self._send_json(
                {
                    "success": True,
                    "session_id": body.get("session_id", ""),
                    "title": self.__class__.next_title_response,
                    "model": body.get("model") or "qwen2.5:1.5b",
                    "source": "llm",
                    "fallback": False,
                    "persisted": True,
                    "skipped_edited": False,
                }
            )
            return
        if path == "/api/chat/sessions/promote":
            self._send_json(
                {
                    "success": True,
                    "session_id": body.get("session_id", ""),
                    "title": "Temporary Chat",
                    "ephemeral": False,
                }
            )
            return
        self._send_json({"success": True, "ok": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed; set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail",
)
class TestChatAutoTitlingBrowser(unittest.TestCase):
    """Live Chromium verification of auto-titling, Regenerate Title, and settings sync."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise RuntimeError("Playwright required when HUGUR_REQUIRE_BROWSER_TESTS=1")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _AutoTitleMockBridgeHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        _AutoTitleMockBridgeHandler.title_requests = []
        _AutoTitleMockBridgeHandler.next_title_response = (
            "Fix KeyError in Bridge Router"
        )
        _AutoTitleMockBridgeHandler.title_delay_event = None
        _AutoTitleMockBridgeHandler.fail_title_requests = False

    def test_e2e_auto_title_regenerate_race_guard_and_settings_sync(self) -> None:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=(
                    "/usr/bin/google-chrome"
                    if Path("/usr/bin/google-chrome").exists()
                    else None
                ),
                headless=True,
                args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                context = browser.new_context(
                    viewport={"width": 1440, "height": 900},
                    bypass_csp=True,
                )
                page = context.new_page()
                page.goto(f"{self.base_url}/index.html", wait_until="load")
                page.wait_for_function(
                    "() => typeof saveTurnToSessionById === 'function' && typeof requestSessionTitleGeneration === 'function'",
                    timeout=15000,
                )

                # Dismiss any startup overlay if present
                page.evaluate(
                    """() => {
                      const ov = document.getElementById('startup-resource-overlay');
                      if (ov) ov.classList.add('hidden');
                      document.querySelectorAll('[inert]').forEach(el => {
                        if (el.id !== 'chat-options-popover') {
                          el.removeAttribute('inert');
                          try { el.inert = false; } catch (_) {}
                        }
                      });
                    }"""
                )

                # 1. Populate model selectors and verify Settings title controls (duplicates removed from Chat Options)
                page.evaluate(
                    """() => {
                      populateTitleGenerationModelSelectors([
                        { name: 'qwen2.5:1.5b' },
                        { name: 'llama3.2:3b' },
                      ]);
                      setTitleGenerationModel('qwen2.5:1.5b');
                    }"""
                )
                self.assertEqual(
                    page.locator("#select-chat-title-model").count(),
                    0,
                )
                self.assertEqual(
                    page.locator("#chk-auto-generate-titles").count(),
                    0,
                )
                self.assertEqual(
                    page.locator("#setting-title-generation-model").input_value(),
                    "qwen2.5:1.5b",
                )
                self.assertTrue(
                    page.locator("#setting-auto-generate-titles").is_checked()
                )

                # 2. Complete turn 1 with a multi-line stack trace -> auto-titles via POST /api/chat/title
                page.evaluate(
                    """() => {
                      createNewChatSession(true);
                      const uRec = {
                        role: 'user',
                        text: "Getting this traceback:\\n```python\\nTraceback (most recent call last):\\n  File 'bridge_server.py', line 142, in handle_route\\n    session = active_sessions[payload['session_id']]\\nKeyError: 'session_id'\\n```",
                        timestamp: '10:00 AM',
                      };
                      const aRec = {
                        role: 'assistant',
                        text: "Use payload.get('session_id') with a null check to avoid KeyError.",
                        timestamp: '10:00 AM',
                      };
                      saveTurnToSessionById(activeSessionId, uRec, aRec);
                    }"""
                )
                page.wait_for_function(
                    "() => document.getElementById('current-chat-title')?.textContent === 'Fix KeyError in Bridge Router'",
                    timeout=10000,
                )
                self.assertGreaterEqual(
                    len(_AutoTitleMockBridgeHandler.title_requests), 1
                )
                self.assertEqual(
                    _AutoTitleMockBridgeHandler.title_requests[0].get("model"),
                    "qwen2.5:1.5b",
                )
                sidebar_title = page.locator(
                    ".chat-history-item.active .chat-history-item-title"
                ).text_content()
                self.assertEqual(sidebar_title, "Fix KeyError in Bridge Router")

                # 3. Verify WCAG 2.2 target size (>=24px) & zero clipping on header and sidebar buttons
                page.evaluate(
                    """() => {
                      const activeRow = document.querySelector('.chat-history-item.active');
                      if (activeRow) activeRow.classList.add('menu-open');
                    }"""
                )
                page.evaluate(
                    """() => Promise.all(
                        document.getAnimations()
                            .filter((a) => a instanceof CSSTransition)
                            .map((a) => a.finished.catch(() => {}))
                    ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
                )
                target_check = page.evaluate(
                    """() => {
                      const headerBtn = document.getElementById('btn-regenerate-chat-title');
                      const hr = headerBtn.getBoundingClientRect();
                      const activeRow = document.querySelector('.chat-history-item.active');
                      const container = activeRow.querySelector('.chat-history-row-buttons');
                      const buttons = Array.from(container.querySelectorAll('.btn-session-action'));
                      const cRect = container.getBoundingClientRect();
                      const minW = Math.min(...buttons.map(b => b.getBoundingClientRect().width));
                      const minH = Math.min(...buttons.map(b => b.getBoundingClientRect().height));
                      const anyClipped = buttons.some(b => b.getBoundingClientRect().right > cRect.right + 1.5);
                      return {
                        headerW: hr.width,
                        headerH: hr.height,
                        rowBtnCount: buttons.length,
                        minW,
                        minH,
                        anyClipped,
                      };
                    }"""
                )
                self.assertGreaterEqual(target_check["headerW"], 24.0)
                self.assertGreaterEqual(target_check["headerH"], 24.0)
                self.assertGreaterEqual(target_check["rowBtnCount"], 5)
                self.assertGreaterEqual(target_check["minW"], 24.0)
                self.assertGreaterEqual(target_check["minH"], 24.0)
                self.assertFalse(target_check["anyClipped"])

                # 4. Manual Regenerate Title in header updates title with force=true
                _AutoTitleMockBridgeHandler.next_title_response = (
                    "Bridge Router Session Guard"
                )
                page.locator("#btn-regenerate-chat-title").click()
                page.wait_for_function(
                    "() => document.getElementById('current-chat-title')?.textContent === 'Bridge Router Session Guard'",
                    timeout=10000,
                )
                self.assertTrue(
                    _AutoTitleMockBridgeHandler.title_requests[-1].get("force")
                )

                # 5. Race-condition negative control: manual rename blocks in-flight auto-title
                gate = threading.Event()
                _AutoTitleMockBridgeHandler.title_delay_event = gate
                _AutoTitleMockBridgeHandler.next_title_response = (
                    "Stale In-Flight Title"
                )
                page.evaluate(
                    """() => {
                      createNewChatSession(true);
                      saveTurnToSessionById(
                        activeSessionId,
                        { role: 'user', text: 'Debugging memory allocator leaks', timestamp: '10:01 AM' },
                        { role: 'assistant', text: 'Check arena fragmentation.', timestamp: '10:01 AM' },
                      );
                      renameChatSession(activeSessionId, 'My Manual Renamed Chat');
                    }"""
                )
                gate.set()
                page.wait_for_timeout(
                    350
                )  # allow-fixed-wait: negative timing check ensuring in-flight auto-title does not overwrite manual rename
                self.assertEqual(
                    page.locator("#current-chat-title").text_content(),
                    "My Manual Renamed Chat",
                )
                _AutoTitleMockBridgeHandler.title_delay_event = None

                # 6. Disabling Auto-Generate Titles stops automatic calls while keeping manual Regenerate Title working
                page.evaluate("() => setAutoTitleEnabled(false)")
                self.assertFalse(
                    page.locator("#setting-auto-generate-titles").is_checked()
                )
                before_count = len(_AutoTitleMockBridgeHandler.title_requests)
                page.evaluate(
                    """() => {
                      createNewChatSession(true);
                      saveTurnToSessionById(
                        activeSessionId,
                        { role: 'user', text: 'Automatic titling should stay disabled here', timestamp: '10:02 AM' },
                        { role: 'assistant', text: 'Understood.', timestamp: '10:02 AM' },
                      );
                    }"""
                )
                page.wait_for_timeout(
                    250
                )  # allow-fixed-wait: negative timing check ensuring disabled auto-titling sends no background request
                self.assertEqual(
                    len(_AutoTitleMockBridgeHandler.title_requests), before_count
                )

                # Manual Regenerate Title still works even when Auto-Generate Titles is off
                _AutoTitleMockBridgeHandler.next_title_response = (
                    "Manual Regenerate Works Offline-Toggle"
                )
                page.locator("#btn-regenerate-chat-title").click()
                page.wait_for_function(
                    "() => document.getElementById('current-chat-title')?.textContent === 'Manual Regenerate Works Offline-Toggle'",
                    timeout=10000,
                )

                # 7. Capture verification screenshots if requested / always in /tmp for PR review
                page.evaluate(
                    """() => {
                      setAutoTitleEnabled(true);
                      setTitleGenerationModel('qwen2.5:1.5b');
                      const activeRow = document.querySelector('.chat-history-item.active');
                      if (activeRow) activeRow.classList.add('menu-open');
                    }"""
                )
                page.locator("#btn-chat-options").click()
                page.wait_for_selector(
                    "#chat-options-popover:not(.hidden)", timeout=5000
                )
                page.evaluate(
                    "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )
                page.screenshot(path="/tmp/hugur_auto_title_chat_popover.png")

                # Switch to Settings view and capture Title Generation card screenshot
                page.locator("#btn-chat-options").click()
                page.locator('button[data-tab="settings"]').click()
                page.wait_for_selector(
                    "#settings-title-generation-card", state="visible", timeout=5000
                )
                card = page.locator("#settings-title-generation-card")
                card.scroll_into_view_if_needed()
                page.evaluate(
                    "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )
                page.screenshot(path="/tmp/hugur_auto_title_settings.png")

                context.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
