"""
Automated static and headless Chromium tests for Virtual Software Office
plain-language copy, FIPA performative formatting, shared runBridgeAction
error handling, and offline panel recovery.
"""

import json
import os
import re
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
APP_JS = UI_DIR / "app.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _OfficeMockState:
    def __init__(self):
        self.fail_control_plane = False
        self.fail_mutations = False
        self.mutation_delay_sec = 0.0
        self.mutation_requests = []
        self.tickets = [
            {
                "ticket_id": "T-101",
                "status": "in_progress",
                "title": "Verify bridge offline recovery",
                "assignee_role": "senior_developer",
            }
        ]
        self.routines = [
            {
                "id": "RT-1",
                "status": "active",
                "title": "Hourly QA Smoke Check",
                "assignee_role": "qa_engineer",
                "cadence": "hourly",
                "require_workspace_activity": True,
            }
        ]
        self.para_memory = {
            "layers": {
                "projects": [
                    {
                        "name": "architecture",
                        "preview": "Bridge retries use exponential backoff",
                    }
                ],
                "areas": [],
                "resources": [],
                "daily": [],
            }
        }


def _make_handler(state: _OfficeMockState):
    class _Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

        def log_message(self, format, *args):
            pass

        def _send_json(self, payload, status=200):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, X-HUGUR-Token, X-PAI-Token",
            )
            self.end_headers()

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                return super().do_GET()

            if path == "/api/health":
                return self._send_json({"status": "ok", "version": "1.5.4-beta.2"})
            if path == "/api/models":
                return self._send_json({"models": [], "active": "qwen2.5:7b"})
            if path == "/api/projects":
                return self._send_json({"projects": [], "active": ""})
            if path == "/api/team/office_control":
                if state.fail_control_plane:
                    return self._send_json(
                        {"success": False, "error": "Local bridge offline"}, status=500
                    )
                return self._send_json(
                    {
                        "success": True,
                        "tickets": {"tickets": state.tickets},
                        "routines": state.routines,
                        "para_memory": state.para_memory,
                        "budget": {
                            "calls_used": 12,
                            "calls_limit": 28,
                            "tokens_est": 48000,
                            "token_budget": 120000,
                        },
                    }
                )
            if path == "/api/team/status":
                return self._send_json(
                    {
                        "success": True,
                        "status": "RUNNING",
                        "progress": 45,
                        "active_role": "project_manager",
                        "execution_policy": {
                            "mode": "sequential_ram_safe",
                            "avail_ram_mb": 8192,
                            "cloud_fallback_available": False,
                            "reason": "Runs one local specialist at a time to protect host memory",
                        },
                        "budget": {
                            "calls_used": 12,
                            "calls_limit": 28,
                            "tokens_est": 48000,
                            "token_budget": 120000,
                        },
                        "current_handoff": {
                            "from_role": "project_manager",
                            "to_role": "senior_developer",
                            "performative": "HANDOFF",
                            "label": "Add bridge error recovery",
                        },
                        "roles": {
                            "project_manager": {
                                "status": "ACTIVE",
                                "progress": 60,
                                "current_task": "Specifying bridge fallback",
                            },
                            "senior_developer": {
                                "status": "RUNNING",
                                "progress": 40,
                                "current_task": "Implementing retry loop",
                            },
                        },
                    }
                )
            if path == "/api/cowork/tasks":
                return self._send_json(
                    {
                        "success": True,
                        "tasks": [
                            {
                                "task_id": "task-1",
                                "title": "Audit bridge resilience",
                                "goal": "Verify error toasts on task actions",
                                "status": "RUNNING",
                                "checklist": [
                                    {"completed": True},
                                    {"completed": False},
                                ],
                            },
                            {
                                "task_id": "task-2",
                                "title": "Paused background check",
                                "goal": "Verify resume error handling",
                                "status": "PAUSED",
                                "checklist": [],
                            },
                        ],
                    }
                )
            return self._send_json({"success": True})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                body = {}
            state.mutation_requests.append((path, body))
            if state.mutation_delay_sec > 0:
                time.sleep(state.mutation_delay_sec)
            if state.fail_mutations:
                return self._send_json(
                    {"success": False, "error": "Simulated bridge 500 error"},
                    status=500,
                )
            if path == "/api/team/ticket":
                return self._send_json(
                    {"success": True, "tickets": {"tickets": state.tickets}}
                )
            if path == "/api/team/routine" and body.get("action") == "trigger_check":
                return self._send_json(
                    {
                        "success": True,
                        "allowed": True,
                        "reason": "Routine due — ready to execute.",
                    }
                )
            return self._send_json({"success": True})

    return _Handler


