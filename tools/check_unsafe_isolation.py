#!/usr/bin/env python3
"""Cross-platform Rust `unsafe` isolation audit for HUGUR AI (`core/`).

Recursively scans all `.rs` files under `core/` (including `core/src/`,
`core/build.rs`, `core/benches/`, and `core/tests/`, while skipping `core/target/`)
and fails closed (exit code 1) if any file other than `core/src/win32.rs`
contains `unsafe` constructs (`unsafe {`, `unsafe fn`, `unsafe trait`,
`unsafe impl`, `unsafe extern`) or `allow(unsafe_code)` attributes.

Defense-in-depth note:
Static source scanning complements `#![deny(unsafe_code)]` (in `core/src/lib.rs`)
and `#![forbid(unsafe_code)]` (in `core/src/main.rs` and `core/build.rs`), but
cannot inspect macro-expanded code. Compiler lints remain the authoritative
enforcement mechanism for macro-generated items.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Iterable, List, Tuple

ALLOWED_UNSAFE_REL_PATHS = frozenset({
    "core/src/win32.rs",
})

SKIP_DIR_NAMES = frozenset({
    "target",
    ".git",
})

UNSAFE_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bunsafe\s*\{"), "unsafe block (`unsafe {`)"),
    (re.compile(r"\bunsafe\s+fn\b"), "unsafe function (`unsafe fn`)"),
    (re.compile(r"\bunsafe\s+trait\b"), "unsafe trait (`unsafe trait`)"),
    (re.compile(r"\bunsafe\s+impl\b"), "unsafe impl (`unsafe impl`)"),
    (re.compile(r"\bunsafe\s+extern\b"), "unsafe extern block (`unsafe extern`)"),
    (
        re.compile(r"\ballow\s*\([^)]*\bunsafe_code\b[^)]*\)"),
        "`allow(unsafe_code)` attribute",
    ),
)


def strip_rust_comments_and_literals(source: str) -> str:
    """Replace Rust comments and string/char literals with spaces, preserving newlines.

    Preserving newlines keeps 1-based line numbers identical to the original file
    while avoiding false positives from documentation comments or string literals.
    """
    out: List[str] = []
    n = len(source)
    i = 0

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        # Line comment: // ... \n
        if ch == "/" and nxt == "/":
            out.append("  ")
            i += 2
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Nested block comment: /* ... */
        if ch == "/" and nxt == "*":
            depth = 1
            out.append("  ")
            i += 2
            while i < n and depth > 0:
                if source[i] == "/" and i + 1 < n and source[i + 1] == "*":
                    depth += 1
                    out.append("  ")
                    i += 2
                elif source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    depth -= 1
                    out.append("  ")
                    i += 2
                else:
                    out.append("\n" if source[i] == "\n" else " ")
                    i += 1
            continue

        # Raw string literal: r"...", r#"..."#, br#"..."#, cr#"..."#
        raw_prefix_len = 0
        if ch == "r":
            raw_prefix_len = 1
        elif ch in ("b", "c") and nxt == "r":
            raw_prefix_len = 2

        if raw_prefix_len:
            prev = source[i - 1] if i > 0 else ""
            if not (prev.isalnum() or prev == "_"):
                j = i + raw_prefix_len
                hashes = 0
                while j < n and source[j] == "#":
                    hashes += 1
                    j += 1
                if j < n and source[j] == '"':
                    # Consume opening prefix + hashes + quote
                    out.append(" " * (j - i + 1))
                    i = j + 1
                    closing = '"' + ("#" * hashes)
                    while i < n:
                        if source.startswith(closing, i):
                            out.append(" " * len(closing))
                            i += len(closing)
                            break
                        out.append("\n" if source[i] == "\n" else " ")
                        i += 1
                    continue

        # Byte/C string literal prefix: b"..." or c"..."
        if ch in ("b", "c") and nxt == '"':
            prev = source[i - 1] if i > 0 else ""
            if not (prev.isalnum() or prev == "_"):
                out.append("  ")
                i += 2
                while i < n:
                    if source[i] == "\\" and i + 1 < n:
                        out.append(" ")
                        out.append("\n" if source[i + 1] == "\n" else " ")
                        i += 2
                        continue
                    if source[i] == '"':
                        out.append(" ")
                        i += 1
                        break
                    out.append("\n" if source[i] == "\n" else " ")
                    i += 1
                continue

        # Regular string literal: "..."
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if source[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if source[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue

        # Character literal (avoid matching Rust lifetimes like 'a or 'static)
        if ch == "'":
            if i + 2 < n and source[i + 1] != "\\" and source[i + 1] != "'" and source[i + 2] == "'":
                out.append("   ")
                i += 3
                continue
            if i + 3 < n and source[i + 1] == "\\":
                # Escaped char literal: '\n', '\'', '\x7f', '\u{1F600}'
                end_quote = source.find("'", i + 2)
                if end_quote != -1 and end_quote - i <= 14 and "\n" not in source[i:end_quote]:
                    out.append(" " * (end_quote - i + 1))
                    i = end_quote + 1
                    continue

        out.append(ch)
        i += 1

    return "".join(out)


def iter_core_rust_files(repo_root: Path) -> Iterable[Path]:
    """Yield all `.rs` files recursively under `core/`, excluding `core/target/`."""
    core_dir = repo_root / "core"
    if not core_dir.is_dir():
        return

    for root, dirs, filenames in os.walk(core_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIR_NAMES)
        for fn in sorted(filenames):
            if fn.endswith(".rs"):
                yield Path(root) / fn


def scan_file(path: Path, repo_root: Path) -> List[str]:
    """Scan a single `.rs` file and return human-readable violation strings."""
    rel_posix = path.relative_to(repo_root).as_posix()
    if rel_posix in ALLOWED_UNSAFE_REL_PATHS:
        return []

    raw = path.read_text(encoding="utf-8")
    sanitized = strip_rust_comments_and_literals(raw)
    violations: List[str] = []

    for pattern, label in UNSAFE_PATTERNS:
        for match in pattern.finditer(sanitized):
            line_no = sanitized.count("\n", 0, match.start()) + 1
            snippet = " ".join(match.group(0).split())
            violations.append(f"{rel_posix}:{line_no}: forbidden {label}: `{snippet}`")

    return violations


def audit_unsafe_isolation(repo_root: Path) -> Tuple[bool, List[str], int]:
    """Audit all `.rs` files under `core/` and return `(passed, violations, scanned_count)`."""
    core_dir = repo_root / "core"
    if not core_dir.is_dir():
        return False, [f"core directory not found at {core_dir}"], 0

    rs_files = list(iter_core_rust_files(repo_root))
    if not rs_files:
        return False, [f"no .rs files found under {core_dir}"], 0

    violations: List[str] = []
    for fpath in rs_files:
        violations.extend(scan_file(fpath, repo_root))

    return len(violations) == 0, violations, len(rs_files)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit Rust `unsafe` isolation recursively under core/ (ADR-009)."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to parent of tools/).",
    )
    args = parser.parse_args(argv)
    repo_root = args.root.resolve()

    passed, violations, scanned_count = audit_unsafe_isolation(repo_root)
    if not passed:
        print(
            f"FAIL: Unsafe isolation violation(s) detected across {scanned_count} Rust file(s) under core/:",
            file=sys.stderr,
        )
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        print(
            "Only core/src/win32.rs is permitted to contain `unsafe` code or `allow(unsafe_code)`.",
            file=sys.stderr,
        )
        return 1

    print(
        f"PASS: Scanned {scanned_count} Rust file(s) under core/; "
        f"no `unsafe` or `allow(unsafe_code)` found outside core/src/win32.rs."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
