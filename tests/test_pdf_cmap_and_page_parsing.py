"""Regression tests for pure-Python PDF CMap and page parsing in desktop/attachment_vault.py.

Covers:
1. Array-form bfrange stripping in _parse_tounicode_cmap (no leaked bogus scalar entries).
2. Minimum-width CID stepping in _map_bytes_with_cmap (2-byte alignment & truncated tails).
3. Inherited /Parent /Resources resolution in _resolve_page_font_cmaps (plus cycle safety).
4. Indirect /Contents array expansion in _parse_pdf_structured (plus security cap enforcement).
"""

from __future__ import annotations

import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent

from desktop.attachment_vault import (  # noqa: E402
    VaultSecurityError,
    _map_bytes_with_cmap,
    _parse_pdf_structured,
    _parse_tounicode_cmap,
    _resolve_page_font_cmaps,
)


def _flate_obj(oid: int, raw: bytes) -> bytes:
    comp = zlib.compress(raw, level=9)
    return (
        f"{oid} 0 obj\n<</Length {len(comp)}/Filter/FlateDecode>>\nstream\n".encode()
        + comp
        + b"\nendstream\nendobj\n"
    )


class TestPurePythonPdfCmapAndPageParsing(unittest.TestCase):
    """Unit and negative-control tests for pure-Python PDF CMap and page parsing."""

    def test_array_bfrange_three_plus_elements_does_not_leak_scalar_mappings(self):
        """Array bfrange with 3+ hex strings must not be re-parsed as scalar bfrange entries."""
        cmap_bytes = (
            b"/CIDInit /ProcSet findresource begin\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"2 beginbfrange\n"
            b"<0010> <0012> [<0041> <0042> <0043>]\n"
            b"<0020> <0021> <0058>\n"
            b"endbfrange\n"
            b"endcmap\n"
        )
        mapping, widths = _parse_tounicode_cmap(cmap_bytes)
        self.assertEqual(widths, (2,))
        self.assertEqual(
            mapping,
            {
                b"\x00\x10": "A",
                b"\x00\x11": "B",
                b"\x00\x12": "C",
                b"\x00\x20": "X",
                b"\x00\x21": "Y",
            },
        )
        # Buggy scalar re-scan previously injected <0041> -> 'C' and <0042> -> 'D'
        self.assertNotIn(b"\x00\x41", mapping)
        self.assertNotIn(b"\x00\x42", mapping)

    def test_map_bytes_with_cmap_2byte_alignment_and_truncated_tail(self):
        """Unmapped 2-byte CIDs skip min_width bytes without emitting raw ASCII or desyncing."""
        cmap = {
            b"\x00\x01": "A",
            b"\x00\x02": "B",
            b"\x01\x00": "Y",
        }
        # 0x0058 is unmapped (0x58 == 'X'); must not emit 'X' before 'AB'
        self.assertEqual(
            _map_bytes_with_cmap(b"\x00\x58\x00\x01\x00\x02", cmap, (2,)),
            "AB",
        )
        # 0x5A01 is unmapped (0x5A == 'Z'); stepping 1 byte would emit 'Z' and desync onto 0x0100 ('Y')
        self.assertEqual(
            _map_bytes_with_cmap(b"\x5a\x01\x00\x01", cmap, (2,)),
            "A",
        )
        # Truncated trailing byte (< min_width) must terminate cleanly without emitting raw ASCII
        self.assertEqual(
            _map_bytes_with_cmap(b"\x00\x01\x41", cmap, (2,)),
            "A",
        )
        # Single-byte / mixed-width CMaps (min_width == 1) preserve printable ASCII fallback
        mixed_cmap = {b"\x00\x01": "A"}
        self.assertEqual(
            _map_bytes_with_cmap(b"\x00\x01!?", mixed_cmap, (2, 1)),
            "A!?",
        )

    def test_resolve_page_font_cmaps_inherits_parent_resources_and_handles_cycles(self):
        """_resolve_page_font_cmaps walks /Parent nodes for /Resources and terminates on cycles."""
        cmap_stream = (
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfchar\n<0001> <0048>\nendbfchar\n"
        )
        comp = zlib.compress(cmap_stream, level=9)
        tu_obj = (
            f"<</Length {len(comp)}/Filter/FlateDecode>>\nstream\n".encode()
            + comp
            + b"\nendstream"
        )
        objs = {
            1: b"<</Type/Pages/Resources 2 0 R/Kids[3 0 R]/Count 1>>",
            2: b"<</Font<</f0 5 0 R>>>>",
            3: b"<</Type/Pages/Parent 1 0 R/Kids[4 0 R]/Count 1>>",
            4: b"<</Type/Page/Parent 3 0 R/Contents 7 0 R>>",
            5: b"<</Type/Font/Subtype/Type0/Encoding/Identity-H/ToUnicode 6 0 R>>",
            6: tu_obj,
        }
        font_cmaps, _budget = _resolve_page_font_cmaps(objs[4], objs, {}, 65536, 65536)
        self.assertIn(b"/f0", font_cmaps)
        self.assertEqual(font_cmaps[b"/f0"][0].get(b"\x00\x01"), "H")

        # Negative control: cyclic /Parent graph must terminate without hanging
        cyclic_objs = {
            10: b"<</Type/Page/Parent 11 0 R>>",
            11: b"<</Type/Pages/Parent 12 0 R>>",
            12: b"<</Type/Pages/Parent 11 0 R>>",
        }
        cyc_cmaps, _cyc_budget = _resolve_page_font_cmaps(
            cyclic_objs[10], cyclic_objs, {}, 65536, 65536
        )
        self.assertEqual(cyc_cmaps, {})

    def test_parse_pdf_structured_inherited_resources_and_indirect_contents_array(self):
        """Valid PDF with inherited /Parent /Resources and indirect /Contents array extracts full text."""
        cmap_stream = (
            b"/CIDInit /ProcSet findresource begin\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfrange\n"
            b"<0001> <0003> [<0048> <0049> <0021>]\n"
            b"endbfrange\n"
            b"endcmap\n"
        )
        part1 = b"BT /f0 12 Tf <005800010002> Tj ET\n"
        part2 = b"BT /f0 12 Tf <0003> Tj ET\n"
        pdf_bytes = (
            b"%PDF-1.7\n"
            b"1 0 obj\n<</Type/Catalog/Pages 2 0 R>>\nendobj\n"
            b"2 0 obj\n<</Type/Pages/Resources 4 0 R/Kids[3 0 R]/Count 1>>\nendobj\n"
            b"3 0 obj\n<</Type/Page/Parent 2 0 R/Contents 7 0 R>>\nendobj\n"
            b"4 0 obj\n<</Font<</f0 5 0 R>>>>\nendobj\n"
            b"5 0 obj\n<</Type/Font/Subtype/Type0/Encoding/Identity-H/ToUnicode 6 0 R>>\nendobj\n"
            + _flate_obj(6, cmap_stream)
            + b"7 0 obj\n[8 0 R 9 0 R]\nendobj\n"
            + _flate_obj(8, part1)
            + _flate_obj(9, part2)
            + b"%%EOF\n"
        )
        with patch(
            "desktop.attachment_vault._extract_pdf_text_structured", return_value=None
        ):
            text, sections, pages = _parse_pdf_structured(pdf_bytes)
        self.assertEqual(pages, 1)
        self.assertEqual(len(sections), 1)
        self.assertIn("HI", text)
        self.assertIn("!", text)
        self.assertNotIn("X", text)

    def test_negative_control_indirect_contents_array_enforces_stream_and_decomp_caps(
        self,
    ):
        """Oversized indirect /Contents arrays must still trigger VaultSecurityError caps."""
        content_stream = b"BT (hello world!) Tj ET\n" * 64
        # 5 references in indirect /Contents array > max_streams=3
        many_refs_pdf = (
            b"%PDF-1.7\n"
            b"1 0 obj\n<</Type/Page/Contents 2 0 R>>\nendobj\n"
            b"2 0 obj\n[3 0 R 3 0 R 3 0 R 3 0 R 3 0 R]\nendobj\n"
            + _flate_obj(3, content_stream)
            + b"%%EOF\n"
        )
        with patch(
            "desktop.attachment_vault._extract_pdf_text_structured", return_value=None
        ):
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(many_refs_pdf, max_streams=3)

            # Cumulative decompression cap across expanded indirect /Contents refs
            with self.assertRaises(VaultSecurityError):
                _parse_pdf_structured(
                    many_refs_pdf, max_streams=10, max_decomp_bytes=2048
                )


if __name__ == "__main__":
    unittest.main()
