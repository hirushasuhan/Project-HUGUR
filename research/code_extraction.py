"""Shared helper for extracting Python source code from model responses."""

from __future__ import annotations

import re

_CLOSED_PYTHON_FENCE_RE = re.compile(
    r"```(?:python|py)\b(?=[ \t\r\n]|```)[ \t]*\r?\n?([\s\S]*?)```",
    re.IGNORECASE,
)
_UNCLOSED_PYTHON_FENCE_RE = re.compile(
    r"```(?:python|py)\b(?=[ \t\r\n])[ \t]*\r?\n?((?:(?!```)[\s\S])*)$",
    re.IGNORECASE,
)
_CLOSED_GENERIC_FENCE_RE = re.compile(
    r"```(?:[^\r\n`]*\r?\n)?([\s\S]*?)```",
)
_UNCLOSED_GENERIC_FENCE_RE = re.compile(
    r"```(?:[^\r\n`]*\r?\n)?((?:(?!```)[\s\S])*)$",
)
_BARE_FENCE_LABELS = frozenset({"markdown", "python", "py"})


def extract_python_code(raw_text: str) -> str:
    """Extracts Python code from fenced model output or returns stripped raw text.

    Resolution order:
    1. Longest non-empty closed ``python`` or ``py`` fence (case-insensitive).
    2. Non-empty unclosed ``python`` or ``py`` fence (for truncated responses).
    3. First non-empty closed generic fence whose content is not a bare label.
    4. Non-empty unclosed generic fence whose content is not a bare label.
    5. Stripped raw text fallback (``""`` for empty or whitespace-only input).
    """
    if not raw_text or not raw_text.strip():
        return ""

    py_matches = _CLOSED_PYTHON_FENCE_RE.findall(raw_text)
    if py_matches:
        valid_blocks = [match.strip() for match in py_matches if match.strip()]
        if valid_blocks:
            return max(valid_blocks, key=len)

    unclosed_py = _UNCLOSED_PYTHON_FENCE_RE.search(raw_text)
    if unclosed_py:
        cleaned = unclosed_py.group(1).strip()
        if cleaned:
            return cleaned

    for match in _CLOSED_GENERIC_FENCE_RE.findall(raw_text):
        cleaned = match.strip()
        if cleaned and cleaned.lower() not in _BARE_FENCE_LABELS:
            return cleaned

    unclosed_generic = _UNCLOSED_GENERIC_FENCE_RE.search(raw_text)
    if unclosed_generic:
        cleaned = unclosed_generic.group(1).strip()
        if cleaned and cleaned.lower() not in _BARE_FENCE_LABELS:
            return cleaned

    return raw_text.strip()
