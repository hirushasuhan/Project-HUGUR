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
import time
import tracemalloc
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

import desktop.attachment_vault as attachment_vault  # noqa: E402
import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.attachment_vault import (  # noqa: E402
    _MAX_PDF_CMAP_DEST_BYTES,
    _MAX_PDF_CMAP_RANGE_SPAN,
    MAX_PDF_TOTAL_DECOMP_BYTES,
    SAFE_THUMBNAIL_MIME_TYPES,
    AttachmentVault,
    VaultSecurityError,
    _decompress_pdf_stream_bounded,
    _extract_pdf_text_structured,
    _map_bytes_with_cmap,
    _parse_pdf_structured,
    _parse_tounicode_cmap,
    _tokenize_pdf_content_stream,
    parse_document_full,
    verify_mime_and_magic,
)
from desktop.bridge_server import (  # noqa: E402
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    is_model_vision_capable,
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
            page_text = f"Page {p} architecture specification notes. " + (
                "Telemetry and local inference subsystem details for workstation stability. "
                * 22
            )
        stream_body = f"BT /F1 12 Tf ({page_text}) Tj ET".encode()
        compressed = zlib.compress(stream_body)
        chunks.append(
            f"{p} 0 obj\n<< /Type /Page /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode(
                "ascii"
            )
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
        meta = self.vault.save_attachment(
            "session_abc", "screenshot.png", png_bytes, source="pasted"
        )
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
        self.assertIsNone(
            self.vault.load_thumbnail_bytes("session_abc", "not-a-valid-uuid")
        )

    def test_negative_control_symlink_in_vault_and_out_of_vault_rejected(self):
        """Symlinks targeting another in-vault session/attachment or outside the vault must be rejected before resolve()."""
        import stat as stat_mod
        from types import SimpleNamespace

        png_bytes = _make_valid_png_bytes(16, 16)
        victim_meta = self.vault.save_attachment(
            "session_victim", "secret.png", png_bytes
        )
        victim_aid = victim_meta["attachment_id"]
        victim_doc = self.vault.save_attachment(
            "session_victim", "notes.txt", b"TOP_SECRET_VICTIM_NOTE"
        )
        victim_doc_aid = victim_doc["attachment_id"]

        vault_root = self.vault._ensure_root()
        victim_session_dir = vault_root / "session_victim"
        victim_att_dir = victim_session_dir / victim_aid

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as outside_tmp:
            outside_dir = Path(outside_tmp)
            outside_file = outside_dir / "outside_secret.txt"
            outside_file.write_text("OUTSIDE_SECRET_PAYLOAD", encoding="utf-8")

            # 1. Session directory symlink targeting ANOTHER session inside the vault
            in_vault_session_link = vault_root / "session_alias"
            # 2. Session directory symlink targeting OUTSIDE the vault
            out_vault_session_link = vault_root / "session_escape"
            # 3. Attachment directory symlink inside a real session targeting another in-vault attachment
            attacker_session_dir = self.vault._safe_session_dir(
                "session_attacker", create=True
            )
            in_vault_att_aid = "a" * 32
            in_vault_att_link = attacker_session_dir / in_vault_att_aid
            # 4. Attachment directory symlink targeting OUTSIDE the vault
            out_vault_att_aid = "b" * 32
            out_vault_att_link = attacker_session_dir / out_vault_att_aid

            symlinks_created = False
            try:
                in_vault_session_link.symlink_to(
                    victim_session_dir, target_is_directory=True
                )
                out_vault_session_link.symlink_to(outside_dir, target_is_directory=True)
                in_vault_att_link.symlink_to(victim_att_dir, target_is_directory=True)
                out_vault_att_link.symlink_to(outside_dir, target_is_directory=True)
                symlinks_created = True
            except (OSError, NotImplementedError):
                # Fallback for unprivileged Windows environments without SeCreateSymbolicLinkPrivilege
                symlinks_created = False

            if symlinks_created:
                # Session-level in-vault symlink must NOT cross session identity
                with self.assertRaises(VaultSecurityError):
                    self.vault._safe_session_dir("session_alias", create=False)
                with self.assertRaises(VaultSecurityError):
                    self.vault._safe_attachment_dir(
                        "session_alias", victim_aid, create=False
                    )
                with self.assertRaises(VaultSecurityError):
                    self.vault.save_attachment("session_alias", "new.txt", b"hello")
                with self.assertRaises(VaultSecurityError):
                    self.vault.load_document_text("session_alias", victim_doc_aid)
                self.assertIsNone(self.vault.get_metadata("session_alias", victim_aid))
                self.assertIsNone(
                    self.vault.load_image_base64("session_alias", victim_aid)
                )
                self.assertIsNone(
                    self.vault.load_thumbnail_bytes("session_alias", victim_aid)
                )
                self.assertEqual(self.vault.delete_session("session_alias"), 0)
                self.assertTrue(victim_session_dir.is_dir())

                # Session-level out-of-vault symlink must be rejected
                with self.assertRaises(VaultSecurityError):
                    self.vault._safe_session_dir("session_escape", create=False)
                with self.assertRaises(VaultSecurityError):
                    self.vault.save_attachment("session_escape", "new.txt", b"hello")
                self.assertEqual(self.vault.delete_session("session_escape"), 0)
                self.assertTrue(outside_file.is_file())

                # Attachment-level in-vault symlink must NOT cross attachment identity
                with self.assertRaises(VaultSecurityError):
                    self.vault._safe_attachment_dir(
                        "session_attacker", in_vault_att_aid, create=False
                    )
                self.assertIsNone(
                    self.vault.get_metadata("session_attacker", in_vault_att_aid)
                )
                self.assertIsNone(
                    self.vault.load_image_base64("session_attacker", in_vault_att_aid)
                )
                self.assertIsNone(
                    self.vault.load_thumbnail_bytes(
                        "session_attacker", in_vault_att_aid
                    )
                )
                self.assertFalse(
                    self.vault.delete_attachment("session_attacker", in_vault_att_aid)
                )
                self.assertTrue(victim_att_dir.is_dir())

                # Attachment-level out-of-vault symlink must be rejected
                with self.assertRaises(VaultSecurityError):
                    self.vault._safe_attachment_dir(
                        "session_attacker", out_vault_att_aid, create=False
                    )
                self.assertIsNone(
                    self.vault.get_metadata("session_attacker", out_vault_att_aid)
                )

                # File-level symlinks inside a real attachment dir (in-vault and out-of-vault) must be rejected
                real_doc_meta = self.vault.save_attachment(
                    "session_attacker", "real.txt", b"normal text"
                )
                real_doc_dir = attacker_session_dir / real_doc_meta["attachment_id"]
                parsed_txt = real_doc_dir / "parsed.txt"
                parsed_txt.unlink()
                parsed_txt.symlink_to(
                    victim_session_dir / victim_doc_aid / "parsed.txt"
                )
                self.assertIsNone(
                    self.vault.load_document_text(
                        "session_attacker", real_doc_meta["attachment_id"]
                    )
                )

                parsed_txt.unlink()
                parsed_txt.symlink_to(outside_file)
                self.assertIsNone(
                    self.vault.load_document_text(
                        "session_attacker", real_doc_meta["attachment_id"]
                    )
                )
            else:
                # Exercise the pre-resolution lstat guard directly via mocked symlink mode
                real_lstat = os.lstat

                def _fake_symlink_lstat(p):
                    if Path(p).name in ("session_alias", in_vault_att_aid):
                        return SimpleNamespace(st_mode=stat_mod.S_IFLNK | 0o777)
                    return real_lstat(p)

                with patch(
                    "desktop.attachment_vault.os.lstat", side_effect=_fake_symlink_lstat
                ):
                    with self.assertRaises(VaultSecurityError):
                        self.vault._safe_session_dir("session_alias", create=False)
                    with self.assertRaises(VaultSecurityError):
                        self.vault._safe_attachment_dir(
                            "session_attacker", in_vault_att_aid, create=False
                        )

    def test_negative_control_windows_reparse_point_junction_rejected(self):
        """Windows directory junctions / reparse points (FILE_ATTRIBUTE_REPARSE_POINT) must be rejected before resolve()."""
        import stat as stat_mod
        from types import SimpleNamespace

        # Create real directories so Path.resolve() would otherwise succeed silently
        ses_dir = self.vault._safe_session_dir("session_junction", create=True)
        att_aid = "c" * 32
        att_dir = self.vault._safe_attachment_dir(
            "session_junction", att_aid, create=True
        )
        (att_dir / "meta.json").write_text(
            json.dumps({"attachment_id": att_aid}), encoding="utf-8"
        )

        real_lstat = os.lstat
        reparse_flag = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

        def _fake_session_reparse(p):
            if Path(p) == ses_dir:
                return SimpleNamespace(
                    st_mode=stat_mod.S_IFDIR | 0o755, st_file_attributes=reparse_flag
                )
            return real_lstat(p)

        with patch(
            "desktop.attachment_vault.os.lstat", side_effect=_fake_session_reparse
        ):
            with self.assertRaises(VaultSecurityError):
                self.vault._safe_session_dir("session_junction", create=False)
            self.assertIsNone(self.vault.get_metadata("session_junction", att_aid))

        def _fake_att_reparse(p):
            if Path(p) == att_dir:
                return SimpleNamespace(
                    st_mode=stat_mod.S_IFDIR | 0o755, st_file_attributes=reparse_flag
                )
            return real_lstat(p)

        with patch("desktop.attachment_vault.os.lstat", side_effect=_fake_att_reparse):
            with self.assertRaises(VaultSecurityError):
                self.vault._safe_attachment_dir(
                    "session_junction", att_aid, create=False
                )
            self.assertIsNone(self.vault.get_metadata("session_junction", att_aid))

    def test_negative_control_mime_spoofing_rejected(self):
        # Plain text or Windows PE header pretending to be a PNG
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment("session_1", "fake.png", b"NOT_A_REAL_PNG_FILE")
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment(
                "session_1", "evil.txt", b"MZ\x90\x00binary_exe_payload"
            )
        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment(
                "session_1", "fake.pdf", b"hello world not a pdf"
            )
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

        meta = self.vault.save_attachment(
            "s_xlsx", "financials.xlsx", xlsx_bytes, context_window=4096
        )
        self.assertEqual(meta["sheet_count"], 12)
        self.assertEqual(meta["recommended_fit_mode"], "auto_chunk")

        chunks = self.vault.retrieve_relevant_chunks(
            "s_xlsx",
            meta["attachment_id"],
            query="What is the revenue target on sheet 9?",
            token_budget=1500,
            top_k=4,
        )
        self.assertTrue(
            any("UNIQUE_SHEET9_REVENUE_TARGET_987654" in c["text"] for c in chunks)
        )

    def test_large_pdf_exceeds_40k_and_retrieves_appendix_b_offline(self):
        pdf_bytes = _make_large_pdf_bytes(num_pages=35)
        parsed = parse_document_full("architecture-spec.pdf", pdf_bytes)
        self.assertGreater(parsed["char_count"], 45000)
        self.assertEqual(parsed["page_count"], 35)
        self.assertIn("APPENDIX_B_RTO_42_MINUTES", parsed["text"])

        meta = self.vault.save_attachment(
            "s_pdf", "architecture-spec.pdf", pdf_bytes, context_window=8192
        )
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

    def test_negative_control_pdf_cumulative_decompression_budget_and_cleanup(self):
        """Multi-stream PDF bomb exceeding cumulative decompression budget raises VaultSecurityError and leaves no partial vault files."""
        chunk = zlib.compress(b"(" + b"A" * (1024 * 1024) + b") Tj", level=9)
        bomb_pdf = b"%PDF-1.4\n" + (b"stream\n" + chunk + b"\nendstream\n") * 20

        with self.assertRaises(VaultSecurityError):
            _parse_pdf_structured(bomb_pdf)

        with self.assertRaises(VaultSecurityError):
            parse_document_full("bomb.pdf", bomb_pdf)

        with self.assertRaises(VaultSecurityError):
            self.vault.save_attachment("s_pdf_bomb", "bomb.pdf", bomb_pdf)

        # Verify save_attachment cleaned up the temporary attachment directory on failure
        sess_dir = Path(self.tmp.name) / "s_pdf_bomb"
        if sess_dir.exists():
            self.assertEqual(list(sess_dir.iterdir()), [])

        # parse_uploaded_file_content must also reject the bomb instead of silently returning > budget
        res = bridge_server.parse_uploaded_file_content(
            "bomb.pdf", bomb_pdf, max_chars=None
        )
        self.assertFalse(res["success"])
        self.assertIn("cap", res["error"].lower())

    def test_negative_control_pdf_exact_budget_unconsumed_tail_and_stream_count_cap(
        self,
    ):
        """Single oversized stream (unconsumed_tail) and excessive stream count must raise VaultSecurityError while exact-budget streams succeed."""
        payload = b"(" + b"B" * 100 + b") Tj"
        compressed = zlib.compress(payload, level=9)
        pdf_bytes = b"%PDF-1.4\nstream\n" + compressed + b"\nendstream\n%%EOF"

        # Exact budget succeeds
        text, sections, _pages = _parse_pdf_structured(
            pdf_bytes, max_decomp_bytes=len(payload)
        )
        self.assertIn("B" * 100, text)
        self.assertEqual(len(sections), 1)

        # 1 byte smaller budget triggers unconsumed_tail / over-budget rejection
        with self.assertRaises(VaultSecurityError):
            _parse_pdf_structured(pdf_bytes, max_decomp_bytes=len(payload) - 1)

        # Stream count cap enforced
        tiny_stream = zlib.compress(b"(ok) Tj", level=9)
        many_streams_pdf = (
            b"%PDF-1.4\n" + (b"stream\n" + tiny_stream + b"\nendstream\n") * 6
        )
        with self.assertRaises(VaultSecurityError):
            _parse_pdf_structured(
                many_streams_pdf,
                max_decomp_bytes=MAX_PDF_TOTAL_DECOMP_BYTES,
                max_streams=5,
            )

    def test_negative_control_pdf_pypdf_path_enforces_cumulative_char_cap(self):
        """Optional pypdf path must enforce cumulative extracted character cap and not swallow VaultSecurityError."""
        import types

        class _FakePage:
            def __init__(self, text: str):
                self._text = text

            def extract_text(self) -> str:
                return self._text

        class _FakeReader:
            def __init__(self, _stream):
                self.pages = [_FakePage("X" * 600), _FakePage("Y" * 600)]

        fake_pypdf = types.ModuleType("pypdf")
        fake_pypdf.PdfReader = _FakeReader  # type: ignore[attr-defined]

        with patch.dict(sys.modules, {"pypdf": fake_pypdf}):
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(b"%PDF-1.4\n%%EOF", max_decomp_bytes=1000)

            with self.assertRaises(VaultSecurityError):
                _extract_pdf_text_structured(b"%PDF-1.4\n%%EOF", max_decomp_bytes=1000)

    def test_pdf_multi_library_fallback_and_caps_in_attachment_vault(self):
        """_extract_pdf_text_structured tries pypdf, PyPDF2, fitz, and pdfplumber and enforces caps on each."""
        import types

        class _FitzPage:
            def __init__(self, text: str):
                self._text = text

            def get_text(self, mode: str = "text") -> str:
                return self._text

        class _FitzDoc:
            def __init__(self, pages):
                self._pages = pages
                self.closed = False

            def __iter__(self):
                return iter(self._pages)

            def close(self):
                self.closed = True

        fitz_doc = _FitzDoc([_FitzPage("Fitz Page One"), _FitzPage("Fitz Page Two")])
        fake_fitz = types.ModuleType("fitz")
        fake_fitz.open = lambda stream=None, filetype=None: fitz_doc  # type: ignore[attr-defined]

        with patch.dict(
            sys.modules,
            {"pypdf": None, "PyPDF2": None, "fitz": fake_fitz, "pdfplumber": None},
        ):
            text, sections, pages = _parse_pdf_structured(b"%PDF-1.4\n%%EOF")
            self.assertEqual(pages, 2)
            self.assertEqual(len(sections), 2)
            self.assertIn("Fitz Page One", text)
            self.assertIn("Fitz Page Two", text)
            self.assertTrue(fitz_doc.closed)

            # Page cap negative control on fitz path
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(b"%PDF-1.4\n%%EOF", max_streams=1)

        class _PlumberPage:
            def __init__(self, text: str):
                self._text = text

            def extract_text(self) -> str:
                return self._text

        class _PlumberPdf:
            def __init__(self, pages):
                self.pages = pages

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        fake_plumber = types.ModuleType("pdfplumber")
        fake_plumber.open = lambda _stream: _PlumberPdf(  # type: ignore[attr-defined]
            [_PlumberPage("Plumber Extracted")]
        )

        with patch.dict(
            sys.modules,
            {"pypdf": None, "PyPDF2": None, "fitz": None, "pdfplumber": fake_plumber},
        ):
            res = bridge_server.parse_uploaded_file_content(
                "doc.pdf", b"%PDF-1.4\n%%EOF"
            )
            self.assertTrue(res["success"])
            self.assertIn("Plumber Extracted", res["content"])
            self.assertEqual(res["page_count"], 1)

    def test_xlsx_numeric_sorting_inlinestr_and_doc_xls_parity(self):
        """Both parse_document_full and parse_uploaded_file_content sort sheets numerically, read inlineStr, and handle .doc/.xls."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
            # Add sheet10 before sheet2 to verify numeric sorting
            for idx in (1, 10, 2, 3, 4):
                xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    "<sheetData>"
                    f'<row r="1"><c r="A1" t="inlineStr"><is><t>INLINE_SHEET_{idx}</t></is></c></row>'
                    "</sheetData>"
                    "</worksheet>"
                )
                z.writestr(f"xl/worksheets/sheet{idx}.xml", xml.encode("utf-8"))
        xlsx_bytes = buf.getvalue()

        # Full vault parse reads all 5 sheets in numeric order
        full = parse_document_full("workbook.xlsx", xlsx_bytes)
        self.assertEqual(full["total_sheets"], 5)
        self.assertEqual(full["parsed_sheets"], 5)
        self.assertEqual(full["sheet_count"], 5)
        self.assertIn("INLINE_SHEET_10", full["text"])
        self.assertLess(
            full["text"].index("INLINE_SHEET_2"),
            full["text"].index("INLINE_SHEET_10"),
        )

        # Bridge parse caps at 3 sheets in numeric order (sheets 1, 2, 3 — NOT sheet 10)
        bridge_res = bridge_server.parse_uploaded_file_content(
            "workbook.xlsx", xlsx_bytes
        )
        self.assertTrue(bridge_res["success"])
        self.assertTrue(bridge_res["truncated"])
        self.assertEqual(bridge_res["total_sheets"], 5)
        self.assertEqual(bridge_res["parsed_sheets"], 3)
        self.assertEqual(bridge_res["sheet_count"], 5)
        self.assertIn(
            "Parsed 3 of 5 sheets (limit: 3)", bridge_res["truncation_reason"]
        )
        self.assertIn("INLINE_SHEET_1", bridge_res["content"])
        self.assertIn("INLINE_SHEET_2", bridge_res["content"])
        self.assertIn("INLINE_SHEET_3", bridge_res["content"])
        self.assertNotIn("INLINE_SHEET_10", bridge_res["content"])

        # .doc and .xls fallback paths extract printable ASCII safely on non-ZIP legacy blobs
        doc_parsed = parse_document_full(
            "legacy.doc", b"\xd0\xcf\x11\xe0Legacy Doc Body Text\x00\x00"
        )
        self.assertIn("Legacy Doc Body Text", doc_parsed["text"])
        xls_parsed = parse_document_full(
            "legacy.xls", b"\xd0\xcf\x11\xe0Legacy Xls Cell Value\x00\x00"
        )
        self.assertIn("Legacy Xls Cell Value", xls_parsed["text"])
        self.assertIsNone(xls_parsed["total_sheets"])
        self.assertIsNone(xls_parsed["parsed_sheets"])

    def test_pdf_tounicode_cmap_identity_h_octal_and_bfrange(self):
        """Pure-Python PDF parser decodes Canva-style Identity-H octal/hex CID streams via /ToUnicode CMaps."""
        cmap_bfchar = zlib.compress(
            b"/CIDInit /ProcSet findresource begin\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"4 beginbfchar\n"
            b"<0001> <0043>\n"  # C
            b"<0002> <0056>\n"  # V
            b"<0003> <0020>\n"  # space
            b"<0004> <004F>\n"  # O
            b"endbfchar\n"
            b"endcmap\n",
            level=9,
        )
        cmap_bfrange = zlib.compress(
            b"/CIDInit /ProcSet findresource begin\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfrange\n"
            b"<0001> <0003> <0041>\n"  # A, B, C
            b"<0010> <0011> [<0058> <0059>]\n"  # X, Y
            b"endbfrange\n"
            b"endcmap\n",
            level=9,
        )
        # Uses lowercase /f0, /f1 font names, Tm line breaks, octal escapes, and hex strings
        content_stream = zlib.compress(
            b"BT\n"
            b"/f0 12 Tf\n"
            b"1 0 0 1 40 700 Tm\n"
            b"[(\\000\\001\\000\\002\\000\\003\\000\\004)] TJ\n"
            b"/f1 12 Tf\n"
            b"1 0 0 1 40 680 Tm\n"
            b"<00010002000300100011> Tj\n"
            b"ET\n",
            level=9,
        )
        pdf_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Catalog/Pages 2 0 R>>\nendobj\n"
            b"2 0 obj\n<</Type/Pages/Kids[3 0 R]/Count 1>>\nendobj\n"
            b"3 0 obj\n<</Type/Page/Parent 2 0 R/Resources 4 0 R/Contents 9 0 R>>\nendobj\n"
            b"4 0 obj\n<</Font<</f0 5 0 R/f1 7 0 R>>>>\nendobj\n"
            b"5 0 obj\n<</Type/Font/Subtype/Type0/Encoding/Identity-H/ToUnicode 6 0 R>>\nendobj\n"
            b"6 0 obj\n<</Length "
            + str(len(cmap_bfchar)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + cmap_bfchar
            + b"\nendstream\nendobj\n"
            b"7 0 obj\n<</Type/Font/Subtype/Type0/Encoding/Identity-H/ToUnicode 8 0 R>>\nendobj\n"
            b"8 0 obj\n<</Length "
            + str(len(cmap_bfrange)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + cmap_bfrange
            + b"\nendstream\nendobj\n"
            b"9 0 obj\n<</Length "
            + str(len(content_stream)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + content_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            text, sections, pages = _parse_pdf_structured(pdf_bytes)
            self.assertEqual(pages, 1)
            self.assertEqual(len(sections), 1)
            self.assertIn("CV O", text)
            self.assertIn("ABCXY", text)
            self.assertNotIn(r"\000", text)
            self.assertNotIn("\x00", text)

            # bridge_server fallback must produce the exact same decoded text
            with patch.object(
                attachment_vault, "_extract_pdf_text_structured", return_value=None
            ):
                res = bridge_server.parse_uploaded_file_content("canva.pdf", pdf_bytes)
            self.assertTrue(res["success"])
            self.assertIn("CV O", res["content"])
            self.assertIn("ABCXY", res["content"])
            self.assertNotIn(r"\000", res["content"])

    def test_negative_control_pdf_unmapped_cid_glyphs_not_indexed_as_garbage(self):
        """PDF with Identity-H octal CID codes and no /ToUnicode CMap must not emit literal \\000 garbage."""
        content_stream = zlib.compress(
            b"BT /f0 12 Tf 1 0 0 1 40 700 Tm (\\000\\001\\000\\002\\000\\003\\000\\004) Tj ET\n",
            level=9,
        )
        pdf_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page/Resources<</Font<</f0 2 0 R>>>>/Contents 3 0 R>>\nendobj\n"
            b"2 0 obj\n<</Type/Font/Subtype/Type0/Encoding/Identity-H>>\nendobj\n"
            b"3 0 obj\n<</Length "
            + str(len(content_stream)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + content_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            text, sections, _pages = _parse_pdf_structured(pdf_bytes)
        self.assertEqual(text, "")
        self.assertEqual(sections, [])

    def test_negative_control_pdf_tounicode_bomb_and_bfrange_span_capped(self):
        """Oversized /ToUnicode CMap stream raises VaultSecurityError and huge bfrange spans stay capped."""
        bomb_cmap = zlib.compress(
            b" " * (64 * 1024) + b"beginbfchar endbfchar", level=9
        )
        content_stream = zlib.compress(b"BT /f0 12 Tf (hi) Tj ET\n", level=9)
        pdf_bytes = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page/Resources<</Font<</f0 2 0 R>>>>/Contents 4 0 R>>\nendobj\n"
            b"2 0 obj\n<</Type/Font/Subtype/Type0/ToUnicode 3 0 R>>\nendobj\n"
            b"3 0 obj\n<</Length "
            + str(len(bomb_cmap)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + bomb_cmap
            + b"\nendstream\nendobj\n"
            b"4 0 obj\n<</Length "
            + str(len(content_stream)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + content_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(pdf_bytes, max_decomp_bytes=4096)

        # Wide bfrange must be capped at _MAX_PDF_CMAP_RANGE_SPAN
        huge_cmap = b"1 beginbfrange\n<0000> <FFFF> <0041>\nendbfrange\n"
        mapping, widths = _parse_tounicode_cmap(huge_cmap)
        self.assertEqual(len(mapping), _MAX_PDF_CMAP_RANGE_SPAN)
        self.assertEqual(widths, (2,))

    def test_negative_control_pdf_cmap_destination_length_capped(self):
        """Oversized /ToUnicode CMap destinations are rejected in bfchar and bfrange while valid ligatures succeed."""
        # Valid ligatures up to _MAX_PDF_CMAP_DEST_BYTES (64 bytes / 32 UTF-16 code units) succeed
        max_valid_hex = b"0041" * (_MAX_PDF_CMAP_DEST_BYTES // 2)
        valid_cmap = (
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"2 beginbfchar\n"
            b"<0001> <006600660069>\n"  # 'ffi' ligature
            b"<0002> <" + max_valid_hex + b">\n"
            b"endbfchar\n"
        )
        mapping, widths = _parse_tounicode_cmap(valid_cmap)
        self.assertEqual(mapping[b"\x00\x01"], "ffi")
        self.assertEqual(mapping[b"\x00\x02"], "A" * (_MAX_PDF_CMAP_DEST_BYTES // 2))
        self.assertEqual(widths, (2,))

        # Oversized destination (+2 bytes over cap) must raise VaultSecurityError in all 3 forms
        oversized_hex = b"0041" * (_MAX_PDF_CMAP_DEST_BYTES // 2 + 1)
        bfchar_over = b"1 beginbfchar\n<0001> <" + oversized_hex + b">\nendbfchar\n"
        bfrange_arr_over = (
            b"1 beginbfrange\n<0001> <0001> [<" + oversized_hex + b">]\nendbfrange\n"
        )
        bfrange_scalar_over = (
            b"1 beginbfrange\n<0001> <0002> <" + oversized_hex + b">\nendbfrange\n"
        )
        for bad_cmap in (bfchar_over, bfrange_arr_over, bfrange_scalar_over):
            with self.assertRaises(VaultSecurityError):
                _parse_tounicode_cmap(bad_cmap)

    def test_negative_control_pdf_cmap_amplification_peak_memory_and_streaming_abort(
        self,
    ):
        """Crafted CMap amplification PDFs and repeated /Contents refs abort early within heap budget."""
        # 1. Inert crafted PDF: 4,000-char 'A' CMap destination, 4,000 CIDs, two /Contents references
        huge_dest_hex = b"0041" * 4000
        cmap_stream = zlib.compress(
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfchar\n<0001> <" + huge_dest_hex + b">\nendbfchar\n",
            level=9,
        )
        content_stream = zlib.compress(
            b"BT /f0 12 Tf <" + (b"0001" * 4000) + b"> Tj ET\n",
            level=9,
        )
        inert_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Catalog/Pages 2 0 R>>\nendobj\n"
            b"2 0 obj\n<</Type/Pages/Kids[3 0 R]/Count 1>>\nendobj\n"
            b"3 0 obj\n<</Type/Page/Parent 2 0 R/Resources 4 0 R/Contents[7 0 R 7 0 R]>>\nendobj\n"
            b"4 0 obj\n<</Font<</f0 5 0 R>>>>\nendobj\n"
            b"5 0 obj\n<</Type/Font/Subtype/Type0/Encoding/Identity-H/ToUnicode 6 0 R>>\nendobj\n"
            b"6 0 obj\n<</Length "
            + str(len(cmap_stream)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + cmap_stream
            + b"\nendstream\nendobj\n"
            b"7 0 obj\n<</Length "
            + str(len(content_stream)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + content_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )

        with patch.dict(sys.modules, {"pypdf": None}):
            tracemalloc.start()
            try:
                with self.assertRaises(VaultSecurityError):
                    self.vault.save_attachment("verify-session", "inert.pdf", inert_pdf)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertLessEqual(peak, 2 * MAX_PDF_TOTAL_DECOMP_BYTES)

            with patch.object(
                attachment_vault, "_extract_pdf_text_structured", return_value=None
            ):
                tracemalloc.start()
                try:
                    res = bridge_server.parse_uploaded_file_content(
                        "inert.pdf", inert_pdf, max_chars=None
                    )
                    _, bridge_peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
            self.assertFalse(res["success"])
            self.assertLessEqual(bridge_peak, 2 * MAX_PDF_TOTAL_DECOMP_BYTES)

        # 2. Valid 32-char CMap destination (within 64-byte cap) amplified via repeated /Contents
        # must abort mid-tokenization when cumulative extracted chars exceed max_decomp_bytes.
        valid_32_cmap = zlib.compress(
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfchar\n<0001> <" + (b"0041" * 32) + b">\nendbfchar\n",
            level=9,
        )
        # 200 CIDs -> 6,400 chars per /Contents reference; two refs -> 12,800 chars > 8,192 cap
        amp_content = zlib.compress(
            b"BT /f0 12 Tf <" + (b"0001" * 200) + b"> Tj ET\n",
            level=9,
        )
        amp_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page/Resources<</Font<</f0 2 0 R>>>>/Contents[4 0 R 4 0 R]>>\nendobj\n"
            b"2 0 obj\n<</Type/Font/Subtype/Type0/ToUnicode 3 0 R>>\nendobj\n"
            b"3 0 obj\n<</Length "
            + str(len(valid_32_cmap)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + valid_32_cmap
            + b"\nendstream\nendobj\n"
            b"4 0 obj\n<</Length "
            + str(len(amp_content)).encode()
            + b"/Filter/FlateDecode>>\nstream\n"
            + amp_content
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(amp_pdf, max_decomp_bytes=8192)

        # Direct unit checks on streaming abort in _map_bytes_with_cmap and _tokenize_pdf_content_stream
        cmap_32 = {b"\x00\x01": "A" * 32}
        with self.assertRaises(VaultSecurityError):
            _map_bytes_with_cmap(b"\x00\x01" * 10, cmap_32, (2,), max_chars=100)
        with self.assertRaises(VaultSecurityError):
            _tokenize_pdf_content_stream(
                b"BT /f0 12 Tf <" + (b"0001" * 10) + b"> Tj ET",
                {b"/f0": (cmap_32, (2,))},
                max_chars=100,
            )

    def test_negative_control_pdf_uncompressed_stream_budget_and_fallback_preservation(
        self,
    ):
        """Uncompressed streams decrement remaining_budget, zero budget fails fast, and fallback step 3 preserves budget."""
        # 1. Direct uncompressed stream budget decrement
        payload = b"BT (hello) Tj ET" * 256  # 4,096 bytes
        data, after_budget, was_flate = _decompress_pdf_stream_bounded(
            payload, 8192, 8192
        )
        self.assertFalse(was_flate)
        self.assertEqual(len(data), 4096)
        self.assertEqual(after_budget, 8192 - 4096)

        # 2. Uncompressed stream exceeding remaining_budget raises VaultSecurityError
        with self.assertRaises(VaultSecurityError):
            _decompress_pdf_stream_bounded(payload, 4095, 8192)

        # 3. Zero remaining_budget fails fast for both compressed and uncompressed streams
        with self.assertRaises(VaultSecurityError):
            _decompress_pdf_stream_bounded(b"BT (hi) Tj ET", 0, 8192)
        with self.assertRaises(VaultSecurityError):
            _decompress_pdf_stream_bounded(zlib.compress(b"BT (hi) Tj ET"), 0, 8192)

        # 4. Repeated uncompressed /Contents object references exhaust cumulative stream budget
        uncomp_stream = b"BT (hello world!) Tj ET" * 64  # 1,472 bytes
        repeated_uncomp_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page/Contents[2 0 R 2 0 R 2 0 R 2 0 R]>>\nendobj\n"
            b"2 0 obj\n<</Length "
            + str(len(uncomp_stream)).encode()
            + b">>\nstream\n"
            + uncomp_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(repeated_uncomp_pdf, max_decomp_bytes=4096)

        # 5. Fallback step 3 must not reset remaining_budget consumed during step 2
        # Step 2 consumes 3,000 bytes via an empty-text stream on Page 1, then falls through to step 3
        # which re-encounters the 3,000-byte stream and would exceed the 4,096-byte cumulative cap.
        non_text_stream = b"q 1 0 0 1 0 0 cm Q\n" + (b" " * 2981)  # 3,000 bytes
        fallback_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page/Contents 2 0 R>>\nendobj\n"
            b"2 0 obj\n<</Length "
            + str(len(non_text_stream)).encode()
            + b">>\nstream\n"
            + non_text_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(fallback_pdf, max_decomp_bytes=4096)

    def test_negative_control_pdf_tokenizer_malformed_delimiters_and_edge_cases(self):
        """Unmatched ), {, } bytes must not hang and valid text around bad bytes must be preserved."""
        # 1. Unmatched ), {, and } bytes outside and inside [...] arrays
        for bad_stream, expected in (
            (b"BT (before) Tj ) { } (after) Tj ET", "beforeafter"),
            (b"BT ) (solo) Tj { } ET", "solo"),
            (b"BT (alpha)) Tj { (beta) Tj } ET", "alphabeta"),
            (b"BT [(left) } { ) -200 (right)] TJ ET", "left right"),
            (b"){}" * 2048, ""),
        ):
            t0 = time.perf_counter()
            text, saw_cid = _tokenize_pdf_content_stream(bad_stream, {})
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 500.0)
            self.assertEqual(text, expected)
            self.assertFalse(saw_cid)

        # 2. Full PDF with unmatched delimiters routed through _parse_pdf_structured
        malformed_stream = b"BT /F1 12 Tf (Valid before) Tj ) { } ( Valid after) Tj ET"
        malformed_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<</Type/Page/Contents 2 0 R>>\nendobj\n"
            b"2 0 obj\n<</Length "
            + str(len(malformed_stream)).encode()
            + b">>\nstream\n"
            + malformed_stream
            + b"\nendstream\nendobj\n"
            b"%%EOF\n"
        )
        with patch.dict(sys.modules, {"pypdf": None}):
            extracted, sections, page_count = _parse_pdf_structured(malformed_pdf)
        self.assertIn("Valid before Valid after", extracted)
        self.assertEqual(len(sections), 1)
        self.assertEqual(page_count, 1)

        # 3. Nested and escaped literal strings, unclosed (, trailing backslash, unclosed <
        nested_text, _ = _tokenize_pdf_content_stream(
            rb"BT (outer (inner) \(esc\) \\slash) Tj ET", {}
        )
        self.assertEqual(nested_text, r"outer (inner) (esc) \slash")

        unclosed_lit_text, _ = _tokenize_pdf_content_stream(b"BT (ok) Tj (unclosed", {})
        self.assertEqual(unclosed_lit_text, "ok")

        trailing_bs_text, _ = _tokenize_pdf_content_stream(
            b"BT (ok) Tj (trailing\\", {}
        )
        self.assertEqual(trailing_bs_text, "ok")

        unclosed_hex_text, _ = _tokenize_pdf_content_stream(
            b"BT <4869> Tj <4142 (ignored) Tj ET", {}
        )
        self.assertEqual(unclosed_hex_text, "Hi")

        # 4. Malformed digit-prefixed tokens like 12abc must route to operator path (clearing operands)
        # rather than splitting into numeric 12 + operator abc.
        digit_op_text, _ = _tokenize_pdf_content_stream(
            b"BT (dropped) 12abc Tj (kept) Tj ET", {}
        )
        self.assertEqual(digit_op_text, "kept")

    def test_pdf_tokenizer_valid_operators_and_1mib_throughput(self):
        """Valid PDF operators extract expected text and 1 MiB stream tokenizes well below baseline."""
        cmap = {b"/F1": ({b"\x00\x01": "X"}, (2,))}
        stream = (
            b"% comment with ) { } (ignored) Tj\n"
            b"<< /Type /Metadata >>\n"
            b"BT\n"
            b"/F1 12 Tf\n"
            b"1 0 0 1 72 720 Tm\n"
            b"<0001> Tj\n"
            b"/F2 12 Tf\n"
            b"1 0 0 1 72 700 Tm\n"
            b"(LineTwo) Tj\n"
            b"0 -14 Td\n"
            b"(LineThree) Tj\n"
            b"0 -14 TD\n"
            b"(LineFour) Tj\n"
            b"T*\n"
            b"(LineFive) Tj\n"
            b"(LineSix) '\n"
            b'1 2 (LineSeven) "\n'
            b"[(PartA) -200 (PartB)] TJ\n"
            b"ET\n"
        )
        text, saw_cid = _tokenize_pdf_content_stream(stream, cmap)
        self.assertFalse(saw_cid)
        self.assertEqual(
            text,
            "X\nLineTwo\nLineThree\nLineFour\nLineFive\nLineSix\nLineSevenPartA PartB",
        )

        # 1 MiB synthetic valid PDF content stream performance and equivalence check
        unit = b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (Hello world sample text) Tj ET\n"
        reps = (1024 * 1024) // len(unit)
        big_stream = unit * reps
        t0 = time.perf_counter()
        big_text, big_cid = _tokenize_pdf_content_stream(big_stream, {})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertFalse(big_cid)
        self.assertEqual(big_text, "\n".join(["Hello world sample text"] * reps))
        # Well below the 742 ms baseline
        self.assertLess(elapsed_ms, 700.0)

    def test_session_deletion_and_clear_all_removes_vault_files(self):
        png_bytes = _make_valid_png_bytes()
        m1 = self.vault.save_attachment("sess_del_1", "a.png", png_bytes)
        m2 = self.vault.save_attachment("sess_del_2", "b.png", png_bytes)
        self.assertTrue(
            (Path(self.tmp.name) / "sess_del_1" / m1["attachment_id"]).is_dir()
        )

        removed = self.vault.delete_session("sess_del_1")
        self.assertEqual(removed, 1)
        self.assertFalse((Path(self.tmp.name) / "sess_del_1").exists())
        self.assertTrue(
            (Path(self.tmp.name) / "sess_del_2" / m2["attachment_id"]).is_dir()
        )

        cleared = self.vault.clear_all_sessions()
        self.assertGreaterEqual(cleared, 1)
        self.assertFalse((Path(self.tmp.name) / "sess_del_2").exists())

    def test_negative_control_verify_mime_sanitizes_crlf_and_active_web_mimes(self):
        # CRLF / control characters / whitespace in declared_mime must be rejected
        for bad_mime in (
            "text/plain\r\nX-Injected-Header: crlf-proof",
            "text/plain\nX-Injected: 1",
            "text/plain\rX-Injected: 1",
            "text/plain; charset=utf-8",
            "text/plain\x00evil",
            " image/png ",
        ):
            ext, mime = verify_mime_and_magic(
                "note.custom", b"hello", declared_mime=bad_mime
            )
            self.assertEqual(ext, "custom")
            self.assertEqual(mime, "text/plain")
            self.assertNotIn("\r", mime)
            self.assertNotIn("\n", mime)

        # Active web content MIME types on unknown extensions must fall back to application/octet-stream
        for active_mime in (
            "text/html",
            "TEXT/HTML",
            "image/svg+xml",
            "application/xhtml+xml",
            "application/javascript",
            "text/javascript",
        ):
            _, mime = verify_mime_and_magic(
                "payload.custom", b"<svg/>", declared_mime=active_mime
            )
            self.assertEqual(mime, "application/octet-stream")

        # Valid non-active custom MIME token is preserved in lowercase
        _, custom_mime = verify_mime_and_magic(
            "data.custom", b"hello", declared_mime="Application/X-Custom+JSON"
        )
        self.assertEqual(custom_mime, "application/x-custom+json")

    def test_negative_control_load_thumbnail_rejects_non_image_and_tampered_meta(self):
        # Non-image uploads (.html, .svg, .custom, .txt) must never return thumbnail bytes
        for fname, mime, content in (
            ("page.html", "text/html", b"<h1>hello</h1>"),
            ("vector.svg", "image/svg+xml", b"<svg onload=alert(1)></svg>"),
            (
                "note.custom",
                "text/plain\r\nX-Injected-Header: crlf-proof",
                b"hello",
            ),
            ("readme.txt", "text/plain", b"plain text"),
        ):
            meta = self.vault.save_attachment(
                "sess_non_img", fname, content, declared_mime=mime
            )
            self.assertNotIn("\r", meta["mime_type"])
            self.assertNotIn("\n", meta["mime_type"])
            self.assertIsNone(
                self.vault.load_thumbnail_bytes("sess_non_img", meta["attachment_id"])
            )

        # Legacy or tampered on-disk meta.json with type='image' but unsafe MIME or non-raster bytes must be rejected
        png_bytes = _make_valid_png_bytes(16, 16)
        img_meta = self.vault.save_attachment("sess_tamper", "ok.png", png_bytes)
        att_dir = Path(self.tmp.name) / "sess_tamper" / img_meta["attachment_id"]
        meta_path = att_dir / "meta.json"

        # 1. Tampered MIME with CRLF injection
        tampered = json.loads(meta_path.read_text(encoding="utf-8"))
        tampered["thumb_mime"] = "image/png\r\nX-Injected: 1"
        meta_path.write_text(json.dumps(tampered), encoding="utf-8")
        self.assertIsNone(
            self.vault.load_thumbnail_bytes("sess_tamper", img_meta["attachment_id"])
        )

        # 2. Tampered MIME with SVG/HTML
        tampered["thumb_mime"] = "image/svg+xml"
        meta_path.write_text(json.dumps(tampered), encoding="utf-8")
        self.assertIsNone(
            self.vault.load_thumbnail_bytes("sess_tamper", img_meta["attachment_id"])
        )

        # 3. Allowlisted MIME but non-raster HTML bytes on disk
        tampered["thumb_mime"] = "image/png"
        meta_path.write_text(json.dumps(tampered), encoding="utf-8")
        (att_dir / tampered["thumb_file"]).write_bytes(b"<h1>not a png</h1>")
        self.assertIsNone(
            self.vault.load_thumbnail_bytes("sess_tamper", img_meta["attachment_id"])
        )

        # Valid raster thumbnail still returns bytes and allowlisted MIME
        valid_meta = self.vault.save_attachment("sess_tamper", "valid.png", png_bytes)
        loaded_thumb = self.vault.load_thumbnail_bytes(
            "sess_tamper", valid_meta["attachment_id"]
        )
        self.assertIsNotNone(loaded_thumb)
        self.assertIn(loaded_thumb[1], SAFE_THUMBNAIL_MIME_TYPES)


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
        self.assertTrue(
            is_model_vision_capable("qwen2.5vl:7b", allow_ollama_probe=False)
        )
        self.assertTrue(
            is_model_vision_capable("llama3.2-vision:11b", allow_ollama_probe=False)
        )
        self.assertTrue(
            is_model_vision_capable("minicpm-v:8b", allow_ollama_probe=False)
        )
        self.assertFalse(is_model_vision_capable("gemma3:1b", allow_ollama_probe=False))
        self.assertFalse(
            is_model_vision_capable("qwen2.5-coder:7b", allow_ollama_probe=False)
        )

        with patch.object(bridge_server, "is_cloud_model", return_value=True):
            self.assertTrue(
                is_model_vision_capable("gemini-2.5-flash", allow_ollama_probe=False)
            )
            self.assertTrue(is_model_vision_capable("gpt-4o", allow_ollama_probe=False))
            self.assertTrue(
                is_model_vision_capable("claude-3-5-sonnet", allow_ollama_probe=False)
            )

        # Dynamic Ollama /api/show capability probe for a custom model tag
        bridge_server._OLLAMA_VISION_CAP_CACHE.clear()
        with patch.object(
            bridge_server, "_probe_ollama_model_vision", return_value=True
        ):
            self.assertTrue(
                is_model_vision_capable(
                    "custom-internal-model:latest", allow_ollama_probe=True
                )
            )

    def test_authenticated_parse_thumbnail_preview_and_delete_endpoints(self):
        png_bytes = _make_valid_png_bytes(32, 32)
        payload = json.dumps(
            {
                "name": "dashboard.png",
                "session_id": "http_sess_1",
                "source": "pasted",
                "base64": base64.b64encode(png_bytes).decode("ascii"),
            }
        ).encode("utf-8")

        with (
            patch.object(
                bridge_server, "get_attachment_vault", return_value=self.vault
            ),
            patch.object(bridge_server, "is_vision_model_installed", return_value=True),
        ):
            req = urllib.request.Request(
                f"{self.base_url}/api/chat/parse_file",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": PAI_BRIDGE_TOKEN,
                },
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

            # Authenticated thumbnail request returns 200 PNG bytes with hardened security headers
            auth_thumb_req = urllib.request.Request(
                f"{self.base_url}{thumb_url}",
                headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
            )
            with urllib.request.urlopen(auth_thumb_req, timeout=15) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(
                    resp.headers.get("Content-Security-Policy"),
                    "default-src 'none'; sandbox",
                )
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

            # Negative control: session-wide delete without confirm: true must return 403 and keep files intact
            unconfirmed_del_req = urllib.request.Request(
                f"{self.base_url}/api/chat/attachments/delete",
                data=json.dumps({"session_id": "http_sess_1"}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as del_ctx:
                urllib.request.urlopen(unconfirmed_del_req, timeout=15)
            self.assertEqual(del_ctx.exception.code, 403)
            err_body = json.loads(del_ctx.exception.read().decode("utf-8"))
            self.assertFalse(err_body["success"])
            self.assertTrue(err_body.get("needs_confirmation"))
            self.assertIsNotNone(self.vault.get_metadata("http_sess_1", att_id))

            # Cleanup session via authenticated delete endpoint with explicit confirm: true
            del_req = urllib.request.Request(
                f"{self.base_url}/api/chat/attachments/delete",
                data=json.dumps({"session_id": "http_sess_1", "confirm": True}).encode(
                    "utf-8"
                ),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            with urllib.request.urlopen(del_req, timeout=15) as resp:
                del_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(del_data["success"])
                self.assertEqual(del_data["removed_attachments"], 1)
            self.assertIsNone(self.vault.get_metadata("http_sess_1", att_id))

    def test_negative_control_http_parse_file_and_rag_upload_reject_pdf_bomb(self):
        """POST /api/chat/parse_file and POST /api/rag/collections/upload must return HTTP 400 on multi-stream PDF decompression bombs."""
        chunk = zlib.compress(b"(" + b"A" * (1024 * 1024) + b") Tj", level=9)
        bomb_pdf = b"%PDF-1.4\n" + (b"stream\n" + chunk + b"\nendstream\n") * 20
        b64_bomb = base64.b64encode(bomb_pdf).decode("ascii")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as iso_dir:
            iso_vault = AttachmentVault(root_dir=Path(iso_dir))
            with patch.object(
                bridge_server, "get_attachment_vault", return_value=iso_vault
            ):
                req = urllib.request.Request(
                    f"{self.base_url}/api/chat/parse_file",
                    data=json.dumps(
                        {
                            "name": "bomb.pdf",
                            "session_id": "http_pdf_bomb",
                            "base64": b64_bomb,
                        }
                    ).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-HUGUR-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=15)
                self.assertEqual(ctx.exception.code, 400)
                err_body = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertFalse(err_body["success"])
                self.assertIn("cap", err_body["error"].lower())

                # No partial attachment directories left on disk
                sess_dir = Path(iso_dir) / "http_pdf_bomb"
                if sess_dir.exists():
                    self.assertEqual(list(sess_dir.iterdir()), [])

        # Also verify POST /api/rag/collections/upload returns HTTP 400 on the same PDF bomb
        rag_req = urllib.request.Request(
            f"{self.base_url}/api/rag/collections/upload",
            data=json.dumps(
                {
                    "collection_id": "col_test",
                    "name": "bomb.pdf",
                    "base64": b64_bomb,
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-HUGUR-Token": PAI_BRIDGE_TOKEN,
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as rag_ctx:
            urllib.request.urlopen(rag_req, timeout=15)
        self.assertEqual(rag_ctx.exception.code, 400)
        rag_err = json.loads(rag_ctx.exception.read().decode("utf-8"))
        self.assertFalse(rag_err["success"])
        self.assertIn("cap", rag_err["error"].lower())

    def test_negative_control_delete_clear_all_and_session_require_explicit_confirm(
        self,
    ):
        with tempfile.TemporaryDirectory() as isolated_dir:
            isolated_vault = AttachmentVault(root_dir=Path(isolated_dir))
            meta_a1 = isolated_vault.save_attachment(
                "sess_bulk_a", "a1.txt", b"Alpha attachment one"
            )
            meta_a2 = isolated_vault.save_attachment(
                "sess_bulk_a", "a2.txt", b"Alpha attachment two"
            )
            meta_b1 = isolated_vault.save_attachment(
                "sess_bulk_b", "b1.txt", b"Beta attachment one"
            )

            def _post_delete(payload_dict):
                req = urllib.request.Request(
                    f"{self.base_url}/api/chat/attachments/delete",
                    data=json.dumps(payload_dict).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                return urllib.request.urlopen(req, timeout=15)

            with patch.object(
                bridge_server, "get_attachment_vault", return_value=isolated_vault
            ):
                # 1. Negative controls: clear_all without strict boolean confirm: true must fail with 403 and leave all files intact
                for bad_payload in (
                    {"clear_all": True},
                    {"clear_all": True, "confirm": False},
                    {"clear_all": True, "confirm": "true"},
                    {"clear_all": True, "confirm": 1},
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        _post_delete(bad_payload)
                    self.assertEqual(ctx.exception.code, 403)
                    err = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertFalse(err["success"])
                    self.assertTrue(err.get("needs_confirmation"))

                # Verify every attachment across both sessions is still intact on disk
                self.assertIsNotNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a1["attachment_id"])
                )
                self.assertIsNotNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a2["attachment_id"])
                )
                self.assertIsNotNone(
                    isolated_vault.get_metadata("sess_bulk_b", meta_b1["attachment_id"])
                )

                # 2. Negative control: session-wide delete without strict boolean confirm: true must fail with 403 and leave files intact
                for bad_sess_payload in (
                    {"session_id": "sess_bulk_a"},
                    {"session_id": "sess_bulk_a", "confirm": False},
                    {"session_id": "sess_bulk_a", "confirm": "true"},
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        _post_delete(bad_sess_payload)
                    self.assertEqual(ctx.exception.code, 403)
                    err = json.loads(ctx.exception.read().decode("utf-8"))
                    self.assertFalse(err["success"])
                    self.assertTrue(err.get("needs_confirmation"))

                self.assertIsNotNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a1["attachment_id"])
                )
                self.assertIsNotNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a2["attachment_id"])
                )

                # 3. Individual attachment removal retains single-step semantics (no confirm required)
                with _post_delete(
                    {
                        "session_id": "sess_bulk_a",
                        "attachment_id": meta_a1["attachment_id"],
                    }
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    single_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(single_data["success"])
                    self.assertTrue(single_data["deleted"])
                self.assertIsNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a1["attachment_id"])
                )
                self.assertIsNotNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a2["attachment_id"])
                )

                # 4. Explicit confirm: true allows clear_all and erases remaining session vaults
                with _post_delete({"clear_all": True, "confirm": True}) as resp:
                    self.assertEqual(resp.status, 200)
                    clear_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(clear_data["success"])
                    self.assertEqual(clear_data["removed_sessions"], 2)
                self.assertIsNone(
                    isolated_vault.get_metadata("sess_bulk_a", meta_a2["attachment_id"])
                )
                self.assertIsNone(
                    isolated_vault.get_metadata("sess_bulk_b", meta_b1["attachment_id"])
                )

    def test_chat_pipeline_resolves_attachment_id_for_local_and_cloud_vision(self):
        png_bytes = _make_valid_png_bytes(16, 16)
        meta = self.vault.save_attachment(
            "pipe_sess", "ui_compare.png", png_bytes, source="pasted"
        )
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

        with (
            patch.object(
                bridge_server, "get_attachment_vault", return_value=self.vault
            ),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "gemma3:12b"}], True),
            ),
            patch.object(
                bridge_server,
                "_execute_local_with_failover",
                side_effect=_fake_local_failover,
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "is_factcheck_enabled", return_value=False),
        ):
            res_local = handler._execute_chat_pipeline_sync(
                {
                    "prompt": "Compare the layout in this screenshot",
                    "model": "gemma3:12b",
                    "session_id": "pipe_sess",
                    "attachments": [lightweight_att],
                }
            )
        self.assertTrue(res_local.get("success"))
        self.assertEqual(captured_local.get("images"), [expected_b64])

        # 2. Verify cloud vision delivery
        captured_cloud: dict = {}

        def _fake_cloud_ai(**kwargs):
            captured_cloud["model"] = kwargs.get("model")
            captured_cloud["images"] = kwargs.get("images")
            return True, "Cloud vision saw the image"

        with (
            patch.object(
                bridge_server, "get_attachment_vault", return_value=self.vault
            ),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([], False),
            ),
            patch.object(bridge_server, "is_cloud_model", return_value=True),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(bridge_server, "is_factcheck_enabled", return_value=False),
            patch.object(bridge_server, "query_cloud_ai", side_effect=_fake_cloud_ai),
        ):
            res_cloud = handler._execute_chat_pipeline_sync(
                {
                    "prompt": "Inspect this screenshot via cloud",
                    "model": "gemini-2.5-flash",
                    "session_id": "pipe_sess",
                    "attachments": [lightweight_att],
                }
            )
        self.assertTrue(res_cloud.get("success"))
        self.assertEqual(captured_cloud.get("images"), [expected_b64])

    def test_negative_control_thumbnail_blocks_crlf_injection_html_and_svg(self):
        """Regression test for CWE-113 (CRLF header injection) and CWE-79 (HTML/SVG serving on /thumbnail)."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as iso_dir:
            iso_vault = AttachmentVault(root_dir=Path(iso_dir))

            def _post_parse(payload_dict):
                req = urllib.request.Request(
                    f"{self.base_url}/api/chat/parse_file",
                    data=json.dumps(payload_dict).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    self.assertEqual(resp.status, 200)
                    return json.loads(resp.read().decode("utf-8"))

            with patch.object(
                bridge_server, "get_attachment_vault", return_value=iso_vault
            ):
                # Case 1: CRLF injection via declared mime_type on custom extension
                crlf_res = _post_parse(
                    {
                        "session_id": "sess-verify-1",
                        "filename": "note.custom",
                        "mime_type": "text/plain\r\nX-Injected-Header: crlf-proof",
                        "base64": base64.b64encode(b"hello").decode("ascii"),
                    }
                )
                self.assertTrue(crlf_res["success"])
                self.assertNotIn("\r", crlf_res["mime_type"])
                self.assertNotIn("\n", crlf_res["mime_type"])
                crlf_aid = crlf_res["attachment_id"]

                crlf_thumb_req = urllib.request.Request(
                    f"{self.base_url}/api/chat/attachments/sess-verify-1/{crlf_aid}/thumbnail",
                    headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                )
                with self.assertRaises(urllib.error.HTTPError) as crlf_ctx:
                    urllib.request.urlopen(crlf_thumb_req, timeout=15)
                self.assertEqual(crlf_ctx.exception.code, 404)
                self.assertIsNone(crlf_ctx.exception.headers.get("X-Injected-Header"))

                # Case 2: Active HTML and SVG uploads must not be served on /thumbnail, while /preview still works
                for fname, mime_val, raw_body in (
                    ("page.html", "text/html", b"<h1>hello</h1>"),
                    (
                        "vector.svg",
                        "image/svg+xml",
                        b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
                    ),
                ):
                    upload_res = _post_parse(
                        {
                            "session_id": "sess-verify-1",
                            "filename": fname,
                            "mime_type": mime_val,
                            "base64": base64.b64encode(raw_body).decode("ascii"),
                        }
                    )
                    self.assertTrue(upload_res["success"])
                    aid = upload_res["attachment_id"]

                    thumb_req = urllib.request.Request(
                        f"{self.base_url}/api/chat/attachments/sess-verify-1/{aid}/thumbnail",
                        headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as thumb_ctx:
                        urllib.request.urlopen(thumb_req, timeout=15)
                    self.assertEqual(thumb_ctx.exception.code, 404)

                    # Preview metadata endpoint remains functional for documents
                    prev_req = urllib.request.Request(
                        f"{self.base_url}/api/chat/attachments/sess-verify-1/{aid}/preview",
                        headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                    )
                    with urllib.request.urlopen(prev_req, timeout=15) as prev_resp:
                        self.assertEqual(prev_resp.status, 200)
                        prev_data = json.loads(prev_resp.read().decode("utf-8"))
                        self.assertTrue(prev_data["success"])
                        self.assertEqual(prev_data["attachment"]["attachment_id"], aid)

                # Case 3: Handler-level defense-in-depth rejects non-allowlisted or CRLF MIME with HTTP 415
                fake_aid = "a" * 32
                for bad_thumb in (
                    (b"<h1>xss</h1>", "text/html"),
                    (b"<svg/>", "image/svg+xml"),
                    (
                        _make_valid_png_bytes(8, 8),
                        "image/png\r\nX-Injected-Header: crlf-proof",
                    ),
                ):
                    with patch.object(
                        iso_vault, "load_thumbnail_bytes", return_value=bad_thumb
                    ):
                        req = urllib.request.Request(
                            f"{self.base_url}/api/chat/attachments/sess-verify-1/{fake_aid}/thumbnail",
                            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
                        )
                        with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                            urllib.request.urlopen(req, timeout=15)
                        self.assertEqual(err_ctx.exception.code, 415)
                        self.assertIsNone(
                            err_ctx.exception.headers.get("X-Injected-Header")
                        )


if __name__ == "__main__":
    unittest.main()
