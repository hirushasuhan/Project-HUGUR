#!/usr/bin/env python3
"""Static dead-CSS regression checker for Desktop UI stylesheets.

Scans `desktop/ui/styles/**/*.css` for class selectors that are not referenced
anywhere in Desktop UI markup or scripts (`desktop/ui/**/*.{html,js,mjs,cjs}`,
excluding vendored bundles under `desktop/ui/assets/vendor/` and
`desktop/ui/assets/openui/`), outside an explicit allowlist of vendored,
`highlight.js`, runtime dynamic-prefix, and test-asserted utility classes.

Stdlib-only so it runs identically on Linux and Windows without extra packages.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

DEFAULT_STYLES_REL = Path("desktop/ui/styles")
DEFAULT_SOURCE_REL = Path("desktop/ui")

SOURCE_EXTENSIONS: tuple[str, ...] = (".html", ".js", ".mjs", ".cjs")
EXCLUDED_SOURCE_PREFIXES: tuple[str, ...] = (
    "assets/vendor/",
    "assets/openui/",
)

# Explicit allowlist for vendored, highlight.js, and runtime dynamic-prefix classes.
ALLOWED_CLASS_PREFIXES: tuple[str, ...] = (
    "hljs-",  # highlight.js syntax highlighting runtime classes
    "openui-",  # vendored OpenUI component classes (e.g. .openui-table)
    "katex-",  # vendored KaTeX math rendering classes (e.g. .katex-display)
    "toast-",  # dynamic `toast-${type}` classes in desktop/ui/modules/client/bridge.js
    "level-",  # dynamic `level-${level}` classes in desktop/ui/modules/diagnostics/health_logs.js
)

# Explicit allowlist for runtime backend-state and regression-test-asserted utility classes.
ALLOWED_EXACT_CLASSES: frozenset[str] = frozenset(
    {
        "in_progress",  # dynamic ticket status from research/office_control_plane.py
        "is-ok",  # dynamic `is-${statusKind}` class in desktop/ui/modules/chat/python_runner.js
        "assistant-text",  # asserted by desktop/tests/browser/test_desktop_inline_code_contrast_a11y.py
        "chat-input-wrapper",  # asserted by research/tests/test_focus_and_target_size_ui.py
        "interactive-target-min",  # WCAG 2.2 SC 2.5.8 utility asserted by test_desktop_target_size_a11y.py
        "target-size-exempt",  # WCAG 2.2 SC 2.5.8 opt-out asserted by test_desktop_target_size_a11y.py
    }
)

_NESTED_AT_RULE_RE = re.compile(
    r"^@(?:media|supports|layer|container|scope|document|starting-style)\b"
)
_KEYFRAMES_AT_RULE_RE = re.compile(r"^@(?:-webkit-)?keyframes\b")
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_ATTR_SELECTOR_RE = re.compile(r"\[[^\]]*\]")
_CLASS_SELECTOR_RE = re.compile(r"(?<!\\)\.([A-Za-z_-](?:[A-Za-z0-9_-]|\\.)*)")
_WORD_TOKEN_RE = re.compile(r"[A-Za-z_-][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class OrphanedClass:
    rel_path: str
    line: int
    class_name: str


def _strip_comments_preserving_lines(css_text: str) -> str:
    return _COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), css_text)


def extract_css_class_occurrences(css_text: str) -> list[tuple[str, int]]:
    """Return `(class_name, 1-based line)` for every class selector in `css_text`.

    Ignores comments, declaration blocks, `@keyframes`, and `[...]` attribute
    selectors. Handles nested at-rules (`@media`, `@layer`, `@supports`, etc.)
    and CSS escaped dots such as `.hljs-title\\.function_`.
    """
    clean = _strip_comments_preserving_lines(css_text)
    occurrences: list[tuple[str, int]] = []

    i = 0
    length = len(clean)
    line = 1
    buf: list[str] = []
    buf_start_line = 1
    block_stack: list[str] = []
    in_string: str | None = None

    while i < length:
        ch = clean[i]
        if ch == "\n":
            line += 1

        if in_string is not None:
            if ch == "\\" and i + 1 < length:
                buf.append(ch)
                i += 1
                if clean[i] == "\n":
                    line += 1
                buf.append(clean[i])
                i += 1
                continue
            if ch == in_string:
                in_string = None
            buf.append(ch)
            i += 1
            continue

        if ch in ('"', "'"):
            in_string = ch
            buf.append(ch)
            i += 1
            continue

        if ch == "{":
            header = "".join(buf).strip()
            buf = []
            in_decl = any(kind in ("decl", "keyframes") for kind in block_stack)
            if not in_decl:
                if _NESTED_AT_RULE_RE.match(header):
                    block_stack.append("at-nested")
                elif _KEYFRAMES_AT_RULE_RE.match(header):
                    block_stack.append("keyframes")
                elif header.startswith("@"):
                    block_stack.append("decl")
                else:
                    block_stack.append("decl")
                    sel_no_attr = _ATTR_SELECTOR_RE.sub(
                        lambda m: "\n" * m.group(0).count("\n"), header
                    )
                    for match in _CLASS_SELECTOR_RE.finditer(sel_no_attr):
                        cls_name = match.group(1).replace("\\.", ".")
                        cls_line = buf_start_line + sel_no_attr[: match.start()].count(
                            "\n"
                        )
                        occurrences.append((cls_name, cls_line))
            else:
                block_stack.append("decl")
            buf_start_line = line
            i += 1
            continue

        if ch == "}":
            if block_stack:
                block_stack.pop()
            buf = []
            buf_start_line = line
            i += 1
            continue

        if ch == ";" and not any(kind in ("decl", "keyframes") for kind in block_stack):
            buf = []
            buf_start_line = line
            i += 1
            continue

        if not buf:
            if not ch.strip():
                i += 1
                continue
            buf_start_line = line
        buf.append(ch)
        i += 1

    return occurrences


def is_allowlisted_class(
    class_name: str,
    *,
    allowed_prefixes: tuple[str, ...] = ALLOWED_CLASS_PREFIXES,
    allowed_exact: frozenset[str] = ALLOWED_EXACT_CLASSES,
) -> bool:
    if class_name in allowed_exact:
        return True
    return class_name.startswith(allowed_prefixes)


def _iter_source_files(source_dir: Path) -> Iterable[Path]:
    if not source_dir.is_dir():
        return
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SOURCE_EXTENSIONS:
            continue
        rel = path.relative_to(source_dir).as_posix()
        if rel.startswith(EXCLUDED_SOURCE_PREFIXES):
            continue
        yield path


def collect_referenced_tokens(source_dir: Path) -> set[str]:
    """Collect all CSS-class-like identifier tokens present in UI HTML/JS files."""
    tokens: set[str] = set()
    for path in _iter_source_files(source_dir):
        text = path.read_text(encoding="utf-8", errors="ignore")
        tokens.update(_WORD_TOKEN_RE.findall(text))
    return tokens


def scan_dead_css(
    styles_dir: Path,
    source_dir: Path,
    *,
    repo_root: Path | None = None,
    allowed_prefixes: tuple[str, ...] = ALLOWED_CLASS_PREFIXES,
    allowed_exact: frozenset[str] = ALLOWED_EXACT_CLASSES,
) -> list[OrphanedClass]:
    """Scan CSS files under `styles_dir` for classes unreferenced in `source_dir`."""
    if not styles_dir.is_dir():
        raise FileNotFoundError(f"Styles directory not found: {styles_dir}")
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Source directory not found: {source_dir}")

    referenced_tokens = collect_referenced_tokens(source_dir)
    findings: list[OrphanedClass] = []

    for css_path in sorted(styles_dir.rglob("*.css")):
        if repo_root is not None:
            try:
                rel_path = css_path.relative_to(repo_root).as_posix()
            except ValueError:
                rel_path = css_path.as_posix()
        else:
            rel_path = css_path.as_posix()

        css_text = css_path.read_text(encoding="utf-8")
        for cls_name, line_no in extract_css_class_occurrences(css_text):
            if cls_name in referenced_tokens:
                continue
            if is_allowlisted_class(
                cls_name,
                allowed_prefixes=allowed_prefixes,
                allowed_exact=allowed_exact,
            ):
                continue
            findings.append(
                OrphanedClass(rel_path=rel_path, line=line_no, class_name=cls_name)
            )

    findings.sort(key=lambda item: (item.rel_path, item.line, item.class_name))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check Desktop UI stylesheets for orphaned CSS class selectors."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory (defaults to parent of tools/).",
    )
    parser.add_argument(
        "--styles-dir",
        type=Path,
        default=None,
        help="Directory containing CSS stylesheets to scan (default: <repo-root>/desktop/ui/styles).",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="Directory containing HTML/JS source files (default: <repo-root>/desktop/ui).",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    styles_dir = (
        args.styles_dir.resolve()
        if args.styles_dir is not None
        else repo_root / DEFAULT_STYLES_REL
    )
    source_dir = (
        args.source_dir.resolve()
        if args.source_dir is not None
        else repo_root / DEFAULT_SOURCE_REL
    )

    findings = scan_dead_css(styles_dir, source_dir, repo_root=repo_root)
    if not findings:
        print("OK: No orphaned CSS classes found in Desktop UI stylesheets.")
        return 0

    unique_classes = {f.class_name for f in findings}
    unique_files = {f.rel_path for f in findings}
    print(
        f"FAIL: Found {len(unique_classes)} orphaned CSS class(es) "
        f"({len(findings)} occurrence(s)) across {len(unique_files)} stylesheet(s):",
        file=sys.stderr,
    )
    for finding in findings:
        print(
            f"  {finding.rel_path}:{finding.line}: .{finding.class_name}",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
