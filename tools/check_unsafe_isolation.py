#!/usr/bin/env python3
"""Cross-platform recursive Rust `unsafe` isolation audit (ADR-009).

Enforces that:
1. `core/pai-core/Cargo.toml` configures `[lints.rust]` with `unsafe_code = "forbid"`.
2. `core/pai-core/src/lib.rs`, `core/pai-core/src/bin/hugur-core.rs`,
   `core/pai-core/src/bin/pai-core.rs`, and `core/pai-core/build.rs`
   each declare `#![forbid(unsafe_code)]`.
3. Zero `.rs` files anywhere under `core/pai-core/` (recursively, including `src/`,
   submodules, `build.rs`, `tests/`, `benches/`) contain `unsafe` blocks, functions,
   traits, impls, `unsafe extern`, or `allow`/`warn`/`expect(unsafe_code)` overrides.
4. Any `unsafe` code anywhere under `core/` is strictly confined to
   `core/win32-telemetry/src/`.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

UNSAFE_TOKEN_RE = re.compile(
    r"\bunsafe\s*(?:\{|fn\b|trait\b|impl\b|extern\b|mod\b)"
)
ALLOW_UNSAFE_RE = re.compile(
    r"#!?\s*\[\s*(?:allow|warn|expect)\s*\([^)]*\bunsafe_code\b[^)]*\)\s*\]"
)
FORBID_UNSAFE_ATTR_RE = re.compile(r"#!\s*\[\s*forbid\s*\(\s*unsafe_code\s*\)\s*\]")
CARGO_FORBID_RE = re.compile(
    r"\[lints\.rust\][^\[]*?\bunsafe_code\s*=\s*['\"]forbid['\"]",
    re.DOTALL,
)


def _strip_line_comments(line: str) -> str:
    """Remove `//` comments outside string literals (best-effort conservative strip)."""
    in_str = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_str:
            escaped = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str and ch == "/" and idx + 1 < len(line) and line[idx + 1] == "/":
            return line[:idx]
    return line


def audit_core_unsafe_isolation(core_dir: Path) -> Tuple[bool, List[str]]:
    """Audit `core/` workspace for strict `unsafe` isolation. Returns (ok, violations)."""
    violations: List[str] = []
    pai_core_dir = core_dir / "pai-core"
    win32_telem_src = (core_dir / "win32-telemetry" / "src").resolve()

    if not pai_core_dir.is_dir():
        return False, [f"Missing safe core crate directory: {pai_core_dir}"]

    # 1. Check Cargo.toml [lints.rust] unsafe_code = "forbid"
    cargo_toml = pai_core_dir / "Cargo.toml"
    if not cargo_toml.is_file():
        violations.append(f"Missing manifest: {cargo_toml}")
    else:
        manifest_text = cargo_toml.read_text(encoding="utf-8", errors="replace")
        if not CARGO_FORBID_RE.search(manifest_text):
            violations.append(
                f"{cargo_toml.relative_to(core_dir)}: missing `[lints.rust]` with `unsafe_code = \"forbid\"`"
            )

    # 2. Check required #![forbid(unsafe_code)] crate/script attributes
    for rel_required in (
        "src/lib.rs",
        "src/bin/hugur-core.rs",
        "src/bin/pai-core.rs",
        "src/bin/pai_launcher.rs",
        "build.rs",
    ):
        fpath = pai_core_dir / rel_required
        if not fpath.is_file():
            violations.append(f"Missing required Rust entry file: {fpath.relative_to(core_dir)}")
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        if not FORBID_UNSAFE_ATTR_RE.search(text):
            violations.append(
                f"{fpath.relative_to(core_dir)}: missing `#![forbid(unsafe_code)]`"
            )

    # 3. Recursively scan ALL .rs files under core/ (excluding target/)
    for rs_file in sorted(core_dir.rglob("*.rs")):
        rel_parts = rs_file.relative_to(core_dir).parts
        if "target" in rel_parts:
            continue

        resolved = rs_file.resolve()
        in_win32_telem = False
        try:
            resolved.relative_to(win32_telem_src)
            in_win32_telem = True
        except ValueError:
            in_win32_telem = False

        if in_win32_telem:
            continue

        text = rs_file.read_text(encoding="utf-8", errors="replace")
        rel_display = rs_file.relative_to(core_dir)

        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            code = _strip_line_comments(raw_line)
            if UNSAFE_TOKEN_RE.search(code):
                violations.append(
                    f"{rel_display}:{lineno}: forbidden `unsafe` construct outside core/win32-telemetry/src/: {raw_line.strip()}"
                )
            if ALLOW_UNSAFE_RE.search(code):
                violations.append(
                    f"{rel_display}:{lineno}: forbidden unsafe_code lint override outside core/win32-telemetry/src/: {raw_line.strip()}"
                )

    return len(violations) == 0, violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit Rust core unsafe isolation (ADR-009)")
    parser.add_argument(
        "--core-dir",
        type=Path,
        default=REPO_ROOT / "core",
        help="Path to the core/ Cargo workspace directory",
    )
    args = parser.parse_args()

    ok, violations = audit_core_unsafe_isolation(args.core_dir)
    if not ok:
        print("CRITICAL: Unsafe isolation audit FAILED:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    print(
        f"PASS: Rust unsafe isolation verified under {args.core_dir} "
        "(pai-core forbids unsafe_code; FFI isolated to win32-telemetry/src/)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
