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
import math
import os
import re
import shutil
import stat
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

EXT_TO_MIME: Dict[str, str] = {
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
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        # Fail closed on unexpected stat errors (e.g. broken reparse/permission issues)
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return True
    return False


def sanitize_session_id(session_id: Optional[str]) -> str:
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


def validate_attachment_id(attachment_id: Optional[str]) -> str:
    """Strictly validate a 32-char lowercase hex UUID attachment identifier."""
    raw = str(attachment_id or "").strip().lower()
    if not _ATTACHMENT_ID_RE.match(raw):
        raise VaultSecurityError("Invalid attachment_id format.")
    return raw


def sanitize_display_filename(filename: Optional[str]) -> str:
    """Extract a safe display basename (never used directly as a vault directory path)."""
    raw = str(filename or "document.txt").replace("\\", "/").split("/")[-1].strip()
    raw = re.sub(r"[\x00-\x1f\x7f]+", "", raw)
    raw = raw.replace("..", ".")
    if not raw or raw in (".", ".."):
        return "document.txt"
    return raw[:180]


def _sanitize_declared_mime(declared_mime: Optional[str]) -> str:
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
    filename: str, raw_bytes: bytes, declared_mime: Optional[str] = None
) -> Tuple[str, str]:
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


def _sheet_sort_key(path_name: str) -> Tuple[int, str]:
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

    chunks: List[bytes] = []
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
) -> Dict[str, str]:
    """Map archive worksheet paths (e.g. 'xl/worksheets/sheet9.xml') to human-readable sheet names."""
    mapping: Dict[str, str] = {}
    try:
        rels: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in z.namelist():
            rel_bytes = _read_zip_member_bounded(
                z, "xl/_rels/workbook.xml.rels", max_meta_bytes
            )
            rtree = ET.fromstring(rel_bytes)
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
            wtree = ET.fromstring(wb_bytes)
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
    except Exception:
        pass
    return mapping


def _parse_xlsx_structured(
    raw_bytes: bytes,
    max_decomp_bytes: int = MAX_ARCHIVE_TOTAL_DECOMP_BYTES,
) -> Tuple[str, List[Dict[str, Any]], int]:
    """Parse ALL sheets of an .xlsx workbook into structured sections with streaming byte caps."""
    sections: List[Dict[str, Any]] = []
    full_parts: List[str] = []
    remaining_budget = max_decomp_bytes

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            ss_bytes = _read_zip_member_bounded(
                z, "xl/sharedStrings.xml", remaining_budget
            )
            remaining_budget -= len(ss_bytes)
            stree = ET.fromstring(ss_bytes)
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

        for idx, sheet_path in enumerate(sheets, start=1):
            sheet_bytes = _read_zip_member_bounded(z, sheet_path, remaining_budget)
            remaining_budget -= len(sheet_bytes)
            stree = ET.fromstring(sheet_bytes)
            sheet_rows: List[str] = []
            for row in stree.iter():
                if row.tag.endswith("row"):
                    cols: List[str] = []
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

    return "\n\n".join(full_parts).strip(), sections, len(sheets)


def _decode_pdf_str(raw_s: bytes) -> str:
    raw_s = (
        raw_s.replace(rb"\(", b"(")
        .replace(rb"\)", b")")
        .replace(rb"\\", b"\\")
        .replace(rb"\n", b" ")
        .replace(rb"\r", b" ")
        .replace(rb"\t", b" ")
    )
    if raw_s.startswith(b"\xfe\xff"):
        return raw_s[2:].decode("utf-16-be", errors="replace")
    return raw_s.decode("utf-8", errors="replace")