class TestOfficePlainCopyAndBridge(unittest.TestCase):
    def test_static_plain_language_copy_no_jargon(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        # Strip HTML comments so only user-facing markup/attributes are checked
        html_no_comments = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)

        self.assertIn("One-at-a-Time (Memory-Safe)", html_no_comments)
        self.assertNotIn("Sequential RAM-Safe", html_no_comments)
        self.assertNotIn("NEXUS-Sprint:", html_no_comments)
        self.assertNotIn("NEXUS-Micro:", html_no_comments)
        self.assertNotIn("Paperclip lifecycle hold", html_no_comments)
        self.assertNotIn("HUG-*", html_no_comments)
        self.assertIn('title="Pause or resume this specialist desk"', html_no_comments)

        # All 8 workflow runbook option values must be preserved
        for val in (
            "auto",
            "startup_mvp",
            "frontend_ui_craft",
            "backend_architecture",
            "security_hardening",
            "bug_fix_micro",
            "game_simulation",
            "research_strategy",
        ):
            self.assertIn(f'<option value="{val}">', html_no_comments)

        app_js = read_all_ui_modules_source()
        self.assertNotIn('"PARA memory category"', app_js)
        self.assertNotIn('"PARA memory topic"', app_js)
        self.assertNotIn('"PARA memory content"', app_js)
        self.assertIn('"Team memory category"', app_js)
        self.assertIn('"Team memory topic"', app_js)
        self.assertIn('"Team memory content"', app_js)
        self.assertNotIn("Sequential RAM-Safe", app_js)
        self.assertNotIn("HUG-*", app_js)

    @unittest.skipUnless(
        HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS, "Playwright not installed"
    )
    def test_browser_plain_copy_mutations_and_offline_recovery(self):
        state = _OfficeMockState()
        server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                page.route(
                    "http://127.0.0.1:8765/**",
                    lambda route: route.continue_(
                        url=route.request.url.replace(
                            "http://127.0.0.1:8765", f"http://127.0.0.1:{port}"
                        )
                    ),
                )
                page.goto(
                    f"http://127.0.0.1:{port}/index.html", wait_until="domcontentloaded"
                )
                page.wait_for_function("typeof window.runBridgeAction === 'function'")

                # Switch to Virtual Software Office (Cowork) view
                page.click("#nav-cowork-team")
                page.wait_for_selector("#office-policy-pill", state="visible")

                # 1. Plain-language labels check
                pill_text = page.locator("#office-policy-pill").inner_text().strip()
                pill_title = (
                    page.locator("#office-policy-pill").get_attribute("title") or ""
                )
                self.assertIn("One-at-a-Time (Memory-Safe)", pill_text)
                self.assertNotIn("Sequential RAM-Safe", pill_text)
                self.assertIn("memory", pill_title.lower())

                pause_title = (
                    page.locator("#btn-office-toggle-pause").get_attribute("title")
                    or ""
                )
                self.assertEqual(pause_title, "Pause or resume this specialist desk")

                # Open advanced options and check workflow runbook options
                page.click("#cowork-advanced-toggle")
                options = page.eval_on_selector_all(
                    "#team-runbook-select option",
                    "els => els.map(e => ({ value: e.value, text: e.textContent.trim() }))",
                )
                self.assertEqual(len(options), 8)
                for opt in options:
                    self.assertNotIn("NEXUS-Sprint", opt["text"])
                    self.assertNotIn("NEXUS-Micro", opt["text"])

                # 2. Performative label helper + renderOfficeWires + renderTeamMessages
                mapping = page.evaluate(
                    """() => ({
                        HANDOFF: window.formatPerformativeLabel('HANDOFF'),
                        INFORM: window.formatPerformativeLabel('INFORM'),
                        REQUEST: window.formatPerformativeLabel('REQUEST'),
                        PROPOSE: window.formatPerformativeLabel('PROPOSE'),
                        ACCEPT_PROPOSAL: window.formatPerformativeLabel('ACCEPT_PROPOSAL'),
                        REJECT_PROPOSAL: window.formatPerformativeLabel('REJECT_PROPOSAL'),
                        FAILURE: window.formatPerformativeLabel('FAILURE'),
                    })"""
                )
                self.assertEqual(
                    mapping,
                    {
                        "HANDOFF": "Handed off",
                        "INFORM": "Update",
                        "REQUEST": "Request",
                        "PROPOSE": "Proposal",
                        "ACCEPT_PROPOSAL": "Approved",
                        "REJECT_PROPOSAL": "Declined",
                        "FAILURE": "Blocked",
                    },
                )

                # Render office status with active handoff & team messages
                page.evaluate(
                    """async () => {
                        await fetchOfficeStatusOnce('', '', false);
                        renderTeamMessages([
                            { id: 'm1', sender: 'PM', recipient: 'DEV', performative: 'INFORM', content: 'Spec approved' },
                            { id: 'm2', sender: 'QA', recipient: 'DEV', performative: 'FAILURE', content: 'Smoke test failed' }
                        ], 'run-test-1');
                    }"""
                )
                page.wait_for_selector(
                    "#office-handoff-chip:not(.hidden)", timeout=3000
                )
                chip_info = page.evaluate(
                    """() => {
                        const el = document.getElementById('office-handoff-chip');
                        return {
                            text: el ? el.textContent.trim() : '',
                            perf: el ? el.getAttribute('data-performative') : '',
                            title: el ? el.getAttribute('title') : '',
                            hidden: el ? el.classList.contains('hidden') : true,
                        };
                    }"""
                )
                self.assertFalse(chip_info["hidden"])
                self.assertEqual(
                    chip_info["text"],
                    "PM -> DEV · Handed off: Add bridge error recovery",
                )
                self.assertEqual(chip_info["perf"], "HANDOFF")
                self.assertIn("HANDOFF", chip_info["title"])

                badges = page.eval_on_selector_all(
                    "#team-activity-feed .fipa-badge",
                    "els => els.map(e => ({ text: e.textContent.trim(), perf: e.getAttribute('data-performative'), title: e.getAttribute('title') }))",
                )
                self.assertEqual(len(badges), 2)
                self.assertEqual(badges[0]["text"], "Update")
                self.assertEqual(badges[0]["perf"], "INFORM")
                self.assertIn("INFORM", badges[0]["title"])
                self.assertEqual(badges[1]["text"], "Blocked")
                self.assertEqual(badges[1]["perf"], "FAILURE")

                # 3. Load office control plane successfully first, then test mutation failures
                page.evaluate("() => fetchOfficeControlPlane()")
                page.wait_for_selector("#office-ticket-board .office-ticket-row")

                state.fail_mutations = True
                state.mutation_delay_sec = 0.15

                def assert_mutation_failure(trigger_fn, btn_selector, expected_busy):
                    page.evaluate(
                        "() => { document.querySelectorAll('.toast .toast-close').forEach(b => b.click()); }"
                    )
                    orig_text = page.locator(btn_selector).inner_text().strip()
                    trigger_fn()
                    # Observe busy state while request is in flight
                    page.wait_for_function(
                        "([sel, busy]) => { const b = document.querySelector(sel); return b && b.disabled && b.textContent.trim() === busy; }",
                        arg=[btn_selector, expected_busy],
                        timeout=3000,
                    )
                    # Wait for request to settle, button to restore, and error toast to appear
                    page.wait_for_function(
                        "([sel, orig]) => { const b = document.querySelector(sel); return b && !b.disabled && b.textContent.trim() === orig; }",
                        arg=[btn_selector, orig_text],
                        timeout=5000,
                    )
                    toast_text = page.locator(".toast.toast-error").last.inner_text()
                    self.assertIn("Simulated bridge 500 error", toast_text)

                # Test budget raise failure
                assert_mutation_failure(
                    lambda: page.click("#btn-office-raise-budget"),
                    "#btn-office-raise-budget",
                    "Updating...",
                )
                # Test desk pause failure
                assert_mutation_failure(
                    lambda: page.click("#btn-office-toggle-pause"),
                    "#btn-office-toggle-pause",
                    "Pausing...",
                )
                # Test ticket create failure
                page.fill("#ticket-new-title", "Handle offline queue")
                assert_mutation_failure(
                    lambda: page.click("#btn-add-ticket"),
                    "#btn-add-ticket",
                    "Adding...",
                )
                # Test routine create, toggle, check failures
                page.click("#office-ctrl-tab-routines")
                page.fill("#routine-new-title", "Nightly audit")
                assert_mutation_failure(
                    lambda: page.click("#btn-add-routine"),
                    "#btn-add-routine",
                    "Adding...",
                )
                assert_mutation_failure(
                    lambda: page.click("[data-toggle-routine='RT-1']"),
                    "[data-toggle-routine='RT-1']",
                    "Updating...",
                )
                assert_mutation_failure(
                    lambda: page.click("[data-check-routine='RT-1']"),
                    "[data-check-routine='RT-1']",
                    "Checking...",
                )
                # Team memory pane is now a compact read-only summary linking to the Cowork Context Hub
                page.click("#office-ctrl-tab-para")
                self.assertEqual(page.locator("#para-new-content").count(), 0)
                self.assertEqual(page.locator("#btn-add-para").count(), 0)
                self.assertTrue(page.locator("#btn-open-team-memory-hub").is_visible())

                # Test Cowork task actions (pause, resume, cancel, complete) failure handling
                page.evaluate(
                    """() => {
                        if (!document.getElementById('cowork-tasks-table')) {
                            const div = document.createElement('div');
                            div.id = 'cowork-tasks-table';
                            document.body.appendChild(div);
                        }
                        return loadCoworkData();
                    }"""
                )
                page.wait_for_selector(".btn-pause-task", state="attached")
                for sel, busy in (
                    (".btn-pause-task", "Pausing..."),
                    (".btn-resume-task", "Resuming..."),
                    (".btn-cancel-task[data-id='task-1']", "Cancelling..."),
                    (".btn-complete-task", "Completing..."),
                ):
                    assert_mutation_failure(
                        lambda s=sel: page.evaluate(
                            "s => document.querySelector(s).click()", s
                        ),
                        sel,
                        busy,
                    )
                page.evaluate(
                    "() => { document.getElementById('cowork-tasks-table')?.remove(); }"
                )

                # 4. Offline control-plane recovery
                page.click("#office-ctrl-tab-tickets")
                state.fail_control_plane = True
                state.mutation_delay_sec = 0.0
                page.evaluate("() => fetchOfficeControlPlane()")

                for pane_id in (
                    "#office-ticket-board",
                    "#office-routines-list",
                    "#office-para-list",
                ):
                    err_count = page.locator(
                        f"{pane_id} .bridge-inline-error[role='alert']"
                    ).count()
                    retry_count = page.locator(
                        f"{pane_id} .bridge-inline-retry-btn"
                    ).count()
                    self.assertEqual(
                        err_count, 1, f"Expected inline error in {pane_id}"
                    )
                    self.assertEqual(
                        retry_count, 1, f"Expected Retry button in {pane_id}"
                    )

                registered = page.evaluate(
                    "() => window.BridgeConnectionStore.failedPanels.has('office-control')"
                )
                self.assertTrue(registered)

                # Trigger one budget error toast so screenshot shows both inline Retry alert and error toast
                page.evaluate(
                    "() => { document.querySelectorAll('.toast .toast-close').forEach(b => b.click()); }"
                )
                page.click("#btn-office-raise-budget")
                page.wait_for_selector(".toast.toast-error")
                page.locator("#office-control-card").scroll_into_view_if_needed()
                page.screenshot(
                    path="/tmp/virtual-office-error-recovery.png", full_page=False
                )

                # Restore bridge and click Retry -> verify recovery
                state.fail_control_plane = False
                state.fail_mutations = False
                page.click("#office-ticket-board .bridge-inline-retry-btn")
                page.wait_for_selector("#office-ticket-board .office-ticket-row")

                still_registered = page.evaluate(
                    "() => window.BridgeConnectionStore.failedPanels.has('office-control')"
                )
                self.assertFalse(still_registered)
                for pane_id in (
                    "#office-ticket-board",
                    "#office-routines-list",
                    "#office-para-list",
                ):
                    self.assertEqual(
                        page.locator(f"{pane_id} .bridge-inline-error").count(), 0
                    )

                page.evaluate(
                    "() => { document.querySelectorAll('.toast .toast-close').forEach(b => b.click()); }"
                )
                page.locator("#cowork-run-composer").scroll_into_view_if_needed()
                page.screenshot(
                    path="/tmp/virtual-office-recovered.png", full_page=False
                )

                browser.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
