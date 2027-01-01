"""Playwright browser E2E tests for the Prompt Template Library drawer, slash menu, and variable modal."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"

import desktop.bridge_server as bridge_server  # noqa: E402

REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"
CAPTURE_SCREENSHOTS = (
    os.environ.get("HUGUR_CAPTURE_PROMPT_SCREENSHOTS", "").strip() == "1"
)

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _make_mock_handler(
    store: bridge_server.PromptTemplateStore,
    pai_dir: Path,
    submit_log: list[dict[str, Any]],
):
    class _PromptMockBridgeHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

        def log_message(self, format, *args):
            pass

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/"):
                if path == "/api/health":
                    return self._send_json({"status": "ok", "ready": True})
                if path == "/api/status":
                    return self._send_json(
                        {
                            "success": True,
                            "internet_enabled": False,
                            "factcheck_enabled": False,
                            "active_model": "qwen2.5:7b",
                        }
                    )
                if path == "/api/system/preflight":
                    return self._send_json(
                        {"success": True, "all_ready": True, "checks": []}
                    )
                if path == "/api/models":
                    return self._send_json(
                        {
                            "success": True,
                            "models": [{"name": "qwen2.5:7b"}],
                            "installed": ["qwen2.5:7b"],
                        }
                    )
                if path == "/api/cloud/models":
                    return self._send_json(
                        {"success": True, "models": [], "providers": {}}
                    )
                if path == "/api/projects":
                    return self._send_json(
                        {"success": True, "projects": [], "active": None}
                    )
                if path == "/api/skills":
                    return self._send_json({"success": True, "skills": []})
                if path == "/api/prompts":
                    with mock.patch.object(
                        bridge_server, "_pai_state_dir", return_value=pai_dir
                    ):
                        templates, err = store.list_templates("")
                    if err:
                        return self._send_json(
                            {"success": False, "error": err}, status=403
                        )
                    return self._send_json(
                        {
                            "success": True,
                            "prompts": templates,
                            "user_name": "Alex",
                            "workspace_path": "",
                        }
                    )
                return self._send_json({"success": True, "data": {}})
            return super().do_GET()

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._read_json_body()
            if path == "/api/chat/submit":
                submit_log.append(body)
                return self._send_json({"success": True, "job_id": "mock-job"})
            if path == "/api/prompts":
                with mock.patch.object(
                    bridge_server, "_pai_state_dir", return_value=pai_dir
                ):
                    rec, err, code = store.save_template(body, "")
                if err:
                    return self._send_json(
                        {"success": False, "error": err}, status=code
                    )
                return self._send_json({"success": True, "prompt": rec}, status=code)
            if path == "/api/prompts/delete":
                with mock.patch.object(
                    bridge_server, "_pai_state_dir", return_value=pai_dir
                ):
                    ok, err, code = store.delete_template(
                        template_id=str(body.get("id") or ""),
                        command=str(body.get("command") or ""),
                        scope=str(body.get("scope") or "global"),
                        project_path="",
                    )
                if not ok:
                    return self._send_json(
                        {"success": False, "error": err}, status=code
                    )
                return self._send_json({"success": True})
            if path == "/api/prompts/import":
                raw_prompts = (
                    body.get("prompts")
                    if "prompts" in body
                    else body.get("templates")
                    if "templates" in body
                    else body.get("data")
                )
                with mock.patch.object(
                    bridge_server, "_pai_state_dir", return_value=pai_dir
                ):
                    res, err, code = store.import_templates(
                        raw_items=raw_prompts,
                        scope=str(body.get("scope") or "global"),
                        project_path="",
                        mode=str(body.get("mode") or "skip"),
                    )
                if err or res is None:
                    return self._send_json(
                        {"success": False, "error": err}, status=code
                    )
                return self._send_json(res, status=code)
            return self._send_json({"success": True})

    return _PromptMockBridgeHandler


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed; skipping browser E2E test",
)
class TestPromptTemplatesUI(unittest.TestCase):
    """Browser E2E tests for Prompt Templates drawer, slash autocomplete, and variable modal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.pai_dir = Path(cls._tmpdir.name).resolve()
        cls.store = bridge_server.PromptTemplateStore()
        cls.submit_log: list[dict[str, Any]] = []
        handler_cls = _make_mock_handler(cls.store, cls.pai_dir, cls.submit_log)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.playwright = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {"headless": True}
        chrome_bin = Path("/usr/bin/google-chrome")
        try:
            cls.browser = cls.playwright.chromium.launch(**launch_kwargs)
        except Exception:
            if chrome_bin.exists():
                cls.browser = cls.playwright.chromium.launch(
                    executable_path=str(chrome_bin),
                    args=["--no-sandbox"],
                    **launch_kwargs,
                )
            else:
                raise

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.playwright.stop()
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=3)
            cls._tmpdir.cleanup()

    def test_end_to_end_prompt_library_slash_and_variable_modal(self) -> None:
        context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        try:
            # Stub navigator.clipboard.readText so we can verify on-demand clipboard reads
            page.add_init_script(
                """
                window.__clipboardReadCount = 0;
                Object.defineProperty(navigator, 'clipboard', {
                    configurable: true,
                    value: {
                        readText: async () => {
                            window.__clipboardReadCount += 1;
                            return 'def verify(x):\\n    return x > 0';
                        },
                        writeText: async () => {}
                    }
                });
                """
            )
            page.goto(
                f"http://127.0.0.1:{self.port}/index.html",
                wait_until="domcontentloaded",
            )
            page.wait_for_selector("#btn-chat-tools", timeout=10000)

            # 1. Open Prompts drawer from Tools menu
            page.click("#btn-chat-tools")
            page.click("#btn-toggle-prompts-drawer")
            page.wait_for_function(
                "!document.getElementById('prompts-drawer').classList.contains('collapsed')",
                timeout=5000,
            )

            # Negative control: opening Preview must close Prompts, and reopening
            # Prompts must close Preview without leaving both drawers active.
            page.click("#btn-chat-tools")
            page.click("#btn-toggle-preview-drawer")
            page.wait_for_function(
                "document.getElementById('prompts-drawer').classList.contains('collapsed')",
                timeout=5000,
            )
            self.assertFalse(
                page.locator("#artifact-preview-drawer").evaluate(
                    "el => el.classList.contains('collapsed')"
                )
            )
            page.click("#btn-chat-tools")
            page.click("#btn-toggle-prompts-drawer")
            page.wait_for_function(
                "document.getElementById('artifact-preview-drawer').classList.contains('collapsed')",
                timeout=5000,
            )

            # 2. Open New Prompt form & verify built-in slash collision warning
            page.click("#btn-new-prompt")
            page.wait_for_function(
                "!document.getElementById('prompt-editor-panel').classList.contains('hidden')",
                timeout=5000,
            )
            page.fill("#prompt-form-command", "clear")
            warning_visible = page.evaluate(
                "!document.getElementById('prompt-command-collision-warning').classList.contains('hidden')"
            )
            self.assertTrue(
                warning_visible, "Expected built-in /clear collision warning"
            )

            # 3. Create /review template with clipboard, date, select, and required textarea
            page.fill("#prompt-form-title", "Code Review")
            page.fill("#prompt-form-command", "review")
            page.fill("#prompt-form-category", "Code")
            page.fill(
                "#prompt-form-description", "Review pasted code with language and focus"
            )
            page.fill(
                "#prompt-form-content",
                "Date: {{CURRENT_DATE}}\n"
                'Language: {{language | select:options=["Python","JavaScript","Rust"]}}\n'
                "Focus: {{focus | textarea:required}}\n\n"
                "Code:\n{{CLIPBOARD}}",
            )
            page.click("#btn-save-prompt")
            page.wait_for_selector(".prompt-card", timeout=5000)

            # 4. Create /standup template with zero custom variables
            page.click("#btn-new-prompt")
            page.fill("#prompt-form-title", "Daily Standup")
            page.fill("#prompt-form-command", "standup")
            page.fill("#prompt-form-category", "Writing")
            page.fill("#prompt-form-description", "Quick daily standup update")
            page.fill(
                "#prompt-form-content",
                "Standup for {{USER_NAME}} on {{CURRENT_DATE}}:\n- Yesterday:\n- Today:\n- Blockers:",
            )
            page.click("#btn-save-prompt")
            page.wait_for_function(
                "document.querySelectorAll('.prompt-card').length === 2",
                timeout=5000,
            )

            # Clipboard must NOT have been read yet!
            self.assertEqual(page.evaluate("window.__clipboardReadCount"), 0)

            # Dismiss save toasts before screenshot so drawer header is unobstructed
            if CAPTURE_SCREENSHOTS:
                page.evaluate(
                    "const tc = document.getElementById('toast-container'); if (tc) tc.textContent = '';"
                )
                page.evaluate(
                    "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )

            # 5. Type "/" in #chat-input and verify /review appears with Prompt category
            page.focus("#chat-input")
            page.fill("#chat-input", "/rev")
            page.dispatch_event("#chat-input", "input")
            page.wait_for_function(
                "!document.getElementById('slash-commands-popup').classList.contains('hidden')",
                timeout=5000,
            )
            slash_text = page.inner_text("#slash-commands-list")
            self.assertIn("/review", slash_text)
            self.assertIn("prompt", slash_text.lower())

            if CAPTURE_SCREENSHOTS:
                page.screenshot(path="/tmp/prompt_templates_drawer.png")

            # 6. Select /review -> opens Fill Prompt Variables modal
            page.click('#slash-commands-list [role="option"]')
            page.wait_for_function(
                "!document.getElementById('prompt-variables-modal').classList.contains('hidden')",
                timeout=5000,
            )

            if CAPTURE_SCREENSHOTS:
                page.screenshot(path="/tmp/prompt_templates_modal.png")

            # Required-field validation blocks submission when focus is empty
            page.click("#btn-insert-prompt-vars")
            err_visible = page.evaluate(
                "!document.getElementById('prompt-vars-error').classList.contains('hidden')"
            )
            self.assertTrue(
                err_visible, "Expected validation error for empty required field"
            )

            # 7. Cancel with Escape preserves prior composer text and returns focus to #chat-input
            page.keyboard.press("Escape")
            page.wait_for_function(
                "document.getElementById('prompt-variables-modal').classList.contains('hidden')",
                timeout=5000,
            )
            self.assertEqual(page.input_value("#chat-input"), "/rev")
            self.assertEqual(page.evaluate("document.activeElement.id"), "chat-input")

            # 8. Re-invoke /review, fill fields, confirm -> inserts into #chat-input without auto-submitting
            page.fill("#chat-input", "/rev")
            page.dispatch_event("#chat-input", "input")
            page.click('#slash-commands-list [role="option"]')
            page.wait_for_function(
                "!document.getElementById('prompt-variables-modal').classList.contains('hidden')",
                timeout=5000,
            )
            page.select_option("#prompt-var-input-0", "Python")
            page.fill(
                "#prompt-var-input-1", "Check auth boundaries and input validation"
            )
            page.click("#btn-insert-prompt-vars")
            page.wait_for_function(
                "document.getElementById('prompt-variables-modal').classList.contains('hidden')",
                timeout=5000,
            )

            composer_val = page.input_value("#chat-input")
            self.assertIn("Language: Python", composer_val)
            self.assertIn(
                "Focus: Check auth boundaries and input validation", composer_val
            )
            self.assertIn("def verify(x):", composer_val)
            self.assertNotIn("{{CLIPBOARD}}", composer_val)
            self.assertNotIn("{{CURRENT_DATE}}", composer_val)
            self.assertGreaterEqual(page.evaluate("window.__clipboardReadCount"), 1)
            self.assertEqual(
                len(self.submit_log),
                0,
                "Template expansion must never auto-submit the chat message",
            )

            # 9. Zero-custom-variable template (/standup) expands directly without modal
            page.fill("#chat-input", "/stan")
            page.dispatch_event("#chat-input", "input")
            page.click('#slash-commands-list [role="option"]')
            page.wait_for_function(
                "document.getElementById('chat-input').value.includes('Standup for Alex')",
                timeout=5000,
            )
            self.assertTrue(
                page.evaluate(
                    "document.getElementById('prompt-variables-modal').classList.contains('hidden')"
                )
            )
            self.assertEqual(len(self.submit_log), 0)

            # 10. Open WebUI JSON import preview & confirm deduplicates existing /review
            import_payload = json.dumps(
                [
                    {
                        "command": "/review",
                        "title": "Duplicate Review",
                        "content": "Should skip",
                    },
                    {
                        "command": "/summarize",
                        "title": "Summarize",
                        "content": "Summarize:\n{{text | textarea:required}}",
                    },
                ]
            )
            page.set_input_files(
                "#prompts-import-file-input",
                {
                    "name": "openwebui_prompts.json",
                    "mimeType": "application/json",
                    "buffer": import_payload.encode("utf-8"),
                },
            )
            page.wait_for_function(
                "!document.getElementById('prompt-import-preview-panel').classList.contains('hidden')",
                timeout=5000,
            )
            preview_text = page.inner_text("#prompt-import-summary")
            self.assertIn("1 new", preview_text)
            self.assertIn("1 existing", preview_text)
            page.click("#btn-confirm-prompt-import")
            page.wait_for_function(
                "document.querySelectorAll('.prompt-card').length === 3",
                timeout=5000,
            )
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
