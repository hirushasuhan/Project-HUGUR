"""
Automated browser regression tests for HUGUR Desktop Attachment Inspector Dock:
- Pending parse states (Reading file... -> Extracting text...) with progress bar & Cancel
- Send guard disabling #btn-send and preventing Enter submission while parsing
- AbortController cancellation of in-flight /api/chat/parse_file requests
- Plain-language dock labels, mode toggles with tooltips, and neutral Text model badge
- Click-to-preview lightbox (#attachment-preview-modal) from dock and message history,
  including GET /api/chat/attachments/<session_id>/<attachment_id>/preview fallback,
  truncation notice, XSS-safe textContent rendering, focus trap, and Escape restoration.
"""

import json
import os
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


_TINY_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


class _AttachmentMockState:
    def __init__(self):
        self.parse_delay_sec = 0.0
        self.parse_gate = None
        self.chat_submit_count = 0
        self.preview_requests = []
        self.parse_requests = []


class _AttachmentMockBridgeHandler(SimpleHTTPRequestHandler):
    state = _AttachmentMockState()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/status":
                return self._send_json(
                    {
                        "success": True,
                        "bridge_ok": True,
                        "ollama_online": True,
                        "internet_enabled": False,
                        "factcheck_enabled": False,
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
                        "models": [{"name": "llama-3.3-70b-instruct", "vision": False}],
                        "installed": [
                            {"name": "llama-3.3-70b-instruct", "vision": False}
                        ],
                    }
                )
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path.startswith("/api/chat/attachments/") and path.endswith("/preview"):
                self.state.preview_requests.append(path)
                return self._send_json(
                    {
                        "success": True,
                        "attachment": {
                            "attachment_id": "att_remote_01",
                            "session_id": "sess_test",
                            "filename": "fetched_spec.md",
                            "type": "md",
                            "page_count": 3,
                            "chunk_count": 8,
                            "token_estimate": 1420,
                            "truncated": True,
                            "truncation_reason": "Truncated after 3 pages for preview safety.",
                            "preview": "## Fetched Excerpt\n<img src=x onerror=alert(1)> safely rendered as text.",
                        },
                    }
                )
            return self._send_json({"success": True, "data": {}})
        return super().do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            payload = {}

        if path == "/api/chat/submit":
            self.state.chat_submit_count += 1
            return self._send_json({"success": True, "task_id": "task_1"})

        if path == "/api/chat/parse_file":
            self.state.parse_requests.append(payload.get("name", ""))
            gate = self.state.parse_gate
            if gate is not None:
                gate.wait(timeout=5.0)
            elif self.state.parse_delay_sec > 0:
                time.sleep(self.state.parse_delay_sec)

            name = payload.get("name") or "release_notes.md"
            size = int(payload.get("size") or 4096)
            return self._send_json(
                {
                    "success": True,
                    "attachment_id": "att_doc_01",
                    "session_id": payload.get("session_id") or "default_session",
                    "filename": name,
                    "type": "md",
                    "mime_type": "text/markdown",
                    "size": size,
                    "char_count": 6560,
                    "token_estimate": 1640,
                    "page_count": 4,
                    "chunk_count": 12,
                    "auto_rag": True,
                    "rag_doc_id": "rag_01",
                    "fit_mode": "auto_chunk",
                    "recommended_fit_mode": "auto_chunk",
                    "exceeds_window": True,
                    "context_window": 32768,
                    "truncated": False,
                    "truncation_reason": "",
                    "vault_saved": True,
                    "preview_url": "/api/chat/attachments/default_session/att_doc_01/preview",
                    "preview": "## v2.4.0 — Core Runtime\n- Migrated worker pool to shared buffers.",
                    "content": "",
                }
            )

        return self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "playwright is required for live browser behavioral checks",
)
class TestDesktopAttachmentDock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set, but playwright is not installed."
            )
        _AttachmentMockBridgeHandler.state = _AttachmentMockState()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _AttachmentMockBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.page = cls.browser.new_page(viewport={"width": 1280, "height": 860})
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.port}/index.html", wait_until="domcontentloaded"
        )
        cls.page.wait_for_function(
            "() => typeof parseAndAddAttachment === 'function' && typeof openAttachmentPreviewModal === 'function'",
            timeout=15000,
        )
        cls.page.evaluate(
            """() => {
                const ov = document.getElementById('startup-resource-overlay');
                if (ov) ov.style.display = 'none';
                window.__HUGUR_API_BASE__ = window.location.origin;
            }"""
        )

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def setUp(self):
        _AttachmentMockBridgeHandler.state.parse_delay_sec = 0.0
        _AttachmentMockBridgeHandler.state.parse_gate = None
        _AttachmentMockBridgeHandler.state.chat_submit_count = 0
        _AttachmentMockBridgeHandler.state.preview_requests.clear()
        _AttachmentMockBridgeHandler.state.parse_requests.clear()
        self.page.evaluate(
            """() => {
                if (typeof closeAttachmentPreviewModal === 'function') closeAttachmentPreviewModal();
                currentChatAttachments = [];
                pendingAttachmentParses = [];
                renderChatAttachmentsTray();
                syncAttachmentSendGuardState();
                const input = document.getElementById('chat-input');
                if (input) input.value = '';
            }"""
        )

    def test_pending_parse_row_send_guard_and_cancel(self):
        gate = threading.Event()
        _AttachmentMockBridgeHandler.state.parse_gate = gate

        # Trigger parse via file input / parseAndAddAttachment while backend holds response
        self.page.evaluate(
            """() => {
                const f = new File(['hello pdf content'], 'Q4_Architecture_Report.pdf', { type: 'application/pdf' });
                window.__testParsePromise = parseAndAddAttachment(f, { source: 'dropped' });
            }"""
        )

        # Pending row appears immediately with progress bar, stage text, and Cancel button
        self.page.wait_for_selector(".aid-row-pending", timeout=5000)
        pending_text = self.page.locator(".aid-row-pending").inner_text()
        self.assertIn("Q4_Architecture_Report.pdf", pending_text)
        self.assertIn("Cancel", pending_text)

        # Send button is disabled with waiting tooltip and aria-live status is populated
        send_state = self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-send');
                const waitEl = document.getElementById('composer-attachment-wait-status');
                return {
                    disabled: btn.disabled,
                    title: btn.getAttribute('title') || '',
                    waitText: waitEl ? waitEl.textContent : '',
                    waitHidden: waitEl ? waitEl.classList.contains('hidden') : true,
                };
            }"""
        )
        self.assertTrue(send_state["disabled"])
        self.assertIn("Waiting for 1 attachment", send_state["title"])
        self.assertIn("Waiting for 1 attachment", send_state["waitText"])
        self.assertFalse(send_state["waitHidden"])

        # Pressing Enter while parsing must NOT submit the chat form
        self.page.fill("#chat-input", "Summarize the key architecture risks")
        self.page.press("#chat-input", "Enter")
        self.page.evaluate(
            "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        self.assertEqual(_AttachmentMockBridgeHandler.state.chat_submit_count, 0)
        self.assertEqual(
            self.page.input_value("#chat-input"), "Summarize the key architecture risks"
        )

        # Clicking Cancel aborts the pending parse and re-enables #btn-send
        self.page.click(".aid-cancel-btn")
        self.page.wait_for_function(
            "() => document.querySelectorAll('.aid-row-pending').length === 0",
            timeout=5000,
        )
        self.assertFalse(
            self.page.evaluate("() => document.getElementById('btn-send').disabled")
        )
        gate.set()

    def test_plain_language_dock_copy_neutral_badge_and_preview_lightbox(self):
        # Parse a text document on a non-vision model
        self.page.evaluate(
            """async () => {
                const f = new File(['## v2.4.0\\nRelease notes'], 'release_notes.md', { type: 'text/markdown' });
                await parseAndAddAttachment(f, { source: 'picker' });
            }"""
        )
        self.page.wait_for_selector(".aid-row:not(.aid-row-pending)", timeout=5000)

        dock_info = self.page.evaluate(
            """() => {
                const dock = document.getElementById('attachment-inspector-dock');
                const warnDots = dock ? dock.querySelectorAll('.aid-status-dot.warn').length : -1;
                const neutralBadge = dock ? dock.querySelector('.aid-vision-pill-neutral')?.textContent?.trim() : '';
                const smartBtn = dock ? dock.querySelector("[data-fit-mode='auto_chunk']") : null;
                const fullBtn = dock ? dock.querySelector("[data-fit-mode='inline']") : null;
                return {
                    text: dock ? dock.innerText : '',
                    warnDots,
                    neutralBadge,
                    smartTitle: smartBtn ? smartBtn.getAttribute('title') : '',
                    fullTitle: fullBtn ? fullBtn.getAttribute('title') : '',
                };
            }"""
        )

        # Neutral Text model badge with zero amber warning dots
        self.assertEqual(dock_info["warnDots"], 0)
        self.assertEqual(dock_info["neutralBadge"], "Text model")

        # Plain-language copy, zero RAG/vault jargon
        self.assertIn("Saved locally", dock_info["text"])
        self.assertIn("12 sections indexed", dock_info["text"])
        self.assertIn("Over context limit", dock_info["text"])
        self.assertIn("tokens", dock_info["text"])
        self.assertIn("Smart excerpts", dock_info["text"])
        self.assertIn("Full file", dock_info["text"])
        self.assertNotIn("Auto-RAG", dock_info["text"])
        self.assertNotIn("Auto-Chunk", dock_info["text"])
        self.assertNotIn("Saved to Local Vault", dock_info["text"])
        self.assertNotIn("Exceeds window", dock_info["text"])
        self.assertTrue(dock_info["smartTitle"])
        self.assertTrue(dock_info["fullTitle"])

        # Clicking Preview opens #attachment-preview-modal with excerpt, traps focus, and Esc closes + restores focus
        preview_btn = self.page.locator(".aid-preview-btn").first
        preview_btn.focus()
        preview_btn.click()
        self.page.wait_for_selector(
            "#attachment-preview-modal:not(.hidden)", timeout=5000
        )

        modal_info = self.page.evaluate(
            """() => ({
                title: document.getElementById('attachment-preview-title').textContent,
                meta: document.getElementById('attachment-preview-meta').textContent,
                body: document.getElementById('attachment-preview-text').textContent,
                note: document.getElementById('attachment-preview-note-text').textContent,
                focusInside: document.getElementById('attachment-preview-modal').contains(document.activeElement),
            })"""
        )
        self.assertEqual(modal_info["title"], "release_notes.md")
        self.assertIn("4 pages", modal_info["meta"])
        self.assertIn("12 sections indexed", modal_info["meta"])
        self.assertIn("Migrated worker pool", modal_info["body"])
        self.assertIn("Smart excerpts", modal_info["note"])
        self.assertTrue(modal_info["focusInside"])

        # Escape closes modal and restores focus to trigger
        self.page.keyboard.press("Escape")
        self.page.wait_for_function(
            "() => document.getElementById('attachment-preview-modal').classList.contains('hidden')",
            timeout=5000,
        )
        restored_action = self.page.evaluate(
            "() => document.activeElement?.getAttribute('data-action') || ''"
        )
        self.assertEqual(restored_action, "preview-chat-attachment")

    def test_history_preview_fetches_remote_preview_and_escapes_xss_and_image_preview(
        self,
    ):
        # Render both a document missing att.preview and an image attachment in message history
        self.page.evaluate(
            f"""() => {{
                const html = renderAttachmentsHtml([
                    {{
                        attachment_id: 'att_remote_01',
                        session_id: 'sess_test',
                        name: 'fetched_spec.md',
                        type: 'md',
                        size: 2048,
                        size_str: '2 KB',
                        token_estimate: 1420,
                        fit_mode: 'auto_chunk',
                        preview: '',
                        preview_url: '/api/chat/attachments/sess_test/att_remote_01/preview',
                    }},
                    {{
                        attachment_id: 'att_img_01',
                        session_id: 'sess_test',
                        name: 'dashboard_error.png',
                        type: 'image',
                        mime_type: 'image/png',
                        size: 860160,
                        size_str: '840 KB',
                        token_estimate: 512,
                        image_base64: '{_TINY_PNG_B64}',
                    }}
                ]);
                let host = document.getElementById('test-history-att-host');
                if (!host) {{
                    host = document.createElement('div');
                    host.id = 'test-history-att-host';
                    document.body.appendChild(host);
                }}
                host.innerHTML = html;
            }}"""
        )

        # Click the document badge in history -> fetches GET /api/chat/attachments/.../preview
        self.page.click("#test-history-att-host .msg-att-badge")
        self.page.wait_for_function(
            "() => document.getElementById('attachment-preview-text').textContent.includes('Fetched Excerpt')",
            timeout=5000,
        )
        self.assertEqual(
            _AttachmentMockBridgeHandler.state.preview_requests,
            ["/api/chat/attachments/sess_test/att_remote_01/preview"],
        )

        # Verify XSS payload rendered as inert text (zero <img> tags inside #attachment-preview-text) and truncation banner shown
        sec_info = self.page.evaluate(
            """() => ({
                injectedImgs: document.querySelectorAll('#attachment-preview-text img').length,
                text: document.getElementById('attachment-preview-text').textContent,
                truncVisible: !document.getElementById('attachment-preview-truncation').classList.contains('hidden'),
                truncText: document.getElementById('attachment-preview-truncation').textContent,
            })"""
        )
        self.assertEqual(sec_info["injectedImgs"], 0)
        self.assertIn("<img src=x onerror=alert(1)>", sec_info["text"])
        self.assertTrue(sec_info["truncVisible"])
        self.assertIn("Truncated after 3 pages", sec_info["truncText"])

        # Close and click image card in history -> displays full image from image_base64
        self.page.keyboard.press("Escape")
        self.page.click("#test-history-att-host .msg-att-image-card")
        self.page.wait_for_selector(
            "#attachment-preview-image-wrap:not(.hidden)", timeout=5000
        )
        img_src = self.page.evaluate(
            "() => document.getElementById('attachment-preview-image').getAttribute('src') || ''"
        )
        self.assertTrue(img_src.startswith("data:image/png;base64,"))
        self.page.keyboard.press("Escape")


if __name__ == "__main__":
    unittest.main()
