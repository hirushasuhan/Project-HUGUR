"""Local-first Attachment Vault and Oversized Document Chunker for HUGUR Desktop Studio.

Persists uploaded images and parsed documents under ``~/.pai/attachments/<session_id>/<attachment_id>``
using sanitized UUID directories, MIME/magic-byte verification, per-file (50 MiB) and per-session
(250 MiB) quotas, cached thumbnails, full multi-sheet Excel & PDF structured extraction, and
offline BM25/section-aware top-k chunk retrieval when documents exceed the active model's context
window.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import re
import shutil
import stat
import threading
import time
import uuid
import zipfile
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

_PATH_SECURITY_UNSET = object()
_path_security_mod: Any = _PATH_SECURITY_UNSET
_path_security_lock = threading.Lock()


def _get_path_security() -> Any:
    """Lazily import path_security so cold-importing attachment_vault does not load research.*."""
    global _path_security_mod
    if _path_security_mod is _PATH_SECURITY_UNSET:
        with _path_security_lock:
            if _path_security_mod is _PATH_SECURITY_UNSET:
                try:
                    from research import path_security as _mod
                except ImportError:
                    import path_security as _mod  # type: ignore[no-redef]
                _path_security_mod = _mod
    return _path_security_mod


_EPHEMERAL_POLICY_UNSET = object()
_ephemeral_policy_mod: Any = _EPHEMERAL_POLICY_UNSET
_ephemeral_policy_lock = threading.Lock()


def _get_ephemeral_policy() -> Any:
    """Lazily import ephemeral_policy so cold-importing attachment_vault does not load research.*."""
    global _ephemeral_policy_mod
    if _ephemeral_policy_mod is _EPHEMERAL_POLICY_UNSET:
        with _ephemeral_policy_lock:
            if _ephemeral_policy_mod is _EPHEMERAL_POLICY_UNSET:
                try:
                    import ephemeral_policy as _mod
                except ModuleNotFoundError:
                    try:
                        from research import ephemeral_policy as _mod
                    except ModuleNotFoundError:
                        _mod = None
                _ephemeral_policy_mod = _mod
    return _ephemeral_policy_mod


MAX_ATTACHMENT_FILE_BYTES = 50 * 1024 * 1024  # 50 MiB per file
MAX_SESSION_VAULT_BYTES = 250 * 1024 * 1024  # 250 MiB per session
MAX_ARCHIVE_ENTRY_DECOMP_BYTES = (
    10 * 1024 * 1024
)  # 10 MiB cumulative XML decompression cap (FINDING-12)
MAX_ARCHIVE_TOTAL_DECOMP_BYTES = (
    10 * 1024 * 1024
)  # 10 MiB total uncompressed per archive
MAX_PDF_STREAM_DECOMP_BYTES = 16 * 1024 * 1024
MAX_PDF_TOTAL_DECOMP_BYTES = (
    MAX_ARCHIVE_TOTAL_DECOMP_BYTES  # 10 MiB cumulative PDF decompression cap
)
MAX_PDF_STREAM_COUNT = 2000  # Maximum PDF streams / pages processed per document

IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "webp", "gif", "bmp"})
DOCUMENT_EXTENSIONS = frozenset(
    {
        "txt",
        "md",
        "markdown",
        "pdf",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "csv",
        "tsv",
        "json",
        "xml",
        "yaml",
        "yml",
        "log",
        "py",
        "js",
        "ts",
        "tsx",
        "jsx",
        "html",
        "css",
        "rs",
        "go",
        "java",
        "c",
        "cpp",
        "h",
        "hpp",
        "sh",
        "ps1",
        "sql",
        "toml",
        "ini",
        "cfg",
        "rtf",
    }
)

EXT_TO_MIME: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "txt": "text/plain",
    "md": "text/markdown",
    "csv": "text/csv",
    "json": "application/json",
    "html": "text/html",
    "xml": "application/xml",
}

SAFE_THUMBNAIL_MIME_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "image/bmp",
    }
)

_SAFE_MIME_RE = re.compile(r"^[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+$")
_ACTIVE_WEB_MIME_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "text/ecmascript",
        "application/ecmascript",
        "text/xml",
        "application/xml",
    }
)

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_ATTACHMENT_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_TOKEN_WORD_RE = re.compile(r"[a-z0-9_]+", re.IGNORECASE)

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "with",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "what",
        "which",
        "who",
        "how",
        "why",
        "when",
        "where",
        "can",
        "could",
        "would",
        "should",
        "will",
        "about",
        "into",
        "your",
        "please",
        "tell",
        "give",
        "show",
        "find",
        "explain",
        "summarize",
        "document",
        "file",
        "attached",
        "attachment",
    }
)


class VaultSecurityError(ValueError):
    """Raised when an attachment fails path containment, quota, size, or MIME checks."""


def _is_symlink_or_reparse(path: Path) -> bool:
    """Return True if *path* is a symlink or a Windows junction / reparse point.

    Always inspects the unresolved path via ``os.lstat`` so links pointing either
    inside or outside the vault are caught before ``Path.resolve()``.
    """
    return bool(
        _get_path_security().is_symlink_or_reparse(
            path,
            fail_closed=True,
            check_junction=True,
            lstat_fn=os.lstat,
        )
    )


def sanitize_session_id(session_id: str | None) -> str:
    """Validate or sanitize a session ID strictly to ``[A-Za-z0-9_-]{1,80}``."""
    raw = str(session_id or "").strip()
    if not raw:
        return "default_session"
    if ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw or ":" in raw:
        raise VaultSecurityError(
            "Invalid session_id: path traversal or reserved characters rejected."
        )
    if not _SESSION_ID_RE.match(raw):
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")[:80]
        if not cleaned:
            raise VaultSecurityError("Invalid session_id.")
        return cleaned
    return raw


def validate_attachment_id(attachment_id: str | None) -> str:
    """Strictly validate a 32-char lowercase hex UUID attachment identifier."""
    raw = str(attachment_id or "").strip().lower()
    if not _ATTACHMENT_ID_RE.match(raw):
        raise VaultSecurityError("Invalid attachment_id format.")
    return raw


def sanitize_display_filename(filename: str | None) -> str:
    """Extract a safe display basename (never used directly as a vault directory path)."""
    raw = str(filename or "document.txt").replace("\\", "/").split("/")[-1].strip()
    raw = re.sub(r"[\x00-\x1f\x7f]+", "", raw)
    raw = raw.replace("..", ".")
    if not raw or raw in (".", ".."):
        return "document.txt"
    return raw[:180]


def _sanitize_declared_mime(declared_mime: str | None) -> str:
    """Validate a caller-supplied MIME type token; reject CRLF/control/whitespace and active web types."""
    if not isinstance(declared_mime, str) or not declared_mime:
        return "text/plain"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in declared_mime):
        return "text/plain"
    candidate = declared_mime.lower()
    if len(candidate) > 128 or not _SAFE_MIME_RE.match(candidate):
        return "text/plain"
    if candidate in _ACTIVE_WEB_MIME_TYPES:
        return "application/octet-stream"
    return candidate


def _is_valid_raster_image_bytes(data: bytes, mime: str) -> bool:
    """Verify that raw bytes match the magic signature for an allowlisted raster MIME type."""
    head = data[:16]
    if mime == "image/png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return head.startswith(b"\xff\xd8\xff")
    if mime == "image/webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if mime == "image/gif":
        return head.startswith(b"GIF87a") or head.startswith(b"GIF89a")
    if mime == "image/bmp":
        return head.startswith(b"BM")
    return False


def verify_mime_and_magic(
    filename: str, raw_bytes: bytes, declared_mime: str | None = None
) -> tuple[str, str]:
    """Verify file extension and magic bytes. Returns ``(ext, verified_mime)`` or raises ``VaultSecurityError``."""
    safe_name = sanitize_display_filename(filename)
    ext = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else "txt"
    if not ext or len(ext) > 12 or not ext.isalnum():
        ext = "txt"

    head = raw_bytes[:16]

    if ext in IMAGE_EXTENSIONS:
        if ext == "png":
            if not head.startswith(b"\x89PNG\r\n\x1a\n"):
                raise VaultSecurityError(
                    "MIME verification failed: file does not match PNG signature."
                )
            return "png", "image/png"
        if ext in ("jpg", "jpeg"):
            if not head.startswith(b"\xff\xd8\xff"):
                raise VaultSecurityError(
                    "MIME verification failed: file does not match JPEG signature."
                )
            return ext, "image/jpeg"
        if ext == "webp":
            if not (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
                raise VaultSecurityError(
                    "MIME verification failed: file does not match WEBP signature."
                )
            return "webp", "image/webp"
        if ext == "gif":
            if not (head.startswith(b"GIF87a") or head.startswith(b"GIF89a")):
                raise VaultSecurityError(
                    "MIME verification failed: file does not match GIF signature."
                )
            return "gif", "image/gif"
        if ext == "bmp":
            if not head.startswith(b"BM"):
                raise VaultSecurityError(
                    "MIME verification failed: file does not match BMP signature."
                )
            return "bmp", "image/bmp"

    if ext == "pdf":
        if b"%PDF-" not in raw_bytes[:1024]:
            raise VaultSecurityError(
                "MIME verification failed: file does not contain a valid %PDF- header."
            )
        return "pdf", "application/pdf"

    if ext in ("docx", "xlsx"):
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise VaultSecurityError(
                f"MIME verification failed: .{ext} file does not match ZIP/OOXML signature."
            )
        return ext, EXT_TO_MIME.get(ext, "application/octet-stream")

    # Reject executable binaries disguised as text documents
    if head.startswith((b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe")):
        raise VaultSecurityError(
            "Executable binary payload rejected by attachment MIME verification."
        )

    mime = EXT_TO_MIME.get(ext) or _sanitize_declared_mime(declared_mime)
    return ext, mime


def estimate_tokens(text: str, is_image: bool = False, byte_size: int = 0) -> int:
    """Estimate token footprint for context-window budgeting."""
    if is_image:
        # Standard vision tile budget estimate (256..1024 tokens scaled lightly by resolution/size)
        if byte_size > 1_500_000:
            return 1024
        if byte_size > 400_000:
            return 768
        return 512
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _sheet_sort_key(path_name: str) -> tuple[int, str]:
    m = re.search(r"sheet(\d+)\.xml$", path_name, re.IGNORECASE)
    return (int(m.group(1)) if m else 999999, path_name)


def _read_zip_member_bounded(
    z: zipfile.ZipFile,
    member_name: str,
    max_bytes: int,
    chunk_size: int = 65536,
) -> bytes:
    """Read a ZIP member via bounded chunked streaming so spoofed file_size headers cannot bypass caps."""
    if max_bytes < 0:
        raise ValueError(
            f"Uncompressed ZIP budget exhausted before reading '{member_name}'"
        )
    info = z.getinfo(member_name)
    if info.file_size > max_bytes:
        raise ValueError(
            f"Uncompressed ZIP entry '{member_name}' exceeds {max_bytes} byte cap"
        )

    chunks: list[bytes] = []
    total = 0
    with z.open(member_name, "r") as src:
        while True:
            chunk = src.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(
                    f"Decompressed ZIP entry '{member_name}' exceeds {max_bytes} byte cap"
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _resolve_xlsx_sheet_names(
    z: zipfile.ZipFile, max_meta_bytes: int = 2 * 1024 * 1024
) -> dict[str, str]:
    """Map archive worksheet paths (e.g. 'xl/worksheets/sheet9.xml') to human-readable sheet names."""
    from research.safe_xml import UnsafeXMLError, safe_fromstring

    mapping: dict[str, str] = {}
    try:
        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in z.namelist():
            rel_bytes = _read_zip_member_bounded(
                z, "xl/_rels/workbook.xml.rels", max_meta_bytes
            )
            rtree = safe_fromstring(rel_bytes, max_bytes=max_meta_bytes)
            for rel in rtree.iter():
                if rel.tag.endswith("Relationship"):
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "").lstrip("/")
                    if rid and target:
                        full_target = (
                            target if target.startswith("xl/") else f"xl/{target}"
                        )
                        rels[rid] = full_target
        if "xl/workbook.xml" in z.namelist():
            wb_bytes = _read_zip_member_bounded(z, "xl/workbook.xml", max_meta_bytes)
            wtree = safe_fromstring(wb_bytes, max_bytes=max_meta_bytes)
            for sh in wtree.iter():
                if sh.tag.endswith("sheet"):
                    name = sh.attrib.get("name", "").strip()
                    rid = ""
                    for k, v in sh.attrib.items():
                        if k.endswith("}id") or k == "r:id" or k == "id":
                            rid = v
                            break
                    if name and rid and rid in rels:
                        mapping[rels[rid]] = name
    except (UnsafeXMLError, VaultSecurityError):
        raise
    except Exception:
        pass
    return mapping


def _parse_xlsx_structured(
    raw_bytes: bytes,
    max_decomp_bytes: int = MAX_ARCHIVE_TOTAL_DECOMP_BYTES,
    max_sheets: int | None = None,
) -> tuple[str, list[dict[str, Any]], int, int]:
    """Parse sheets of an .xlsx workbook into structured sections with streaming byte caps.

    When *max_sheets* is ``None``, all sheets are parsed; otherwise at most *max_sheets*
    sheets (in numeric worksheet order) are parsed. Returns
    ``(full_text, sections, total_sheets, parsed_sheets)``.
    """
    from research.safe_xml import safe_fromstring

    sections: list[dict[str, Any]] = []
    full_parts: list[str] = []
    remaining_budget = max_decomp_bytes

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            ss_bytes = _read_zip_member_bounded(
                z, "xl/sharedStrings.xml", remaining_budget
            )
            remaining_budget -= len(ss_bytes)
            stree = safe_fromstring(ss_bytes, max_bytes=max_decomp_bytes)
            for si in stree.iter():
                if si.tag.endswith("si"):
                    item_text = "".join(
                        t.text for t in si.iter() if t.tag.endswith("t") and t.text
                    )
                    shared_strings.append(item_text.strip())

        sheet_name_map = _resolve_xlsx_sheet_names(
            z, max_meta_bytes=min(remaining_budget, 2 * 1024 * 1024)
        )
        sheets = sorted(
            [
                n
                for n in z.namelist()
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            ],
            key=_sheet_sort_key,
        )
        total_sheets = len(sheets)
        sheets_to_parse = (
            sheets[:max_sheets]
            if (max_sheets is not None and max_sheets >= 0)
            else sheets
        )
        parsed_sheets = 0

        for idx, sheet_path in enumerate(sheets_to_parse, start=1):
            sheet_bytes = _read_zip_member_bounded(z, sheet_path, remaining_budget)
            remaining_budget -= len(sheet_bytes)
            parsed_sheets += 1
            stree = safe_fromstring(sheet_bytes, max_bytes=max_decomp_bytes)
            sheet_rows: list[str] = []
            for row in stree.iter():
                if row.tag.endswith("row"):
                    cols: list[str] = []
                    for c in row.iter():
                        if c.tag.endswith("c"):
                            t_attr = c.attrib.get("t")
                            if t_attr == "inlineStr":
                                val = "".join(
                                    node.text
                                    for node in c.iter()
                                    if node.tag.endswith("t") and node.text
                                ).strip()
                                if val:
                                    cols.append(val)
                            else:
                                val = "".join(
                                    node.text
                                    for node in c.iter()
                                    if node.tag.endswith("v") and node.text
                                ).strip()
                                if (
                                    t_attr == "s"
                                    and val.isdigit()
                                    and int(val) < len(shared_strings)
                                ):
                                    cols.append(shared_strings[int(val)])
                                elif val:
                                    cols.append(val)
                    if cols:
                        sheet_rows.append(" | ".join(cols))

            sheet_label = sheet_name_map.get(sheet_path) or f"Sheet {idx}"
            sheet_text = "\n".join(sheet_rows).strip()
            header = f"=== Sheet {idx}: {sheet_label} ==="
            if sheet_text:
                sections.append(
                    {
                        "title": f"Sheet {idx}: {sheet_label}",
                        "sheet_index": idx,
                        "sheet_name": sheet_label,
                        "text": sheet_text,
                    }
                )
                full_parts.append(f"{header}\n{sheet_text}")
            else:
                sections.append(
                    {
                        "title": f"Sheet {idx}: {sheet_label}",
                        "sheet_index": idx,
                        "sheet_name": sheet_label,
                        "text": "",
                    }
                )

    return "\n\n".join(full_parts).strip(), sections, total_sheets, parsed_sheets


_MAX_PDF_CMAP_ENTRIES = 16384
_MAX_PDF_CMAP_RANGE_SPAN = 4096
_MAX_PDF_CMAP_DEST_BYTES = 64  # 32 UTF-16 code units; preserves ligatures while blocking single-CID amplification
_PDF_HEX_DIGITS = frozenset(b"0123456789abcdefABCDEF")
_PDF_BINARY_CID_RE = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _decode_pdf_literal_bytes(raw_s: bytes) -> bytes:
    """Decode PDF literal string escapes including octal codes (\\ddd), \\b, \\f, and line continuations."""
    out = bytearray()
    i = 0
    n = len(raw_s)
    escapes = {
        ord("n"): b"\n",
        ord("r"): b"\r",
        ord("t"): b"\t",
        ord("b"): b"\b",
        ord("f"): b"\f",
        ord("("): b"(",
        ord(")"): b")",
        ord("\\"): b"\\",
    }
    while i < n:
        ch = raw_s[i]
        if ch == 0x5C and i + 1 < n:  # backslash
            nxt = raw_s[i + 1]
            if nxt in (0x0A, 0x0D):
                i += 2
                if nxt == 0x0D and i < n and raw_s[i] == 0x0A:
                    i += 1
                continue
            if nxt in escapes:
                out.extend(escapes[nxt])
                i += 2
                continue
            if 0x30 <= nxt <= 0x37:  # octal \d, \dd, \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < n and len(oct_digits) < 3 and 0x30 <= raw_s[j] <= 0x37:
                    oct_digits += bytes([raw_s[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return bytes(out)


def _decode_pdf_hex_bytes(hex_s: bytes) -> bytes:
    """Decode PDF hex string contents into raw bytes, padding odd trailing nibble with 0."""
    cleaned = bytes(b for b in hex_s if b in b"0123456789abcdefABCDEF")
    if not cleaned:
        return b""
    if len(cleaned) % 2 == 1:
        cleaned += b"0"
    try:
        return bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return b""


def _decode_pdf_cmap_dest_bytes(hex_s: bytes, max_bytes: int) -> bytes:
    """Decode a CMap destination hex string, rejecting values exceeding ``max_bytes`` before full decoding."""
    if max_bytes < 1:
        raise VaultSecurityError(
            "PDF /ToUnicode CMap destination byte cap must be at least 1."
        )
    max_nibbles = max_bytes * 2
    nibbles = bytearray()
    for b in hex_s:
        if b in _PDF_HEX_DIGITS:
            if len(nibbles) >= max_nibbles:
                raise VaultSecurityError(
                    f"PDF /ToUnicode CMap destination exceeds {max_bytes} byte cap."
                )
            nibbles.append(b)
    if not nibbles:
        return b""
    if len(nibbles) % 2 == 1:
        nibbles.append(ord("0"))
    try:
        return bytes.fromhex(nibbles.decode("ascii"))
    except ValueError:
        return b""


def _decode_pdf_utf16be_bytes(raw_b: bytes) -> str:
    """Decode a ToUnicode destination byte sequence into Unicode text."""
    if not raw_b:
        return ""
    if len(raw_b) % 2 == 0:
        return raw_b.decode("utf-16-be", errors="replace")
    return raw_b.decode("latin-1", errors="replace")


def _looks_like_binary_cid_bytes(data: bytes) -> bool:
    """Return True when raw bytes look like unmapped 2-byte CID glyph indices rather than ASCII/UTF-8 text."""
    if not data:
        return False
    nul_count = data.count(0)
    ctrl_count = len(_PDF_BINARY_CID_RE.findall(data))
    if nul_count >= 1 and (nul_count / len(data)) >= 0.15:
        return True
    if ctrl_count >= 2 and (ctrl_count / len(data)) >= 0.15:
        return True
    return False


def _extract_pdf_objects(raw_bytes: bytes) -> dict[int, bytes]:
    """Extract indirect PDF objects keyed by object number without crossing stream contents."""
    objs: dict[int, bytes] = {}
    obj_header_re = re.compile(rb"(?<![0-9])(\d+)\s+\d+\s+obj\b")
    pos = 0
    n = len(raw_bytes)
    while pos < n:
        m = obj_header_re.search(raw_bytes, pos)
        if not m:
            break
        obj_num = int(m.group(1))
        body_start = m.end()
        next_endobj = raw_bytes.find(b"endobj", body_start)
        if next_endobj == -1:
            break
        # Check whether a stream starts before endobj; if so, skip past endstream first
        stream_kw = raw_bytes.find(b"stream", body_start, next_endobj)
        if stream_kw != -1:
            prev_ch = raw_bytes[stream_kw - 1 : stream_kw]
            after_kw = raw_bytes[stream_kw + 6 : stream_kw + 8]
            if prev_ch not in (b"d", b"/") and (
                after_kw.startswith(b"\r\n")
                or after_kw.startswith(b"\n")
                or after_kw.startswith(b"\r")
            ):
                endstream_kw = raw_bytes.find(b"endstream", stream_kw + 6)
                if endstream_kw != -1:
                    real_endobj = raw_bytes.find(b"endobj", endstream_kw + 9)
                    if real_endobj != -1:
                        next_endobj = real_endobj
        if obj_num not in objs:
            objs[obj_num] = raw_bytes[body_start:next_endobj]
        pos = next_endobj + 6
    return objs


def _extract_stream_payload(obj_body: bytes) -> bytes | None:
    """Extract the raw stream bytes from an indirect PDF object body, if present."""
    m = re.search(rb"(?<!end)stream(?:\r\n|\n|\r)", obj_body)
    if not m:
        return None
    start = m.end()
    end = obj_body.rfind(b"endstream", start)
    if end == -1:
        return None
    payload = obj_body[start:end]
    if payload.endswith(b"\r\n"):
        payload = payload[:-2]
    elif payload.endswith((b"\n", b"\r")):
        payload = payload[:-1]
    return payload


def _decompress_pdf_stream_bounded(
    stream_bytes: bytes,
    remaining_budget: int,
    max_decomp_bytes: int,
) -> tuple[bytes, int, bool]:
    """Decompress a PDF stream with strict cumulative cap; returns (data, remaining_budget, was_flate)."""
    if remaining_budget <= 0:
        raise VaultSecurityError(
            f"PDF cumulative decompressed size exceeds {max_decomp_bytes} byte cap."
        )
    stream_cap = min(MAX_PDF_STREAM_DECOMP_BYTES, remaining_budget)
    try:
        decomp_obj = zlib.decompressobj()
        decomp = decomp_obj.decompress(stream_bytes, stream_cap + 1)
        if len(decomp) > stream_cap or decomp_obj.unconsumed_tail:
            raise VaultSecurityError(
                f"PDF cumulative decompressed size exceeds {max_decomp_bytes} byte cap."
            )
        return decomp, remaining_budget - len(decomp), True
    except zlib.error:
        if len(stream_bytes) > stream_cap:
            raise VaultSecurityError(
                f"PDF cumulative stream size exceeds {max_decomp_bytes} byte cap."
            ) from None
        data = stream_bytes[:stream_cap]
        return data, remaining_budget - len(data), False


def _parse_tounicode_cmap(
    cmap_bytes: bytes,
    max_entries: int = _MAX_PDF_CMAP_ENTRIES,
    max_range_span: int = _MAX_PDF_CMAP_RANGE_SPAN,
    max_dest_bytes: int = _MAX_PDF_CMAP_DEST_BYTES,
) -> tuple[dict[bytes, str], tuple[int, ...]]:
    """Parse a PDF /ToUnicode CMap stream into ({src_bytes: unicode_str}, code_widths_desc)."""
    cmap: dict[bytes, str] = {}
    widths = set()

    for block in re.finditer(
        rb"begincodespacerange([\s\S]*?)endcodespacerange", cmap_bytes
    ):
        for pair in re.finditer(
            rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>", block.group(1)
        ):
            src_b = _decode_pdf_hex_bytes(pair.group(1))
            if src_b:
                widths.add(len(src_b))

    for block in re.finditer(rb"beginbfchar([\s\S]*?)endbfchar", cmap_bytes):
        for pair in re.finditer(
            rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>", block.group(1)
        ):
            if len(cmap) >= max_entries:
                break
            src_b = _decode_pdf_hex_bytes(pair.group(1))
            dst_b = _decode_pdf_cmap_dest_bytes(pair.group(2), max_dest_bytes)
            if src_b:
                cmap[src_b] = _decode_pdf_utf16be_bytes(dst_b)
                widths.add(len(src_b))

    array_bfrange_re = re.compile(
        rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*\[([\s\S]*?)\]"
    )
    for block in re.finditer(rb"beginbfrange([\s\S]*?)endbfrange", cmap_bytes):
        text = block.group(1)
        # Array form: <start> <end> [<d1> <d2> ...]
        for m in array_bfrange_re.finditer(text):
            if len(cmap) >= max_entries:
                break
            start_b = _decode_pdf_hex_bytes(m.group(1))
            end_b = _decode_pdf_hex_bytes(m.group(2))
            if not start_b or len(start_b) != len(end_b):
                continue
            start_i = int.from_bytes(start_b, "big")
            end_i = int.from_bytes(end_b, "big")
            if end_i < start_i:
                continue
            w = len(start_b)
            widths.add(w)
            dst_list = re.findall(rb"<([0-9A-Fa-f\s]+)>", m.group(3))
            limit = min(end_i - start_i + 1, len(dst_list), max_range_span)
            for offset in range(limit):
                if len(cmap) >= max_entries:
                    break
                key = (start_i + offset).to_bytes(w, "big")
                dst_b = _decode_pdf_cmap_dest_bytes(dst_list[offset], max_dest_bytes)
                cmap[key] = _decode_pdf_utf16be_bytes(dst_b)
        # Strip matched array-form bfrange spans before scanning scalar ranges
        scalar_text = array_bfrange_re.sub(b" ", text)
        # Scalar range form: <start> <end> <dstStart>
        for m in re.finditer(
            rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>",
            scalar_text,
        ):
            if len(cmap) >= max_entries:
                break
            start_b = _decode_pdf_hex_bytes(m.group(1))
            end_b = _decode_pdf_hex_bytes(m.group(2))
            dst_b = _decode_pdf_cmap_dest_bytes(m.group(3), max_dest_bytes)
            if not start_b or len(start_b) != len(end_b) or not dst_b:
                continue
            start_i = int.from_bytes(start_b, "big")
            end_i = int.from_bytes(end_b, "big")
            if end_i < start_i:
                continue
            src_w = len(start_b)
            dst_w = len(dst_b)
            dst_i = int.from_bytes(dst_b, "big")
            widths.add(src_w)
            limit = min(end_i - start_i + 1, max_range_span)
            for offset in range(limit):
                if len(cmap) >= max_entries:
                    break
                key = (start_i + offset).to_bytes(src_w, "big")
                try:
                    val_b = (dst_i + offset).to_bytes(dst_w, "big")
                except OverflowError:
                    break
                cmap[key] = _decode_pdf_utf16be_bytes(val_b)

    sorted_widths = tuple(sorted(widths, reverse=True)) if widths else (2, 1)
    return cmap, sorted_widths


def _map_bytes_with_cmap(
    data: bytes,
    cmap: dict[bytes, str],
    widths: tuple[int, ...],
    max_chars: int | None = None,
) -> str:
    """Translate raw CID bytes into Unicode text using a parsed /ToUnicode CMap."""
    if max_chars is not None and max_chars < 0:
        raise VaultSecurityError("PDF extracted text exceeds cumulative character cap.")
    out: list[str] = []
    emitted = 0
    i = 0
    n = len(data)
    min_width = min(widths) if widths else 1
    if min_width < 1:
        min_width = 1
    while i < n:
        matched = False
        for w in widths:
            if i + w <= n:
                chunk = data[i : i + w]
                mapped = cmap.get(chunk)
                if mapped is not None:
                    emitted += len(mapped)
                    if max_chars is not None and emitted > max_chars:
                        raise VaultSecurityError(
                            "PDF extracted text exceeds cumulative character cap."
                        )
                    out.append(mapped)
                    i += w
                    matched = True
                    break
        if not matched:
            if min_width == 1:
                b = data[i]
                # Preserve printable ASCII only as a last resort; drop NUL/control bytes
                if 0x20 <= b <= 0x7E:
                    emitted += 1
                    if max_chars is not None and emitted > max_chars:
                        raise VaultSecurityError(
                            "PDF extracted text exceeds cumulative character cap."
                        )
                    out.append(chr(b))
                i += 1
            else:
                # Multi-byte CID stream: step by min_width (clamped to remaining bytes)
                # without emitting raw ASCII bytes so subsequent CIDs stay aligned.
                i += min(min_width, n - i)
    return "".join(out)


def _extract_pdf_dict_section(body: bytes, key: bytes) -> bytes | None:
    """Extract the balanced << ... >> dictionary immediately following ``key``."""
    m = re.search(re.escape(key) + rb"\s*<<", body)
    if not m:
        return None
    start = m.end() - 2
    depth = 0
    i = start
    n = len(body)
    while i < n:
        if body[i : i + 2] == b"<<":
            depth += 1
            i += 2
        elif body[i : i + 2] == b">>":
            depth -= 1
            i += 2
            if depth == 0:
                return body[start:i]
        else:
            i += 1
    return None


def _decode_pdf_content_string(
    raw_bytes: bytes,
    active_cmap: tuple[dict[bytes, str], tuple[int, ...]] | None,
    max_chars: int | None = None,
) -> tuple[str, bool]:
    """Decode one PDF string operand using the active CMap if available.

    Returns ``(decoded_text, saw_unmapped_binary_cid)``.
    """
    if max_chars is not None and max_chars < 0:
        raise VaultSecurityError("PDF extracted text exceeds cumulative character cap.")
    if not raw_bytes:
        return "", False
    if active_cmap is not None and active_cmap[0]:
        return (
            _map_bytes_with_cmap(
                raw_bytes, active_cmap[0], active_cmap[1], max_chars=max_chars
            ),
            False,
        )
    if raw_bytes.startswith(b"\xfe\xff"):
        utf16_payload = raw_bytes[2:]
        if max_chars is not None and len(utf16_payload) // 4 > max_chars:
            raise VaultSecurityError(
                "PDF extracted text exceeds cumulative character cap."
            )
        text = utf16_payload.decode("utf-16-be", errors="replace")
        if max_chars is not None and len(text) > max_chars:
            raise VaultSecurityError(
                "PDF extracted text exceeds cumulative character cap."
            )
        return text, False
    if _looks_like_binary_cid_bytes(raw_bytes):
        return "", True
    text = raw_bytes.decode("utf-8", errors="replace")
    if max_chars is not None and len(text) > max_chars:
        raise VaultSecurityError("PDF extracted text exceeds cumulative character cap.")
    return text.replace("\r", " ").replace("\n", " ").replace("\t", " "), False


_PDF_TOKEN_RE = re.compile(
    rb"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?=[ \t\r\n\f\x00()<>[\]{}/%]|\Z)"  # 1: num
    rb"|([^ \t\r\n\f\x00()<>[\]{}/%]+)"  # 2: op
    rb"|\(([^\\()]*)\)"  # 3: simple literal string (no escapes or nested parens)
    rb"|(\()"  # 4: complex literal string start
    rb"|(/[^\t \r\n\f\x00()<>[\]{}/%]*)"  # 5: name
    rb"|%[^\r\n]*"  # comment (skipped)
    rb"|<<"  # dictionary start (skipped)
    rb"|<([^>]*)>"  # 6: hex string
    rb"|(\[)"  # 7: array start
    rb"|(\])"  # 8: array end
    rb"|(<)"  # 9: unclosed hex string
    rb"|[){}]+"  # unmatched delimiters (skipped in one C scan)
)
_PDF_LITERAL_SPECIAL_RE = re.compile(rb"[\\()]")


def _tokenize_pdf_content_stream(
    content: bytes,
    font_cmaps: dict[bytes, tuple[dict[bytes, str], tuple[int, ...]]],
    max_chars: int | None = None,
) -> tuple[str, bool]:
    """Linear single-pass PDF content stream text extractor with CMap, Tf, Tm/Td/T* support.

    Returns ``(extracted_text, saw_unmapped_binary_cid)``.
    """
    if max_chars is not None and max_chars < 0:
        raise VaultSecurityError("PDF extracted text exceeds cumulative character cap.")
    out_parts: list[str] = []
    emitted_chars = 0
    operands: list[tuple[str, Any]] = []
    current_font: bytes | None = None
    in_array = False
    array_items: list[tuple[str, Any]] = []
    saw_binary_cid = False
    last_y: float | None = None
    last_x: float | None = None

    def _emit_break(new_line: bool) -> None:
        nonlocal emitted_chars
        if not out_parts:
            return
        last = out_parts[-1]
        if new_line:
            if last.endswith("\n"):
                return
            sep = "\n"
        else:
            if last.endswith((" ", "\n", "\t")):
                return
            sep = " "
        emitted_chars += 1
        if max_chars is not None and emitted_chars > max_chars:
            raise VaultSecurityError(
                "PDF extracted text exceeds cumulative character cap."
            )
        out_parts.append(sep)

    def _emit_str_bytes(raw_b: bytes) -> None:
        nonlocal saw_binary_cid, emitted_chars
        active_cmap = font_cmaps.get(current_font) if current_font is not None else None
        remaining_chars = max_chars - emitted_chars if max_chars is not None else None
        piece, was_bin = _decode_pdf_content_string(
            raw_b, active_cmap, max_chars=remaining_chars
        )
        if was_bin:
            saw_binary_cid = True
        if piece:
            emitted_chars += len(piece)
            if max_chars is not None and emitted_chars > max_chars:
                raise VaultSecurityError(
                    "PDF extracted text exceeds cumulative character cap."
                )
            out_parts.append(piece)

    finditer = _PDF_TOKEN_RE.finditer
    lit_search = _PDF_LITERAL_SPECIAL_RE.search
    pos = 0
    n = len(content)
    item: tuple[str, Any]
    while pos < n:
        restarted = False
        # Whitespace and unmatched delimiters (`)`, `{`, `}`, `>`) are not matched
        # by _PDF_TOKEN_RE, so C's finditer skips them with guaranteed forward progress.
        for m in finditer(content, pos):
            idx = m.lastindex
            if idx is None:
                continue
            if idx == 1:  # num
                item = ("num", float(m.group(1)))
                if in_array:
                    array_items.append(item)
                else:
                    operands.append(item)
                continue
            if idx == 2:  # op
                tok = m.group(2)
                # Operator handling
                if tok == b"Tf" and len(operands) >= 2 and operands[-2][0] == "name":
                    current_font = operands[-2][1]
                elif tok == b"Tm" and len(operands) >= 6:
                    nums = [v for t, v in operands[-6:] if t == "num"]
                    if len(nums) == 6:
                        x, y = nums[4], nums[5]
                        if last_y is not None and abs(y - last_y) > 2.0:
                            _emit_break(new_line=True)
                        elif last_x is not None and abs(x - last_x) > 8.0:
                            _emit_break(new_line=False)
                        last_x, last_y = x, y
                elif tok in (b"Td", b"TD") and len(operands) >= 2:
                    nums = [v for t, v in operands[-2:] if t == "num"]
                    if len(nums) == 2:
                        tx, ty = nums
                        if abs(ty) > 2.0:
                            _emit_break(new_line=True)
                            if last_y is not None:
                                last_y += ty
                        elif abs(tx) > 8.0:
                            _emit_break(new_line=False)
                elif tok == b"T*":
                    _emit_break(new_line=True)
                elif tok in (b"Tj", b"'", b'"'):
                    if tok in (b"'", b'"'):
                        _emit_break(new_line=True)
                    if operands and operands[-1][0] == "str":
                        _emit_str_bytes(operands[-1][1])
                elif tok == b"TJ":
                    if operands and operands[-1][0] == "arr":
                        for kind, val in operands[-1][1]:
                            if kind == "str":
                                _emit_str_bytes(val)
                            elif kind == "num" and val < -120.0:
                                _emit_break(new_line=False)
                elif tok == b"ET":
                    _emit_break(new_line=True)
                elif tok == b"BT":
                    last_x = None
                    last_y = None
                operands.clear()
                continue
            if idx == 3:  # simple literal string (escape-free)
                item = ("str", m.group(3))
                if in_array:
                    array_items.append(item)
                else:
                    operands.append(item)
                continue
            if idx == 4:  # complex literal string (escapes, nested parens, or unclosed)
                depth = 1
                start = m.end()
                j = start
                while j < n and depth > 0:
                    sm = lit_search(content, j)
                    if sm is None:
                        j = n
                        break
                    spos = sm.start()
                    c = content[spos]
                    if c == 0x5C:  # backslash
                        j = spos + 2
                        continue
                    if c == 0x28:  # (
                        depth += 1
                        j = spos + 1
                    else:  # )
                        depth -= 1
                        if depth == 0:
                            j = spos
                            break
                        j = spos + 1
                raw_lit = _decode_pdf_literal_bytes(content[start:j])
                item = ("str", raw_lit)
                if in_array:
                    array_items.append(item)
                else:
                    operands.append(item)
                pos = j + 1
                restarted = True
                break
            if idx == 5:  # name
                item = ("name", m.group(5))
                if in_array:
                    array_items.append(item)
                else:
                    operands.append(item)
                continue
            if idx == 6:  # hex string
                item = ("str", _decode_pdf_hex_bytes(m.group(6)))
                if in_array:
                    array_items.append(item)
                else:
                    operands.append(item)
                continue
            if idx == 7:  # array start
                in_array = True
                array_items = []
                continue
            if idx == 8:  # array end
                in_array = False
                operands.append(("arr", array_items))
                array_items = []
                continue
            if idx == 9:  # unclosed hex string
                break
        if not restarted:
            break

    raw_text = "".join(out_parts)
    # Clean excess horizontal whitespace while preserving line breaks
    cleaned_lines = [
        re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in raw_text.splitlines()
    ]
    return "\n".join(ln for ln in cleaned_lines if ln).strip(), saw_binary_cid


def _resolve_page_font_cmaps(
    page_body: bytes,
    objs: dict[int, bytes],
    cmap_cache: dict[int, tuple[dict[bytes, str], tuple[int, ...]]],
    remaining_budget: int,
    max_decomp_bytes: int,
) -> tuple[dict[bytes, tuple[dict[bytes, str], tuple[int, ...]]], int]:
    """Resolve /Resources -> /Font -> /ToUnicode CMap mappings for a PDF page."""
    font_cmaps: dict[bytes, tuple[dict[bytes, str], tuple[int, ...]]] = {}
    res_dict: bytes | None = None
    curr_body: bytes | None = page_body
    visited_parents: set[int] = set()
    while curr_body is not None:
        m_res_ref = re.search(rb"/Resources\s+(\d+)\s+\d+\s+R\b", curr_body)
        if m_res_ref:
            res_dict = objs.get(int(m_res_ref.group(1)))
        else:
            res_dict = _extract_pdf_dict_section(curr_body, b"/Resources")
        if res_dict:
            break
        m_parent = re.search(rb"/Parent\s+(\d+)\s+\d+\s+R\b", curr_body)
        if not m_parent:
            break
        parent_oid = int(m_parent.group(1))
        if parent_oid in visited_parents:
            break
        visited_parents.add(parent_oid)
        curr_body = objs.get(parent_oid)
    if not res_dict:
        return font_cmaps, remaining_budget

    font_dict: bytes | None = None
    m_font_ref = re.search(rb"/Font\s+(\d+)\s+\d+\s+R\b", res_dict)
    if m_font_ref:
        font_dict = objs.get(int(m_font_ref.group(1)))
    else:
        font_dict = _extract_pdf_dict_section(res_dict, b"/Font")
    if not font_dict:
        return font_cmaps, remaining_budget

    for fm in re.finditer(rb"(/[A-Za-z0-9_.\-+]+)\s+(\d+)\s+\d+\s+R\b", font_dict):
        fname = fm.group(1)
        font_oid = int(fm.group(2))
        font_body = objs.get(font_oid)
        if not font_body:
            continue
        m_tu = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R\b", font_body)
        if not m_tu:
            continue
        tu_oid = int(m_tu.group(1))
        if tu_oid in cmap_cache:
            font_cmaps[fname] = cmap_cache[tu_oid]
            continue
        tu_body = objs.get(tu_oid)
        if not tu_body:
            continue
        payload = _extract_stream_payload(tu_body)
        if payload is None:
            continue
        decomp, remaining_budget, _ = _decompress_pdf_stream_bounded(
            payload, remaining_budget, max_decomp_bytes
        )
        parsed = _parse_tounicode_cmap(decomp)
        cmap_cache[tu_oid] = parsed
        font_cmaps[fname] = parsed

    return font_cmaps, remaining_budget


def _extract_pdf_text_structured(
    raw_bytes: bytes,
    max_decomp_bytes: int = MAX_PDF_TOTAL_DECOMP_BYTES,
    max_pages: int = MAX_PDF_STREAM_COUNT,
) -> tuple[str, list[dict[str, Any]], int] | None:
    """Try optional structured PDF parsers (pypdf, PyPDF2, fitz/PyMuPDF, pdfplumber) within cumulative bounds."""
    if max_decomp_bytes < 0:
        raise VaultSecurityError(
            "PDF decompression budget exhausted before parsing document."
        )
    if max_pages < 1:
        raise VaultSecurityError("PDF stream count cap must be at least 1.")

    # 1. pypdf / PyPDF2
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            reader_cls = getattr(mod, "PdfReader", None)
            if reader_cls is not None:
                reader = reader_cls(io.BytesIO(raw_bytes))
                sections: list[dict[str, Any]] = []
                parts: list[str] = []
                total_chars = 0
                for idx, page in enumerate(getattr(reader, "pages", []), start=1):
                    if idx > max_pages:
                        raise VaultSecurityError(
                            f"PDF page count exceeds maximum allowed limit of {max_pages}."
                        )
                    p_text = (page.extract_text() or "").strip()
                    total_chars += len(p_text)
                    if total_chars > max_decomp_bytes:
                        raise VaultSecurityError(
                            f"PDF extracted text exceeds cumulative {max_decomp_bytes} character cap."
                        )
                    sections.append(
                        {"title": f"Page {idx}", "page": idx, "text": p_text}
                    )
                    if p_text:
                        parts.append(f"=== Page {idx} ===\n{p_text}")
                if parts:
                    return "\n\n".join(parts).strip(), sections, len(sections)
        except VaultSecurityError:
            raise
        except Exception:
            _log.debug(
                "_extract_pdf_text_structured: %s unavailable or failed",
                mod_name,
                exc_info=True,
            )

    # 2. PyMuPDF (fitz)
    try:
        fitz = __import__("fitz")
        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        try:
            sections = []
            parts = []
            total_chars = 0
            for idx, page in enumerate(doc, start=1):
                if idx > max_pages:
                    raise VaultSecurityError(
                        f"PDF page count exceeds maximum allowed limit of {max_pages}."
                    )
                p_text = (page.get_text("text") or "").strip()
                total_chars += len(p_text)
                if total_chars > max_decomp_bytes:
                    raise VaultSecurityError(
                        f"PDF extracted text exceeds cumulative {max_decomp_bytes} character cap."
                    )
                sections.append({"title": f"Page {idx}", "page": idx, "text": p_text})
                if p_text:
                    parts.append(f"=== Page {idx} ===\n{p_text}")
            if parts:
                joined = "\n\n".join(parts).strip()
                if "\x00" not in joined:
                    return joined, sections, len(sections)
                _log.debug(
                    "_extract_pdf_text_structured: fitz emitted NUL bytes; falling back to /ToUnicode CMap parser"
                )
        finally:
            doc.close()
    except VaultSecurityError:
        raise
    except Exception:
        _log.debug(
            "_extract_pdf_text_structured: fitz unavailable or failed",
            exc_info=True,
        )

    # 3. pdfplumber
    try:
        pdfplumber = __import__("pdfplumber")
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            sections = []
            parts = []
            total_chars = 0
            for idx, page in enumerate(pdf.pages, start=1):
                if idx > max_pages:
                    raise VaultSecurityError(
                        f"PDF page count exceeds maximum allowed limit of {max_pages}."
                    )
                p_text = (page.extract_text() or "").strip()
                total_chars += len(p_text)
                if total_chars > max_decomp_bytes:
                    raise VaultSecurityError(
                        f"PDF extracted text exceeds cumulative {max_decomp_bytes} character cap."
                    )
                sections.append({"title": f"Page {idx}", "page": idx, "text": p_text})
                if p_text:
                    parts.append(f"=== Page {idx} ===\n{p_text}")
            if parts:
                joined = "\n\n".join(parts).strip()
                if "\x00" not in joined:
                    return joined, sections, len(sections)
                _log.debug(
                    "_extract_pdf_text_structured: pdfplumber emitted NUL bytes; falling back to /ToUnicode CMap parser"
                )
    except VaultSecurityError:
        raise
    except Exception:
        _log.debug(
            "_extract_pdf_text_structured: pdfplumber unavailable or failed",
            exc_info=True,
        )

    return None


def _parse_pdf_structured(
    raw_bytes: bytes,
    max_decomp_bytes: int = MAX_PDF_TOTAL_DECOMP_BYTES,
    max_streams: int = MAX_PDF_STREAM_COUNT,
) -> tuple[str, list[dict[str, Any]], int]:
    """Parse full PDF text into page-level structured sections within cumulative decompression bounds."""
    if max_decomp_bytes < 0:
        raise VaultSecurityError(
            "PDF decompression budget exhausted before parsing document."
        )
    if max_streams < 1:
        raise VaultSecurityError("PDF stream count cap must be at least 1.")

    # 1. Optional structured PDF libraries (pypdf, PyPDF2, fitz, pdfplumber)
    structured = _extract_pdf_text_structured(
        raw_bytes,
        max_decomp_bytes=max_decomp_bytes,
        max_pages=max_streams,
    )
    if structured is not None:
        return structured

    # 2. Pure-Python structured page + /ToUnicode CMap extraction (handles Canva / Identity-H PDFs)
    page_marker_count = len(re.findall(rb"/Type\s*/Page\b", raw_bytes))
    remaining_budget = max_decomp_bytes
    total_extracted_chars = 0
    streams_seen = 0
    saw_any_binary_cid = False

    objs = _extract_pdf_objects(raw_bytes)
    if objs:
        page_objs = [
            (oid, body)
            for oid, body in objs.items()
            if re.search(rb"/Type\s*/Page\b", body)
            and not re.search(rb"/Type\s*/Pages\b", body)
        ]
        if page_objs:
            if len(page_objs) > max_streams:
                raise VaultSecurityError(
                    f"PDF page count ({len(page_objs)}) exceeds maximum allowed limit of {max_streams}."
                )
            sections = []
            parts = []
            cmap_cache: dict[int, tuple[dict[bytes, str], tuple[int, ...]]] = {}
            for page_num, (_oid, page_body) in enumerate(page_objs, start=1):
                font_cmaps, remaining_budget = _resolve_page_font_cmaps(
                    page_body, objs, cmap_cache, remaining_budget, max_decomp_bytes
                )
                content_ids: list[int] = []
                m_carr = re.search(rb"/Contents\s*\[([^\]]+)\]", page_body)
                if m_carr:
                    content_ids = [
                        int(cid)
                        for cid in re.findall(rb"(\d+)\s+\d+\s+R\b", m_carr.group(1))
                    ]
                else:
                    m_cref = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R\b", page_body)
                    if m_cref:
                        target_oid = int(m_cref.group(1))
                        target_body = objs.get(target_oid)
                        if (
                            target_body is not None
                            and _extract_stream_payload(target_body) is None
                        ):
                            m_ind_arr = re.search(rb"\[([^\]]+)\]", target_body)
                            if m_ind_arr:
                                content_ids = [
                                    int(cid)
                                    for cid in re.findall(
                                        rb"(\d+)\s+\d+\s+R\b", m_ind_arr.group(1)
                                    )
                                ]
                            else:
                                content_ids = [target_oid]
                        else:
                            content_ids = [target_oid]
                page_chunks: list[str] = []
                for cid in content_ids:
                    streams_seen += 1
                    if streams_seen > max_streams:
                        raise VaultSecurityError(
                            f"PDF stream count ({streams_seen}) exceeds maximum allowed limit of {max_streams}."
                        )
                    cbody = objs.get(cid)
                    if not cbody:
                        continue
                    payload = _extract_stream_payload(cbody)
                    if payload is None:
                        continue
                    decomp, remaining_budget, _ = _decompress_pdf_stream_bounded(
                        payload, remaining_budget, max_decomp_bytes
                    )
                    join_overhead = 1 if page_chunks else 0
                    remaining_chars = (
                        max_decomp_bytes - total_extracted_chars - join_overhead
                    )
                    chunk_text, was_bin = _tokenize_pdf_content_stream(
                        decomp, font_cmaps, max_chars=remaining_chars
                    )
                    if was_bin:
                        saw_any_binary_cid = True
                    if chunk_text:
                        total_extracted_chars += len(chunk_text) + join_overhead
                        if total_extracted_chars > max_decomp_bytes:
                            raise VaultSecurityError(
                                f"PDF extracted text exceeds cumulative {max_decomp_bytes} character cap."
                            )
                        page_chunks.append(chunk_text)
                page_text = "\n".join(page_chunks).strip()
                if page_text:
                    sections.append(
                        {
                            "title": f"Page {page_num}",
                            "page": page_num,
                            "text": page_text,
                        }
                    )
                    parts.append(f"=== Page {page_num} ===\n{page_text}")
            if parts:
                return (
                    "\n\n".join(parts).strip(),
                    sections,
                    max(page_marker_count, len(page_objs)),
                )

    # 3. Pure-Python stream-order fallback preserving cumulative decompression & stream bounds
    sections = []
    parts = []
    streams = re.findall(rb"(?<!end)stream\r?\n([\s\S]*?)\r?\n?endstream", raw_bytes)
    if streams_seen + len(streams) > max_streams:
        raise VaultSecurityError(
            f"PDF stream count ({streams_seen + len(streams)}) exceeds maximum allowed limit of {max_streams}."
        )

    for s in streams:
        streams_seen += 1
        decomp, remaining_budget, _ = _decompress_pdf_stream_bounded(
            s, remaining_budget, max_decomp_bytes
        )
        remaining_chars = max_decomp_bytes - total_extracted_chars
        page_text, was_bin = _tokenize_pdf_content_stream(
            decomp, {}, max_chars=remaining_chars
        )
        if was_bin:
            saw_any_binary_cid = True
        if page_text:
            total_extracted_chars += len(page_text)
            if total_extracted_chars > max_decomp_bytes:
                raise VaultSecurityError(
                    f"PDF extracted text exceeds cumulative {max_decomp_bytes} character cap."
                )
            page_num = len(sections) + 1
            sections.append(
                {"title": f"Page {page_num}", "page": page_num, "text": page_text}
            )
            parts.append(f"=== Page {page_num} ===\n{page_text}")

    if parts:
        page_count = max(page_marker_count, len(sections))
        return "\n\n".join(parts).strip(), sections, page_count

    # Do not dump raw binary PDF internals or octal CID glyphs as fake text into RAG
    if saw_any_binary_cid:
        return "", [], max(1, page_marker_count)

    # Fallback: printable ASCII runs from uncompressed PDF objects
    runs = re.findall(rb"[\x20-\x7E\r\n]{5,}", raw_bytes)
    fallback_text = "\n".join(
        r.decode("latin-1", errors="ignore")
        for r in runs
        if not r.startswith(rb"%PDF") and not r.startswith(rb"/")
    ).strip()
    if len(fallback_text) > max_decomp_bytes:
        raise VaultSecurityError(
            f"PDF extracted text exceeds cumulative {max_decomp_bytes} character cap."
        )
    if fallback_text:
        sections.append({"title": "Page 1", "page": 1, "text": fallback_text})
    return fallback_text, sections, max(1, page_marker_count)


def _parse_docx_structured(
    raw_bytes: bytes, max_decomp_bytes: int = MAX_ARCHIVE_ENTRY_DECOMP_BYTES
) -> tuple[str, list[dict[str, Any]]]:
    """Parse .docx XML paragraphs with streaming zip-bomb decompression cap."""
    from research.safe_xml import safe_fromstring

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        if "word/document.xml" not in z.namelist():
            return "", []
        xml_content = _read_zip_member_bounded(z, "word/document.xml", max_decomp_bytes)
        tree = safe_fromstring(xml_content, max_bytes=max_decomp_bytes)
        paragraphs: list[str] = []
        for elem in tree.iter():
            if elem.tag.endswith("p"):
                p_text = "".join(
                    node.text
                    for node in elem.iter()
                    if node.tag.endswith("t") and node.text
                )
                if p_text.strip():
                    paragraphs.append(p_text.strip())
        full_text = "\n\n".join(paragraphs).strip()
        sections = [{"title": "Document", "text": full_text}] if full_text else []
        return full_text, sections


def parse_document_full(
    filename: str,
    raw_bytes: bytes,
    max_decomp_bytes: int = MAX_ARCHIVE_ENTRY_DECOMP_BYTES,
    max_sheets: int | None = None,
) -> dict[str, Any]:
    """Parse uploaded document completely into structured sections without silent 40k/3-sheet truncation."""
    safe_name = sanitize_display_filename(filename)
    ext = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else "txt"
    text = ""
    sections: list[dict[str, Any]] = []
    page_count = 0
    sheet_count = 0
    total_sheets: int | None = None
    parsed_sheets: int | None = None

    if ext in (
        "txt",
        "md",
        "markdown",
        "csv",
        "tsv",
        "json",
        "py",
        "js",
        "ts",
        "tsx",
        "jsx",
        "html",
        "css",
        "xml",
        "yaml",
        "yml",
        "log",
        "rs",
        "go",
        "java",
        "c",
        "cpp",
        "h",
        "hpp",
        "sh",
        "bat",
        "ps1",
        "sql",
        "toml",
        "ini",
        "cfg",
    ):
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = raw_bytes.decode("latin-1", errors="replace")
        sections = _split_markdown_or_text_sections(text, safe_name)
    elif ext in ("docx", "doc"):
        try:
            text, sections = _parse_docx_structured(
                raw_bytes, max_decomp_bytes=max_decomp_bytes
            )
        except Exception:
            runs = re.findall(rb"[\x20-\x7E\r\n]{4,}", raw_bytes)
            text = "\n".join(
                r.decode("latin-1", errors="ignore")
                for r in runs
                if not r.startswith(rb"PK")
            )
            if text.strip():
                sections = [{"title": safe_name, "text": text.strip()}]
    elif ext in ("xlsx", "xls"):
        try:
            text, sections, sheet_count, parsed_sheets = _parse_xlsx_structured(
                raw_bytes,
                max_decomp_bytes=max_decomp_bytes,
                max_sheets=max_sheets,
            )
            total_sheets = sheet_count
        except Exception:
            runs = re.findall(rb"[\x20-\x7E\r\n]{4,}", raw_bytes)
            text = "\n".join(
                r.decode("latin-1", errors="ignore")
                for r in runs
                if not r.startswith(rb"PK")
            )
            if text.strip():
                sections = [{"title": safe_name, "text": text.strip()}]
    elif ext == "pdf":
        text, sections, page_count = _parse_pdf_structured(
            raw_bytes,
            max_decomp_bytes=max_decomp_bytes,
            max_streams=MAX_PDF_STREAM_COUNT,
        )
    else:
        try:
            text = raw_bytes.decode("utf-8")
        except Exception:
            runs = re.findall(rb"[\x20-\x7E\r\n]{4,}", raw_bytes)
            text = "\n".join(r.decode("latin-1", errors="ignore") for r in runs)
        if text.strip():
            sections = [{"title": safe_name, "text": text.strip()}]

    clean_text = text.strip()
    return {
        "filename": safe_name,
        "ext": ext,
        "text": clean_text,
        "sections": sections,
        "page_count": page_count,
        "sheet_count": sheet_count,
        "total_sheets": total_sheets,
        "parsed_sheets": parsed_sheets,
        "char_count": len(clean_text),
        "token_estimate": estimate_tokens(clean_text, is_image=False),
    }


def _split_markdown_or_text_sections(
    text: str, default_title: str
) -> list[dict[str, Any]]:
    """Split text/markdown by headings when present, otherwise return a single section."""
    clean = text.strip()
    if not clean:
        return []
    heading_re = re.compile(
        r"(?m)^(#{1,4}\s+.+|===.+===\s*|(?:Appendix|Section|Chapter)\s+[A-Z0-9][^\n]{0,80})$"
    )
    matches = list(heading_re.finditer(clean))
    if len(matches) < 2:
        return [{"title": default_title, "text": clean}]
    sections: list[dict[str, Any]] = []
    if matches[0].start() > 0:
        preamble = clean[: matches[0].start()].strip()
        if preamble:
            sections.append({"title": "Introduction", "text": preamble})
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(clean)
        title = m.group(1).strip("#= ").strip()[:100] or f"Section {i + 1}"
        body = clean[start:end].strip()
        if body:
            sections.append({"title": title, "text": body})
    return sections or [{"title": default_title, "text": clean}]


def build_document_chunks(
    sections: list[dict[str, Any]],
    fallback_text: str = "",
    chunk_chars: int = 1400,
    overlap_chars: int = 180,
) -> list[dict[str, Any]]:
    """Split structured document sections into overlapping chunks suitable for local BM25 retrieval."""
    chunks: list[dict[str, Any]] = []
    effective_sections = (
        sections
        if sections
        else (
            [{"title": "Document", "text": fallback_text}]
            if fallback_text.strip()
            else []
        )
    )

    for sec_idx, sec in enumerate(effective_sections):
        title = str(sec.get("title") or f"Section {sec_idx + 1}").strip()
        sec_text = str(sec.get("text") or "").strip()
        if not sec_text:
            continue
        if len(sec_text) <= chunk_chars:
            chunks.append(
                {
                    "chunk_id": len(chunks),
                    "section": title,
                    "text": sec_text,
                    "tokens": estimate_tokens(sec_text),
                }
            )
            continue

        start = 0
        text_len = len(sec_text)
        while start < text_len:
            end = min(text_len, start + chunk_chars)
            if end < text_len:
                # Prefer breaking at a newline or sentence boundary
                nl = sec_text.rfind("\n", start + chunk_chars // 2, end)
                if nl > start:
                    end = nl
                else:
                    sp = sec_text.rfind(" ", start + chunk_chars // 2, end)
                    if sp > start:
                        end = sp
            piece = sec_text[start:end].strip()
            if piece:
                chunks.append(
                    {
                        "chunk_id": len(chunks),
                        "section": title,
                        "text": piece,
                        "tokens": estimate_tokens(piece),
                    }
                )
            if end >= text_len:
                break
            start = max(start + 1, end - overlap_chars)

    return chunks


_SPECIAL_PHRASE_RE = re.compile(
    r"\b(?:sheet|page|appendix|section|chapter|table)\s+[a-z0-9]+\b"
)

DEFAULT_BM25_CACHE_MAX_ENTRIES = 32
DEFAULT_BM25_CACHE_MAX_BYTES = 64 * 1024 * 1024  # 64 MiB approximate budget


@dataclass(frozen=True, slots=True)
class _PrecomputedBM25Index:
    """Immutable precomputed BM25 index and inverted term postings for an attachment."""

    chunks: tuple[dict[str, Any], ...]
    n_docs: int
    avgdl: float
    doc_lengths: tuple[int, ...]
    doc_norm: tuple[float, ...]
    df: dict[str, int]
    postings: dict[str, tuple[tuple[int, int], ...]]
    sec_lower: tuple[str, ...]
    chunk_tokens: tuple[int, ...]
    approx_bytes: int


@dataclass(frozen=True, slots=True)
class _CachedBM25Entry:
    """Bounded LRU cache entry binding a precomputed index to chunks.json stat signature."""

    index: _PrecomputedBM25Index
    file_sig: tuple[int, int]  # (st_mtime_ns, st_size)
    approx_bytes: int


def _tokenize_for_bm25(text: str) -> list[str]:
    return [
        w.lower()
        for w in _TOKEN_WORD_RE.findall(text or "")
        if len(w) >= 2 and w.lower() not in _STOPWORDS
    ]


def _build_bm25_index(chunks: list[dict[str, Any]]) -> _PrecomputedBM25Index:
    """Precompute BM25 corpus statistics, inverted term postings, and lowercased section titles."""
    chunks_tuple = tuple(chunks)
    n_docs = len(chunks_tuple)
    doc_lengths_list: list[int] = []
    sec_lower_list: list[str] = []
    chunk_tokens_list: list[int] = []
    df: dict[str, int] = {}
    postings_lists: dict[str, list[tuple[int, int]]] = {}
    total_len = 0
    approx_bytes = 256

    for idx, ch in enumerate(chunks_tuple):
        sec_str = str(ch.get("section") or "")
        text_str = str(ch.get("text") or "")
        sec_low = sec_str.lower()
        sec_lower_list.append(sec_low)
        chunk_tokens_list.append(int(ch.get("tokens") or estimate_tokens(text_str)))

        combined = f"{sec_str} {text_str}"
        toks = _tokenize_for_bm25(combined)
        total_len += len(toks)
        doc_lengths_list.append(max(1, len(toks)))

        tf_map: dict[str, int] = {}
        for t in toks:
            tf_map[t] = tf_map.get(t, 0) + 1
        for t, tf in tf_map.items():
            df[t] = df.get(t, 0) + 1
            plist = postings_lists.get(t)
            if plist is None:
                postings_lists[t] = [(idx, tf)]
            else:
                plist.append((idx, tf))

        # Approximate in-memory footprint: chunk strings, lowercased section, dict overhead
        approx_bytes += (len(text_str) + len(sec_str) * 2) * 2 + 256

    avgdl = max(1.0, total_len / max(1, n_docs))
    k1 = 1.5
    b = 0.75
    doc_norm = tuple(k1 * (1.0 - b + b * (dl / avgdl)) for dl in doc_lengths_list)
    postings: dict[str, tuple[tuple[int, int], ...]] = {}
    for term, plist in postings_lists.items():
        postings[term] = tuple(plist)
        approx_bytes += len(term) + 64 + len(plist) * 32

    return _PrecomputedBM25Index(
        chunks=chunks_tuple,
        n_docs=n_docs,
        avgdl=avgdl,
        doc_lengths=tuple(doc_lengths_list),
        doc_norm=doc_norm,
        df=df,
        postings=postings,
        sec_lower=tuple(sec_lower_list),
        chunk_tokens=tuple(chunk_tokens_list),
        approx_bytes=approx_bytes,
    )


def _score_and_select_from_index(
    index: _PrecomputedBM25Index,
    query: str,
    token_budget: int = 4000,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """Score and select top-k chunks directly against a precomputed BM25 inverted index."""
    if not index.chunks:
        return []

    query_terms = _tokenize_for_bm25(query)
    raw_query_lower = (query or "").lower()
    special_phrases = _SPECIAL_PHRASE_RE.findall(raw_query_lower)

    if not query_terms and not special_phrases:
        indices = sorted(
            set(
                [0, index.n_docs // 2, index.n_docs - 1]
                + list(range(min(top_k, index.n_docs)))
            )
        )
        selected: list[dict[str, Any]] = []
        used_tokens = 0
        for idx in indices:
            ch_toks = index.chunk_tokens[idx]
            if selected and used_tokens + ch_toks > token_budget:
                continue
            selected.append(dict(index.chunks[idx]))
            used_tokens += ch_toks
            if len(selected) >= top_k:
                break
        return selected

    n_docs = index.n_docs
    doc_norm = index.doc_norm
    df = index.df
    postings = index.postings
    k1_plus_1 = 2.5

    scores = [0.0] * n_docs
    for qt in query_terms:
        term_postings = postings.get(qt)
        if not term_postings:
            continue
        doc_freq = df[qt]
        idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
        for idx, tf in term_postings:
            scores[idx] += idf * ((tf * k1_plus_1) / (tf + doc_norm[idx]))

    sec_lower_tuple = index.sec_lower
    if special_phrases:
        chunks = index.chunks
        for idx in range(n_docs):
            sec_lower = sec_lower_tuple[idx]
            text_lower: str | None = None
            for phrase in special_phrases:
                if phrase in sec_lower:
                    scores[idx] += 12.0
                else:
                    if text_lower is None:
                        text_lower = str(chunks[idx].get("text") or "").lower()
                    if phrase in text_lower:
                        scores[idx] += 6.0

    # Section title term overlap boost
    for qt in query_terms:
        for idx, sec_lower in enumerate(sec_lower_tuple):
            if qt in sec_lower:
                scores[idx] += 2.5

    positive_scored = [(sc, idx) for idx, sc in enumerate(scores) if sc > 0.0]
    positive_scored.sort(key=lambda item: (-item[0], item[1]))

    chosen: list[tuple[int, dict[str, Any]]] = []
    used_tokens = 0
    chunks = index.chunks
    chunk_tokens = index.chunk_tokens
    for _sc, idx in positive_scored:
        if len(chosen) >= top_k:
            break
        ch_toks = chunk_tokens[idx]
        if chosen and used_tokens + ch_toks > token_budget:
            continue
        chosen.append((idx, chunks[idx]))
        used_tokens += ch_toks

    if not chosen:
        chosen.append((0, chunks[0]))

    # Preserve document reading order among selected top-k chunks
    chosen.sort(key=lambda item: item[0])
    return [dict(ch) for _, ch in chosen]


def score_and_select_chunks(
    chunks: list[dict[str, Any]],
    query: str,
    token_budget: int = 4000,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """Local-first BM25 + section-title boost retriever with zero external dependencies."""
    if not chunks:
        return []

    query_terms = _tokenize_for_bm25(query)
    # Also keep numeric tokens (e.g. "sheet 9", "appendix b") including single-char alnum after keywords
    raw_query_lower = (query or "").lower()
    special_phrases = re.findall(
        r"\b(?:sheet|page|appendix|section|chapter|table)\s+[a-z0-9]+\b",
        raw_query_lower,
    )

    if not query_terms and not special_phrases:
        # Generic query (e.g. "summarize"): select evenly spaced representative chunks
        indices = sorted(
            set(
                [0, len(chunks) // 2, len(chunks) - 1]
                + list(range(min(top_k, len(chunks))))
            )
        )
        selected: list[dict[str, Any]] = []
        used_tokens = 0
        for idx in indices:
            ch = chunks[idx]
            ch_toks = int(ch.get("tokens") or estimate_tokens(ch.get("text", "")))
            if selected and used_tokens + ch_toks > token_budget:
                continue
            selected.append(ch)
            used_tokens += ch_toks
            if len(selected) >= top_k:
                break
        return selected

    n_docs = len(chunks)
    doc_tokens: list[list[str]] = []
    df: dict[str, int] = {}
    total_len = 0

    for ch in chunks:
        combined = f"{ch.get('section', '')} {ch.get('text', '')}"
        toks = _tokenize_for_bm25(combined)
        doc_tokens.append(toks)
        total_len += len(toks)
        for t in set(toks):
            df[t] = df.get(t, 0) + 1

    avgdl = max(1.0, total_len / max(1, n_docs))
    k1 = 1.5
    b = 0.75

    scored: list[tuple[float, int]] = []
    for idx, ch in enumerate(chunks):
        toks = doc_tokens[idx]
        dl = max(1, len(toks))
        tf_map: dict[str, int] = {}
        for t in toks:
            tf_map[t] = tf_map.get(t, 0) + 1

        score = 0.0
        for qt in query_terms:
            tf = tf_map.get(qt, 0)
            if tf <= 0:
                continue
            doc_freq = df.get(qt, 0)
            idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
            score += idf * (
                (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * (dl / avgdl)))
            )

        sec_lower = str(ch.get("section") or "").lower()
        text_lower = str(ch.get("text") or "").lower()
        for phrase in special_phrases:
            if phrase in sec_lower:
                score += 12.0
            elif phrase in text_lower:
                score += 6.0

        # Section title term overlap boost
        for qt in query_terms:
            if qt in sec_lower:
                score += 2.5

        scored.append((score, idx))

    scored.sort(key=lambda item: (-item[0], item[1]))

    chosen: list[tuple[int, dict[str, Any]]] = []
    used_tokens = 0
    for sc, idx in scored:
        if len(chosen) >= top_k:
            break
        if sc <= 0.0 and chosen:
            break
        ch = chunks[idx]
        ch_toks = int(ch.get("tokens") or estimate_tokens(ch.get("text", "")))
        if chosen and used_tokens + ch_toks > token_budget:
            continue
        chosen.append((idx, ch))
        used_tokens += ch_toks

    if not chosen:
        chosen.append((0, chunks[0]))

    # Preserve document reading order among selected top-k chunks
    chosen.sort(key=lambda item: item[0])
    return [ch for _, ch in chosen]


def _generate_image_thumbnail(raw_bytes: bytes, ext: str) -> tuple[bytes, str]:
    """Generate a compact PNG thumbnail (max 160x120) for UI preview; fallback safely if Pillow unavailable."""
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.thumbnail((160, 120))
            out_img = (
                img.convert("RGBA" if "A" in img.mode else "RGB")
                if img.mode not in ("RGB", "RGBA")
                else img
            )
            out = io.BytesIO()
            out_img.save(out, format="PNG", optimize=True)
            return out.getvalue(), "image/png"
    except Exception:
        return raw_bytes, EXT_TO_MIME.get(ext, "image/png")


DEFAULT_EPHEMERAL_ATTACHMENT_TTL_SECONDS = 7200.0


def _is_ephemeral_policy_active(session_id: str | None = None) -> bool:
    ep = _get_ephemeral_policy()
    if ep is None:
        return False
    return bool(ep.is_ephemeral_active(session_id))


def _register_ephemeral_policy_session(session_id: str) -> None:
    ep = _get_ephemeral_policy()
    if ep is not None and session_id:
        ep.register_ephemeral_session(session_id)


class AttachmentVault:
    """Manages persistent local attachment storage under ``~/.pai/attachments/<session_id>/<attachment_id>``
    and memory-only attachment storage for ephemeral sessions.
    """

    def __init__(
        self,
        root_dir: Path | None = None,
        max_file_bytes: int = MAX_ATTACHMENT_FILE_BYTES,
        max_session_bytes: int = MAX_SESSION_VAULT_BYTES,
        ephemeral_ttl_seconds: float | None = None,
        max_bm25_cache_entries: int = DEFAULT_BM25_CACHE_MAX_ENTRIES,
        max_bm25_cache_bytes: int = DEFAULT_BM25_CACHE_MAX_BYTES,
    ) -> None:
        if root_dir is not None:
            self.root_dir = Path(root_dir)
        else:
            env_dir = os.environ.get("PAI_ATTACHMENTS_DIR", "").strip()
            self.root_dir = (
                Path(env_dir) if env_dir else (Path.home() / ".pai" / "attachments")
            )
        self.max_file_bytes = int(max_file_bytes)
        self.max_session_bytes = int(max_session_bytes)
        self._mem_lock = threading.RLock()
        self._mem_sessions: dict[str, dict[str, dict[str, Any]]] = {}
        self._mem_session_timestamps: dict[str, float] = {}
        self._bm25_cache_lock = threading.RLock()
        self._bm25_cache: OrderedDict[tuple[str, str], _CachedBM25Entry] = OrderedDict()
        self._bm25_cache_bytes: int = 0
        self._max_bm25_cache_entries: int = max(0, int(max_bm25_cache_entries))
        self._max_bm25_cache_bytes: int = max(0, int(max_bm25_cache_bytes))
        ep = _get_ephemeral_policy()
        self._ephemeral_ttl_seconds: float = (
            float(ephemeral_ttl_seconds)
            if ephemeral_ttl_seconds is not None and ephemeral_ttl_seconds > 0
            else (
                ep.get_ephemeral_registry().ttl_seconds
                if ep is not None
                else DEFAULT_EPHEMERAL_ATTACHMENT_TTL_SECONDS
            )
        )
        if ep is not None:
            ep.register_expire_callback(self.clear_ephemeral_session, weak=True)

    def _get_cached_bm25_index(
        self, key: tuple[str, str], file_sig: tuple[int, int]
    ) -> _PrecomputedBM25Index | None:
        with self._bm25_cache_lock:
            entry = self._bm25_cache.get(key)
            if entry is None:
                return None
            if entry.file_sig != file_sig:
                self._bm25_cache.pop(key, None)
                self._bm25_cache_bytes = max(
                    0, self._bm25_cache_bytes - entry.approx_bytes
                )
                return None
            self._bm25_cache.move_to_end(key)
            return entry.index

    def _put_cached_bm25_index(
        self,
        key: tuple[str, str],
        index: _PrecomputedBM25Index,
        file_sig: tuple[int, int],
    ) -> None:
        with self._bm25_cache_lock:
            old = self._bm25_cache.pop(key, None)
            if old is not None:
                self._bm25_cache_bytes = max(
                    0, self._bm25_cache_bytes - old.approx_bytes
                )
            if (
                self._max_bm25_cache_entries <= 0
                or self._max_bm25_cache_bytes <= 0
                or index.approx_bytes > self._max_bm25_cache_bytes
            ):
                return
            entry = _CachedBM25Entry(
                index=index, file_sig=file_sig, approx_bytes=index.approx_bytes
            )
            self._bm25_cache[key] = entry
            self._bm25_cache_bytes += entry.approx_bytes
            while (
                len(self._bm25_cache) > self._max_bm25_cache_entries
                or self._bm25_cache_bytes > self._max_bm25_cache_bytes
            ):
                _, evicted = self._bm25_cache.popitem(last=False)
                self._bm25_cache_bytes = max(
                    0, self._bm25_cache_bytes - evicted.approx_bytes
                )

    def _invalidate_bm25_cache_entry(self, clean_sid: str, clean_aid: str) -> None:
        with self._bm25_cache_lock:
            evicted = self._bm25_cache.pop((clean_sid, clean_aid), None)
            if evicted is not None:
                self._bm25_cache_bytes = max(
                    0, self._bm25_cache_bytes - evicted.approx_bytes
                )

    def _invalidate_bm25_cache_session(self, clean_sid: str) -> None:
        with self._bm25_cache_lock:
            for key in [k for k in self._bm25_cache if k[0] == clean_sid]:
                evicted = self._bm25_cache.pop(key, None)
                if evicted is not None:
                    self._bm25_cache_bytes = max(
                        0, self._bm25_cache_bytes - evicted.approx_bytes
                    )

    def _invalidate_bm25_cache_all(
        self, keep_session_ids: set[str] | None = None
    ) -> None:
        with self._bm25_cache_lock:
            if not keep_session_ids:
                self._bm25_cache.clear()
                self._bm25_cache_bytes = 0
                return
            for key in [k for k in self._bm25_cache if k[0] not in keep_session_ids]:
                evicted = self._bm25_cache.pop(key, None)
                if evicted is not None:
                    self._bm25_cache_bytes = max(
                        0, self._bm25_cache_bytes - evicted.approx_bytes
                    )

    def purge_expired_ephemeral_sessions(self, now: float | None = None) -> list[str]:
        """Drop memory-only ephemeral session attachments whose TTL has elapsed."""
        ts_now = time.monotonic() if now is None else float(now)
        expired: list[str] = []
        with self._mem_lock:
            ttl = self._ephemeral_ttl_seconds
            for sid, last_seen in list(self._mem_session_timestamps.items()):
                if (ts_now - last_seen) > ttl:
                    self._mem_session_timestamps.pop(sid, None)
                    self._mem_sessions.pop(sid, None)
                    expired.append(sid)
        for sid in expired:
            self._invalidate_bm25_cache_session(sid)
        return expired

    def clear_ephemeral_session(self, session_id: str) -> int:
        """Remove all memory-only ephemeral attachments for ``session_id``."""
        try:
            clean_sid = sanitize_session_id(session_id)
        except VaultSecurityError:
            return 0
        with self._mem_lock:
            removed_map = self._mem_sessions.pop(clean_sid, None)
            self._mem_session_timestamps.pop(clean_sid, None)
        self._invalidate_bm25_cache_session(clean_sid)
        return len(removed_map) if removed_map else 0

    def has_ephemeral_attachments(self, session_id: str) -> bool:
        """Return True if ``session_id`` currently holds memory-only attachments."""
        try:
            clean_sid = sanitize_session_id(session_id)
        except VaultSecurityError:
            return False
        self.purge_expired_ephemeral_sessions()
        with self._mem_lock:
            return bool(self._mem_sessions.get(clean_sid))

    def _get_mem_entry(
        self, session_id: str, attachment_id: str
    ) -> dict[str, Any] | None:
        clean_sid = sanitize_session_id(session_id)
        clean_aid = validate_attachment_id(attachment_id)
        self.purge_expired_ephemeral_sessions()
        with self._mem_lock:
            ses_map = self._mem_sessions.get(clean_sid)
            if not ses_map:
                return None
            entry = ses_map.get(clean_aid)
            if entry is not None:
                self._mem_session_timestamps[clean_sid] = time.monotonic()
            return entry

    def promote_ephemeral_attachments(self, session_id: str) -> int:
        """Persist all active memory-only attachments for ``session_id`` to disk and clear RAM."""
        clean_sid = sanitize_session_id(session_id)
        self.purge_expired_ephemeral_sessions()
        with self._mem_lock:
            ses_map = self._mem_sessions.get(clean_sid)
            if not ses_map:
                return 0
            entries_snapshot = list(ses_map.items())

        promoted = 0
        written_dirs: list[Path] = []
        try:
            for att_id, entry in entries_snapshot:
                att_dir = self._safe_attachment_dir(clean_sid, att_id, create=True)
                written_dirs.append(att_dir)
                meta = dict(entry["meta"])
                orig_filename = str(
                    meta.get("original_file") or f"original.{meta.get('ext', 'bin')}"
                )
                (att_dir / orig_filename).write_bytes(entry["raw_bytes"])
                if meta.get("type") == "image":
                    thumb_filename = str(meta.get("thumb_file") or "")
                    thumb_bytes = entry.get("thumb_bytes")
                    if thumb_filename and isinstance(thumb_bytes, (bytes, bytearray)):
                        (att_dir / thumb_filename).write_bytes(bytes(thumb_bytes))
                else:
                    full_text = str(entry.get("parsed_text") or "")
                    (att_dir / "parsed.txt").write_text(full_text, encoding="utf-8")
                    chunks = entry.get("chunks") or []
                    sections_count = int(entry.get("sections_count") or 0)
                    (att_dir / "chunks.json").write_text(
                        json.dumps(
                            {"sections_count": sections_count, "chunks": chunks},
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                meta["ephemeral"] = False
                meta["storage"] = "disk"
                meta["vault_saved"] = True
                (att_dir / "meta.json").write_text(
                    json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                promoted += 1
        except Exception:
            for d in written_dirs:
                if not _is_symlink_or_reparse(d):
                    shutil.rmtree(d, ignore_errors=True)
            raise

        with self._mem_lock:
            self._mem_sessions.pop(clean_sid, None)
            self._mem_session_timestamps.pop(clean_sid, None)
        self._invalidate_bm25_cache_session(clean_sid)
        return promoted

    def _ensure_root(self) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        return self.root_dir.resolve()

    def _safe_session_dir(self, session_id: str, create: bool = False) -> Path:
        clean_sid = sanitize_session_id(session_id)
        root_resolved = self._ensure_root()
        raw_target = root_resolved / clean_sid
        if _is_symlink_or_reparse(raw_target):
            raise VaultSecurityError(
                "Symlinked or reparse-point session directory rejected."
            )
        target = raw_target.resolve()
        if not target.is_relative_to(root_resolved) or target == root_resolved:
            raise VaultSecurityError("Session path escaped attachment vault root.")
        if os.path.normcase(str(target)) != os.path.normcase(str(raw_target)):
            raise VaultSecurityError(
                "Session path resolved outside expected session identity."
            )
        if create:
            target.mkdir(parents=True, exist_ok=True)
            if _is_symlink_or_reparse(raw_target):
                raise VaultSecurityError(
                    "Symlinked or reparse-point session directory rejected."
                )
        return target

    def _safe_attachment_dir(
        self, session_id: str, attachment_id: str, create: bool = False
    ) -> Path:
        clean_aid = validate_attachment_id(attachment_id)
        ses_dir = self._safe_session_dir(session_id, create=create)
        raw_target = ses_dir / clean_aid
        if _is_symlink_or_reparse(raw_target):
            raise VaultSecurityError(
                "Symlinked or reparse-point attachment directory rejected."
            )
        target = raw_target.resolve()
        if not target.is_relative_to(ses_dir) or target == ses_dir:
            raise VaultSecurityError("Attachment path escaped session vault directory.")
        if os.path.normcase(str(target)) != os.path.normcase(str(raw_target)):
            raise VaultSecurityError(
                "Attachment path resolved outside expected attachment identity."
            )
        if create:
            target.mkdir(parents=True, exist_ok=True)
            if _is_symlink_or_reparse(raw_target):
                raise VaultSecurityError(
                    "Symlinked or reparse-point attachment directory rejected."
                )
        return target

    def _safe_attachment_file(self, att_dir: Path, filename: str) -> Path | None:
        if (
            not filename
            or "/" in filename
            or "\\" in filename
            or ".." in filename
            or "\x00" in filename
        ):
            return None
        raw_path = att_dir / filename
        if _is_symlink_or_reparse(raw_path):
            return None
        resolved = raw_path.resolve()
        if not resolved.is_relative_to(att_dir):
            return None
        if os.path.normcase(str(resolved)) != os.path.normcase(str(raw_path)):
            return None
        if not resolved.is_file():
            return None
        return resolved

    def get_session_usage_bytes(self, session_id: str) -> int:
        clean_sid = sanitize_session_id(session_id)
        self.purge_expired_ephemeral_sessions()
        total = 0
        with self._mem_lock:
            ses_map = self._mem_sessions.get(clean_sid)
            if ses_map:
                total += sum(int(e.get("byte_size") or 0) for e in ses_map.values())
        if not self.root_dir.exists():
            return total
        ses_dir = self._safe_session_dir(clean_sid, create=False)
        if not ses_dir.is_dir():
            return total
        for dirpath, dirnames, filenames in os.walk(ses_dir, followlinks=False):
            cur = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not _is_symlink_or_reparse(cur / d)]
            for fname in filenames:
                p = cur / fname
                if _is_symlink_or_reparse(p):
                    continue
                try:
                    st = os.lstat(p)
                    if stat.S_ISREG(st.st_mode):
                        total += st.st_size
                except OSError:
                    pass
        return total

    def save_attachment(
        self,
        session_id: str,
        filename: str,
        raw_bytes: bytes,
        *,
        declared_mime: str | None = None,
        context_window: int = 16384,
        source: str = "picker",
        ephemeral: bool = False,
    ) -> dict[str, Any]:
        """Validate, parse/thumbnail, and store an uploaded attachment (disk or memory-only if ephemeral)."""
        if not isinstance(raw_bytes, (bytes, bytearray)):
            raise VaultSecurityError("Attachment payload must be bytes.")
        raw_bytes = bytes(raw_bytes)
        if len(raw_bytes) == 0:
            raise VaultSecurityError("Empty attachment rejected.")
        if len(raw_bytes) > self.max_file_bytes:
            raise VaultSecurityError(
                f"File exceeds maximum allowed size of {self.max_file_bytes // (1024 * 1024)} MB."
            )

        clean_sid = sanitize_session_id(session_id)
        use_memory = (
            bool(ephemeral)
            or _is_ephemeral_policy_active(session_id)
            or _is_ephemeral_policy_active(clean_sid)
        )
        if use_memory:
            _register_ephemeral_policy_session(session_id)
            if clean_sid != session_id:
                _register_ephemeral_policy_session(clean_sid)

        current_usage = self.get_session_usage_bytes(clean_sid)
        if current_usage + len(raw_bytes) > self.max_session_bytes:
            raise VaultSecurityError(
                f"Session attachment vault quota ({self.max_session_bytes // (1024 * 1024)} MB) exceeded. "
                "Remove unused attachments or clear old sessions."
            )

        safe_name = sanitize_display_filename(filename)
        ext, verified_mime = verify_mime_and_magic(
            safe_name, raw_bytes, declared_mime=declared_mime
        )
        attachment_id = uuid.uuid4().hex
        is_image = ext in IMAGE_EXTENSIONS
        orig_filename = f"original.{ext}"
        eff_ctx = max(2048, int(context_window or 16384))
        thumb_mime = ""
        thumb_filename = ""
        thumb_bytes_mem: bytes | None = None
        full_text_mem = ""
        chunks_mem: list[dict[str, Any]] = []
        sections_count_mem = 0
        page_count = 0
        sheet_count = 0
        char_count = 0
        chunk_count = 0
        preview_text = ""
        token_est = 0
        exceeds_window = False
        recommended_fit_mode = "inline"

        if use_memory:
            if is_image:
                thumb_bytes_mem, thumb_mime = _generate_image_thumbnail(raw_bytes, ext)
                thumb_ext = "png" if thumb_mime == "image/png" else ext
                thumb_filename = f"thumb.{thumb_ext}"
                token_est = estimate_tokens("", is_image=True, byte_size=len(raw_bytes))
                char_count = len(raw_bytes)
                preview_text = f"[Attached Image: {safe_name} - {round(len(raw_bytes) / 1024, 1)} KB]"
                recommended_fit_mode = "inline"
                exceeds_window = False
                mem_byte_size = len(raw_bytes) + len(thumb_bytes_mem)
            else:
                parsed = parse_document_full(safe_name, raw_bytes)
                full_text_mem = parsed["text"]
                sections = parsed["sections"]
                sections_count_mem = len(sections)
                page_count = int(parsed.get("page_count") or 0)
                sheet_count = int(parsed.get("sheet_count") or 0)
                char_count = int(parsed.get("char_count") or len(full_text_mem))
                token_est = int(
                    parsed.get("token_estimate") or estimate_tokens(full_text_mem)
                )
                preview_text = full_text_mem[:240] + (
                    "..." if len(full_text_mem) > 240 else ""
                )
                chunks_mem = build_document_chunks(
                    sections, fallback_text=full_text_mem
                )
                chunk_count = len(chunks_mem)
                chunk_threshold = max(2048, int(eff_ctx * 0.5))
                exceeds_window = token_est > eff_ctx
                if token_est > chunk_threshold or exceeds_window or sheet_count >= 10:
                    recommended_fit_mode = "auto_chunk"
                else:
                    recommended_fit_mode = "inline"
                mem_byte_size = len(raw_bytes) + len(full_text_mem.encode("utf-8"))

            meta: dict[str, Any] = {
                "attachment_id": attachment_id,
                "session_id": clean_sid,
                "filename": safe_name,
                "type": "image" if is_image else ext,
                "ext": ext,
                "mime_type": verified_mime,
                "size": len(raw_bytes),
                "char_count": char_count,
                "token_estimate": token_est,
                "page_count": page_count,
                "sheet_count": sheet_count,
                "chunk_count": chunk_count,
                "fit_mode": recommended_fit_mode,
                "recommended_fit_mode": recommended_fit_mode,
                "exceeds_window": exceeds_window,
                "context_window": eff_ctx,
                "source": str(source or "picker"),
                "original_file": orig_filename,
                "thumb_file": thumb_filename,
                "thumb_mime": thumb_mime,
                "preview": preview_text,
                "created_at": time.time(),
                "thumbnail_url": f"/api/chat/attachments/{clean_sid}/{attachment_id}/thumbnail"
                if is_image
                else "",
                "preview_url": f"/api/chat/attachments/{clean_sid}/{attachment_id}/preview",
                "vault_saved": False,
                "ephemeral": True,
                "storage": "memory",
            }
            with self._mem_lock:
                # Re-check session quota under lock to guard concurrent uploads
                cur_mem = sum(
                    int(e.get("byte_size") or 0)
                    for e in self._mem_sessions.get(clean_sid, {}).values()
                )
                if cur_mem + len(raw_bytes) > self.max_session_bytes:
                    raise VaultSecurityError(
                        f"Session attachment vault quota ({self.max_session_bytes // (1024 * 1024)} MB) exceeded. "
                        "Remove unused attachments or clear old sessions."
                    )
                self._mem_sessions.setdefault(clean_sid, {})[attachment_id] = {
                    "meta": meta,
                    "raw_bytes": raw_bytes,
                    "thumb_bytes": thumb_bytes_mem,
                    "parsed_text": full_text_mem,
                    "chunks": chunks_mem,
                    "sections_count": sections_count_mem,
                    "byte_size": mem_byte_size,
                }
                self._mem_session_timestamps[clean_sid] = time.monotonic()
            return dict(meta)

        att_dir = self._safe_attachment_dir(clean_sid, attachment_id, create=True)
        try:
            (att_dir / orig_filename).write_bytes(raw_bytes)

            if is_image:
                thumb_bytes, thumb_mime = _generate_image_thumbnail(raw_bytes, ext)
                thumb_ext = "png" if thumb_mime == "image/png" else ext
                thumb_filename = f"thumb.{thumb_ext}"
                (att_dir / thumb_filename).write_bytes(thumb_bytes)
                token_est = estimate_tokens("", is_image=True, byte_size=len(raw_bytes))
                char_count = len(raw_bytes)
                preview_text = f"[Attached Image: {safe_name} - {round(len(raw_bytes) / 1024, 1)} KB]"
                recommended_fit_mode = "inline"
                exceeds_window = False
            else:
                parsed = parse_document_full(safe_name, raw_bytes)
                full_text = parsed["text"]
                sections = parsed["sections"]
                page_count = int(parsed.get("page_count") or 0)
                sheet_count = int(parsed.get("sheet_count") or 0)
                char_count = int(parsed.get("char_count") or len(full_text))
                token_est = int(
                    parsed.get("token_estimate") or estimate_tokens(full_text)
                )
                preview_text = full_text[:240] + ("..." if len(full_text) > 240 else "")

                (att_dir / "parsed.txt").write_text(full_text, encoding="utf-8")
                chunks = build_document_chunks(sections, fallback_text=full_text)
                chunk_count = len(chunks)
                (att_dir / "chunks.json").write_text(
                    json.dumps(
                        {"sections_count": len(sections), "chunks": chunks},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )

                # Recommend auto_chunk when document exceeds 50% of active context window, exceeds window, or has >= 10 Excel sheets
                chunk_threshold = max(2048, int(eff_ctx * 0.5))
                exceeds_window = token_est > eff_ctx
                if token_est > chunk_threshold or exceeds_window or sheet_count >= 10:
                    recommended_fit_mode = "auto_chunk"
                else:
                    recommended_fit_mode = "inline"

            meta = {
                "attachment_id": attachment_id,
                "session_id": clean_sid,
                "filename": safe_name,
                "type": "image" if is_image else ext,
                "ext": ext,
                "mime_type": verified_mime,
                "size": len(raw_bytes),
                "char_count": char_count,
                "token_estimate": token_est,
                "page_count": page_count,
                "sheet_count": sheet_count,
                "chunk_count": chunk_count,
                "fit_mode": recommended_fit_mode,
                "recommended_fit_mode": recommended_fit_mode,
                "exceeds_window": exceeds_window,
                "context_window": eff_ctx,
                "source": str(source or "picker"),
                "original_file": orig_filename,
                "thumb_file": thumb_filename,
                "thumb_mime": thumb_mime,
                "preview": preview_text,
                "created_at": time.time(),
                "thumbnail_url": f"/api/chat/attachments/{clean_sid}/{attachment_id}/thumbnail"
                if is_image
                else "",
                "preview_url": f"/api/chat/attachments/{clean_sid}/{attachment_id}/preview",
                "vault_saved": True,
                "ephemeral": False,
                "storage": "disk",
            }
            (att_dir / "meta.json").write_text(
                json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            return meta
        except Exception:
            if not _is_symlink_or_reparse(att_dir):
                shutil.rmtree(att_dir, ignore_errors=True)
            raise

    def get_metadata(
        self, session_id: str, attachment_id: str
    ) -> dict[str, Any] | None:
        try:
            mem_entry = self._get_mem_entry(session_id, attachment_id)
        except VaultSecurityError:
            return None
        if mem_entry is not None:
            return dict(mem_entry["meta"])
        if not self.root_dir.exists():
            return None
        try:
            att_dir = self._safe_attachment_dir(session_id, attachment_id, create=False)
        except VaultSecurityError:
            return None
        meta_path = self._safe_attachment_file(att_dir, "meta.json")
        if meta_path is None:
            return None
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def load_image_base64(
        self, session_id: str, attachment_id: str
    ) -> tuple[str, str] | None:
        """Load full-resolution image bytes from vault as ``(base64_ascii, mime_type)``."""
        try:
            mem_entry = self._get_mem_entry(session_id, attachment_id)
        except VaultSecurityError:
            return None
        if mem_entry is not None:
            meta = mem_entry["meta"]
            if meta.get("type") != "image":
                return None
            b64 = base64.b64encode(mem_entry["raw_bytes"]).decode("ascii")
            return b64, str(meta.get("mime_type") or "image/png")
        meta = self.get_metadata(session_id, attachment_id)
        if not meta or meta.get("type") != "image":
            return None
        att_dir = self._safe_attachment_dir(session_id, attachment_id, create=False)
        orig_name = str(meta.get("original_file") or "")
        orig_path = self._safe_attachment_file(att_dir, orig_name)
        if orig_path is None:
            return None
        b64 = base64.b64encode(orig_path.read_bytes()).decode("ascii")
        return b64, str(meta.get("mime_type") or "image/png")

    def load_thumbnail_bytes(
        self, session_id: str, attachment_id: str
    ) -> tuple[bytes, str] | None:
        """Load cached raster image thumbnail bytes and MIME type for authenticated loopback serving."""
        try:
            mem_entry = self._get_mem_entry(session_id, attachment_id)
        except VaultSecurityError:
            return None
        if mem_entry is not None:
            meta = mem_entry["meta"]
            if meta.get("type") != "image":
                return None
            data = mem_entry.get("thumb_bytes") or mem_entry.get("raw_bytes")
            if not isinstance(data, (bytes, bytearray)):
                return None
            raw_mime = (
                meta.get("thumb_mime") or meta.get("mime_type") or ""
                if mem_entry.get("thumb_bytes")
                else (meta.get("mime_type") or "")
            )
            mime = str(raw_mime).strip().lower()
            if "\r" in mime or "\n" in mime or mime not in SAFE_THUMBNAIL_MIME_TYPES:
                return None
            data_bytes = bytes(data)
            if not _is_valid_raster_image_bytes(data_bytes, mime):
                return None
            return data_bytes, mime
        meta = self.get_metadata(session_id, attachment_id)
        if not meta or meta.get("type") != "image":
            return None
        att_dir = self._safe_attachment_dir(session_id, attachment_id, create=False)
        thumb_name = str(meta.get("thumb_file") or "")
        thumb_path = (
            self._safe_attachment_file(att_dir, thumb_name) if thumb_name else None
        )
        if thumb_path is not None:
            raw_mime = meta.get("thumb_mime") or meta.get("mime_type") or ""
        else:
            orig_name = str(meta.get("original_file") or "")
            thumb_path = (
                self._safe_attachment_file(att_dir, orig_name) if orig_name else None
            )
            raw_mime = meta.get("mime_type") or ""
        if thumb_path is None:
            return None
        mime = str(raw_mime).strip().lower()
        if "\r" in mime or "\n" in mime or mime not in SAFE_THUMBNAIL_MIME_TYPES:
            return None
        data = thumb_path.read_bytes()
        if not _is_valid_raster_image_bytes(data, mime):
            return None
        return data, mime

    def load_document_text(self, session_id: str, attachment_id: str) -> str | None:
        """Load full parsed document text from vault."""
        mem_entry = self._get_mem_entry(session_id, attachment_id)
        if mem_entry is not None:
            meta = mem_entry["meta"]
            if meta.get("type") == "image":
                return None
            return str(mem_entry.get("parsed_text") or "")
        if not self.root_dir.exists():
            return None
        att_dir = self._safe_attachment_dir(session_id, attachment_id, create=False)
        parsed_path = self._safe_attachment_file(att_dir, "parsed.txt")
        if parsed_path is None:
            return None
        return parsed_path.read_text(encoding="utf-8", errors="replace")

    def retrieve_relevant_chunks(
        self,
        session_id: str,
        attachment_id: str,
        query: str,
        token_budget: int = 4000,
        top_k: int = 8,
    ) -> list[dict[str, Any]]:
        """Retrieve top-k relevant document chunks locally for query-time context injection."""
        clean_sid = sanitize_session_id(session_id)
        clean_aid = validate_attachment_id(attachment_id)
        mem_entry = self._get_mem_entry(clean_sid, clean_aid)
        if mem_entry is not None:
            index = mem_entry.get("bm25_index")
            if not isinstance(index, _PrecomputedBM25Index):
                chunks = mem_entry.get("chunks") or []
                if not chunks:
                    text = str(mem_entry.get("parsed_text") or "")
                    if not text:
                        return []
                    chunks = build_document_chunks([], fallback_text=text)
                if not chunks:
                    return []
                index = _build_bm25_index(chunks)
                with self._mem_lock:
                    mem_entry["bm25_index"] = index
            return _score_and_select_from_index(
                index, query=query, token_budget=token_budget, top_k=top_k
            )
        if not self.root_dir.exists():
            return []
        att_dir = self._safe_attachment_dir(clean_sid, clean_aid, create=False)
        chunks_path = self._safe_attachment_file(att_dir, "chunks.json")
        if chunks_path is None:
            self._invalidate_bm25_cache_entry(clean_sid, clean_aid)
            text = self.load_document_text(clean_sid, clean_aid) or ""
            if not text:
                return []
            chunks = build_document_chunks([], fallback_text=text)
            return score_and_select_chunks(
                chunks, query=query, token_budget=token_budget, top_k=top_k
            )

        try:
            st = os.lstat(chunks_path)
            if not stat.S_ISREG(st.st_mode):
                self._invalidate_bm25_cache_entry(clean_sid, clean_aid)
                return []
            file_sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            self._invalidate_bm25_cache_entry(clean_sid, clean_aid)
            return []

        cache_key = (clean_sid, clean_aid)
        index = self._get_cached_bm25_index(cache_key, file_sig)
        if index is None:
            try:
                data = json.loads(chunks_path.read_text(encoding="utf-8"))
                raw_chunks = data.get("chunks", []) if isinstance(data, dict) else []
            except Exception:
                raw_chunks = []
            if not isinstance(raw_chunks, list) or not raw_chunks:
                self._invalidate_bm25_cache_entry(clean_sid, clean_aid)
                return []
            index = _build_bm25_index(raw_chunks)
            self._put_cached_bm25_index(cache_key, index, file_sig)
        return _score_and_select_from_index(
            index, query=query, token_budget=token_budget, top_k=top_k
        )

    def delete_attachment(self, session_id: str, attachment_id: str) -> bool:
        deleted_mem = False
        try:
            clean_sid = sanitize_session_id(session_id)
            clean_aid = validate_attachment_id(attachment_id)
        except VaultSecurityError:
            return False
        self._invalidate_bm25_cache_entry(clean_sid, clean_aid)
        with self._mem_lock:
            ses_map = self._mem_sessions.get(clean_sid)
            if ses_map and clean_aid in ses_map:
                del ses_map[clean_aid]
                deleted_mem = True
                if not ses_map:
                    self._mem_sessions.pop(clean_sid, None)
                    self._mem_session_timestamps.pop(clean_sid, None)
        if not self.root_dir.exists():
            return deleted_mem
        try:
            att_dir = self._safe_attachment_dir(clean_sid, clean_aid, create=False)
        except VaultSecurityError:
            return deleted_mem
        if att_dir.is_dir():
            shutil.rmtree(att_dir, ignore_errors=True)
            # Clean empty parent session dir
            ses_dir = att_dir.parent
            try:
                if ses_dir.is_dir() and not any(ses_dir.iterdir()):
                    ses_dir.rmdir()
            except OSError:
                pass
            return True
        return deleted_mem

    def delete_session(self, session_id: str) -> int:
        """Delete all vault attachments for a given session. Returns count of removed attachments."""
        mem_removed = self.clear_ephemeral_session(session_id)
        try:
            clean_sid = sanitize_session_id(session_id)
        except VaultSecurityError:
            return mem_removed
        self._invalidate_bm25_cache_session(clean_sid)
        if not self.root_dir.exists():
            return mem_removed
        try:
            ses_dir = self._safe_session_dir(clean_sid, create=False)
        except VaultSecurityError:
            return mem_removed
        if not ses_dir.is_dir():
            return mem_removed
        count = sum(1 for p in ses_dir.iterdir() if p.is_dir())
        shutil.rmtree(ses_dir, ignore_errors=True)
        return mem_removed + count

    def clear_all_sessions(self, keep_session_ids: list[str] | None = None) -> int:
        """Remove all attachment session directories and memory sessions (except ``keep_session_ids``)."""
        keep_set = set()
        if keep_session_ids:
            for sid in keep_session_ids:
                try:
                    keep_set.add(sanitize_session_id(sid))
                except VaultSecurityError:
                    continue
        self._invalidate_bm25_cache_all(keep_session_ids=keep_set)
        removed = 0
        with self._mem_lock:
            for sid in list(self._mem_sessions.keys()):
                if sid in keep_set:
                    continue
                self._mem_sessions.pop(sid, None)
                self._mem_session_timestamps.pop(sid, None)
                removed += 1
        if not self.root_dir.exists():
            return removed
        root_resolved = self._ensure_root()
        for child in list(root_resolved.iterdir()):
            if _is_symlink_or_reparse(child) or not child.is_dir():
                continue
            if child.name in keep_set:
                continue
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
        return removed


_DEFAULT_VAULT: AttachmentVault | None = None


def get_attachment_vault() -> AttachmentVault:
    global _DEFAULT_VAULT
    if _DEFAULT_VAULT is None:
        _DEFAULT_VAULT = AttachmentVault()
    return _DEFAULT_VAULT
