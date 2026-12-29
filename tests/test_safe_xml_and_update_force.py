#!/usr/bin/env python3
"""Unit and negative-control tests for safe XML parsing and /api/update/check force flag.

Verifies:
  1. research/safe_xml.py enforces byte limits and rejects DOCTYPE/ENTITY payloads
     (including UTF-16 BOM and null-byte obfuscation).
  2. All 5 XML parsing sites in desktop/attachment_vault.py (XLSX rels, workbook,
     sharedStrings, worksheet, and DOCX document.xml) reject DOCTYPE/ENTITY payloads.
  3. desktop/bridge_server.py Atom feed fallback rejects DOCTYPE/ENTITY payloads.
  4. research/sandbox_policy.py validate_wsb routes through safe_fromstring and
     rejects DOCTYPE/ENTITY and oversized payloads.
  5. /api/update/check passes the `force` query parameter to UpdateManager.check_for_updates
     and force=True clears cached_update_info.
"""

from __future__ import annotations

import io
import json
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "desktop"))

from desktop import attachment_vault  # noqa: E402
from research import safe_xml, sandbox_policy  # noqa: E402

_DOCTYPE_PAYLOAD = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
    b"<root>&xxe;</root>"
)
_ENTITY_PAYLOAD = b'<!ENTITY bomb "aaaa"><root/>'


def _make_zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


class TestSafeXmlHelper(unittest.TestCase):
    def test_valid_xml_bytes_and_str_parse(self) -> None:
        root_b = safe_xml.safe_fromstring(b"<root><item>ok</item></root>")
        self.assertEqual(root_b.tag, "root")
        self.assertEqual(root_b.findtext("item"), "ok")

        root_s = safe_xml.safe_fromstring("<root><item>str</item></root>")
        self.assertEqual(root_s.findtext("item"), "str")

    def test_rejects_doctype_and_entity(self) -> None:
        with self.assertRaises(safe_xml.UnsafeXMLError) as ctx:
            safe_xml.safe_fromstring(_DOCTYPE_PAYLOAD)
        self.assertEqual(ctx.exception.reason, "doctype_or_entity")

        with self.assertRaises(safe_xml.UnsafeXMLError) as ctx2:
            safe_xml.safe_fromstring(_ENTITY_PAYLOAD)
        self.assertEqual(ctx2.exception.reason, "doctype_or_entity")

    def test_rejects_utf16_encoded_doctype(self) -> None:
        utf16_payload = '<!DOCTYPE x [<!ENTITY a "b">]><root/>'.encode("utf-16")
        with self.assertRaises(safe_xml.UnsafeXMLError) as ctx:
            safe_xml.safe_fromstring(utf16_payload)
        self.assertEqual(ctx.exception.reason, "doctype_or_entity")

    def test_rejects_oversized_payload(self) -> None:
        payload = b"<root>" + b"a" * 200 + b"</root>"
        with self.assertRaises(safe_xml.UnsafeXMLError) as ctx:
            safe_xml.safe_fromstring(payload, max_bytes=64)
        self.assertEqual(ctx.exception.reason, "size_limit")


class TestAttachmentVaultXmlSites(unittest.TestCase):
    def test_valid_docx_and_xlsx_parse(self) -> None:
        docx_bytes = _make_zip_bytes(
            {
                "word/document.xml": (
                    b'<?xml version="1.0" encoding="UTF-8"?>'
                    b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    b"<w:body><w:p><w:r><w:t>Hello HUGUR</w:t></w:r></w:p></w:body>"
                    b"</w:document>"
                )
            }
        )
        text, sections = attachment_vault._parse_docx_structured(docx_bytes)
        self.assertEqual(text, "Hello HUGUR")
        self.assertEqual(len(sections), 1)

        xlsx_bytes = _make_zip_bytes(
            {
                "xl/_rels/workbook.xml.rels": (
                    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    b'<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                    b"</Relationships>"
                ),
                "xl/workbook.xml": (
                    b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    b'<sheets><sheet name="Summary" sheetId="1" r:id="rId1"/></sheets>'
                    b"</workbook>"
                ),
                "xl/sharedStrings.xml": (
                    b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    b"<si><t>Revenue</t></si>"
                    b"</sst>"
                ),
                "xl/worksheets/sheet1.xml": (
                    b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    b'<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData>'
                    b"</worksheet>"
                ),
            }
        )
        x_text, x_sections, total, parsed = attachment_vault._parse_xlsx_structured(
            xlsx_bytes
        )
        self.assertIn("Revenue", x_text)
        self.assertEqual(total, 1)
        self.assertEqual(parsed, 1)
        self.assertEqual(x_sections[0]["title"], "Sheet 1: Summary")

    def test_xlsx_rels_rejects_doctype(self) -> None:
        xlsx_bytes = _make_zip_bytes(
            {
                "xl/_rels/workbook.xml.rels": _DOCTYPE_PAYLOAD,
                "xl/worksheets/sheet1.xml": b"<worksheet><sheetData/></worksheet>",
            }
        )
        with self.assertRaises(safe_xml.UnsafeXMLError):
            attachment_vault._parse_xlsx_structured(xlsx_bytes)

    def test_xlsx_workbook_rejects_doctype(self) -> None:
        xlsx_bytes = _make_zip_bytes(
            {
                "xl/workbook.xml": _DOCTYPE_PAYLOAD,
                "xl/worksheets/sheet1.xml": b"<worksheet><sheetData/></worksheet>",
            }
        )
        with self.assertRaises(safe_xml.UnsafeXMLError):
            attachment_vault._parse_xlsx_structured(xlsx_bytes)

    def test_xlsx_shared_strings_rejects_doctype(self) -> None:
        xlsx_bytes = _make_zip_bytes(
            {
                "xl/sharedStrings.xml": _DOCTYPE_PAYLOAD,
                "xl/worksheets/sheet1.xml": b"<worksheet><sheetData/></worksheet>",
            }
        )
        with self.assertRaises(safe_xml.UnsafeXMLError):
            attachment_vault._parse_xlsx_structured(xlsx_bytes)

    def test_xlsx_worksheet_rejects_doctype(self) -> None:
        xlsx_bytes = _make_zip_bytes({"xl/worksheets/sheet1.xml": _DOCTYPE_PAYLOAD})
        with self.assertRaises(safe_xml.UnsafeXMLError):
            attachment_vault._parse_xlsx_structured(xlsx_bytes)

    def test_docx_document_rejects_doctype(self) -> None:
        docx_bytes = _make_zip_bytes({"word/document.xml": _DOCTYPE_PAYLOAD})
        with self.assertRaises(safe_xml.UnsafeXMLError):
            attachment_vault._parse_docx_structured(docx_bytes)


