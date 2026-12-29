"""Unit, bridge HTTP, and live Playwright E2E tests for Virtual Office catalog pagination and desk removal."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
UI_DIR = REPO_ROOT / "desktop" / "ui"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from desktop import bridge_server  # noqa: E402
from research import office_control_plane  # noqa: E402
from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)

REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"


def _build_165_mock_catalog() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    divisions = ["engineering", "design", "security", "testing", "product"]
    agents: list[dict[str, Any]] = [
        {
            "id": "security-auditor",
            "short_alias": "security-auditor",
            "name": "Security Auditor",
            "division": "security",
            "description": "Audits authentication, CSP, and dependency supply-chain risks.",
            "skills": ["security", "audit"],
            "tags": ["security", "csp"],
        }
    ]
    for i in range(1, 165):
        div = divisions[i % len(divisions)]
        slug = f"{div}-specialist-{i:03d}"
        agents.append(
            {
                "id": slug,
                "short_alias": slug,
                "name": f"{div.title()} Specialist {i:03d}",
                "division": div,
                "description": f"Specialized {div} engineer #{i:03d} for Virtual Office tasks.",
                "skills": [div, f"skill_{i:03d}"],
                "tags": [div, "specialist"],
            }
        )
    div_counts = {d: sum(1 for a in agents if a["division"] == d) for d in divisions}
    return agents, [{"division": d, "count": div_counts[d]} for d in divisions]


class TestOfficeControlPlaneRemoveAgent(unittest.TestCase):
    """Unit tests and negative controls for bridge_server._remove_office_agent."""

    def test_remove_custom_agent_and_reassign_orphaned_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cp = office_control_plane.OfficeControlPlane(office_dir=Path(td))
            res_lead = cp.hire_or_update_agent(
                role="security_auditor",
                title="Security Auditor",
                charter="Audit auth and trust boundaries.",
                reports_to="project_manager",
                desired_skills=["security", "audit"],
            )
            self.assertTrue(res_lead["success"])
            res_child = cp.hire_or_update_agent(
                role="csp_reviewer",
                title="CSP Reviewer",
                charter="Verify WebView CSP headers.",
                reports_to="security_auditor",
                desired_skills=["csp"],
            )
            self.assertTrue(res_child["success"])

            res_remove = bridge_server._remove_office_agent(cp, "security_auditor")
            self.assertTrue(res_remove["success"])
            self.assertEqual(res_remove["agent"]["role"], "security_auditor")
            self.assertEqual(res_remove["reassigned_reports"], ["csp_reviewer"])

            reloaded = cp.load_org_roster()
            self.assertNotIn("security_auditor", reloaded)
            self.assertIn("csp_reviewer", reloaded)
            self.assertEqual(reloaded["csp_reviewer"]["reports_to"], "project_manager")

            raw_disk = json.loads(cp.org_file.read_text(encoding="utf-8"))
            self.assertNotIn("security_auditor", raw_disk)
            self.assertEqual(raw_disk["csp_reviewer"]["reports_to"], "project_manager")

    def test_remove_blocks_built_in_core_roles_and_invalid_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cp = office_control_plane.OfficeControlPlane(office_dir=Path(td))
            cp.hire_or_update_agent(
                role="custom_helper",
                title="Custom Helper",
                charter="Assist with checks.",
            )
            before_text = cp.org_file.read_text(encoding="utf-8")

            for core_role in office_control_plane.default_org_roster():
                res = bridge_server._remove_office_agent(cp, core_role)
                self.assertFalse(
                    res["success"], f"Core role {core_role} must not be removable"
                )
                self.assertIn("core role", res["error"].lower())

            for bad_role in ("", "unknown_role", "../evil", "bad role!"):
                res = bridge_server._remove_office_agent(cp, bad_role)
                self.assertFalse(res["success"])

            self.assertEqual(cp.org_file.read_text(encoding="utf-8"), before_text)


class TestBridgeTeamHireRemoveEndpoint(unittest.TestCase):
    """HTTP tests for POST /api/team/hire action='remove' on PAIBridgeHandler."""

    def _post_json(
        self, port: int, token: str, path: str, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            body = json.dumps(payload).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "X-PAI-Token": token,
                "Origin": f"http://127.0.0.1:{port}",
            }
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_remove_core_400_working_409_paused_200(self) -> None:
        token = "test-office-remove-token"
        with tempfile.TemporaryDirectory() as td:
            cp = office_control_plane.OfficeControlPlane(office_dir=Path(td))
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            orig_runs = dict(bridge_server._TEAM_RUNS)
            orig_latest = bridge_server._TEAM_LATEST_RUN_ID
            try:
                with (
                    mock.patch.object(bridge_server, "PAI_BRIDGE_TOKEN", token),
                    mock.patch.object(bridge_server, "HUGUR_BRIDGE_TOKEN", token),
                    mock.patch.object(bridge_server, "_office_control", cp),
                ):
                    # Hire a custom specialist
                    st_hire, d_hire = self._post_json(
                        port,
                        token,
                        "/api/team/hire",
                        {
                            "action": "hire",
                            "role": "security_auditor",
                            "title": "Security Auditor",
                            "charter": "Audit CSP and auth.",
                            "reports_to": "project_manager",
                            "desired_skills": ["security", "csp"],
                        },
                    )
                    self.assertEqual(st_hire, 200)
                    self.assertTrue(d_hire["success"])
                    self.assertIn("security_auditor", d_hire["org_chart"])

                    # Negative control: built-in core role returns HTTP 400 and leaves org_chart.json unchanged
                    before_org = cp.org_file.read_text(encoding="utf-8")
                    st_core, d_core = self._post_json(
                        port,
                        token,
                        "/api/team/hire",
                        {"action": "remove", "role": "project_manager"},
                    )
                    self.assertEqual(st_core, 400)
                    self.assertFalse(d_core["success"])
                    self.assertEqual(
                        cp.org_file.read_text(encoding="utf-8"), before_org
                    )

                    # Negative control: currently working custom role returns HTTP 409 until paused
                    with bridge_server._TEAM_RUNS_LOCK:
                        bridge_server._TEAM_LATEST_RUN_ID = "run-working-test"
                        bridge_server._TEAM_RUNS["run-working-test"] = {
                            "run_id": "run-working-test",
                            "status": "RUNNING",
                            "active_role": "security_auditor",
                            "roles": {
                                "project_manager": {
                                    "status": "WAITING",
                                    "custom": False,
                                },
                                "security_auditor": {
                                    "role": "security_auditor",
                                    "status": "WORKING",
                                    "lifecycle_state": "ready",
                                    "custom": True,
                                },
                            },
                            "org_chart": cp.load_org_roster(),
                        }

                    st_working, d_working = self._post_json(
                        port,
                        token,
                        "/api/team/hire",
                        {"action": "remove", "role": "security_auditor"},
                    )
                    self.assertEqual(st_working, 409)
                    self.assertFalse(d_working["success"])
                    self.assertIn("pause", d_working["error"].lower())

                    # Pause the working role, then removal succeeds with HTTP 200
                    st_pause, d_pause = self._post_json(
                        port,
                        token,
                        "/api/team/hire",
                        {"action": "pause", "role": "security_auditor"},
                    )
                    self.assertEqual(st_pause, 200)
                    self.assertTrue(d_pause["success"])

                    st_rem, d_rem = self._post_json(
                        port,
                        token,
                        "/api/team/hire",
                        {"action": "remove", "role": "security_auditor"},
                    )
                    self.assertEqual(st_rem, 200)
                    self.assertTrue(d_rem["success"])
                    self.assertNotIn("security_auditor", d_rem["org_chart"])
                    self.assertNotIn("security_auditor", cp.load_org_roster())
            finally:
                with bridge_server._TEAM_RUNS_LOCK:
                    bridge_server._TEAM_RUNS.clear()
                    bridge_server._TEAM_RUNS.update(orig_runs)
                    bridge_server._TEAM_LATEST_RUN_ID = orig_latest
                server.shutdown()
                server.server_close()


class _MockOfficePaginationAndRemovalServer:
    """Stateful mock bridge server for live Playwright verification of 165-role pagination and desk removal."""

    def __init__(self) -> None:
        self.agents, self.divisions = _build_165_mock_catalog()
        self.org_chart: dict[str, dict[str, Any]] = (
            office_control_plane.default_org_roster()
        )
        self.org_chart["security_auditor"] = {
            "role": "security_auditor",
            "title": "Security Auditor",
            "badge": "SA",
            "reports_to": "project_manager",
            "charter": "Audits authentication, CSP, and dependency supply-chain risks.",
            "desired_skills": ["security", "audit"],
            "lifecycle_state": "ready",
            "custom": True,
        }
        self.hire_requests: list[dict[str, Any]] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _build_roles_map(self) -> dict[str, dict[str, Any]]:
        roles: dict[str, dict[str, Any]] = {}
        for rid, cfg in self.org_chart.items():
            lifecycle = str(cfg.get("lifecycle_state") or "ready")
            roles[rid] = {
                "role": rid,
                "title": cfg.get("title") or rid,
                "badge": cfg.get("badge") or rid[:2].upper(),
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": "auto",
                "actual_model_used": "",
                "current_task": "Ready on office floor",
                "thoughts": [],
                "artifacts": [],
                "reports_to": cfg.get("reports_to"),
                "charter": cfg.get("charter") or "",
                "desired_skills": list(cfg.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": bool(cfg.get("custom")),
            }
        return roles

    def _make_handler(self) -> type[SimpleHTTPRequestHandler]:
        parent = self

        class _Handler(SimpleHTTPRequestHandler):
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
                        self._send_json(
                            {"success": True, "all_ready": True, "checks": []}
                        )
                        return
                    if path == "/api/models":
                        self._send_json(
                            {"success": True, "models": [], "installed": []}
                        )
                        return
                    if path == "/api/cloud/models":
                        self._send_json(
                            {"success": True, "models": [], "providers": {}}
                        )
                        return
                    if path == "/api/agents/catalog":
                        self._send_json(
                            {
                                "success": True,
                                "agents": parent.agents,
                                "divisions": parent.divisions,
                            }
                        )
                        return
                    if path == "/api/team/status":
                        self._send_json(
                            {
                                "success": True,
                                "run_id": "",
                                "status": "IDLE",
                                "overall_progress_pct": 0,
                                "active_role": "project_manager",
                                "roles": parent._build_roles_map(),
                                "org_chart": parent.org_chart,
                                "budget": {
                                    "calls_used": 0,
                                    "calls_limit": 28,
                                    "est_tokens": 0,
                                    "token_budget": 120000,
                                    "status": "ok",
                                },
                                "office_control": {
                                    "org_chart": parent.org_chart,
                                    "budget": {
                                        "calls_used": 0,
                                        "calls_limit": 28,
                                        "est_tokens": 0,
                                        "token_budget": 120000,
                                        "status": "ok",
                                    },
                                },
                            }
                        )
                        return
                    if path == "/api/team/office_control":
                        self._send_json(
                            {
                                "success": True,
                                "org_chart": parent.org_chart,
                                "budget": {
                                    "calls_used": 0,
                                    "calls_limit": 28,
                                    "est_tokens": 0,
                                    "token_budget": 120000,
                                    "status": "ok",
                                },
                                "routines": [],
                                "para_memory": {"counts": {}, "entries": []},
                            }
                        )
                        return
                    if path == "/api/team/roster":
                        self._send_json(
                            {
                                "success": True,
                                "roster": list(parent.org_chart.values()),
                                "org_chart": parent.org_chart,
                                "available_models": [],
                            }
                        )
                        return
                    self._send_json({"success": True, "data": {}})
                    return
                super().do_GET()

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8") or "{}")
                if path == "/api/team/hire":
                    parent.hire_requests.append(body)
                    action = str(body.get("action") or "hire").strip().lower()
                    role = str(body.get("role") or "").strip().lower()
                    if action == "remove":
                        if role not in parent.org_chart or not parent.org_chart[
                            role
                        ].get("custom"):
                            self._send_json(
                                {
                                    "success": False,
                                    "error": f"Built-in core role '{role}' cannot be removed.",
                                },
                                status=400,
                            )
                            return
                        removed = parent.org_chart.pop(role)
                        self._send_json(
                            {
                                "success": True,
                                "agent": removed,
                                "org_chart": parent.org_chart,
                            }
                        )
                        return
                    if action == "hire":
                        entry = {
                            "role": role,
                            "title": str(body.get("title") or role),
                            "badge": role[:2].upper(),
                            "reports_to": str(
                                body.get("reports_to") or "project_manager"
                            ),
                            "charter": str(body.get("charter") or ""),
                            "desired_skills": list(body.get("desired_skills") or []),
                            "lifecycle_state": "ready",
                            "custom": True,
                        }
                        parent.org_chart[role] = entry
                        self._send_json(
                            {
                                "success": True,
                                "agent": entry,
                                "org_chart": parent.org_chart,
                            }
                        )
                        return
                self._send_json({"success": True})

        return _Handler


class TestOfficeCatalogPaginationAndRemovalE2E(unittest.TestCase):
    """Live Chromium E2E tests for 165-role catalog pagination, inline desk removal, and Undo toast."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._server = _MockOfficePaginationAndRemovalServer()
        cls._server.start()
        cls._pw, cls._browser = start_playwright_chromium()
        cls._context = cls._browser.new_context(viewport={"width": 1280, "height": 900})
        cls.page = cls._context.new_page()
        cls.page.add_init_script(
            """
            window.__confirmCalls = 0;
            window.confirm = () => { window.__confirmCalls += 1; return true; };
            try {
              localStorage.setItem('hugur_onboarding_completed', '1');
              localStorage.setItem('pai_onboarding_completed', '1');
            } catch (_) {}
            """
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls._server.port}/index.html", wait_until="load"
        )
        cls.page.wait_for_function(
            "() => typeof renderHireCatalogResults === 'function'"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls._context.close()
        finally:
            stop_playwright_chromium(cls._pw, cls._browser)
            cls._server.stop()

    def test_pagination_165_roles_and_inline_desk_removal_with_undo(self) -> None:
        page = self.page
        save_shots = os.environ.get("SAVE_OFFICE_SCREENSHOTS", "").strip() == "1"

        # Navigate to AI Team Cowork view and ensure office status & agency catalog are loaded
        page.evaluate(
            """() => {
              const ov = document.getElementById('startup-resource-overlay');
              if (ov) ov.style.display = 'none';
            }"""
        )
        page.click("#nav-cowork-team")
        page.wait_for_selector("#btn-office-hire-agent", state="visible", timeout=10000)
        page.evaluate(
            """async () => {
              await loadAgencyCatalog(true);
              await fetchOfficeStatusOnce('', '');
              renderAgencyDirectory();
            }"""
        )
        page.wait_for_selector(
            '.office-desk-card[data-office-role="security_auditor"]', timeout=10000
        )

        # 1. Open inline hire drawer and verify 60 of 165 count, dynamic placeholder, and incremental loading
        page.click("#btn-office-hire-agent")
        page.wait_for_selector("#hire-catalog-results:not(.hidden)")

        placeholder = page.get_attribute("#hire-catalog-search", "placeholder") or ""
        self.assertIn("165 catalog roles", placeholder)
        self.assertEqual(
            (page.text_content("#hire-catalog-meta") or "").strip(),
            "Showing 60 of 165 roles",
        )
        self.assertEqual(
            page.locator('#hire-catalog-results [role="option"]').count(), 60
        )
        load_more_text_1 = (
            page.text_content("#btn-hire-catalog-load-more") or ""
        ).strip()
        self.assertIn("Load 60 more roles", load_more_text_1)
        self.assertIn("105 remaining", load_more_text_1)

        # Select custom specialist desk and open inline removal confirmation bar for screenshot/verification
        page.click('.office-desk-card[data-office-role="security_auditor"]')
        self.assertFalse(
            page.locator("#btn-office-remove-agent").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        page.click("#btn-office-remove-agent")
        page.wait_for_selector("#office-remove-confirm-bar:not(.hidden)")
        confirm_msg = (page.text_content("#office-remove-confirm-text") or "").strip()
        self.assertIn("Remove Security Auditor from the office floor?", confirm_msg)

        if save_shots:
            page.locator("#office-hire-drawer").scroll_into_view_if_needed()
            page.screenshot(
                path="/tmp/office_pagination_and_remove_confirm.png", full_page=False
            )
            page.locator("#office-role-inspector").scroll_into_view_if_needed()
            page.screenshot(
                path="/tmp/office_role_inspector_remove_confirm.png", full_page=False
            )

        # Cancel inline confirmation via Escape and verify no removal occurred
        page.keyboard.press("Escape")
        self.assertTrue(
            page.locator("#office-remove-confirm-bar").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # Load page 2 (120 of 165) and page 3 (165 of 165)
        page.click("#btn-hire-catalog-load-more")
        self.assertEqual(
            page.locator('#hire-catalog-results [role="option"]').count(), 120
        )
        self.assertEqual(
            (page.text_content("#hire-catalog-meta") or "").strip(),
            "Showing 120 of 165 roles",
        )
        self.assertIn(
            "45 remaining",
            (page.text_content("#btn-hire-catalog-load-more") or "").strip(),
        )

        page.click("#btn-hire-catalog-load-more")
        self.assertEqual(
            page.locator('#hire-catalog-results [role="option"]').count(), 165
        )
        self.assertEqual(
            (page.text_content("#hire-catalog-meta") or "").strip(),
            "Showing 165 of 165 roles",
        )
        self.assertTrue(
            page.locator("#hire-catalog-footer").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # Keyboard navigation works across all 165 loaded options (End -> last item, Home -> first item, ArrowDown)
        page.locator('#hire-catalog-results [role="option"]').first.focus()
        page.keyboard.press("End")
        last_idx = page.evaluate(
            """() => {
              const opts = Array.from(document.querySelectorAll('#hire-catalog-results [role="option"]'));
              return opts.indexOf(document.activeElement);
            }"""
        )
        self.assertEqual(last_idx, 164)
        page.keyboard.press("Home")
        first_idx = page.evaluate(
            """() => {
              const opts = Array.from(document.querySelectorAll('#hire-catalog-results [role="option"]'));
              return opts.indexOf(document.activeElement);
            }"""
        )
        self.assertEqual(first_idx, 0)
        page.keyboard.press("ArrowDown")
        second_idx = page.evaluate(
            """() => {
              const opts = Array.from(document.querySelectorAll('#hire-catalog-results [role="option"]'));
              return opts.indexOf(document.activeElement);
            }"""
        )
        self.assertEqual(second_idx, 1)

        # Closing and reopening the hire drawer resets visible limit back to 60
        page.click("#btn-cancel-hire-agent")
        page.wait_for_selector("#office-hire-drawer.hidden", state="hidden")
        page.click("#btn-office-hire-agent")
        page.wait_for_selector("#hire-catalog-results:not(.hidden)")
        self.assertEqual(
            page.locator('#hire-catalog-results [role="option"]').count(), 60
        )
        self.assertEqual(
            (page.text_content("#hire-catalog-meta") or "").strip(),
            "Showing 60 of 165 roles",
        )
        page.click("#btn-hire-catalog-load-more")
        self.assertEqual(
            page.locator('#hire-catalog-results [role="option"]').count(), 120
        )

        # Changing division resets visible limit back to 60 (and back to All Divisions shows 60 of 165 again)
        page.select_option("#hire-catalog-division", "engineering")
        eng_count = page.locator('#hire-catalog-results [role="option"]').count()
        self.assertGreater(eng_count, 0)
        self.assertLess(eng_count, 60)
        page.select_option("#hire-catalog-division", "all")
        self.assertEqual(
            page.locator('#hire-catalog-results [role="option"]').count(), 60
        )
        self.assertEqual(
            (page.text_content("#hire-catalog-meta") or "").strip(),
            "Showing 60 of 165 roles",
        )

        # Close hire drawer with Escape
        page.focus("#hire-catalog-search")
        page.keyboard.press("Escape")
        self.assertTrue(
            page.locator("#office-hire-drawer").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # 2. Core desk (project_manager) hides Remove Desk
        page.click('.office-desk-card[data-office-role="project_manager"]')
        self.assertTrue(
            page.locator("#btn-office-remove-agent").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # 3. Remove custom desk via inline two-step confirmation (never window.confirm)
        page.click('.office-desk-card[data-office-role="security_auditor"]')
        page.click("#btn-office-remove-agent")
        page.click("#btn-office-confirm-remove")

        # Desk disappears from floor, inspector switches to PM, Agency Directory card returns to Hire to Office
        page.wait_for_function(
            "() => !document.querySelector('.office-desk-card[data-office-role=\"security_auditor\"]')"
        )
        self.assertEqual(page.evaluate("() => window.__confirmCalls"), 0)
        self.assertEqual(
            (page.text_content("#office-insp-title") or "").strip(),
            "Product & Project Manager",
        )
        agency_btn_text = page.evaluate(
            """() => {
              const card = document.querySelector('.agency-role-card[data-agency-id="security-auditor"]');
              const btn = card ? card.querySelector('.btn-hire-agency-office') : null;
              return btn ? { text: btn.textContent.trim(), disabled: btn.disabled } : null;
            }"""
        )
        self.assertEqual(agency_btn_text, {"text": "Hire to Office", "disabled": False})

        # Toast with Undo action appears
        undo_btn = page.locator(".toast .toast-action-btn", has_text="Undo")
        undo_btn.wait_for(state="visible")

        if save_shots:
            page.screenshot(
                path="/tmp/office_after_remove_undo_toast.png", full_page=False
            )

        # 4. Click Undo and verify specialist is re-hired with previous title, charter, reports_to, and skills
        undo_btn.click()
        page.wait_for_selector('.office-desk-card[data-office-role="security_auditor"]')

        rehire_reqs = [
            req
            for req in self._server.hire_requests
            if req.get("action") == "hire" and req.get("role") == "security_auditor"
        ]
        self.assertTrue(
            rehire_reqs, "Expected Undo to POST action='hire' for security_auditor"
        )
        rehire = rehire_reqs[-1]
        self.assertEqual(rehire["title"], "Security Auditor")
        self.assertEqual(
            rehire["charter"],
            "Audits authentication, CSP, and dependency supply-chain risks.",
        )
        self.assertEqual(rehire["reports_to"], "project_manager")
        self.assertEqual(rehire["desired_skills"], ["security", "audit"])


if __name__ == "__main__":
    unittest.main()