def _parse_pdf_structured(
    raw_bytes: bytes,
    max_decomp_bytes: int = MAX_PDF_TOTAL_DECOMP_BYTES,
    max_streams: int = MAX_PDF_STREAM_COUNT,
) -> Tuple[str, List[Dict[str, Any]], int]:
    """Parse full PDF text into page-level structured sections within cumulative decompression bounds."""
    if max_decomp_bytes < 0:
        raise VaultSecurityError(
            "PDF decompression budget exhausted before parsing document."
        )
    if max_streams < 1:
        raise VaultSecurityError("PDF stream count cap must be at least 1.")

    # 1. Optional pypdf if installed
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        sections: List[Dict[str, Any]] = []
        parts: List[str] = []
        total_chars = 0
        for idx, page in enumerate(reader.pages, start=1):
            if idx > max_streams:
                raise VaultSecurityError(
                    f"PDF page count exceeds maximum allowed limit of {max_streams}."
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
            return "\n\n".join(parts).strip(), sections, len(reader.pages)
    except VaultSecurityError:
        raise
    except Exception:
        pass

    # 2. Pure-Python stream extraction preserving page/stream boundaries within cumulative budget
    sections = []
    parts = []
    streams = re.findall(rb"(?<!end)stream\r?\n([\s\S]*?)\r?\n?endstream", raw_bytes)
    if len(streams) > max_streams:
        raise VaultSecurityError(
            f"PDF stream count ({len(streams)}) exceeds maximum allowed limit of {max_streams}."
        )
    page_marker_count = len(re.findall(rb"/Type\s*/Page\b", raw_bytes))
    remaining_budget = max_decomp_bytes
    total_extracted_chars = 0

    for s_idx, s in enumerate(streams, start=1):
        stream_cap = min(MAX_PDF_STREAM_DECOMP_BYTES, remaining_budget)
        try:
            decomp_obj = zlib.decompressobj()
            decomp = decomp_obj.decompress(s, stream_cap + 1)
            if len(decomp) > stream_cap or decomp_obj.unconsumed_tail:
                raise VaultSecurityError(
                    f"PDF cumulative decompressed size exceeds {max_decomp_bytes} byte cap."
                )
            remaining_budget -= len(decomp)
        except zlib.error:
            # Non-zlib stream (e.g. uncompressed text or embedded image already bounded by file size cap)
            decomp = s[: min(MAX_PDF_STREAM_DECOMP_BYTES, max_decomp_bytes)]
        text_pieces: List[str] = []
        for tok in re.finditer(
            rb"(\[(?:[^\[\]]|\((?:\\.|[^\)])*\))+\]\s*TJ|\((?:\\.|[^\)\\])*\)\s*T[jJ])",
            decomp,
        ):
            seg = tok.group(0)
            seg_parts = re.findall(rb"\(([^\)\\]*(?:\\.[^\)\\]*)*)\)", seg)
            joined = "".join(_decode_pdf_str(p) for p in seg_parts).strip()
            if joined:
                text_pieces.append(joined)
        if text_pieces:
            page_text = re.sub(r"-\s+", "", " ".join(text_pieces)).strip()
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
) -> Tuple[str, List[Dict[str, Any]]]:
    """Parse .docx XML paragraphs with streaming zip-bomb decompression cap."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
        if "word/document.xml" not in z.namelist():
            return "", []
        xml_content = _read_zip_member_bounded(z, "word/document.xml", max_decomp_bytes)
        tree = ET.fromstring(xml_content)
        paragraphs: List[str] = []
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
) -> Dict[str, Any]:
    """Parse uploaded document completely into structured sections without silent 40k/3-sheet truncation."""
    safe_name = sanitize_display_filename(filename)
    ext = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else "txt"
    text = ""
    sections: List[Dict[str, Any]] = []
    page_count = 0
    sheet_count = 0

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
    elif ext == "docx":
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
    elif ext == "xlsx":
        try:
            text, sections, sheet_count = _parse_xlsx_structured(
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
    elif ext == "pdf":
        text, sections, page_count = _parse_pdf_structured(
            raw_bytes, max_decomp_bytes=max_decomp_bytes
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
        "char_count": len(clean_text),
        "token_estimate": estimate_tokens(clean_text, is_image=False),
    }


def _split_markdown_or_text_sections(
    text: str, default_title: str
) -> List[Dict[str, Any]]:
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
    sections: List[Dict[str, Any]] = []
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
    sections: List[Dict[str, Any]],
    fallback_text: str = "",
    chunk_chars: int = 1400,
    overlap_chars: int = 180,
) -> List[Dict[str, Any]]:
    """Split structured document sections into overlapping chunks suitable for local BM25 retrieval."""
    chunks: List[Dict[str, Any]] = []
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


def _tokenize_for_bm25(text: str) -> List[str]:
    return [
        w.lower()
        for w in _TOKEN_WORD_RE.findall(text or "")
        if len(w) >= 2 and w.lower() not in _STOPWORDS
    ]


def score_and_select_chunks(
    chunks: List[Dict[str, Any]],
    query: str,
    token_budget: int = 4000,
    top_k: int = 8,
) -> List[Dict[str, Any]]:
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
        selected = []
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
    doc_tokens: List[List[str]] = []
    df: Dict[str, int] = {}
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

    scored: List[Tuple[float, int]] = []
    for idx, ch in enumerate(chunks):
        toks = doc_tokens[idx]
        dl = max(1, len(toks))
        tf_map: Dict[str, int] = {}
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

    chosen: List[Tuple[int, Dict[str, Any]]] = []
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


def _generate_image_thumbnail(raw_bytes: bytes, ext: str) -> Tuple[bytes, str]:
    """Generate a compact PNG thumbnail (max 160x120) for UI preview; fallback safely if Pillow unavailable."""
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.thumbnail((160, 120))
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.mode else "RGB")
            out = io.BytesIO()
            img.save(out, format="PNG", optimize=True)
            return out.getvalue(), "image/png"
    except Exception:
        return raw_bytes, EXT_TO_MIME.get(ext, "image/png")


class AttachmentVault:
    """Manages persistent local attachment storage under ``~/.pai/attachments/<session_id>/<attachment_id>``."""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        max_file_bytes: int = MAX_ATTACHMENT_FILE_BYTES,
        max_session_bytes: int = MAX_SESSION_VAULT_BYTES,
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

    def _safe_attachment_file(self, att_dir: Path, filename: str) -> Optional[Path]:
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
        ses_dir = self._safe_session_dir(session_id, create=False)
        if not ses_dir.is_dir():
            return 0
        total = 0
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
        declared_mime: Optional[str] = None,
        context_window: int = 16384,
        source: str = "picker",
    ) -> Dict[str, Any]:
        """Validate, parse/thumbnail, and persist an uploaded attachment to the local vault."""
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
        att_dir = self._safe_attachment_dir(clean_sid, attachment_id, create=True)

        is_image = ext in IMAGE_EXTENSIONS
        orig_filename = f"original.{ext}"
        try:
            (att_dir / orig_filename).write_bytes(raw_bytes)

            eff_ctx = max(2048, int(context_window or 16384))
            thumb_mime = ""
            thumb_filename = ""
            page_count = 0
            sheet_count = 0
            char_count = 0
            chunk_count = 0
            preview_text = ""
            token_est = 0
            exceeds_window = False
            recommended_fit_mode = "inline"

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

            meta: Dict[str, Any] = {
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
    ) -> Optional[Dict[str, Any]]:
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
    ) -> Optional[Tuple[str, str]]:
        """Load full-resolution image bytes from vault as ``(base64_ascii, mime_type)``."""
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
    ) -> Optional[Tuple[bytes, str]]:
        """Load cached raster image thumbnail bytes and MIME type for authenticated loopback serving."""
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

    def load_document_text(self, session_id: str, attachment_id: str) -> Optional[str]:
        """Load full parsed document text from vault."""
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
    ) -> List[Dict[str, Any]]:
        """Retrieve top-k relevant document chunks locally for query-time context injection."""
        att_dir = self._safe_attachment_dir(session_id, attachment_id, create=False)
        chunks_path = self._safe_attachment_file(att_dir, "chunks.json")
        if chunks_path is None:
            text = self.load_document_text(session_id, attachment_id) or ""
            if not text:
                return []
            chunks = build_document_chunks([], fallback_text=text)
        else:
            try:
                data = json.loads(chunks_path.read_text(encoding="utf-8"))
                chunks = data.get("chunks", []) if isinstance(data, dict) else []
            except Exception:
                chunks = []
        return score_and_select_chunks(
            chunks, query=query, token_budget=token_budget, top_k=top_k
        )

    def delete_attachment(self, session_id: str, attachment_id: str) -> bool:
        try:
            att_dir = self._safe_attachment_dir(session_id, attachment_id, create=False)
        except VaultSecurityError:
            return False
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
        return False

    def delete_session(self, session_id: str) -> int:
        """Delete all vault attachments for a given session. Returns count of removed attachment dirs."""
        try:
            ses_dir = self._safe_session_dir(session_id, create=False)
        except VaultSecurityError:
            return 0
        if not ses_dir.is_dir():
            return 0
        count = sum(1 for p in ses_dir.iterdir() if p.is_dir())
        shutil.rmtree(ses_dir, ignore_errors=True)
        return count

    def clear_all_sessions(self, keep_session_ids: Optional[List[str]] = None) -> int:
        """Remove all attachment session directories (or all except ``keep_session_ids``)."""
        root_resolved = self._ensure_root()
        keep_set = set()
        if keep_session_ids:
            for sid in keep_session_ids:
                try:
                    keep_set.add(sanitize_session_id(sid))
                except VaultSecurityError:
                    continue
        removed = 0
        for child in list(root_resolved.iterdir()):
            if _is_symlink_or_reparse(child) or not child.is_dir():
                continue
            if child.name in keep_set:
                continue
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
        return removed


_DEFAULT_VAULT: Optional[AttachmentVault] = None


def get_attachment_vault() -> AttachmentVault:
    global _DEFAULT_VAULT
    if _DEFAULT_VAULT is None:
        _DEFAULT_VAULT = AttachmentVault()
    return _DEFAULT_VAULT
