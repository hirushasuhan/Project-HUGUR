"""Exercise TOON encoding boundaries and JSON fallbacks."""

import csv
import json
import unittest

import _bootstrap  # noqa: F401
from prompt_optimizer import _encode_uniform_list_toon, estimate_tokens_fast, to_toon


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ToonEncodingTests(unittest.TestCase):
    def test_sparse_rows_fall_back_to_json(self):
        rows = [{"a": 1, "b": 2}, {"c": 3, "d": 4}]
        self.assertIsNone(_encode_uniform_list_toon(rows))
        self.assertEqual(to_toon(rows), (compact_json(rows), False))

    def test_density_of_exactly_sixty_percent_is_accepted(self):
        rows = [{"a": 1, "b": 2, "c": 3}, {"a": 4, "d": 5, "e": 6}]
        self.assertEqual(
            _encode_uniform_list_toon(rows), "items[2]{a,b,c,d,e}:\n  1,2,3,,\n  4,,,5,6"
        )

    def test_eighteen_columns_are_allowed_but_nineteen_are_not(self):
        row = {f"field{i}": i for i in range(18)}
        self.assertIsNotNone(_encode_uniform_list_toon([row]))
        rows = [{**row, "extra": 99}]
        self.assertIsNone(_encode_uniform_list_toon(rows))
        self.assertEqual(to_toon(rows), (compact_json(rows), False))

    def test_csv_quotes_line_breaks_and_sinhala_text(self):
        rows = [
            {"display_name": "සිංහල", "detailed_note": 'hello, "world"\r\nnext\nend'},
            {"display_name": "東京", "detailed_note": "කොළඹ"},
        ] * 3
        encoded, used_toon = to_toon(rows, name="records")
        self.assertTrue(used_toon)
        header, *lines = encoded.splitlines()
        self.assertEqual(header, "records[6]{display_name,detailed_note}:")
        self.assertEqual(lines[0], '  සිංහල,"hello, ""world"" next end"')
        parsed = list(csv.reader(lines, skipinitialspace=True))
        self.assertEqual(parsed[:2], [["සිංහල", 'hello, "world" next end'], ["東京", "කොළඹ"]])

    def test_candidate_below_savings_threshold_stays_json(self):
        rows = [{"x": 1}, {"x": 2}]
        raw = compact_json(rows)
        candidate = _encode_uniform_list_toon(rows)
        self.assertIsNotNone(candidate)
        self.assertLess(
            (estimate_tokens_fast(raw) - estimate_tokens_fast(candidate))
            / estimate_tokens_fast(raw),
            0.15,
        )
        self.assertEqual(to_toon(rows), (raw, False))


if __name__ == "__main__":
    unittest.main()
