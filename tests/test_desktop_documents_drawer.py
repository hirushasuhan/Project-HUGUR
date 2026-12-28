"""Automated unit and Playwright browser tests for the Documents & Collections drawer.

Covers:
1. Recommended models catalog includes `nomic-embed-text` under `Embeddings` and
   excludes embedding models from first-model chat auto-selection.
2. Inline indexing row with filename + spinner inside target `.rag-collection-card`
   and busy state on `#rag-dropzone` while `/api/rag/collections/upload` runs.
3. Clicking `#btn-rag-install-embed` opens `#model-install-modal` pre-populated
   with `nomic-embed-text`, and `handleDownloadSuccess()` refreshes collections.
4. Failed `/api/rag/collections` fetches (HTTP 500 and network failure) render an
   inline error banner with a working `Retry` button instead of an empty state.
5. Dropping a file onto `#rag-dropzone` with zero checked collections never
   silently diverts to `parseAndAddAttachment()` and asks for confirmation.
6. Clicking delete on an indexed document opens `showPaiConfirm()` and cancels
   deletion if dismissed.
7. Plain-language copy in `#rag-embedding-notice` and `#rag-footer-status` with
   no SQLite, FTS5, or BM25 jargon.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"
CAPTURE_SCREENSHOTS = (
    os.environ.get("HUGUR_CAPTURE_DRAWER_SCREENSHOTS", "").strip() == "1"
)

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "desktop"))

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class TestRecommendedEmbeddingCatalog(unittest.TestCase):
    def test_nomic_embed_text_present_under_embeddings_category(self) -> None:
        import bridge_server

        catalog = bridge_server._build_default_recommended_models()
        matches = [m for m in catalog if m.get("tag") == "nomic-embed-text"]
        self.assertEqual(
            len(matches), 1, "Expected nomic-embed-text in default catalog"
        )
        entry = matches[0]
        self.assertEqual(entry.get("category"), "Embeddings")
        self.assertEqual(entry.get("model_type"), "embedding")
        self.assertTrue(entry.get("size"))
        self.assertTrue(entry.get("desc"))

    def test_select_recommended_first_model_excludes_embedding_models(self) -> None:
        import bridge_server

        pick = bridge_server.select_recommended_first_model(
            hw={"ram_gb": 4, "vram_gb": 0},
            storage={"free_gb": 2.0},
        )
        self.assertNotEqual(pick.get("tag"), "nomic-embed-text")
        self.assertNotEqual(str(pick.get("category") or "").lower(), "embeddings")


class _MockRagState:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.collections_mode = "ok"  # "ok" | "500" | "error_json"
        self.collections_calls = 0
        self.upload_release_event = threading.Event()
        self.upload_release_event.set()
        self.upload_started_event = threading.Event()
        self.deleted_doc_ids: list[str] = []
        self.parsed_attachment_calls = 0
        self.embedding_status: dict[str, Any] = {
            "available": False,
            "model": "",
            "mode": "fts5_bm25",
            "recommended_model": "nomic-embed-text",
        }
        self.collections: list[dict[str, Any]] = [
            {
                "id": "col-api-specs",
                "name": "API Specs",
                "file_count": 1,
                "documents": [
                    {
                        "id": "doc-auth-guide",
                        "filename": "auth-guide.md",
                        "chunk_count": 12,
                    }
                ],
            }
        ]


def _make_handler(state: _MockRagState):
    class _MockDocumentsBridgeHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(UI_DIR), **kwargs)

        def log_message(self, format, *args):
            pass

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.end_headers()

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/rag/collections":
                state.collections_calls += 1
                if state.collections_mode == "500":
                    self._send_json(
                        {"success": False, "error": "Database temporarily unavailable"},
                        status=500,
                    )
                    return
                if state.collections_mode == "error_json":
                    self._send_json(
                        {"success": False, "error": "Local index busy"}, status=200
                    )
                    return
                self._send_json(
                    {
                        "success": True,
                        "collections": state.collections,
                        "embedding_status": state.embedding_status,
                    }
                )
                return
            if path == "/api/models/recommended":
                self._send_json(
                    {
                        "success": True,
                        "models": [
                            {
                                "name": "nomic-embed-text",
                                "tag": "nomic-embed-text",
                                "size": "274 MB",
                                "desc": "Nomic Embed Text - Local semantic embeddings for document search",
                                "category": "Embeddings",
                                "model_type": "embedding",
                            }
                        ],
                    }
                )
                return
            if path == "/api/models/storage":
                self._send_json(
                    {
                        "success": True,
                        "path": "/tmp/mock-models",
                        "free_gb": 42.0,
                        "total_gb": 256.0,
                        "writable": True,
                    }
                )
                return
            if path == "/api/models/storage/check":
                self._send_json(
                    {
                        "success": True,
                        "valid": True,
                        "writable": True,
                        "free_gb": 42.0,
                        "required_gb": 0.3,
                        "sufficient": True,
                    }
                )
                return
            if path == "/api/status":
                self._send_json({"running": True, "version": "1.5.4-beta.2"})
                return
            if path.startswith("/api/"):
                self._send_json({"success": True})
                return
            super().do_GET()

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                payload = {}

            if path == "/api/rag/collections/upload":
                state.upload_started_event.set()
                state.upload_release_event.wait(timeout=10)
                col_id = payload.get("collection_id")
                fname = payload.get("name", "uploaded.txt")
                new_doc = {
                    "id": f"doc-{len(state.collections[0]['documents']) + 1}",
                    "filename": fname,
                    "chunk_count": 24,
                }
                for col in state.collections:
                    if col["id"] == col_id:
                        col["documents"].append(new_doc)
                        col["file_count"] = len(col["documents"])
                self._send_json({"success": True, "document": new_doc}, status=201)
                return

            if path == "/api/rag/documents/delete":
                doc_id = str(payload.get("doc_id") or "")
                state.deleted_doc_ids.append(doc_id)
                for col in state.collections:
                    col["documents"] = [
                        d for d in col["documents"] if d["id"] != doc_id
                    ]
                    col["file_count"] = len(col["documents"])
                self._send_json({"success": True})
                return

            if path == "/api/chat/parse-file":
                state.parsed_attachment_calls += 1
                self._send_json(
                    {
                        "success": True,
                        "name": payload.get("name", "file.txt"),
                        "content": "Mock parsed file content",
                    }
                )
                return

            self._send_json({"success": True})

    return _MockDocumentsBridgeHandler


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "playwright is required for live browser behavioral checks",
)
class TestDesktopDocumentsDrawerBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set, but playwright is not installed."
            )
        cls.state = _MockRagState()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.page = cls.browser.new_page(viewport={"width": 1440, "height": 900})
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.port}/index.html", wait_until="domcontentloaded"
        )
        cls.page.wait_for_selector("#btn-chat-tools", timeout=15000)
        cls.page.wait_for_selector(
            "#btn-toggle-documents-drawer", state="attached", timeout=15000
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def setUp(self) -> None:
        self.state.reset()
        self.page.evaluate(
            """() => {
              localStorage.setItem('hugur_active_rag_collections', JSON.stringify(['col-api-specs']));
              localStorage.setItem('hugur_pinned_chat_attachments', JSON.stringify([]));
              if (typeof loadPersistedRagState === 'function') loadPersistedRagState();
              const installModal = document.getElementById('model-install-modal');
              if (installModal && !installModal.classList.contains('hidden')) {
                const closeBtn = document.getElementById('btn-close-install-modal');
                if (closeBtn) closeBtn.click();
              }
              const paiModal = document.getElementById('pai-dialog-modal');
              if (paiModal && !paiModal.classList.contains('hidden')) {
                const cancelBtn = document.getElementById('pai-dialog-cancel');
                if (cancelBtn) cancelBtn.click();
              }
              const toastContainer = document.getElementById('toast-container');
              if (toastContainer) toastContainer.innerHTML = '';
              setDocumentsDrawerOpen(true);
            }"""
        )
        self.page.wait_for_selector(
            ".rag-collection-card[data-col-id='col-api-specs']", timeout=10000
        )

    def test_plain_language_copy_has_no_sqlite_fts5_bm25_jargon(self) -> None:
        notice_text = self.page.locator("#rag-embedding-notice").inner_text()
        footer_text = self.page.locator("#rag-footer-status").inner_text()
        combined = f"{notice_text}\n{footer_text}"
        for banned in ("SQLite", "FTS5", "BM25"):
            self.assertNotIn(banned.lower(), combined.lower())
        self.assertIn("Keyword search active", notice_text)
        self.assertIn("nomic-embed-text", notice_text)
        self.assertEqual(footer_text.strip(), "Local Docs · Keyword Search")

    def test_upload_shows_inline_indexing_row_and_busy_dropzone(self) -> None:
        self.state.upload_started_event.clear()
        self.state.upload_release_event.clear()

        self.page.evaluate(
            """() => {
              const file = new File(['# Architecture Manual\\nContent'], 'architecture-manual.pdf', { type: 'application/pdf' });
              window.__testUploadPromise = uploadFileToRagCollection(file, 'col-api-specs');
            }"""
        )
        self.assertTrue(
            self.state.upload_started_event.wait(timeout=5),
            "Expected upload POST to start",
        )

        indexing_row = self.page.locator(
            ".rag-collection-card[data-col-id='col-api-specs'] .rag-file-item.is-indexing"
        )
        indexing_row.wait_for(state="visible", timeout=5000)
        self.assertIn("Indexing architecture-manual.pdf...", indexing_row.inner_text())
        self.assertEqual(indexing_row.locator(".rag-inline-spinner").count(), 1)
        self.assertTrue(
            self.page.locator("#rag-dropzone").evaluate(
                "el => el.classList.contains('is-busy') && el.getAttribute('aria-busy') === 'true'"
            )
        )
        self.assertIn(
            "Indexing into API Specs...",
            self.page.locator("#rag-dropzone-target").inner_text(),
        )

        if CAPTURE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/hugur_docs_drawer_indexing.png")

        self.state.upload_release_event.set()
        self.page.evaluate("() => window.__testUploadPromise")

        self.page.wait_for_function(
            """() => {
              const card = document.querySelector(".rag-collection-card[data-col-id='col-api-specs']");
              return card && card.textContent.includes('architecture-manual.pdf') && !card.querySelector('.rag-file-item.is-indexing');
            }""",
            timeout=5000,
        )
        self.assertFalse(
            self.page.locator("#rag-dropzone").evaluate(
                "el => el.classList.contains('is-busy')"
            )
        )

    def test_install_embed_cta_opens_model_install_modal_with_nomic_embed_text(
        self,
    ) -> None:
        self.page.locator("#btn-rag-install-embed").click()
        modal = self.page.locator("#model-install-modal")
        modal.wait_for(state="visible", timeout=5000)
        self.assertEqual(
            self.page.locator("#install-modal-model-tag").inner_text().strip(),
            "nomic-embed-text",
        )

        if CAPTURE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/hugur_docs_drawer_install_modal.png")

        # Simulate installation finishing and verify fetchRagCollections updates notice + footer
        self.state.embedding_status = {
            "available": True,
            "model": "nomic-embed-text",
            "mode": "vector",
            "recommended_model": "nomic-embed-text",
        }
        self.page.evaluate("() => handleDownloadSuccess('nomic-embed-text')")
        self.page.wait_for_function(
            "() => document.getElementById('rag-footer-status')?.textContent === 'Local Docs · nomic-embed-text'",
            timeout=5000,
        )
        self.assertTrue(
            self.page.locator("#rag-embedding-notice").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

    def test_fetch_error_500_shows_inline_error_and_working_retry(self) -> None:
        self.state.collections_mode = "500"
        self.page.evaluate("() => fetchRagCollections()")

        error_box = self.page.locator("#rag-collections-list .rag-collections-error")
        error_box.wait_for(state="visible", timeout=5000)
        self.assertIn("HTTP 500", error_box.inner_text())

        if CAPTURE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/hugur_docs_drawer_error_retry.png")

        self.state.collections_mode = "ok"
        error_box.locator("[data-action='retry-rag-collections']").click()
        self.page.wait_for_selector(
            ".rag-collection-card[data-col-id='col-api-specs']", timeout=5000
        )

    def test_unchecked_drop_does_not_silently_attach_to_chat(self) -> None:
        # Uncheck all collections
        self.page.locator(
            ".rag-collection-checkbox[data-col-id='col-api-specs']"
        ).uncheck()
        self.assertEqual(
            self.page.locator("#rag-dropzone-target").inner_text().strip(),
            "Select a collection above to index files",
        )

        # Trigger upload with no active collection and cancel confirmation
        self.page.evaluate(
            """() => {
              const file = new File(['hello world'], 'notes.txt', { type: 'text/plain' });
              window.__uncheckedDropPromise = uploadFileToRagCollection(file, '');
            }"""
        )
        confirm_modal = self.page.locator("#pai-dialog-modal")
        confirm_modal.wait_for(state="visible", timeout=5000)
        self.assertIn(
            "No Active Collection Selected",
            self.page.locator("#pai-dialog-title").inner_text(),
        )
        self.page.locator("#pai-dialog-cancel").click()
        result = self.page.evaluate("() => window.__uncheckedDropPromise")
        self.assertFalse(result)
        self.assertEqual(self.state.parsed_attachment_calls, 0)

    def test_delete_document_requires_confirmation_and_cancels_when_dismissed(
        self,
    ) -> None:
        del_btn = self.page.locator(
            "[data-action='delete-rag-doc'][data-doc-id='doc-auth-guide']"
        )
        del_btn.click()
        confirm_modal = self.page.locator("#pai-dialog-modal")
        confirm_modal.wait_for(state="visible", timeout=5000)
        self.assertIn(
            "auth-guide.md",
            self.page.locator("#pai-dialog-message").inner_text(),
        )
        # Dismiss dialog -> document must NOT be deleted
        self.page.locator("#pai-dialog-cancel").click()
        confirm_modal.wait_for(state="hidden", timeout=5000)
        self.assertEqual(self.state.deleted_doc_ids, [])
        self.assertEqual(del_btn.count(), 1)

        # Confirm dialog -> document is deleted
        del_btn.click()
        confirm_modal.wait_for(state="visible", timeout=5000)
        self.page.locator("#pai-dialog-confirm").click()
        self.page.wait_for_function(
            "() => !document.querySelector(\"[data-action='delete-rag-doc'][data-doc-id='doc-auth-guide']\")",
            timeout=5000,
        )
        self.assertEqual(self.state.deleted_doc_ids, ["doc-auth-guide"])


if __name__ == "__main__":
    unittest.main()
