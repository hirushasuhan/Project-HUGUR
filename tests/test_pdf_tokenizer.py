"""Unit and negative-control tests for the compiled-regex PDF content stream tokenizer."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "desktop"))

from desktop.attachment_vault import (  # noqa: E402
    _parse_pdf_structured,
    _tokenize_pdf_content_stream,
)


class TestPdfTokenizerRegexScanner(unittest.TestCase):
    """Verifies malformed-delimiter safety, operator semantics, and throughput."""

    def test_negative_control_pdf_tokenizer_malformed_delimiters_and_edge_cases(
        self,
    ) -> None:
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
            self.assertLess(elapsed_ms, 2000.0)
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

    def test_pdf_tokenizer_valid_operators_and_1mib_throughput(self) -> None:
        """Valid PDF operators extract expected text and 1 MiB stream tokenizes promptly."""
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
        self.assertLess(elapsed_ms, 3000.0)


if __name__ == "__main__":
    unittest.main()
