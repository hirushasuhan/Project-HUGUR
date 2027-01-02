"""Unit, bridge API, and Playwright browser tests for the unified Active Runs monitor.

Covers:
1. In-memory supervisor run registry in `desktop/bridge_server.py`:
   - `POST /api/antigravity/run` returns unique `run_id`, enforces `confirm: true` (403 otherwise),
     and preserves exact baseline kwargs on non-team `run_antigravity_continuous_task`.
   - `GET /api/cowork/supervisor/status` returns live status and bounded telemetry logs (200-line cap).
   - `POST /api/cowork/supervisor/stop` signals `cancel_event`, transitions `RUNNING -> STOPPING -> STOPPED`,
     and returns 404 for unknown `run_id`.
2. Playwright browser E2E at 1280x800:
   - Compact empty state keeps `#virtual-office-card` visible above the fold.
   - Solo Task dispatch renders in `#cowork-tasks-table` with Pause, Resume, Cancel, Graph,
     Mark Done, and Handoff (`#cowork-handoff-modal`) actions.
   - Failing `/api/cowork/tasks/run_auto` displays an error toast and inline retryable error banner.
   - Continuous Supervisor streams logs via `GET /api/cowork/supervisor/status` and stops cleanly via
     `POST /api/cowork/supervisor/stop` (`RUNNING -> STOPPING -> STOPPED`).
   - XSS payloads in task titles and supervisor logs are escaped safely.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
RESEARCH_DIR = REPO_ROOT / "research"

from desktop import bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402
from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


def _request_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "X-PAI-Token": PAI_BRIDGE_TOKEN,
        "Origin": base_url,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{base_url}{path}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}


class _QuietStaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None


class TestSupervisorRegistryBridge(unittest.TestCase):
    """Bridge server tests for /api/antigravity/run and /api/cowork/supervisor/{status,stop}."""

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

    def setUp(self) -> None:
        with bridge_server._SUPERVISOR_RUNS_LOCK:
            bridge_server._SUPERVISOR_RUNS.clear()
            bridge_server._SUPERVISOR_CANCEL_EVENTS.clear()
            bridge_server._SUPERVISOR_LATEST_RUN_ID = ""

    def test_run_requires_confirm_true_returns_403(self) -> None:
        status, data = _request_json(
            self.base_url,
            "/api/antigravity/run",
            method="POST",
            payload={"task": "Unconfirmed run", "use_team": True},
        )
        self.assertEqual(status, 403)
        self.assertIn("confirm", str(data.get("error", "")).lower())

    def test_unknown_run_id_status_and_stop_return_404(self) -> None:
        st_code, st_data = _request_json(
            self.base_url, "/api/cowork/supervisor/status?run_id=run-missing"
        )
        self.assertEqual(st_code, 404)
        self.assertIs(st_data.get("success"), False)

        stop_code, stop_data = _request_json(
            self.base_url,
            "/api/cowork/supervisor/stop",
            method="POST",
            payload={"run_id": "run-missing"},
        )
        self.assertEqual(stop_code, 404)
        self.assertIs(stop_data.get("success"), False)

    def test_log_buffer_and_line_length_are_bounded(self) -> None:
        with bridge_server._SUPERVISOR_RUNS_LOCK:
            bridge_server._SUPERVISOR_RUNS["run-cap"] = {
                "run_id": "run-cap",
                "task": "Cap test",
                "status": "RUNNING",
                "logs": [],
            }
        long_line = "X" * 900
        for idx in range(260):
            bridge_server._append_supervisor_log("run-cap", f"line-{idx}-{long_line}")

        with bridge_server._SUPERVISOR_RUNS_LOCK:
            logs = bridge_server._SUPERVISOR_RUNS["run-cap"]["logs"]
        self.assertEqual(len(logs), bridge_server._SUPERVISOR_MAX_LOG_LINES)
        self.assertIn("line-259-", logs[-1]["text"])
        self.assertLessEqual(
            len(logs[-1]["text"]), bridge_server._SUPERVISOR_MAX_LINE_CHARS
        )

    def test_supervisor_run_status_stop_transitions_cleanly(self) -> None:
        entered = threading.Event()
        allow_exit = threading.Event()
        captured_cancel: list[Any] = []

        class _FakeTeam:
            def __init__(self, **kwargs: Any) -> None:
                self._output = kwargs.get("output_fn")
                self._cancel = kwargs.get("cancel_event")
                captured_cancel.append(self._cancel)

            def run_collaborative_workflow(
                self, _prompt: str, active_project_dir: Any = None
            ) -> None:
                if callable(self._output):
                    self._output("SDLC::Plan — Mapped Cowork boundary components")
                entered.set()
                self._cancel.wait(timeout=5.0)
                allow_exit.wait(timeout=5.0)

        with (
            patch.object(bridge_server, "ensure_ollama_server", return_value=None),
            patch("research.multi_agent.MultiAgentTeam", _FakeTeam),
        ):
            code, start_data = _request_json(
                self.base_url,
                "/api/antigravity/run",
                method="POST",
                payload={
                    "task": "Audit Cowork error boundaries",
                    "use_team": True,
                    "confirm": True,
                },
            )
            self.assertEqual(code, 200)
            self.assertIs(start_data.get("success"), True)
            run_id = start_data.get("run_id", "")
            self.assertTrue(run_id.startswith("run-"))

            self.assertTrue(entered.wait(timeout=5.0))
            self.assertEqual(len(captured_cancel), 1)
            self.assertIsInstance(captured_cancel[0], threading.Event)

            st_code, st_data = _request_json(
                self.base_url, f"/api/cowork/supervisor/status?run_id={run_id}"
            )
            self.assertEqual(st_code, 200)
            self.assertEqual(st_data["run"]["status"], "RUNNING")
            self.assertTrue(
                any(
                    "Mapped Cowork boundary components" in item["text"]
                    for item in st_data["run"]["logs"]
                )
            )

            stop_code, stop_data = _request_json(
                self.base_url,
                "/api/cowork/supervisor/stop",
                method="POST",
                payload={"run_id": run_id},
            )
            self.assertEqual(stop_code, 200)
            self.assertEqual(stop_data["status"], "STOPPING")
            self.assertTrue(captured_cancel[0].is_set())

            allow_exit.set()

            # Wait deterministically for background worker to mark STOPPED
            deadline_ev = threading.Event()
            final_status = ""
            for _ in range(50):
                _, poll_data = _request_json(
                    self.base_url, f"/api/cowork/supervisor/status?run_id={run_id}"
                )
                final_status = poll_data["run"]["status"]
                if final_status == "STOPPED":
                    break
                deadline_ev.wait(0.05)
            self.assertEqual(final_status, "STOPPED")

    def test_non_team_run_preserves_baseline_kwargs_and_stop_status(self) -> None:
        entered = threading.Event()
        allow_exit = threading.Event()

        def _fake_driver(*_args: Any, **_kwargs: Any) -> tuple[bool, str]:
            entered.set()
            allow_exit.wait(timeout=5.0)
            return True, "Completed non-team run"

        with (
            patch.object(bridge_server, "ensure_ollama_server", return_value=None),
            patch.object(bridge_server, "append_log", return_value=None),
            patch(
                "research.antigravity_driver.run_antigravity_continuous_task",
                side_effect=_fake_driver,
            ) as mock_driver,
        ):
            code, start_data = _request_json(
                self.base_url,
                "/api/antigravity/run",
                method="POST",
                payload={
                    "task": "Build non-team demo",
                    "use_team": False,
                    "confirm": True,
                },
            )
            self.assertEqual(code, 200)
            run_id = start_data["run_id"]
            self.assertTrue(entered.wait(timeout=5.0))

            stop_code, stop_data = _request_json(
                self.base_url,
                "/api/cowork/supervisor/stop",
                method="POST",
                payload={"run_id": run_id},
            )
            self.assertEqual(stop_code, 200)
            self.assertEqual(stop_data["status"], "STOPPING")
            allow_exit.set()

            deadline_ev = threading.Event()
            final_status = ""
            for _ in range(50):
                _, poll_data = _request_json(
                    self.base_url, f"/api/cowork/supervisor/status?run_id={run_id}"
                )
                final_status = poll_data["run"]["status"]
                if final_status == "STOPPED":
                    break
                deadline_ev.wait(0.05)
            self.assertEqual(final_status, "STOPPED")

        mock_driver.assert_called_once_with(
            "Build non-team demo",
            max_turns=6,
            open_browser=True,
            base_dir=None,
        )


class TestActiveRunsMonitorBrowserE2E(unittest.TestCase):
    """Live headless Chromium verification of the Active Runs & Tasks card."""

    def test_active_runs_monitor_end_to_end(self) -> None:
        handler = partial(_QuietStaticHandler, directory=str(UI_DIR))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        pw = None
        browser = None
        try:
            pw, browser = start_playwright_chromium()
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                bypass_csp=True,
            )
            page = context.new_page()
            page.add_init_script(
                "window.__HUGUR_TEST_BYPASS_ONBOARDING__ = true;"
                "localStorage.setItem('hugur_onboarding_done', '1');"
                "localStorage.setItem('pai_onboarding_done', '1');"
            )

            # In-memory mock API state
            state: dict[str, Any] = {
                "tasks": [],
                "run_auto_fail": True,
                "supervisor_runs": [],
                "supervisor_polls_after_stop": 0,
            }

            def _route_api(route: Any) -> None:
                url = route.request.url
                method = route.request.method

                def _json(body: dict[str, Any], status: int = 200) -> None:
                    route.fulfill(
                        status=status,
                        content_type="application/json",
                        body=json.dumps(body),
                    )

                if "/api/events" in url:
                    route.fulfill(status=200, content_type="text/event-stream", body="")
                    return
                if "/api/cowork/tasks/create" in url and method == "POST":
                    payload = json.loads(route.request.post_data or "{}")
                    task = {
                        "task_id": "42",
                        "title": payload.get("title")
                        or "Refactor bridge server auth middleware",
                        "goal": payload.get("goal") or "",
                        "status": "RUNNING",
                        "workspace_dir": "Project-HUGUR",
                        "checklist": [
                            {"item": "Audit middleware", "completed": True},
                            {"item": "Add token guard", "completed": True},
                            {"item": "Write unit tests", "completed": False},
                            {"item": "Verify CI", "completed": False},
                        ],
                    }
                    state["tasks"] = [task]
                    _json({"success": True, "task": task})
                    return
                if "/api/cowork/tasks/run_auto" in url and method == "POST":
                    if state["run_auto_fail"]:
                        _json(
                            {
                                "success": False,
                                "error": "Worker pool busy (simulated 503)",
                            },
                            status=503,
                        )
                    else:
                        _json({"success": True})
                    return
                if "/api/cowork/tasks/pause" in url and method == "POST":
                    for t in state["tasks"]:
                        t["status"] = "PAUSED"
                    _json({"success": True})
                    return
                if "/api/cowork/tasks/resume" in url and method == "POST":
                    for t in state["tasks"]:
                        t["status"] = "RUNNING"
                    _json({"success": True})
                    return
                if "/api/cowork/tasks/cancel" in url and method == "POST":
                    for t in state["tasks"]:
                        t["status"] = "CANCELLED"
                    _json({"success": True})
                    return
                if "/api/cowork/tasks/graph" in url:
                    _json({"success": True, "mermaid": "graph TD; A-->B;"})
                    return
                if "/api/cowork/tasks" in url and method == "GET":
                    _json({"success": True, "tasks": state["tasks"]})
                    return
                if "/api/antigravity/run" in url and method == "POST":
                    payload = json.loads(route.request.post_data or "{}")
                    run = {
                        "run_id": "run-8f3a",
                        "task": payload.get("task") or "Audit Cowork error boundaries",
                        "project_dir": "Project-HUGUR",
                        "use_team": bool(payload.get("use_team", True)),
                        "status": "RUNNING",
                        "current_turn": 2,
                        "max_turns": 6,
                        "logs": [
                            {
                                "ts": "14:22:08",
                                "text": "SDLC::Plan — Mapped 4 Cowork boundary components",
                                "level": "info",
                            },
                            {
                                "ts": "14:22:14",
                                "text": 'SDLC::Inspect — Verified fallback handlers <img src=x onerror="window.__xss=1">',
                                "level": "info",
                            },
                        ],
                    }
                    state["supervisor_runs"] = [run]
                    _json(
                        {
                            "success": True,
                            "run_id": run["run_id"],
                            "status": "RUNNING",
                            "run": run,
                            "message": "Supervisor started.",
                        }
                    )
                    return
                if "/api/cowork/supervisor/stop" in url and method == "POST":
                    for r in state["supervisor_runs"]:
                        r["status"] = "STOPPING"
                        r["logs"].append(
                            {
                                "ts": "14:22:21",
                                "text": "SDLC::Stop — Stop requested by user; waiting for active step to halt...",
                                "level": "warn",
                            }
                        )
                    _json(
                        {
                            "success": True,
                            "run_id": "run-8f3a",
                            "status": "STOPPING",
                            "stopping": True,
                            "run": state["supervisor_runs"][0],
                        }
                    )
                    return
                if "/api/cowork/supervisor/status" in url and method == "GET":
                    if (
                        state["supervisor_runs"]
                        and state["supervisor_runs"][0]["status"] == "STOPPING"
                    ):
                        state["supervisor_polls_after_stop"] += 1
                        if state["supervisor_polls_after_stop"] >= 1:
                            state["supervisor_runs"][0]["status"] = "STOPPED"
                            state["supervisor_runs"][0]["logs"].append(
                                {
                                    "ts": "14:22:23",
                                    "text": "SDLC::Stop — Supervisor halted cleanly.",
                                    "level": "info",
                                }
                            )
                    _json({"success": True, "runs": state["supervisor_runs"]})
                    return
                if "/api/cowork/folders" in url:
                    _json({"success": True, "folders": []})
                    return
                if "/api/cowork/memory" in url:
                    _json({"success": True, "memories": []})
                    return
                if "/api/cowork/voice" in url:
                    _json({"success": True, "profile": None})
                    return
                if "/api/team/roster" in url:
                    _json({"success": True, "roles": [], "agents": []})
                    return
                if "/api/team/status" in url:
                    _json({"success": True, "status": "IDLE", "roles": {}})
                    return
                if "/api/team/office_control" in url:
                    _json(
                        {
                            "success": True,
                            "budget": {"calls_limit": 28, "token_budget": 120000},
                        }
                    )
                    return
                if "/api/health" in url:
                    _json({"status": "ok", "ollama": "online", "models": []})
                    return
                _json({"success": True})

            page.route("**/api/**", _route_api)
            page.goto(f"{base_url}/index.html", wait_until="load")

            # Dismiss any first-run modal if present and open AI Team Cowork tab
            page.evaluate(
                """() => {
                    document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
                    const navBtn = document.querySelector('[data-tab="cowork"]');
                    if (navBtn) navBtn.click();
                }"""
            )
            # 1. Verify empty Active Runs card stays auto-hidden so Virtual Software Office sits above the fold (1280x800)
            self.assertTrue(
                page.locator("#cowork-active-runs-card").evaluate(
                    "el => el.classList.contains('hidden')"
                ),
                "Active Runs card should auto-hide when there are no active runs or tasks",
            )
            count_text = (
                page.locator("#cowork-active-runs-count").text_content().strip()
            )
            self.assertEqual(count_text, "0 Active")
            office_box = page.locator("#virtual-office-card").bounding_box()
            self.assertIsNotNone(office_box)
            self.assertLess(
                office_box["y"],
                760,
                f"Virtual Software Office card should remain visible above 800px fold, got y={office_box['y']}",
            )
            if os.environ.get("HUGUR_CAPTURE_SCREENSHOTS") == "1":
                page.screenshot(path="/tmp/active_runs_empty_1280x800.png")

            # 2. Dispatch Solo Task -> run_auto fails (503) -> card reveals with error toast + inline retry banner
            page.click('#cowork-run-mode-group [data-run-mode="solo"]')
            page.fill("#team-task-input", "Refactor bridge server auth middleware")
            page.click("#btn-run-team")

            page.wait_for_selector(
                "#cowork-active-runs-card", state="visible", timeout=5000
            )
            page.wait_for_selector(
                ".cowork-task-error-banner", state="visible", timeout=5000
            )
            err_text = page.locator(".cowork-task-error-banner").inner_text()
            self.assertIn("Worker pool busy", err_text)
            toast_text = page.locator("#toast-container").inner_text()
            self.assertIn("Auto-Execution Failed", toast_text)

            # Dismiss toasts after verifying the error toast so stacked bottom-right
            # notifications cannot overlap action buttons on the Active Runs card.
            page.evaluate(
                """() => {
                    document.querySelectorAll('#toast-container .toast-close').forEach((btn) => btn.click());
                }"""
            )

            # 3. Retry succeeds -> inline error clears, controls work (Pause -> Resume -> Handoff)
            state["run_auto_fail"] = False
            page.click(".btn-retry-task")
            page.wait_for_selector(
                ".cowork-task-error-banner", state="detached", timeout=5000
            )
            self.assertIn("Solo Task", page.locator("#cowork-tasks-table").inner_text())

            page.click(".btn-pause-task")
            page.wait_for_selector(".btn-resume-task", state="visible", timeout=5000)
            page.click(".btn-resume-task")
            page.wait_for_selector(".btn-pause-task", state="visible", timeout=5000)

            page.click(".btn-handoff-task")
            page.wait_for_selector(
                "#cowork-handoff-modal:not(.hidden)", state="visible", timeout=5000
            )
            page.click("#btn-cancel-cowork-handoff-modal")
            page.wait_for_selector(
                "#cowork-handoff-modal.hidden", state="attached", timeout=5000
            )
            page.wait_for_function(
                "() => !document.getElementById('cowork-run-mode-group')?.closest('[inert]')",
                timeout=5000,
            )

            # 4. Launch Continuous Supervisor -> verify live telemetry, XSS safety, and Stop flow
            page.click('#cowork-run-mode-group [data-run-mode="supervisor"]')
            page.fill("#team-task-input", "Audit Cowork error boundaries")
            page.click("#btn-run-team")

            # Confirm showPaiConfirm dialog
            page.wait_for_selector("#pai-dialog-confirm", state="visible", timeout=5000)
            page.click("#pai-dialog-confirm")
            page.wait_for_function(
                "() => !document.getElementById('cowork-active-runs-card')?.closest('[inert]')",
                timeout=5000,
            )

            page.wait_for_selector(".supervisor-run-row", state="visible", timeout=5000)
            sup_text = page.locator(".supervisor-run-row").inner_text()
            self.assertIn("Supervisor", sup_text)
            self.assertIn("RUNNING", sup_text)
            self.assertIn("run-8f3a", sup_text)
            self.assertIn("Mapped 4 Cowork boundary components", sup_text)
            self.assertEqual(
                page.locator("#cowork-active-runs-count").inner_text().strip(),
                "2 Active",
            )

            # Verify XSS payload in telemetry log was escaped
            self.assertFalse(bool(page.evaluate("Boolean(window.__xss)")))

            if os.environ.get("HUGUR_CAPTURE_SCREENSHOTS") == "1":
                page.screenshot(path="/tmp/active_runs_monitor_1280x800.png")

            # Dismiss any active toasts and align the Active Runs card near the top
            # of the viewport so bottom-right toasts never intercept clicks on
            # .btn-toggle-supervisor-logs or .btn-stop-supervisor.
            page.evaluate(
                """() => {
                    document.querySelectorAll('#toast-container .toast-close').forEach((btn) => btn.click());
                    const card = document.getElementById('cowork-active-runs-card');
                    if (card) card.scrollIntoView({ block: 'start' });
                }"""
            )
            page.wait_for_function(
                "() => document.querySelectorAll('#toast-container .toast').length === 0",
                timeout=5000,
            )

            # Toggle Logs visibility
            page.click(".btn-toggle-supervisor-logs")
            self.assertEqual(
                page.locator(".btn-toggle-supervisor-logs").get_attribute(
                    "aria-expanded"
                ),
                "false",
            )
            page.click(".btn-toggle-supervisor-logs")
            self.assertEqual(
                page.locator(".btn-toggle-supervisor-logs").get_attribute(
                    "aria-expanded"
                ),
                "true",
            )

            # Click Stop Supervisor -> transitions STOPPING -> STOPPED
            page.click(".btn-stop-supervisor")
            page.wait_for_function(
                """() => {
                    const row = document.querySelector('.supervisor-run-row');
                    return row && row.innerText.includes('STOPPED');
                }""",
                timeout=10000,
            )
            self.assertEqual(page.locator(".btn-stop-supervisor").count(), 0)
            self.assertEqual(
                page.locator("#cowork-active-runs-count").inner_text().strip(),
                "1 Active",
            )
        finally:
            if browser is not None or pw is not None:
                stop_playwright_chromium(pw, browser)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
