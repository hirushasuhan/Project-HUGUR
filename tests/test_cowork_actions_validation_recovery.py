"""Regression tests for Cowork action hardening, bridge validation, and panel error recovery.

Verifies:
1. Null-safe string/list validation and HTTP 400 JSON errors (zero AttributeError)
   on /api/cowork/memory/delete, /api/cowork/folders/connect,
   /api/cowork/folders/disconnect, /api/cowork/tasks/handoff, and
   /api/cowork/tasks/cancel.
2. Browser E2E (headless Chromium):
   - Clicking the inner × <span> or outer edge of .btn-del-mem opens showPaiConfirm
     with exact data-cat and data-key, deletes on confirm, refreshes list, and keeps
     the entry + shows an error toast on backend failure.
   - HTTP 500 on /api/cowork/folders, /api/cowork/memory, /api/cowork/voice, and
     /api/cowork/tasks renders .bridge-inline-error with a per-panel Retry button
     instead of fake empty placeholders.
   - Failed calls to /api/cowork/folders/connect, /api/cowork/folders/disconnect,
     and /api/cowork/voice/delete show an error toast and never a success toast.
   - Clicking Handoff opens #cowork-handoff-modal pre-filled with real task details
     and a blank verified-commands field (zero hardcoded unittest commands), and
     submits only user-confirmed fields.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
RESEARCH_DIR = REPO_ROOT / "research"
for _p in (str(REPO_ROOT), str(RESEARCH_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop import bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402
from research.auto_memory import AutoMemoryManager  # noqa: E402
from research.cowork import CoworkOrchestrator  # noqa: E402
from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


def _post_json(base_url: str, path: str, payload: dict) -> tuple[int, dict]:
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-PAI-Token": PAI_BRIDGE_TOKEN,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, json.loads(body)


class TestCoworkBridgeInputValidation(unittest.TestCase):
    """Backend HTTP 400 null-safety tests for Cowork POST endpoints."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_memory_delete_rejects_null_and_invalid_fields_with_400(self) -> None:
        for bad_payload in (
            {"mem_type": None, "key": None},
            {"mem_type": None, "key": "preferred_test_runner"},
            {"mem_type": "user", "key": None},
            {"mem_type": "user", "key": "   "},
            {"mem_type": 123, "key": "k"},
            {"mem_type": "user", "key": 456},
            {},
        ):
            status, data = _post_json(
                self.base_url, "/api/cowork/memory/delete", bad_payload
            )
            self.assertEqual(status, 400, f"Expected 400 for {bad_payload!r}")
            self.assertIs(data.get("success"), False)
            self.assertTrue(
                isinstance(data.get("error"), str) and data["error"].strip(),
                f"Expected non-empty JSON error for {bad_payload!r}: {data!r}",
            )

    def test_memory_delete_succeeds_for_valid_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = AutoMemoryManager(workspace_path=tmp)
            mgr.base_dir = Path(tmp)
            mgr.save(mem_type="project", key="preferred_test_runner", content="pytest")
            with patch.object(bridge_server, "_auto_memory_mgr", mgr):
                status, data = _post_json(
                    self.base_url,
                    "/api/cowork/memory/delete",
                    {"mem_type": "project", "key": "preferred_test_runner"},
                )
                self.assertEqual(status, 200)
                self.assertIs(data.get("success"), True)

                # Deleting again returns success=False with an explicit error message
                status2, data2 = _post_json(
                    self.base_url,
                    "/api/cowork/memory/delete",
                    {"mem_type": "project", "key": "preferred_test_runner"},
                )
                self.assertEqual(status2, 200)
                self.assertIs(data2.get("success"), False)
                self.assertIn("error", data2)

    def test_folders_connect_and_disconnect_reject_null_and_invalid_fields(
        self,
    ) -> None:
        for bad_connect in (
            {"path": None, "name": None},
            {"path": "", "name": "Workspace"},
            {"path": 123, "name": "Workspace"},
            {},
        ):
            status, data = _post_json(
                self.base_url, "/api/cowork/folders/connect", bad_connect
            )
            self.assertEqual(status, 400, f"Expected 400 for {bad_connect!r}")
            self.assertIs(data.get("success"), False)
            self.assertTrue(data.get("error"))

        with tempfile.TemporaryDirectory() as tmp:
            status_bad_name, data_bad_name = _post_json(
                self.base_url,
                "/api/cowork/folders/connect",
                {"path": tmp, "name": 999},
            )
            self.assertEqual(status_bad_name, 400)
            self.assertIs(data_bad_name.get("success"), False)
            self.assertTrue(data_bad_name.get("error"))

        for bad_disconnect in (
            {"folder_id": None},
            {"folder_id": "   "},
            {"folder_id": 42},
            {},
        ):
            status, data = _post_json(
                self.base_url, "/api/cowork/folders/disconnect", bad_disconnect
            )
            self.assertEqual(status, 400, f"Expected 400 for {bad_disconnect!r}")
            self.assertIs(data.get("success"), False)
            self.assertTrue(data.get("error"))

    def test_tasks_cancel_and_handoff_reject_null_and_invalid_fields(self) -> None:
        for bad_cancel in (
            {"task_id": None, "reason": None},
            {"task_id": ""},
            {"task_id": "t1", "reason": 123},
            {},
        ):
            status, data = _post_json(
                self.base_url, "/api/cowork/tasks/cancel", bad_cancel
            )
            self.assertEqual(status, 400, f"Expected 400 for {bad_cancel!r}")
            self.assertIs(data.get("success"), False)
            self.assertTrue(data.get("error"))

        for bad_handoff in (
            {"task_id": None},
            {"task_id": "  "},
            {"task_id": "t1", "decisions": "not-a-list"},
            {"task_id": "t1", "risks": [123]},
            {"task_id": "t1", "verified": {"cmd": "ls"}},
            {},
        ):
            status, data = _post_json(
                self.base_url, "/api/cowork/tasks/handoff", bad_handoff
            )
            self.assertEqual(status, 400, f"Expected 400 for {bad_handoff!r}")
            self.assertIs(data.get("success"), False)
            self.assertTrue(data.get("error"))

    def test_tasks_handoff_preserves_user_confirmed_fields_without_fabrication(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = CoworkOrchestrator(workspace_path=tmp)
            orch.storage_dir = Path(tmp)
            orch._tasks.clear()
            task = orch.start_task(
                title="Harden Cowork",
                goal="Validate bridge inputs",
                workspace_dir=tmp,
            )
            with patch.object(bridge_server, "_cowork_orchestrator", orch):
                status, data = _post_json(
                    self.base_url,
                    "/api/cowork/tasks/handoff",
                    {
                        "task_id": task.task_id,
                        "decisions": ["Use null-safe extraction"],
                        "risks": [],
                        "verified": [],
                    },
                )
                self.assertEqual(status, 200)
                self.assertIs(data.get("success"), True)
                handoff = data.get("handoff", "")
                self.assertIn("Use null-safe extraction", handoff)
                self.assertNotIn("test_thinking_and_cowork.py", handoff)


class _ControllableCoworkMockState:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.get_failures: dict[str, int] = {}
        self.get_counts: dict[str, int] = {}
        self.post_failures: dict[str, tuple[int, dict]] = {}
        self.post_log: list[tuple[str, dict]] = []
        self.folders = [
            {
                "folder_id": "fld-001",
                "name": "Project-HUGUR",
                "host_path": "/workspace/Project-HUGUR",
            }
        ]
        self.memory = {
            "user": [
                {"key": "primary_role", "content": "Senior Full-Stack Architect"},
            ],
            "project": [
                {
                    "key": "preferred_test_runner",
                    "content": "Vitest with React Testing Library",
                },
            ],
            "feedback": [
                {
                    "key": "code_review_style",
                    "content": "Concise, direct, focus on edge cases",
                },
            ],
        }
        self.voice_profile = {
            "sample_count": 2,
            "metrics": {
                "type_token_ratio": 0.72,
                "mean_sentence_length": 14.5,
                "preferred_tone": "concise, direct, technical",
            },
            "guidelines": ["Lead with conclusions", "Avoid filler words"],
        }
        self.tasks = [
            {
                "task_id": "tsk-42",
                "title": "Harden Cowork Actions",
                "goal": "Fix memory delete, error recovery, and handoff modal",
                "status": "COMPLETED",
                "workspace_dir": "/workspace/Project-HUGUR",
                "result_summary": "Hardened Cowork endpoints and UI panels.",
                "last_stall_reason": "",
                "checklist": [
                    {
                        "id": "c1",
                        "description": "Validate null payloads on bridge",
                        "completed": True,
                    },
                    {
                        "id": "c2",
                        "description": "Verify UI recovery in Chromium",
                        "completed": False,
                    },
                ],
            }
        ]
        self.select_folder_response = {
            "success": True,
            "path": "/workspace/new-folder",
            "name": "new-folder",
        }


def _make_mock_handler(state: _ControllableCoworkMockState):
    class _Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

        def log_message(self, format, *args):
            pass

        def _send_json(self, payload, status=200):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                return super().do_GET()

            state.get_counts[path] = state.get_counts.get(path, 0) + 1
            if path in state.get_failures:
                return self._send_json(
                    {"success": False, "error": f"Simulated failure on {path}"},
                    status=state.get_failures[path],
                )

            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/system/preflight":
                return self._send_json(
                    {"success": True, "all_ready": True, "checks": []}
                )
            if path == "/api/models":
                return self._send_json({"success": True, "models": [], "installed": []})
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path == "/api/cowork/folders":
                return self._send_json({"success": True, "folders": state.folders})
            if path == "/api/cowork/memory":
                return self._send_json({"success": True, "memory": state.memory})
            if path == "/api/cowork/voice":
                return self._send_json(
                    {"success": True, "profile": state.voice_profile}
                )
            if path == "/api/cowork/tasks":
                return self._send_json({"success": True, "tasks": state.tasks})
            return self._send_json({"success": True, "data": {}})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                body = {}
            state.post_log.append((path, body))

            if path in state.post_failures:
                status, payload = state.post_failures[path]
                return self._send_json(payload, status=status)

            if path == "/api/utils/select_folder":
                return self._send_json(state.select_folder_response)
            if path == "/api/cowork/folders/connect":
                p = body.get("path")
                n = body.get("name") or "Workspace"
                state.folders.append(
                    {"folder_id": "fld-002", "name": n, "host_path": p}
                )
                return self._send_json(
                    {
                        "success": True,
                        "folder": {"folder_id": "fld-002", "name": n, "host_path": p},
                    }
                )
            if path == "/api/cowork/folders/disconnect":
                fid = body.get("folder_id")
                state.folders = [f for f in state.folders if f["folder_id"] != fid]
                return self._send_json({"success": True, "folder_id": fid})
            if path == "/api/cowork/memory/delete":
                mt = body.get("mem_type")
                k = body.get("key")
                if not isinstance(mt, str) or not isinstance(k, str):
                    return self._send_json(
                        {"success": False, "error": "Invalid mem_type or key"},
                        status=400,
                    )
                if mt in state.memory:
                    state.memory[mt] = [
                        item for item in state.memory[mt] if item["key"] != k
                    ]
                return self._send_json({"success": True, "key": k})
            if path == "/api/cowork/voice/delete":
                state.voice_profile = None
                return self._send_json({"success": True})
            if path == "/api/cowork/tasks/handoff":
                tid = body.get("task_id", "")
                decisions = body.get("decisions", [])
                risks = body.get("risks", [])
                verified = body.get("verified", [])
                lines = [
                    f"# Author Handoff: {tid}",
                    "<decision>",
                    *[f"- {d}" for d in decisions],
                    "</decision>",
                    "<risk>",
                    *[f"- {r}" for r in risks],
                    "</risk>",
                    "<verified>",
                    *[f"- `{v}`" for v in verified],
                    "</verified>",
                ]
                return self._send_json(
                    {"success": True, "task_id": tid, "handoff": "\n".join(lines)}
                )
            return self._send_json({"success": True})

    return _Handler


class TestCoworkUiActionsAndRecoveryBrowser(unittest.TestCase):
    """Playwright E2E tests for Cowork UI actions, confirmation, error states, and handoff modal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.state = _ControllableCoworkMockState()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _make_mock_handler(cls.state)
        )
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.pw, cls.browser = start_playwright_chromium(
            headless=True,
            args=["--no-sandbox", "--disable-gpu"],
        )

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(cls.pw, cls.browser)
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.state.reset()
        self.context = self.browser.new_context(
            viewport={"width": 1440, "height": 960},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.goto(f"{self.base_url}/index.html", wait_until="load")
        self.page.wait_for_function("typeof window.loadCoworkData === 'function'")
        # Switch to Cowork view
        self.page.click("#nav-cowork-team")
        self.page.wait_for_selector("#view-cowork.active")
        # Ensure optional #cowork-tasks-table container is mounted for task panel tests
        self.page.evaluate(
            """() => {
                if (!document.getElementById('cowork-tasks-table')) {
                    const host = document.getElementById('cowork-subview-sessions');
                    if (host) {
                        const div = document.createElement('div');
                        div.id = 'cowork-tasks-table';
                        host.appendChild(div);
                    }
                }
            }"""
        )

    def tearDown(self) -> None:
        self.context.close()

    def _open_cowork_subview(self, subview: str) -> None:
        self.page.click(f".cowork-subnav-btn[data-subview='{subview}']")
        self.page.wait_for_selector(f"#cowork-subview-{subview}:not(.hidden)")

    def test_memory_delete_icon_span_and_outer_edge_confirm_and_error_handling(
        self,
    ) -> None:
        self._open_cowork_subview("memory")
        self.page.evaluate("loadCoworkData()")
        self.page.wait_for_selector("#cowork-memory-list .btn-del-mem")

        # 1. Click inner <span> (&times;) inside .btn-del-mem for preferred_test_runner
        inner_span = self.page.locator(
            "#cowork-memory-list .btn-del-mem[data-key='preferred_test_runner'] span"
        )
        inner_span.click()
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        modal_msg = self.page.locator("#pai-dialog-message").inner_text()
        self.assertIn("preferred_test_runner", modal_msg)
        self.assertIn("PROJECT", modal_msg)

        # Confirm deletion
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_selector("#pai-dialog-modal", state="hidden")
        self.page.wait_for_function(
            "!document.querySelector(\"#cowork-memory-list .btn-del-mem[data-key='preferred_test_runner']\")"
        )
        del_posts = [
            body for p, body in self.state.post_log if p == "/api/cowork/memory/delete"
        ]
        self.assertEqual(len(del_posts), 1)
        self.assertEqual(
            del_posts[0], {"mem_type": "project", "key": "preferred_test_runner"}
        )
        self.assertGreaterEqual(
            self.page.locator("#toast-container .toast-success").count(), 1
        )

        # 2. Simulate backend failure when clicking outer button edge of primary_role
        self.state.post_failures["/api/cowork/memory/delete"] = (
            500,
            {"success": False, "error": "Disk full"},
        )
        self.page.evaluate("document.getElementById('toast-container').innerHTML = ''")
        outer_btn = self.page.locator(
            "#cowork-memory-list .btn-del-mem[data-key='primary_role']"
        )
        box = outer_btn.bounding_box()
        self.assertIsNotNone(box)
        self.page.mouse.click(box["x"] + 2, box["y"] + 2)
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.assertIn(
            "primary_role", self.page.locator("#pai-dialog-message").inner_text()
        )
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_selector("#toast-container .toast-error")
        self.assertEqual(
            self.page.locator("#toast-container .toast-success").count(), 0
        )
        # Entry remains and inner icon span is still intact
        self.assertEqual(outer_btn.count(), 1)
        self.assertEqual(outer_btn.locator("span").count(), 1)

    def test_panel_error_states_and_per_panel_retry_recovery(self) -> None:
        for ep in (
            "/api/cowork/folders",
            "/api/cowork/memory",
            "/api/cowork/voice",
            "/api/cowork/tasks",
        ):
            self.state.get_failures[ep] = 500

        self.page.evaluate("loadCoworkData()")

        # Verify all 4 panels render .bridge-inline-error with Retry buttons
        for container_id in (
            "cowork-folders-list",
            "cowork-memory-list",
            "cowork-voice-summary",
            "cowork-tasks-table",
        ):
            self.page.wait_for_selector(
                f"#{container_id} .bridge-inline-error", state="attached"
            )
            self.assertEqual(
                self.page.locator(f"#{container_id} .bridge-inline-retry-btn").count(),
                1,
            )

        # Recover ONLY /api/cowork/voice and click its Retry button
        self._open_cowork_subview("memory")
        del self.state.get_failures["/api/cowork/voice"]
        mem_before = self.state.get_counts.get("/api/cowork/memory", 0)
        voice_before = self.state.get_counts.get("/api/cowork/voice", 0)

        self.page.click("#cowork-voice-summary .bridge-inline-retry-btn")
        self.page.wait_for_selector("#cowork-voice-summary .btn-reset-style")

        # Voice reloaded; memory was NOT needlessly reloaded by voice's Retry button
        self.assertGreater(
            self.state.get_counts.get("/api/cowork/voice", 0), voice_before
        )
        self.assertEqual(self.state.get_counts.get("/api/cowork/memory", 0), mem_before)
        # Memory panel still shows its inline error until retried
        self.assertEqual(
            self.page.locator("#cowork-memory-list .bridge-inline-error").count(), 1
        )

    def test_failed_mount_disconnect_and_style_reset_never_show_false_success(
        self,
    ) -> None:
        self.page.evaluate("loadCoworkData()")

        # 1. Failed mount folder
        self._open_cowork_subview("deliverables")
        self.page.wait_for_selector("#cowork-folders-list .btn-disconnect-folder")
        self.state.post_failures["/api/cowork/folders/connect"] = (
            400,
            {"success": False, "error": "Folder path is outside allowed roots"},
        )
        self.page.evaluate("document.getElementById('toast-container').innerHTML = ''")
        self.page.click("#btn-cowork-mount-folder")
        self.page.wait_for_selector("#toast-container .toast-error")
        self.assertEqual(
            self.page.locator("#toast-container .toast-success").count(), 0
        )

        # 2. Failed disconnect folder
        self.state.post_failures["/api/cowork/folders/disconnect"] = (
            200,
            {"success": False, "error": "Folder busy"},
        )
        self.page.evaluate("document.getElementById('toast-container').innerHTML = ''")
        self.page.click("#cowork-folders-list .btn-disconnect-folder")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_selector("#toast-container .toast-error")
        self.assertEqual(
            self.page.locator("#toast-container .toast-success").count(), 0
        )

        # 3. Failed style reset
        self._open_cowork_subview("memory")
        self.page.wait_for_selector("#cowork-voice-summary .btn-reset-style")
        self.state.post_failures["/api/cowork/voice/delete"] = (
            500,
            {"success": False, "error": "Profile locked"},
        )
        self.page.evaluate("document.getElementById('toast-container').innerHTML = ''")
        self.page.click("#cowork-voice-summary .btn-reset-style")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_selector("#toast-container .toast-error")
        self.assertEqual(
            self.page.locator("#toast-container .toast-success").count(), 0
        )

    def test_handoff_modal_prefills_real_task_and_never_fabricates_commands(
        self,
    ) -> None:
        self._open_cowork_subview("sessions")
        self.page.evaluate("loadCoworkData()")
        self.page.wait_for_selector("#cowork-tasks-table .btn-handoff-task")

        # Clicking Handoff opens the modal without firing any POST yet
        self.page.click("#cowork-tasks-table .btn-handoff-task")
        self.page.wait_for_selector("#cowork-handoff-modal:not(.hidden)")
        handoff_posts_before = [
            p for p, _ in self.state.post_log if p == "/api/cowork/tasks/handoff"
        ]
        self.assertEqual(handoff_posts_before, [])

        # Pre-filled from real task data; verified commands field is blank
        summary_text = self.page.locator("#cowork-handoff-summary").inner_text()
        self.assertIn("Harden Cowork Actions", summary_text)
        decisions_val = self.page.locator("#cowork-handoff-decisions").input_value()
        self.assertIn("Validate null payloads on bridge", decisions_val)
        verified_val = self.page.locator("#cowork-handoff-verified").input_value()
        self.assertEqual(verified_val, "")
        self.assertNotIn("test_thinking_and_cowork.py", decisions_val)

        # Leave verified blank, edit decisions, submit
        self.page.fill(
            "#cowork-handoff-decisions",
            "Added null-safe bridge validation\nRouted Cowork UI through runBridgeAction",
        )
        self.page.fill("#cowork-handoff-risks", "Verify Windows folder picker timeout")
        self.page.click("#btn-submit-cowork-handoff-modal")

        self.page.wait_for_selector("#cowork-handoff-modal", state="hidden")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")

        handoff_posts = [
            body for p, body in self.state.post_log if p == "/api/cowork/tasks/handoff"
        ]
        self.assertEqual(len(handoff_posts), 1)
        self.assertEqual(
            handoff_posts[0],
            {
                "task_id": "tsk-42",
                "decisions": [
                    "Added null-safe bridge validation",
                    "Routed Cowork UI through runBridgeAction",
                ],
                "risks": ["Verify Windows folder picker timeout"],
                "verified": [],
            },
        )
        code_text = self.page.locator("#pai-dialog-code").inner_text()
        self.assertIn("Added null-safe bridge validation", code_text)
        self.assertNotIn("test_thinking_and_cowork.py", code_text)


if __name__ == "__main__":
    unittest.main()
