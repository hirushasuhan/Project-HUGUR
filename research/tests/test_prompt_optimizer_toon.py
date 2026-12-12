"""Boundary and Unicode edge-case tests for TOON encoding (issue #10).

Covers the guards in ``research/prompt_optimizer.py``:
  - sparse dicts fall back to JSON below the 60% density rule,
  - the 18-column cap (18 accepted, 19 refused),
  - CSV quoting for embedded commas, quotes and newlines,
  - Unicode (Sinhala, CJK, emoji) values survive encoding unchanged,
  - negative controls where TOON does not save the required 15% tokens.

Token math in the comments uses ``estimate_tokens_fast`` (1 token per
4 characters, rounded up): ``max(1, (len(text) + 3) // 4)``.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import prompt_optimizer


def _compact_json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class TestToonDensityBoundaries(unittest.TestCase):
    def test_sparse_dicts_fall_back_to_json(self) -> None:
        # Four rows, four distinct keys: 4 of 16 cells filled (25%),
        # below the 60% density rule, so no TOON candidate is built.
        rows = [{"a": 1}, {"b": 2}, {"c": 3}, {"d": 4}]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertFalse(used)
        self.assertEqual(out, _compact_json(rows))

    def test_exactly_sixty_percent_density_is_accepted(self) -> None:
        # 12 of 20 cells filled: exactly 60%, and the rule refuses only
        # strictly below 60%, so the encoder accepts these rows.
        rows = [
            {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5},
            {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5},
            {"a": 1},
            {"a": 1},
        ]
        encoded = prompt_optimizer._encode_uniform_list_toon(rows)
        self.assertIsNotNone(encoded)
        self.assertTrue(encoded.startswith("items[4]{a,b,c,d,e}:"))
        # Missing cells render empty, keeping every row aligned.
        self.assertIn("  1,,,,\n", encoded)

    def test_just_below_sixty_percent_density_falls_back(self) -> None:
        # 11 of 20 cells filled (55%): one key short of the boundary.
        rows = [
            {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5},
            {"a": 1, "b": 2, "c": 3, "d": 4},
            {"a": 1},
            {"a": 1},
        ]
        self.assertIsNone(prompt_optimizer._encode_uniform_list_toon(rows))
        out, used = prompt_optimizer.to_toon(rows)
        self.assertFalse(used)
        self.assertEqual(out, _compact_json(rows))

    def test_eighteen_columns_accepted_nineteen_refused(self) -> None:
        rows_18 = [{f"c{i:02d}": i for i in range(18)} for _ in range(3)]
        encoded = prompt_optimizer._encode_uniform_list_toon(rows_18)
        self.assertIsNotNone(encoded)
        self.assertTrue(encoded.startswith("items[3]{c00,c01,"))

        rows_19 = [{f"c{i:02d}": i for i in range(19)} for _ in range(3)]
        self.assertIsNone(prompt_optimizer._encode_uniform_list_toon(rows_19))

    def test_row_cap_adds_omission_line(self) -> None:
        rows = [{"id": i} for i in range(5)]
        encoded = prompt_optimizer._encode_uniform_list_toon(rows, max_rows=3)
        self.assertTrue(encoded.startswith("items[3]{id}:"))
        self.assertIn("  ... (2 additional rows omitted)", encoded)


class TestToonEscaping(unittest.TestCase):
    def test_escape_cell_quoting_rules(self) -> None:
        escape = prompt_optimizer._escape_toon_cell
        self.assertEqual(escape("a,b"), '"a,b"')
        self.assertEqual(escape('say "hi"'), '"say ""hi"""')
        self.assertEqual(escape("line1\nline2"), "line1 line2")
        self.assertEqual(escape("a\r\nb"), "a b")
        self.assertEqual(escape(None), "null")
        self.assertEqual(escape(True), "true")
        self.assertEqual(escape(False), "false")
        self.assertEqual(escape(7), "7")
        self.assertEqual(escape(2.5), "2.5")
        # A list cell renders as compact JSON, then gets quoted because
        # that JSON contains a comma, with inner quotes doubled.
        self.assertEqual(escape(["x", "y"]), '"[""x"",""y""]"')

    def test_quoted_cells_stay_on_one_row(self) -> None:
        rows = [{"id": i, "note": 'a,"b" c'} for i in range(20)]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertTrue(used)
        # One header line plus one line per row: no cell breaks a row.
        self.assertEqual(len(out.splitlines()), 21)
        self.assertIn('  0,"a,""b"" c"', out)
        self.assertIn('  19,"a,""b"" c"', out)

    def test_newline_cells_are_flattened(self) -> None:
        rows = [{"id": i, "note": "line1\nline2"} for i in range(20)]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertTrue(used)
        self.assertEqual(len(out.splitlines()), 21)
        self.assertIn("line1 line2", out)
        self.assertNotIn("line1\nline2", out)


