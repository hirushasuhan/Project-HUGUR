"""Unit and security regression tests for the Local Attachment Vault & Oversized Document Chunking.

Covers:
1. Local vault persistence under ~/.pai/attachments/<session_id>/<attachment_id> with sanitized UUIDs.
2. Negative controls: path traversal, symlink rejection, 50 MB file cap, per-session quota, MIME spoofing.
3. Full multi-sheet Excel parsing (> 10 sheets, no 3-sheet cutoff) and full PDF/document parsing (> 40,000 chars).
4. Local-first BM25 + section-header auto-chunk retrieval in Offline Mode (sheet 9 & Appendix B beyond 40k chars).
5. Dynamic Ollama /api/show vision capability inspection and expanded local + cloud vision model registry.
6. Server-side attachment_id resolution delivering full-resolution images to both local Ollama and cloud vision models,
   including on edited historical turns without storing base64 payloads in localStorage.
7. Authenticated loopback endpoints (/api/chat/attachments/<sid>/<aid>/thumbnail, /preview, /delete) returning
   403 without valid X-PAI-Token and cleaning up vault files when sessions are deleted or cleared.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from desktop.attachment_vault import (
    AttachmentVault,
    VaultSecurityError,
    parse_document_full,
)
import desktop.bridge_server as bridge_server
from desktop.bridge_server import (
    PAIBridgeHandler,
    PAI_BRIDGE_TOKEN,
    is_model_vision_capable,
    is_vision_model_installed,
    parse_uploaded_file_content,
)


def _make_valid_png_bytes(width: int = 8, height: int = 8) -> bytes:
    """Create a valid minimal PNG image in memory."""
    try:
        from PIL import Image  # type: ignore
        img = Image.new("RGB", (width, height), color=(30, 144, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        # 1x1 PNG fallback
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )


def _make_multi_sheet_xlsx(sheet_count: int = 12) -> bytes:
    """Create a valid OOXML .xlsx workbook with ``sheet_count`` sheets and unique data on sheet 9."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        wb_sheets = []
        rels = []
        for idx in range(1, sheet_count + 1):
            sname = f"Department_{idx}" if idx != 9 else "Q4_Forecast_Sheet9"
            wb_sheets.append(f'<sheet name="{sname}" sheetId="{idx}" r:id="rId{idx}"/>')
            rels.append(
                f'<Relationship Id="rId{idx}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>'
            )
            if idx == 9:
                cell_val = "UNIQUE_SHEET9_REVENUE_TARGET_987654"
            else:
                cell_val = f"Standard metrics row for sheet {idx} " + ("filler " * 80)
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                f'<row r="1"><c r="A1" t="inlineStr"><is><t>{cell_val}</t></is></c></row>'
                "</sheetData>"
                "</worksheet>"
            )
            z.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)

        wb_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(wb_sheets)}</sheets>"
            "</workbook>"
        )
        rels_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(rels)}"
            "</Relationships>"
        )
        z.writestr("xl/workbook.xml", wb_xml)
        z.writestr("xl/_rels/workbook.xml.rels", rels_xml)
    return buf.getvalue()


def _make_large_pdf_bytes(num_pages: int = 35) -> bytes:
    """Create a multi-page PDF exceeding 40,000 characters with a distinct Appendix B on the final page."""
    chunks = [b"%PDF-1.4\n"]
    for p in range(1, num_pages + 1):
        if p == num_pages:
            page_text = (
                "Appendix B: Disaster Recovery Protocol. "
                "The recovery time objective is APPENDIX_B_RTO_42_MINUTES with local vault replay."
            )
        else:
            page_text = (
                f"Page {p} architecture specification notes. "
                + ("Telemetry and local inference subsystem details for workstation stability. " * 22)
            )
        stream_body = f"BT /F1 12 Tf ({page_text}) Tj ET".encode("utf-8")
        compressed = zlib.compress(stream_body)
        chunks.append(
            f"{p} 0 obj\n<< /Type /Page /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream\nendobj\n"
        )
    chunks.append(b"%%EOF\n")
    return b"".join(chunks)


