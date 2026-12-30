#!/usr/bin/env python3
"""Cross-platform Rust `unsafe` isolation verifier for Project HUGUR (ADR-009).

Scans `core/build.rs`, `core/src/**/*.rs`, `core/pai_core_ext/**/*.rs`, and
`desktop/src-tauri/**/*.rs` (excluding `target/` build directories) and rejects
any occurrence of:
- `unsafe` blocks (`unsafe { ... }`)
- `unsafe fn` (including `async`/`const` qualifiers)
- `unsafe trait`
- `unsafe impl`
- `unsafe extern`
- `allow(unsafe_code)` / `expect(unsafe_code)` lint overrides

Comments (line and nested block) and string/char literals are stripped before
matching while preserving line numbers. Only the exact canonical non-symlink
relative paths in `ALLOWED_UNSAFE_RELPATHS` (`core/src/win32.rs`,
`core/pai_core_ext/src/lib.rs`, and `desktop/src-tauri/src/platform_win32.rs`)
are exempt per ADR-009.

Stdlib-only so it runs identically on Windows and Linux without extra packages.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ALLOWED_UNSAFE_RELPATHS: frozenset[str] = frozenset(
    {
        "core/src/win32.rs",
        "core/pai_core_ext/src/lib.rs",
        "desktop/src-tauri/src/platform_win32.rs",
    }
)

FORBIDDEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bunsafe\s*\{"), "unsafe block"),
    (re.compile(r"\bunsafe\s+(?:(?:async|const)\s+)*fn\b"), "unsafe fn"),
    (re.compile(r"\bunsafe\s+trait\b"), "unsafe trait"),
    (re.compile(r"\bunsafe\s+impl\b"), "unsafe impl"),
    (re.compile(r"\bunsafe\s+extern\b"), "unsafe extern"),
    (
        re.compile(r"\b(?:allow|expect)\s*\([^)]*\bunsafe_code\b[^)]*\)"),
        "unsafe_code lint override",
    ),
)


@dataclass(frozen=True)
class Violation:
    rel_path: str
    line: int
    kind: str
    snippet: str


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def strip_rust_comments_and_literals(source: str) -> str:
    """Strip Rust comments and string/char literals while preserving line numbers.

    Replaced characters become spaces (except newlines, which are preserved) so
    adjacent tokens never fuse and line numbers remain exact.
    """
    out: list[str] = []
    n = len(source)
    i = 0

    while i < n:
        ch = source[i]

        # Line comment: // ... \n
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            out.append("  ")
            i += 2
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Nested block comment: /* ... */
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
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
                elif source[i] == "\n":
                    out.append("\n")
                    i += 1
                else:
                    out.append(" ")
                    i += 1
            continue

        # Raw string literals: r"...", r#"..."#, br#"..."#, cr#"..."#
        prev_is_ident = i > 0 and _is_ident_char(source[i - 1])
        if not prev_is_ident:
            raw_prefix_len = 0
            if ch == "r":
                raw_prefix_len = 1
            elif ch in ("b", "c") and i + 1 < n and source[i + 1] == "r":
                raw_prefix_len = 2

            if raw_prefix_len:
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
                    closing_len = len(closing)
                    while i < n:
                        if source[i : i + closing_len] == closing:
                            out.append(" " * closing_len)
                            i += closing_len
                            break
                        out.append("\n" if source[i] == "\n" else " ")
                        i += 1
                    continue

            # Byte or C string prefix: b"..." or c"..."
            if ch in ("b", "c") and i + 1 < n and source[i + 1] == '"':
                out.append("  ")
                i += 2
                while i < n:
                    if source[i] == "\\" and i + 1 < n:
                        out.append("\n" if source[i + 1] == "\n" else "  ")
                        i += 2
                    elif source[i] == '"':
                        out.append(" ")
                        i += 1
                        break
                    else:
                        out.append("\n" if source[i] == "\n" else " ")
                        i += 1
                continue

            # Byte char literal: b'...'
            if ch == "b" and i + 1 < n and source[i + 1] == "'":
                end = _match_char_literal(source, i + 1)
                if end is not None:
                    out.append(" " * (end - i))
                    i = end
                    continue

        # Standard string literal: "..."
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    out.append("\n" if source[i + 1] == "\n" else "  ")
                    i += 2
                elif source[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                else:
                    out.append("\n" if source[i] == "\n" else " ")
                    i += 1
            continue

        # Char literal vs Rust lifetime ('a, 'static, '_)
        if ch == "'":
            end = _match_char_literal(source, i)
            if end is not None:
                out.append(" " * (end - i))
                i = end
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def _match_char_literal(source: str, quote_idx: int) -> int | None:
    """Return index past closing quote if `source[quote_idx]` starts a char literal, else None."""
    n = len(source)
    if quote_idx >= n or source[quote_idx] != "'":
        return None
    j = quote_idx + 1
    if j >= n or source[j] == "\n" or source[j] == "'":
        return None
    if source[j] == "\\":
        # Escaped char literal: '\n', '\'', '\x7f', '\u{1234}'
        j += 2
        while j < n and source[j] != "'" and source[j] != "\n":
            j += 1
        if j < n and source[j] == "'":
            return j + 1
        return None
    # Single unescaped character followed immediately by closing quote
    if j + 1 < n and source[j + 1] == "'":
        return j + 2
    return None


def _iter_rust_files_excluding_target(root: Path) -> list[Path]:
    """Walk `root` collecting `.rs` files while pruning any `target/` directories."""
    collected: list[Path] = []
    if not root.is_dir():
        return collected
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "target")
        base = Path(dirpath)
        for filename in sorted(filenames):
            if filename.endswith(".rs"):
                collected.append(base / filename)
    return collected


def collect_rust_targets(repo_root: Path) -> list[Path]:
    """Collect Rust files across `core`, `core/pai_core_ext`, and `desktop/src-tauri`.

    Scans:
    - `core/build.rs`
    - `core/src/**/*.rs`
    - `core/pai_core_ext/**/*.rs`
    - `desktop/src-tauri/**/*.rs`

    Excludes any `target/` build directories.
    """
    seen: set[Path] = set()
    targets: list[Path] = []

    def _add(path: Path) -> None:
        if path not in seen:
            seen.add(path)
            targets.append(path)

    build_rs = repo_root / "core" / "build.rs"
    if build_rs.exists() or build_rs.is_symlink():
        _add(build_rs)

    scan_roots = (
        repo_root / "core" / "src",
        repo_root / "core" / "pai_core_ext",
        repo_root / "desktop" / "src-tauri",
    )
    for scan_root in scan_roots:
        for path in _iter_rust_files_excluding_target(scan_root):
            _add(path)

    targets.sort(key=lambda p: p.relative_to(repo_root).as_posix())
    return targets


def is_allowed_unsafe_path(path: Path, repo_root: Path) -> bool:
    """Return True only for exact canonical non-symlink paths in `ALLOWED_UNSAFE_RELPATHS`."""
    if path.is_symlink():
        return False
    try:
        rel = path.relative_to(repo_root).as_posix()
    except ValueError:
        return False
    if rel not in ALLOWED_UNSAFE_RELPATHS:
        return False
    try:
        resolved_rel = path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return False
    return resolved_rel == rel and resolved_rel in ALLOWED_UNSAFE_RELPATHS


def scan_file(path: Path, repo_root: Path) -> list[Violation]:
    """Scan a single Rust source file for forbidden unsafe constructs."""
    if is_allowed_unsafe_path(path, repo_root):
        return []

    rel_path = path.relative_to(repo_root).as_posix()
    source = path.read_text(encoding="utf-8")
    stripped = strip_rust_comments_and_literals(source)
    raw_lines = source.splitlines()

    violations: list[Violation] = []
    for pattern, kind in FORBIDDEN_PATTERNS:
        for match in pattern.finditer(stripped):
            line_no = stripped.count("\n", 0, match.start()) + 1
            snippet = (
                raw_lines[line_no - 1].strip() if 1 <= line_no <= len(raw_lines) else ""
            )
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=line_no,
                    kind=kind,
                    snippet=snippet,
                )
            )

    violations.sort(key=lambda v: (v.line, v.kind))
    return violations


def audit_unsafe_isolation(repo_root: Path) -> tuple[bool, list[Violation], int]:
    """Audit all target Rust files under `repo_root`."""
    targets = collect_rust_targets(repo_root)
    all_violations: list[Violation] = []
    for path in targets:
        all_violations.extend(scan_file(path, repo_root))
    return len(all_violations) == 0, all_violations, len(targets)


def main(argv: list[str] | None = None) -> int:
    allowed_display = ", ".join(sorted(ALLOWED_UNSAFE_RELPATHS))
    parser = argparse.ArgumentParser(
        description=(
            f"Verify Rust unsafe code is isolated strictly to ADR-009 allowlisted files "
            f"({allowed_display})."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to parent of tools/).",
    )
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()

    passed, violations, scanned_count = audit_unsafe_isolation(repo_root)
    if scanned_count == 0:
        print(
            f"ERROR: No Rust files found under {repo_root} (core/, core/pai_core_ext/, desktop/src-tauri/)",
            file=sys.stderr,
        )
        return 1

    if not passed:
        print(
            f"CRITICAL: Forbidden unsafe Rust code or lint override detected outside allowlist ({allowed_display}):",
            file=sys.stderr,
        )
        for v in violations:
            print(f"  - {v.rel_path}:{v.line}: [{v.kind}] {v.snippet}", file=sys.stderr)
        return 1

    print(
        f"PASS: Audited {scanned_count} Rust file(s); no forbidden unsafe code or lint overrides outside allowlist ({allowed_display})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
