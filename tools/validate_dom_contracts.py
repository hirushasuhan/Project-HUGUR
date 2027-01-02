#!/usr/bin/env python3
"""Static HTML-to-JS DOM ID parity validator for the Desktop UI.

Verifies that:
1. ``desktop/ui/index.html`` and ``desktop/ui/splash.html`` contain zero
   duplicate ``id`` attributes.
2. Every static ``document.getElementById("...")``, ``_elById("...")``, and
   ``document.querySelector("#...")`` lookup across non-vendor
   ``desktop/ui/**/*.js`` files (after comment stripping that preserves line
   numbers) resolves to an ``id`` present in Desktop HTML, a literal JS ID
   creation site, or the explicit documented allowlist.
3. Every entry in ``ALLOWED_DYNAMIC_IDS`` is actively required (fails if an
   allowlisted ID becomes unused or is now statically defined).

Stdlib-only so it runs identically on Linux and Windows CI runners without
extra packages.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_UI_DIR = REPO_ROOT / "desktop" / "ui"

HTML_FILES: tuple[str, ...] = ("index.html", "splash.html")

EXCLUDED_VENDOR_SEGMENTS: tuple[str, ...] = (
    "assets/vendor/",
    "assets/openui/",
)

# Verified dynamic JS ID builders that construct DOM IDs via constants,
# option descriptors, or template prefixes rather than literal id="..." / .id =
# assignments. Any entry that becomes unused or statically backed fails CI.
ALLOWED_DYNAMIC_IDS: dict[str, str] = {
    "hugur-a11y-live-polite": (
        "Created dynamically via POLITE_ID constant in desktop/ui/a11y_live.js"
    ),
    "hugur-a11y-live-assertive": (
        "Created dynamically via ASSERTIVE_ID constant in desktop/ui/a11y_live.js"
    ),
    "btn-audio-notice-retry": (
        "Created dynamically via action descriptor { id: ... } in "
        "desktop/ui/modules/chat/folders.js"
    ),
    "cowork-memory-form-key-add": (
        "Created dynamically via prefixed template IDs in "
        "desktop/ui/modules/chat/archiving.js"
    ),
    "memory-form-key-add": (
        "Created dynamically via prefixed template IDs in "
        "desktop/ui/modules/chat/archiving.js"
    ),
    "memory-optimizer-modal": (
        "Legacy coexistence hook in closeMemoryOptimizerModal() "
        "(desktop/ui/modules/models/header_memory.js) verified by "
        "tools/tests/test_ui_eslint_gate.py"
    ),
    "header-memory-pill": (
        "Legacy coexistence hook in setupMemoryOptimizer() "
        "(desktop/ui/modules/models/header_memory.js) verified by "
        "research/tests/test_hardware_fit_ui.py"
    ),
    "btn-models-optimize-ram": (
        "Legacy coexistence hook in setupMemoryOptimizer() "
        "(desktop/ui/modules/models/header_memory.js) verified by "
        "research/tests/test_hardware_fit_ui.py"
    ),
    "btn-change-model-storage": (
        "Legacy model storage picker hook in setupModels() "
        "(desktop/ui/modules/office/virtual_office.js) verified by "
        "research/tests/test_desktop_security.py"
    ),
}

_JS_ID_ATTR_RE = re.compile(
    r"""\bid\s*=\s*(?:"([A-Za-z0-9_:-]+)"|'([A-Za-z0-9_:-]+)')"""
)
_JS_DOT_ID_RE = re.compile(
    r"""\.id\s*=\s*(?:"([A-Za-z0-9_:-]+)"|'([A-Za-z0-9_:-]+)')"""
)
_JS_SET_ATTR_ID_RE = re.compile(
    r"""\.setAttribute\(\s*["']id["']\s*,\s*(?:"([A-Za-z0-9_:-]+)"|'([A-Za-z0-9_:-]+)')\s*\)"""
)

_GET_BY_ID_RE = re.compile(
    r"""\b(?:document\.getElementById|_elById)\(\s*(?:"([^"]+)"|'([^']+)')\s*\)"""
)
_QUERY_SELECTOR_RE = re.compile(
    r"""\bdocument\.querySelector\(\s*(?:"([^"]+)"|'([^']+)')\s*\)"""
)
_CSS_ATTR_BRACKET_RE = re.compile(r"\[[^\]]*\]")
_CSS_ID_SELECTOR_RE = re.compile(r"#([A-Za-z_][A-Za-z0-9_-]*)")

# Previous tokens after which a `/` starts a JavaScript regex literal rather
# than a division operator.
_REGEX_PREV_KEYWORDS: frozenset[str] = frozenset(
    {
        "return",
        "case",
        "throw",
        "typeof",
        "void",
        "delete",
        "in",
        "instanceof",
        "new",
        "yield",
        "await",
        "of",
    }
)
_REGEX_PREV_PUNCT: frozenset[str] = frozenset("=({[,;:!&|?+-*%^~<>")


@dataclass(frozen=True)
class DuplicateHtmlId:
    rel_path: str
    dom_id: str
    first_line: int
    duplicate_line: int


@dataclass(frozen=True)
class DomLookup:
    rel_path: str
    line: int
    dom_id: str
    expression: str


@dataclass(frozen=True)
class DomContractReport:
    html_ids: frozenset[str]
    js_created_ids: frozenset[str]
    duplicate_html_ids: tuple[DuplicateHtmlId, ...]
    orphaned_lookups: tuple[DomLookup, ...]
    unused_allowlist_ids: tuple[str, ...]
    missing_html_files: tuple[str, ...]
    js_files_scanned: int
    lookups_scanned: int

    @property
    def ok(self) -> bool:
        return not (
            self.missing_html_files
            or self.duplicate_html_ids
            or self.orphaned_lookups
            or self.unused_allowlist_ids
        )


class _HtmlIdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.occurrences: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for attr_name, attr_val in attrs:
            if attr_name == "id" and attr_val:
                self.occurrences.append((attr_val, self.getpos()[0]))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def _format_rel_path(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _is_vendor_file(rel_posix: str) -> bool:
    return any(seg in rel_posix for seg in EXCLUDED_VENDOR_SEGMENTS)


def parse_html_ids(
    html_path: Path, display_path: str
) -> tuple[set[str], list[DuplicateHtmlId]]:
    """Parse *html_path* and return ``(unique_ids, duplicate_id_records)``."""
    parser = _HtmlIdParser()
    parser.feed(html_path.read_text(encoding="utf-8"))
    parser.close()

    first_seen: dict[str, int] = {}
    duplicates: list[DuplicateHtmlId] = []
    for dom_id, line_no in parser.occurrences:
        if dom_id in first_seen:
            duplicates.append(
                DuplicateHtmlId(
                    rel_path=display_path,
                    dom_id=dom_id,
                    first_line=first_seen[dom_id],
                    duplicate_line=line_no,
                )
            )
        else:
            first_seen[dom_id] = line_no
    return set(first_seen), duplicates


def _can_start_regex(out: list[str]) -> bool:
    """Return True if a `/` at the current position can start a JS regex literal."""
    idx = len(out) - 1
    while idx >= 0 and out[idx].isspace():
        idx -= 1
    if idx < 0:
        return True
    ch = out[idx]
    if ch in _REGEX_PREV_PUNCT:
        return True
    if ch.isalnum() or ch in ("_", "$"):
        end = idx
        while idx >= 0 and (out[idx].isalnum() or out[idx] in ("_", "$")):
            idx -= 1
        word = "".join(out[idx + 1 : end + 1])
        return word in _REGEX_PREV_KEYWORDS
    return False


def strip_js_comments(source: str) -> str:
    """Strip JS ``//`` and ``/* ... */`` comments while preserving line numbers.

    Preserves string literals, template literals (including nested ``${...}``
    expressions), and regex literals so comment-like sequences inside them are
    not corrupted.
    """
    n = len(source)
    i = 0
    out: list[str] = []
    # Stack of brace depths for active template literal `${ ... }` expressions.
    template_expr_braces: list[int] = []
    in_template = False

    while i < n:
        ch = source[i]

        if in_template:
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(source[i + 1])
                i += 2
                continue
            if ch == "`":
                out.append(ch)
                in_template = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and source[i + 1] == "{":
                out.append("${")
                template_expr_braces.append(1)
                in_template = False
                i += 2
                continue
            out.append(ch)
            i += 1
            continue

        # Line comment: // ...
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            out.append("  ")
            i += 2
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Block comment: /* ... */
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n:
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    out.append("  ")
                    i += 2
                    break
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue

        # String literal: '...' or "..."
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
            continue

        # Template literal start: `...`
        if ch == "`":
            out.append(ch)
            in_template = True
            i += 1
            continue

        # Regex literal: /.../flags
        if ch == "/" and _can_start_regex(out):
            out.append(ch)
            i += 1
            in_char_class = False
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                if c == "[":
                    in_char_class = True
                elif c == "]":
                    in_char_class = False
                elif c == "/" and not in_char_class:
                    i += 1
                    break
                elif c == "\n":
                    i += 1
                    break
                i += 1
            continue

        # Track braces inside template `${...}` expressions
        if template_expr_braces:
            if ch == "{":
                template_expr_braces[-1] += 1
            elif ch == "}":
                template_expr_braces[-1] -= 1
                if template_expr_braces[-1] == 0:
                    template_expr_braces.pop()
                    out.append(ch)
                    in_template = True
                    i += 1
                    continue

        out.append(ch)
        i += 1

    return "".join(out)


def extract_js_created_ids(stripped_js: str) -> set[str]:
    """Collect literal DOM IDs created in JS markup strings or DOM assignments."""
    created: set[str] = set()
    for regex in (_JS_ID_ATTR_RE, _JS_DOT_ID_RE, _JS_SET_ATTR_ID_RE):
        for match in regex.finditer(stripped_js):
            dom_id = match.group(1) or match.group(2)
            if dom_id:
                created.add(dom_id)
    return created


def extract_static_dom_lookups(stripped_js: str, display_path: str) -> list[DomLookup]:
    """Extract static ``getElementById``, ``_elById``, and ``querySelector("#...")`` lookups."""
    lookups: list[DomLookup] = []

    for match in _GET_BY_ID_RE.finditer(stripped_js):
        dom_id = match.group(1) or match.group(2)
        if not dom_id:
            continue
        line_no = stripped_js[: match.start()].count("\n") + 1
        lookups.append(
            DomLookup(
                rel_path=display_path,
                line=line_no,
                dom_id=dom_id,
                expression=match.group(0),
            )
        )

    for match in _QUERY_SELECTOR_RE.finditer(stripped_js):
        selector = match.group(1) or match.group(2)
        if not selector or "#" not in selector:
            continue
        cleaned_selector = _CSS_ATTR_BRACKET_RE.sub("", selector)
        line_no = stripped_js[: match.start()].count("\n") + 1
        for id_match in _CSS_ID_SELECTOR_RE.finditer(cleaned_selector):
            lookups.append(
                DomLookup(
                    rel_path=display_path,
                    line=line_no,
                    dom_id=id_match.group(1),
                    expression=match.group(0),
                )
            )

    lookups.sort(key=lambda item: (item.line, item.dom_id))
    return lookups


def validate_dom_contracts(
    ui_dir: Path = DEFAULT_UI_DIR,
    *,
    repo_root: Path = REPO_ROOT,
    html_files: tuple[str, ...] = HTML_FILES,
    allowed_dynamic_ids: Mapping[str, str] = ALLOWED_DYNAMIC_IDS,
) -> DomContractReport:
    """Validate HTML-to-JS DOM ID parity under *ui_dir*."""
    html_ids: set[str] = set()
    duplicate_html_ids: list[DuplicateHtmlId] = []
    missing_html_files: list[str] = []

    for html_name in html_files:
        html_path = ui_dir / html_name
        display_path = _format_rel_path(html_path, repo_root)
        if not html_path.is_file():
            missing_html_files.append(display_path)
            continue
        file_ids, file_dups = parse_html_ids(html_path, display_path)
        html_ids.update(file_ids)
        duplicate_html_ids.extend(file_dups)

    js_files: list[Path] = []
    if ui_dir.is_dir():
        for path in sorted(ui_dir.rglob("*.js")):
            if not path.is_file():
                continue
            rel_ui = path.relative_to(ui_dir).as_posix()
            if _is_vendor_file(rel_ui):
                continue
            js_files.append(path)

    js_created_ids: set[str] = set()
    all_lookups: list[DomLookup] = []
    for js_path in js_files:
        raw_js = js_path.read_text(encoding="utf-8")
        stripped_js = strip_js_comments(raw_js)
        js_created_ids.update(extract_js_created_ids(stripped_js))
        display_path = _format_rel_path(js_path, repo_root)
        all_lookups.extend(extract_static_dom_lookups(stripped_js, display_path))

    backed_ids = html_ids | js_created_ids
    orphaned_lookups: list[DomLookup] = []
    used_allowlist_ids: set[str] = set()

    for lookup in all_lookups:
        if lookup.dom_id in backed_ids:
            continue
        if lookup.dom_id in allowed_dynamic_ids:
            used_allowlist_ids.add(lookup.dom_id)
            continue
        orphaned_lookups.append(lookup)

    unused_allowlist_ids = sorted(set(allowed_dynamic_ids) - used_allowlist_ids)

    return DomContractReport(
        html_ids=frozenset(html_ids),
        js_created_ids=frozenset(js_created_ids),
        duplicate_html_ids=tuple(duplicate_html_ids),
        orphaned_lookups=tuple(orphaned_lookups),
        unused_allowlist_ids=tuple(unused_allowlist_ids),
        missing_html_files=tuple(missing_html_files),
        js_files_scanned=len(js_files),
        lookups_scanned=len(all_lookups),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate HTML-to-JS DOM ID parity across desktop/ui/ HTML and "
            "non-vendor JavaScript modules."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory for relative path reporting.",
    )
    parser.add_argument(
        "--ui-dir",
        type=Path,
        default=None,
        help="Optional override for desktop/ui directory.",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    ui_dir = (
        args.ui_dir.resolve()
        if args.ui_dir is not None
        else (repo_root / "desktop" / "ui")
    )

    report = validate_dom_contracts(ui_dir=ui_dir, repo_root=repo_root)

    if report.missing_html_files:
        for rel_path in report.missing_html_files:
            print(f"MISSING HTML FILE: {rel_path}", file=sys.stderr)

    if report.duplicate_html_ids:
        for dup in report.duplicate_html_ids:
            print(
                f"{dup.rel_path}:{dup.duplicate_line}: duplicate HTML id "
                f'"{dup.dom_id}" (first defined at line {dup.first_line})',
                file=sys.stderr,
            )

    if report.orphaned_lookups:
        for item in report.orphaned_lookups:
            print(
                f"{item.rel_path}:{item.line}: orphaned DOM ID lookup "
                f'"{item.dom_id}" ({item.expression})',
                file=sys.stderr,
            )

    if report.unused_allowlist_ids:
        for dom_id in report.unused_allowlist_ids:
            print(
                f'STALE ALLOWLIST ENTRY: "{dom_id}" is not required by any '
                "unbacked static JS lookup; remove it from ALLOWED_DYNAMIC_IDS.",
                file=sys.stderr,
            )

    if not report.ok:
        unique_orphans = {item.dom_id for item in report.orphaned_lookups}
        print(
            f"\nFAIL: DOM contract validation failed "
            f"(missing_html={len(report.missing_html_files)}, "
            f"duplicate_html_ids={len(report.duplicate_html_ids)}, "
            f"orphaned_ids={len(unique_orphans)} across "
            f"{len(report.orphaned_lookups)} lookup(s), "
            f"unused_allowlist={len(report.unused_allowlist_ids)}).",
            file=sys.stderr,
        )
        return 1

    print(
        f"PASS: DOM contracts verified "
        f"({len(report.html_ids)} HTML IDs, {report.js_files_scanned} JS files, "
        f"{report.lookups_scanned} static lookups, "
        f"{len(ALLOWED_DYNAMIC_IDS)} allowlisted dynamic IDs, "
        "0 duplicates, 0 orphans)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
