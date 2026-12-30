#!/usr/bin/env python3
"""Static regression gate for orphaned Desktop UI CSS classes.

Scans all stylesheets under ``desktop/ui/styles/`` and verifies that every CSS
class selector is either referenced by non-vendor Desktop UI markup/scripts
(``desktop/ui/**/*.{html,js,mjs,cjs}``) or explicitly allowlisted (vendored
OpenUI/KaTeX classes, ``highlight.js`` syntax classes, dynamically constructed
runtime prefixes, or documented accessibility test-contract hooks).

Stdlib-only so it runs identically on Linux and Windows CI runners without
extra packages.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STYLES_REL = Path("desktop/ui/styles")
DEFAULT_UI_REL = Path("desktop/ui")

REFERENCE_SUFFIXES: frozenset[str] = frozenset({".html", ".js", ".mjs", ".cjs"})
EXCLUDED_VENDOR_SEGMENTS: tuple[str, ...] = (
    "assets/vendor/",
    "assets/openui/",
)

# At-rules whose bodies contain nested style rules rather than declarations.
CONTAINER_AT_RULES: frozenset[str] = frozenset(
    {"media", "supports", "layer", "container", "scope", "document"}
)

# Explicit allowlist for class prefixes injected by vendored libraries or
# dynamically constructed at runtime in Desktop UI scripts.
ALLOWED_CLASS_PREFIXES: tuple[str, ...] = (
    "hljs-",  # highlight.js syntax highlighting tokens
    "openui-",  # vendored OpenUI Generative UI component classes
    "katex-",  # vendored KaTeX math rendering classes
    "toast-",  # dynamic toast types in desktop/ui/modules/client/lifecycle.js
    "level-",  # dynamic log levels in desktop/ui/modules/diagnostics/health_logs.js
)

# Explicit allowlist for individual runtime or test-contract classes that do
# not appear as static class literals in desktop/ui/ HTML or JS.
ALLOWED_EXACT_CLASSES: frozenset[str] = frozenset(
    {
        "hljs",  # highlight.js root class
        "in_progress",  # dynamic ticket status in desktop/ui/modules/security/trust_drawer.js
        "is-ok",  # dynamic code-exec status modifier (`is-${statusKind}`) in desktop/ui/modules/chat/python_runner.js
        "interactive-target-min",  # WCAG 2.2 SC 2.5.8 target-size utility contract
        "target-size-exempt",  # WCAG 2.2 SC 2.5.8 exemption hook
        "assistant-text",  # inline-code contrast contract verified by browser a11y tests
        "chat-input-wrapper",  # focus-within contract verified by UI focus tests
        "tone-allow",  # semantic HITL dock accent contract verified by test_startup_theme_ui.py
        "tone-session",  # semantic HITL dock accent contract verified by test_startup_theme_ui.py
        "tone-decline",  # semantic HITL dock accent contract verified by test_startup_theme_ui.py
    }
)

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_ATTR_SELECTOR_RE = re.compile(r"\[[^\]]*\]")
_AT_RULE_NAME_RE = re.compile(r"@([A-Za-z0-9_-]+)")
_CLASS_SELECTOR_RE = re.compile(r"(?<!\\)\.((?:[A-Za-z_-]|\\.)(?:[A-Za-z0-9_-]|\\.)*)")
_CSS_ESCAPE_RE = re.compile(r"\\(.)")
# Negative lookbehind prevents CSS custom properties (--text-main) from
# matching class tokens (text-main).
_REF_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z_][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class OrphanedClassOccurrence:
    rel_path: str
    line: int
    class_name: str


def _strip_css_comments(css_text: str) -> str:
    """Replace CSS block comments with matching newlines to preserve line numbers."""
    return _BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), css_text)


def extract_css_class_occurrences(css_text: str) -> list[tuple[str, int]]:
    """Extract ``(class_name, 1_based_line)`` pairs from CSS rule selectors."""
    cleaned = _strip_css_comments(css_text)
    occurrences: list[tuple[str, int]] = []
    n = len(cleaned)
    i = 0
    line = 1
    stack: list[str] = []
    buf: list[str] = []
    buf_start_line = 1
    in_str: str | None = None

    while i < n:
        ch = cleaned[i]
        if ch == "\n":
            line += 1
        if in_str is not None:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(cleaned[i])
                if cleaned[i] == "\n":
                    line += 1
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_str = ch
            if not buf:
                buf_start_line = line
            buf.append(ch)
            i += 1
            continue
        if ch == "{":
            raw_buf = "".join(buf)
            header = raw_buf.strip()
            in_rule_or_skip = any(s in ("rule", "at-skip") for s in stack)
            if in_rule_or_skip:
                stack.append("rule")
            elif header.startswith("@"):
                at_match = _AT_RULE_NAME_RE.match(header)
                at_name = at_match.group(1).lower() if at_match else ""
                stack.append(
                    "at-container" if at_name in CONTAINER_AT_RULES else "at-skip"
                )
            else:
                stack.append("rule")
                no_attrs = _ATTR_SELECTOR_RE.sub(
                    lambda m: "\n" * m.group(0).count("\n"),
                    raw_buf,
                )
                for match in _CLASS_SELECTOR_RE.finditer(no_attrs):
                    cls_name = _CSS_ESCAPE_RE.sub(r"\1", match.group(1))
                    cls_line = buf_start_line + no_attrs[: match.start()].count("\n")
                    occurrences.append((cls_name, cls_line))
            buf = []
            buf_start_line = line
            i += 1
            continue
        if ch == "}":
            if stack:
                stack.pop()
            buf = []
            buf_start_line = line
            i += 1
            continue
        if ch == ";" and not any(s in ("rule", "at-skip") for s in stack):
            buf = []
            buf_start_line = line
            i += 1
            continue
        if not buf and ch.isspace():
            buf_start_line = line
            i += 1
            continue
        if not buf:
            buf_start_line = line
        buf.append(ch)
        i += 1

    return occurrences


def is_allowlisted_class(class_name: str) -> bool:
    """Return True if *class_name* is explicitly allowlisted."""
    if class_name in ALLOWED_EXACT_CLASSES:
        return True
    return any(class_name.startswith(prefix) for prefix in ALLOWED_CLASS_PREFIXES)


def _is_vendor_file(rel_posix: str) -> bool:
    return any(seg in rel_posix for seg in EXCLUDED_VENDOR_SEGMENTS)


def collect_referenced_tokens(ui_dir: Path) -> set[str]:
    """Collect all identifier tokens from non-vendor HTML and JS files under *ui_dir*."""
    tokens: set[str] = set()
    if not ui_dir.is_dir():
        return tokens
    for path in sorted(ui_dir.rglob("*")):
        if not path.is_file() or path.suffix not in REFERENCE_SUFFIXES:
            continue
        rel_posix = path.relative_to(ui_dir).as_posix()
        if _is_vendor_file(rel_posix):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        tokens.update(_REF_TOKEN_RE.findall(text))
    return tokens


def find_orphaned_css_classes(
    repo_root: Path = REPO_ROOT,
    *,
    styles_dir: Path | None = None,
    ui_dir: Path | None = None,
) -> list[OrphanedClassOccurrence]:
    """Scan *styles_dir* and return all unreferenced, non-allowlisted CSS class occurrences."""
    resolved_styles = (
        styles_dir if styles_dir is not None else repo_root / DEFAULT_STYLES_REL
    )
    resolved_ui = ui_dir if ui_dir is not None else repo_root / DEFAULT_UI_REL

    referenced = collect_referenced_tokens(resolved_ui)
    orphaned: list[OrphanedClassOccurrence] = []

    if not resolved_styles.is_dir():
        return orphaned

    for css_path in sorted(resolved_styles.rglob("*.css")):
        if not css_path.is_file():
            continue
        try:
            rel_path = css_path.relative_to(repo_root).as_posix()
        except ValueError:
            rel_path = css_path.as_posix()
        css_text = css_path.read_text(encoding="utf-8")
        for cls_name, line_no in extract_css_class_occurrences(css_text):
            if cls_name in referenced or is_allowlisted_class(cls_name):
                continue
            orphaned.append(
                OrphanedClassOccurrence(
                    rel_path=rel_path,
                    line=line_no,
                    class_name=cls_name,
                )
            )
    return orphaned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail if orphaned CSS class selectors remain in desktop/ui/styles/."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (defaults to repo containing tools/).",
    )
    parser.add_argument(
        "--styles-dir",
        type=Path,
        default=None,
        help="Optional override for the CSS styles directory to scan.",
    )
    parser.add_argument(
        "--ui-dir",
        type=Path,
        default=None,
        help="Optional override for the UI markup/script directory to search for references.",
    )
    args = parser.parse_args(argv)

    orphaned = find_orphaned_css_classes(
        repo_root=args.repo_root.resolve(),
        styles_dir=args.styles_dir.resolve() if args.styles_dir else None,
        ui_dir=args.ui_dir.resolve() if args.ui_dir else None,
    )
    if orphaned:
        unique_classes = {item.class_name for item in orphaned}
        unique_files = {item.rel_path for item in orphaned}
        for item in orphaned:
            print(
                f"{item.rel_path}:{item.line}: unreferenced CSS class .{item.class_name}"
            )
        print(
            f"\nFAIL: Found {len(unique_classes)} orphaned CSS class(es) "
            f"across {len(orphaned)} occurrence(s) in {len(unique_files)} stylesheet(s).",
            file=sys.stderr,
        )
        return 1

    print("PASS: Zero orphaned CSS classes found in desktop/ui/styles/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