class TestToonUnicode(unittest.TestCase):
    def test_sinhala_strings_survive_toon(self) -> None:
        rows = [{"id": i, "greeting": "ආයුබෝවන් ලෝකය"} for i in range(20)]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertTrue(used)
        # No ASCII escaping: the Sinhala text appears verbatim.
        self.assertIn("ආයුබෝවන් ලෝකය", out)
        self.assertNotIn("\\u", out)

    def test_single_sinhala_row_falls_back_without_savings(self) -> None:
        rows = [{"id": 1, "word": "ආයුබෝවන්"}]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertFalse(used)
        self.assertEqual(out, _compact_json(rows))
        # The JSON fallback still keeps the Sinhala text readable.
        self.assertIn("ආයුබෝවන්", out)

    def test_emoji_and_mixed_script_cells(self) -> None:
        escape = prompt_optimizer._escape_toon_cell
        self.assertEqual(escape("done 🎉"), "done 🎉")
        self.assertEqual(escape("你好 hello"), "你好 hello")

        rows = [{"id": i, "note": "ok 🎉"} for i in range(20)]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertTrue(used)
        self.assertIn("ok 🎉", out)


class TestToonSavingsNegativeControls(unittest.TestCase):
    def test_single_long_value_falls_back(self) -> None:
        # One row, one long value: the TOON header costs more than the
        # JSON punctuation it removes, so there are no savings at all.
        rows = [{"a": "x" * 100}]
        out, used = prompt_optimizer.to_toon(rows)
        self.assertFalse(used)
        self.assertEqual(out, _compact_json(rows))

    def test_just_above_cutoff_encodes_just_below_falls_back(self) -> None:
        # Two rows, 8-char values: JSON 49 chars (13 tokens) vs TOON
        # 41 chars (11 tokens), a 15.4% saving, just over the 15% bar.
        rows_8 = [{"id": i, "v": "x" * 8} for i in range(1, 3)]
        _out, used_8 = prompt_optimizer.to_toon(rows_8)
        self.assertTrue(used_8)

        # Two rows, 10-char values: JSON 53 chars (14 tokens) vs TOON
        # 45 chars (12 tokens), a 14.3% saving, just under the bar.
        rows_10 = [{"id": i, "v": "x" * 10} for i in range(1, 3)]
        out_10, used_10 = prompt_optimizer.to_toon(rows_10)
        self.assertFalse(used_10)
        self.assertEqual(out_10, _compact_json(rows_10))

    def test_higher_savings_threshold_forces_fallback(self) -> None:
        rows = [
            {"id": i, "service": f"svc-{i % 3}", "status": "ok", "latency_ms": 20 + i}
            for i in range(1, 25)
        ]
        _out, used = prompt_optimizer.to_toon(rows, min_savings_ratio=0.9)
        self.assertFalse(used)

    def test_non_uniform_and_empty_inputs_fall_back(self) -> None:
        for data in ([1, 2, 3], [], {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5}):
            out, used = prompt_optimizer.to_toon(data)
            self.assertFalse(used, data)
            self.assertEqual(out, _compact_json(data))


if __name__ == "__main__":
    unittest.main()