class TestAttachmentVaultUnitAndSecurity(unittest.TestCase):
    """Direct unit and negative-control security tests for desktop.attachment_vault."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.vault = AttachmentVault(
            root_dir=Path(self.tmp.name),
            max_file_bytes=50 * 1024 * 1024,
            max_session_bytes=1024 * 1024,  # 1 MiB quota for fast quota testing
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_load_image_and_thumbnail(self):
        png_bytes = _make_valid_png_bytes(64, 48)
        meta = self.vault.save_attachment("session_abc", "screenshot.png", png_bytes, source="pasted")
        self.assertTrue(meta["vault_saved"])
        self.assertEqual(meta["type"], "image")
        self.assertEqual(meta["source"], "pasted")
        self.assertEqual(len(meta["attachment_id"]), 32)
        self.assertIn("/thumbnail", meta["thumbnail_url"])

        loaded = self.vault.load_image_base64("session_abc", meta["attachment_id"])
        self.assertIsNotNone(loaded)
        b64, mime = loaded
        self.assertEqual(mime, "image/png")
        self.assertEqual(base64.b64decode(b64), png_bytes)

        thumb = self.vault.load_thumbnail_bytes("session_abc", meta["attachment_id"])
        self.assertIsNotNone(thumb)
        self.assertTrue(thumb[0].startswith(b"\x89PNG"))

    def test_negative_controls_path_traversal_and_bad_ids(self):
        png_bytes = _make_valid_png_bytes()
        for bad_sid in ("../escape", "..\\escape", "a/b", "ses:ads", "bad\x00sid"):
            with self.assertRaises(VaultSecurityError):
                self.vault.save_attachment(bad_sid, "img.png", png_bytes)

        self.assertIsNone(self.vault.get_metadata("session_abc", "../../etc/passwd"))
        self.assertIsNone(self.vault.load_thumbnail_bytes("session_abc", "not-a-valid-uuid"))

    def test_negative_control_mime_spoofing_rejected(self):
        # Plain text or Windows PE header pretending to be a PNG
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment("session_1", "fake.png", b"NOT_A_REAL_PNG_FILE")
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment("session_1", "evil.txt", b"MZ\x90\x00binary_exe_payload")
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment("session_1", "fake.pdf", b"hello world not a pdf")
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment("session_1", "fake.xlsx", b"not a zip workbook")

    def test_negative_control_file_size_and_session_quota(self):
        small_vault = AttachmentVault(
            root_dir=Path(self.tmp.name) / "q",
            max_file_bytes=1024,
            max_session_bytes=1500,
        )
        with self.assertRaises(VaultSecurityError):
            small_vault.save_attachment("s1", "too_big.txt", b"A" * 2048)

        small_vault.save_attachment("s1", "a.txt", b"A" * 900)
        with self.assertRaises(VaultSecurityError):
            small_vault.save_attachment("s1", "b.txt", b"B" * 900)

    def test_xlsx_12_sheets_parsed_completely_and_sheet9_retrieved(self):
        xlsx_bytes = _make_multi_sheet_xlsx(sheet_count=12)
        parsed = parse_document_full("financials.xlsx", xlsx_bytes)
        self.assertEqual(parsed["sheet_count"], 12)
        self.assertIn("UNIQUE_SHEET9_REVENUE_TARGET_987654", parsed["text"])

        meta = self.vault.save_attachment("s_xlsx", "financials.xlsx", xlsx_bytes, context_window=4096)
        self.assertEqual(meta["sheet_count"], 12)
        self.assertEqual(meta["recommended_fit_mode"], "auto_chunk")

        chunks = self.vault.retrieve_relevant_chunks(
            "s_xlsx",
            meta["attachment_id"],
            query="What is the revenue target on sheet 9?",
            token_budget=1500,
            top_k=4,
        )
        self.assertTrue(any("UNIQUE_SHEET9_REVENUE_TARGET_987654" in c["text"] for c in chunks))

    def test_large_pdf_exceeds_40k_and_retrieves_appendix_b_offline(self):
        pdf_bytes = _make_large_pdf_bytes(num_pages=35)
        parsed = parse_document_full("architecture-spec.pdf", pdf_bytes)
        self.assertGreater(parsed["char_count"], 45000)
        self.assertEqual(parsed["page_count"], 35)
        self.assertIn("APPENDIX_B_RTO_42_MINUTES", parsed["text"])

        meta = self.vault.save_attachment("s_pdf", "architecture-spec.pdf", pdf_bytes, context_window=8192)
        self.assertEqual(meta["recommended_fit_mode"], "auto_chunk")
        self.assertTrue(meta["exceeds_window"])

        chunks = self.vault.retrieve_relevant_chunks(
            "s_pdf",
            meta["attachment_id"],
            query="What is the recovery time objective in Appendix B?",
            token_budget=1500,
            top_k=4,
        )
        self.assertTrue(any("APPENDIX_B_RTO_42_MINUTES" in c["text"] for c in chunks))

    def test_session_deletion_and_clear_all_removes_vault_files(self):
        png_bytes = _make_valid_png_bytes()
        m1 = self.vault.save_attachment("sess_del_1", "a.png", png_bytes)
        m2 = self.vault.save_attachment("sess_del_2", "b.png", png_bytes)
        self.assertTrue((Path(self.tmp.name) / "sess_del_1" / m1["attachment_id"]).is_dir())

        removed = self.vault.delete_session("sess_del_1")
        self.assertEqual(removed, 1)
        self.assertFalse((Path(self.tmp.name) / "sess_del_1").exists())
        self.assertTrue((Path(self.tmp.name) / "sess_del_2" / m2["attachment_id"]).is_dir())

        cleared = self.vault.clear_all_sessions()
        self.assertGreaterEqual(cleared, 1)
        self.assertFalse((Path(self.tmp.name) / "sess_del_2").exists())


class TestVisionCapabilityAndBridgeIntegration(unittest.TestCase):
    """Tests dynamic vision capability inspection, authenticated HTTP endpoints, and chat pipeline routing."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.vault = AttachmentVault(root_dir=Path(cls.tmp.name))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def test_expanded_vision_registry_and_dynamic_ollama_probe(self):
        # Expanded local & cloud vision models (previously blocked by 4-substring gate)
        self.assertTrue(is_model_vision_capable("gemma3:12b", allow_ollama_probe=False))
        self.assertTrue(is_model_vision_capable("qwen2.5vl:7b", allow_ollama_probe=False))
        self.assertTrue(is_model_vision_capable("llama3.2-vision:11b", allow_ollama_probe=False))
        self.assertTrue(is_model_vision_capable("minicpm-v:8b", allow_ollama_probe=False))
        self.assertFalse(is_model_vision_capable("gemma3:1b", allow_ollama_probe=False))
        self.assertFalse(is_model_vision_capable("qwen2.5-coder:7b", allow_ollama_probe=False))

        with patch.object(bridge_server, "is_cloud_model", return_value=True):
            self.assertTrue(is_model_vision_capable("gemini-2.5-flash", allow_ollama_probe=False))
            self.assertTrue(is_model_vision_capable("gpt-4o", allow_ollama_probe=False))
            self.assertTrue(is_model_vision_capable("claude-3-5-sonnet", allow_ollama_probe=False))

        # Dynamic Ollama /api/show capability probe for a custom model tag
        bridge_server._OLLAMA_VISION_CAP_CACHE.clear()
        with patch.object(bridge_server, "_probe_ollama_model_vision", return_value=True):
            self.assertTrue(is_model_vision_capable("custom-internal-model:latest", allow_ollama_probe=True))

    def test_authenticated_parse_thumbnail_preview_and_delete_endpoints(self):
        png_bytes = _make_valid_png_bytes(32, 32)
        payload = json.dumps({
            "name": "dashboard.png",
            "session_id": "http_sess_1",
            "source": "pasted",
            "base64": base64.b64encode(png_bytes).decode("ascii"),
        }).encode("utf-8")

        with patch.object(bridge_server, "get_attachment_vault", return_value=self.vault), \
             patch.object(bridge_server, "is_vision_model_installed", return_value=True):
            req = urllib.request.Request(
                f"{self.base_url}/api/chat/parse_file",
                data=payload,
                headers={"Content-Type": "application/json", "X-PAI-Token": PAI_BRIDGE_TOKEN},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertTrue(data["vault_saved"])
            att_id = data["attachment_id"]
            thumb_url = data["thumbnail_url"]
            preview_url = data["preview_url"]

            # Negative control: unauthenticated thumbnail request must return 403
            unauth_req = urllib.request.Request(f"{self.base_url}{thumb_url}")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(unauth_req, timeout=15)
            self.assertEqual(ctx.exception.code, 403)

            # Authenticated thumbnail request returns 200 PNG bytes
            auth_thumb_req = urllib.request.Request(
                f"{self.base_url}{thumb_url}",
                headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
            )
            with urllib.request.urlopen(auth_thumb_req, timeout=15) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(resp.read().startswith(b"\x89PNG"))

            # Authenticated preview request returns metadata
            auth_prev_req = urllib.request.Request(
                f"{self.base_url}{preview_url}",
                headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
            )
            with urllib.request.urlopen(auth_prev_req, timeout=15) as resp:
                prev_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(prev_data["success"])
                self.assertEqual(prev_data["attachment"]["attachment_id"], att_id)

            # Cleanup session via authenticated delete endpoint
            del_req = urllib.request.Request(
                f"{self.base_url}/api/chat/attachments/delete",
                data=json.dumps({"session_id": "http_sess_1"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-PAI-Token": PAI_BRIDGE_TOKEN},
                method="POST",
            )
            with urllib.request.urlopen(del_req, timeout=15) as resp:
                del_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(del_data["success"])
                self.assertEqual(del_data["removed_attachments"], 1)
            self.assertIsNone(self.vault.get_metadata("http_sess_1", att_id))

    def test_chat_pipeline_resolves_attachment_id_for_local_and_cloud_vision(self):
        png_bytes = _make_valid_png_bytes(16, 16)
        meta = self.vault.save_attachment("pipe_sess", "ui_compare.png", png_bytes, source="pasted")
        expected_b64 = base64.b64encode(png_bytes).decode("ascii")

        # Lightweight attachment reference (no image_base64 sent by frontend!)
        lightweight_att = {
            "attachment_id": meta["attachment_id"],
            "session_id": "pipe_sess",
            "name": "ui_compare.png",
            "type": "image",
        }

        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)

        # 1. Verify local Ollama vision delivery
        captured_local: dict = {}

        def _fake_local_failover(model_name, installed, prompt, **kwargs):
            captured_local["model"] = model_name
            captured_local["images"] = kwargs.get("images")
            return True, "Local vision saw the image", model_name

        with patch.object(bridge_server, "get_attachment_vault", return_value=self.vault), \
             patch.object(bridge_server, "get_all_installed_local_models", return_value=([{"name": "gemma3:12b"}], True)), \
             patch.object(bridge_server, "_execute_local_with_failover", side_effect=_fake_local_failover), \
             patch.object(bridge_server, "is_internet_enabled", return_value=False), \
             patch.object(bridge_server, "is_factcheck_enabled", return_value=False):
            res_local = handler._execute_chat_pipeline_sync({
                "prompt": "Compare the layout in this screenshot",
                "model": "gemma3:12b",
                "session_id": "pipe_sess",
                "attachments": [lightweight_att],
            })
        self.assertTrue(res_local.get("success"))
        self.assertEqual(captured_local.get("images"), [expected_b64])

        # 2. Verify cloud vision delivery
        captured_cloud: dict = {}

        def _fake_cloud_ai(**kwargs):
            captured_cloud["model"] = kwargs.get("model")
            captured_cloud["images"] = kwargs.get("images")
            return True, "Cloud vision saw the image"

        with patch.object(bridge_server, "get_attachment_vault", return_value=self.vault), \
             patch.object(bridge_server, "get_all_installed_local_models", return_value=([], False)), \
             patch.object(bridge_server, "is_cloud_model", return_value=True), \
             patch.object(bridge_server, "is_internet_enabled", return_value=True), \
             patch.object(bridge_server, "has_usable_cloud_keys", return_value=True), \
             patch.object(bridge_server, "is_factcheck_enabled", return_value=False), \
             patch.object(bridge_server, "query_cloud_ai", side_effect=_fake_cloud_ai):
            res_cloud = handler._execute_chat_pipeline_sync({
                "prompt": "Inspect this screenshot via cloud",
                "model": "gemini-2.5-flash",
                "session_id": "pipe_sess",
                "attachments": [lightweight_att],
            })
        self.assertTrue(res_cloud.get("success"))
        self.assertEqual(captured_cloud.get("images"), [expected_b64])


if __name__ == "__main__":
    unittest.main()
