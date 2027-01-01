"""Tests for finish_reason propagation, in-place turn continuation, and floating selection popover."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
RESEARCH_DIR = REPO_ROOT / "research"
UI_DIR = REPO_ROOT / "desktop" / "ui"

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402
from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


def _api_request(
    port: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "X-PAI-Token": PAI_BRIDGE_TOKEN,
            "Origin": f"http://127.0.0.1:{port}",
            "Host": f"127.0.0.1:{port}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"raw": raw}
        return exc.code, payload


def _wait_for_task(port: int, task_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, data = _api_request(port, "GET", f"/api/chat/status?task_id={task_id}")
        if status == 200 and data.get("success") and data.get("task"):
            task = data["task"]
            if task.get("status") in ("completed", "error", "aborted"):
                return task
        time.sleep(
            0.03
        )  # allow-fixed-wait: bounded polling backoff waiting for backend task status
    raise TimeoutError(f"Task {task_id} did not settle within {timeout}s")


class TestChatContinuationBackend(unittest.TestCase):
    """Backend tests for finish_reason propagation and continue_turn_id in-place persistence."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = Path(self._tmpdir.name)
        bridge_server._chat_job_manager.jobs.clear()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3.0)
        bridge_server._chat_job_manager.jobs.clear()
        bridge_server._chat_job_manager.sessions_dir = self._orig_sessions_dir
        self._tmpdir.cleanup()

    def test_finish_reason_length_propagated_and_continue_appends_without_duplicate_user_row(
        self,
    ) -> None:
        session_id = "session_cont_test_01"
        captured_prompts: list[str] = []

        from desktop.bridge.controllers import chat as chat_controller

        def fake_pipeline(
            body: dict[str, Any], task_id: str | None = None
        ) -> dict[str, Any]:
            prompt = str(body.get("prompt") or "")
            captured_prompts.append(prompt)
            if len(captured_prompts) == 1:
                return {
                    "success": True,
                    "response": "Part one of the explanation ends mid",
                    "thinking": "",
                    "finish_reason": "length",
                    "model": "qwen2.5:7b",
                    "inference_telemetry": {
                        "completion_tokens": 1200,
                        "finish_reason": "length",
                    },
                }
            return {
                "success": True,
                "response": "-sentence and completes cleanly.",
                "thinking": "",
                "finish_reason": "stop",
                "model": "qwen2.5:7b",
                "inference_telemetry": {
                    "completion_tokens": 14,
                    "finish_reason": "stop",
                },
            }

        with mock.patch.object(
            chat_controller, "execute_chat_pipeline_sync", new=fake_pipeline
        ):
            # 1. Submit initial turn that truncates with finish_reason="length"
            code1, submit1 = _api_request(
                self._port,
                "POST",
                "/api/chat/submit",
                {"session_id": session_id, "prompt": "Explain KV cache quantization"},
            )
            self.assertEqual(code1, 200)
            task1 = _wait_for_task(self._port, submit1["task_id"])
            self.assertEqual(task1["status"], "completed")
            res1 = task1["result"]
            self.assertEqual(res1["finish_reason"], "length")
            turn_id = res1["assistant_turn_id"]
            self.assertTrue(turn_id)

            # 2. Submit in-place continuation targeting that assistant turn_id
            code2, submit2 = _api_request(
                self._port,
                "POST",
                "/api/chat/submit",
                {
                    "session_id": session_id,
                    "continue_turn_id": turn_id,
                },
            )
            self.assertEqual(code2, 200)
            task2 = _wait_for_task(self._port, submit2["task_id"])
            self.assertEqual(task2["status"], "completed")
            res2 = task2["result"]
            self.assertEqual(res2["finish_reason"], "stop")
            self.assertEqual(res2["continued_turn_id"], turn_id)
            self.assertEqual(
                res2["response"],
                "Part one of the explanation ends mid-sentence and completes cleanly.",
            )

        # 3. Verify persisted DAG has exactly 1 user turn and 1 updated assistant turn
        dag = bridge_server._chat_job_manager.load_or_migrate_session_dag(
            session_id, persist_if_migrated=False
        )
        user_turns = [t for t in dag.turns.values() if t.role == "user"]
        asst_turns = [t for t in dag.turns.values() if t.role == "assistant"]
        self.assertEqual(len(user_turns), 1)
        self.assertEqual(len(asst_turns), 1)
        self.assertEqual(asst_turns[0].turn_id, turn_id)
        self.assertEqual(
            asst_turns[0].content,
            "Part one of the explanation ends mid-sentence and completes cleanly.",
        )

    def test_continue_turn_id_negative_controls(self) -> None:
        session_id = "session_cont_neg_01"

        # 1. Path traversal / invalid continue_turn_id rejected with 400
        code_bad, _ = _api_request(
            self._port,
            "POST",
            "/api/chat/submit",
            {"session_id": session_id, "continue_turn_id": "../etc/passwd"},
        )
        self.assertEqual(code_bad, 400)

        # 2. Missing turn rejected with 404
        code_missing, _ = _api_request(
            self._port,
            "POST",
            "/api/chat/submit",
            {"session_id": session_id, "continue_turn_id": "turn_nonexistent"},
        )
        self.assertEqual(code_missing, 404)

        from desktop.bridge.controllers import chat as chat_controller

        # 3. Seed a valid user + assistant turn, then verify non-assistant turn fails with 400
        def fake_seed(
            _body: dict[str, Any], task_id: str | None = None
        ) -> dict[str, Any]:
            return {
                "success": True,
                "response": "Seeded assistant reply",
                "thinking": "",
                "finish_reason": "length",
                "model": "qwen2.5:7b",
            }

        with mock.patch.object(
            chat_controller, "execute_chat_pipeline_sync", new=fake_seed
        ):
            _, sub = _api_request(
                self._port,
                "POST",
                "/api/chat/submit",
                {"session_id": session_id, "prompt": "Hello"},
            )
            t_done = _wait_for_task(self._port, sub["task_id"])
            user_turn_id = t_done["result"]["user_turn_id"]
            asst_turn_id = t_done["result"]["assistant_turn_id"]

        code_user_role, _ = _api_request(
            self._port,
            "POST",
            "/api/chat/submit",
            {"session_id": session_id, "continue_turn_id": user_turn_id},
        )
        self.assertEqual(code_user_role, 400)

        # 4. Concurrent active job on same session rejected with 409 Conflict
        bridge_server._chat_job_manager.register_job(
            "chat_busy_01", session_id, "busy", "qwen2.5:7b"
        )
        try:
            code_busy, busy_payload = _api_request(
                self._port,
                "POST",
                "/api/chat/submit",
                {"session_id": session_id, "continue_turn_id": asst_turn_id},
            )
            self.assertEqual(code_busy, 409)
            self.assertFalse(busy_payload.get("success", True))
        finally:
            bridge_server._chat_job_manager.update_job(
                "chat_busy_01", status="completed"
            )

    def test_ollama_query_records_finish_reason_length(self) -> None:
        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = json.dumps(
            {
                "response": "Truncated text",
                "done": True,
                "done_reason": "length",
                "eval_count": 512,
                "eval_duration": 1_000_000_000,
            }
        ).encode("utf-8")
        metrics: dict[str, Any] = {}
        with (
            mock.patch.object(
                bridge_server,
                "check_runtime_admission",
                return_value={"allowed": True, "recommended_ctx_size": 8192},
            ),
            mock.patch.object(bridge_server, "ensure_ollama_server", return_value=True),
            mock.patch.object(
                bridge_server, "_open_ollama_loopback", return_value=fake_resp
            ),
            mock.patch.object(
                bridge_server.memory_optimizer,
                "prepare_memory_for_engine",
                return_value={"ollama_online": True},
            ),
        ):
            ok, txt = bridge_server._execute_local_ollama_query(
                "qwen2.5:7b",
                "Write a long essay",
                metrics_out=metrics,
            )
        self.assertTrue(ok)
        self.assertEqual(txt, "Truncated text")
        self.assertEqual(metrics.get("finish_reason"), "length")
        norm = bridge_server._normalize_inference_telemetry(metrics)
        self.assertIsNotNone(norm)
        assert norm is not None
        self.assertEqual(norm.get("finish_reason"), "length")

    def _seed_two_turn_session(
        self, session_id: str, user_text: str, assistant_text: str
    ) -> tuple[str, str]:
        meta = bridge_server._chat_job_manager.save_turn_to_session_disk(
            session_id,
            {"role": "user", "text": user_text, "timestamp": "10:00 AM"},
            {
                "role": "assistant",
                "text": assistant_text,
                "model": "qwen2.5:7b",
                "userPrompt": user_text,
                "timestamp": "10:00 AM",
            },
        )
        return str(meta["user_turn_id"]), str(meta["assistant_turn_id"])

    def test_cancel_inplace_continuation_with_partial_tokens_edits_in_place(
        self,
    ) -> None:
        session_id = "session_cont_cancel_partial"
        orig_text = "Part one of the explanation"
        delta_text = " and more detail."
        _, asst_turn_id = self._seed_two_turn_session(
            session_id, "Explain KV cache", orig_text
        )

        task_id = "chat_cont_cancel_01"
        bridge_server._chat_job_manager.register_job(
            task_id,
            session_id,
            "Continue",
            "qwen2.5:7b",
            continue_turn_id=asst_turn_id,
            continue_prefix=orig_text,
        )
        bridge_server._chat_job_manager.emit_event(
            task_id, "token", {"delta": " and more"}
        )
        bridge_server._chat_job_manager.emit_event(
            task_id, "token", {"delta": " detail."}
        )

        published: list[tuple[str, dict[str, Any]]] = []

        def fake_publish(
            event_type: str, payload: dict[str, Any], **_kwargs: Any
        ) -> None:
            published.append((event_type, dict(payload)))

        with mock.patch.object(
            bridge_server._bridge_event_bus, "publish", side_effect=fake_publish
        ):
            ok = bridge_server._chat_job_manager.cancel_job(task_id)

        self.assertTrue(ok)
        expected_combined = orig_text + delta_text

        # Verify DAG active path stays at 2 turns with edited assistant content
        dag = bridge_server._chat_job_manager.load_or_migrate_session_dag(
            session_id, persist_if_migrated=False
        )
        active_path = dag.get_active_path()
        self.assertEqual(len(active_path), 2)
        self.assertEqual(active_path[0].role, "user")
        self.assertEqual(active_path[0].content, "Explain KV cache")
        self.assertEqual(active_path[1].role, "assistant")
        self.assertEqual(active_path[1].turn_id, asst_turn_id)
        self.assertEqual(active_path[1].content, expected_combined)

        # Verify flat JSON session view stays at 2 messages with combined text and stopped flags
        flat = bridge_server._chat_job_manager.load_flat_session(session_id)
        self.assertIsNotNone(flat)
        assert flat is not None
        msgs = flat.get("messages") or []
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[0]["text"], "Explain KV cache")
        self.assertEqual(msgs[1]["role"], "assistant")
        self.assertEqual(msgs[1]["turn_id"], asst_turn_id)
        self.assertEqual(msgs[1]["text"], expected_combined)
        self.assertTrue(msgs[1].get("stopped"))
        self.assertTrue(msgs[1].get("aborted"))

        # Verify aborted SSE event and chat_job event payload include continue_turn_id and combined text
        raw_job = bridge_server._chat_job_manager.jobs[task_id]
        aborted_events = [
            ev for ev in raw_job.get("events", []) if ev.get("type") == "aborted"
        ]
        self.assertEqual(len(aborted_events), 1)
        aborted_data = aborted_events[0]["data"]
        self.assertEqual(aborted_data.get("continue_turn_id"), asst_turn_id)
        self.assertEqual(aborted_data.get("partial_text"), expected_combined)
        self.assertEqual(aborted_data.get("continuation_delta"), delta_text)

        self.assertEqual(len(published), 1)
        ev_type, ev_payload = published[0]
        self.assertEqual(ev_type, "chat_job")
        self.assertEqual(ev_payload.get("status"), "aborted")
        self.assertEqual(ev_payload.get("continue_turn_id"), asst_turn_id)
        self.assertEqual(ev_payload.get("partial_text"), expected_combined)
        self.assertEqual(ev_payload.get("continuation_delta"), delta_text)

    def test_cancel_inplace_continuation_before_any_tokens_leaves_turn_unchanged(
        self,
    ) -> None:
        session_id = "session_cont_cancel_empty"
        orig_text = "Original assistant answer before stop."
        _, asst_turn_id = self._seed_two_turn_session(
            session_id, "Original question", orig_text
        )

        task_id = "chat_cont_cancel_empty_01"
        bridge_server._chat_job_manager.register_job(
            task_id,
            session_id,
            "Continue",
            "qwen2.5:7b",
            continue_turn_id=asst_turn_id,
            continue_prefix=orig_text,
        )
        ok = bridge_server._chat_job_manager.cancel_job(task_id)
        self.assertTrue(ok)

        dag = bridge_server._chat_job_manager.load_or_migrate_session_dag(
            session_id, persist_if_migrated=False
        )
        active_path = dag.get_active_path()
        self.assertEqual(len(active_path), 2)
        self.assertEqual(active_path[1].turn_id, asst_turn_id)
        self.assertEqual(active_path[1].content, orig_text)

        flat = bridge_server._chat_job_manager.load_flat_session(session_id)
        self.assertIsNotNone(flat)
        assert flat is not None
        msgs = flat.get("messages") or []
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["text"], orig_text)

    def test_cancel_inplace_continuation_ephemeral_writes_nothing_to_disk(
        self,
    ) -> None:
        session_id = "session_cont_cancel_eph"
        task_id = "chat_cont_cancel_eph_01"
        bridge_server._chat_job_manager.register_job(
            task_id,
            session_id,
            "Continue",
            "qwen2.5:7b",
            ephemeral=True,
            continue_turn_id="turn_eph_1",
            continue_prefix="Ephemeral prefix",
        )
        bridge_server._chat_job_manager.emit_event(
            task_id, "token", {"delta": " more text"}
        )
        ok = bridge_server._chat_job_manager.cancel_job(task_id)
        self.assertTrue(ok)
        self.assertEqual(list(Path(self._tmpdir.name).glob(f"{session_id}*")), [])

    def test_cancel_standard_job_still_persists_partial_turn(self) -> None:
        session_id = "session_std_cancel_01"
        task_id = "chat_std_cancel_01"
        bridge_server._chat_job_manager.register_job(
            task_id,
            session_id,
            "Tell me a story",
            "qwen2.5:7b",
        )
        bridge_server._chat_job_manager.emit_event(
            task_id, "token", {"delta": "Once upon a time"}
        )
        ok = bridge_server._chat_job_manager.cancel_job(task_id)
        self.assertTrue(ok)
        flat = bridge_server._chat_job_manager.load_flat_session(session_id)
        self.assertIsNotNone(flat)
        assert flat is not None
        msgs = flat.get("messages") or []
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["text"], "Tell me a story")
        self.assertEqual(msgs[1]["text"], "Once upon a time")
        self.assertTrue(msgs[1].get("stopped"))


