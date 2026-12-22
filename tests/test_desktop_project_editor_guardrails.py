"""
Automated browser E2E and negative-control tests for Projects workspace editor
guardrails (T110) in HUGUR Desktop UI.

Verifies:
1. Editing an open file displays #editor-dirty-badge ("Unsaved") and enables
   #btn-save-file; reverting edits back to savedContent clears the badge and
   disables #btn-save-file.
2. Switching files, clicking a deliverable file pill, clicking #btn-new-file,
   switching projects (#header-project-select / Saved Workspaces), and entering
   Global mode while dirty open #pai-dialog-modal with Cancel, Discard Changes,
   and Save & Continue actions.
3. Cancel keeps the current file, edits, and active project intact; Discard
   Changes proceeds; Save & Continue saves first and proceeds.
4. Switching to a second project resets the editor to a clean empty state and
   never writes the prior project's file into the new project folder; negative
   control confirms mismatched projectEditorState.projectPath vs
   activeProjectPath blocks /api/projects/file/save with zero POSTs.
5. Clicking #btn-save-file or pressing Ctrl+S shows "Saving...", disables
   #btn-save-file, blocks duplicate concurrent requests, and clears dirty state
   only after /api/projects/file/save returns success: true.
6. Entering an existing relative path in #btn-new-file detects the collision,
   prompts to Open Existing File / Choose Different Name / Cancel, and never
   silently overwrites disk content.
7. Failed /api/projects/file/content shows #editor-load-error-banner with a
   working #btn-retry-open-file button and keeps #code-editor-textarea empty
   and read-only (no error comment strings).
8. Window beforeunload calls preventDefault() when projectEditorState.isDirty
   is true and allows unload when clean.
"""

import json
import os
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _ProjectEditorMockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.projects = [
                {"name": "Project-HUGUR", "path": "/workspaces/Project-HUGUR"},
                {"name": "local-agent-cli", "path": "/workspaces/local-agent-cli"},
            ]
            self.active_project = "/workspaces/Project-HUGUR"
            self.files_by_project = {
                "/workspaces/Project-HUGUR": {
                    "desktop/ui/app.js": (
                        "// HUGUR Studio — Workspace & Bridge Controller\n"
                        "const activeWorkspace = 'Project-HUGUR';\n"
                        "let hasUnsavedEdits = false;\n"
                    ),
                    "desktop/bridge_server.py": "def handle_save():\n    return True\n",
                    "README.md": "# Project HUGUR\n",
                },
                "/workspaces/local-agent-cli": {
                    "cli.py": "print('local-agent-cli')\n",
                },
            }
            self.save_calls = []
            self.save_delay_sec = 0.0
            self.fail_next_save = False
            self.fail_next_load_files = set()


