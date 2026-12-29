"""Stdlib-only guarded XML parsing helper for untrusted documents.

Enforces explicit byte-size caps and rejects XML ``DOCTYPE`` and ``ENTITY``
declarations (including UTF-16/UTF-32 and null-interleaved encodings) before
delegating to ``xml.etree.ElementTree.fromstring``.
"""

from __future__ import annotations

import codecs
import re
import xml.etree.ElementTree as ET

DEFAULT_MAX_XML_BYTES = 10 * 1024 * 1024  # 10 MiB

_FORBIDDEN_DECL_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class UnsafeXMLError(ValueError):
    """Raised when an XML payload violates size or DOCTYPE/ENTITY safety guards."""

    def __init__(self, message: str, *, reason: str = "unsafe_xml") -> None:
        super().__init__(message)
        self.reason = reason


def _decode_for_decl_scan(raw: bytes) -> list[str]:
    """Return candidate text decodings so alternate encodings cannot hide declarations."""
    candidates: list[str] = []
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        try:
            candidates.append(raw.decode("utf-32", errors="replace"))
        except Exception:
            pass
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            candidates.append(raw.decode("utf-16", errors="replace"))
        except Exception:
            pass

    candidates.append(raw.decode("utf-8", errors="replace"))
    if b"\x00" in raw:
        # Defense in depth against BOM-less UTF-16/UTF-32 or null-padded declarations.
        candidates.append(raw.replace(b"\x00", b"").decode("latin-1", errors="replace"))
    return candidates


def safe_fromstring(
    data: bytes | bytearray | str,
    *,
    max_bytes: int = DEFAULT_MAX_XML_BYTES,
) -> ET.Element:
    """Safely parse an XML string or byte payload using stdlib ElementTree.

    Raises:
        TypeError: If *data* is not ``bytes``, ``bytearray``, or ``str``.
        ValueError: If *max_bytes* is not positive.
        UnsafeXMLError: If *data* exceeds *max_bytes* or contains ``DOCTYPE``/``ENTITY``.
        ET.ParseError: If the XML syntax is malformed.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive.")

    if isinstance(data, str):
        raw_bytes = data.encode("utf-8")
        scan_texts = [data]
    elif isinstance(data, (bytes, bytearray)):
        raw_bytes = bytes(data)
        scan_texts = _decode_for_decl_scan(raw_bytes)
    else:
        raise TypeError(
            f"XML payload must be bytes, bytearray, or str; got {type(data).__name__}."
        )

    if len(raw_bytes) > max_bytes:
        raise UnsafeXMLError(
            f"XML document exceeds maximum allowed size of {max_bytes} bytes.",
            reason="size_limit",
        )

    for text in scan_texts:
        if _FORBIDDEN_DECL_RE.search(text):
            raise UnsafeXMLError(
                "Blocked XML document with DOCTYPE/ENTITY declarations.",
                reason="doctype_or_entity",
            )

    # Guarded single parse boundary: size cap and DOCTYPE/ENTITY checks enforced above.
    return ET.fromstring(data)  # noqa: S314
