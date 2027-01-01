"""Pure chat title sanitization and heuristic title generation helpers."""

from __future__ import annotations

import re
import sys
from typing import Any

sys.dont_write_bytecode = True

_TITLE_MAX_LEN = 60
_TITLE_GENERATION_TIMEOUT_S = 15.0
_TITLE_PROMPT_MSG_MAX_CHARS = 600
_TITLE_PLACEHOLDER_TITLES = frozenset(
    {"", "Conversation", "New Conversation", "Temporary Chat"}
)
_TITLE_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:traceback\s*\(most recent call last\):?|file\s+[\"']|at\s+\S+\s*\(|"
    r"caused by:|during handling of the above exception|"
    r"the above exception was the direct cause|[-=]{3,}\s*$)",
    re.IGNORECASE,
)
_TITLE_ERROR_LINE_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Failure|Fault)|"
    r"Error|Fatal|Panic|AssertionError|TypeError|KeyError|ValueError|RuntimeError)\b",
    re.IGNORECASE,
)
_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:chat|conversation|session)\s+)?(?:title|topic|subject|summary)\s*[:\-–—]\s*",
    re.IGNORECASE,
)


def _clamp_title_words(text: str, max_len: int = _TITLE_MAX_LEN) -> str:
    """Clamps a single-line title to max_len characters without mid-word jagged cuts."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) <= max_len:
        return clean
    limit = max(4, max_len - 3)
    cut = clean[:limit].rstrip()
    if " " in cut and len(cut) >= 12:
        word_cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
        if len(word_cut) >= max(8, limit // 2):
            cut = word_cut
    return cut + "..."


def _build_heuristic_chat_title(
    text: str, max_len: int = _TITLE_MAX_LEN, default: str = "Conversation"
) -> str:
    """Builds a readable fallback chat title (<= max_len chars) from raw user text."""
    raw = str(text or "").strip()
    if not raw:
        return default

    # Prefer prose outside fenced code blocks when available.
    prose = re.sub(r"```[\s\S]*?```", " ", raw)
    raw_lines_all = [
        ln.strip()
        for ln in raw.splitlines()
        if ln.strip() and not ln.strip().startswith("```")
    ]
    starts_with_trace = bool(
        raw_lines_all and _TITLE_BOILERPLATE_LINE_RE.match(raw_lines_all[0])
    )
    prose_lines = [
        ln.strip()
        for ln in prose.splitlines()
        if ln.strip() and not _TITLE_BOILERPLATE_LINE_RE.match(ln.strip())
    ]

    candidate = ""
    if prose_lines and not starts_with_trace:
        # Pick the first substantive non-boilerplate line.
        candidate = prose_lines[0]
        if len(candidate) < 8 and len(prose_lines) > 1:
            candidate = f"{candidate} {prose_lines[1]}"
    else:
        err_line = next(
            (ln for ln in reversed(raw_lines_all) if _TITLE_ERROR_LINE_RE.match(ln)),
            "",
        )
        if err_line:
            candidate = err_line
        else:
            non_bp = [
                ln for ln in raw_lines_all if not _TITLE_BOILERPLATE_LINE_RE.match(ln)
            ]
            candidate = (
                non_bp[0] if non_bp else (raw_lines_all[0] if raw_lines_all else "")
            )

    candidate = re.sub(r"[\x00-\x1f\x7f]+", " ", candidate)
    candidate = re.sub(r"^[\/\#\*\-\>\`\s\"'\u201c\u201d]+", "", candidate).strip()
    candidate = re.sub(r"[\"'`\u201c\u201d]+$", "", candidate).strip()
    candidate = re.sub(r"\s+", " ", candidate)
    if not candidate:
        return default
    return _clamp_title_words(candidate, max_len=max_len) or default


def _truncate_title_context_message(
    text: str, max_chars: int = _TITLE_PROMPT_MSG_MAX_CHARS
) -> str:
    """Bounds pasted code blocks and stack traces before sending to the title LLM."""
    raw = str(text or "").strip()
    if not raw:
        return ""

    def _shrink_fence(match: re.Match) -> str:
        body = match.group(1) or ""
        if len(body) <= 160:
            return match.group(0)
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        head = lines[0][:80] if lines else ""
        tail = lines[-1][:80] if len(lines) > 1 else ""
        if tail and tail != head:
            return f"[code/trace snippet: {head} ... {tail}]"
        return f"[code/trace snippet: {head}]"

    compact = re.sub(r"```[^\n]*\n?([\s\S]*?)```", _shrink_fence, raw)
    # Collapse long traceback frames while keeping the header and final exception line.
    if "Traceback (most recent call last):" in compact and len(compact) > max_chars:
        lines = [ln.strip() for ln in compact.splitlines() if ln.strip()]
        head_lines = lines[:2]
        tail_lines = lines[-2:] if len(lines) > 3 else lines[2:]
        compact = "\n".join(head_lines + ["..."] + tail_lines)

    if len(compact) <= max_chars:
        return compact
    half = max(60, (max_chars - 15) // 2)
    return compact[:half].rstrip() + "\n[...truncated...]\n" + compact[-half:].lstrip()


def _sanitize_generated_title(raw_title: str, max_len: int = _TITLE_MAX_LEN) -> str:
    """Sanitizes LLM title output to a single plain-text line of <= max_len characters."""
    text = str(raw_title or "")
    # Strip reasoning / thinking blocks emitted by R1/QwQ-style models.
    text = re.sub(r"<think>[\s\S]*?</think>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<think>[\s\S]*$", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"```[\s\S]*?```", " ", text)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    first_line = lines[0] if lines else ""
    if not first_line:
        return ""

    clean = re.sub(r"[\x00-\x1f\x7f]+", " ", first_line)
    clean = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s+", "", clean)
    clean = _TITLE_PREFIX_RE.sub("", clean)
    clean = re.sub(r"[*_`#]+", "", clean)
    clean = clean.strip().strip("\"'`\u201c\u201d\u2018\u2019")
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = clean.rstrip(".:;,!?-")
    clean = clean.strip()
    if not clean:
        return ""
    if len(clean) <= max_len:
        return clean
    return _clamp_title_words(clean, max_len=max_len)


def _build_title_generation_prompt(messages: list[dict[str, Any]]) -> str:
    """Builds a compact prompt for generating a 3-to-6 word conversation title."""
    snippets: list[str] = []
    for raw_msg in messages[:6]:
        if not isinstance(raw_msg, dict):
            continue
        role = str(raw_msg.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = str(raw_msg.get("text") or raw_msg.get("content") or "").strip()
        if not content:
            continue
        truncated = _truncate_title_context_message(
            content, max_chars=_TITLE_PROMPT_MSG_MAX_CHARS
        )
        label = "User" if role == "user" else "Assistant"
        snippets.append(f"{label}: {truncated}")
        if len(snippets) >= 4:
            break

    conversation_block = "\n\n".join(snippets)
    return (
        "Generate a concise, descriptive 3 to 6 word title for this conversation.\n"
        "Rules:\n"
        "- Output ONLY the plain-text title on a single line.\n"
        "- No quotes, no markdown, no prefixes like 'Title:', no trailing punctuation.\n"
        "- Maximum 60 characters.\n\n"
        f"{conversation_block}\n\n"
        "Title:"
    )