class _MockEditorBridgeHandler(SimpleHTTPRequestHandler):
    state: _ProjectEditorMockState = None  # type: ignore[assignment]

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

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        st = self.state

        if path.startswith("/api/"):
            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/status":
                return self._send_json(
                    {
                        "success": True,
                        "internet_enabled": False,
                        "factcheck_enabled": False,
                        "active_model": "llama3.2:3b",
                    }
                )
            if path == "/api/system/preflight":
                return self._send_json(
                    {
                        "ready": True,
                        "ollama": {"installed": True, "running": True},
                        "models": {"installed": ["llama3.2:3b"], "count": 1},
                        "cloud": {
                            "internet_enabled": False,
                            "configured_models": [],
                            "has_cloud_chat": False,
                        },
                    }
                )
            if path == "/api/projects":
                with st.lock:
                    return self._send_json(
                        {
                            "success": True,
                            "active_project": st.active_project,
                            "projects": list(st.projects),
                        }
                    )
            if path == "/api/projects/files":
                proj = (qs.get("path") or [""])[0]
                with st.lock:
                    fmap = st.files_by_project.get(proj, {})
                    files = [{"relative_path": k, "name": k} for k in fmap.keys()]
                return self._send_json({"success": True, "files": files})
            if path == "/api/projects/file/content":
                proj = (qs.get("path") or [""])[0]
                rel = (qs.get("file") or [""])[0]
                with st.lock:
                    if rel in st.fail_next_load_files:
                        st.fail_next_load_files.discard(rel)
                        return self._send_json(
                            {
                                "success": False,
                                "error": "Simulated read error: bridge could not read file",
                            },
                            status=500,
                        )
                    fmap = st.files_by_project.get(proj, {})
                    if rel not in fmap:
                        return self._send_json(
                            {"success": False, "error": f"File not found: {rel}"},
                            status=404,
                        )
                    content = fmap[rel]
                return self._send_json(
                    {"success": True, "file": rel, "content": content}
                )
            if path == "/api/models":
                return self._send_json({"models": [], "active": "llama3.2:3b"})
            if path == "/api/models/recommended":
                return self._send_json({"models": []})
            if path == "/api/hardware":
                return self._send_json({"tier": "BALANCED", "ram_gb": 16})
            if path == "/api/skills":
                return self._send_json({"skills": []})
            if path == "/api/team/roster":
                return self._send_json({"roster": []})
            if path == "/api/security/status":
                return self._send_json(
                    {"pending": [], "resolved": [], "mcp_servers": []}
                )
            return self._send_json({"success": True})

        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read_json_body()
        st = self.state

        if path == "/api/projects/set_active":
            next_proj = str(body.get("path") or "")
            with st.lock:
                st.active_project = next_proj
            return self._send_json({"success": True, "active_project": next_proj})

        if path == "/api/projects/file/save":
            delay = 0.0
            with st.lock:
                delay = st.save_delay_sec
            if delay > 0:
                time.sleep(delay)
            proj = str(body.get("path") or "")
            rel = str(body.get("file") or "")
            content = body.get("content", "")
            with st.lock:
                st.save_calls.append({"path": proj, "file": rel, "content": content})
                if st.fail_next_save:
                    st.fail_next_save = False
                    return self._send_json(
                        {"success": False, "error": "Simulated disk write failure"},
                        status=500,
                    )
                st.files_by_project.setdefault(proj, {})[rel] = content
            return self._send_json({"success": True, "file": rel})

        return self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed; set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail instead of skipping.",
)
class TestDesktopProjectEditorGuardrails(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_PLAYWRIGHT:
            raise RuntimeError(
                "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
            )
        cls.mock_state = _ProjectEditorMockState()

        class _BoundHandler(_MockEditorBridgeHandler):
            state = cls.mock_state

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _BoundHandler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

        cls.pw = sync_playwright().start()
        chrome_path = "/usr/bin/google-chrome"
        launch_kwargs = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        if Path(chrome_path).exists():
            launch_kwargs["executable_path"] = chrome_path
        cls.browser = cls.pw.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            try:
                cls.pw.stop()
            finally:
                cls.server.shutdown()
                cls.server.server_close()
                cls.server_thread.join(timeout=5)

    def setUp(self):
        self.mock_state.reset()
        self.context = self.browser.new_context(
            viewport={"width": 1280, "height": 800},
            bypass_csp=True,
        )
        self.page = self.context.new_page()
        self.page.goto(
            f"http://127.0.0.1:{self.port}/index.html#token=test-token&port={self.port}",
            wait_until="load",
        )
        # Dismiss any startup/preflight/onboarding overlays cleanly
        self.page.evaluate(
            """() => {
                for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                    const el = document.getElementById(id);
                    if (el) el.classList.add('hidden');
                }
                document.querySelectorAll('[inert]').forEach(el => el.removeAttribute('inert'));
            }"""
        )
        # Switch to Projects tab and wait for file tree to load
        self.page.evaluate(
            "() => { if (typeof switchTab === 'function') switchTab('projects'); }"
        )
        self.page.wait_for_selector(
            "#file-tree-container .file-item[data-rel-path='desktop/ui/app.js']"
        )

    def tearDown(self):
        self.context.close()

    def _open_file(self, rel_path: str):
        self.page.click(f"#file-tree-container .file-item[data-rel-path='{rel_path}']")
        self.page.wait_for_function(
            """(expected) => {
                const ta = document.getElementById('code-editor-textarea');
                const fn = document.getElementById('current-open-filename');
                return fn && fn.textContent === expected && ta && !ta.hasAttribute('readonly');
            }""",
            arg=rel_path,
        )

    def _edit_textarea(self, new_value: str):
        self.page.fill("#code-editor-textarea", new_value)

    def test_01_dirty_badge_and_save_button_toggle_and_revert(self):
        self._open_file("desktop/ui/app.js")
        original = self.page.input_value("#code-editor-textarea")

        # Initially clean: badge hidden, save button disabled
        self.assertTrue(
            self.page.locator("#editor-dirty-badge").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())

        # Edit content: badge visible ("Unsaved"), save button enabled
        self._edit_textarea(original + "\n// edited\n")
        self.assertFalse(
            self.page.locator("#editor-dirty-badge").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.assertEqual(
            self.page.locator("#editor-dirty-badge").text_content().strip(), "Unsaved"
        )
        self.assertFalse(self.page.locator("#btn-save-file").is_disabled())

        # Revert back to savedContent: badge hidden, save button disabled
        self._edit_textarea(original)
        self.assertTrue(
            self.page.locator("#editor-dirty-badge").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())

    def test_02_switch_file_dirty_cancel_discard_and_save_continue(self):
        self._open_file("desktop/ui/app.js")
        original = self.page.input_value("#code-editor-textarea")
        edited = original + "\n// unsaved edit\n"
        self._edit_textarea(edited)

        # Click another file -> opens 3-action Unsaved Changes modal
        self.page.click(
            "#file-tree-container .file-item[data-rel-path='desktop/bridge_server.py']"
        )
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.assertEqual(
            self.page.locator("#pai-dialog-title").text_content().strip(),
            "Unsaved Changes",
        )
        self.assertEqual(
            self.page.locator("#pai-dialog-cancel").text_content().strip(), "Cancel"
        )
        self.assertEqual(
            self.page.locator("#pai-dialog-secondary").text_content().strip(),
            "Discard Changes",
        )
        self.assertEqual(
            self.page.locator("#pai-dialog-confirm").text_content().strip(),
            "Save & Continue",
        )

        # Capture screenshot for visual verification when requested
        if os.environ.get("HUGUR_CAPTURE_EDITOR_SCREENSHOTS") == "1":
            self.page.screenshot(path="/tmp/editor_unsaved_modal.png")

        # 1) Choose Cancel -> keeps current file and edits intact
        self.page.click("#pai-dialog-cancel")
        self.page.wait_for_selector("#pai-dialog-modal.hidden", state="attached")
        self.assertEqual(
            self.page.locator("#current-open-filename").text_content().strip(),
            "desktop/ui/app.js",
        )
        self.assertEqual(self.page.input_value("#code-editor-textarea"), edited)

        # 2) Click second file again and choose Discard Changes -> switches without saving
        self.page.click(
            "#file-tree-container .file-item[data-rel-path='desktop/bridge_server.py']"
        )
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-secondary")
        self.page.wait_for_function(
            "() => document.getElementById('current-open-filename').textContent === 'desktop/bridge_server.py'"
        )
        self.assertEqual(len(self.mock_state.save_calls), 0)

        # 3) Edit bridge_server.py, click README.md, choose Save & Continue -> saves then opens README.md
        self._edit_textarea("def handle_save():\n    return 'updated'\n")
        self.page.click("#file-tree-container .file-item[data-rel-path='README.md']")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_function(
            "() => document.getElementById('current-open-filename').textContent === 'README.md'"
        )
        self.assertEqual(len(self.mock_state.save_calls), 1)
        self.assertEqual(
            self.mock_state.save_calls[0]["file"], "desktop/bridge_server.py"
        )
        self.assertIn("updated", self.mock_state.save_calls[0]["content"])

    def test_03_deliverable_pill_click_routes_through_unsaved_guard(self):
        self._open_file("desktop/ui/app.js")
        self._edit_textarea("// dirty before pill click")

        # Inject a deliverable file pill matching app.js DOM structure and click it
        self.page.evaluate(
            """() => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.id = 'test-deliverable-pill';
                btn.className = 'team-file-pill';
                btn.dataset.action = 'open-team-file';
                btn.dataset.projectPath = '/workspaces/Project-HUGUR';
                btn.dataset.filePath = 'README.md';
                btn.textContent = 'README.md';
                document.body.appendChild(btn);
            }"""
        )
        self.page.click("#test-deliverable-pill")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.assertEqual(
            self.page.locator("#pai-dialog-title").text_content().strip(),
            "Unsaved Changes",
        )

        # Cancel keeps app.js dirty and intact
        self.page.click("#pai-dialog-cancel")
        self.page.wait_for_selector("#pai-dialog-modal.hidden", state="attached")
        self.assertEqual(
            self.page.locator("#current-open-filename").text_content().strip(),
            "desktop/ui/app.js",
        )
        self.assertEqual(
            self.page.input_value("#code-editor-textarea"), "// dirty before pill click"
        )

    def test_04_project_switch_global_mode_and_cross_project_save_rejection(self):
        self._open_file("desktop/ui/app.js")
        self._edit_textarea("// dirty in Project-HUGUR")

        # Switch project via #header-project-select -> prompts; Cancel reverts select & keeps edits
        self.page.select_option("#header-project-select", "/workspaces/local-agent-cli")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.assertEqual(
            self.page.locator("#pai-dialog-title").text_content().strip(),
            "Unsaved Changes",
        )
        self.page.click("#pai-dialog-cancel")
        self.page.wait_for_selector("#pai-dialog-modal.hidden", state="attached")
        self.assertEqual(
            self.page.input_value("#header-project-select"), "/workspaces/Project-HUGUR"
        )
        self.assertEqual(
            self.page.locator("#current-open-filename").text_content().strip(),
            "desktop/ui/app.js",
        )

        # Switch project again and Discard Changes -> resets editor cleanly
        self.page.select_option("#header-project-select", "/workspaces/local-agent-cli")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-secondary")
        self.page.wait_for_selector(
            "#file-tree-container .file-item[data-rel-path='cli.py']"
        )

        self.assertEqual(
            self.page.locator("#current-open-filename").text_content().strip(),
            "Select a file to view or edit",
        )
        self.assertEqual(self.page.input_value("#code-editor-textarea"), "")
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())

        # Negative control: even if state were forcibly desynchronized, saveCurrentProjectFile rejects cross-project save
        save_result = self.page.evaluate(
            """async () => {
                projectEditorState.projectPath = '/workspaces/Project-HUGUR';
                projectEditorState.filePath = 'desktop/ui/app.js';
                projectEditorState.isDirty = true;
                return await saveCurrentProjectFile();
            }"""
        )
        self.assertFalse(save_result)
        self.assertEqual(len(self.mock_state.save_calls), 0)
        self.page.evaluate("() => resetProjectEditorState()")

        # Open cli.py, edit it, switch to Global mode -> prompts; Discard clears editor
        self._open_file("cli.py")
        self._edit_textarea("print('dirty')\n")
        self.page.select_option("#header-project-select", "")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.page.click("#pai-dialog-secondary")
        self.page.wait_for_function(
            "() => document.getElementById('current-open-filename').textContent === 'Select a file to view or edit'"
        )
        self.assertEqual(self.page.input_value("#code-editor-textarea"), "")
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())

    def test_05_save_inflight_lock_saving_label_and_ctrl_s(self):
        self._open_file("desktop/ui/app.js")
        self._edit_textarea("// save lock test\n")
        self.mock_state.save_delay_sec = 0.35

        # Trigger save via Ctrl+S and immediately try a duplicate click + Ctrl+S
        self.page.keyboard.press("Control+s")
        self.page.wait_for_function(
            "() => document.getElementById('btn-save-file-label').textContent === 'Saving...'"
        )
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())
        self.page.keyboard.press("Control+s")
        self.page.evaluate("() => saveCurrentProjectFile()")

        # Wait for save completion
        self.page.wait_for_function(
            "() => document.getElementById('btn-save-file-label').textContent === 'Save Changes'"
        )
        self.assertEqual(len(self.mock_state.save_calls), 1)
        self.assertTrue(
            self.page.locator("#editor-dirty-badge").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())

        # Negative control: failed save keeps isDirty true and button enabled
        self.mock_state.save_delay_sec = 0.0
        self.mock_state.fail_next_save = True
        self._edit_textarea("// save will fail\n")
        self.page.click("#btn-save-file")
        self.page.wait_for_function(
            "() => document.getElementById('btn-save-file-label').textContent === 'Save Changes' && !document.getElementById('btn-save-file').disabled"
        )
        self.assertFalse(
            self.page.locator("#editor-dirty-badge").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

    def test_06_new_file_dirty_guard_and_collision_detection(self):
        self._open_file("desktop/ui/app.js")
        self._edit_textarea("// dirty before new file")

        # Clicking #btn-new-file while dirty opens Unsaved Changes modal
        self.page.click("#btn-new-file")
        self.page.wait_for_selector("#pai-dialog-modal:not(.hidden)")
        self.assertEqual(
            self.page.locator("#pai-dialog-title").text_content().strip(),
            "Unsaved Changes",
        )
        # Discard edits to proceed to Create New File prompt
        self.page.click("#pai-dialog-secondary")
        self.page.wait_for_function(
            "() => document.getElementById('pai-dialog-title').textContent === 'Create New File'"
        )

        # Enter an existing filename (README.md) -> triggers File Already Exists collision modal
        self.page.fill("#pai-dialog-input", "README.md")
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_function(
            "() => document.getElementById('pai-dialog-title').textContent === 'File Already Exists'"
        )

        # Choose "Open Existing File" -> loads README.md content without overwriting
        self.page.click("#pai-dialog-confirm")
        self.page.wait_for_function(
            """() => {
                const ta = document.getElementById('code-editor-textarea');
                const fn = document.getElementById('current-open-filename');
                return fn && fn.textContent === 'README.md' && ta && !ta.hasAttribute('readonly');
            }"""
        )
        self.assertEqual(
            self.page.input_value("#code-editor-textarea"), "# Project HUGUR\n"
        )
        self.assertEqual(len(self.mock_state.save_calls), 0)

    def test_07_failed_file_load_banner_retry_and_beforeunload_guard(self):
        self.mock_state.fail_next_load_files.add("desktop/bridge_server.py")

        self.page.click(
            "#file-tree-container .file-item[data-rel-path='desktop/bridge_server.py']"
        )
        self.page.wait_for_selector("#editor-load-error-banner:not(.hidden)")

        # Textarea remains empty and read-only (no // Notice or // Connection error comments)
        self.assertEqual(self.page.input_value("#code-editor-textarea"), "")
        self.assertIsNotNone(
            self.page.locator("#code-editor-textarea").get_attribute("readonly")
        )
        self.assertTrue(self.page.locator("#btn-save-file").is_disabled())
        self.assertIn(
            "Simulated read error",
            self.page.locator("#editor-load-error-text").text_content(),
        )

        if os.environ.get("HUGUR_CAPTURE_EDITOR_SCREENSHOTS") == "1":
            self.page.screenshot(path="/tmp/editor_load_error_banner.png")

        # Clicking Retry loads the file cleanly and hides the banner
        self.page.click("#btn-retry-open-file")
        self.page.wait_for_function(
            """() => {
                const banner = document.getElementById('editor-load-error-banner');
                const ta = document.getElementById('code-editor-textarea');
                return banner && banner.classList.contains('hidden') && ta && !ta.hasAttribute('readonly');
            }"""
        )
        self.assertIn("def handle_save", self.page.input_value("#code-editor-textarea"))
        self.assertIsNone(
            self.page.locator("#code-editor-textarea").get_attribute("readonly")
        )

        # beforeunload check: clean -> defaultPrevented is false; dirty -> defaultPrevented is true
        clean_prevented = self.page.evaluate(
            """() => {
                const ev = new Event('beforeunload', { cancelable: true });
                window.dispatchEvent(ev);
                return ev.defaultPrevented;
            }"""
        )
        self.assertFalse(clean_prevented)

        self._edit_textarea("def handle_save():\n    return 'dirty'\n")
        dirty_prevented = self.page.evaluate(
            """() => {
                const ev = new Event('beforeunload', { cancelable: true });
                window.dispatchEvent(ev);
                return ev.defaultPrevented;
            }"""
        )
        self.assertTrue(dirty_prevented)


if __name__ == "__main__":
    unittest.main()
