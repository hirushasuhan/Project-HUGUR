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
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"
CAPTURE_SCREENSHOTS = (
    os.environ.get("HUGUR_CAPTURE_DRAWER_SCREENSHOTS", "").strip() == "1"
)


try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class TestRecommendedEmbeddingCatalog(unittest.TestCase):
    def test_nomic_embed_text_present_under_embeddings_category(self) -> None:
        import desktop.bridge_server as bridge_server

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
        import desktop.bridge_server as bridge_server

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
        self.uploaded_targets: list[tuple[str, str]] = []
        self.rename_calls: list[tuple[str, str]] = []
        self.parsed_attachment_calls = 0
        self.uploaded_payloads: list[dict[str, Any]] = []
        self.reindex_calls = 0
        self.rag_settings: dict[str, Any] = {
            "chunk_size": 1200,
            "chunk_overlap": 200,
            "top_k": 6,
            "search_mode": "hybrid",
        }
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
            if path == "/api/rag/settings":
                self._send_json(
                    {
                        "success": True,
                        "settings": state.rag_settings,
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

            if path == "/api/rag/collections":
                raw_name = " ".join(str(payload.get("name") or "").strip().split())
                if not raw_name:
                    self._send_json(
                        {"success": False, "error": "Collection name cannot be empty."},
                        status=400,
                    )
                    return
                if len(raw_name) > 80:
                    self._send_json(
                        {
                            "success": False,
                            "error": "Collection name must be 80 characters or fewer.",
                        },
                        status=400,
                    )
                    return
                if any(
                    c["name"].lower() == raw_name.lower() for c in state.collections
                ):
                    self._send_json(
                        {
                            "success": False,
                            "error": f"A collection named '{raw_name}' already exists.",
                        },
                        status=400,
                    )
                    return
                new_col = {
                    "id": f"col-created-{len(state.collections) + 1}",
                    "name": raw_name,
                    "file_count": 0,
                    "documents": [],
                }
                state.collections.insert(0, new_col)
                self._send_json({"success": True, "collection": new_col}, status=201)
                return

            if path == "/api/rag/collections/rename":
                col_id = str(payload.get("collection_id") or "").strip()
                raw_name = " ".join(str(payload.get("name") or "").strip().split())
                if not col_id:
                    self._send_json(
                        {"success": False, "error": "collection_id is required."},
                        status=400,
                    )
                    return
                if not raw_name:
                    self._send_json(
                        {"success": False, "error": "Collection name cannot be empty."},
                        status=400,
                    )
                    return
                if len(raw_name) > 80:
                    self._send_json(
                        {
                            "success": False,
                            "error": "Collection name must be 80 characters or fewer.",
                        },
                        status=400,
                    )
                    return
                target_col = next(
                    (c for c in state.collections if c["id"] == col_id), None
                )
                if target_col is None:
                    self._send_json(
                        {"success": False, "error": f"Collection not found: {col_id}"},
                        status=404,
                    )
                    return
                conflict = next(
                    (
                        c
                        for c in state.collections
                        if c["id"] != col_id and c["name"].lower() == raw_name.lower()
                    ),
                    None,
                )
                if conflict is not None:
                    self._send_json(
                        {
                            "success": False,
                            "error": f"A collection named '{conflict['name']}' already exists.",
                        },
                        status=400,
                    )
                    return
                target_col["name"] = raw_name
                state.rename_calls.append((col_id, raw_name))
                self._send_json({"success": True, "collection": target_col}, status=200)
                return

            if path == "/api/rag/settings":
                cs = int(payload.get("chunk_size", state.rag_settings["chunk_size"]))
                co = int(
                    payload.get("chunk_overlap", state.rag_settings["chunk_overlap"])
                )
                tk = int(payload.get("top_k", state.rag_settings["top_k"]))
                sm = str(
                    payload.get("search_mode", state.rag_settings["search_mode"])
                ).lower()
                if cs < 200 or cs > 8000 or co < 0 or co >= cs or co > cs // 2:
                    self._send_json(
                        {"success": False, "error": "Invalid chunk settings."},
                        status=400,
                    )
                    return
                state.rag_settings = {
                    "chunk_size": cs,
                    "chunk_overlap": co,
                    "top_k": tk,
                    "search_mode": sm,
                }
                self._send_json({"success": True, "settings": state.rag_settings})
                return

            if path == "/api/rag/reindex":
                state.reindex_calls += 1
                state.embedding_status = {
                    "available": True,
                    "model": "nomic-embed-text",
                    "mode": "vector",
                    "recommended_model": "nomic-embed-text",
                }
                self._send_json(
                    {
                        "success": True,
                        "documents_processed": sum(
                            len(c["documents"]) for c in state.collections
                        ),
                        "documents_rechunked": sum(
                            len(c["documents"]) for c in state.collections
                        ),
                        "chunks_reembedded": 24,
                        "total_chunks": 24,
                        "embedding_model": "nomic-embed-text",
                        "retrieval_mode": "vector",
                        "embedding_status": state.embedding_status,
                    }
                )
                return

            if path == "/api/rag/collections/upload":
                state.upload_started_event.set()
                state.upload_release_event.wait(timeout=10)
                col_id = str(payload.get("collection_id") or "")
                fname = str(payload.get("name", "uploaded.txt"))
                state.uploaded_payloads.append(payload)
                state.uploaded_targets.append((col_id, fname))
                target_col = next(
                    (c for c in state.collections if c["id"] == col_id), None
                )
                doc_count = len(target_col["documents"]) if target_col else 0
                new_doc = {
                    "id": f"doc-{col_id}-{doc_count + 1}",
                    "filename": fname,
                    "chunk_count": 24,
                }
                if target_col is not None:
                    target_col["documents"].append(new_doc)
                    target_col["file_count"] = len(target_col["documents"])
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
              if (typeof ragDropzoneTargetId !== 'undefined') ragDropzoneTargetId = '';
              const newForm = document.getElementById('rag-new-collection-form');
              if (newForm) newForm.classList.add('hidden');
              const newInput = document.getElementById('rag-new-collection-name');
              if (newInput) {
                newInput.value = '';
                newInput.setAttribute('aria-invalid', 'false');
              }
              const newErr = document.getElementById('rag-new-collection-error');
              if (newErr) {
                newErr.textContent = '';
                newErr.classList.add('hidden');
              }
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

    def test_dropzone_target_matches_display_order_when_lower_checked_first(
        self,
    ) -> None:
        self.state.collections = [
            {
                "id": "col-api-specs",
                "name": "API Specs",
                "file_count": 1,
                "documents": [
                    {"id": "doc-auth", "filename": "auth-guide.md", "chunk_count": 12}
                ],
            },
            {
                "id": "col-product-notes",
                "name": "Product Notes",
                "file_count": 1,
                "documents": [
                    {"id": "doc-road", "filename": "roadmap.md", "chunk_count": 6}
                ],
            },
        ]
        self.page.evaluate(
            """() => {
              activeRagCollectionIds = [];
              ragDropzoneTargetId = '';
              saveActiveRagCollections();
              return fetchRagCollections();
            }"""
        )
        self.page.wait_for_selector(
            ".rag-collection-card[data-col-id='col-product-notes']", timeout=5000
        )

        # Check lower collection first, then upper collection second
        self.page.locator(
            ".rag-collection-checkbox[data-col-id='col-product-notes']"
        ).check()
        self.page.locator(
            ".rag-collection-checkbox[data-col-id='col-api-specs']"
        ).check()

        # Display order puts API Specs first, so selector and drop target must both be API Specs
        self.assertEqual(
            self.page.locator("#rag-dropzone-target-select").input_value(),
            "col-api-specs",
        )
        self.assertEqual(
            self.page.locator("#rag-dropzone-target").inner_text().strip(),
            "Uploads into API Specs",
        )

        # Drop a file onto #rag-dropzone and verify it routes to col-api-specs
        self.page.evaluate(
            """() => {
              const dz = document.getElementById('rag-dropzone');
              const dt = new DataTransfer();
              dt.items.add(new File(['spec body'], 'openapi.yaml', { type: 'text/yaml' }));
              dz.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
            }"""
        )
        self.page.wait_for_function(
            """() => {
              const card = document.querySelector(".rag-collection-card[data-col-id='col-api-specs']");
              return card && [...card.querySelectorAll('.rag-file-item:not(.is-indexing) .rag-file-name')]
                .some(el => el.textContent === 'openapi.yaml');
            }""",
            timeout=5000,
        )
        self.assertEqual(
            self.state.uploaded_targets[-1], ("col-api-specs", "openapi.yaml")
        )

    def test_changing_dropzone_target_dropdown_routes_click_and_drop_uploads(
        self,
    ) -> None:
        self.state.collections = [
            {
                "id": "col-api-specs",
                "name": "API Specs",
                "file_count": 1,
                "documents": [
                    {"id": "doc-auth", "filename": "auth-guide.md", "chunk_count": 12}
                ],
            },
            {
                "id": "col-product-notes",
                "name": "Product Notes",
                "file_count": 1,
                "documents": [
                    {"id": "doc-road", "filename": "roadmap.md", "chunk_count": 6}
                ],
            },
        ]
        self.page.evaluate(
            """() => {
              activeRagCollectionIds = ['col-api-specs', 'col-product-notes'];
              ragDropzoneTargetId = '';
              saveActiveRagCollections();
              return fetchRagCollections();
            }"""
        )
        self.page.wait_for_selector(
            ".rag-collection-card[data-col-id='col-product-notes']", timeout=5000
        )

        # Explicitly choose Product Notes in the dropzone dropdown
        self.page.locator("#rag-dropzone-target-select").select_option(
            "col-product-notes"
        )
        self.assertEqual(
            self.page.locator("#rag-dropzone-target").inner_text().strip(),
            "Uploads into Product Notes",
        )
        # Active chat checkboxes remain unchanged
        self.assertTrue(
            self.page.locator(
                ".rag-collection-checkbox[data-col-id='col-api-specs']"
            ).is_checked()
        )
        self.assertTrue(
            self.page.locator(
                ".rag-collection-checkbox[data-col-id='col-product-notes']"
            ).is_checked()
        )

        # Drag-and-drop routes to Product Notes
        self.page.evaluate(
            """() => {
              const dz = document.getElementById('rag-dropzone');
              const dt = new DataTransfer();
              dt.items.add(new File(['notes'], 'release-notes.md', { type: 'text/markdown' }));
              dz.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
            }"""
        )
        self.page.wait_for_function(
            """() => {
              const card = document.querySelector(".rag-collection-card[data-col-id='col-product-notes']");
              return card && [...card.querySelectorAll('.rag-file-item:not(.is-indexing) .rag-file-name')]
                .some(el => el.textContent === 'release-notes.md');
            }""",
            timeout=5000,
        )
        self.assertEqual(
            self.state.uploaded_targets[-1], ("col-product-notes", "release-notes.md")
        )

        # Click-picker routes to Product Notes even if Product Notes checkbox is unchecked
        self.page.locator(
            ".rag-collection-checkbox[data-col-id='col-product-notes']"
        ).uncheck()
        self.assertEqual(
            self.page.locator("#rag-dropzone-target-select").input_value(),
            "col-product-notes",
        )
        self.page.locator("#rag-file-input").set_input_files(
            {
                "name": "picked-spec.txt",
                "mimeType": "text/plain",
                "buffer": b"picked content",
            }
        )
        self.page.wait_for_function(
            """() => {
              const card = document.querySelector(".rag-collection-card[data-col-id='col-product-notes']");
              return card && [...card.querySelectorAll('.rag-file-item:not(.is-indexing) .rag-file-name')]
                .some(el => el.textContent === 'picked-spec.txt');
            }""",
            timeout=5000,
        )
        self.assertEqual(
            self.state.uploaded_targets[-1], ("col-product-notes", "picked-spec.txt")
        )

    def test_empty_drawer_mutes_dropzone_and_focuses_new_collection_form(self) -> None:
        self.state.collections = []
        self.page.evaluate(
            """() => {
              activeRagCollectionIds = [];
              ragDropzoneTargetId = '';
              saveActiveRagCollections();
              return fetchRagCollections();
            }"""
        )
        empty_el = self.page.locator("#rag-collections-list .rag-collections-empty")
        empty_el.wait_for(state="visible", timeout=5000)
        self.assertEqual(
            empty_el.inner_text().strip(),
            "No saved collections yet. Create a collection above to index files locally.",
        )
        self.assertEqual(
            self.page.locator("#rag-dropzone-target").inner_text().strip(),
            "Create a collection above to index files",
        )
        self.assertTrue(
            self.page.locator("#rag-dropzone").evaluate(
                "el => el.classList.contains('is-muted')"
            )
        )
        self.assertTrue(self.page.locator("#rag-dropzone-target-select").is_disabled())

        # Clicking the muted dropzone focuses #rag-new-collection-name instead of opening a dialog
        self.page.locator("#rag-dropzone-text").click()
        self.page.locator("#rag-new-collection-form").wait_for(
            state="visible", timeout=5000
        )
        focused_id = self.page.evaluate("() => document.activeElement?.id || ''")
        self.assertEqual(focused_id, "rag-new-collection-name")
        self.assertTrue(
            self.page.locator("#pai-dialog-modal").evaluate(
                "el => el.classList.contains('hidden')"
            )
        )

    def test_new_collection_form_inline_validation_and_focus_retention(self) -> None:
        self.page.locator("#btn-new-rag-collection").click()
        self.page.locator("#rag-new-collection-form").wait_for(
            state="visible", timeout=5000
        )

        # Submit blank text
        self.page.locator("#rag-new-collection-name").fill("   ")
        self.page.locator("#btn-submit-rag-collection").click()
        err = self.page.locator("#rag-new-collection-error")
        err.wait_for(state="visible", timeout=5000)
        self.assertEqual(err.get_attribute("role"), "alert")
        self.assertIn("cannot be empty", err.inner_text().lower())
        self.assertEqual(
            self.page.locator("#rag-new-collection-name").get_attribute("aria-invalid"),
            "true",
        )
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "rag-new-collection-name",
        )

        if CAPTURE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/hugur_docs_drawer_validation.png")

        # Submit case-insensitive duplicate
        self.page.locator("#rag-new-collection-name").fill("api specs")
        self.page.locator("#btn-submit-rag-collection").click()
        self.assertIn("already exists", err.inner_text().lower())
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.id || ''"),
            "rag-new-collection-name",
        )

        # Typing clears validation error
        self.page.locator("#rag-new-collection-name").fill("Design Docs")
        self.assertTrue(err.evaluate("el => el.classList.contains('hidden')"))
        self.assertEqual(
            self.page.locator("#rag-new-collection-name").get_attribute("aria-invalid"),
            "false",
        )

    def test_inline_collection_rename_flow_persists_and_updates_selector(self) -> None:
        self.state.collections = [
            {
                "id": "col-api-specs",
                "name": "API Specs",
                "file_count": 2,
                "documents": [
                    {"id": "doc-open", "filename": "openapi.yaml", "chunk_count": 10},
                    {"id": "doc-auth", "filename": "auth-guide.md", "chunk_count": 12},
                ],
            },
            {
                "id": "col-product-notes",
                "name": "Product Notes",
                "file_count": 1,
                "documents": [
                    {"id": "doc-road", "filename": "roadmap.md", "chunk_count": 6}
                ],
            },
        ]
        self.page.evaluate(
            """() => {
              activeRagCollectionIds = ['col-api-specs', 'col-product-notes'];
              ragDropzoneTargetId = '';
              saveActiveRagCollections();
              return fetchRagCollections();
            }"""
        )
        self.page.wait_for_selector(
            ".rag-collection-card[data-col-id='col-product-notes']", timeout=5000
        )

        # Open inline rename on API Specs
        self.page.locator(
            "[data-action='rename-rag-collection'][data-col-id='col-api-specs']"
        ).click()
        rename_input = self.page.locator(
            ".rag-collection-rename-input[data-col-id='col-api-specs']"
        )
        rename_input.wait_for(state="visible", timeout=5000)

        if CAPTURE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/hugur_docs_drawer_inline_rename.png")

        # Pressing Escape cancels rename without closing drawer
        rename_input.press("Escape")
        self.assertEqual(rename_input.count(), 0)
        self.assertFalse(
            self.page.locator("#documents-drawer").evaluate(
                "el => el.classList.contains('collapsed')"
            )
        )

        # Reopen rename, submit blank -> inline alert shown
        self.page.locator(
            "[data-action='rename-rag-collection'][data-col-id='col-api-specs']"
        ).click()
        rename_input.fill("   ")
        self.page.locator(
            "[data-action='save-rag-collection-rename'][data-col-id='col-api-specs']"
        ).click()
        rename_err = self.page.locator("#rag-rename-error-col-api-specs")
        rename_err.wait_for(state="visible", timeout=5000)
        self.assertEqual(rename_err.get_attribute("role"), "alert")

        # Enter valid name and press Enter to save
        rename_input.fill("Core API Specs")
        rename_input.press("Enter")
        self.page.wait_for_function(
            """() => {
              const card = document.querySelector(".rag-collection-card[data-col-id='col-api-specs']");
              return card && card.querySelector('.rag-collection-name')?.textContent === 'Core API Specs';
            }""",
            timeout=5000,
        )
        self.assertEqual(self.state.rename_calls, [("col-api-specs", "Core API Specs")])
        # Active checkbox & files preserved, dropzone selector & hint updated
        self.assertTrue(
            self.page.locator(
                ".rag-collection-checkbox[data-col-id='col-api-specs']"
            ).is_checked()
        )
        self.assertIn(
            "openapi.yaml",
            self.page.locator(
                ".rag-collection-card[data-col-id='col-api-specs']"
            ).inner_text(),
        )
        self.assertEqual(
            self.page.locator("#rag-dropzone-target").inner_text().strip(),
            "Uploads into Core API Specs",
        )
        selected_label = self.page.locator("#rag-dropzone-target-select").evaluate(
            "el => el.options[el.selectedIndex]?.textContent || ''"
        )
        self.assertEqual(selected_label, "Core API Specs")

    def test_rag_settings_panel_preset_validation_and_reindex(self) -> None:
        toggle_btn = self.page.locator("#btn-toggle-rag-settings")
        panel = self.page.locator("#rag-settings-panel")
        self.assertTrue(panel.evaluate("el => el.classList.contains('hidden')"))

        # Open RAG Settings panel
        toggle_btn.click()
        panel.wait_for(state="visible", timeout=5000)
        self.assertEqual(toggle_btn.get_attribute("aria-expanded"), "true")

        # Click 8K Local Preset -> 1000 / 100 / 4
        self.page.locator("#btn-rag-preset-8k").click()
        self.page.wait_for_function(
            "() => document.getElementById('rag-setting-chunk-size')?.value === '1000' && document.getElementById('rag-setting-top-k')?.value === '4'",
            timeout=5000,
        )
        self.assertEqual(self.state.rag_settings["chunk_size"], 1000)
        self.assertEqual(self.state.rag_settings["chunk_overlap"], 100)
        self.assertEqual(self.state.rag_settings["top_k"], 4)

        if CAPTURE_SCREENSHOTS:
            self.page.screenshot(path="/tmp/hugur_rag_settings_drawer.png")

        # Switch to Keyword search mode and verify buildChatSubmitPayload includes rag_top_k & rag_search_mode
        self.page.locator("#btn-rag-mode-keyword").click()
        self.page.wait_for_function(
            "() => document.getElementById('btn-rag-mode-keyword')?.getAttribute('aria-pressed') === 'true'",
            timeout=5000,
        )
        chat_payload = self.page.evaluate(
            "() => buildChatSubmitPayload({ prompt: 'Explain auth', collectionIds: ['col-api-specs'] })"
        )
        self.assertEqual(chat_payload["rag_top_k"], 4)
        self.assertEqual(chat_payload["rag_search_mode"], "keyword")

        # Client-side negative control: overlap >= chunk_size shows inline error
        self.page.locator("#rag-setting-chunk-overlap").fill("1000")
        self.page.locator("#rag-setting-chunk-overlap").dispatch_event("change")
        err_box = self.page.locator("#rag-settings-error")
        err_box.wait_for(state="visible", timeout=5000)
        self.assertIn("smaller than Chunk Size", err_box.inner_text())

        # Click Re-index All -> updates status without blocking
        self.page.locator("#btn-rag-reindex-all").click()
        self.page.wait_for_function(
            "() => document.getElementById('rag-footer-status')?.textContent === 'Local Docs · nomic-embed-text'",
            timeout=5000,
        )
        self.assertEqual(self.state.reindex_calls, 1)

    def test_folder_upload_button_and_batch_filtering_skips_ignored_and_binaries(
        self,
    ) -> None:
        folder_btn = self.page.locator(
            ".rag-collection-card[data-col-id='col-api-specs'] [data-action='upload-folder-to-rag-collection']"
        )
        self.assertEqual(folder_btn.count(), 1)
        self.assertEqual(folder_btn.inner_text().strip(), "+ Add Folder")
        self.assertTrue(
            self.page.locator("#rag-folder-input").evaluate(
                "el => el.hasAttribute('webkitdirectory') && el.multiple"
            )
        )

        # Simulate nested folder batch with supported, ignored dir (.git, node_modules), image, and binary
        batch_result = self.page.evaluate(
            """async () => {
              const makeRelFile = (content, name, relPath) => {
                const f = new File([content], name, { type: 'text/plain' });
                Object.defineProperty(f, 'webkitRelativePath', { value: relPath });
                return f;
              };
              const files = [
                makeRelFile('# API v1', 'endpoints.md', 'docs/api/endpoints.md'),
                makeRelFile('print("hi")', 'client.py', 'docs/sdk/client.py'),
                makeRelFile('ref: refs/heads/main', 'HEAD', 'docs/.git/HEAD'),
                makeRelFile('module.exports = {}', 'index.js', 'docs/node_modules/pkg/index.js'),
                makeRelFile('fakeimg', 'diagram.png', 'docs/diagram.png'),
                makeRelFile('MZ...', 'tool.exe', 'docs/tool.exe'),
              ];
              return await uploadBatchToRagCollection(files, 'col-api-specs', { isBatch: true });
            }"""
        )
        self.assertEqual(batch_result["uploaded"], 2)
        self.assertEqual(batch_result["skipped"], 4)
        self.assertEqual(batch_result["failed"], 0)
        uploaded_names = [p["name"] for p in self.state.uploaded_payloads]
        self.assertEqual(sorted(uploaded_names), ["client.py", "endpoints.md"])


if __name__ == "__main__":
    unittest.main()
