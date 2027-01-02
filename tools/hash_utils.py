#!/usr/bin/env python3
"""Shared stdlib-only SHA-256 file hashing helper for tools/ governance scripts."""

from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_file(path: Path | str) -> str:
    """Compute the lowercase hexadecimal SHA-256 digest of a file."""
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest().lower()
