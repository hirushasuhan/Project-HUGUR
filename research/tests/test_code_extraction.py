"""Unit tests for canonical research.code_extraction.extract_python_code."""

import os
import sys
import unittest

RESEARCH_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RESEARCH_DIR not in sys.path:
    sys.path.insert(0, RESEARCH_DIR)

import code_extraction  # noqa: E402
import eval_m1  # noqa: E402
import pai  # noqa: E402
import run_bakeoff  # noqa: E402
from code_extraction import extract_python_code  # noqa: E402


class TestCodeExtraction(unittest.TestCase):
    def test_reexport_identity(self):
        """All research modules re-export the same canonical extract_python_code function."""
        self.assertIs(pai.extract_python_code, code_extraction.extract_python_code)
        self.assertIs(eval_m1.extract_python_code, code_extraction.extract_python_code)
        self.assertIs(
            run_bakeoff.extract_python_code, code_extraction.extract_python_code
        )

    def test_standard_python_fence(self):
        raw = "Here is the code:\n```python\ndef add(a, b):\n    return a + b\n```\nHope it helps!"
        self.assertEqual(extract_python_code(raw), "def add(a, b):\n    return a + b")

    def test_short_py_fence(self):
        raw = "Solution:\n```py\ndef double(x):\n    return x * 2\n```"
        self.assertEqual(extract_python_code(raw), "def double(x):\n    return x * 2")

    def test_case_insensitive_python_fence(self):
        raw = "```Python\ndef greet(name):\n    return f'Hello, {name}'\n```"
        self.assertEqual(
            extract_python_code(raw), "def greet(name):\n    return f'Hello, {name}'"
        )

    def test_untagged_generic_fence(self):
        raw = "```\ndef sub(a, b):\n    return a - b\n```"
        self.assertEqual(extract_python_code(raw), "def sub(a, b):\n    return a - b")

    def test_raw_code_without_fences(self):
        raw = "  def mul(a, b):\n    return a * b  \n"
        self.assertEqual(extract_python_code(raw), "def mul(a, b):\n    return a * b")

    def test_multiple_python_blocks_returns_longest(self):
        raw = (
            "Example call:\n"
            "```python\n"
            "print(solve(1))\n"
            "```\n"
            "Implementation:\n"
            "```python\n"
            "def solve(n):\n"
            "    total = 0\n"
            "    for i in range(n):\n"
            "        total += i\n"
            "    return total\n"
            "```\n"
        )
        expected = (
            "def solve(n):\n"
            "    total = 0\n"
            "    for i in range(n):\n"
            "        total += i\n"
            "    return total"
        )
        self.assertEqual(extract_python_code(raw), expected)

    def test_blank_leading_python_fence_is_skipped(self):
        raw = "```python\n   \n```\n```python\ndef ok():\n    return True\n```"
        self.assertEqual(extract_python_code(raw), "def ok():\n    return True")

    def test_blank_leading_generic_fence_is_skipped(self):
        raw = "```\n\n```\n```\ndef ok():\n    return 1\n```"
        self.assertEqual(extract_python_code(raw), "def ok():\n    return 1")

    def test_leading_non_python_fence_prefers_python_fence(self):
        raw = (
            "Install dependencies:\n"
            "```bash\n"
            "pip install something-very-long-package-name-that-exceeds-python-block\n"
            "```\n"
            "Then run:\n"
            "```python\n"
            "def f():\n"
            "    return 42\n"
            "```\n"
        )
        self.assertEqual(extract_python_code(raw), "def f():\n    return 42")

    def test_word_boundary_rejects_pyyaml_as_python_tag(self):
        raw = (
            "```pyyaml\n"
            "name: example-configuration-with-lots-of-text\n"
            "version: 1.0.0\n"
            "description: should not be treated as a python fence\n"
            "```\n"
            "```python\n"
            "x = 1\n"
            "```\n"
        )
        self.assertEqual(extract_python_code(raw), "x = 1")

    def test_word_boundary_rejects_hyphenated_py_tag(self):
        raw = (
            "```py-yaml\n"
            "long_key: long_value_that_is_longer_than_python_code\n"
            "```\n"
            "```py\n"
            "y = 2\n"
            "```\n"
        )
        self.assertEqual(extract_python_code(raw), "y = 2")

    def test_unclosed_python_fence_truncated_response(self):
        raw = "Here is the implementation:\n```python\ndef fib(n):\n    return n if n < 2 else fib(n - 1) + fib(n - 2)"
        self.assertEqual(
            extract_python_code(raw),
            "def fib(n):\n    return n if n < 2 else fib(n - 1) + fib(n - 2)",
        )

    def test_unclosed_py_fence_after_closed_non_python_fence(self):
        raw = "```bash\necho setup\n```\n```py\ndef answer():\n    return 42"
        self.assertEqual(extract_python_code(raw), "def answer():\n    return 42")

    def test_unclosed_generic_fence_truncated_response(self):
        raw = "Code:\n```\ndef inc(x):\n    return x + 1"
        self.assertEqual(extract_python_code(raw), "def inc(x):\n    return x + 1")

    def test_closed_empty_python_fence_does_not_capture_subsequent_fence(self):
        raw = "```python\n```\n```text\ndef fallback():\n    return 7\n```"
        self.assertEqual(extract_python_code(raw), "def fallback():\n    return 7")

    def test_bare_language_label_generic_fence_is_skipped(self):
        raw = "```\npython\n```\n```\ndef real():\n    return 9\n```"
        self.assertEqual(extract_python_code(raw), "def real():\n    return 9")

    def test_empty_and_whitespace_inputs(self):
        self.assertEqual(extract_python_code(""), "")
        self.assertEqual(extract_python_code("   \n\t  "), "")


if __name__ == "__main__":
    unittest.main()