class TestSandboxPolicyXml(unittest.TestCase):
    def test_validate_wsb_rejects_doctype_entity_and_oversize(self) -> None:
        self.assertEqual(
            sandbox_policy.validate_wsb(
                '<!DOCTYPE x [<!ENTITY a "b">]><Configuration/>'
            ),
            ["DOCTYPE/ENTITY declarations are not allowed"],
        )
        self.assertEqual(
            sandbox_policy.validate_wsb(
                "<Configuration>"
                + "x" * (sandbox_policy.MAX_WSB_BYTES + 10)
                + "</Configuration>"
            ),
            ["configuration too large"],
        )


class TestBridgeServerXmlAndUpdateForce(unittest.TestCase):
    def test_atom_fallback_rejects_doctype_payload(self) -> None:
        from desktop import bridge_server

        mgr = bridge_server.PAIUpdateManager()

        class _FakeResp:
            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self, _n: int = -1) -> bytes:
                return _DOCTYPE_PAYLOAD

        class _FakeOpener:
            def open(self, _req: object, timeout: float = 8.0) -> _FakeResp:
                return _FakeResp()

        with (
            mock.patch.object(mgr, "_validate_update_url", return_value=None),
            mock.patch.object(mgr, "_build_update_opener", return_value=_FakeOpener()),
        ):
            with self.assertRaises(safe_xml.UnsafeXMLError):
                mgr._fetch_github_releases_atom_fallback(channel="stable")

    def test_update_check_get_passes_force_flag_and_clears_cache(self) -> None:
        from desktop import bridge_server

        # 1. Verify PAIUpdateManager.check_for_updates(force=True) clears cached_update_info
        mgr = bridge_server.PAIUpdateManager()
        mgr.cached_update_info = {"latest_version": "0.0.1-stale"}
        with (
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch.object(
                mgr, "_validate_update_url", side_effect=ValueError("stop-network")
            ),
        ):
            res = mgr.check_for_updates(channel="stable", force=True)
        self.assertFalse(res["success"])
        self.assertIsNone(mgr.cached_update_info)

        # 2. Verify GET /api/update/check?channel=beta&force=true wires force=True
        captured_calls: list[tuple[str, bool]] = []
        sent_payloads: list[dict[str, object]] = []

        def _fake_check(
            channel: str = "stable", force: bool = False
        ) -> dict[str, object]:
            captured_calls.append((channel, force))
            return {"success": True, "channel": channel, "forced": force}

        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)
        handler.path = "/api/update/check?channel=beta&force=true"
        handler.headers = {"Origin": "http://127.0.0.1:8765"}
        handler.client_address = ("127.0.0.1", 55555)
        handler._send_json = lambda payload, status=200: sent_payloads.append(  # type: ignore[method-assign]
            payload
        )
        handler._validate_request = lambda: True  # type: ignore[method-assign]
        handler._validate_api_token = lambda: True  # type: ignore[method-assign]
        handler._enforce_workspace_boundary = (  # type: ignore[method-assign]
            lambda *_args, **_kwargs: True
        )

        with mock.patch.object(
            bridge_server._update_manager,
            "check_for_updates",
            side_effect=_fake_check,
        ):
            handler.do_GET()

        self.assertEqual(captured_calls, [("beta", True)])
        self.assertEqual(
            json.dumps(sent_payloads[0], sort_keys=True),
            json.dumps(
                {"channel": "beta", "forced": True, "success": True}, sort_keys=True
            ),
        )


if __name__ == "__main__":
    unittest.main()
