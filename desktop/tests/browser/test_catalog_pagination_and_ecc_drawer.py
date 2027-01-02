"""Playwright browser E2E tests for shared catalog pagination, counts, and ECC skill detail drawer."""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tools.playwright_test_helper import (
    start_playwright_chromium,
    stop_playwright_chromium,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
ECC_CATALOG_PATH = REPO_ROOT / "research" / "ecc_skills_catalog.json"


def _load_real_ecc_skills() -> list[dict[str, Any]]:
    raw = json.loads(ECC_CATALOG_PATH.read_text(encoding="utf-8"))
    skills = list(raw.get("skills") or [])
    # Inject a hostile XSS negative-control payload into one skill's prompt to verify textContent rendering
    if len(skills) > 2:
        skills[1] = dict(skills[1])
        skills[1]["skill_prompt"] = (
            '<img src=x onerror="window.__eccXssFired=true">\n'
            + str(skills[1].get("skill_prompt") or "")
        )
    return skills


def _build_mock_agency_catalog(
    count: int = 165,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    divisions = ["engineering", "design", "security", "testing", "product"]
    agents: list[dict[str, Any]] = []
    for i in range(count):
        div = divisions[i % len(divisions)]
        slug = f"{div}-role-{i:03d}"
        agents.append(
            {
                "id": slug,
                "short_alias": slug,
                "name": f"{div.title()} Role {i:03d}",
                "division": div,
                "nexus_role": "specialist",
                "description": f"Curated {div} specialist #{i:03d} for catalog pagination testing.",
                "tags": [div, "catalog"],
            }
        )
    div_counts = {d: sum(1 for a in agents if a["division"] == d) for d in divisions}
    return agents, [{"division": d, "count": div_counts[d]} for d in divisions]


class _MockCatalogPaginationServer:
    def __init__(self) -> None:
        self.ecc_skills = _load_real_ecc_skills()
        self.agency_agents, self.agency_divisions = _build_mock_agency_catalog(165)
        self.toggle_requests: list[dict[str, Any]] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def _make_handler(self):
        parent = self

        class _Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, directory=str(UI_DIR), **kwargs)

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, payload: Any, status: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path.startswith("/api/"):
                    if path == "/api/skills":
                        self._send_json(
                            {
                                "success": True,
                                "skills": [],
                                "ecc_skills_count": len(parent.ecc_skills),
                                "ecc_skills": parent.ecc_skills,
                            }
                        )
                        return
                    if path == "/api/agents/catalog":
                        self._send_json(
                            {
                                "success": True,
                                "agents": parent.agency_agents,
                                "divisions": parent.agency_divisions,
                                "count": len(parent.agency_agents),
                            }
                        )
                        return
                    if path == "/api/mcp/servers":
                        self._send_json({"success": True, "servers": []})
                        return
                    if path == "/api/mcp/verified_registry":
                        self._send_json({"success": True, "registry": []})
                        return
                    self._send_json({"success": True, "data": {}})
                    return
                super().do_GET()

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8") or "{}")
                if path == "/api/skills/toggle":
                    parent.toggle_requests.append(body)
                    sid = str(body.get("skill") or "").strip()
                    val = bool(body.get("enabled", True))
                    for sk in parent.ecc_skills:
                        if sk.get("id") == sid:
                            sk["enabled"] = val
                    self._send_json({"success": True, "skill": sid, "enabled": val})
                    return
                self._send_json({"success": True})

        return _Handler


class TestCatalogPaginationAndEccDrawerE2E(unittest.TestCase):
    """Verify ECC & Agency pagination, live counts, category filter, and ECC skill drawer."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._server = _MockCatalogPaginationServer()
        cls._server.start()
        cls._pw, cls._browser = start_playwright_chromium()
        cls._context = cls._browser.new_context(viewport={"width": 1366, "height": 900})
        cls.page = cls._context.new_page()
        cls.page.add_init_script(
            """
            window.__eccXssFired = false;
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
            "() => typeof renderEccSkillsLibrary === 'function' && typeof renderAgencyDirectory === 'function'"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls._context.close()
        finally:
            stop_playwright_chromium(cls._pw, cls._browser)
            cls._server.stop()

    def test_catalog_pagination_filters_and_ecc_skill_drawer(self) -> None:
        page = self.page
        save_shots = os.environ.get("SAVE_CATALOG_SCREENSHOTS", "").strip() == "1"

        # Dismiss startup overlay if present and switch to Plugins & MCPs view
        page.evaluate(
            """async () => {
              const ov = document.getElementById('startup-resource-overlay');
              if (ov) ov.style.display = 'none';
              if (typeof switchTab === 'function') switchTab('skills');
              await loadSkills(true);
              await loadAgencyCatalog(true);
              renderAgencyDirectory({ reset: true });
            }"""
        )
        page.wait_for_selector("#ecc-skills-grid .ecc-skill-card", timeout=10000)

        # 1. Initial ECC catalog state: Showing 18 of 334 skills + Load 18 more (316 remaining)
        self.assertEqual(
            (page.text_content("#ecc-skills-shown-count") or "").strip(),
            "Showing 18 of 334 skills",
        )
        self.assertEqual(page.locator("#ecc-skills-grid .ecc-skill-card").count(), 18)
        self.assertEqual(
            (page.text_content("#btn-ecc-skills-load-more") or "").strip(),
            "Load 18 more (316 remaining)",
        )

        # 2. Initial Agency directory state: Showing 24 of 165 roles + Load 24 more (141 remaining)
        self.assertEqual(
            (page.text_content("#agency-shown-count") or "").strip(),
            "Showing 24 of 165 roles",
        )
        self.assertEqual(
            page.locator("#agency-catalog-grid .agency-role-card").count(), 24
        )
        self.assertEqual(
            (page.text_content("#btn-agency-load-more") or "").strip(),
            "Load 24 more (141 remaining)",
        )

        # 3. Clicking ECC skill card opens detail drawer with full SKILL.md prompt & working JIT toggle
        first_card_btn = page.locator(
            '#ecc-skills-grid .ecc-skill-card[data-ecc-skill-id="ecc_skill_accessibility"] .btn-ecc-view-details'
        )
        first_card_btn.click()
        page.wait_for_selector("#ecc-skill-detail-drawer:not(.collapsed)", timeout=5000)
        self.assertEqual(
            (page.text_content("#ecc-drawer-title") or "").strip(),
            "ECC: Accessibility",
        )
        self.assertIn(
            "WCAG 2.2",
            page.text_content("#ecc-drawer-prompt") or "",
        )
        self.assertEqual(
            page.get_attribute("#ecc-drawer-jit-toggle", "aria-checked"), "true"
        )

        if save_shots:
            page.locator("#ecc-skills-grid").scroll_into_view_if_needed()
            page.screenshot(path="/tmp/ecc_catalog_drawer.png")

        # Toggle JIT off and verify POST /api/skills/toggle & badge update
        page.click("#ecc-drawer-jit-toggle")
        page.wait_for_function(
            """() => {
                const btn = document.getElementById('ecc-drawer-jit-toggle');
                return Boolean(btn && btn.getAttribute('aria-checked') === 'false' && !btn.disabled);
            }"""
        )
        self.assertEqual(
            (page.text_content("#ecc-skills-count-badge") or "").strip(),
            "333 ECC Skills Active",
        )
        self.assertTrue(
            any(
                r.get("skill") == "ecc_skill_accessibility"
                and r.get("enabled") is False
                for r in self._server.toggle_requests
            )
        )

        # 4. Pressing Escape dismisses drawer and restores focus to triggering card button
        page.keyboard.press("Escape")
        page.wait_for_selector("#ecc-skill-detail-drawer.collapsed", timeout=5000)
        focused_skill_id = page.evaluate(
            "() => document.activeElement?.closest('.ecc-skill-card')?.getAttribute('data-ecc-skill-id') || ''"
        )
        self.assertEqual(focused_skill_id, "ecc_skill_accessibility")

        # 5. Negative control: hostile XSS payload in skill_prompt stays inert text
        second_card = page.locator("#ecc-skills-grid .ecc-skill-card").nth(1)
        second_card.click()
        page.wait_for_selector("#ecc-skill-detail-drawer:not(.collapsed)", timeout=5000)
        self.assertFalse(page.evaluate("() => Boolean(window.__eccXssFired)"))
        self.assertIn(
            "<img src=x onerror=",
            page.text_content("#ecc-drawer-prompt") or "",
        )
        page.click("#btn-close-ecc-drawer")
        page.wait_for_selector("#ecc-skill-detail-drawer.collapsed", timeout=5000)

        # 6. Load more in ECC catalog appends next batch and updates shown count
        page.click("#btn-ecc-skills-load-more")
        self.assertEqual(page.locator("#ecc-skills-grid .ecc-skill-card").count(), 36)
        self.assertEqual(
            (page.text_content("#ecc-skills-shown-count") or "").strip(),
            "Showing 36 of 334 skills",
        )
        self.assertEqual(
            (page.text_content("#btn-ecc-skills-load-more") or "").strip(),
            "Load 18 more (298 remaining)",
        )

        # 7. Filtering ECC by category resets pagination and hides Load more when all matches fit
        page.select_option("#ecc-skills-category-filter", "ECC Design")
        design_shown_text = (page.text_content("#ecc-skills-shown-count") or "").strip()
        self.assertRegex(design_shown_text, r"^Showing \d+ of \d+ skills?$")
        # Searching a specific query updates count after debounce and hides pagination footer
        page.fill("#ecc-skills-search-input", "ECC: Accessibility")
        page.wait_for_function(
            "() => (document.getElementById('ecc-skills-shown-count')?.textContent || '').trim() === 'Showing 1 of 1 skill'",
            timeout=5000,
        )
        self.assertEqual(
            (page.text_content("#ecc-skills-shown-count") or "").strip(),
            "Showing 1 of 1 skill",
        )
        self.assertTrue(
            page.locator("#ecc-skills-pagination").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

        # 8. Agency Load more appends 24 more, and filtering by division + loading to end hides button
        page.click("#btn-agency-load-more")
        self.assertEqual(
            page.locator("#agency-catalog-grid .agency-role-card").count(), 48
        )
        self.assertEqual(
            (page.text_content("#agency-shown-count") or "").strip(),
            "Showing 48 of 165 roles",
        )
        page.select_option("#agency-division-filter", "security")
        self.assertEqual(
            (page.text_content("#agency-shown-count") or "").strip(),
            "Showing 24 of 33 roles",
        )
        self.assertEqual(
            (page.text_content("#btn-agency-load-more") or "").strip(),
            "Load 9 more (9 remaining)",
        )
        if save_shots:
            page.locator("#agency-catalog-grid").scroll_into_view_if_needed()
            page.screenshot(path="/tmp/agency_catalog_pagination.png")
        page.click("#btn-agency-load-more")
        self.assertEqual(
            (page.text_content("#agency-shown-count") or "").strip(),
            "Showing 33 of 33 roles",
        )
        self.assertTrue(
            page.locator("#agency-pagination").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )


if __name__ == "__main__":
    unittest.main()
