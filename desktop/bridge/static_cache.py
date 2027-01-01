"""In-memory gzip and ETag caching helpers for static UI asset serving."""

from __future__ import annotations

import gzip
import math
import sys
import threading
from collections import OrderedDict
from pathlib import Path

sys.dont_write_bytecode = True

_STATIC_COMPRESSIBLE_MEDIA_TYPES = frozenset(
    {
        "text/html",
        "text/css",
        "application/javascript",
        "application/manifest+json",
        "image/svg+xml",
    }
)
_STATIC_GZIP_CACHE_LOCK = threading.Lock()
_STATIC_GZIP_CACHE: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
_STATIC_GZIP_CACHE_MAX_ENTRIES = 64
_STATIC_GZIP_CACHE_MAX_BYTES = 16 * 1024 * 1024
_STATIC_GZIP_CACHE_MAX_ENTRY_BYTES = 4 * 1024 * 1024
_STATIC_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


def _accepts_gzip(accept_encoding: str) -> bool:
    """Return True if Accept-Encoding allows gzip with a positive quality value."""
    if not accept_encoding:
        return False
    for raw_part in accept_encoding.split(","):
        part = raw_part.strip()
        if not part:
            continue
        segments = [seg.strip() for seg in part.split(";")]
        encoding = segments[0].lower()
        if encoding not in ("gzip", "x-gzip"):
            continue
        q_val = 1.0
        for param in segments[1:]:
            if "=" not in param:
                continue
            k, v = param.split("=", 1)
            if k.strip().lower() == "q":
                try:
                    q_val = float(v.strip())
                except ValueError:
                    q_val = 0.0
                if math.isnan(q_val) or q_val < 0.0:
                    q_val = 0.0
                break
        return q_val > 0.0
    return False


def _etag_matches(if_none_match: str, etag: str) -> bool:
    """Return True if If-None-Match matches etag per RFC 9110 weak comparison."""
    if not if_none_match:
        return False
    for raw_tag in if_none_match.split(","):
        tag = raw_tag.strip()
        if not tag:
            continue
        if tag == "*":
            return True
        if tag.startswith(("W/", "w/")):
            tag = tag[2:].strip()
        if tag == etag:
            return True
    return False


def _get_cached_gzip_bytes(
    resolved_path: Path, st_mtime_ns: int, st_size: int
) -> bytes:
    """Return gzip-compressed bytes for resolved_path using a bounded mtime-keyed cache."""
    path_key = str(resolved_path)
    cache_key = (path_key, st_mtime_ns, st_size)
    with _STATIC_GZIP_CACHE_LOCK:
        cached = _STATIC_GZIP_CACHE.get(cache_key)
        if cached is not None:
            _STATIC_GZIP_CACHE.move_to_end(cache_key)
            return cached

    raw_bytes = resolved_path.read_bytes()
    compressed = gzip.compress(raw_bytes, compresslevel=6, mtime=0)

    with _STATIC_GZIP_CACHE_LOCK:
        stale_keys = [
            k for k in _STATIC_GZIP_CACHE if k[0] == path_key and k != cache_key
        ]
        for stale in stale_keys:
            _STATIC_GZIP_CACHE.pop(stale, None)
        if len(compressed) <= _STATIC_GZIP_CACHE_MAX_ENTRY_BYTES:
            _STATIC_GZIP_CACHE[cache_key] = compressed
            _STATIC_GZIP_CACHE.move_to_end(cache_key)
            while (
                len(_STATIC_GZIP_CACHE) > _STATIC_GZIP_CACHE_MAX_ENTRIES
                or sum(len(v) for v in _STATIC_GZIP_CACHE.values())
                > _STATIC_GZIP_CACHE_MAX_BYTES
            ):
                if len(_STATIC_GZIP_CACHE) <= 1:
                    break
                _STATIC_GZIP_CACHE.popitem(last=False)
    return compressed
