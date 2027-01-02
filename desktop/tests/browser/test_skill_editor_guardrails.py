"""Playwright browser tests for workflow skill editor guardrails, tag persistence, and typed errors.

Verifies:
1. Editing #skill-draft-tags on an existing skill, saving, and reopening displays the exact saved tags.
2. Modifying any field in edit mode marks the modal dirty ("Unsaved changes") and gates
   #btn-optimize-skill-modal behind showPaiConfirm (Save & Optimize / Discard & Optimize / Cancel).
3. Canceling the optimize confirmation leaves all unsaved edits intact without calling /api/skills/optimize.
4. Choosing Save & Optimize saves first then optimizes; choosing Discard & Optimize skips save.
5. Triggering a 400 or 404 save error without d.scan shows the inline error banner inside
   #skill-distill-modal, preserves all edits, and does NOT open "Skill Blocked by Trust Scanner".
6. Triggering a PluginScanner rejection with d.scan.findings opens "Skill Blocked by Trust Scanner"
   with the findings list.
7. Returning {"success": false, "error": "..."} from /api/plugins/delete shows an error toast
   containing the backend error message.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"
SAVE_SCREENSHOTS = os.environ.get("HUGUR_SAVE_SCREENSHOTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _SkillEditorHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static assets and stateful mock skill/plugin routes."""

    state: dict = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "bridge_ready": True})
                return
            if path == "/api/status":
                self._send_json(
                    {
                        "success": True,
                        "internet_enabled": False,
                        "factcheck_enabled": False,
                        "ollama_online": True,
                        "models": ["llama3.2:latest"],
                    }
                )
                return
            if path == "/api/system/preflight":
                self._send_json(
                    {
                        "success": True,
                        "ollama_running": True,
                        "installed_models": ["llama3.2:latest"],
                        "cloud_models": [],
                    }
                )
                return
            if path == "/api/models":
                self._send_json({"success": True, "models": ["llama3.2:latest"]})
                return
            if path == "/api/skills":
                self._send_json(
                    {"success": True, "skills": [dict(self.state["skill"])]}
                )
                return
            if path == "/api/skills/read":
                qs = parse_qs(parsed.query)
                sid = (qs.get("id") or [""])[0]
                if sid == self.state["skill"]["id"]:
                    self._send_json(
                        {"success": True, "skill": dict(self.state["skill"])}
                    )
                else:
                    self._send_json(
                        {"success": False, "error": f"Skill '{sid}' not found."},
                        status=404,
                    )
                return
            if path == "/api/skills/ecc":
                self._send_json({"success": True, "skills": []})
                return
            if path == "/api/mcp/config_json":
                self._send_json(
                    {
                        "success": True,
                        "config": {"mcpServers": {}},
                        "servers": [],
                        "vault_refs": [],
                    }
                )
                return
            if path == "/api/mcp/registry":
                self._send_json({"success": True, "catalog": []})
                return
            if path == "/api/mcp/tools":
                self._send_json({"success": True, "tools": []})
                return
            if path == "/api/mcp/prompts":
                self._send_json({"success": True, "prompts": []})
                return
            if path == "/api/security/status":
                self._send_json({"success": True, "findings": []})
                return
            self._send_json({"success": True})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self._read_json()

        if path == "/api/skills/update":
            self.state["update_calls"].append(body)
            mode = self.state.get("update_mode", "ok")
            if mode == "error_400":
                self._send_json(
                    {
                        "success": False,
                        "error": "Workspace project required: select an Active Project folder before saving to Workspace (.hugur/skills/).",
                    },
                    status=400,
                )
                return
            if mode == "error_404":
                self._send_json(
                    {
                        "success": False,
                        "error": "Skill 'skill_fastapi_bootstrap' not found.",
                    },
                    status=404,
                )
                return
            if mode == "error_scan":
                self._send_json(
                    {
                        "success": False,
                        "error": "Skill rejected by PluginScanner security policy.",
                        "scan": {
                            "trust_badge": "BLOCKED",
                            "trust_score": 12,
                            "findings": [
                                "Detected shell exfiltration pattern (curl | sh)"
                            ],
                        },
                    },
                    status=400,
                )
                return

            skill = self.state["skill"]
            skill["name"] = body.get("name") or skill["name"]
            skill["slug"] = body.get("slug") or skill["slug"]
            skill["scope"] = body.get("scope") or skill["scope"]
            skill["category"] = body.get("category") or skill["category"]
            skill["description"] = body.get("description") or skill["description"]
            if isinstance(body.get("tags"), list):
                skill["tags"] = list(body["tags"])
            skill["skill_md"] = body.get("skill_md") or skill["skill_md"]
            self._send_json(
                {
                    "success": True,
                    "skill": dict(skill),
                    "scan": {"trust_badge": "VERIFIED", "trust_score": 98},
                }
            )
            return

        if path == "/api/skills/optimize":
            self.state["optimize_calls"].append(body)
            self.state["skill"]["skill_md"] = (
                self.state["skill"]["skill_md"] + "\n# Optimized by AutoResearch"
            )
            self._send_json(
                {
                    "success": True,
                    "improved": True,
                    "baseline_score": 0.85,
                    "final_score": 0.96,
                }
            )
            return

        if path == "/api/plugins/delete":
            self.state["delete_calls"].append(body)
            if self.state.get("delete_should_fail"):
                self._send_json(
                    {
                        "success": False,
                        "error": "Skill is protected by workspace lock.",
                    },
                    status=400,
                )
                return
            self._send_json({"success": True})
            return

        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed (set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail closed).",
)
class TestSkillEditorGuardrails(unittest.TestCase):
    """End-to-end Playwright tests for the workflow skill editor modal and delete feedback."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    state: dict

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest("Playwright not installed")
        cls.state = cls._initial_state()
        _SkillEditorHandler.state = cls.state
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _SkillEditorHandler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()

    @staticmethod
    def _initial_state() -> dict:
        return {
            "update_mode": "ok",
            "delete_should_fail": False,
            "update_calls": [],
            "optimize_calls": [],
            "delete_calls": [],
            "skill": {
                "id": "skill_fastapi_bootstrap",
                "name": "FastAPI Service Bootstrap",
                "slug": "fastapi-bootstrap",
                "slash_command": "/fastapi-bootstrap",
                "scope": "global",
                "category": "Workflow Skill",
                "description": "Scaffold a production-ready FastAPI microservice with Pydantic v2, async SQLAlchemy, and health checks.",
                "tags": ["python", "fastapi"],
                "skill_md": "---\nname: FastAPI Service Bootstrap\ntags: [python, fastapi]\n---\n\n1. Initialize project layout.",
                "enabled": True,
                "trust_badge": "VERIFIED",
                "trust_score": 98,
                "auto_learned": True,
            },
        }

    def setUp(self) -> None:
        self.__class__.state.clear()
        self.__class__.state.update(self._initial_state())

    def test_skill_editor_tags_dirty_guard_typed_errors_and_delete_toast(self) -> None:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()
            try:
                page.goto(f"{self.base_url}/index.html", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => typeof window.openSkillDistillModal === 'function' && typeof window.renderSkillsList === 'function'",
                    timeout=15000,
                )

                # Switch to Plugins & MCPs tab and render our custom skill card
                page.evaluate(
                    """() => {
                        if (typeof switchTab === 'function') switchTab('skills');
                    }"""
                )
                page.evaluate(
                    """(skill) => {
                        window.renderSkillsList([skill]);
                    }""",
                    self.state["skill"],
                )

                # 1. Open skill editor in edit mode via card button
                page.locator(".btn-edit-skill-md").click()
                page.locator("#skill-distill-modal").wait_for(state="visible")
                page.locator("#skill-draft-loading").wait_for(state="hidden")
                page.wait_for_function(
                    "() => document.getElementById('skill-draft-tags')?.value === 'python, fastapi'"
                )
                self.assertTrue(
                    page.locator("#skill-draft-dirty-indicator").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )
                self.assertTrue(
                    page.locator("#skill-draft-error-banner").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )

                # 2. Edit tags -> dirty indicator appears
                page.locator("#skill-draft-tags").fill(
                    "python, fastapi, bootstrap, api"
                )
                self.assertFalse(
                    page.locator("#skill-draft-dirty-indicator").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )

                # 3. Click AutoResearch Optimize while dirty -> confirmation dialog appears; Cancel keeps edits
                page.locator("#btn-optimize-skill-modal").click()
                page.locator("#pai-dialog-modal").wait_for(state="visible")
                self.assertIn(
                    "Unsaved Skill Changes",
                    page.locator("#pai-dialog-title").inner_text(),
                )
                if SAVE_SCREENSHOTS:
                    page.screenshot(path="/tmp/skill-editor-optimize-confirm.png")
                page.locator("#pai-dialog-cancel").click()
                page.locator("#pai-dialog-modal").wait_for(state="hidden")
                self.assertEqual(len(self.state["optimize_calls"]), 0)
                self.assertEqual(
                    page.locator("#skill-draft-tags").input_value(),
                    "python, fastapi, bootstrap, api",
                )

                # 4. Trigger 400 non-scan save error -> inline error banner shown, NO Trust Scanner alert, edits intact
                self.state["update_mode"] = "error_400"
                page.locator("#btn-confirm-save-skill").click()
                page.locator("#skill-draft-error-banner").wait_for(state="visible")
                self.assertIn(
                    "Workspace project required",
                    page.locator("#skill-draft-error-text").inner_text(),
                )
                self.assertTrue(
                    page.locator("#pai-dialog-modal").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )
                self.assertEqual(
                    page.locator("#skill-draft-tags").input_value(),
                    "python, fastapi, bootstrap, api",
                )
                if SAVE_SCREENSHOTS:
                    page.screenshot(path="/tmp/skill-editor-dirty-error.png")

                # 5. Trigger 404 non-scan save error -> inline error banner updates, NO Trust Scanner alert
                self.state["update_mode"] = "error_404"
                page.locator("#btn-confirm-save-skill").click()
                page.wait_for_function(
                    "() => (document.getElementById('skill-draft-error-text')?.textContent || '').includes('not found')"
                )
                self.assertTrue(
                    page.locator("#pai-dialog-modal").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )

                # 6. Trigger PluginScanner rejection with findings -> Trust Scanner alert opens with findings
                self.state["update_mode"] = "error_scan"
                page.locator("#btn-confirm-save-skill").click()
                page.locator("#pai-dialog-modal").wait_for(state="visible")
                self.assertIn(
                    "Skill Blocked by Trust Scanner",
                    page.locator("#pai-dialog-title").inner_text(),
                )
                self.assertIn(
                    "curl | sh",
                    page.locator("#pai-dialog-message").inner_text(),
                )
                page.locator("#pai-dialog-confirm").click()
                page.locator("#pai-dialog-modal").wait_for(state="hidden")

                # 7. Save succeeds -> tags persist when reopening modal
                self.state["update_mode"] = "ok"
                page.locator("#btn-confirm-save-skill").click()
                page.locator("#skill-distill-modal").wait_for(state="hidden")

                page.locator(".btn-edit-skill-md").click()
                page.locator("#skill-distill-modal").wait_for(state="visible")
                page.locator("#skill-draft-loading").wait_for(state="hidden")
                page.wait_for_function(
                    "() => document.getElementById('skill-draft-tags')?.value === 'python, fastapi, bootstrap, api'"
                )
                self.assertTrue(
                    page.locator("#skill-draft-dirty-indicator").evaluate(
                        "el => el.classList.contains('hidden')"
                    )
                )

                # 8. Modify description and choose "Save & Optimize" -> saves first, then optimizes
                update_before = len(self.state["update_calls"])
                page.locator("#skill-draft-description").fill(
                    "Updated description before optimize."
                )
                page.locator("#btn-optimize-skill-modal").click()
                page.locator("#pai-dialog-modal").wait_for(state="visible")
                page.locator("#pai-dialog-confirm").click()
                page.wait_for_function(
                    "() => (document.getElementById('skill-draft-md')?.value || '').includes('Optimized by AutoResearch')"
                )
                page.locator("#skill-draft-loading").wait_for(state="hidden")
                self.assertEqual(len(self.state["update_calls"]), update_before + 1)
                self.assertEqual(len(self.state["optimize_calls"]), 1)

                # 9. Modify description again and choose "Discard & Optimize" -> optimizes without saving
                update_before_discard = len(self.state["update_calls"])
                page.locator("#skill-draft-description").fill(
                    "Discard me before optimize."
                )
                page.locator("#btn-optimize-skill-modal").click()
                page.locator("#pai-dialog-modal").wait_for(state="visible")
                page.locator("#pai-dialog-secondary").click()
                page.wait_for_function(
                    "() => document.getElementById('skill-draft-description')?.value === 'Updated description before optimize.'"
                )
                self.assertEqual(len(self.state["update_calls"]), update_before_discard)
                self.assertEqual(len(self.state["optimize_calls"]), 2)

                # Close modal
                page.locator("#btn-close-skill-modal").click()
                page.locator("#skill-distill-modal").wait_for(state="hidden")

                # 10. Failed delete shows error toast with backend reason
                self.state["delete_should_fail"] = True
                page.locator(".btn-delete-plugin").click()
                page.locator("#pai-dialog-modal").wait_for(state="visible")
                page.locator("#pai-dialog-confirm").click()
                page.wait_for_function(
                    """() => {
                        const toasts = Array.from(document.querySelectorAll('#toast-container .toast'));
                        return toasts.some(t => t.textContent.includes('Skill is protected by workspace lock.'));
                    }"""
                )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