class _MockUiHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "ready": True})
                return
            if path == "/api/system/preflight":
                self._send_json({"success": True, "all_ready": True, "checks": []})
                return
            self._send_json({"success": True, "models": [], "installed": []})
            return
        super().do_GET()


class TestContinueAndPopoverBrowser(unittest.TestCase):
    """Live Chromium tests for truncated Continue footer and floating selection popover."""

    server: ThreadingHTTPServer | None
    thread: threading.Thread
    port: int
    pw: Any
    browser: Any
    page: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw = None
        cls.browser = None
        cls.server = None
        cls.pw, cls.browser = start_playwright_chromium()
        try:
            cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockUiHandler)
            cls.port = cls.server.server_address[1]
            cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
            cls.thread.start()
            cls.page = cls.browser.new_page(viewport={"width": 1280, "height": 860})
            cls.page.add_init_script(
                f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
            )
            cls.page.goto(
                f"http://127.0.0.1:{cls.port}/index.html",
                wait_until="domcontentloaded",
            )
            cls.page.wait_for_function(
                "() => typeof updateAssistantMessage === 'function' && typeof insertQuoteIntoChatInput === 'function'",
                timeout=15000,
            )
            cls.page.evaluate(
                """() => {
                    const ov = document.getElementById('startup-resource-overlay');
                    if (ov) ov.style.display = 'none';
                }"""
            )
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )
        cls.browser = None
        cls.pw = None
        if getattr(cls, "server", None):
            cls.server.shutdown()
            cls.server.server_close()
            cls.server = None

    def test_truncated_footer_continue_and_popover_ask_xss_safe(self) -> None:
        result = self.page.evaluate(
            """() => {
                const list = document.getElementById('messages-list');
                list.innerHTML = '';
                const msg = document.createElement('div');
                msg.id = 'msg-trunc-test';
                msg.className = 'message assistant';
                msg.innerHTML = '<div class="msg-header">HUGUR</div><div class="msg-body"></div>';
                list.appendChild(msg);

                updateAssistantMessage(
                    'msg-trunc-test',
                    'KV cache quantization reduces memory bandwidth <img src=x onerror=alert(1)>',
                    null,
                    [],
                    'Explain KV cache',
                    '',
                    { finish_reason: 'length', turnMeta: { turn_id: 'turn_asst_99' } }
                );

                const notice = msg.querySelector('.msg-truncation-notice');
                const btnContinue = msg.querySelector('.btn-continue-msg');

                // Select text inside msg-body and trigger mouseup -> click Ask
                const p = msg.querySelector('.msg-body p');
                const range = document.createRange();
                range.selectNodeContents(p);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
                document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }));

                const pop = document.getElementById('msg-selection-popover');
                const popVisible = !pop.classList.contains('hidden');

                const chatInput = document.getElementById('chat-input');
                chatInput.value = 'Existing draft question';
                document.getElementById('btn-sel-popover-ask').click();

                return {
                    noticeText: notice ? notice.textContent : '',
                    hasContinueBtn: Boolean(btnContinue),
                    continueIsTruncated: Boolean(btnContinue && btnContinue.classList.contains('is-truncated')),
                    popVisible,
                    popHiddenAfterClick: pop.classList.contains('hidden'),
                    chatInputValue: chatInput.value,
                    injectedImages: msg.querySelectorAll('img').length,
                };
            }"""
        )
        self.assertEqual(result["noticeText"], "Truncated at token limit")
        self.assertTrue(result["hasContinueBtn"])
        self.assertTrue(result["continueIsTruncated"])
        self.assertTrue(result["popVisible"])
        self.assertTrue(result["popHiddenAfterClick"])
        self.assertIn(
            "> KV cache quantization reduces memory bandwidth", result["chatInputValue"]
        )
        self.assertIn("Existing draft question", result["chatInputValue"])
        self.assertEqual(result["injectedImages"], 0)

    def test_compare_and_council_quote_popover_and_find_auto_reveal(self) -> None:
        result = self.page.evaluate(
            """() => {
                const list = document.getElementById('messages-list');
                list.innerHTML = '';

                const card = createCompareTurnCardElement({
                    cardId: 'compare-unified-test',
                    compareGroupId: 'grp-unified-1',
                    userTurnId: 'u-1',
                    topicId: 't-1',
                    sessionId: 's-1',
                    prompt: 'How to reduce inference latency?',
                    columns: [
                        {
                            model: 'Llama 3.3 70B',
                            turnId: 'turn-llama',
                            status: 'completed',
                            text: 'KV-cache quantization reduces time-to-first-token latency without losing accuracy.\\n\\nBatching concurrent requests keeps tail latency predictable.',
                            telemetry: { tok_s: 42.8, ttft_ms: 180 },
                        },
                        {
                            model: 'DeepSeek R1',
                            turnId: 'turn-deepseek',
                            status: 'completed',
                            text: 'Speculative decoding with a 1.5B draft model cuts per-token latency by 1.8x.',
                            telemetry: { tok_s: 36.4, ttft_ms: 240 },
                        },
                    ],
                    mergedCouncilResult: {
                        models: ['Llama 3.3 70B', 'DeepSeek R1'],
                        synthesis: 'Both models agree that KV-cache quantization and batching cut latency.',
                        agreements: [{ point: 'Continuous batching stabilizes tail latency' }],
                        disagreements: [{ topic: 'Draft model latency overhead' }],
                    },
                });
                list.appendChild(card);

                // Inject a collapsed thinking accordion inside DeepSeek R1 column
                const deepSeekBody = card.querySelector('.compare-column[data-col-index="1"] .compare-col-body');
                const thinkingDetails = document.createElement('details');
                thinkingDetails.className = 'thinking-accordion';
                thinkingDetails.innerHTML = '<summary class="thinking-summary"><span>Thinking</span></summary><div class="thinking-body"><p>Compare speculative decoding steps for latency reduction.</p></div>';
                deepSeekBody.insertBefore(thinkingDetails, deepSeekBody.firstChild);

                // Switch card into Tab view so DeepSeek R1 (col 1) is hidden initially
                card._compareState.isTabView = true;
                card._compareState._syncTabViewUi();

                // 1. In-Chat Find across Compare columns, collapsed Thinking, Council synthesis, and Consensus Matrix
                openChatFindBar('latency');
                const countInitial = document.getElementById('chat-find-count').textContent;
                const ctxInitial = document.getElementById('chat-find-context').textContent;
                const thinkingOpenInitially = thinkingDetails.open;
                const consensusDetails = card.querySelector('.council-collapsible');
                const consensusOpenInitially = consensusDetails.open;

                // Step to match 3 (inside hidden DeepSeek R1 tab + collapsed thinking accordion)
                stepChatFindMatch(1); // 2 of 7 (Llama)
                stepChatFindMatch(1); // 3 of 7 (DeepSeek Thinking)
                const countAtThinking = document.getElementById('chat-find-count').textContent;
                const ctxAtThinking = document.getElementById('chat-find-context').textContent;
                const thinkingOpenAfterStep = thinkingDetails.open;
                const deepSeekTabVisible = card.querySelector('.compare-column[data-col-index="1"]').classList.contains('is-tab-visible');

                // Step to Consensus Matrix match (last two matches are inside .council-collapsible)
                stepChatFindMatch(1); // 4 of 7 (DeepSeek body)
                stepChatFindMatch(1); // 5 of 7 (Model Council synthesis)
                const ctxAtCouncil = document.getElementById('chat-find-context').textContent;
                stepChatFindMatch(1); // 6 of 7 (Consensus Matrix)
                const ctxAtConsensus = document.getElementById('chat-find-context').textContent;
                const consensusOpenAfterStep = consensusDetails.open;

                closeChatFindBar({ restoreFocus: false });
                const marksAfterClose = list.querySelectorAll('mark.chat-find-match').length;

                // Return to Columns view for selection popover tests
                card._compareState.isTabView = false;
                card._compareState._syncTabViewUi();

                const pop = document.getElementById('msg-selection-popover');
                const chatInput = document.getElementById('chat-input');
                const sel = window.getSelection();

                // 2. Quote-Reply selection inside .compare-col-body (Llama 3.3 70B)
                const llamaP = card.querySelector('.compare-column[data-col-index="0"] .compare-col-body p');
                const rCol = document.createRange();
                rCol.selectNodeContents(llamaP);
                sel.removeAllRanges();
                sel.addRange(rCol);
                document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }));
                const popVisibleInCompare = !pop.classList.contains('hidden');
                chatInput.value = '';
                document.getElementById('btn-sel-popover-ask').click();
                const quotedFromCompare = chatInput.value;

                // 3. Quote-Reply selection inside .compare-council-body
                const councilP = card.querySelector('.compare-council-body p');
                const rCouncil = document.createRange();
                rCouncil.selectNodeContents(councilP);
                sel.removeAllRanges();
                sel.addRange(rCouncil);
                document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }));
                const popVisibleInCouncil = !pop.classList.contains('hidden');
                chatInput.value = '';
                document.getElementById('btn-sel-popover-explain').click();
                const quotedFromCouncil = chatInput.value;

                // 4. Negative control: selection spanning across two Compare Mode columns must NOT open popover
                const deepSeekP = card.querySelector('.compare-column[data-col-index="1"] .compare-col-body > p');
                const rSpan = document.createRange();
                rSpan.setStart(llamaP.firstChild, 0);
                rSpan.setEnd(deepSeekP.firstChild, 10);
                sel.removeAllRanges();
                sel.addRange(rSpan);
                document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }));
                const popVisibleCrossColumn = !pop.classList.contains('hidden');

                // 5. Negative control: selection inside card header / action button must NOT open popover
                const retryBtn = card.querySelector('.compare-column[data-col-index="0"] .compare-btn-retry');
                const rBtn = document.createRange();
                rBtn.selectNodeContents(retryBtn);
                sel.removeAllRanges();
                sel.addRange(rBtn);
                document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }));
                const popVisibleOnButton = !pop.classList.contains('hidden');

                sel.removeAllRanges();

                return {
                    countInitial,
                    ctxInitial,
                    thinkingOpenInitially,
                    consensusOpenInitially,
                    countAtThinking,
                    ctxAtThinking,
                    thinkingOpenAfterStep,
                    deepSeekTabVisible,
                    ctxAtCouncil,
                    ctxAtConsensus,
                    consensusOpenAfterStep,
                    marksAfterClose,
                    popVisibleInCompare,
                    quotedFromCompare,
                    popVisibleInCouncil,
                    quotedFromCouncil,
                    popVisibleCrossColumn,
                    popVisibleOnButton,
                };
            }"""
        )
        self.assertEqual(result["countInitial"], "1 of 7")
        self.assertEqual(result["ctxInitial"], "Llama 3.3 70B")
        self.assertFalse(result["thinkingOpenInitially"])
        self.assertFalse(result["consensusOpenInitially"])
        self.assertEqual(result["countAtThinking"], "3 of 7")
        self.assertEqual(result["ctxAtThinking"], "DeepSeek R1 \u00b7 Thinking")
        self.assertTrue(result["thinkingOpenAfterStep"])
        self.assertTrue(result["deepSeekTabVisible"])
        self.assertEqual(result["ctxAtCouncil"], "Model Council")
        self.assertEqual(result["ctxAtConsensus"], "Council \u00b7 Consensus")
        self.assertTrue(result["consensusOpenAfterStep"])
        self.assertEqual(result["marksAfterClose"], 0)
        self.assertTrue(result["popVisibleInCompare"])
        self.assertIn("> KV-cache quantization reduces", result["quotedFromCompare"])
        self.assertTrue(result["popVisibleInCouncil"])
        self.assertIn("> Both models agree", result["quotedFromCouncil"])
        self.assertFalse(result["popVisibleCrossColumn"])
        self.assertFalse(result["popVisibleOnButton"])

    def test_stop_continuation_mid_stream_before_tokens_and_reconcile(self) -> None:
        # 1. Stop mid-continuation with partial delta: preserves prefix + longer delta,
        #    updates in place, retains stopped/aborted flags, no synthetic Continue turn.
        mid_result = self.page.evaluate(
            """() => {
                const sid = 'sess_ui_cont_stop_1';
                const userMsg = { id: 'u1', role: 'user', text: 'Explain KV cache', timestamp: '10:00 AM' };
                const asstMsg = {
                    id: 'a1',
                    role: 'assistant',
                    text: 'Original prefix.',
                    turn_id: 'turn_asst_stop_1',
                    finish_reason: 'length',
                    userPrompt: 'Explain KV cache',
                    timestamp: '10:00 AM',
                    versions: [{ text: 'Original prefix.', finish_reason: 'length', timestamp: '10:00 AM' }],
                    activeVersionIndex: 0,
                };
                const session = {
                    id: sid,
                    title: 'KV cache',
                    createdAt: new Date().toISOString(),
                    updatedAt: new Date().toISOString(),
                    messages: [userMsg, asstMsg],
                    _messagesLoaded: true,
                };
                chatSessions = [session];
                activeSessionId = sid;
                rebuildChatHistoryFromSession(session);

                const list = document.getElementById('messages-list');
                list.innerHTML = '';
                const uEl = document.createElement('div');
                uEl.className = 'message user';
                uEl.innerHTML = '<div class="msg-header">You</div><div class="msg-body"><p>Explain KV cache</p></div>';
                list.appendChild(uEl);

                const aEl = document.createElement('div');
                aEl.id = 'msg-asst-cont-1';
                aEl.className = 'message assistant';
                aEl.setAttribute('data-turn-id', 'turn_asst_stop_1');
                aEl.setAttribute('data-raw-content', 'Original prefix.');
                aEl.dataset.sessionMsgId = 'a1';
                aEl.innerHTML = '<div class="msg-header">HUGUR</div><div class="msg-body"><div class="stream-live-content">Original prefix. Streamed</div></div>';
                list.appendChild(aEl);

                const jobInfo = {
                    taskId: 'chat_ui_cont_1',
                    targetSessionId: sid,
                    botMsgId: 'msg-asst-cont-1',
                    promptToSend: 'Continue',
                    userMsgRecord: null,
                    isContinue: true,
                    continueTurnId: 'turn_asst_stop_1',
                    continuePrefix: 'Original prefix.',
                    targetMsgRef: asstMsg,
                    targetMsgId: 'a1',
                    streamText: 'Original prefix. Streamed',
                    streamThink: '',
                };
                activeChatJobs.set(jobInfo.taskId, jobInfo);

                // Server payload has longer delta than client streamText (without prefix)
                finalizeAbortedChatJob(jobInfo, {
                    partial_text: ' Streamed and more from server.',
                    continue_turn_id: 'turn_asst_stop_1',
                });

                const btnContinue = aEl.querySelector('.btn-continue-msg');
                return {
                    msgCount: session.messages.length,
                    asstText: session.messages[1].text,
                    asstStopped: Boolean(session.messages[1].stopped),
                    asstAborted: Boolean(session.messages[1].aborted),
                    asstTurnId: session.messages[1].turn_id,
                    versionText: session.messages[1].versions[0].text,
                    historyLen: chatHistory.length,
                    historyRoles: chatHistory.map((h) => h.role),
                    historyContents: chatHistory.map((h) => h.content),
                    domAssistantCount: list.querySelectorAll('.message.assistant').length,
                    domUserCount: list.querySelectorAll('.message.user').length,
                    rawContentAttr: aEl.getAttribute('data-raw-content'),
                    hasContinueBtn: Boolean(btnContinue),
                    continueBtnDisabled: btnContinue ? Boolean(btnContinue.disabled) : true,
                };
            }"""
        )
        self.assertEqual(mid_result["msgCount"], 2)
        self.assertEqual(
            mid_result["asstText"], "Original prefix. Streamed and more from server."
        )
        self.assertTrue(mid_result["asstStopped"])
        self.assertTrue(mid_result["asstAborted"])
        self.assertEqual(mid_result["asstTurnId"], "turn_asst_stop_1")
        self.assertEqual(
            mid_result["versionText"], "Original prefix. Streamed and more from server."
        )
        self.assertEqual(mid_result["historyLen"], 2)
        self.assertEqual(mid_result["historyRoles"], ["user", "assistant"])
        self.assertEqual(mid_result["historyContents"][0], "Explain KV cache")
        self.assertEqual(
            mid_result["historyContents"][1],
            "Original prefix. Streamed and more from server.",
        )
        self.assertEqual(mid_result["domAssistantCount"], 1)
        self.assertEqual(mid_result["domUserCount"], 1)
        self.assertEqual(
            mid_result["rawContentAttr"],
            "Original prefix. Streamed and more from server.",
        )
        self.assertTrue(mid_result["hasContinueBtn"])
        self.assertFalse(mid_result["continueBtnDisabled"])

        # 2. Stop immediately before any continuation token arrives
        empty_result = self.page.evaluate(
            """() => {
                const sid = 'sess_ui_cont_stop_2';
                const userMsg = { id: 'u2', role: 'user', text: 'Original prompt', timestamp: '10:01 AM' };
                const asstMsg = {
                    id: 'a2',
                    role: 'assistant',
                    text: 'Untouched prefix.',
                    turn_id: 'turn_asst_stop_2',
                    finish_reason: 'length',
                    userPrompt: 'Original prompt',
                    timestamp: '10:01 AM',
                };
                const session = {
                    id: sid,
                    title: 'Empty stop',
                    createdAt: new Date().toISOString(),
                    updatedAt: new Date().toISOString(),
                    messages: [userMsg, asstMsg],
                    _messagesLoaded: true,
                };
                chatSessions = [session];
                activeSessionId = sid;
                rebuildChatHistoryFromSession(session);

                const list = document.getElementById('messages-list');
                list.innerHTML = '';
                const aEl = document.createElement('div');
                aEl.id = 'msg-asst-cont-2';
                aEl.className = 'message assistant';
                aEl.setAttribute('data-turn-id', 'turn_asst_stop_2');
                aEl.setAttribute('data-raw-content', 'Untouched prefix.');
                aEl.dataset.sessionMsgId = 'a2';
                aEl.innerHTML = '<div class="msg-header">HUGUR</div><div class="msg-body"></div>';
                list.appendChild(aEl);

                const jobInfo = {
                    taskId: 'chat_ui_cont_2',
                    targetSessionId: sid,
                    botMsgId: 'msg-asst-cont-2',
                    promptToSend: 'Continue',
                    userMsgRecord: null,
                    isContinue: true,
                    continueTurnId: 'turn_asst_stop_2',
                    continuePrefix: 'Untouched prefix.',
                    targetMsgRef: asstMsg,
                    targetMsgId: 'a2',
                    streamText: 'Untouched prefix.',
                    streamThink: '',
                };
                activeChatJobs.set(jobInfo.taskId, jobInfo);
                finalizeAbortedChatJob(jobInfo, {
                    partial_text: 'Untouched prefix.',
                    continuation_delta: '',
                    continue_turn_id: 'turn_asst_stop_2',
                });

                return {
                    msgCount: session.messages.length,
                    asstText: session.messages[1].text,
                    asstStopped: Boolean(session.messages[1].stopped),
                    historyLen: chatHistory.length,
                    historyContents: chatHistory.map((h) => h.content),
                    domText: aEl.querySelector('.stopped-partial-content')?.textContent?.trim() || '',
                };
            }"""
        )
        self.assertEqual(empty_result["msgCount"], 2)
        self.assertEqual(empty_result["asstText"], "Untouched prefix.")
        self.assertFalse(empty_result["asstStopped"])
        self.assertEqual(empty_result["historyLen"], 2)
        self.assertEqual(
            empty_result["historyContents"], ["Original prompt", "Untouched prefix."]
        )
        self.assertEqual(empty_result["domText"], "Untouched prefix.")

        # 3. Reload / reconcileBackendChatJobs updates existing assistant message in place
        reconcile_result = self.page.evaluate(
            """async () => {
                const sid = 'sess_ui_cont_reconcile';
                const userMsg = { id: 'u3', role: 'user', text: 'Reload question', timestamp: '10:02 AM' };
                const asstMsg = {
                    id: 'a3',
                    role: 'assistant',
                    text: 'Before reload.',
                    turn_id: 'turn_asst_rec_1',
                    userPrompt: 'Reload question',
                    timestamp: '10:02 AM',
                };
                const session = {
                    id: sid,
                    title: 'Reload test',
                    createdAt: new Date().toISOString(),
                    updatedAt: new Date().toISOString(),
                    messages: [userMsg, asstMsg],
                    _messagesLoaded: true,
                };
                chatSessions = [session];
                activeSessionId = sid;

                const origFetch = window.fetch;
                window.fetch = async (url, init) => {
                    if (String(url).includes('/api/chat/jobs')) {
                        return {
                            ok: true,
                            json: async () => ({
                                success: true,
                                jobs: [
                                    {
                                        task_id: 'chat_rec_empty',
                                        session_id: sid,
                                        status: 'aborted',
                                        prompt: 'Continue',
                                        continue_turn_id: 'turn_asst_rec_1',
                                        continue_prefix: 'Before reload.',
                                        partial_text: '',
                                        partial_thinking: '',
                                        model: 'qwen2.5:7b',
                                    },
                                    {
                                        task_id: 'chat_rec_partial',
                                        session_id: sid,
                                        status: 'aborted',
                                        prompt: 'Continue',
                                        continue_turn_id: 'turn_asst_rec_1',
                                        continue_prefix: 'Before reload.',
                                        partial_text: ' After reload.',
                                        partial_thinking: '',
                                        model: 'qwen2.5:7b',
                                    },
                                ],
                            }),
                        };
                    }
                    return origFetch(url, init);
                };
                try {
                    await reconcileBackendChatJobs();
                } finally {
                    window.fetch = origFetch;
                }

                return {
                    msgCount: session.messages.length,
                    userText: session.messages[0].text,
                    asstText: session.messages[1].text,
                    asstTurnId: session.messages[1].turn_id,
                    asstStopped: Boolean(session.messages[1].stopped),
                    asstAborted: Boolean(session.messages[1].aborted),
                };
            }"""
        )
        self.assertEqual(reconcile_result["msgCount"], 2)
        self.assertEqual(reconcile_result["userText"], "Reload question")
        self.assertEqual(reconcile_result["asstText"], "Before reload. After reload.")
        self.assertEqual(reconcile_result["asstTurnId"], "turn_asst_rec_1")
        self.assertTrue(reconcile_result["asstStopped"])
        self.assertTrue(reconcile_result["asstAborted"])


if __name__ == "__main__":
    unittest.main()
